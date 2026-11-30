# -*- coding: utf-8 -*-
"""Novel Context Engine · P0-1D：Node 分卷 ↔ Python 结构节点的映射（审计 F-10）。

测试清单：
- A  四种映射结果：exact / partial / ambiguous / unmapped，定不准的如实标出、不猜
- B  卷边界与结构节点：整节点、被切在中间的节点、横跨多节点
- C  两侧文本基准不同不应造成假的 unmapped——包括真实数据上的 ``\\r\\r\\n`` 行尾
- D  读取 Node 写出的 vol-NN.txt（从 vol-00 起、自然排序）、整体覆盖、落盘
"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from novel_context import build_structure, normalize_text  # noqa: E402
from novel_context.source.store import NovelContextStore  # noqa: E402
from novel_context.source.volume_mapping import (  # noqa: E402
    BASIS_ANCHORS,
    BASIS_FOLDED,
    BASIS_VERBATIM,
    MAPPING_AMBIGUOUS,
    MAPPING_EXACT,
    MAPPING_PARTIAL,
    MAPPING_UNMAPPED,
    fold_line_endings,
    load_volume_files,
    map_volume,
    map_volumes,
    map_volumes_from_dir,
    summarize_coverage,
)

# 三章，每章正文足够长，便于切出"切在章中间"的卷
BOOK = "".join(
    f"第{i}章 第{i}站\n\n　　" + "旅程" * 40 + f"第{i}站。\n\n" for i in range(1, 4))


def _parse(text=BOOK):
    text = normalize_text(text)
    return text, build_structure(text, "V1")


# ---------------------------------------------------------------- A 四种结果

def test_exact_mapping_locates_the_volume_and_its_whole_nodes():
    text, structure = _parse()
    nodes = structure.nodes
    # 第 2 章开头 → 第 3 章开头：恰好转折在一个章的边界上（与 Node 按章分卷一致）
    m = map_volume(text, structure, "vol-02", text[nodes[1].start_offset:nodes[2].start_offset])
    assert m.mapping_status == MAPPING_EXACT and m.match_basis == BASIS_VERBATIM
    assert (m.start_offset, m.end_offset) == (nodes[1].start_offset, nodes[2].start_offset)
    assert m.node_ids == (nodes[1].node_id,)
    assert m.contained_node_ids == (nodes[1].node_id,) and m.partial_node_ids == ()
    described = m.to_dict(structure=structure)
    assert described["nodes"] == [{"node_id": nodes[1].node_id, "node_type": "chapter",
                                   "title": "第2章 第2站"}]


def test_partial_mapping_uses_head_and_tail_anchors_after_a_small_edit():
    """分卷之后原文中间改了一句：整卷不再逐字命中，但首尾锚点还在 → 定出区间。"""
    text, structure = _parse()
    nodes = structure.nodes
    old_volume = text[nodes[0].start_offset:nodes[1].start_offset]
    mid = len(old_volume) // 2
    # 在卷的正中间改一句（首尾各 16 字的锚点之外），换成原文里没有的文字
    edited_volume = old_volume[:mid - 4] + "山水山水山水山水" + old_volume[mid + 4:]
    assert edited_volume[:16] == old_volume[:16]
    m = map_volume(text, structure, "vol-01", edited_volume, anchor_len=16)
    assert m.mapping_status == MAPPING_PARTIAL and m.match_basis == BASIS_ANCHORS
    assert (m.start_offset, m.end_offset) == (nodes[0].start_offset, nodes[1].start_offset)
    assert "锚点" in m.note


def test_partial_needs_both_anchors():
    """只有一端锚点命中时定不出区间——不猜。"""
    text, structure = _parse()
    old = text[10:200]
    broken = old[:-80] + "完全不存在的结尾" * 8       # 尾部换掉了，首部保持不变
    m = map_volume(text, structure, "vol-01", broken)
    assert m.mapping_status == MAPPING_UNMAPPED and not m.located
    assert "首端锚点命中" in m.note


def test_ambiguous_and_unmapped_are_reported_not_guessed():
    text, structure = _parse("甲。\n\n甲。\n\n乙。\n")
    dup = map_volume(text, structure, "vol-01", "甲。")
    assert dup.mapping_status == MAPPING_AMBIGUOUS and not dup.located
    assert dup.start_offset is None and dup.node_ids == ()
    gone = map_volume(text, structure, "vol-01", "这句话原文里根本没有。")
    assert gone.mapping_status == MAPPING_UNMAPPED and not gone.located
    assert map_volume(text, structure, "vol-01", "   ").mapping_status == MAPPING_UNMAPPED


# ---------------------------------------------------------------- B 卷边界与节点

def test_volume_cut_inside_a_chapter_reports_that_node_as_partial():
    """按字数分卷会把章切在中间：这个节点属于哪一卷没有唯一答案，如实报告。"""
    text, structure = _parse()
    nodes = structure.nodes
    cut = (nodes[0].end_offset + nodes[0].start_offset) // 2      # 第 1 章正中间
    m = map_volume(text, structure, "vol-01", text[0:cut])
    assert m.mapping_status == MAPPING_EXACT
    assert m.node_ids == (nodes[0].node_id,)
    assert m.contained_node_ids == () and m.partial_node_ids == (nodes[0].node_id,)


def test_one_volume_spanning_several_nodes_lists_them_in_order():
    text, structure = _parse()
    nodes = structure.nodes
    m = map_volume(text, structure, "vol-01", text[nodes[0].start_offset:nodes[2].start_offset])
    assert m.node_ids == (nodes[0].node_id, nodes[1].node_id)
    assert m.contained_node_ids == (nodes[0].node_id, nodes[1].node_id)


def test_overlapping_size_mode_volumes_both_map_exactly():
    """Node 按字数分卷时相邻两卷有重叠：两卷都是原文的切片，各自唯一命中。"""
    text, structure = _parse()
    a, b = text[20:200], text[150:280]                            # 重叠 50 字
    first, second = map_volumes(text, structure, [("vol-00", a), ("vol-01", b)])
    assert [x.mapping_status for x in (first, second)] == [MAPPING_EXACT, MAPPING_EXACT]
    assert first.start_offset == 20 and second.start_offset == 150
    assert first.end_offset > second.start_offset                 # 重叠区如实保留


def test_trimmed_volume_owns_the_blank_lines_before_the_next_chapter():
    """Node 把每卷两端的空白 trim 掉了；章与章之间的空行在结构树里属于前一章的节点。
    不把这段空白还给卷，按章分卷时每卷的最后一章都会被误报成"被切在中间"。"""
    text, structure = _parse()
    nodes = structure.nodes
    trimmed = text[nodes[1].start_offset:nodes[2].start_offset].strip()
    assert not trimmed.endswith("\n")
    m = map_volume(text, structure, "vol-01", trimmed)
    assert (m.start_offset, m.end_offset) == (nodes[1].start_offset, nodes[2].start_offset)
    assert m.partial_node_ids == () and m.contained_node_ids == (nodes[1].node_id,)


# ---------------------------------------------------------------- C 文本基准不同

def test_node_text_basis_differences_do_not_cause_fake_unmapped():
    """Node 侧 CRLF→LF + trim、不做 NFC；Python 侧去 BOM、CRLF→LF、NFC。
    同一个字不该因为换行或 Unicode 形式不同就找不到。"""
    raw = "\ufeff第1章 起\r\n\r\n　　Cafe\u0301 谱写了一首歌。\r\n"   # BOM + CRLF + 分解形式
    text, structure = _parse(raw)
    node_clean = raw.replace("\r\n", "\n").strip()            # Node 的 clean 文本
    assert node_clean != text and "\u0301" in node_clean       # 两边文本基准确实不同
    m = map_volume(text, structure, "vol-00", node_clean)
    assert m.mapping_status == MAPPING_EXACT and m.match_basis == BASIS_VERBATIM
    assert (m.start_offset, m.end_offset) == (0, len(text))   # 末尾换行是空白，归这一卷
    assert m.node_ids == (structure.nodes[0].node_id,)


def _node_clean(raw: str) -> str:
    """技能 novel-outline.mjs 的 clean 文本：只替换 \\r\\n 这一对，再 trim()。

    JS 的 trim() 会去掉 BOM（U+FEFF 在 JS 里算空白），Python 的不会——这里照 JS 来。
    """
    return raw.replace("\r\n", "\n").strip().strip("\ufeff").strip()


def test_fold_line_endings_keeps_a_position_map():
    text = "甲\r\r\n\r\r\n乙\n丙\r丁\n"
    folded, index = fold_line_endings(text)
    assert folded == "甲\n乙\n丙\n丁\n"
    for i, ch in enumerate(folded[:-1]):
        if ch != "\n":
            assert text[index[i]] == ch                       # 非行尾字符映射回原位
        else:
            assert text[index[i]] in "\r\n"                   # 折叠行尾映射回该段行尾的起点
    assert index[0] == 0 and index[1] == 1 and index[2] == 7  # 甲 | 行尾段起点 | 乙
    assert index[len(folded)] == len(text)                     # 末尾哨兵


def test_doubled_cr_line_endings_on_the_real_book_do_not_break_the_mapping():
    """真实《原神穿越》的行尾是损坏的 ``\\r\\r\\n``：Node 那边仍是 ``\\r\\n``，
    Python 这边每个行尾变成 ``\\n\\n``。逐字匹配注定失败——按行尾折叠后唯一命中。"""
    raw = "\ufeff第1章 起\r\r\n\r\r\n　　雾从山那边漫过来。\r\r\n\r\r\n第2章 归\r\r\n\r\r\n　　他回来了。\r\r\n"
    text, structure = _parse(raw)
    node_volume = _node_clean(raw)
    assert node_volume != text and "\r" in node_volume          # Node 的文本里还留着 CR
    # Python 的换行数是 Node 的两倍：每个 \r\r\n 在 Python 这边变成 \n\n
    assert text.count("\n") == raw.replace("\r\n", "\n").count("\n") * 2 == 14
    assert map_volume(text, structure, "vol-00", node_volume, anchor_len=10 ** 9).match_basis \
        != BASIS_VERBATIM                                     # 逐字确实对不上
    m = map_volume(text, structure, "vol-00", node_volume)
    assert m.mapping_status == MAPPING_EXACT and m.located
    assert m.match_basis == BASIS_FOLDED                        # 如实：不是严格逐字
    assert (m.start_offset, m.end_offset) == (0, len(text))
    assert m.contained_node_ids == (structure.nodes[0].node_id, structure.nodes[1].node_id)


def test_folded_match_is_still_checked_for_ambiguity():
    """行尾折叠之后出现多处，同样算定不准。"""
    text, structure = _parse("甲\r\n乙\n\n甲\n乙\n\n丙。\n")
    m = map_volume(text, structure, "vol-00", "甲\r\n乙")
    assert m.mapping_status == MAPPING_AMBIGUOUS and not m.located


# ---------------------------------------------------------------- D 读取分卷目录 / 覆盖 / 落盘

def test_load_volume_files_sorts_naturally_and_maps(tmp_path):
    """Node 的分卷从 vol-00 起编号；排序按数字（vol-02 在 vol-10 前）。"""
    text, structure = _parse()
    nodes = structure.nodes
    bounds = [(0, 1), (1, 2), (2, 3)]
    for no, (a, b) in enumerate(bounds):
        (tmp_path / f"vol-{no:02d}.txt").write_text(
            text[nodes[a].start_offset:nodes[b].start_offset if b < 3 else len(text)],
            encoding="utf-8")
    (tmp_path / "vol-10.txt").write_text("别的文件，卷号更大", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("不是分卷文件", encoding="utf-8")
    assert [v for v, _t in load_volume_files(tmp_path)] == [
        "vol-00", "vol-01", "vol-02", "vol-10"]
    mappings = map_volumes_from_dir(text, structure, tmp_path)
    assert [m.mapping_status for m in mappings] == [MAPPING_EXACT] * 3 + [MAPPING_UNMAPPED]
    assert [m.node_ids for m in mappings[:3]] == [(n.node_id,) for n in nodes]
    assert load_volume_files(tmp_path / "不存在") == []


def test_summarize_coverage_names_the_nodes_that_are_in_no_volume():
    """Node 的分卷有卷数上限，超出的章不进任何卷——从结构树这一侧把它枚举出来。"""
    text, structure = _parse()
    nodes = structure.nodes
    only_first = map_volumes(text, structure, [("vol-00", text[:nodes[1].start_offset])])
    coverage = summarize_coverage(structure, only_first)
    assert coverage["volumes_located"] == 1 and coverage["nodes_total"] == 3
    assert coverage["nodes_covered"] == 1
    assert coverage["nodes_not_in_any_volume"] == [
        {"node_id": nodes[1].node_id, "node_type": "chapter", "title": "第2章 第2站"},
        {"node_id": nodes[2].node_id, "node_type": "chapter", "title": "第3章 第3站"}]
    everything = map_volumes(text, structure, [("vol-00", text)])
    assert summarize_coverage(structure, everything)["nodes_not_in_any_volume"] == []


def test_mapping_is_saved_outside_the_immutable_version_dir(tmp_path):
    text, structure = _parse()
    store = NovelContextStore(tmp_path / "nc")
    mappings = map_volumes(text, structure, [("vol-00", text)])
    path = store.save_volume_mapping(
        "V1", {"coverage": summarize_coverage(structure, mappings),
               "mappings": [m.to_dict(structure=structure) for m in mappings]})
    assert path.parent.name == "volume_mappings"              # 不进版本目录
    saved = store.load_volume_mapping("V1")
    assert saved["novel_version_id"] == "V1"
    assert saved["mappings"][0]["mapping_status"] == MAPPING_EXACT
    assert saved["coverage"]["nodes_covered"] == 3
    assert store.load_volume_mapping("V2") is None
