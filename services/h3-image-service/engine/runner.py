# -*- coding: utf-8 -*-
"""Engine 推理入口（实施文档 §6.1 engine/runner.py）。

P1 只实现 **fixture 提供者**（§9）：不加载模型、不初始化 CUDA、不 import vendor；
每次创建新的 Media Task / Artifact ID，产出**固定的样例文件**——
它只用来验证服务契约、任务状态机与 Workbench 接入链路。
**禁止假装真实生成**：产物记录里如实标 ``fixture: true``。

P2 在同一入口挂 ``comfy_vendor`` 提供者（vendor/comfy + Turbo LoRA 调用链），
本文件的函数签名即契约，届时不需要改 Controller。
"""

from __future__ import annotations

import hashlib
import shutil
import time
import uuid
from pathlib import Path

from engine.errors import MediaError

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
SAMPLE = {"image": "sample.png", "video": "sample.mp4"}

ALLOWED_OPS = ("text_to_image",)
MAX_COUNT = 10                                   # 官方 n 1-10（实施文档 §19.1）


def execute(task, settings) -> dict:
    """执行一个任务，返回 artifact 字典。**同步阻塞**——由监管器的单 worker 串行调用。"""
    if settings.execution_mode != "fixture":
        raise MediaError("MEDIA_NOT_IMPLEMENTED",
                         f"执行模式 {settings.execution_mode} 在 P2 落地")
    if task.operation not in ALLOWED_OPS:
        raise MediaError("MEDIA_VALIDATION",
                         f"operation 只能是 {' / '.join(ALLOWED_OPS)}，收到：{task.operation!r}")

    req = task.request
    prompt = str(req.get("prompt") or "").strip()
    if not prompt:
        raise MediaError("MEDIA_VALIDATION", "缺少 prompt（正向提示词）")
    count = int(req.get("count") or 1)
    if not 1 <= count <= MAX_COUNT:
        raise MediaError("MEDIA_VALIDATION", f"count 只能是 1-{MAX_COUNT}，收到：{count}")
    ratio = str(req.get("ratio") or "1:1")
    seed = req.get("seed")

    sample = ASSETS_DIR / SAMPLE["image"]
    if not sample.is_file():
        raise MediaError("MEDIA_MODEL_NOT_FOUND",
                         f"fixture 样例资产缺失：{sample}（仓库应自带）")

    artifact_dir = settings.artifacts_dir / task.task_id
    artifact_dir.mkdir(parents=True, exist_ok=True)
    artifact_id = f"art-{uuid.uuid4().hex[:12]}"
    dest = artifact_dir / f"{artifact_id}.png"
    shutil.copyfile(sample, dest)
    data = dest.read_bytes()

    return {
        "id": artifact_id,
        "file": str(dest),
        "size": len(data),
        "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "seed": seed if seed is not None else int(time.time()),
        "fixture": True,
        "note": f"fixture 产物（固定样例；count={count}、ratio={ratio} 仅做校验不改变输出）",
    }
