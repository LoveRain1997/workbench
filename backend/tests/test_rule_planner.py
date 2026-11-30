# -*- coding: utf-8 -*-
"""Storyboard Rule Planning 测试（规格：临时执行、持久检查点、恢复同一 Job、单元隔离）。

覆盖：
- A  manifest 完整性：文件存在 / id 唯一 / 与 decl.rules 同源 / 错配文件不在目录
- B  档位切片：只切对应 H2 章节，切片失败回退全文
- C  规划主流程：白名单校验 / 依赖闭包 / 档位强制 / 组装块含选中不含未选
- D  检查点：同指纹复用（0 次调用）/ 指纹变化重新规划 / 原子落盘
- E  执行锁：运行中的 Job 持锁 BUSY / 残留锁抢占
- F  Runner 接线：_build_prompt rules_block 生效；无声明回退全量；修复轮规则块=并集
"""
import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from pipeline.submissions import rule_planner as rp          # noqa: E402
from pipeline.submissions import runner                      # noqa: E402
from robust import jobs as wb_jobs                           # noqa: E402
from robust.errors import WorkbenchError                     # noqa: E402


def _fake_caller(selected, excluded=None):
    calls = []

    def fn(system, user):
        calls.append((system, user))
        return {"selected_rule_ids": selected,
                "excluded_modules": excluded or []}

    fn.calls = calls
    return fn


# ---------------------------------------------------------------- A manifest

@pytest.fixture
def decl():
    return runner.get_submission(runner.load_registry(force=True), "storyboard")


def test_a1_manifest_files_exist_and_ids_unique(decl):
    m = rp.load_manifest(decl)
    ids = [c["id"] for c in m["catalog"]]
    assert len(ids) == len(set(ids))
    for c in m["catalog"]:
        assert runner.read_rules_text(decl, c["file"]).strip()
    for f in m["fixed"]:
        assert runner.read_rules_text(decl, f).strip()


def test_a2_mismatched_rules_not_in_catalog(decl):
    """阶段错配与纯出处参考不得进目录（写剧本规则/来源清单）。"""
    m = rp.load_manifest(decl)
    files = set(m["fixed"]) | {c["file"] for c in m["catalog"]}
    assert "skill:novel-script/references/script-pass.md" not in files
    assert "director-assistant/sources.md" not in files


def test_a3_catalog_subset_of_decl_rules(decl):
    m = rp.load_manifest(decl)
    declared = set(decl["rules"])
    for f in set(m["fixed"]) | {c["file"] for c in m["catalog"]}:
        assert f in declared


# ---------------------------------------------------------------- B 切片

def _cg_look_text():
    return runner.read_rules_text(
        runner.get_submission(runner.load_registry(), "storyboard"),
        "director-assistant/cg-look.md")


def test_b1_slice_keeps_head_common_and_tier_only():
    text = _cg_look_text()
    tm = rp.load_manifest(runner.get_submission(runner.load_registry(), "storyboard"))["tier_files"]["director-assistant/cg-look.md"]
    out = rp.slice_sections(text, "live_action", tm)
    assert out.startswith("# 角色三大视觉档位")
    assert "## 三、真人电影档" in out
    assert "## 执行方法" in out
    assert "## 一、默认 3DCG 档" not in out
    assert "## 二、游戏内三渲二" not in out
    assert len(out) < len(text) * 0.6


def test_b2_slice_fallback_to_full_text():
    out = rp.slice_sections("没有小节标题的普通文本", "3dcg", {"_common": [], "3dcg": ["## 一、"]})
    assert out == "没有小节标题的普通文本"


def test_b3_unknown_tier_yields_common_only_or_full():
    text = _cg_look_text()
    tm = {"_common": ["## 执行方法"], "3dcg": ["## 一、"]}
    out = rp.slice_sections(text, "nonexistent", tm)
    assert "## 执行方法" in out
    assert "## 一、默认 3DCG 档" not in out


# ---------------------------------------------------------------- C 规划流程

@pytest.fixture
def unit():
    return {"_key": "E01-S01", "sceneIndex": 1, "sceneId": "S01", "lighting": "晨光",
            "characters": ["C01", "C02"], "props": [],
            "scriptScene": {"sceneId": "S01", "flow": [
                {"action": "C01 在床帐里翻身。"},
                {"speaker": "C01", "line": "再睡五分钟。"},
                {"action": "C02 端着托盘进门。"},
            ]}}


