# -*- coding: utf-8 -*-
"""跨单元关系（P1-4）+ 模型驱动的实体消歧轮。

单元精读只看一个单元，所以它**结构上**看不见跨单元的东西：
前面单元埋的伏笔在后面兑现、一个单元的事件导致另一个单元的事件、
道具在人物之间流转。这些由本模块在读完全部单元之后补上。

**证据不是模型写的。** 模型只引用事件 ID（``evidence_events``）；
程序取这些事件**已经定位好**的 EvidenceRef 作为关系的证据，
于是每条跨单元关系都天然能回到原文 Span。模型不给依据事件、或依据全在同一个单元，
这条关系就不成立——不补造。

**按方向性去重**（契约 §3.7）：对称关系只存一条（ID 字典序小的在前），
同一个 ``(relation_type, source, target)`` 只存一条。

实体消歧轮：程序已经按"正名相同 / 正名=别名"保守地合并过一轮；
模型只负责找**程序漏掉的重复实体**。它的请求先经
:func:`~novel_context.understanding.registry.validate_merge_request` 校验，
通过的才应用；拆分只登记提案，首版不自动执行。
"""

from __future__ import annotations

from novel_context.positions import sha256_hex
from novel_context.understanding import steps
from novel_context.understanding.cache import (
    aggregate_hash,
    digest_fingerprint,
    semantic_cache_key,
    save_index,
)
from novel_context.understanding.model import ModelGateway, as_gateway
from novel_context.understanding.registry import (
    EntityRegistry,
    validate_merge_request,
)
from novel_context.understanding.schema import (
    ANALYSIS_ENTITY_RESOLUTION,
    ANALYSIS_RELATION_BUILDING,
    DIRECTIONALITY_SYMMETRIC,
    ENTITY_CHARACTER,
    ENTITY_EVENT,
    ENTITY_LOCATION,
    ENTITY_PROP,
    RELATION_DIRECTIONALITY,
    REL_ALLIES_WITH,
    REL_CAUSED_BY,
    REL_CONFLICTS_WITH,
    REL_FORESHADOWS,
    REL_HOLDS,
    REL_LEADS_TO,
    REL_LOCATED_AT,
    REL_SIBLING_OF,
    REL_TRANSFERRED_TO,
    STATUS_CANDIDATE,
    RELATION_TYPES,
    Relation,
    make_provenance,
)
from novel_context.understanding.service import ReadingPolicy, UnderstandingContext
from novel_context.source.version import utc_now_iso

RELATION_PROMPT_REVISION = "cross-unit-relation-prompt-v1"
ENTITY_RESOLUTION_PROMPT_REVISION = "entity-resolution-prompt-v1"

# 事件 ↔ 事件 的关系类型
EVENT_RELATIONS = (REL_FORESHADOWS, REL_LEADS_TO, REL_CAUSED_BY)
# 实体 ↔ 实体 的关系类型 → (source 类型, target 类型)；对称关系两端类型相同
ENTITY_RELATION_TYPES = {
    REL_HOLDS: (ENTITY_CHARACTER, ENTITY_PROP),
    REL_LOCATED_AT: (ENTITY_CHARACTER, ENTITY_LOCATION),
    REL_TRANSFERRED_TO: (ENTITY_PROP, ENTITY_CHARACTER),
    REL_ALLIES_WITH: (ENTITY_CHARACTER, ENTITY_CHARACTER),
    REL_CONFLICTS_WITH: (ENTITY_CHARACTER, ENTITY_CHARACTER),
    REL_SIBLING_OF: (ENTITY_CHARACTER, ENTITY_CHARACTER),
}

