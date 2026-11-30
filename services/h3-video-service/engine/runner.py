# -*- coding: utf-8 -*-
"""Engine 推理入口（实施文档 §6.1 engine/runner.py）· 视频服务。

P1 只实现 **fixture 提供者**（§9）：不加载模型、不初始化 CUDA、不 import vendor；
产出**固定的样例 MP4**（按 H3 原生音轨形态生成：24 FPS + 32kHz 立体声，§19.7.2.1），
如实标 ``fixture: true``——不假装真实生成。

P2 在同一入口挂 ``comfy_vendor`` 提供者：vendor/comfy 的 FL2VA / Ref2VA +
video VAE (fp16) + audio VAE (**fp32**，任何档位不可省) + Turbo LoRA 调用链
（实施文档 §20.3），输出校验含 ffprobe 音轨检查（sample_rate=32000, channels=2）。
"""

from __future__ import annotations

import hashlib
import shutil
import uuid
from pathlib import Path

from app.core.errors import MediaError

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
SAMPLE = "sample.mp4"
# H3 原生：24 FPS 视频 + 32kHz 立体声（§19.7.2.1）
NATIVE_FPS = 24
NATIVE_AUDIO = {"sample_rate": 32000, "channels": 2}

ALLOWED_OPS = ("generate",)


def execute(task, settings) -> dict:
    """执行一个任务，返回 artifact 字典。**同步阻塞**——由监管器的单 worker 串行调用。"""
    if settings.execution_mode != "fixture":
        raise MediaError("MEDIA_NOT_IMPLEMENTED",
                         f"执行模式 {settings.execution_mode} 在 P2 落地")
    if task.operation not in ALLOWED_OPS:
        raise MediaError("MEDIA_VALIDATION",
                         f"operation 只能是 {' / '.join(ALLOWED_OPS)}，收到：{task.operation!r}")

    sample = ASSETS_DIR / SAMPLE
    if not sample.is_file():
        raise MediaError("MEDIA_MODEL_NOT_FOUND",
                         f"fixture 样例资产缺失：{sample}（仓库应自带）")

    artifact_dir = settings.artifacts_dir / task.task_id
    artifact_dir.mkdir(parents=True, exist_ok=True)
    artifact_id = f"art-{uuid.uuid4().hex[:12]}"
    dest = artifact_dir / f"{artifact_id}.mp4"
    shutil.copyfile(sample, dest)
    data = dest.read_bytes()

    req = task.request
    shot = req.get("shot") or {}
    return {
        "id": artifact_id,
        "file": str(dest),
        "size": len(data),
        "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "seconds": float(req.get("seconds") or 0),
        "frames": int(float(req.get("seconds") or 0) * NATIVE_FPS),
        "seed": req.get("seed"),
        "shot_id": shot.get("shotId"),
        "chain": req.get("chain") or {},
        # fixture 不跑 ffprobe 音轨校验（那是 P2 真实输出的验收项）；
        # 样例 MP4 本身按 H3 原生音轨形态（32kHz 立体声）生成
        "audio": {**NATIVE_AUDIO, "verified": False,
                  "note": "fixture 产物未做 ffprobe 校验"},
        "vram_peak_gb": None,
        "fixture": True,
        "note": "fixture 产物（固定样例，链式/参考图参数仅做校验不改变输出）",
    }
