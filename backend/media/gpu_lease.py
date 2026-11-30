# -*- coding: utf-8 -*-
"""跨进程 GPU Lease（实施文档 §8.3）。

basalt 常驻占 15.6 GB 且不可改，**两个 H3 服务之间必须串行**：
文件锁实现跨进程 Lease，同一时刻只允许一个 Engine 占用 GPU。

- 锁是"尽力而为"：持有者崩溃后残留文件按 ``lease_timeout_s`` 过期强收；
- 只协调两个新服务之间——**不能宣称协调了 basalt**（文档原话）；
- Workbench 侧与 Engine 侧用同一把锁（路径来自 media-services.yaml）。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from media.config import MediaServicesConfig


class LeaseTimeout(TimeoutError):
    """等不到 Lease。``holder`` 是当前持有者信息，便于诊断谁占着 GPU。"""

    def __init__(self, lease_file: Path, holder: dict | None, timeout: float):
        self.holder = holder or {}
        super().__init__(f"等待 GPU Lease 超时（{timeout:.0f}s）：{lease_file}"
                         f"（当前持有者：{self.holder.get('role', '?')}"
                         f" pid={self.holder.get('pid', '?')}）")


class GpuLease:
    """文件锁 Lease。``acquire()`` 是 contextmanager：``with lease.acquire("image"): …``。"""

    def __init__(self, lease_file: Path | str, timeout_s: int = 3600,
                 *, poll_interval: float = 0.1):
        self.path = Path(lease_file)
        self.timeout_s = timeout_s
        self.poll_interval = poll_interval

    @classmethod
    def from_config(cls, cfg: MediaServicesConfig) -> "GpuLease":
        return cls(cfg.lease_file, cfg.lease_timeout_s)

    @contextmanager
    def acquire(self, role: str, *, timeout: float | None = None,
                on_wait=None):
        """拿到 Lease 才进块。``on_wait(seconds_left)`` 供调用方打等待日志。"""
        timeout = self.timeout_s if timeout is None else timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        me = {"role": role, "pid": os.getpid(),
              "acquired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "token": uuid.uuid4().hex[:8]}
        deadline = time.time() + timeout
        fd = None
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                holder = self._holder()
                if holder and self._expired(holder):
                    # 过期强收：持有者进程已死或超出租期。先删再抢（可能有竞态，
                    # 但 O_EXCL 保证同一时刻只有一个赢家）
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                if time.time() > deadline:
                    raise LeaseTimeout(self.path, holder, timeout)
                if on_wait:
                    on_wait(max(0.0, deadline - time.time()))
                time.sleep(self.poll_interval)
        try:
            os.write(fd, json.dumps(me).encode("utf-8"))
        finally:
            os.close(fd)
        try:
            yield me
        finally:
            try:
                current = self._holder()
                if current and current.get("token") == me["token"]:
                    self.path.unlink(missing_ok=True)
                # token 不一致 = 已被过期强收后别人持有：不动它
            except OSError:
                pass

    # ---- 内部 ----
    def _holder(self) -> dict | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _expired(self, holder: dict) -> bool:
        """持有者进程已死，或租期已过。"""
        pid = holder.get("pid")
        if pid and not _pid_alive(int(pid)):
            return True
        acquired = holder.get("acquired_at_ts")
        if acquired is None:
            return False                       # 老格式没有时间戳：只按进程存活判断
        return (time.time() - float(acquired)) > self.timeout_s


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True                            # 存在但无权发信号
    except OSError:
        return False
