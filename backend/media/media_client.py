# -*- coding: utf-8 -*-
"""媒体服务 HTTP 客户端（P4 新版执行模式，2026-11-28 重写）。

服务契约（与 P2/P3 实装对齐——同步 execute，单机部署产物走本地路径）：
- ``POST /v1/execute``：请求内完成推理（H3 一段数分钟），返回
  ``{"status": "completed", "artifact": {"file": 绝对路径, "size": N, "timing": {...}}}``；
  失败 HTTP 500 ``{"error": {"code": "MEDIA_*", "message": ...}}``。
- ``GET /health``：``{"status": "ok", "mode": ..., "model_state": ...}``。
- ``GET /v1/runtime/status``：引擎装载态。

错误不静默：服务的 ``MEDIA_*`` 错误码原样上抛为 :class:`MediaServiceError`。
产物文件与后端同机——客户端直接读服务的 artifacts 落盘路径，不走 HTTP 下载。
"""

from __future__ import annotations

from pathlib import Path

import httpx


class MediaServiceError(Exception):
    """服务返回的 MEDIA_* 错误（或本客户端的连接类失败）。"""

    def __init__(self, code: str, message: str, *, http_status: int | None = None,
                 hint: str = ""):
        self.code = code
        self.message = message
        self.http_status = http_status
        self.hint = hint
        super().__init__(f"{code}: {message}")


class MediaClient:
    """对单个媒体服务的 HTTP 客户端。线程安全（底层 httpx.Client 线程安全）。"""

    def __init__(self, kind: str, base_url: str, *, timeout: float = 30.0):
        self.kind = kind
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout
        # 本机服务探活/调用绝不走系统代理：目标机设了 HTTP_PROXY 且 NO_PROXY 未含
        # 127.0.0.1 时，httpx 默认 trust_env=True 会误判服务不可达（2026-11-30）
        self._client = httpx.Client(timeout=timeout, trust_env=False)

    # ---- 主契约：同步推理 ----
    def execute(self, payload: dict, *, timeout_s: float = 3600.0) -> dict:
        """POST /v1/execute——服务在请求内完成推理，返回 completed + artifact。

        超时按服务语义放宽（H3 视频单段含流式装载可达 10+ 分钟）。"""
        data = self._request("POST", "/v1/execute", json=payload, timeout=timeout_s)
        if data.get("status") != "completed":
            raise MediaServiceError(
                "MEDIA_OUTPUT_MISSING",
                f"execute 未完成：status={data.get('status')} {str(data)[:200]}")
        return data

    def artifact_file(self, result: dict) -> Path:
        """从 execute 结果取产物落盘路径（服务与本后端同机，直接读文件）。"""
        art = result.get("artifact") or {}
        f = art.get("file")
        if not f:
            raise MediaServiceError("MEDIA_OUTPUT_MISSING",
                                    f"execute 结果缺 artifact.file：{str(result)[:200]}")
        return Path(f)

    def health_live(self) -> bool:
        try:
            return self._request("GET", "/health").get("status") == "ok"
        except MediaServiceError:
            return False

    def health_full(self) -> dict:
        """/health 全量（含 progress 真实进度：tqdm 采样步/装载条）。"""
        return self._request("GET", "/health")

    def interrupt(self) -> bool:
        """请求引擎中止当前采样（ComfyUI interrupt；fire-and-forget，失败不抛）。"""
        try:
            self._request("POST", "/v1/interrupt", json={})
            return True
        except Exception:                                  # noqa: BLE001 —— fail-open
            return False

    def runtime_status(self) -> dict:
        return self._request("GET", "/v1/runtime/status")

    # ---- 内部 ----
    def _request(self, method: str, path: str, *, expected=(200,),
                 timeout: float | None = None, **kwargs) -> dict:
        try:
            resp = self._client.request(method, self.base_url + path,
                                        timeout=timeout or self._timeout, **kwargs)
        except httpx.HTTPError as exc:
            raise MediaServiceError(
                "MEDIA_ENGINE_START_FAILED",
                f"媒体服务不可达（{self.kind} @ {self.base_url}）：{type(exc).__name__}: {exc}"
                "——先确认服务已启动（media_service_supervisor / 启动脚本）") from exc
        if resp.status_code not in expected:
            err = {}
            try:
                body = resp.json()
                err = body.get("error") or body.get("detail") or {}
                if isinstance(err, str):
                    err = {"message": err}
            except Exception:                      # noqa: BLE001 —— 非 JSON 响应也要报出来
                pass
            raise MediaServiceError(
                err.get("code") or "MEDIA_ENGINE_CRASHED",
                err.get("message") or f"{method} {path} → HTTP {resp.status_code}",
                http_status=resp.status_code, hint=err.get("hint") or "")
        return resp.json()


