# -*- coding: utf-8 -*-
"""job 表 + 统一进度协议（MVP-1 稳健层核心）。

协议（前端轮询 GET /api/jobs/{id} 渲染 el-progress + 当前步骤文案 + 日志流）：

    job 行 = {jobId, taskId, id(=jobId 别名), kind, project, stage, label,
              status: running|done|error, done: bool,
              progress: {stage, step, done, total, detail},   ← 统一进度协议
              log: ["[HH:MM:SS] …"]（job 内人类可读流水，≤500 行）,
              error: {code, hint, detail} | None,             ← 统一错误协议
              result, createdAt, updatedAt}

- 管线代码在阶段内打点：jobs.report(stage, step, done, total, detail)
  （shuohao 各阶段 / 分镜 / 出图 / 配音 / 合成全走这一个出口；
    无 job 上下文时安全 no-op，同步端点直跑不受影响）
- jobs.note(detail)：长调用中的心跳，只刷新 detail 不动 x/y
- jobs.logline(msg)：job 内日志流 + wb.log 双写（task_id 自动串联）
- 每个 job 一个 task_id：worker 线程全程 task_scope —— 日志按任务串联
- 快照 logs/jobs.json（原子写），进程重启后最近任务可查
"""

import json
import logging
import os
import tempfile
import threading
import time
import traceback
import uuid
from contextvars import ContextVar
from pathlib import Path

from robust import errors as wb_errors
from robust.logsetup import new_task_id, task_scope

log = logging.getLogger("workbench.jobs")

JOBS_FILE = Path(os.environ.get("WB_DATA_DIR") or Path(__file__).parent.parent) / "logs" / "jobs.json"
MAX_KEEP = 60                     # 内存与快照只留最近 N 条
LOG_MAX = 500                     # job 日志流上限
RESULT_MAX_JSON = 20000           # result 超 20KB 只存摘要（产物走各阶段落盘，不占 job 表）
PARAMS_MAX_JSON = 8000            # params 超 8KB 只存 _too_large 标记（重跑端点按它诚实拒绝）

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_order: list[str] = []

# ---- 运行期增强态（内存 only：不进快照——重启后任务已死，思维链/提示词无续看价值）----
THINK_MAX = 40000                # 思维链滚动缓冲：只保最新 40k 字符
PROMPT_PREVIEW_CHARS = 8000      # 实际提交提示词的预览长度（全文走单元记录 prompt_sent）
_thinking: dict[str, str] = {}   # jobId → 滚动思维链
_prompts: dict[str, dict] = {}   # jobId → 最近一次实际提交的提示词元数据

_current: ContextVar = ContextVar("wb_job", default=None)


class JobCancelled(Exception):
    """用户请求停止生成（worker 在安全点检查后抛出；job 终态=cancelled，不算错误）。"""


def request_cancel(job_id: str) -> dict:
    """请求停止运行中的任务（幂等；只对当前进程内存里的 running 任务有效）。"""
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return {"ok": False, "reason": "任务不存在或已过保留期"}
        if job.get("done") or job.get("status") != "running":
            return {"ok": False, "reason": f"任务已是终态（{job.get('status')}）"}
        job["cancel_requested"] = True
        job["progress"]["detail"] = "已请求停止——等待当前调用到安全点后退出"
        job["updatedAt"] = _now()
        _persist()
    log.info("job[%s] 收到停止请求", job_id)
    return {"ok": True, "reason": "已请求停止，等待安全点退出"}


def raise_if_cancelled() -> None:
    """安全点检查：任务被标记取消则立即抛 JobCancelled（单元边界/LLM 流间隙调用）。"""
    job = _current.get()
    if job and job.get("cancel_requested") and not job.get("done"):
        raise JobCancelled(f"任务 {job['jobId']} 已被用户停止")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _persist() -> None:
    """快照落盘（原子写；调用方已持锁）。"""
    try:
        rows = [_jobs[jid] for jid in _order[-MAX_KEEP:]]
        JOBS_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(JOBS_FILE.parent), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"jobs": rows}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, JOBS_FILE)
    except Exception as e:  # noqa: BLE001 —— 快照失败不影响运行
        log.warning("job 快照写盘失败：%s", e)


