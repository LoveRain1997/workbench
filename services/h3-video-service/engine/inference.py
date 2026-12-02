# -*- coding: utf-8 -*-
"""H3 Engine · 视频推理（P3：冻结工作流图执行——pyrunner 方法）。

执行 **H3 官方长视频**工作流图（plan = ``engine/graph_plan.json``，绑定面
注入：prompt / 时长秒（17n+5 帧公式）/ 双段 seed / 分支开关 / 模型文件）。

- 节点语义全部来自官方实现 + vendor_plugins 快照（kjnodes/VHS）；
- 模型常驻由执行器指纹输出缓存机制化保证（Loader/TE 入参不变 → 缓存命中）；
- ``active_outputs``（plan 元数据）：多输出图聚焦驱动（4 输出只跑配置的）。

显存纪律（用户定稿）：模型栈 RAM 常驻 + conditioning 缓存，跨请求不卸载；
视频权重（hybrid int8 21.3GB + TE 25.3GB + 双 VAE 5.8GB）顺序装载，
ComfyUI 流式换入换出。
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import threading
import time
import typing
import uuid
from pathlib import Path

from engine.errors import MediaError

if typing.TYPE_CHECKING:
    from engine.wf_runtime import Executor, WorkflowRuntime

SERVICE_ROOT = Path(__file__).resolve().parents[1]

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
MAX_DURATION_S = 20                      # 官方长视频口径上限（诚实拒绝更长）

# 中性比例 → 官方 ResolutionSelector 枚举串（vendor/comfy_extras/nodes_resolution.py AspectRatio）
_OFFICIAL_ASPECT = {
    "1:1": "1:1 (Square)",
    "2:3": "2:3 (Portrait Photo)",
    "3:2": "3:2 (Photo)",
    "3:4": "3:4 (Portrait Standard)",
    "4:3": "4:3 (Standard)",
    "9:16": "9:16 (Portrait Widescreen)",
    "16:9": "16:9 (Widescreen)",
    "21:9": "21:9 (Ultrawide)",
}


def _official_aspect(ratio: str) -> str:
    """中性 "9:16" → 官方枚举串；已是官方串原样返回；未知值报验证错误（不静默）。"""
    if ratio in _OFFICIAL_ASPECT.values():
        return ratio
    hit = _OFFICIAL_ASPECT.get(ratio.strip())
    if hit:
        return hit
    raise MediaError("MEDIA_VALIDATION",
                     f"aspect_ratio={ratio!r} 不受支持——官方枚举：{sorted(_OFFICIAL_ASPECT)}")


def _validate_canvas(width: int, height: int) -> None:
    for name, v in (("width", width), ("height", height)):
        if not isinstance(v, int) or v < MIN_SIDE or v > 8192 or v % CANVAS_MULTIPLE:
            raise MediaError(
                "MEDIA_VALIDATION",
                f"{name}={v} 非法：{MIN_SIDE}~8192 且为 {CANVAS_MULTIPLE} 的倍数")


class WorkflowVideoEngine:
    """vendor 模式后端：执行冻结的 H3 官方长视频图。绑定面走 plan bindings。"""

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
        self.input_dir = Path(input_dir) if input_dir else None
        self.runtime: WorkflowRuntime | None = None
        self.executor: Executor | None = None
        self.bindings: dict[str, dict] = {}
        self.active_outputs: list[str] = []
        self.plan_meta: dict = {}             # plan 顶层扩展元数据（continuation 分支声明等）
        self._staged_loaders: set = set()     # 已成功接驳的 loader 节点 id
        self._missing_loaders: set = set()    # LoadImage 引用文件缺失的节点 id（Ref2VA 参考图槽）
        self._lock = threading.Lock()

    # ---- 输入资产接驳（PyAV/ffmpeg 在 Windows 对非 ASCII 路径报 EINVAL 22）----
    def _stage_inputs(self, ex: Executor) -> Path:
        """把 plan 引用的 LoadImage/LoadAudio/VHS_LoadVideo 资产复制到
        ASCII 名 staging 目录，并 set_value 改指——staging 即引擎 input 根。"""
        import hashlib
        import shutil

        staging = SERVICE_ROOT / "data" / "input_staging"
        staging.mkdir(parents=True, exist_ok=True)
        loader_fields = {"LoadImage": "image", "LoadAudio": "audio",
                         "VHS_LoadVideo": "video"}
        staged = 0
        for nid, node in ex.nodes.items():
            field = loader_fields.get(node["class_type"])
            if field is None:
                continue
            spec = node["inputs"].get(field)
            if not spec or "v" not in spec:
                continue
            name = str(spec["v"])
            src = self.input_dir / name if (self.input_dir and name) else None
            if src is None or not src.is_file():
                # LoadImage 引用的文件在 input_root 不存在 → 记为缺失槽位（generate 时
                # 要么被请求级 refs 覆盖，要么诚实报错——放任执行会撞 PyAV 非 ASCII EINVAL）
                # （2026-11-29 修复：此注册必须在循环内——曾误缩进到循环外，
                #  导致 _missing_loaders 恒空：refs 接驳覆盖 0 槽位 + 缺 refs 不报错）
                if node["class_type"] == "LoadImage":
                    # 续接分支的首帧 loader 不算缺失槽（仅续接请求时注入源，
                    # 直接生成请求不该被它拦下——2026-11-29 Continuity-Aware）
                    _cont_loader = str(((self.plan_meta or {}).get("continuation") or {})
                                       .get("first_frame_loader") or "")
                    if _cont_loader and str(nid) != _cont_loader:
                        self._missing_loaders.add(nid)
                    elif not _cont_loader:
                        self._missing_loaders.add(nid)
                continue
            # 全量接驳（staging 是引擎唯一 input 根；非 ASCII 名一并规避
            # PyAV/ffmpeg 的 Windows EINVAL）
            safe = hashlib.sha1(name.encode("utf-8")).hexdigest()[:12] \
                + (src.suffix.lower() or ".bin")
            dst = staging / safe
            if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                shutil.copyfile(src, dst)
            ex.set_value(nid, field, safe)
            staged += 1
            self._staged_loaders.add(nid)
        if staged:
            log_staged = f"input 资产接驳：{staged} 项 → {staging.name}"
            print(log_staged, flush=True)
        return staging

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
                extra_roots=self.extra_roots)
            ex = Executor(self.runtime, self.plan_path)
            # staging 先接驳（非 ASCII 文件名规避），再注册为 input 根
            staging = self._stage_inputs(ex)
            self.runtime.input_dir = staging
            import folder_paths as fp

            fp.set_input_directory(str(staging))
            ex = Executor(self.runtime, self.plan_path)
            # ★ 第二个 Executor 从盘重读了 plan（原始中文值）——必须重新接驳，
            #   否则 set_value 落在被丢弃的第一份上（2026-11-28 LoadImage EINVAL 根因）
            self.plan_meta = {k: v for k, v in (ex.plan or {}).items()
                              if k not in ("nodes", "bindings", "model_files", "active_outputs")}
            self._stage_inputs(ex)
            self.bindings = ex.plan.get("bindings") or {}
            if not self.bindings:
                raise MediaError(
                    "MEDIA_NOT_IMPLEMENTED",
                    f"plan 缺 bindings 绑定表：{self.plan_path}"
                    "（重新生成 plan 并注入 bindings）")
            for name, b in self.bindings.items():
                node = ex.nodes.get(b["node"])
                if node is None or node["class_type"] != b["class"]:
                    raise MediaError(
                        "MEDIA_MODEL_INCOMPATIBLE",
                        f"绑定 {name!r} 失配：节点 {b['node']} 应为 "
                        f"{b['class']}，实际 {node and node['class_type']}")
            self.active_outputs = ex.plan.get("active_outputs") or []
            self.executor = ex
            return ex

    def _set(self, ex: Executor, name: str, value) -> bool:
        b = self.bindings.get(name)
        if not b:                                   # 缺绑定（公司版 plan 无 seed_b/switch 等）→ 跳过
            return False
        return ex.set_value(b["node"], b["field"], value)

    # ---- 生成 ----
    def _ascii_guard(self, ex: Executor) -> None:
        """最后防线（2026-11-28）：执行前扫描全部 loader 槽位——最终值含非 ASCII
        字符的一律复制为 ASCII 哈希名再 set_value；解析不了现存文件 → 诚实报错。

        为什么需要第三道：plan 烘焙中文名（如 Ref2VA 参考图）在 stage/refs 两道
        防线的某些执行时序下（缓存 executor / refs 为空 / 历史残留）仍可能抵达
        引擎——PyAV 在 Windows 对非 ASCII 路径一律 EINVAL，必须物理根除。"""
        import hashlib as _h
        import shutil as _sh
        staging = SERVICE_ROOT / "data" / "input_staging"
        staging.mkdir(parents=True, exist_ok=True)
        loader_fields = {"LoadImage": "image", "LoadAudio": "audio",
                         "VHS_LoadVideo": "video"}
        for nid, node in ex.nodes.items():
            field = loader_fields.get(node["class_type"])
            if field is None or node.get("state") == "bypass":
                continue
            spec = node["inputs"].get(field)
            if not spec or "v" not in spec:
                continue
            val = str(spec["v"] or "")
            if not val or all(ord(c) < 128 for c in val):
                continue                          # 纯 ASCII：直接放行
            cand = [Path(val),
                    (self.input_dir / val) if self.input_dir else None,
                    staging / Path(val).name]
            src = next((x for x in cand if x and x.is_file()), None)
            if src is None:
                raise MediaError(
                    "MEDIA_INPUT_MISSING",
                    f"节点 {nid}（{node['class_type']}）引用 {val!r} 无现存文件"
                    "——先生成该段关键帧/补参考图后重试（非 ASCII 名拒绝直通引擎）")
            safe = "wfref-" + _h.sha1(val.encode("utf-8")).hexdigest()[:12] + src.suffix.lower()
            dst = staging / safe
            if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                _sh.copyfile(src, dst)
            ex.set_value(nid, field, safe)

    def _sever_unresolvable_media_slots(self, ex: Executor) -> None:
        """直连模式裁剪（2026-11-29 根治 'SEG01_0000-0005.mp4 could not be loaded with cv'）：
        官方长视频冻结图烘了链式锚点视频槽（VHS_LoadVideo SEG01_*）与参考音频槽
        （LoadAudio）。直连模式下这些源文件不存在——放任执行必炸（VHS 'could not
        be loaded with cv' / LoadAudio 文件缺失）。而官方节点里 ref_videos /
        ref_video_audios / ref_audios 全是 optional（Autogrow min=0）——本请求解析
        不到源文件的槽位：摘除消费方对应的 optional 输入链接 + loader 标记 bypass
        （images-only Ref2VA，诚实降级）。LoadImage 不在此列（走 refs/_missing_loaders）。"""
        loader_fields = {"VHS_LoadVideo": "video", "LoadAudio": "audio"}
        dead = set()
        for nid, node in ex.nodes.items():
            field = loader_fields.get(node["class_type"])
            if field is None or node.get("state") == "bypass":
                continue
            spec = node["inputs"].get(field)
            if not spec or "v" not in spec:
                continue
            name = str(spec["v"] or "")
            if not name:
                continue
            cand = [(self.input_dir / name) if self.input_dir else None,
                    SERVICE_ROOT / "data" / "input_staging" / Path(name).name]
            if any(x is not None and x.is_file() for x in cand):
                continue
            dead.add(nid)
        if not dead:
            return
        severed = 0
        for nid, node in ex.nodes.items():
            for key in list(node["inputs"].keys()):
                spec = node["inputs"][key]
                if not isinstance(spec, dict) or not spec.get("l"):
                    continue
                src = spec["l"][0]
                if src is not None and str(src) in dead:
                    del node["inputs"][key]
                    severed += 1
        for nid in dead:
            ex.nodes[nid]["state"] = "bypass"
        print(f"无源媒体槽位裁剪：{sorted(dead)} → 摘除 {severed} 条消费链接"
              "（optional 输入，images-only Ref2VA）", flush=True)

    def _ordered_missing_image_slots(self, ex: Executor) -> list:
        """缺失 LoadImage 槽位按消费方 ``ref_images.ref_image_N`` 槽位序排序。

        官方 Ref2VA 支持 1..N 个独立参考图槽（公司版本 9 槽）——多参考图必须
        按槽位序对位注入（关键帧→场景→人物），不能塞 set 迭代序。"""
        ids = list(self._missing_loaders)
        if len(ids) <= 1:
            return ids
        def slot_of(nid) -> int:
            best = None
            for _nid, node in ex.nodes.items():
                for key, spec in node.get("inputs", {}).items():
                    if isinstance(spec, dict) and spec.get("l") \
                            and str(spec["l"][0]) == str(nid):
                        m = re.search(r"ref_image_(\d+)", key)
                        if m:
                            v = int(m.group(1))
                            best = v if best is None else min(best, v)
            return 999 if best is None else best
        return sorted(ids, key=slot_of)

    def _apply_refs(self, ex: Executor, refs: list[str]) -> str:
        """请求级参考图接驳（镜像图片服务 wfref 机制，2026-11-28）：

        绝对路径 → 拷进 staging（ASCII 哈希名，规避 PyAV 非 ASCII EINVAL）→
        **按槽位序对位注入**（refs[0]=场景锚点 → ref_image_0，人物/风格/关键帧
        依序填后续槽）。**允许空槽**（2026-11-29 用户定案：不要把参数填满——
        槽位多于 refs 时剩余槽摘除消费链接，不用首张兜底虚构）。返回首个接驳名。"""
        import shutil
        staging = SERVICE_ROOT / "data" / "input_staging"
        staging.mkdir(parents=True, exist_ok=True)
        staged_name = None
        slots = self._ordered_missing_image_slots(ex)
        names = []
        for ref_path in (refs or [])[:8]:
            src = Path(ref_path)
            if not src.is_absolute() or not src.is_file():
                continue
            name = "wfref-" + hashlib.sha1(str(src).encode("utf-8")).hexdigest()[:12] \
                + src.suffix.lower()
            dst = staging / name
            if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                shutil.copyfile(src, dst)
            names.append(name)
        if not names:
            return ""
        staged_name = names[0]
        filled, empty = [], []
        for i, nid in enumerate(slots):
            (filled if i < len(names) else empty).append(nid)
        for i, nid in enumerate(filled):
            ex.set_value(nid, "image", names[i])
        self._missing_loaders.clear()
        # 空槽摘除：消费方的 ref_images.ref_image_N 链接删掉（optional Autogrow，
        # 少图合法）+ loader 标记 bypass（ascii_guard 跳过；无消费者本就不会执行）
        if empty:
            dead = set(empty)
            severed = 0
            for _nid, node in ex.nodes.items():
                for key in list(node["inputs"].keys()):
                    spec = node["inputs"][key]
                    if isinstance(spec, dict) and spec.get("l") \
                            and str(spec["l"][0]) in dead:
                        del node["inputs"][key]
                        severed += 1
            for nid in empty:
                ex.nodes[nid]["state"] = "bypass"
            print(f"Ref2VA 空槽摘除：{sorted(empty)} → 摘除 {severed} 条消费链接"
                  "（允许空槽，不虚构参数）", flush=True)
        print(f"Ref2VA 参考图接驳：{len(names)} 张 → {len(filled)}/{len(slots)} 个槽位"
              f"（槽位序：{slots}；声明序=提示词 Picture 1..N）", flush=True)
        return staged_name

    def _apply_first_frame(self, ex: Executor, first_frame: str) -> str:
        """续接接驳（Continuity-Aware 2026-11-29，参考 Director 插件 fl2v 模式）：

        上段尾帧 → staging（ASCII 哈希名）→ 注入 first_frame LoadImage（plan 内
        continuation.first_frame_loader）→ **消费链切换**：node6(r2v) 的
        conditioning/latent 消费者整体改挂 fl2v 节点，参考槽旁路（H3 原生
        r2v 与 fl2v 二选一——Director 同款裁决：refs 在场时首帧被丢弃，
        所以续接段=纯 fl2v，尾帧自身已含人物场景，延续语义完整）。
        返回 staged 名。"""
        import shutil
        src = Path(first_frame)
        if not src.is_absolute() or not src.is_file():
            raise MediaError("MEDIA_VALIDATION",
                             f"first_frame 不可用（需本机绝对路径且文件存在）：{first_frame}")
        cont = self.plan_meta.get("continuation") or {}
        fl2v_nid, loader_nid, ref_nid = (cont.get("fl2v_node"), cont.get("first_frame_loader"),
                                         cont.get("ref_node"))
        if not (fl2v_nid and loader_nid and fl2v_nid in ex.nodes and loader_nid in ex.nodes):
            raise MediaError("MEDIA_NOT_IMPLEMENTED",
                             "当前 plan 没有 continuation 分支（fl2v 节点）——该 plan 不支持续接请求")
        staging = SERVICE_ROOT / "data" / "input_staging"
        staging.mkdir(parents=True, exist_ok=True)
        name = "ffref-" + hashlib.sha1(str(src).encode("utf-8")).hexdigest()[:12] \
            + (src.suffix.lower() or ".png")
        dst = staging / name
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dst)
        ex.set_value(loader_nid, "image", name)
        self._missing_loaders.discard(loader_nid)
        # 消费链切换（首切记录原链接，恢复用）：
        if not hasattr(self, "_cont_saved_links"):
            self._cont_saved_links = {}
        for _nid, node in ex.nodes.items():
            for key, spec in node["inputs"].items():
                if isinstance(spec, dict) and spec.get("l") and str(spec["l"][0]) == str(ref_nid):
                    if (_nid, key) not in self._cont_saved_links:
                        self._cont_saved_links[(_nid, key)] = list(spec["l"])
                    spec["l"] = [int(fl2v_nid), int(spec["l"][1])]
        for nid in ([ref_nid] + [s for s in (cont.get("ref_slots") or []) if s in ex.nodes]):
            ex.nodes[str(nid)]["state"] = "bypass"
        ex.nodes[str(loader_nid)]["state"] = "active"
        self._missing_loaders.clear()
        print(f"续接模式：first_frame={name} → 消费链 {ref_nid}→{fl2v_nid}，"
              f"参考槽旁路（fl2v 纯首帧续接，不带参考图）", flush=True)
        return name

    def _restore_reference_branch(self, ex: Executor) -> None:
        """恢复 r2v 主分支（非续接请求的幂等回位）。"""
        cont = self.plan_meta.get("continuation") or {}
        ref_nid = cont.get("ref_node")
        saved = getattr(self, "_cont_saved_links", None)
        if saved:
            for (_nid, key), orig in saved.items():
                node = ex.nodes.get(_nid)
                if node and key in node["inputs"]:
                    node["inputs"][key]["l"] = list(orig)
            self._cont_saved_links = {}
        if ref_nid and str(ref_nid) in ex.nodes:
            ex.nodes[str(ref_nid)]["state"] = "active"
        for s in (cont.get("ref_slots") or []):
            if str(s) in ex.nodes:
                ex.nodes[str(s)]["state"] = "active"

    def generate(self, *, prompt: str, duration_s: float, seed: int,
                 width: int = 512, height: int = 512,
                 switch: bool = True,
                 aspect_ratio: str | None = None,
                 megapixels: float | None = None,
                 refs: list[str] | None = None,
                 first_frame: str | None = None,
                 workflow: str | None = None) -> dict:
        _validate_canvas(width, height)
        if not isinstance(duration_s, (int, float)) \
                or not 0.4 < float(duration_s) <= MAX_DURATION_S:
            raise MediaError("MEDIA_VALIDATION",
                             f"duration_s={duration_s} 非法：(0.4, {MAX_DURATION_S}]")
        # 工作流档案路由（2026-12-01「多工作流切换」）：请求级 workflow 显式选择。
        #   - "custom"  → 导入的自定义工作流（极速视频 DWD·全能参考）：占位符渲染
        #     投外置 CF，refs 场景→人物→风格 → {{IMAGE1..9}} → Ref2VA ref_image 槽位
        #     （按需槽位：refs 有几张连几张）；**链式续接（first_frame）回落 builtin**
        #     ——尾帧几何锚定是 fl2v 语义，Ref2VA 不认识；
        #   - "builtin" → 官方长视频冻结图（comfyapi→编译图投外置 CF；managed→本地
        #     vendor），绝不走自定义路径（与旧自动行为的关键区别）；
        #   - None      → 兼容旧自动行为：comfyapi + 已导入 + 非续接 → 自定义。
        wf = str(workflow or "").strip().lower()
        if wf not in ("", "custom", "builtin", "plan", "official"):
            raise MediaError("MEDIA_VALIDATION",
                             f"workflow={workflow!r} 非法（custom / builtin）")
        if wf == "custom" and first_frame:
            wf = "builtin"          # 续接请求回落官方长视频（fl2v 尾帧锚定分支）
        if wf in ("custom", "builtin", "plan", "official") or not first_frame:
            _custom_exists = _load_custom("video") is not None
            _comfyapi = os.environ.get("WB_EXEC_MODE") == "comfyapi"
            if wf == "custom":
                if not _custom_exists:
                    raise MediaError("MEDIA_VALIDATION",
                                     "工作流档案=极速视频（自定义导入），但导入文件不存在"
                                     "——请在设置页重新导入")
                return self._custom_workflow_generate(
                    prompt=prompt, duration_s=float(duration_s),
                    width=int(width), height=int(height),
                    seed=int(seed), refs=refs or [])
            if not wf and _comfyapi and _custom_exists and not first_frame:
                return self._custom_workflow_generate(
                    prompt=prompt, duration_s=float(duration_s),
                    width=int(width), height=int(height),
                    seed=int(seed), refs=refs or [])
        # —— builtin / 兼容旧自动路径：冻结图分支 ——
        ex = self._ensure()
        t0 = time.time()
        # 分支路由（2026-11-29 Continuity-Aware）：first_frame 在场 = fl2v 续接分支
        # （refs 二选一——H3 原生约束）；否则恢复/保持 r2v 参考分支。
        if first_frame:
            self._apply_first_frame(ex, first_frame)
        else:
            self._restore_reference_branch(ex)
            # Ref2VA 参考图槽位：请求级 refs 覆盖缺失槽；无 refs 且槽位缺失 = 诚实失败
            # （放任执行会撞 PyAV 非 ASCII 路径 EINVAL——plan 烘焙名已不在 input_root）
            if refs:
                if not self._apply_refs(ex, refs):
                    raise MediaError("MEDIA_VALIDATION",
                                     "refs 均不可用（需本机绝对路径且文件存在）——"
                                     "Ref2VA 基线分支需要参考图（关键帧/场景/人物设定图）")
            elif self._missing_loaders:
                raise MediaError("MEDIA_INPUT_MISSING",
                                 "plan 的 Ref2VA 参考图槽位缺源文件（烘焙名已不在 input_root）"
                                 "——请求未带 refs：先生成该段关键帧，或补参考图后重试")
        self._ascii_guard(ex)                 # 最后防线：非 ASCII 槽位物理根除
        self._sever_unresolvable_media_slots(ex)   # 无源 VHS/Audio 槽位摘除（optional，直连降级）
        # 参数注入（同值幂等——不弹缓存，模型栈与 conditioning 稳定常驻）
        self._set(ex, "prompt", str(prompt))
        self._set(ex, "duration_s", float(duration_s))   # 帧数公式：17n+5 对齐
        self._set(ex, "seed_a", int(seed))
        if "seed_b" in self.bindings:                    # 官方图双段异 seed（turbo plan 有、公司版单噪声无）
            self._set(ex, "seed_b", int(seed) + 1)
        if "switch" in self.bindings:
            self._set(ex, "switch", bool(switch))
        # 分辨率（2026-11-28 UI 直达）：ResolutionSelector 按官方枚举编译宽高——
        # aspect_ratio 传中性 "9:16" 由这里映射官方枚举串；缺省保持 plan 默认。
        if aspect_ratio and "aspect_ratio" in self.bindings:
            self._set(ex, "aspect_ratio", _official_aspect(str(aspect_ratio)))
        if megapixels is not None and "megapixels_v" in self.bindings:
            mp = min(max(float(megapixels), 0.1), 16.0)
            self._set(ex, "megapixels_v", mp)
        if self.files.get("diffusion"):
            self._set(ex, "unet_name", self.files["diffusion"])
        if self.files.get("text_encoder"):
            self._set(ex, "clip_name", self.files["text_encoder"])
        if self.files.get("vae"):
            self._set(ex, "vae_name", self.files["vae"])
        if self.files.get("audio_vae") and "audio_vae_name" in self.bindings:
            self._set(ex, "audio_vae_name", self.files["audio_vae"])
        prefix = f"art-{uuid.uuid4().hex[:12]}"
        if "save_prefix" in self.bindings:
            self._set(ex, "save_prefix", prefix)

        # 执行后端切换（2026-11-30「CF API 交互模式」）：同一张编译图提交用户
        # 自己的 ComfyUI（原生 API）执行——staging 媒体逐个上传，文件名不变。
        if os.environ.get("WB_EXEC_MODE") == "comfyapi":
            return self._external_generate(
                ex, prefix, t0, duration_s,
                str(os.environ.get("WB_EXEC_URL") or ""),
                first_frame=bool(first_frame))

        ex.run(only_outputs=self.active_outputs or None)  # 需求驱动 + 聚焦输出
        produced = []
        for pattern in (f"{prefix}_[0-9]*.mp4", f"{prefix}_[0-9]*.png",
                        f"{prefix}_[0-9]*.webp"):
            produced = sorted(self.artifacts_dir.glob(pattern))
            if produced:
                break
        if not produced:
            raise MediaError("MEDIA_OUTPUT_MISSING",
                             f"输出节点未产出 {prefix}_*（执行器跑完但无文件）")
        artifact = produced[0].read_bytes()
        if not self.keep_loaded:
            ex.unload_all()
        return {
            "data": artifact,
            "suffix": produced[0].suffix,
            "timing": {
                "load_s": self.runtime.bootstrap_s,
                "te_encode_s": None,        # conditioning 在官方节点内，不单独计时（如实）
                "sample_decode_s": round(time.time() - t0, 1),
                "node_cache_hits": ex.cache_hits,
                "conditioning_cache": ex.cache_hits > 0,
            },
            "duration_s": float(duration_s),
            "frames": None,                 # 17n+5 公式在图内求值（如实交由 plan 计算）
            "simulated": False,
        }

    def _external_generate(self, ex: Executor, prefix: str, t0: float,
                           duration_s: float, ext_url: str, *,
                           first_frame: bool) -> dict:
        """CF API 交互模式：编译图提交用户自己的 ComfyUI 执行并取回视频产物。

        staging（input_staging）里的 LoadImage/LoadAudio/VHS_LoadVideo 媒体逐个
        上传（ASCII 名不变）；输出节点取 save_prefix 绑定（普通分支 89，
        续接请求走 continuation 时同图只挂 fl2v 消费链——剪枝按该输出祖先闭包）。"""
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
            staging = SERVICE_ROOT / "data" / "input_staging"
            loader_fields = {"LoadImage": "image", "LoadAudio": "audio",
                             "VHS_LoadVideo": "video"}
            for nid, node in ex.nodes.items():
                field = loader_fields.get(node.get("class_type"))
                if not field:
                    continue
                spec = node["inputs"].get(field)
                name = str((spec or {}).get("v") or "")
                if not name:
                    continue
                local = staging / name
                if not local.is_file():
                    continue                       # plan 烘焙名缺失已被 sever/missing 摘除
                up = exx.upload_ref(local)
                if up != name:
                    ex.set_value(nid, field, up)
            save_nid = str(self.bindings["save_prefix"]["node"])
            api_graph = nodes_to_api(ex.nodes, save_nid)
            outputs = exx.submit_and_wait(api_graph)
            _nid, item = exx.pick_output(outputs, prefer_class="VHS_VideoCombine")
            data = exx.fetch_bytes(item)
        except ComfySubmitError as e:
            raise MediaError(e.code, str(e))
        suffix = "." + str(item.get("filename") or "").rsplit(".", 1)[-1].lower() or ".mp4"
        return {
            "data": data,
            "suffix": suffix if suffix.startswith(".") else ".mp4",
            "timing": {
                "load_s": self.runtime.bootstrap_s,
                "te_encode_s": None,
                "sample_decode_s": round(time.time() - t0, 1),
                "node_cache_hits": ex.cache_hits,
                "conditioning_cache": ex.cache_hits > 0,
            },
            "duration_s": float(duration_s),
            "frames": None,
            "simulated": False,
            "external": ext_url,
            "continuation": first_frame,
        }

    def _custom_workflow_generate(self, *, prompt: str, duration_s: float,
                                  width: int, height: int, seed: int,
                                  refs: list[str]) -> dict:
        """导入工作流路径（2026-11-30「工作流导入入口」）：不编译不装载本地模型，
        参考图直接上传 → 占位符渲染（含 {{SECONDS}}）→ 提交用户工作流 → 取回视频产物。
        极速视频现为全能参考（Ref2VA 按需槽位）：refs 顺序=场景→人物→风格=Picture 编号；
        续接请求已在 generate 路由回落 builtin（尾帧锚定是 fl2v 语义）。"""
        import time as _t
        doc = _load_custom("video")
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
            ref_names = [exx.upload_ref(Path(p)) for p in refs]
            graph = render_custom_workflow(doc, prompt=prompt, negative=None,
                                           seed=seed, width=width, height=height,
                                           seconds=duration_s, ref_names=ref_names)
            outputs = exx.submit_and_wait(graph)
            _nid, item = exx.pick_output(outputs, prefer_class="VHS_VideoCombine")
            data = exx.fetch_bytes(item)
        except ComfySubmitError as e:
            raise MediaError(e.code, str(e))
        suffix = ".mp4" if (item.get("filename") or "").lower().endswith(".mp4") \
            else Path(item.get("filename") or "out.mp4").suffix.lower() or ".mp4"
        return {
            "data": data,
            "suffix": suffix,
            "timing": {
                "load_s": 0.0,
                "te_encode_s": None,
                "sample_decode_s": round(_t.time() - t0, 1),
                "node_cache_hits": 0,
                "conditioning_cache": False,
            },
            "duration_s": float(duration_s),
            "frames": None,
            "simulated": False,
            "external": ext_url,
            "custom": True,
        }

    def unload(self) -> None:
        """空闲自动卸载（2026-11-28）：整模型释放显存 + 自举状态复位（镜像图片服务）。

        下次 generate → _ensure 重新构造 Executor/重新接驳（首段较慢，换来显存归还）。"""
        with self._lock:
            if self.executor is None:
                return
            try:
                self.executor.unload_all()
            finally:
                self.executor = None
                self.bindings = {}
                self.active_outputs = []
