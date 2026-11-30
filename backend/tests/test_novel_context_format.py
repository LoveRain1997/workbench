# -*- coding: utf-8 -*-
"""Novel Context Engine · P0-1E 文档格式侦察测试。

测试清单：
- A  Preliminary Scanner：候选标题 / 候选内容单元 / 只报形状不做语义分类
- B  受限规则编译器：6 种 rule_type / **模型自由正则一律拒绝且不执行**
- C  Profile：可校验 / 缓存键 / 初始故事画像**不充当单元上下文**
- D  Discovery：**模型不得生成坐标与证据 ID** / 端到端（假模型）
- E  Parser 接入：Profile 优先 / 固定规则兜底 / 真实书结果一致 / 场景分隔符进结构树
- F  异常回灌：全文校验 → 只把异常区域交回模型
- H  service 接入：Profile 随版本发布；已发布版本的结构不被换 Profile 重解析替换
- I  解析器回归：五种格式评测时在真样本上暴露的缺陷，逐条锁住
- J  五种文档格式 × 7 项指标：固定规则 vs Profile 驱动
- K  真实 LLM 通道（opt-in，默认不跑）
"""
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from novel_context.format import (  # noqa: E402
    KNOWN_SPECIAL_KEYWORDS,
    PATH_PROFILE,
    RULE_EXACT_HEADING,
    RULE_KEYWORD_HEADING,
    RULE_KNOWN_SPECIAL_SECTION,
    RULE_MARKDOWN_HEADING,
    RULE_NUMBERED_HEADING,
    RULE_SCENE_SEPARATOR,
    SAMPLES_BY_ID,
    SCANNER_VERSION,
    STATUS_COMPILED,
    STATUS_REJECTED,
    STATUS_UNCERTAIN,
    compute_profile_cache_key,
    discover_format,
    evaluate,
    parse_discovery_response,
    refine_with_feedback,
    resolve_quote,
    run_benchmark,
    scan_document,
    select_feedback_regions,
    select_sample_units,
    summarize,
    unit_context_dependencies,
    validate_profile,
    validate_structure,
)
from novel_context.format.compiler import compile_rule, compile_rules  # noqa: E402
from novel_context.format.discovery import build_discovery_prompt  # noqa: E402
from novel_context.format.profile import (  # noqa: E402
    DocumentFormatProfile,
    InitialStoryProfile,
    make_quoted_evidence,
    sample_manifest_hash,
)
from novel_context.positions import normalize_text  # noqa: E402
from novel_context.service import (  # noqa: E402
    index_novel,
    load_indexed,
    parse_with_profile,
)
from novel_context.source.store import NovelContextStore  # noqa: E402
from novel_context.source.structure import (  # noqa: E402
    NODE_ACT,
    NODE_BODY_ROOT,
    NODE_CHAPTER,
    NODE_CHARACTER_REF,
    NODE_DOCUMENT,
    NODE_SCENE,
    NODE_SECTION,
    NODE_TYPES,
    NODE_VOLUME,
    PARSER_VERSION,
    PROFILE_PARSER_VERSION,
    build_structure,
)
from novel_context.understanding.units import build_analysis_units  # noqa: E402

REAL_BOOK = BACKEND.parent / "projects" / "原神穿越" / "book.txt"

MARKDOWN_BOOK = (
    "# 《测试书》\n\n"
    "## **出场人物**\n\n"
    "白素贞，许仙。\n\n"
    "## **故事正文**\n\n"
    "### **第一幕：早晨**\n\n"
    "　　白素贞推开窗。\n\n"
    "### **第二幕：早餐**\n\n"
    "　　油纸伞靠在门边。\n\n"
    "## **附录**\n\n"
    "　　一些设定说明。\n"
)

PLAIN_BOOK = (
    "第一章 雨夜\n\n"
    "　　白素贞推开窗，雨丝斜斜地飘进来。\n\n"
    "第二章 断桥\n\n"
    "　　断桥上的雪很厚。\n"
)


def _fake_caller(response: dict):
    """假模型：记录收到的提示词，返回预置 JSON。"""
    def caller(system: str, user: str) -> dict:
        caller.prompts.append((system, user))
        return response
    caller.prompts = []
    return caller


# ---------------------------------------------------------------- A Scanner

def test_scanner_reports_candidate_headings_with_stable_ids():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    ids = [h.candidate_heading_id for h in scan.headings]
    assert ids == ["HDG_001", "HDG_002", "HDG_003", "HDG_004", "HDG_005", "HDG_006"]
    assert scan.scanner_version == SCANNER_VERSION


def test_scanner_does_not_do_semantic_classification():
    """扫描器只报**形状**，不产出 node_type——语义判定属于 Profile。"""
    scan = scan_document(MARKDOWN_BOOK, "V1")
    for h in scan.headings:
        payload = h.to_dict()
        assert "node_type" not in payload
        assert "proposed_type" not in payload
    # 形状信号是形状，不是类型
    assert "markdown" in scan.headings[0].signals


def test_scanner_offsets_are_canonical_text_offsets():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    for h in scan.headings:
        assert MARKDOWN_BOOK[h.start_offset:h.end_offset] == h.raw


def test_scanner_units_cover_text_without_gaps():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    assert scan.units[0].start_offset == 0
    assert scan.units[-1].end_offset == len(MARKDOWN_BOOK)
    for a, b in zip(scan.units, scan.units[1:]):
        assert a.end_offset == b.start_offset


def test_scanner_finds_non_markdown_numbered_headings():
    scan = scan_document(PLAIN_BOOK, "V1")
    assert len(scan.headings) == 2
    assert "cn_numbered" in scan.headings[0].signals
    assert scan.headings[0].title == "第一章 雨夜"


def test_scanner_does_not_flag_ordinary_body_lines():
    body = "　　他说了一句话。\n\n　　又说了第二句。\n"
    scan = scan_document(body, "V1")
    assert scan.headings == ()


def test_scanner_sees_markdown_style_scene_separators():
    """回归：`***` / `___` 曾被 strip_markup 当强调号剥成空标题而丢失——
    而它们恰恰是最常见的场景分隔符，丢了之后分隔符规则永远无法编译。"""
    text = "正文一。\n\n***\n\n正文二。\n\n___\n\n正文三。\n\n* * *\n\n正文四。\n"
    scan = scan_document(text, "V1")
    assert [h.title for h in scan.headings] == ["***", "___", "* * *"]
    for h in scan.headings:
        assert h.signals == ("separator",)
        assert h.markdown_level is None
        assert text[h.start_offset:h.end_offset] == h.raw      # 标题就是标记本身


def test_scanner_does_not_treat_empty_markdown_heading_as_separator():
    """`###` 单独一行是空的 markdown 标题，不是分隔符；空的 markdown 标题不成候选。"""
    scan = scan_document("正文。\n\n###\n\n正文。\n\n##\n\n正文。\n", "V1")
    assert scan.headings == ()


def test_select_sample_units_takes_front_and_narrative_units():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    samples = select_sample_units(scan, narrative_unit_count=2)
    assert len(samples) <= 3
    assert samples


