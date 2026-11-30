# -*- coding: utf-8 -*-
"""Novel Context Engine · P1 理解层测试（契约 Rev.1.1）。

测试清单：
- A  Analysis Unit Builder（P1-1 / 原 F-12）：最细叙事节点成单元、父节点不重复分析、
   弱/强/非叙事类型、目录、容器前导文字、超长切块、无结构 synthetic、unit_hash 与位置无关
- B  Evidence Resolver（P1-1）：paragraph + quote → Span → EvidenceRef；歧义不猜
- C  NovelEntity 注册表（P1-1 / P1-4）：确定性 ID、保守合并、合并记录不覆盖历史
- D  严格校验器（P1-1）：dataclass ≠ Schema；P1 不产出 confirmed
- E  Unit Reader（P1-2 / P1-7）：端到端、语义缓存、增量、修复轮、不编造、依赖图
- F  跨单元关系 + 实体消歧轮（P1-4）
- G  Global Reader（P1-3）：双路径、句柄→证据、分窗口合并
- H  人物状态（P1-5）：跨单元串链、模型补全
- I  全书校准（P1-6）
- J  真实 LLM 通道（opt-in，默认不跑）
"""
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from novel_context import build_structure, normalize_text  # noqa: E402
from novel_context.source.spans import verify_span  # noqa: E402
from novel_context.understanding.evidence import (  # noqa: E402
    AMBIGUOUS,
    BAD_PARAGRAPH,
    NOT_FOUND,
    RESOLVED,
    RESOLVED_IN_UNIT,
    EvidenceResolver,
)
from novel_context.understanding.registry import (  # noqa: E402
    EntityDeclaration,
    EntityRegistry,
    validate_merge_request,
)
from novel_context.understanding.schema import (  # noqa: E402
    ANALYSIS_UNIT_READING,
    BASIS_EXPLICIT,
    CharacterMention,
    CharacterState,
    Concealment,
    Event,
    Evidence,
    EvidenceRef,
    Fact,
    GlobalStoryMap,
    KnowledgeItem,
    NarrativeUnitAnalysis,
    Relation,
    StateRelationship,
    make_provenance,
    validate_global_map,
    validate_unit_analysis,
)
from novel_context.understanding.units import (  # noqa: E402
    REASON_NON_NARRATIVE,
    REASON_OUTSIDE_BODY,
    REASON_SHORT_LEAD_IN,
    REASON_TOC,
    UnitPolicy,
    build_analysis_units,
)

REAL_BOOK = BACKEND.parent / "projects" / "原神穿越" / "book.txt"

BOOK = (
    "# 《测试书》\n\n"
    "**类型：** 短篇\n\n"
    "## 出场人物\n\n"
    "白素贞，许仙。\n\n"
    "## 故事正文\n\n"
    "### 第一幕：早晨\n\n"
    "　　白素贞推开窗。\n\n"
    "　　雨落在油纸伞上。\n\n"
    "### 第二幕：断桥\n\n"
    "　　许仙在断桥上等她。\n\n"
    "## 附录\n\n"
    "　　一些设定说明。\n"
)


def _units(text, **policy):
    text = normalize_text(text)
    structure = build_structure(text, "V1")
    return build_analysis_units(structure, text, policy=UnitPolicy(**policy)), structure, text


def _para(head: str, chars: int) -> str:
    """生成一段指定长度、以句号收尾的正文。"""
    body = head + "雨" * max(0, chars - len(head) - 1) + "。"
    return body[:chars]


# ---------------------------------------------------------------- A Analysis Unit Builder

def test_real_book_yields_the_five_acts_not_the_body_root():
    """正文根下有五幕 → 分析五个幕，不分析正文根（契约策略 2）。"""
    if not REAL_BOOK.is_file():
        pytest.skip("真实样本不在仓库里")
    manifest, structure, text = _units(REAL_BOOK.read_text(encoding="utf-8"))
    assert [u.unit_type for u in manifest.units] == ["act"] * 5
    assert [u.unit_id for u in manifest.units] == [f"UNIT_ACT_{i:03d}" for i in range(1, 6)]
    assert "body_root" not in {u.unit_type for u in manifest.units}
    assert not manifest.synthetic
    # 书名元信息 / 人物表 / 正文之外的 section：不成单元，但**逐条写明原因**
    reasons = {(x["node_type"], x["reason"]) for x in manifest.uncovered}
    assert ("document", REASON_NON_NARRATIVE) in reasons
    assert ("character_reference", REASON_NON_NARRATIVE) in reasons
    assert ("section", REASON_OUTSIDE_BODY) in reasons


def test_units_tile_their_nodes_and_hash_the_stripped_text():
    manifest, structure, text = _units(BOOK)
    assert [u.unit_type for u in manifest.units] == ["act", "act"]
    for u in manifest.units:
        assert u.text(text)
        assert u.unit_hash == "sha256:" + __import__("hashlib").sha256(
            u.text(text).encode("utf-8")).hexdigest()
        # 段落全部落在单元区间内，标题段在最前
        paras = [structure.paragraph_by_id(pid) for pid in u.paragraph_ids]
        assert all(u.start_offset <= p.start_offset < u.end_offset for p in paras)
        assert paras[0].is_heading and paras[0].heading_level == 3
        assert u.node_id and u.parent_node_id      # 结构单元带父节点
        assert [u.ordinal for u in manifest.units] == [1, 2]


def test_unit_hash_is_independent_of_position():
    """前面插入一幕 → 后面单元只是平移：offset 变、unit_hash 不变（语义缓存才能复用）。"""
    before, _, text_a = _units(BOOK)
    inserted = BOOK.replace("### 第一幕：早晨",
                            "### 第零幕：夜\n\n　　夜很静。\n\n### 第一幕：早晨")
    after, _, text_b = _units(inserted)
    old = next(u for u in before.units if "断桥" in u.title)
    new = next(u for u in after.units if "断桥" in u.title)
    assert old.unit_hash == new.unit_hash
    assert old.start_offset != new.start_offset
    assert old.text(text_a) == new.text(text_b)


def test_weak_types_need_the_body_region_when_one_exists():
    """书里有正文根：挂在外面的 section 不算正文；强叙事类型（番外）在哪都算。"""
    text = (
        "## 故事正文\n\n### 第一幕\n\n　　正文。\n\n"
        "## 番外 之后\n\n　　后来他们又见了一面。\n\n"
        "## 设定说明\n\n　　这个世界有妖。\n"
    )
    manifest, _, _ = _units(text)
    assert [u.unit_type for u in manifest.units] == ["act", "extra"]
    assert any(x["reason"] == REASON_OUTSIDE_BODY and x["node_type"] == "section"
               for x in manifest.uncovered)


def test_weak_types_count_as_narrative_when_no_body_root_exists():
    """没有正文根的书：无编号的 ``## 雨夜`` 也是正文章节。"""
    manifest, _, _ = _units("## 雨夜\n\n　　她推开门。\n\n## 断桥\n\n　　雪很厚。\n")
    assert [(u.unit_type, u.title) for u in manifest.units] == [
        ("section", "雨夜"), ("section", "断桥")]


def test_table_of_contents_is_not_a_unit():
    text = ("## 目录\n\n- 第一章 雨夜 …… 1\n\n- 第二章 断桥 …… 9\n\n"
            "- 第三章 归途 …… 15\n\n## 雨夜\n\n　　她推开门。\n")
    manifest, _, _ = _units(text)
    assert [u.title for u in manifest.units] == ["雨夜"]
    assert any(x["reason"] == REASON_TOC for x in manifest.uncovered)


def test_container_lead_in_is_kept_or_reported_never_dropped():
    body = "## 第一卷 风起\n\n{lead}\n\n### 第一章 起\n\n　　正文一。\n"
    long_lead = _para("卷首语：", 300)
    manifest, _, _ = _units(body.format(lead=long_lead))
    assert [(u.unit_type, u.title) for u in manifest.units] == [
        ("volume", "第一卷 风起"), ("chapter", "第一章 起")]

    manifest, _, _ = _units(body.format(lead="卷首语：一句话。"), min_lead_in_chars=200)
    assert [u.title for u in manifest.units] == ["第一章 起"]
    hit = next(x for x in manifest.uncovered if x["reason"] == REASON_SHORT_LEAD_IN)
    assert hit["node_type"] == "volume" and hit["char_count"] > 0


def test_oversized_leaf_is_split_at_paragraph_boundaries():
    paras = "\n\n".join("　　" + _para(f"第{i}段", 2000) for i in range(5))
    text = f"## 第一章 长夜\n\n{paras}\n"
    manifest, structure, canonical = _units(text)
    assert len(manifest.units) == 3                       # 2000×2 / 2000×2 / 2000
    assert [u.unit_id for u in manifest.units] == [
        "UNIT_CHAPTER_001_P01", "UNIT_CHAPTER_001_P02", "UNIT_CHAPTER_001_P03"]
    ordered = list(manifest.units)
    assert ordered[0].start_offset == 0 and ordered[-1].end_offset == len(canonical)
    for a, b in zip(ordered, ordered[1:]):
        assert a.end_offset == b.start_offset             # 首尾相接、完整覆盖
    for u in ordered:
        assert u.char_count <= UnitPolicy().max_unit_chars
        assert all(structure.paragraph_by_id(pid).text
                   for pid in u.paragraph_ids)
    # 第一片带标题行，后续片是"续"
    assert ordered[0].title == "第一章 长夜" and "续" in ordered[1].title


def test_paragraph_without_sentence_marks_is_reported_as_oversized():
    """没有句末标点的超长单段：切不开就如实上报，且**不产生"只有标题"的空壳分片**。"""
    text = "## 第一章\n\n　　" + "雨" * 9000 + "\n"
    manifest, _, _ = _units(text)
    assert len(manifest.units) == 1 and manifest.units[0].part == 0
    assert "第一章" in manifest.units[0].title
    assert manifest.oversized and manifest.oversized[0]["char_count"] > 8000


@pytest.mark.parametrize("merge", [False, True])
def test_heading_less_text_becomes_synthetic_units(merge):
    text = "\n\n".join("　　" + _para(f"第{i}段", 2000) for i in range(5)) + "\n"
    manifest, _, canonical = _units(text, merge_small_siblings=merge)
    assert manifest.synthetic
    assert all(u.unit_type == "synthetic" and u.node_id is None for u in manifest.units)
    assert [u.unit_id for u in manifest.units] == [
        "UNIT_SYNTHETIC_001", "UNIT_SYNTHETIC_002", "UNIT_SYNTHETIC_003"]
    assert [len(u.paragraph_ids) for u in manifest.units] == [2, 2, 1]
    assert all(u.char_count <= UnitPolicy().target_unit_chars for u in manifest.units)
    assert "".join(canonical[u.start_offset:u.end_offset] for u in manifest.units) == canonical


def test_small_siblings_merge_only_when_asked():
    profile_text = "## 第一章\n\n　　甲。\n\n***\n\n　　乙。\n\n***\n\n　　丙。\n"
    text = normalize_text(profile_text)
    structure = build_structure(text, "V1", format_profile=_scene_profile(text))
    plain = build_analysis_units(structure, text)
    assert [u.unit_type for u in plain.units] == ["scene", "scene"]   # 契约默认：不合并
    merged = build_analysis_units(structure, text, policy=UnitPolicy(merge_small_siblings=True))
    assert [(u.unit_type, u.title) for u in merged.units] == [("chapter", "第一章")]


def _scene_profile(text):
    from novel_context.format import (
        RULE_NUMBERED_HEADING,
        RULE_SCENE_SEPARATOR,
        compile_rules,
        scan_document,
    )
    from novel_context.format.profile import DocumentFormatProfile

    scan = scan_document(text, "V1")
    rules = compile_rules(
        [{"node_type": "chapter", "rule_type": RULE_NUMBERED_HEADING,
          "params": {"number_style": "chinese", "suffix": "章"}, "examples": ["第一章"]},
         {"node_type": "scene", "rule_type": RULE_SCENE_SEPARATOR,
          "params": {"marker": "***"}, "examples": ["***"]}],
        candidates=scan.headings, total_lines=len(text.split("\n")))
    return DocumentFormatProfile(profile_id="P", source_version_id="V1",
                                 canonical_text_hash="sha256:x", heading_rules=rules.compiled)


