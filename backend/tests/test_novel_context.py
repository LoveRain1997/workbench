# -*- coding: utf-8 -*-
"""Novel Context Engine 原文层测试（P0-1：版本身份 / 结构树 / 定位 / 存储）。

测试清单：
- A  文本三态与三指纹：raw / decoded / canonical 各司其职
- B  版本身份：完整 digest 作内部身份，短 ID 仅显示
- C  结构树：类型判定（章/幕/正文根/人物表/附录）、层级、真实书分类
- D  自然段：逐字回读不变式、标题与正文分离、全局唯一编号
- E  Span：创建 / 校验 / 版本错配 / 重绑 / 重定位
- F  存储：版本目录、原文快照、不可变 manifest、幂等、原子发布、并发
- G  服务：索引 / 复用 / 变更后重建
"""
import json
import sys
import threading
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from novel_context import (  # noqa: E402
    EvidenceSpan,
    NovelContextStore,
    build_structure,
    build_version,
    decode_source,
    make_span,
    normalize_text,
    rebind_span,
    relocate_span,
    verify_span,
)
from novel_context.service import index_novel, load_indexed  # noqa: E402

SAMPLE = (
    "《测试书》\n\n"
    "第一章 雨夜\n\n"
    "　　白素贞推开窗，雨丝斜斜地飘进来。\n"
    "　　许仙抱着药箱，站在门边不说话。\n\n"
    "　　“你回来了。”许仙说。\n\n"
    "第二章 断桥\n\n"
    "　　断桥上的雪很厚，脚步声被吞没了。\n"
    "　　水漫过了石阶。\n"
)


def _book(tmp_path: Path, text: str = SAMPLE, name: str = "book.txt") -> Path:
    d = tmp_path / "novel"
    d.mkdir(parents=True, exist_ok=True)
    book = d / name
    book.write_text(text, encoding="utf-8")
    return book


# ---------------------------------------------------------------- A 三态三指纹

def test_normalize_strips_bom_and_crlf():
    assert normalize_text("﻿你好\r\n世界") == "你好\n世界"


def test_normalization_version_is_declared():
    from novel_context.positions import NORMALIZATION_VERSION
    assert NORMALIZATION_VERSION.startswith("text-normalizer-v")


def test_three_hashes_differ_when_bom_added():
    plain = decode_source("正文".encode("utf-8"))
    with_bom = decode_source("﻿正文".encode("utf-8"))
    assert plain.raw_source_hash != with_bom.raw_source_hash
    assert plain.decoded_text_hash != with_bom.decoded_text_hash
    assert plain.canonical_text_hash == with_bom.canonical_text_hash


def test_three_hashes_differ_when_line_endings_change():
    lf = decode_source("第一行\n第二行".encode("utf-8"))
    crlf = decode_source("第一行\r\n第二行".encode("utf-8"))
    assert lf.raw_source_hash != crlf.raw_source_hash
    assert lf.decoded_text_hash != crlf.decoded_text_hash
    assert lf.canonical_text_hash == crlf.canonical_text_hash


def test_decoded_text_keeps_bom_but_canonical_drops_it():
    src = decode_source("﻿正文".encode("utf-8"))
    assert src.decoded_text.startswith("﻿")
    assert not src.canonical_text.startswith("﻿")


# ---------------------------------------------------------------- B 版本身份

def test_version_id_is_full_digest():
    version, _ = build_version("N", SAMPLE)
    assert len(version.version_id) == 64
    assert version.version_id == version.raw_source_hash.split(":")[1]


def test_display_id_is_short_prefix_only():
    version, _ = build_version("N", SAMPLE)
    assert version.display_id == f"NVL_{version.version_id[:12]}"
    assert len(version.display_id) == 16


def test_version_id_changes_when_bytes_change_only_by_line_endings():
    """只改换行也必须产生新版本——文件修改历史不能丢。"""
    v1, _ = build_version("N", SAMPLE)
    v2, _ = build_version("N", SAMPLE.replace("\n", "\r\n"))
    assert v1.version_id != v2.version_id
    # 但规范化正文相同 → 语义分析可复用
    assert v1.canonical_text_hash == v2.canonical_text_hash


def test_version_id_stable_for_same_bytes():
    v1, _ = build_version("N", SAMPLE)
    v2, _ = build_version("N", SAMPLE)
    assert v1.version_id == v2.version_id
    assert v1.raw_source_hash == v2.raw_source_hash


def test_version_char_count_is_code_points():
    v, src = build_version("N", "中文😀")
    assert v.char_count == len(src.canonical_text) == 3


def test_created_at_is_utc_iso8601():
    v, _ = build_version("N", SAMPLE)
    assert v.created_at.endswith("Z") and "T" in v.created_at


# ---------------------------------------------------------------- C 结构树

