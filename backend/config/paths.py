# -*- coding: utf-8 -*-
"""路径配置（自包含分发定案 Rev 3.1）。

硬规则：
- 代码零硬编码本机路径；模型仓/引擎源全走配置（config/paths.yaml）
- 模型文件永不复制——只路径引用（model_dirs 顺序=优先级）
- 引擎核心两态：dev=引用本机 ComfyUI 安装（快照未建）；dist=engine_snapshot 快照（自包含）
- 分发四件套：runtime/python + engine_snapshot + pylibs + plugins（build_runtime.py 产出）
"""

import logging
import os
from pathlib import Path

import yaml

log = logging.getLogger("workbench.paths")

CONFIG_PATH = Path(os.environ.get("WB_PATHS_YAML") or Path(__file__).parent / "paths.yaml")
BACKEND_DIR = Path(__file__).parent.parent
PROG = BACKEND_DIR.parent

_DEFAULTS = {
    # 运行期：模型仓（列表=优先级；大模型文件只路径引用）。
    # 2026-11-30 分发优化：默认指向项目内 models/（ComfyUI 结构），不再写死 E: 盘外部仓。
    # 设置页「模型设置」可改成任意路径；外部仓可用「一键链接」零拷贝接入。
    "model_dirs": [str(PROG / "models")],
    # 构建期源：本机 ComfyUI 安装（仅打包时提取引擎核心用；运行期不依赖）。
    # 留空 = 未配置，打包时用环境变量 WB_BUILD_COMFY_SRC 指定。
    "comfyui_source": os.environ.get("WB_BUILD_COMFY_SRC") or "",
    # 运行期引擎核心：快照存在→自包含用快照；不存在→dev 态用 comfyui_source
    "engine_snapshot": str(PROG / "engine_snapshot"),
    "pylibs": str(PROG / "pylibs"),
    "plugins": str(PROG / "plugins"),
    # 服务 runtime（vendor 模式 python 解释器；跟着包走）。
    "python_runtime": str(PROG / "services" / "runtime" / "python"),
}

_cache = None


def load() -> dict:
    global _cache
    if _cache is None:
        data = dict(_DEFAULTS)
        if CONFIG_PATH.is_file():
            user = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
            data.update({k: v for k, v in user.items() if v})
        data["engine_snapshot"] = str(Path(data["engine_snapshot"]))
        _cache = data
        # 引擎核心两态日志
        snap = Path(data["engine_snapshot"])
        mode = "snapshot(自包含)" if (snap / "nodes.py").is_file() else f"dev(引用本机 {data['comfyui_source']})"
        log.info("引擎核心态: %s", mode)
    return _cache


def model_dirs() -> list[Path]:
    return [Path(p) for p in load()["model_dirs"] if Path(p).is_dir()]


def engine_core_dir() -> Path:
    """引擎核心目录：快照优先（自包含），否则 dev 引用本机安装。"""
    snap = Path(load()["engine_snapshot"])
    if (snap / "nodes.py").is_file():
        return snap
    return Path(load()["comfyui_source"])


def is_selfcontained() -> bool:
    return (Path(load()["engine_snapshot"]) / "nodes.py").is_file()


def python_runtime() -> Path:
    return Path(load()["python_runtime"])
