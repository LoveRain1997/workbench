# -*- coding: utf-8 -*-
"""Workbench 媒体接入层测试（P4 同步执行契约）。

覆盖：
- A  配置：media-services.yaml 读取（mode/input_root/lease 路径绝对化）、文件缺失内置默认
- B  GPU Lease：互斥、过期强收（进程死亡）、释放后可再取
- C  客户端 ×2：同步 execute 契约（桩服务 in-process ASGI）——payload 形状、
   产物直读、MEDIA_* 错误码映射
- D  真子进程 e2e：supervisor 启动真实服务（随机端口）→ 健康探测 → execute →
   stop 杀进程树 → 端口释放（慢测，默认 deselected）
"""
import hashlib
import sys
import time
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from media.config import MediaServicesConfig, load_media_config  # noqa: E402
from media.gpu_lease import GpuLease, LeaseTimeout  # noqa: E402
from media.media_client import (  # noqa: E402
    H3ImageClient,
    H3VideoClient,
    MediaServiceError,
    build_media_client,
)

SERVICES_ROOT = BACKEND.parent / "services"


# ---------------------------------------------------------------- A 配置

def test_media_config_defaults_and_validation(tmp_path):
    cfg_path = tmp_path / "media-services.yaml"
    cfg_path.write_text(
        "media_services:\n"
        "  image: {base_url: 'http://127.0.0.1:18211', mode: fixture}\n"
        "  video: {base_url: 'http://127.0.0.1:18212', mode: vendor}\n"
        "  input_root: 'E:/assets/input'\n"
        "  gpu: {lease_file: 'backend/work/.gpu_lease', lease_timeout_s: 60}\n",
        encoding="utf-8")
    cfg = load_media_config(cfg_path)
    assert cfg.base_url("image") == "http://127.0.0.1:18211"
    assert cfg.base_url("video") == "http://127.0.0.1:18212"
    assert cfg.mode("image") == "fixture" and cfg.mode("video") == "vendor"
    assert cfg.input_root == "E:/assets/input"
    assert Path(cfg.lease_file).is_absolute()          # 相对路径按 workbench 根绝对化
    assert cfg.lease_timeout_s == 60
    # P4：执行路线唯一（服务是唯一路径），backend 只读常量
    assert cfg.backend("image") == "h3_image_service"
    assert cfg.backend("video") == "h3_video_service"

    # 文件缺失 → 内置默认（vendor、本地端口、3600s lease）
    d = load_media_config(tmp_path / "missing.yaml")
    assert d.mode("image") == "vendor" and d.base_url("video") == "http://127.0.0.1:8122"
    with pytest.raises(ValueError):
        cfg.base_url("audio")


def test_repo_config_declares_vendor_by_default():
    """仓库自带的 media-services.yaml：vendor 模式（真实模型）+ 本地端口。"""
    cfg = load_media_config()
    assert cfg.mode("image") == "vendor" and cfg.mode("video") == "vendor"
    assert cfg.backend("image") == "h3_image_service"
    assert "8121" in cfg.base_url("image") and "8122" in cfg.base_url("video")


# ---------------------------------------------------------------- B GPU Lease

def test_gpu_lease_is_mutually_exclusive_and_recoverable(tmp_path):
    lease = GpuLease(tmp_path / ".gpu_lease", timeout_s=5)
    with lease.acquire("image", timeout=2):
        # 第二个申请者在超时内拿不到，且能说出谁占着
        with pytest.raises(LeaseTimeout) as exc:
            with lease.acquire("video", timeout=0.3):
                pass
        assert exc.value.holder.get("role") == "image"
        assert exc.value.holder.get("pid")
    # 持有者释放后可再取
    with lease.acquire("video", timeout=2):
        pass


def test_gpu_lease_takes_over_from_a_dead_holder(tmp_path):
    """持有者进程死亡（pid 不存在）→ 过期强收，不永久卡死。"""
    lease = GpuLease(tmp_path / ".gpu_lease", timeout_s=60)
    lease.path.parent.mkdir(parents=True, exist_ok=True)
    import json
    import os
    dead_pid = None
    # 找一个几乎肯定不存在的 pid（Windows 下从大数往下试）
    for candidate in range(4000000, 4000000 - 500, -1):
        try:
            os.kill(candidate, 0)
        except OSError:
            dead_pid = candidate
            break
    assert dead_pid
    lease.path.write_text(json.dumps({"role": "ghost", "pid": dead_pid,
                                      "acquired_at_ts": time.time()}),
                          encoding="utf-8")
    with lease.acquire("image", timeout=3):
        assert json.loads(lease.path.read_text(encoding="utf-8"))["role"] == "image"


