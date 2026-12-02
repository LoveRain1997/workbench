# -*- coding: utf-8 -*-
"""外部 ComfyUI 提交层（2026-11-30 用户定案：工作流文件导出 + CF API 交互模式）。

职责：引擎编译好冻结图后，不走本地 vendor 执行（ex.run()），而是把同一张图
以 **ComfyUI 原生 API**（/upload/image → /prompt → /history → /view）提交给
用户自己的 ComfyUI（如 http://127.0.0.1:8188）执行并取回产物。

设计纪律：
- 只依赖标准库（引擎进程与 backend 都可直接 import，torch-free）；
- 图转换是**纯函数**：{"v": x} → 字面值；{"l": [src, slot]} → [str(src), slot]；
  只保留目标输出节点的祖先闭包（CF /prompt 会执行图里全部输出节点——
  PreviewAny/续接分支必须剪掉，否则语义跑偏）；
- 产物经 /view 下载到本引擎 artifacts 目录，返回路径与本地执行完全同构
  （imgqueue / h3video worker 契约零改动）。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


class ComfySubmitError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def nodes_to_api(nodes: dict, output_nid: str) -> dict:
    """冻结图节点表 → ComfyUI API 格式（剪到 output_nid 的祖先闭包）。

    - {"v": x}        → 字面值 x
    - {"l": [s, k]}   → [str(s), k]（CF 连接格式）
    - state != active / 不在闭包内的节点剔除；
    - **bypass 旁路穿透**（2026-12-01 外置 CF 断链修复）：bypass 节点按 ComfyUI
      旁路语义把输出改指其第一个输入链接的来源（递归解析 bypass 链）；bypass 的
      widget-only loader（无输入链接可穿透）→ 消费方的该输入键删除（实测可选槽，
      悬空会让 CF 内层校验抛 KeyError/Output ignored）；
    - **旧键类别名**：plan 冻结图用内部 vendor 的旧键类名（Text/Float/…），与
      外置 CF 里同名异构的第三方节点（Comfyroll "Float" 必填 Number、文本类
      "Text" 是输出节点等）撞名——统一改名到 CF 内置 V3 原语真 id
      （PrimitiveStringMultiline 等，0.46.4 实测在册、字段恒为 value）；
    - 非法字典/缺 class_type 的节点按原样报 MEDIA_VALIDATION（诚实失败）。
    """
    if output_nid not in nodes:
        raise ComfySubmitError("MEDIA_VALIDATION", f"输出节点 {output_nid} 不在 plan 里")

    # 无源 loader 摘除（2026-12-01）：LoadImage/LoadAudio/VHS_LoadVideo 的源值为
    # None/空 = 本请求无此媒体源（引擎 _sever 对空名会跳过，这里兜底）——
    # 放进 CF 必被 "Invalid image/audio file: None" 判失效并把整棵输出 Output ignored
    # （12ms 假成功、产物缺失的元凶之一）。按 bypass-无穿透处理：节点剔除 +
    # 消费方对应输入键删除（VHS audio / ref_audios 均为 optional，诚实降级为无声/无参考）。
    _LOADER_SOURCE_FIELD = {"LoadImage": "image", "LoadAudio": "audio",
                            "VHS_LoadVideo": "video"}
    sourceless: set[str] = set()
    for _nid, _n in nodes.items():
        _f = _LOADER_SOURCE_FIELD.get(str(_n.get("class_type") or ""))
        if not _f or _n.get("state") == "bypass":
            continue
        _spec = (_n.get("inputs") or {}).get(_f)
        _v = _spec.get("v") if isinstance(_spec, dict) else None
        if not str(_v or "").strip() or str(_v).strip() == "None":
            sourceless.add(str(_nid))

    def _resolve(nid: str, seen: set | None = None) -> str:
        """bypass 穿透：返回该槽位实际生效的活跃节点 id。"""
        seen = seen if seen is not None else set()
        while True:
            nid = str(nid)
            if nid in seen or nid in sourceless:
                return nid                      # 环/无源防御：原样返回（消费方剪键）
            n = nodes.get(nid)
            if not isinstance(n, dict) or n.get("state") != "bypass":
                return nid
            seen.add(nid)
            nxt = None
            for spec in (n.get("inputs") or {}).values():
                if isinstance(spec, dict) and "l" in spec:
                    nxt = str(spec["l"][0])
                    break
            if nxt is None:
                return nid                      # widget-only bypass：无源可穿透
            nid = nxt

    keep: set[str] = set()
    stack = [str(_resolve(output_nid))]
    while stack:
        nid = stack.pop()
        if nid in keep:
            continue
        node = nodes.get(nid)
        if not isinstance(node, dict) or not node.get("class_type"):
            raise ComfySubmitError("MEDIA_VALIDATION", f"节点 {nid} 非法（缺 class_type）")
        if nid in sourceless:
            continue                            # 无源 loader：不进图（消费方剪键）
        if node.get("state") and node["state"] != "active":
            continue                            # 穿透终点仍非活跃（widget-only 被指）→ 丢弃
        keep.add(nid)
        for spec in (node.get("inputs") or {}).values():
            if isinstance(spec, dict) and "l" in spec:
                stack.append(_resolve(str(spec["l"][0])))

    _LEGACY_CLASS_ALIAS = {"Text": "PrimitiveStringMultiline", "Float": "PrimitiveFloat",
                           "String": "PrimitiveString", "Int": "PrimitiveInt",
                           "Boolean": "PrimitiveBoolean"}
    out: dict = {}
    for nid in nodes:
        if nid not in keep:
            continue
        node = nodes[nid]
        if node.get("state") and node["state"] != "active":
            continue
        ct = _LEGACY_CLASS_ALIAS.get(str(node.get("class_type") or ""),
                                     str(node.get("class_type") or ""))
        inputs = {}
        for field, spec in (node.get("inputs") or {}).items():
            if isinstance(spec, dict) and "v" in spec:
                inputs[field] = spec["v"]
            elif isinstance(spec, dict) and "l" in spec:
                src = _resolve(str(spec["l"][0]))
                if src not in keep:
                    continue                    # 穿透终点不是活跃节点（可选槽）→ 键删除
                inputs[field] = [src, int(spec["l"][1])]
            elif spec is None:
                continue
            else:
                inputs[field] = spec
        out[str(nid)] = {"class_type": ct, "inputs": inputs}
    return out


def required_classes(api_graph: dict) -> list[str]:
    return sorted({v["class_type"] for v in api_graph.values()})


class ComfyUIExecutor:
    """用户自己的 ComfyUI 的原生 API 客户端（提交/轮询/取产物）。"""

    def __init__(self, base_url: str, *, timeout_s: float = 3600.0):
        self.base_url = str(base_url or "").rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise ComfySubmitError("MEDIA_VALIDATION", f"ComfyUI 地址非法：{base_url!r}")
        self.timeout_s = timeout_s
        self.client_id = "wb-" + uuid.uuid4().hex[:8]

    # ---- HTTP 基元 ----
    def _req(self, method: str, path: str, *, json_body: dict | None = None,
             timeout: float = 30.0, raw: bytes | None = None,
             content_type: str | None = None) -> dict:
        url = self.base_url + path
        data = raw if raw is not None else (
            json.dumps(json_body).encode("utf-8") if json_body is not None else None)
        headers = {"Content-Type": content_type or "application/json"}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:400]
            except Exception:                              # noqa: BLE001
                pass
            raise ComfySubmitError("MEDIA_SERVICE_DOWN",
                                   f"ComfyUI {method} {path} → HTTP {e.code}：{body}") from e
        except urllib.error.URLError as e:
            raise ComfySubmitError("MEDIA_SERVICE_DOWN",
                                   f"ComfyUI 不可达（{self.base_url}）：{e}") from e

    def ping(self) -> dict:
        """/system_stats 探活（任意 ComfyUI 都有）。失败抛 ComfySubmitError。"""
        return self._req("GET", "/system_stats", timeout=10)

    def object_info(self) -> dict:
        return self._req("GET", "/object_info", timeout=30)

    # ---- refs 上传 ----
    def _ensure_alive(self) -> None:
        """提交前探活；不可达且配置了自动拉起 → 命令行拉起 CF 再继续（2026-11-30）。

        env 由 supervisor 注入：WB_COMFY_LAUNCH_ENABLED=1 + WB_COMFY_INSTALL_DIR
        （+WB_COMFY_ARGS 附加参数 / WB_COMFY_STATE_DIR pid 日志目录）。
        未配置时保持原行为——ping 失败由调用方收到诚实报错。"""
        try:
            self.ping()
            return
        except ComfySubmitError:
            pass
        ins = os.environ.get("WB_COMFY_INSTALL_DIR") or ""
        if os.environ.get("WB_COMFY_LAUNCH_ENABLED") != "1" or not ins.strip():
            return
        from h3_shared.comfy_autolaunch import ensure_running
        ensure_running(self.base_url, Path(ins.strip()),
                       extra_args=os.environ.get("WB_COMFY_ARGS", ""))

    def upload_ref(self, file_path: Path, overwrite: bool = True) -> str:
        """本机参考图 → CF input 目录（保留文件名；wfref-* 内容寻址名幂等）。"""
        self._ensure_alive()
        p = Path(file_path)
        data = p.read_bytes()
        boundary = "----wb" + uuid.uuid4().hex
        parts = []
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{p.name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode("utf-8"))
        parts.append(data)
        parts.append(
            f"\r\n--{boundary}\r\n"
            f'Content-Disposition: form-data; name="overwrite"\r\n\r\n'
            f"{'true' if overwrite else 'false'}\r\n"
            f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        resp = self._req("POST", "/upload/image", raw=body,
                         content_type=f"multipart/form-data; boundary={boundary}",
                         timeout=120)
        name = resp.get("name")
        if not name:
            raise ComfySubmitError("MEDIA_UPLOAD_FAILED",
                                   f"上传参考图未返回文件名：{str(resp)[:200]}")
        return str(name)

    # ---- 提交 + 轮询 ----
    def submit_and_wait(self, api_graph: dict, *, poll_s: float = 1.5) -> dict:
        """/prompt 提交 → 轮询 /history 到终态。返回 outputs（{nid: {images/gifs: [...]}}）。

        失败/取消按 status.messages 里的 node error 如实抛 MEDIA_EXEC_FAILED。"""
        self._ensure_alive()
        resp = self._req("POST", "/prompt",
                         json_body={"prompt": api_graph, "client_id": self.client_id},
                         timeout=60)
        prompt_id = resp.get("prompt_id")
        if not prompt_id:
            # CF 校验失败会带 node_errors——原样透出（就是用户日志里那类 invalid prompt）
            err = resp.get("error") or {}
            node_errs = resp.get("node_errors") or {}
            detail = json.dumps({"error": err, "node_errors": node_errs},
                                ensure_ascii=False)[:600]
            raise ComfySubmitError("MEDIA_EXEC_FAILED", f"ComfyUI 拒绝任务：{detail}")

        deadline = time.time() + self.timeout_s
        while time.time() < deadline:
            hist = self._req("GET", f"/history/{prompt_id}", timeout=30)
            entry = hist.get(prompt_id)
            if entry:
                status = (entry.get("status") or {})
                if status.get("status_str") == "error":
                    msgs = [str(m) for m in (status.get("messages") or [])]
                    raise ComfySubmitError("MEDIA_EXEC_FAILED",
                                           "ComfyUI 执行失败：" + " | ".join(msgs)[:600])
                outputs = entry.get("outputs")
                if outputs:
                    return outputs
                # completed 但无 outputs → 可能被清理，继续等一小段再判
            time.sleep(poll_s)
        raise ComfySubmitError("MEDIA_TIMEOUT",
                               f"ComfyUI 执行超时（>{self.timeout_s:.0f}s）：prompt_id={prompt_id}")

    # ---- 产物取回 ----
    def fetch_bytes(self, item: dict) -> bytes:
        """/view 下载产物字节（item = history outputs 里的 images/gifs 元素）。"""
        q = urllib.parse.urlencode({
            "filename": item.get("filename") or "",
            "subfolder": item.get("subfolder") or "",
            "type": item.get("type") or "output"})
        url = self.base_url + "/view?" + q
        req = urllib.request.Request(url)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.read()
        except urllib.error.URLError as e:
            raise ComfySubmitError("MEDIA_OUTPUT_MISSING", f"/view 下载失败：{e}") from e

    def fetch_output(self, item: dict, dst: Path) -> Path:
        """/view 下载产物落盘（item = history outputs 里的 images/gifs 元素）。"""
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(self.fetch_bytes(item))
        return dst

    @staticmethod
    def pick_output(outputs: dict, prefer_class: str | None = None) -> tuple[str, dict]:
        """history outputs → (节点id, 产物元素)。优先 prefer_class 类型的输出节点。"""
        order = []
        for nid, payload in outputs.items():
            cls = str(payload.get("_class_type") or "")
            order.append((0 if (prefer_class and cls == prefer_class) else 1, nid, payload))
        order.sort()
        for _, nid, payload in order:
            for key in ("images", "gifs", "videos", "audio"):
                arr = payload.get(key) or []
                if arr:
                    return nid, arr[0]
        raise ComfySubmitError("MEDIA_OUTPUT_MISSING",
                               f"ComfyUI 完成但无产物输出：{str(outputs)[:300]}")


# ---------------------------------------------------------------- 自定义工作流（导入入口）

# 占位符契约（2026-11-30「工作流导入入口」）：用户在 ComfyUI 里把自己调好的工作流
# 以 API 格式导出（Settings → Dev Mode → Save (API Format)），把要由工作台填的值
# 改成占位符字符串后导入。工作台只负责填输入与提交，构图/采样参数完全由用户工作流决定。
OUTPUT_CLASSES = ("SaveImage", "SaveAnimatedWEBP", "SaveAnimatedPNG", "SaveVideo",
                  "VHS_VideoCombine", "SaveWEBM", "SaveAUDIO")
MAX_REF_SLOTS = 9


def custom_workflow_dir() -> Path:
    """导入工作流存放目录（backend 与引擎进程共用同一 env 注入路径）。"""
    import os
    d = os.environ.get("WB_CUSTOM_WORKFLOW_DIR") or ""
    if not d:
        return Path.home() / ".workbuddy" / "custom-workflows"
    return Path(d)


def load_custom_workflow(kind: str) -> dict | None:
    """读已导入的自定义工作流（{"meta":…, "workflow": {API 图}}）；不存在/损坏 → None。"""
    p = custom_workflow_dir() / f"{kind}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                      # noqa: BLE001 —— 损坏视为未导入
        return None
    doc = data.get("workflow") if isinstance(data, dict) else None
    return doc if isinstance(doc, dict) and doc else None


def scan_placeholders(doc: dict) -> list[str]:
    """扫全部字符串输入槽里的 {{占位符}}（去重保序）。"""
    found: list[str] = []

    def _walk(v):
        if isinstance(v, str):
            for m in __import__("re").findall(r"\{\{[A-Z0-9]+\}\}", v):
                if m not in found:
                    found.append(m)
        elif isinstance(v, list):
            for x in v:
                _walk(x)
        elif isinstance(v, dict):
            for x in v.values():
                _walk(x)

    for node in doc.values():
        _walk((node or {}).get("inputs") or {})
    return found


# ---------------------------------------------------------------- 自动接线（2026-11-30 用户定案：免手标占位符）
# 用户从 ComfyUI 原样导出 API JSON 直接导入——工作台读图结构自动把输入点接上：
#   采样器 positive → {{PROMPT}}、negative → {{NEGATIVE}}、seed/noise_seed → {{SEED}}、
#   latent 节点 width/height → {{WIDTH}}/{{HEIGHT}}、LoadImage 按序 → {{IMAGE1..9}}。
# 用户手动标过的（图里已有占位符）→ 完全尊重，跳过自动接线。

_TEXTENCODE_KEYS = ("text",)
_CONDITIONING_PASSTHROUGH = (
    "ConditioningCombine", "ConditioningConcat", "ConditioningSetArea",
    "ConditioningSetAreaPercentage", "ConditioningSetMask", "ConditioningZeroOut",
    "CLIPTextEncodeSDXL", "FluxGuidance", "CFGGuider",)


def auto_wire(doc: dict, kind: str) -> tuple[dict, list[str], list[str]]:
    """API 图 → 自动标注占位符。返回 (新图, wired 描述列表, warnings)。

    只做结构性识别、不猜语义：连到采样器 positive 的文本编码节点才配 {{PROMPT}}
    （别的 CLIPTextEncode 可能是用户想固定的风格锚，一律不动）；识别不到的保持
    原样并给警告——运行时残余占位符/缺槽位本来就会诚实报错。"""
    import copy as _copy
    import re as _re
    g = _copy.deepcopy(doc)
    wired: list[str] = []
    warnings: list[str] = []

    # 反向邻接：dst(nid, field) → src nid
    back: dict[tuple[str, str], str] = {}
    for nid, node in g.items():
        for field, val in (node.get("inputs") or {}).items():
            if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str) \
                    and val[0] in g:
                back[(nid, field)] = val[0]

    def _find_encode(start: str) -> str | None:
        """从采样器输入源向上爬（穿 conditioning 中间层），找第一个文本编码节点。"""
        seen, queue = set(), [start]
        while queue:
            nid = queue.pop(0)
            if nid in seen:
                continue
            seen.add(nid)
            node = g.get(nid) or {}
            cls = str(node.get("class_type") or "")
            if "TextEncode" in cls or (cls == "PrimitiveString" and "text" in (node.get("inputs") or {})):
                return nid
            if cls in _CONDITIONING_PASSTHROUGH or not nid:
                pass
            for (dn, df), src in back.items():
                if dn == nid:
                    queue.append(src)
        return None

    # 1) 采样器 positive/negative → PROMPT / NEGATIVE
    sampler_pos = sampler_neg = None
    for nid, node in g.items():
        cls = str(node.get("class_type") or "")
        ins = node.get("inputs") or {}
        if cls in ("KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced"):
            if sampler_pos is None and isinstance(ins.get("positive"), list):
                sampler_pos = _find_encode(ins["positive"][0])
            if sampler_neg is None and isinstance(ins.get("negative"), list):
                sampler_neg = _find_encode(ins["negative"][0])
    if sampler_pos and isinstance((g[sampler_pos].get("inputs") or {}).get("text"), str):
        g[sampler_pos]["inputs"]["text"] = "{{PROMPT}}"
        wired.append(f"正向提示词 → 节点 {sampler_pos}")
    else:
        warnings.append("没找到连在采样器 positive 上的文本编码节点——{{PROMPT}} 未接线，"
                        "生成时会报错；请手动把要接提示词的 text 值改成 {{PROMPT}}")
    if sampler_neg and isinstance((g[sampler_neg].get("inputs") or {}).get("text"), str):
        if sampler_neg != sampler_pos:
            g[sampler_neg]["inputs"]["text"] = "{{NEGATIVE}}"
            wired.append(f"负向提示词 → 节点 {sampler_neg}")

    # 2) seed / noise_seed（第一个数值型即接；多个给警告）
    seed_done = False
    seed_nodes = 0
    for nid, node in g.items():
        ins = node.get("inputs") or {}
        for field in ("seed", "noise_seed"):
            v = ins.get(field)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                seed_nodes += 1
                if not seed_done:
                    ins[field] = "{{SEED}}"
                    wired.append(f"种子 → 节点 {nid}.{field}")
                    seed_done = True
    if seed_nodes > 1:
        warnings.append(f"图里有 {seed_nodes} 个种子输入，只接了第一个 {{SEED}}——"
                        "其余保持固定值（重生成会同种子）；需要的话手动标 {{SEED}}")

    # 3) latent 节点 width/height → WIDTH / HEIGHT
    latent_done = False
    for nid, node in g.items():
        ins = node.get("inputs") or {}
        cls = str(node.get("class_type") or "")
        if "latent" in cls.lower() and isinstance(ins.get("width"), (int, float)) \
                and isinstance(ins.get("height"), (int, float)):
            if not latent_done:
                ins["width"] = "{{WIDTH}}"
                ins["height"] = "{{HEIGHT}}"
                wired.append(f"输出尺寸 → 节点 {nid}（{cls}）")
                latent_done = True
            else:
                warnings.append(f"节点 {nid} 也是 latent 尺寸节点，未接线（保持固定值）")
    if not latent_done:
        warnings.append("没找到 latent 尺寸节点——生成台改分辨率不会生效（保持你工作流里的固定尺寸）")

    # 4) LoadImage 按序 → IMAGE1..N
    img_idx = 0
    for nid, node in g.items():
        ins = node.get("inputs") or {}
        cls = str(node.get("class_type") or "")
        if cls == "LoadImage" and isinstance(ins.get("image"), str) and "{{" not in ins["image"]:
            img_idx += 1
            if img_idx <= MAX_REF_SLOTS:
                ins["image"] = f"{{{{IMAGE{img_idx}}}}}"
                wired.append(f"参考图 {img_idx} → 节点 {nid}")
            else:
                warnings.append(f"节点 {nid} 是第 {img_idx} 个 LoadImage，超过 {MAX_REF_SLOTS} 槽上限未接线")
    if img_idx == 0 and kind == "image":
        warnings.append("图里没有 LoadImage——纯文生图（参考图不生效）")

    # 5) H3 族兜底（2026-12-01「界面格式直拖」）：H3 工作流没有 KSampler positive
    #    连线（SamplerCustomAdvanced + MiniMaxH3ImageToVideo 形状）——直接在
    #    MiniMaxH3 系节点上接 {{PROMPT}}/{{WIDTH}}/{{HEIGHT}}，并从 length 反推
    #    {{SECONDS}}（沿帧数数学链回溯到数值 widget）。
    if sampler_pos is None and kind == "video":
        for nid, node in g.items():
            cls = str(node.get("class_type") or "")
            ins = node.get("inputs") or {}
            if "MiniMaxH3" not in cls or not isinstance(ins.get("prompt"), str):
                continue
            ins["prompt"] = "{{PROMPT}}"
            wired.append(f"正向提示词 → 节点 {nid}（{cls}，H3 兜底）")
            if "width" in ins and "height" in ins:
                ins["width"] = "{{WIDTH}}"
                ins["height"] = "{{HEIGHT}}"
                wired.append(f"输出尺寸 → 节点 {nid}（H3 兜底，原尺寸链被工作台直驱取代）")
            # {{SECONDS}}：从 length 沿连线向上找数值 widget（PrimitiveFloat/Float/INT 型）
            def _walk_len(start, seen=()):
                if start in seen:
                    return None
                src = g.get(start) or {}
                scls = str(src.get("class_type") or "")
                sins = src.get("inputs") or {}
                for field in ("value", "a", "values.a"):
                    v = sins.get(field)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        if scls in ("PrimitiveFloat", "Float", "PrimitiveInt", "INT"):
                            if scls != "PrimitiveInt":
                                return (start, field)
                            break   # 整数秒常见但帧数公式输入应是秒——只认浮点
                for field, v in sins.items():
                    if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                        hit = _walk_len(v[0], seen + (start,))
                        if hit:
                            return hit
                return None
            hit = _walk_len(ins.get("length")[0]) if isinstance(ins.get("length"), list) else None
            if hit:
                g[hit[0]]["inputs"][hit[1]] = "{{SECONDS}}"
                wired.append(f"视频时长 → 节点 {hit[0]}（H3 兜底）")
            else:
                warnings.append("没找到时长输入节点——视频时长由工作流固定（{{SECONDS}} 未接线）")
            break

    return g, wired, warnings


def validate_custom_workflow(doc, kind: str) -> dict:
    """导入质量门：errors 拦截 / warnings 提示 / classes 清单（自检用）。

    硬门：API 格式（{"nid": {class_type, inputs}}）、可解析、至少一处 {{PROMPT}}。
    警告不拦：无 {{SEED}}（固定种子）、无 {{WIDTH}}/{{HEIGHT}}（尺寸固定）、
    image kind 无 {{IMAGE1}}（纯文生图，参考图不生效）、无已知输出节点。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(doc, dict) or not doc:
        return {"ok": False, "errors": ["JSON 顶层必须是对象（节点字典）"], "warnings": [],
                "classes": [], "placeholders": []}
    # UI 格式侦测：ComfyUI 常规保存是 {nodes:[…], links:[…]}——必须用 API 格式导出
    if isinstance(doc.get("nodes"), list) and "links" in doc:
        return {"ok": False,
                "errors": ["这是 ComfyUI 界面格式（含 nodes/links）——请用 API 格式导出："
                           "设置 → 开发者模式（Dev Mode）→ Save (API Format)"],
                "warnings": [], "classes": [], "placeholders": []}
    classes: list[str] = []
    for nid, node in doc.items():
        if not isinstance(node, dict) or not node.get("class_type"):
            errors.append(f"节点 {nid} 缺 class_type——不是 API 格式")
            continue
        classes.append(str(node["class_type"]))
    if errors and not classes:
        return {"ok": False, "errors": errors, "warnings": [], "classes": [], "placeholders": []}
    ph = scan_placeholders(doc)
    if True:
        if "{{PROMPT}}" not in ph:
            errors.append("工作流里没有任何 {{PROMPT}} 占位符——工作台将无处注入提示词"
                          "（把正向提示词文本框的值改成 {{PROMPT}}）")
        if kind == "image" and not any(p.startswith("{{IMAGE") for p in ph):
            warnings.append("没有 {{IMAGE1}} 占位符——纯文生图，参考图（人物/场景/宫格图生图）不会生效")
        if kind == "video" and not any(p.startswith("{{IMAGE") for p in ph):
            warnings.append("没有 {{IMAGE1}} 占位符——纯文生视频，参考图不生效")
        if "{{SEED}}" not in ph:
            warnings.append("没有 {{SEED}} 占位符——种子固定，重生成会得到同一张图")
        if "{{WIDTH}}" not in ph or "{{HEIGHT}}" not in ph:
            warnings.append("没有 {{WIDTH}}/{{HEIGHT}} 占位符——输出尺寸由工作流固定，"
                            "生成台改分辨率不生效")
        if kind == "video" and "{{SECONDS}}" not in ph:
            warnings.append("没有 {{SECONDS}} 占位符——视频时长由工作流固定")
        if not any(c in OUTPUT_CLASSES for c in classes):
            warnings.append("没有找到已知输出节点（SaveImage / VHS_VideoCombine 等）——"
                            "CF 执行完可能没有产物可取")
    # 参考图槽位编号连续性（{{IMAGE2}} 在而 {{IMAGE1}} 不在 → 提示）
    img_n = sorted(int(p[7:-2]) for p in ph if p.startswith("{{IMAGE") and p[7:-2].isdigit())
    if img_n and img_n[0] != 1:
        warnings.append("参考图占位符编号应从 {{IMAGE1}} 开始连续编号")
    if len(img_n) > MAX_REF_SLOTS:
        errors.append(f"参考图占位符最多支持 {{IMAGE1}}..{{IMAGE{MAX_REF_SLOTS}}}")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "classes": sorted(set(classes)), "placeholders": ph}