# ---------------------------------------------------------------- B 编译器

def test_all_six_rule_types_compile():
    cases = [
        (RULE_MARKDOWN_HEADING, {"markdown_level": 3}, ["### 第一幕"]),
        (RULE_NUMBERED_HEADING,
         {"number_style": "chinese", "prefix": "第", "suffix": "幕"},
         ["第一幕：早晨"]),
        (RULE_EXACT_HEADING, {"text": "出场人物"}, ["出场人物"]),
        (RULE_KEYWORD_HEADING, {"keywords": ["附录", "后记"]}, ["附录"]),
        (RULE_SCENE_SEPARATOR, {"marker": "***"}, ["***"]),
        (RULE_KNOWN_SPECIAL_SECTION, {"keyword": "楔子"}, ["楔子"]),
    ]
    for i, (rule_type, params, examples) in enumerate(cases):
        spec = {"node_type": "act", "rule_type": rule_type, "params": params,
                "examples": examples}
        rule = compile_rule(spec, rule_id=f"RULE_{i:03d}")
        assert rule.status == STATUS_COMPILED, (rule_type, rule.reason)
        assert rule.regex_source


def test_model_supplied_free_regex_is_rejected_and_never_executed():
    """模型直接给正则 → 拒绝，**绝不执行**（灾难性回溯样本）。"""
    spec = {
        "node_type": "act",
        "rule_type": RULE_NUMBERED_HEADING,
        "params": {"number_style": "chinese", "suffix": "幕"},
        "pattern": r"(a+)+$",
    }
    rule = compile_rule(spec, rule_id="RULE_001")
    assert rule.status == STATUS_REJECTED
    assert "free_regex" in rule.reason
    assert rule.regex_source == ""
    assert rule.usable is False


def test_regex_metacharacters_in_params_are_rejected():
    spec = {"node_type": "act", "rule_type": RULE_NUMBERED_HEADING,
            "params": {"number_style": "chinese", "suffix": "幕.*"}}
    rule = compile_rule(spec, rule_id="RULE_002")
    assert rule.status == STATUS_REJECTED
    assert "bad_suffix" in rule.reason


def test_unknown_rule_type_and_unknown_node_type_are_rejected():
    r1 = compile_rule({"node_type": "act", "rule_type": "arbitrary_regex",
                       "params": {}}, rule_id="RULE_003")
    assert r1.status == STATUS_REJECTED and "unknown_rule_type" in r1.reason
    r2 = compile_rule({"node_type": "not_a_type", "rule_type": RULE_EXACT_HEADING,
                       "params": {"text": "x"}}, rule_id="RULE_004",
                       allowed_node_types=frozenset(NODE_TYPES))
    assert r2.status == STATUS_REJECTED and "unknown_node_type" in r2.reason


def test_known_special_section_rejects_words_outside_the_enum():
    spec = {"node_type": "appendix", "rule_type": RULE_KNOWN_SPECIAL_SECTION,
            "params": {"keyword": "随便什么词"}}
    rule = compile_rule(spec, rule_id="RULE_005")
    assert rule.status == STATUS_REJECTED
    assert "unknown_special_keyword" in rule.reason


def test_zero_match_rule_becomes_uncertain_not_silently_dropped():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    spec = {"node_type": "appendix", "rule_type": RULE_EXACT_HEADING,
            "params": {"text": "不存在的标题"}}
    rule = compile_rule(spec, rule_id="RULE_006", candidates=scan.headings)
    assert rule.status == STATUS_UNCERTAIN
    assert "no_match" in rule.reason


def test_too_broad_rule_becomes_uncertain():
    """命中接近全部候选标题 → 判定过宽。"""
    text = "\n".join(f"## 标题{i}" for i in range(20))
    scan = scan_document(text, "V1")
    spec = {"node_type": "chapter", "rule_type": RULE_MARKDOWN_HEADING,
            "params": {"markdown_level": 2}}
    rule = compile_rule(spec, rule_id="RULE_007", candidates=scan.headings,
                        total_lines=20)
    assert rule.status == STATUS_UNCERTAIN
    assert "too_broad" in rule.reason


def test_over_broad_check_is_live_on_the_production_path():
    """回归：过宽判据在 **discover_format 真实调用路径** 上必须真的生效。

    之前 ``compile_rules`` 的两个生产调用点（``discover_format`` / ``refine_with_feedback``）
    漏传 ``total_lines``，"命中数 > 原文行数 × 0.5"这条判据被 ``total_lines and ...``
    短路掉了——等于没启用，只剩"命中 ≥ 候选标题的 90%"那条兜底在起作用。

    直接调用 ``compile_rule`` 并传 ``total_lines`` 的单元测试
    （``test_too_broad_rule_becomes_uncertain``）一直是过的，
    所以这个缺口只在真实调用路径上才看得见。

    样本构造要能区分两条判据：11/20 行 > 50%（行数判据），
    但 11/20 个候选标题 < 90%（"接近全覆盖"判据不触发）——
    所以只有行数判据生效时才会判过宽。
    """
    lines = [f"## 标题{i}" for i in range(11)]
    lines += [f"第{i}章 内容" for i in range(9)]
    text = "\n".join(lines)
    scan = scan_document(text, "V1")
    assert len(scan.headings) == 20          # 20 个候选标题
    assert int(scan.stats["total_lines"]) == 20

    response = {
        "heading_type_assignments": [
            {"candidate_heading_id": scan.headings[0].candidate_heading_id,
             "proposed_type": "chapter",
             "rule": {"rule_type": RULE_MARKDOWN_HEADING,
                      "params": {"markdown_level": 2},
                      "examples": ["标题0"], "confidence": 0.9}},
        ],
    }
    result = discover_format(text, "V1", caller=_fake_caller(response),
                             canonical_text_hash="sha256:x",
                             allowed_node_types=frozenset(NODE_TYPES))
    assert not result.profile.usable_rules()
    assert any("too_broad" in p.get("reason", "")
               for p in result.profile.uncertain_patterns)


def test_examples_mismatch_makes_rule_uncertain():
    spec = {"node_type": "act", "rule_type": RULE_NUMBERED_HEADING,
            "params": {"number_style": "chinese", "suffix": "幕"},
            "examples": ["第一章：不是幕"]}
    rule = compile_rule(spec, rule_id="RULE_008")
    assert rule.status == STATUS_UNCERTAIN
    assert "examples_mismatch" in rule.reason


def test_compile_rules_keeps_every_rule_in_some_bucket():
    specs = [
        {"node_type": "act", "rule_type": RULE_NUMBERED_HEADING,
         "params": {"number_style": "chinese", "suffix": "幕"},
         "examples": ["第一幕"]},
        {"node_type": "act", "rule_type": "arbitrary", "params": {}},
        {"node_type": "act", "rule_type": RULE_EXACT_HEADING,
         "params": {"text": "不存在"}},
    ]
    rules = compile_rules(specs)
    assert len(rules.all_rules) == 3
    assert len(rules.compiled) == 1
    assert len(rules.uncertain) == 1
    assert len(rules.rejected) == 1