def test_manifest_is_serializable_and_fingerprinted():
    manifest, _, _ = _units(BOOK)
    from novel_context.understanding.units import UnitManifest

    restored = UnitManifest.from_dict(manifest.to_dict())
    assert restored.unit_ids == manifest.unit_ids
    assert restored.fingerprint() == manifest.fingerprint()
    other, _, _ = _units(BOOK, target_unit_chars=1000)
    assert other.fingerprint() != manifest.fingerprint()     # 策略变了 → 旧 manifest 不再适用
    cov = manifest.coverage(4000)
    assert cov["units_total"] == 2 and cov["uncovered_chars"] > 0


# ---------------------------------------------------------------- B Evidence Resolver

def _first_act(text=BOOK):
    manifest, structure, canonical = _units(text)
    return EvidenceResolver(canonical, unit=manifest.units[0], structure=structure,
                            source_version_id="V1"), structure, canonical


def test_resolver_locates_quote_and_makes_verifiable_span_and_pending_ref():
    resolver, _, canonical = _first_act()
    res = resolver.resolve(2, "白素贞推开窗。", evidence_role="direct_evidence", note="推窗")
    assert res.status == RESOLVED
    ref, span = res.evidence_ref, res.span
    assert ref.evidence_ref_id == "EREF_001_0001"          # 第 1 个单元的第 1 条证据
    assert ref.unit_id == "UNIT_ACT_001" and ref.paragraph_id.startswith("PAR_")
    assert ref.verification_status == "pending"             # P1 不核验
    assert canonical[span.start_offset:span.end_offset] == "白素贞推开窗。"
    assert verify_span(canonical, span, source_version_id="V1").ok
    assert res.detail == ""


def test_resolver_reports_ambiguity_instead_of_guessing():
    text = "## 故事正文\n\n### 第一幕\n\n　　她笑了，她笑了。\n"
    resolver, _, _ = _first_act(text)
    res = resolver.resolve(2, "她笑了", evidence_role="direct_evidence")   # 同一段内两处
    assert res.status == AMBIGUOUS and res.evidence_ref is None and res.span is None
    longer = resolver.resolve(2, "她笑了，她笑了。", evidence_role="direct_evidence")
    assert longer.status == RESOLVED                       # 带更多上下文的引用可以消歧


def test_resolver_corrects_a_wrong_paragraph_only_when_unique_in_unit():
    resolver, _, _ = _first_act()
    res = resolver.resolve(3, "白素贞推开窗。", evidence_role="direct_evidence")   # 实际在第 2 段
    assert res.status == RESOLVED_IN_UNIT and res.detail      # 如实标注，不冒充一次到位
    assert res.evidence_ref.paragraph_id                      # 段落归属由程序重新判定


def test_resolver_never_fabricates_a_position():
    resolver, _, _ = _first_act()
    missing = resolver.resolve(2, "许仙在断桥上等她。", evidence_role="direct_evidence")  # 别的单元
    assert missing.status == NOT_FOUND and missing.evidence_ref is None
    bad = resolver.resolve(99, "白素贞推开窗。", evidence_role="direct_evidence")
    assert bad.status == BAD_PARAGRAPH
    bad_label = resolver.resolve(None, "白素贞推开窗。", evidence_role="direct_evidence")
    assert bad_label.status in (RESOLVED_IN_UNIT, NOT_FOUND)


def test_resolver_is_position_independent():
    """同一单元文本换个位置：引用照样定位，指纹相同，Span ID 随版本与位置变化。"""
    a_resolver, _, text_a = _first_act()
    inserted = BOOK.replace("## 出场人物", "## 简介\n\n　　很长的一段介绍。\n\n## 出场人物")
    b_resolver, _, text_b = _first_act(inserted)
    a = a_resolver.resolve(2, "白素贞推开窗。", evidence_role="direct_evidence")
    b = b_resolver.resolve(2, "白素贞推开窗。", evidence_role="direct_evidence")
    assert a.status == b.status == RESOLVED
    assert a.span.quote_hash == b.span.quote_hash
    assert a.span.start_offset != b.span.start_offset


# ---------------------------------------------------------------- C NovelEntity 注册表

def test_registry_assigns_deterministic_ids_and_merges_by_canonical_name():
    reg = EntityRegistry()
    a = reg.declare("UNIT_1", EntityDeclaration("白素贞", "character", "白素贞", ("白娘子",)))
    loc = reg.declare("UNIT_1", EntityDeclaration("临安", "location", "临安"))
    again = reg.declare("UNIT_2", EntityDeclaration("白素贞", "character", "白素贞"))
    assert (a, loc, again) == ("NCHAR_001", "NLOC_001", "NCHAR_001")
    assert reg.declare("UNIT_1", EntityDeclaration("白素贞", "character", "白素贞")) == a
    assert reg.resolve("UNIT_2", "白素贞") == a
    assert reg.resolve("UNIT_9", "白素贞") is None            # 没声明过的句柄不硬塞
    assert reg.get(loc).first_seen_unit_id == "UNIT_1"


def test_registry_merges_on_strong_alias_signal_only():
    reg = EntityRegistry()
    a = reg.declare("U1", EntityDeclaration("白素贞", "character", "白素贞", ("白娘子",)))
    b = reg.declare("U2", EntityDeclaration("白娘子", "character", "白娘子"))
    assert b == a                                           # 新声明的正名 = 既有实体的别名
    # 别名 ∩ 别名是弱信号：两个人都被称为"娘子"，不据此合并
    c = reg.declare("U3", EntityDeclaration("小青", "character", "小青", ("娘子",)))
    d = reg.declare("U4", EntityDeclaration("杜十娘", "character", "杜十娘", ("娘子",)))
    assert c != d and c != a and d != a


def test_registry_reports_alias_ambiguity_instead_of_merging():
    reg = EntityRegistry()
    reg.declare("U1", EntityDeclaration("甲", "character", "甲", ("大人",)))
    reg.declare("U2", EntityDeclaration("乙", "character", "乙", ("大人",)))
    third = reg.declare("U3", EntityDeclaration("大人", "character", "大人"))
    assert third not in ("NCHAR_001", "NCHAR_002")           # 指向两个 → 不合并，另立候选
    assert len(reg.conflicts) == 1 and set(reg.conflicts[0]["candidates"]) == {
        "NCHAR_001", "NCHAR_002"}


def test_registry_rejects_invalid_declarations():
    reg = EntityRegistry()
    with pytest.raises(ValueError):
        reg.declare("U1", EntityDeclaration("x", "planet", "火星"))
    with pytest.raises(ValueError):
        reg.declare("U1", EntityDeclaration("", "character", "无名"))


def test_model_driven_merge_keeps_history_and_redirects_keys():
    reg = EntityRegistry()
    keep = reg.declare("U1", EntityDeclaration("白素贞", "character", "白素贞"))
    dup = reg.declare("U2", EntityDeclaration("白娘子", "character", "白娘子", ("素贞",)))
    assert dup != keep
    assert validate_merge_request(
        [{"keep": keep, "merged": [dup], "reason": "同一人"}], reg) == []
    reg.apply_merges([{"keep": keep, "merged": [dup], "reason": "同一人",
                       "evidence_refs": ["EREF_001_0001"]}])
    merged = reg.get(dup)
    assert merged.resolution_status == "merged" and merged.merged_into == keep
    assert merged.canonical_name == "白娘子"                # 原实体原样保留
    kept = reg.get(keep)
    assert kept.merge_history[0]["merged_entity_id"] == dup
    assert "素贞" in kept.aliases and kept.merged_into is None
    assert reg.resolve("U2", "白娘子") == keep              # 句柄重定向到保留方
    assert [e.entity_id for e in reg.live()] == [keep]
    # 不合法的合并：自己并自己 / 类型不同 / 并入已合并者 → 跳过，不留半套状态
    loc = reg.declare("U1", EntityDeclaration("临安", "location", "临安"))
    problems = validate_merge_request(
        [{"keep": keep, "merged": [keep, loc]}], reg)
    assert len(problems) == 2
    assert reg.apply_merges([{"keep": keep, "merged": [keep, loc]}]) == []
    assert reg.get(loc).resolution_status == "candidate"


def test_registry_round_trips_through_dict():
    reg = EntityRegistry()
    a = reg.declare("U1", EntityDeclaration("白素贞", "character", "白素贞", ("白娘子",),
                                           role="protagonist", summary="蛇妖"))
    reg.attach(a, mention_id="MENT_001_001", evidence_refs=("EREF_001_0001",))
    restored = EntityRegistry.from_dict(reg.to_dict())
    assert restored.resolve("U1", "白素贞") == a
    assert restored.get(a).aliases == ("白娘子",)
    assert restored.get(a).mention_refs == ("MENT_001_001",)
    # 重建后继续登记：编号不与已有序号撞
    assert restored.declare("U2", EntityDeclaration("许仙", "character", "许仙")) == "NCHAR_002"


# ---------------------------------------------------------------- D 严格校验器

def _valid_analysis():
    eref = EvidenceRef("EREF_001_0001", "SPAN_" + "a" * 12, "UNIT_ACT_001", "PAR_003",
                       "白素贞推开窗。", "direct_evidence")
    mention = CharacterMention("MENT_001_001", "UNIT_ACT_001", "PAR_003", "NCHAR_001",
                               "白素贞", evidence_refs=("EREF_001_0001",))
    fact = Fact("FACT_001_001", BASIS_EXPLICIT, "白素贞推开窗", ("NCHAR_001",),
                predicate="opens_window", evidence_refs=("EREF_001_0001",), confidence=0.9)
    event = Event("EVT_001_001", "UNIT_ACT_001", ("PAR_003",), "action", "白素贞推窗",
                  ("NCHAR_001",), narrative_order=1, facts=("FACT_001_001",),
                  evidence_refs=("EREF_001_0001",))
    relation = Relation("REL_001_001", "character", "NCHAR_001", "character", "NCHAR_002",
                        "conflicts_with", "symmetric", confidence=0.7,
                        evidence_refs=("EREF_001_0001",))
    state = CharacterState(
        "STATE_001_001", "NCHAR_001", "UNIT_ACT_001", "EVT_001_001", "EVT_001_001",
        knowledge=(KnowledgeItem("KNOW_001_001_01", "许仙的身份", "suspects",
                                 ("EREF_001_0001",)),),
        concealment=Concealment(True, ("NCHAR_002",), ("EREF_001_0001",)),
        emotional_state="警觉",
        relationships=(StateRelationship("NCHAR_002", "师徒"),),
        evidence_refs=("EREF_001_0001",))
    provenance = make_provenance(
        ANALYSIS_UNIT_READING, model_id="fake", provider_id="test",
        prompt_revision="unit-reader-v1", prompt_sha256="sha256:" + "c" * 64,
        generation_config={"temperature": 0.2}, novel_version_id="V1",
        created_at="2026-11-26T06:00:00Z")
    return NarrativeUnitAnalysis(
        analysis_id="ANA_001", unit_id="UNIT_ACT_001", unit_type="act",
        unit_hash="sha256:" + "b" * 64, novel_version_id="V1",
        parser_version="structure-v2", overview="概要", mentions=(mention,),
        events=(event,), facts=(fact,), relations=(relation,), states=(state,),
        evidence_refs=(eref,), provenance=provenance)


def _check(analysis, version_id="V1"):
    return validate_unit_analysis(
        analysis, entity_types={"NCHAR_001": "character", "NCHAR_002": "character"},
        paragraph_ids={"PAR_003"}, novel_version_id=version_id)


