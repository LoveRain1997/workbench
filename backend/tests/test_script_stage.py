# -*- coding: utf-8 -*-
"""script 固化阶段 TDD：先写验收测试（当前失败=红灯），实现后转绿。

根因（已实锤）：shuohao 契约里 script-seed 的 scenes=[]（场次由 LLM 从大纲爽点发明），
旧 stage_script 直接遍历 seed 的空 scenes → episodes[0].scenes=[] →
质量门「第 1 集没有场次/节拍流为空/时长 0s」（见 projects/雷峰塔下/script_run.log）。

测试清单：
- 测试A（分场·集成真跑）：雷峰塔下真实 outline.json + art.json + script-seed，
  活跃 LLM 档案（config/llm.yaml，glm-5.3-flash 流式）minimal 模式（eps=1）跑
  stage_script → script.json 真实落盘，episodes[0].scenes 非空且每场 flow 非空
- 测试B（切拍兜底·单测）：_extract_beats_from_prose 对含「台词」引号行/动作行的
  散文返回 [{speaker,line}/{action}]，说话人按行首角色名归因、无主台词归 VO
- 测试C（契约）：flow 拍必有 line 或 action（二选一）；characters 是大纲 C 编号；
  hookBeat 存在且为 [场, 拍] 二元组；speaker 在本场人物表或 VO

真跑开销说明：A/C 共用模块级 fixture（一次 minimal 全链路 ≈ 3-4 次 LLM 调用）；
无活跃档案或缺前置产物时 skip，不误报。
"""
import json
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from pipeline import stages                                        # noqa: E402
from pipeline.stages import _extract_beats_from_prose              # noqa: E402
from config import settings as wb_settings                         # noqa: E402

REAL_PID = "雷峰塔下"
REAL_ROOT = BACKEND.parent / "projects" / REAL_PID


# ---------------------------------------------------------------- 测试B（切拍兜底·单测）

@pytest.mark.llm
@pytest.mark.gpu
@pytest.mark.slow
def test_b_extract_beats_dialogue_and_action_lines():
    """引号行 → {speaker,line}（行首角色名归因）、无引号叙述行 → {action}，交替保序。"""
    prose = (
        "白素贞撑着油纸伞立在断桥中央，雨丝斜斜地掠过桥面。\n"
        "白素贞：「公子，你的伞。」\n"
        "许仙接过伞，怔了一下才想起道谢。\n"
        "许仙：「多谢姑娘！明日我到寒舍来还伞。」\n"
        "白素贞（轻笑）：「那就说定了。」\n"
        "\n"
        "   \n"
    )
    beats = _extract_beats_from_prose(prose, ["白素贞", "许仙"])
    assert len(beats) == 5, f"应切出 5 拍（空行不计），实得 {len(beats)}：{beats}"
    assert set(beats[0]) == {"action"} and beats[0]["action"].startswith("白素贞")
    assert beats[1]["speaker"] == "白素贞" and beats[1]["line"] == "公子，你的伞。"
    assert set(beats[2]) == {"action"} and beats[2]["action"].startswith("许仙")
    assert beats[3]["speaker"] == "许仙" and "还伞" in beats[3]["line"]
    assert beats[4]["speaker"] == "白素贞" and beats[4]["line"] == "那就说定了。"


@pytest.mark.llm
@pytest.mark.gpu
@pytest.mark.slow
def test_b_extract_beats_unattributed_quote_falls_to_vo():
    """说话人无法归因的引号行 → VO（画外音），不编造说话人。"""
    prose = "雨幕深处传来一声轻叹：「这不是凡人该来的地方。」\n"
    beats = _extract_beats_from_prose(prose, ["白素贞"])
    assert len(beats) == 1
    assert beats[0]["speaker"] == "VO"
    assert "凡人" in beats[0]["line"]


# ---------------------------------------------------------------- 测试A/C 共用真跑 fixture