def test_match_count_is_recorded_on_the_rule():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    spec = {"node_type": "act", "rule_type": RULE_NUMBERED_HEADING,
            "params": {"number_style": "chinese", "prefix": "第", "suffix": "幕"},
            "examples": ["第一幕：早晨"]}
    rule = compile_rule(spec, rule_id="RULE_009", candidates=scan.headings,
                        total_lines=len(MARKDOWN_BOOK.split("\n")))
    assert rule.status == STATUS_COMPILED
    assert rule.match_count == 2


# ---------------------------------------------------------------- C Profile

def test_profile_cache_key_changes_with_canonical_text_hash():
    a = compute_profile_cache_key(
        canonical_text_hash="sha256:aaa", scanner_version="v1",
        sample_manifest_hash_="m1", prompt_hash="p1", model_id="m",
        generation_config={"temperature": 0.2})
    b = compute_profile_cache_key(
        canonical_text_hash="sha256:bbb", scanner_version="v1",
        sample_manifest_hash_="m1", prompt_hash="p1", model_id="m",
        generation_config={"temperature": 0.2})
    assert a != b


def test_profile_cache_key_is_stable_for_same_inputs():
    """同一本书重新导入但规范化内容相同 → 缓存键相同（可复用格式理解）。"""
    kw = dict(canonical_text_hash="sha256:aaa", scanner_version="v1",
              sample_manifest_hash_="m1", prompt_hash="p1", model_id="m",
              generation_config={"temperature": 0.2})
    assert compute_profile_cache_key(**kw) == compute_profile_cache_key(**kw)


def test_profile_cache_key_covers_every_declared_input():
    base = dict(canonical_text_hash="h", scanner_version="s",
                sample_manifest_hash_="m", prompt_hash="p", model_id="x",
                generation_config={"temperature": 0.1})
    ref = compute_profile_cache_key(**base)
    for key, value in (("canonical_text_hash", "h2"), ("scanner_version", "s2"),
                       ("sample_manifest_hash_", "m2"), ("prompt_hash", "p2"),
                       ("model_id", "x2"),
                       ("generation_config", {"temperature": 0.9})):
        changed = dict(base)
        changed[key] = value
        assert compute_profile_cache_key(**changed) != ref, key


def test_sample_manifest_hash_tracks_unit_list():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    units = select_sample_units(scan)
    assert sample_manifest_hash(units) == sample_manifest_hash(units)
    assert sample_manifest_hash(units) != sample_manifest_hash(units[:1])


def test_initial_story_profile_is_not_unit_context_by_default():
    """建议 ④：初始故事画像默认**不**充当任何单元的固定上下文。"""
    story = InitialStoryProfile(
        initial_story_profile_id="ISP_001", source_version_id="V1")
    profile = DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_001", source_version_id="V1",
        canonical_text_hash="sha256:x")
    assert story.provides_unit_context is False
    assert profile.provides_unit_context is False
    assert unit_context_dependencies(profile, story) == ()


def test_profile_declaring_unit_context_without_dependency_is_invalid():
    profile = DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_002", source_version_id="V1",
        canonical_text_hash="sha256:x", provides_unit_context=True)
    problems = validate_profile(profile)
    assert any("unit_context_dependencies" in p for p in problems)


def test_validate_profile_rejects_unknown_node_type():
    profile = DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_003", source_version_id="V1",
        canonical_text_hash="sha256:x", hierarchy=("document", "不存在的类型"))
    problems = validate_profile(profile, allowed_node_types=frozenset(NODE_TYPES))
    assert any("hierarchy" in p for p in problems)


def test_quoted_evidence_is_generated_by_program():
    """证据 ID 与坐标都由程序生成，模型只给 quote。"""
    ev = make_quoted_evidence(MARKDOWN_BOOK, "白素贞推开窗。",
                               source_version_id="V1", evidence_id="EVQ_001")
    assert ev.evidence_id == "EVQ_001"
    assert ev.status == "resolved"
    assert MARKDOWN_BOOK[ev.start_offset:ev.end_offset] == "白素贞推开窗。"
    assert ev.paragraph_id is None      # P1 结构树出来后才绑定


def test_ambiguous_quote_is_not_silently_picked():
    text = "重复的内容\n\n重复的内容\n"
    res = resolve_quote(text, "重复的内容")
    assert res.status == "ambiguous"
    assert res.start_offset is None


# ---------------------------------------------------------------- D Discovery

def test_model_output_with_offset_field_is_rejected_whole():
    """建议 ③：模型输出了坐标字段 → 整条赋值作废。"""
    scan = scan_document(MARKDOWN_BOOK, "V1")
    parsed = parse_discovery_response({
        "heading_type_assignments": [
            {"candidate_heading_id": "HDG_004", "proposed_type": "act",
             "start_offset": 100, "end_offset": 120,
             "rule": {"rule_type": RULE_NUMBERED_HEADING,
                      "params": {"number_style": "chinese", "suffix": "幕"},
                      "examples": ["第一幕：早晨"]}},
        ],
    }, scan, allowed_node_types=frozenset(NODE_TYPES))
    assert parsed.heading_specs == ()
    assert len(parsed.rejected_assignments) == 1
    assert "坐标字段" in parsed.rejected_assignments[0]["reason"]


def test_model_output_with_unknown_candidate_id_is_rejected():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    parsed = parse_discovery_response({
        "heading_type_assignments": [
            {"candidate_heading_id": "HDG_999", "proposed_type": "act",
             "rule": {"rule_type": RULE_NUMBERED_HEADING,
                      "params": {"number_style": "chinese", "suffix": "幕"},
                      "examples": ["第一幕"]}},
        ],
    }, scan, allowed_node_types=frozenset(NODE_TYPES))
    assert parsed.heading_specs == ()
    assert len(parsed.rejected_assignments) == 1


def test_discovery_prompt_never_asks_model_for_offsets():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    samples = select_sample_units(scan)
    system, user = build_discovery_prompt(scan, samples)
    assert "不输出任何原文偏移量" in system      # 语义禁令（措辞非精确短语）
    assert "HDG_001" in user
    assert "start_offset" not in user


