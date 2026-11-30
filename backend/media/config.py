# -*- coding: utf-8 -*-
"""``config/media-services.yaml`` 的读取（实施文档 §12.1）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
DEFAULT_CONFIG = WORKBENCH_ROOT / "config" / "media-services.yaml"

@dataclass(frozen=True)
class MediaServicesConfig:
    image_base_url: str
    video_base_url: str
    model_assets_root: str
    image_backend: str
    video_backend: str
    image_mode: str
    video_mode: str
    input_root: str
    lease_file: str
    lease_timeout_s: int
    source: Path
    # 2026-11-28 图片目标模型档案化：plan/MP/API 兜底（旧构造调用不传也能工作）
    image_plan: str = "graph_plan.json"
    image_megapixels: float | None = None   # None=引擎按显存自动选档（2026-11-30）
    minimax_api: dict = field(default_factory=dict)
    # 2026-11-30 多目录模型仓：主仓之外的合并检索根（engine folder_paths 附加注册）
    extra_roots: list = field(default_factory=list)
    # 2026-11-28 服务级解释器（vendor 模式需要 torch 环境——backend venv 是无 torch 的
    # 轻量环境，服务必须用自带 runtime 启动）。相对路径按 WORKBENCH_ROOT 解析（自包含可打包）。
    image_python: str = ""
    video_python: str = ""
    # 2026-11-28 空闲自动卸载：模型常驻超过该秒数自动释放显存（0=关闭；env 可覆盖）
    idle_unload_s: int = 300

    def base_url(self, kind: str) -> str:
        if kind == "image":
            return self.image_base_url
        if kind == "video":
            return self.video_base_url
        raise ValueError(f"未知媒体服务类型：{kind!r}（image / video）")

    def backend(self, kind: str) -> str:
        return self.image_backend if kind == "image" else self.video_backend

    def mode(self, kind: str) -> str:
        """服务推理模式：vendor（真实模型）/ fixture（固定产物，零 GPU）。"""
        return self.image_mode if kind == "image" else self.video_mode


def load_media_config(path: Path | None = None) -> MediaServicesConfig:
    """读配置；文件缺失时给**内置默认**（vendor 模式、本地端口）——不静默编造别的语义。

    P4：执行路线唯一（h3 双服务）；``mode = vendor | fixture`` 只影响服务进程的推理方式。"""
    path = Path(path or DEFAULT_CONFIG)
    data: dict = {}
    if path.is_file():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    ms = data.get("media_services") or {}
    image = ms.get("image") or {}
    video = ms.get("video") or {}
    assets = ms.get("model_assets") or {}
    gpu = ms.get("gpu") or {}

    idle_unload_s = int(gpu.get("idle_unload_s") or 300)
    lease_file = str(gpu.get("lease_file") or "backend/work/.gpu_lease")
    if not Path(lease_file).is_absolute():
        lease_file = str(WORKBENCH_ROOT / lease_file)

    def _svc_root(value: str, fallback: str) -> str:
        """模型根 / 输入根：相对路径按工作台根解析（2026-11-30 分发优化）。"""
        p = str(value or fallback)
        return p if Path(p).is_absolute() else str(WORKBENCH_ROOT / p)

    def _svc_python(section: dict) -> str:
        p = str(section.get("python") or "")
        if p and not Path(p).is_absolute():
            p = str(WORKBENCH_ROOT / p)
        return p

    cfg = MediaServicesConfig(
        image_base_url=str(image.get("base_url") or "http://127.0.0.1:8121"),
        video_base_url=str(video.get("base_url") or "http://127.0.0.1:8122"),
        model_assets_root=_svc_root(assets.get("root"), "models"),
        image_backend="h3_image_service",     # P4：服务是唯一执行路径（旧进程内路径已删）
        video_backend="h3_video_service",
        image_mode=str(image.get("mode") or "vendor"),
        video_mode=str(video.get("mode") or "vendor"),
        image_plan=str(image.get("plan") or "graph_plan.json"),
        image_megapixels=(float(image["megapixels"]) if image.get("megapixels") else None),
        minimax_api=dict(ms.get("minimax_api") or {}),
        input_root=_svc_root(ms.get("input_root"), "input"),
        image_python=_svc_python(image),
        video_python=_svc_python(video),
        lease_file=lease_file,
        lease_timeout_s=int(gpu.get("lease_timeout_s") or 3600),
        idle_unload_s=idle_unload_s,
        source=path,
    )

    # 模型根目录 / 输入根 / image plan 以设置页「模型设置」为准（2026-11-30）；
    # 该文件不存在时沿用 media-services.yaml 的值，保持老安装行为不变。
    try:
        from dataclasses import replace
        from config import model_settings as ms
        if (WORKBENCH_ROOT / "config" / "model-settings.yaml").is_file():
            m = ms.load()
            cfg = replace(cfg,
                          model_assets_root=str(ms.resolve_dir(m["model_assets_root"])),
                          input_root=str(ms.resolve_dir(m["input_root"])),
                          extra_roots=[str(r) for r in ms.model_roots(m)[1:]],
                          image_plan=m["image"].get("plan") or cfg.image_plan,
                          image_megapixels=(float(m["image"]["megapixels"])
                                            if m["image"].get("megapixels") else None))
    except Exception as e:                                  # noqa: BLE001
        import logging
        logging.getLogger("workbench.media.config").warning("模型设置接入失败，沿用 yaml：%s", e)
    return cfg