def render_custom_workflow(doc: dict, *, prompt: str, negative: str | None,
                           seed: int, width: int, height: int,
                           seconds: float | None, ref_names: list[str]) -> dict:
    """占位符 → 本次请求值（工作台只填输入；构图/采样全部尊重用户工作流）。

    - 数字类（{{SEED}}/{{WIDTH}}/{{HEIGHT}}）必须整串匹配才替换为 int——
      半串混排（如 "{{SEED}}+1"）如实保持字符串，CF 校验拒绝时诚实报错；
    - {{IMAGEk}} → 第 k 张参考图上传后的 CF 文件名；请求张数不足 → 诚实报错。"""
    import re as _re
    int_vals = {"{{SEED}}": int(seed), "{{WIDTH}}": int(width), "{{HEIGHT}}": int(height)}
    str_vals = {"{{PROMPT}}": str(prompt or ""), "{{NEGATIVE}}": str(negative or "")}
    for i, name in enumerate(ref_names, 1):
        str_vals[f"{{{{IMAGE{i}}}}}"] = str(name)

    out: dict = {}
    for nid, node in doc.items():
        inputs = {}
        for field, val in (node.get("inputs") or {}).items():
            if isinstance(val, str):
                v = val.strip()
                if v in int_vals:
                    inputs[field] = int_vals[v]
                elif v == "{{SECONDS}}":
                    if seconds is None:
                        raise ComfySubmitError(
                            "MEDIA_VALIDATION",
                            "工作流含 {{SECONDS}} 占位符，但本次请求没有时长参数（视频生成才带）")
                    inputs[field] = float(seconds)
                else:
                    sval = val
                    for k, rep in str_vals.items():
                        if k in sval:
                            sval = sval.replace(k, rep)
                    inputs[field] = sval
            elif isinstance(val, list):
                inputs[field] = [
                    _re.sub(r"\{\{[A-Z0-9]+\}\}",
                            lambda m: str_vals.get(m.group(0), m.group(0)), x)
                    if isinstance(x, str) else x for x in val]
            else:
                inputs[field] = val
        out[str(nid)] = {"class_type": node["class_type"], "inputs": inputs}
    # 缺失参考槽位级联摘除（2026-12-01「全能参考按需槽位」）：{{IMAGEk}} 残留 =
    # 请求参考不足 k 张 → 摘除持有它的 LoadImage 节点 + 所有指向它的输入
    # （CF autogrow ref_image_k 缺省合法——refs 有几张连几张，不要求凑满）；
    # 被摘节点若仍被别的输入引用 → 级联终止、交给下方 leftover 诚实报错。
    import re as _r2

    def _img_num(v):
        m = _r2.fullmatch(r"\{\{IMAGE(\d+)\}\}", str(v or "").strip())
        return int(m.group(1)) if m else None
    for _ in range(9):
        victims = {nid for nid, node in out.items()
                   if node["class_type"] == "LoadImage"
                   and (_img_num((node["inputs"] or {}).get("image")) or 0) > len(ref_names)}
        if not victims:
            break
        for nid in victims:
            out.pop(nid, None)
        for node in out.values():
            for field, val in list((node.get("inputs") or {}).items()):
                if isinstance(val, list) and len(val) == 2 \
                        and isinstance(val[0], str) and val[0] in victims:
                    del node["inputs"][field]
    # 孤儿 LoadImage 剪除：无任何输入消费其输出 → 不提交执行（白装载还占显存）
    _consumed = set()
    for node in out.values():
        for val in (node.get("inputs") or {}).values():
            if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str):
                _consumed.add(val[0])
    for nid in [n for n, v in out.items()
                if v["class_type"] == "LoadImage" and n not in _consumed]:
        out.pop(nid, None)
    # 残余占位符侦测（诚实失败——绝不把 {{…}} 原样提交给 CF）
    leftover = scan_placeholders(out)
    img_missing = [x for x in leftover if x.startswith("{{IMAGE")]
    if img_missing:
        raise ComfySubmitError(
            "MEDIA_VALIDATION",
            f"工作流需要 {img_missing[0]}（共 {len(img_missing)} 个参考图槽位），"
            f"但本次请求只有 {len(ref_names)} 张参考图，且该槽位不是可摘除的独立"
            f"LoadImage 节点——请先生成所需设定图（依赖门会提示缺哪些），"
            f"或删掉多余的 {{IMAGEk}} 占位符")
    if leftover:
        raise ComfySubmitError("MEDIA_VALIDATION",
                               f"占位符替换后仍有残留：{leftover[:6]}（检查占位符拼写，"
                               "只支持 {{PROMPT}}/{{NEGATIVE}}/{{SEED}}/{{WIDTH}}/"
                               "{{HEIGHT}}/{{SECONDS}}/{{IMAGE1}}..{{IMAGE9}}）")
    return out