def test_discover_format_end_to_end_with_fake_model():
    response = {
        "document_type": "fiction_narrative",
        "hierarchy": ["document", "character_reference", "body_root", "act"],
        "heading_type_assignments": [
            {"candidate_heading_id": "HDG_004", "proposed_type": "act",
             "rule": {"rule_type": RULE_NUMBERED_HEADING,
                      "params": {"number_style": "chinese", "prefix": "第",
                                 "suffix": "幕"},
                      "examples": ["第一幕：早晨"], "confidence": 0.95}},
        ],
        "special_section_assignments": [
            {"candidate_heading_id": "HDG_002",
             "proposed_type": "character_reference",
             "rule": {"rule_type": RULE_EXACT_HEADING,
                      "params": {"text": "出场人物"},
                      "examples": ["出场人物"], "confidence": 0.9}},
            {"candidate_heading_id": "HDG_003", "proposed_type": "body_root",
             "rule": {"rule_type": RULE_EXACT_HEADING,
                      "params": {"text": "故事正文"},
                      "examples": ["故事正文"], "confidence": 0.9}},
        ],
        "body_start": {"candidate_heading_id": "HDG_003"},
        "story_profile": {
            "protagonists": [{"surface_name": "白素贞", "quote": "白素贞推开窗。"}],
            "world_setting": ["临安"],
        },
    }
    caller = _fake_caller(response)
    result = discover_format(
        MARKDOWN_BOOK, "V1", caller=caller,
        canonical_text_hash="sha256:test", model_id="fake",
        generation_config={"temperature": 0.2},
        allowed_node_types=frozenset(NODE_TYPES),
        known_special_keywords=KNOWN_SPECIAL_KEYWORDS,
    )
    profile = result.profile
    assert profile.source_version_id == "V1"
    assert profile.cache_key
    assert profile.body_start == {"candidate_heading_id": "HDG_003"}
    assert any(r.node_type == "act" for r in profile.usable_rules())
    # 故事画像的证据坐标由程序定位，ID 由程序生成
    story = result.story_profile
    assert story is not None
    assert story.evidence and story.evidence[0].evidence_id.startswith("EVQ_")
    assert story.evidence[0].status == "resolved"
    assert story.provides_unit_context is False


def test_discovery_profile_is_serializable_and_reloadable():
    caller = _fake_caller({"heading_type_assignments": []})
    result = discover_format(MARKDOWN_BOOK, "V1", caller=caller,
                              canonical_text_hash="sha256:test",
                              allowed_node_types=frozenset(NODE_TYPES))
    payload = result.profile.to_dict()
    text = json.dumps(payload, ensure_ascii=False)
    assert json.loads(text)["profile_id"] == result.profile.profile_id
    restored = DocumentFormatProfile.from_dict(json.loads(text))
    assert restored.profile_id == result.profile.profile_id
    assert restored.cache_key == result.profile.cache_key


def test_discovery_rejects_unknown_node_type_from_model():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    parsed = parse_discovery_response({
        "heading_type_assignments": [
            {"candidate_heading_id": "HDG_004", "proposed_type": "不存在的类型",
             "rule": {"rule_type": RULE_NUMBERED_HEADING,
                      "params": {"number_style": "chinese", "suffix": "幕"}}},
        ],
    }, scan, allowed_node_types=frozenset(NODE_TYPES))
    assert parsed.heading_specs == ()


# ---------------------------------------------------------------- E Parser 接入

def _profile_for_markdown_book(scan):
    specs = [
        {"node_type": NODE_DOCUMENT, "rule_type": RULE_MARKDOWN_HEADING,
         "params": {"markdown_level": 1}, "examples": ["《测试书》"]},
        {"node_type": NODE_CHARACTER_REF, "rule_type": RULE_EXACT_HEADING,
         "params": {"text": "出场人物"}, "examples": ["出场人物"]},
        {"node_type": NODE_BODY_ROOT, "rule_type": RULE_EXACT_HEADING,
         "params": {"text": "故事正文"}, "examples": ["故事正文"]},
        {"node_type": NODE_ACT, "rule_type": RULE_NUMBERED_HEADING,
         "params": {"number_style": "chinese", "prefix": "第", "suffix": "幕"},
         "examples": ["第一幕：早晨"]},
        {"node_type": "appendix", "rule_type": RULE_EXACT_HEADING,
         "params": {"text": "附录"}, "examples": ["附录"]},
    ]
    rules = compile_rules(specs, candidates=scan.headings,
                          total_lines=len(MARKDOWN_BOOK.split("\n")))
    return DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_TEST", source_version_id="V1",
        canonical_text_hash="sha256:test",
        hierarchy=("document", "character_reference", "body_root", "act", "appendix"),
        heading_rules=rules.compiled,
        special_sections=(),
        uncertain_patterns=(),
    )


def test_profile_driven_parse_is_used_when_profile_has_usable_rules():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    profile = _profile_for_markdown_book(scan)
    structure = build_structure(MARKDOWN_BOOK, "V1", format_profile=profile)
    assert structure.parser_version == PROFILE_PARSER_VERSION
    types = [n.node_type for n in structure.nodes]
    assert NODE_ACT in types
    assert types.count(NODE_ACT) == 2


def test_fallback_to_structure_v2_when_profile_has_no_usable_rules():
    empty = DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_EMPTY", source_version_id="V1",
        canonical_text_hash="sha256:test")
    structure = build_structure(MARKDOWN_BOOK, "V1", format_profile=empty)
    assert structure.parser_version == PARSER_VERSION


def test_default_parse_is_unchanged_without_profile():
    structure = build_structure(MARKDOWN_BOOK, "V1")
    assert structure.parser_version == PARSER_VERSION
    assert [n.node_type for n in structure.nodes] == [
        NODE_DOCUMENT, NODE_CHARACTER_REF, NODE_BODY_ROOT, NODE_ACT, NODE_ACT,
        "appendix",
    ]


def test_profile_parse_keeps_front_matter_out_of_body_root():
    """人物表必须挂在正文根外面，不能混进正文。"""
    scan = scan_document(MARKDOWN_BOOK, "V1")
    profile = _profile_for_markdown_book(scan)
    structure = build_structure(MARKDOWN_BOOK, "V1", format_profile=profile)
    body = next(n for n in structure.nodes if n.node_type == NODE_BODY_ROOT)
    acts = [n for n in structure.nodes if n.node_type == NODE_ACT]
    assert acts and all(a.parent_id == body.node_id for a in acts)
    ref = next(n for n in structure.nodes if n.node_type == NODE_CHARACTER_REF)
    assert ref.node_id != body.node_id


@pytest.mark.skipif(not REAL_BOOK.is_file(), reason="真实样本不在仓库里")
def test_real_book_profile_parse_matches_fallback_structure():
    """真实《原神穿越》：Profile 驱动解析与 structure-v2 兜底结果一致。"""
    text = REAL_BOOK.read_text(encoding="utf-8")
    scan = scan_document(text, "V1")
    specs = [
        {"node_type": NODE_DOCUMENT, "rule_type": RULE_MARKDOWN_HEADING,
         "params": {"markdown_level": 1}, "examples": ["《和五位姐姐的悠闲一天》"]},
        {"node_type": NODE_CHARACTER_REF, "rule_type": RULE_EXACT_HEADING,
         "params": {"text": "出场人物"}, "examples": ["出场人物"]},
        {"node_type": NODE_BODY_ROOT, "rule_type": RULE_EXACT_HEADING,
         "params": {"text": "故事正文"}, "examples": ["故事正文"]},
        {"node_type": NODE_ACT, "rule_type": RULE_NUMBERED_HEADING,
         "params": {"number_style": "chinese", "prefix": "第", "suffix": "幕"},
         "examples": ["第一幕：早晨，谁来叫你起床？"]},
    ]
    rules = compile_rules(specs, candidates=scan.headings,
                          total_lines=len(text.split("\n")))
    profile = DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_REAL", source_version_id="V1",
        canonical_text_hash="sha256:real",
        hierarchy=("document", "character_reference", "body_root", "act"),
        heading_rules=rules.compiled,
    )
    st_profile = build_structure(text, "V1", format_profile=profile)
    st_fallback = build_structure(text, "V1")
    assert st_profile.parser_version == PROFILE_PARSER_VERSION
    assert [n.node_type for n in st_profile.nodes] == \
        [n.node_type for n in st_fallback.nodes][:len(st_profile.nodes)]
    assert st_profile.nodes[0].node_type == NODE_DOCUMENT
    assert st_fallback.chapters == []          # 幕不是章（两条路径一致）