def test_structure_detects_chapter_nodes():
    structure = build_structure(normalize_text(SAMPLE), "NVL_t")
    titles = [n.title for n in structure.chapters]
    assert "第一章 雨夜" in titles
    assert "第二章 断桥" in titles
    assert len(structure.chapters) == 2


def test_structure_classifies_markdown_levels():
    text = normalize_text(
        "# 书名\n\n## 出场人物\n\n人物表。\n\n## 故事正文\n\n"
        "### 第一幕：早晨\n\n正文。\n\n## 附录\n\n说明。\n")
    structure = build_structure(text, "NVL_t")
    types = {n.node_type for n in structure.nodes}
    assert "document" in types
    assert "character_reference" in types
    assert "body_root" in types
    assert "act" in types
    assert "appendix" in types
    # 幕不是章
    assert structure.chapters == []


def test_node_hierarchy_is_nested():
    text = normalize_text("# 书名\n\n## 故事正文\n\n### 第一幕\n\n正文。\n")
    structure = build_structure(text, "NVL_t")
    doc = structure.nodes_of_type("document")[0]
    body = structure.nodes_of_type("body_root")[0]
    act = structure.nodes_of_type("act")[0]
    assert body.parent_id == doc.node_id
    assert act.parent_id == body.node_id


def test_nodes_partition_text_without_gap_or_overlap():
    text = normalize_text(SAMPLE)
    structure = build_structure(text, "NVL_t")
    nodes = structure.nodes
    assert nodes[0].start_offset == 0
    assert nodes[-1].end_offset == len(text)
    for prev, nxt in zip(nodes, nodes[1:]):
        assert prev.end_offset == nxt.start_offset


def test_untitled_body_is_one_document_node():
    text = normalize_text("只有一段没有标题的正文。")
    structure = build_structure(text, "NVL_t")
    assert len(structure.nodes) == 1
    assert structure.nodes[0].node_type == "document"
    assert structure.nodes[0].start_offset == 0
    assert structure.nodes[0].end_offset == len(text)


def test_real_book_classification():
    """真机：《原神穿越》是 markdown 小说——书名 / 人物表 / 正文根 / 五幕 / 附录。"""
    real = BACKEND.parent / "projects" / "原神穿越" / "book.txt"
    if not real.is_file():
        pytest.skip("仓库里没有该样本小说")
    result = index_novel(real, persist=False)
    s = result.structure
    types = [n.node_type for n in s.nodes]
    assert types.count("document") == 1
    assert types.count("character_reference") == 1
    assert types.count("body_root") == 1
    assert types.count("act") == 5
    assert s.chapters == [], "这本小说没有第N章，幕不是章"
    # 正文根是五幕的父节点
    body = s.nodes_of_type("body_root")[0]
    assert len(s.children_of(body.node_id)) == 5


# ---------------------------------------------------------------- D 自然段

def test_paragraph_offsets_read_back_verbatim():
    text = normalize_text(SAMPLE)
    structure = build_structure(text, "NVL_t")
    assert structure.paragraphs
    for p in structure.paragraphs:
        assert text[p.start_offset:p.end_offset] == p.text


def test_heading_paragraph_is_marked_and_not_duplicated():
    """标题行是独立标记的 heading 段落，不能同时又被算成正文段落。"""
    text = normalize_text("第一章 起\n\n正文一句。\n")
    structure = build_structure(text, "NVL_t")
    heading = structure.paragraphs[0]
    assert heading.is_heading is True
    assert heading.text == "第一章 起"
    body = [p for p in structure.paragraphs if not p.is_heading]
    assert len(body) == 1
    assert body[0].text == "正文一句。"


def test_paragraph_ids_are_globally_unique():
    text = normalize_text(SAMPLE)
    structure = build_structure(text, "NVL_t")
    ids = [p.paragraph_id for p in structure.paragraphs]
    assert len(ids) == len(set(ids))
    assert ids == sorted(ids)


def test_paragraph_text_excludes_indentation():
    text = normalize_text(SAMPLE)
    structure = build_structure(text, "NVL_t")
    for p in structure.paragraphs:
        assert not p.text.startswith(("　", " "))


# ---------------------------------------------------------------- E Span

def _span_on(text: str, needle: str, version_id: str = "NVL_test"):
    start = text.index(needle)
    return make_span(text, start, start + len(needle),
                     node_id="NODE_001", source_version_id=version_id)


def test_span_verifies_against_original():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗")
    check = verify_span(text, span, source_version_id="NVL_test")
    assert check.ok
    assert check.status == "verified"


def test_span_detection_fails_when_source_changed():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗")
    tampered = text.replace("白素贞推开窗", "白素贞关上窗")
    check = verify_span(tampered, span)
    assert not check.ok
    assert check.status == "SPAN_TEXT_MISMATCH"


