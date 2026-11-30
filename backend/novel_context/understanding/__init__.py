# -*- coding: utf-8 -*-
"""Novel Context Engine · 理解层（P1，契约 Rev.1.1）。

**它不是第六个生产阶段。** 五阶段继续负责业务生产；本包把原文读成
可回溯、可增量、可重放的理解结果，供后面的证据体系与上下文组装使用。

```
IndexedNovel（P0 原文层）
   │  build_analysis_units        结构树 → 分析单元（最细的叙事节点）
   ▼
AnalysisUnit ── read_unit_semantics ──▶ SemanticUnitAnalysis     语义缓存（与版本无关）
   │                                        │ bind_unit_analysis
   │                                        ▼
   └────────────────────────────▶ NarrativeUnitAnalysis        绑定到具体版本
                                            │  EvidenceRef → Span → 原文
                                            ▼
                              GlobalStoryMap / Relation / CharacterState
```

三条不可协商的边界：P1 只产出候选（恒为 ``candidate`` / ``pending``）；
叙事顺序与故事内时间分开存；模型不产生坐标与 ID。
"""

from novel_context.understanding.cache import (
    aggregate_hash,
    digest_fingerprint,
    estimate_tokens,
    semantic_cache_key,
)
from novel_context.understanding.evidence import (
    AMBIGUOUS,
    NOT_FOUND,
    RESOLVED,
    RESOLVED_IN_UNIT,
    EvidenceResolver,
)
from novel_context.understanding.model import ModelGateway, as_gateway
from novel_context.understanding.registry import (
    EntityDeclaration,
    EntityRegistry,
    validate_merge_request,
)
from novel_context.understanding.schema import (
    ANALYSIS_TYPES,
    CharacterMention,
    CharacterState,
    Concealment,
    Evidence,
    Event,
    EvidenceRef,
    Fact,
    GlobalStoryMap,
    NarrativeUnitAnalysis,
    NovelEntity,
    Relation,
    validate_cross_unit_state,
    validate_global_map,
    validate_provenance,
    validate_unit_analysis,
)
from novel_context.understanding.service import (
    UNDERSTAND_STEPS,
    ReadingPolicy,
    UnderstandingContext,
    changed_units,
    dirty_scope,
    load_analyses,
    load_cache_index,
    load_evidence_refs,
    load_manifest,
    load_registry,
    read_unit,
    read_units,
    rebind_evidence,
    resolve_entities,
    understand,
)
from novel_context.understanding.store import UnderstandingStore
from novel_context.understanding.unit_reader import (
    SemanticUnitAnalysis,
    read_unit_semantics,
)
from novel_context.understanding.units import (
    AnalysisUnit,
    UnitManifest,
    UnitPolicy,
    build_analysis_units,
)
# 跨单元步骤：放在 service 之后导入（它们在模块级引用 service 的上下文类型）
from novel_context.understanding.global_reader import (  # noqa: E402
    ContextBudgetExceeded,
    load_global,
    read_global,
)
from novel_context.understanding.reconciler import (  # noqa: E402
    load_reconciliation,
    reconcile,
)
from novel_context.understanding.relations import (  # noqa: E402
    build_relations,
    load_relations,
)
from novel_context.understanding.states import (  # noqa: E402
    extract_states,
    load_states,
)

__all__ = [
    "AMBIGUOUS", "NOT_FOUND", "RESOLVED", "RESOLVED_IN_UNIT",
    "ANALYSIS_TYPES", "AnalysisUnit", "CharacterMention", "CharacterState", "Concealment",
    "ContextBudgetExceeded",
    "EntityDeclaration", "EntityRegistry", "Event", "Evidence", "EvidenceRef", "EvidenceResolver",
    "Fact", "GlobalStoryMap", "ModelGateway", "NarrativeUnitAnalysis", "NovelEntity",
    "ReadingPolicy", "Relation", "SemanticUnitAnalysis", "UNDERSTAND_STEPS",
    "UnderstandingContext", "UnderstandingStore", "UnitManifest", "UnitPolicy",
    "aggregate_hash", "as_gateway", "build_analysis_units", "build_relations", "changed_units",
    "digest_fingerprint", "dirty_scope", "estimate_tokens", "extract_states",
    "load_analyses", "load_cache_index", "load_evidence_refs", "load_global",
    "load_manifest", "load_registry", "load_reconciliation", "load_relations", "load_states",
    "read_global", "read_unit", "read_units", "read_unit_semantics", "rebind_evidence",
    "reconcile", "resolve_entities", "semantic_cache_key", "understand",
    "validate_cross_unit_state", "validate_global_map", "validate_merge_request",
    "validate_provenance", "validate_unit_analysis",
]
