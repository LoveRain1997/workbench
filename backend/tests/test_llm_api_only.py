# -*- coding: utf-8 -*-
"""LLM 全 API 接入 + 模型名必填 + 档案编辑 TDD。

注意：测试全程把 settings.CONFIG_PATH 指向 tmp_path，绝不读取真实 llm.yaml（含密钥）。
"""

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient                                   # noqa: E402

import api                                                                  # noqa: E402
from config import settings                                                 # noqa: E402
from llm import client as llm_client                                        # noqa: E402
from llm import presets                                                     # noqa: E402
from robust import errors as wb_errors                                      # noqa: E402


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "llm.yaml"
    monkeypatch.setattr(settings, "CONFIG_PATH", p)
    return p


VALID = {"preset": "glm_zhipu", "name": "GLM", "base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
         "model": "glm-4.6", "api_key": "sk-test-key-0000", "temperature": 0.2}


def test_presets_are_api_only(cfg):
    for key, p in presets.PRESETS.items():
        assert p["format"] in ("openai_compatible", "anthropic"), key
    local = presets.PRESETS["local_qwen"]
    assert local["format"] == "openai_compatible"
    assert local["base_url"].startswith("http://")
    assert not local.get("model")          # 本地服务模型 ID 也必须用户填，不预置 gguf 路径


def test_model_name_required_at_save(cfg):
    bad = dict(VALID, model="   ")
    with pytest.raises(ValueError, match="模型名称必填"):
        settings.upsert(bad)
    with pytest.raises(ValueError, match="API 地址"):
        settings.upsert(dict(VALID, base_url="not-a-url"))
    with pytest.raises(ValueError, match="已移除"):
        settings.upsert(dict(VALID, format="llama_cpp"))


def test_edit_preserves_key_and_clears_stale_test(cfg):
    saved = settings.upsert(dict(VALID, lastTest={"ok": True, "latency_ms": 12}))
    updated = settings.upsert({"id": saved["id"], "preset": "glm_zhipu", "name": "GLM v2",
                               "base_url": VALID["base_url"], "model": "glm-4.7"})
    row = settings.get_provider(updated["id"])
    assert row["api_key"] == "sk-test-key-0000"        # 掩码视图不回传 key → 空 key = 保留
    assert row["max_tokens"] == saved["max_tokens"]    # 未提交字段不静默重置
    assert row["lastTest"] is None                     # 模型变了 → 旧连通结果失效
    assert row["model"] == "glm-4.7"


def test_legacy_direct_call_fails_loudly(cfg):
    legacy = {"format": "llama_cpp", "model": "/path/to/model.gguf", "temperature": 0.2,
              "max_tokens": 1024}
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        llm_client.complete(legacy, "system", "user")
    assert ei.value.code == "CONFIG"
    assert "llama-server" in str(ei.value)
    with pytest.raises(wb_errors.WorkbenchError):
        llm_client.list_models(legacy)


def test_provider_validate_and_put_endpoint(cfg):
    client = TestClient(api.app)
    r = client.post("/api/llm/providers/validate", json={"provider": dict(VALID, model="")})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["code"] == "PROVIDER_MODEL_REQUIRED"

    r = client.post("/api/llm/providers/validate", json={"provider": VALID})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    r = client.put("/api/llm/providers", json=dict(VALID, model=""))
    assert r.status_code == 400
    assert "模型名称必填" in str(r.json()["detail"])


def test_masked_view_flags_legacy(cfg):
    settings.save({"providers": [dict(VALID, id="p99-local", format="llama_cpp")],
                   "active_id": "p99-local"})
    view = settings.masked_view(settings.load())
    row = view["providers"][0]
    assert "api_key" not in row
    assert row["deprecated"] is True
    assert "llama-server" in row["migration_hint"]


def test_empty_model_is_rejected_before_network(cfg):
    broken = dict(VALID, model="   ", api_key="")
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        llm_client.complete(broken, "system", "user")
    assert ei.value.code == "CONFIG"
    assert "模型名称" in str(ei.value)
    result = llm_client.test_connection(broken)
    assert result["ok"] is False
    assert "模型名称" in result["detail"]


def test_empty_api_reply_fails_loudly(cfg, monkeypatch):
    """p04 现象：流成功但 content 全空——曾经静默返回空串让修复轮空转 3 次。"""
    import types
    import openai

    class _Chat:
        def __init__(self):
            self.completions = self

        def create(self, **kwargs):
            chunk = types.SimpleNamespace(choices=[types.SimpleNamespace(
                delta=types.SimpleNamespace(content=""), finish_reason="stop")])
            return iter([chunk])

    class _FakeOpenAI:
        def __init__(self, *a, **kw):
            self.chat = _Chat()

    monkeypatch.setattr(openai, "OpenAI", _FakeOpenAI)
    with pytest.raises(RuntimeError, match="空内容"):
        llm_client.complete(dict(VALID, format="openai_compatible"), "system", "user")


def test_masked_view_flags_missing_model(cfg):
    settings.save({"providers": [dict(VALID, id="p98-empty", model="")],
                   "active_id": "p98-empty"})
    row = settings.masked_view(settings.load())["providers"][0]
    assert row["model_missing"] is True
    assert "模型名称" in row["validation_hint"]
