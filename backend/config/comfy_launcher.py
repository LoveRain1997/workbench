# -*- coding: utf-8 -*-
"""ComfyUI 自动拉起配置（2026-11-30 用户定案：comfyapi 模式不用先手动开 CF）。

存储：config/comfy-launcher/settings.yaml = {install_dir, extra_args, enabled}。
pid/日志放 config/comfy-launcher/（supervisor 注入 WB_COMFY_STATE_DIR 给引擎）。

拉起本体在 h3_shared/comfy_autolaunch.py（backend 与引擎进程共用）——
引擎提交前探活失败 → 读 env → ensure_running。"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
CFG_DIR = Path(__file__).parent / "comfy-launcher"
CONFIG_PATH = CFG_DIR / "settings.yaml"
STATE_DIR = CFG_DIR


def load() -> dict:
    if CONFIG_PATH.is_file():
        try:
            d = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        except Exception:                                  # noqa: BLE001
            d = {}
        return {"install_dir": str(d.get("install_dir") or ""),
                "extra_args": str(d.get("extra_args") or ""),
                "enabled": bool(d.get("enabled"))}
    return {"install_dir": "", "extra_args": "", "enabled": False}


def save(patch: dict) -> dict:
    cur = load()
    ins = str((patch or {}).get("install_dir") if patch.get("install_dir") is not None
              else cur["install_dir"]).strip()
    args = str((patch or {}).get("extra_args") if patch.get("extra_args") is not None
               else cur["extra_args"]).strip()
    enabled = bool(patch.get("enabled")) if patch and "enabled" in patch else cur["enabled"]
    if enabled and not ins:
        raise ValueError("开启自动拉起前请先填 ComfyUI 安装目录")
    data = {"install_dir": ins, "extra_args": args, "enabled": enabled}
    CFG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                           encoding="utf-8")
    return data


def dir_() -> Path:
    """工作流目录风格接口（supervisor 注入用）。"""
    return STATE_DIR


def env() -> dict:
    """引擎进程需要的环境变量（supervisor spawn 时合并）。"""
    cfg = load()
    if not (cfg["enabled"] and cfg["install_dir"]):
        return {"WB_COMFY_STATE_DIR": str(STATE_DIR)}
    return {"WB_COMFY_STATE_DIR": str(STATE_DIR),
            "WB_COMFY_LAUNCH_ENABLED": "1",
            "WB_COMFY_INSTALL_DIR": cfg["install_dir"],
            "WB_COMFY_ARGS": cfg["extra_args"]}
