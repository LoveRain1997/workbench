# -*- coding: utf-8 -*-
"""Evidence Resolver（P1-1 / 契约 §3.1）：段落 + 逐字引用 → Span → EvidenceRef。

**模型不产生坐标。** 模型只给"第几段 + 逐字引用"；偏移、Span、EvidenceRef ID
全部由本模块产生，并立即用 P0 的 ``make_span`` 落成可校验的 Span
（指纹 + 前后锚点 + 版本绑定）。

定位规则（逐级，**任何一级都不接受"看起来差不多"**）：

1. 段落号不在本单元内 → ``bad_paragraph``；
2. 引用在**模型指定的段落内**恰好命中一次 → ``resolved``；
3. 多处命中 → ``ambiguous``（**不猜**：交回修复轮，要一段带更多上下文的引用）；
4. 指定段落里没有，但在**本单元正文内唯一命中** → ``resolved_in_unit``
   （模型把段落号写错了；位置是逐字验证过的，如实标注并告警）；
5. 其余 → ``not_found``。**不得补造原文位置**——没有 EvidenceRef，只留告警。

"逐字"相对**规范化文本**（canonical text），与 P0 的位置协议同一坐标系。

段落号是**单元内相对编号**（``P01`` …），不是全书 ``PAR_xxx``：
这样模型看到的提示词、以及它给出的引用，都与单元在全书的**位置无关**——
前面插入一章只是让后面的单元平移，缓存的语义结果照样能重新绑定。
"""

from __future__ import annotations

from dataclasses import dataclass

from novel_context.source.spans import EvidenceSpan, make_span
from novel_context.understanding.schema import VERIFICATION_PENDING, EvidenceRef
from novel_context.understanding.units import AnalysisUnit

RESOLVED = "resolved"
RESOLVED_IN_UNIT = "resolved_in_unit"
AMBIGUOUS = "ambiguous"
NOT_FOUND = "not_found"
BAD_PARAGRAPH = "bad_paragraph"
EMPTY_QUOTE = "empty_quote"

UNRESOLVED_STATUSES = (AMBIGUOUS, NOT_FOUND, BAD_PARAGRAPH, EMPTY_QUOTE)


def paragraph_label(paragraph_index: int) -> str:
    """给模型看的段落标签（单元内相对编号，1 起）。"""
    return f"P{paragraph_index:02d}"


def parse_paragraph_label(label) -> int | None:
    """把模型给的段落标签解析成单元内序号；解析不出返回 ``None``。"""
    if isinstance(label, bool):
        return None
    if isinstance(label, int):
        return label
    s = str(label or "").strip().upper()
    if s.startswith("P"):
        s = s[1:]
    try:
        return int(s)
    except ValueError:
        return None


def _find_all(haystack: str, needle: str) -> list[int]:
    out: list[int] = []
    idx = haystack.find(needle)
    while idx != -1:
        out.append(idx)
        idx = haystack.find(needle, idx + 1)
    return out


@dataclass(frozen=True)
class CitationResolution:
    status: str
    evidence_ref: EvidenceRef | None = None
    span: EvidenceSpan | None = None
    detail: str = ""

    @property
    def resolved(self) -> bool:
        return self.status in (RESOLVED, RESOLVED_IN_UNIT)


class EvidenceResolver:
    """对一个分析单元做引用定位。用完即弃——每个单元、每个版本各建一个。"""

    def __init__(self, canonical_text: str, *, unit: AnalysisUnit, structure,
                 source_version_id: str):
        self.text = canonical_text
        self.unit = unit
        self.source_version_id = source_version_id
        # 单元内段落，顺序 = 模型看到的 P01..Pnn
        self.paragraphs = [structure.paragraph_by_id(pid) for pid in unit.paragraph_ids]
        self._counter = 0

    @property
    def start(self) -> int:
        return self.unit.start_offset

    @property
    def end(self) -> int:
        return self.unit.end_offset

    def resolve(self, paragraph_index, quote, *, evidence_role: str,
                note: str = "") -> CitationResolution:
        """定位一条引用。``paragraph_index`` 是单元内段落序号（1 起）。"""
        q = (quote or "").strip()
        if not q:
            return CitationResolution(EMPTY_QUOTE, detail="引用为空")

        para = None
        if isinstance(paragraph_index, int) and 1 <= paragraph_index <= len(self.paragraphs):
            para = self.paragraphs[paragraph_index - 1]
        if para is not None:
            ptext = self.text[para.start_offset:para.end_offset]
            hits = _find_all(ptext, q)
            if len(hits) == 1:
                return self._make(para, para.start_offset + hits[0], q,
                                  RESOLVED, evidence_role, note)
            if len(hits) > 1:
                return CitationResolution(
                    AMBIGUOUS, detail=f"在 {paragraph_label(paragraph_index)} 内命中 "
                                      f"{len(hits)} 处，无法消歧——不猜")
        elif isinstance(paragraph_index, int):
            return CitationResolution(
                BAD_PARAGRAPH, detail=f"段落号 {paragraph_index} 不在本单元内"
                                      f"（共 {len(self.paragraphs)} 段）")

        # 指定段落里没有（或没给段落号）：在本单元正文里找**唯一**命中
        window = self.text[self.start:self.end]
        unit_hits = _find_all(window, q)
        if len(unit_hits) == 1:
            abs_start = self.start + unit_hits[0]
            owner = self._owner_of(abs_start)
            detail = "模型给的段落里没有这段引用；在本单元正文内唯一命中，已逐字核验"
            return self._make(owner, abs_start, q, RESOLVED_IN_UNIT, evidence_role, note,
                              detail=detail)
        if len(unit_hits) > 1:
            return CitationResolution(
                AMBIGUOUS, detail=f"在本单元内命中 {len(unit_hits)} 处，无法消歧——不猜")
        return CitationResolution(
            NOT_FOUND, detail="引用在本单元正文中逐字查找无命中（unresolved_evidence）")

    def _owner_of(self, abs_start: int):
        for p in self.paragraphs:
            if p.start_offset <= abs_start < p.end_offset:
                return p
        return self.paragraphs[0] if self.paragraphs else None

    def _make(self, para, abs_start: int, quote: str, status: str, evidence_role: str,
              note: str, *, detail: str = "") -> CitationResolution:
        self._counter += 1
        span = make_span(
            self.text, abs_start, abs_start + len(quote),
            node_id=para.node_id, source_version_id=self.source_version_id)
        ref = EvidenceRef(
            evidence_ref_id=f"EREF_{self.unit.ordinal:03d}_{self._counter:04d}",
            span_id=span.span_id, unit_id=self.unit.unit_id,
            paragraph_id=para.paragraph_id, quote=quote,
            evidence_role=evidence_role or "context_evidence",
            verification_status=VERIFICATION_PENDING, note=note,
        )
        return CitationResolution(status, evidence_ref=ref, span=span, detail=detail)


def collect_evidence(resolutions: list[CitationResolution]):
    """把一批定位结果拆成 ``(EvidenceRef 列表, Span 列表, 未解决项列表)``。"""
    refs = [r.evidence_ref for r in resolutions if r.evidence_ref is not None]
    spans = [r.span for r in resolutions if r.span is not None]
    unresolved = [
        {"status": r.status, "detail": r.detail}
        for r in resolutions if not r.resolved
    ]
    return refs, spans, unresolved
