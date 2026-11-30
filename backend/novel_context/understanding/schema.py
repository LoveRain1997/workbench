# -*- coding: utf-8 -*-
"""P1 数据契约 Rev.1.1：9 类实体 + GlobalStoryMap + 严格校验。

**dataclass ≠ Schema 验证**（契约 §5 的硬要求）。dataclass 只保证字段存在；
枚举取值、引用完整性、字段间关系（``valid_from_event`` 是否存在、
``story_time.kind == "unknown"`` 时 ``value`` 必须为空……）必须由
:func:`validate_unit_analysis` 这类显式校验器约束，校验器与
``*_SCHEMA_REVISION`` 绑定。

三条不可协商的边界落在数据上：

1. **P1 不产出** ``confirmed``——``verification_status`` 恒为 ``pending``，
   ``status`` 只能是 ``candidate``；``confirmed`` 是 P2 的权限；
2. **叙事顺序 ≠ 故事内时间**——``narrative_order`` 与 ``story_time`` 分开存，
   原文没说的时间必须保持 ``unknown``，不许从结构顺序推断；
3. **小说实体 ID ≠ 生产资产 ID**——理解层只用 ``NCHAR_/NLOC_/NPROP_/NEVT_``。

ID 全部由程序按「单元序号 + 单元内序号」分配（``EVT_010_003`` = 第 10 个单元的第 3 个事件），
全书唯一、与版本绑定；模型只提供 ``entity_key`` / ``narrative_order`` 这类**单元内句柄**。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

# ---------------------------------------------------------------- 版本与枚举

# schema 版本集中定义：字段语义变了必须升版本（语义缓存键依赖它）
ENTITY_SCHEMA_REVISION = "nce-p1-entities-v1"
ANALYSIS_UNIT_READING = "unit_reading"
ANALYSIS_GLOBAL_READING = "global_reading"
ANALYSIS_RELATION_BUILDING = "relation_building"
ANALYSIS_STATE_EXTRACTION = "state_extraction"
ANALYSIS_RECONCILIATION = "global_reconciliation"
# 模型驱动的实体合并轮（契约 §7 的 resolve_entities 里"可选的模型消歧"）
ANALYSIS_ENTITY_RESOLUTION = "entity_resolution"
ANALYSIS_TYPES = (
    ANALYSIS_UNIT_READING, ANALYSIS_GLOBAL_READING, ANALYSIS_RELATION_BUILDING,
    ANALYSIS_STATE_EXTRACTION, ANALYSIS_RECONCILIATION, ANALYSIS_ENTITY_RESOLUTION,
)
SCHEMA_REVISION_FOR = {
    ANALYSIS_UNIT_READING: "narrative-unit-analysis-v1",
    ANALYSIS_GLOBAL_READING: "global-story-map-v1",
    ANALYSIS_RELATION_BUILDING: "cross-unit-relation-v1",
    ANALYSIS_STATE_EXTRACTION: "character-state-v1",
    ANALYSIS_RECONCILIATION: "global-reconciliation-v1",
    ANALYSIS_ENTITY_RESOLUTION: "entity-resolution-v1",
}

# ---- EvidenceRef ----
VERIFICATION_PENDING = "pending"
EVIDENCE_ROLE_DIRECT = "direct_evidence"
EVIDENCE_ROLE_SUPPORTING = "supporting_evidence"
EVIDENCE_ROLE_CONTRADICTING = "contradicting_evidence"
EVIDENCE_ROLE_FORESHADOWING = "foreshadowing_evidence"
EVIDENCE_ROLE_REVEAL = "reveal_evidence"
EVIDENCE_ROLE_CONTEXT = "context_evidence"
EVIDENCE_ROLES = (
    EVIDENCE_ROLE_DIRECT, EVIDENCE_ROLE_SUPPORTING, EVIDENCE_ROLE_CONTRADICTING,
    EVIDENCE_ROLE_FORESHADOWING, EVIDENCE_ROLE_REVEAL, EVIDENCE_ROLE_CONTEXT,
)

# ---- Fact ----
BASIS_EXPLICIT = "explicit"
BASIS_INFERRED = "inferred"
BASIS_UNRESOLVED = "unresolved"
BASIS_TYPES = (BASIS_EXPLICIT, BASIS_INFERRED, BASIS_UNRESOLVED)

# ---- 解析状态（Fact / Relation / CharacterState 共用；与 basis_type 正交）----
STATUS_CANDIDATE = "candidate"
STATUS_CONFIRMED = "confirmed"
STATUS_CONTRADICTED = "contradicted"
STATUS_SUPERSEDED = "superseded"
STATUS_UNRESOLVED = "unresolved"
FACT_STATUSES = (STATUS_CANDIDATE, STATUS_CONFIRMED, STATUS_CONTRADICTED,
                 STATUS_SUPERSEDED)
RELATION_STATUSES = (STATUS_CANDIDATE, STATUS_CONFIRMED, STATUS_CONTRADICTED,
                     STATUS_UNRESOLVED)

# ---- NovelEntity ----
ENTITY_CHARACTER = "character"
ENTITY_LOCATION = "location"
ENTITY_PROP = "prop"
ENTITY_EVENT = "event"
ENTITY_TYPES = (ENTITY_CHARACTER, ENTITY_LOCATION, ENTITY_PROP, ENTITY_EVENT)
ENTITY_ID_PREFIXES = {
    ENTITY_CHARACTER: "NCHAR_",
    ENTITY_LOCATION: "NLOC_",
    ENTITY_PROP: "NPROP_",
    ENTITY_EVENT: "NEVT_",
}
RESOLUTION_STATUSES = (STATUS_CANDIDATE, STATUS_CONFIRMED, "merged", "split",
                       STATUS_UNRESOLVED)

# ---- Event ----
STORY_TIME_ABSOLUTE = "absolute"
STORY_TIME_RELATIVE = "relative"
STORY_TIME_RELATIVE_TO_EVENT = "relative_to_event"
STORY_TIME_UNKNOWN = "unknown"
STORY_TIME_KINDS = (STORY_TIME_ABSOLUTE, STORY_TIME_RELATIVE,
                    STORY_TIME_RELATIVE_TO_EVENT, STORY_TIME_UNKNOWN)
# 只有这两种 kind 允许带 value
STORY_TIME_KINDS_WITH_VALUE = (STORY_TIME_ABSOLUTE, STORY_TIME_RELATIVE)
# 事件类型是**推荐词表**，不是封闭枚举：遇到表外类型只告警、不判非法——
# 小说里的事件形态开放，硬封闭会把模型逼成乱贴标签。
EVENT_TYPES = (
    "appearance", "action", "dialogue", "decision", "discovery", "reveal",
    "conflict", "meeting", "parting", "promise", "betrayal", "gain", "loss",
    "journey", "transformation", "death", "other",
)

# ---- Relation ----
DIRECTIONALITY_DIRECTED = "directed"
DIRECTIONALITY_SYMMETRIC = "symmetric"
DIRECTIONALITIES = (DIRECTIONALITY_DIRECTED, DIRECTIONALITY_SYMMETRIC)
REL_CAUSED_BY = "caused_by"
REL_LEADS_TO = "leads_to"
REL_FORESHADOWS = "foreshadows"
REL_REVEALS = "reveals"
REL_HOLDS = "holds"
REL_TRANSFERRED_TO = "transferred_to"
REL_LOCATED_AT = "located_at"
DIRECTED_RELATIONS = (REL_CAUSED_BY, REL_LEADS_TO, REL_FORESHADOWS, REL_REVEALS,
                      REL_HOLDS, REL_TRANSFERRED_TO, REL_LOCATED_AT)
REL_ALLIES_WITH = "allies_with"
REL_CONFLICTS_WITH = "conflicts_with"
REL_SIBLING_OF = "sibling_of"
SYMMETRIC_RELATIONS = (REL_ALLIES_WITH, REL_CONFLICTS_WITH, REL_SIBLING_OF)
RELATION_TYPES = DIRECTED_RELATIONS + SYMMETRIC_RELATIONS
RELATION_DIRECTIONALITY = {
    **{r: DIRECTIONALITY_DIRECTED for r in DIRECTED_RELATIONS},
    **{r: DIRECTIONALITY_SYMMETRIC for r in SYMMETRIC_RELATIONS},
}

# ---- CharacterState ----
KNOWLEDGE_UNAWARE = "unaware"
KNOWLEDGE_SUSPECTS = "suspects"
KNOWLEDGE_KNOWS = "knows"
KNOWLEDGE_UNDETERMINED = "undetermined"
KNOWLEDGE_STATES = (KNOWLEDGE_UNAWARE, KNOWLEDGE_SUSPECTS, KNOWLEDGE_KNOWS,
                    KNOWLEDGE_UNDETERMINED)

# ---- Evidence（P2 建立，P1 只占位）----
SOURCE_INTEGRITY_STATUSES = ("verified", "mismatch", "stale")
CLAIM_SUPPORT_STATUSES = ("supports", "contradicts", "insufficient", "ambiguous")

# ---- 生产资产映射（§4：资产审核时建立，P1 不产出）----
MAPPING_STATUSES = ("proposed", "approved", "rejected", "superseded")

# ---------------------------------------------------------------- ID 形状

_ID_RE = {
    "evidence_ref_id": re.compile(r"^EREF_\d{3}_\d{4}$"),
    "span_id": re.compile(r"^SPAN_[0-9a-f]{12}$"),
    "paragraph_id": re.compile(r"^PAR_\d{3,}$"),
    # UNIT_<类型大写>_<三位序号>，类型本身可含下划线（UNKNOWN_SECTION）；切块加 _P<两位>
    "unit_id": re.compile(r"^UNIT_[A-Z]+(?:_[A-Z]+)*_\d{3}(?:_P\d{2})?$"),
    "analysis_id": re.compile(r"^ANA_\d{3}$"),
    "event_id": re.compile(r"^EVT_\d{3}_\d{3}$"),
    "fact_id": re.compile(r"^FACT_\d{3}_\d{3}$"),
    "mention_id": re.compile(r"^MENT_\d{3}_\d{3}$"),
    # 单元内状态：STATE_<单元序号>_<序号>；跨单元状态：STATE_X_<内容哈希 12 位>
    "state_id": re.compile(r"^STATE_\d{3}_\d{3}$|^STATE_X_[0-9a-f]{12}$"),
    "scene_id": re.compile(r"^SC_\d{3}_\d{3}$"),
    # 单元内的认知条目：KNOW_<单元序号>_<状态序号>_<序号>；跨单元状态的：KNOW_X_<内容哈希>
    "knowledge_item_id": re.compile(r"^KNOW_\d{3}_\d{3}_\d{2}$|^KNOW_X_[0-9a-f]{12}$"),
    # 单元内关系：REL_<单元序号>_<序号>；跨单元关系：RELX_<内容哈希 12 位>
    "relation_id": re.compile(r"^REL_\d{3}_\d{3}$|^RELX_[0-9a-f]{12}$"),
}
_ENTITY_ID_RE = re.compile(r"^N(?:CHAR|LOC|PROP|EVT)_[0-9a-z]{3,}$")
_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

PROVENANCE_REQUIRED = ("model_id", "prompt_revision", "prompt_sha256",
                       "schema_revision", "novel_version_id")


def is_entity_id(value: str) -> bool:
    return bool(_ENTITY_ID_RE.match(value or ""))


def entity_id_prefix(entity_id: str) -> str | None:
    """由实体 ID 反查实体类型前缀（``NCHAR_`` …）；不是实体 ID 返回 ``None``。"""
    for prefix in ENTITY_ID_PREFIXES.values():
        if (entity_id or "").startswith(prefix):
            return prefix
    return None


# ---------------------------------------------------------------- 反序列化工具

def _str(v, default: str = "") -> str:
    return default if v is None else str(v)


def _num(v, default: float = 0.0) -> float:
    if v is None or isinstance(v, bool):
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _opt(v):
    return None if v is None else v


def _items(v) -> tuple:
    return tuple(v) if isinstance(v, (list, tuple)) else ()


def _strs(v) -> tuple[str, ...]:
    return tuple(str(x) for x in _items(v))


def _dicts(v) -> tuple[dict, ...]:
    return tuple(dict(x) for x in _items(v) if isinstance(x, dict))


# ---------------------------------------------------------------- 实体

@dataclass(frozen=True)
class EvidenceRef:
    """引用候选。``verification_status`` 在 P1 **恒为** ``pending``。"""
    evidence_ref_id: str = ""
    span_id: str = ""
    unit_id: str = ""
    paragraph_id: str = ""
    quote: str = ""
    evidence_role: str = ""
    verification_status: str = VERIFICATION_PENDING
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "EvidenceRef":
        d = d or {}
        return cls(
            evidence_ref_id=_str(d.get("evidence_ref_id")),
            span_id=_str(d.get("span_id")),
            unit_id=_str(d.get("unit_id")),
            paragraph_id=_str(d.get("paragraph_id")),
            quote=_str(d.get("quote")),
            evidence_role=_str(d.get("evidence_role")),
            verification_status=_str(d.get("verification_status"), VERIFICATION_PENDING),
            note=_str(d.get("note")),
        )


@dataclass(frozen=True)
class Evidence:
    """正式证据实体——**P2 建立，P1 只占位**，理解层不产出它。

    两个验证维度必须分开：``source_integrity``（引用是真的吗）与
    ``claim_support``（这段原文支持这条事实吗）。"原文里有这句话" ≠
    "原文证明她已经知道了"。
    """
    evidence_id: str = ""
    evidence_ref_id: str = ""
    span_id: str = ""
    fact_id: str = ""
    evidence_role: str = ""
    source_integrity: dict = field(default_factory=dict)
    claim_support: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Evidence":
        d = d or {}
        return cls(
            evidence_id=_str(d.get("evidence_id")),
            evidence_ref_id=_str(d.get("evidence_ref_id")),
            span_id=_str(d.get("span_id")),
            fact_id=_str(d.get("fact_id")),
            evidence_role=_str(d.get("evidence_role")),
            source_integrity=dict(d.get("source_integrity") or {}),
            claim_support=dict(d.get("claim_support") or {}),
        )


@dataclass(frozen=True)
class Fact:
    """事实断言（候选）。``basis_type`` 与 ``status`` 正交，不得互相改写。"""
    fact_id: str = ""
    basis_type: str = ""
    description: str = ""
    subject_entity_ids: tuple[str, ...] = ()
    object_entity_ids: tuple[str, ...] = ()
    predicate: str = ""
    evidence_refs: tuple[str, ...] = ()
    confidence: float = 0.0
    status: str = STATUS_CANDIDATE

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Fact":
        d = d or {}
        return cls(
            fact_id=_str(d.get("fact_id")),
            basis_type=_str(d.get("basis_type")),
            description=_str(d.get("description")),
            subject_entity_ids=_strs(d.get("subject_entity_ids")),
            object_entity_ids=_strs(d.get("object_entity_ids")),
            predicate=_str(d.get("predicate")),
            evidence_refs=_strs(d.get("evidence_refs")),
            confidence=_num(d.get("confidence")),
            status=_str(d.get("status"), STATUS_CANDIDATE),
        )


@dataclass(frozen=True)
class NovelEntity:
    """小说实体。``merged`` 的实体**保留在注册表里**并记录 ``merged_into``——
    保留原实体与合并记录，不覆盖历史。"""
    entity_id: str = ""
    entity_type: str = ""
    canonical_name: str = ""
    aliases: tuple[str, ...] = ()
    first_seen_unit_id: str = ""
    mention_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    resolution_status: str = STATUS_CANDIDATE
    # ---- 程序附加（契约未列，用于追溯与后续消歧）----
    merged_into: str | None = None
    merge_history: tuple[dict, ...] = ()       # 被合并进来的记录
    unresolved_reason: str = ""
    summaries: tuple[dict, ...] = ()           # 各单元模型给的一句话描述

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "NovelEntity":
        d = d or {}
        return cls(
            entity_id=_str(d.get("entity_id")),
            entity_type=_str(d.get("entity_type")),
            canonical_name=_str(d.get("canonical_name")),
            aliases=_strs(d.get("aliases")),
            first_seen_unit_id=_str(d.get("first_seen_unit_id")),
            mention_refs=_strs(d.get("mention_refs")),
            evidence_refs=_strs(d.get("evidence_refs")),
            resolution_status=_str(d.get("resolution_status"), STATUS_CANDIDATE),
            merged_into=_opt(d.get("merged_into")),
            merge_history=_dicts(d.get("merge_history")),
            unresolved_reason=_str(d.get("unresolved_reason")),
            summaries=_dicts(d.get("summaries")),
        )

    @property
    def display_name(self) -> str:
        return self.canonical_name or self.entity_id


@dataclass(frozen=True)
class CharacterMention:
    """角色出现。``entity_id`` 指向**小说实体**；无法归属时只留 ``surface_name``。"""
    mention_id: str = ""
    unit_id: str = ""
    paragraph_id: str = ""
    entity_id: str | None = None
    surface_name: str = ""
    matched_aliases: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    state_hints: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    unresolved_entity: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CharacterMention":
        d = d or {}
        return cls(
            mention_id=_str(d.get("mention_id")),
            unit_id=_str(d.get("unit_id")),
            paragraph_id=_str(d.get("paragraph_id")),
            entity_id=_opt(d.get("entity_id")),
            surface_name=_str(d.get("surface_name")),
            matched_aliases=_strs(d.get("matched_aliases")),
            actions=_strs(d.get("actions")),
            state_hints=_strs(d.get("state_hints")),
            evidence_refs=_strs(d.get("evidence_refs")),
            unresolved_entity=bool(d.get("unresolved_entity")),
        )


@dataclass(frozen=True)
class StoryTime:
    """故事内时间——与 ``narrative_order``（叙述顺序）分开存。

    ``kind == "unknown"`` 合法且常见：**原文没说的时间不许编**。
    """
    kind: str = STORY_TIME_UNKNOWN
    value: str | None = None
    anchor_event_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "StoryTime":
        d = d or {}
        return cls(
            kind=_str(d.get("kind"), STORY_TIME_UNKNOWN),
            value=_opt(d.get("value")),
            anchor_event_id=_opt(d.get("anchor_event_id")),
        )


@dataclass(frozen=True)
class Event:
    """事件。``facts`` 是 ``fact_id`` 列表，指向 :class:`NarrativeUnitAnalysis.facts`。"""
    event_id: str = ""
    unit_id: str = ""
    paragraph_ids: tuple[str, ...] = ()
    event_type: str = ""
    description: str = ""
    participant_entity_ids: tuple[str, ...] = ()
    location_entity_id: str | None = None
    prop_entity_ids: tuple[str, ...] = ()
    narrative_order: int = 0
    story_time: StoryTime = field(default_factory=StoryTime)
    cause_event_ids: tuple[str, ...] = ()
    consequence_event_ids: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    status: str = STATUS_CANDIDATE

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Event":
        d = d or {}
        return cls(
            event_id=_str(d.get("event_id")),
            unit_id=_str(d.get("unit_id")),
            paragraph_ids=_strs(d.get("paragraph_ids")),
            event_type=_str(d.get("event_type")),
            description=_str(d.get("description")),
            participant_entity_ids=_strs(d.get("participant_entity_ids")),
            location_entity_id=_opt(d.get("location_entity_id")),
            prop_entity_ids=_strs(d.get("prop_entity_ids")),
            narrative_order=int(_num(d.get("narrative_order"), 0)),
            story_time=StoryTime.from_dict(d.get("story_time")),
            cause_event_ids=_strs(d.get("cause_event_ids")),
            consequence_event_ids=_strs(d.get("consequence_event_ids")),
            facts=_strs(d.get("facts")),
            evidence_refs=_strs(d.get("evidence_refs")),
            status=_str(d.get("status"), STATUS_CANDIDATE),
        )


@dataclass(frozen=True)
class Relation:
    """关系。对称关系只存一条（按 ID 字典序小的在前），程序必须按方向性去重。"""
    relation_id: str = ""
    source_entity_type: str = ""
    source_entity_id: str = ""
    target_entity_type: str = ""
    target_entity_id: str = ""
    relation_type: str = ""
    directionality: str = ""
    status: str = STATUS_CANDIDATE
    confidence: float = 0.0
    cross_unit: bool = False
    evidence_refs: tuple[str, ...] = ()
    # ---- 程序附加：这条关系由哪一步产出、依赖哪些单元 ----
    origin: str = ANALYSIS_UNIT_READING
    dependency_unit_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Relation":
        d = d or {}
        return cls(
            relation_id=_str(d.get("relation_id")),
            source_entity_type=_str(d.get("source_entity_type")),
            source_entity_id=_str(d.get("source_entity_id")),
            target_entity_type=_str(d.get("target_entity_type")),
            target_entity_id=_str(d.get("target_entity_id")),
            relation_type=_str(d.get("relation_type")),
            directionality=_str(d.get("directionality")),
            status=_str(d.get("status"), STATUS_CANDIDATE),
            confidence=_num(d.get("confidence")),
            cross_unit=bool(d.get("cross_unit")),
            evidence_refs=_strs(d.get("evidence_refs")),
            origin=_str(d.get("origin"), ANALYSIS_UNIT_READING),
            dependency_unit_ids=_strs(d.get("dependency_unit_ids")),
        )


@dataclass(frozen=True)
class KnowledgeItem:
    knowledge_item_id: str = ""
    topic: str = ""
    knowledge_state: str = KNOWLEDGE_UNDETERMINED
    evidence_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "KnowledgeItem":
        d = d or {}
        return cls(
            knowledge_item_id=_str(d.get("knowledge_item_id")),
            topic=_str(d.get("topic")),
            knowledge_state=_str(d.get("knowledge_state"), KNOWLEDGE_UNDETERMINED),
            evidence_refs=_strs(d.get("evidence_refs")),
        )


@dataclass(frozen=True)
class Concealment:
    """隐瞒——「知道但不说」是人物对信息采取的**行为**，不是知识状态。"""
    is_concealed: bool = False
    concealed_from_entity_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Concealment":
        d = d or {}
        return cls(
            is_concealed=bool(d.get("is_concealed")),
            concealed_from_entity_ids=_strs(d.get("concealed_from_entity_ids")),
            evidence_refs=_strs(d.get("evidence_refs")),
        )


@dataclass(frozen=True)
class StateRelationship:
    target_entity_id: str = ""
    relation: str = ""
    status: str = STATUS_CANDIDATE

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "StateRelationship":
        d = d or {}
        return cls(
            target_entity_id=_str(d.get("target_entity_id")),
            relation=_str(d.get("relation")),
            status=_str(d.get("status"), STATUS_CANDIDATE),
        )


@dataclass(frozen=True)
class CharacterState:
    """人物状态（带事件锚点与证据）。"""
    state_id: str = ""
    entity_id: str = ""
    unit_id: str = ""
    anchor_event_id: str | None = None
    valid_from_event: str | None = None
    valid_until_event: str | None = None
    knowledge: tuple[KnowledgeItem, ...] = ()
    concealment: Concealment = field(default_factory=Concealment)
    emotional_state: str = ""
    held_prop_entity_ids: tuple[str, ...] = ()
    relationships: tuple[StateRelationship, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    status: str = STATUS_CANDIDATE
    # ---- 程序附加：跨单元状态由哪一步产出、依赖哪些单元 ----
    origin: str = ANALYSIS_UNIT_READING
    dependency_unit_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CharacterState":
        d = d or {}
        return cls(
            state_id=_str(d.get("state_id")),
            entity_id=_str(d.get("entity_id")),
            unit_id=_str(d.get("unit_id")),
            anchor_event_id=_opt(d.get("anchor_event_id")),
            valid_from_event=_opt(d.get("valid_from_event")),
            valid_until_event=_opt(d.get("valid_until_event")),
            knowledge=tuple(KnowledgeItem.from_dict(k) for k in _items(d.get("knowledge"))),
            concealment=Concealment.from_dict(d.get("concealment")),
            emotional_state=_str(d.get("emotional_state")),
            held_prop_entity_ids=_strs(d.get("held_prop_entity_ids")),
            relationships=tuple(StateRelationship.from_dict(r)
                                for r in _items(d.get("relationships"))),
            evidence_refs=_strs(d.get("evidence_refs")),
            status=_str(d.get("status"), STATUS_CANDIDATE),
            origin=_str(d.get("origin"), ANALYSIS_UNIT_READING),
            dependency_unit_ids=_strs(d.get("dependency_unit_ids")),
        )


@dataclass(frozen=True)
class Scene:
    scene_id: str = ""
    paragraph_ids: tuple[str, ...] = ()
    summary: str = ""
    evidence_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Scene":
        d = d or {}
        return cls(
            scene_id=_str(d.get("scene_id")),
            paragraph_ids=_strs(d.get("paragraph_ids")),
            summary=_str(d.get("summary")),
            evidence_refs=_strs(d.get("evidence_refs")),
        )


@dataclass(frozen=True)
class NarrativeUnitAnalysis:
    """一次单元分析的产物。``unit_hash`` 变化即意味着该分析失效。

    ``overview`` 是**导航摘要**，不得替代 ``events`` / ``facts`` / ``evidence_refs``。
    ``evidence_refs`` 是本单元的 EvidenceRef 表（引用候选，``pending``）；
    其余各项里的 ``evidence_refs`` 字段都是指向这张表的 ID。
    """
    analysis_id: str = ""
    unit_id: str = ""
    unit_type: str = ""
    unit_hash: str = ""
    novel_version_id: str = ""
    parser_version: str = ""
    overview: str = ""
    scenes: tuple[Scene, ...] = ()
    mentions: tuple[CharacterMention, ...] = ()
    events: tuple[Event, ...] = ()
    facts: tuple[Fact, ...] = ()
    relations: tuple[Relation, ...] = ()
    states: tuple[CharacterState, ...] = ()
    foreshadowing_candidates: tuple[dict, ...] = ()
    reveals: tuple[dict, ...] = ()
    continuity_notes: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    evidence_refs: tuple[EvidenceRef, ...] = ()
    provenance: dict = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    # ---- 程序附加：语义缓存键（不含版本），用于依赖图与增量 ----
    semantic_cache_key: str = ""

    def to_dict(self) -> dict:
        return {
            "analysis_id": self.analysis_id,
            "unit_id": self.unit_id,
            "unit_type": self.unit_type,
            "unit_hash": self.unit_hash,
            "novel_version_id": self.novel_version_id,
            "parser_version": self.parser_version,
            "overview": self.overview,
            "scenes": [s.to_dict() for s in self.scenes],
            "mentions": [m.to_dict() for m in self.mentions],
            "events": [e.to_dict() for e in self.events],
            "facts": [f.to_dict() for f in self.facts],
            "relations": [r.to_dict() for r in self.relations],
            "states": [s.to_dict() for s in self.states],
            "foreshadowing_candidates": [dict(x) for x in self.foreshadowing_candidates],
            "reveals": [dict(x) for x in self.reveals],
            "continuity_notes": list(self.continuity_notes),
            "open_questions": list(self.open_questions),
            "evidence_refs": [e.to_dict() for e in self.evidence_refs],
            "provenance": dict(self.provenance),
            "warnings": list(self.warnings),
            "semantic_cache_key": self.semantic_cache_key,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "NarrativeUnitAnalysis":
        d = d or {}
        return cls(
            analysis_id=_str(d.get("analysis_id")),
            unit_id=_str(d.get("unit_id")),
            unit_type=_str(d.get("unit_type")),
            unit_hash=_str(d.get("unit_hash")),
            novel_version_id=_str(d.get("novel_version_id")),
            parser_version=_str(d.get("parser_version")),
            overview=_str(d.get("overview")),
            scenes=tuple(Scene.from_dict(s) for s in _items(d.get("scenes"))),
            mentions=tuple(CharacterMention.from_dict(m) for m in _items(d.get("mentions"))),
            events=tuple(Event.from_dict(e) for e in _items(d.get("events"))),
            facts=tuple(Fact.from_dict(f) for f in _items(d.get("facts"))),
            relations=tuple(Relation.from_dict(r) for r in _items(d.get("relations"))),
            states=tuple(CharacterState.from_dict(s) for s in _items(d.get("states"))),
            foreshadowing_candidates=_dicts(d.get("foreshadowing_candidates")),
            reveals=_dicts(d.get("reveals")),
            continuity_notes=_strs(d.get("continuity_notes")),
            open_questions=_strs(d.get("open_questions")),
            evidence_refs=tuple(EvidenceRef.from_dict(e)
                                for e in _items(d.get("evidence_refs"))),
            provenance=dict(d.get("provenance") or {}),
            warnings=_strs(d.get("warnings")),
            semantic_cache_key=_str(d.get("semantic_cache_key")),
        )


@dataclass(frozen=True)
class GlobalStoryMap:
    """全书理解——**导航层**，不取代单元原文。

    每条跨单元结论都必须带 ``unit_refs`` 或 ``evidence_refs``；
    ``coverage.units_missing`` 显式记录没读到的单元——**不许假装全书都读了**。
    嵌套列表保持契约的 JSON 形态（dict 列表），由 :func:`validate_global_map` 逐字段校验。
    """
    global_id: str = ""
    novel_version_id: str = ""
    strategy: str = ""
    premise: str = ""
    major_arcs: tuple[dict, ...] = ()
    plot_stages: tuple[dict, ...] = ()
    main_conflicts: tuple[dict, ...] = ()
    key_characters: tuple[dict, ...] = ()
    important_events: tuple[dict, ...] = ()
    relationship_overview: tuple[dict, ...] = ()
    world_rules: tuple[dict, ...] = ()
    major_locations: tuple[dict, ...] = ()
    important_objects: tuple[dict, ...] = ()
    foreshadowing_map: tuple[dict, ...] = ()
    unresolved_questions: tuple[str, ...] = ()
    contradictions: tuple[dict, ...] = ()
    unit_refs: tuple[str, ...] = ()
    coverage: dict = field(default_factory=dict)
    provenance: dict = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        out = asdict(self)
        return out

    @classmethod
    def from_dict(cls, d: dict) -> "GlobalStoryMap":
        d = d or {}
        return cls(
            global_id=_str(d.get("global_id")),
            novel_version_id=_str(d.get("novel_version_id")),
            strategy=_str(d.get("strategy")),
            premise=_str(d.get("premise")),
            major_arcs=_dicts(d.get("major_arcs")),
            plot_stages=_dicts(d.get("plot_stages")),
            main_conflicts=_dicts(d.get("main_conflicts")),
            key_characters=_dicts(d.get("key_characters")),
            important_events=_dicts(d.get("important_events")),
            relationship_overview=_dicts(d.get("relationship_overview")),
            world_rules=_dicts(d.get("world_rules")),
            major_locations=_dicts(d.get("major_locations")),
            important_objects=_dicts(d.get("important_objects")),
            foreshadowing_map=_dicts(d.get("foreshadowing_map")),
            unresolved_questions=_strs(d.get("unresolved_questions")),
            contradictions=_dicts(d.get("contradictions")),
            unit_refs=_strs(d.get("unit_refs")),
            coverage=dict(d.get("coverage") or {}),
            provenance=dict(d.get("provenance") or {}),
            warnings=_strs(d.get("warnings")),
        )


@dataclass(frozen=True)
class AssetMapping:
    """小说实体 ↔ 生产资产映射（契约 §4）。**在资产审核时建立，理解层不产出。**"""
    mapping_id: str = ""
    novel_entity_id: str = ""
    asset_ref: dict = field(default_factory=dict)
    mapping_status: str = "proposed"
    created_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AssetMapping":
        d = d or {}
        return cls(
            mapping_id=_str(d.get("mapping_id")),
            novel_entity_id=_str(d.get("novel_entity_id")),
            asset_ref=dict(d.get("asset_ref") or {}),
            mapping_status=_str(d.get("mapping_status"), "proposed"),
            created_at=_str(d.get("created_at")),
        )


# ---------------------------------------------------------------- Provenance

PROVENANCE_KEYS = (
    "analysis_type", "model_id", "provider_id", "prompt_revision", "prompt_sha256",
    "schema_revision", "generation_config", "token_usage", "novel_version_id",
    "created_at",
)


def make_provenance(
    analysis_type: str,
    *,
    model_id: str,
    provider_id: str,
    prompt_revision: str,
    prompt_sha256: str,
    generation_config: dict,
    novel_version_id: str,
    created_at: str,
    token_usage: dict | None = None,
) -> dict:
    """构造 provenance。四个必填项缺任一项 → 该分析视为**不可重放**。"""
    return {
        "analysis_type": analysis_type,
        "model_id": model_id,
        "provider_id": provider_id,
        "prompt_revision": prompt_revision,
        "prompt_sha256": prompt_sha256,
        "schema_revision": SCHEMA_REVISION_FOR[analysis_type],
        "generation_config": dict(generation_config or {}),
        "token_usage": dict(token_usage or {}),
        "novel_version_id": novel_version_id,
        "created_at": created_at,
    }


def validate_provenance(provenance: dict, *, novel_version_id: str | None = None) -> list[str]:
    """可重放性检查：四个必填项齐全、时间戳是 UTC ISO 8601、版本一致。"""
    p = provenance or {}
    out: list[str] = []
    missing = [k for k in PROVENANCE_REQUIRED if not p.get(k)]
    if missing:
        out.append(f"provenance 缺少必填项 {missing}——该分析不可重放")
    if p.get("created_at") and not _UTC_RE.match(str(p["created_at"])):
        out.append(f"provenance.created_at 不是 UTC ISO 8601：{p['created_at']!r}")
    if p.get("prompt_sha256") and not _SHA256_RE.match(str(p["prompt_sha256"])):
        out.append("provenance.prompt_sha256 形状非法（应为 sha256:<64 hex>）")
    if p.get("analysis_type") and p["analysis_type"] not in ANALYSIS_TYPES:
        out.append(f"provenance.analysis_type 未知：{p['analysis_type']!r}")
    elif p.get("analysis_type") and p.get("schema_revision") != \
            SCHEMA_REVISION_FOR.get(p["analysis_type"]):
        out.append(f"provenance.schema_revision 与 analysis_type 不绑定："
                   f"{p.get('schema_revision')!r}")
    if novel_version_id is not None and p.get("novel_version_id") not in (None, "", novel_version_id):
        out.append(f"provenance 绑定版本 {p['novel_version_id']} 与当前 {novel_version_id} 不一致")
    return out


# ---------------------------------------------------------------- 校验器

@dataclass(frozen=True)
class ValidationReport:
    """校验结果。``errors`` 触发修复轮；``warnings`` 只记录、不阻断。"""
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict:
        return {"errors": list(self.errors), "warnings": list(self.warnings)}


def _check_id(kind: str, value: str, where: str, errors: list) -> None:
    pattern = _ID_RE.get(kind)
    if not value:
        errors.append(f"{where}：{kind} 为空")
    elif pattern is None or not pattern.match(value):
        errors.append(f"{where}：{kind} 形状非法：{value!r}")


def validate_cross_unit_state(state: CharacterState, *, entity_types: dict | None = None,
                              event_index: dict | None = None,
                              known_evidence_refs: set | None = None) -> ValidationReport:
    """跨单元状态的严格校验（它不在任何单元分析里，所以要单独查）。

    ``event_index`` 是 :func:`~novel_context.understanding.steps.event_index` 的产物
    （event_id → {unit_id, participants, …}）。
    """
    errors: list[str] = []
    warnings: list[str] = []
    w = f"state {state.state_id}"
    _check_id("state_id", state.state_id, "cross-unit state", errors)
    if entity_types is not None and entity_types.get(state.entity_id) != ENTITY_CHARACTER:
        errors.append(f"{w}：entity_id {state.entity_id} 不是注册表里的人物")
    if state.status == STATUS_CONFIRMED:
        errors.append(f"{w}：P1 不产出 confirmed")

    def involves(event_id: str | None, label: str) -> None:
        if not event_id:
            return
        info = (event_index or {}).get(event_id)
        if event_index is not None:
            if info is None:
                errors.append(f"{w}：{label} {event_id} 不存在或没有原文证据")
            elif state.entity_id not in info["participants"]:
                errors.append(f"{w}：{label} {event_id} 的参与者里没有 {state.entity_id}"
                              "——状态的事件锚点必须属于同一实体")

    involves(state.anchor_event_id, "anchor_event")
    involves(state.valid_from_event, "valid_from_event")
    involves(state.valid_until_event, "valid_until_event")
    if state.valid_from_event and state.valid_from_event == state.valid_until_event:
        errors.append(f"{w}：valid_from_event 与 valid_until_event 相同，区间为空")
    for k in state.knowledge:
        kw = f"{w} knowledge {k.knowledge_item_id}"
        _check_id("knowledge_item_id", k.knowledge_item_id, "knowledge", errors)
        if k.knowledge_state not in KNOWLEDGE_STATES:
            errors.append(f"{kw}：knowledge_state 非法：{k.knowledge_state!r}")
        _check_evidence_refs(k.evidence_refs, known_evidence_refs or set(), kw, errors, warnings)
    c = state.concealment
    if c.is_concealed != bool(c.concealed_from_entity_ids):
        errors.append(f"{w}：is_concealed 与 concealed_from_entity_ids 必须同时有或同时无")
    _check_evidence_refs(c.evidence_refs, known_evidence_refs or set(), w, errors, warnings)
    if entity_types is not None:
        _check_entities(c.concealed_from_entity_ids, entity_types, w, errors,
                        expected_type=ENTITY_CHARACTER)
        _check_entities(state.held_prop_entity_ids, entity_types, w, errors,
                        expected_type=ENTITY_PROP)
    _check_evidence_refs(state.evidence_refs, known_evidence_refs or set(), w, errors, warnings)
    if not state.evidence_refs:
        errors.append(f"{w}：没有任何已解析的证据")
    if len(state.dependency_unit_ids) < 2:
        errors.append(f"{w}：依据不足两个单元，不是跨单元状态")
    return ValidationReport(errors=tuple(errors), warnings=tuple(warnings))


def _check_evidence_refs(refs, known: set, where: str, errors: list, warnings: list,
                         *, require: bool = False) -> None:
    bad = [r for r in refs if r not in known]
    if bad:
        errors.append(f"{where}：引用了不存在的 EvidenceRef {bad}")
    if require and not refs:
        warnings.append(f"{where}：没有任何已解析的证据（unresolved_evidence）")


def _check_entities(ids, entity_types: dict | None, where: str, errors: list,
                    *, expected_type: str | None = None) -> None:
    for eid in ids:
        if entity_types is None:
            if not is_entity_id(eid):
                errors.append(f"{where}：实体 ID 形状非法：{eid!r}")
            continue
        actual = entity_types.get(eid)
        if actual is None:
            errors.append(f"{where}：引用了注册表里不存在的实体 {eid}")
        elif expected_type is not None and actual != expected_type:
            errors.append(f"{where}：{eid} 应为 {expected_type}，实际是 {actual}")


def validate_unit_analysis(
    analysis: NarrativeUnitAnalysis,
    *,
    entity_types: dict | None = None,       # entity_id → entity_type；None = 只查形状
    paragraph_ids: set | None = None,       # 该单元的段落 ID；None = 不查归属
    novel_version_id: str | None = None,
) -> ValidationReport:
    """严格校验一份单元分析。``entity_types`` / ``paragraph_ids`` 给了才做引用完整性检查。"""
    errors: list[str] = []
    warnings: list[str] = []
    a = analysis

    _check_id("analysis_id", a.analysis_id, "analysis", errors)
    _check_id("unit_id", a.unit_id, "analysis", errors)
    if not a.unit_type:
        errors.append("analysis：unit_type 为空")
    if not _SHA256_RE.match(a.unit_hash or ""):
        errors.append("analysis：unit_hash 形状非法（应为 sha256:<64 hex>）")
    if not a.novel_version_id:
        errors.append("analysis：novel_version_id 缺失")
    elif novel_version_id is not None and a.novel_version_id != novel_version_id:
        errors.append(f"analysis：绑定版本 {a.novel_version_id} 与当前 {novel_version_id} 不一致")
    if not a.parser_version:
        errors.append("analysis：parser_version 缺失")
    if not a.overview.strip():
        errors.append("analysis：overview 为空")

    errors.extend(validate_provenance(a.provenance, novel_version_id=a.novel_version_id or None))

    # ---- EvidenceRef：P1 恒为 pending ----
    erefs = a.evidence_refs
    known: set[str] = set()
    for e in erefs:
        _check_id("evidence_ref_id", e.evidence_ref_id, "evidence", errors)
        _check_id("span_id", e.span_id, f"evidence {e.evidence_ref_id}", errors)
        known.add(e.evidence_ref_id)
        if e.verification_status != VERIFICATION_PENDING:
            errors.append(f"evidence {e.evidence_ref_id}：P1 的 verification_status 必须为 "
                          f"pending，实际 {e.verification_status!r}")
        if e.evidence_role not in EVIDENCE_ROLES:
            errors.append(f"evidence {e.evidence_ref_id}：evidence_role 非法：{e.evidence_role!r}")
        if not e.quote:
            errors.append(f"evidence {e.evidence_ref_id}：quote 为空")
        if e.unit_id != a.unit_id:
            errors.append(f"evidence {e.evidence_ref_id}：unit_id {e.unit_id!r} 不属于本单元")
        if paragraph_ids is not None and e.paragraph_id not in paragraph_ids:
            errors.append(f"evidence {e.evidence_ref_id}：paragraph_id {e.paragraph_id} "
                          f"不在本单元段落内")
    if len(known) != len(erefs):
        errors.append("evidence：evidence_ref_id 重复")

    def in_unit(paragraph: str, where: str) -> None:
        if paragraph_ids is not None and paragraph not in paragraph_ids:
            errors.append(f"{where}：paragraph_id {paragraph} 不在本单元段落内")

    # ---- Mentions ----
    seen: set[str] = set()
    for m in a.mentions:
        w = f"mention {m.mention_id}"
        _check_id("mention_id", m.mention_id, "mention", errors)
        if m.mention_id in seen:
            errors.append(f"{w}：mention_id 重复")
        seen.add(m.mention_id)
        if m.unit_id != a.unit_id:
            errors.append(f"{w}：unit_id 不属于本单元")
        if not m.surface_name:
            errors.append(f"{w}：surface_name 为空")
        if m.entity_id is None and not m.unresolved_entity:
            errors.append(f"{w}：没有 entity_id 却未标 unresolved_entity（不许硬塞，也不许悬空）")
        if m.entity_id is not None:
            if m.unresolved_entity:
                errors.append(f"{w}：既有 entity_id 又标 unresolved_entity，自相矛盾")
            else:
                _check_entities([m.entity_id], entity_types, w, errors,
                                expected_type=ENTITY_CHARACTER)
        in_unit(m.paragraph_id, w)
        _check_evidence_refs(m.evidence_refs, known, w, errors, warnings, require=True)
    if len(seen) != len(a.mentions):
        errors.append("mentions：mention_id 重复")

    # ---- Facts（先建表，事件引用它们）----
    fact_ids: set[str] = set()
    for f in a.facts:
        w = f"fact {f.fact_id}"
        _check_id("fact_id", f.fact_id, "fact", errors)
        fact_ids.add(f.fact_id)
        if f.basis_type not in BASIS_TYPES:
            errors.append(f"{w}：basis_type 非法：{f.basis_type!r}")
        if f.status not in FACT_STATUSES:
            errors.append(f"{w}：status 非法：{f.status!r}")
        elif f.status == STATUS_CONFIRMED:
            errors.append(f"{w}：P1 不产出 confirmed（那是 P2 的权限）")
        if not 0.0 <= f.confidence <= 1.0:
            errors.append(f"{w}：confidence 超出 [0,1]：{f.confidence}")
        if not f.description:
            errors.append(f"{w}：description 为空")
        _check_entities(f.subject_entity_ids, entity_types, w, errors)
        _check_entities(f.object_entity_ids, entity_types, w, errors)
        _check_evidence_refs(f.evidence_refs, known, w, errors, warnings, require=True)
    if len(fact_ids) != len(a.facts):
        errors.append("facts：fact_id 重复")

    # ---- Events ----
    event_ids: set[str] = set()
    orders: set[int] = set()
    for e in a.events:
        w = f"event {e.event_id}"
        _check_id("event_id", e.event_id, "event", errors)
        event_ids.add(e.event_id)
        if e.unit_id != a.unit_id:
            errors.append(f"{w}：unit_id 不属于本单元")
        if not e.paragraph_ids:
            errors.append(f"{w}：paragraph_ids 为空")
        for p in e.paragraph_ids:
            in_unit(p, w)
        if e.event_type not in EVENT_TYPES:
            warnings.append(f"{w}：event_type {e.event_type!r} 不在推荐词表内")
        if not e.description:
            errors.append(f"{w}：description 为空")
        if e.narrative_order in orders or e.narrative_order <= 0:
            errors.append(f"{w}：narrative_order 非法或重复：{e.narrative_order}")
        orders.add(e.narrative_order)
        if e.status == STATUS_CONFIRMED:
            errors.append(f"{w}：P1 不产出 confirmed")
        _check_entities(e.participant_entity_ids, entity_types, w, errors,
                        expected_type=ENTITY_CHARACTER)
        _check_entities([e.location_entity_id] if e.location_entity_id else [],
                        entity_types, w, errors, expected_type=ENTITY_LOCATION)
        _check_entities(e.prop_entity_ids, entity_types, w, errors, expected_type=ENTITY_PROP)
        st = e.story_time
        if st.kind not in STORY_TIME_KINDS:
            errors.append(f"{w}：story_time.kind 非法：{st.kind!r}")
        else:
            if st.kind in STORY_TIME_KINDS_WITH_VALUE and st.value in (None, ""):
                errors.append(f"{w}：story_time.kind={st.kind} 却没有 value")
            if st.kind not in STORY_TIME_KINDS_WITH_VALUE and st.value not in (None, ""):
                errors.append(f"{w}：story_time.kind={st.kind} 时 value 必须为空"
                              "——原文没说的时间不许编")
            if st.kind == STORY_TIME_RELATIVE_TO_EVENT and not st.anchor_event_id:
                errors.append(f"{w}：relative_to_event 必须带 anchor_event_id")
            if st.kind != STORY_TIME_RELATIVE_TO_EVENT and st.anchor_event_id:
                errors.append(f"{w}：只有 relative_to_event 才允许 anchor_event_id")
        _check_evidence_refs(e.evidence_refs, known, w, errors, warnings, require=True)
    if len(event_ids) != len(a.events):
        errors.append("events：event_id 重复")

    def in_events(ids, w: str) -> None:
        bad = [x for x in ids if x not in event_ids]
        if bad:
            errors.append(f"{w}：引用了不存在的事件 {bad}")

    for e in a.events:
        w = f"event {e.event_id}"
        in_events(e.cause_event_ids, w)
        in_events(e.consequence_event_ids, w)
        if e.event_id in e.cause_event_ids or e.event_id in e.consequence_event_ids:
            errors.append(f"{w}：事件不能是自己的原因或结果")
        if e.story_time.anchor_event_id:
            in_events([e.story_time.anchor_event_id], w)
            if e.story_time.anchor_event_id == e.event_id:
                errors.append(f"{w}：story_time 锚点不能是事件自己")
        bad_facts = [x for x in e.facts if x not in fact_ids]
        if bad_facts:
            errors.append(f"{w}：引用了不存在的 fact {bad_facts}")

    # ---- Relations（单元内）----
    _validate_relations(a.relations, entity_types, known, event_ids, errors, warnings)

    # ---- States ----
    # 字段间关系（契约 §5 点名的例子）：状态的每个事件锚点都必须**属于同一实体**——
    # 锚点事件里得有这个人物，否则"状态从这个事件开始生效"无从谈起。
    events_by_id = {e.event_id: e for e in a.events}

    def event_involves(event_id: str, entity_id: str, w: str) -> None:
        ev = events_by_id.get(event_id)
        if ev is None:
            return                                   # 不存在的事件已由 in_events 报过
        involved = set(ev.participant_entity_ids)
        if entity_id and entity_id not in involved:
            errors.append(f"{w}：锚点事件 {event_id} 的参与者里没有 {entity_id}"
                          "——状态的事件锚点必须属于同一实体")

    state_ids: set[str] = set()
    for s in a.states:
        w = f"state {s.state_id}"
        _check_id("state_id", s.state_id, "state", errors)
        state_ids.add(s.state_id)
        if s.unit_id != a.unit_id:
            errors.append(f"{w}：unit_id 不属于本单元")
        if s.status == STATUS_CONFIRMED:
            errors.append(f"{w}：P1 不产出 confirmed")
        _check_entities([s.entity_id], entity_types, w, errors, expected_type=ENTITY_CHARACTER)
        for ev in (s.anchor_event_id, s.valid_from_event, s.valid_until_event):
            if ev:
                in_events([ev], w)
                event_involves(ev, s.entity_id, w)
        if s.valid_from_event and s.valid_until_event and \
                s.valid_from_event == s.valid_until_event:
            errors.append(f"{w}：valid_from_event 与 valid_until_event 相同，区间为空")
        know_ids: set[str] = set()
        for k in s.knowledge:
            kw = f"state {s.state_id} knowledge {k.knowledge_item_id}"
            _check_id("knowledge_item_id", k.knowledge_item_id, "knowledge", errors)
            know_ids.add(k.knowledge_item_id)
            if k.knowledge_state not in KNOWLEDGE_STATES:
                errors.append(f"{kw}：knowledge_state 非法：{k.knowledge_state!r}")
            if not k.topic:
                errors.append(f"{kw}：topic 为空")
            _check_evidence_refs(k.evidence_refs, known, kw, errors, warnings, require=True)
        if len(know_ids) != len(s.knowledge):
            errors.append(f"{w}：knowledge_item_id 重复")
        c = s.concealment
        if c.is_concealed and not c.concealed_from_entity_ids:
            errors.append(f"{w}：is_concealed=True 却没有 concealed_from_entity_ids")
        if not c.is_concealed and (c.concealed_from_entity_ids or c.evidence_refs):
            errors.append(f"{w}：is_concealed=False 时 concealment 必须为空")
        _check_entities(c.concealed_from_entity_ids, entity_types, w, errors,
                        expected_type=ENTITY_CHARACTER)
        _check_evidence_refs(c.evidence_refs, known, w, errors, warnings)
        _check_entities(s.held_prop_entity_ids, entity_types, w, errors, expected_type=ENTITY_PROP)
        for r in s.relationships:
            _check_entities([r.target_entity_id], entity_types,
                            f"{w} relationship", errors)
            if r.status == STATUS_CONFIRMED:
                errors.append(f"{w} relationship：P1 不产出 confirmed")
        _check_evidence_refs(s.evidence_refs, known, w, errors, warnings, require=True)
    if len(state_ids) != len(a.states):
        errors.append("states：state_id 重复")

    # ---- Scenes / 伏笔 / 揭示 ----
    for s in a.scenes:
        w = f"scene {s.scene_id}"
        _check_id("scene_id", s.scene_id, "scene", errors)
        if not s.paragraph_ids:
            errors.append(f"{w}：paragraph_ids 为空")
        for p in s.paragraph_ids:
            in_unit(p, w)
        _check_evidence_refs(s.evidence_refs, known, w, errors, warnings, require=True)
    for key, items in (("foreshadowing_candidates", a.foreshadowing_candidates),
                       ("reveals", a.reveals)):
        for i, item in enumerate(items):
            w = f"{key}[{i}]"
            if not str(item.get("description") or "").strip():
                errors.append(f"{w}：description 为空")
            refs = tuple(str(x) for x in (item.get("evidence_refs") or ()))
            _check_evidence_refs(refs, known, w, errors, warnings, require=True)

    return ValidationReport(errors=tuple(errors), warnings=tuple(warnings))


def _validate_relations(relations, entity_types, known_erefs, event_ids, errors, warnings) -> None:
    """关系校验 + 方向性规则。单元内与跨单元共用。"""
    seen_ids: set[str] = set()
    symmetric_pairs: set[tuple[str, str]] = set()
    directed_pairs: set[tuple[str, str, str]] = set()
    for r in relations:
        w = f"relation {r.relation_id}"
        if r.relation_id in seen_ids:
            errors.append(f"{w}：relation_id 重复")
        seen_ids.add(r.relation_id)
        if r.relation_type not in RELATION_TYPES:
            errors.append(f"{w}：relation_type 非法：{r.relation_type!r}")
            continue
        expected = RELATION_DIRECTIONALITY[r.relation_type]
        if r.directionality != expected:
            errors.append(f"{w}：{r.relation_type} 应为 {expected}，实际标 {r.directionality!r}")
        if r.status not in RELATION_STATUSES:
            errors.append(f"{w}：status 非法：{r.status!r}")
        elif r.status == STATUS_CONFIRMED:
            errors.append(f"{w}：P1 不产出 confirmed")
        if not 0.0 <= r.confidence <= 1.0:
            errors.append(f"{w}：confidence 超出 [0,1]")
        for side, etype, eid in (("source", r.source_entity_type, r.source_entity_id),
                                 ("target", r.target_entity_type, r.target_entity_id)):
            if etype not in ENTITY_TYPES:
                errors.append(f"{w}：{side}_entity_type 非法：{etype!r}")
                continue
            if entity_types is not None:
                if etype == ENTITY_EVENT:
                    if event_ids is not None and eid not in event_ids:
                        errors.append(f"{w}：{side} 引用了不存在的事件实体 {eid}")
                elif entity_types.get(eid) != etype:
                    errors.append(f"{w}：{side} 实体 {eid} 不存在或类型不是 {etype}")
            elif not (is_entity_id(eid) or _ID_RE["event_id"].match(eid or "")):
                errors.append(f"{w}：{side}_entity_id 形状非法：{eid!r}")
        if expected == DIRECTIONALITY_SYMMETRIC:
            if r.source_entity_id == r.target_entity_id:
                errors.append(f"{w}：对称关系两端不能是同一实体")
            pair = (min(r.source_entity_id, r.target_entity_id),
                    max(r.source_entity_id, r.target_entity_id))
            if r.source_entity_id != pair[0]:
                errors.append(f"{w}：对称关系必须按 ID 字典序小的在前")
            key = (r.relation_type, pair[0], pair[1])
            if key in symmetric_pairs:
                errors.append(f"{w}：对称关系重复（{key[1]} ↔ {key[2]} {r.relation_type}）")
            symmetric_pairs.add(key)
        else:
            key = (r.relation_type, r.source_entity_id, r.target_entity_id)
            if key in directed_pairs:
                errors.append(f"{w}：有向关系重复")
            directed_pairs.add(key)
        _check_evidence_refs(r.evidence_refs, known_erefs, w, errors, warnings, require=True)


def validate_global_map(
    story_map: GlobalStoryMap,
    *,
    known_units: set | None = None,         # 全部单元 ID
    known_evidence_refs: set | None = None, # 全部 EvidenceRef ID
    known_events: dict | None = None,       # event_id → unit_id
    entity_types: dict | None = None,
    novel_version_id: str | None = None,
) -> ValidationReport:
    """全书理解校验：每条跨单元结论都必须能回到单元或原文证据。"""
    g = story_map
    errors: list[str] = []
    warnings: list[str] = []

    if not g.global_id:
        errors.append("global：global_id 缺失")
    if not g.novel_version_id:
        errors.append("global：novel_version_id 缺失")
    elif novel_version_id is not None and g.novel_version_id != novel_version_id:
        errors.append(f"global：绑定版本 {g.novel_version_id} 与当前 {novel_version_id} 不一致")
    if not g.strategy:
        errors.append("global：strategy 缺失")
    errors.extend(validate_provenance(g.provenance, novel_version_id=g.novel_version_id or None))

    def check_unit_refs(refs, w: str) -> None:
        if known_units is None:
            return
        bad = [u for u in refs if u not in known_units]
        if bad:
            errors.append(f"{w}：unit_refs 指向不存在的单元 {bad}")

    def check_conclusion(item: dict, w: str, *, entity_key: str | None = None,
                         event_key: str | None = None) -> None:
        units = tuple(str(x) for x in (item.get("unit_refs") or ())
                      if not isinstance(item.get("unit_refs"), str))
        refs = tuple(str(x) for x in (item.get("evidence_refs") or ())
                     if not isinstance(item.get("evidence_refs"), str))
        has_event = bool(event_key and item.get(event_key))
        check_unit_refs(units, w)
        if known_evidence_refs is not None:
            bad = [x for x in refs if x not in known_evidence_refs]
            if bad:
                errors.append(f"{w}：evidence_refs 指向不存在的引用 {bad}")
        if event_key:
            ev = item.get(event_key)
            evs = (ev,) if isinstance(ev, str) else tuple(ev or ())
            for e in evs:
                if not e:
                    continue
                if known_events is not None:
                    if e not in known_events:
                        errors.append(f"{w}：{event_key} 指向不存在的事件 {e}")
                elif not _ID_RE["event_id"].match(str(e)):
                    errors.append(f"{w}：事件 ID 形状非法：{e!r}")
        if entity_key:
            v = item.get(entity_key)
            ids = (v,) if isinstance(v, str) else tuple(v or ())
            _check_entities([str(x) for x in ids if x], entity_types, w, errors)
        if not units and not refs and not has_event:
            errors.append(f"{w}：跨单元结论必须带 unit_refs / evidence_refs / 事件引用之一"
                          "——否则无法回溯到原文")

    check_unit_refs(g.unit_refs, "global.unit_refs")
    for key, ekey, evkey in (
        ("major_arcs", None, None),
        ("plot_stages", None, None),
        ("main_conflicts", "participant_entity_ids", None),
        ("key_characters", "entity_id", None),
        ("important_events", None, "event_id"),
        ("relationship_overview", "source_entity_id", None),
        ("world_rules", None, None),
        ("major_locations", "entity_id", None),
        ("important_objects", "entity_id", None),
        ("contradictions", None, None),
    ):
        raw = getattr(g, key)
        # 畸形容器（ dict / 字符串 / 混入非对象元素）要报出来，不能让校验器自己崩掉
        if not isinstance(raw, (list, tuple)):
            errors.append(f"global.{key} 必须是对象列表，实际是 {type(raw).__name__}")
            continue
        for i, entry in enumerate(raw):
            if not isinstance(entry, dict):
                errors.append(f"global.{key}[{i}] 不是对象")
                continue
            check_conclusion(entry, f"global.{key}[{i}]", entity_key=ekey, event_key=evkey)
    # relationship_overview 两端都要查；changed_at 必须指向真实事件
    if entity_types is not None:
        for i, item in enumerate(g.relationship_overview):
            if not isinstance(item, dict):
                continue
            tid = str(item.get("target_entity_id") or "")
            if tid and entity_types.get(tid) != ENTITY_CHARACTER:
                errors.append(f"global.relationship_overview[{i}]：target {tid} 不存在或不是人物")
            if known_events is not None:
                bad = [str(x) for x in (item.get("changed_at") or ())
                       if str(x) not in known_events]
                if bad:
                    errors.append(f"global.relationship_overview[{i}]：changed_at 指向"
                                  f"不存在的事件 {bad}")
    for i, item in enumerate(g.foreshadowing_map):
        w = f"global.foreshadowing_map[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{w} 不是对象")
            continue
        refs = tuple(str(x) for x in (item.get("evidence_refs") or ()))
        if known_evidence_refs is not None:
            bad = [x for x in refs if x not in known_evidence_refs]
            if bad:
                errors.append(f"{w}：evidence_refs 指向不存在的引用 {bad}")
        if not refs:
            errors.append(f"{w}：伏笔配对没有证据")
        for side in ("setup", "payoff"):
            part = item.get(side) or {}
            check_unit_refs([str(part.get("unit_id") or "")], f"{w}.{side}")
            eid = str(part.get("event_id") or "")
            if not eid:
                errors.append(f"{w}.{side}：缺 event_id")
            elif known_events is not None and eid not in known_events:
                errors.append(f"{w}.{side}：事件 {eid} 不存在")
        if str(item.get("status") or STATUS_CANDIDATE) == STATUS_CONFIRMED:
            errors.append(f"{w}：P1 不产出 confirmed")

    cov = g.coverage or {}
    total, analyzed = int(cov.get("units_total") or 0), int(cov.get("units_analyzed") or 0)
    missing = tuple(cov.get("units_missing") or ())
    if total != analyzed + len(missing):
        errors.append(f"global.coverage：units_total({total}) ≠ units_analyzed({analyzed}) "
                      f"+ units_missing({len(missing)})——不许假装全书都读了")
    if not g.premise.strip():
        warnings.append("global：premise 为空")

    return ValidationReport(errors=tuple(errors), warnings=tuple(warnings))


def validate_asset_mapping(mapping: AssetMapping, *, entity_types: dict | None = None) -> list[str]:
    out: list[str] = []
    if not mapping.mapping_id:
        out.append("mapping_id 缺失")
    _check_entities([mapping.novel_entity_id], entity_types, "asset_mapping", out)
    if not (mapping.asset_ref or {}).get("asset_id"):
        out.append("asset_ref.asset_id 缺失")
    if mapping.mapping_status not in MAPPING_STATUSES:
        out.append(f"mapping_status 非法：{mapping.mapping_status!r}")
    if mapping.created_at and not _UTC_RE.match(mapping.created_at):
        out.append("created_at 不是 UTC ISO 8601")
    return out