class H3ImageClient(MediaClient):
    """图片服务客户端。"""

    def __init__(self, base_url: str, *, timeout: float = 30.0):
        super().__init__("image", base_url, timeout=timeout)

    @staticmethod
    def build_text_to_image(prompt: str, *, ratio: str | None = None,
                            width: int | None = None, height: int | None = None,
                            seed: int | None = None,
                            megapixels: float | None = None) -> dict:
        """文生图请求形状（中性契约：**不含任何目标模型语法/采样参数**）。

        尺寸决定权在服务端档案：ratio（如 "9:16"）→ 档案按目标模型官方规则解析；
        megapixels（0.1–16）请求级覆盖服务端默认面积——UI 分辨率档位直达。
        遗留 width/height 仅作无 ratio 时的 size_hint。H3 是 6 步蒸馏模型
        （steps=6/cfg=1 固定、无负词）——negative/steps/cfg 不进契约。"""
        payload: dict = {"prompt": prompt}
        if ratio:
            payload["ratio"] = str(ratio)
        if width:
            payload["width"] = int(width)
        if height:
            payload["height"] = int(height)
        if seed is not None:
            payload["seed"] = int(seed)
        if megapixels is not None:
            payload["megapixels"] = float(megapixels)
        return payload

    @staticmethod
    def build_image_edit(prompt: str, refs: list[dict], *, ratio: str | None = None,
                         seed: int | None = None, megapixels: float | None = None) -> dict:
        """图生图（参考图编辑）请求形状——**refs 顺序即服务端 <Picture n> 编号**。

        refs=[{kind, name, file}]（有序）：kind ∈ scene|character|…；name 进参考
        声明；file 必须本机绝对路径。缺失/不存在的 file 由服务端跳过并如实记录。
        megapixels（0.1–16）请求级覆盖服务端默认面积——UI 分辨率档位直达。"""
        payload: dict = {"prompt": prompt, "refs": [
            {"kind": str(r.get("kind") or ""), "name": str(r.get("name") or ""),
             "file": str(r.get("file") or "")} for r in (refs or [])]}
        if ratio:
            payload["ratio"] = str(ratio)
        if seed is not None:
            payload["seed"] = int(seed)
        if megapixels is not None:
            payload["megapixels"] = float(megapixels)
        return payload


class H3VideoClient(MediaClient):
    """视频服务客户端。"""

    def __init__(self, base_url: str, *, timeout: float = 30.0):
        super().__init__("video", base_url, timeout=timeout)

    @staticmethod
    def build_shot_video(*, prompt: str, seconds: float, width: int, height: int,
                         seed: int | None = None, aspect_ratio: str | None = None,
                         megapixels: float | None = None, plan: str | None = None,
                         refs: list | None = None, first_frame: str | None = None,
                         workflow: str | None = None) -> dict:
        """服务 /v1/execute 请求形状（官方长视频冻结图：Ref2VA 分支聚焦）。

        aspect_ratio（"9:16" 等中性比例）+ megapixels（0.1–16）请求级覆盖
        plan 内 ResolutionSelector（服务端按官方枚举编译，如 "9:16 (Portrait Widescreen)"）；
        缺省用 plan 默认（4:3 @ 1.5MP）。width/height 保留作服务端画布标注。
        plan（2026-11-29 多工作流）：engine/ 下 plan 文件名（如 graph_plan_turbo.json），
        None=服务进程默认 plan。
        workflow（2026-12-01 工作流档案）：builtin=官方长视频冻结图；
        custom=设置页导入的自定义工作流（极速视频 DWD，占位符渲染投外置 CF）；
        None=服务端旧自动路由（comfyapi+已导入+非续接→custom）。"""
        payload: dict = {"prompt": prompt, "duration_s": float(seconds),
                         "width": int(width), "height": int(height)}
        if seed is not None:
            payload["seed"] = int(seed)
        if aspect_ratio:
            payload["aspect_ratio"] = str(aspect_ratio)
        if megapixels is not None:
            payload["megapixels"] = float(megapixels)
        if plan:
            payload["plan"] = str(plan)
        if workflow:
            payload["workflow"] = str(workflow)
        if refs:
            payload["refs"] = [str(r) for r in refs]
        if first_frame:
            payload["first_frame"] = str(first_frame)   # 续接：上段尾帧（fl2v 分支路由）
        return payload


def build_media_client(kind: str, base_url: str, **kwargs) -> MediaClient:
    """按服务类型构造客户端。``kind`` = image | video。"""
    if kind == "image":
        return H3ImageClient(base_url, **kwargs)
    if kind == "video":
        return H3VideoClient(base_url, **kwargs)
    raise ValueError(f"未知媒体服务类型：{kind!r}（image / video）")
