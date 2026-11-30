# -*- coding: utf-8 -*-
"""拉起 ComfyUI Server（Generation Runtime Rev.2 清爽对接的配套启动器）。

Generation Runtime 只对接 ComfyUI Server（HttpComfyDriver），本脚本负责把
本机已有的 ComfyUI 源码 + 模型仓按 ``backend/config/paths.yaml`` 的配置拉起：

    python scripts/start_comfyui_server.py [--port 8188] [--python PATH]
        [--comfyui PATH] [--models-config PATH] [--check]

模型仓路径引用（不复制模型）；``--check`` 只做前置体检不启动。
通用化：全部路径可传参，缺省读 paths.yaml。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

from config import paths  # noqa: E402


def resolve(*, comfyui: str | None, models_config: str | None) -> dict:
    comfy_dir = Path(comfyui) if comfyui else paths.engine_core_dir()
    mc = Path(models_config) if models_config else \
        Path(__file__).resolve().parent.parent / "engine_m1" / "comfyui_models.yaml"
    return {"comfyui": comfy_dir, "main": comfy_dir / "main.py", "models_config": mc}


def precheck(info: dict) -> list[str]:
    problems = []
    if not info["main"].is_file():
        problems.append(f"ComfyUI 源码不存在：{info['comfyui']}（缺 main.py）")
    if not info["models_config"].is_file():
        problems.append(f"模型仓挂载配置不存在：{info['models_config']}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="拉起 ComfyUI Server（供 Generation Runtime 对接）")
    ap.add_argument("--port", type=int, default=8188)
    ap.add_argument("--python", default=sys.executable, help="ComfyUI 运行解释器")
    ap.add_argument("--comfyui", default=None, help="ComfyUI 源码目录（缺省读 paths.yaml）")
    ap.add_argument("--models-config", default=None, help="extra-model-paths-config yaml")
    ap.add_argument("--check", action="store_true", help="只做前置体检，不启动")
    args = ap.parse_args()

    info = resolve(comfyui=args.comfyui, models_config=args.models_config)
    print(f"ComfyUI 源码: {info['comfyui']}")
    print(f"模型仓挂载: {info['models_config']}")
    problems = precheck(info)
    if problems:
        for p in problems:
            print(f"[缺失] {p}")
        return 2
    print("[ok] 前置体检通过")
    if args.check:
        return 0

    cmd = [args.python, str(info["main"]),
           "--port", str(args.port),
           "--extra-model-paths-config", str(info["models_config"])]
    print("[启动]", " ".join(cmd))
    env = dict(os.environ)
    try:
        return subprocess.call(cmd, env=env, cwd=str(info["comfyui"]))
    except KeyboardInterrupt:
        print("\n[停止] ComfyUI Server")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
