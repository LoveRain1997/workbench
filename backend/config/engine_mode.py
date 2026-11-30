# -*- coding: utf-8 -*-
"""生成引擎模式（设置页「生成引擎」区块的唯一权威源）。

2026-11-30 用户定案「CF API 交互模式」：
- managed（默认）：内嵌双服务（8121/8122）本地 vendor 执行——现状行为；
- comfyapi：同一张编译图改投用户自己的 ComfyUI 原生 API
  （/upload/image → /prompt → /history → /view），产物取回后契约不变。
  引擎照常编译（WB_EXEC_MODE/WB_EXEC_URL 环境变量在服务 spawn 时注入）。

注意：模型与自定义节点必须在目标 ComfyUI 就位（H3 节点是 comfy_extras 内置；
VHS 视频输出需装 VideoHelperSuite）——设置页「自检」按钮逐类核对 object_info。
"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
CONFIG_PATH = Path(os.environ.get("WB_ENGINE_MODE") or
                   WORKBENCH_ROOT / "config" / "engine-mode.yaml")

DEFAULT_URL = "http://127.0.0.1:8188"


def load() -> dict:
    if CONFIG_PATH.is_file():
        try:
            data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        except Exception:                                  # noqa: BLE001
            data = {}
        mode = str(data.get("mode") or "managed")
        return {"mode": mode if mode in ("managed", "comfyapi") else "managed",
                "base_url": str(data.get("base_url") or DEFAULT_URL)}
    return {"mode": "managed", "base_url": DEFAULT_URL}


def save(patch: dict) -> dict:
    cur = load()
    mode = str((patch or {}).get("mode") or cur["mode"])
    url = str((patch or {}).get("base_url") or cur["base_url"]).strip() or DEFAULT_URL
    if mode not in ("managed", "comfyapi"):
        raise ValueError(f"未知引擎模式 {mode!r}（managed / comfyapi）")
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"ComfyUI 地址非法：{url!r}")
    data = {"mode": mode, "base_url": url}
    CONFIG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                           encoding="utf-8")
    return data


def service_env() -> dict:
    """spawn 媒体服务时注入的执行后端环境变量（managed → 空 dict）。"""
    cur = load()
    if cur["mode"] == "comfyapi" and cur["base_url"]:
        return {"WB_EXEC_MODE": "comfyapi", "WB_EXEC_URL": cur["base_url"]}
    return {}
