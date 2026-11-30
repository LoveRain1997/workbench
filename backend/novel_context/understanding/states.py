# -*- coding: utf-8 -*-
"""人物状态（P1-5）：带事件锚点与证据的 CharacterState，含跨单元状态链。

单元精读已经给出**单元内**的状态（锚定到该单元的事件）。单元之外还有两件事
只有读完全书才做得到，由本模块补上：

1. **串链**（纯程序，不调模型）：同一个人物的状态按叙述顺序接起来——
   前一个状态的"有效到哪"就是下一个状态的"从哪开始"。
   原文只说了"从某事件起"，"直到下一个被记录的状态为止"是程序按顺序接出来的，
   所以串出来的 ``valid_until_event`` 只是**导航性的候选**，不是原文断言。
2. **跨单元状态**（模型）：人物的认知 / 隐瞒 / 持有在几个单元之间**延续或转变**——
   "她在第三单元有所怀疑，到第七单元才确认"。单元精读结构上看不见这种跨度。

与关系一样：**模型只引用事件 ID**，证据由程序从被引用的事件上取。
锚点事件里必须**有这个人物**，否则"状态从这个事件开始生效"无从谈起
（与 :func:`~novel_context.understanding.schema.validate_unit_analysis` 同一条规则）。

知识状态沿用契约 Rev.1.1 的语义：``unaware`` 是"有证据表明不知道"，
``undetermined`` 是"原文没说"——两者不能混。
"""

from __future__ import annotations

from dataclasses import replace

from novel_context.positions import sha256_hex
from novel_context.source.version import utc_now_iso
from novel_context.understanding import steps
from novel_context.understanding.cache import (
    aggregate_hash,
    digest_fingerprint,
    save_index,
    semantic_cache_key,
)
from novel_context.understanding.model import as_gateway
from novel_context.understanding.registry import EntityRegistry
from novel_context.understanding.schema import (
    ANALYSIS_STATE_EXTRACTION,
    ENTITY_CHARACTER,
    ENTITY_PROP,
    KNOWLEDGE_STATES,
    STATUS_CANDIDATE,
    CharacterState,
    Concealment,
    KnowledgeItem,
    make_provenance,
    validate_cross_unit_state,
)
from novel_context.understanding.service import ReadingPolicy, UnderstandingContext

STATE_PROMPT_REVISION = "cross-unit-state-prompt-v1"

STATE_SYSTEM_PROMPT = """\
你是「小说人物状态梳理员」。下面是一部小说各单元已经读出的人物状态与事件（都带 ID）。\
单元内部的状态已经由单元精读产出；**你只补跨单元才看得到的状态**——\
某个人的认知、隐瞒、情绪或持有，在几个单元之间**延续或转变**。

例如："她在第三单元对某事有所怀疑，到第七单元才确认"；\
"他从第二单元起一直把某物带在身上，直到第五单元转手"。

## 铁律
1. 只能引用给出的 ID（人物 ``NCHAR_*``、道具 ``NPROP_*``、事件 ``EVT_*``），不要编造。
2. 每个状态的 ``anchor_event`` 必须是**该人物参与**的事件；
   每条认知、每条隐瞒都必须给出 ``evidence_events``——程序用它们的原文证据背书。
3. `knowledge_state`：unaware=有证据表明还不知道，suspects=有所怀疑，knows=已经知道，\
undetermined=原文没说。**不要把"原文没说"写成"不知道"。**
4. 隐瞒（`concealment`）是人物对信息采取的**行为**，与是否知道是两件事；\
   `is_concealed` 为 true 时必须写明对谁隐瞒。
5. 只写事件支撑得住的状态；单元内已经有的，不要重复。

## 输出 JSON（只输出一个 JSON 对象）
{"states": [
  {"entity_id": "NCHAR_001", "anchor_event": "EVT_003_002", "valid_until_event": "EVT_007_001",
   "knowledge": [
     {"topic": "许仙的真实身份", "knowledge_state": "suspects", "evidence_events": ["EVT_003_002"]}
   ],
   "concealment": {"is_concealed": false, "concealed_from": [], "evidence_events": []},
   "emotional_state": "不安", "held_props": ["NPROP_001"],
   "note": "为什么这是跨单元才看得到的状态"}
]}
没有要补的就输出 {"states": []}。
"""


# ---------------------------------------------------------------- 串链（纯程序）