# --------------------------------------------- E2 层级由 Profile 驱动（原 F-11）

def test_discovered_profile_drives_hierarchy_instead_of_builtin_rules():
    """F-11（已修）：层级由格式侦察产出的 Profile 决定，而不是内置正则。

    内置规则把 ``## 卷一`` 判成 section、``### 第一章`` 判成 chapter（act/chapter
    靠编号词，卷要 ``第N卷`` 才认）；Profile 说"卷N 是 volume"，解析就按它来。
    """
    text = normalize_text("## 卷一 风起\n\n### 第一章 起\n\n正文。\n")
    scan = scan_document(text, "V1")
    specs = [
        # 「卷一」是词在前、编号在后 → prefix="卷"、不带 suffix
        {"node_type": NODE_VOLUME, "rule_type": RULE_NUMBERED_HEADING,
         "params": {"number_style": "chinese", "prefix": "卷", "suffix": ""},
         "examples": ["卷一 风起"]},
        {"node_type": NODE_CHAPTER, "rule_type": RULE_NUMBERED_HEADING,
         "params": {"number_style": "chinese", "suffix": "章"},
         "examples": ["第一章 起"]},
    ]
    rules = compile_rules(specs, candidates=scan.headings,
                          total_lines=len(text.split("\n")))
    profile = DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_F11", source_version_id="V1",
        canonical_text_hash="sha256:x", hierarchy=("volume", "chapter"),
        heading_rules=rules.compiled)
    structure = build_structure(text, "NVL_t", format_profile=profile)
    assert structure.parser_version == PROFILE_PARSER_VERSION
    assert [n.node_type for n in structure.nodes] == [NODE_VOLUME, NODE_CHAPTER]
    assert structure.nodes[1].parent_id == structure.nodes[0].node_id


def test_free_regex_profile_is_never_executed():
    """模型直接给 ``pattern`` 正则的裸字典（旧契约写法）**不会被执行**。

    实现比旧契约更严：模型只能选受限 rule_type，匹配器由程序模板生成。
    裸字典没有 ``usable_rules`` → 当作没有可用规则 → 退回 structure-v2，
    且 ``parser_version`` 如实标记为兜底（不冒充用了 Profile）。
    """
    text = normalize_text("## 卷一 风起\n\n### 第一章 起\n\n正文。\n")
    structure = build_structure(text, "NVL_t", format_profile={
        "heading_rules": [
            {"node_type": "volume", "pattern": r"^##\s*卷"},
            {"node_type": "chapter", "pattern": r"^###\s*第"},
        ],
    })
    assert structure.parser_version == PARSER_VERSION
    assert structure.nodes[0].node_type == NODE_SECTION      # 内置规则：## 卷一


# --------------------------------------------- E3 场景分隔符进结构树（原 F-13）

SCENE_BOOK = (
    "## 第一章 雨夜\n\n"
    "　　白素贞推开窗。\n\n"
    "***\n\n"
    "　　雨更大了。\n\n"
    "***\n\n"
    "***\n\n"                # 连续分隔符只算一个
    "　　她关上了窗。\n\n"
    "## 第二章 断桥\n\n"
    "　　雪很厚。\n"
)


def _scene_profile(text, *, where="heading_rules"):
    scan = scan_document(text, "V1")
    specs = [
        {"node_type": NODE_CHAPTER, "rule_type": RULE_NUMBERED_HEADING,
         "params": {"number_style": "chinese", "suffix": "章"},
         "examples": ["第一章 雨夜"]},
        {"node_type": NODE_SCENE, "rule_type": RULE_SCENE_SEPARATOR,
         "params": {"marker": "***"}, "examples": ["***"]},
    ]
    rules = compile_rules(specs, candidates=scan.headings,
                          total_lines=len(text.split("\n")))
    sep = tuple(r for r in rules.compiled if r.rule_type == RULE_SCENE_SEPARATOR)
    head = tuple(r for r in rules.compiled if r.rule_type != RULE_SCENE_SEPARATOR)
    assert len(sep) == 1 and len(head) == 1
    return DocumentFormatProfile(
        profile_id="FORMAT_PROFILE_SCENE", source_version_id="V1",
        canonical_text_hash="sha256:x",
        hierarchy=("chapter", "scene"),
        heading_rules=head + sep if where == "heading_rules" else head,
        special_sections=() if where == "heading_rules" else sep)


@pytest.mark.parametrize("where", ["heading_rules", "special_sections"])
def test_scene_separator_rule_becomes_structure_node(where):
    """分隔符规则放在 heading_rules 或 special_sections 都能驱动出 scene 节点。"""
    structure = build_structure(SCENE_BOOK, "V1",
                                format_profile=_scene_profile(SCENE_BOOK, where=where))
    assert structure.parser_version == PROFILE_PARSER_VERSION
    assert [n.node_type for n in structure.nodes] == [
        NODE_CHAPTER, NODE_SCENE, NODE_SCENE, NODE_CHAPTER]


def test_scene_nests_under_its_chapter_and_ranges_tile_the_text():
    structure = build_structure(SCENE_BOOK, "V1",
                                format_profile=_scene_profile(SCENE_BOOK))
    chapter, s1, s2, chapter2 = structure.nodes
    assert s1.parent_id == chapter.node_id and s2.parent_id == chapter.node_id
    assert s1.level == chapter.level + 1
    # 章的区间在第一个分隔符处截止：章自己的正文不含分隔符
    assert chapter.end_offset == SCENE_BOOK.index("***")
    assert "***" not in SCENE_BOOK[chapter.start_offset:chapter.end_offset]
    # 区间首尾相接、完整覆盖原文
    ordered = [chapter, s1, s2, chapter2]
    assert ordered[0].start_offset == 0 and ordered[-1].end_offset == len(SCENE_BOOK)
    for a, b in zip(ordered, ordered[1:]):
        assert a.end_offset == b.start_offset
    assert chapter2.parent_id is None           # 场景不改变章的父子关系


def test_scene_nodes_keep_verbatim_paragraphs_and_mark_separator_line():
    structure = build_structure(SCENE_BOOK, "V1",
                                format_profile=_scene_profile(SCENE_BOOK))
    for p in structure.paragraphs:
        assert SCENE_BOOK[p.start_offset:p.end_offset] == p.text
    scene = structure.nodes[1]
    first = structure.paragraph_by_id(scene.paragraph_ids[0])
    assert first.is_heading and first.text == "***"      # 分隔符行单独标记，不混进正文
    assert first.heading_level is None


