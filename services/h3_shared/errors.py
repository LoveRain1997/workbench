# -*- coding: utf-8 -*-
"""Engine 侧轻量错误（自含，不依赖 Controller 的 app.* 包——§6.1 engine 与服务层解耦）。

code 与 Controller 侧 ``app.core.errors`` 的 MEDIA_* 码表一致；
HTTP 状态映射由调用方（engine/main.py 的 do_POST）处理。
"""

from __future__ import annotations

HINTS = {
    "MEDIA_MODEL_NOT_FOUND": "模型文件不存在：核对 config 的模型路径与 models_root。",
    "MEDIA_MODEL_INCOMPLETE": "模型文件不完整（大小/校验不符）。",
    "MEDIA_MODEL_INCOMPATIBLE": "模型架构不兼容：核对模型变体与服务配置。",
    "MEDIA_INSUFFICIENT_VRAM": "显存不足：降低分辨率/时长，或释放 GPU（basalt）。不静默降档。",
    "MEDIA_ENGINE_CRASHED": "Engine 推理异常：见日志 traceback。",
    "MEDIA_VALIDATION": "请求参数不合法。",
    "MEDIA_NOT_IMPLEMENTED": "该能力尚未落地。",
    "MEDIA_GPU_BUSY": "Engine 串行：已有生成在执行。",
}

HTTP_STATUS = {
    "MEDIA_MODEL_NOT_FOUND": 500,
    "MEDIA_MODEL_INCOMPLETE": 500,
    "MEDIA_MODEL_INCOMPATIBLE": 500,
    "MEDIA_INSUFFICIENT_VRAM": 422,
    "MEDIA_ENGINE_CRASHED": 500,
    "MEDIA_VALIDATION": 422,
    "MEDIA_NOT_IMPLEMENTED": 501,
    "MEDIA_GPU_BUSY": 503,
}


class MediaError(Exception):
    """Engine 侧错误。``code`` 是 MEDIA_* 码；HTTP 状态随异常携带。"""

    def __init__(self, code: str, message: str = "", *, http_status: int | None = None):
        self.code = code
        self.message = message or HINTS.get(code, code)
        self.http_status = http_status or HTTP_STATUS.get(code, 500)
        super().__init__(f"{code}: {self.message}")
