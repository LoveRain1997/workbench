# -*- coding: utf-8 -*-
"""任务状态机 + 持久化（实施文档 §7.1 / §10）。

状态：``queued → running → completed | failed | cancelled | interrupted``。
- 每次状态变更原子落盘（``data/tasks/<task_id>.json``）——进程重启后任务历史仍在；
- **幂等只认显式 ``idempotency_key``**：命中未完成任务或已完成任务原样返回，
  绝不自动重发（禁止事项 10）；失败/取消的旧任务不阻塞同 key 的新提交；
- ``interrupted``：进程重启时，把落盘状态还是 queued/running 的任务标记为 interrupted——
  诚实上报"服务重启打断了我"，而不是假装没发生过。
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from app.core.errors import MediaError

STATUSES = ("queued", "running", "completed", "failed", "cancelled", "interrupted")
TERMINAL = ("completed", "failed", "cancelled", "interrupted")


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


@dataclass
class Task:
    task_id: str
    kind: str                              # image | video
    operation: str
    request: dict                          # 原始请求（不含 Secret；本服务不持有）
    idempotency_key: str | None = None
    workbench_job_id: str | None = None
    engine_request_id: str | None = None
    status: str = "queued"
    progress: float = 0.0
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    started_at: float | None = None
    finished_at: float | None = None
    artifact: dict | None = None
    error: dict | None = None
    effective_profile: str = ""
    profile_negotiation: str = ""
    warnings: list = field(default_factory=list)

    @property
    def elapsed_s(self) -> float | None:
        if self.started_at is None:
            return None
        return round((self.finished_at or _now()) - self.started_at, 3)

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id, "kind": self.kind, "operation": self.operation,
            "status": self.status, "progress": self.progress,
            "request": self.request,
            "idempotency_key": self.idempotency_key,
            "workbench_job_id": self.workbench_job_id,
            "engine_request_id": self.engine_request_id,
            "effective_profile": self.effective_profile,
            "profile_negotiation": self.profile_negotiation,
            "warnings": list(self.warnings),
            "artifact": self.artifact, "error": self.error,
            "created_at": _iso(self.created_at), "updated_at": _iso(self.updated_at),
            "started_at": _iso(self.started_at), "finished_at": _iso(self.finished_at),
            "elapsed_s": self.elapsed_s,
        }


class TaskStore:
    """线程安全的任务表。持久化在 ``tasks_dir``，进程重启后可读历史。"""

    def __init__(self, tasks_dir: Path, kind: str):
        self.dir = Path(tasks_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.kind = kind
        self._lock = threading.Lock()
        self._tasks: dict[str, Task] = {}
        self._by_key: dict[str, str] = {}
        self._load_existing()

    # ---- 创建 / 幂等 ----
    def create(self, operation: str, request: dict, *, idempotency_key: str | None,
               workbench_job_id: str | None, effective_profile: str,
               profile_negotiation: str, warnings: list | None = None) -> tuple[Task, bool]:
        """返回 ``(task, replayed)``。幂等命中未完成任务或已完成任务 → 原样返回。"""
        with self._lock:
            if idempotency_key:
                old_id = self._by_key.get(idempotency_key)
                if old_id:
                    old = self._tasks.get(old_id)
                    if old is not None and old.status in ("queued", "running", "completed"):
                        return old, True
            task_id = f"{self.kind}-{uuid.uuid4().hex[:12]}"
            task = Task(
                task_id=task_id, kind=self.kind, operation=operation, request=request,
                idempotency_key=idempotency_key, workbench_job_id=workbench_job_id,
                effective_profile=effective_profile,
                profile_negotiation=profile_negotiation,
                warnings=list(warnings or []))
            self._tasks[task_id] = task
            if idempotency_key:
                self._by_key[idempotency_key] = task_id
            self._save(task)
            return task, False

    # ---- 状态迁移 ----
    def mark_running(self, task_id: str, engine_request_id: str) -> Task:
        with self._lock:
            task = self._get(task_id)
            if task.status not in ("queued",):
                raise MediaError("MEDIA_CONFLICT",
                                 f"任务状态为 {task.status}，不能开始执行")
            task.status = "running"
            task.started_at = _now()
            task.engine_request_id = engine_request_id
            self._save(task)
            return task

    def mark_completed(self, task_id: str, artifact: dict) -> Task:
        with self._lock:
            task = self._get(task_id)
            if task.status != "running":
                raise MediaError("MEDIA_CONFLICT",
                                 f"任务状态为 {task.status}，不能完成")
            task.status = "completed"
            task.progress = 1.0
            task.finished_at = _now()
            task.artifact = artifact
            self._save(task)
            return task

    def mark_failed(self, task_id: str, code: str, message: str) -> Task:
        with self._lock:
            task = self._get(task_id)
            if task.status in TERMINAL:
                return task                    # 已终态：不覆盖（保留第一次的结论）
            task.status = "failed"
            task.finished_at = _now()
            task.error = {"code": code, "message": message}
            self._save(task)
            return task

    def cancel(self, task_id: str) -> Task:
        with self._lock:
            task = self._get(task_id)
            if task.status in TERMINAL:
                raise MediaError("MEDIA_CONFLICT",
                                 f"任务已是终态 {task.status}，不能取消")
            task.status = "cancelled"
            task.finished_at = _now()
            self._save(task)
            return task

    def mark_interrupted(self, task_id: str) -> None:
        """进程重启恢复：上次没跑完的诚实标记为 interrupted。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.status in TERMINAL:
                return
            task.status = "interrupted"
            task.error = {"code": "MEDIA_TASK_INTERRUPTED",
                          "message": "服务在任务执行期间重启，任务被打断；"
                                     "用原 idempotency_key 重发可恢复"}
            task.finished_at = _now()
            self._save(task)

    # ---- 查询 ----
    def get(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def all_tasks(self) -> list[Task]:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda t: t.created_at)

    # ---- 内部 ----
    def _get(self, task_id: str) -> Task:
        task = self._tasks.get(task_id)
        if task is None:
            raise MediaError("MEDIA_OUTPUT_MISSING", f"任务不存在：{task_id}")
        return task

    def _save(self, task: Task) -> None:
        task.updated_at = _now()
        path = self.dir / f"{task.task_id}.json"
        tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(task.to_dict(), ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(path)

    def _load_existing(self) -> None:
        """进程重启：读回历史任务；未跑完的标记 interrupted（§10 断点恢复）。"""
        for path in sorted(self.dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                task = Task(
                    task_id=data["task_id"], kind=data.get("kind") or self.kind,
                    operation=data.get("operation") or "", request=data.get("request") or {},
                    idempotency_key=data.get("idempotency_key"),
                    workbench_job_id=data.get("workbench_job_id"),
                    engine_request_id=data.get("engine_request_id"),
                    status=data.get("status") or "queued",
                    progress=float(data.get("progress") or 0),
                    artifact=data.get("artifact"), error=data.get("error"),
                    effective_profile=data.get("effective_profile") or "",
                    profile_negotiation=data.get("profile_negotiation") or "",
                    warnings=list(data.get("warnings") or []))
                self._tasks[task.task_id] = task
                if task.idempotency_key:
                    self._by_key[task.idempotency_key] = task.task_id
                self.mark_interrupted(task.task_id)
            except Exception:
                continue                        # 单个损坏文件不拖垮服务启动
