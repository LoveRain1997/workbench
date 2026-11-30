# -*- coding: utf-8 -*-
"""格式 Profile 契约：DocumentFormatProfile + InitialStoryProfile（P0-1E Step 2）。

**格式侦察与内容理解是彻底分开的两件事。**

```
LLM Document Format Discovery
             │
             ▼
      DocumentFormatProfile      ← 只回答"这本书是怎么组织的"
             │
             ▼
    Python Structural Parser      ← 按 Profile 解析出结构树
             │
             ▼
   [P1] Analysis Unit Builder    ← 决定"哪些结构值得独立交给模型阅读"
             │
             ▼
      NarrativeUnitAnalysis
```

Profile **只描述格式**，不描述内容：
- 它说"``### 第一幕：早晨`` 这一类形状是 act"；
- 它**不**说"第一幕讲的是女主被叫起床"。

反过来说，Profile 也**不得**直接产出分析单元——
否则"格式侦察"和"分析单元构建"会重复负责同一件事，
出现两套节点边界、两套坐标规则。

**坐标与证据 ID 一律由程序产生。**
模型只能回填 ``candidate_heading_id``；``start_offset`` / ``end_offset`` /
``evidence_id`` / ``span_id`` 一律不允许模型自己造。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from novel_context.format.compiler import (
    STATUS_COMPILED,
    STATUS_REJECTED,
    STATUS_UNCERTAIN,
    CompiledRule,
    RuleSet,
)
from novel_context.positions import quote_hash, sha256_hex

# Profile schema 版本：字段语义变了必须升版本（缓存键依赖它）
PROFILE_SCHEMA_REVISION = "format-profile-v1"

# Profile ID 前缀
PROFILE_ID_PREFIX = "FORMAT_PROFILE"
STORY_PROFILE_ID_PREFIX = "ISP"
EVIDENCE_ID_PREFIX = "EVQ"

# InitialStoryProfile 的作用范围
#
# **默认不作为任何单元的固定上下文**（P1 Rev.1.1 明确要求第一版 Unit Reader
# 不使用全局上下文，以保持单元缓存独立）。它只用于：
#   1. 初始化 NovelEntity 候选；
#   2. 全书级理解与 Reconciler；
#   3. 将来确需注入时，**必须显式声明依赖并计入缓存键**。
SCOPE_ENTITY_CANDIDATES = "entity_candidates"
SCOPE_GLOBAL_CONTEXT = "global_context"
ALLOWED_SCOPES = (SCOPE_ENTITY_CANDIDATES, SCOPE_GLOBAL_CONTEXT)


@dataclass(frozen=True)
class QuotedEvidence:
    """程序定位的原文引用。

    **ID 与坐标都由程序生成**——模型只提供 ``quote`` 与锚点候选。
    这样 P0-1E 与 P1 的证据体系只有一套坐标规则，
    不会出现"模型自造的 EREF_001"和"程序生成的 SPAN_xxx"并存。
    """

    evidence_id: str
    quote: str
    start_offset: int | None
    end_offset: int | None
    quote_hash: str
    source_version_id: str
    anchor_unit_id: str | None = None
    anchor_heading_id: str | None = None
    paragraph_id: str | None = None
    status: str = "resolved"  # resolved | ambiguous | not_found

    @property
    def resolved(self) -> bool:
        return self.status == "resolved"

    def to_dict(self) -> dict:
        return {
            "evidence_id": self.evidence_id,
            "quote": self.quote,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "quote_hash": self.quote_hash,
            "source_version_id": self.source_version_id,
            "anchor_unit_id": self.anchor_unit_id,
            "anchor_heading_id": self.anchor_heading_id,
            "paragraph_id": self.paragraph_id,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "QuotedEvidence":
        return cls(
            evidence_id=str(data.get("evidence_id") or ""),
            quote=str(data.get("quote") or ""),
            start_offset=data.get("start_offset"),
            end_offset=data.get("end_offset"),
            quote_hash=str(data.get("quote_hash") or ""),
            source_version_id=str(data.get("source_version_id") or ""),
            anchor_unit_id=data.get("anchor_unit_id"),
            anchor_heading_id=data.get("anchor_heading_id"),
            paragraph_id=data.get("paragraph_id"),
            status=str(data.get("status") or "resolved"),
        )


@dataclass(frozen=True)
class InitialStoryProfile:
    """初始故事画像：只代表**已读取的初始样本**，不是全书理解。

    两个禁止（P0-1E 契约 §3）：

    - **不能当全书人物库**；
    - **不能作为"全书理解已完成"的证明**。

    ``scope`` 默认 ``entity_candidates``——**不作为单元上下文**。
    """

    initial_story_profile_id: str
    source_version_id: str
    protagonists: tuple[dict, ...] = ()
    initial_characters: tuple[dict, ...] = ()
    world_setting: tuple[str, ...] = ()
    initial_locations: tuple[dict, ...] = ()
    important_objects: tuple[dict, ...] = ()
    initial_conflicts: tuple[str, ...] = ()
    known_facts: tuple[dict, ...] = ()
    unresolved_questions: tuple[str, ...] = ()
    evidence: tuple[QuotedEvidence, ...] = ()
    scope: str = SCOPE_ENTITY_CANDIDATES
    provides_unit_context: bool = False
    unit_context_dependencies: tuple[str, ...] = ()
    provenance: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "initial_story_profile_id": self.initial_story_profile_id,
            "source_version_id": self.source_version_id,
            "protagonists": [dict(p) for p in self.protagonists],
            "initial_characters": [dict(c) for c in self.initial_characters],
            "world_setting": list(self.world_setting),
            "initial_locations": [dict(x) for x in self.initial_locations],
            "important_objects": [dict(x) for x in self.important_objects],
            "initial_conflicts": list(self.initial_conflicts),
            "known_facts": [dict(f) for f in self.known_facts],
            "unresolved_questions": list(self.unresolved_questions),
            "evidence": [e.to_dict() for e in self.evidence],
            "scope": self.scope,
            "provides_unit_context": self.provides_unit_context,
            "unit_context_dependencies": list(self.unit_context_dependencies),
            "provenance": dict(self.provenance),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "InitialStoryProfile":
        return cls(
            initial_story_profile_id=str(data.get("initial_story_profile_id") or ""),
            source_version_id=str(data.get("source_version_id") or ""),
            protagonists=tuple(dict(p) for p in (data.get("protagonists") or [])),
            initial_characters=tuple(dict(c) for c in (data.get("initial_characters") or [])),
            world_setting=tuple(data.get("world_setting") or ()),
            initial_locations=tuple(dict(x) for x in (data.get("initial_locations") or [])),
            important_objects=tuple(dict(x) for x in (data.get("important_objects") or [])),
            initial_conflicts=tuple(data.get("initial_conflicts") or ()),
            known_facts=tuple(dict(f) for f in (data.get("known_facts") or [])),
            unresolved_questions=tuple(data.get("unresolved_questions") or ()),
            evidence=tuple(QuotedEvidence.from_dict(e) for e in (data.get("evidence") or [])),
            scope=str(data.get("scope") or SCOPE_ENTITY_CANDIDATES),
            provides_unit_context=bool(data.get("provides_unit_context")),
            unit_context_dependencies=tuple(data.get("unit_context_dependencies") or ()),
            provenance=dict(data.get("provenance") or {}),
        )


@dataclass(frozen=True)
class DocumentFormatProfile:
    """格式理解结果：这本书的组织方式。

    ``heading_rules`` 里的规则已经是**编译后**的（正则由程序模板生成）。
    ``uncertain_patterns`` 收录所有没通过编译的规则——**不静默丢弃**。
    """

    profile_id: str
    source_version_id: str
    canonical_text_hash: str
    document_type: str = "fiction_narrative"
    hierarchy: tuple[str, ...] = ()
    heading_rules: tuple[CompiledRule, ...] = ()
    special_sections: tuple[CompiledRule, ...] = ()
    body_start: dict | None = None
    paragraph_rules: dict = field(default_factory=dict)
    uncertain_patterns: tuple[dict, ...] = ()
    provides_unit_context: bool = False
    unit_context_dependencies: tuple[str, ...] = ()
    provenance: dict = field(default_factory=dict)
    cache_key: str = ""

    def usable_rules(self) -> tuple[CompiledRule, ...]:
        """可用的标题规则（``compiled`` 状态，heading 类）。"""
        return tuple(r for r in self.heading_rules if r.status == STATUS_COMPILED)

    def separator_rules(self) -> tuple[CompiledRule, ...]:
        return tuple(r for r in self.special_sections if r.status == STATUS_COMPILED)

    def to_dict(self) -> dict:
        return {
            "profile_id": self.profile_id,
            "source_version_id": self.source_version_id,
            "canonical_text_hash": self.canonical_text_hash,
            "document_type": self.document_type,
            "hierarchy": list(self.hierarchy),
            "heading_rules": [r.to_dict() for r in self.heading_rules],
            "special_sections": [r.to_dict() for r in self.special_sections],
            "body_start": dict(self.body_start) if self.body_start else None,
            "paragraph_rules": dict(self.paragraph_rules),
            "uncertain_patterns": [dict(p) for p in self.uncertain_patterns],
            "provides_unit_context": self.provides_unit_context,
            "unit_context_dependencies": list(self.unit_context_dependencies),
            "provenance": dict(self.provenance),
            "cache_key": self.cache_key,
            "schema_revision": PROFILE_SCHEMA_REVISION,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DocumentFormatProfile":
        return cls(
            profile_id=str(data.get("profile_id") or ""),
            source_version_id=str(data.get("source_version_id") or ""),
            canonical_text_hash=str(data.get("canonical_text_hash") or ""),
            document_type=str(data.get("document_type") or "fiction_narrative"),
            hierarchy=tuple(data.get("hierarchy") or ()),
            heading_rules=tuple(CompiledRule.from_dict(r)
                                for r in (data.get("heading_rules") or [])),
            special_sections=tuple(CompiledRule.from_dict(r)
                                   for r in (data.get("special_sections") or [])),
            body_start=dict(data["body_start"]) if data.get("body_start") else None,
            paragraph_rules=dict(data.get("paragraph_rules") or {}),
            uncertain_patterns=tuple(dict(p) for p in (data.get("uncertain_patterns") or [])),
            provides_unit_context=bool(data.get("provides_unit_context")),
            unit_context_dependencies=tuple(data.get("unit_context_dependencies") or ()),
            provenance=dict(data.get("provenance") or {}),
            cache_key=str(data.get("cache_key") or ""),
        )


# ---------------------------------------------------------------- 缓存键

def sample_manifest_hash(units) -> str:
    """样本清单指纹：参与样本单元变了 → 缓存失效。"""
    payload = [
        {
            "unit_id": u.unit_id,
            "start_offset": u.start_offset,
            "end_offset": u.end_offset,
            "start_heading_id": u.start_heading_id,
        }
        for u in units
    ]
    return sha256_hex(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                   separators=(",", ":")))


def compute_profile_cache_key(
    *,
    canonical_text_hash: str,
    scanner_version: str,
    sample_manifest_hash_: str,
    prompt_hash: str,
    schema_revision: str = PROFILE_SCHEMA_REVISION,
    model_id: str = "",
    generation_config: dict | None = None,
) -> str:
    """Profile 缓存键。

    参与计算的字段（缺一不可）：

    ==================  ==================================================
    字段                 含义
    ==================  ==================================================
    canonical_text_hash  原文规范化内容（**不含**换行/BOM 差异）
    scanner_version      扫描器版本
    sample_manifest_hash 样本单元清单
    prompt_hash          发现提示词全文
    schema_revision      Profile schema 版本
    model_id             模型标识
    generation_config    生成参数（温度、max_tokens 等）
    ==================  ==================================================

    同一本书重新导入但规范化内容相同时 → **可复用**格式理解结果；
    原文内容改变 → ``canonical_text_hash`` 变 → **自动重新验证**。
    """
    payload = {
        "canonical_text_hash": canonical_text_hash,
        "scanner_version": scanner_version,
        "sample_manifest_hash": sample_manifest_hash_,
        "prompt_hash": prompt_hash,
        "schema_revision": schema_revision,
        "model_id": model_id,
        "generation_config": _canonical_json(generation_config or {}),
    }
    return sha256_hex(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                 separators=(",", ":")))


def _canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 校验

def validate_profile(
    profile: DocumentFormatProfile,
    *,
    allowed_node_types: frozenset[str] | None = None,
    known_candidate_heading_ids: frozenset[str] | None = None,
) -> list[str]:
    """校验 Profile 是否自洽。返回问题列表（空列表 = 通过）。

    **dataclass 能构造 ≠ Schema 合法**（P1 契约 Rev.1.1 的硬要求）。
    """
    problems: list[str] = []

    if not profile.profile_id:
        problems.append("profile_id 缺失")
    if not profile.source_version_id:
        problems.append("source_version_id 缺失")
    if not profile.canonical_text_hash:
        problems.append("canonical_text_hash 缺失")

    if allowed_node_types is not None:
        for nt in profile.hierarchy:
            if nt not in allowed_node_types:
                problems.append(f"hierarchy 含未知 node_type：{nt}")
        for rule in profile.heading_rules + profile.special_sections:
            if rule.node_type and rule.node_type not in allowed_node_types:
                problems.append(
                    f"规则 {rule.rule_id} 的 node_type 不在允许集合内：{rule.node_type}")

    for rule in profile.heading_rules + profile.special_sections:
        if rule.status == STATUS_COMPILED and not rule.regex_source:
            problems.append(f"规则 {rule.rule_id} 标为 compiled 但没有可执行规则源码")
        if rule.status not in (STATUS_COMPILED, STATUS_UNCERTAIN, STATUS_REJECTED):
            problems.append(f"规则 {rule.rule_id} 状态非法：{rule.status}")

    if profile.body_start:
        hid = str(profile.body_start.get("candidate_heading_id") or "")
        if not hid:
            problems.append("body_start 缺少 candidate_heading_id")
        elif known_candidate_heading_ids is not None and hid not in known_candidate_heading_ids:
            problems.append(f"body_start 指向不存在的候选标题：{hid}")

    if profile.provides_unit_context and not profile.unit_context_dependencies:
        problems.append(
            "provides_unit_context=True 但未声明 unit_context_dependencies——"
            "单元缓存键将无法覆盖该依赖")

    return problems


def validate_initial_story_profile(profile: InitialStoryProfile) -> list[str]:
    """校验初始故事画像。"""
    problems: list[str] = []
    if not profile.initial_story_profile_id:
        problems.append("initial_story_profile_id 缺失")
    if not profile.source_version_id:
        problems.append("source_version_id 缺失")
    if profile.scope not in ALLOWED_SCOPES:
        problems.append(f"scope 非法：{profile.scope}")
    if profile.provides_unit_context and not profile.unit_context_dependencies:
        problems.append(
            "provides_unit_context=True 但未声明 unit_context_dependencies")
    for ev in profile.evidence:
        if not ev.evidence_id.startswith(EVIDENCE_ID_PREFIX):
            problems.append(f"证据 ID 非法（必须由程序生成）：{ev.evidence_id}")
        if ev.source_version_id != profile.source_version_id:
            problems.append(f"证据 {ev.evidence_id} 的版本与画像不一致")
    return problems


def unit_context_dependencies(
    format_profile: DocumentFormatProfile,
    story_profile: InitialStoryProfile | None = None,
) -> tuple[str, ...]:
    """返回本 Profile 声明的**单元级上下文依赖**。

    默认返回空元组——即"格式侦察结果不构成任何单元的固定上下文"。
    将来若确实要让 InitialStoryProfile 进入某个单元的请求，
    必须在这里显式声明，且该依赖必须计入单元缓存键。
    """
    deps = list(format_profile.unit_context_dependencies)
    if story_profile is not None and story_profile.provides_unit_context:
        deps.extend(story_profile.unit_context_dependencies)
    return tuple(sorted(set(deps)))


# ---------------------------------------------------------------- 引用定位

@dataclass(frozen=True)
class QuoteResolution:
    """引用在原文中的定位结果。"""

    status: str          # resolved | ambiguous | not_found
    start_offset: int | None = None
    end_offset: int | None = None
    occurrences: int = 0


def resolve_quote(
    text: str,
    quote: str,
    *,
    region: tuple[int, int] | None = None,
) -> QuoteResolution:
    """在原文里定位一段引用。

    **多处命中不猜**——标 ``ambiguous`` 并交回调用方处理，
    避免"证据指向了另一处同名内容"。
    """
    q = (quote or "").strip()
    if not q:
        return QuoteResolution("not_found", occurrences=0)
    start, end = region if region is not None else (0, len(text))
    haystack = text[start:end]
    hits: list[int] = []
    idx = haystack.find(q)
    while idx != -1:
        hits.append(start + idx)
        idx = haystack.find(q, idx + 1)
    if not hits:
        return QuoteResolution("not_found", occurrences=0)
    if len(hits) > 1:
        return QuoteResolution("ambiguous", occurrences=len(hits))
    s = hits[0]
    return QuoteResolution("resolved", s, s + len(q), occurrences=1)


def make_quoted_evidence(
    text: str,
    quote: str,
    *,
    source_version_id: str,
    evidence_id: str,
    anchor_unit_id: str | None = None,
    anchor_heading_id: str | None = None,
    region: tuple[int, int] | None = None,
) -> QuotedEvidence:
    """由程序定位引用并生成证据对象（ID 与坐标都来自程序）。"""
    res = resolve_quote(text, quote, region=region)
    return QuotedEvidence(
        evidence_id=evidence_id,
        quote=quote,
        start_offset=res.start_offset,
        end_offset=res.end_offset,
        quote_hash=quote_hash(quote),
        source_version_id=source_version_id,
        anchor_unit_id=anchor_unit_id,
        anchor_heading_id=anchor_heading_id,
        status=res.status,
    )


def uncertain_patterns_from_rule_set(rule_set: RuleSet) -> tuple[dict, ...]:
    """把没通过编译的规则整理成 Profile 的 ``uncertain_patterns``。"""
    out: list[dict] = []
    for rule in rule_set.uncertain:
        out.append({
            "rule_id": rule.rule_id,
            "node_type": rule.node_type,
            "rule_type": rule.rule_type,
            "params": dict(rule.params),
            "examples": list(rule.examples),
            "status": rule.status,
            "reason": rule.reason,
            "requires_manual_review": True,
        })
    for rule in rule_set.rejected:
        out.append({
            "rule_id": rule.rule_id,
            "node_type": rule.node_type,
            "rule_type": rule.rule_type,
            "params": dict(rule.params),
            "examples": list(rule.examples),
            "status": rule.status,
            "reason": rule.reason,
            "requires_manual_review": True,
        })
    return tuple(out)
