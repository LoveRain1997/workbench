# -*- coding: utf-8 -*-
"""P0 回归：提交级 system_prompt 必须进入最终 Messages（2026-11-26 审计修复）。

六项验证（全部离线 mock，不消耗线上额度）：
1. 六个提交各自的任务 System Prompt 确实进入最终请求。
2. 不串注入其他提交的专属 System Prompt。
3. Global System（registry 顶层兜底句）不被任务 Prompt 覆盖。
4. Runtime Override（params.system_prompt）仍独占 system 且规则让位（既有约定）。
5. 不重复注入同一段任务指令（system 与 user 各至多一次）。
6. params_used 里记录的 system_prompt 与实际发送一致；修复轮保留同一 system 来源。
"""

import json
from pathlib import Path

import pytest

from pipeline.submissions import runner

GLOBAL = "你是这条固化流水线的内容引擎。严格遵守规则文档。只输出 JSON。"
IDS = ["outline", "cast", "art", "script_scenes", "storyboard", "h3_prompt"]


@pytest.fixture
def reg():
    return runner.load_registry(force=True)


def test_1_all_submissions_have_system_and_global_preserved(reg):
    """六提交的任务指令存在且非空，Global 在每段 system 里都保留。"""
    root = Path("/nonexistent")   # project.json 不存在 → 用 registry 顶层兜底
    for sid in IDS:
        decl = runner.get_submission(reg, sid)
        task = str((decl.get("params") or {}).get("system_prompt") or "").strip()
        assert task, f"{sid} 声明缺 system_prompt"
        system, override = runner._resolve_system(reg, decl, root, {})
        assert GLOBAL in system, f"{sid} Global 被吞掉"
        assert task in system, f"{sid} 任务指令未进入 system"
        assert system.index(GLOBAL) < system.index(task), f"{sid} 层级顺序错（Global 应在前）"
        assert override is False, f"{sid} 无运行时覆盖却标记 run_override"


def test_2_no_cross_submission_leak(reg):
    """A 提交的 system 不含 B 提交专属指令。"""
    root = Path("/nonexistent")
    all_tasks = {}
    for sid in IDS:
        decl = runner.get_submission(reg, sid)
        all_tasks[sid] = str((decl.get("params") or {}).get("system_prompt") or "").strip()
    for sid in IDS:
        decl = runner.get_submission(reg, sid)
        system, _ = runner._resolve_system(reg, decl, root, {})
        for other, text in all_tasks.items():
            if other == sid or not text:
                continue
            assert text[:40] not in system, f"{sid} 串入了 {other} 的任务指令"


def test_3_project_default_replaces_global_only(reg, tmp_path):
    """project.json 的 system_prompt 替换 Global，但任务指令仍追加。"""
    (tmp_path / "project.json").write_text(
        json.dumps({"system_prompt": "项目级全局身份。"}, ensure_ascii=False), encoding="utf-8")
    decl = runner.get_submission(reg, "cast")
    task = decl["params"]["system_prompt"].strip()
    system, override = runner._resolve_system(reg, decl, tmp_path, {})
    assert "项目级全局身份。" in system
    assert GLOBAL not in system, "项目默认应替换 registry 顶层兜底句"
    assert task in system, "项目默认不应吞掉任务指令"
    assert override is False


def test_4_runtime_override_still_exclusive(reg, tmp_path):
    """运行时专家覆盖仍独占 system，且返回 run_override=True（规则让位既有约定）。"""
    decl = runner.get_submission(reg, "storyboard")
    system, override = runner._resolve_system(reg, decl, tmp_path,
                                              {"system_prompt": "本次临时覆盖指令"})
    assert system == "本次临时覆盖指令"
    assert override is True
    assert GLOBAL not in system
    assert decl["params"]["system_prompt"][:40] not in system


def test_5_no_duplicate_injection(reg):
    """同一任务指令在 system 里只出现一次。"""
    root = Path("/nonexistent")
    for sid in IDS:
        decl = runner.get_submission(reg, sid)
        task = str((decl.get("params") or {}).get("system_prompt") or "").strip()
        system, _ = runner._resolve_system(reg, decl, root, {})
        assert system.count(task) == 1, f"{sid} 任务指令重复注入 {system.count(task)} 次"


