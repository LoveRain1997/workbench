# -*- coding: utf-8 -*-
"""服务配置：``config/default.yaml`` + 环境变量覆盖（实施文档 §12.2 / §21.3）。

优先级：环境变量 > YAML > 内置默认。Controller **不 import torch、不 import vendor**——
本模块只读路径与开关，模型相关的一切留给 Engine 子进程。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# 显存档位（实施文档 §19.7）：rank 越大能力越强
PROFILE_RANK = {"8g": 1, "12g": 2, "16g_plus": 3}
EXECUTION_MODES = ("fixture", "comfy_vendor")


@dataclass(frozen=True)
class Settings:
    service: str                        # "image" | "video"
    host: str
    port: int
    execution_mode: str                 # fixture | comfy_vendor
    vram_profile: str                   # auto | 8g | 12g | 16g_plus（解析后的档位或 "auto"）
    lazy_load: bool
    keep_model_loaded: bool
    unload_after_idle_seconds: int
    model_name: str
    data_dir: Path                      # 任务 / 产物 / 日志（gitignored）
    models_root: Path | None            # 模型资产根（E:/.../ComfyUI/models）
    vendor_root: Path | None            # P2 才使用
    source_revision: str | None
    log_level: str

    # ---- 派生目录 ----
    @property
    def tasks_dir(self) -> Path:
        return self.data_dir / "tasks"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        for d in (self.tasks_dir, self.artifacts_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

    def resolved_profile(self) -> tuple[str, str]:
        """(effective_profile, profile_source)。``auto`` 时探测显存，失败回落 16g_plus。"""
        if self.vram_profile in PROFILE_RANK:
            return self.vram_profile, "config_override"
        detected = _detect_vram_gb()
        if detected is None:
            return "16g_plus", "config_fallback"
        if detected < 8:
            return "8g", "detected"
        if detected < 15:
            return "12g", "detected"
        return "16g_plus", "detected"


def _detect_vram_gb() -> float | None:
    """nvidia-smi 探测总显存（GB）。失败返回 None——不猜。"""
    try:
        import subprocess

        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        rows = [float(x.strip()) for x in out.stdout.splitlines() if x.strip()]
        return max(rows) / 1024.0 if rows else None
    except Exception:
        return None


def load_settings(service_root: Path | None = None) -> Settings:
    """从 ``config/default.yaml`` + 环境变量装配配置。"""
    root = Path(service_root or Path(__file__).resolve().parents[2])
    cfg_path = root / "config" / "default.yaml"
    cfg: dict = {}
    if cfg_path.is_file():
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

    server = cfg.get("server") or {}
    runtime = cfg.get("runtime") or {}
    models = cfg.get("models") or {}
    storage = cfg.get("storage") or {}
    vendor = cfg.get("vendor") or {}

    service = str(cfg.get("service") or root.name.replace("h3-", "").replace("-service", ""))
    mode = str(os.environ.get("MEDIA_EXECUTION_MODE")
               or cfg.get("execution", {}).get("mode") or "fixture")
    if mode not in EXECUTION_MODES:
        raise ValueError(f"execution.mode 只能是 {' / '.join(EXECUTION_MODES)}，收到：{mode}")

    vram = os.environ.get("MEDIA_VRAM_PROFILE") or str(runtime.get("vram_profile") or "auto")
    if vram != "auto" and vram not in PROFILE_RANK:
        raise ValueError(f"vram_profile 只能是 auto / {' / '.join(PROFILE_RANK)}，收到：{vram}")

    data_dir = Path(os.environ.get("MEDIA_DATA_DIR") or storage.get("data_dir") or "data")
    if not data_dir.is_absolute():
        data_dir = (root / data_dir).resolve()

    models_root = os.environ.get("MEDIA_MODELS_ROOT") or storage.get("models_root")
    vendor_root = vendor.get("root")

    return Settings(
        service=service,
        host=str(os.environ.get("MEDIA_HOST") or server.get("host") or "127.0.0.1"),
        port=int(os.environ.get("MEDIA_SERVICE_PORT") or server.get("port")
                 or (8121 if service == "image" else 8122)),
        execution_mode=mode,
        vram_profile=vram,
        lazy_load=bool(runtime.get("lazy_load", True)),
        keep_model_loaded=bool(runtime.get("keep_model_loaded", False)),
        unload_after_idle_seconds=int(runtime.get("unload_after_idle_seconds") or 300),
        model_name=str(models.get("name") or ("moss_local" if service == "image"
                                              else "minimax_h3_fl2va_ref2va")),
        data_dir=data_dir,
        models_root=Path(models_root) if models_root else None,
        vendor_root=Path(vendor_root) if vendor_root else None,
        source_revision=vendor.get("source_revision"),
        log_level=str(cfg.get("logging", {}).get("level") or "INFO"),
    )
