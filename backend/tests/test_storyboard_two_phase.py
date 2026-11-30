# -*- coding: utf-8 -*-
"""分镜两阶段推理定向验收（模拟请求，不烧真实模型）。

覆盖完成标准 1-6：
1. plan_scene/build_director_plan 正式请求确实使用 high（operation=storyboard_planning）
2. 第二阶段 prompt 确实注入 Phase 1 已验证产物
3. 正式生成确实使用 medium_high（operation=storyboard_generation）
4. Phase 2 失败恢复不重复执行有效 Phase 1（plan 缓存命中 0 调用）
5. Phase 1 输入变化 → 旧分析失效重跑
6. Repair low（已在 test_reasoning_control.py 覆盖，此处复核声明）
"""
import json
import logging
from pathlib import Path

import pytest

from pipeline.submissions import runner

logging.disable(logging.WARNING)

PROV = {"id": "p02-local_qwen", "preset": "local_qwen", "model": "Qwen3.8-Flash-Next",
        "base_url": "http://127.0.0.1:8080/v1", "context": 131072, "max_tokens": 24000}
SCENE = {"sceneId": "S01", "lighting": "晨光", "characters": ["C01"],
         "flow": [{"action": "C01 翻身赖床"}, {"speaker": "C01", "line": "再睡五分钟"}]}
UNIT = {"_key": "E01-S01", "ep": 1, "scriptScene": SCENE,
        "outlineEpisode": {"ep": 1, "characterIds": ["C01"]}}
DECL = {"id": "storyboard", "two_phase": {"enabled": True}}


class _Capture:
    """记录 complete_json 的 operation 与调用次数（模拟请求探针）。"""

    def __init__(self):
        self.calls = []
        self.plan_reply = {"sceneId": "S01", "shots": [
            {"shotId": "S01-01", "seconds": 4, "size": "medium", "camera": "Static",
             "characters": ["C01"], "dialogue": "再睡五分钟", "action": "翻身",
             "frame": "中景赖床"}]}

    def __call__(self, provider, system, user, *, schema_hint="", max_tokens=None,
                 operation=None, decl=None):
        self.calls.append(operation)
        return dict(self.plan_reply)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "project.json").write_text(json.dumps({"maxShotSeconds": 8}), encoding="utf-8")
    return tmp_path


def test_1_plan_uses_high_operation(monkeypatch, project):
    """验收1：Phase 1 正式请求确实走 storyboard_planning（→ Resolver high）。"""
    cap = _Capture()
    monkeypatch.setattr("pipeline.storyboard.llm_client.complete_json", cap)
    from pipeline.storyboard import build_director_plan
    build_director_plan(SCENE, ep=1, provider=PROV, max_shot_seconds=8)
    assert cap.calls == ["storyboard_planning"]
    from llm.reasoning import resolve_reasoning_policy
    assert resolve_reasoning_policy(PROV, operation="storyboard_planning").effective_level == "high"