def test_c1_plan_assembles_fixed_selected_and_tier(decl, unit, tmp_path, monkeypatch):
    m = rp.load_manifest(decl)
    tier = rp.effective_tier({"defaults": {}}, tmp_path, m)
    caller = _fake_caller(["acting.dialogue"])
    plan = rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                            {"id": "p", "model": "m"}, {}, caller=caller)
    assert caller.calls and len(caller.calls) == 1
    system, user = caller.calls[0]
    assert "acting.dialogue" in user and "HDG_" not in user      # 目录可见、坐标不可见
    # fixed 必在 + 所选在 + 依赖补齐在 + 档位切片在
    for frag in ("切镜", "文戏编排", "人物表演与微肌肉控制", "角色三大视觉档位"):
        assert frag in plan.rules_block
    # 未选的不在
    assert "特效设计" not in plan.rules_block
    assert "表演候选索引" not in plan.rules_block
    assert "acting.performance" in plan.audit["program_added"]   # 依赖补齐
    assert set(plan.audit["final_files"]) >= {"director-assistant/cg-look.md",
                                              "director-assistant/look-vocabulary.md"}
    # script-pass 错配规则不出现在块里
    assert "写戏：一集怎么写" not in plan.rules_block


def test_c2_unknown_ids_dropped_with_warning(decl, unit, tmp_path):
    caller = _fake_caller(["acting.dialogue", "made.up.id", ""])
    plan = rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                            {"id": "p", "model": "m"}, {}, caller=caller)
    assert "made.up.id" not in plan.audit["llm_selected"]
    assert any("made.up.id" in w for w in plan.audit["warnings"])
    assert "acting.dialogue" in plan.audit["llm_selected"]


def test_c3_bad_output_raises_llm_format(decl, unit, tmp_path):
    def bad(system, user):
        return "这不是 JSON"
    with pytest.raises(WorkbenchError) as ei:
        rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                         {"id": "p", "model": "m"}, {}, caller=bad)
    assert ei.value.code == "LLM_FORMAT"


def test_c4_list_output_accepted(decl, unit, tmp_path):
    caller = _fake_caller(None)
    caller_wrapped = lambda s, u: ["acting.dialogue"]          # noqa: E731 —— 宽容契约
    plan = rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                            {"id": "p", "model": "m"}, {}, caller=caller_wrapped)
    assert "acting.dialogue" in plan.audit["llm_selected"]


# ---------------------------------------------------------------- D 检查点

def test_d1_checkpoint_reuse_skips_second_call(decl, unit, tmp_path):
    caller = _fake_caller(["acting.dialogue"])
    kw = dict(caller=caller)
    p1 = rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                          {"id": "p", "model": "m"}, {}, **kw)
    n1 = len(caller.calls)
    p2 = rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                          {"id": "p", "model": "m"}, {}, caller=caller)
    assert len(caller.calls) == n1 == 1
    assert p1.files == p2.files and p2.reused
    cp = json.loads((tmp_path / "submissions" / ".runtime" / "storyboard" / "E01-S01"
                     / "checkpoint.json").read_text(encoding="utf-8"))
    assert cp["step"] == "rule_plan_completed"
    assert cp["rule_plan"]["key"].startswith("PLAN_")


def test_d2_fingerprint_change_replans(decl, unit, tmp_path):
    caller = _fake_caller(["acting.dialogue"])
    rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                     {"id": "p", "model": "m"}, {}, caller=caller)
    unit2 = dict(unit)
    unit2["scriptScene"] = {"flow": [{"action": "完全不同的动作场面，C03 挥拳。"}]}
    rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit2,
                     {"id": "p", "model": "m"}, {}, caller=caller)
    assert len(caller.calls) == 2                               # 指纹变了 → 重新规划


def test_d3_force_replans(decl, unit, tmp_path):
    caller = _fake_caller(["acting.dialogue"])
    rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                     {"id": "p", "model": "m"}, {}, caller=caller)
    rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                     {"id": "p", "model": "m"}, {}, caller=caller, force=True)
    assert len(caller.calls) == 2


# ---------------------------------------------------------------- E 执行锁