def load_snapshot() -> None:
    """启动时恢复最近任务（只读展示，不会复跑）。

    重启残留：快照里 status=running 的行不可能还活着（内存线程随旧进程死了），
    启动时统一改判 error/done=true——否则前端会永远轮询一个不存在的工作线程。
    """
    if not JOBS_FILE.is_file():
        return
    try:
        rows = json.loads(JOBS_FILE.read_text(encoding="utf-8")).get("jobs", [])
        for r in rows:
            if isinstance(r, dict) and r.get("jobId"):
                if r.get("status") == "running" and not r.get("done"):
                    r["status"] = "error"
                    r["done"] = True
                    r["error"] = {"code": "INTERRUPTED",
                                  "hint": "后端重启导致任务中断（重启前正在跑的任务统一改判，不会复跑）。",
                                  "detail": "请重新点击运行：补齐缺失视图自动跳过已有图；批量包批会自动续跑（跳过中断前已完成的对象，60 分钟内有效）。"}
                    r.setdefault("log", []).append(
                        f"[{_now()}] 任务被后端重启中断（改判 error，未复跑）")
                _jobs[r["jobId"]] = r
                _order.append(r["jobId"])
    except Exception as e:  # noqa: BLE001
        log.warning("job 快照读取失败（忽略）：%s", e)


def current_job() -> dict | None:
    return _current.get()


def report(stage: str, step: str, done: int = 0, total: int = 0, detail: str = "") -> None:
    """管线阶段内打点（统一进度协议的唯一出口）。"""
    job = _current.get()
    if not job:
        return
    with _lock:
        job["progress"] = {"stage": stage, "step": step, "done": int(done),
                           "total": int(total), "detail": str(detail)[:200]}
        job["stage"] = stage
        job["updatedAt"] = _now()
        _persist()


def note(detail: str) -> None:
    """轻量心跳：只刷新 detail 与时间戳（长 LLM 调用/脚本校验期间），不动 x/y。"""
    job = _current.get()
    if not job:
        return
    with _lock:
        job["progress"]["detail"] = str(detail)[:200]
        job["updatedAt"] = _now()
        _persist()


def logline(msg: str) -> None:
    """job 日志流（前端日志流展示）+ wb.log 双写（带 task_id）。"""
    job = _current.get()
    if not job:
        log.info("%s", msg)
        return
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    with _lock:
        job["log"].append(line)
        if len(job["log"]) > LOG_MAX:
            del job["log"][:len(job["log"]) - LOG_MAX]
        job["updatedAt"] = _now()
    log.info("job[%s/%s] %s", job["kind"], job["project"], msg)


def thinking_reset(label: str = "") -> None:
    """一轮新 LLM 调用开始：清空思维链滚动缓冲（前端从零重新滚动）。"""
    job = _current.get()
    if not job:
        return
    with _lock:
        _thinking[job["jobId"]] = ""
        job["updatedAt"] = _now()
    if label:
        log.info("job[%s] 思维链开始：%s", job["jobId"], label)


def push_thinking(delta: str) -> None:
    """思维链增量追加（llm.client 流式回调；高频调用——不落盘，只更新内存）。"""
    job = _current.get()
    if not job or not delta:
        return
    with _lock:
        buf = _thinking.get(job["jobId"], "") + delta
        _thinking[job["jobId"]] = buf[-THINK_MAX:]
        job["updatedAt"] = _now()


def set_prompt(label: str, system_chars: int, user_text: str, *,
               unit_id: str | None = None) -> None:
    """记录当前实际提交给 LLM 的提示词（前端「当前提示词」面板数据源）。

    全文已在单元记录 prompt_sent 落盘（projects/<pid>/records/）；此处存元数据
    + 预览（PROMPT_PREVIEW_CHARS），内存 only 不落盘。
    """
    job = _current.get()
    if not job:
        return
    with _lock:
        _prompts[job["jobId"]] = {
            "label": str(label)[:120],
            "unitId": unit_id,
            "systemChars": int(system_chars),
            "userChars": len(user_text),
            "preview": user_text[:PROMPT_PREVIEW_CHARS],
            "truncated": len(user_text) > PROMPT_PREVIEW_CHARS,
            "at": time.strftime("%H:%M:%S"),
        }
        job["updatedAt"] = _now()