def chain_states(analyses) -> list[CharacterState]:
    """把各单元的人物状态按叙述顺序接起来。

    某个状态没有写"有效到哪"时，接到**该人物下一个被记录的状态**为止。
    这一步不调模型；接出来的终点只是导航性的候选，不改变任何原文断言。
    """
    unit_of = {e.event_id: a.unit_id for a in analyses for e in a.events}
    next_start: dict[str, str] = {}            # entity_id → 下一个状态的起点事件
    chained_units: list[list[CharacterState]] = []
    for analysis in reversed(analyses):
        out = []
        for state in reversed(analysis.states):
            until = state.valid_until_event or next_start.get(state.entity_id)
            if until == state.valid_from_event:       # 不造空区间
                until = state.valid_until_event
            if until != state.valid_until_event:
                deps = [analysis.unit_id]
                if unit_of.get(until) and unit_of[until] not in deps:
                    deps.append(unit_of[until])
                state = replace(state, valid_until_event=until, dependency_unit_ids=tuple(deps))
            out.append(state)
            next_start[state.entity_id] = state.valid_from_event
        chained_units.append(list(reversed(out)))
    return [s for unit in reversed(chained_units) for s in unit]


# ---------------------------------------------------------------- 跨单元状态（模型）

def states_from_payload(payload: dict, *, events: dict, entity_types: dict,
                        warnings: list[str]) -> list[CharacterState]:
    """把模型输出变成跨单元状态。**不成立的丢弃并逐条说明原因。**"""
    out: list[CharacterState] = []
    seen: set = set()
    raw_items = payload.get("states") if isinstance(payload, dict) else None
    for i, raw in enumerate(raw_items if isinstance(raw_items, list) else []):
        path = f"states[{i}]"
        if not isinstance(raw, dict):
            warnings.append(f"{path}：不是对象，已丢弃")
            continue
        eid = str(raw.get("entity_id") or "")
        if entity_types.get(eid) != ENTITY_CHARACTER:
            warnings.append(f"{path}：entity_id {eid!r} 不是注册表里的人物，已丢弃")
            continue
        anchor = str(raw.get("anchor_event") or "")
        if anchor not in events or eid not in events[anchor]["participants"]:
            warnings.append(f"{path}：anchor_event {anchor!r} 不存在，或该人物没有参与，已丢弃")
            continue
        until = str(raw.get("valid_until_event") or "") or None
        if until is not None and (
                until not in events or eid not in events[until]["participants"]):
            warnings.append(f"{path}：valid_until_event {until!r} 不存在，或该人物没有参与，"
                            "已忽略这个终点")
            until = None
        if until == anchor:
            until = None
        basis = [anchor] + ([until] if until else [])

        knowledge = []
        for j, kr in enumerate(raw.get("knowledge") or []
                               if isinstance(raw.get("knowledge"), list) else []):
            kp = f"{path}.knowledge[{j}]"
            if not isinstance(kr, dict):
                continue
            topic = str(kr.get("topic") or "").strip()
            state_kind = str(kr.get("knowledge_state") or "")
            evs = _events(kr.get("evidence_events"), events, kp, warnings)
            if not topic or state_kind not in KNOWLEDGE_STATES:
                warnings.append(f"{kp}：topic 为空或 knowledge_state {state_kind!r} 非法，已丢弃")
                continue
            if not evs:
                warnings.append(f"{kp}：认知没有依据事件，已丢弃")
                continue
            knowledge.append((topic, state_kind, evs))
            basis += evs

        cr = raw.get("concealment") if isinstance(raw.get("concealment"), dict) else {}
        concealed = bool(cr.get("is_concealed"))
        hidden_from = [str(x) for x in (cr.get("concealed_from") or [])
                       if isinstance(cr.get("concealed_from"), list)]
        hidden_from = [x for x in hidden_from if entity_types.get(x) == ENTITY_CHARACTER]
        conceal_evs = _events(cr.get("evidence_events"), events, f"{path}.concealment", warnings)
        if concealed and (not hidden_from or not conceal_evs):
            warnings.append(f"{path}.concealment：is_concealed=true 必须写明对谁隐瞒并有依据，已丢弃")
            concealed = False
        if concealed:
            basis += conceal_evs

        held = [str(x) for x in (raw.get("held_props") or [])
                if isinstance(raw.get("held_props"), list)
                and entity_types.get(str(x)) == ENTITY_PROP]
        emotional = str(raw.get("emotional_state") or "").strip()
        if not knowledge and not concealed and not emotional and not held:
            warnings.append(f"{path}：没有任何内容，已丢弃")
            continue

        refs, units = _evidence(basis, events)
        if len(units) < 2:
            warnings.append(f"{path}：依据的事件都在同一个单元 {list(units)}，不是跨单元状态，已丢弃")
            continue
        key = "|".join((eid, anchor, until or "", ",".join(f"{t}={k}" for t, k, _ in knowledge),
                        ",".join(sorted(hidden_from)), ",".join(sorted(held)), emotional))
        if key in seen:
            warnings.append(f"{path}：与已有状态重复，已丢弃")
            continue
        seen.add(key)
        if concealed:
            concealment = Concealment(True, tuple(hidden_from), _evidence(conceal_evs, events)[0])
        else:
            concealment = Concealment(False, (), ())
        out.append(CharacterState(
            state_id="STATE_X_" + sha256_hex(key)[:12], entity_id=eid, unit_id=events[anchor]["unit_id"],
            anchor_event_id=anchor, valid_from_event=anchor, valid_until_event=until,
            knowledge=tuple(KnowledgeItem(
                "KNOW_X_" + sha256_hex(key + "|" + t)[:12], t, k, _evidence(e, events)[0])
                for t, k, e in knowledge),
            concealment=concealment,
            emotional_state=emotional, held_prop_entity_ids=tuple(held),
            relationships=(), evidence_refs=refs, status=STATUS_CANDIDATE,
            origin=ANALYSIS_STATE_EXTRACTION, dependency_unit_ids=units))
    return out


