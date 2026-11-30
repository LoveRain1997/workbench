# -*- coding: utf-8 -*-
"""H3 Image Service · FastAPI Controller（实施文档 §6.2）。

**Controller 不加载 torch、不 import vendor**——它只做：请求校验、任务创建、
Engine 状态、产物收集、错误映射、三 ID 日志。模型执行在 engine/ 里。

独立运行：``python app/main.py --port 8121``
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 独立启动（``python app/main.py``）时 sys.path[0] 是 app/ 而非服务根——
# 先把服务根插进去，``import app.*`` 才能解析
SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.health import build_health_router
from app.api.runtime import build_runtime_router
from app.api.tasks import build_tasks_router
from app.controller.engine_supervisor import EngineSupervisor
from app.controller.task_store import TaskStore
from app.core.config import load_settings
from app.core.errors import MediaError
from app.core.logging import setup_logging


def create_app(service_root: Path | None = None) -> FastAPI:
    settings = load_settings(service_root or SERVICE_ROOT)
    settings.ensure_dirs()
    log = setup_logging(settings)

    store = TaskStore(settings.tasks_dir, kind=settings.service)
    supervisor = EngineSupervisor(settings, log)
    if settings.lazy_load and settings.execution_mode == "fixture":
        supervisor.ensure_ready()            # fixture：立即就绪；vendor 模式留给任务提交时报错

    app = FastAPI(title=f"H3 {settings.service.capitalize()} Service",
                  version="0.1.0",
                  lifespan=None)
    app.include_router(build_health_router(supervisor))
    app.include_router(build_runtime_router(supervisor, settings))
    app.include_router(build_tasks_router(store, supervisor, settings))

    @app.exception_handler(MediaError)
    async def media_error_handler(_request: Request, exc: MediaError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_body())

    @app.exception_handler(Exception)
    async def unhandled_handler(_request: Request, exc: Exception) -> JSONResponse:
        log.exception("未处理异常 %s: %s", type(exc).__name__, exc)
        body = MediaError("MEDIA_ENGINE_CRASHED",
                          f"未处理异常 {type(exc).__name__}，详见服务日志").to_body()
        return JSONResponse(status_code=500, content=body)

    app.state.settings = settings
    app.state.store = store
    app.state.supervisor = supervisor
    return app


app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="H3 Image Service (Controller)")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    import uvicorn

    settings = app.state.settings
    uvicorn.run(app, host=args.host or settings.host,
                port=args.port or settings.port, log_level="warning")


if __name__ == "__main__":
    main()