def test_span_out_of_range_is_reported():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗")
    check = verify_span(text[:5], span)
    assert not check.ok
    assert check.status == "SPAN_OUT_OF_RANGE"


def test_verify_detects_source_version_mismatch():
    """版本错配必须被独立报出来，而不是伪装成内容不符。"""
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗", version_id="NVL_old")
    check = verify_span(text, span, source_version_id="NVL_new")
    assert not check.ok
    assert check.status == "SOURCE_VERSION_MISMATCH"


def test_rebind_span_keeps_coordinates_and_changes_version():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗", version_id="NVL_old")
    rebound = rebind_span(span, "NVL_new")
    assert rebound.source_version_id == "NVL_new"
    assert rebound.start_offset == span.start_offset
    assert rebound.quote_hash == span.quote_hash
    assert rebound.span_id != span.span_id


def test_relocate_after_insertion_shifts_offsets():
    text = normalize_text(SAMPLE)
    needle = "白素贞推开窗，雨丝斜斜地飘进来。"
    span = _span_on(text, needle)
    shifted = "新增的一段前文内容。\n" + text
    result = relocate_span(shifted, span, source_version_id="NVL_new")
    assert result.status == "relocated"
    assert shifted[result.start_offset:result.end_offset] == needle
    assert result.span.source_version_id == "NVL_new"


def test_relocate_without_target_version_refuses_to_fabricate_span():
    """没给目标版本就不产出 Span——禁止新坐标挂旧版本身份。"""
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗")
    result = relocate_span("新增。\n" + text, span)
    assert result.status == "relocated"
    assert result.span is None
    assert "未指定目标版本" in result.detail


def test_relocate_unchanged_when_text_untouched():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗")
    result = relocate_span(text, span)
    assert result.status == "unchanged"


def test_relocate_rebinds_when_target_version_given():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗", version_id="NVL_old")
    result = relocate_span(text, span, source_version_id="NVL_new")
    assert result.status == "unchanged"
    assert result.span.source_version_id == "NVL_new"


def test_relocate_disambiguates_duplicates_by_anchor():
    quote = "水漫过了石阶。"
    text = "甲处的前文内容。" + quote + "甲处后文。" + "zzz" + "乙处的前文内容。" + quote + "乙处后文。"
    span = _span_on(text, quote)
    moved = "插入的新前文。" + text
    result = relocate_span(moved, span, source_version_id="NVL_new")
    assert result.status == "relocated"
    assert moved[result.start_offset:result.end_offset] == quote
    assert result.start_offset < moved.index("乙处的前文内容。")


def test_relocate_reports_ambiguous_when_anchors_identical():
    quote = "重复出现的句子。"
    before = "同样的前后文。"
    after = "同样的后文内容甲乙丙丁戊己庚辛壬"
    text = before + quote + after + "分隔文本若干若干若干若干。" + before + quote + after
    span = _span_on(text, quote)
    result = relocate_span("插入。" + text, span, source_version_id="NVL_new")
    assert result.status == "ambiguous"
    assert result.candidates == 2


def test_relocate_reports_drifted_when_quote_rewritten():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗，雨丝斜斜地飘进来。")
    rewritten = text.replace("白素贞推开窗，雨丝斜斜地飘进来。", "白素贞关上了窗，雨丝斜斜地飘进来。")
    result = relocate_span(rewritten, span, source_version_id="NVL_new")
    assert result.status == "drifted"


def test_relocate_reports_not_found_when_gone():
    text = normalize_text(SAMPLE)
    span = _span_on(text, "白素贞推开窗，雨丝斜斜地飘进来。")
    result = relocate_span("完全不相干的新正文内容，与旧版毫无关系。", span, source_version_id="NVL_new")
    assert result.status == "not_found"


# ---------------------------------------------------------------- F 存储

def test_publish_creates_version_directory_with_snapshot(tmp_path):
    book = _book(tmp_path)
    result = index_novel(book)
    vdir = result.store.version_dir(result.version.version_id)
    assert vdir.is_dir()
    assert (vdir / "manifest.json").is_file()
    assert (vdir / "source.txt").is_file()
    assert (vdir / "source.raw").is_file()
    assert (vdir / "structure.json").is_file()


def test_old_version_source_still_readable_after_edit(tmp_path):
    """F-01：改了 book.txt，旧版本的原文仍然可读可核验。"""
    book = _book(tmp_path)
    raw_on_disk = book.read_bytes()          # Windows 上 write_text 会写成 CRLF，按实际字节比对
    first = index_novel(book)
    old_text = first.store.read_source(first.version.version_id)
    assert old_text == normalize_text(SAMPLE)

    book.write_text(SAMPLE + "用户新增的一段。\n", encoding="utf-8")
    second = index_novel(book)
    assert second.version.version_id != first.version.version_id
    # 旧版本原文仍在
    assert first.store.read_source(first.version.version_id) == normalize_text(SAMPLE)
    assert first.store.read_raw(first.version.version_id) == raw_on_disk


