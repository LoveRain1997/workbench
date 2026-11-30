# -*- coding: utf-8 -*-
"""工作流执行运行时（P2b pivot：pyrunner 方法落地）。

参照 comfy-workflow-exe skill 的 bootstrap.py + executor.py（235 行迷你执行器，
经 MOSS 多程序实战验证），适配 H3 Engine 的进程形态：

- **执行冻结工作流图**而非手写无节点链——MiniMaxH3ImageConditioning、
  精确 sigma、官方采样语义全部来自官方节点实现，不再追赶 API 漂移；
- **模型常驻**来自输出缓存：缓存键 = 节点全部入参指纹（含上游），装载类
  节点（Loader/TE）入参不变即复用——用户"显存不反复卸载"的机制化实现；
- PromptServer mock + folder_paths 多根接线 + 空闲 VRAM<6GB 自动 lowvram
  + 条件化 disable_async_offload（外部应用挤兑防 c0000005），全部照搬 pyrunner 实测。
- **DynamicVRAM 初始化（2026-11-30 自生图服务移植）**：复刻 ComfyUI main.py 的
  comfy_aimdo control.init + init_devices + ModelPatcherDynamic 替换——与生图服务
  同根因：vendor 0.46.3 缺此步则 aimdo_enabled 恒 False，mm 走 legacy 同步分页，
  视频生成同样量级变慢；另含 aimdo 各模块 `lib = control.lib` 导入时取值绑定的
  reload 修复（详见 h3-image-service/engine/wf_runtime.py 同名注释）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

log = logging.getLogger("h3.engine.wf")

SERVICE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN = SERVICE_ROOT / "engine" / "graph_plan.json"


def _install_prompt_server_mock() -> None:
    """部分 comfy_extras / 插件模块 import server.PromptServer / server.web——mock 顶住。"""
    if "server" in sys.modules:
        return
    srv = types.ModuleType("server")
    mock = MagicMock()
    mock.instance = MagicMock()
    srv.PromptServer = mock
    srv.web = MagicMock()
    sys.modules["server"] = srv


def _wire_folder_paths(models_root: Path | None, artifacts_dir: Path,
                       temp_dir: Path, input_dir: Path | None,
                       extra_roots=None) -> None:
    import folder_paths as fp

    fp.set_output_directory(str(artifacts_dir))
    fp.set_temp_directory(str(temp_dir))
    if input_dir is not None:
        fp.set_input_directory(str(input_dir))
    temp_dir.mkdir(parents=True, exist_ok=True)
    if models_root is not None and models_root.is_dir():
        for sub in sorted(os.listdir(models_root)):
            p = models_root / sub
            if p.is_dir():
                try:
                    fp.add_model_folder_path(sub, str(p), is_default=True)
                except Exception as exc:                    # noqa: BLE001
                    log.warning("add_model_folder_path %s: %s", sub, exc)
        try:
            fp.models_dir = str(models_root)                # 节点直接拼 models_dir 的兜底
        except AttributeError:
            pass
    # 多目录模型仓（2026-11-30 用户定案）：附加根逐子目录注册（is_default=False，
    # 检索顺序在主根之后——同名文件主根优先），实现「主仓 + 外部旧仓」合并可见。
    for root in (extra_roots or []):
        p = Path(root)
        if not p.is_dir():
            continue
        for sub in sorted(os.listdir(p)):
            sp = p / sub
            if sp.is_dir():
                try:
                    fp.add_model_folder_path(sub, str(sp), is_default=False)
                except Exception as exc:                    # noqa: BLE001
                    log.warning("add_model_folder_path %s: %s", sp, exc)


class WorkflowRuntime:
    """一次性自举（vendor 路径 → mock → folder_paths → 官方节点注册）。"""

    def __init__(self, *, models_root: Path | None, artifacts_dir: Path,
                 temp_dir: Path | None = None, input_dir: Path | None = None,
                 extra_roots=None):
        self.models_root = models_root
        self.extra_roots = [Path(x) for x in (extra_roots or [])]
        self.artifacts_dir = artifacts_dir
        self.temp_dir = temp_dir or SERVICE_ROOT / "data" / "temp"
        self.input_dir = input_dir
        self.classes: dict[str, type] = {}
        self.bootstrap_s: float | None = None
        self._booted = False

    def ensure(self) -> None:
        if self._booted:
            return
        t0 = time.time()
        vendor = SERVICE_ROOT / "vendor"
        if str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))
        _install_prompt_server_mock()
        # 显存竞争自适应（生图同款，2026-11-30 条件化）：空闲 VRAM<6GB（外部应用挤兑）
        # → lowvram + 禁用 2-stream 异步换装（挤兑时 c0000005 崩溃保护）；充足 →
        # 保持 0.43+ 默认 async offload（此前无条件写死 disable_async_offload，白丢性能）。
        try:
            import comfy.cli_args as cli_args

            import torch

            if torch.cuda.is_available():
                free, _total = torch.cuda.mem_get_info()
                if free < 6 * 1024 ** 3:
                    cli_args.args.disable_async_offload = True
                    cli_args.args.lowvram = True
                    log.info("空闲 VRAM %.1fGB < 6GB → lowvram + 禁用异步换装（挤兑保护）",
                             free / 1024 ** 3)
        except Exception as exc:                            # noqa: BLE001
            log.warning("vram probe: %s", exc)
        # ---- DynamicVRAM 初始化（复刻 ComfyUI main.py；自生图服务移植）。必须在任何
        # ModelPatcher 创建前——0.46.3 的 base patcher 硬依赖 aimdo lib，未初始化即
        # AttributeError 崩溃。没有这一步 aimdo_enabled 恒 False → mm 走 legacy 同步
        # 分页（视频同样量级变慢）；启用后权重流式（aimdo 0.6 malloc graph + 双流）----
        import comfy_aimdo.control as _aimdoctl
        _aimdoctl.init(simple_vram_headroom=None, nvml_pressure=True)
        # 关键修复：comfy_aimdo 各模块 `lib = control.lib` 是导入时取值绑定——
        # host_buffer/model_vbar 若在 control.init 前被导入（服务侧 import 链先于
        # bootstrap），其 lib 永远是 None → argtypes 绑定整块跳过 → 调用时 ctypes
        # 默认 32 位 int 转换 → devctx(2.1TB) 溢出崩溃。先 reload 重放绑定块，再兜底。
        import importlib as _il
        _stale = [m for m in list(sys.modules.values())
                  if getattr(m, "__name__", "").startswith("comfy_aimdo.")
                  and hasattr(m, "lib") and getattr(m, "lib", None) is None]
        for _m in _stale:
            try:
                _il.reload(_m)                  # 重放 `lib = control.lib` + argtypes 块
            except Exception as exc:            # noqa: BLE001
                log.warning("reload %s: %s", getattr(_m, "__name__", "?"), exc)
        for _m in _stale:
            if getattr(_m, "lib", None) is None and _aimdoctl.lib is not None:
                _m.lib = _aimdoctl.lib          # 兜底：reload 后仍 None（异常情况）
        _dyn_ok = False
        try:
            import comfy.cli_args as cli_args
            import comfy.model_management as _mm
            import comfy.model_patcher as _mp
            import comfy.memory_management as _mem
            if cli_args.args.enable_dynamic_vram or \
                    (cli_args.enables_dynamic_vram() and _mm.is_nvidia()):
                try:
                    _dyn_ok = _aimdoctl.init_devices(
                        (d.index, int(cli_args.args.vram_headroom * 1024 ** 3))
                        for d in _mm.get_all_torch_devices())
                except TypeError:
                    # comfy-aimdo 0.4.9 协议
                    _dyn_ok = _aimdoctl.init_devices(
                        d.index for d in _mm.get_all_torch_devices())
            if _dyn_ok:
                _mp.CoreModelPatcher = _mp.ModelPatcherDynamic
                _mem.aimdo_enabled = True
                log.info("DynamicVRAM 已启用（aimdo init_devices 成功）")
            else:
                log.warning("comfy-aimdo init_devices 未生效——回退 legacy 分页（慢）")
        except Exception as exc:                        # noqa: BLE001
            log.warning("DynamicVRAM init: %s", exc)
        _wire_folder_paths(self.models_root, self.artifacts_dir,
                           self.temp_dir, self.input_dir, self.extra_roots)

        import nodes as core

        with contextlib.suppress(Exception):
            asyncio.run(core.init_extra_nodes(init_custom_nodes=False,
                                              init_api_nodes=False))
        self._register_v3_and_aliases(core)
        self._load_vendor_plugins(core)
        self.classes = dict(core.NODE_CLASS_MAPPINGS)
        # 接通 vendor 内部 logging（mm 的装载序列/VRAM 决策全在 INFO——排查视频耗时必需）
        _root = logging.getLogger()
        if not any(isinstance(h, logging.StreamHandler) for h in _root.handlers):
            _h = logging.StreamHandler()
            _h.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
            _root.addHandler(_h)
            _root.setLevel(logging.INFO)
        self.bootstrap_s = round(time.time() - t0, 1)
        self._booted = True
        log.info("工作流运行时自举完成：%d 类，%ss", len(self.classes),
                 self.bootstrap_s)

    @staticmethod
    def _register_v3_and_aliases(core) -> None:
        """0.46 的 init_builtin_extra_nodes 是硬编码清单，不含 V3 primitives
        （nodes_primitive.py 的 comfy_entrypoint）——手动补注册（键 =
        GET_SCHEMA().node_id），并把旧版 UI 键（Float/Text…）做类别名。"""
        with contextlib.suppress(Exception):
            from comfy_extras import nodes_primitive

            ext = asyncio.run(nodes_primitive.comfy_entrypoint())
            for node_cls in ext.get_node_list():
                schema = node_cls.GET_SCHEMA()
                core.NODE_CLASS_MAPPINGS.setdefault(schema.node_id, node_cls)
        for old, new in (("Float", "PrimitiveFloat"),
                         ("Text", "PrimitiveStringMultiline"),
                         ("String", "PrimitiveString"),
                         ("Int", "PrimitiveInt"),
                         ("Boolean", "PrimitiveBoolean")):
            if old not in core.NODE_CLASS_MAPPINGS \
                    and new in core.NODE_CLASS_MAPPINGS:
                core.NODE_CLASS_MAPPINGS[old] = core.NODE_CLASS_MAPPINGS[new]

    def _load_vendor_plugins(self, core) -> None:
        """vendor_plugins 快照逐包加载 NODE_CLASS_MAPPINGS（pyrunner
        deps_manifest 方法）——冻结图引用 custom_nodes 类时必需。"""
        import importlib

        plugins_dir = SERVICE_ROOT / "vendor_plugins"
        if not plugins_dir.is_dir():
            return
        if str(plugins_dir) not in sys.path:
            sys.path.insert(0, str(plugins_dir))
        devnull = open(os.devnull, "w", encoding="utf-8", errors="replace")  # noqa: SIM115
        loaded = 0
        for pack_dir in sorted(p for p in plugins_dir.iterdir() if p.is_dir()):
            pack = pack_dir.name
            try:
                with contextlib.redirect_stdout(devnull), \
                        contextlib.redirect_stderr(devnull):
                    m = importlib.import_module(pack)
                for k, v in getattr(m, "NODE_CLASS_MAPPINGS", {}).items():
                    core.NODE_CLASS_MAPPINGS.setdefault(k, v)
                loaded += 1
            except Exception as exc:                    # noqa: BLE001
                log.warning("插件包加载失败 %s: %s: %s", pack,
                            type(exc).__name__, exc)
        log.info("vendor_plugins 加载：%d/%d 包", loaded,
                 len([p for p in plugins_dir.iterdir() if p.is_dir()]))


class Executor:
    """迷你图执行器：拓扑需求驱动 + 指纹缓存（模型常驻）+ 旁路透传。"""

    def __init__(self, runtime: WorkflowRuntime, plan_path: Path | None = None):
        runtime.ensure()
        self.runtime = runtime
        with open(plan_path or DEFAULT_PLAN, encoding="utf-8") as f:
            self.plan = json.load(f)
        self.nodes = self.plan["nodes"]
        self.cache: dict[str, tuple] = {}       # node_id -> (fingerprint, outputs)
        self.instances: dict[str, object] = {}
        self.cache_hits = 0

    # ---- 参数写入（同值不写：指纹不变，缓存不弹）----
    def set_value(self, node_id, field, value) -> bool:
        nid = str(node_id)
        cur = self.nodes[nid]["inputs"].get(field)
        if cur is not None and "v" in cur and cur["v"] == value:
            return False
        self.nodes[nid]["inputs"][field] = {"v": value}
        self.cache.pop(nid, None)
        return True

    # ---- 需求驱动执行：只有被输出节点递归需要的节点才求值 ----
    def run(self, only_outputs: list | None = None) -> dict:
        """only_outputs：聚焦驱动指定 output 节点（多输出图按需选路，如
        官方长视频的 4 输出只跑 1 个）——None = 全部 output 节点。"""
        if only_outputs:
            output_ids = [str(nid) for nid in only_outputs
                          if str(nid) in self.nodes]
        else:
            output_ids = [nid for nid, n in self.nodes.items()
                          if n.get("output_node")]
        results = {}
        self.cache_hits = 0
        for nid in output_ids:
            results[nid] = self._node_output(nid, set())[0]
        return results

    def _fingerprint(self, nid: str, guard: set) -> int:
        node = self.nodes[nid]
        parts = [nid, node["class_type"], node["state"]]
        for name in sorted(node["inputs"]):
            spec = node["inputs"][name]
            if "v" in spec:
                parts.append((name, repr(spec["v"])[:200]))
            else:
                src = str(spec["l"][0])
                if src in guard:
                    parts.append((name, f"cycle:{src}"))
                    continue
                guard.add(src)
                try:
                    parts.append((name, (self._fingerprint(src, guard),
                                         spec["l"][1])))
                finally:
                    guard.discard(src)
        return hash(tuple(parts))

    def _node_output(self, nid: str, guard: set):
        node = self.nodes[nid]
        if node["state"] == "bypass":
            return self._passthrough(node, guard), None

        fp = self._fingerprint(nid, {nid} | guard)
        hit = self.cache.get(nid)
        if hit and hit[0] == fp:
            self.cache_hits += 1
            return hit[1], hit[1]

        kwargs = self._gather_kwargs(nid, guard)
        cls = self.runtime.classes[node["class_type"]]
        fn_name = node.get("function") or "check"
        log.info("EXEC %s %s fn=%s", nid, node["class_type"], fn_name)
        if nid not in self.instances:
            self.instances[nid] = cls()
        # V3 hidden 注入（对齐 ComfyUI 执行器）：SaveVideo 等 V3 节点经
        # cls.hidden.extra_pnginfo 取元数据——headless 无框架注入，给 None 版
        if fn_name == "EXECUTE_NORMALIZED" and getattr(cls, "hidden", None) is None:
            import types as _types
            cls.hidden = _types.SimpleNamespace(
                prompt=None, extra_pnginfo=None, unique_id=None)
        fn = getattr(self.instances[nid], fn_name)
        import torch

        _t_node = time.time()                       # 逐节点计时（自生图服务移植）
        with torch.no_grad():                       # 对齐 ComfyUI 执行语义
            out = fn(**kwargs)
        _dt_node = time.time() - _t_node
        if _dt_node > 0.5:
            print(f"[node-timing] {nid} {node['class_type']} {_dt_node:.1f}s", flush=True)
        outputs = _unwrap(out)
        self.cache[nid] = (fp, outputs)
        return outputs, outputs

    def _gather_kwargs(self, nid: str, guard: set) -> dict:
        kwargs, autogrow_num, autogrow_named = {}, {}, {}
        node = self.nodes[nid]
        # V1/V3 autogrow 分流（2026-11-28 修正）：后缀「字母/数字」判据不可靠——
        # V3 节点的子字段名照样带数字（ref_images.ref_image_0 期望 dict）。
        # plan 里 function=EXECUTE_NORMALIZED 是可靠的 V3 标志（V1 是真实函数名）。
        is_v3 = node.get("function") == "EXECUTE_NORMALIZED"
        for name, spec in node["inputs"].items():
            if "v" in spec:
                if is_v3 and "." in name:
                    # V3 点名 widget 值（DynamicCombo 子字段，如 BlockSparse 的
                    # selection.selection/selection.tau）→ 与链路输入同约定组装
                    # dict（execute 收 selection["selection"]）——2026-11-29 修复：
                    # 此前只有链路输入走 "." 分支，widget 值直达 kwargs 导致
                    # execute() got an unexpected keyword argument 'selection.selection'
                    prefix, suffix = name.split(".", 1)
                    autogrow_named.setdefault(prefix, {})[suffix] = spec["v"]
                else:
                    kwargs[name] = spec["v"]
                continue
            src, slot = spec["l"]
            if str(src) in guard:
                raise RuntimeError(f"环依赖 {nid}<-{src} ({name})")
            guard.add(str(src))
            try:
                outs = self._node_output(str(src), guard)[0]
            finally:
                guard.discard(str(src))
            val = outs[slot] if outs and slot < len(outs) else None
            if "." in name:                         # autogrow 双约定：
                prefix, suffix = name.split(".", 1)
                if is_v3:
                    # V3（io.ComfyNode）→ dict：execute 按 values.values() 消费
                    autogrow_named.setdefault(prefix, {})[suffix] = val
                else:
                    # V1 数字后缀 → list：prefix.0/prefix.1 按序收集
                    try:
                        idx = int(suffix.rsplit("_", 1)[-1])
                    except ValueError:
                        idx = None
                    if idx is None:
                        autogrow_named.setdefault(prefix, {})[suffix] = val
                    else:
                        autogrow_num.setdefault(prefix, []).append((idx, val))
            else:
                kwargs[name] = val
        for prefix, items in autogrow_num.items():
            kwargs[prefix] = [v for _, v in sorted(items)]
        for prefix, kv in autogrow_named.items():
            kwargs[prefix] = kv
        return kwargs

    def _passthrough(self, node: dict, guard: set):
        for spec in node["inputs"].values():
            if "l" in spec:
                outs = self._node_output(str(spec["l"][0]), guard)[0]
                return outs if outs else (None,)
        return (None,)

    def unload_all(self) -> None:
        import gc

        import torch

        try:
            import comfy.model_management as mm

            mm.unload_all_models()
        except Exception as exc:                        # noqa: BLE001
            log.warning("unload_all_models: %s", exc)
        gc.collect()
        with contextlib.suppress(Exception):
            torch.cuda.empty_cache()
        # 2026-11-29 用户要求「显存归还后内存也要归还」：ComfyUI 的 unload 把权重挪回
        # CPU 内存（便于热重载），且 cast/pinned host buffer 会驻留数 GB RAM。这里
        # 一并清掉（重载改走磁盘，慢几秒换内存干净）；executor 已被调用方置 None，
        # 多轮 gc 让 ModelPatcher 的 CPU 副本随之回收。
        with contextlib.suppress(Exception):
            mm.reset_cast_buffers()
        gc.collect()
        gc.collect()



def _unwrap(out):
    """统一输出：元组 / dict(result=) / io.NodeOutput（同 pyrunner executor）。"""
    if out is None:
        return (None,)
    if isinstance(out, dict):
        result = out.get("result", ())
        return tuple(result) if isinstance(result, (list, tuple)) else (result,)
    result = getattr(out, "result", None)
    if result is not None:
        return tuple(result) if isinstance(result, (list, tuple)) else (result,)
    if isinstance(out, tuple):
        return out
    return (out,)
