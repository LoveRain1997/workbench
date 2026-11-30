# -*- coding: utf-8 -*-
"""视频任务的 schema 校验（实施文档 §7.2 请求形状 + §19.2/§19.7 口径）。

- ``shot`` 字段按 §7.2：shotId / seconds / charRefs / sceneRefs / styleRefs / gridFile；
- ``chain``：链式生成的续接（prevVideo + guideFrames + noiseStrength）；
- 音频口径（§19.7.2.1，全局约束）：**声音一律由 H3 原生音轨直出**——
  本服务不做 TTS、不做后期配音；显存不足时降分辨率/时长/步数，不降音频组件。
"""

from __future__ import annotations

from app.core.errors import MediaError

ALLOWED_OPS = ("generate",)
CHAIN_MODES = ("video", "image", "none")


def validate_video_task(payload: dict) -> dict:
    """校验并返回规范化后的请求体。"""
    if not isinstance(payload, dict):
        raise MediaError("MEDIA_VALIDATION", "请求体必须是 JSON 对象")
    operation = str(payload.get("operation") or "")
    if operation not in ALLOWED_OPS:
        raise MediaError("MEDIA_VALIDATION",
                         f"operation 只能是 {' / '.join(ALLOWED_OPS)}，收到：{operation!r}")
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise MediaError("MEDIA_VALIDATION", "缺少 prompt（英文六段式 H3 prompt）")

    shot = payload.get("shot")
    if not isinstance(shot, dict):
        raise MediaError("MEDIA_VALIDATION", "缺少 shot 对象（shotId / seconds / 参考图）")
    shot_id = str(shot.get("shotId") or "").strip()
    if not shot_id:
        raise MediaError("MEDIA_VALIDATION", "shot.shotId 必填")
    for key in ("charRefs", "sceneRefs", "styleRefs"):
        refs = shot.get(key) or []
        if not isinstance(refs, list) or any(not isinstance(x, str) for x in refs):
            raise MediaError("MEDIA_VALIDATION", f"shot.{key} 必须是字符串数组")
    grid = shot.get("gridFile")
    if grid is not None and not str(grid).strip():
        raise MediaError("MEDIA_VALIDATION",
                         "shot.gridFile 为空（缺什么按规则标注缺失，不要给空串）")

    seconds = payload.get("seconds", shot.get("seconds"))
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or seconds <= 0:
        raise MediaError("MEDIA_VALIDATION", f"seconds 必须是正数，收到：{seconds!r}")
    for key in ("width", "height"):
        v = payload.get(key)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v <= 0):
            raise MediaError("MEDIA_VALIDATION", f"{key} 必须是正整数，收到：{v!r}")
    seed = payload.get("seed")
    if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool) or seed < 0):
        raise MediaError("MEDIA_VALIDATION", f"seed 必须是非负整数，收到：{seed!r}")

    chain = payload.get("chain") or {}
    if not isinstance(chain, dict):
        raise MediaError("MEDIA_VALIDATION", "chain 必须是对象")
    mode = str(chain.get("mode") or "none")
    if mode not in CHAIN_MODES:
        raise MediaError("MEDIA_VALIDATION",
                         f"chain.mode 只能是 {' / '.join(CHAIN_MODES)}，收到：{mode!r}")
    if mode != "none":
        prev = str(chain.get("prevVideo") or "").strip()
        if not prev:
            raise MediaError("MEDIA_VALIDATION", f"chain.mode={mode} 必须给 prevVideo")
        guide = int(chain.get("guideFrames") or 0)
        if guide < 0:
            raise MediaError("MEDIA_VALIDATION", "chain.guideFrames 必须是非负整数")
        noise = chain.get("noiseStrength")
        if noise is not None and (not isinstance(noise, (int, float))
                                  or isinstance(noise, bool) or not 0 <= noise <= 1):
            raise MediaError("MEDIA_VALIDATION",
                             "chain.noiseStrength 必须在 [0, 1] 内（链式尾帧加噪强度）")

    return {**payload, "operation": operation, "prompt": prompt, "shot": shot,
            "seconds": seconds, "chain": {**chain, "mode": mode}}


def video_requirements(payload: dict) -> dict:
    """把视频请求的领域字段推导成**档位协商的需求**（实施文档 §19.7.3）。

    - ``duration_seconds`` ← 顶层 ``seconds``；
    - ``reference_count`` ← charRefs + sceneRefs + styleRefs；
    - ``task``：有参考图/宫格 → ref2va（短剧多图参考）；链式/首帧图 → fl2va；否则 t2va；
    - 画布 ← ``width``/``height``。
    显式传的 ``requirements`` 在 tasks.py 里与其合并，显式值优先。
    """
    shot = payload.get("shot") or {}
    chain = payload.get("chain") or {}
    ref_count = sum(len(shot.get(k) or []) for k in ("charRefs", "sceneRefs", "styleRefs"))
    if ref_count > 0 or shot.get("gridFile"):
        task = "ref2va"
    elif chain.get("mode") != "none":
        task = "fl2va"
    else:
        task = "t2va"
    req: dict = {"duration_seconds": payload.get("seconds"),
                 "reference_count": ref_count, "task": task}
    w, h = payload.get("width"), payload.get("height")
    if w and h:
        req["max_width"], req["max_height"] = int(w), int(h)
    return req
