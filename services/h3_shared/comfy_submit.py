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
    - 非法字典/缺 class_type 的节点按原样报 MEDIA_VALIDATION（诚实失败）。
    """
    if output_nid not in nodes:
        raise ComfySubmitError("MEDIA_VALIDATION", f"输出节点 {output_nid} 不在 plan 里")

    keep: set[str] = set()
    stack = [output_nid]
    while stack:
        nid = stack.pop()
        if nid in keep:
            continue
        node = nodes.get(nid)
        if not isinstance(node, dict) or not node.get("class_type"):
            raise ComfySubmitError("MEDIA_VALIDATION", f"节点 {nid} 非法（缺 class_type）")
        keep.add(nid)
        for spec in (node.get("inputs") or {}).values():
            if isinstance(spec, dict) and "l" in spec:
                stack.append(str(spec["l"][0]))

    out: dict = {}
    for nid in nodes:
        if nid not in keep:
            continue
        node = nodes[nid]
        if node.get("state") and node["state"] != "active":
            continue
        inputs = {}
        for field, spec in (node.get("inputs") or {}).items():
            if isinstance(spec, dict) and "v" in spec:
                inputs[field] = spec["v"]
            elif isinstance(spec, dict) and "l" in spec:
                inputs[field] = [str(spec["l"][0]), int(spec["l"][1])]
            elif spec is None:
                continue
            else:
                inputs[field] = spec
        out[str(nid)] = {"class_type": node["class_type"], "inputs": inputs}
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
    def upload_ref(self, file_path: Path, overwrite: bool = True) -> str:
        """本机参考图 → CF input 目录（保留文件名；wfref-* 内容寻址名幂等）。"""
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
