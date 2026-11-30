# -*- coding: utf-8 -*-
"""文档格式侦察（P0-1E）。

**只回答"这本书是怎么组织的"，不回答"讲了什么"。**

```
Scanner（程序）      候选标题 / 候选内容单元 —— 只报形状，不做语义分类
   ↓
Discovery（模型）    受限 rule_type + 字段 —— 不产出坐标、不产出正则
   ↓
Compiler（程序）    受限规则 → 可执行匹配器 —— 不可靠规则进 uncertain
   ↓
Profile（数据）      DocumentFormatProfile + InitialStoryProfile
   ↓
Parser（程序）      按 Profile 解析结构树 —— 内置固定规则兜底
```

**格式侦察不产出分析单元**——"哪些结构值得独立交给模型阅读"
是 P1 Analysis Unit Builder 的职责，两者不得互相越界。
"""

from __future__ import annotations

from novel_context.format.compiler import (
    COMPILER_VERSION,
    KIND_HEADING,
    KIND_SEPARATOR,
    KNOWN_SPECIAL_KEYWORDS,
    RULE_EXACT_HEADING,
    RULE_KEYWORD_HEADING,
    RULE_KNOWN_SPECIAL_SECTION,
    RULE_MARKDOWN_HEADING,
    RULE_NUMBERED_HEADING,
    RULE_SCENE_SEPARATOR,
    RULE_TYPES,
    SEPARATOR_MARKERS,
    STATUS_COMPILED,
    STATUS_REJECTED,
    STATUS_UNCERTAIN,
    CompiledRule,
    RuleCompileError,
    RuleSet,
    compile_rule,
    compile_rules,
    rule_matches,
)
from novel_context.format.discovery import (
    DISCOVERY_PROMPT_REVISION,
    DISCOVERY_SYSTEM_PROMPT,
    DiscoveryResult,
    FeedbackRegion,
    ModelCaller,
    ParsedDiscovery,
    StructureReport,
    build_discovery_prompt,
    build_feedback_prompt,
    discover_format,
    parse_discovery_response,
    refine_with_feedback,
    select_feedback_regions,
    validate_structure,
)
from novel_context.format.profile import (
    EVIDENCE_ID_PREFIX,
    PROFILE_ID_PREFIX,
    PROFILE_SCHEMA_REVISION,
    SCOPE_ENTITY_CANDIDATES,
    SCOPE_GLOBAL_CONTEXT,
    DocumentFormatProfile,
    InitialStoryProfile,
    QuotedEvidence,
    compute_profile_cache_key,
    make_quoted_evidence,
    resolve_quote,
    sample_manifest_hash,
    unit_context_dependencies,
    uncertain_patterns_from_rule_set,
    validate_initial_story_profile,
    validate_profile,
)
from novel_context.format.scanner import (
    SCANNER_VERSION,
    CandidateHeading,
    CandidateUnit,
    ScanResult,
    scan_document,
    select_sample_units,
)
from novel_context.format.samples import SAMPLES, SAMPLES_BY_ID, FormatSample
from novel_context.format.benchmark import (
    BENCHMARK_VERSION,
    PATH_FIXED,
    PATH_PROFILE,
    SampleResult,
    evaluate,
    format_table,
    run_benchmark,
    summarize,
)

__all__ = [
    # scanner
    "SCANNER_VERSION", "CandidateHeading", "CandidateUnit", "ScanResult",
    "scan_document", "select_sample_units",
    # samples + benchmark（五种格式 × 7 项指标）
    "BENCHMARK_VERSION", "SAMPLES", "SAMPLES_BY_ID", "FormatSample", "SampleResult",
    "PATH_FIXED", "PATH_PROFILE", "evaluate", "format_table", "run_benchmark", "summarize",
    # compiler
    "COMPILER_VERSION", "RULE_TYPES", "RULE_MARKDOWN_HEADING",
    "RULE_NUMBERED_HEADING", "RULE_EXACT_HEADING", "RULE_KEYWORD_HEADING",
    "RULE_SCENE_SEPARATOR", "RULE_KNOWN_SPECIAL_SECTION",
    "KNOWN_SPECIAL_KEYWORDS", "SEPARATOR_MARKERS",
    "KIND_HEADING", "KIND_SEPARATOR", "STATUS_COMPILED", "STATUS_UNCERTAIN",
    "STATUS_REJECTED", "CompiledRule", "RuleSet", "RuleCompileError",
    "compile_rule", "compile_rules", "rule_matches",
    # profile
    "PROFILE_SCHEMA_REVISION", "PROFILE_ID_PREFIX", "EVIDENCE_ID_PREFIX",
    "SCOPE_ENTITY_CANDIDATES", "SCOPE_GLOBAL_CONTEXT",
    "DocumentFormatProfile", "InitialStoryProfile", "QuotedEvidence",
    "compute_profile_cache_key", "sample_manifest_hash", "make_quoted_evidence",
    "resolve_quote", "uncertain_patterns_from_rule_set",
    "validate_profile", "validate_initial_story_profile",
    "unit_context_dependencies",
    # discovery
    "DISCOVERY_PROMPT_REVISION", "DISCOVERY_SYSTEM_PROMPT", "ModelCaller",
    "ParsedDiscovery", "DiscoveryResult", "StructureReport", "FeedbackRegion",
    "build_discovery_prompt", "build_feedback_prompt",
    "parse_discovery_response", "discover_format", "validate_structure",
    "select_feedback_regions", "refine_with_feedback",
]
