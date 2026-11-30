# -*- coding: utf-8 -*-
"""Engine 监管器（实施文档 §6.2 / §8.2 / §19.7.3）。

- Controller 进程**不 import torch、不 import vendor**——它只管理状态与调度；
- fixture 模式：Engine 内联执行（不加载模型、不初始化 CUDA）；
- comfy_vendor 模式：P2 落地前**如实报** ``MEDIA_NOT_IMPLEMENTED``，不假装能跑；
- GPU 串行（§8.3）：单 worker 线程池，同一时刻最多一个任务在执行；
- 档位协商（§19.7.3）：请求声明比 Engine 更高的档位 → **拒绝，不自动降档**；
  显式要低档 → 按低档执行并记录 ``downgraded_from_request``。
"""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.core.config import PROFILE_RANK, Settings
from app.core.errors import MediaError
from app.core.logging import log_task

# 显存档位能力上限（实施文档 §19.7.1 / §19.7.2）
PROFILE_LIMITS = {
    "8g": {"max_canvas_mp": 0.4, "max_duration_s": 5, "max_references": 1,
           "allowed_tasks": ("t2va", "i2va"), "max_image_references": 4},
    "12g": {"max_canvas_mp": 0.4, "max_duration_s": 5, "max_references": 2,
            "allowed_tasks": ("t2va", "i2va", "ref2va"), "max_image_references": 8},
    "16g_plus": {"max_canvas_mp": 16, "max_duration_s": 15, "max_references": 9,
                 "allowed_tasks": ("t2va", "i2va", "fl2va", "ref2va"),
                 "max_image_references": 16},
}

ENGINE_STATES = ("unloaded", "loading", "ready", "busy", "unloading", "error")


