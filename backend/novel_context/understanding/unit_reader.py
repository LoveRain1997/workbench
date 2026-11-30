# -*- coding: utf-8 -*-
"""Unit Reader（P1-2）：逐单元精读，**不引入全局上下文**。

模型看到的只有**这一个单元**的原文（段落用单元内相对编号 ``P01`` …）。
它交回的是**语义内容**——实体用 ``entity_key`` 指代、证据用 ``key`` 指代、
事件用 ``order`` 指代——全是单元内的句柄，**不含任何全局 ID、坐标或版本号**：

- 所以它可以被缓存，并在**另一个版本**里重新绑定（契约 §6.3 语义复用 + 证据重绑定）；
- 所以"前面插入一章"不会让它失效：单元正文没变，缓存键就不变。

绑定成带 ``EVT_* / NCHAR_* / EREF_*`` 与 Span 的 :class:`NarrativeUnitAnalysis`
是 :mod:`novel_context.understanding.binding` 的事。

**不静默**（契约 §8）：输出不合 schema、引用定位不出来 → 进**修复轮**，
把逐条问题交回模型；修后仍有问题 → 记 ``warnings`` 并保留原始输出（``_raw/``）。

硬边界（提示词里对模型明说，程序侧再用校验器兜一遍）：

- 只依据本单元原文，不补全别的章节的剧情；
- 不产生位置信息；引用必须逐字；
- 叙事顺序 ≠ 故事内时间；原文没说的时间保持 ``unknown``；
- ``status`` 一律 ``candidate``（P1 没有授予 ``confirmed`` 的权力）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from novel_context.positions import sha256_hex
from novel_context.source.version import utc_now_iso
from novel_context.understanding.cache import estimate_tokens, semantic_cache_key
from novel_context.understanding.evidence import (
    EvidenceResolver,
    paragraph_label,
    parse_paragraph_label,
)
from novel_context.understanding.model import ModelGateway
from novel_context.understanding.registry import EntityDeclaration
from novel_context.understanding.schema import (
    ANALYSIS_UNIT_READING,
    BASIS_TYPES,
    EVIDENCE_ROLE_CONTEXT,
    EVIDENCE_ROLES,
    KNOWLEDGE_STATES,
    RELATION_TYPES,
    STORY_TIME_KINDS,
    STORY_TIME_KINDS_WITH_VALUE,
    STORY_TIME_RELATIVE_TO_EVENT,
    STORY_TIME_UNKNOWN,
    SYMMETRIC_RELATIONS,
    make_provenance,
)
from novel_context.understanding.units import AnalysisUnit

UNIT_READER_PROMPT_REVISION = "unit-reader-v1"

UNIT_READER_SYSTEM_PROMPT = """\
你是「小说单元精读员」。你会读到一部小说里的**一个单元**（一幕 / 一章 / 一节 / 一块连续正文），\
每个段落带编号。任务是把它读成**可回溯到原文的结构化记录**。

## 铁律
1. **只依据本单元原文**。你看不到其他单元；不要用常识或别的章节补全剧情，\
原文没说的就保持未知。
2. **不产生任何位置信息**：不要输出字符偏移、行号。定位只用「段落编号 + 逐字引用」。
3. **引用必须逐字**：从该段落原文里原样复制一段**连续**文字（含标点，相对规范化文本逐字一致）。\
找不到能逐字引用的依据，就不要写这条结论——宁可少，不可编。
4. **叙事顺序 ≠ 故事内时间**：`order` 是读者看到的先后；`story_time` 只在原文明确\
给出时间时才填，否则 `{"kind": "unknown", "value": null, "anchor_order": null}`。
5. **不替下游做决定**：不判定事实是否已被核验，不建立与任何生产资产的对应。
6. **拿不准的归属不要硬塞**：无法确定是谁的出场，标 `unresolved_entity: true`。

## 实体与指代
先在 `entities` 里声明本单元出现的实体，其余各处只用 `entity_key` 指代：
- 人物 `character`、地点 `location`、道具 `prop`、跨单元的稳定事件 `event`。
- `canonical_name` 是本单元里最正式的叫法；`aliases` 列出本单元里用过的其他叫法。