RELATION_SYSTEM_PROMPT = """\
你是「小说跨单元关系识别员」。下面是全书各单元已经读出的**事件表**与**实体表**（都带 ID）。\
单元内部的关系已经由单元精读产出，**你只找跨单元的关系**：

- `foreshadows`：前面单元埋下的伏笔，在后面单元兑现（source = 埋设事件，target = 兑现事件）；
- `leads_to`：前面单元的事件导致了后面单元的事件；
- `caused_by`：与 `leads_to` 方向相反，**二者选一个写，不要重复**；
- `transferred_to`：道具从一个人手里转到另一个人手里（source = 道具，target = 接收者）；
- `holds` / `located_at` / `allies_with` / `conflicts_with` / `sibling_of`：\
跨单元仍然成立、且**至少两个单元**有依据的实体关系。

## 铁律
1. 只能引用下面给出的 ID，不要编造事件或实体。
2. 每条关系必须给出 `evidence_events`：**至少两个事件，且分属不同单元**。\
程序会用这些事件的原文证据为这条关系背书；给不出，这条关系就不成立。
3. 只写原文支撑得住的关系。只是你觉得"可能有关"的，不要写。
4. 不确定时间先后时不要用 `foreshadows` / `leads_to`。

## 输出 JSON（只输出一个 JSON 对象）
{"relations": [
  {"source_event": "EVT_001_002 或 null", "target_event": "EVT_002_001 或 null",
   "source_entity": "NCHAR_001 或 null", "target_entity": "NCHAR_002 或 null",
   "relation_type": "foreshadows",
   "description": "一句话说明",
   "evidence_events": ["EVT_001_002", "EVT_002_001"],
   "confidence": 0.0}
]}
没有跨单元关系就输出 {"relations": []}。
"""

ENTITY_RESOLUTION_SYSTEM_PROMPT = """\
你是「小说实体消歧员」。下面是从各单元读出的实体（带 ID）。\
程序已经按"正名相同 / 正名是别名"合并过一轮；请找出**程序漏掉的重复实体**——\
同一个人物 / 地点 / 道具在不同单元被登记成了不同的 ID。

## 铁律
1. 只能合并**同一类型**的实体。
2. 不确定是不是同一个，就不要提。错并比漏并更糟——被错并的两个人物，后面所有出处都会串。
3. 每条合并写明理由，并尽量给出 `evidence_refs`（实体表里列出的出处）。
4. 如果发现某个 ID 其实混了两个不同的实体，写进 `splits`（只登记，不自动执行）。

## 输出 JSON（只输出一个 JSON 对象）
{"merges": [
  {"keep": "NCHAR_001", "merged": ["NCHAR_007"], "reason": "两个单元对同一个人的不同叫法",
   "evidence_refs": ["EREF_001_0001"]}
],
 "splits": [{"entity_id": "NCHAR_003", "reason": "这个 ID 在不同单元指的是两个人"}]}
没有要合并的就输出 {"merges": [], "splits": []}。
"""


# ---------------------------------------------------------------- 构建

def _evidence_and_units(events: dict, event_ids) -> tuple[tuple[str, ...], tuple[str, ...]]:
    refs: list[str] = []
    units: list[str] = []
    for eid in event_ids:
        info = events.get(eid)
        if info is None:
            continue
        if info["unit_id"] not in units:
            units.append(info["unit_id"])
        for r in info["evidence_refs"]:
            if r not in refs:
                refs.append(r)
    return tuple(refs), tuple(units)


