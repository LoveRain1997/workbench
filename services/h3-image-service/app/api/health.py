# -*- coding: utf-8 -*-
"""健康检查（实施文档 §7.1）。

``/health/live``：进程活着即 200（实施文档 §19.3：ready 才是就绪判断，live 只表示活着）。
``/health/ready``：Engine 就绪才 200；未就绪 503 并给出当前状态。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.controller.engine_supervisor import EngineSupervisor


def build_health_router(supervisor: EngineSupervisor) -> APIRouter:
    router = APIRouter(tags=["health"])

    @router.get("/health/live")
    def live() -> dict:
        return {"status": "ok"}

    @router.get("/health/ready")
    def ready() -> dict:
        if supervisor.state in ("ready", "busy"):
            return {"status": "ok", "engine_state": supervisor.state}
        from fastapi import HTTPException

        raise HTTPException(status_code=503, detail={
            "status": "not_ready", "engine_state": supervisor.state})

    return router