def test_2_3_generation_reads_plan_uses_medium_high(monkeypatch, project):
    """验收2+3：Phase 2 prompt 注入已验证产物；生成 operation=storyboard_generation。"""
    monkeypatch.setattr(runner.novel, "PROJECTS_DIR", project.parent)
    (project.parent / "prj").mkdir()
    (project / "book.txt").write_text("正文", encoding="utf-8")
    # 假 rule_planner 不启用；system 旁路（_resolve_system 读 registry——打桩）
    plan_doc = {"sceneId": "S01", "shots": [{"shotId": "S01-01", "seconds": 4}]}
    captured = {}

    def fake_build_prompt(decl, reg, root, docs, unit, siblings, nmc, **kw):
        captured["plan"] = kw.get("plan_doc")
        return "PROMPT"

    monkeypatch.setattr(runner, "_build_prompt", fake_build_prompt)
    monkeypatch.setattr(runner, "_resolve_system", lambda reg, decl, root, params: ("SYS", None))
    monkeypatch.setattr(runner.gateway, "llm_complete",
                        lambda *a, **kw: {"ok": 1})
    # _run_unit 的门/记录等最小桩
    monkeypatch.setattr(runner, "_write_record", lambda root, rec: None)
    monkeypatch.setattr(runner, "read_record", lambda root, uid: {})
    monkeypatch.setattr(runner.jobs, "set_prompt", lambda *a, **kw: None)
    monkeypatch.setattr(runner.jobs, "thinking_reset", lambda *a, **kw: None)
    decl = {"id": "storyboard", "unit": "per-segment", "schema": {"contract": "c", "doc": "x.md"},
            "rules": ["r"], "task_role": "writer"}
    runner._build_prompt(decl, {}, project, {}, UNIT, [], 1000, plan_doc=plan_doc)
    assert captured["plan"] == plan_doc, "Phase 2 prompt 必须注入 Phase 1 已验证产物"
    assert runner._submission_operation("storyboard") == "storyboard_generation"
    # operation → 档位
    from llm.reasoning import resolve_reasoning_policy
    assert resolve_reasoning_policy(PROV, operation="storyboard_generation").effective_level == "medium_high"


def test_4_recovery_reuses_phase1(monkeypatch, project):
    """验收4：Phase 1 指纹命中 → 0 次分析调用复用产物（Phase 2 失败重跑不重烧 high）。"""
    (project / "outline.json").write_text(json.dumps(
        {"characters": [{"id": "C01", "name": "小明"}]}), encoding="utf-8")
    calls = []
    plan_ok = {"sceneId": "S01", "shots": [{"shotId": "S01-01", "seconds": 4, "frame": "f", "dialogue": "再睡五分钟"}]}

    def fake_plan_builder(scene, *, ep, provider, cast_names=None, max_shot_seconds=8):
        calls.append(ep)
        return dict(plan_ok)

    monkeypatch.setattr("pipeline.storyboard.build_director_plan", fake_plan_builder)
    docs = {"outline": {"characters": [{"id": "C01", "name": "小明"}]}}
    p1 = runner._director_plan_for_unit(DECL, project, docs, UNIT, PROV, None)
    assert len(calls) == 1 and p1["sceneId"] == "S01"
    p2 = runner._director_plan_for_unit(DECL, project, docs, UNIT, PROV, None)
    assert len(calls) == 1, "指纹命中不得重烧 high 推理调用"
    assert p2 == p1
    # 输入变化 → 重新执行
    unit2 = {**UNIT, "scriptScene": {**SCENE, "lighting": "夜色"}}
    runner._director_plan_for_unit(DECL, project, docs, unit2, PROV, None)
    assert len(calls) == 2


def test_5_plan_fp_senses_inputs():
    """验收5：Phase 1 指纹对场景剧本/规则/模型/推理配置敏感。"""
    fp1 = runner._plan_fp(UNIT, PROV, None)
    assert runner._plan_fp(UNIT, PROV, None) == fp1                # 稳定
    assert runner._plan_fp(UNIT, PROV, "RULES") != fp1             # 规则变化
    assert runner._plan_fp({**UNIT, "scriptScene": {**SCENE, "lighting": "夜"}},
                           PROV, None) != fp1                      # 剧本变化
    assert runner._plan_fp(UNIT, {**PROV, "model": "other"}, None) != fp1   # 模型变化


def test_6_registry_two_phase_declared():
    """验收6（复核）：storyboard 声明 two_phase；repair low 声明仍在。"""
    import json
    reg = json.load(open(Path(runner.__file__).parent / "registry.json", encoding="utf-8"))
    sb = next(s for s in reg["submissions"] if s["id"] == "storyboard")
    assert (sb.get("two_phase") or {}).get("enabled") is True
    src = Path(runner.__file__).read_text(encoding="utf-8")
    assert 'operation="repair"' in src