def test_manifest_is_immutable_across_reindex(tmp_path):
    """F-09：重复索引不改写 manifest 字节（created_at 固定）。"""
    book = _book(tmp_path)
    first = index_novel(book)
    manifest = first.store.version_dir(first.version.version_id) / "manifest.json"
    before = manifest.read_bytes()
    index_novel(book)
    assert manifest.read_bytes() == before


def test_repeated_publish_is_idempotent(tmp_path):
    book = _book(tmp_path)
    first = index_novel(book)
    store = first.store
    version2, source2 = build_version("novel", SAMPLE)
    structure2 = build_structure(source2.canonical_text, version2.version_id)
    target = store.publish_version(
        version2, canonical_text=source2.canonical_text,
        raw_bytes=source2.raw_bytes, structure=structure2)
    assert target == store.version_dir(version2.version_id)
    assert store.load_version(version2.version_id).created_at == first.version.created_at


def test_current_points_to_published_version(tmp_path):
    book = _book(tmp_path)
    result = index_novel(book)
    assert result.store.current_version_id() == result.version.version_id


def test_index_state_tracks_last_indexed_at(tmp_path):
    book = _book(tmp_path)
    result = index_novel(book)
    state = json.loads(result.store.index_state_file.read_text(encoding="utf-8"))
    entry = state["versions"][result.version.version_id]
    assert entry["index_count"] >= 1
    assert entry["last_indexed_at"].endswith("Z")


def test_store_roundtrip(tmp_path):
    store = NovelContextStore(tmp_path / "nc")
    version, source = build_version("N", SAMPLE)
    structure = build_structure(source.canonical_text, version.version_id)
    store.publish_version(version, canonical_text=source.canonical_text,
                          raw_bytes=source.raw_bytes, structure=structure)
    assert store.load_version(version.version_id) is not None
    assert store.load_structure(version.version_id) is not None
    span = make_span(source.canonical_text, 10, 20, node_id="NODE_001",
                     source_version_id=version.version_id)
    store.save_span(version.version_id, span)
    loaded = store.load_span(version.version_id, span.span_id)
    assert isinstance(loaded, EvidenceSpan)
    assert loaded.quote_hash == span.quote_hash


def test_incomplete_version_is_never_visible(tmp_path):
    """F-08：写一半的版本不能出现在 versions/ 下。"""
    book = _book(tmp_path)
    result = index_novel(book)
    store = result.store
    staging = store.staging_dir
    assert not staging.exists() or not list(staging.iterdir()), "暂存区应被清理"
    # 发布的目录里 manifest 与 source 都在
    vdir = store.version_dir(result.version.version_id)
    assert (vdir / "manifest.json").is_file() and (vdir / "source.txt").is_file()


def test_concurrent_publish_does_not_corrupt(tmp_path):
    """F-08：并发索引同一版本，不得产生半成品或互相覆盖。"""
    book = _book(tmp_path)
    result = index_novel(book)
    store = result.store
    version, source = build_version("novel", SAMPLE)
    structure = build_structure(source.canonical_text, version.version_id)
    errors: list[Exception] = []
    targets: list[Path] = []

    def worker():
        try:
            targets.append(store.publish_version(
                version, canonical_text=source.canonical_text,
                raw_bytes=source.raw_bytes, structure=structure))
        except Exception as e:            # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"并发发布出错：{errors}"
    assert len(set(targets)) == 1
    vdir = store.version_dir(version.version_id)
    assert (vdir / "manifest.json").is_file()
    assert store.load_version(version.version_id) is not None


# ---------------------------------------------------------------- G 服务

def test_index_novel_persists_version_and_structure(tmp_path):
    book = _book(tmp_path)
    result = index_novel(book)
    assert result.version.novel_id == "novel"
    assert result.version.node_count == len(result.structure.nodes)
    assert result.store.load_version(result.version.version_id) is not None
    assert result.store.load_structure(result.version.version_id) is not None


def test_load_indexed_reuses_published_version(tmp_path):
    book = _book(tmp_path)
    first = index_novel(book)
    again = load_indexed(book)
    assert again.version.version_id == first.version.version_id
    assert again.version.created_at == first.version.created_at


def test_load_indexed_reindexes_when_file_changed(tmp_path):
    book = _book(tmp_path)
    first = index_novel(book)
    book.write_text(SAMPLE + "新增。\n", encoding="utf-8")
    again = load_indexed(book)
    assert again.version.version_id != first.version.version_id
    assert again.store.load_version(first.version.version_id) is not None