def relations_from_payload(payload: dict, *, events: dict, entity_types: dict,
                    already: set = ()) -> tuple[list[Relation], list[str]]:
    """把模型输出变成跨单元关系。**不成立的丢弃并逐条说明原因。**

    ``already`` 是已经存在的 ``(relation_type, source_id, target_id)``——
    与已有关系（含单元内的）重复的不再收。
    """
    warnings: list[str] = []
    out: list[Relation] = []
    seen = set(already)
    raw_items = payload.get("relations") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        raw_items = []
    for i, raw in enumerate(raw_items):
        path = f"relations[{i}]"
        if not isinstance(raw, dict):
            warnings.append(f"{path}：不是对象，已丢弃")
            continue
        rtype = str(raw.get("relation_type") or "")
        if rtype not in RELATION_TYPES:
            warnings.append(f"{path}：relation_type {rtype!r} 不在允许集合内，已丢弃")
            continue
        src_ev = str(raw.get("source_event") or "") or None
        tgt_ev = str(raw.get("target_event") or "") or None
        src_ent = str(raw.get("source_entity") or "") or None
        tgt_ent = str(raw.get("target_entity") or "") or None
        cited_raw = raw.get("evidence_events")
        cited = [str(x) for x in cited_raw if isinstance(x, str) and x] \
            if isinstance(cited_raw, list) else []
        unknown = [x for x in cited if x not in events]
        if unknown:
            warnings.append(f"{path}：evidence_events 引用了不存在的事件 {unknown}，已忽略这些 ID")
            cited = [x for x in cited if x in events]
        confidence = _confidence(raw.get("confidence"))

        if rtype in EVENT_RELATIONS:
            if not src_ev or not tgt_ev:
                warnings.append(f"{path}：{rtype} 必须同时给 source_event 与 target_event，已丢弃")
                continue
            if src_ev not in events or tgt_ev not in events:
                warnings.append(f"{path}：端点事件没有原文证据或不存在，已丢弃")
                continue
            stype = ttype = ENTITY_EVENT
            sid, tid = src_ev, tgt_ev
            basis = list(dict.fromkeys(cited + [src_ev, tgt_ev]))
        else:
            if not src_ent or not tgt_ent:
                warnings.append(f"{path}：{rtype} 必须同时给 source_entity 与 target_entity，已丢弃")
                continue
            st, tt = ENTITY_RELATION_TYPES[rtype]
            src_type, tgt_type = entity_types.get(src_ent), entity_types.get(tgt_ent)
            if src_type is None or tgt_type is None:
                warnings.append(f"{path}：端点实体不在注册表里，已丢弃")
                continue
            if (src_type, tgt_type) != (st, tt):
                warnings.append(f"{path}：{rtype} 两端类型应为 {st}→{tt}，"
                                f"实际是 {src_type}→{tgt_type}，已丢弃")
                continue
            stype, ttype = src_type, tgt_type
            sid, tid = src_ent, tgt_ent
            basis = cited
        if sid == tid:
            warnings.append(f"{path}：两端是同一个实体，已丢弃")
            continue

        refs, units = _evidence_and_units(events, basis)
        if len(units) < 2:
            warnings.append(f"{path}：依据的事件都在同一个单元 {list(units)}，不是跨单元关系，已丢弃")
            continue
        if not refs:
            warnings.append(f"{path}：没有可回溯的原文证据，已丢弃")
            continue

        if RELATION_DIRECTIONALITY[rtype] == DIRECTIONALITY_SYMMETRIC and sid > tid:
            stype, sid, ttype, tid = ttype, tid, stype, sid      # 对称关系：字典序小的在前
        key = (rtype, sid, tid)
        if key in seen:
            warnings.append(f"{path}：与已有关系重复（{key[1]} → {key[2]} {rtype}），已丢弃")
            continue
        seen.add(key)
        out.append(Relation(
            relation_id="RELX_" + sha256_hex("|".join(key))[:12],
            source_entity_type=stype, source_entity_id=sid,
            target_entity_type=ttype, target_entity_id=tid,
            relation_type=rtype, directionality=RELATION_DIRECTIONALITY[rtype],
            status=STATUS_CANDIDATE, confidence=confidence, cross_unit=True,
            evidence_refs=refs, origin=ANALYSIS_RELATION_BUILDING,
            dependency_unit_ids=units))
    return out, warnings


def _confidence(v) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return 0.5
    return min(1.0, max(0.0, n))


def _existing_keys(analyses) -> set:
    return {(r.relation_type, r.source_entity_id, r.target_entity_id)
            for a in analyses for r in a.relations}


# ---------------------------------------------------------------- 跨单元关系

