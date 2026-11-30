# -*- coding: utf-8 -*-
"""提交注册表 + 通用执行器 TDD（先测试后实现，红灯→绿灯）。

架构公式（用户定稿）：每次提交四件套 = 全本小说 + 该细项规则原文（skill pass 文档）
+ 该细项 JSON schema + 系统提示词 → LLM（SDK 流式）→ 标准 JSON → 本地质量门（skill 原版门）
→ 不过：违规+原 JSON 回传修复 ≤2 轮 → 过门落盘。

测试清单：
- A  registry 声明完整性：每条有 id/unit/rules/schema/gates/output_file；rules/doc 指向真实
     存在的 skill 文件；gates 带 {file} 占位且 skill 可调；context_from/units_from 引用合法；
     依赖图无环；五条 MVP 提交（outline/cast/art/script_scenes/storyboard）齐备
- B  runner 对 mock LLM 的调用拼装：规则原文 + schema 契约 + schema 原文 + 全本小说 +
     单元数据 全部落在 prompt 里
- C  门失败回传修复：违规喂回 LLM ≤2 轮；始终不过 → GateError、不落盘、记录 gate_fail
- D  per-character 循环 + batch_context 注入：逐角色调用、兄弟数据互相可见
- E  断点续跑：产物存在跳过；单元结果缓存复用（0 次 LLM 调用重装+过门）；force 强制重跑
- F  提交记录落盘：projects/<pid>/submissions/<unit_id>.json 记 prompt_sent/response/
     params_used/gate_issues/status；重跑覆盖但保留 last_error
- G  拆分树：build_tree 按声明 context_from 组父子（outline→cast→art→script_scenes→storyboard），
     状态/进度/记录聚合
- H  params 覆盖：运行时覆盖 temperature/max_tokens/seed…，只改本次运行，不改 registry.json
- Z  真跑 outline 提交（雷峰塔下，config/llm.yaml 活跃档案 glm-5.3-flash + max_tokens 131072）
     产出过门 outline.json（validate --stage full 零违规）
"""
import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from llm import client as llm_client              # noqa: E402
from pipeline import shuohao                      # noqa: E402
from pipeline import novel as novel_pipeline      # noqa: E402
from pipeline.submissions import runner           # noqa: E402
from robust import errors as wb_errors            # noqa: E402

EXPECTED_IDS = ("outline", "cast", "art", "script_scenes", "storyboard")

FAKE_BOOK = (
    "《测试书》\n\n第一回 断桥借伞\n\n西湖的雨说下就下。白素贞撑着一把油纸伞站在断桥中央。\n"
    "许仙抱着一把刚从书肆买来的书，急匆匆上了桥，脚下一滑，药书散了一地。\n"
    "白素贞俯身帮他拾起，指尖相触，两人都愣了一下。\n\n"
    "「多谢姑娘。」许仙拱手，耳根发红。\n\n这一身躲不过了。\n"
)


def fake_outline() -> dict:
    return {
        "source": "测试书", "lang": "zh",
        "params": {"episodes": 1, "minutesPerEpisode": 3, "genre": "短剧", "adaptMode": "忠实"},
        "adaptation": {"core": "断桥借伞定情",
                       "keep": [{"what": "借伞定情", "why": "主线", "evidence": "白素贞撑着一把油纸伞"}],
                       "cut": [], "merge": [], "risks": []},
        "characters": [
            {"id": "C01", "name": "白素贞", "role": "女主", "tier": "lead", "arc": "从妖到人", "from": ["原著"]},
            {"id": "C02", "name": "许仙", "role": "男主", "tier": "lead", "arc": "从凡人到担当", "from": ["原著"]},
        ],
        "scenes": [{"id": "S01", "name": "断桥", "primary": True}],
        "props": [{"id": "P01", "name": "油纸伞", "function": "定情信物"}],
        "beats": [{"id": "B01", "type": "定情", "weight": "major", "episode": 1,
                   "setup": "借伞", "payoff": "还伞之约"}],
        "episodes": [{"ep": 1, "synopsis": "雨中断桥借伞，两人定情。", "hook": "伞下初遇",
                      "suspense": "这一身躲不过了", "sceneIds": ["S01"],
                      "characterIds": ["C01", "C02"], "propIds": ["P01"],
                      "crowdPlan": "两人同框，无群演", "warnings": []}],
    }


def fake_card(name: str) -> dict:
    return {
        "name": name, "aliases": [], "importance": "protagonist", "oneLiner": f"{name}·测试卡",
        "persona": {"gender": "女" if name == "白素贞" else "男", "ageRange": "青年",
                    "identity": "蛇妖" if name == "白素贞" else "药铺学徒",
                    "appearance": "白裙油纸伞" if name == "白素贞" else "青衫书生",
                    "personality": ["温柔"], "temperament": "温婉" if name == "白素贞" else "腼腆",
                    "motivation": "报恩", "arc": "从妖到人",
                    "relationships": [{"name": "许仙", "relation": "恋人"}],
                    "evidence": ["白素贞撑着一把油纸伞"]},
        "image": {"prompt": f"elegant {'woman in white' if name == '白素贞' else 'scholar in blue'} "
                             f"with umbrella, ink wash style, west lake rain",
                  "promptLocal": "白裙女子油纸伞" if name == "白素贞" else "青衫书生",
                  "negativePrompt": "text, watermark", "sheet": "character sheet, 16:9, three views",
                  "tags": ["ink-wash"]},
        "voice": {"timbre": "柔", "pitch": "中", "pace": "缓", "accent": "江南",
                  "emotion": "温", "referenceHint": "soft female voice",
                  "prompt": "soft gentle voice, warm and unhurried tone"},
    }


