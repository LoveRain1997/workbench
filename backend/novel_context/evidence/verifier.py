# -*- coding: utf-8 -*-
"""EvidenceVerifier（P2）：双重状态核验——source_integrity 与 claim_support 分开。

- ``source_integrity``（引用是真的吗）：入库时已由 ``verify_span`` 程序权威判定，
  本模块**复核并汇入 blockers**——integrity 不达标的证据绝不允许静默进入下游。
- ``claim_support``（这段原文支持这条事实吗）：程序只做**结构性**判定——
  fact.evidence_refs 指向的证据是否存在、integrity 是否达标（结构信息在
  ``ledger.fact_support`` 登记时就已带上）。语义支持（"这段原文是否真的
  证明这条事实"）非程序可判，如实标 ``unverified_semantics``，留给真实模型
  评测阶段（P6），**不伪造判定**。

``blockers``：核验不过却不允许静默通过的项目列表——Source Gate / 阶段验收按它拦截。
"""
from __future__ import annotations

from novel_context.evidence.repository import EvidenceLedger

# claim_support 状态（这段原文支持这条事实吗——程序只做结构性判定）
SUPPORT_STRUCTURAL_OK = "structural_ok"          # 结构闭合：fact/evidence 相互指向且 integrity 达标
SUPPORT_MISSING_EVIDENCE = "missing_evidence"    # fact.evidence_refs 指向的证据不存在
SUPPORT_UNVERIFIED_SEMANTICS = "unverified_semantics"  # 结构闭合，语义支持非程序可判——如实标注


class EvidenceVerifier:
    """对 EvidenceLedger 做双重状态核验（幂等：重复调用覆盖同一结果）。"""

    def __init__(self, novel, ledger: EvidenceLedger):
        self.novel = novel
        self.ledger = ledger
        self.blockers: list[str] = []

    def verify_all(self) -> dict:
        ref_ids = {ev.evidence_ref_id for ev in self.ledger.evidence}
        verified_ids = {ev.evidence_ref_id for ev in self.ledger.evidence
                        if ev.source_integrity.get("status") in ("verified", "loose_aligned")}
        # 1) 未决引用是 blocker：它们曾想进产物但两级核验都失败
        for p in self.ledger.pending_refs:
            self.blockers.append(
                f"证据未决：{p.get('evidence_ref_id')}（{p.get('unit_id')}）"
                f"{p.get('reason')}——{p.get('detail')}")
        # 2) fact 支持结构核验（basis_type 与 evidence_refs 在登记时已带上）
        for fact_id, support in self.ledger.fact_support.items():
            refs = list(support.get("evidence_refs") or ())
            if not refs:
                if (support.get("basis_type") or "").lower() in ("explicit", ""):
                    support.update(status=SUPPORT_MISSING_EVIDENCE,
                                   detail="explicit 事实没有 evidence_refs")
                    self.blockers.append(f"事实缺支持：{fact_id}（explicit）没有任何证据引用")
                else:
                    support.update(status=SUPPORT_UNVERIFIED_SEMANTICS,
                                   detail="推断类事实（inferred），无原文证据引用属预期")
                continue
            missing = [r for r in refs if r not in ref_ids]
            if missing:
                support.update(status=SUPPORT_MISSING_EVIDENCE,
                               detail=f"证据缺失：{'、'.join(missing)}")
                self.blockers.append(
                    f"事实缺支持：{fact_id} 引用了不存在的证据 {'、'.join(missing)}")
                continue
            weak = [r for r in refs if r not in verified_ids]
            if weak:
                support.update(status=SUPPORT_MISSING_EVIDENCE,
                               detail=f"证据未达 verified：{'、'.join(weak)}")
                self.blockers.append(
                    f"事实缺支持：{fact_id} 的证据 {'、'.join(weak)} 未通过源核验")
                continue
            support.update(status=SUPPORT_UNVERIFIED_SEMANTICS,
                           detail=f"结构闭合（{len(refs)} 条证据均 verified）；语义支持待真实模型评测")
        # 3) 单条证据的 claim_support 占位补齐（无 fact 归属的证据标独立可用）
        from dataclasses import replace
        for i, ev in enumerate(self.ledger.evidence):
            if not ev.claim_support.get("status"):
                self.ledger.evidence[i] = replace(
                    ev, claim_support={"status": SUPPORT_STRUCTURAL_OK,
                                       "detail": "证据本身核验通过；未挂接 fact"})
        return {"blockers": list(self.blockers)}

    def verify_fact(self, fact_id: str) -> dict:
        """单条事实的支持摘要（只读视图）。"""
        return dict(self.ledger.fact_support.get(fact_id) or {})
