# -*- coding: utf-8 -*-
"""H3 Engine · 图片推理（P2）。

两个后端，同一套状态机（加载一次 + conditioning 缓存 + 跨请求常驻）：

- ``comfy``（真实）：vendor comfy 链——load_diffusion_model / load_clip(MINIMAX) /
  utils.load_torch_file → comfy.sd.VAE → tokenize → CFGGuider(1.0) → euler →
  官方精确 sigma（7 值 = pdd 6 步）→ VAE.decode。**需要 GPU**；basalt 常驻期间
  会因显存不足如实报 ``MEDIA_INSUFFICIENT_VRAM``（不硬跑）。
- ``simulate``（模拟，用户定稿"不拉 basalt 自己模拟"）：**不 import torch/comfy**，
  stdlib 生成确定性 PNG（内容 = prompt|seed|size 的 hash 派生），加载/编码用短睡眠
  模拟耗时——服务机制（状态机 / 缓存 / 循环 / timing 证明）端到端可测，
  产物如实标 ``simulated: true``。

显存纪律（用户定稿）：模型栈 RAM 常驻 + conditioning 缓存，跨请求不卸载；
真实链的权重总量（DiT 40GB + TE 27GB）> RAM+VRAM，靠 ComfyUI 流式换入换出，
"不反复卸载" = 保持引用 + 条件缓存，绝不逐请求重载。
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
import typing
import uuid
from pathlib import Path

from engine.errors import MediaError

if typing.TYPE_CHECKING:
    from engine.wf_runtime import Executor, WorkflowRuntime

# 模型默认调优 2048x2048 面积（节点 tooltip）；测试允许更小，但质量问题如实告知
MIN_SIDE = 256
CANVAS_MULTIPLE = 32


def _load_custom(kind: str):
    """读导入的自定义工作流（WB_CUSTOM_WORKFLOW_DIR 下 {kind}.json）；无 → None。"""
    if not os.environ.get("WB_CUSTOM_WORKFLOW_DIR"):
        return None
    if str(SERVICE_ROOT.parent) not in sys.path:
        sys.path.insert(0, str(SERVICE_ROOT.parent))     # h3_shared/
    from h3_shared.comfy_submit import load_custom_workflow as _load
    return _load(kind)

# plan 内静态预留的 LoadImage 参考槽位（节点 id 前缀 + 槽位数 = 官方上限 16 张）
REF_LOAD_BASE = "ref-"
REF_LOAD_SLOTS = 16


class WorkflowImageEngine:
    """vendor 模式默认后端：执行**冻结工作流图**（P2b pivot，pyrunner 方法）。

    不再手写无节点链——节点语义全部来自官方实现（vendor node 层）。模型常驻
    由执行器的指纹输出缓存机制化保证：Loader/TE 入参不变 → 缓存命中 → 不重载
    不重编码。参数注入走 plan 内的 ``bindings`` 声明式绑定表（node/field/class
    三元组，引擎逐项校验 class_type）——同一引擎跑不同模型家族的 plan：

    - ``graph_plan.json``（H3 MiniMax 精准Sigma：6 步蒸馏 + 官方精确 sigma；
      DiT 40GB，需大 RAM 窗口）
    """

    def __init__(self, *, models_root: Path | None, artifacts_dir: Path,
                 files: dict | None = None, keep_loaded: bool = True,
                 plan_path: Path | None = None, input_dir: Path | None = None,
                 extra_roots=None):
        self.models_root = Path(models_root) if models_root else None
        self.extra_roots = [Path(x) for x in (extra_roots or [])]
        self.artifacts_dir = Path(artifacts_dir)
        self.files = files or {}
        self.keep_loaded = keep_loaded
        self.plan_path = plan_path
        self.input_dir = Path(input_dir) if input_dir else \
            SERVICE_ROOT / "data" / "input"          # refs 落盘根（LoadImage 可枚举区）
        self.runtime: WorkflowRuntime | None = None
        self.executor: Executor | None = None
        self.bindings: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ---- 自举 + 绑定表校验（一次）----
    def _ensure(self) -> Executor:
        with self._lock:
            if self.executor is not None:
                return self.executor
            from engine.wf_runtime import Executor, WorkflowRuntime

            if self.models_root is None or not self.models_root.is_dir():
                raise MediaError(
                    "MEDIA_MODEL_NOT_FOUND",
                    f"models_root 无效：{self.models_root}（配置 MEDIA_MODELS_ROOT）")
            self.runtime = WorkflowRuntime(
                models_root=self.models_root,
                artifacts_dir=self.artifacts_dir,
                input_dir=self.input_dir,
                extra_roots=self.extra_roots)
            ex = Executor(self.runtime, self.plan_path)
            self.bindings = ex.plan.get("bindings") or {}
            if not self.bindings:
                raise MediaError(
                    "MEDIA_NOT_IMPLEMENTED",
                    f"plan 缺 bindings 绑定表：{self.plan_path}"
                    "（用 tools/make_*_plan.py 重新生成）")
            for name, b in self.bindings.items():
                node = ex.nodes.get(b["node"])
                if node is None or node["class_type"] != b["class"]:
                    raise MediaError(
                        "MEDIA_MODEL_INCOMPATIBLE",
                        f"绑定 {name!r} 失配：节点 {b['node']} 应为 "
                        f"{b['class']}，实际 {node and node['class_type']}")
            self.executor = ex
            return ex

    def _set(self, ex: Executor, name: str, value) -> bool:
        b = self.bindings[name]
        return ex.set_value(b["node"], b["field"], value)

    # ---- refs 分支（2026-11-28 设计定稿：官方 Edit 语义，同 plan 双模式）----
    def _cond_node(self, ex: Executor) -> str | None:
        """MiniMaxH3ImageConditioning 节点 id（autogrow images 槽位宿主）。"""
        for nid, n in ex.nodes.items():
            if n.get("class_type") == "MiniMaxH3ImageConditioning":
                return nid
        return None

    def _stage_ref(self, ref_path: str) -> str:
        """参考图 → input_dir 落盘（LoadImage 可枚举区），内容寻址幂等，返回文件名。"""
        import hashlib
        import shutil

        src = Path(ref_path)
        if not src.is_absolute() or not src.is_file():
            raise MediaError("MEDIA_VALIDATION",
                             f"参考图不可用：{ref_path}（需本机绝对路径且存在）")
        self.input_dir.mkdir(parents=True, exist_ok=True)
        name = "wfref-" + hashlib.sha1(str(src).encode("utf-8")).hexdigest()[:12] \
            + src.suffix.lower()
        dst = self.input_dir / name
        if not dst.is_file():
            shutil.copyfile(src, dst)
        return name

    def _apply_refs(self, ex: Executor, refs: list[str]) -> None:
        """注入/清除参考图槽位（MiniMaxH3ImageConditioning autogrow images_N）。

        注入顺序即官方 <Picture 1..n> 编号（image_1 起）；未用槽位一律清除——
        残留链接会让需求驱动执行把旧 LoadImage 一并求值。LoadImage 节点静态驻留
        plan（state=active 但无引用即不执行），文件名按请求 set_value。"""
        cond = self._cond_node(ex)
        if cond is None:
            if refs:
                raise MediaError("MEDIA_NOT_IMPLEMENTED",
                                 "plan 无 MiniMaxH3ImageConditioning 节点，不支持参考图")
            return
        staged = [self._stage_ref(p) for p in refs]
        for i, fname in enumerate(staged, 1):
            load_id = f"{REF_LOAD_BASE}{i}"
            if load_id not in ex.nodes:
                raise MediaError("MEDIA_VALIDATION",
                                 f"plan 参考图槽位不足：需要 {len(staged)} 张，"
                                 f"plan 只预留到 {REF_LOAD_BASE}{REF_LOAD_SLOTS}"
                                 f"（第 {i} 张无 LoadImage 节点）")
            ex.set_value(load_id, "image", fname)
            ex.set_link(cond, f"images.image_{i}", load_id, 0)
        for j in range(len(staged) + 1, REF_LOAD_SLOTS + 1):
            ex.clear_input(cond, f"images.image_{j}")

    def _plan_value(self, name: str):
        """读绑定当前值（plan 已注入的 steps/sampler 等）。"""
        b = self.bindings.get(name)
        if not b:
            return None
        spec = self.executor.nodes[b["node"]]["inputs"].get(b["field"])
        return spec.get("v") if spec and "v" in spec else None

    def generate(self, *, prompt: str, width: int, height: int, seed: int,
                 steps: int | None = None, cfg: float | None = None,
                 negative: str | None = None, refs: list[str] | None = None,
                 lora: str | None = None,
                 lora_strength: float | None = None) -> dict:
        _validate_canvas(width, height)
        # 导入自定义工作流优先（2026-11-30「工作流导入入口」）：comfyapi 模式且
        # 用户已导入 image 工作流 → 不编译、不装载本地模型，只填输入占位符投给 CF。
        if os.environ.get("WB_EXEC_MODE") == "comfyapi" \
                and _load_custom("image") is not None:
            return self._custom_workflow_generate(prompt=prompt, width=int(width),
                                                  height=int(height), seed=int(seed),
                                                  negative=negative, refs=refs or [])
        ex = self._ensure()
        t0 = time.time()
        # 参数注入（同值幂等——不弹缓存，模型栈与 conditioning 稳定常驻）
        self._set(ex, "prompt", prompt)
        self._set(ex, "width", int(width))
        self._set(ex, "height", int(height))
        self._set(ex, "seed", int(seed))
        refs = refs or []
        self._apply_refs(ex, refs)                  # 空 refs = 纯文生图（清槽位）
        if negative is not None and "negative" in self.bindings:
            self._set(ex, "negative", negative)
        if steps is not None and "steps" in self.bindings:
            self._set(ex, "steps", int(steps))
        if cfg is not None and "cfg" in self.bindings:
            self._set(ex, "cfg", float(cfg))
        if self.files.get("diffusion") and "unet_name" in self.bindings:
            self._set(ex, "unet_name", self.files["diffusion"])
        if self.files.get("text_encoder") and "clip_name" in self.bindings:
            self._set(ex, "clip_name", self.files["text_encoder"])
        if self.files.get("vae") and "vae_name" in self.bindings:
            self._set(ex, "vae_name", self.files["vae"])
        # LoRA（2026-11-30 用户定案）：model_files.lora 默认启用（strength 1.0）；
        # 请求级覆盖：lora=""→改名（不回默认），lora_strength=0→关闭（图回退无 LoRA）。
        eff_lora = lora if lora is not None else self.files.get("lora")
        if eff_lora and "lora_name" in self.bindings:
            self._set(ex, "lora_name", str(eff_lora))
            if "lora_strength" in self.bindings:
                st = lora_strength if lora_strength is not None \
                    else (self.files.get("lora_strength") or 1.0)
                self._set(ex, "lora_strength", float(st))
        prefix = f"art-{uuid.uuid4().hex[:12]}"
        self._set(ex, "save_prefix", prefix)

        # 执行后端切换（2026-11-30「CF API 交互模式」）：WB_EXEC_MODE=comfyapi 时
        # 不跑本地 vendor——同一张编译图提交给用户自己的 ComfyUI（原生 API）执行。
        if os.environ.get("WB_EXEC_MODE") == "comfyapi":
            return self._external_generate(ex, prefix, t0, len(refs or []),
                                           str(os.environ.get("WB_EXEC_URL") or ""))

        ex.run()                                        # 需求驱动：SaveImage 落盘
        produced = sorted(self.artifacts_dir.glob(f"{prefix}_[0-9]*.png"))
        if not produced:
            raise MediaError("MEDIA_OUTPUT_MISSING",
                             f"SaveImage 未产出 {prefix}_*.png（执行器跑完但无文件）")
        png = produced[0].read_bytes()
        if not self.keep_loaded:
            ex.unload_all()
        # steps/sampler 如实读 plan：绑定值优先，H3 图回退到 ManualSigmas/KSamplerSelect
        steps_out = self._plan_value("steps")
        if steps_out is None:
            sig = next((n["inputs"].get("sigmas", {}).get("v")
                        for n in ex.nodes.values()
                        if n["class_type"] == "ManualSigmas"), None)
            steps_out = max(1, len([s for s in str(sig).split(",")
                                    if s.strip()]) - 1) if sig else 6
        sampler = self._plan_value("sampler_name")
        if sampler is None:
            sampler = next((n["inputs"].get("sampler_name", {}).get("v")
                            for n in ex.nodes.values()
                            if n["class_type"] == "KSamplerSelect"), "euler")
        return {
            "png": png,
            "timing": {
                "load_s": self.runtime.bootstrap_s,
                "te_encode_s": None,        # conditioning 在官方节点内，不单独计时（如实）
                "sample_decode_s": round(time.time() - t0, 1),
                "node_cache_hits": ex.cache_hits,
                "conditioning_cache": ex.cache_hits > 0,
            },
            "canvas": f"{width}x{height}",
            "steps": int(steps_out),
            "sampler": sampler,
            "refs": len(refs),               # 本次注入的参考图张数（Edit 模式遥测）
            "simulated": False,
        }


    def _external_generate(self, ex: Executor, prefix: str, t0: float,
                           n_refs: int, ext_url: str) -> dict:
        """CF API 交互模式：编译图提交用户自己的 ComfyUI 执行并取回产物。

        编译语义与本地执行完全一致（同一套 set_value/_apply_refs 产物），仅执行
        后端不同；refs 已被 _stage_ref 落在 input_dir，逐个上传后 LoadImage 文件名
        保持一致（wfref-* 内容寻址名幂等，overwrite=true）。"""
        import time as _t
        from engine.errors import MediaError
        try:
            sys.path.insert(0, str(SERVICE_ROOT.parent))          # h3_shared/
            from h3_shared.comfy_submit import (ComfyUIExecutor, ComfySubmitError,
                                                nodes_to_api)
        except Exception as e:                     # noqa: BLE001
            raise MediaError("MEDIA_SERVICE_DOWN", f"comfy_submit 加载失败：{e}")
        if not ext_url:
            raise MediaError("MEDIA_VALIDATION", "WB_EXEC_URL 未设置（ComfyUI 地址）")
        exx = ComfyUIExecutor(ext_url, timeout_s=3600.0)
        try:
            # 1) staged 参考图上传（LoadImage 槽位文件名不变）
            for nid, node in ex.nodes.items():
                if node.get("class_type") == "LoadImage":
                    spec = node["inputs"].get("image")
                    name = str((spec or {}).get("v") or "")
                    if not name:
                        continue
                    local = self.input_dir / name
                    if not local.is_file():
                        local = SERVICE_ROOT / "data" / "input_staging" / name
                    if local.is_file():
                        up = exx.upload_ref(local)
                        if up != name:
                            ex.set_value(nid, "image", up)
            # 2) 图转换（save_prefix 绑定的输出节点为根剪枝）+ 提交
            save_nid = str(self.bindings["save_prefix"]["node"])
            api_graph = nodes_to_api(ex.nodes, save_nid)
            outputs = exx.submit_and_wait(api_graph)
            _nid, item = exx.pick_output(outputs, prefer_class="SaveImage")
            png = exx.fetch_bytes(item)
        except ComfySubmitError as e:
            raise MediaError(e.code, str(e))

        # steps/sampler 遥测：与本地路径同源（plan 绑定值优先 → 图内节点兜底）
        steps_out = self._plan_value("steps")
        if steps_out is None:
            sig = next((n["inputs"].get("sigmas", {}).get("v")
                        for n in ex.nodes.values()
                        if n["class_type"] == "ManualSigmas"), None)
            steps_out = max(1, len([s for s in str(sig).split(",")
                                    if s.strip()]) - 1) if sig else 6
        sampler = self._plan_value("sampler_name")
        if sampler is None:
            sampler = next((n["inputs"].get("sampler_name", {}).get("v")
                            for n in ex.nodes.values()
                            if n["class_type"] == "KSamplerSelect"), "euler")
        return {
            "png": png,
            "timing": {
                "load_s": self.runtime.bootstrap_s,
                "te_encode_s": None,
                "sample_decode_s": round(_t.time() - t0, 1),
                "node_cache_hits": ex.cache_hits,
                "conditioning_cache": ex.cache_hits > 0,
            },
            "canvas": next((f"{n['inputs']['width']['v']}x{n['inputs']['height']['v']}"
                            for n in ex.nodes.values()
                            if n["class_type"] == "MiniMaxH3ImageConditioning"
                            and "width" in n.get("inputs", {})
                            and "v" in n["inputs"].get("width", {})),
                           ""),
            "steps": int(steps_out),
            "sampler": sampler,
            "refs": n_refs,
            "simulated": False,
            "external": ext_url,
        }

    def _custom_workflow_generate(self, *, prompt: str, width: int, height: int,
                                  seed: int, negative: str | None,
                                  refs: list[str]) -> dict:
        """导入工作流路径（2026-11-30「工作流导入入口」）：不编译不装载本地模型，
        参考图直接上传 → 占位符渲染 → 提交用户工作流 → 取回产物。

        与编译路径产物契约同构（png/timing/canvas/...）——imgqueue 零改动。"""
        import time as _t
        doc = _load_custom("image")
        if doc is None:
            raise MediaError("MEDIA_VALIDATION", "自定义工作流缺失（导入文件被删除？）")
        ext_url = str(os.environ.get("WB_EXEC_URL") or "")
        if not ext_url:
            raise MediaError("MEDIA_VALIDATION", "WB_EXEC_URL 未设置（ComfyUI 地址）")
        from h3_shared.comfy_submit import (ComfyUIExecutor, ComfySubmitError,
                                            render_custom_workflow)
        t0 = _t.time()
        exx = ComfyUIExecutor(ext_url, timeout_s=3600.0)
        try:
            ref_names = [exx.upload_ref(Path(p)) for p in refs]   # 内容寻址名幂等
            graph = render_custom_workflow(doc, prompt=prompt, negative=negative,
                                           seed=seed, width=width, height=height,
                                           seconds=None, ref_names=ref_names)
            outputs = exx.submit_and_wait(graph)
            _nid, item = exx.pick_output(outputs, prefer_class="SaveImage")
            png = exx.fetch_bytes(item)
        except ComfySubmitError as e:
            raise MediaError(e.code, str(e))
        return {
            "png": png,
            "timing": {
                "load_s": 0.0,              # 自定义路径不装载本地模型（模型在用户 CF 侧）
                "te_encode_s": None,
                "sample_decode_s": round(_t.time() - t0, 1),
                "node_cache_hits": 0,
                "conditioning_cache": False,
            },
            "canvas": f"{width}x{height}",
            "steps": None,                  # 用户工作流的采样参数不回读（诚实缺省）
            "sampler": "custom-workflow",
            "refs": len(refs),
            "simulated": False,
            "external": ext_url,
            "custom": True,                 # 遥测标记：本次走的是导入工作流
        }

    def unload(self) -> None:
        """空闲自动卸载（2026-11-28）：整模型释放显存 + 自举状态复位。

        下次 generate → _ensure 重新构造 Executor/重新接驳（首张较慢，换来显存归还）。"""
        with self._lock:
            if self.executor is None:
                return
            try:
                self.executor.unload_all()
            finally:
                self.executor = None
                self.bindings = {}
                self.active_outputs = []


def _validate_canvas(width: int, height: int) -> None:
    for name, v in (("width", width), ("height", height)):
        if not isinstance(v, int) or v < MIN_SIDE or v > 8192 or v % CANVAS_MULTIPLE:
            raise MediaError(
                "MEDIA_VALIDATION",
                f"{name}={v} 非法：{MIN_SIDE}~8192 且为 {CANVAS_MULTIPLE} 的倍数")



SERVICE_ROOT = Path(__file__).resolve().parents[1]


class _SimulateProvider:
    """simulate 模式提供者：不加载任何模型，直接回 assets/sample.png。

    P4 代码审查定稿：早期手写链 ImageEngine（comfy 后端 + 手工 PNG 编码）已随
    冻结图执行器 pivot 退役——模拟语义只需要「诚实标注的固定产物」，
    真实语义以 vendor 模式（WorkflowImageEngine）为准。"""

    def __init__(self):
        self.sample = SERVICE_ROOT / "assets" / "sample.png"
        if not self.sample.is_file():
            raise MediaError("MEDIA_MODEL_NOT_FOUND",
                             f"simulate 样张缺失：{self.sample}")

    def generate(self, *, prompt: str, width: int, height: int, seed: int,
                 refs: list[str] | None = None) -> dict:
        _validate_canvas(width, height)
        if refs:
            for p in refs:                   # simulate 也诚实校验：坏 ref 不静默忽略
                if not Path(p).is_absolute() or not Path(p).is_file():
                    raise MediaError("MEDIA_VALIDATION", f"参考图不可用：{p}")
        return {
            "png": self.sample.read_bytes(),
            "timing": {"load_s": 0.0, "te_encode_s": 0.0, "sample_decode_s": 0.0,
                       "conditioning_cache": False},
            "canvas": f"{width}x{height}",
            "steps": 6,                              # H3 官方 6 步蒸馏口径（语义标注）
            "sampler": "euler",
            "refs": len(refs or []),
            "simulated": True,                       # 如实标注：非真实推理
        }