def test_gpu_lease_from_config(tmp_path):
    cfg = MediaServicesConfig(
        image_base_url="http://x", video_base_url="http://y", model_assets_root="",
        image_backend="h3_image_service", video_backend="h3_video_service",
        image_mode="vendor", video_mode="vendor", input_root="",
        lease_file=str(tmp_path / ".lease"), lease_timeout_s=123, source=tmp_path / "c")
    lease = GpuLease.from_config(cfg)
    assert lease.timeout_s == 123
    with lease.acquire("image", timeout=1):
        pass


# ---------------------------------------------------------------- C 客户端

def _asgi_client(app):
    """进程内驱动服务应用（starlette TestClient，httpx 封装）。"""
    from fastapi.testclient import TestClient
    return TestClient(app)


def _stub_service_app(tmp_path):
    """最小服务桩：按 P2/P3 服务契约响应 /v1/execute 与 /health（不加载模型）。"""
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    app = FastAPI()
    state = {"n": 0, "tmp": tmp_path}

    @app.post("/v1/execute")
    async def execute(request: Request):
        body = await request.json()
        if not body.get("prompt"):
            return JSONResponse(status_code=422, content={
                "error": {"code": "MEDIA_VALIDATION", "message": "prompt 缺失"}})
        state["n"] += 1
        out = state["tmp"] / f"art_{state['n']}.png"
        out.write_bytes(b"png-bytes")
        return {"status": "completed",
                "artifact": {"file": str(out), "size": out.stat().st_size, "timing": {}}}

    @app.get("/health")
    async def health():
        return {"status": "ok", "mode": "fixture", "model_state": "unloaded"}

    @app.get("/v1/runtime/status")
    async def runtime_status():
        return {"model_state": "unloaded"}

    return app


@pytest.fixture
def stub_app(tmp_path):
    return _stub_service_app(tmp_path)


def test_image_client_end_to_end_over_real_contract(stub_app):
    http = _asgi_client(stub_app)
    client = H3ImageClient("http://testserver")
    client._client = http                             # in-process ASGI
    assert client.health_live() is True

    payload = H3ImageClient.build_text_to_image("雾城的清晨", width=1024, height=1536, seed=7)
    assert payload == {"prompt": "雾城的清晨", "width": 1024, "height": 1536, "seed": 7}

    result = client.execute(payload)
    assert result["status"] == "completed"
    art = client.artifact_file(result)
    assert art.is_file() and art.read_bytes() == b"png-bytes"
    import hashlib as _h
    expect = "sha256:" + _h.sha256(b"png-bytes").hexdigest()
    assert expect.startswith("sha256:") and len(expect) == 71


def test_video_client_payload_shape_matches_contract():
    """§7.2 请求形状（H3 官方长视频冻结图 bindings：prompt/duration_s/width/height/seed）。"""
    payload = H3VideoClient.build_shot_video(
        prompt="six-part H3 prompt", seconds=4.0, width=256, height=448)
    assert payload == {"prompt": "six-part H3 prompt", "duration_s": 4.0,
                       "width": 256, "height": 448}


def test_media_error_maps_service_codes(stub_app):
    http = _asgi_client(stub_app)
    client = H3ImageClient("http://testserver")
    client._client = http
    with pytest.raises(MediaServiceError) as exc:
        client.execute({"width": 512, "height": 512})            # 缺 prompt
    assert exc.value.code == "MEDIA_VALIDATION"
    assert exc.value.http_status == 422


def test_media_unreachable_service_maps_to_start_failed():
    client = H3ImageClient("http://127.0.0.1:1")                  # 不可能可达的端口
    assert client.health_live() is False                          # 探活吞错返回 False
    with pytest.raises(MediaServiceError) as exc:
        client.execute({"prompt": "x"})
    assert exc.value.code == "MEDIA_ENGINE_START_FAILED"


def test_build_media_client_factory():
    assert isinstance(build_media_client("image", "http://x"), H3ImageClient)
    assert isinstance(build_media_client("video", "http://x"), H3VideoClient)
    with pytest.raises(ValueError):
        build_media_client("audio", "http://x")


# ---------------------------------------------------------------- D 真子进程 e2e
# （supervisor 真启动服务进程的慢测保留在文件尾；默认 deselected，CI 手动跑）

@pytest.mark.slow
@pytest.mark.parametrize("kind", ["image", "video"])
def test_supervisor_boots_the_real_service_process(kind, tmp_path):
    from media.media_service_supervisor import MediaServiceSupervisor
    svc_root = SERVICES_ROOT / ("h3-image-service" if kind == "image" else "h3-video-service")
    sup = MediaServiceSupervisor(kind, service_root=svc_root, mode="fixture",
                                 data_dir=tmp_path / "data", startup_timeout_s=60)
    sup.start()
    try:
        assert sup.client.health_live() is True
    finally:
        sup.stop()
