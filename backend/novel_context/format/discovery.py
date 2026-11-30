# -*- coding: utf-8 -*-
"""LLM Format Discovery：渐进式采样 + 受限规则编译 + 异常回灌（P0-1E Step 1/3/4）。

**模型只做一件事：判断"这本书是怎么组织的"。**

它不回答"讲了什么"，也不负责划定分析单元——那是 P1 Analysis Unit Builder 的活。
更硬的边界：

- **模型不得生成原文坐标**。``start_offset`` / ``end_offset`` 一律由程序给出，
  模型只能回填 ``candidate_heading_id``；
- **模型不得生成证据 ID**。``evidence_id`` / ``span_id`` 由程序生成，
  模型只提供 ``quote``；
- **模型不得提供可执行正则**。它只能选择受限 ``rule_type``，
  匹配器由 :mod:`novel_context.format.compiler` 的内置模板生成。

**结构验证覆盖整本小说，模型不必重读整本小说。**
程序先扫全文、解析全文、校验全文，只把**有问题的局部**重新交给模型（Step 4）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Protocol

from novel_context.format.compiler import (
    CompiledRule,
    RuleSet,
    compile_rules,
)
from novel_context.format.profile import (
    EVIDENCE_ID_PREFIX,
    PROFILE_ID_PREFIX,
    PROFILE_SCHEMA_REVISION,
    SCOPE_ENTITY_CANDIDATES,
    DocumentFormatProfile,
    InitialStoryProfile,
    compute_profile_cache_key,
    make_quoted_evidence,
    sample_manifest_hash,
    uncertain_patterns_from_rule_set,
    validate_initial_story_profile,
    validate_profile,
)
from novel_context.format.scanner import (
    SCANNER_VERSION,
    CandidateUnit,
    ScanResult,
    scan_document,
    select_sample_units,
)
from novel_context.positions import sha256_hex

# 发现流程版本：提示词或流程变了必须升版本（缓存键依赖 prompt_hash）
DISCOVERY_PROMPT_REVISION = "format-discovery-v1"

# 模型输出里如果出现这些坐标字段，该条赋值**整条作废**
_FORBIDDEN_OFFSET_KEYS = ("start_offset", "end_offset", "offset",
                          "char_start", "char_end", "line_start", "line_end")

# 单次送进模型的样本字符上限
_MAX_SAMPLE_CHARS = 4000


class ModelCaller(Protocol):
    """模型调用接口：输入提示词，返回已解析的 JSON 对象。"""

    def __call__(self, system: str, user: str) -> dict:  # pragma: no cover - 协议声明
        ...


DISCOVERY_SYSTEM_PROMPT = """\
你是「文档格式侦察员」。你的任务只有一件事：**判断这本小说的排版是怎么组织的**。

## 你要回答的
- 文档布局：书名 / 简介 / 人物表 / 正文 / 附录，各自在哪
- 标题格式：标题长什么样（编号方式、层级、装饰符号）
- 层级关系：卷 / 幕 / 章 / 节 / 场景 之间的关系
- 正文起点：正文从哪个标题开始
- 特殊区域：人物表、序章、番外、附录等非正文内容
- 场景分隔：正文里用什么标记切换场景

## 你不要做的
- 不复述剧情、不总结内容、不评价人物
- **不划定"分析单元"**——那是下游模块的事，你只描述格式
- **不输出任何原文偏移量**（不要 start_offset / end_offset / 字符位置）
- **不输出正则表达式**——你只能选择 `rule_type` 并填写受限字段，匹配器由程序生成
- **不自己造 ID**——候选标题用给定的 `candidate_heading_id`，证据引用用 `quote`

## rule_type 白名单（只能选这些）
`markdown_heading`（字段 markdown_level）、`numbered_heading`（字段 number_style /
prefix / suffix / optional_suffix）、`exact_heading`（字段 text）、
`keyword_heading`（字段 keywords）、`scene_separator`（字段 marker）、
`known_special_section`（字段 keyword，只能取程序给出的已知特殊章节词）

