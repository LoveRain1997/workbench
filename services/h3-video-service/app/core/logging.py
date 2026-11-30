# -*- coding: utf-8 -*-
"""结构化日志：三 ID 关联（实施文档 §7.3 / §11）。

每条任务相关日志都带 ``workbench_job_id`` / ``media_task_id`` / ``engine_request_id``，
外加 vendor revision、execution mode——出问题能从 Workbench 一路对到 Engine。
绝不记录 Secret（本服务不持有任何 Secret）。
"""

from __future__ import annotations

import logging
import sys

from app.core.config import Settings

# 三 ID 之外，任务日志的公共字段
CONTEXT_FIELDS = ("workbench_job_id", "media_task_id", "engine_request_id",
                  "execution_mode", "source_revision", "vram_profile")


def setup_logging(settings: Settings) -> logging.Logger:
    settings.ensure_dirs()
    logger = logging.getLogger(f"h3.{settings.service}")
    if logger.handlers:
        return logger
    logger.setLevel(settings.log_level)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s"
        + ("" if sys.stderr.isatty() else ""), "%H:%M:%S")

    for handler in (logging.StreamHandler(sys.stderr),
                    logging.FileHandler(settings.logs_dir / "service.log",
                                        encoding="utf-8")):
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    logger.propagate = False
    return logger


def log_task(logger: logging.Logger, level: int, msg: str, /, **context) -> None:
    """带三 ID 上下文的任务日志。空值字段不打印。"""
    bits = [f"{k}={context[k]}" for k in CONTEXT_FIELDS if context.get(k)]
    logger.log(level, f"{msg}{'  [' + ' '.join(bits) + ']' if bits else ''}")