def test_valid_analysis_passes_strict_validation():
    report = _check(_valid_analysis())
    assert report.errors == ()
    assert report.warnings == ()                              # 每条结论都有已解析的证据


@pytest.mark.parametrize("mutate, needle", [
    (lambda a: replace(a, facts=(replace(a.facts[0], status="confirmed"),)),
     "P1 不产出 confirmed"),
    (lambda a: replace(a, evidence_refs=(replace(a.evidence_refs[0],
                                                 verification_status="verified"),)),
     "必须为 pending"),
    (lambda a: replace(a, facts=(replace(a.facts[0], basis_type="unknown"),)), "basis_type"),
    (lambda a: replace(a, facts=(replace(a.facts[0], evidence_refs=("EREF_001_9999",)),)),
     "不存在的 EvidenceRef"),
    (lambda a: replace(a, events=(replace(a.events[0], story_time=replace(
        a.events[0].story_time, kind="unknown", value="第三天早晨")),)),
     "原文没说的时间不许编"),
    (lambda a: replace(a, events=(replace(a.events[0], story_time=replace(
        a.events[0].story_time, kind="absolute")),)), "却没有 value"),
    (lambda a: replace(a, events=(replace(a.events[0], cause_event_ids=("EVT_001_009",)),)),
     "不存在的事件"),
    (lambda a: replace(a, events=(replace(a.events[0], location_entity_id="NCHAR_002"),),),
     "应为 location"),
    (lambda a: replace(a, relations=(replace(a.relations[0], source_entity_id="NCHAR_002",
                                            target_entity_id="NCHAR_001"),)),
     "字典序小的在前"),
    (lambda a: replace(a, relations=(replace(a.relations[0], relation_type="leads_to"),),),
     "应为 directed"),
    (lambda a: replace(a, states=(replace(a.states[0], entity_id="NCHAR_002"),),),
     "必须属于同一实体"),
    (lambda a: replace(a, mentions=(replace(a.mentions[0], entity_id=None),),),
     "unresolved_entity"),
    (lambda a: replace(a, mentions=(replace(a.mentions[0], unresolved_entity=True),),),
     "自相矛盾"),
    (lambda a: replace(a, provenance={"model_id": "fake"}), "不可重放"),
    (lambda a: replace(a, provenance=dict(a.provenance, created_at="2026-11-26 14:00:00")),
     "UTC ISO 8601"),
    (lambda a: replace(a, novel_version_id="V2"), "版本"),
    (lambda a: replace(a, overview=""), "overview"),
])
def test_validator_rejects_contract_violations(mutate, needle):
    errors = _check(mutate(_valid_analysis())).errors
    assert errors and any(needle in e for e in errors), errors


def test_validator_flags_conclusions_without_evidence_as_warnings():
    """证据没解析出来 → 条目保留但告警（不静默），不算硬错误。"""
    base = _valid_analysis()
    hollow = replace(base, facts=(replace(base.facts[0], evidence_refs=()),))
    report = _check(hollow)
    assert report.ok                                   # 不是硬错误：条目保留
    assert any("unresolved_evidence" in w for w in report.warnings)   # 但绝不静默


def test_analysis_round_trips_through_dict():
    base = _valid_analysis()
    restored = NarrativeUnitAnalysis.from_dict(base.to_dict())
    assert restored == base


def test_evidence_placeholder_keeps_two_dimensions_separate():
    ev = Evidence("EVIDENCE_001", "EREF_001_0001", "SPAN_" + "a" * 12, "FACT_001_001",
                  "direct_evidence",
                  source_integrity={"status": "verified", "detail": ""},
                  claim_support={"status": "insufficient", "reason": "只能证明有所怀疑"})
    assert Evidence.from_dict(ev.to_dict()) == ev


def _valid_global_map():
    provenance = make_provenance(
        "global_reading", model_id="fake", provider_id="test",
        prompt_revision="global-reader-v1", prompt_sha256="sha256:" + "d" * 64,
        generation_config={"temperature": 0.2}, novel_version_id="V1",
        created_at="2026-11-26T06:00:00Z")
    return GlobalStoryMap(
        global_id="GLOBAL_V1", novel_version_id="V1", strategy="unit_rolling",
        premise="一句话前提",
        major_arcs=({"id": "ARC_1", "name": "相识", "unit_refs": ["UNIT_ACT_001"]},),
        key_characters=({"entity_id": "NCHAR_001", "role": "protagonist",
                         "unit_refs": ["UNIT_ACT_001"]},),
        important_events=({"event_id": "EVT_001_001", "unit_id": "UNIT_ACT_001",
                           "description": "推窗"},),
        contradictions=({"description": "两处说法不同",
                         "evidence_refs": ["EREF_001_0001"]},),
        unit_refs=("UNIT_ACT_001",), coverage={"units_total": 2, "units_analyzed": 1,
                                               "units_missing": ["UNIT_ACT_002"]},
        provenance=provenance)


def _check_global(g):
    return validate_global_map(
        g, known_units={"UNIT_ACT_001", "UNIT_ACT_002"},
        known_evidence_refs={"EREF_001_0001"},
        known_events={"EVT_001_001": "UNIT_ACT_001"},
        entity_types={"NCHAR_001": "character"}, novel_version_id="V1")


def test_valid_global_map_passes():
    assert _check_global(_valid_global_map()).errors == ()


@pytest.mark.parametrize("mutate, needle", [
    (lambda g: replace(g, major_arcs=({"id": "ARC_1", "name": "相识"},)), "必须带"),
    (lambda g: replace(g, major_arcs=({"id": "ARC_1", "unit_refs": ["UNIT_NOPE"]},)),
     "不存在的单元"),
    (lambda g: replace(g, key_characters=({"entity_id": "NCHAR_009",
                                           "unit_refs": ["UNIT_ACT_001"]},)), "不存在"),
    (lambda g: replace(g, important_events=({"event_id": "EVT_009_009",
                                             "unit_id": "UNIT_ACT_001"},)), "不存在的事件"),
    (lambda g: replace(g, coverage={"units_total": 2, "units_analyzed": 1,
                                    "units_missing": []}), "不许假装全书都读了"),
    (lambda g: replace(g, novel_version_id="V2"), "版本"),
    # 畸形容器：校验器必须报错，而不是自己崩掉
    (lambda g: replace(g, important_events={"event_id": "EVT_001_001"}), "必须是对象列表"),
    (lambda g: replace(g, world_rules=("不是对象",)), "不是对象"),
])
def test_global_map_validator_rejects_untraceable_conclusions(mutate, needle):
    errors = _check_global(mutate(_valid_global_map())).errors
    assert errors and any(needle in e for e in errors), errors


# ---------------------------------------------------------------- E Unit Reader 端到端

from novel_context.service import index_novel  # noqa: E402
from novel_context.understanding import (  # noqa: E402
    ModelGateway,
    UnderstandingContext,
    changed_units,
    dirty_scope,
    load_analyses,
    load_cache_index,
    load_evidence_refs,
    load_registry,
    read_units,
    rebind_evidence,
)
from novel_context.understanding.unit_reader import (  # noqa: E402
    build_unit_prompt,
    unit_semantic_cache_key,
)

_UNKNOWN_TIME = {"kind": "unknown", "value": None, "anchor_order": None}

ACT1_RESPONSE = {
    "overview": "清晨，白素贞推窗看雨，油纸伞靠在门边。",
    "entities": [
        {"entity_key": "白素贞", "entity_type": "character", "canonical_name": "白素贞",
         "aliases": ["白娘子"], "role": "protagonist", "summary": "蛇妖"},
        {"entity_key": "油纸伞", "entity_type": "prop", "canonical_name": "油纸伞"},
        {"entity_key": "窗", "entity_type": "prop", "canonical_name": "窗"},
    ],
    "evidence": [
        {"key": "E1", "paragraph": "P02", "quote": "白素贞推开窗。", "role": "direct_evidence",
         "note": "推窗"},
        {"key": "E2", "paragraph": "P03", "quote": "雨落在油纸伞上。", "role": "context_evidence"},
    ],
    "scenes": [{"paragraphs": ["P02", "P03"], "summary": "雨晨", "evidence_keys": ["E1", "E2"]}],
    "mentions": [{"paragraph": "P02", "entity_key": "白素贞", "surface_name": "白素贞",
                  "actions": ["推窗"], "state_hints": [], "unresolved_entity": False,
                  "evidence_keys": ["E1"]}],
    "events": [
        {"order": 1, "paragraphs": ["P02"], "event_type": "action", "description": "白素贞推窗看雨",
         "participants": ["白素贞"], "location": None, "props": [], "story_time": _UNKNOWN_TIME,
         "caused_by": [], "leads_to": [2], "foreshadows": [],
         "facts": [{"description": "白素贞推开了窗", "predicate": "opens", "basis_type": "explicit",
                    "subjects": ["白素贞"], "objects": ["窗"], "confidence": 0.9,
                    "evidence_keys": ["E1"]}],
         "evidence_keys": ["E1"]},
        {"order": 2, "paragraphs": ["P03"], "event_type": "discovery",
         "description": "她注意到雨落在油纸伞上", "participants": ["白素贞"], "props": ["油纸伞"],
         "story_time": {"kind": "relative", "value": "片刻之后", "anchor_order": None},
         "caused_by": [1], "leads_to": [], "foreshadows": [], "facts": [], "evidence_keys": ["E2"]},
    ],
    "facts": [],
    "relations": [{"source_entity": "白素贞", "target_entity": "油纸伞", "relation_type": "holds",
                   "confidence": 0.6, "evidence_keys": ["E2"]}],
    "states": [{"entity_key": "白素贞", "anchor_order": 1, "valid_until_order": None,
                "knowledge": [{"topic": "许仙的行踪", "knowledge_state": "undetermined",
                               "evidence_keys": ["E1"]}],
                "concealment": {"is_concealed": False, "concealed_from": [], "evidence_keys": []},
                "emotional_state": "平静", "held_props": [], "relationships": [],
                "evidence_keys": ["E1"]}],
    "foreshadowing_candidates": [], "reveals": [],
    "continuity_notes": [], "open_questions": ["许仙在哪里"],
}

ACT2_RESPONSE = {
    "overview": "许仙在断桥上等人。",
    "entities": [
        # 这一单元管她叫"白娘子"，而上一单元说过白素贞也叫白娘子 → 强信号，应并到同一实体
        {"entity_key": "白娘子", "entity_type": "character", "canonical_name": "白娘子",
         "aliases": [], "role": "protagonist"},
        {"entity_key": "许仙", "entity_type": "character", "canonical_name": "许仙"},
        {"entity_key": "断桥", "entity_type": "location", "canonical_name": "断桥"},
    ],
    "evidence": [{"key": "E1", "paragraph": "P02", "quote": "许仙在断桥上等她。",
                  "role": "direct_evidence"}],
    "scenes": [{"paragraphs": ["P02"], "summary": "等人", "evidence_keys": ["E1"]}],
    "mentions": [{"paragraph": "P02", "entity_key": "许仙", "surface_name": "许仙",
                  "actions": ["等"], "unresolved_entity": False, "evidence_keys": ["E1"]}],
    "events": [
        {"order": 1, "paragraphs": ["P02"], "event_type": "meeting",
         "description": "许仙在断桥上等人", "participants": ["许仙"], "location": "断桥",
         "props": [], "story_time": _UNKNOWN_TIME, "caused_by": [], "leads_to": [],
         "foreshadows": [], "facts": [], "evidence_keys": ["E1"]},
    ],
    "facts": [], "relations": [], "states": [],
    "foreshadowing_candidates": [], "reveals": [], "continuity_notes": [], "open_questions": [],
}

