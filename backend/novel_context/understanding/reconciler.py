# -*- coding: utf-8 -*-
"""Global Reconciliation（P1-6）：跨单元校准。

Global Reader 把单元读成一个整体；校准员再**把单元放在一起互相核对**，
专找只有对照着看才会暴露的三类问题：

- **矛盾**（``contradictions``）：不同单元对同一件事 / 同一设定说法不同；
- **伏笔配对**（``foreshadowing_map``）：前文埋下、后文兑现的事件——
  只补跨单元关系里还没有的；
- **已回答的未决问题**：全书理解里的 ``unresolved_questions``，哪些已被后文回答。

**输出必须能回到单元证据**：模型只引用事件 ID；矛盾必须给出**双方**的事件，
程序据此取证据。给不出双方依据的"矛盾"不成立——宁可不报，也不制造假矛盾。

校准员**不改写单元结论本身**（那是 P2 核验的权限），它只在全书导航图上
补充 / 修订跨单元层面的条目。被回答的问题与答案另存 ``reconciliation.json``，
因为 GlobalStoryMap 的契约里没有"已回答问题"这一栏——不擅自给契约加字段。
"""

from __future__ import annotations

import json
from dataclasses import replace

from novel_context.positions import sha256_hex
from novel_context.source.version import utc_now_iso
from novel_context.understanding import steps
from novel_context.understanding.cache import digest_fingerprint, save_index, semantic_cache_key
from novel_context.understanding.global_reader import produce_global_map
from novel_context.understanding.model import ModelGateway, as_gateway
from novel_context.understanding.registry import EntityRegistry
from novel_context.understanding.schema import (
    ANALYSIS_RECONCILIATION,
    STATUS_CANDIDATE,
    GlobalStoryMap,
    make_provenance,
    validate_global_map,
)
from novel_context.understanding.service import ReadingPolicy, UnderstandingContext

RECONCILE_PROMPT_REVISION = "global-reconcile-prompt-v1"

RECONCILE_SYSTEM_PROMPT = """\
你是「小说全书校准员」。下面是一部小说各单元的摘要（带 ID）和当前的全书理解。\
你的任务是把单元**放在一起互相核对**，只做三件事：

1. `contradictions`：不同单元对同一件事、同一设定、同一人物的说法**不一致**。
   必须给出**双方**各自的事件（`events` 至少两个，且分属不同单元）。
2. `foreshadowing`：前文埋下、后文兑现的事件配对（`setup_event` → `payoff_event`），
   只补"当前全书理解"里还没有的。
3. `resolved_questions`："当前全书理解"的未决问题里，哪些已经被后文的单元回答了。
   `question` 必须**原样照抄**未决问题里的那一条，并给出回答所依据的事件。

## 铁律
- 只能引用给出的 ID，不要编造，不要写原文引文。
- 每一条都要有事件依据；给不出双方依据的"矛盾"不要报——**宁可不报，也不制造假矛盾**。
- 不要改写单元结论，不要判断任何结论"已被核验"。
- 拿不准的不写。

## 输出 JSON（只输出一个 JSON 对象）
{"contradictions": [
   {"description": "哪两处说法不一致，各是怎么说的",
    "events": ["EVT_001_001", "EVT_002_001"]}
 ],
 "foreshadowing": [
   {"setup_event": "EVT_001_002", "payoff_event": "EVT_002_001"}
 ],
 "resolved_questions": [
   {"question": "原样照抄的未决问题", "answer": "后文是怎么回答的",
    "events": ["EVT_002_001"]}
]}
没有要校准的就输出 {"contradictions": [], "foreshadowing": [], "resolved_questions": []}。
"""


def _check(data) -> list[str]:
    if not isinstance(data, dict):
        return ["输出不是一个 JSON 对象"]
    missing = [k for k in ("contradictions", "foreshadowing", "resolved_questions")
               if not isinstance(data.get(k), list)]
    return [f'缺少 "{k}" 列表（没有就给空列表）' for k in missing]


