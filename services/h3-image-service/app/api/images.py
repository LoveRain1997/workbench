# -*- coding: utf-8 -*-
"""图片任务的 schema 校验（实施文档 §7.1 请求形状 + §19.1 硬约束）。

校验失败抛 ``MEDIA_VALIDATION`` / ``MEDIA_INSUFFICIENT_VRAM``——**不静默改参**。
"""

from __future__ import annotations

from app.core.errors import MediaError

ALLOWED_OPS = ("text_to_image",)
RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "9:16", "16:9", "21:9")
OUTPUT_FORMATS = ("png",)


def validate_image_task(payload: dict) -> dict:
    """校验并返回规范化后的请求体。"""
    if not isinstance(payload, dict):
        raise MediaError("MEDIA_VALIDATION", "请求体必须是 JSON 对象")
    operation = str(payload.get("operation") or "")
    if operation not in ALLOWED_OPS:
        raise MediaError("MEDIA_VALIDATION",
                         f"operation 只能是 {' / '.join(ALLOWED_OPS)}，收到：{operation!r}")
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise MediaError("MEDIA_VALIDATION", "缺少 prompt（正向提示词）")
    ratio = str(payload.get("ratio") or "1:1")
    if ratio not in RATIOS:
        raise MediaError("MEDIA_VALIDATION",
                         f"ratio 只能是 {' / '.join(RATIOS)}，收到：{ratio!r}")
    fmt = str(payload.get("output_format") or "png")
    if fmt not in OUTPUT_FORMATS:
        raise MediaError("MEDIA_VALIDATION",
                         f"output_format 只能是 {' / '.join(OUTPUT_FORMATS)}，收到：{fmt!r}")
    count = int(payload.get("count") or 1)
    if not 1 <= count <= 10:
        raise MediaError("MEDIA_VALIDATION", f"count 只能是 1-10，收到：{count}")
    seed = payload.get("seed")
    if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool) or seed < 0):
        raise MediaError("MEDIA_VALIDATION", f"seed 必须是非负整数，收到：{seed!r}")
    sampling = payload.get("sampling") or {}
    if not isinstance(sampling, dict):
        raise MediaError("MEDIA_VALIDATION", "sampling 必须是对象")
    return {**payload, "operation": operation, "prompt": prompt, "ratio": ratio,
            "output_format": fmt, "count": count, "sampling": sampling}