BOOK_V2 = BOOK.replace("　　许仙在断桥上等她。", "　　许仙在断桥上等了很久。")
# 只在前置区域加字：后面单元的 offset 平移，但单元正文不变
BOOK_SHIFTED = BOOK.replace("白素贞，许仙。", "白素贞，许仙，小青。")


class FakeModel:
    """假模型：按提示词内容路由到预置响应，并记录每一次调用。"""

    def __init__(self, hook=None):
        self.hook = hook
        self.calls: list[str] = []

    def __call__(self, system, user):
        self.calls.append(user)
        if self.hook is not None:
            custom = self.hook(system, user, len(self.calls))
            if custom is not None:
                return custom
        if "第一幕" in user and "白素贞推开窗" in user:
            return ACT1_RESPONSE
        if "第二幕" in user:
            return ACT2_RESPONSE
        raise AssertionError("假模型收到了意料之外的单元")

    @property
    def gateway(self):
        return ModelGateway(caller=self, model_id="fake/model", provider_id="test",
                            generation_config={"temperature": 0.2, "max_tokens": 4096})


def _index(tmp_path, text, name="book"):
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    book = folder / "book.txt"
    book.write_text(text, encoding="utf-8", newline="")
    return index_novel(book)


def _assert_refs_verifiable(analysis, novel):
    """每条 EvidenceRef 都指向本版本里一个可校验的 Span。"""
    for ref in analysis.evidence_refs:
        assert ref.verification_status == "pending" and ref.unit_id == analysis.unit_id
        span = novel.store.load_span(analysis.novel_version_id, ref.span_id)
        assert span is not None and span.source_version_id == analysis.novel_version_id
        assert verify_span(novel.canonical_text, span,
                           source_version_id=analysis.novel_version_id).ok
        assert span.quote == ref.quote


def _assert_traceable(analysis, novel):
    """任一结论都能沿 EvidenceRef → Span → 原文 走通，且每条结论都有证据。"""
    _assert_refs_verifiable(analysis, novel)
    refs = {r.evidence_ref_id: r for r in analysis.evidence_refs}
    carried = list(analysis.events) + list(analysis.facts) + list(analysis.mentions) + \
        list(analysis.relations) + list(analysis.states) + list(analysis.scenes)
    assert carried and all(item.evidence_refs for item in carried)
    assert all(r in refs for item in carried for r in item.evidence_refs)


def test_read_units_end_to_end_binds_everything_to_the_source(tmp_path):
    novel = _index(tmp_path, BOOK)
    model = FakeModel()
    analyses = read_units(novel, provider=model.gateway)
    assert len(analyses) == 2 and len(model.calls) == 2
    first, second = analyses

    assert (first.analysis_id, first.unit_id, first.unit_type) == ("ANA_001", "UNIT_ACT_001", "act")
    assert [e.event_id for e in first.events] == ["EVT_001_001", "EVT_001_002"]
    assert [r.evidence_ref_id for r in first.evidence_refs] == ["EREF_001_0001", "EREF_001_0002"]
    assert [f.fact_id for f in first.facts] == ["FACT_001_001"]
    assert first.events[0].facts == ("FACT_001_001",)
    assert first.events[0].evidence_refs == ("EREF_001_0001",)      # 事实的证据并入事件
    # 事件间关系由 caused_by / leads_to 导出；实体关系保留
    kinds = sorted((r.relation_type, r.source_entity_id, r.target_entity_id) for r in first.relations)
    assert ("leads_to", "EVT_001_001", "EVT_001_002") in kinds
    assert ("caused_by", "EVT_001_002", "EVT_001_001") in kinds
    assert any(r.relation_type == "holds" and r.target_entity_id == "NPROP_001"
               for r in first.relations)
    # 人物状态：锚点事件里必须有该人物
    assert first.states[0].anchor_event_id == "EVT_001_002" or \
        first.states[0].anchor_event_id == "EVT_001_001"
    assert first.states[0].knowledge[0].knowledge_state == "undetermined"
    assert first.events[1].story_time.kind == "relative"
    assert first.events[0].story_time.kind == "unknown" and first.events[0].story_time.value is None

    for analysis in analyses:
        _assert_traceable(analysis, novel)
        assert not any("校验未通过" in w for w in analysis.warnings), analysis.warnings
        p = analysis.provenance
        assert p["model_id"] == "fake/model" and p["prompt_revision"] == "unit-reader-v1"
        assert p["schema_revision"] == "narrative-unit-analysis-v1"
        assert p["novel_version_id"] == novel.version_id and p["created_at"].endswith("Z")
        assert p["token_usage"]["estimated"] is True

    # 跨单元实体：白娘子 并入 白素贞；道具、地点各自成实体
    registry = load_registry(novel)
    names = {e.entity_id: e.canonical_name for e in registry.live()}
    assert names["NCHAR_001"] == "白素贞" and names["NCHAR_002"] == "许仙"
    assert "白娘子" not in names.values()                    # 已合并，不再单独存在
    assert names["NPROP_001"] == "油纸伞" and names["NLOC_001"] == "断桥"
    assert registry.get("NCHAR_001").mention_refs            # 出处已回填

    # 产物按契约布局落盘
    root = novel.store.root / "understanding" / novel.version_id
    for name in ("units.json", "entities.json", "evidence_refs.json", "cache_index.json",
                 "units/UNIT_ACT_001.json", "units/UNIT_ACT_002.json"):
        assert (root / name).is_file(), name
    assert len(list((novel.store.root / "understanding" / "_cache" / "unit_reading").glob("*.json"))) == 2
    assert len(list((novel.store.root / "understanding" / "_raw").rglob("UNIT_*.json"))) == 2
    assert len(load_evidence_refs(novel)) == 3


def test_second_run_makes_zero_llm_calls(tmp_path):
    novel = _index(tmp_path, BOOK)
    first = read_units(novel, provider=FakeModel().gateway)
    again_model = FakeModel()
    second = read_units(novel, provider=again_model.gateway)
    assert again_model.calls == []                            # 同输入二次运行：0 次 LLM 调用
    assert second == first


def test_changing_one_unit_only_rereads_that_unit(tmp_path):
    """改第二幕 → 只有第二幕重跑；第一幕语义复用、证据按新版本重新绑定。"""
    old = _index(tmp_path, BOOK)
    old_first, old_second = read_units(old, provider=FakeModel().gateway)

    book = tmp_path / "book" / "book.txt"
    book.write_text(BOOK_V2, encoding="utf-8", newline="")
    new = index_novel(book)
    assert new.version_id != old.version_id

    assert changed_units(old, new) == ["UNIT_ACT_002"]
    # 改过的单元，模型给出的引用自然也变了（否则会触发修复轮——见下面的用例）
    fixed = dict(ACT2_RESPONSE)
    fixed["evidence"] = [dict(e, quote="许仙在断桥上等了很久。") for e in ACT2_RESPONSE["evidence"]]
    model = FakeModel(lambda s, u, n: fixed if "等了很久" in u else None)
    new_first, new_second = read_units(new, provider=model.gateway)
    assert len(model.calls) == 1 and "第二幕" in model.calls[0]    # 只调了一次，且只为第二幕
    assert new_first.semantic_cache_key == old_first.semantic_cache_key     # 语义缓存没失效
    assert new_first.novel_version_id == new.version_id                   # 但绑定到了新版本
    assert new_first.provenance["rebound_from_version"] == old.version_id
    assert new_second.semantic_cache_key != old_second.semantic_cache_key
    _assert_traceable(new_first, new)
    _assert_traceable(new_second, new)
    for ref in new_first.evidence_refs:
        assert new.store.load_span(new.version_id, ref.span_id) is not None
        assert old.store.load_span(old.version_id, ref.span_id) is None   # 不沿用旧版本的 Span
    assert load_analyses(old) == [old_first, old_second]         # 旧版本的理解原样保留


def test_shifting_positions_neither_rereads_nor_changes_the_semantic_key(tmp_path):
    """只在前置区域加字：单元正文没变 → 0 次 LLM 调用，Span 的位置变了但指纹没变。"""
    old = _index(tmp_path, BOOK)
    old_first, _ = read_units(old, provider=FakeModel().gateway)

    book = tmp_path / "book" / "book.txt"
    book.write_text(BOOK_SHIFTED, encoding="utf-8", newline="")
    new = index_novel(book)
    assert changed_units(old, new) == []
    model = FakeModel()
    new_first, _ = read_units(new, provider=model.gateway)
    assert model.calls == []
    assert new_first.semantic_cache_key == old_first.semantic_cache_key
    old_span = old.store.load_span(old.version_id, old_first.evidence_refs[0].span_id)
    new_span = new.store.load_span(new.version_id, new_first.evidence_refs[0].span_id)
    assert new_span.start_offset > old_span.start_offset
    assert new_span.quote_hash == old_span.quote_hash


def test_unit_prompt_and_cache_key_are_position_independent(tmp_path):
    old = _index(tmp_path, BOOK)
    book = tmp_path / "book" / "book.txt"
    book.write_text(BOOK_SHIFTED, encoding="utf-8", newline="")
    new = index_novel(book)
    gateway = FakeModel().gateway
    contexts = [UnderstandingContext(old), UnderstandingContext(new)]
    prompts = [build_unit_prompt(ctx.manifest.units[0], ctx.text, ctx.structure)
               for ctx in contexts]
    assert prompts[0] == prompts[1]
    assert "PAR_" not in prompts[0][1]                        # 模型看到的是单元内相对编号
    assert "[P02] 白素贞推开窗。" in prompts[0][1]
    keys = [unit_semantic_cache_key(ctx.manifest.units[0], ctx.text, structure=ctx.structure,
                                    gateway=gateway)
            for ctx in contexts]
    assert keys[0] == keys[1]
    other_model = ModelGateway(caller=FakeModel(), model_id="other/model",
                               generation_config={"temperature": 0.2})
    assert unit_semantic_cache_key(contexts[0].manifest.units[0], contexts[0].text,
                                   structure=contexts[0].structure,
                                   gateway=other_model) != keys[0]
    assert old.version_id not in keys[0]


def test_rebind_evidence_needs_no_model(tmp_path):
    old = _index(tmp_path, BOOK)
    old_first, _ = read_units(old, provider=FakeModel().gateway)
    book = tmp_path / "book" / "book.txt"
    book.write_text(BOOK_V2, encoding="utf-8", newline="")
    new = index_novel(book)
    rebound = rebind_evidence(new, "UNIT_ACT_001", old_first)  # 只有旧版本里已绑定的分析
    assert rebound.novel_version_id == new.version_id
    assert rebound.events == old_first.events                 # 语义原样，证据换了版本
    _assert_traceable(rebound, new)
    with pytest.raises(LookupError):
        rebind_evidence(new, "UNIT_ACT_002", None)            # 缓存里没有 → 明确报错，不猜


def test_repair_round_fixes_unresolvable_quotes(tmp_path):
    def hook(system, user, call_no):
        if "上一轮输出的问题" not in user:
            broken = dict(ACT1_RESPONSE)
            broken["evidence"] = [dict(e) for e in ACT1_RESPONSE["evidence"]]
            broken["evidence"][0]["quote"] = "白素贞轻轻推开窗。"     # 模型改写了原文
            return broken
        return None                                             # 修复轮给出正确引用

    novel = _index(tmp_path, BOOK)
    first, _ = read_units(novel, provider=FakeModel(hook).gateway)
    assert not any("unresolved_evidence" in w for w in first.warnings), first.warnings
    raw = novel.store.read_json(
        novel.store.root / "understanding" / "_raw" / novel.version_id / "UNIT_ACT_001.json")
    assert raw["rounds"] == 2 and len(raw["raw"]) == 2          # 两轮原始输出都留着