def _compact(story_map: GlobalStoryMap) -> dict:
    """当前全书理解的紧凑形态（给模型看）。"""
    return {
        "premise": story_map.premise,
        "major_arcs": [dict(a, unit_refs=a.get("unit_refs")) for a in story_map.major_arcs],
        "plot_stages": [dict(s) for s in story_map.plot_stages],
        "main_conflicts": [dict(c) for c in story_map.main_conflicts],
        "key_characters": [dict(c) for c in story_map.key_characters],
        "important_events": [dict(e) for e in story_map.important_events],
        "relationship_overview": [dict(r) for r in story_map.relationship_overview],
        "world_rules": [dict(r) for r in story_map.world_rules],
        "unresolved_questions": list(story_map.unresolved_questions),
        "foreshadowing_map": [dict(f) for f in story_map.foreshadowing_map],
    }


def apply_reconciliation(base: GlobalStoryMap, payload: dict, *, events: dict,
                         warnings: list[str]) -> tuple[GlobalStoryMap, dict]:
    """把校准员的输出落到全书理解上。**不成立的条目丢弃并写明原因。**

    返回 ``(新的 GlobalStoryMap, 校准报告)``。校准报告里是那些契约字段装不下的东西
    （已回答的问题与答案、每条结论的依据事件）。
    """
    payload = payload if isinstance(payload, dict) else {}

    def cited(raw: dict, key: str, path: str) -> list[str]:
        out = []
        for x in (raw.get(key) if isinstance(raw.get(key), list) else []):
            if x in events:
                if x not in out:
                    out.append(x)
            else:
                warnings.append(f"{path}.{key}：{x!r} 不存在或没有原文证据，已忽略")
        return out

    def units_and_refs(evs):
        units, refs = [], []
        for e in evs:
            u = events[e]["unit_id"]
            if u not in units:
                units.append(u)
            for r in events[e]["evidence_refs"]:
                if r not in refs:
                    refs.append(r)
        return units, refs

    contradictions = []
    for i, raw in enumerate(payload.get("contradictions") or []
                            if isinstance(payload.get("contradictions"), list) else []):
        path = f"contradictions[{i}]"
        if not isinstance(raw, dict):
            continue
        evs = cited(raw, "events", path)
        units, refs = units_and_refs(evs)
        if len(units) < 2:
            warnings.append(f"{path}：矛盾必须给出**分属不同单元**的双方事件，已丢弃")
            continue
        contradictions.append({"description": str(raw.get("description") or ""),
                               "unit_refs": units, "evidence_refs": refs,
                               "events": evs})

    existing = {(f["setup"]["event_id"], f["payoff"]["event_id"])
                for f in base.foreshadowing_map}
    pairs = [dict(f) for f in base.foreshadowing_map]
    for i, raw in enumerate(payload.get("foreshadowing") or []
                            if isinstance(payload.get("foreshadowing"), list) else []):
        path = f"foreshadowing[{i}]"
        if not isinstance(raw, dict):
            continue
        setup, payoff = str(raw.get("setup_event") or ""), str(raw.get("payoff_event") or "")
        if setup not in events or payoff not in events:
            warnings.append(f"{path}：伏笔配对的事件 {setup!r} → {payoff!r} 不存在，已丢弃")
            continue
        if events[setup]["unit_id"] == events[payoff]["unit_id"]:
            warnings.append(f"{path}：埋设与兑现都在同一个单元，单元精读已覆盖，已丢弃")
            continue
        if (setup, payoff) in existing:
            warnings.append(f"{path}：这对伏笔已经在全书理解里，已丢弃")
            continue
        existing.add((setup, payoff))
        _, refs = units_and_refs([setup, payoff])
        pairs.append({"setup": {"event_id": setup, "unit_id": events[setup]["unit_id"]},
                      "payoff": {"event_id": payoff, "unit_id": events[payoff]["unit_id"]},
                      "status": STATUS_CANDIDATE, "evidence_refs": refs})

    resolved, still_open = [], list(base.unresolved_questions)
    for i, raw in enumerate(payload.get("resolved_questions") or []
                            if isinstance(payload.get("resolved_questions"), list) else []):
        path = f"resolved_questions[{i}]"
        if not isinstance(raw, dict):
            continue
        question = str(raw.get("question") or "").strip()
        evs = cited(raw, "events", path)
        if question not in still_open:
            warnings.append(f"{path}：question {question!r} 不是当前未决问题里的原话，已忽略")
            continue
        if not evs:
            warnings.append(f"{path}：{question!r} 的回答没有任何事件依据，未决问题保持未决")
            continue
        still_open.remove(question)
        _, refs = units_and_refs(evs)
        resolved.append({"question": question, "answer": str(raw.get("answer") or ""),
                         "events": evs, "evidence_refs": refs})

    report = {"contradictions": contradictions, "new_foreshadowing": len(pairs) - len(
        base.foreshadowing_map), "resolved_questions": resolved}
    return replace(base, contradictions=tuple(contradictions),
                   foreshadowing_map=tuple(pairs),
                   unresolved_questions=tuple(still_open)), report