def test_default_parser_is_unchanged_by_separator_lines():
    """没有 Profile（或 Profile 没有可用规则）时，``***`` 不产生节点——兜底行为不变。"""
    structure = build_structure(SCENE_BOOK, "V1")
    assert structure.parser_version == PARSER_VERSION
    assert [n.node_type for n in structure.nodes] == [NODE_CHAPTER, NODE_CHAPTER]


def test_uncertain_separator_rule_is_not_used_for_parsing():
    """分隔符规则没通过编译（在别的文本上零命中 → uncertain）→ 不参与解析。"""
    other = scan_document(MARKDOWN_BOOK, "V1")           # MARKDOWN_BOOK 里没有 ***
    specs = [{"node_type": NODE_SCENE, "rule_type": RULE_SCENE_SEPARATOR,
              "params": {"marker": "***"}, "examples": ["***"]}]
    rules = compile_rules(specs, candidates=other.headings)
    assert rules.compiled == () and len(rules.uncertain) == 1
    profile = DocumentFormatProfile(
        profile_id="P", source_version_id="V1", canonical_text_hash="h",
        heading_rules=rules.uncertain)
    structure = build_structure(SCENE_BOOK, "V1", format_profile=profile)
    assert not any(n.node_type == NODE_SCENE for n in structure.nodes)


# ---------------------------------------------------------------- F 异常回灌

def test_structure_report_flags_unrecognized_heading():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    profile = _profile_for_markdown_book(scan)
    # 故意删掉"附录"规则 → 该标题行无人认领
    trimmed = DocumentFormatProfile(
        profile_id="P", source_version_id="V1", canonical_text_hash="h",
        hierarchy=profile.hierarchy,
        heading_rules=tuple(r for r in profile.heading_rules
                            if r.params.get("text") != "附录"),
    )
    structure = build_structure(MARKDOWN_BOOK, "V1", format_profile=trimmed)
    report = validate_structure(MARKDOWN_BOOK, structure, scan=scan)
    assert report.unrecognized_heading_lines
    # raw 保留 markdown 原文（"## **附录**"），断言语义包含而非精确等于
    assert any("附录" in u["raw"] for u in report.unrecognized_heading_lines)
    assert not report.ok


def test_feedback_regions_only_cover_anomalous_parts():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    profile = _profile_for_markdown_book(scan)
    trimmed = DocumentFormatProfile(
        profile_id="P", source_version_id="V1", canonical_text_hash="h",
        hierarchy=profile.hierarchy,
        heading_rules=tuple(r for r in profile.heading_rules
                            if r.params.get("text") != "附录"),
    )
    structure = build_structure(MARKDOWN_BOOK, "V1", format_profile=trimmed)
    report = validate_structure(MARKDOWN_BOOK, structure, scan=scan)
    regions = select_feedback_regions(report, max_regions=3)
    assert regions
    covered = sum(r.end_offset - r.start_offset for r in regions)
    assert covered < len(MARKDOWN_BOOK)     # 不等于全书


def test_refine_with_feedback_returns_new_profile_and_report():
    scan = scan_document(MARKDOWN_BOOK, "V1")
    profile = _profile_for_markdown_book(scan)
    trimmed = DocumentFormatProfile(
        profile_id="P", source_version_id="V1", canonical_text_hash="h",
        hierarchy=profile.hierarchy,
        heading_rules=tuple(r for r in profile.heading_rules
                            if r.params.get("text") != "附录"),
    )
    structure = build_structure(MARKDOWN_BOOK, "V1", format_profile=trimmed)
    report = validate_structure(MARKDOWN_BOOK, structure, scan=scan)

    caller = _fake_caller({
        "heading_type_assignments": [
            {"candidate_heading_id": "HDG_006", "proposed_type": "appendix",
             "rule": {"rule_type": RULE_EXACT_HEADING,
                      "params": {"text": "附录"},
                      "examples": ["附录"], "confidence": 0.9}},
        ],
    })
    new_profile, new_report, warnings = refine_with_feedback(
        MARKDOWN_BOOK, "V1", trimmed, report, caller=caller, scan=scan,
        canonical_text_hash="sha256:test", model_id="fake",
        allowed_node_types=frozenset(NODE_TYPES),
    )
    assert caller.prompts                     # 只送异常区域，不是全书
    assert "附录" in caller.prompts[0][1]
    assert new_profile.cache_key != trimmed.cache_key
    assert new_report.unrecognized_heading_lines == ()


# ---------------------------------------------------------------- H service 接入

def _write_book(tmp_path, text):
    book = tmp_path / "book.txt"
    book.write_text(text, encoding="utf-8", newline="")
    return book


def test_index_with_profile_publishes_profile_driven_structure(tmp_path):
    """首次索引就带 Profile：结构随版本发布，重新加载读到的仍是它，Profile 落盘并关联版本。"""
    book = _write_book(tmp_path, MARKDOWN_BOOK)
    profile = _profile_for_markdown_book(scan_document(MARKDOWN_BOOK, "V1"))
    store = NovelContextStore(tmp_path / "nc")
    indexed = index_novel(book, store=store, format_profile=profile)
    assert indexed.profile_applied
    assert store.load_structure(indexed.version_id).parser_version == PROFILE_PARSER_VERSION

    reloaded = load_indexed(book, store=store)
    assert reloaded.profile_applied
    assert [n.node_type for n in reloaded.structure.nodes] == \
        [n.node_type for n in indexed.structure.nodes]

    linked = store.load_format_profile_for(indexed.version_id)
    assert linked is not None and linked.profile_id == profile.profile_id
    assert linked.usable_rules()


def test_published_version_structure_is_not_replaced_by_a_profile(tmp_path):
    """版本已发布后才拿到 Profile：磁盘结构不动（否则已绑定的 Span 的 node_id 会失配），
    返回结果如实标记为兜底；要 Profile 驱动的结构只能走内存重解析。"""
    book = _write_book(tmp_path, MARKDOWN_BOOK)
    store = NovelContextStore(tmp_path / "nc")
    first = index_novel(book, store=store)              # 先按兜底规则发布
    assert not first.profile_applied

    profile = _profile_for_markdown_book(scan_document(MARKDOWN_BOOK, "V1"))
    again = index_novel(book, store=store, format_profile=profile)
    assert again.version_id == first.version_id
    assert again.structure.parser_version == PARSER_VERSION          # 不冒充用了 Profile
    assert store.load_structure(first.version_id).parser_version == PARSER_VERSION
    assert store.load_format_profile_for(first.version_id) is None

    reparsed = parse_with_profile(again, profile)
    assert reparsed.profile_applied
    assert reparsed.version_id == first.version_id
    assert reparsed.canonical_text == again.canonical_text            # 坐标系没变
    assert store.load_structure(first.version_id).parser_version == PARSER_VERSION


# --------------------------------- I 解析器回归（都是五种格式评测时在真样本上暴露的）