def test_unfixable_quote_leaves_no_fabricated_position(tmp_path):
    def hook(system, user, call_no):
        if "第一幕" in user and "白素贞推开窗" in user:
            broken = dict(ACT1_RESPONSE)
            broken["evidence"] = [dict(e) for e in ACT1_RESPONSE["evidence"]]
            broken["evidence"][0]["quote"] = "这句话原文里根本没有。"
            return broken
        return None

    novel = _index(tmp_path, BOOK)
    first, _ = read_units(novel, provider=FakeModel(hook).gateway)
    forged = "这句话原文里根本没有。"
    assert all(ref.quote != forged for ref in first.evidence_refs)     # 没有补造位置
    auto = [r for r in first.evidence_refs if r.note.startswith("程序定位")]
    assert len(auto) == 1 and auto[0].quote == "白素贞"                # 程序自己能核验的出处
    fact = first.facts[0]
    assert fact.evidence_refs == ()                                   # 依赖它的结论没有补造证据
    assert any("unresolved_evidence" in w for w in first.warnings)    # 不静默
    assert any("校验未通过" in w for w in first.warnings) is False     # 也不是硬错误
    _assert_refs_verifiable(first, novel)


def test_model_cannot_inject_coordinates_or_global_ids(tmp_path):
    injected = dict(ACT1_RESPONSE)
    injected["evidence"] = [dict(e) for e in ACT1_RESPONSE["evidence"]]
    injected["evidence"][0].update(start_offset=999999, end_offset=999999,
                                   span_id="SPAN_forged", evidence_ref_id="EREF_999_9999")
    injected["mentions"] = [dict(m) for m in ACT1_RESPONSE["mentions"]]
    injected["mentions"][0].update(entity_id="NCHAR_777", mention_id="MENT_ forged")
    injected["mentions"].append({"paragraph": "P02", "entity_key": "没声明过的人",
                                 "surface_name": "没声明过的人", "evidence_keys": ["E1"]})
    novel = _index(tmp_path, BOOK)
    first, _ = read_units(novel, provider=FakeModel(lambda s, u, n: injected).gateway)
    assert [r.evidence_ref_id for r in first.evidence_refs] == ["EREF_001_0001", "EREF_001_0002"]
    assert all(r.span_id != "SPAN_forged" for r in first.evidence_refs)
    assert [m.mention_id for m in first.mentions] == ["MENT_001_001", "MENT_001_002"]
    assert all(m.entity_id != "NCHAR_777" for m in first.mentions)
    assert first.mentions[1].unresolved_entity is True and first.mentions[1].entity_id is None
    _assert_traceable(replace(first, mentions=first.mentions[:1]), novel)
    assert any("没有在 entities 里声明" in w for w in first.warnings)   # 问题如实上报


def test_read_units_without_a_model_only_reuses_the_cache(tmp_path):
    novel = _index(tmp_path, BOOK)
    assert read_units(novel, provider=None) == []               # 什么都没理解过：如实返回空
    read_units(novel, provider=FakeModel().gateway)
    cached = read_units(novel, provider=None)
    assert [a.unit_id for a in cached] == ["UNIT_ACT_001", "UNIT_ACT_002"]
    index = load_cache_index(novel)
    assert index.summary()["units"] == {"current": 2}
    assert index.unit_state("UNIT_ACT_001")["analysis_dependency"] == []  # 首版无跨单元依赖


def test_stale_quote_for_a_changed_unit_triggers_a_repair_round(tmp_path):
    """模型对改过的文本仍给旧引用 → 定位失败 → 进修复轮（最多一轮），仍失败则如实告警。"""
    old = _index(tmp_path, BOOK)
    read_units(old, provider=FakeModel().gateway)
    book = tmp_path / "book" / "book.txt"
    book.write_text(BOOK_V2, encoding="utf-8", newline="")
    new = index_novel(book)
    model = FakeModel()                                           # 一直给旧引用
    _, second = read_units(new, provider=model.gateway)
    assert len(model.calls) == 2 and "上一轮输出的问题" in model.calls[1]
    assert any("unresolved_evidence" in w for w in second.warnings)
    assert second.events[0].evidence_refs == ()                  # 没有补造证据
    # 两个单元的语义缓存都是最新的：第一幕跨版本复用，第二幕带着告警读完
    assert load_cache_index(new).summary()["units"] == {"current": 2}


# ---------------------------------------------------------------- F 跨单元关系 + 实体消歧轮

from novel_context.understanding.relations import (  # noqa: E402
    build_relations,
    load_relations,
    relations_from_payload,
)
from novel_context.understanding import resolve_entities  # noqa: E402
import copy  # noqa: E402


def _fixed_gateway(response):
    """返回固定响应的网关，并记录每次调用。"""
    calls = []

    def caller(system, user):
        calls.append(user)
        return response(system, user, len(calls)) if callable(response) else response

    return (ModelGateway(caller=caller, model_id="fake/model", provider_id="test",
                         generation_config={"temperature": 0.2, "max_tokens": 4096}), calls)


def _xrel(rtype, *, se=None, te=None, sev=None, tev=None, evidence=()):
    return {"source_event": se, "target_event": te, "source_entity": sev, "target_entity": tev,
            "relation_type": rtype, "description": "x", "evidence_events": list(evidence),
            "confidence": 0.6}


RELATIONS_RESPONSE = {"relations": [
    # 成立：伏笔 + 因果
    _xrel("foreshadows", se="EVT_001_002", te="EVT_002_001",
          evidence=["EVT_001_002", "EVT_002_001"]),
    _xrel("leads_to", se="EVT_001_001", te="EVT_002_001",
          evidence=["EVT_001_001", "EVT_002_001"]),
    # 成立：对称关系——模型给的是反的，程序换成字典序小的在前
    _xrel("conflicts_with", sev="NCHAR_002", tev="NCHAR_001",
          evidence=["EVT_001_001", "EVT_002_001"]),
    # 丢弃：与上一条是同一条对称关系的另一个方向
    _xrel("conflicts_with", sev="NCHAR_001", tev="NCHAR_002",
          evidence=["EVT_001_001", "EVT_002_001"]),
    # 丢弃：依据的事件都在同一个单元
    _xrel("foreshadows", se="EVT_001_001", te="EVT_001_002",
          evidence=["EVT_001_001", "EVT_001_002"]),
    # 丢弃：端点事件不存在
    _xrel("leads_to", se="EVT_999_001", te="EVT_002_001", evidence=["EVT_999_001"]),
    # 丢弃：没有依据事件（实体关系不比事件关系，端点本身不算依据）
    _xrel("allies_with", sev="NCHAR_001", tev="NCHAR_002"),
    # 丢弃：holds 的两端类型不对（人物 → 人物）
    _xrel("holds", sev="NCHAR_001", tev="NCHAR_002",
          evidence=["EVT_001_001", "EVT_002_001"]),
    # 丢弃：不在允许集合内的关系类型
    _xrel("is_best_friend_of", sev="NCHAR_001", tev="NCHAR_002",
          evidence=["EVT_001_001", "EVT_002_001"]),
]}


def _two_units_read(tmp_path):
    novel = _index(tmp_path, BOOK)
    read_units(novel, provider=FakeModel().gateway)
    return novel


def test_cross_unit_relations_take_their_evidence_from_cited_events(tmp_path):
    novel = _two_units_read(tmp_path)
    gateway, calls = _fixed_gateway(RELATIONS_RESPONSE)
    relations = build_relations(novel, provider=gateway)
    assert len(calls) == 1 and len(relations) == 3                # 9 条提议只留下 3 条
    kinds = sorted(r.relation_type for r in relations)
    assert kinds == ["conflicts_with", "foreshadows", "leads_to"]
    for r in relations:
        assert r.cross_unit and r.status == "candidate" and r.origin == "relation_building"
        assert r.relation_id.startswith("RELX_") and len(r.relation_id) == 5 + 12
        assert r.dependency_unit_ids == ("UNIT_ACT_001", "UNIT_ACT_002")
        assert r.evidence_refs                                 # 证据来自被引用的事件
    sym = next(r for r in relations if r.relation_type == "conflicts_with")
    assert (sym.source_entity_id, sym.target_entity_id) == ("NCHAR_001", "NCHAR_002")
    fore = next(r for r in relations if r.relation_type == "foreshadows")
    assert fore.evidence_refs == ("EREF_001_0002", "EREF_002_0001")

    saved = novel.store.read_json(novel.store.root / "understanding" / novel.version_id
                                  / "relations.json")
    assert len(saved["relations"]) == 3
    # 被丢弃的每一条都在告警里留了原因（一个序号可能对应多条原因）
    flagged = {int(w.split("[")[1].split("]")[0]) for w in saved["warnings"]}
    assert flagged == {3, 4, 5, 6, 7, 8}
    assert saved["provenance"]["analysis_type"] == "relation_building"
    assert load_relations(novel) == relations
    # 证据全部能回到原文 Span
    erefs = {e.evidence_ref_id: e for e in load_evidence_refs(novel)}
    for r in relations:
        for rid in r.evidence_refs:
            span = novel.store.load_span(novel.version_id, erefs[rid].span_id)
            assert verify_span(novel.canonical_text, span,
                               source_version_id=novel.version_id).ok
    assert load_cache_index(novel).artifact("relation_building")["depends_on"] == [
        "UNIT_ACT_001", "UNIT_ACT_002"]


def test_relations_are_cached_and_recomputed_only_when_the_units_change(tmp_path):
    novel = _two_units_read(tmp_path)
    build_relations(novel, provider=_fixed_gateway(RELATIONS_RESPONSE)[0])
    again, calls = _fixed_gateway(RELATIONS_RESPONSE)
    build_relations(novel, provider=again)
    assert calls == []                                         # 同输入：0 次调用

    book = tmp_path / "book" / "book.txt"
    book.write_text(BOOK_V2, encoding="utf-8", newline="")
    new = index_novel(book)
    fixed = dict(ACT2_RESPONSE)
    fixed["evidence"] = [dict(e, quote="许仙在断桥上等了很久。") for e in ACT2_RESPONSE["evidence"]]
    read_units(new, provider=FakeModel(lambda s, u, n: fixed if "等了很久" in u else None).gateway)
    gateway, calls = _fixed_gateway(RELATIONS_RESPONSE)
    build_relations(new, provider=gateway)
    assert len(calls) == 1                                     # 单元分析集合变了 → 重算


def test_single_unit_never_triggers_a_relation_call(tmp_path):
    novel = _index(tmp_path, BOOK)
    read_units(novel, provider=FakeModel().gateway, unit_ids=["UNIT_ACT_001"])
    gateway, calls = _fixed_gateway(RELATIONS_RESPONSE)
    assert build_relations(novel, provider=gateway, unit_ids=["UNIT_ACT_001"]) == []
    assert calls == []                                         # 结构上不可能有跨单元关系
    assert load_relations(novel) == []


def test_relations_from_payload_never_invents_evidence():
    """纯函数层：引用不存在的事件、没有依据，都不产出关系。"""
    events = {"EVT_001_001": {"unit_id": "U1", "evidence_refs": ("EREF_001_0001",)},
              "EVT_002_001": {"unit_id": "U2", "evidence_refs": ("EREF_002_0001",)}}
    types = {"NCHAR_001": "character", "NPROP_001": "prop", "NLOC_001": "location"}
    good, warn = relations_from_payload(
        {"relations": [_xrel("holds", sev="NCHAR_001", tev="NPROP_001",
                             evidence=["EVT_001_001", "EVT_002_001"])]},
        events=events, entity_types=types)
    assert len(good) == 1 and good[0].evidence_refs == ("EREF_001_0001", "EREF_002_0001")
    bad, warn = relations_from_payload(
        {"relations": [_xrel("holds", sev="NCHAR_001", tev="NPROP_001",
                             evidence=["EVT_001_001", "EVT_777_001"]),
                       _xrel("located_at", sev="NPROP_001", tev="NLOC_001",
                             evidence=["EVT_001_001", "EVT_002_001"])]},
        events=events, entity_types=types)
    assert bad == [] and len(warn) == 3                         # 未知事件 / 依据不足 / 类型不对