class EngineSupervisor:
    """Engine 生命周期 + 任务执行。fixture 内联；vendor 模式留给 P2 的子进程实现。"""

    def __init__(self, settings: Settings, logger):
        self.settings = settings
        self.log = logger
        self.state = "unloaded"
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engine")
        self.effective_profile, self.profile_source = settings.resolved_profile()

    # ---- 生命周期 ----
    def ensure_ready(self) -> None:
        with self._lock:
            if self.state in ("ready", "busy"):
                return
            if self.settings.execution_mode != "fixture":
                raise MediaError(
                    "MEDIA_NOT_IMPLEMENTED",
                    "comfy_vendor 执行模式在 P2 落地（vendor 复制 + Engine 子进程）；"
                    "当前只有 fixture 模式。请在 config 把 execution.mode 设为 fixture。")
            self.state = "loading"
            self.state = "ready"                   # fixture 不加载模型：立即可用

    def start(self) -> dict:
        self.ensure_ready()
        return self.status()

    def stop(self) -> dict:
        with self._lock:
            if self.state == "busy":
                raise MediaError("MEDIA_GPU_BUSY", "有任务正在执行，不能停 Engine")
            self.state = "unloaded"
        return self.status()

    def status(self) -> dict:
        return {
            "engine_state": self.state,
            "execution_mode": self.settings.execution_mode,
            "vram": {"profile": self.effective_profile,
                     "profile_source": self.profile_source,
                     "detected_vram_gb": _detect_rounded()
                     if self.profile_source == "detected" else None},
            "vendor": {"mode": self.settings.execution_mode,
                       "source_revision": self.settings.source_revision,
                       "imported": False},       # Controller 永不 import vendor/torch
            "model": {"name": self.settings.model_name, "loaded": False},
        }

    # ---- 档位协商（§19.7.3）----
    def negotiate(self, request: dict) -> tuple[str, str, list]:
        requested = str((request or {}).get("vram_profile") or "") or self.effective_profile
        if requested not in PROFILE_RANK:
            raise MediaError("MEDIA_VALIDATION",
                             f"vram_profile 只能是 {' / '.join(PROFILE_RANK)}，收到：{requested!r}")
        if PROFILE_RANK[requested] > PROFILE_RANK[self.effective_profile]:
            raise MediaError(
                "MEDIA_INSUFFICIENT_VRAM",
                f"请求档位 {requested} 高于 Engine 当前档位 {self.effective_profile}"
                "——不做静默降档；显式 force_profile 或换更高档位")
        warnings: list[str] = []
        if requested != self.effective_profile:
            warnings.append(f"按请求以 {requested} 档执行（Engine 能力 {self.effective_profile}）")
        self._check_requirements(request.get("requirements") or {}, requested, warnings)
        negotiation = "as_requested" if requested == self.effective_profile \
            else "downgraded_from_request"
        return requested, negotiation, warnings

    def _check_requirements(self, req: dict, profile: str, warnings: list) -> None:
        if not isinstance(req, dict) or not req:
            return
        limits = PROFILE_LIMITS[profile]
        canvas_mp = _canvas_mp(req)
        if canvas_mp is not None and canvas_mp > limits["max_canvas_mp"] * 1.0001:
            raise MediaError(
                "MEDIA_INSUFFICIENT_VRAM",
                f"画布 {canvas_mp:.2f} MP 超出 {profile} 档上限 {limits['max_canvas_mp']} MP"
                "——低显存是硬断崖，不做静默降档（实施文档 §19.7.6）")
        duration = req.get("duration_seconds")
        if duration is not None and float(duration) > limits["max_duration_s"]:
            raise MediaError("MEDIA_INSUFFICIENT_VRAM",
                             f"时长 {duration}s 超出 {profile} 档上限 {limits['max_duration_s']}s")
        refs = req.get("reference_count")
        if refs is not None and int(refs) > limits["max_references"]:
            raise MediaError("MEDIA_INSUFFICIENT_VRAM",
                             f"参考图 {refs} 张超出 {profile} 档上限 {limits['max_references']}")
        task = req.get("task")
        if task and task not in limits["allowed_tasks"]:
            raise MediaError("MEDIA_INSUFFICIENT_VRAM",
                             f"任务类型 {task} 不在 {profile} 档允许列表 "
                             f"{limits['allowed_tasks']} 内")

    # ---- 执行 ----
    def submit(self, task, store, done_callback=None) -> None:
        """把任务交给单 worker 线程串行执行。立即返回；进度看 GET /v1/tasks/{id}。"""
        self.ensure_ready()

        def run():
            with self._lock:
                self.state = "busy"
            engine_request_id = f"eng-{uuid.uuid4().hex[:12]}"
            log_task(self.log, 20, "任务开始执行", media_task_id=task.task_id,
                     engine_request_id=engine_request_id,
                     workbench_job_id=task.workbench_job_id,
                     execution_mode=self.settings.execution_mode,
                     vram_profile=task.effective_profile,
                     source_revision=self.settings.source_revision)
            store.mark_running(task.task_id, engine_request_id)
            t0 = time.time()
            try:
                from engine import runner                    # 延迟导入：fixture 不拉重依赖

                artifact = runner.execute(task, self.settings)
                store.mark_completed(task.task_id, artifact)
                log_task(self.log, 20,
                         f"任务完成 {time.time() - t0:.2f}s artifact={artifact.get('id')}",
                         media_task_id=task.task_id, engine_request_id=engine_request_id,
                         workbench_job_id=task.workbench_job_id,
                         execution_mode=self.settings.execution_mode,
                         vram_profile=task.effective_profile)
            except MediaError as exc:
                store.mark_failed(task.task_id, exc.code, exc.message)
                log_task(self.log, 40, f"任务失败 {exc.code}: {exc.message}",
                         media_task_id=task.task_id, engine_request_id=engine_request_id,
                         workbench_job_id=task.workbench_job_id,
                         execution_mode=self.settings.execution_mode,
                         vram_profile=task.effective_profile)
            except Exception as exc:                          # noqa: BLE001 —— 兜底，如实上报
                store.mark_failed(task.task_id, "MEDIA_ENGINE_CRASHED",
                                  f"{type(exc).__name__}: {exc}")
                log_task(self.log, 40, f"任务异常 {type(exc).__name__}: {exc}",
                         media_task_id=task.task_id, engine_request_id=engine_request_id,
                         workbench_job_id=task.workbench_job_id,
                         execution_mode=self.settings.execution_mode,
                         vram_profile=task.effective_profile)
            finally:
                with self._lock:
                    self.state = "ready" if self.settings.keep_model_loaded or \
                        self.settings.execution_mode == "fixture" else "unloaded"

        self._pool.submit(run)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def _detect_rounded() -> float | None:
    from app.core.config import _detect_vram_gb

    v = _detect_vram_gb()
    return round(v, 1) if v is not None else None


def _canvas_mp(req: dict) -> float | None:
    w, h = req.get("max_width"), req.get("max_height")
    if w and h:
        return int(w) * int(h) / 1_000_000
    return None