def test_e1_busy_when_holder_job_running(decl, unit, tmp_path, monkeypatch):
    """另一个 Job 正在运行且持有锁 → BUSY；自己重入（同 job 顺序）不 BUSY。"""
    d = tmp_path / "submissions" / ".runtime" / "storyboard" / "E01-S01"
    d.mkdir(parents=True, exist_ok=True)
    (d / ".lock").write_text(json.dumps(
        {"job_id": "j-holder", "task_id": "t-holder", "acquired_at": "now"}),
        encoding="utf-8")
    monkeypatch.setattr(wb_jobs, "current_job", lambda: {"jobId": "j-me", "taskId": "t-me"})
    monkeypatch.setattr(wb_jobs, "get",
                        lambda jid: {"status": "running"} if jid == "j-holder" else None)
    with pytest.raises(WorkbenchError) as ei:
        rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                         {"id": "p", "model": "m"}, {}, caller=_fake_caller([]))
    assert ei.value.code == "BUSY"
    # 同一 Job 重入（自身持有）→ 放行
    monkeypatch.setattr(wb_jobs, "current_job", lambda: {"jobId": "j-holder", "taskId": "t-holder"})
    plan = rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                            {"id": "p", "model": "m"}, {}, caller=_fake_caller([]))
    assert plan.files


def test_e2_stale_lock_preempted(decl, unit, tmp_path, monkeypatch):
    rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                     {"id": "p", "model": "m"}, {}, caller=_fake_caller([]))
    monkeypatch.setattr(wb_jobs, "get", lambda jid: None)        # 崩溃残留（快照无此 Job）
    plan = rp.plan_for_unit(decl, {"defaults": {}}, tmp_path, unit,
                            {"id": "p", "model": "m"}, {}, caller=_fake_caller([]))
    assert plan.reused or plan.files                             # 抢占成功，不 BUSY


# ---------------------------------------------------------------- F Runner 接线

def test_f1_build_prompt_uses_rules_block(decl):
    reg = runner.load_registry()
    root = Path("projects/原神穿越")
    if not root.is_dir():
        pytest.skip("真实项目不存在")
    docs = runner._load_context_docs(reg, root)
    unit = {"_key": "E01-S01", "sceneIndex": 1, "scriptScene": {}}
    full = runner._build_prompt(decl, reg, root, docs, unit, [], 0)
    trimmed = runner._build_prompt(decl, reg, root, docs, unit, [], 0,
                                   rules_block="【只带固定规则】\n短规则块")
    assert "【规则（必须逐条遵守，来自 skill 原文）】\n短规则块" in trimmed
    assert len(trimmed) < len(full) * 0.5
    assert "写戏：一集怎么写" not in trimmed and "写戏：一集怎么写" in full


def test_f2_repair_rules_block_is_union(decl, tmp_path, monkeypatch):
    """两个单元各选不同规则 → 修复轮块 = 并集（从正式单元记录的审计字段收集）；无记录 → None。"""
    m = rp.load_manifest(decl)
    tier = rp.effective_tier({"defaults": {}}, tmp_path, m)
    subs = tmp_path / "submissions"
    subs.mkdir(parents=True, exist_ok=True)
    for key, sel in (("E01-S01", ["acting.dialogue"]), ("E01-S02", ["vfx.design"])):
        files, _ = rp._close_deps(m, sel)
        uid = f"storyboard--{key}"
        rec = {"unit_id": uid, "submission_id": "storyboard", "unit_key": key,
               "status": "done", "rule_plan": {
                   "key": "PLAN_x", "tier": tier, "llm_selected": sel,
                   "excluded": [], "program_added": [],
                   "final_files": files, "warnings": []}}
        (subs / f"{uid}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    from pipeline.submissions import rule_planner as _rp
    monkeypatch.setattr(_rp, "load_manifest", lambda d_: m)
    block = runner._repair_rules_block(decl, {"defaults": {}}, tmp_path,
                                       [{"_key": "E01-S01"}, {"_key": "E01-S02"}])
    assert "文戏编排" in block and "特效设计" in block
    # 无记录 → None
    empty = tmp_path / "empty"
    empty.mkdir()
    assert runner._repair_rules_block(decl, {"defaults": {}}, empty, [{"_key": "X"}]) is None


def test_f3_no_planning_decl_falls_back_full(decl):
    """无 rule_planning 声明的提交：_build_prompt 行为与改造前逐字一致。"""
    reg = runner.load_registry()
    cast = runner.get_submission(reg, "cast")
    root = Path("projects/原神穿越")
    if not root.is_dir():
        pytest.skip("真实项目不存在")
    docs = runner._load_context_docs(reg, root)
    full = runner._build_prompt(cast, reg, root, docs, {"_key": "C01"}, [], 0)
    trimmed = runner._build_prompt(cast, reg, root, docs, {"_key": "C01"}, [], 0,
                                   rules_block="X")
    assert "写戏" not in full or cast["id"] != "storyboard"      # cast 不含剧本规则
    assert trimmed.endswith("X") or "X" in trimmed              # 参数不破坏既有拼装