def test_model_merge_round_applies_only_valid_merges_and_keeps_history(tmp_path):
    extra = copy.deepcopy(ACT2_RESPONSE)
    extra["entities"].append({"entity_key": "许公子", "entity_type": "character",
                              "canonical_name": "许公子"})        # 程序按名字并不上 → NCHAR_003
    novel = _index(tmp_path, BOOK)
    read_units(novel, provider=FakeModel(lambda s, u, n: extra if "第二幕" in u else None).gateway)
    assert load_registry(novel).get("NCHAR_003").canonical_name == "许公子"

    gateway, calls = _fixed_gateway({"merges": [
        {"keep": "NCHAR_002", "merged": ["NCHAR_003", "NCHAR_002", "NCHAR_777"],
         "reason": "两个单元对同一个人的不同叫法",
         "evidence_refs": ["EREF_002_0001", "EREF_999_9999"]},
        {"keep": "NCHAR_001", "merged": ["NLOC_001"], "reason": "类型不同，不该并"},
    ], "splits": [{"entity_id": "NCHAR_001", "reason": "可能在两个单元指不同的人"}]})
    live = resolve_entities(novel, provider=gateway)
    assert len(calls) == 1
    ids = {e.entity_id for e in live}
    assert "NCHAR_003" not in ids and "NLOC_001" in ids           # 只应用了合法的那条
    data = novel.store.read_json(novel.store.root / "understanding" / novel.version_id
                                 / "entities.json")
    registry = load_registry(novel)
    assert registry.get("NCHAR_003").merged_into == "NCHAR_002"
    assert registry.get("NCHAR_003").canonical_name == "许公子"    # 原实体原样保留
    history = registry.get("NCHAR_002").merge_history[0]
    assert history["merged_entity_id"] == "NCHAR_003"
    assert history["evidence_refs"] == ["EREF_002_0001"]          # 编造的引用被滤掉
    assert registry.get("NLOC_001").resolution_status == "candidate"
    assert any("类型不同" in p for p in data["entity_resolution"]["problems"])
    assert data["split_proposals"][0]["entity_id"] == "NCHAR_001"  # 拆分只登记
    assert registry.get("NCHAR_001").resolution_status == "candidate"
    assert data["applied_merges"]                                 # 请求持久化，重建后可重放

    # 之后任何一次 sync（这里是只读缓存的 read_units）都不应把合并与提案冲掉
    read_units(novel, provider=None)
    registry = load_registry(novel)
    assert registry.get("NCHAR_003").merged_into == "NCHAR_002"
    assert registry.split_proposals and "entity_resolution" in (
        novel.store.read_json(novel.store.root / "understanding" / novel.version_id / "entities.json"))

    again, calls2 = _fixed_gateway({"merges": [], "splits": []})
    resolve_entities(novel, provider=again)
    assert calls2 == []                                         # 消歧轮对同一批单元分析只做一次
    assert load_registry(novel).get("NCHAR_003").merged_into == "NCHAR_002"


# ---------------------------------------------------------------- G Global Reader

from novel_context.understanding.global_reader import (  # noqa: E402
    ContextBudgetExceeded,
    load_global,
    read_global,
)

GLOBAL_RESPONSE = {
    "premise": "白素贞与许仙在雨天的江南彼此等待。",
    "major_arcs": [{"id": "ARC_1", "name": "雨晨", "summary": "推窗看雨",
                    "unit_refs": ["UNIT_ACT_001"]}],
    "plot_stages": [{"stage": "setup", "summary": "开端", "unit_refs": ["UNIT_ACT_001"]}],
    "main_conflicts": [{"description": "等待与错过",
                        "participant_entity_ids": ["NCHAR_001", "NCHAR_002"],
                        "event_refs": ["EVT_002_001"]}],
    "key_characters": [{"entity_id": "NCHAR_001", "role": "protagonist",
                        "arc": "从等待到相逢", "unit_refs": ["UNIT_ACT_001"]}],
    "important_events": [{"event_id": "EVT_001_001", "description": "推窗"}],
    "relationship_overview": [{"source_entity_id": "NCHAR_001",
                               "target_entity_id": "NCHAR_002", "relation": "彼此等待",
                               "changed_at": ["EVT_002_001"]}],
    "world_rules": [{"rule": "妖也可以在人间生活", "event_refs": ["EVT_001_001"]}],
    "major_locations": [{"entity_id": "NLOC_001", "unit_refs": ["UNIT_ACT_002"]}],
    "important_objects": [{"entity_id": "NPROP_001", "unit_refs": ["UNIT_ACT_001"]}],
    "unresolved_questions": ["许仙等的是谁"],
    "unit_refs": ["UNIT_ACT_001", "UNIT_ACT_002"],
}
# 在合法输出之外混入编造的 ID 与没有依据的结论
GLOBAL_WITH_FORGERIES = {
    **GLOBAL_RESPONSE,
    "major_arcs": GLOBAL_RESPONSE["major_arcs"] + [
        {"id": "ARC_2", "name": "编出来的弧线", "unit_refs": ["UNIT_NOPE"]}],
    "plot_stages": GLOBAL_RESPONSE["plot_stages"] + [
        {"stage": "banana", "summary": "阶段名不在词表", "unit_refs": ["UNIT_ACT_002"]}],
    "key_characters": GLOBAL_RESPONSE["key_characters"] + [
        {"entity_id": "NCHAR_777", "role": "protagonist", "unit_refs": ["UNIT_ACT_001"]}],
    "important_events": GLOBAL_RESPONSE["important_events"] + [
        {"event_id": "EVT_009_009", "description": "不存在的事件"}],
    "main_conflicts": GLOBAL_RESPONSE["main_conflicts"] + [
        {"description": "没有任何事件依据的冲突", "participant_entity_ids": ["NCHAR_001"]}],
    "relationship_overview": GLOBAL_RESPONSE["relationship_overview"] + [
        {"source_entity_id": "NCHAR_001", "target_entity_id": "NLOC_001",
         "relation": "target 不是人物"}],
}


def _global_drops(story_map, novel):
    """每一条留下来的结论都带着真实存在的证据，且证据能回到原文 Span。"""
    erefs = {e.evidence_ref_id: e for e in load_evidence_refs(novel)}
    for key in ("major_arcs", "plot_stages", "main_conflicts", "key_characters",
                "important_events", "relationship_overview", "world_rules",
                "major_locations", "important_objects"):
        for item in getattr(story_map, key):
            assert item["evidence_refs"], (key, item)
            assert all(r in erefs for r in item["evidence_refs"]), (key, item)
            for rid in item["evidence_refs"]:
                span = novel.store.load_span(novel.version_id, erefs[rid].span_id)
                assert verify_span(novel.canonical_text, span,
                                   source_version_id=novel.version_id).ok


def test_read_global_binds_every_conclusion_to_real_evidence(tmp_path):
    novel = _two_units_read(tmp_path)
    gateway, calls = _fixed_gateway(GLOBAL_WITH_FORGERIES)
    story_map = read_global(novel, provider=gateway)
    assert len(calls) == 1
    assert story_map.strategy == "unit_rolling"                # 模型没声明上下文 → 不冒险
    assert story_map.global_id.startswith("GLOBAL_") and story_map.premise
    # 没读进任何单元的正文（书名元信息 10 字 + 人物表 7 字 + 附录 7 字）如实上报
    assert story_map.coverage == {
        "units_total": 2, "units_analyzed": 2, "units_missing": [], "uncovered_chars": 24}
    assert [a["id"] for a in story_map.major_arcs] == ["ARC_1"]     # 编造的 ARC_2 被剔除
    assert [s["stage"] for s in story_map.plot_stages] == ["setup", "other"]
    assert [c["entity_id"] for c in story_map.key_characters] == ["NCHAR_001"]
    assert [e["event_id"] for e in story_map.important_events] == ["EVT_001_001"]
    assert len(story_map.main_conflicts) == 1 and len(story_map.relationship_overview) == 1
    assert story_map.key_characters[0]["evidence_refs"] == [
        "EREF_001_0001", "EREF_001_0002"]                      # 该单元全部有证据的事件
    assert story_map.main_conflicts[0]["evidence_refs"] == ["EREF_002_0001"]
    assert story_map.important_objects[0]["first_unit_id"] == "UNIT_ACT_001"
    _global_drops(story_map, novel)

    # 每一条被剔除的都留了原因；且整体校验通过
    joined = "\n".join(story_map.warnings)
    for needle in ("UNIT_NOPE", "NCHAR_777", "EVT_009_009", "没有任何事件依据",
                   "target 必须是人物", "banana"):
        assert needle in joined, needle
    assert not any("校验未通过" in w for w in story_map.warnings)
    assert story_map.provenance["analysis_type"] == "global_reading"
    assert story_map.provenance["novel_version_id"] == novel.version_id
    assert load_global(novel) == story_map


def test_global_map_foreshadowing_comes_from_cross_unit_relations(tmp_path):
    novel = _two_units_read(tmp_path)
    assert read_global(novel, provider=_fixed_gateway(GLOBAL_RESPONSE)[0]).foreshadowing_map == ()
    build_relations(novel, provider=_fixed_gateway(RELATIONS_RESPONSE)[0])
    gateway, calls = _fixed_gateway(GLOBAL_RESPONSE)
    story_map = read_global(novel, provider=gateway)
    assert calls == []                                         # 语义缓存命中：不重读全书
    pair, = story_map.foreshadowing_map
    assert pair["setup"]["event_id"] == "EVT_001_002"
    assert pair["payoff"] == {"event_id": "EVT_002_001", "unit_id": "UNIT_ACT_002"}
    assert pair["status"] == "candidate" and pair["evidence_refs"]


def test_global_map_reruns_when_a_unit_changes(tmp_path):
    novel = _two_units_read(tmp_path)
    read_global(novel, provider=_fixed_gateway(GLOBAL_RESPONSE)[0])
    book = tmp_path / "book" / "book.txt"
    book.write_text(BOOK_V2, encoding="utf-8", newline="")
    new = index_novel(book)
    fixed = dict(ACT2_RESPONSE)
    fixed["evidence"] = [dict(e, quote="许仙在断桥上等了很久。") for e in ACT2_RESPONSE["evidence"]]
    read_units(new, provider=FakeModel(lambda s, u, n: fixed if "等了很久" in u else None).gateway)
    gateway, calls = _fixed_gateway(GLOBAL_RESPONSE)
    story_map = read_global(new, provider=gateway)
    assert len(calls) == 1                                     # 全书变了 → 全书理解重算
    assert story_map.novel_version_id == new.version_id


def _digest_prompt_parts(novel):
    """全书提示词的三个组成部分（系统提示 / 单元摘要 / 全文）。"""
    import novel_context.understanding.global_reader as gr
    import novel_context.understanding.steps as steps_mod
    from novel_context.understanding.registry import EntityRegistry

    ctx = UnderstandingContext(novel)
    registry = EntityRegistry.from_dict(
        novel.store.read_json(novel.store.root / "understanding" / novel.version_id / "entities.json"))
    digests = steps_mod.unit_digests(ctx, registry)
    return gr, steps_mod, ctx, digests