def _rows(analyses) -> list[dict]:
    return [{"unit_id": a.unit_id, "unit_hash": a.unit_hash,
             "semantic_cache_key": a.semantic_cache_key} for a in analyses]


def reconcile(novel, *, provider, candidate_scope=None, policy: ReadingPolicy | None = None,
              force: bool = False, store=None) -> GlobalStoryMap:
    """跨单元校准。输出必须能回到单元证据。

    ``candidate_scope`` 限定参与校准的单元 ID；``None`` = 全部已读单元。
    还没有全书理解时先做一次 Global Reader。

    校准的输出会**替换它自己的输入**（``global.json`` 变成校准后的图），
    所以"做过没有"不能看缓存键，要看图上记着的单元分析指纹——
    同一批单元分析只校准一次。
    """
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    gateway = as_gateway(provider)
    wanted = set(candidate_scope) if candidate_scope else None
    for unit in ctx.manifest.units:
        if wanted is None or unit.unit_id in wanted:
            ctx.ensure_entry(unit, gateway, force=force)
    ctx.sync()
    analyses = [a for a in ctx.analyses() if wanted is None or a.unit_id in wanted]
    fingerprint = digest_fingerprint(_rows(analyses))

    base = ctx.ustore.load_global(ctx.version_id)
    reconciled = (base is not None
                  and base.provenance.get("analysis_type") == ANALYSIS_RECONCILIATION)
    if reconciled and not force and base.provenance.get("unit_fingerprint") == fingerprint:
        return base                             # 这一批单元分析已经校准过
    if base is None or reconciled:
        # 不能在已校准的图上再叠一次校准：取回**未校准**的全书理解（通常命中语义缓存）
        base = produce_global_map(ctx, gateway, force=force)
    return reconcile_global(ctx, gateway, base, candidate_scope=candidate_scope,
                            force=force, fingerprint=fingerprint)