## 输出 JSON（只输出一个 JSON 对象，不要任何解释文字）
{
  "overview": "本单元导航摘要，2-4 句",
  "entities": [
    {"entity_key": "白素贞", "entity_type": "character", "canonical_name": "白素贞",
     "aliases": ["白娘子"], "role": "protagonist|antagonist|supporting|minor",
     "summary": "一句话描述"}
  ],
  "evidence": [
    {"key": "E1", "paragraph": "P03", "quote": "逐字引用",
     "role": "direct_evidence|supporting_evidence|contradicting_evidence|foreshadowing_evidence|reveal_evidence|context_evidence",
     "note": "这段原文支撑什么"}
  ],
  "scenes": [
    {"paragraphs": ["P02", "P03"], "summary": "场景摘要", "evidence_keys": ["E1"]}
  ],
  "mentions": [
    {"paragraph": "P02", "entity_key": "白素贞", "surface_name": "白素贞",
     "actions": ["推开门"], "state_hints": ["警觉"], "unresolved_entity": false,
     "evidence_keys": ["E1"]}
  ],
  "events": [
    {"order": 1, "paragraphs": ["P02", "P03"], "event_type": "action",
     "description": "谁做了什么 / 发生了什么",
     "participants": ["白素贞"], "location": "临安", "props": ["油纸伞"],
     "story_time": {"kind": "unknown", "value": null, "anchor_order": null},
     "caused_by": [], "leads_to": [], "foreshadows": [],
     "facts": [
       {"description": "白素贞得知许仙并非凡人", "predicate": "learns_identity_of",
        "basis_type": "explicit|inferred|unresolved", "subjects": ["白素贞"],
        "objects": ["许仙"], "confidence": 0.9, "evidence_keys": ["E1"]}
     ],
     "evidence_keys": ["E1"]}
  ],
  "facts": [
    {"description": "…", "predicate": "…", "basis_type": "explicit",
     "subjects": ["白素贞"], "objects": [], "confidence": 0.8, "evidence_keys": ["E1"]}
  ],
  "relations": [
    {"source_entity": "白素贞", "target_entity": "许仙",
     "relation_type": "allies_with|conflicts_with|sibling_of|holds|located_at",
     "confidence": 0.7, "evidence_keys": ["E1"]}
  ],
  "states": [
    {"entity_key": "白素贞", "anchor_order": 1, "valid_until_order": null,
     "knowledge": [
       {"topic": "许仙的真实身份", "knowledge_state": "unaware|suspects|knows|undetermined",
        "evidence_keys": ["E1"]}
     ],
     "concealment": {"is_concealed": false, "concealed_from": [], "evidence_keys": []},
     "emotional_state": "警觉", "held_props": ["油纸伞"],
     "relationships": [{"target": "许仙", "relation": "师徒"}],
     "evidence_keys": ["E1"]}
  ],
  "foreshadowing_candidates": [{"description": "…", "evidence_keys": ["E1"]}],
  "reveals": [{"description": "…", "evidence_keys": ["E1"]}],
  "continuity_notes": ["本单元内部前后不一致、或需要在别的单元核对的地方"],
  "open_questions": ["本单元留下而未回答的问题"]
}

