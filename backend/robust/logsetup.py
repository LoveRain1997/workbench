# -*- coding: utf-8 -*-
"""统一日志：rotating file（logs/wb.log 5MB×5）+ task_id 串联 + 敏感信息脱敏。

- 格式：时间 | 级别 | 模块 | task=<task_id> | 消息（task_id 把一次 job / 一个请求
  的全部打点串成一条链，shuohao 阶段 / imgqueue / voice / compose 同格式）
- task_id 来自 ContextVar：HTTP 请求由中间件按请求注入；job worker 线程按 job 注入
- 脱敏复用 settings.sanitize_error / settings.mask：provider key 永不落日志
"""

import contextvars
import logging
import logging.handlers
import os
import re
import uuid
from contextlib import contextmanager
from pathlib import Path

from config import settings

LOG_DIR = Path(os.environ.get("WB_DATA_DIR") or Path(__file__).parent.parent) / "logs"
LOG_FILE = LOG_DIR / "wb.log"
MAX_BYTES = 5 * 1024 * 1024     # 单文件 5MB
BACKUPS = 5                     # 保留 wb.log.1 ~ wb.log.5

_task_id: contextvars.ContextVar[str] = contextvars.ContextVar("wb_task_id", default="-")


def current_task_id() -> str:
    return _task_id.get()


def new_task_id(prefix: str = "t") -> str:
    """短 task_id：日志里可读、可 grep。"""
    return f"{prefix}{uuid.uuid4().hex[:8]}"


@contextmanager
def task_scope(task_id: str):
    """作用域内所有日志带同一 task_id（线程内生效；worker 线程入口调用）。"""
    token = _task_id.set(task_id or "-")
    try:
        yield task_id
    finally:
        _task_id.reset(token)


class TaskIdFilter(logging.Filter):
    """给每条记录补 task=%(task_id)s 字段。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.task_id = _task_id.get()
        return True


_SECRET_RE = re.compile(r"Bearer|api[_-]?key|authorization|sk-[A-Za-z0-9]", re.I)


class SanitizeFilter(logging.Filter):
    """key 永不落日志：provider key 直替换（缓存，按 llm.yaml mtime 刷新）；
    命中敏感词再走 settings.sanitize_error 全量脱敏。脱敏失败不吞日志。"""

    _cache: dict = {"mtime": None, "keys": ()}

    @classmethod
    def _keys(cls) -> tuple:
        try:
            mt = settings.CONFIG_PATH.stat().st_mtime
            if mt != cls._cache["mtime"]:
                cls._cache = {"mtime": mt,
                              "keys": tuple(p.get("api_key") or ""
                                            for p in settings.load()["providers"])}
            return cls._cache["keys"]
        except Exception:  # noqa: BLE001 —— 配置读不到时宁可不脱敏也不挡日志
            return ()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            hit = False
            for k in self._keys():
                if k and k in msg:
                    msg = msg.replace(k, settings.mask(k))
                    hit = True
            if _SECRET_RE.search(msg):
                msg = settings.sanitize_error(msg)
                hit = True
            if hit:
                record.msg, record.args = msg, None
        except Exception:  # noqa: BLE001
            pass
        return True


_FMT = "%(asctime)s | %(levelname)s | %(name)s | task=%(task_id)s | %(message)s"


def _is_wb_file_handler(h: logging.Handler) -> bool:
    return (isinstance(h, logging.handlers.RotatingFileHandler)
            and Path(getattr(h, "baseFilename", "")).name == LOG_FILE.name)


def setup_logging(level: int = logging.INFO) -> None:
    """root logger 统一接管（幂等：重复调用不叠加 handler）。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    if any(_is_wb_file_handler(h) for h in root.handlers):
        return

    fmt = logging.Formatter(_FMT, datefmt="%Y-%m-%d %H:%M:%S")
    tid = TaskIdFilter()
    sanitize = SanitizeFilter()

    file_h = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    file_h.setLevel(level)
    file_h.setFormatter(fmt)
    for f in (tid, sanitize):
        file_h.addFilter(f)
    root.addHandler(file_h)

    stream_h = logging.StreamHandler()
    stream_h.setLevel(level)
    stream_h.setFormatter(fmt)
    stream_h.addFilter(tid)
    root.addHandler(stream_h)
