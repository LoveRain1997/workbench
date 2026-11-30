# -*- coding: utf-8 -*-
"""引擎真实进度追踪（2026-11-29「应该有办法知道真实进度」）。

原理：ComfyUI 采样/装载进度条 = tqdm。在服务进程内对 tqdm.std.tqdm 打类级
方法补丁（update/close）——任何子类（tqdm.auto/notebook）调用时都经由本类，
无需赶在节点 import 之前安装，两次引擎自举之间也不丢。

暴露：snapshot() 返回最近活动条（60s 内有更新才算活——采样一步 ~9s，
两条不同 bar 切换（装载→采样）自然跟随最新的）。

纪律：补丁内任何异常吞掉（进度追踪永不影响生成）。
"""

import threading
import time

_lock = threading.Lock()
_cur = {}                                    # {"desc","n","total","elapsed_s","eta_s","ts","closed"}
_installed = False


def _record(bar) -> None:
    try:
        fd = bar.format_dict or {}
        n = fd.get("n")
        total = fd.get("total")
        if total is None or not total:
            return
        rate = fd.get("rate")                                # it/s（tqdm 滑动平均）
        eta = (float(total - n) / rate) if (rate and rate > 0) else None
        with _lock:
            _cur.clear()
            _cur.update({
                "desc": str(bar.desc or "").strip("[]"),
                "n": int(n),
                "total": int(total),
                "elapsed_s": round(float(fd.get("elapsed") or 0.0), 1),
                "eta_s": (round(eta, 1) if eta is not None else None),
                "ts": time.monotonic(),
                "closed": False,
            })
    except Exception:                                      # noqa: BLE001
        pass


def install() -> None:
    """进程级安装（幂等）：对 tqdm.std.tqdm 打类级补丁。"""
    global _installed
    if _installed:
        return
    try:
        import tqdm.std

        _orig_update = tqdm.std.tqdm.update
        _orig_close = tqdm.std.tqdm.close

        def _update(self, n=1):
            _orig_update(self, n)
            _record(self)

        def _close(self):
            try:
                with _lock:
                    if _cur:
                        _cur["closed"] = True
            except Exception:                              # noqa: BLE001
                pass
            _orig_close(self)

        tqdm.std.tqdm.update = _update
        tqdm.std.tqdm.close = _close
        _installed = True
    except Exception:                                      # noqa: BLE001
        pass


def snapshot() -> dict | None:
    """最近活动进度（60s 内有更新；closed 超 5s 不再返回——完成态留给 health model_state）。"""
    install()
    with _lock:
        if not _cur:
            return None
        age = time.monotonic() - _cur.get("ts", 0.0)
        if _cur.get("closed") and age > 5.0:
            return None
        if not _cur.get("closed") and age > 60.0:
            return None
        out = dict(_cur)
    try:
        out["pct"] = round(out["n"] * 100.0 / max(1, out["total"]), 1)
    except Exception:                                      # noqa: BLE001
        out["pct"] = None
    return out