def test_auto_reads_the_full_text_only_when_it_fits(tmp_path, monkeypatch):
    """auto 只在"模型声明了上下文、且全书确实放得下"时选全文；放不下就退回，不硬塞。

    预算函数有 1024 token 的下限，小样本全书本来就放得下，测不到"放不下"——
    所以把 token 估算放大，再按真实数值反推上下文大小。
    """
    novel = _two_units_read(tmp_path)
    gr, steps_mod, ctx, digests = _digest_prompt_parts(novel)
    real = steps_mod.estimate_tokens
    monkeypatch.setattr(steps_mod, "estimate_tokens", lambda text: real(text) * 20)
    need = 20 * real(gr.GLOBAL_SYSTEM_PROMPT
                     + steps_mod.render_unit_digests(digests) + gr._full_text(ctx))
    seen = []

    def caller(system, user):
        seen.append(user)
        return GLOBAL_RESPONSE

    def gw(context_tokens):
        return ModelGateway(caller=caller, model_id="fake/model",
                            generation_config={"temperature": 0.2}, context_tokens=context_tokens)

    # 上下文足够 → auto 选全文，提示词里确实带了全书原文
    full = read_global(novel, provider=gw(2 * (need + 4096 + 2000)))
    assert full.strategy == "full_context"
    assert "全书原文" in seen[-1] and "许仙在断桥上等她。" in seen[-1]

    # 上下文只有一半 → auto 退回 unit_rolling，提示词里**没有**原文
    rolling = read_global(novel, provider=gw(2 * (need // 2 + 4096)), force=True)
    assert rolling.strategy == "unit_rolling" and "全书原文" not in seen[-1]
    assert any("放不下" in w for w in rolling.warnings)

    # 显式要求 full_context 却放不下 / 无法确认 → 明确报错，而不是悄悄换策略
    with pytest.raises(ContextBudgetExceeded):
        read_global(novel, provider=gw(2 * (need // 2 + 4096)), strategy="full_context", force=True)
    with pytest.raises(ContextBudgetExceeded):
        read_global(novel, provider=gw(None), strategy="full_context", force=True)
    with pytest.raises(ValueError):
        read_global(novel, provider=gw(8000), strategy="whatever", force=True)


def _journey_book(count=20):
    return "".join(f"第{i}章 第{i}站\n\n　　旅人在第{i}站歇脚。\n\n　　他把行囊放在桌上。\n"
                   for i in range(1, count + 1))


def _journey_response(user, system):
    """假模型：三种提示词各给一种响应——单元精读 / 摘要窗口 / 窗口合并。"""
    import json as _json
    import re as _re

    if "合并成" in system:                                   # 合并轮：把各窗口的 unit_refs 并起来
        partials = _json.loads(user.split("\n", 1)[1])
        units = sorted({u for p in partials for u in p["unit_refs"]})
        return {"premise": "旅人走了一百二十站。", "unit_refs": units,
                "major_arcs": [{"id": "ARC_1", "name": "全程", "unit_refs": units[:5]}]}
    if "### UNIT_" in user:                                 # 摘要窗口：只认这个窗口里的单元
        units = _re.findall(r"### (UNIT_\w+)", user)
        return {"premise": "旅人在赶路。", "unit_refs": units,
                "major_arcs": [{"id": "ARC_1", "name": "一段路程", "unit_refs": units[:2]}]}
    m = _re.search(r"\[P01\] 第(\d+)章 第\d+站", user)      # 单元精读
    i = m.group(1)
    return {
        "overview": f"旅人在第{i}站歇脚。", "scenes": [], "facts": [], "relations": [],
        "states": [], "foreshadowing_candidates": [], "reveals": [],
        "continuity_notes": [], "open_questions": [],
        "entities": [{"entity_key": "旅人", "entity_type": "character", "canonical_name": "旅人"}],
        "evidence": [{"key": "E1", "paragraph": "P02", "quote": f"旅人在第{i}站歇脚。",
                      "role": "direct_evidence"}],
        "mentions": [{"paragraph": "P02", "entity_key": "旅人", "surface_name": "旅人",
                      "evidence_keys": ["E1"]}],
        "events": [{"order": 1, "paragraphs": ["P02"], "event_type": "journey",
                    "description": f"到达第{i}站", "participants": ["旅人"],
                    "story_time": _UNKNOWN_TIME, "evidence_keys": ["E1"]}],
    }


def test_unit_rolling_merges_windows_when_digests_do_not_fit(tmp_path):
    """摘要放不下时按窗口各读一段，再合并——合并后仍是带 ID、可回溯的一份导航图。

    分窗口只有在摘要总量明显超过单个单元时才会触发（要给修复轮留余量）。
    这个样本每章摘要只有约 30 token，所以用一本 120 章的书，
    并按真实 token 数把预算定在"每窗 40 章"。
    """
    count = 120
    novel = _index(tmp_path, _journey_book(count))
    model = FakeModel(lambda system, user, n: _journey_response(user, system))
    read_units(novel, provider=model.gateway)
    assert len(load_analyses(novel)) == count

    gr, steps_mod, ctx, digests = _digest_prompt_parts(novel)
    render = steps_mod.render_unit_digests
    real = steps_mod.estimate_tokens
    window_budget = (real(render(digests[:40])) + real(render(digests[:41]))) // 2
    assert real(render(digests[:40])) <= window_budget < real(render(digests[:41]))
    budget = real(gr.GLOBAL_SYSTEM_PROMPT) + 2000 + window_budget
    assert budget < real(gr.GLOBAL_SYSTEM_PROMPT + render(digests))     # 整体确实放不下

    seen = []
    tiny = ModelGateway(caller=lambda system, user: (seen.append((system, user)) or
                                                    _journey_response(user, system)),
                        model_id="fake/model", generation_config={"temperature": 0.2},
                        context_tokens=2 * (budget + 4096))
    story_map = read_global(novel, provider=tiny)

    windows = [u for s, u in seen if "合并成" not in s]
    merges = [u for s, u in seen if "合并成" in s]
    import re as _re
    sizes = [_re.findall(r"### (UNIT_\w+)", u) for u in windows]
    # 后面章节标题数字更长，同样的预算装不下整 40 章——所以窗口数是 3 或 4，
    # 但每个窗口都不超过 40 章，且所有窗口合起来恰好覆盖全书
    assert 3 <= len(windows) <= 4 and len(merges) == 1
    assert all(len(s) <= 40 for s in sizes)
    assert sorted(u for s in sizes for u in s) == sorted(ctx.manifest.unit_ids)
    assert story_map.strategy == "unit_rolling"
    assert story_map.provenance["windows"] == len(windows)
    assert len(story_map.unit_refs) == count
    assert story_map.coverage["units_analyzed"] == count
    _global_drops(story_map, novel)


# ---------------------------------------------------------------- H 人物状态

from novel_context.understanding.states import (  # noqa: E402
    chain_states,
    extract_states,
    load_states,
)
from novel_context.understanding.schema import validate_cross_unit_state  # noqa: E402
import novel_context.understanding.steps as steps_mod  # noqa: E402

CHAIN_BOOK = ("## 第一章 归来\n\n　　甲回到城里。\n\n　　他放下了剑。\n\n"
              "## 第二章 离开\n\n　　甲离开了城。\n")
_NO_CONCEAL = {"is_concealed": False, "concealed_from": [], "evidence_keys": []}


def _chain_unit_response(user):
    """同一个人物（甲）在两章里各有一个状态，且都没写"有效到哪"。"""
    first = "甲回到城里" in user
    evidence = [{"key": "E1", "paragraph": "P02",
                 "quote": "甲回到城里。" if first else "甲离开了城。", "role": "direct_evidence"}]
    if first:
        evidence.append({"key": "E2", "paragraph": "P03", "quote": "他放下了剑。",
                         "role": "direct_evidence"})
    events = [{"order": 1, "paragraphs": ["P02"], "event_type": "arrival",
               "description": "甲回到城里" if first else "甲离开了城", "participants": ["甲"],
               "story_time": _UNKNOWN_TIME, "evidence_keys": ["E1"]}]
    if first:
        events.append({"order": 2, "paragraphs": ["P03"], "event_type": "action",
                       "description": "甲放下剑", "participants": ["甲"],
                       "story_time": _UNKNOWN_TIME, "evidence_keys": ["E2"]})

    def state(anchor, keys):
        return {"entity_key": "甲", "anchor_order": anchor, "valid_until_order": None,
                "knowledge": [{"topic": "剑的下落", "knowledge_state": "knows",
                               "evidence_keys": keys}],
                "concealment": dict(_NO_CONCEAL), "emotional_state": "", "held_props": [],
                "relationships": [], "evidence_keys": keys}

    states = [state(1, ["E1"])] + ([state(2, ["E2"])] if first else [])
    return {"overview": "甲的行踪。", "scenes": [], "facts": [], "relations": [],
            "entities": [{"entity_key": "甲", "entity_type": "character", "canonical_name": "甲"}],
            "evidence": evidence,
            "mentions": [{"paragraph": "P02", "entity_key": "甲", "surface_name": "甲",
                          "evidence_keys": ["E1"]}],
            "events": events, "states": states,
            "foreshadowing_candidates": [], "reveals": [], "continuity_notes": [],
            "open_questions": []}


def test_states_are_chained_across_units_without_calling_a_model(tmp_path):
    """单元状态没写"有效到哪" → 程序接到该人物下一个状态为止；不调模型。"""
    novel = _index(tmp_path, CHAIN_BOOK)
    read_units(novel, provider=FakeModel(lambda s, u, n: _chain_unit_response(u)).gateway)
    states = extract_states(novel)                              # 不给 provider
    assert [s.state_id for s in states] == [
        "STATE_001_001", "STATE_001_002", "STATE_002_001"]
    assert all(s.origin == "unit_reading" and s.status == "candidate" for s in states)
    # 第一个状态接到同单元内下一个状态的起点；第二个接到下一章里该人物的状态
    assert [s.valid_until_event for s in states] == ["EVT_001_002", "EVT_002_001", None]
    assert states[1].dependency_unit_ids == ("UNIT_CHAPTER_001", "UNIT_CHAPTER_002")
    saved = novel.store.read_json(novel.store.root / "understanding" / novel.version_id
                                  / "states.json")
    assert saved["in_unit_count"] == 3 and saved["cross_unit_count"] == 0
    assert load_states(novel) == states


def test_chain_states_leaves_an_explicit_endpoint_alone():
    from novel_context.understanding import Event, CharacterState
    from novel_context.understanding.schema import KnowledgeItem

    def analysis(unit_no, states):
        events = tuple(Event(f"EVT_{unit_no:03d}_{e.order:03d}", f"UNIT_{unit_no:03d}",
                             ("PAR_001",), "action", "x", ("NCHAR_001",), e.order,
                             evidence_refs=(f"EREF_{unit_no:03d}_000{e.order}",))
                       for e in states)
        return NarrativeUnitAnalysis(
            unit_id=f"UNIT_{unit_no:03d}", events=events,
            states=tuple(state(unit_no, s) for s in states),
            evidence_refs=tuple(EvidenceRef(f"EREF_{unit_no:03d}_000{e.order}", "SPAN_" + "a" * 12,
                                            f"UNIT_{unit_no:03d}", "PAR_001", "q", "direct_evidence")
                                for e in states))

    class S:
        def __init__(self, order, until=None):
            self.order, self.until = order, until

    def state(unit_no, s):
        return CharacterState(
            f"STATE_{unit_no:03d}_{s.order:03d}", "NCHAR_001", f"UNIT_{unit_no:03d}",
            f"EVT_{unit_no:03d}_{s.order:03d}", f"EVT_{unit_no:03d}_{s.order:03d}", s.until,
            knowledge=(KnowledgeItem(f"KNOW_{unit_no:03d}_{s.order:03d}_01", "t", "knows",
                                     (f"EREF_{unit_no:03d}_000{s.order}",)),),
            evidence_refs=(f"EREF_{unit_no:03d}_000{s.order}",))

    # 第一单元里有两个状态：第一个自己写了终点，第二个没写；第二单元里有一个
    a1 = analysis(1, [S(1, "EVT_001_002"), S(2)])
    a2 = analysis(2, [S(1)])
    chained = chain_states([a1, a2])
    assert [s.valid_until_event for s in chained] == ["EVT_001_002", "EVT_002_001", None]
    assert chained[0] == a1.states[0]                          # 自己写了终点的不被改写


STATES_RESPONSE = {"states": [
    # 成立：许仙的认知横跨两个单元，并且对白素贞有所隐瞒
    {"entity_id": "NCHAR_002", "anchor_event": "EVT_002_001", "valid_until_event": None,
     "knowledge": [{"topic": "白素贞的行踪", "knowledge_state": "suspects",
                    "evidence_events": ["EVT_001_002", "EVT_002_001"]}],
     "concealment": {"is_concealed": True, "concealed_from": ["NCHAR_001"],
                     "evidence_events": ["EVT_002_001"]},
     "emotional_state": "忐忑", "held_props": [], "note": "跨单元才看得到"},
    # 丢弃：锚点事件里没有这个人物
    {"entity_id": "NCHAR_001", "anchor_event": "EVT_002_001",
     "knowledge": [{"topic": "x", "knowledge_state": "knows", "evidence_events": ["EVT_002_001"]}]},
    # 丢弃：依据的事件都在同一个单元
    {"entity_id": "NCHAR_001", "anchor_event": "EVT_001_001",
     "knowledge": [{"topic": "x", "knowledge_state": "knows", "evidence_events": ["EVT_001_001"]}]},
    # 丢弃：认知没有依据事件，其余又没有内容
    {"entity_id": "NCHAR_001", "anchor_event": "EVT_001_001",
     "knowledge": [{"topic": "x", "knowledge_state": "knows", "evidence_events": []}]},
    # 非法 knowledge_state 被丢弃；隐瞒缺"对谁"被丢弃 → 整条没有内容
    {"entity_id": "NCHAR_002", "anchor_event": "EVT_002_001",
     "knowledge": [{"topic": "x", "knowledge_state": "maybe", "evidence_events": ["EVT_002_001"]}],
     "concealment": {"is_concealed": True, "concealed_from": [], "evidence_events": ["EVT_002_001"]}},
]}


def test_cross_unit_states_are_anchored_to_events_the_character_takes_part_in(tmp_path):
    novel = _two_units_read(tmp_path)
    gateway, calls = _fixed_gateway(STATES_RESPONSE)
    states = extract_states(novel, provider=gateway)
    assert len(calls) == 1
    cross = [s for s in states if s.origin == "state_extraction"]
    assert len(cross) == 1                                   # 5 条提议只留下 1 条
    state = cross[0]
    assert state.state_id.startswith("STATE_X_") and len(state.state_id) == len("STATE_X_") + 12
    assert state.entity_id == "NCHAR_002" and state.anchor_event_id == "EVT_002_001"
    assert state.knowledge[0].knowledge_state == "suspects" and \
        state.knowledge[0].knowledge_item_id.startswith("KNOW_X_")
    assert state.concealment.is_concealed and state.concealment.concealed_from_entity_ids == ("NCHAR_001",)
    assert set(state.dependency_unit_ids) == {"UNIT_ACT_001", "UNIT_ACT_002"}
    assert set(state.evidence_refs) == {"EREF_001_0002", "EREF_002_0001"}
    assert state.evidence_refs[0] == "EREF_002_0001"           # 锚点事件的证据排在最前
    report = validate_cross_unit_state(
        state, entity_types=load_registry(novel).types(),
        event_index=steps_mod.event_index(load_analyses(novel)),
        known_evidence_refs={r.evidence_ref_id for r in load_evidence_refs(novel)})
    assert report.errors == ()
    # 其余：单元内的状态（已串链）照常保留
    assert [s.state_id for s in states if s.origin == "unit_reading"] == ["STATE_001_001"]
    saved = novel.store.read_json(novel.store.root / "understanding" / novel.version_id / "states.json")
    assert saved["in_unit_count"] == 1 and saved["cross_unit_count"] == 1
    joined = "\n".join(saved["warnings"])
    for needle in ("没有参与", "同一个单元", "没有依据事件", "非法", "对谁隐瞒"):
        assert needle in joined, needle
    for rid in state.evidence_refs:
        ref = next(r for r in load_evidence_refs(novel) if r.evidence_ref_id == rid)
        assert verify_span(novel.canonical_text, novel.store.load_span(novel.version_id, ref.span_id),
                           source_version_id=novel.version_id).ok

    again, calls2 = _fixed_gateway(STATES_RESPONSE)
    assert extract_states(novel, provider=again) == states
    assert calls2 == []                                      # 语义缓存命中


def test_single_unit_never_triggers_a_state_call(tmp_path):
    novel = _index(tmp_path, BOOK)
    read_units(novel, provider=FakeModel().gateway, unit_ids=["UNIT_ACT_001"])
    gateway, calls = _fixed_gateway(STATES_RESPONSE)
    states = extract_states(novel, provider=gateway, unit_ids=["UNIT_ACT_001"])
    assert calls == [] and all(s.origin == "unit_reading" for s in states)


# ---------------------------------------------------------------- I 全书校准

from novel_context.understanding.reconciler import (  # noqa: E402
    load_reconciliation,
    reconcile,
)

RECONCILE_RESPONSE = {
    "contradictions": [
        {"description": "伞在哪里：第一幕说靠在门边，第二幕说随身带着",
         "events": ["EVT_001_002", "EVT_002_001"]},          # 成立：双方分属不同单元
        {"description": "只有一方", "events": ["EVT_001_001"]},            # 丢弃
        {"description": "双方在同一单元", "events": ["EVT_001_001", "EVT_001_002"]},  # 丢弃
        {"description": "引用了编造的事件", "events": ["EVT_009_009", "EVT_002_001"]},  # 丢弃
    ],
    "foreshadowing": [{"setup_event": "EVT_001_002", "payoff_event": "EVT_002_001"}],
    "resolved_questions": [
        {"question": "许仙等的是谁", "answer": "等的是白素贞", "events": ["EVT_002_001"]},
        {"question": "编出来的问题", "answer": "x", "events": ["EVT_002_001"]},        # 丢弃
        {"question": "伞是谁的", "answer": "没有依据的说法", "events": []},             # 保持未决
    ],
}
GLOBAL_TWO_QUESTIONS = {**GLOBAL_RESPONSE,
                        "unresolved_questions": ["许仙等的是谁", "伞是谁的"]}


def test_reconcile_keeps_only_two_sided_contradictions(tmp_path):
    novel = _two_units_read(tmp_path)
    base = read_global(novel, provider=_fixed_gateway(GLOBAL_TWO_QUESTIONS)[0])
    assert base.unresolved_questions == ("许仙等的是谁", "伞是谁的") and base.contradictions == ()

    gateway, calls = _fixed_gateway(RECONCILE_RESPONSE)
    story_map = reconcile(novel, provider=gateway)
    assert len(calls) == 1
    contradiction, = story_map.contradictions                  # 4 条只留下 1 条
    assert contradiction["unit_refs"] == ["UNIT_ACT_001", "UNIT_ACT_002"]
    assert contradiction["evidence_refs"] == ["EREF_001_0002", "EREF_002_0001"]
    assert story_map.unresolved_questions == ("伞是谁的",)     # 一条被回答，一条仍无依据
    pair, = story_map.foreshadowing_map                        # 补上的伏笔配对
    assert pair["setup"]["event_id"] == "EVT_001_002" and pair["status"] == "candidate"
    assert story_map.major_arcs == base.major_arcs             # 校准不改写已有的全书结论
    assert story_map.provenance["analysis_type"] == "global_reconciliation"
    assert story_map.provenance["base_global_id"] == base.global_id
    assert not any("校验未通过" in w for w in story_map.warnings)
    _global_drops(story_map, novel)

    report = load_reconciliation(novel)
    assert report["resolved_questions"] == [{
        "question": "许仙等的是谁", "answer": "等的是白素贞",
        "events": ["EVT_002_001"], "evidence_refs": ["EREF_002_0001"]}]
    joined = "\n".join(report["warnings"])
    for needle in ("分属不同单元", "'编出来的问题'", "'伞是谁的' 的回答没有任何事件依据"):
        assert needle in joined, needle
    assert load_global(novel) == story_map

    again, calls2 = _fixed_gateway(RECONCILE_RESPONSE)
    reconcile(novel, provider=again)
    assert calls2 == []                                       # 语义缓存命中


def test_reconcile_builds_a_global_map_first_when_there_is_none(tmp_path):
    novel = _two_units_read(tmp_path)
    seen = []

    def caller(system, user):
        seen.append(system)
        return RECONCILE_RESPONSE if "校准员" in system else GLOBAL_RESPONSE

    gateway = ModelGateway(caller=caller, model_id="fake/model",
                           generation_config={"temperature": 0.2})
    story_map = reconcile(novel, provider=gateway)
    assert len(seen) == 2 and "全书理解员" in seen[0] and "校准员" in seen[1]
    assert len(story_map.contradictions) == 1


def test_reconcile_with_a_single_unit_does_not_call_the_model(tmp_path):
    novel = _index(tmp_path, BOOK)
    read_units(novel, provider=FakeModel().gateway, unit_ids=["UNIT_ACT_001"])
    seen = []

    def caller(system, user):
        seen.append(system)
        return RECONCILE_RESPONSE if "校准员" in system else GLOBAL_RESPONSE

    gateway = ModelGateway(caller=caller, model_id="fake/model",
                           generation_config={"temperature": 0.2})
    story_map = reconcile(novel, provider=gateway, candidate_scope=["UNIT_ACT_001"])
    assert len(seen) == 1 and "全书理解员" in seen[0]          # 只有 Global Reader 那一次
    assert story_map.contradictions == ()
    assert any("没有跨单元可校准" in w for w in story_map.warnings)


def test_dirty_scope_propagates_only_through_declared_dependencies():
    def rel(rid, units, rtype="foreshadows"):
        return Relation(rid, "event", "EVT_001_001", "event", "EVT_002_001", rtype, "directed",
                        dependency_unit_ids=tuple(units))

    relations = [rel("RELX_000000000001", ["UNIT_ACT_001", "UNIT_ACT_002"]),
                 rel("RELX_000000000002", ["UNIT_ACT_002", "UNIT_ACT_003"])]
    scope = dirty_scope(relations, states=[], changed_ids=["UNIT_ACT_003"])
    assert scope["dirty_relations"] == ["RELX_000000000002"]
    assert scope["affected_units"] == ["UNIT_ACT_002"]          # 受牵连，但不必重跑 Unit Reader
    assert scope["global_reconciliation"] is True
    assert dirty_scope(relations, [], [])["dirty_relations"] == []


# ---------------------------------------------------------------- J 真实 LLM 通道（opt-in）

@pytest.mark.llm
@pytest.mark.skipif(not os.environ.get("NCE_LLM_PROVIDER"),
                    reason="默认不跑真实模型。跑法：NCE_LLM_PROVIDER=<档案ID> pytest -m llm …")
def test_real_llm_unit_reader_keeps_every_evidence_verifiable(tmp_path):
    """真实模型的单元精读。

    模型给的说法、事件、引用五花八门，这里不规定它必须读出什么；只钉住几条
    **无论模型表现如何都必须成立**的程序不变量：

    - 每个 EvidenceRef 都能沿 Span 逐字回到原文（坐标是程序定位的）；
    - 解析状态一律 candidate、引用一律 pending（P1 不越权）；
    - 二次运行 0 次模型调用（语义缓存与模型无关）。
    """
    from config import settings

    provider = settings.get_provider(os.environ["NCE_LLM_PROVIDER"])
    assert provider is not None, "NCE_LLM_PROVIDER 指向的档案不存在"
    novel = _index(tmp_path, BOOK)
    analyses = read_units(novel, provider=provider)
    assert [a.unit_id for a in analyses] == ["UNIT_ACT_001", "UNIT_ACT_002"]
    for analysis in analyses:
        _assert_refs_verifiable(analysis, novel)
        assert all(r.verification_status == "pending" for r in analysis.evidence_refs)
        assert all(f.status == "candidate" for f in analysis.facts)
        assert analysis.provenance["model_id"].endswith(str(provider.get("model")))
    assert read_units(novel, provider=provider) == analyses       # 命中语义缓存
