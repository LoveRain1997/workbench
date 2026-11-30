# -*- coding: utf-8 -*-
"""服务模式设置（设置页「服务模式」区块的唯一权威源）。

2026-11-30 用户需求：设置里勾选「本地服务模式」支持浏览器 / 局域网访问。
- lan_mode=False（默认）：host=127.0.0.1——仅本机访问；
- lan_mode=True：host=0.0.0.0——浏览器直接打开 http://<ip>:9100、局域网其他设备可访问。
- host 决策链：环境变量 WB_HOST（部署覆盖）> 本文件 lan_mode > 默认 127.0.0.1。
"""
from __future__ import annotations

import os
import socket
from pathlib import Path

import yaml

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
CONFIG_PATH = Path(os.environ.get("WB_SERVER_SETTINGS") or
                   WORKBENCH_ROOT / "config" / "server-settings.yaml")


def load() -> dict:
    if CONFIG_PATH.is_file():
        try:
            data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        except Exception:                                  # noqa: BLE001
            data = {}
        return {"lan_mode": bool(data.get("lan_mode"))}
    return {"lan_mode": False}


def save(lan_mode: bool) -> dict:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(yaml.safe_dump({"lan_mode": bool(lan_mode)},
                                          allow_unicode=True, sort_keys=False),
                           encoding="utf-8")
    return load()


def host() -> str:
    """host 决策链：WB_HOST 环境变量 > server-settings.yaml lan_mode > 127.0.0.1。"""
    env = os.environ.get("WB_HOST")
    if env:
        return env
    return "0.0.0.0" if load()["lan_mode"] else "127.0.0.1"


def lan_addresses(port: int = 9100) -> list[str]:
    """本机所有局域网 IPv4（勾选后给用户可复制的访问地址）。"""
    out = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in out:
                out.append(ip)
    except Exception:                                      # noqa: BLE001
        pass
    return [f"http://{ip}:{port}" for ip in out]