def _events(raw, events: dict, path: str, warnings: list[str]) -> list[str]:
    out = []
    for x in (raw if isinstance(raw, list) else []):
        if x in events:
            if x not in out:
                out.append(x)
        else:
            warnings.append(f"{path}.evidence_events：{x!r} 不存在或没有原文证据，已忽略")
    return out


def _evidence(event_ids, events: dict):
    refs, units = [], []
    for eid in event_ids:
        info = events[eid]
        if info["unit_id"] not in units:
            units.append(info["unit_id"])
        for r in info["evidence_refs"]:
            if r not in refs:
                refs.append(r)
    return tuple(refs), tuple(units)


def _check(data) -> list[str]:
    if not isinstance(data, dict):
        return ["输出不是一个 JSON 对象"]
    if not isinstance(data.get("states"), list):
        return ['缺少 "states" 列表（没有要补的就给空列表）']
    return []


# ---------------------------------------------------------------- 主流程

def extract_states(novel, unit_ids=None, *, provider=None, policy: ReadingPolicy | None = None,
                   force: bool = False, store=None) -> list[CharacterState]:
    """人物状态抽取（带事件锚点与证据）。

    不给 ``provider`` 时只做程序侧的串链，不调模型。
    结果 = 各单元的状态（已串链） + 跨单元状态，写 ``states.json``。
    """
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    gateway = as_gateway(provider) if provider is not None else None
    wanted = set(unit_ids) if unit_ids else None
    for unit in ctx.manifest.units:
        if wanted is None or unit.unit_id in wanted:
            ctx.ensure_entry(unit, gateway, force=force)
    ctx.sync()
    analyses = [a for a in ctx.analyses() if wanted is None or a.unit_id in wanted]

    in_unit = chain_states(analyses)
    cross: list[CharacterState] = []
    warnings: list[str] = []
    provenance = None
    events = steps.event_index(analyses)
    if gateway is not None and len({i["unit_id"] for i in events.values()}) >= 2:
        registry = EntityRegistry.from_dict(
            ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id)) or {})
        cross, warnings, provenance = _model_states(ctx, gateway, analyses, registry, wanted, force)

    ctx.ustore.write_json(
        ctx.ustore.states_path(ctx.version_id),
        {"novel_version_id": ctx.version_id, "analysis_type": ANALYSIS_STATE_EXTRACTION,
         "provenance": dict(provenance or {}),
         "states": [s.to_dict() for s in in_unit + cross],
         "in_unit_count": len(in_unit), "cross_unit_count": len(cross),
         "warnings": list(warnings)})
    return in_unit + cross


