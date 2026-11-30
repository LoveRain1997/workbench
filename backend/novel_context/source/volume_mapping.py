# -*- coding: utf-8 -*-
"""Node 分卷 ↔ Python 结构节点的映射（P0-1D / 审计 F-10）。

Node 侧的 ``stage_chunk`` 把小说切成 ``vol-NN.txt``（**从 ``vol-00`` 起**）喂给模型。
它是**业务分卷**，产物是纯文本切片，**不记录任何原文偏移**。
Python 侧的结构树才是原文定位的权威。两者之间要能对上，映射只能靠**内容**定位——
而内容定位存在定不准的情况，所以结果有四种，**不确定的必须如实标出来**：

===========  ===========================================================
status       含义
===========  ===========================================================
``exact``    卷文本在规范化原文里**唯一**命中（逐字，或行尾折叠后逐字）
``partial``  整卷不再命中（分卷之后原文有过小改动），但首尾两段锚点
             各自唯一命中、且间距合理——按锚点定出一个区间
``ambiguous`` 卷文本（或锚点）在原文里出现多处，无法确定是哪一处——**不猜**
``unmapped``  原文里找不到——分卷所依据的版本与当前原文对不上
===========  ===========================================================

两侧的文本基准不同，而且**真实数据上差得不少**：

- Node：``text.replace(/\\r\\n/g, "\\n").trim()``——只替换 ``\\r\\n`` 这一对，
  落单的 ``\\r`` 原样保留；每卷切出来后再 ``trim()``；
- Python：去 BOM、``\\r\\n→\\n``、落单的 ``\\r`` 也当换行、NFC。

真实《原神穿越》的行尾是损坏的 ``\\r\\r\\n``：Node 那边仍是 ``\\r\\n``，
Python 这边变成了 ``\\n\\n``——规范化原文比 Node 的文本多出 195 个换行。
所以逐字匹配注定失败。这里用**行尾折叠**跨过去：把两边每一段连续的行尾符
都折叠成一个 ``\\n`` 再比对，命中后经位置映射表换算回规范化原文的坐标。
这样定出来的区间是确定的（唯一命中），但它不是严格逐字——
``match_basis`` 字段如实区分三种定位依据：

- ``verbatim``：逐字唯一命中；
- ``line_endings_folded``：行尾折叠后唯一命中；
- ``anchors``：首尾锚点。

**区间的口径**：卷的正文 + 其后紧跟的空白（到下一个非空白字符为止）。
Node 把每卷两端的空白都 ``trim()`` 掉了，而章与章之间的空行在 Python 的结构树里
属于前一个章的节点区间——不把这段空白还给卷，按章分卷时每一卷的最后一章
都会被误报成"被切在中间"。

**映射不反过来决定结构树**：一卷可以横跨若干节点，也可以切在某个节点中间
（按字数分卷时很常见）。被切在中间的节点单列在 ``partial_node_ids`` 里，
它属于哪一卷**没有唯一答案**，如实报告而不是硬归给某一卷。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from novel_context.positions import normalize_text
from novel_context.source.structure import NovelStructure

MAPPING_EXACT = "exact"
MAPPING_PARTIAL = "partial"
MAPPING_AMBIGUOUS = "ambiguous"
MAPPING_UNMAPPED = "unmapped"
MAPPING_STATUSES = (MAPPING_EXACT, MAPPING_PARTIAL, MAPPING_AMBIGUOUS, MAPPING_UNMAPPED)

BASIS_VERBATIM = "verbatim"
BASIS_FOLDED = "line_endings_folded"
BASIS_ANCHORS = "anchors"

# 首尾锚点的长度与合理间距：原文小改动不会让两端的锚点都失效
DEFAULT_ANCHOR_LEN = 64
_LENGTH_TOLERANCE = 0.5            # 锚点定出的区间长度允许在卷长的 [0.5, 1.5] 倍之间

_VOL_FILE_RE = re.compile(r"^vol-(\d+)\.txt$", re.IGNORECASE)
_LINE_RUN_RE = re.compile(r"[\r\n]+")


@dataclass(frozen=True)
class VolumeMapping:
    """一卷在原文里的落点，以及它压到了哪些结构节点。"""
    volume_id: str
    mapping_status: str
    start_offset: int | None = None
    end_offset: int | None = None
    match_basis: str = ""                      # verbatim / line_endings_folded / anchors
    node_ids: tuple[str, ...] = ()             # 与卷区间有交集的结构节点（按出现顺序）
    contained_node_ids: tuple[str, ...] = ()   # 完整落在卷区间内
    partial_node_ids: tuple[str, ...] = ()     # 被卷边界切在中间
    char_count: int = 0
    note: str = ""

    @property
    def located(self) -> bool:
        """是否定出了一个确定的区间（exact / partial）。"""
        return self.mapping_status in (MAPPING_EXACT, MAPPING_PARTIAL) \
            and self.start_offset is not None

    def to_dict(self, *, structure: NovelStructure | None = None) -> dict:
        out = asdict(self)
        if structure is not None:              # 带上标题与类型，人才看得懂
            def describe(node_id):
                node = structure.node_by_id(node_id)
                return {"node_id": node_id, "node_type": node.node_type, "title": node.title} \
                    if node else {"node_id": node_id}
            out["nodes"] = [describe(n) for n in self.node_ids]
        return out


def fold_line_endings(text: str) -> tuple[str, list[int]]:
    """把每一段连续的行尾符（``\\r``、``\\n`` 的任意组合）折叠成一个 ``\\n``。

    返回 ``(折叠后的文本, 位置映射表)``：``index[i]`` 是折叠文本第 ``i`` 个字符
    在原文里的位置；末尾多一个哨兵，对应原文末尾。
    """
    parts: list[str] = []
    index: list[int] = []
    pos = 0
    for m in _LINE_RUN_RE.finditer(text):
        if m.start() > pos:
            parts.append(text[pos:m.start()])
            index.extend(range(pos, m.start()))
        parts.append("\n")
        index.append(m.start())
        pos = m.end()
    if pos < len(text):
        parts.append(text[pos:])
        index.extend(range(pos, len(text)))
    index.append(len(text))
    return "".join(parts), index


def _find_all(haystack: str, needle: str) -> list[int]:
    out: list[int] = []
    idx = haystack.find(needle)
    while idx != -1:
        out.append(idx)
        idx = haystack.find(needle, idx + 1)
    return out


def _blank(volume_id: str, status: str, note: str, char_count: int = 0,
           basis: str = "") -> VolumeMapping:
    return VolumeMapping(volume_id=volume_id, mapping_status=status, char_count=char_count,
                         note=note, match_basis=basis)


class VolumeLocator:
    """对一份规范化原文定位若干卷。行尾折叠文本与位置映射表只算一次。"""

    def __init__(self, canonical_text: str):
        self.text = canonical_text
        self._folded: tuple[str, list[int]] | None = None

    def folded(self) -> tuple[str, list[int]]:
        if self._folded is None:
            self._folded = fold_line_endings(self.text)
        return self._folded

    def settle(self, start: int, end: int, *, grow_start: bool) -> tuple[int, int]:
        """把卷正文之后的空白还给区间（到下一个非空白字符为止）。"""
        if grow_start:
            while start > 0 and self.text[start - 1].isspace():
                start -= 1
        while end < len(self.text) and self.text[end].isspace():
            end += 1
        return start, end

    def locate(self, volume_text: str, *, anchor_len: int = DEFAULT_ANCHOR_LEN) -> VolumeMapping:
        volume_id = ""                        # 由调用方填；这里只负责定位
        raw = normalize_text(volume_text or "")
        needle = raw.strip()
        if not needle:
            return _blank(volume_id, MAPPING_UNMAPPED, "空卷")
        grow_start = bool(raw) and raw[0].isspace()

        # ---- 1. 逐字 ----
        hits = _find_all(self.text, needle)
        if len(hits) > 1:
            return _blank(volume_id, MAPPING_AMBIGUOUS,
                          f"卷文本在原文里出现 {len(hits)} 处，无法确定是哪一处——不猜",
                          len(needle), BASIS_VERBATIM)
        if len(hits) == 1:
            start, end = self.settle(hits[0], hits[0] + len(needle), grow_start=grow_start)
            return VolumeMapping(volume_id, MAPPING_EXACT, start, end, BASIS_VERBATIM,
                                 char_count=len(needle), note="卷文本在原文里逐字唯一命中")

        # ---- 2. 行尾折叠后逐字（两侧的行尾规范化不同）----
        folded, index = self.folded()
        folded_needle, _ = fold_line_endings(needle)
        folded_needle = folded_needle.strip()
        if folded_needle:
            hits = _find_all(folded, folded_needle)
            if len(hits) > 1:
                return _blank(volume_id, MAPPING_AMBIGUOUS,
                              f"卷文本（行尾折叠后）在原文里出现 {len(hits)} 处，无法确定——不猜",
                              len(needle), BASIS_FOLDED)
            if len(hits) == 1:
                h = hits[0]
                start, end = self.settle(index[h], index[h + len(folded_needle)],
                                         grow_start=grow_start)
                return VolumeMapping(
                    volume_id, MAPPING_EXACT, start, end, BASIS_FOLDED, char_count=len(needle),
                    note="两侧行尾规范化不同（原文含落单的 \\r），按行尾折叠后唯一命中")

        # ---- 3. 首尾锚点 ----
        if len(needle) <= anchor_len:
            return _blank(volume_id, MAPPING_UNMAPPED, "卷文本在原文里找不到", len(needle))
        head, tail = needle[:anchor_len], needle[-anchor_len:]
        for basis, haystack, to_text in ((BASIS_VERBATIM, self.text, lambda s: s),
                                         (BASIS_FOLDED, folded, lambda s: index[s])):
            head_hits = _find_all(haystack, head)
            tail_hits = _find_all(haystack, tail)
            if not head_hits and not tail_hits:
                continue
            pairs = [(hs, ts) for hs in head_hits for ts in tail_hits
                     if hs <= ts and len(needle) * (1 - _LENGTH_TOLERANCE)
                     <= ts + len(tail) - hs <= len(needle) * (1 + _LENGTH_TOLERANCE)]
            if not pairs:
                which = "首" if head_hits else "尾"
                return _blank(volume_id, MAPPING_UNMAPPED,
                              f"只有{which}端锚点命中，另一端找不到——定不出区间，不猜",
                              len(needle), basis)
            if len(pairs) > 1:
                return _blank(volume_id, MAPPING_AMBIGUOUS,
                              f"首尾锚点有 {len(pairs)} 处吻合，无法确定是哪一处——不猜",
                              len(needle), basis)
            hs, ts = pairs[0]
            start, end = self.settle(to_text(hs), to_text(ts + len(tail)), grow_start=grow_start)
            return VolumeMapping(
                volume_id, MAPPING_PARTIAL, start, end, BASIS_ANCHORS, char_count=len(needle),
                note="整卷不再命中（分卷之后原文有过改动），按首尾锚点定位")
        return _blank(volume_id, MAPPING_UNMAPPED,
                      "卷文本与首尾锚点在原文里都找不到——分卷所依据的版本与当前原文对不上",
                      len(needle))


def map_volume(canonical_text: str, structure: NovelStructure, volume_id: str,
               volume_text: str, *, anchor_len: int = DEFAULT_ANCHOR_LEN,
               locator: VolumeLocator | None = None) -> VolumeMapping:
    """把一卷的文本定位到规范化原文里，并找出它压到的结构节点。"""
    locator = locator or VolumeLocator(canonical_text)
    located = locator.locate(volume_text, anchor_len=anchor_len)
    if not located.located:
        return _blank(volume_id, located.mapping_status, located.note, located.char_count,
                      located.match_basis)

    start, end = int(located.start_offset), int(located.end_offset)
    overlapping, contained, partial = [], [], []
    for node in structure.nodes:
        if node.start_offset < end and node.end_offset > start:
            overlapping.append(node.node_id)
            if node.start_offset >= start and node.end_offset <= end:
                contained.append(node.node_id)
            else:
                partial.append(node.node_id)
    return VolumeMapping(
        volume_id=volume_id, mapping_status=located.mapping_status,
        start_offset=start, end_offset=end, match_basis=located.match_basis,
        node_ids=tuple(overlapping), contained_node_ids=tuple(contained),
        partial_node_ids=tuple(partial), char_count=located.char_count, note=located.note)


def map_volumes(canonical_text: str, structure: NovelStructure, volumes,
                *, anchor_len: int = DEFAULT_ANCHOR_LEN) -> list[VolumeMapping]:
    """批量映射。``volumes`` 是 ``(volume_id, text)`` 的序列，按给定顺序。"""
    locator = VolumeLocator(canonical_text)
    return [map_volume(canonical_text, structure, volume_id, text,
                       anchor_len=anchor_len, locator=locator)
            for volume_id, text in volumes]


def load_volume_files(folder) -> list[tuple[str, str]]:
    """读取 Node ``stage_chunk`` 写出的 ``vol-NN.txt``，按卷号自然排序。

    Node 的编号从 ``vol-00`` 起；排序按数字（``vol-02`` 排在 ``vol-10`` 前）。
    """
    from pathlib import Path

    folder = Path(folder)
    if not folder.is_dir():
        return []
    found = []
    for path in folder.iterdir():
        m = _VOL_FILE_RE.match(path.name)
        if m and path.is_file():
            found.append((int(m.group(1)), path.stem, path.read_text(encoding="utf-8")))
    return [(stem, text) for _num, stem, text in sorted(found)]


def map_volumes_from_dir(canonical_text: str, structure: NovelStructure, folder,
                         *, anchor_len: int = DEFAULT_ANCHOR_LEN) -> list[VolumeMapping]:
    return map_volumes(canonical_text, structure, load_volume_files(folder), anchor_len=anchor_len)


def summarize_coverage(structure: NovelStructure, mappings) -> dict:
    """分卷整体压到了多少结构节点——**没进任何一卷的节点点名列出**。

    Node 的分卷有卷数上限，超出的章不会进任何卷（它自己会打一行 ⚠️）。
    这里从 Python 结构树这一侧把同一件事枚举出来：哪些结构节点在分卷里没有着落。
    """
    located = [m for m in mappings if m.located and m.start_offset is not None]
    uncovered = [
        {"node_id": n.node_id, "node_type": n.node_type, "title": n.title}
        for n in structure.nodes
        if not any(m.start_offset < n.end_offset and m.end_offset > n.start_offset
                   for m in located)
    ]
    by_status: dict[str, int] = {}
    for m in mappings:
        by_status[m.mapping_status] = by_status.get(m.mapping_status, 0) + 1
    return {
        "volumes": len(mappings),
        "volumes_located": len(located),
        "by_status": by_status,
        "nodes_total": len(structure.nodes),
        "nodes_covered": len(structure.nodes) - len(uncovered),
        "nodes_not_in_any_volume": uncovered,
    }
