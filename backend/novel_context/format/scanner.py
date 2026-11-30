# -*- coding: utf-8 -*-
"""Preliminary Scanner：候选标题与候选内容单元（P0-1E Step 0）。

**只扫描，不认定。**

本模块只回答两个问题：

1. 哪些行**长得像**标题（候选标题）；
2. 这些候选标题把原文切成了哪些**候选内容单元**。

它**不做语义分类**——不判断"这一行是幕还是章还是人物表"。
语义判定属于 LLM Format Discovery 产出的 :class:`DocumentFormatProfile`，
再由 Profile 驱动的结构解析器执行。

三者的职责边界必须清楚，否则会出现两套坐标规则和两套类型词表：

```
Scanner   说"第 11 行有 markdown 二级标题的形状 + 带中文编号词的形状"
Profile   说"这一类形状是 act"
Parser    说"第 11 行到第 40 行是一个 act 节点"
```

**坐标只由程序产生**：候选标题 ID（``HDG_xxx``）、行号、偏移区间
全部在本模块分配；模型只允许回填 ``candidate_heading_id``，
不允许自己造 ``start_offset`` / ``end_offset``。

偏移口径与 :mod:`novel_context.source.structure` 完全一致：
**规范化文本（canonical text）的 code point 区间**，
``end_offset`` 为开区间，不含行尾换行符。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 扫描器版本：识别形状的规则变了必须升版本，否则同一本书两次扫描结果不可比
# v2：分隔符行（`***` / `___` / `* * *`）不再被剥成空标题而丢失
SCANNER_VERSION = "format-scanner-v2"

HEADING_ID_PREFIX = "HDG"
UNIT_ID_PREFIX = "UNIT"

# 标题行长度上限（去空白后）——太长的多半是对白或正文
_MAX_TITLE_LEN = 60
# 候选单元预览长度（进 prompt 用）
_PREVIEW_LEN = 200

# ---- 形状信号（**不是** node_type） ----
SIGNAL_MARKDOWN = "markdown"                # markdown 标题（带级别）
SIGNAL_CN_NUMBERED = "cn_numbered"          # 第N章/幕/卷/节/回/部/篇/集
SIGNAL_ARABIC_NUMBERED = "arabic_numbered"  # 1. / 1、 / (1)
SIGNAL_EN_NUMBERED = "en_numbered"          # Chapter 1 / Part 2
SIGNAL_BRACKETED = "bracketed"              # 【…】[…]《…》整行
SIGNAL_KEYWORD = "keyword"                  # 行首命中已知特殊词
SIGNAL_SEPARATOR = "separator"              # 整行符号分隔符（场景切换标记）

# 标题行是否"像标题"的强信号——弱信号（如"短行"）不足以成为候选，
# 否则正文里的短句会被整篇误标。
_STRONG_SIGNALS = frozenset({
    SIGNAL_MARKDOWN, SIGNAL_CN_NUMBERED, SIGNAL_ARABIC_NUMBERED,
    SIGNAL_EN_NUMBERED, SIGNAL_BRACKETED, SIGNAL_KEYWORD, SIGNAL_SEPARATOR,
})

_CN_NUM_CHARS = "零一二三四五六七八九十百千两"
_CN_NUMBERED_RE = re.compile(rf"^第[{_CN_NUM_CHARS}0-9]{{1,8}}[章幕卷节回部篇集]")
_EN_NUMBERED_RE = re.compile(
    r"^(chapter|part|section|episode|book)\s+[0-9IVXLC]+", re.IGNORECASE)
_ARABIC_NUMBERED_RE = re.compile(r"^\(?[0-9]{1,4}[).、．]\s*\S")
_BRACKETED_RE = re.compile(r"^(【[^】]{1,40}】|\[[^\]]{1,40}\]|《[^》]{1,40}》)")
# 整行分隔符：同一符号重复 ≥3 次，符号之间允许夹空格（`***` / `* * *` / `———`）
_SEPARATOR_RE = re.compile(r"^([=\-*_~＊※#·•—])(?:[ \t]?\1){2,}[ \t]?$")
# 目录条目：标题后带引导点和页码（「第一章 启程 …… 1」）。与 structure.py 同一口径。
_TOC_ENTRY_RE = re.compile(r"[…\.．·・]{2,}\s*\d{1,5}$")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s*(.*)$")
_BLANK_LINE_RE = re.compile(r"^[ \t　]*$")
_TERMINAL_PUNCT = "。！？!?…；;：:，,"

# 已知特殊词（**只作形状信号**，具体 node_type 由 Profile 规则决定）
_SPECIAL_KEYWORDS = (
    "楔子", "序章", "序言", "序", "前言", "引子", "尾声", "终章", "后记",
    "番外", "外传", "附录", "附记", "参考资料", "作品相关", "作者的话",
    "完结感言", "人物表", "出场人物", "角色表", "主要人物", "登场人物",
    "人物介绍", "角色介绍", "简介", "内容简介", "故事简介", "正文",
    "故事正文", "目录", "序",
)

# 分隔符形状的符号集合（整行重复出现同一符号即视为分隔标记）
_SEPARATOR_CHARS = frozenset("=-*_~＊※#·•—")


@dataclass(frozen=True)
class CandidateHeading:
    """候选标题行：**形状**信息，不含语义类型。"""

    candidate_heading_id: str
    line_no: int
    start_offset: int
    end_offset: int
    raw: str
    title: str
    markdown_level: int | None
    signals: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "candidate_heading_id": self.candidate_heading_id,
            "line_no": self.line_no,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "raw": self.raw,
            "title": self.title,
            "markdown_level": self.markdown_level,
            "signals": list(self.signals),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CandidateHeading":
        return cls(
            candidate_heading_id=str(data.get("candidate_heading_id") or ""),
            line_no=int(data.get("line_no") or 0),
            start_offset=int(data.get("start_offset") or 0),
            end_offset=int(data.get("end_offset") or 0),
            raw=str(data.get("raw") or ""),
            title=str(data.get("title") or ""),
            markdown_level=data.get("markdown_level"),
            signals=tuple(data.get("signals") or ()),
        )


@dataclass(frozen=True)
class CandidateUnit:
    """候选内容单元：相邻候选标题之间的原文区间。

    单元边界规则（唯一口径）：

    - ``UNIT_001`` = ``[0, 首个候选标题.start)``——首个候选标题**之前**的内容；
      若首个候选标题就在 0 处，则不产生这个单元。
    - ``UNIT_{i+1}`` = ``[第 i 个候选标题.start, 第 i+1 个候选标题.start)``
      ——即"标题 + 它自己的内容"合成一个单元。

    这样单元既是**给模型读的连续片段**，也是**给解析器用的内容块**，
    两者口径一致，不会出现"模型读到的"和"解析出的"对不上。
    """

    unit_id: str
    index: int
    start_offset: int
    end_offset: int
    reason: str
    start_heading_id: str | None
    heading_ids: tuple[str, ...]
    text_preview: str

    def to_dict(self) -> dict:
        return {
            "unit_id": self.unit_id,
            "index": self.index,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "reason": self.reason,
            "start_heading_id": self.start_heading_id,
            "heading_ids": list(self.heading_ids),
            "text_preview": self.text_preview,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CandidateUnit":
        return cls(
            unit_id=str(data.get("unit_id") or ""),
            index=int(data.get("index") or 0),
            start_offset=int(data.get("start_offset") or 0),
            end_offset=int(data.get("end_offset") or 0),
            reason=str(data.get("reason") or ""),
            start_heading_id=data.get("start_heading_id"),
            heading_ids=tuple(data.get("heading_ids") or ()),
            text_preview=str(data.get("text_preview") or ""),
        )


@dataclass(frozen=True)
class ScanResult:
    """一次扫描的结果（绑定具体原文版本）。"""

    version_id: str
    scanner_version: str
    headings: tuple[CandidateHeading, ...] = ()
    units: tuple[CandidateUnit, ...] = ()
    stats: dict | None = None

    def heading_by_id(self, candidate_heading_id: str) -> CandidateHeading | None:
        for h in self.headings:
            if h.candidate_heading_id == candidate_heading_id:
                return h
        return None

    def unit_by_id(self, unit_id: str) -> CandidateUnit | None:
        for u in self.units:
            if u.unit_id == unit_id:
                return u
        return None

    def to_dict(self) -> dict:
        return {
            "version_id": self.version_id,
            "scanner_version": self.scanner_version,
            "candidate_headings": [h.to_dict() for h in self.headings],
            "candidate_units": [u.to_dict() for u in self.units],
            "stats": dict(self.stats or {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ScanResult":
        return cls(
            version_id=str(data.get("version_id") or ""),
            scanner_version=str(data.get("scanner_version") or SCANNER_VERSION),
            headings=tuple(CandidateHeading.from_dict(h)
                           for h in (data.get("candidate_headings") or [])),
            units=tuple(CandidateUnit.from_dict(u)
                        for u in (data.get("candidate_units") or [])),
            stats=dict(data.get("stats") or {}),
        )


# ---------------------------------------------------------------- 内部工具

def strip_markup(title: str) -> str:
    """去掉 markdown 强调号与首尾空白，保留可读标题（与 structure.py 同口径）。"""
    t = title.strip()
    t = re.sub(r"^#{1,6}\s*", "", t)
    t = t.strip("*_` \t　")
    return t.strip()


def line_spans(text: str) -> list[tuple[int, int, str]]:
    """逐行区间（含行内文本，不含换行符）。offset 为 code point。"""
    out: list[tuple[int, int, str]] = []
    pos = 0
    for raw in text.split("\n"):
        out.append((pos, pos + len(raw), raw))
        pos += len(raw) + 1
    return out


def _signals_for(raw: str, title: str, markdown_level: int | None) -> tuple[str, ...]:
    """判定一行携带哪些**形状**信号。"""
    sig: list[str] = []
    line = raw.strip()
    if markdown_level is not None:
        sig.append(SIGNAL_MARKDOWN)
    if _CN_NUMBERED_RE.match(title):
        sig.append(SIGNAL_CN_NUMBERED)
    if _ARABIC_NUMBERED_RE.match(title):
        sig.append(SIGNAL_ARABIC_NUMBERED)
    if _EN_NUMBERED_RE.match(line):
        sig.append(SIGNAL_EN_NUMBERED)
    if _BRACKETED_RE.match(title):
        sig.append(SIGNAL_BRACKETED)
    if _SEPARATOR_RE.match(line):
        sig.append(SIGNAL_SEPARATOR)
    if not markdown_level and any(title.startswith(k) for k in _SPECIAL_KEYWORDS):
        sig.append(SIGNAL_KEYWORD)
    return tuple(sig)


def shape_ok(raw: str, title: str, markdown_level: int | None) -> bool:
    """标题**形状**是否成立（非 markdown 行才要求不以句末标点收尾）。

    markdown 标题允许以问号收尾——真实书里 ``### 第一幕：早晨，谁来叫你起床？``
    就是合法标题。

    带引导点和页码的行（目录条目）不是标题：不排除的话，一本书的目录会被
    当成一串"章"，后面的格式侦察还要分神去处理这些空壳。
    """
    if not title or len(title) > _MAX_TITLE_LEN:
        return False
    if markdown_level is not None:
        return True
    if _TOC_ENTRY_RE.search(title):
        return False
    return title[-1] not in _TERMINAL_PUNCT


# ---------------------------------------------------------------- 扫描主流程

def scan_document(text: str, version_id: str) -> ScanResult:
    """扫描全文，产出候选标题与候选内容单元。

    **不做语义分类**：不产出 ``node_type``，也不判断"这是章还是幕"。
    """
    headings: list[CandidateHeading] = []
    total_lines = 0
    blank_lines = 0
    max_line_len = 0

    for idx, (start, end, raw) in enumerate(line_spans(text)):
        total_lines += 1
        stripped = raw.strip()
        max_line_len = max(max_line_len, len(stripped))
        if not stripped:
            blank_lines += 1
            continue

        md = _MD_HEADING_RE.match(stripped)
        if md:
            markdown_level = len(md.group(1))
            title = strip_markup(md.group(2))
            is_separator = False
        elif _SEPARATOR_RE.match(stripped):
            # 分隔符行：标记本身就是"标题"。**不能走 strip_markup**——
            # `***` / `___` 会被当成 markdown 强调号剥成空串，整行就丢了，
            # 而它们恰恰是小说里最常见的场景分隔符。
            markdown_level = None
            title = stripped
            is_separator = True
        else:
            markdown_level = None
            title = strip_markup(stripped)
            is_separator = False

        signals = _signals_for(stripped, title, markdown_level)
        if not (set(signals) & _STRONG_SIGNALS):
            continue
        # 分隔符行不受"标题形状"约束（它本来就不是文字标题）
        if not is_separator and not shape_ok(stripped, title, markdown_level):
            continue

        headings.append(CandidateHeading(
            candidate_heading_id=f"{HEADING_ID_PREFIX}_{len(headings) + 1:03d}",
            line_no=idx + 1,
            start_offset=start,
            end_offset=end,
            raw=raw,
            title=title,
            markdown_level=markdown_level,
            signals=signals,
        ))

    units = _build_units(text, headings)
    stats = {
        "total_lines": total_lines,
        "blank_lines": blank_lines,
        "max_line_len": max_line_len,
        "candidate_heading_count": len(headings),
        "candidate_unit_count": len(units),
        "char_count": len(text),
    }
    return ScanResult(
        version_id=version_id,
        scanner_version=SCANNER_VERSION,
        headings=tuple(headings),
        units=tuple(units),
        stats=stats,
    )


def _build_units(text: str, headings: list[CandidateHeading]) -> list[CandidateUnit]:
    """按候选标题切候选内容单元（口径见 :class:`CandidateUnit` 文档）。"""
    units: list[CandidateUnit] = []

    if headings and headings[0].start_offset > 0:
        units.append(CandidateUnit(
            unit_id=f"{UNIT_ID_PREFIX}_{len(units) + 1:03d}",
            index=len(units) + 1,
            start_offset=0,
            end_offset=headings[0].start_offset,
            reason="首个候选标题之前",
            start_heading_id=None,
            heading_ids=(),
            text_preview=text[0:headings[0].start_offset][:_PREVIEW_LEN],
        ))

    for i, h in enumerate(headings):
        end = headings[i + 1].start_offset if i + 1 < len(headings) else len(text)
        units.append(CandidateUnit(
            unit_id=f"{UNIT_ID_PREFIX}_{len(units) + 1:03d}",
            index=len(units) + 1,
            start_offset=h.start_offset,
            end_offset=end,
            reason=f"候选标题 {h.candidate_heading_id} 之后的内容",
            start_heading_id=h.candidate_heading_id,
            heading_ids=(h.candidate_heading_id,),
            text_preview=text[h.start_offset:end][:_PREVIEW_LEN],
        ))

    return units


def select_sample_units(
    scan: ScanResult,
    *,
    narrative_unit_count: int = 2,
    max_preview: int = _PREVIEW_LEN,
) -> list[CandidateUnit]:
    """选给模型看的样本单元。

    默认取**开篇单元 + 最早 N 个候选叙事单元**。
    注意：第一轮尚未建立章节结构，**不能依赖 ``chapter_id`` 取前两章**——
    只能先用轻量扫描定位候选标题，再由模型判断哪些是真正的内容单元。
    """
    if not scan.units:
        return []
    front = scan.units[0]
    out: list[CandidateUnit] = []
    if front.start_heading_id is None or front.heading_ids:
        out.append(front)
    for u in scan.units[1:]:
        if len(out) >= narrative_unit_count + 1:
            break
        out.append(u)
    if not out:
        out = [front]
    return [
        CandidateUnit(
            unit_id=u.unit_id, index=u.index,
            start_offset=u.start_offset, end_offset=u.end_offset,
            reason=u.reason, start_heading_id=u.start_heading_id,
            heading_ids=u.heading_ids,
            text_preview=u.text_preview[:max_preview],
        )
        for u in out
    ]
