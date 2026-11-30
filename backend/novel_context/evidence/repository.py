# -*- coding: utf-8 -*-
"""EvidenceRepository（P2）：理解产物的引用候选 → 正式证据实体（入库即严格核验）。

入库规则（验收红线）：
- ``EvidenceRef`` 的 ``span_id`` 指向 resolver（P1）生成的 Span；入库时用
  ``verify_span`` 严格校验（版本一致/区间合法/指纹相符），**通过才产生 Evidence**；
- 严格失败时走一次宽松定位重试（``loose_match``）——对齐回原句后重建 Span，
  重建 Span **仍须严格通过**，标 ``loose_aligned``（如实的降级，不是伪装成逐字）；
- 两级都失败 → 不产生 Evidence，引用记入 ``pending_refs``（待修复轮回灌），不静默。

产物落盘：``understanding/<version_id>/evidence.json``（EvidenceLedger）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from novel_context.evidence import loose_match
from novel_context.source.spans import EvidenceSpan, make_span, verify_span
from novel_context.understanding.schema import Evidence, EvidenceRef
from novel_context.understanding.store import UnderstandingStore

# source_integrity 状态（引用是真的吗——程序权威，无灰色地带）
INTEGRITY_VERIFIED = "verified"            # 严格 Span 校验通过（逐字）
INTEGRITY_LOOSE_ALIGNED = "loose_aligned"  # 宽松对齐回原句，重建 Span 严格通过
INTEGRITY_UNRESOLVED = "unresolved"        # 两级都失败（不产生 Evidence，进 pending）

# claim_support 状态常量归位于 verifier（领域归属）；repository 顶层不 import verifier
# 类（避免循环），finalize() 内延迟导入。SUPPORT_* 经 __init__ 从 verifier 导出。


@dataclass
class EvidenceLedger:
    """一个原文版本的全部证据 + 事实支持索引 + 未决引用。"""
    version_id: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    fact_support: dict = field(default_factory=dict)      # fact_id -> claim_support 摘要
    pending_refs: list[dict] = field(default_factory=list)  # 未解决引用（修复轮回灌依据）
    stats: dict = field(default_factory=dict)

    def by_ref(self, evidence_ref_id: str) -> Evidence | None:
        for ev in self.evidence:
            if ev.evidence_ref_id == evidence_ref_id:
                return ev
        return None

    def to_dict(self) -> dict:
        return {
            "version_id": self.version_id,
            "evidence": [e.to_dict() for e in self.evidence],
            "fact_support": self.fact_support,
            "pending_refs": list(self.pending_refs),
            "stats": self.stats,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "EvidenceLedger":
        d = d or {}
        return cls(
            version_id=str(d.get("version_id") or ""),
            evidence=[Evidence.from_dict(e) for e in d.get("evidence") or []],
            fact_support=dict(d.get("fact_support") or {}),
            pending_refs=[dict(x) for x in d.get("pending_refs") or []],
            stats=dict(d.get("stats") or {}),
        )


class EvidenceRepository:
    """证据入库：引用候选（pending）→ 严格核验 → 正式 Evidence。"""

    def __init__(self, novel, ustore: UnderstandingStore):
        self.novel = novel              # IndexedNovel（canonical_text / version_id / store / structure）
        self.ustore = ustore
        self.text = novel.canonical_text
        self._ledger = EvidenceLedger(version_id=novel.version_id)
        self._counter = 0

    # ---- 入库 ----

    def ingest_analysis(self, analysis) -> dict:
        """吃一份单元分析：逐 EvidenceRef 严格核验入库，登记 facts。

        返回单元级统计（入库/宽松/未决计数）。
        """
        saved = loose = pending = 0
        for ref in analysis.evidence_refs:
            outcome = self._ingest_ref(ref, unit_id=analysis.unit_id)
            if outcome == INTEGRITY_VERIFIED:
                saved += 1
            elif outcome == INTEGRITY_LOOSE_ALIGNED:
                loose += 1
            else:
                pending += 1
        for fact in analysis.facts:
            self._ledger.fact_support.setdefault(fact.fact_id, {
                "status": None, "detail": "", "unit_id": analysis.unit_id,
                "basis_type": fact.basis_type,
                "evidence_refs": list(fact.evidence_refs or ())})
        st = self._ledger.stats
        for k, v in {"saved": saved, "loose": loose, "pending": pending,
                     "refs": len(analysis.evidence_refs)}.items():
            st[k] = st.get(k, 0) + v
        return {"saved": saved, "loose": loose, "pending": pending}

    def _ingest_ref(self, ref: EvidenceRef, *, unit_id: str) -> str:
        """单条引用入库；返回 source_integrity 结果。失败不静默——进 pending_refs。"""
        span = self._resolve_span(ref)
        check = (verify_span(self.text, span, source_version_id=self.novel.version_id)
                 if span is not None else None)
        if check is not None and check.ok:
            return self._admit(ref, span, INTEGRITY_VERIFIED, unit_id)
        # 严格失败 → 宽松定位重试（一次；重建 Span 仍须严格通过）
        aligned = loose_match.align_quote_to_text(ref.quote, self.text)
        if aligned is not None:
            sentence, start, end = aligned
            try:
                rebuilt = make_span(self.text, start, end,
                                    node_id=self._node_of(start),
                                    source_version_id=self.novel.version_id)
                if verify_span(self.text, rebuilt,
                               source_version_id=self.novel.version_id).ok:
                    return self._admit(ref, rebuilt, INTEGRITY_LOOSE_ALIGNED, unit_id)
            except ValueError:
                pass
        self._ledger.pending_refs.append({
            "evidence_ref_id": ref.evidence_ref_id, "unit_id": unit_id,
            "paragraph_id": ref.paragraph_id, "quote": ref.quote,
            "evidence_role": ref.evidence_role,
            "reason": (check.failure_code if check is not None else "SPAN_MISSING"),
            "detail": (check.detail if check is not None else "span 不存在且段落定位失败"),
        })
        return INTEGRITY_UNRESOLVED

    def _resolve_span(self, ref: EvidenceRef) -> EvidenceSpan | None:
        """引用 → Span：优先 span_id 反查已落盘 Span，其次按段落定位重建。"""
        if ref.span_id:
            span = self.novel.store.load_span(self.novel.version_id, ref.span_id)
            if span is not None:
                return span
        para = self.novel.structure.paragraph_by_id(ref.paragraph_id)
        if para is None or not ref.quote:
            return None
        seg = self.text[para.start_offset:para.end_offset]
        pos = seg.find(ref.quote)
        if pos < 0:
            return None
        try:
            return make_span(self.text, para.start_offset + pos,
                             para.start_offset + pos + len(ref.quote),
                             node_id=para.node_id,
                             source_version_id=self.novel.version_id)
        except ValueError:
            return None

    def _node_of(self, offset: int) -> str:
        for node in self.novel.structure.nodes:
            if node.start_offset <= offset < node.end_offset:
                return node.node_id
        return "NODE_?"

    def _admit(self, ref: EvidenceRef, span: EvidenceSpan, integrity: str, unit_id: str) -> str:
        self._counter += 1
        ev = Evidence(
            evidence_id=f"EVI_{self._counter:04d}",
            evidence_ref_id=ref.evidence_ref_id,
            span_id=span.span_id,
            fact_id="",
            evidence_role=ref.evidence_role,
            source_integrity={"status": integrity, "span_id": span.span_id,
                              "quote_hash": span.quote_hash},
            claim_support={"status": None, "detail": ""},
        )
        self._ledger.evidence.append(ev)
        self.novel.store.save_span(self.novel.version_id, span)
        return integrity

    # ---- 核验 + 持久化 ----

    def finalize(self) -> EvidenceLedger:
        """入库完成后：claim_support 结构性核验 + 汇总统计。落盘前调用。"""
        from novel_context.evidence.verifier import EvidenceVerifier  # 延迟导入防循环
        verifier = EvidenceVerifier(self.novel, self._ledger)
        verifier.verify_all()
        counts: dict = {}
        for ev in self._ledger.evidence:
            s = ev.source_integrity.get("status")
            counts[s] = counts.get(s, 0) + 1
        self._ledger.stats["integrity"] = counts
        self._ledger.stats["pending_refs"] = len(self._ledger.pending_refs)
        self._ledger.stats["blockers"] = verifier.blockers
        return self._ledger

    def save(self) -> Path:
        """落盘 evidence.json（原子写由 UnderstandingStore.write_json 承担）。"""
        return self.ustore.write_json(
            self.ustore.evidence_path(self.novel.version_id), self._ledger.to_dict())

    def ledger(self) -> EvidenceLedger:
        return self._ledger


def load_ledger(novel, ustore: UnderstandingStore) -> EvidenceLedger | None:
    """读回已落盘的证据账本；没有返回 None。"""
    path = ustore.evidence_path(novel.version_id)
    if not path.is_file():
        return None
    return EvidenceLedger.from_dict(ustore.read_json(path))
