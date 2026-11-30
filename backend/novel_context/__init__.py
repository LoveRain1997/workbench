# -*- coding: utf-8 -*-
"""Novel Context Engine —— 面向长篇小说改编的上下文基础设施。

**它不是第六个生产阶段。** 五阶段（outline → characters → art → script →
storyboard）继续负责业务生产；本包提供原文定位、格式理解、内容理解与证据能力。

已落地范围：

- **P0 原文版本与定位**（:mod:`novel_context.positions`、:mod:`novel_context.source`）
  文本三态与三指纹、内容寻址的版本与原子发布、带层级的结构树、
  Span 的创建 / 核验 / 重定位与版本错配检测、Node 分卷 ↔ 结构节点映射。
- **P0-1E 文档格式侦察**（:mod:`novel_context.format`）
  Preliminary Scanner → 受限规则编译 → DocumentFormatProfile → Profile 驱动的结构解析，
  以及五种文档格式 × 7 项指标的评测。
- **P1 理解层**（:mod:`novel_context.understanding`，契约 Rev.1.1）
  Analysis Unit、Unit Reader、语义缓存与版本绑定、跨单元关系、人物状态、
  Global Reader、全书校准。
- **P2 证据 / P3 检索 / P4 Context Builder**（:mod:`novel_context.evidence`、
  :mod:`novel_context.retrieval`、:mod:`novel_context.context`）
  证据库（严格 Span 校验）、混合检索（BM25 / 实体 / RRF）、上下文组装（预算 / 清单 / 策略）。

P5（runner ``context_policy`` 收口点）在 ``pipeline/submissions/runner.py``——声明驱动，
未声明行为逐字节不变。真实模型评测（P1-8）未做：所有 LLM 步骤只用假模型验证过。
接口边界见 docs/NOVEL-CONTEXT-ENGINE.md（四份契约/审计/侦察/计划文档合并）。

命令行：``python -m novel_context --help``。
"""

from novel_context.positions import (
    NORMALIZATION_VERSION,
    CanonicalSource,
    decode_source,
    decode_text,
    from_utf16_offsets,
    hash_matches,
    normalize_text,
    quote_hash,
    sha256_bytes,
    sha256_hex,
    to_utf16_offsets,
)
from novel_context.source.spans import (
    ANCHOR_LEN,
    EvidenceSpan,
    RelocationResult,
    SpanCheck,
    make_span,
    rebind_span,
    relocate_span,
    verify_span,
)
from novel_context.source.store import NovelContextStore, store_for_book
from novel_context.source.structure import (
    BARRIER_NODE_TYPES,
    LEAVES_BARRIER_TYPES,
    NODE_ACT,
    NODE_APPENDIX,
    NODE_BODY_ROOT,
    NODE_CHARACTER_REF,
    NODE_CHAPTER,
    NODE_DOCUMENT,
    NODE_EPILOGUE,
    NODE_EXTRA,
    NODE_PROLOGUE,
    NODE_SCENE,
    NODE_SECTION,
    NODE_TYPES,
    NODE_UNKNOWN,
    NODE_VOLUME,
    PARSER_VERSION,
    PROFILE_PARSER_VERSION,
    NovelStructure,
    Paragraph,
    StructuralNode,
    build_structure,
    detect_headings,
    segment_chapters,
    segment_paragraphs,
)
from novel_context.source.version import (
    NovelVersion,
    build_version,
    display_id_for,
    utc_now_iso,
    version_id_for,
)
from novel_context.source.volume_mapping import (
    MAPPING_AMBIGUOUS,
    MAPPING_EXACT,
    MAPPING_PARTIAL,
    MAPPING_STATUSES,
    MAPPING_UNMAPPED,
    VolumeMapping,
    load_volume_files,
    map_volume,
    map_volumes,
    map_volumes_from_dir,
)

__all__ = [
    "ANCHOR_LEN",
    "BARRIER_NODE_TYPES",
    "CanonicalSource",
    "EvidenceSpan",
    "LEAVES_BARRIER_TYPES",
    "MAPPING_AMBIGUOUS",
    "MAPPING_EXACT",
    "MAPPING_PARTIAL",
    "MAPPING_STATUSES",
    "MAPPING_UNMAPPED",
    "NODE_ACT",
    "NODE_APPENDIX",
    "NODE_BODY_ROOT",
    "NODE_CHAPTER",
    "NODE_CHARACTER_REF",
    "NODE_DOCUMENT",
    "NODE_EPILOGUE",
    "NODE_EXTRA",
    "NODE_PROLOGUE",
    "NODE_SCENE",
    "NODE_SECTION",
    "NODE_TYPES",
    "NODE_UNKNOWN",
    "NODE_VOLUME",
    "NORMALIZATION_VERSION",
    "PARSER_VERSION",
    "PROFILE_PARSER_VERSION",
    "NovelContextStore",
    "NovelStructure",
    "NovelVersion",
    "Paragraph",
    "RelocationResult",
    "SpanCheck",
    "StructuralNode",
    "VolumeMapping",
    "build_structure",
    "build_version",
    "decode_source",
    "decode_text",
    "detect_headings",
    "display_id_for",
    "from_utf16_offsets",
    "hash_matches",
    "load_volume_files",
    "make_span",
    "map_volume",
    "map_volumes",
    "map_volumes_from_dir",
    "normalize_text",
    "quote_hash",
    "rebind_span",
    "relocate_span",
    "segment_chapters",
    "segment_paragraphs",
    "sha256_bytes",
    "sha256_hex",
    "store_for_book",
    "to_utf16_offsets",
    "utc_now_iso",
    "verify_span",
    "version_id_for",
]