def _profile(text: str, specs, *, where="heading_rules", **extra) -> DocumentFormatProfile:
    scan = scan_document(text, "V1")
    rules = compile_rules(specs, candidates=scan.headings, total_lines=len(text.split("\n")))
    return DocumentFormatProfile(
        profile_id="P", source_version_id="V1", canonical_text_hash="sha256:x",
        heading_rules=rules.compiled if where == "heading_rules" else (),
        special_sections=rules.compiled if where == "special_sections" else (), **extra)


def _typed_rules(text: str, specs) -> list:
    """编译后仍有问题的规则直接让测试失败——这里测的是解析器，不是编译器。"""
    scan = scan_document(text, "V1")
    rules = compile_rules(specs, candidates=scan.headings, total_lines=len(text.split("\n")))
    assert not rules.uncertain and not rules.rejected, [r.reason for r in rules.uncertain]
    assert all(r.status == STATUS_COMPILED for r in rules.compiled)
    return list(rules.compiled)


def test_toc_entries_with_page_numbers_are_not_headings():
    """「第一章 启程 …… 1」是目录的一行。不排除的话，一本书的目录会变成一串空壳"章"。"""
    text = normalize_text("第一章 启程\n\n　　正文。\n\n目录\n\n第一章 启程 …… 1\n\n"
                          "第三章 山道 …… 9\n\n第三章 山道\n\n　　山道很陡。\n")
    structure = build_structure(text, "V1")
    assert [n.title for n in structure.nodes] == ["第一章 启程", "第三章 山道"]
    scan = scan_document(text, "V1")
    assert [h.title for h in scan.headings if h.title.startswith("第")] == [
        "第一章 启程", "第三章 山道"]


def test_non_narrative_node_never_swallows_the_chapters_after_it():
    """非 markdown 的书里「附录」的秩比章高——后面的章不能被它吞成子节点。"""
    text = normalize_text(
        "楔子 雾起\n\n　　开篇。\n\n第一章 入城\n\n　　正文一。\n\n"
        "附录\n\n　　设定。\n\n番外 灯会\n\n　　后来。\n")
    profile = DocumentFormatProfile(
        profile_id="P", source_version_id="V1", canonical_text_hash="sha256:x",
        hierarchy=("prologue", "chapter", "appendix", "extra"),
        heading_rules=tuple(_typed_rules(text, [
            {"node_type": "prologue", "rule_type": RULE_KNOWN_SPECIAL_SECTION,
             "params": {"keyword": "楔子"}, "examples": ["楔子 雾起"]},
            {"node_type": "chapter", "rule_type": RULE_NUMBERED_HEADING,
             "params": {"number_style": "chinese", "suffix": "章"}, "examples": ["第一章 入城"]},
            {"node_type": "appendix", "rule_type": RULE_KNOWN_SPECIAL_SECTION,
             "params": {"keyword": "附录"}, "examples": ["附录"]},
            {"node_type": "extra", "rule_type": RULE_KNOWN_SPECIAL_SECTION,
             "params": {"keyword": "番外"}, "examples": ["番外 灯会"]},
        ])))
    structure = build_structure(text, "V1", format_profile=profile)
    assert [n.node_type for n in structure.nodes] == [
        "prologue", "chapter", "appendix", "extra"]
    # 楔子 / 章 / 番外是兄弟；扁平的 hierarchy 列表不会把它们套成父子
    assert [n.parent_id for n in structure.nodes] == [None, None, None, None]
    manifest = build_analysis_units(structure, text)
    assert [u.unit_type for u in manifest.units] == ["prologue", "chapter", "extra"]
    assert [(x["node_type"], x["reason"]) for x in manifest.uncovered] == [
        ("appendix", "non_narrative_type")]


def test_body_start_is_only_an_anchor_and_does_not_override_the_type():
    """把正文起点标在「第一卷」上，这一卷仍然是 volume，不能被改成 body_root。"""
    text = normalize_text("第一卷 风起\n\n第一章 起\n\n　　正文。\n")
    volume = next(h for h in scan_document(text, "V1").headings if "第一卷" in h.title)
    profile = DocumentFormatProfile(
        profile_id="P", source_version_id="V1", canonical_text_hash="sha256:x",
        heading_rules=tuple(_typed_rules(text, [
            {"node_type": NODE_VOLUME, "rule_type": RULE_NUMBERED_HEADING,
             "params": {"number_style": "chinese", "suffix": "卷"}, "examples": ["第一卷 风起"]},
            {"node_type": NODE_CHAPTER, "rule_type": RULE_NUMBERED_HEADING,
             "params": {"number_style": "chinese", "suffix": "章"}, "examples": ["第一章 起"]},
        ])),
        body_start={"candidate_heading_id": volume.candidate_heading_id})
    structure = build_structure(text, "V1", format_profile=profile)
    assert [n.node_type for n in structure.nodes] == [NODE_VOLUME, NODE_CHAPTER]
    assert structure.nodes[1].parent_id == structure.nodes[0].node_id


def test_profile_with_only_a_separator_rule_still_drives_the_parse():
    """无标题小说的 Profile 里可能只有一条分隔符规则——不能因此把整份 Profile 无视掉。
    第一个分隔符之前的开篇同样是正文。"""
    text = normalize_text("　　开篇第一段。\n\n　　开篇第二段。\n\n***\n\n　　第二个场景。\n\n"
                          "***\n\n　　第三个场景。\n")
    profile = _profile(text, [{"node_type": NODE_SCENE, "rule_type": RULE_SCENE_SEPARATOR,
                               "params": {"marker": "***"}, "examples": ["***"]}],
                       where="special_sections")
    assert profile.usable_rules() == ()                    # 没有任何标题规则
    structure = build_structure(text, "V1", format_profile=profile)
    assert structure.parser_version == PROFILE_PARSER_VERSION
    assert [n.node_type for n in structure.nodes] == [NODE_DOCUMENT, NODE_SCENE, NODE_SCENE]
    manifest = build_analysis_units(structure, text)
    assert [(u.unit_id, u.unit_type) for u in manifest.units] == [
        ("UNIT_SYNTHETIC_001", "synthetic"), ("UNIT_SCENE_001", "scene"),
        ("UNIT_SCENE_002", "scene")]
    assert manifest.uncovered == () and not manifest.synthetic


def test_text_before_the_first_scene_separator_joins_that_scene():
    """章下、第一个分隔符之前的那几句是正文：太短不值得单独成单元时并入第一个场景，
    而不是被当成"容器前导"丢掉。"""
    text = normalize_text("## 第一章 雨夜\n\n　　很短的开头。\n\n***\n\n　　雨更大了。\n")
    profile = _profile(text, [
        {"node_type": NODE_CHAPTER, "rule_type": RULE_MARKDOWN_HEADING,
         "params": {"markdown_level": 2}, "examples": ["第一章 雨夜"]},
        {"node_type": NODE_SCENE, "rule_type": RULE_SCENE_SEPARATOR,
         "params": {"marker": "***"}, "examples": ["***"]},
    ])
    manifest = build_analysis_units(build_structure(text, "V1", format_profile=profile), text)
    assert [(u.unit_id, u.title) for u in manifest.units] == [
        ("UNIT_SCENE_001", "第一章 雨夜（场景）")]
    unit = manifest.units[0]
    assert text[unit.start_offset:unit.end_offset].strip().startswith("## 第一章")
    assert "很短的开头" in unit.text(text) and "雨更大了" in unit.text(text)
    assert manifest.uncovered == ()