## 输出 JSON
{
  "document_type": "fiction_narrative",
  "hierarchy": ["document", "body_root", "act"],
  "heading_type_assignments": [
    {"candidate_heading_id": "HDG_003", "proposed_type": "act",
     "rule": {"rule_type": "numbered_heading",
              "params": {"number_style": "chinese", "suffix": "幕"},
              "examples": ["第一幕：早晨"], "confidence": 0.95}}
  ],
  "special_section_assignments": [
    {"candidate_heading_id": "HDG_002", "proposed_type": "character_reference",
     "rule": {"rule_type": "exact_heading", "params": {"text": "出场人物"},
              "examples": ["出场人物"], "confidence": 0.9}}
  ],
  "body_start": {"candidate_heading_id": "HDG_003"},
  "story_profile": {
    "protagonists": [{"surface_name": "…", "quote": "原文里出现过的片段"}],
    "initial_characters": [{"surface_name": "…", "aliases": []}],
    "world_setting": ["…"],
    "initial_locations": [{"name": "…"}],
    "important_objects": [{"name": "…"}],
    "initial_conflicts": ["…"],
    "known_facts": [{"description": "…", "quote": "原文片段"}],
    "unresolved_questions": ["…"]
  }
}
"""


# ---------------------------------------------------------------- 数据结构

@dataclass(frozen=True)
class ParsedDiscovery:
    """模型输出的**校验后**结果。"""

    document_type: str = "fiction_narrative"
    hierarchy: tuple[str, ...] = ()
    heading_specs: tuple[dict, ...] = ()
    special_specs: tuple[dict, ...] = ()
    body_start: dict | None = None
    story_profile_data: dict = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    rejected_assignments: tuple[dict, ...] = ()


@dataclass(frozen=True)
class DiscoveryResult:
    """一次格式发现的完整结果。"""

    scan: ScanResult
    profile: DocumentFormatProfile
    story_profile: InitialStoryProfile | None = None
    warnings: tuple[str, ...] = ()
    system_prompt: str = ""
    user_prompt: str = ""
    prompt_hash: str = ""
    raw_response: dict = field(default_factory=dict)


@dataclass(frozen=True)
class StructureReport:
    """程序对整本书的结构校验结果（**不调用模型**）。"""

    node_counts_by_type: dict = field(default_factory=dict)
    unrecognized_heading_lines: tuple[dict, ...] = ()
    anomalies: tuple[dict, ...] = ()
    coverage: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.anomalies and not self.unrecognized_heading_lines

    def to_dict(self) -> dict:
        return {
            "node_counts_by_type": dict(self.node_counts_by_type),
            "unrecognized_heading_lines": [dict(u) for u in self.unrecognized_heading_lines],
            "anomalies": [dict(a) for a in self.anomalies],
            "coverage": dict(self.coverage),
        }


@dataclass(frozen=True)
class FeedbackRegion:
    """需要模型复核的局部区域。"""

    region_id: str
    start_offset: int
    end_offset: int
    reason: str
    candidate_heading_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "region_id": self.region_id,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "reason": self.reason,
            "candidate_heading_ids": list(self.candidate_heading_ids),
        }


# ---------------------------------------------------------------- 提示词

def build_discovery_prompt(
    scan: ScanResult,
    sample_units: list[CandidateUnit],
    *,
    known_special_keywords: tuple[str, ...] = (),
) -> tuple[str, str]:
    """构造发现提示词。

    **样本里只给形状与原文，不给坐标指令**——
    候选标题的 ID / 行号 / 偏移由程序随附，模型只允许引用 ID。
    """
    parts: list[str] = []
    parts.append("## 候选标题（程序扫描结果，ID 不可改写）")
    for h in scan.headings:
        parts.append(
            f"- {h.candidate_heading_id} | 行 {h.line_no} | "
            f"形状 {','.join(h.signals)} | 原文：{h.raw.strip()}"
        )
    if not scan.headings:
        parts.append("（没有扫到任何候选标题行）")

    parts.append("")
    parts.append("## 样本单元（原文片段）")
    for u in sample_units:
        snippet = u.text_preview[:_MAX_SAMPLE_CHARS]
        parts.append(f"### {u.unit_id}（字符 {u.start_offset}..{u.end_offset}）")
        parts.append(snippet)
        parts.append("")

    if known_special_keywords:
        parts.append("## known_special_section 可用的 keyword")
        parts.append(" · ".join(known_special_keywords))
        parts.append("")

    parts.append("## 要求")
    parts.append(
        "只回答格式问题。每条标题赋值必须引用上面出现过的 candidate_heading_id；"
        "不要输出偏移量；不要输出正则；规则只能选白名单里的 rule_type。")

    user = "\n".join(parts)
    return DISCOVERY_SYSTEM_PROMPT, user


def build_feedback_prompt(
    scan: ScanResult,
    regions: list[FeedbackRegion],
    text: str,
) -> tuple[str, str]:
    """构造异常回灌提示词——**只给有问题的局部**。"""
    parts: list[str] = []
    parts.append("## 解析全文后发现的异常区域（程序校验结果）")
    for r in regions:
        parts.append(f"### {r.region_id}（字符 {r.start_offset}..{r.end_offset}）"
                     f" — {r.reason}")
        snippet = text[r.start_offset:r.end_offset][:_MAX_SAMPLE_CHARS]
        parts.append(snippet)
        if r.candidate_heading_ids:
            parts.append(f"关联候选标题：{', '.join(r.candidate_heading_ids)}")
        parts.append("")

    parts.append("## 该区域内可用的候选标题")
    region_ids = {h for r in regions for h in r.candidate_heading_ids}
    for h in scan.headings:
        if h.candidate_heading_id in region_ids:
            parts.append(f"- {h.candidate_heading_id} | 行 {h.line_no} | "
                         f"形状 {','.join(h.signals)} | 原文：{h.raw.strip()}")

    parts.append("")
    parts.append("## 要求")
    parts.append(
        "只针对上面的异常区域给出修正规则。仍然只能引用 candidate_heading_id，"
        "不得输出偏移量，不得输出正则。")
    user = "\n".join(parts)
    return DISCOVERY_SYSTEM_PROMPT, user


# ---------------------------------------------------------------- 输出校验

def parse_discovery_response(
    data: dict,
    scan: ScanResult,
    *,
    allowed_node_types: frozenset[str] | None = None,
) -> ParsedDiscovery:
    """校验模型输出。

    **硬拒绝**两类赋值（不是"忽略字段"，是整条作废）：

    1. ``candidate_heading_id`` 不在扫描结果里——模型在编造 ID；
    2. 赋值里带偏移字段——**模型不得生成原文坐标**。
    """
    warnings: list[str] = []
    rejected: list[dict] = []
    data = data or {}

    def _collect(key: str) -> list[dict]:
        out: list[dict] = []
        for item in (data.get(key) or []):
            if not isinstance(item, dict):
                rejected.append({"assignment": item, "reason": "assignment 不是对象"})
                continue
            bad = [k for k in _FORBIDDEN_OFFSET_KEYS if k in item]
            if bad:
                rejected.append({"assignment": item,
                                 "reason": f"模型输出了坐标字段 {bad}——整条作废"})
                warnings.append(f"作废一条含坐标字段的赋值：{bad}")
                continue
            hid = str(item.get("candidate_heading_id") or "")
            if not hid:
                rejected.append({"assignment": item, "reason": "缺少 candidate_heading_id"})
                continue
            if scan.heading_by_id(hid) is None:
                rejected.append({"assignment": item,
                                 "reason": f"candidate_heading_id 不存在：{hid}"})
                warnings.append(f"作废指向未知候选标题的赋值：{hid}")
                continue
            rule = item.get("rule")
            if not isinstance(rule, dict):
                rejected.append({"assignment": item, "reason": "缺少 rule 对象"})
                continue
            rule = dict(rule)
            rule.setdefault("node_type", str(item.get("proposed_type") or ""))
            if not rule.get("node_type"):
                rejected.append({"assignment": item, "reason": "缺少 proposed_type"})
                continue
            if allowed_node_types is not None and rule["node_type"] not in allowed_node_types:
                rejected.append({"assignment": item,
                                 "reason": f"未知 node_type：{rule['node_type']}"})
                warnings.append(f"作废未知 node_type 的赋值：{rule['node_type']}")
                continue
            out.append(rule)
        return out

    heading_specs = _collect("heading_type_assignments")
    special_specs = _collect("special_section_assignments")

    body_start = None
    raw_body = data.get("body_start")
    if isinstance(raw_body, dict):
        hid = str(raw_body.get("candidate_heading_id") or "")
        if hid and scan.heading_by_id(hid) is not None:
            body_start = {"candidate_heading_id": hid}
        elif hid:
            warnings.append(f"body_start 指向未知候选标题：{hid}")
        else:
            warnings.append("body_start 缺少 candidate_heading_id")

    hierarchy = tuple(str(h) for h in (data.get("hierarchy") or ()))
    if allowed_node_types is not None:
        bad = [h for h in hierarchy if h not in allowed_node_types]
        if bad:
            warnings.append(f"hierarchy 含未知 node_type，已剔除：{bad}")
            hierarchy = tuple(h for h in hierarchy if h in allowed_node_types)

    story = data.get("story_profile")
    story_data = dict(story) if isinstance(story, dict) else {}

    return ParsedDiscovery(
        document_type=str(data.get("document_type") or "fiction_narrative"),
        hierarchy=hierarchy,
        heading_specs=tuple(heading_specs),
        special_specs=tuple(special_specs),
        body_start=body_start,
        story_profile_data=story_data,
        warnings=tuple(warnings),
        rejected_assignments=tuple(rejected),
    )


# ---------------------------------------------------------------- 发现主流程

def discover_format(
    text: str,
    version_id: str,
    *,
    caller: ModelCaller,
    canonical_text_hash: str = "",
    model_id: str = "",
    generation_config: dict | None = None,
    narrative_unit_count: int = 2,
    allowed_node_types: frozenset[str] | None = None,
    known_special_keywords: tuple[str, ...] = (),
) -> DiscoveryResult:
    """执行一次格式发现。

    流程：扫描 → 取样 → 调模型 → 校验输出 → 编译规则 → 生成 Profile。
    """
    scan = scan_document(text, version_id)
    samples = select_sample_units(scan, narrative_unit_count=narrative_unit_count)
    system, user = build_discovery_prompt(
        scan, samples, known_special_keywords=known_special_keywords)
    prompt_hash = sha256_hex(f"{system}\n---\n{user}")

    raw = caller(system, user)
    parsed = parse_discovery_response(raw, scan, allowed_node_types=allowed_node_types)

    rules = compile_rules(
        list(parsed.heading_specs) + list(parsed.special_specs),
        candidates=scan.headings,
        allowed_node_types=allowed_node_types,
        total_lines=_scan_total_lines(scan),
    )

    profile = _build_profile(
        scan=scan, version_id=version_id, canonical_text_hash=canonical_text_hash,
        parsed=parsed, rules=rules, prompt_hash=prompt_hash, model_id=model_id,
        generation_config=generation_config, samples=samples,
    )

    story_profile = _build_story_profile(
        parsed.story_profile_data, text=text, version_id=version_id, scan=scan)

    warnings = list(parsed.warnings)
    problems = validate_profile(
        profile,
        allowed_node_types=allowed_node_types,
        known_candidate_heading_ids=frozenset(h.candidate_heading_id for h in scan.headings),
    )
    warnings.extend(f"Profile 校验：{p}" for p in problems)
    if story_profile is not None:
        warnings.extend(
            f"故事画像校验：{p}"
            for p in validate_initial_story_profile(story_profile))

    return DiscoveryResult(
        scan=scan,
        profile=profile,
        story_profile=story_profile,
        warnings=tuple(warnings),
        system_prompt=system,
        user_prompt=user,
        prompt_hash=prompt_hash,
        raw_response=raw if isinstance(raw, dict) else {},
    )


def _split_rules(rules: RuleSet) -> tuple[tuple[CompiledRule, ...], tuple[CompiledRule, ...]]:
    heading = tuple(r for r in rules.compiled
                    if r.rule_type != "scene_separator")
    special = tuple(r for r in rules.compiled
                    if r.rule_type == "scene_separator")
    return heading, special


def _scan_total_lines(scan: ScanResult) -> int:
    """原文总行数——过宽判据的分母。

    不传这个数，编译器就**无法判定过宽**：契约 §4 的口径是
    "命中数 > 原文行数 × 0.5"，分母缺失时该判据等于没启用。
    """
    return int((scan.stats or {}).get("total_lines") or 0)


def _merge_rule_sets(base_profile: DocumentFormatProfile, new_rules: RuleSet) -> RuleSet:
    """把回灌得到的新规则并进原 Profile 的规则集。

    同一 ``(rule_type, node_type, regex_source)`` 视为同一条规则；
    不同的并存（模型可能为同一类型给出多条不同形状的规则）。
    """
    def merge(existing, incoming):
        out = list(existing)
        seen = {(r.rule_type, r.node_type, r.regex_source) for r in out}
        for r in incoming:
            key = (r.rule_type, r.node_type, r.regex_source)
            if key not in seen:
                out.append(r)
                seen.add(key)
        return tuple(out)

    return RuleSet(
        compiler_version=new_rules.compiler_version,
        compiled=merge(base_profile.usable_rules(), new_rules.compiled),
        uncertain=merge((), new_rules.uncertain),
        rejected=merge((), new_rules.rejected),
    )


def _build_profile(
    *,
    scan: ScanResult,
    version_id: str,
    canonical_text_hash: str,
    parsed: ParsedDiscovery,
    rules: RuleSet,
    prompt_hash: str,
    model_id: str,
    generation_config: dict | None,
    samples: list[CandidateUnit],
) -> DocumentFormatProfile:
    heading_rules, special_sections = _split_rules(rules)
    cache_key = compute_profile_cache_key(
        canonical_text_hash=canonical_text_hash,
        scanner_version=SCANNER_VERSION,
        sample_manifest_hash_=sample_manifest_hash(samples),
        prompt_hash=prompt_hash,
        schema_revision=PROFILE_SCHEMA_REVISION,
        model_id=model_id,
        generation_config=generation_config or {},
    )
    return DocumentFormatProfile(
        profile_id=f"{PROFILE_ID_PREFIX}_{cache_key[:12]}",
        source_version_id=version_id,
        canonical_text_hash=canonical_text_hash,
        document_type=parsed.document_type,
        hierarchy=parsed.hierarchy,
        heading_rules=heading_rules,
        special_sections=special_sections,
        body_start=parsed.body_start,
        paragraph_rules={"preserve_blank_lines": True,
                         "preserve_dialogue_paragraphs": True,
                         "preserve_scene_separators": True},
        uncertain_patterns=uncertain_patterns_from_rule_set(rules),
        provides_unit_context=False,
        unit_context_dependencies=(),
        provenance={
            "sample_unit_ids": [u.unit_id for u in samples],
            "scanner_version": SCANNER_VERSION,
            "compiler_version": rules.compiler_version,
            "prompt_revision": DISCOVERY_PROMPT_REVISION,
            "prompt_hash": prompt_hash,
            "model_id": model_id,
            "created_at": None,   # 由调用方按需补（保持本模块无副作用）
        },
        cache_key=cache_key,
    )


def _build_story_profile(
    data: dict,
    *,
    text: str,
    version_id: str,
    scan: ScanResult,
) -> InitialStoryProfile | None:
    """由模型的故事画像数据构造 InitialStoryProfile。

    **所有引用坐标由程序定位**，模型只提供 ``quote``。
    """
    if not data:
        return None

    evidence: list = []
    counter = [0]

    def _quote_of(entry) -> tuple[str, str | None, str | None]:
        if isinstance(entry, dict):
            return (str(entry.get("quote") or ""),
                    entry.get("anchor_heading_id"),
                    entry.get("anchor_unit_id"))
        return "", None, None

    def _add_evidence(entry, anchor_heading_id=None, anchor_unit_id=None) -> None:
        quote, ahid, auid = _quote_of(entry)
        if not quote:
            return
        region = None
        heading = scan.heading_by_id(str(ahid)) if ahid else None
        unit = scan.unit_by_id(str(auid)) if auid else None
        if unit is not None:
            region = (unit.start_offset, unit.end_offset)
        elif heading is not None:
            region = (heading.start_offset, heading.end_offset)
        counter[0] += 1
        evidence.append(make_quoted_evidence(
            text, quote,
            source_version_id=version_id,
            evidence_id=f"{EVIDENCE_ID_PREFIX}_{counter[0]:03d}",
            anchor_unit_id=str(auid) if auid else None,
            anchor_heading_id=str(ahid) if ahid else None,
            region=region,
        ))

    for entry in (data.get("protagonists") or []):
        _add_evidence(entry)
    for entry in (data.get("initial_characters") or []):
        _add_evidence(entry)
    for entry in (data.get("initial_locations") or []):
        _add_evidence(entry)
    for entry in (data.get("important_objects") or []):
        _add_evidence(entry)
    for entry in (data.get("known_facts") or []):
        _add_evidence(entry)

    def _named_list(key: str) -> tuple[dict, ...]:
        out = []
        for entry in (data.get(key) or []):
            if isinstance(entry, dict):
                out.append(dict(entry))
        return tuple(out)

    def _str_list(key: str) -> tuple[str, ...]:
        return tuple(str(x) for x in (data.get(key) or []))

    protagonists = _named_list("protagonists")
    initial_characters = _named_list("initial_characters")
    world_setting = _str_list("world_setting")
    initial_locations = _named_list("initial_locations")
    important_objects = _named_list("important_objects")
    initial_conflicts = _str_list("initial_conflicts")
    known_facts = _named_list("known_facts")
    unresolved_questions = _str_list("unresolved_questions")

    fingerprint = sha256_hex(json.dumps(
        {
            "version_id": version_id,
            "protagonists": protagonists,
            "initial_characters": initial_characters,
            "world_setting": world_setting,
            "evidence": [e.evidence_id for e in evidence],
        },
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ))

    return InitialStoryProfile(
        initial_story_profile_id=f"ISP_{fingerprint[:12]}",
        source_version_id=version_id,
        protagonists=protagonists,
        initial_characters=initial_characters,
        world_setting=world_setting,
        initial_locations=initial_locations,
        important_objects=important_objects,
        initial_conflicts=initial_conflicts,
        known_facts=known_facts,
        unresolved_questions=unresolved_questions,
        evidence=tuple(evidence),
        scope=SCOPE_ENTITY_CANDIDATES,
        provides_unit_context=False,
        unit_context_dependencies=(),
        provenance={"prompt_revision": DISCOVERY_PROMPT_REVISION},
    )


# ---------------------------------------------------------------- 结构校验

def validate_structure(
    text: str,
    structure,
    *,
    scan: ScanResult | None = None,
) -> StructureReport:
    """程序校验结构树（**覆盖整本小说，不调用模型**）。

    产出四类问题：

    - ``unrecognized_heading_lines``：扫描到但没被解析成节点的标题行（漏识别）；
    - ``empty_node``：节点里除了标题没有任何正文段落；
    - ``heading_in_body``：节点正文里出现了形似标题的行；
    - ``level_conflict``：子节点层级不高于父节点。
    """
    counts: dict[str, int] = {}
    for n in structure.nodes:
        counts[n.node_type] = counts.get(n.node_type, 0) + 1

    node_starts = {n.start_offset: n for n in structure.nodes}
    node_ranges = [(n.start_offset, n.end_offset, n) for n in structure.nodes]

    unrecognized: list[dict] = []
    anomalies: list[dict] = []

    if scan is not None:
        for h in scan.headings:
            if h.start_offset in node_starts:
                continue
            unrecognized.append({
                "candidate_heading_id": h.candidate_heading_id,
                "line_no": h.line_no,
                "start_offset": h.start_offset,
                "end_offset": h.end_offset,
                "raw": h.raw.strip(),
            })
            owner = next((n for s, e, n in node_ranges
                          if s < h.start_offset < e), None)
            anomalies.append({
                "kind": "heading_in_body" if owner is not None else "unrecognized_heading",
                "node_id": owner.node_id if owner is not None else None,
                "candidate_heading_id": h.candidate_heading_id,
                "start_offset": h.start_offset,
                "end_offset": h.end_offset,
                "note": "扫描到的标题行未被解析成节点",
            })

    for n in structure.nodes:
        body_paras = [p for p in structure.paragraphs
                      if p.node_id == n.node_id and not p.is_heading]
        if not body_paras:
            anomalies.append({
                "kind": "empty_node", "node_id": n.node_id,
                "start_offset": n.start_offset, "end_offset": n.end_offset,
                "note": "该节点除标题外没有任何正文段落",
            })
        parent = structure.node_by_id(n.parent_id) if n.parent_id else None
        if parent is not None and n.level <= parent.level:
            anomalies.append({
                "kind": "level_conflict", "node_id": n.node_id,
                "start_offset": n.start_offset, "end_offset": n.end_offset,
                "note": f"子节点层级 {n.level} 不高于父节点 {parent.level}",
            })

    assigned = 0
    covered: list[tuple[int, int]] = sorted(
        (n.start_offset, n.end_offset) for n in structure.nodes)
    for s, e in covered:
        assigned += e - s
    unassigned = max(0, len(text) - assigned)

    return StructureReport(
        node_counts_by_type=counts,
        unrecognized_heading_lines=tuple(unrecognized),
        anomalies=tuple(anomalies),
        coverage={
            "nodes": len(structure.nodes),
            "paragraphs": len(structure.paragraphs),
            "assigned_chars": assigned,
            "unassigned_chars": unassigned,
            "char_count": len(text),
        },
    )


def select_feedback_regions(
    report: StructureReport,
    *,
    max_regions: int = 3,
    gap: int = 400,
) -> list[FeedbackRegion]:
    """从异常里挑出需要模型复核的局部区域（合并相邻区域）。"""
    raw: list[tuple[int, int, str, str | None]] = []
    for a in report.anomalies:
        s = int(a.get("start_offset") or 0)
        e = int(a.get("end_offset") or s)
        raw.append((s, e, str(a.get("kind") or "anomaly"),
                    a.get("candidate_heading_id")))
    for u in report.unrecognized_heading_lines:
        s = int(u.get("start_offset") or 0)
        e = int(u.get("end_offset") or s)
        raw.append((s, e, "unrecognized_heading",
                    u.get("candidate_heading_id")))

    if not raw:
        return []

    raw.sort()
    merged: list[dict] = []
    for s, e, kind, hid in raw:
        if merged and s <= merged[-1]["end"] + gap:
            merged[-1]["end"] = max(merged[-1]["end"], e)
            merged[-1]["kinds"].add(kind)
            if hid:
                merged[-1]["headings"].append(str(hid))
        else:
            merged.append({"start": s, "end": e, "kinds": {kind},
                           "headings": [str(hid)] if hid else []})

    out: list[FeedbackRegion] = []
    for i, m in enumerate(merged[:max_regions]):
        seen: list[str] = []
        for h in m["headings"]:
            if h and h not in seen:
                seen.append(h)
        out.append(FeedbackRegion(
            region_id=f"REGION_{i + 1:03d}",
            start_offset=m["start"],
            end_offset=m["end"],
            reason="、".join(sorted(m["kinds"])),
            candidate_heading_ids=tuple(seen),
        ))
    return out


def refine_with_feedback(
    text: str,
    version_id: str,
    profile: DocumentFormatProfile,
    report: StructureReport,
    *,
    caller: ModelCaller,
    scan: ScanResult | None = None,
    canonical_text_hash: str = "",
    model_id: str = "",
    generation_config: dict | None = None,
    allowed_node_types: frozenset[str] | None = None,
    max_regions: int = 3,
) -> tuple[DocumentFormatProfile, StructureReport, tuple[str, ...]]:
    """把异常区域回灌给模型，重新编译规则并重算结构报告。

    **只送有问题的局部**——模型不必重读整本小说。
    """
    warnings: list[str] = []
    if scan is None:
        warnings.append("没有扫描结果，无法构造回灌提示词")
        return profile, report, tuple(warnings)

    regions = select_feedback_regions(report, max_regions=max_regions)
    if not regions:
        warnings.append("结构校验未发现异常，无需回灌")
        return profile, report, tuple(warnings)

    system, user = build_feedback_prompt(scan, regions, text)
    raw = caller(system, user)
    parsed = parse_discovery_response(raw, scan, allowed_node_types=allowed_node_types)
    warnings.extend(parsed.warnings)

    rules = compile_rules(
        list(parsed.heading_specs) + list(parsed.special_specs),
        candidates=scan.headings,
        allowed_node_types=allowed_node_types,
        total_lines=_scan_total_lines(scan),
    )

    # **合并而不是整份替换**：回灌只针对异常区域，
    # 丢掉原规则会让整本书的其他标题重新变成"未识别"。
    merged = _merge_rule_sets(profile, rules)

    prompt_hash = sha256_hex(f"{system}\n---\n{user}")
    new_profile = _build_profile(
        scan=scan, version_id=version_id, canonical_text_hash=canonical_text_hash,
        parsed=parsed, rules=merged, prompt_hash=prompt_hash, model_id=model_id,
        generation_config=generation_config, samples=[],
    )
    # 原 Profile 的不确定规则必须一并保留——**不得静默丢弃**
    new_profile = replace(
        new_profile,
        uncertain_patterns=(tuple(dict(p) for p in profile.uncertain_patterns)
                            + new_profile.uncertain_patterns),
        hierarchy=(new_profile.hierarchy or tuple(profile.hierarchy)),
    )

    from novel_context.source.structure import build_structure
    structure = build_structure(text, version_id, format_profile=new_profile)
    new_report = validate_structure(text, structure, scan=scan)
    return new_profile, new_report, tuple(warnings)


def dumps_profile(profile: DocumentFormatProfile) -> str:
    """Profile 的稳定 JSON 序列化（用于缓存文件与 CLI 输出）。"""
    return json.dumps(profile.to_dict(), ensure_ascii=False, indent=1, sort_keys=True)
