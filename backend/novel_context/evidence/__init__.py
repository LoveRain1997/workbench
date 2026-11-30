# -*- coding: utf-8 -*-
"""证据体系（P2）：证据入库 → 双状态核验 → 源门拦截。

分层（契约 §3.1 / P2）：
- ``repository``：EvidenceRepository——理解产物里的 EvidenceRef（``pending``）升格为
  正式 ``Evidence`` 实体。入库一律走 P0 Span 严格校验（``verify_span``），
  核验不过的引用**不产生 Evidence**，只留未决告警——不许静默通过。
- ``verifier``：EvidenceVerifier——对入库证据做**双重状态**核验：
  ``source_integrity``（引用是真的吗：版本一致/区间合法/指纹相符，程序权威）
  与 ``claim_support``（这段原文支持这条事实吗：程序只做结构性检查，
  语义支持判定如实标 ``unverified_semantics``，不伪造）。
- ``loose_match``：宽松匹配启发式（与 ``runner.py`` 的引文对齐同源）——
  **只用于定位重试**：严格校验失败后尝试把引文对齐回原句并重建 Span，
  重建后的 Span 仍须严格通过才算 ``loose_aligned``。它永不替代严格校验。

验收红线（P2）：任何进入产物的原文引用都能被程序核验；核验不过的不许静默通过。
"""
from novel_context.evidence.loose_match import align_quote_to_text, normalize_for_match  # noqa: F401
from novel_context.evidence.repository import (  # noqa: F401
    INTEGRITY_LOOSE_ALIGNED,
    INTEGRITY_UNRESOLVED,
    INTEGRITY_VERIFIED,
    EvidenceLedger,
    EvidenceRepository,
    load_ledger,
)
from novel_context.evidence.verifier import (  # noqa: F401
    SUPPORT_MISSING_EVIDENCE,
    SUPPORT_STRUCTURAL_OK,
    SUPPORT_UNVERIFIED_SEMANTICS,
    EvidenceVerifier,
)

