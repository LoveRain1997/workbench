# -*- coding: utf-8 -*-
"""H3 Image Service API 测试。

测试用**临时服务根**（config + assets 拷进去），不污染仓库目录；
覆盖：健康检查、运行时状态的诚实声明（不假装 import 了 vendor）、
任务全链（创建→执行→产物下载→哈希一致）、幂等重放、档位协商（拒绝高档/
接受低档/需求超限）、校验错误、任务历史持久化与重启 interrupted 标记。
"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SERVICE_ROOT = Path(__file__).resolve().parents[1]
for p in (SERVICE_ROOT,):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from app.controller.task_store import TaskStore
from app.main import create_app  # noqa: E402


@pytest.fixture
def service_root(tmp_path):
    root = tmp_path / "svc"
    (root / "config").mkdir(parents=True)
    (root / "assets").mkdir()
    shutil.copyfile(SERVICE_ROOT / "assets" / "sample.png", root / "assets" / "sample.png")
    return root


def _write_config(root: Path, **overrides):
    cfg = {"service": "image", "server": {"host": "127.0.0.1", "port": 8121},
           "execution": {"mode": overrides.get("mode", "fixture")},
           "runtime": {"vram_profile": overrides.get("vram_profile", "auto"),
                       "lazy_load": True},
           "models": {"name": "moss_local"},
           "storage": {"data_dir": str(root / "data")},
           "logging": {"level": "WARNING"},
           "vendor": {"root": "vendor", "source_revision": None}}
    (root / "config" / "default.yaml").write_text(
        json.dumps(cfg), encoding="utf-8")


@pytest.fixture
def client(service_root):
    _write_config(service_root)
    app = create_app(service_root)
    return TestClient(app), service_root


def _submit(client, **extra):
    payload = {"operation": "text_to_image", "prompt": "雾城清晨，雾从山那边漫过来",
               "ratio": "2:3", "seed": 1101, **extra}
    return client.post("/v1/tasks", json=payload)


def test_health_and_runtime_are_honest(client):
    client, _ = client
    assert client.get("/health/live").json() == {"status": "ok"}
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    status = client.get("/v1/runtime/status").json()
    assert status["execution_mode"] == "fixture"
    assert status["vendor"] == {"mode": "fixture", "source_revision": None,
                                "imported": False}          # Controller 不 import vendor/torch
    assert status["engine_state"] in ("ready", "busy")
    models = client.get("/v1/models").json()
    assert models == [{"id": "moss_local", "fixture": True}]


def test_full_task_lifecycle_and_verifiable_artifact(client):
    client, _ = client
    resp = _submit(client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "queued" and body["task_id"].startswith("image-")
    assert body["idempotent_replay"] is False
    assert body["engine_request_id"] is None or body["engine_request_id"].startswith("eng-")

    task_id = body["task_id"]
    deadline = __import__("time").time() + 5
    while __import__("time").time() < deadline:
        task = client.get(f"/v1/tasks/{task_id}").json()
        if task["status"] in ("completed", "failed"):
            break
        __import__("time").sleep(0.02)
    assert task["status"] == "completed", task
    art = task["artifact"]
    assert art["fixture"] is True and art["file"] and art["sha256"].startswith("sha256:")

    # 产物逐字节可下载，且哈希与任务记录一致
    downloaded = client.get(f"/v1/tasks/{task_id}/artifact")
    assert downloaded.status_code == 200
    digest = "sha256:" + hashlib.sha256(downloaded.content).hexdigest()
    assert digest == art["sha256"]
    assert len(downloaded.content) == art["size"]


def test_idempotency_key_replays_without_a_new_task(client):
    client, _ = client
    first = _submit(client, idempotency_key="wb-job-42")
    second = _submit(client, idempotency_key="wb-job-42")
    assert first.status_code == 201 and second.status_code == 200
    assert second.json()["task_id"] == first.json()["task_id"]
    assert second.json()["idempotent_replay"] is True
    assert len(client.get("/v1/tasks").json()) == 1


def test_validation_errors_carry_media_codes(client):
    client, _ = client
    no_prompt = client.post("/v1/tasks", json={"operation": "text_to_image"})
    assert no_prompt.status_code == 422
    assert no_prompt.json()["detail"]["error"]["code"] == "MEDIA_VALIDATION"
    bad_ratio = _submit(client, ratio="7:5")
    assert bad_ratio.status_code == 422
    bad_op = client.post("/v1/tasks", json={"operation": "make_coffee", "prompt": "x"})
    assert bad_op.status_code == 422
    missing = client.get("/v1/tasks/image-doesnotexist")
    assert missing.status_code == 404


def test_profile_negotiation_rejects_higher_tier(service_root):
    """Engine 是 8g 档时：请求 16g_plus → 拒绝（不静默降档）；
    需求超出 8g 画布上限 → 同样拒绝。"""
    _write_config(service_root, vram_profile="8g")
    client = TestClient(create_app(service_root))
    too_high = _submit(client, vram_profile="16g_plus")
    assert too_high.status_code == 422
    assert too_high.json()["detail"]["error"]["code"] == "MEDIA_INSUFFICIENT_VRAM"
    over_canvas = _submit(client, requirements={"max_width": 1344, "max_height": 768})
    assert over_canvas.status_code == 422
    assert over_canvas.json()["detail"]["error"]["code"] == "MEDIA_INSUFFICIENT_VRAM"
    # 显式低档：接受，并如实标记 downgraded_from_request
    lower = _submit(client, vram_profile="8g")
    assert lower.status_code == 201
    assert lower.json()["profile_negotiation"] == "as_requested"


def test_vendor_mode_reports_not_implemented_instead_of_faking(service_root):
    """comfy_vendor 在 P2 前**如实报 501**，任务标记失败——绝不假装能跑（禁止事项 8/9）。"""
    _write_config(service_root, mode="comfy_vendor")
    client = TestClient(create_app(service_root))
    resp = _submit(client)
    assert resp.status_code == 501
    assert resp.json()["detail"]["error"]["code"] == "MEDIA_NOT_IMPLEMENTED"
    task_id = client.get("/v1/tasks").json()[0]["task_id"]
    task = client.get(f"/v1/tasks/{task_id}").json()
    assert task["status"] == "failed"                    # 不卡在 queued
    assert task["error"]["code"] == "MEDIA_NOT_IMPLEMENTED"
    art = client.get(f"/v1/tasks/{task_id}/artifact")
    assert art.status_code == 409                        # 失败任务没有产物


def test_cancel_terminal_task_is_a_conflict(client):
    client, _ = client
    resp = _submit(client)
    task_id = resp.json()["task_id"]
    deadline = __import__("time").time() + 5
    while __import__("time").time() < deadline:
        if client.get(f"/v1/tasks/{task_id}").json()["status"] == "completed":
            break
        __import__("time").sleep(0.02)
    conflict = client.post(f"/v1/tasks/{task_id}/cancel")
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["error"]["code"] == "MEDIA_CONFLICT"


def test_task_history_survives_restart_and_marks_interruption(service_root):
    """重启后：历史任务原样可读；上次没跑完的诚实标记 interrupted（§10）。"""
    _write_config(service_root)
    app = create_app(service_root)
    store = app.state.store
    task, _replayed = store.create("text_to_image", {"prompt": "x"}, idempotency_key="k1",
                                   workbench_job_id="job-1",
                                   effective_profile="16g_plus",
                                   profile_negotiation="as_requested")
    store.mark_running(task.task_id, "eng-abc")
    store2 = TaskStore(app.state.settings.tasks_dir, kind="image")
    resumed = store2.get(task.task_id)
    assert resumed.status == "interrupted"
    assert resumed.error["code"] == "MEDIA_TASK_INTERRUPTED"
    assert store2.get("nonexistent") is None
    # 同 key 的历史仍在：新提交不会被旧 key 误判为可复用（interrupted 不是可复用态）
    fresh, replayed = store2.create("text_to_image", {"prompt": "x"}, idempotency_key="k1",
                                    workbench_job_id="job-1",
                                    effective_profile="16g_plus",
                                    profile_negotiation="as_requested")
    assert replayed is False and fresh.task_id != task.task_id