def build_cross_unit_relations(ctx: UnderstandingContext, gateway: ModelGateway, *,
                               unit_ids=None, force: bool = False) -> list[Relation]:
    """读完全部单元之后补跨单元关系。结果写 ``relations.json``。"""
    analyses = [a for a in ctx.analyses()
                if unit_ids is None or a.unit_id in set(unit_ids)]
    events = steps.event_index(analyses)
    registry_data = ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id)) or {}
    registry = EntityRegistry.from_dict(registry_data)

    if len({info["unit_id"] for info in events.values()}) < 2:
        # 只有一个单元有事件：结构上不可能有跨单元关系，不必调模型
        _save_relations(ctx, [], [], analyses, provenance=None)
        return []

    user = (steps.render_unit_digests(steps.unit_digests(ctx, registry, unit_ids))
            + "\n\n" + steps.render_entity_table(steps.entity_table(registry, analyses)))
    prompt_hash = "sha256:" + sha256_hex(f"{RELATION_SYSTEM_PROMPT}\n---\n{user}")
    fingerprint = digest_fingerprint(_digest_rows(analyses))
    key = semantic_cache_key(
        analysis_type=ANALYSIS_RELATION_BUILDING, unit_hash=fingerprint,
        parser_version=ctx.structure.parser_version, prompt_hash=prompt_hash,
        model_id=gateway.model_id,
        generation_config=dict(gateway.generation_config or {}),
        context_dependency_hash=aggregate_hash(sorted(events)))

    cached = None if force else ctx.ustore.cache_get(ANALYSIS_RELATION_BUILDING, key)
    if cached is not None:
        payload, problems, rounds = cached.get("payload") or {}, [], int(cached.get("rounds") or 0)
        provenance = dict(cached.get("provenance") or {})
    else:
        reply = steps.call_with_repair(
            gateway, RELATION_SYSTEM_PROMPT, user,
            lambda data: _check(data), max_repair_rounds=ctx.policy.max_repair_rounds)
        ctx.llm_calls += reply.rounds
        payload, problems, rounds = reply.data, list(reply.problems), reply.rounds
        provenance = make_provenance(
            ANALYSIS_RELATION_BUILDING, model_id=gateway.model_id, provider_id=gateway.provider_id,
            prompt_revision=RELATION_PROMPT_REVISION, prompt_sha256=prompt_hash,
            generation_config=dict(gateway.generation_config or {}),
            novel_version_id=ctx.version_id, created_at=utc_now_iso(),
            token_usage={"rounds": rounds, "estimated": True})
        ctx.ustore.cache_put(ANALYSIS_RELATION_BUILDING, key, {
            "analysis_type": ANALYSIS_RELATION_BUILDING, "semantic_cache_key": key,
            "payload": payload, "rounds": rounds, "provenance": provenance})
        ctx.ustore.write_json(ctx.ustore.raw_dir(ctx.version_id) / "relations.json",
                              {"semantic_cache_key": key, "rounds": rounds,
                               "problems": problems, "raw": list(reply.raw)})

    relations, dropped = relations_from_payload(
        payload, events=events, entity_types=registry.types(),
        already=_existing_keys(analyses))
    for p in problems:
        dropped.append(p)
    _save_relations(ctx, relations, dropped, analyses, provenance={
        **provenance, "novel_version_id": ctx.version_id,
        "context_dependency_hash": fingerprint})
    ctx.index.set_artifact(
        ANALYSIS_RELATION_BUILDING, semantic_cache_key=key,
        context_dependency_hash=fingerprint,
        depends_on=[a.unit_id for a in analyses])
    save_index(ctx.ustore, ctx.index)
    return relations


def _check(data) -> list[str]:
    if not isinstance(data, dict):
        return ["输出不是一个 JSON 对象"]
    if "relations" not in data:
        return ['缺少 "relations" 列表（没有跨单元关系就给空列表）']
    if not isinstance(data.get("relations"), list):
        return ['"relations" 必须是列表']
    return []