@pytest.fixture(scope="module")
def real_script_doc():
    """真跑 minimal stage_script（模块级只跑一次，A/C 共用产物）。

    用 config/llm.yaml 活跃档案（glm-5.3-flash 流式 + max_tokens 131072 已配）；
    minimal=极简验收档：eps=1。产物落到真实 projects/雷峰塔下/script.json。
    """
    provider = wb_settings.get_active()
    if not provider:
        pytest.skip("config/llm.yaml 无活跃 LLM 档案")
    outline, art = REAL_ROOT / "outline.json", REAL_ROOT / "art.json"
    if not (outline.is_file() and art.is_file()):
        pytest.skip("雷峰塔下 缺 outline.json/art.json（先跑前置阶段）")
    out = stages.stage_script(provider, REAL_PID, REAL_ROOT / "work",
                              outline, art, REAL_ROOT / "script.json",
                              eps_per_batch=1, minimal=True)
    assert out.is_file(), "script.json 未真实落盘"
    return json.loads(out.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 测试A（分场）

@pytest.mark.llm
@pytest.mark.gpu
@pytest.mark.slow
def test_a_scene_split_episodes_have_scenes(real_script_doc):
    """分场修复点：seed 契约 scenes=[]，stage_script 跑完后 episodes[0].scenes 必须非空，
    且每场 flow 非空（切拍兜底后不许有空节拍流）。"""
    doc = real_script_doc
    eps = doc.get("episodes") or []
    assert eps, "episodes 为空"
    ep1 = eps[0]
    scenes = ep1.get("scenes") or []
    assert scenes, "episodes[0].scenes 为空（根因回归：直接遍历 seed 的空 scenes）"
    for sc in scenes:
        assert sc.get("flow"), f"场景 {sc.get('sceneId')} 的节拍流为空"
        assert isinstance(sc.get("sceneId"), str) and re.fullmatch(r"S\d{2,}", sc["sceneId"])
    # 台词与动作都得有——纯对白场（广播剧）或纯动作场都算没把戏写成
    beats = [b for sc in scenes for b in sc["flow"]]
    assert any("line" in b for b in beats), "全 episode 无台词拍"
    assert any("action" in b for b in beats), "全 episode 无动作拍"


# ---------------------------------------------------------------- 测试C（契约）

@pytest.mark.llm
@pytest.mark.gpu
@pytest.mark.slow
def test_c_script_contract_beats_characters_hookbeat(real_script_doc):
    """契约三查：flow 拍 line/action 二选一必有其一；characters 是大纲 C 编号；
    hookBeat 存在且为 [场, 拍]。附带：speaker 在本场人物表或 VO。"""
    doc = real_script_doc
    outline = json.loads((REAL_ROOT / "outline.json").read_text(encoding="utf-8"))
    outline_ids = {c["id"] for c in outline.get("characters", [])}
    assert doc.get("episodes")
    for ep in doc["episodes"]:
        hb = ep.get("hookBeat")
        assert isinstance(hb, list) and len(hb) == 2, f"第 {ep.get('ep')} 集缺 hookBeat"
        assert all(isinstance(n, int) and n >= 1 for n in hb), f"hookBeat 非法：{hb}"
        for sc in ep.get("scenes") or []:
            for cid in sc.get("characters") or []:
                assert re.fullmatch(r"C\d{2,}", cid), f"characters 非 C 编号：{cid}"
                assert cid in outline_ids, f"{cid} 不在大纲角色表（refs-characters 门必挂）"
            assert sc.get("flow"), f"场景 {sc.get('sceneId')} flow 为空"
            for b in sc["flow"]:
                has_line = isinstance(b.get("line"), str) and b["line"].strip()
                has_act = isinstance(b.get("action"), str) and b["action"].strip()
                assert has_line != has_act, f"节拍必须 line/action 二选一：{b}"
                if has_line:
                    sp = b.get("speaker")
                    assert sp == "VO" or sp in sc.get("characters", []), \
                        f"speaker「{sp}」不在本场人物 {sc.get('characters')}"
