# -*- coding: utf-8 -*-
"""H3 Video Service API 测试。

与图片服务同构，差异在：视频 schema（shot/chain）、产物 MP4 的秒数/帧数换算、
链式续接的校验、音轨口径（§19.7.2.1：原生音轨直出，fixture 如实标注未做 ffprobe）。
"""
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from app.controller.task_store import TaskStore  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture
def service_root(tmp_path):
    root = tmp_path / "svc"
    (root / "config").mkdir(parents=True)
    (root / "assets").mkdir()
    shutil.copyfile(SERVICE_ROOT / "assets" / "sample.mp4", root / "assets" / "sample.mp4")
    return root


@pytest.fixture
def client(service_root):
    _write_config(service_root)
    app = create_app(service_root)
    return TestClient(app), service_root


def _write_config(root: Path, **overrides):
    cfg = {"service": "video", "server": {"host": "127.0.0.1", "port": 8122},
           "execution": {"mode": overrides.get("mode", "fixture")},
           "runtime": {"vram_profile": overrides.get("vram_profile", "auto"),
                       "lazy_load": True},
           "models": {"name": "minimax_h3_fl2va_ref2va"},
           "storage": {"data_dir": str(root / "data")},
           "logging": {"level": "WARNING"},
           "vendor": {"root": "vendor", "source_revision": None}}
    (root / "config" / "default.yaml").write_text(json.dumps(cfg), encoding="utf-8")


def _shot(**extra):
    return {"shotId": "E01-01", "charRefs": ["cast/C01.png"],
            "sceneRefs": ["art/S01.png"], "styleRefs": [], **extra}


def _submit(client, **extra):
    payload = {"operation": "generate",
               "prompt": "english six-part H3 prompt, rain over the fog city",
               "shot": _shot(), "seconds": 4.0, "width": 256, "height": 448,
               "seed": 1101, **extra}
    return client.post("/v1/tasks", json=payload)


def _wait_completed(client, task_id, timeout=5.0):
    deadline = time.time() + timeout
    task = None
    while time.time() < deadline:
        task = client.get(f"/v1/tasks/{task_id}").json()
        if task["status"] in ("completed", "failed"):
            return task
        time.sleep(0.02)
    return task


def test_full_shot_lifecycle_artifact_carries_shot_and_chain(client):
    client, _ = client
    resp = _submit(client, chain={"mode": "video", "prevVideo": "E01-00",
                                  "guideFrames": 22, "noiseStrength": 0.5})
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["task_id"]
    task = _wait_completed(client, task_id)
    assert task["status"] == "completed", task
    art = task["artifact"]
    assert art["fixture"] is True
    assert art["shot_id"] == "E01-01"
    assert art["chain"] == {"mode": "video", "prevVideo": "E01-00",
                            "guideFrames": 22, "noiseStrength": 0.5}
    assert art["seconds"] == 4.0 and art["frames"] == 4.0 * 24      # H3 原生 24 FPS
    assert art["audio"]["sample_rate"] == 32000 and art["audio"]["channels"] == 2
    assert art["audio"]["verified"] is False                        # fixture 不做 ffprobe，如实标注
    assert art["vram_peak_gb"] is None

    downloaded = client.get(f"/v1/tasks/{task_id}/artifact")
    assert downloaded.status_code == 200
    digest = "sha256:" + hashlib.sha256(downloaded.content).hexdigest()
    assert digest == art["sha256"]


def test_idempotency_replays_at_200(client):
    client, _ = client
    first = _submit(client, idempotency_key="wb-job-E01-01")
    second = _submit(client, idempotency_key="wb-job-E01-01")
    assert first.status_code == 201
    assert second.status_code == 200 and second.json()["idempotent_replay"] is True
    assert second.json()["task_id"] == first.json()["task_id"]


def test_validation_chain_without_prev_video_rejected(client):
    client, _ = client
    resp = _submit(client, chain={"mode": "video"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"]["code"] == "MEDIA_VALIDATION"
    no_shot = client.post("/v1/tasks", json={"operation": "generate", "prompt": "x"})
    assert no_shot.status_code == 422
    bad_seconds = _submit(client, seconds=0)
    assert bad_seconds.status_code == 422


def test_duration_and_task_type_are_negotiated_against_profile(service_root):
    """8g 档：时长 >5s / 任务类型 ref2va 超出能力 → 422，不静默降档（§19.7.6 断崖）。"""
    _write_config(service_root, vram_profile="8g")
    client = TestClient(create_app(service_root))
    too_long = _submit(client, seconds=10)
    assert too_long.status_code == 422
    assert too_long.json()["detail"]["error"]["code"] == "MEDIA_INSUFFICIENT_VRAM"
    wrong_task = _submit(client, requirements={"task": "ref2va", "reference_count": 5})
    assert wrong_task.status_code == 422
    assert wrong_task.json()["detail"]["error"]["code"] == "MEDIA_INSUFFICIENT_VRAM"


def test_vendor_mode_fails_loud_and_the_task_is_not_stuck_queued(service_root):
    _write_config(service_root, mode="comfy_vendor")
    client = TestClient(create_app(service_root))
    resp = _submit(client)
    assert resp.status_code == 501
    task = client.get("/v1/tasks").json()[0]
    assert task["status"] == "failed"
    assert task["error"]["code"] == "MEDIA_NOT_IMPLEMENTED"


def test_runtime_status_is_honest(client):
    client, _ = client
    status = client.get("/v1/runtime/status").json()
    assert status["service"] == "video"
    assert status["vendor"]["imported"] is False
    assert client.get("/v1/models").json() == [
        {"id": "minimax_h3_fl2va_ref2va", "fixture": True}]


def test_interrupted_tasks_are_marked_honestly_on_restart(service_root):
    _write_config(service_root)
    app = create_app(service_root)
    store = app.state.store
    task, _ = store.create("generate", {"prompt": "x", "shot": {"shotId": "E01-01"}},
                           idempotency_key="k", workbench_job_id="j",
                           effective_profile="16g_plus", profile_negotiation="as_requested")
    store.mark_running(task.task_id, "eng-1")
    store2 = TaskStore(app.state.settings.tasks_dir, kind="video")
    assert store2.get(task.task_id).status == "interrupted"