def _digest_rows(analyses) -> list[dict]:
    return [{"unit_id": a.unit_id, "unit_hash": a.unit_hash,
             "semantic_cache_key": a.semantic_cache_key} for a in analyses]


def _save_relations(ctx: UnderstandingContext, relations, warnings, analyses, *,
                    provenance: dict | None) -> None:
    ctx.ustore.write_json(
        ctx.ustore.relations_path(ctx.version_id),
        {"novel_version_id": ctx.version_id,
         "analysis_type": ANALYSIS_RELATION_BUILDING,
         "provenance": dict(provenance or {}),
         "relations": [r.to_dict() for r in relations],
         "in_unit_count": sum(len(a.relations) for a in analyses),
         "warnings": list(warnings)})


def build_relations(novel, unit_ids=None, *, provider, policy: ReadingPolicy | None = None,
                    force: bool = False, store=None) -> list[Relation]:
    """跨单元关系识别（伏笔 / 因果 / 道具流转）。按方向性去重。"""
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    gateway = as_gateway(provider)
    for unit in ctx.manifest.units:
        if unit_ids is None or unit.unit_id in set(unit_ids):
            ctx.ensure_entry(unit, gateway, force=force)
    ctx.sync()
    return build_cross_unit_relations(ctx, gateway, unit_ids=unit_ids, force=force)


def load_relations(novel, *, policy: ReadingPolicy | None = None, store=None) -> list[Relation]:
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    data = ctx.ustore.read_json(ctx.ustore.relations_path(ctx.version_id)) or {}
    return [Relation.from_dict(r) for r in (data.get("relations") or [])]


# ---------------------------------------------------------------- 实体消歧轮