def reconcile_global(ctx: UnderstandingContext, gateway: ModelGateway, base: GlobalStoryMap, *,
                     candidate_scope=None, force: bool = False,
                     fingerprint: str = "") -> GlobalStoryMap:
    analyses = [a for a in ctx.analyses()
                if candidate_scope is None or a.unit_id in set(candidate_scope)]
    events = steps.event_index(analyses)
    warnings: list[str] = []
    provenance = None
    payload: dict = {}
    key = ""
    if len({info["unit_id"] for info in events.values()}) < 2:
        # 只有一个单元有带证据的事件：没有跨单元可校准的内容，不调模型
        warnings.append("只有一个单元有带证据的事件，没有跨单元可校准的内容")
        ctx.ustore.write_json(
            ctx.ustore.version_dir(ctx.version_id) / "reconciliation.json",
            {"novel_version_id": ctx.version_id, "base_global_id": base.global_id,
             "contradictions": [], "new_foreshadowing": 0, "resolved_questions": [],
             "warnings": list(warnings)})
        # 全书理解没被改动：原图（含它的 provenance）原样保留，只追加一条告警
        return replace(base, warnings=tuple(dict.fromkeys(list(base.warnings) + warnings)))

    registry = EntityRegistry.from_dict(
        ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id)) or {})
    user = (steps.render_unit_digests(
        steps.unit_digests(ctx, registry, candidate_scope))
        + "\n\n## 当前的全书理解（待校准）\n"
        + json.dumps(_compact(base), ensure_ascii=False))
    prompt_hash = "sha256:" + sha256_hex(f"{RECONCILE_SYSTEM_PROMPT}\n---\n{user}")
    key = semantic_cache_key(
        analysis_type=ANALYSIS_RECONCILIATION,
        unit_hash=digest_fingerprint(_rows(analyses)),
        parser_version=ctx.structure.parser_version, prompt_hash=prompt_hash,
        model_id=gateway.model_id, generation_config=dict(gateway.generation_config or {}),
        context_dependency_hash=str(base.provenance.get("semantic_cache_key") or ""))
    cached = None if force else ctx.ustore.cache_get(ANALYSIS_RECONCILIATION, key)
    if cached is not None:
        payload = dict(cached.get("payload") or {})
        provenance = dict(cached.get("provenance") or {})
    else:
        reply = steps.call_with_repair(
            gateway, RECONCILE_SYSTEM_PROMPT, user, _check,
            max_repair_rounds=ctx.policy.max_repair_rounds)
        ctx.llm_calls += reply.rounds
        payload = reply.data
        warnings += list(reply.problems)
        provenance = make_provenance(
            ANALYSIS_RECONCILIATION, model_id=gateway.model_id,
            provider_id=gateway.provider_id, prompt_revision=RECONCILE_PROMPT_REVISION,
            prompt_sha256=prompt_hash,
            generation_config=dict(gateway.generation_config or {}),
            novel_version_id=ctx.version_id, created_at=utc_now_iso(),
            token_usage={"rounds": reply.rounds, "estimated": True})
        ctx.ustore.cache_put(ANALYSIS_RECONCILIATION, key, {
            "analysis_type": ANALYSIS_RECONCILIATION, "semantic_cache_key": key,
            "payload": payload, "provenance": provenance})
        ctx.ustore.write_json(ctx.ustore.raw_dir(ctx.version_id) / "reconciliation.json",
                              {"semantic_cache_key": key, "problems": list(reply.problems),
                               "raw": list(reply.raw)})

    story_map, report = apply_reconciliation(base, payload, events=events, warnings=warnings)
    story_map = replace(
        story_map,
        global_id=f"GLOBAL_{key[-12:]}",
        provenance={**provenance, "novel_version_id": ctx.version_id,
                    "base_global_id": base.global_id, "semantic_cache_key": key,
                    "unit_fingerprint": fingerprint})
    validation = validate_global_map(
        story_map, known_units=set(ctx.manifest.unit_ids),
        known_evidence_refs={r.evidence_ref_id for r in ctx.evidence_refs()},
        known_events={e: i["unit_id"] for e, i in events.items()},
        entity_types=registry.types(), novel_version_id=ctx.version_id)
    warnings += [f"校验未通过：{e}" for e in validation.errors]
    story_map = replace(story_map, warnings=tuple(dict.fromkeys(warnings)))

    ctx.ustore.save_global(story_map)
    ctx.ustore.write_json(
        ctx.ustore.version_dir(ctx.version_id) / "reconciliation.json",
        {"novel_version_id": ctx.version_id, "analysis_type": ANALYSIS_RECONCILIATION,
         "base_global_id": base.global_id, "provenance": dict(story_map.provenance),
         **report, "warnings": list(warnings)})
    ctx.index.set_artifact(
        ANALYSIS_RECONCILIATION, semantic_cache_key=key,
        context_dependency_hash=str(base.provenance.get("semantic_cache_key") or ""),
        depends_on=[a.unit_id for a in analyses])
    save_index(ctx.ustore, ctx.index)
    return story_map


def load_reconciliation(novel, *, policy: ReadingPolicy | None = None, store=None) -> dict | None:
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    return ctx.ustore.read_json(ctx.ustore.version_dir(ctx.version_id) / "reconciliation.json")