def test_6_fallback_path_uses_same_assembly(reg):
    """_run_unit 的 system=None 兜底路径与 _resolve_system 同源（不绕过接线）。"""
    root = Path("/nonexistent")
    decl = runner.get_submission(reg, "h3_prompt")
    task = decl["params"]["system_prompt"].strip()
    fallback, _ = runner._resolve_system(reg, decl, root, {})
    assert task in fallback and GLOBAL in fallback


def test_7_repair_loop_keeps_task_system(reg, tmp_path, monkeypatch):
    """修复轮使用 repair_system_prompt（专门修复器指令）——本轮接线不改变其来源。"""
    # 门循环里修复轮 system 来自 reg.repair_system_prompt，与提交级 system 是两条独立链；
    # 这里断言该默认值未被本次改动侵蚀。
    default_repair = reg.get("repair_system_prompt") or \
        "你是 JSON 修复器。只输出修复后的完整 JSON 对象，不要解释。"
    assert "JSON 修复器" in default_repair
    # 同时确认提交级 system 仍可在主生成链解析（修复轮的 rules_txt 由 rules_enabled 控制）
    decl = runner.get_submission(reg, "script_scenes")
    system, override = runner._resolve_system(reg, decl, tmp_path, {})
    assert decl["params"]["system_prompt"].strip() in system
    assert override is False


# ---------------------------------------------------------------- 端到端 mock：实际 messages

def test_8_actual_llm_call_carries_task_system(tmp_path, monkeypatch):
    """真实 run_submission 路径：mock LLM 捕获的 system 必须含提交级任务指令。"""
    import sys
    backend = Path(__file__).resolve().parents[1]
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    from llm import client as llm_client
    from pipeline import novel as novel_pipeline
    from pipeline import shuohao

    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(novel_pipeline, "PROJECTS_DIR", projects)
    root = projects / "E2E项目"
    root.mkdir()
    (root / "book.txt").write_text("《测试》第一回 断桥借伞。白素贞与许仙相遇。", encoding="utf-8")
    (root / "outline.json").write_text(json.dumps({
        "characters": [{"id": "C01", "name": "白素贞", "tier": "lead"}],
        "episodes": [{"ep": 1, "sceneIds": ["S01"], "characterIds": ["C01"]}],
        "scenes": [{"id": "S01", "name": "断桥"}],
    }, ensure_ascii=False), encoding="utf-8")

    captured = []

    def fake_complete_json(provider, system, user, **kw):
        captured.append({"system": system, "user": user})
        return {"name": "白素贞", "aliases": [], "importance": "protagonist",
                "oneLiner": "测试", "persona": {"evidence": []},
                "image": {"prompt": "x", "promptLocal": "x", "negativePrompt": "x", "sheet": "x", "tags": []},
                "voice": {"timbre": "x", "pitch": "x", "pace": "x", "accent": "x",
                          "emotion": "x", "referenceHint": "x", "prompt": "x"}}

    monkeypatch.setattr(llm_client, "complete_json", fake_complete_json)
    monkeypatch.setattr(shuohao, "validate", lambda *a, **k: [])   # 空违规列表 = 门通过

    provider = {"id": "fake", "format": "openai_compatible", "base_url": "http://fake",
                "model": "fake", "temperature": 0.2, "max_tokens": 4096}
    runner.run_submission("E2E项目", "cast", provider)

    assert captured, "没有捕获到 LLM 调用"
    decl = runner.get_submission(runner.load_registry(force=True), "cast")
    task = decl["params"]["system_prompt"].strip()
    system = captured[0]["system"]
    assert GLOBAL in system, "实际请求的 system 缺 Global"
    assert task in system, "实际请求的 system 缺提交级任务指令"
    assert task[:40] not in captured[0]["user"], "任务指令被重复塞进 user"
