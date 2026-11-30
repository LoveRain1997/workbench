# -*- coding: utf-8 -*-
"""任务接口：POST /v1/tasks、GET /v1/tasks/{id}、artifact 下载、取消（实施文档 §7.1）。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi import HTTPException
from fastapi.responses import FileResponse

from app.api.videos import validate_video_task, video_requirements
from app.controller.engine_supervisor import EngineSupervisor
from app.controller.task_store import TaskStore
from app.core.errors import MediaError


def build_tasks_router(store: TaskStore, supervisor: EngineSupervisor, settings) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["tasks"])

    @router.post("/tasks", status_code=201)
    def create_task(payload: dict, request: Request, response: Response):
        """创建媒体任务。

        - 显式 ``idempotency_key`` 命中未完成/已完成任务 → **200 原样返回**（不重发）；
        - 档位协商失败 → 422 ``MEDIA_INSUFFICIENT_VRAM``（不静默降档）。
        """
        try:
            normalized = validate_video_task(payload)
            # 视频请求的领域字段（时长/参考图/任务类型/画布）推导成协商需求；
            # 显式 requirements 覆盖推导值
            requirements = {**video_requirements(payload),
                            **(payload.get("requirements") or {})}
            profile, negotiation, warnings = supervisor.negotiate(
                {**payload, "requirements": requirements})
            task, replayed = store.create(
                normalized["operation"], normalized,
                idempotency_key=payload.get("idempotency_key"),
                workbench_job_id=payload.get("workbench_job_id"),
                effective_profile=profile, profile_negotiation=negotiation,
                warnings=warnings)
        except MediaError as exc:
            raise HTTPException(status_code=exc.http_status, detail=exc.to_body()) from exc
        if replayed:
            response.status_code = 200               # 幂等重放不是新资源
        body = {**task.to_dict(), "idempotent_replay": replayed}
        if not replayed:
            try:
                supervisor.submit(task, store)
            except MediaError as exc:
                # Engine 无法启动时任务不能永远卡在 queued：如实标记失败
                store.mark_failed(task.task_id, exc.code, exc.message)
                raise HTTPException(status_code=exc.http_status, detail=exc.to_body()) from exc
        return body

    @router.get("/tasks/{task_id}")
    def get_task(task_id: str):
        task = store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail=MediaError(
                "MEDIA_OUTPUT_MISSING", f"任务不存在：{task_id}").to_body())
        return task.to_dict()

    @router.get("/tasks/{task_id}/artifact")
    def get_artifact(task_id: str):
        task = store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail=MediaError(
                "MEDIA_OUTPUT_MISSING", f"任务不存在：{task_id}").to_body())
        if task.status != "completed" or not task.artifact:
            raise HTTPException(status_code=409, detail=MediaError(
                "MEDIA_OUTPUT_MISSING",
                f"任务状态为 {task.status}，产物尚未生成").to_body())
        path = Path(task.artifact["file"])
        if not path.is_file():
            raise HTTPException(status_code=500, detail=MediaError(
                "MEDIA_OUTPUT_INVALID", "产物文件丢失（任务记录仍在）").to_body())
        return FileResponse(path, media_type="video/mp4",
                            filename=path.name)

    @router.post("/tasks/{task_id}/cancel")
    def cancel_task(task_id: str):
        try:
            task = store.cancel(task_id)
        except MediaError as exc:
            raise HTTPException(status_code=exc.http_status, detail=exc.to_body()) from exc
        return task.to_dict()

    @router.get("/tasks")
    def list_tasks():
        return [t.to_dict() for t in store.all_tasks()]

    return router
