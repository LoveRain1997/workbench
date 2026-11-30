# -*- coding: utf-8 -*-
"""运行时状态与 Engine 启停（实施文档 §7.1）。

``/v1/runtime/status``：Engine 状态、显存档位（profile + 来源）、vendor 信息——
Controller 如实声明自己**没有** import vendor/torch。
``/v1/models``：fixture 模式如实标注 ``fixture: true``。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.controller.engine_supervisor import EngineSupervisor


def build_runtime_router(supervisor: EngineSupervisor, settings) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["runtime"])

    @router.get("/runtime/status")
    def runtime_status() -> dict:
        body = supervisor.status()
        body["service"] = settings.service
        body["port"] = settings.port
        return body

    @router.get("/models")
    def models() -> list[dict]:
        return [{"id": settings.model_name,
                 "fixture": settings.execution_mode == "fixture"}]

    @router.post("/runtime/start")
    def runtime_start() -> dict:
        return supervisor.start()

    @router.post("/runtime/stop")
    def runtime_stop() -> dict:
        return supervisor.stop()

    return router
