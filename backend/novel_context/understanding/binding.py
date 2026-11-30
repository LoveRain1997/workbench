# -*- coding: utf-8 -*-
"""绑定：语义单元分析 → 绑定到**具体版本**的 NarrativeUnitAnalysis。

语义缓存条目（:class:`~novel_context.understanding.unit_reader.SemanticUnitAnalysis`）
里只有单元内的句柄：``entity_key`` / 证据 ``key`` / 事件 ``order``。
本模块负责把它们换成全书唯一、与版本绑定的东西：

- 证据 ``key`` → 在**当前版本**原文里重新定位 → Span + ``EREF_*``（契约 §6.3）；
- ``entity_key`` → 全局 ``NCHAR_* / NLOC_* / NPROP_*``（经注册表）；
- 事件 ``order`` → ``EVT_*``；事实、关系、状态、场景各按「单元序号 + 单元内序号」编号。

同一个语义条目在另一个版本里重新绑定：**不重跑模型**，只是再定位一遍证据。
单元正文没变时定位必然成功（段落切分是原文的纯函数）；定位失败只说明正文变了——
而正文变了 ``unit_hash`` 就变，缓存根本不会命中。

程序会补一类**它自己能核验**的出处：某次出场没有任何已解析证据时，
若出场名在该段里逐字唯一出现，程序据此生成一条 ``context_evidence``。
这不是补造位置——位置是逐字验证过的，且在 note 里写明是程序定位的。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from novel_context.source.spans import EvidenceSpan
from novel_context.understanding.evidence import EvidenceResolver
from novel_context.understanding.registry import EntityRegistry
from novel_context.understanding.schema import (
    ANALYSIS_UNIT_READING,
    EVIDENCE_ROLE_CONTEXT,
    RELATION_DIRECTIONALITY,
    STATUS_CANDIDATE,
    CharacterMention,
    CharacterState,
    Concealment,
    DIRECTIONALITY_SYMMETRIC,
    Event,
    EvidenceRef,
    Fact,
    KnowledgeItem,
    NarrativeUnitAnalysis,
    Relation,
    REL_CAUSED_BY,
    REL_FORESHADOWS,
    REL_LEADS_TO,
    Scene,
    StateRelationship,
    StoryTime,
    validate_unit_analysis,
)
from novel_context.understanding.units import AnalysisUnit


@dataclass(frozen=True)
class BindResult:
    analysis: NarrativeUnitAnalysis
    spans: tuple[EvidenceSpan, ...] = ()
    warnings: tuple[str, ...] = ()


def rebuild_registry(pairs, *, applied_merges=()) -> EntityRegistry:
    """从各单元的实体声明**整体重建**注册表。

    ``pairs`` 是 ``(unit, entry)`` 的列表。顺序 = 单元序号 × 声明顺序，
    所以同样的输入永远得到同样的 ID（可重放）。重建之后把已应用的模型合并重放一遍。
    """
    reg = EntityRegistry()
    for unit, entry in sorted(pairs, key=lambda x: x[0].ordinal):
        for decl in entry.entities:
            try:
                reg.declare(unit.unit_id, decl)
            except ValueError:
                continue                    # 非法声明在读取时已作为问题上报过
    if applied_merges:
        reg.applied_merges = [dict(m) for m in applied_merges]
        reg.replay_merges()
    return reg


def bind_unit_analysis(
    entry,
    *,
    unit: AnalysisUnit,
    structure,
    text: str,
    source_version_id: str,
    registry: EntityRegistry,
) -> BindResult:
    """把语义条目绑定到当前版本。**会修改注册表**（回填实体的出处）。"""
    ordinal = unit.ordinal
    paragraphs = [structure.paragraph_by_id(pid) for pid in unit.paragraph_ids]
    resolver = EvidenceResolver(text, unit=unit, structure=structure,
                                source_version_id=source_version_id)
    warnings: list[str] = list(entry.warnings)

    # ---- 证据：逐条在当前版本里重新定位 ----
    eref_of: dict[str, EvidenceRef | None] = {}
    erefs: list[EvidenceRef] = []
    spans: list[EvidenceSpan] = []

    def keep(res) -> EvidenceRef | None:
        if res.resolved and res.evidence_ref is not None and res.span is not None:
            erefs.append(res.evidence_ref)
            spans.append(res.span)
            return res.evidence_ref
        return None

    for cit in entry.citations:
        res = keep(resolver.resolve(cit.paragraph_index, cit.quote,
                                    evidence_role=cit.role, note=cit.note))
        eref_of[cit.key] = res
        if res is None:
            warnings.append(f"unresolved_evidence：证据 {cit.key} 在当前版本里定位失败，未补造位置")

    def refs_of(keys) -> tuple[str, ...]:
        out: list[str] = []
        for k in keys or ():
            ref = eref_of.get(k)
            if ref is not None and ref.evidence_ref_id not in out:
                out.append(ref.evidence_ref_id)
        return tuple(out)

    def para_id(idx) -> str:
        if isinstance(idx, int) and 1 <= idx <= len(paragraphs) and paragraphs[idx - 1] is not None:
            return paragraphs[idx - 1].paragraph_id
        return ""

    def paragraph_ids_of(indices, keys) -> tuple[str, ...]:
        ids = [para_id(i) for i in indices or ()]
        if not ids:                         # 模型没给段落：用证据所在的段落，而不是编一个
            ids = [eref_of[k].paragraph_id for k in keys or ()
                   if eref_of.get(k) is not None]
        return tuple(dict.fromkeys(p for p in ids if p))

    types = registry.types()

    def ent(key) -> str | None:
        return registry.resolve(unit.unit_id, key) if key else None

    def ent_ids(keys, path: str) -> tuple[str, ...]:
        out = []
        for k in keys or ():
            eid = ent(k)
            if eid:
                out.append(eid)
            else:
                warnings.append(f"{path}：entity_key {k!r} 未登记，已丢弃该引用")
        return tuple(out)

    # ---- 出场 ----
    mentions: list[CharacterMention] = []
    for n, m in enumerate(entry.mentions, start=1):
        eid = None if m["unresolved_entity"] else ent(m["entity_key"])
        if not m["unresolved_entity"] and eid is None:
            warnings.append(f"mentions[{n}]：entity_key {m['entity_key']!r} 未登记"
                            " → 标为 unresolved_entity（不硬塞）")
        refs = refs_of(m["evidence_keys"])
        if not refs and eid is not None:
            res = keep(resolver.resolve(
                m["paragraph"], m["surface_name"], evidence_role=EVIDENCE_ROLE_CONTEXT,
                note="程序定位：出场名在该段中的逐字位置"))
            if res is not None:
                refs = (res.evidence_ref_id,)
        canonical = registry.get(eid).canonical_name if eid else ""
        mention_id = f"MENT_{ordinal:03d}_{n:03d}"
        mentions.append(CharacterMention(
            mention_id, unit.unit_id, para_id(m["paragraph"]), eid, m["surface_name"],
            () if not eid or m["surface_name"] == canonical else (m["surface_name"],),
            tuple(m["actions"]), tuple(m["state_hints"]), refs, eid is None))
        if eid:
            registry.attach(eid, mention_id=mention_id, evidence_refs=refs)

    # ---- 事件与事实 ----
    events_sorted = sorted(entry.events, key=lambda e: e["order"])
    event_id_of = {e["order"]: f"EVT_{ordinal:03d}_{n:03d}"
                   for n, e in enumerate(events_sorted, start=1)}
    facts: list[Fact] = []

    def add_fact(f: dict, path: str) -> str:
        fid = f"FACT_{ordinal:03d}_{len(facts) + 1:03d}"
        facts.append(Fact(
            fid, f["basis_type"], f["description"],
            ent_ids(f["subjects"], path + ".subjects"),
            ent_ids(f["objects"], path + ".objects"),
            f["predicate"], refs_of(f["evidence_keys"]), f["confidence"], STATUS_CANDIDATE))
        return fid

    events: list[Event] = []
    event_refs: dict[str, tuple[str, ...]] = {}
    for n, e in enumerate(events_sorted, start=1):
        path = f"events[order={e['order']}]"
        eid = event_id_of[e["order"]]
        fact_ids = tuple(add_fact(f, f"{path}.facts[{j}]")
                         for j, f in enumerate(e["facts"]))
        refs = refs_of(e["evidence_keys"]) + tuple(
            r for f in e["facts"] for r in refs_of(f["evidence_keys"]))
        refs = tuple(dict.fromkeys(refs))
        event_refs[eid] = refs
        st = e["story_time"]
        location = ent(e["location"]) if e["location"] else None
        if e["location"] and not location:
            warnings.append(f"{path}.location：entity_key {e['location']!r} 未登记")
        events.append(Event(
            eid, unit.unit_id, paragraph_ids_of(e["paragraphs"], e["evidence_keys"]),
            e["event_type"], e["description"],
            ent_ids(e["participants"], path + ".participants"), location,
            ent_ids(e["props"], path + ".props"), n,
            StoryTime(st["kind"], st["value"],
                      event_id_of.get(st["anchor_order"]) if st["anchor_order"] is not None else None),
            tuple(event_id_of[o] for o in e["caused_by"]),
            tuple(event_id_of[o] for o in e["leads_to"]), fact_ids, refs, STATUS_CANDIDATE))
    for j, f in enumerate(entry.facts):
        add_fact(f, f"facts[{j}]")

    # ---- 关系：实体间关系 + 由事件字段导出的有向关系 ----
    relations: list[Relation] = []
    seen: set = set()

    def add_relation(rtype: str, stype: str, sid: str, ttype: str, tid: str,
                     refs, confidence: float = 0.5) -> None:
        if not sid or not tid or sid == tid:
            return
        if (RELATION_DIRECTIONALITY[rtype] == DIRECTIONALITY_SYMMETRIC) and sid > tid:
            stype, sid, ttype, tid = ttype, tid, stype, sid      # 对称关系：字典序小的在前
        key = (rtype, sid, tid)
        if key in seen:                                            # 按方向性去重
            return
        seen.add(key)
        relations.append(Relation(
            f"REL_{ordinal:03d}_{len(relations) + 1:03d}", stype, sid, ttype, tid, rtype,
            RELATION_DIRECTIONALITY[rtype], STATUS_CANDIDATE, confidence, False, refs,
            origin=ANALYSIS_UNIT_READING, dependency_unit_ids=(unit.unit_id,)))

    for j, r in enumerate(entry.relations):
        src, tgt = ent(r["source_entity"]), ent(r["target_entity"])
        if not src or not tgt:
            warnings.append(f"relations[{j}]：端点未登记，已丢弃")
            continue
        add_relation(r["relation_type"], types[src], src, types[tgt], tgt,
                     refs_of(r["evidence_keys"]), r["confidence"])
    for e in events_sorted:
        eid = event_id_of[e["order"]]
        for others, rtype in ((e["caused_by"], REL_CAUSED_BY), (e["leads_to"], REL_LEADS_TO),
                              (e["foreshadows"], REL_FORESHADOWS)):
            for o in others:
                other = event_id_of[o]
                add_relation(rtype, "event", eid, "event", other,
                             event_refs[eid] + event_refs[other])

    # ---- 人物状态 ----
    states: list[CharacterState] = []
    for n, s in enumerate(entry.states, start=1):
        eid = ent(s["entity_key"])
        anchor = event_id_of.get(s["anchor_order"]) if s["anchor_order"] is not None else None
        if not eid or not anchor:
            warnings.append(f"states[{n}]：人物或事件锚点未落实，已丢弃（状态必须锚定到该人物参与的事件）")
            continue
        sid = f"STATE_{ordinal:03d}_{n:03d}"
        knowledge = tuple(
            KnowledgeItem(f"KNOW_{ordinal:03d}_{n:03d}_{j:02d}", k["topic"], k["knowledge_state"],
                          refs_of(k["evidence_keys"]))
            for j, k in enumerate(s["knowledge"], start=1))
        c = s["concealment"]
        concealment = (Concealment(True, ent_ids(c["concealed_from"], f"states[{n}].concealment"),
                                   refs_of(c["evidence_keys"]))
                       if c["is_concealed"] else Concealment(False, (), ()))
        relationships = tuple(
            StateRelationship(ent(r["target"]), r["relation"])
            for r in s["relationships"] if ent(r["target"]))
        refs = refs_of(s["evidence_keys"])
        states.append(CharacterState(
            sid, eid, unit.unit_id, anchor, anchor,
            event_id_of.get(s["valid_until_order"]) if s["valid_until_order"] is not None else None,
            knowledge, concealment, s["emotional_state"],
            ent_ids(s["held_props"], f"states[{n}].held_props"), relationships, refs,
            STATUS_CANDIDATE, origin=ANALYSIS_UNIT_READING,
            dependency_unit_ids=(unit.unit_id,)))
        registry.attach(eid, evidence_refs=refs)

    # ---- 场景 / 伏笔候选 / 揭示 ----
    scenes = tuple(
        Scene(f"SC_{ordinal:03d}_{n:03d}",
              tuple(p for p in (para_id(i) for i in s["paragraphs"]) if p),
              s["summary"], refs_of(s["evidence_keys"]))
        for n, s in enumerate(entry.scenes, start=1))

    def noted(items):
        return tuple({"description": x["description"],
                      "evidence_refs": list(refs_of(x["evidence_keys"]))}
                     for x in items)

    provenance = dict(entry.provenance)
    generated_under = provenance.pop("generated_under_version", "") or source_version_id
    provenance["novel_version_id"] = source_version_id
    if generated_under != source_version_id:
        provenance["rebound_from_version"] = generated_under

    analysis = NarrativeUnitAnalysis(
        analysis_id=f"ANA_{ordinal:03d}", unit_id=unit.unit_id, unit_type=unit.unit_type,
        unit_hash=unit.unit_hash, novel_version_id=source_version_id,
        parser_version=structure.parser_version, overview=entry.overview,
        scenes=scenes, mentions=tuple(mentions), events=tuple(events), facts=tuple(facts),
        relations=tuple(relations), states=tuple(states),
        foreshadowing_candidates=noted(entry.foreshadowing_candidates),
        reveals=noted(entry.reveals),
        continuity_notes=tuple(entry.continuity_notes),
        open_questions=tuple(entry.open_questions),
        evidence_refs=tuple(erefs), provenance=provenance,
        semantic_cache_key=entry.semantic_cache_key,
    )

    report = validate_unit_analysis(
        analysis, entity_types=types, paragraph_ids=set(unit.paragraph_ids),
        novel_version_id=source_version_id)
    warnings += [f"校验未通过：{e}" for e in report.errors]
    warnings += [f"注意：{w}" for w in report.warnings]
    analysis = replace(analysis, warnings=tuple(dict.fromkeys(warnings)))
    return BindResult(analysis=analysis, spans=tuple(spans), warnings=analysis.warnings)