## 字段说明
- `event_type` 建议取：appearance / action / dialogue / decision / discovery / reveal / \
conflict / meeting / parting / promise / betrayal / gain / loss / journey / transformation / death / other。
- `caused_by` / `leads_to` / `foreshadows` 填**本单元内其他事件的 order**；没有就留空数组。
- `states[].anchor_order` 必须是**该人物参与**的事件的 order；\
`knowledge_state`：unaware=有证据表明不知道，suspects=有所怀疑，knows=已经知道，\
undetermined=原文没说（不要把"原文没说"写成"不知道"）。
- `concealment`（知道但隐瞒）与 knowledge 是两件事：隐瞒是人物对信息采取的**行为**。
- `location` / `props` / `participants` / `concealed_from` / `held_props` / `relationships[].target` \
只能填 `entities` 里声明过的 `entity_key`；不需要就给 null 或空数组。
- 事实断言必须带 `evidence_keys`；只有 `basis_type = "unresolved"`（原文没说）时可以不带。
- 空的列表给 `[]`，不要省略键。
"""


# ---------------------------------------------------------------- 数据结构

@dataclass
class SemanticCitation:
    """一条证据引用（语义层）：模型给「第几段 + 逐字引用」。

    定位过程中会被程序改写（``paragraph_index`` 纠正、``located`` 标记），所以可变。
    """
    key: str = ""
    paragraph_index: int | None = None
    quote: str = ""
    role: str = EVIDENCE_ROLE_CONTEXT
    note: str = ""
    located: bool = True        # 读取时是否在原文里逐字定位到

    def to_dict(self) -> dict:
        return {"key": self.key, "paragraph_index": self.paragraph_index,
                "quote": self.quote, "role": self.role, "note": self.note,
                "located": self.located}

    @classmethod
    def from_dict(cls, d: dict) -> "SemanticCitation":
        d = d or {}
        return cls(key=str(d.get("key") or ""), paragraph_index=d.get("paragraph_index"),
                   quote=str(d.get("quote") or ""), role=str(d.get("role") or EVIDENCE_ROLE_CONTEXT),
                   note=str(d.get("note") or ""), located=bool(d.get("located", True)))


@dataclass(frozen=True)
class SemanticUnitAnalysis:
    """语义缓存条目——**与版本、位置无关**的单元理解。"""

    semantic_cache_key: str = ""
    unit_hash: str = ""
    unit_type: str = ""
    prompt_revision: str = UNIT_READER_PROMPT_REVISION
    prompt_sha256: str = ""
    provenance: dict = field(default_factory=dict)
    overview: str = ""
    entities: tuple[EntityDeclaration, ...] = ()
    citations: tuple[SemanticCitation, ...] = ()
    scenes: tuple[dict, ...] = ()
    mentions: tuple[dict, ...] = ()
    events: tuple[dict, ...] = ()
    facts: tuple[dict, ...] = ()
    relations: tuple[dict, ...] = ()
    states: tuple[dict, ...] = ()
    foreshadowing_candidates: tuple[dict, ...] = ()
    reveals: tuple[dict, ...] = ()
    continuity_notes: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    repair_rounds: int = 0

    def to_dict(self) -> dict:
        return {
            "schema": "semantic-unit-analysis-v1",
            "semantic_cache_key": self.semantic_cache_key,
            "unit_hash": self.unit_hash,
            "unit_type": self.unit_type,
            "prompt_revision": self.prompt_revision,
            "prompt_sha256": self.prompt_sha256,
            "provenance": dict(self.provenance),
            "overview": self.overview,
            "entities": [d.to_dict() for d in self.entities],
            "citations": [c.to_dict() for c in self.citations],
            "scenes": [dict(x) for x in self.scenes],
            "mentions": [dict(x) for x in self.mentions],
            "events": [dict(x) for x in self.events],
            "facts": [dict(x) for x in self.facts],
            "relations": [dict(x) for x in self.relations],
            "states": [dict(x) for x in self.states],
            "foreshadowing_candidates": [dict(x) for x in self.foreshadowing_candidates],
            "reveals": [dict(x) for x in self.reveals],
            "continuity_notes": list(self.continuity_notes),
            "open_questions": list(self.open_questions),
            "warnings": list(self.warnings),
            "repair_rounds": self.repair_rounds,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SemanticUnitAnalysis":
        d = d or {}

        def dicts(k):
            return tuple(dict(x) for x in (d.get(k) or []) if isinstance(x, dict))

        def strs(k):
            return tuple(str(x) for x in (d.get(k) or []))

        return cls(
            semantic_cache_key=str(d.get("semantic_cache_key") or ""),
            unit_hash=str(d.get("unit_hash") or ""),
            unit_type=str(d.get("unit_type") or ""),
            prompt_revision=str(d.get("prompt_revision") or UNIT_READER_PROMPT_REVISION),
            prompt_sha256=str(d.get("prompt_sha256") or ""),
            provenance=dict(d.get("provenance") or {}),
            overview=str(d.get("overview") or ""),
            entities=tuple(EntityDeclaration.from_dict(x) for x in dicts("entities")),
            citations=tuple(SemanticCitation.from_dict(x) for x in dicts("citations")),
            scenes=dicts("scenes"), mentions=dicts("mentions"), events=dicts("events"),
            facts=dicts("facts"), relations=dicts("relations"), states=dicts("states"),
            foreshadowing_candidates=dicts("foreshadowing_candidates"),
            reveals=dicts("reveals"),
            continuity_notes=strs("continuity_notes"),
            open_questions=strs("open_questions"),
            warnings=strs("warnings"),
            repair_rounds=int(d.get("repair_rounds") or 0),
        )


@dataclass
class ParsedContent:
    """模型一轮输出的解析结果：可用的内容 + 逐条问题。

    ``problems`` 是**还没解决**的问题，触发修复轮；``notes`` 是程序已经安全收敛、
    只需留底的告警（例如模型写错了段落号但引用在本单元内唯一命中）——不触发修复轮。
    """
    overview: str = ""
    entities: list = field(default_factory=list)
    citations: list = field(default_factory=list)
    scenes: list = field(default_factory=list)
    mentions: list = field(default_factory=list)
    events: list = field(default_factory=list)
    facts: list = field(default_factory=list)
    relations: list = field(default_factory=list)
    states: list = field(default_factory=list)
    foreshadowing_candidates: list = field(default_factory=list)
    reveals: list = field(default_factory=list)
    continuity_notes: list = field(default_factory=list)
    open_questions: list = field(default_factory=list)
    problems: list = field(default_factory=list)       # [{"path", "problem"}]
    notes: list[str] = field(default_factory=list)      # 已收敛的告警

    def bad(self, path: str, problem: str) -> None:
        self.problems.append({"path": path, "problem": problem})

    def note(self, path: str, message: str) -> None:
        self.notes.append(f"`{path}`：{message}")


@dataclass(frozen=True)
class ReadOutcome:
    entry: SemanticUnitAnalysis
    rounds: int                    # 实际调用模型了几次
    raw: tuple[dict, ...]          # 每一轮的原始输出
    problems: tuple[dict, ...]     # 修复轮之后**仍然存在**的问题
    unresolved: tuple[dict, ...]   # 修复轮之后仍未定位的引用


# ---------------------------------------------------------------- 提示词

def unit_paragraphs(unit: AnalysisUnit, structure) -> list:
    """单元内段落，顺序 = 模型看到的 P01..Pnn。"""
    return [structure.paragraph_by_id(pid) for pid in unit.paragraph_ids]


def build_unit_prompt(unit: AnalysisUnit, text: str, structure) -> tuple[str, str]:
    """构造单元精读提示词。**只含单元内相对编号**——与单元在全书的 position 无关。"""
    lines = [f"## 单元类型：{unit.unit_type}", "", "## 原文（方括号里是段落编号，引用时照抄）"]
    for i, p in enumerate(unit_paragraphs(unit, structure), start=1):
        body = text[p.start_offset:p.end_offset] if p is not None else ""
        lines.append(f"[{paragraph_label(i)}] {body}")
    return UNIT_READER_SYSTEM_PROMPT, "\n".join(lines)


def build_repair_prompt(user: str, problems: list[dict], unresolved: list[dict]) -> str:
    """修复轮提示词：原文照旧 + 逐条问题。要求模型**重新输出完整 JSON**。"""
    items = [f"- `{p['path']}`：{p['problem']}" for p in problems]
    items += [f"- `{u['path']}`：{u['problem']}" for u in unresolved]
    return (
        f"{user}\n\n"
        "## 上一轮输出的问题（逐条修正后，重新输出**完整的** JSON）\n"
        + "\n".join(items)
        + "\n\n引用定位不出来时：对照上面的段落原文给出逐字一致的引用；"
          "确实找不到依据的结论请删除。")


# ---------------------------------------------------------------- 解析

def _text(v) -> str:
    return "" if v is None else str(v).strip()


def _as_int(v) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float01(v, default: float = 0.5) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.0, n))


def _dicts(v) -> list[dict]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, (list, tuple)) else []


def _strs(v) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [str(v).strip()] if isinstance(v, str) and v.strip() else []


def _indices(content: ParsedContent, path: str, v, max_index: int) -> list[int]:
    out = []
    for x in (v if isinstance(v, (list, tuple)) else []):
        idx = parse_paragraph_label(x)
        if idx is None or not 1 <= idx <= max_index:
            content.bad(path, f"段落编号 {x!r} 不在本单元内（有效范围 P01..P{max_index:02d}）")
            continue
        out.append(idx)
    return out


def _parse_fact(content: ParsedContent, path: str, raw: dict, need_key, cit_keys) -> dict | None:
    description = _text(raw.get("description"))
    if not description:
        content.bad(path, "缺少 description")
        return None
    basis = _text(raw.get("basis_type")) or "unresolved"
    if basis not in BASIS_TYPES:
        content.bad(path, f"basis_type {basis!r} 非法（explicit / inferred / unresolved），已按 unresolved 处理")
        basis = "unresolved"
    confidence = _confidence(raw.get("confidence"))
    if confidence is None:
        content.bad(path, f"confidence {raw.get('confidence')!r} 应是 0~1 的数")
        confidence = 0.5
    keys = _keys_of(content, path + ".evidence_keys", raw.get("evidence_keys"), cit_keys)
    if not keys and basis != "unresolved":
        content.bad(path, "事实断言必须带 evidence_keys；找不到逐字依据的请标 basis_type=unresolved")
    return {
        "description": description, "predicate": _text(raw.get("predicate")),
        "basis_type": basis,
        "subjects": [need_key(path + ".subjects", x) for x in _strs(raw.get("subjects"))],
        "objects": [need_key(path + ".objects", x) for x in _strs(raw.get("objects"))],
        "confidence": confidence, "evidence_keys": keys,
    }


def _confidence(v) -> float | None:
    """0~1 的数才可信；布尔值、区间外的数、文字都不算（由调用方记问题）。"""
    if isinstance(v, bool) or v is None:
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if 0.0 <= n <= 1.0 else None


def _keys_of(content: ParsedContent, path: str, v, cit_keys: set) -> list[str]:
    out = []
    for k in _strs(v):
        if k not in cit_keys:
            content.bad(path, f"引用了不存在的证据 key {k!r}（必须是 evidence 列表里出现过的 key）")
            continue
        if k not in out:
            out.append(k)
    return out


def parse_unit_response(data: dict, *, paragraph_count: int = 10 ** 6) -> ParsedContent:
    """把模型输出解析成语义内容。**能安全收敛的收敛并记问题；收敛不了的丢弃并记问题。**"""
    c = ParsedContent()
    data = data if isinstance(data, dict) else {}
    if not isinstance(data, dict) or not data:
        c.bad("$", "输出不是一个 JSON 对象")
        return c

    c.overview = _text(data.get("overview"))
    if not c.overview:
        c.bad("overview", "缺少 overview（本单元导航摘要）")

    # ---- 实体声明：其余各处只允许引用这里出现过的 entity_key ----
    declared: dict[str, str] = {}            # key → entity_type
    for i, raw in enumerate(_dicts(data.get("entities"))):
        d = EntityDeclaration.from_dict(raw)
        bad = d.problems()
        if bad:
            c.bad(f"entities[{i}]", "；".join(bad))
            continue
        if d.entity_key in declared:
            c.bad(f"entities[{i}]", f"entity_key {d.entity_key!r} 重复声明")
            continue
        declared[d.entity_key] = d.entity_type
        c.entities.append(d)

    def need_key(path: str, v, *, required: bool = True) -> str:
        key = _text(v)
        if not key:
            if required:
                c.bad(path, "缺少 entity_key")
            return ""
        if key not in declared:
            c.bad(path, f"entity_key {key!r} 没有在 entities 里声明——请在 entities 里补声明"
                        "（含 entity_type），或不要引用它")
            return ""
        return key

    def entity_types(keys) -> list[str]:
        return [declared[k] for k in keys]

    # ---- 证据表 ----
    cit_keys: set[str] = set()
    for i, raw in enumerate(_dicts(data.get("evidence"))):
        path = f"evidence[{i}]"
        key = _text(raw.get("key") or raw.get("evidence_key")) or f"E{i + 1}"
        if key in cit_keys:
            c.bad(path, f"证据 key {key!r} 重复")
            continue
        cit_keys.add(key)
        quote = _text(raw.get("quote"))
        if not quote:
            c.bad(path, "quote 为空——引用必须逐字取自原文")
        idx = parse_paragraph_label(raw.get("paragraph") or raw.get("paragraph_id"))
        if idx is None:
            c.bad(path, "缺少可识别的 paragraph（形如 P03）")
        role = _text(raw.get("role") or raw.get("evidence_role")) or EVIDENCE_ROLE_CONTEXT
        if role not in EVIDENCE_ROLES:
            c.bad(path, f"role {role!r} 非法，已按 context_evidence 处理")
            role = EVIDENCE_ROLE_CONTEXT
        c.citations.append(SemanticCitation(
            key=key, paragraph_index=idx, quote=quote, role=role,
            note=_text(raw.get("note"))))

    # ---- scenes / mentions ----
    for i, raw in enumerate(_dicts(data.get("scenes"))):
        path = f"scenes[{i}]"
        paras = _indices(c, path + ".paragraphs", raw.get("paragraphs"), paragraph_count)
        summary = _text(raw.get("summary"))
        if not paras or not summary:
            c.bad(path, "scenes 需要非空 paragraphs 与 summary")
            continue
        c.scenes.append({"paragraphs": paras, "summary": summary,
                         "evidence_keys": _keys_of(c, path, raw.get("evidence_keys"), cit_keys)})

    for i, raw in enumerate(_dicts(data.get("mentions"))):
        path = f"mentions[{i}]"
        idx = parse_paragraph_label(raw.get("paragraph"))
        if idx is None or not 1 <= idx <= paragraph_count:
            c.bad(path, f"paragraph {raw.get('paragraph')!r} 不在本单元内")
            continue
        surface = _text(raw.get("surface_name"))
        if not surface:
            c.bad(path, "缺少 surface_name（原文里实际出现的叫法）")
            continue
        unresolved = bool(raw.get("unresolved_entity"))
        key = "" if unresolved else need_key(path + ".entity_key", raw.get("entity_key"))
        c.mentions.append({
            "paragraph": idx, "entity_key": key, "surface_name": surface,
            "actions": _strs(raw.get("actions")), "state_hints": _strs(raw.get("state_hints")),
            "unresolved_entity": unresolved or not key,
            "evidence_keys": _keys_of(c, path, raw.get("evidence_keys"), cit_keys)})

    # ---- events（含内嵌 facts）----
    orders: set[int] = set()
    for i, raw in enumerate(_dicts(data.get("events"))):
        path = f"events[{i}]"
        order = _as_int(raw.get("order") or raw.get("narrative_order"))
        if order is None or order <= 0:
            c.bad(path, "缺少有效的 order（单元内叙述顺序，从 1 起的正整数）")
            continue
        if order in orders:
            c.bad(path, f"order {order} 重复")
            continue
        orders.add(order)
        description = _text(raw.get("description"))
        if not description:
            c.bad(path, "缺少 description")
        st = raw.get("story_time") if isinstance(raw.get("story_time"), dict) else {}
        kind = _text(st.get("kind")) or STORY_TIME_UNKNOWN
        value = st.get("value")
        value = None if value in (None, "") else str(value)
        anchor = _as_int(st.get("anchor_order") or st.get("anchor_event"))
        if kind not in STORY_TIME_KINDS:
            c.bad(path + ".story_time", f"kind {kind!r} 非法，已按 unknown 处理")
            kind, value, anchor = STORY_TIME_UNKNOWN, None, None
        elif kind in STORY_TIME_KINDS_WITH_VALUE and value is None:
            c.bad(path + ".story_time", f"kind={kind} 却没有 value；原文没给时间就填 unknown")
            kind = STORY_TIME_UNKNOWN
        elif kind not in STORY_TIME_KINDS_WITH_VALUE:
            if value is not None:
                c.bad(path + ".story_time", f"kind={kind} 时 value 必须为 null——原文没说的时间不许编")
                value = None
            if kind != STORY_TIME_RELATIVE_TO_EVENT and anchor is not None:
                c.bad(path + ".story_time", "只有 relative_to_event 才允许 anchor_order")
                anchor = None
        if kind == STORY_TIME_RELATIVE_TO_EVENT and anchor is None:
            c.bad(path + ".story_time", "relative_to_event 必须给 anchor_order")
            kind = STORY_TIME_UNKNOWN
        facts = []
        for j, fr in enumerate(_dicts(raw.get("facts"))):
            fact = _parse_fact(c, f"{path}.facts[{j}]", fr, need_key, cit_keys)
            if fact:
                facts.append(fact)
        c.events.append({
            "order": order,
            "paragraphs": _indices(c, path + ".paragraphs", raw.get("paragraphs"), paragraph_count),
            "event_type": _text(raw.get("event_type")) or "other",
            "description": description,
            "participants": [need_key(path + ".participants", x)
                             for x in _strs(raw.get("participants"))],
            "location": need_key(path + ".location", raw.get("location"), required=False) or None,
            "props": [need_key(path + ".props", x) for x in _strs(raw.get("props"))],
            "story_time": {"kind": kind, "value": value, "anchor_order": anchor},
            "caused_by": [], "leads_to": [], "foreshadows": [],
            "facts": facts,
            "evidence_keys": _keys_of(c, path, raw.get("evidence_keys"), cit_keys),
        })
        for field_name, label in (("caused_by", "caused_by"), ("leads_to", "leads_to"),
                                  ("foreshadows", "foreshadows")):
            for x in (raw.get(field_name) if isinstance(raw.get(field_name), (list, tuple)) else []):
                ref = _as_int(x)
                if ref is None:
                    c.bad(f"{path}.{label}", f"{x!r} 不是事件的 order")
                else:
                    c.events[-1][field_name].append(ref)

    c.events.sort(key=lambda e: e["order"])
    order_list = [e["order"] for e in c.events]

    def need_order(path: str, v, *, required: bool = True) -> int | None:
        ref = _as_int(v)
        if ref is None:
            if required and v is not None:
                c.bad(path, f"{v!r} 不是事件的 order")
            return None
        if ref not in orders:
            c.bad(path, f"order {ref} 不存在（本单元事件的 order：{order_list}）")
            return None
        return ref

    for e in c.events:
        path = f"events[order={e['order']}]"
        for field_name in ("caused_by", "leads_to", "foreshadows"):
            kept = []
            for ref in e[field_name]:
                if ref == e["order"]:
                    c.bad(f"{path}.{field_name}", "事件不能是自己的原因 / 结果 / 伏笔")
                    continue
                if ref not in orders:
                    c.bad(f"{path}.{field_name}", f"order {ref} 不存在")
                    continue
                kept.append(ref)
            e[field_name] = kept
        st = e["story_time"]
        if st["anchor_order"] is not None:
            st["anchor_order"] = need_order(path + ".story_time.anchor_order", st["anchor_order"])

    # ---- 顶层 facts ----
    for i, raw in enumerate(_dicts(data.get("facts"))):
        fact = _parse_fact(c, f"facts[{i}]", raw, need_key, cit_keys)
        if fact:
            c.facts.append(fact)

    # ---- 实体间关系 ----
    for i, raw in enumerate(_dicts(data.get("relations"))):
        path = f"relations[{i}]"
        rtype = _text(raw.get("relation_type"))
        if rtype not in RELATION_TYPES:
            c.bad(path, f"relation_type {rtype!r} 不在允许集合内，这条关系已丢弃")
            continue
        src = need_key(path + ".source_entity", raw.get("source_entity") or raw.get("source"))
        tgt = need_key(path + ".target_entity", raw.get("target_entity") or raw.get("target"))
        if not src or not tgt:
            continue
        if rtype in SYMMETRIC_RELATIONS and src == tgt:
            c.bad(path, "对称关系的两端不能是同一个实体")
            continue
        c.relations.append({
            "source_entity": src, "target_entity": tgt, "relation_type": rtype,
            "confidence": _float01(raw.get("confidence")),
            "evidence_keys": _keys_of(c, path, raw.get("evidence_keys"), cit_keys)})

    # ---- 人物状态 ----
    for i, raw in enumerate(_dicts(data.get("states"))):
        path = f"states[{i}]"
        key = need_key(path + ".entity_key", raw.get("entity_key"))
        if not key:
            continue
        if entity_types([key])[0] != "character":
            c.bad(path, "states 只描述人物（character）")
            continue
        anchor = need_order(path + ".anchor_order", raw.get("anchor_order"))
        if anchor is None:
            continue
        until = need_order(path + ".valid_until_order", raw.get("valid_until_order"), required=False)
        knowledge = []
        for j, kr in enumerate(_dicts(raw.get("knowledge"))):
            kp = f"{path}.knowledge[{j}]"
            topic = _text(kr.get("topic"))
            ks = _text(kr.get("knowledge_state"))
            if ks not in KNOWLEDGE_STATES:
                c.bad(kp, f"knowledge_state {ks!r} 非法，已按 undetermined 处理")
                ks = "undetermined"
            if not topic:
                c.bad(kp, "缺少 topic")
                continue
            knowledge.append({"topic": topic, "knowledge_state": ks,
                              "evidence_keys": _keys_of(c, kp, kr.get("evidence_keys"), cit_keys)})
        cr = raw.get("concealment") if isinstance(raw.get("concealment"), dict) else {}
        concealed = bool(cr.get("is_concealed"))
        concealed_from = [need_key(f"{path}.concealment.concealed_from", x)
                          for x in _strs(cr.get("concealed_from"))]
        concealed_from = [x for x in concealed_from if x]
        conceal_keys = _keys_of(c, path + ".concealment", cr.get("evidence_keys"), cit_keys)
        if concealed and not concealed_from:
            c.bad(path + ".concealment", "is_concealed=true 必须给 concealed_from（对谁隐瞒）")
        if concealed and not conceal_keys:
            c.bad(path + ".concealment", "is_concealed=true 必须带 evidence_keys")
        relationships = []
        for j, rr in enumerate(_dicts(raw.get("relationships"))):
            target = need_key(f"{path}.relationships[{j}].target", rr.get("target"))
            relation = _text(rr.get("relation"))
            if target and relation:
                relationships.append({"target": target, "relation": relation})
        c.states.append({
            "entity_key": key, "anchor_order": anchor, "valid_until_order": until,
            "knowledge": knowledge,
            "concealment": {"is_concealed": concealed, "concealed_from": concealed_from,
                            "evidence_keys": conceal_keys},
            "emotional_state": _text(raw.get("emotional_state")),
            "held_props": [need_key(path + ".held_props", x) for x in _strs(raw.get("held_props"))],
            "relationships": relationships,
            "evidence_keys": _keys_of(c, path, raw.get("evidence_keys"), cit_keys)})

    # ---- 伏笔候选 / 揭示 ----
    for name, target in (("foreshadowing_candidates", c.foreshadowing_candidates),
                         ("reveals", c.reveals)):
        for i, raw in enumerate(_dicts(data.get(name))):
            path = f"{name}[{i}]"
            description = _text(raw.get("description"))
            if not description:
                c.bad(path, "缺少 description")
                continue
            target.append({"description": description,
                           "evidence_keys": _keys_of(c, path, raw.get("evidence_keys"), cit_keys)})

    c.continuity_notes = _strs(data.get("continuity_notes"))
    c.open_questions = _strs(data.get("open_questions"))
    c.mentions.sort(key=lambda m: m["paragraph"])
    return c


def describe_problem(p: dict) -> str:
    return f"`{p['path']}`：{p['problem']}"


def problem_messages(problems: list[dict], unresolved: list[dict]) -> list[str]:
    return [describe_problem(p) for p in problems] + [describe_problem(u) for u in unresolved]


# ---------------------------------------------------------------- 读取主流程

def locate_citations(content: ParsedContent, resolver: EvidenceResolver,
                     unit: AnalysisUnit) -> list[dict]:
    """逐条定位证据引用。定位不到的只记问题，**不补造位置**。

    模型把段落号写错、但在本单元正文里唯一命中的：把段落号改成实际所在的段落，
    并如实记一条告警。
    """
    unresolved: list[dict] = []
    index_of = {pid: i for i, pid in enumerate(unit.paragraph_ids, start=1)}
    for cit in content.citations:
        res = resolver.resolve(cit.paragraph_index, cit.quote, evidence_role=cit.role,
                               note=cit.note)
        if res.resolved:
            if res.status != "resolved" and res.evidence_ref is not None:
                cit.paragraph_index = index_of.get(res.evidence_ref.paragraph_id, cit.paragraph_index)
                content.note(f"evidence[{cit.key}]",
                             f"引用不在你给的段落里；已按本单元内的唯一命中改到 "
                             f"{paragraph_label(cit.paragraph_index)}")
            continue
        cit.located = False
        unresolved.append({
            "path": f"evidence[{cit.key}]",
            "problem": f"引用「{cit.quote[:30]}」定位失败（{res.detail}）——"
                       "请对照段落原文给出逐字一致的引用；多处命中时请引用更长的上下文；"
                       "确实找不到就删除依赖它的结论",
        })
    return unresolved


def unit_prompt_hash(unit: AnalysisUnit, text: str, structure) -> str:
    """单元提示词的指纹。是单元正文与提示词模板的纯函数——**不调模型就能算**。"""
    system, user = build_unit_prompt(unit, text, structure)
    return "sha256:" + sha256_hex(f"{system}\n---\n{user}")


def unit_semantic_cache_key(unit: AnalysisUnit, text: str, *, structure,
                            gateway: ModelGateway) -> str:
    """单元精读的语义缓存键。**不调模型就能算出来**，所以可以：

    - 调模型之前先查缓存（同输入二次运行 0 次 LLM 调用）；
    - 在**另一个版本**里直接按新单元的正文算键去查（改第 50 章 → 其余单元跨版本命中），
      不依赖旧版本的 ``cache_index.json``。
    """
    return semantic_cache_key(
        analysis_type=ANALYSIS_UNIT_READING, unit_hash=unit.unit_hash,
        parser_version=structure.parser_version,
        prompt_hash=unit_prompt_hash(unit, text, structure),
        model_id=gateway.model_id,
        generation_config=dict(gateway.generation_config or {}))


def read_unit_semantics(
    unit: AnalysisUnit,
    text: str,
    *,
    structure,
    gateway: ModelGateway,
    source_version_id: str = "",
    max_repair_rounds: int = 1,
) -> ReadOutcome:
    """精读一个单元，产出**与版本无关**的语义缓存条目。不读缓存、不写缓存——那是 service 的事。"""
    system, user = build_unit_prompt(unit, text, structure)
    prompt_hash = unit_prompt_hash(unit, text, structure)
    gen = dict(gateway.generation_config or {})
    key = unit_semantic_cache_key(unit, text, structure=structure, gateway=gateway)
    paragraph_count = len(unit.paragraph_ids)

    def fresh_resolver() -> EvidenceResolver:
        return EvidenceResolver(text, unit=unit, structure=structure, source_version_id="read")

    raw: list[dict] = []
    tokens_in = tokens_out = 0

    def call(prompt: str) -> ParsedContent:
        nonlocal tokens_in, tokens_out
        data = gateway(system, prompt)
        raw.append(data)
        tokens_in += estimate_tokens(system) + estimate_tokens(prompt)
        tokens_out += estimate_tokens(json.dumps(data, ensure_ascii=False))
        return parse_unit_response(data, paragraph_count=paragraph_count)

    content = call(user)
    unresolved = locate_citations(content, fresh_resolver(), unit)
    rounds = 1

    for _ in range(max(0, max_repair_rounds)):
        if not content.problems and not unresolved:
            break
        fixed = call(build_repair_prompt(user, content.problems, unresolved))
        fixed_unresolved = locate_citations(fixed, fresh_resolver(), unit)
        rounds += 1
        if (len(fixed.problems) + len(fixed_unresolved)) < (len(content.problems) + len(unresolved)):
            content, unresolved = fixed, fixed_unresolved
        else:
            content.bad("$", "修复轮没有让输出变得更好，已保留上一轮的结果")

    warnings = [describe_problem(p) for p in content.problems]
    warnings += [describe_problem(u) for u in unresolved]
    warnings += list(content.notes)

    entry = SemanticUnitAnalysis(
        semantic_cache_key=key, unit_hash=unit.unit_hash, unit_type=unit.unit_type,
        prompt_revision=UNIT_READER_PROMPT_REVISION,
        prompt_sha256=prompt_hash,
        provenance=make_provenance(
            ANALYSIS_UNIT_READING, model_id=gateway.model_id, provider_id=gateway.provider_id,
            prompt_revision=UNIT_READER_PROMPT_REVISION,
            prompt_sha256=prompt_hash, generation_config=gen,
            novel_version_id="", created_at=utc_now_iso(),
            token_usage={"input": tokens_in, "output": tokens_out, "estimated": True}),
        overview=content.overview,
        entities=tuple(content.entities), citations=tuple(content.citations),
        scenes=tuple(content.scenes), mentions=tuple(content.mentions),
        events=tuple(content.events), facts=tuple(content.facts),
        relations=tuple(content.relations), states=tuple(content.states),
        foreshadowing_candidates=tuple(content.foreshadowing_candidates),
        reveals=tuple(content.reveals),
        continuity_notes=tuple(content.continuity_notes),
        open_questions=tuple(content.open_questions),
        warnings=tuple(warnings), repair_rounds=rounds - 1,
    )
    # 条目本身与版本无关；记下"当初是在哪个版本下生成的"只是为了追溯。
    # 绑定时 novel_version_id 由 binding 填成目标版本。
    entry.provenance["generated_under_version"] = source_version_id
    return ReadOutcome(entry=entry, rounds=rounds, raw=tuple(raw),
                       problems=tuple(content.problems), unresolved=tuple(unresolved))