def model_merge_round(ctx: UnderstandingContext, gateway: ModelGateway, *,
                      force: bool = False) -> EntityRegistry:
    """模型驱动的合并轮。返回应用之后的注册表（已落盘、单元已重新绑定）。

    注意这一轮**自己的输出会改变自己的输入**：合并之后实体表就变了，缓存键也随之变。
    所以不能用缓存键判断"做过没有"，而要看 ``entity_resolution.unit_fingerprint``——
    同一批单元分析只做一轮，否则每调一次都会再去问一遍模型，永远收敛不到 0 次调用。
    """
    saved = ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id)) or {}
    registry = EntityRegistry.from_dict(saved)
    analyses = ctx.analyses()
    rows = steps.entity_table(registry, analyses)
    if len(rows) < 2:
        return registry
    fingerprint = digest_fingerprint(_digest_rows(analyses))
    if not force and (saved.get("entity_resolution") or {}).get("unit_fingerprint") == fingerprint:
        return registry                     # 同一批单元分析已经做过消歧轮

    user = steps.render_entity_table(rows)
    prompt_hash = "sha256:" + sha256_hex(
        f"{ENTITY_RESOLUTION_SYSTEM_PROMPT}\n---\n{user}")
    key = semantic_cache_key(
        analysis_type=ANALYSIS_ENTITY_RESOLUTION, unit_hash=fingerprint,
        parser_version=ctx.structure.parser_version, prompt_hash=prompt_hash,
        model_id=gateway.model_id, generation_config=dict(gateway.generation_config or {}),
        context_dependency_hash=aggregate_hash(sorted(r["entity_id"] for r in rows)))

    cached = None if force else ctx.ustore.cache_get(ANALYSIS_ENTITY_RESOLUTION, key)
    if cached is not None:
        payload = dict(cached.get("payload") or {})
        provenance = dict(cached.get("provenance") or {})
        problems = []
    else:
        reply = steps.call_with_repair(
            gateway, ENTITY_RESOLUTION_SYSTEM_PROMPT, user,
            lambda data: _check_entities(data), max_repair_rounds=ctx.policy.max_repair_rounds)
        ctx.llm_calls += reply.rounds
        payload, problems = reply.data, list(reply.problems)
        provenance = make_provenance(
            ANALYSIS_ENTITY_RESOLUTION, model_id=gateway.model_id, provider_id=gateway.provider_id,
            prompt_revision=ENTITY_RESOLUTION_PROMPT_REVISION, prompt_sha256=prompt_hash,
            generation_config=dict(gateway.generation_config or {}),
            novel_version_id=ctx.version_id, created_at=utc_now_iso(),
            token_usage={"rounds": reply.rounds, "estimated": True})
        ctx.ustore.cache_put(ANALYSIS_ENTITY_RESOLUTION, key, {
            "analysis_type": ANALYSIS_ENTITY_RESOLUTION, "semantic_cache_key": key,
            "payload": payload, "rounds": reply.rounds, "provenance": provenance})
        ctx.ustore.write_json(ctx.ustore.raw_dir(ctx.version_id) / "entity_resolution.json",
                              {"semantic_cache_key": key, "rounds": reply.rounds,
                               "problems": problems, "raw": list(reply.raw)})

    merges = [m for m in (payload.get("merges") or []) if isinstance(m, dict)]
    known_refs = {r.evidence_ref_id for r in ctx.evidence_refs()}
    cleaned = []
    for m in merges:
        keep = str(m.get("keep") or "")
        registry_keep = registry.get(keep)
        merged = [str(x) for x in (m.get("merged") or []) if x]
        # 把请求里明显无效的成分剔掉（并入自己、不存在的实体），剩下的再整体校验
        merged = [x for x in merged if x != keep and registry.get(x) is not None]
        refs = [str(x) for x in (m.get("evidence_refs") or []) if str(x) in known_refs]
        cleaned.append({"keep": keep, "merged": merged,
                        "reason": str(m.get("reason") or ""), "evidence_refs": refs})
        if registry_keep is None:
            problems.append(f"实体合并请求有问题：keep {keep!r} 不是注册表里的实体")
    problems += ["实体合并请求有问题：" + p
                 for p in validate_merge_request(cleaned, registry)]

    fresh = [m for m in cleaned
             if validate_merge_request([m], registry) == [] and not _already_applied(registry, m)]
    splits = [{"entity_id": str(s.get("entity_id") or ""), "reason": str(s.get("reason") or ""),
               "requires_manual_review": True}
              for s in (payload.get("splits") or []) if isinstance(s, dict)]
    old_splits = list(saved.get("split_proposals") or [])
    new_splits = [s for s in splits if s not in old_splits]
    # 留底：这一轮看过什么、合并了什么、提了什么拆分——即使什么都没合并也记
    saved["entity_resolution"] = {"provenance": provenance, "applied": fresh,
                                  "split_proposals": splits, "problems": problems,
                                  "unit_fingerprint": fingerprint}
    if fresh or new_splits:
        # 先把请求写进 entities.json：sync() 重建注册表时会重放它们、保留拆分提案
        saved["applied_merges"] = list(saved.get("applied_merges") or []) + fresh
        saved["split_proposals"] = old_splits + new_splits
    ctx.ustore.write_json(ctx.ustore.entities_path(ctx.version_id), saved)
    if fresh:
        ctx.sync()
    ctx.index.set_artifact(
        ANALYSIS_ENTITY_RESOLUTION, semantic_cache_key=key,
        context_dependency_hash=aggregate_hash(sorted(r["entity_id"] for r in rows)),
        depends_on=[a.unit_id for a in analyses])
    save_index(ctx.ustore, ctx.index)
    return EntityRegistry.from_dict(
        ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id)) or {})


def _check_entities(data) -> list[str]:
    if not isinstance(data, dict):
        return ["输出不是一个 JSON 对象"]
    out = []
    if "merges" not in data:
        out.append('缺少 "merges" 列表（没有要合并的就给空列表）')
    elif not isinstance(data.get("merges"), list):
        out.append('"merges" 必须是列表')
    return out


def _already_applied(registry: EntityRegistry, merge: dict) -> bool:
    return all(registry.get(t) is not None and registry.get(t).resolution_status == "merged"
               for t in merge["merged"]) and bool(merge["merged"])
