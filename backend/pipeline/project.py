# -*- coding: utf-8 -*-
"""项目级设置（导入小说时定死，全链只读）：画幅/清晰度档/单镜时长上限。

PM 定案（用户）：这三个参数是**项目的出生设定**，分镜门、首帧尺寸、H3 段长、
成片合成全部从这里读——不散落在各步骤各自猜。
"""

import json
import logging
from pathlib import Path

log = logging.getLogger("workbench.project")

TIERS = {"low": 128, "hd": 512}          # 面积基准（base²）：low=验证/省卡档，hd=正式档
DEFAULTS = {"aspect": "9:16", "tier": "low", "maxShotSeconds": 15, "mode": "demo"}


def path(project_root: Path) -> Path:
    return project_root / "project.json"


def load(project_root: Path) -> dict:
    p = path(project_root)
    if p.is_file():
        cfg = json.loads(p.read_text(encoding="utf-8"))
    else:
        cfg = dict(DEFAULTS)
        save(project_root, cfg)
    cfg["tier_base"] = TIERS.get(cfg.get("tier"), TIERS["low"])
    return cfg


def save(project_root: Path, cfg: dict) -> None:
    out = {k: cfg[k] for k in ("aspect", "tier", "maxShotSeconds") if k in cfg}
    project_root.mkdir(parents=True, exist_ok=True)
    path(project_root).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("项目设置：%s", out)


def validate_shot_seconds(seconds: float, cfg: dict) -> bool:
    """单镜时长门（固化）：超过项目上限直接拒——分镜阶段的质量门之一。"""
    return seconds <= cfg.get("maxShotSeconds", 15)