def get(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return _snapshot(job) if job else None


def list_jobs(project: str | None = None, limit: int = 20) -> list[dict]:
    with _lock:
        rows = [_jobs[jid] for jid in reversed(_order[-MAX_KEEP:])]
        if project:
            rows = [r for r in rows if r.get("project") == project]
        return [_snapshot(r) for r in rows[:max(1, limit)]]


def _snapshot(job: dict) -> dict:
    """快照 + 合并运行期增强态（thinking/lastPrompt）。

    注意：调用方（get / list_jobs）已持 _lock——此处不可再取锁（非可重入，二次取会死锁，
    /api/jobs 卡死的根因），直接读共享 dict。
    """
    snap = json.loads(json.dumps(job, ensure_ascii=False))
    jid = snap.get("jobId")
    th = _thinking.get(jid)
    pr = _prompts.get(jid)
    if th is not None:
        snap["thinking"] = th
    if pr is not None:
        snap["lastPrompt"] = pr
    return snap


def _trim() -> None:
    while len(_order) > MAX_KEEP:
        old = _order.pop(0)
        _jobs.pop(old, None)
        _thinking.pop(old, None)
        _prompts.pop(old, None)


def submit(kind: str, project: str, fn, *, stage: str | None = None,
           label: str = "", params: dict | None = None) -> dict:
    """创建 job 并起 worker 线程跑 fn（fn 里用 report/note/logline 打点）。

    返回快照；接口层取 job_id/taskId 组响应。异常统一分类进 job.error（终态保证）。
    params 存进 job 行（含快照落盘）——调度中心「重跑」按钮按它同参数重放；
    超大参数只存 _too_large 标记，重跑端点诚实拒绝（不静默丢参数）。
    """
    job_id = f"j{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    stored_params: dict | None = None
    if isinstance(params, dict) and params:
        try:
            stored_params = params if len(json.dumps(params, ensure_ascii=False)) <= PARAMS_MAX_JSON \
                else {"_too_large": True}
        except (TypeError, ValueError):
            stored_params = None
    job = {"jobId": job_id, "id": job_id, "taskId": new_task_id("t"),
           "kind": kind, "project": project, "stage": stage,
           "label": label or stage or kind, "status": "running", "done": False,
           "params": stored_params,
           "progress": {"stage": stage or kind, "step": "排队", "done": 0,
                        "total": 0, "detail": ""},
           "log": [], "error": None, "result": None,
           "createdAt": _now(), "updatedAt": _now()}
    with _lock:
        _jobs[job_id] = job
        _order.append(job_id)
        _trim()
        _persist()
    threading.Thread(target=_run, args=(job, fn), name=f"wb-job-{job_id}", daemon=True).start()
    return _snapshot(job)


def _run(job: dict, fn) -> None:
    token = _current.set(job)
    with task_scope(job["taskId"]):
        logline(f"任务启动：{job['kind']} · 项目 {job['project']}"
                + (f" · 阶段 {job['stage']}" if job.get("stage") else ""))
        try:
            result = fn()
            with _lock:
                job["status"] = "done"
                job["done"] = True
                job["result"] = _fit_result(result)
                p = job["progress"]
                p["step"] = "完成"
                if p["total"] and p["done"] < p["total"]:
                    p["done"] = p["total"]
                p["detail"] = str(_summarize(result))[:200]
                job["updatedAt"] = _now()
                _persist()
            log.info("job 完成：%s（%s/%s）", _summarize(result),
                     job["progress"]["done"], job["progress"]["total"])
            _notify_end(job)
        except JobCancelled:
            # 用户停止：终态 cancelled（不算错误），已完成的单元缓存保留（断点续跑起点）
            with _lock:
                job["status"] = "cancelled"
                job["done"] = True
                job["error"] = {"code": "CANCELLED", "hint": "任务已被用户停止",
                                "detail": "已完成的单元缓存保留，重新执行将从断点继续（不重复烧 LLM）。"}
                p = job["progress"]
                p["step"] = "已停止"
                p["detail"] = "用户停止；已完成部分已缓存，可断点续跑"
                job["updatedAt"] = _now()
                _persist()
            logline("⏹ 任务已停止（用户请求）；已完成单元保留缓存，可断点续跑")
            log.info("job 取消：%s", job["jobId"])
            _notify_end(job)
        except Exception as e:  # noqa: BLE001 —— 兜底分类，job 表永远有终态
            we = wb_errors.classify(e)
            with _lock:
                job["status"] = "error"
                job["done"] = True
                job["error"] = {"code": we.code, "hint": we.hint, "detail": we.detail}
                job["updatedAt"] = _now()
                _persist()
            logline(f"✗ 失败 [{we.code}]：{we.detail.splitlines()[0] if we.detail else ''}")
            log.error("job 失败：%s [%s] %s\n%s", we.code, type(e).__name__, we.detail,
                      traceback.format_exc()[-1500:])
            _notify_end(job)
        finally:
            _current.reset(token)


def _notify_end(job: dict) -> None:
    """Windows 通知终态钩子（fail-open，永不影响任务主流程）。
    双通道去重见 glue.notify：UI 在线→前端 Web Notification；页面关闭→后端 WinRT Toast。"""
    try:
        from glue.notify import notify_job_end
        notify_job_end(job)
    except Exception:                                      # noqa: BLE001
        pass


def _fit_result(result) -> dict:
    try:
        if len(json.dumps(result, ensure_ascii=False)) <= RESULT_MAX_JSON:
            return result
    except (TypeError, ValueError):
        pass
    return {"truncated": True, "summary": _summarize(result)}


def _summarize(result) -> str:
    if isinstance(result, dict):
        keys = ("stage", "ok", "path", "file", "final", "seconds", "lines",
                "total", "failed", "kind", "shotId", "stages")
        hits = {k: result[k] for k in keys if k in result}
        if hits:
            return json.dumps(hits, ensure_ascii=False)
        return f"{len(result)} keys"
    return str(result)[:120]
