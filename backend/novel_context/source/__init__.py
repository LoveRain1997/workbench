# -*- coding: utf-8 -*-
"""原文层：版本、结构树、Span、存储。"""

from novel_context.source.spans import (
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
    NODE_TYPES,
    PARSER_VERSION,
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
    "MAPPING_AMBIGUOUS",
    "MAPPING_EXACT",
    "MAPPING_PARTIAL",
    "MAPPING_STATUSES",
    "MAPPING_UNMAPPED",
    "NODE_TYPES",
    "PARSER_VERSION",
    "EvidenceSpan",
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
    "detect_headings",
    "display_id_for",
    "load_volume_files",
    "make_span",
    "map_volume",
    "map_volumes",
    "map_volumes_from_dir",
    "rebind_span",
    "relocate_span",
    "segment_chapters",
    "segment_paragraphs",
    "store_for_book",
    "utc_now_iso",
    "verify_span",
    "version_id_for",
]
