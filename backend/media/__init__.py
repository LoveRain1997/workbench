# -*- coding: utf-8 -*-
"""Workbench ↔ H3 媒体服务接入层（实施文档 §13，P1）。

**只增加不替换**：本包不碰现有 ComfyUI 路径（`engine/direct.py` / `glue/*`）；
五阶段业务在 P4 按 ``config/media-services.yaml`` 的 ``execution.*_backend``
声明切换之前，行为逐字节不变。

- 禁止事项 5：Workbench 主进程**不 import torch**——本包只走 HTTP（httpx）；
- 三 ID 关联（§7.3）：提交时带 ``workbench_job_id``，轮询与产物日志带
  ``media_task_id`` / ``engine_request_id``；
- 错误不静默：服务的 MEDIA_* 错误码原样上抛为 :class:`MediaServiceError`。
"""

from media.config import MediaServicesConfig, load_media_config
from media.gpu_lease import GpuLease, LeaseTimeout
from media.media_client import MediaServiceError, build_media_client
from media.media_service_supervisor import MediaServiceSupervisor

__all__ = [
    "GpuLease", "LeaseTimeout", "MediaServiceError", "MediaServiceSupervisor",
    "MediaServicesConfig", "build_media_client", "load_media_config",
]
