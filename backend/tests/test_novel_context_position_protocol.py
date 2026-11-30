# -*- coding: utf-8 -*-
"""P0 位置协议补测（P0 审计 §B）。

三种位置概念必须清楚区分，测试即文档：
- **Code Point**：Python ``str`` 索引口径，本仓库的唯一坐标系
- **UTF-16 Code Unit**：JS ``String.slice`` 口径，补充平面字符占 2 个 unit
- **UTF-8 字节**：文件字节口径，中文 3 字节 / emoji 4 字节

补测覆盖：emoji 与补充平面字符、UTF-16 代理对、组合字符、中英混排、
CRLF/LF、BOM、重复原文片段、前后锚点同时重复、原文删除、部分修改、
超长段落、空章节、无标题正文。
"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from novel_context import (  # noqa: E402
    build_structure,
    build_version,
    from_utf16_offsets,
    make_span,
    normalize_text,
    relocate_span,
    to_utf16_offsets,
    verify_span,
)


def _span_on(text: str, needle: str, node_id: str = "CH001"):
    start = text.index(needle)
    return make_span(text, start, start + len(needle),
                     node_id=node_id, source_version_id="NVL_test")


# ---------------------------------------------------------------- 三种坐标

def test_three_coordinate_systems_are_distinct():
    """一个 emoji 在三种口径下坐标各不相同——混用必然取错位置。"""
    text = "中😀文"
    cp = text.index("文")                       # code point: 2
    u16 = to_utf16_offsets(text, cp, cp)[0]     # UTF-16 unit: 3（emoji 占 2）
    byte = len(text[:cp].encode("utf-8"))       # UTF-8 字节: 7（中 3 + emoji 4）
    assert (cp, u16, byte) == (2, 3, 7)
    assert text[cp] == "文"                     # code point 口径正确
    assert text.encode("utf-8")[byte:byte + 3] == "文".encode("utf-8")


def test_utf16_roundtrip_never_splits_surrogate_pair():
    text = "a😀b🎬c"
    for cp in range(len(text) + 1):
        u16 = to_utf16_offsets(text, cp, cp)[0]
        back = from_utf16_offsets(text, u16, u16)[0]
        assert back == cp
    # 起点落在代理对中间时，必须吸附到完整字符边界，不能切出半个码点
    u16_b = to_utf16_offsets(text, text.index("b"), text.index("b"))[0]
    cp_start, cp_end = from_utf16_offsets(text, u16_b - 1, u16_b)
    assert text[cp_start:cp_end] == "😀"          # 吸附到完整 emoji
    assert not 0xD800 <= ord(text[cp_start]) <= 0xDFFF   # 不是孤立代理项


def test_byte_slice_of_emoji_is_not_valid_text():
    """按字节切 emoji 会切出非法字节——说明字节口径不能用于定位。"""
    raw = "😀".encode("utf-8")
    with pytest.raises(UnicodeDecodeError):
        raw[:2].decode("utf-8")


# ---------------------------------------------------------------- 特殊字符

def test_emoji_in_paragraph_offsets():
    text = normalize_text("第一段😀表情。\n\n第二段普通。\n")
    structure = build_structure(text, "NVL_t")
    for p in structure.paragraphs:
        assert text[p.start_offset:p.end_offset] == p.text
    assert any("😀" in p.text for p in structure.paragraphs)


def test_combining_marks_are_normalized_and_offsets_follow_normalized_text():
    """组合字符（NFC 会合并）——偏移必须落在规范化后的坐标系。"""
    raw = "cafe\u0301 时间\n\n第二段。\n"
    norm = normalize_text(raw)
    assert norm != raw
    assert len(norm) == len(raw) - 1     # e + U+0301 合并为 é
    structure = build_structure(norm, "NVL_t")
    for p in structure.paragraphs:
        assert norm[p.start_offset:p.end_offset] == p.text


def test_mixed_chinese_english_paragraph_offsets():
    text = normalize_text("他说 Hello World，然后走开了。\n\nSecond paragraph here.\n")
    structure = build_structure(text, "NVL_t")
    for p in structure.paragraphs:
        assert text[p.start_offset:p.end_offset] == p.text


def test_crlf_and_lf_yield_identical_structure():
    lf = "第一章 起\n\n正文一句。\n\n正文二句。\n"
    crlf = lf.replace("\n", "\r\n")
    s_lf = build_structure(normalize_text(lf), "NVL_t")
    s_crlf = build_structure(normalize_text(crlf), "NVL_t")
    assert [p.start_offset for p in s_lf.paragraphs] == [p.start_offset for p in s_crlf.paragraphs]
    assert [p.paragraph_id for p in s_lf.paragraphs] == [p.paragraph_id for p in s_crlf.paragraphs]


def test_bom_does_not_shift_offsets():
    raw = "﻿第一章 起\n\n正文一句。\n"
    norm = normalize_text(raw)
    assert not norm.startswith("﻿")
    structure = build_structure(norm, "NVL_t")
    assert structure.paragraphs[0].start_offset == 0


# ---------------------------------------------------------------- 结构边界

def test_chapter_heading_line_is_marked_and_separated():
    """标题行是独立标记的 heading 段落，正文段落从它后面开始（不再混算）。"""
    text = normalize_text("第一章 空\n\n第二章 有\n\n正文。\n")
    structure = build_structure(text, "NVL_t")
    heading = [p for p in structure.paragraphs if p.is_heading]
    assert [p.text for p in heading] == ["第一章 空", "第二章 有"]
    body = [p for p in structure.paragraphs if not p.is_heading]
    assert [p.text for p in body] == ["正文。"]
    for p in structure.paragraphs:
        assert text[p.start_offset:p.end_offset] == p.text


def test_untitled_body_is_one_node():
    text = normalize_text("没有任何标题的一段正文。\n")
    structure = build_structure(text, "NVL_t")
    assert len(structure.nodes) == 1
    node = structure.nodes[0]
    assert node.node_type == "document"
    assert node.start_offset == 0 and node.end_offset == len(text)


def test_very_long_paragraph_keeps_exact_offsets():
    body = "长" * 50000
    text = normalize_text(body + "。\n")
    structure = build_structure(text, "NVL_t")
    assert len(structure.paragraphs) == 1
    p = structure.paragraphs[0]
    assert text[p.start_offset:p.end_offset] == p.text
    assert p.end_offset - p.start_offset == len(body) + 1


def test_structure_total_length_matches_source():
    text = normalize_text("第一章 一\n\n甲。\n\n第二章 二\n\n乙。\n")
    version, source = build_version("N", text)
    structure = build_structure(source.canonical_text, version.version_id)
    assert version.char_count == len(source.canonical_text)
    assert structure.nodes[-1].end_offset == len(source.canonical_text)


# ---------------------------------------------------------------- 重复与重定位

def test_anchor_disambiguates_when_window_boundaries_differ():
    """两处引用文本相同、但锚点窗口边界不同 → 靠锚点消歧是正确行为。

    （真正无法消歧的情况见 test_both_anchors_duplicated_still_refuses_to_guess）
    """
    quote = "一模一样的话。"
    before = "前置背景内容甲乙丙丁戊己庚辛壬"
    after = "后置背景内容甲乙丙丁戊己庚辛壬"
    text = before + quote + after + "分隔。分隔。分隔。分隔。分隔。" + before + quote + after
    span = _span_on(text, quote)
    result = relocate_span("插入。" + text, span)
    assert result.status == "relocated"
    assert result.candidates == 2


def test_both_anchors_duplicated_still_refuses_to_guess():
    """前后锚点同时重复 → 不能靠锚点消歧 → 必须报 ambiguous。"""
    quote = "关键的一句台词。"
    unit = "同样的上下文甲乙丙丁戊己庚辛壬癸子丑寅卯"
    text = unit + quote + unit + "分隔文本甲乙丙丁戊己庚辛壬癸子丑寅卯" + unit + quote + unit
    span = _span_on(text, quote)
    result = relocate_span("插入。" + text, span)
    assert result.status == "ambiguous"


def test_relocation_after_deletion_is_not_found():
    text = normalize_text(SAMPLE_TEXT)
    span = _span_on(text, "白素贞推开窗")
    result = relocate_span("这里已经没有那句话了。", span)
    assert result.status == "not_found"
    assert result.start_offset is None


def test_relocation_after_partial_edit_is_drifted_not_wrong():
    """部分改写：锚点还在但内容变了 → 报 drifted，不给错误坐标。"""
    text = normalize_text(SAMPLE_TEXT)
    span = _span_on(text, "白素贞推开窗")
    edited = text.replace("白素贞推开窗", "白素贞回过头")
    result = relocate_span(edited, span)
    assert result.status == "drifted"
    assert result.start_offset is None


def test_verify_reports_mismatch_for_tampered_source():
    text = normalize_text(SAMPLE_TEXT)
    span = _span_on(text, "白素贞推开窗")
    tampered = text.replace("白素贞推开窗", "白素贞回过头")
    check = verify_span(tampered, span)
    assert not check.ok
    assert check.status == "SPAN_TEXT_MISMATCH"


SAMPLE_TEXT = (
    "第一章 雨夜\n\n"
    "　　白素贞推开窗，雨丝斜斜地飘进来。\n"
    "　　许仙抱着药箱站在门边。\n"
)