def _model_states(ctx, gateway, analyses, registry, wanted, force):
    digests = steps.unit_digests(ctx, registry, wanted)
    rows = [{"unit_id": a.unit_id, "unit_hash": a.unit_hash,
             "semantic_cache_key": a.semantic_cache_key} for a in analyses]
    fingerprint = digest_fingerprint(rows)
    chains: list[str] = []
    for state in chain_states(analyses):
        knows = "；".join(f"{k.topic}={k.knowledge_state}" for k in state.knowledge)
        chains.append(f"- {steps.name_of(registry, state.entity_id)}｜自 {state.anchor_event_id}"
                      f"｜至 {state.valid_until_event or '（未记录）'}"
                      f"{'｜认知：' + knows if knows else ''}"
                      f"{'｜情绪：' + state.emotional_state if state.emotional_state else ''}")
    user = (steps.render_unit_digests(digests)
            + "\n\n## 已有的单元内人物状态（不要重复）\n" + "\n".join(chains)
            + "\n\n" + steps.render_entity_table(steps.entity_table(registry, analyses)))
    key = semantic_cache_key(
        analysis_type=ANALYSIS_STATE_EXTRACTION, unit_hash=fingerprint,
        parser_version=ctx.structure.parser_version,
        prompt_hash="sha256:" + sha256_hex(f"{STATE_SYSTEM_PROMPT}\n---\n{user}"),
        model_id=gateway.model_id, generation_config=dict(gateway.generation_config or {}),
        context_dependency_hash=aggregate_hash(sorted(events_of(analyses))))

    cached = None if force else ctx.ustore.cache_get(ANALYSIS_STATE_EXTRACTION, key)
    if cached is not None:
        payload, problems = dict(cached.get("payload") or {}), []
        provenance = dict(cached.get("provenance") or {})
    else:
        reply = steps.call_with_repair(gateway, STATE_SYSTEM_PROMPT, user, _check,
                                       max_repair_rounds=ctx.policy.max_repair_rounds)
        ctx.llm_calls += reply.rounds
        payload, problems = reply.data, list(reply.problems)
        provenance = make_provenance(
            ANALYSIS_STATE_EXTRACTION, model_id=gateway.model_id, provider_id=gateway.provider_id,
            prompt_revision=STATE_PROMPT_REVISION,
            prompt_sha256="sha256:" + sha256_hex(f"{STATE_SYSTEM_PROMPT}\n---\n{user}"),
            generation_config=dict(gateway.generation_config or {}),
            novel_version_id=ctx.version_id, created_at=utc_now_iso(),
            token_usage={"rounds": reply.rounds, "estimated": True})
        ctx.ustore.cache_put(ANALYSIS_STATE_EXTRACTION, key, {
            "analysis_type": ANALYSIS_STATE_EXTRACTION, "semantic_cache_key": key,
            "payload": payload, "provenance": provenance})
        ctx.ustore.write_json(ctx.ustore.raw_dir(ctx.version_id) / "states.json",
                              {"semantic_cache_key": key, "problems": problems,
                               "raw": list(reply.raw)})
    provenance = {**provenance, "novel_version_id": ctx.version_id,
                  "context_dependency_hash": fingerprint}
    warnings = list(problems)
    events = steps.event_index(analyses)
    built = states_from_payload(payload, events=events, entity_types=registry.types(),
                                warnings=warnings)
    # 程序构造的状态也要过校验器：不合格的不落盘，但原因照留
    known_refs = {r.evidence_ref_id for r in ctx.evidence_refs()}
    cross = []
    for state in built:
        report = validate_cross_unit_state(
            state, entity_types=registry.types(), event_index=events,
            known_evidence_refs=known_refs)
        if report.ok:
            cross.append(state)
        warnings += [f"state {state.state_id} 校验未通过：{e}" for e in report.errors]
    ctx.index.set_artifact(ANALYSIS_STATE_EXTRACTION, semantic_cache_key=key,
                           context_dependency_hash=fingerprint,
                           depends_on=[a.unit_id for a in analyses])
    save_index(ctx.ustore, ctx.index)
    return cross, warnings, provenance


def events_of(analyses):
    return [e.event_id for a in analyses for e in a.events if e.evidence_refs]


def load_states(novel, *, policy: ReadingPolicy | None = None, store=None) -> list[CharacterState]:
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    data = ctx.ustore.read_json(ctx.ustore.states_path(ctx.version_id)) or {}
    return [CharacterState.from_dict(s) for s in (data.get("states") or [])]
