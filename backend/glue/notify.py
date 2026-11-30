# -*- coding: utf-8 -*-
"""Windows 标准通知渠道（2026-11-29 用户规划定案）。

双通道互补去重——同一条事件只会从一条通道弹出：
· 前端通道（浏览器 / Electron 桌面 exe 都支持 HTML5 Notification）：页面开着时
  由 pollJob 观察到状态迁移 → `new Notification()`（点击跳转对应页面）；
  api.py 的 jobs 轮询端点顺手 touch_ui() 标记「UI 在线」。
· 后端通道（页面关了也能收到）：UI 最近 25s 内没有任何轮询 → 本模块发
  WinRT Toast（PowerShell 5.1 自带投影，零 pip 依赖，进程发完即退零常驻）。

纪律：
· fail-open——通知任何失败只 logline 一行，绝不影响任务主流程；
· 防刷屏——成功通知只对耗时 >60s 的任务发（失败/停止必发）+ 同内容 10s 去重；
· 配置在全局设置 notify 块（llm.yaml 同文件），默认：长任务完成开、失败开、引擎事件关。
"""

import base64
import json
import logging
import subprocess
import threading
import time

log = logging.getLogger("workbench.notify")

_UI_RECENT_S = 25.0          # 最近一次 UI 轮询距今小于该值 = 页面在线（前端通道负责）
_DONE_MIN_S = 60.0           # 成功通知最低耗时（防秒级 LLM 调用刷屏）
_DEDUP_S = 10.0
_PS_NO_WINDOW = 0x08000000

_lock = threading.Lock()
_last_ui_poll = 0.0
_last_sent = {}              # digest -> ts（去重）


def touch_ui() -> None:
    """UI 轮询心跳（api.py 的 /api/jobs 等端点调用）：标记「有页面在线」。"""
    global _last_ui_poll
    with _lock:
        _last_ui_poll = time.monotonic()


def _config() -> dict:
    """全局设置 notify 块（缺省=推荐值）。"""
    try:
        from config import settings as cfg
        n = (cfg.load() or {}).get("notify") or {}
    except Exception:                                      # noqa: BLE001 —— 读不到按默认
        n = {}
    return {
        "enabled": bool(n.get("enabled", True)),
        "on_job_done": bool(n.get("on_job_done", True)),
        "on_job_error": bool(n.get("on_job_error", True)),
        "on_engine_event": bool(n.get("on_engine_event", False)),
    }


def _ui_recent() -> bool:
    with _lock:
        return (time.monotonic() - _last_ui_poll) < _UI_RECENT_S


def _deduped(digest: str) -> bool:
    now = time.monotonic()
    with _lock:
        if now - _last_sent.get(digest, 0.0) < _DEDUP_S:
            return False
        _last_sent[digest] = now
        if len(_last_sent) > 64:                            # 防增长
            for k in list(_last_sent)[:-32]:
                _last_sent.pop(k, None)
    return True


def win_toast(title: str, body: str, launch_url: str = "") -> bool:
    """WinRT Toast（通知中心标准渠道，Win10/11）。零依赖零常驻；失败返回 False。

    AppId 用 PowerShell 的已知 AppId——无需应用注册即可出现在通知中心。"""
    try:
        def esc(s: str) -> str:
            return (str(s or "")).replace("&", "&amp;").replace("<", "&lt;") \
                                 .replace(">", "&gt;").replace('"', "&quot;")
        launch = esc(launch_url)
        xml = (
            '<toast activationType="protocol" launch="%s">'
            '<visual><binding template="ToastGeneric">'
            "<text>%s</text><text>%s</text>"
            "</binding></visual></toast>" % (launch, esc(title), esc(body))
        )
        ps = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications,"
            " ContentType = WindowsRuntime] | Out-Null;\n"
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument,"
            " ContentType = WindowsRuntime] | Out-Null;\n"
            "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument;\n"
            f"$doc.LoadXml('{xml.replace(chr(39), chr(39) * 2)}');\n"
            "$t = New-Object Windows.UI.Notifications.ToastNotification($doc);\n"
            "$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';\n"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show($t);"
        )
        enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
            creationflags=_PS_NO_WINDOW, close_fds=True)
        return True
    except Exception as e:                                  # noqa: BLE001 —— fail-open
        log.warning("WinRT toast 发送失败（fail-open）：%s", e)
        return False


def notify_job_end(job: dict) -> None:
    """job 终态钩子（jobs._run 三处终态调用）：决定走哪条通道、防刷屏。"""
    try:
        c = _config()
        if not c["enabled"]:
            return
        status = str(job.get("status") or "")
        if status == "done" and not c["on_job_done"]:
            return
        if status in ("error", "cancelled") and not c["on_job_error"]:
            return
        started = job.get("startedAt") or job.get("updatedAt") or ""
        try:
            from datetime import datetime
            dur = max(0.0, (datetime.now() - datetime.strptime(
                str(job.get("startedAt")), "%Y-%m-%d %H:%M:%S")).total_seconds()) \
                if job.get("startedAt") else 0.0
        except Exception:                                  # noqa: BLE001
            dur = 0.0
        if status == "done" and dur < _DONE_MIN_S:
            return                                         # 短任务成功不通知（防刷屏）
        digest = f"{job.get('jobId')}|{status}"
        if not _deduped(digest):
            return
        project = str(job.get("project") or "")
        stage = str(job.get("stage") or job.get("kind") or "")
        url = f"http://localhost:9100/#/queue/{project}" if project else "http://localhost:9100/#/queue"
        if status == "done":
            title = f"✓ 生成完成 · {project or '任务'}"
            body = f"{stage} 跑了 {int(dur // 60)} 分 {int(dur % 60)} 秒"
        elif status == "cancelled":
            title = f"⏹ 任务已停止 · {project or '任务'}"
            err = (job.get("error") or {}).get("hint") or ""
            body = f"{stage} · 已完成部分保留缓存，可断点续跑" + (f"（{err}）" if err else "")
        else:
            err = job.get("error") or {}
            title = f"✗ 生成失败 · {project or '任务'}"
            body = f"{stage} [{err.get('code') or 'ERROR'}] {str(err.get('hint') or '')[:80]}"
        if _ui_recent():
            log.debug("UI 在线——交给前端通道（%s %s）", title, body)
            return
        win_toast(title, body, url)
    except Exception as e:                                  # noqa: BLE001 —— 钩子永不抛
        try:
            log.warning("notify_job_end 失败（fail-open）：%s", e)
        except Exception:                                  # noqa: BLE001
            pass
