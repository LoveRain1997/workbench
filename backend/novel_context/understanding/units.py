# -*- coding: utf-8 -*-
"""Analysis Unit Builder（P1-1 / 审计 F-12）：从结构树派生"一次分析的范围"。

**结构节点 ≠ 分析单元。** 结构节点回答"原文怎么排版"，分析单元回答
"模型一次读多少"。契约 Rev.1.1 §2 的五条策略：

1. 优先选**有明确叙事内容的最细结构节点**；
2. 父节点若有内容子节点，**不重复分析父节点全文**——
   正文根下有五幕时分析五个幕，不分析正文根（否则同一段文字读两遍）；
3. 没有进一步结构的正文节点可作为分析单元；
4. 空标题、目录、人物介绍等节点**不能自动**成为剧情分析单元；
5. 完全没有结构的文本，按连续文本块建立临时单元，``unit_type=synthetic``。

**"是不是正文"由两样东西共同回答**，缺一不可：

- **节点类型**（来自 P0 固定规则或 P0-1E 格式侦察 Profile）；
- **是否在正文区域内**。节点类型分三档：

  ============  ==============================================================
  档            规则
  ============  ==============================================================
  强叙事类型    ``volume / act / chapter / prologue / epilogue / extra / scene``
                ——类型本身就说明是叙事，**无论在哪都是单元**
  弱叙事类型    ``section / unknown_section / body_root``——类型本身不说明
                是不是正文：书里有 ``body_root`` 时只有挂在它下面的才算；
                没有正文根时处处都算（无编号的 ``## 雨夜`` 也是正文章节）
  非叙事类型    ``document / character_reference / appendix``——永不自动成单元
  ============  ==============================================================

**不静默**：没有成为单元、但又有正文的节点（书名下的元信息、人物表、
正文区域之外的 section、容器节点太短的前导文字……）全部进 ``uncovered`` 清单，
逐条写明原因，供全书理解的 ``coverage`` 如实上报。

**``unit_hash`` 与位置无关**：对"去首尾空白的单元正文"取 sha256。
前面插入一章只是让后面单元的 offset 平移，``unit_hash`` 不变——
语义缓存才能按它复用（契约 §6.2）。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from novel_context.positions import sha256_hex
from novel_context.source.structure import (
    BARRIER_NODE_TYPES,
    NODE_ACT,
    NODE_APPENDIX,
    NODE_BODY_ROOT,
    NODE_CHAPTER,
    NODE_CHARACTER_REF,
    NODE_DOCUMENT,
    NODE_EPILOGUE,
    NODE_EXTRA,
    NODE_PROLOGUE,
    NODE_SCENE,
    NODE_SECTION,
    NODE_UNKNOWN,
    NODE_VOLUME,
    NovelStructure,
    StructuralNode,
)

# 构建器版本：单元选择规则变了必须升版本（manifest 里记着它）
# v2：目录按**段落**判定（v1 是"节点大半像目录就整体丢弃"，会误伤正文里夹了目录的那一章）
UNIT_BUILDER_VERSION = "analysis-unit-builder-v2"

STRONG_NARRATIVE_TYPES = frozenset({
    NODE_VOLUME, NODE_ACT, NODE_CHAPTER, NODE_PROLOGUE, NODE_EPILOGUE,
    NODE_EXTRA, NODE_SCENE,
})
WEAK_NARRATIVE_TYPES = frozenset({NODE_SECTION, NODE_UNKNOWN, NODE_BODY_ROOT})
NON_NARRATIVE_TYPES = frozenset({NODE_DOCUMENT, NODE_CHARACTER_REF, NODE_APPENDIX})
# 这两类节点之下的东西一律不算正文——哪怕下面的子节点类型看着像叙事。
# 结构解析器保证过：叙事节点不会挂在它们下面，所以正常只会碰到它们的非叙事子节点。
BARRIER_TYPES = BARRIER_NODE_TYPES

UNIT_TYPE_SYNTHETIC = "synthetic"

# 没被任何单元覆盖的正文，原因码
REASON_NON_NARRATIVE = "non_narrative_type"                  # 书名 / 人物表 / 附录自己的正文
REASON_OUTSIDE_BODY = "outside_body_region"                 # 弱叙事类型且不在正文根之下
REASON_TOC = "toc_like"                                     # 看着像目录
REASON_BARRIER = "under_non_narrative_parent"               # 挂在人物表 / 附录下面
REASON_SHORT_LEAD_IN = "container_lead_in_too_short"        # 容器节点自己的前导文字太短
REASON_FRONT_MATTER = "implicit_front_matter"               # 第一个标题之前的一小段，像书名 / 简介

# 隐式根节点的标记：原文第一个标题**之前**的内容（没有自己的标题行）
IMPLICIT_ROOT_PATTERN = "implicit_document"

_HEADLIKE_RE = re.compile(
    r"^(第[0-9零一二三四五六七八九十百千两]{1,8}[章回节卷部篇集幕]|chapter\s+\d+"
    r"|part\s+\d+|section\s+\d+|番外|楔子|序章|尾声|终章)",
    re.IGNORECASE)
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*·•・]+|\d{1,4}[.、)）]|[（(]\d{1,4}[)）])\s*")
_TOC_TAIL_RE = re.compile(r"[…\.．·・\s]*\d*\s*$")
# 句末标点 + 可选的后引号，用于超长单段的硬切分
_SENTENCE_END_RE = re.compile(r"[。！？!?…]+[”’」』\)）]?")
_TOC_RATIO = 0.6
_TOC_MIN_LINES = 3
# 一个节点里"不像目录"的正文至少这么多字，才值得当成一个单元。
# 目录条目混进正文时（常见于电子书），只把目录行上报，不丢掉整章。
TOC_MIN_NARRATIVE_CHARS = 50


@dataclass(frozen=True)
class UnitPolicy:
    """单元选择策略。默认值按契约；``merge_small_siblings`` 默认关闭。"""

    # 单元正文超过它就在段落边界切块，每块以 target 为目标
    target_unit_chars: int = 5000
    # 单元正文上限（切块之后仍超过它的，只剩"单段过长"一种情况，会被上报）
    max_unit_chars: int = 8000
    # 容器节点自己的前导文字至少这么长才单独成单元，否则进 uncovered
    min_lead_in_chars: int = 200
    # 是否把同一父节点下相邻的小单元合并成一个（例如章下的多个短场景）。
    # 契约默认**不合并**（最细的叙事节点各自成单元）；上下文吃紧时再打开。
    merge_small_siblings: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class AnalysisUnit:
    """从结构节点派生的"一次分析的范围"。

    ``source_range`` 是规范化文本的 code point 区间；``paragraph_ids`` 含标题段
    （标题行本身就是 ``is_heading=True`` 的段落）。``ordinal`` 是全书第几个单元
    （1 起）——事件 / 证据的 ID 按它编号（``EVT_010_003`` = 第 10 个单元的第 3 个事件）。

    ``unit_type == "synthetic"`` 的是没有标题可依据的临时单元：``node_id`` 指向它所占的
    结构节点（隐式根节点），没有结构节点时为 ``None``。
    """
    unit_id: str
    unit_type: str
    node_id: str | None
    parent_node_id: str | None
    title: str
    source_range: tuple[int, int]
    paragraph_ids: tuple[str, ...]
    unit_hash: str
    char_count: int
    ordinal: int
    part: int = 0            # 被切块时的分片号；0 = 没切块
    source_version_id: str = ""
    parser_version: str = ""

    @property
    def start_offset(self) -> int:
        return self.source_range[0]

    @property
    def end_offset(self) -> int:
        return self.source_range[1]

    def text(self, canonical_text: str) -> str:
        """模型读的单元正文（去首尾空白；``unit_hash`` 就是对它取的）。"""
        return canonical_text[self.source_range[0]:self.source_range[1]].strip()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AnalysisUnit":
        d = d or {}
        rng = d.get("source_range") or (0, 0)
        return cls(
            unit_id=str(d.get("unit_id") or ""),
            unit_type=str(d.get("unit_type") or ""),
            node_id=d.get("node_id"),
            parent_node_id=d.get("parent_node_id"),
            title=str(d.get("title") or ""),
            source_range=(int(rng[0]), int(rng[1])),
            paragraph_ids=tuple(str(x) for x in (d.get("paragraph_ids") or ())),
            unit_hash=str(d.get("unit_hash") or ""),
            char_count=int(d.get("char_count") or 0),
            ordinal=int(d.get("ordinal") or 0),
            part=int(d.get("part") or 0),
            source_version_id=str(d.get("source_version_id") or ""),
            parser_version=str(d.get("parser_version") or ""),
        )


@dataclass(frozen=True)
class UnitManifest:
    """一次单元划分的完整结果（绑定原文版本）。"""

    version_id: str
    text_hash: str                 # 规范化文本 sha256：<hex>；用于判断 manifest 是否仍适用
    parser_version: str
    builder_version: str = UNIT_BUILDER_VERSION
    policy: UnitPolicy = field(default_factory=UnitPolicy)
    units: tuple[AnalysisUnit, ...] = ()
    uncovered: tuple[dict, ...] = ()
    oversized: tuple[dict, ...] = ()      # 句子切分后仍超长的单段
    # 混在单元正文里的目录条目（目录夹在某一章里时）：单元照读，但这些段落如实列出
    toc_paragraphs: tuple[dict, ...] = ()
    synthetic: bool = False

    def unit_by_id(self, unit_id: str) -> AnalysisUnit | None:
        for u in self.units:
            if u.unit_id == unit_id:
                return u
        return None

    @property
    def unit_ids(self) -> tuple[str, ...]:
        return tuple(u.unit_id for u in self.units)

    def fingerprint(self) -> str:
        """manifest 是否仍适用于当前原文 + 结构 + 策略。"""
        return sha256_hex("|".join((
            self.builder_version, self.text_hash, self.parser_version,
            repr(sorted(self.policy.to_dict().items())))))

    def coverage(self, char_count: int) -> dict:
        """单元覆盖了多少原文——**没覆盖的部分如实上报，不假装全书都读了**。"""
        by_type: dict[str, int] = {}
        for u in self.units:
            by_type[u.unit_type] = by_type.get(u.unit_type, 0) + 1
        unit_chars = sum(u.char_count for u in self.units)
        uncovered_chars = sum(int(x.get("char_count") or 0) for x in self.uncovered)
        return {"units_total": len(self.units), "unit_chars": unit_chars,
                "uncovered_chars": uncovered_chars, "char_count": char_count,
                "by_type": by_type, "synthetic": self.synthetic,
                "oversized_count": len(self.oversized),
                "toc_paragraph_count": sum(len(x.get("paragraph_ids") or ())
                                            for x in self.toc_paragraphs)}

    def to_dict(self) -> dict:
        return {
            "version_id": self.version_id,
            "text_hash": self.text_hash,
            "parser_version": self.parser_version,
            "builder_version": self.builder_version,
            "policy": self.policy.to_dict(),
            "units": [u.to_dict() for u in self.units],
            "uncovered": [dict(x) for x in self.uncovered],
            "oversized": [dict(x) for x in self.oversized],
            "toc_paragraphs": [dict(x) for x in self.toc_paragraphs],
            "synthetic": self.synthetic,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "UnitManifest":
        d = d or {}
        return cls(
            version_id=str(d.get("version_id") or ""),
            text_hash=str(d.get("text_hash") or ""),
            parser_version=str(d.get("parser_version") or ""),
            builder_version=str(d.get("builder_version") or UNIT_BUILDER_VERSION),
            policy=UnitPolicy(**{
                k: v for k, v in (d.get("policy") or {}).items()
                if k in UnitPolicy.__dataclass_fields__}),
            units=tuple(AnalysisUnit.from_dict(u) for u in (d.get("units") or [])),
            uncovered=tuple(dict(x) for x in (d.get("uncovered") or [])),
            oversized=tuple(dict(x) for x in (d.get("oversized") or [])),
            toc_paragraphs=tuple(dict(x) for x in (d.get("toc_paragraphs") or [])),
            synthetic=bool(d.get("synthetic")),
        )


# ---------------------------------------------------------------- 内部工具

def _para_text(p, text: str) -> str:
    return p.text if p.text else text[p.start_offset:p.end_offset]


def _toc_flags(lines: list[str], known_titles: set[str]) -> list[bool]:
    """逐段判断"长得像不像目录条目"（编号章名，或与结构里某个节点标题同名）。"""
    out = []
    for raw in lines:
        line = _TOC_TAIL_RE.sub("", _LIST_MARKER_RE.sub("", raw).strip()).strip()
        out.append(bool(line) and bool(_HEADLIKE_RE.match(line) or line in known_titles))
    return out


def _mostly_toc(flags: list[bool]) -> bool:
    return len(flags) >= _TOC_MIN_LINES and sum(flags) / len(flags) >= _TOC_RATIO


def _sentence_cuts(text: str, start: int, end: int, target: int) -> list[int]:
    """在一个超长区间内按句末标点找切点（约每 ``target`` 字一刀）。"""
    out: list[int] = []
    next_goal = start + target
    pos = start
    while pos < end:
        m = _SENTENCE_END_RE.search(text, pos, end)
        if not m:
            break
        cut = m.end()
        if cut >= next_goal and cut < end:
            out.append(cut)
            next_goal = cut + target
        pos = cut
    return out


def _split_range(text: str, start: int, end: int, paragraphs: list, policy: UnitPolicy,
                 oversized: list[dict], node: StructuralNode | None) -> list[tuple[int, int, int, list]]:
    """把 ``[start, end)`` 切成若干片：段落边界优先，单段过长再按句末标点硬切。

    返回 ``[(片起, 片止, 分片号, 片内段落)]``。分片号从 1 起；不需要切时只有一片。
    片与片首尾相接、完整覆盖 ``[start, end)``。
    """
    if not paragraphs or end - start <= policy.max_unit_chars:
        return [(start, end, 1, list(paragraphs))]

    # 第一轮：段落边界。标题行不参与判断——它永远跟第一片走，
    # 否则"标题 + 一段超长正文"会被切成"只有标题的空壳片"和"正文片"。
    bounds = [start]
    cur = start
    has_body = False
    for p in paragraphs:
        if p.is_heading:
            continue
        if has_body and p.start_offset > cur and p.end_offset - cur > policy.target_unit_chars:
            bounds.append(p.start_offset)
            cur = p.start_offset
        has_body = True
    bounds.append(end)

    # 第二轮：仍超长的片 → 句末标点硬切
    parts: list[tuple[int, int]] = []
    for a, b in zip(bounds, bounds[1:]):
        if b - a <= policy.max_unit_chars:
            parts.append((a, b))
            continue
        cuts = [a] + _sentence_cuts(text, a, b, policy.target_unit_chars) + [b]
        for ca, cb in zip(cuts, cuts[1:]):
            if cb - ca > policy.max_unit_chars and node is not None:
                oversized.append({
                    "node_id": node.node_id, "start_offset": ca, "end_offset": cb,
                    "char_count": cb - ca,
                    "note": "没有句末标点可切，这一片仍超过 max_unit_chars",
                })
        parts.extend(zip(cuts, cuts[1:]))

    out = []
    for i, (a, b) in enumerate(parts, start=1):
        inside = [p for p in paragraphs if a <= p.start_offset < b]
        out.append((a, b, i, inside))
    return out


# ---------------------------------------------------------------- 构建主流程

def build_analysis_units(
    structure: NovelStructure,
    text: str,
    *,
    policy: UnitPolicy | None = None,
) -> UnitManifest:
    """从结构树派生分析单元。**纯函数**：同一份原文 + 同一份结构 + 同一策略 → 同一套单元。
    """
    policy = policy or UnitPolicy()
    nodes = list(structure.nodes)
    children: dict[str | None, list[StructuralNode]] = {}
    for n in nodes:
        children.setdefault(n.parent_id, []).append(n)

    def ancestors(node: StructuralNode) -> list[StructuralNode]:
        out = []
        cur = structure.node_by_id(node.parent_id) if node.parent_id else None
        while cur is not None and cur not in out:
            out.append(cur)
            cur = structure.node_by_id(cur.parent_id) if cur.parent_id else None
        return out

    has_body_root = any(n.node_type == NODE_BODY_ROOT for n in nodes)
    known_titles = {n.title.strip() for n in nodes if n.title}
    next_node = {n.node_id: nodes[i + 1] for i, n in enumerate(nodes[:-1])}

    body_paras: dict[str, list] = {}
    body_chars: dict[str, int] = {}
    toc_flags: dict[str, list[bool]] = {}
    narrative_chars: dict[str, int] = {}      # 不像目录条目的那部分正文的字数
    toc_ids: set[str] = set()
    for n in nodes:
        paras = [p for p in structure.paragraphs_of(n.node_id) if not p.is_heading]
        texts = [_para_text(p, text) for p in paras]
        flags = _toc_flags(texts, known_titles)
        body_paras[n.node_id] = paras
        body_chars[n.node_id] = sum(len(t.strip()) for t in texts)
        toc_flags[n.node_id] = flags
        narrative_chars[n.node_id] = sum(len(t.strip()) for t, f in zip(texts, flags) if not f)
        toc_ids.update(p.paragraph_id for p, f in zip(paras, flags) if f)

    eligible: dict[str, bool] = {}
    reason_for: dict[str, str] = {}

    def is_toc(node: StructuralNode) -> bool:
        """整个节点就是一份目录（几乎全是目录条目）。"""
        return _mostly_toc(toc_flags[node.node_id]) and \
            narrative_chars[node.node_id] < TOC_MIN_NARRATIVE_CHARS

    def is_implicit_root(node: StructuralNode) -> bool:
        return node.heading_pattern == IMPLICIT_ROOT_PATTERN

    def implicit_root_ok(node: StructuralNode) -> bool:
        """第一个标题之前的无名文字算不算正文？

        它既可能是书名 / 简介（非正文），也可能是正文开篇（无标题小说）——没有标题可依据，
        只能看它周围是什么：

        - 紧跟着一个**场景分隔符**切出的节点 → 它与后面的场景同类，是正文开篇；
        - 否则至少要有 ``min_lead_in_chars`` 这么长，才值得当成一段没有标题的正文；
          很短的就当前言元信息处理（上报，不丢）。
        """
        nxt = next_node.get(node.node_id)
        if nxt is not None and nxt.node_type == NODE_SCENE:
            return True
        if narrative_chars[node.node_id] >= policy.min_lead_in_chars and not is_toc(node):
            return True
        reason_for[node.node_id] = REASON_FRONT_MATTER
        return False

    def judge(node: StructuralNode) -> bool:
        chain = ancestors(node)
        if node.node_type in NON_NARRATIVE_TYPES:
            if is_implicit_root(node) and body_paras[node.node_id]:
                return implicit_root_ok(node)
            reason_for[node.node_id] = REASON_NON_NARRATIVE
            return False
        if any(a.node_type in BARRIER_TYPES for a in chain):
            reason_for[node.node_id] = REASON_BARRIER
            return False
        if not body_paras[node.node_id]:
            return False                                  # 没有正文：无从谈起，也不必上报
        if is_toc(node):
            reason_for[node.node_id] = REASON_TOC
            return False
        if node.node_type in WEAK_NARRATIVE_TYPES:
            in_body = node.node_type == NODE_BODY_ROOT or \
                any(a.node_type == NODE_BODY_ROOT for a in chain)
            if has_body_root and not in_body:
                reason_for[node.node_id] = REASON_OUTSIDE_BODY
                return False
        return True

    for n in nodes:
        eligible[n.node_id] = judge(n)

    # ---- 候选单元 ----
    def make(node: StructuralNode, start: int, end: int, *, unit_type: str | None = None,
             node_id: str | None = None, title: str | None = None) -> dict:
        paragraphs = [p for p in structure.paragraphs
                      if start <= p.start_offset < end]
        return {
            "unit_type": unit_type or node.node_type,
            "node_id": node_id if node_id is not None else node.node_id,
            "parent_node_id": node.parent_id,
            "title": title if title is not None else node.title,
            "start": start, "end": end,
            "paragraphs": paragraphs,
            "chars": len(text[start:end].strip()),
        }

    candidates: list[dict] = []
    uncovered: list[dict] = []
    absorbed: set[str] = set()       # 已并入父节点前导单元的场景节点

    def report(node: StructuralNode, reason: str) -> None:
        if not body_paras[node.node_id]:
            return
        uncovered.append({
            "node_id": node.node_id, "node_type": node.node_type, "title": node.title,
            "reason": reason,
            "paragraph_ids": [p.paragraph_id for p in body_paras[node.node_id]],
            "char_count": body_chars[node.node_id],
        })

    for n in nodes:
        content_children = [c for c in children.get(n.node_id, []) if eligible[c.node_id]]
        if is_implicit_root(n):
            # 后面的节点在树上是它的子节点，但它自己只是一段没有标题的文字：
            # 不走"容器"逻辑；够格就整段当成一个合成单元，不够格就如实上报
            if eligible[n.node_id]:
                candidates.append(make(n, n.start_offset, n.end_offset,
                                       unit_type=UNIT_TYPE_SYNTHETIC, title="（开篇）"))
            else:
                report(n, reason_for.get(n.node_id) or REASON_FRONT_MATTER)
            continue
        if not eligible[n.node_id]:
            # judge 对每种"有正文却不合格"的情况都写了原因；没有正文的节点无从丢失，不上报
            reason = reason_for.get(n.node_id)
            if reason:
                report(n, reason)
            continue
        if content_children:
            # 容器：子节点各自成单元，父节点只看自己的前导文字（目录条目不算前导文字）
            own = narrative_chars[n.node_id]
            first_scene = (content_children[0]
                           if content_children[0].node_type == NODE_SCENE else None)
            if own >= policy.min_lead_in_chars:
                candidates.append(make(n, n.start_offset, n.end_offset))
            elif own > 0 and first_scene is not None:
                # 前导文字太短、不值得单独成单元，但它是正文——并入第一个场景，连同这一章的
                # 标题一起读。否则"场景分隔符之前的那几行"会被当成容器前导丢掉。
                absorbed.add(first_scene.node_id)
                candidates.append({
                    **make(first_scene, n.start_offset, first_scene.end_offset),
                    "title": f"{n.title}（场景）",
                })
            else:
                report(n, REASON_TOC if is_toc(n) else REASON_SHORT_LEAD_IN)
        elif n.node_id not in absorbed:
            candidates.append(make(n, n.start_offset, n.end_offset))

    # ---- 可选：合并同一父节点下相邻的小单元 ----
    # 容器节点自己的前导单元 parent_node_id 是"容器的父"，与子单元不同，天然不会被卷进合并组。
    if policy.merge_small_siblings:
        merged: list[dict] = []
        for cand in candidates:
            prev = merged[-1] if merged else None
            parent = (structure.node_by_id(cand["parent_node_id"])
                      if cand["parent_node_id"] else None)
            if (prev is not None and parent is not None
                    and prev["parent_node_id"] == cand["parent_node_id"]
                    and prev["chars"] + cand["chars"] <= policy.target_unit_chars):
                prev["end"] = cand["end"]
                prev["chars"] += cand["chars"]
                prev["paragraphs"] = prev["paragraphs"] + cand["paragraphs"]
                prev["unit_type"] = parent.node_type
                prev["node_id"] = parent.node_id
                prev["title"] = parent.title
            else:
                merged.append(dict(cand))
        candidates = merged

    candidates.sort(key=lambda c: c["start"])

    # ---- 超长切块 + 装配 ----
    oversized: list[dict] = []
    built: list[dict] = []
    for cand in candidates:
        node = structure.node_by_id(cand["node_id"])
        pieces = _split_range(text, cand["start"], cand["end"], cand["paragraphs"],
                              policy, oversized, node)
        many = len(pieces) > 1
        for i, (a, b, part_no, paras) in enumerate(pieces):
            built.append({
                **cand, "start": a, "end": b, "paragraphs": paras,
                "chars": len(text[a:b].strip()),
                "part": part_no if many else 0,
                "title": cand["title"] if not many or i == 0
                else f"{cand['title']}（续 {i + 1}）",
            })

    # ---- 完全没有结构的文本 → synthetic ----
    synthetic = False
    if not built and text.strip():
        synthetic = True
        pieces = _split_range(text, 0, len(text), list(structure.paragraphs),
                              policy, oversized, None)
        for i, (a, b, _part_no, _paras) in enumerate(pieces):
            paras = [p for p in structure.paragraphs if a <= p.start_offset < b]
            built.append({
                "unit_type": UNIT_TYPE_SYNTHETIC, "node_id": None, "parent_node_id": None,
                "title": "（无结构文本）" if i == 0 else f"（无结构文本 · 续 {i + 1}）",
                "start": a, "end": b, "paragraphs": paras,
                "chars": len(text[a:b].strip()), "part": 0,
            })

    # ---- ID / 序号 / hash ----
    counters: dict[str, int] = {}
    numbered: dict[str | None, int] = {}     # 同一节点的多个分片共用一个编号
    units: list[AnalysisUnit] = []
    for i, b in enumerate(built, start=1):
        key = b["unit_type"].upper()
        if b["unit_type"] == UNIT_TYPE_SYNTHETIC:
            group = ("syn", i)                # 每个合成单元各自编号：UNIT_SYNTHETIC_001 / _002 …
        else:
            group = (b["node_id"], b["unit_type"])   # 同一节点的多个分片共用一个编号
        if group not in numbered:
            counters[key] = counters.get(key, 0) + 1
            numbered[group] = counters[key]
        num = numbered[group]
        unit_id = f"UNIT_{key}_{num:03d}" + (f"_P{b['part']:02d}" if b["part"] else "")
        units.append(AnalysisUnit(
            unit_id=unit_id, unit_type=b["unit_type"],
            node_id=b["node_id"], parent_node_id=b["parent_node_id"],
            title=b["title"], source_range=(b["start"], b["end"]),
            paragraph_ids=tuple(p.paragraph_id for p in b["paragraphs"]),
            unit_hash="sha256:" + sha256_hex(text[b["start"]:b["end"]].strip()),
            char_count=b["chars"], ordinal=i, part=b["part"],
            source_version_id=structure.version_id,
            parser_version=structure.parser_version,
        ))

    # 混在单元正文里的目录条目：单元照读，但这些段落如实列出（不静默混进剧情分析）
    toc_paragraphs = tuple(
        {"unit_id": u.unit_id, "node_id": u.node_id,
         "paragraph_ids": [pid for pid in u.paragraph_ids if pid in toc_ids]}
        for u in units
        if any(pid in toc_ids for pid in u.paragraph_ids))

    return UnitManifest(
        version_id=structure.version_id,
        text_hash="sha256:" + sha256_hex(text),
        parser_version=structure.parser_version,
        policy=policy,
        units=tuple(units),
        uncovered=tuple(uncovered),
        oversized=tuple(oversized),
        toc_paragraphs=toc_paragraphs,
        synthetic=synthetic,
    )
