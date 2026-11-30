# -*- coding: utf-8 -*-
"""MEDIA_* 错误码（实施文档 §11）→ HTTP 状态与人话提示。

纪律：错误**指明修法**，不静默回退；绝不把 Secret 带进消息。
"""

from __future__ import annotations

HINTS = {
    "MEDIA_MODEL_NOT_FOUND": "模型文件不存在：核对 config 的模型路径与 models_root。",
    "MEDIA_MODEL_INCOMPLETE": "模型文件不完整（大小/校验不符）：重新下载并核对文件大小。",
    "MEDIA_MODEL_INCOMPATIBLE": "模型架构不兼容：核对模型变体与服务配置。",
    "MEDIA_GPU_UNAVAILABLE": "GPU 不可用：核对驱动与 nvidia-smi。",
    "MEDIA_GPU_BUSY": "GPU 正被其他任务占用：等待或稍后重试（Lease 串行）。",
    "MEDIA_INSUFFICIENT_VRAM": "显存不足以按请求的档位运行：降低分辨率/时长/参考图数，"
                               "或换更高档位（8g/12g/16g_plus）。不做静默降档。",
    "MEDIA_ENGINE_START_FAILED": "Engine 子进程启动失败：查看服务日志里的 Engine stdout/stderr。",
    "MEDIA_ENGINE_CRASHED": "Engine 推理中途崩溃：查看服务日志；必要时降低任务规格。",
    "MEDIA_REFERENCE_INVALID": "参考图/视频不可读或超出规格。",
    "MEDIA_LORA_INCOMPATIBLE": "LoRA 与基础模型不兼容。",
    "MEDIA_VAE_INCOMPATIBLE": "VAE 与基础模型不兼容。",
    "MEDIA_TASK_INTERRUPTED": "任务被中断（服务重启/取消）：用原 idempotency_key 重发可恢复。",
    "MEDIA_OUTPUT_MISSING": "任务未完成或产物不存在：先查询任务状态。",
    "MEDIA_OUTPUT_INVALID": "产物校验失败（大小/哈希/音轨）。",
    "MEDIA_VALIDATION": "请求参数不合法。",
    "MEDIA_NOT_IMPLEMENTED": "该能力尚未落地（P2+）：fixture 模式只提供契约与固定产物。",
    "MEDIA_CONFLICT": "任务当前状态不允许该操作。",
}

# 错误码 → HTTP 状态
HTTP_STATUS = {
    "MEDIA_MODEL_NOT_FOUND": 500,
    "MEDIA_MODEL_INCOMPLETE": 500,
    "MEDIA_MODEL_INCOMPATIBLE": 500,
    "MEDIA_GPU_UNAVAILABLE": 503,
    "MEDIA_GPU_BUSY": 503,
    "MEDIA_INSUFFICIENT_VRAM": 422,
    "MEDIA_ENGINE_START_FAILED": 500,
    "MEDIA_ENGINE_CRASHED": 500,
    "MEDIA_REFERENCE_INVALID": 422,
    "MEDIA_LORA_INCOMPATIBLE": 422,
    "MEDIA_VAE_INCOMPATIBLE": 422,
    "MEDIA_TASK_INTERRUPTED": 409,
    "MEDIA_OUTPUT_MISSING": 409,
    "MEDIA_OUTPUT_INVALID": 500,
    "MEDIA_VALIDATION": 422,
    "MEDIA_NOT_IMPLEMENTED": 501,
    "MEDIA_CONFLICT": 409,
}


class MediaError(Exception):
    """服务层错误。``code`` 是机器可读的 MEDIA_* 码。"""

    def __init__(self, code: str, message: str = "", *, http_status: int | None = None):
        self.code = code
        self.message = message or HINTS.get(code, code)
        self.http_status = http_status or HTTP_STATUS.get(code, 500)
        super().__init__(f"{code}: {self.message}")

    def to_body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message,
                          "hint": HINTS.get(self.code, "")}}