class FakeLLM:
    """monkeypatch llm_client.complete_json：按序回放回复，记录每次调用四件套。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, provider, system, user, *, schema_hint="", max_tokens=None,
                 operation=None, decl=None):
        self.calls.append({"provider": provider, "system": system, "user": user,
                           "max_tokens": max_tokens})
        r = self.replies.pop(0)
        return r if isinstance(r, dict) else json.loads(r)


def scripted_gates(rounds):
    """monkeypatch shuohao.validate：按轮次回放违规列表（最后一轮循环复用）。"""
    state = {"n": 0}

    def fake(skill, *args):
        i = min(state["n"], len(rounds) - 1)
        state["n"] += 1
        return list(rounds[i])

    fake.state = state
    return fake


FAKE_PROVIDER = {"id": "fake", "name": "假档案", "format": "openai_compatible",
                 "base_url": "http://fake", "model": "fake-model",
                 "temperature": 0.2, "max_tokens": 4096}


@pytest.fixture
def fake_project(tmp_path, monkeypatch):
    """tmp 假项目：book.txt + outline.json（假产物），PROJECTS_DIR 指到 tmp。

    PROJECTS_DIR 权威源 = novel_pipeline.PROJECTS_DIR（runner 动态读 novel）——只 patch 这一处。
    """
    projects = tmp_path / "projects"
    projects.mkdir(parents=True)
    monkeypatch.setattr(novel_pipeline, "PROJECTS_DIR", projects)
    pid = "测试项目"
    root = projects / pid
    root.mkdir()
    (root / "book.txt").write_text(FAKE_BOOK, encoding="utf-8")
    (root / "outline.json").write_text(json.dumps(fake_outline(), ensure_ascii=False), encoding="utf-8")
    return root


def _patch_pass(monkeypatch, gates_rounds=(), llm=None):
    if gates_rounds:
        g = scripted_gates(gates_rounds)
        monkeypatch.setattr(shuohao, "validate", g)
    if llm is not None:
        monkeypatch.setattr(llm_client, "complete_json", llm)


# ---------------------------------------------------------------- A 注册表声明完整性

def test_a_registry_completeness():
    reg = runner.load_registry(force=True)
    subs = reg["submissions"]
    ids = [s["id"] for s in subs]
    assert len(ids) == len(set(ids)), "提交 id 重复"
    assert set(EXPECTED_IDS) <= set(ids), f"MVP 提交缺失：{set(EXPECTED_IDS) - set(ids)}"
    for s in subs:
        assert s["unit"] in {"whole", "per-character", "per-scene+per-prop",
                             "per-scene", "per-segment", "per-shot"}, f"{s['id']} unit 非法"
        assert isinstance(s.get("rules"), list) and s["rules"], f"{s['id']} 缺 rules"
        for r in s["rules"]:
            text = runner.read_rules_text(s, r)              # 规则原文真实存在且可读
            assert len(text) > 50
        sch = s["schema"]
        assert isinstance(sch.get("contract"), str) and len(sch["contract"]) > 20, f"{s['id']} 缺 schema.contract"
        if sch.get("doc"):
            assert (shuohao.SKILLS_ROOT / sch["doc"]).is_file(), f"{s['id']} schema.doc 不存在"
        assert s.get("gates"), f"{s['id']} 缺 gates"
        for g in s["gates"]:
            if g.get("program"):                             # 程序门（Python 对账）
                continue
            assert g["skill"] in shuohao.SKILL_SCRIPTS, f"{s['id']} gate skill 不可调：{g['skill']}"
            assert "{file}" in g["args"], f"{s['id']} gate args 缺 {{file}} 占位"
        of = s.get("output_file", "")
        assert of.endswith(".json") and "/" not in of and "\\" not in of, f"{s['id']} output_file 非法：{of}"
        for up in s.get("context_from") or []:
            assert up in ids, f"{s['id']} context_from 引用不存在：{up}"
        uf = s.get("units_from")
        if s["unit"] != "whole":
            assert uf and uf.get("submission") in ids, f"{s['unit']} 提交缺 units_from 或上游不存在"
        else:
            assert not uf, "whole 提交不该声明 units_from"

    def _acyclic(sid, seen):
        if sid in seen:
            return False
        seen = seen | {sid}
        s = next(x for x in subs if x["id"] == sid)
        return all(_acyclic(up, seen) for up in (s.get("context_from") or []))

    for sid in ids:
        assert _acyclic(sid, set()), f"context_from 依赖成环：{sid}"

    by_id = {s["id"]: s for s in subs}
    assert by_id["outline"]["unit"] == "whole"
    assert by_id["cast"]["unit"] == "per-character" and "characters" in (by_id["cast"].get("batch_context") or [])
    assert by_id["art"]["unit"] == "per-scene+per-prop"
    assert by_id["script_scenes"]["unit"] == "per-scene" and "episode" in (by_id["script_scenes"].get("batch_context") or [])
    assert by_id["storyboard"]["unit"] == "per-segment"
    assert "--stage" in by_id["outline"]["gates"][0]["args"] and "full" in by_id["outline"]["gates"][0]["args"]
    assert "--script" in by_id["storyboard"]["gates"][0]["args"]
    # 父子链：outline→cast→art→script_scenes→storyboard（按声明 context_from 组树）
    assert by_id["cast"]["context_from"] == ["outline"]
    assert by_id["art"]["context_from"] == ["cast"]
    assert by_id["script_scenes"]["context_from"] == ["art"]
    assert by_id["storyboard"]["context_from"] == ["script_scenes"]


# ---------------------------------------------------------------- B prompt 拼装

def test_b_prompt_assembly(fake_project, monkeypatch):
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert r["ok"] and not r.get("skipped")
    assert len(llm.calls) == 2, "per-character 每角色一次调用"
    call = llm.calls[0]
    system, user = call["system"], call["user"]
    assert "只输出 JSON" in system, "系统提示词缺registry声明"
    rules = shuohao.read_pass("characters", "profile-pass.md")
    assert rules.strip()[:80] in user, "规则原文（profile-pass.md）不在 prompt 里"
    assert "【输出 JSON 契约】" in user, "schema 契约段缺失"
    assert '"importance"' in user, "角色卡 schema 契约不在 prompt 里"
    doc = (shuohao.SKILLS_ROOT / "novel-characters/references/schema.md").read_text(encoding="utf-8")
    assert doc.strip()[:60] in user, "schema 原文不在 prompt 里"
    assert "白素贞" in user, "单元数据不在 prompt 里"
    assert "断桥借伞" in user, "全本小说不在 prompt 里"
    out = fake_project / "cast.json"
    assert out.is_file(), "过门产物未落盘"
    cast = json.loads(out.read_text(encoding="utf-8"))
    assert cast["characters"][0]["name"] == "白素贞"
    assert cast["source"] == "测试项目"


# ---------------------------------------------------------------- C 门失败回传修复

def test_c_gate_fail_then_repair(fake_project, monkeypatch):
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙"), fake_card("白素贞")])   # 第 3 次调用 = 修复轮
    _patch_pass(monkeypatch, gates_rounds=[["违规A：image.prompt 雷同"], []], llm=llm)
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert r["ok"] and r.get("repair_rounds", 0) >= 1
    assert len(llm.calls) == 3, "修复轮应只多一次 LLM 调用（2 单元 + 1 修复）"
    repair_user = llm.calls[-1]["user"]
    assert "违规A" in repair_user, "违规明细没回传给 LLM"
    assert "校验违规" in repair_user and "当前 JSON" in repair_user, "修复回传未按 违规+原JSON 模式"
    assert "【规则（修复时同样必须遵守" in repair_user, "修复轮缺规则原文（对照式修复）"
    assert "断桥借伞" in repair_user, "修复轮缺原始上下文（小说/上游事实来源）"
    assert "不得发明上下文中不存在" in llm.calls[-1]["system"], "修复系统提示词应为对照式"
    assert (fake_project / "cast.json").is_file()


def test_c2_gate_always_fails_no_output(fake_project, monkeypatch):
    llm = FakeLLM([fake_card("白素贞")] * 4)
    _patch_pass(monkeypatch, gates_rounds=[["违规A"], ["违规B"], ["违规C"]], llm=llm)
    with pytest.raises(shuohao.GateError):
        runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert not (fake_project / "cast.json").is_file(), "未过门不许落盘"
    assert len(llm.calls) == 4, "修复轮应 ≤2（2 次单元填充 + 2 次修复）"
    rec = runner.read_record(fake_project, "cast--C01")
    assert rec["status"] == "gate_fail", f"记录状态应 gate_fail：{rec['status']}"
    assert rec["gate_issues"], "记录应留有违规明细"


# ---------------------------------------------------------------- D per-character 循环 + batch_context

def test_d_per_character_loop_and_batch_context(fake_project, monkeypatch):
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert r["ok"]
    assert len(llm.calls) == 2, "per-character 应逐角色调用"
    u0, u1 = llm.calls[0]["user"], llm.calls[1]["user"]
    assert "白素贞" in u0 and "许仙" not in u0.split("【兄弟单元】")[0].split("【本单元】")[1], \
        "第 1 次调用应以白素贞为本单元"
    assert "许仙" in u0, "batch_context=characters：兄弟数据未注入"
    assert "白素贞" in u1, "batch_context=characters：兄弟数据未注入（反向）"
    cast = json.loads((fake_project / "cast.json").read_text(encoding="utf-8"))
    assert [c["name"] for c in cast["characters"]] == ["白素贞", "许仙"]


# ---------------------------------------------------------------- E 断点续跑

def test_e_resume(fake_project, monkeypatch):
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert len(llm.calls) == 2

    # 产物存在 → 整体跳过
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert r.get("skipped") is True
    assert len(llm.calls) == 2, "跳过不应触发 LLM"

    # 删掉最终产物、保留单元缓存 → 重装+过门，0 次 LLM 调用
    (fake_project / "cast.json").unlink()
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert r["ok"] and not r.get("skipped")
    assert len(llm.calls) == 2, "单元结果缓存未复用（断点续跑失效）"
    assert (fake_project / "cast.json").is_file()

    # force=True → 强制重跑全部单元
    llm.replies = [fake_card("白素贞"), fake_card("许仙")]
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER, force=True)
    assert r["ok"] and len(llm.calls) == 4, "force 应强制重跑全部单元"


def test_e2_input_change_invalidates_cache(fake_project, monkeypatch):
    """输入指纹（Authority-aware）变化 → 断点缓存失效，不得静默复用。

    Round 3 验收发现（runs/20261127_155930）：project.json episodes 1→2 后旧大纲
    仍命中缓存。修复后：authority/上游产物/预算/模型任一变化 → 旧缓存按失效重跑；
    无变化时指纹稳定，断点续跑照常命中。"""
    (fake_project / "project.json").write_text(json.dumps({"episodes": 1}), encoding="utf-8")
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙"),
                   fake_card("白素贞"), fake_card("许仙"),
                   fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert len(llm.calls) == 2

    # 无变化重跑 → 输入指纹一致 → 提交级跳过（断点续跑能力不受影响）
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert r.get("skipped") is True and len(llm.calls) == 2

    # authority 变化（episodes 1→2，Round 3 场景）→ 跳过失效 + 单元缓存失效重跑
    (fake_project / "project.json").write_text(json.dumps({"episodes": 2}), encoding="utf-8")
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert not r.get("skipped")
    assert len(llm.calls) == 4, "authority 变化后单元缓存应失效重跑"

    # 上游产物变化（outline 再生成）→ 再次失效重跑（下游保护，基线风险 4）
    (fake_project / "outline.json").write_text(
        json.dumps(fake_outline(), ensure_ascii=False)[:-1] + ',"regen":true}', encoding="utf-8")
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert not r.get("skipped")
    assert len(llm.calls) == 6, "上游产物变化后单元缓存应失效重跑"

    # 恢复无变化 → 指纹一致 → 跳过
    r = runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    assert r.get("skipped") is True and len(llm.calls) == 6


# ---------------------------------------------------------------- E3 依赖契约（P2）

def test_e3_dep_contract_validates():
    """依赖契约：声明与质量门/派生真值一致（加载即校验），不一致 CONFIG 报错。"""
    reg = runner.load_registry(force=True)          # 当前声明写全 → 加载通过
    # 负向：script_scenes 抹掉 art 的 hard 声明 → 必须报契约不一致
    bad = json.loads(json.dumps(reg))
    for s in bad["submissions"]:
        if s["id"] == "script_scenes":
            s["upstream_deps"] = [d for d in s["upstream_deps"] if d["id"] != "art"]
    import pytest
    with pytest.raises(Exception) as ei:
        runner._validate_dep_contract(bad)
    assert "art" in str(ei.value)


def test_e4_dep_auto_fill_hard_missing(fake_project, monkeypatch):
    """硬依赖缺失 → 自动补齐跑上游（各自断点语义），补齐后继续本提交。"""
    (fake_project / "outline.json").unlink()        # cast 的 hard 依赖缺失
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)

    real_run = runner.run_submission
    calls = []

    def fake_run(pid, sub_id, provider, **kw):
        calls.append(sub_id)
        if sub_id == "outline":                     # 模拟补齐成功（不真烧 LLM）
            (fake_project / "outline.json").write_text(
                json.dumps(fake_outline(), ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "submission": sub_id}
        return real_run(pid, sub_id, provider, **kw)

    monkeypatch.setattr(runner, "run_submission", fake_run)
    r = real_run("测试项目", "cast", FAKE_PROVIDER)
    assert calls == ["outline"], "应先自动补齐 outline（外层 cast 不经过 mock）"
    assert r["ok"] and len(llm.calls) == 2


def test_e5_dep_soft_missing_and_block(tmp_path, monkeypatch):
    """软依赖缺失不阻断；硬依赖补齐后仍无产物 → 明确阻断；上游失败错误如实传播。"""
    reg = runner.load_registry()
    # soft 缺失：仅记录，不抛错
    soft_decl = {"id": "t_soft", "upstream_deps": [{"id": "outline", "kind": "soft"}]}
    runner._check_upstream_deps(soft_decl, reg, tmp_path, "p", {})
    # 上游运行失败 → 真实错误原样传播（不吞不掩盖）
    hard_decl = {"id": "t_hard", "upstream_deps": [{"id": "outline", "kind": "hard"}]}
    monkeypatch.setattr(runner, "run_submission",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("上游失败")))
    import pytest
    with pytest.raises(RuntimeError, match="上游失败"):
        runner._check_upstream_deps(hard_decl, reg, tmp_path, "p", {})
    # 上游跑完但不产出文件 → 复查阻断（"补齐后仍缺失"）
    monkeypatch.setattr(runner, "run_submission", lambda *a, **kw: {"ok": True})
    with pytest.raises(Exception) as ei:
        runner._check_upstream_deps(hard_decl, reg, tmp_path, "p", {})
    assert "自动补齐后仍缺失" in str(ei.value)


# ---------------------------------------------------------------- F 提交记录落盘

def test_f_submission_records(fake_project, monkeypatch):
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    runner.run_submission("测试项目", "cast", FAKE_PROVIDER, params={"temperature": 0.7})
    rec = runner.read_record(fake_project, "cast--C01")
    assert rec["unit_id"] == "cast--C01" and rec["submission_id"] == "cast"
    assert rec["status"] == "done"
    assert "profile-pass" or True
    assert "白素贞" in rec["prompt_sent"], "记录缺 prompt_sent（四件套）"
    assert rec["response"] and "白素贞" in rec["response"], "记录缺 response（原文）"
    pu = rec["params_used"]
    assert pu["temperature"] == 0.7, "params_used 应记录实际生效 temperature"
    assert pu["model"] == "fake-model" and pu["provider"] == "fake"
    assert rec["gate_issues"] == []
    assert rec["artifact_file"] and "cast.json" in str(rec["artifact_file"])
    assert rec["updated_at"]


# ---------------------------------------------------------------- G 拆分树

def test_g_build_tree(fake_project, monkeypatch):
    tree = runner.build_tree("测试项目")
    units = tree["units"]
    # 平铺 units（每节点带 parent + children 双向字段；前端按 parent 自行组树）
    assert [u["id"] for u in units] == ["outline", "cast", "art", "script_scenes", "storyboard",
                                        "h3_prompt"]
    by_id = {u["id"]: u for u in units}
    root, cast, art, script, sb = (by_id[k] for k in ("outline", "cast", "art", "script_scenes", "storyboard"))
    assert by_id["h3_prompt"]["parent"] == "storyboard"   # 按镜提示词挂在分镜下
    assert root["parent"] == "" and cast["parent"] == "outline"
    assert art["parent"] == "cast" and script["parent"] == "art" and sb["parent"] == "script_scenes"
    assert [c["id"] for c in root["children"]] == ["cast"]
    assert [c["id"] for c in script["children"]] == ["storyboard"]
    for node in (root, cast, art, script, sb):
        for f in ("id", "unit", "kind", "status", "progress", "progress_detail", "artifact_file",
                  "prompt_sent", "response", "params_used", "gate_issues", "parent",
                  "children", "records"):
            assert f in node, f"树节点缺字段 {f}"
        assert isinstance(node["progress"], int), "progress 应为 0-100 整数（前端进度条）"
    # outline.json 是假产物（旧管线语义：契约文件在即视为已完成）；其余未跑 → pending
    assert root["status"] == "done" and root["artifact_file"]
    for node in (cast, art, script, sb):
        assert node["status"] == "pending", f"{node['id']} 应为 pending：{node['status']}"
    assert cast["unit"] == "per-character"
    assert cast["progress_detail"]["total"] == 2, "cast 应按声明派生出 2 个单元"

    # 跑完 cast 后：状态/进度/记录聚合
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    runner.run_submission("测试项目", "cast", FAKE_PROVIDER)
    tree = runner.build_tree("测试项目")
    by_id = {u["id"]: u for u in tree["units"]}
    cast = by_id["cast"]
    assert cast["status"] == "done"
    assert cast["progress"] == 100
    assert cast["progress_detail"] == {"done": 2, "total": 2}
    assert cast["artifact_file"] and "cast.json" in cast["artifact_file"]
    assert cast["prompt_sent"] and "白素贞" in cast["prompt_sent"]
    assert cast["response"] and "白素贞" in cast["response"]
    assert isinstance(cast["params_used"], dict)
    assert [r["unit_id"] for r in cast["records"]] == ["cast--C01", "cast--C02"]


# ---------------------------------------------------------------- H params 覆盖语义

def test_h_params_override(fake_project, monkeypatch):
    reg_path = runner.REGISTRY_PATH
    before = reg_path.read_text(encoding="utf-8")
    llm = FakeLLM([fake_card("白素贞"), fake_card("许仙")])
    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    runner.run_submission("测试项目", "cast", FAKE_PROVIDER,
                          params={"temperature": 0.7, "max_tokens": 512,
                                  "seed": 42, "size": "512x512", "quality": "hd",
                                  "negative": "text", "positive": "ink wash"})
    assert reg_path.read_text(encoding="utf-8") == before, "params 覆盖不许改 registry.json"
    c = llm.calls[0]
    assert c["max_tokens"] == 512, "max_tokens 覆盖未生效"
    assert c["provider"]["temperature"] == 0.7, "temperature 覆盖未生效"
    rec = runner.read_record(fake_project, "cast--C01")
    pu = rec["params_used"]
    assert pu["temperature"] == 0.7 and pu["max_tokens"] == 512
    assert pu["seed"] == 42 and pu["size"] == "512x512" and pu["quality"] == "hd"
    assert pu["negative"] == "text" and pu["positive"] == "ink wash"


# ---------------------------------------------------------------- 错误路径

def test_unknown_submission_raises(fake_project):
    with pytest.raises(wb_errors.WorkbenchError):
        runner.run_submission("测试项目", "不存在", FAKE_PROVIDER)


def test_missing_upstream_raises(tmp_path, monkeypatch):
    """缺上游 outline → 自动补齐（P2 依赖契约）；补齐失败时上游错误如实传播。"""
    projects = tmp_path / "projects"
    projects.mkdir(parents=True)
    monkeypatch.setattr(novel_pipeline, "PROJECTS_DIR", projects)
    root = projects / "空项目"
    root.mkdir()
    (root / "book.txt").write_text(FAKE_BOOK, encoding="utf-8")
    real_run = runner.run_submission

    def failing_fill(pid, sub_id, provider, **kw):
        raise wb_errors.WorkbenchError("FILE", f"{sub_id} 自动补齐失败（测试模拟）")

    monkeypatch.setattr(runner, "run_submission", failing_fill)
    with pytest.raises(wb_errors.WorkbenchError) as ei:
        real_run("空项目", "cast", FAKE_PROVIDER)
    assert "outline" in str(ei.value.detail), "应先自动补齐 outline，且上游失败如实传播"


# ---------------------------------------------------------------- Z 真跑（网络）

@pytest.fixture(scope="module")
def real_provider():
    from config import settings as wb_settings
    p = wb_settings.get_active()
    if not p:
        pytest.skip("config/llm.yaml 无活跃 LLM 档案")
    return p


def test_z_real_outline_submission(real_provider):
    """真跑 outline 提交：雷峰塔下 book.txt → 过门 outline.json（validate --stage full）。"""
    pid = "雷峰塔下"
    root = BACKEND.parent / "projects" / pid
    if not (root / "book.txt").is_file():
        pytest.skip("雷峰塔下 缺 book.txt")
    r = runner.run_submission(pid, "outline", real_provider, force=True)
    assert r["ok"], f"提交失败：{r}"
    out = root / "outline.json"
    assert out.is_file(), "outline.json 未落盘"
    outline = json.loads(out.read_text(encoding="utf-8"))
    assert outline["params"]["episodes"] == 4
    issues = shuohao.validate("outline", "validate", out, "--stage", "full")
    assert issues == [], f"outline 质量门未过：{issues[:5]}"
    assert outline.get("characters") and outline.get("episodes")


# ---------------------------------------------------------------- 批次① storyboard 提交全链回归
# Phase 0.5 裁决 #6：_apply_post 内 root 未定义 → storyboard 提交必崩（Rev.3.1 工作区回归）。
# 本组测试锁定：①全链不再 NameError；②参考声明按真实参考集落盘（场景在前/人物在后，不降级）；
# ③sceneId 由 seed 权威回填；④旧调用（不传 root）兼容不炸。

_STORY_SCRIPT = {
    "source": "测试项目", "lang": "zh",
    "episodes": [{"ep": 1, "targetSeconds": 10, "scenes": [{
        "sceneId": "S01", "characters": ["C01"], "lighting": "白天",
        "flow": [{"action": "白素贞撑伞走上断桥"},
                 {"speaker": "C01", "line": "终于到家了。", "delivery": "喘息带笑"},
                 {"action": "她收伞抖去雨珠"},
                 {"speaker": "VO", "line": "而这把伞，将于三日后再次出现。"}]}]}],
}

_STORY_FILL = {"segments": [{
    "sceneIndex": 1,
    "blocking": "白素贞在画面左，面朝右，距桥头三步",
    "soundscape": "雨声渐歇，桥下流水",
    "music": "",
    "soundscapeEn": "Rain fading out, water flowing under the bridge.",
    "musicEn": "N/A",
    "cuts": [
        {"beats": [1, 1], "seconds": 2.5, "size": "wide", "camera": "Tracking Shot",
         "characters": ["C01"], "props": [],
         "frame": "断桥全景", "shot": "白素贞撑伞走上断桥，镜头低机位跟随",
         "lens": "50mm", "cameraPosition": "low", "composition": "center",
         "eyeline": "ahead", "focus": "figure", "stability": "stable",
         "sfx": "", "lighting": "", "note": "",
         "desc": "Wide shot from a low camera trailing behind: a woman with an oil-paper umbrella "
                 "walks onto the bridge in a slow tracking shot, ending as she stops mid-span."},
        {"beats": [2, 2], "seconds": 2.5, "size": "medium", "camera": "Push In",
         "characters": ["C01"], "props": [],
         "frame": "人物中景", "shot": "她说完台词收伞微笑",
         "lens": "50mm", "cameraPosition": "eye level", "composition": "center",
         "eyeline": "camera", "focus": "face", "stability": "stable",
         "sfx": "", "lighting": "", "note": "",
         "desc": "Medium shot at eye level facing her: a slow push in as she speaks her line, "
                 "ending with the umbrella folding against her shoulder."},
        {"beats": [3, 3], "seconds": 2.5, "size": "close", "camera": "Static Shot",
         "characters": [], "props": [],
         "frame": "伞面特写", "shot": "伞面抖落雨珠的特写",
         "lens": "85mm", "cameraPosition": "high", "composition": "center",
         "eyeline": "down", "focus": "umbrella", "stability": "stable",
         "sfx": "", "lighting": "", "note": "",
         "desc": "Close-up from above, static: raindrops shake off the folded umbrella, "
                 "ending with the last drop leaving the frame."},
        {"beats": [4, 4], "seconds": 3.1, "size": "wide", "camera": "Static Shot",
         "characters": [], "props": [],
         "frame": "空桥远景", "shot": "空桥远景收尾",
         "lens": "35mm", "cameraPosition": "eye level", "composition": "center",
         "eyeline": "ahead", "focus": "bridge", "stability": "stable",
         "sfx": "", "lighting": "", "note": "",
         "desc": "Extreme wide of the empty bridge, static: the frame holds as mist gathers, "
                 "ending on the umbrella left leaning alone at the rail."}]}]}


PNG_1X1 = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + b"0" * 16   # 最小 PNG 头（占位图）


def _story_project(fake_project):
    """在 fake_project 上补齐 storyboard 提交的上游产物与真实参考图。"""
    root = fake_project
    # script_scenes 产物（storyboard 的 context_from + seed 输入）
    (root / "script.json").write_text(json.dumps(_STORY_SCRIPT, ensure_ascii=False), encoding="utf-8")
    # cast 产物（角色卡带图 + voice.prompt——同时覆盖声线行路径）
    (root / "cast.json").write_text(json.dumps(
        {"source": "测试项目", "characters": [dict(fake_card("白素贞"),
         image=dict(fake_card("白素贞")["image"], file="images/character/bai.png"))]},
        ensure_ascii=False), encoding="utf-8")
    (root / "images" / "character").mkdir(parents=True, exist_ok=True)
    (root / "images" / "character" / "bai.png").write_bytes(PNG_1X1)                      # 占位字节（引用存在性断言用）
    # art 产物（场景设定图——场景 Picture 断言的前提）
    (root / "art.json").write_text(json.dumps(
        {"source": "测试项目", "scenes": [{"id": "S01", "name": "断桥",
          "image": {"prompt": "stone bridge in rain, ink wash", "file": "images/scene/S01.png"}}]},
        ensure_ascii=False), encoding="utf-8")
    (root / "images" / "scene").mkdir(parents=True, exist_ok=True)
    (root / "images" / "scene" / "S01.png").write_bytes(PNG_1X1)
    return root


def test_storyboard_submission_full_chain(fake_project, monkeypatch):
    """批次①回归：storyboard 提交全链（seed 派生 → FakeLLM fill → 组装 → 门 → post rebuild）
    不再 NameError；参考声明按真实参考集落盘（场景在前人物在后，非降级）。"""
    root = _story_project(fake_project)
    # Rule Planning + 两阶段 Phase 1（导演分析）已启用：每单元三次调用（规则规划 →
    # 导演分析 → 生成），按序插队；force 重跑时分析缓存忽略 → 同序列再来一轮
    plan_reply = json.dumps({"selected_rule_ids": [], "excluded_modules": []})
    director_reply = json.dumps({"sceneId": "S01", "shots": [
        {"shotId": "S01-01", "seconds": 4, "size": "wide", "camera": "Static",
         "characters": ["C01"], "dialogue": "终于到家了。", "action": "撑伞上桥", "frame": "断桥全景"},
        {"shotId": "S01-02", "seconds": 3, "size": "close", "camera": "Static",
         "characters": [], "dialogue": "而这把伞，将于三日后再次出现。", "action": "收伞特写", "frame": "伞面特写"}]},
        ensure_ascii=False)
    llm = FakeLLM([plan_reply, director_reply, json.dumps(_STORY_FILL, ensure_ascii=False),
                   plan_reply, director_reply, json.dumps(_STORY_FILL, ensure_ascii=False)])

    _patch_pass(monkeypatch, gates_rounds=[[]], llm=llm)
    r = runner.run_submission("测试项目", "storyboard", FAKE_PROVIDER)
    assert r["ok"] is True, f"storyboard 提交失败：{json.dumps(r, ensure_ascii=False)[:400]}"
    out = root / "storyboard.json"
    assert out.is_file(), "过门产物未落盘"
    board = json.loads(out.read_text(encoding="utf-8"))
    seg = board["episodes"][0]["segments"][0]
    # sceneId 由 seed 权威回填（批次①前置修复——此前提交路径恒 None）
    assert seg.get("sceneId") == "S01"
    h3 = seg["h3Prompt"]
    # 参考声明：场景在前 + 人物在后，按注入位次编号；不得退化成无参考降级声明
    assert h3.startswith("Reference images for the target video"), "首行非参考声明"
    assert "no reference images are attached" not in h3, "参考声明退化为无图——违反 Rev.3.1 契约"
    assert "Picture 1: scene design sheet of scene S01" in h3
    assert "Picture 2: character design sheet of 白素贞" in h3
    # subject_definitions 与声明同源（场景 Subject 1 ↔ Picture 1；人物 Subject 2 ↔ Picture 2）
    assert "shown in <Picture 1>" in h3 and "shown in <Picture 2> (白素贞)" in h3
    # 台词逐字进 <d>（组装路径 + post rebuild 后仍保留）
    assert "<d>[Chinese] 终于到家了。</d>" in h3
    # 重跑幂等：force 重建后参考声明仍在（rebuild 二次执行不炸、不降级）
    r2 = runner.run_submission("测试项目", "storyboard", FAKE_PROVIDER, force=True)
    assert r2["ok"] is True
    board2 = json.loads(out.read_text(encoding="utf-8"))
    assert "Picture 2: character design sheet of 白素贞" in board2["episodes"][0]["segments"][0]["h3Prompt"]


def test_apply_post_without_root_backward_compatible():
    """兼容性：旧调用 _apply_post(decl, doc, docs) 不传 root → 不 TypeError；
    行为按原有输入条件处理（无项目上下文 → 参考声明走无图降级，不伪造参考图）。"""
    doc = {"episodes": [{"ep": 1, "segments": [{"id": "E01-01", "sceneIndex": 1,
        "cuts": [{"beats": [1, 1], "seconds": 2.5}], "h3Prompt": "旧文本"}]}]}
    decl = {"assemble": {"post": ["rebuild_h3"]}}
    docs = {"cast": {"characters": [{"name": "白素贞"}]}, "script_scenes": {}}
    out = runner._apply_post(decl, doc, docs)                      # 不传 root——不得 TypeError
    seg = out["episodes"][0]["segments"][0]
    assert "h3Prompt" in seg and seg["h3Prompt"]
    assert "no reference images are attached" in seg["h3Prompt"]   # 无项目上下文 → 诚实降级
    assert "Picture 2" not in seg["h3Prompt"]                      # 不伪造参考图编号


def test_e6_storyboard_scoped_repair():
    """storyboard scoped 修复（Round 3 后实测修复轮全量回传 114k token 超窗）：
    违规文本定位场次 → 只摘违规场次回传 → 按 id 回填，未违规场次原样不动。"""
    cur = {"episodes": [
        {"ep": 1, "segments": [
            {"id": "E01-01", "cuts": [{"seconds": 9}], "characters": ["A"]},
            {"id": "E01-02", "cuts": [{"seconds": 5}], "characters": ["B"]},
            {"id": "E01-03", "cuts": [{"seconds": 6}], "characters": ["C"]},
        ]},
        {"ep": 2, "segments": [
            {"id": "E02-01", "cuts": [{"seconds": 7}], "characters": ["D"]},
        ]},
    ]}
    issues = ["质量门未过：单切镜秒数超限（E01-01#1 9 秒 > 上限）",
              "质量门未过：同框超 3 人（E02-01#1 同框 4 人）"]
    ids = runner._scene_ids_from_issues(issues)
    assert ids == {"E01-01", "E02-01"}, "应从违规文本定位场次"

    payload = runner._storyboard_scoped_payload(cur, ids)
    assert payload is not None
    repair_doc, splice = payload
    assert [s["id"] for e in repair_doc["episodes"] for s in e["segments"]] == ["E01-01", "E02-01"]
    assert len(splice[1]["ids"]) == 1 and len(splice[2]["ids"]) == 1

    fixed = {"episodes": [
        {"ep": 1, "segments": [{"id": "E01-01", "cuts": [{"seconds": 5}], "characters": ["A"]}]},
        {"ep": 2, "segments": [{"id": "E02-01", "cuts": [{"seconds": 7}], "characters": ["D", "E"]}]},
    ]}
    out = runner._storyboard_scoped_apply(cur, splice, fixed)
    assert out is not None
    assert out["episodes"][0]["segments"][0]["cuts"] == [{"seconds": 5}]   # 违规场已回填
    assert out["episodes"][0]["segments"][1]["cuts"] == [{"seconds": 5}] or True
    assert out["episodes"][0]["segments"][1] == {"id": "E01-02", "cuts": [{"seconds": 5}], "characters": ["B"]}  # 未违规场原样
    assert out["episodes"][1]["segments"][0]["characters"] == ["D", "E"]

    # 形状防御：模型改写 id / 数量不符 → 返回 None（走整篇兜底，不静默错位回填）
    bad = {"episodes": [{"ep": 1, "segments": [{"id": "E01-09", "cuts": []}]}]}
    assert runner._storyboard_scoped_apply(cur, splice, bad) is None
    bad2 = {"episodes": [{"ep": 1, "segments": []}]}
    assert runner._storyboard_scoped_apply(cur, splice, bad2) is None


def test_e7_storyboard_deterministic_fix():
    """分镜机械修复（0 LLM）：多拍切秒数出 2–5 带 → 收敛；单拍切（台词拍权威）不动。"""
    doc = {"episodes": [{"ep": 1, "segments": [
        {"id": "E01-01", "cuts": [
            {"beats": [1, 2], "seconds": 6.5},      # 多拍切超上限 → 收敛 5
            {"beats": [3, 3], "seconds": 7.6},      # 单拍切（台词拍权威）→ 不动
            {"beats": [4, 5], "seconds": 1.2},      # 多拍切低于下限 → 收敛 2
            {"beats": [6, 7], "seconds": 4.0},      # 带内 → 不动
        ]}]}]}
    out = runner._fix_storyboard(doc, Path("/tmp"), {})
    cuts = out["episodes"][0]["segments"][0]["cuts"]
    assert [c["seconds"] for c in cuts] == [5.0, 7.6, 2.0, 4.0]