def test_long_lead_in_stays_its_own_unit_and_the_scene_stays_a_scene():
    text = normalize_text(
        "## 第一章 雨夜\n\n　　" + "夜" * 260 + "。\n\n***\n\n　　雨更大了。\n")
    profile = _profile(text, [
        {"node_type": NODE_CHAPTER, "rule_type": RULE_MARKDOWN_HEADING,
         "params": {"markdown_level": 2}, "examples": ["第一章 雨夜"]},
        {"node_type": NODE_SCENE, "rule_type": RULE_SCENE_SEPARATOR,
         "params": {"marker": "***"}, "examples": ["***"]},
    ])
    manifest = build_analysis_units(build_structure(text, "V1", format_profile=profile), text)
    assert [(u.unit_id, u.unit_type) for u in manifest.units] == [
        ("UNIT_CHAPTER_001", "chapter"), ("UNIT_SCENE_001", "scene")]


# --------------------------------- J 五种格式 × 7 项指标（原 F-14）

def test_benchmark_profile_path_scores_full_marks_on_five_formats():
    """Profile 驱动 + 正确的格式判断：七项指标全部满分。"""
    results = run_benchmark()
    summary = summarize(results)
    profile = summary["by_path"]["profile"]
    assert profile["parser_version"] == PROFILE_PARSER_VERSION
    assert set(profile["metrics"]) == {
        "heading_precision", "heading_recall", "non_body_excluded", "hierarchy",
        "body_start", "paragraph_readback", "uncertainty_preserved", "model_parse_consistency"}
    assert all(value == 1.0 for value in profile["metrics"].values()), profile["metrics"]
    assert profile["dropped_chars"] == 0                         # 没有任何正文被静默丢弃
    for r in results:
        if r.path == "profile":
            assert r.facts["scene_nodes"] == r.facts["separators_expected"], r.sample_id
            assert r.facts["judgment_unrealized"] == []      # 每条判断都落实成了对应类型的节点


def test_benchmark_fixed_rules_expose_the_gap_the_profile_closes():
    """固定规则的短板是真实的：认不出非 markdown 的附录、也认不出夹在正文里的目录。
    正是这两处让 P0-1E 的格式侦察有存在的必要。"""
    summary = summarize(run_benchmark())
    fixed = summary["by_path"]["fixed"]
    assert fixed["parser_version"] == PARSER_VERSION
    assert fixed["metrics"]["non_body_excluded"] == 0.7
    for name in ("heading_precision", "heading_recall", "hierarchy", "body_start",
                 "paragraph_readback", "uncertainty_preserved"):
        assert fixed["metrics"][name] == 1.0, name
    assert fixed["dropped_chars"] == 0


def test_benchmark_reports_blind_spots_instead_of_hiding_them():
    """「弟五章」是错别字标题：扫描器根本不把它报成候选，后面的流程再准也看不见。
    不计入召回，但必须被点名上报。"""
    results = run_benchmark(["irregular"])
    for r in results:
        assert r.metrics["heading_recall"] == 1.0        # 盲区之外的真标题全部认出
        assert r.facts["blind_spots"] == ["弟五章 迷路"]
    assert summarize(results)["by_path"]["profile"]["blind_spots"] == ["弟五章 迷路"]


def test_benchmark_metrics_have_teeth():
    """指标不是摆设——但要分清每项指标量的是什么。"""
    sample = SAMPLES_BY_ID["mixed"]

    # 情形一：模型的判断本身错了（把附录说成章），程序忠实地执行了它。
    # "一致性"不该变（程序没有擅自偏离模型），变的是"非正文排除率"。
    wrong = replace(sample, judgment=tuple(
        ("附录", "chapter", rule) if title == "附录" else (title, kind, rule)
        for title, kind, rule in sample.judgment))
    good = evaluate(sample, path=PATH_PROFILE)
    bad = evaluate(wrong, path=PATH_PROFILE)
    assert good.metrics["model_parse_consistency"] == 1.0
    assert bad.metrics["model_parse_consistency"] == 1.0      # 忠实执行了一个错误的判断
    assert bad.facts["non_body_misrecognized"] == ["附录"]
    assert bad.metrics["non_body_excluded"] < 1.0

    # 情形二：模型给的规则通不过编译（示例与规则对不上）→ 规则不执行。
    # 这时程序解析与模型判断不一致，一致性必须掉下来；而没通过的规则被如实上报。
    uncompilable = replace(sample, judgment=tuple(
        ("楔子 雾起", "prologue", {"rule_type": "exact_heading",
                                  "params": {"text": "楔子 雾起"}, "examples": ["序章"]})
        if title == "楔子 雾起" else (title, kind, rule)
        for title, kind, rule in sample.judgment))
    shaky = evaluate(uncompilable, path=PATH_PROFILE)
    assert shaky.metrics["model_parse_consistency"] < 1.0
    assert shaky.metrics["uncertainty_preserved"] == 1.0      # uncertain 规则进了 uncertain_patterns
    assert shaky.facts["uncertain_rules"] == 1


# --------------------------------- K 真实 LLM 通道（opt-in，原 F-15）

@pytest.mark.llm
@pytest.mark.skipif(not os.environ.get("NCE_LLM_PROVIDER"),
                    reason="默认不跑真实模型。跑法：NCE_LLM_PROVIDER=<档案ID> pytest -m llm …")
def test_real_llm_format_discovery():
    """真实模型的格式发现。这里只断言"模型必须做到的底线"：

    - 真实《原神穿越》的五幕各成一个 act 节点（审计 F-04：幕不是章，也不是书名 / 人物表）；
    - 「出场人物」不得被判成剧情类节点。
    模型给出的规则可能五花八门，但**程序的解析结果**必须与书相符。
    """
    if not REAL_BOOK.is_file():
        pytest.skip("真实样本不在仓库里")
    from config import settings
    from llm.client import complete_json

    provider = settings.get_provider(os.environ["NCE_LLM_PROVIDER"])
    assert provider is not None, "NCE_LLM_PROVIDER 指向的档案不存在"
    text = normalize_text(REAL_BOOK.read_text(encoding="utf-8"))
    discovery = discover_format(
        text, "V1", caller=lambda system, user: complete_json(provider, system, user),
        canonical_text_hash="sha256:real", model_id=f"{provider.get('id')}/{provider.get('model')}",
        allowed_node_types=frozenset(NODE_TYPES), known_special_keywords=KNOWN_SPECIAL_KEYWORDS)
    structure = build_structure(text, "V1", format_profile=discovery.profile)
    assert structure.parser_version == PROFILE_PARSER_VERSION
    acts = [n for n in structure.nodes if n.node_type == NODE_ACT]
    assert len(acts) == 5 and all("幕" in n.title for n in acts)
    assert not any("出场人物" in n.title and n.node_type in (NODE_ACT, NODE_CHAPTER)
                   for n in structure.nodes)
