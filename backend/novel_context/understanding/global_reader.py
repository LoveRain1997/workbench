# -*- coding: utf-8 -*-
"""Global Reader（P1-3）：全书理解，产出 :class:`GlobalStoryMap`。

**全书摘要不取代章节原文。** GlobalStoryMap 是导航层：每条跨单元结论都必须能指回
具体单元的 ``NarrativeUnitAnalysis`` 与原文 Span。为此这里有一条硬规矩——

> **模型不直接引用原文，只引用 ID**（单元 / 事件 / 实体）。
> 证据由程序从被引用的事件上取，模型没有机会"在全书理解阶段编一句原文"。

双路径（契约 ``strategy=auto`` 按模型**真实可用**的上下文自动选）：

- ``full_context``：单元摘要 + **全书原文**一起给模型。只有当模型档案声明了上下文、
  且估得的输入确实放得下时才选它；
- ``unit_rolling``：只给单元摘要；放不下就分窗口各读一段，再合并成一份。

上下文不足时**不硬塞**：显式要求 ``full_context`` 却放不下 → 抛
:class:`ContextBudgetExceeded`；``auto`` 则退回 ``unit_rolling`` 并告警。

伏笔配对（``foreshadowing_map``）与矛盾（``contradictions``）不是在这里产生的：
前者来自跨单元关系（:mod:`~novel_context.understanding.relations`），
后者来自全书校准（:mod:`~novel_context.understanding.reconciler`）。
"""

from __future__ import annotations

import json
from dataclasses import replace

from novel_context.positions import sha256_hex
from novel_context.source.version import utc_now_iso
from novel_context.understanding import steps
from novel_context.understanding.cache import digest_fingerprint, save_index, semantic_cache_key
from novel_context.understanding.model import ModelGateway, as_gateway
from novel_context.understanding.registry import EntityRegistry
from novel_context.understanding.schema import (
    ANALYSIS_GLOBAL_READING,
    ENTITY_CHARACTER,
    REL_FORESHADOWS,
    STATUS_CANDIDATE,
    GlobalStoryMap,
    Relation,
    make_provenance,
    validate_global_map,
)
from novel_context.understanding.service import ReadingPolicy, UnderstandingContext

GLOBAL_READER_PROMPT_REVISION = "global-reader-prompt-v1"
STRATEGY_FULL = "full_context"
STRATEGY_ROLLING = "unit_rolling"
STRATEGY_AUTO = "auto"
STRATEGIES = (STRATEGY_AUTO, STRATEGY_FULL, STRATEGY_ROLLING)

PLOT_STAGES = ("setup", "rising_action", "climax", "falling_action", "resolution", "other")
CHARACTER_ROLES = ("protagonist", "antagonist", "supporting", "minor")
# 一条结论最多挂多少条证据（防止整本书的证据都压到"主线"上）
MAX_EVIDENCE_PER_CONCLUSION = 12


class ContextBudgetExceeded(ValueError):
    """显式要求的策略在模型上下文里放不下。**不硬塞**——调用方要么换策略，要么换模型。"""


GLOBAL_SYSTEM_PROMPT = """\
你是「小说全书理解员」。你会拿到一部小说各单元已经读出的摘要（带 ID）。\
你的任务是把这些单元读成一个**整体**：故事前提、主要弧线、情节阶段、核心冲突、\
关键人物的走向、重要事件、关系变化、世界规则。

## 铁律
1. **这是一份导航图，不是剧情复述**。每一条结论都要能指回具体的单元或事件。
2. **只能引用给出的 ID**（单元 ``UNIT_*``、事件 ``EVT_*``、实体 ``NCHAR_/NLOC_/NPROP_``），\
不要编造，不要写原文引文。
3. 只写摘要里有依据的内容。单元没读出来的，不要补；拿不准的就放进未决问题。
4. 不要判断任何结论"已被核验"。

## 输出 JSON（只输出一个 JSON 对象）
{
  "premise": "一句话故事前提",
  "major_arcs": [
    {"id": "ARC_1", "name": "弧线名", "summary": "一句话", "unit_refs": ["UNIT_ACT_001"]}
  ],
  "plot_stages": [
    {"stage": "setup|rising_action|climax|falling_action|resolution|other",
     "summary": "一句话", "unit_refs": ["UNIT_ACT_001"]}
  ],
  "main_conflicts": [
    {"description": "冲突是什么", "participant_entity_ids": ["NCHAR_001"],
     "event_refs": ["EVT_001_001"]}
  ],
  "key_characters": [
    {"entity_id": "NCHAR_001", "role": "protagonist|antagonist|supporting|minor",
     "arc": "人物走向", "unit_refs": ["UNIT_ACT_001"]}
  ],
  "important_events": [{"event_id": "EVT_001_001", "description": "为什么重要"}],
  "relationship_overview": [
    {"source_entity_id": "NCHAR_001", "target_entity_id": "NCHAR_002",
     "relation": "关系", "changed_at": ["EVT_001_001"]}
  ],
  "world_rules": [{"rule": "规则", "event_refs": ["EVT_001_001"]}],
  "major_locations": [{"entity_id": "NLOC_001", "unit_refs": ["UNIT_ACT_001"]}],
  "important_objects": [{"entity_id": "NPROP_001", "unit_refs": ["UNIT_ACT_001"]}],
  "unresolved_questions": ["全书层面仍未回答的问题"],
  "unit_refs": ["UNIT_ACT_001", "UNIT_ACT_002"]
}
空的列表给 `[]`。`unit_refs` 列出这次读到的全部单元。
"""

MERGE_SYSTEM_PROMPT = """\
你是「小说全书理解员」。下面是把一部较长的小说**分段**各自读出的"部分全书理解"（JSON 数组）。\
请把它们合并成**一份**全书理解：

- 重复的弧线 / 阶段 / 人物 / 规则 / 地点 / 道具合并为一条，`unit_refs` 取并集；
- 两部分说法不一致时，保留有事件依据的那一方，另一方写进 `unresolved_questions`；
- **只能使用各部分里出现过的 ID**，不要新增任何 ID，不要写原文引文；
- 输出格式与每一部分相同：单个 JSON 对象，字段不变。
"""


# ---------------------------------------------------------------- 策略与提示词

def _full_text(ctx: UnderstandingContext) -> str:
    lines = ["## 全书原文（按单元分块；引用时用上面摘要里的 ID，不要引用原文）"]
    for unit in ctx.manifest.units:
        lines.append(f"=== 单元 {unit.unit_id}｜{unit.unit_type}｜{unit.title} ===")
        lines.append(unit.text(ctx.text))
    return "\n".join(lines)


def choose_strategy(ctx: UnderstandingContext, gateway: ModelGateway, strategy: str,
                    digests_user: str) -> str:
    """``auto`` 只在模型档案声明了上下文、且全书确实放得下时才选全文。"""
    if strategy not in STRATEGIES:
        raise ValueError(f"未知 strategy：{strategy!r}（可选 {' / '.join(STRATEGIES)}）")
    if strategy == STRATEGY_ROLLING:
        return STRATEGY_ROLLING
    budget = steps.budget_tokens(gateway, ctx.policy.context_budget_ratio)
    need = steps.estimate_tokens(GLOBAL_SYSTEM_PROMPT + digests_user + _full_text(ctx))
    if strategy == STRATEGY_FULL:
        if gateway.context_tokens is None:
            raise ContextBudgetExceeded(
                "模型档案没有声明上下文大小，无法确认全书放得下；"
                "请在档案里填写 context，或改用 strategy='unit_rolling'")
        if need > budget:
            raise ContextBudgetExceeded(
                f"full_context 需要约 {need} token，超出本次预算 {budget}；"
                "请改用 strategy='unit_rolling' 或换上下文更大的模型")
        return STRATEGY_FULL
    if gateway.context_tokens and need <= budget:
        return STRATEGY_FULL
    return STRATEGY_ROLLING


def _check_shape(data) -> list[str]:
    if not isinstance(data, dict):
        return ["输出不是一个 JSON 对象"]
    out = []
    if not str(data.get("premise") or "").strip():
        out.append("缺少 premise（一句话故事前提）")
    if not isinstance(data.get("unit_refs"), list) or not data.get("unit_refs"):
        out.append("unit_refs 必须是非空列表（这次读到的全部单元）")
    return out


def _read(ctx, gateway, system: str, user: str):
    reply = steps.call_with_repair(gateway, system, user, _check_shape,
                                   max_repair_rounds=ctx.policy.max_repair_rounds)
    ctx.llm_calls += reply.rounds
    return reply


def _read_rolling(ctx, gateway, digests: list[dict]):
    """只给单元摘要；放不下就分窗口。返回 ``(最终输出, 各窗口输出, 用过的提示词)``。"""
    budget = steps.budget_tokens(gateway, ctx.policy.context_budget_ratio)
    user = steps.render_unit_digests(digests)
    if steps.fits(GLOBAL_SYSTEM_PROMPT + user, budget):
        reply = _read(ctx, gateway, GLOBAL_SYSTEM_PROMPT, user)
        return reply, [], [(GLOBAL_SYSTEM_PROMPT, user)]

    reserve = steps.estimate_tokens(GLOBAL_SYSTEM_PROMPT) + 2000      # 给系统提示与修复留量
    windows = steps.windowed(digests, steps.render_unit_digests, max(1024, budget - reserve))
    partials, prompts = [], []
    for window in windows:
        prompt = steps.render_unit_digests(window)
        reply = _read(ctx, gateway, GLOBAL_SYSTEM_PROMPT, prompt)
        partials.append(reply.data)
        prompts.append((GLOBAL_SYSTEM_PROMPT, prompt))
    merge_prompt = ("## 各部分的全书理解（按全书顺序）\n"
                    + json.dumps(partials, ensure_ascii=False))
    reply = steps.call_with_repair(
        gateway, MERGE_SYSTEM_PROMPT, merge_prompt, _check_shape,
        max_repair_rounds=ctx.policy.max_repair_rounds)
    ctx.llm_calls += reply.rounds
    prompts.append((MERGE_SYSTEM_PROMPT, merge_prompt))
    return reply, partials, prompts


# ---------------------------------------------------------------- 绑定

def bind_global(payload: dict, *, ctx: UnderstandingContext, registry: EntityRegistry,
                analyses, strategy: str, semantic_key: str,
                warnings: list[str]) -> GlobalStoryMap:
    """把模型输出里的句柄换成可回溯的引用。

    **编造的 ID 一律剔除，被剔除的每一条结论都在 ``warnings`` 里写明原因**——
    没有单元 / 事件依据的结论同样不留，但绝不静默。
    """
    events = steps.event_index(analyses)
    entity_types = registry.types()
    units_of = {a.unit_id for a in analyses}
    all_units = set(ctx.manifest.unit_ids)
    payload = payload if isinstance(payload, dict) else {}
    cap = MAX_EVIDENCE_PER_CONCLUSION

    def drop(path: str, why: str) -> None:
        warnings.append(f"{path}：{why}，已剔除")

    def ids(raw: dict, key: str, known, path: str) -> list[str]:
        """取一个 ID 列表字段：只留存在且不重复的，不存在的逐个告警。"""
        out = []
        for x in (raw.get(key) if isinstance(raw.get(key), list) else []):
            if x in known:
                if x not in out:
                    out.append(x)
            else:
                warnings.append(f"{path}.{key}：{x!r} 不存在或没有原文证据，已剔除")
        return out

    def entity(raw_id, path: str) -> str:
        eid = registry.root_of(str(raw_id)) if raw_id else ""
        if eid and eid in entity_types:
            return eid
        warnings.append(f"{path}：实体 {raw_id!r} 不在注册表里，已剔除")
        return ""

    def evidence(units, evs) -> list[str]:
        refs = [r for e in evs for r in events[e]["evidence_refs"]]
        if not refs:                       # 只有单元引用：取这些单元里有证据的事件的出处
            refs = [r for a in analyses if a.unit_id in units
                    for e in a.events for r in e.evidence_refs]
        return list(dict.fromkeys(refs))[:cap]

    def first_unit(eid: str) -> str:
        for a in analyses:
            if any(eid in e.participant_entity_ids or eid in e.prop_entity_ids
                   or e.location_entity_id == eid for e in a.events):
                return a.unit_id
        return ""

    def rows(key: str) -> list[tuple[dict, str]]:
        raw = payload.get(key)
        if not isinstance(raw, list):
            return []
        return [(x, f"{key}[{i}]") for i, x in enumerate(raw) if isinstance(x, dict)]

    def text(raw: dict, key: str) -> str:
        return str(raw.get(key) or "").strip()

    arcs, stages, conflicts, characters = [], [], [], []
    events_out, relationships, rules, locations, objects = [], [], [], [], []

    for raw, path in rows("major_arcs"):
        units = ids(raw, "unit_refs", units_of, path)
        if not units:
            drop(path, "没有可回溯的单元")
            continue
        arcs.append({"id": text(raw, "id") or f"ARC_{len(arcs) + 1}", "name": text(raw, "name"),
                     "summary": text(raw, "summary"), "unit_refs": units,
                     "evidence_refs": evidence(units, [])})

    for raw, path in rows("plot_stages"):
        units = ids(raw, "unit_refs", units_of, path)
        if not units:
            drop(path, "没有可回溯的单元")
            continue
        stage = text(raw, "stage") or "other"
        if stage not in PLOT_STAGES:
            warnings.append(f"{path}：stage {stage!r} 不在词表内，已按 other 处理")
            stage = "other"
        stages.append({"stage": stage, "summary": text(raw, "summary"), "unit_refs": units,
                       "evidence_refs": evidence(units, [])})

    for raw, path in rows("main_conflicts"):
        evs = ids(raw, "event_refs", events, path)
        if not evs:
            drop(path, "冲突没有任何事件依据")
            continue
        who = [entity(x, f"{path}.participant_entity_ids")
               for x in (raw.get("participant_entity_ids") if
                         isinstance(raw.get("participant_entity_ids"), list) else [])]
        conflicts.append({"description": text(raw, "description"),
                          "participant_entity_ids": [x for x in who if x],
                          "unit_refs": ids(raw, "unit_refs", units_of, path),
                          "evidence_refs": evidence([], evs)})

    for raw, path in rows("key_characters"):
        eid = entity(raw.get("entity_id"), f"{path}.entity_id")
        units = ids(raw, "unit_refs", units_of, path)
        if not eid or not units:
            drop(path, "人物不在注册表里，或没有可回溯的单元")
            continue
        role = text(raw, "role") or "supporting"
        if role not in CHARACTER_ROLES:
            warnings.append(f"{path}：role {role!r} 不在词表内，已按 supporting 处理")
            role = "supporting"
        characters.append({"entity_id": eid, "role": role, "arc": text(raw, "arc"),
                           "unit_refs": units, "evidence_refs": evidence(units, [])})

    for raw, path in rows("important_events"):
        eid = text(raw, "event_id")
        if eid not in events:
            drop(path, f"事件 {eid!r} 不存在或没有原文证据")
            continue
        events_out.append({"event_id": eid, "unit_id": events[eid]["unit_id"],
                           "description": text(raw, "description"),
                           "evidence_refs": list(events[eid]["evidence_refs"])[:cap]})

    for raw, path in rows("relationship_overview"):
        src = entity(raw.get("source_entity_id"), f"{path}.source_entity_id")
        tgt = entity(raw.get("target_entity_id"), f"{path}.target_entity_id")
        if not src or not tgt:
            continue                      # entity() 已经写过原因
        if entity_types[tgt] != ENTITY_CHARACTER:
            drop(path, "关系的 target 必须是人物")
            continue
        evs = ids(raw, "event_refs", events, path)
        changed = ids(raw, "changed_at", events, path)
        # 关系变化的依据：event_refs 与 changed_at 里的事件都算（契约示例就是用 changed_at）
        basis = list(dict.fromkeys(evs + changed))
        if not basis:
            drop(path, "关系变化没有任何事件依据")
            continue
        relationships.append({"source_entity_id": src, "target_entity_id": tgt,
                              "relation": text(raw, "relation"), "changed_at": changed,
                              "unit_refs": ids(raw, "unit_refs", units_of, path),
                              "evidence_refs": evidence([], basis)})

    for raw, path in rows("world_rules"):
        evs = ids(raw, "event_refs", events, path)
        units = ids(raw, "unit_refs", units_of, path)
        if not evs and not units:
            drop(path, "规则没有任何单元 / 事件依据")
            continue
        rules.append({"rule": text(raw, "rule"), "unit_refs": units,
                      "evidence_refs": evidence(units, evs)})

    for key, bucket in (("major_locations", locations), ("important_objects", objects)):
        for raw, path in rows(key):
            eid = entity(raw.get("entity_id"), f"{path}.entity_id")
            units = ids(raw, "unit_refs", units_of, path)
            if not eid or not units:
                drop(path, "实体不在注册表里，或没有可回溯的单元")
                continue
            # first_unit_id 取全书里最早出现该实体的单元，不以模型列出的顺序为准
            bucket.append({"entity_id": eid, "first_unit_id": first_unit(eid) or units[0],
                           "unit_refs": units, "evidence_refs": evidence(units, [])})

    questions_raw = payload.get("unresolved_questions")
    questions = [str(q).strip() for q in questions_raw
                 if str(q).strip()] if isinstance(questions_raw, list) else []
    unit_refs = ids(payload, "unit_refs", units_of, "global")

    return GlobalStoryMap(
        global_id=f"GLOBAL_{semantic_key[-12:]}",
        novel_version_id=ctx.version_id, strategy=strategy,
        premise=str(payload.get("premise") or "").strip(),
        major_arcs=tuple(arcs), plot_stages=tuple(stages), main_conflicts=tuple(conflicts),
        key_characters=tuple(characters), important_events=tuple(events_out),
        relationship_overview=tuple(relationships), world_rules=tuple(rules),
        major_locations=tuple(locations), important_objects=tuple(objects),
        foreshadowing_map=_foreshadowing(ctx),
        unresolved_questions=tuple(questions),
        unit_refs=tuple(unit_refs),
        coverage={"units_total": len(all_units), "units_analyzed": len(analyses),
                  "units_missing": sorted(all_units - units_of),
                  "uncovered_chars": ctx.manifest.coverage(len(ctx.text))["uncovered_chars"]},
    )


def _foreshadowing(ctx: UnderstandingContext) -> tuple[dict, ...]:
    """跨单元关系里的伏笔 → 伏笔配对。关系还没算就留空，不编。"""
    data = ctx.ustore.read_json(ctx.ustore.relations_path(ctx.version_id)) or {}
    unit_of = {e.event_id: a.unit_id for a in ctx.analyses() for e in a.events}
    out = []
    for raw in data.get("relations") or []:
        rel = Relation.from_dict(raw)
        if rel.relation_type == REL_FORESHADOWS and rel.cross_unit:
            out.append({"setup": {"event_id": rel.source_entity_id,
                                  "unit_id": unit_of.get(rel.source_entity_id)},
                        "payoff": {"event_id": rel.target_entity_id,
                                   "unit_id": unit_of.get(rel.target_entity_id)},
                        "status": STATUS_CANDIDATE,
                        "evidence_refs": list(rel.evidence_refs)})
    return tuple(out)


# ---------------------------------------------------------------- 主流程

def produce_global_map(ctx: UnderstandingContext, gateway: ModelGateway, *, strategy: str = "auto",
                       force: bool = False) -> GlobalStoryMap:
    analyses = ctx.analyses()
    if not analyses:
        raise RuntimeError("还没有任何单元分析——先 read_units")
    registry = EntityRegistry.from_dict(
        ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id)) or {})
    digests = steps.unit_digests(ctx, registry)
    digests_user = steps.render_unit_digests(digests)
    chosen = choose_strategy(ctx, gateway, strategy, digests_user)
    warnings: list[str] = []
    if strategy == STRATEGY_AUTO and chosen == STRATEGY_ROLLING:
        warnings.append("全书在模型上下文里放不下（或模型未声明上下文），auto 已选 unit_rolling")

    user = digests_user + ("\n\n" + _full_text(ctx) if chosen == STRATEGY_FULL else "")
    dependency = digest_fingerprint(
        [{"unit_id": a.unit_id, "unit_hash": a.unit_hash,
          "semantic_cache_key": a.semantic_cache_key} for a in analyses])
    key = semantic_cache_key(
        analysis_type=ANALYSIS_GLOBAL_READING,
        unit_hash=ctx.novel.version.canonical_text_hash,      # 全书规范化正文的 sha256
        parser_version=ctx.structure.parser_version,
        prompt_hash="sha256:" + sha256_hex(f"{GLOBAL_SYSTEM_PROMPT}\n---\n{user}"),
        model_id=gateway.model_id, generation_config=dict(gateway.generation_config or {}),
        context_dependency_hash=dependency)

    cached = None if force else ctx.ustore.cache_get(ANALYSIS_GLOBAL_READING, key)
    if cached is not None:
        payload = dict(cached.get("payload") or {})
        provenance = dict(cached.get("provenance") or {})
        problems: list[str] = []
    else:
        if chosen == STRATEGY_FULL:
            reply = _read(ctx, gateway, GLOBAL_SYSTEM_PROMPT, user)
            partials, prompts = [], [(GLOBAL_SYSTEM_PROMPT, user)]
        else:
            reply, partials, prompts = _read_rolling(ctx, gateway, digests)
        payload, problems = reply.data, list(reply.problems)
        provenance = make_provenance(
            ANALYSIS_GLOBAL_READING, model_id=gateway.model_id, provider_id=gateway.provider_id,
            prompt_revision=GLOBAL_READER_PROMPT_REVISION,
            prompt_sha256="sha256:" + sha256_hex(
                "\n=====\n".join(f"{system}\n---\n{prompt}" for system, prompt in prompts)),
            generation_config=dict(gateway.generation_config or {}),
            novel_version_id=ctx.version_id, created_at=utc_now_iso(),
            token_usage={"rounds": reply.rounds, "estimated": True})
        provenance["calls"] = len(prompts)
        provenance["windows"] = len(partials)
        ctx.ustore.cache_put(ANALYSIS_GLOBAL_READING, key, {
            "analysis_type": ANALYSIS_GLOBAL_READING, "semantic_cache_key": key,
            "strategy": chosen, "payload": payload, "partials": partials,
            "provenance": provenance})
        ctx.ustore.write_json(ctx.ustore.raw_dir(ctx.version_id) / "global.json",
                              {"semantic_cache_key": key, "strategy": chosen,
                               "problems": problems, "raw": list(reply.raw),
                               "partials": partials})

    warnings += list(problems)
    story_map = bind_global(payload, ctx=ctx, registry=registry, analyses=analyses,
                            strategy=chosen, semantic_key=key, warnings=warnings)
    story_map = replace(story_map, provenance={
        **provenance, "novel_version_id": ctx.version_id,
        "context_dependency_hash": dependency,
        "semantic_cache_key": key})      # 全书校准要用它做依赖指纹
    report = validate_global_map(
        story_map, known_units=set(ctx.manifest.unit_ids),
        known_evidence_refs={r.evidence_ref_id for r in ctx.evidence_refs()},
        known_events={e: i["unit_id"] for e, i in steps.event_index(analyses).items()},
        entity_types=registry.types(), novel_version_id=ctx.version_id)
    warnings += [f"校验未通过：{e}" for e in report.errors]
    story_map = replace(story_map, warnings=tuple(dict.fromkeys(warnings)))

    ctx.ustore.save_global(story_map)
    ctx.index.set_artifact(ANALYSIS_GLOBAL_READING, semantic_cache_key=key,
                           context_dependency_hash=dependency,
                           depends_on=[a.unit_id for a in analyses], strategy=chosen)
    save_index(ctx.ustore, ctx.index)
    return story_map


def read_global(novel, *, provider, strategy: str = "auto", policy: ReadingPolicy | None = None,
                force: bool = False, store=None) -> GlobalStoryMap:
    """全书理解。``strategy=auto`` 按模型真实可用上下文自动选 full_context / unit_rolling。"""
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    gateway = as_gateway(provider)
    for unit in ctx.manifest.units:
        ctx.ensure_entry(unit, gateway, force=force)
    ctx.sync()
    return produce_global_map(ctx, gateway, strategy=strategy, force=force)


def load_global(novel, *, policy: ReadingPolicy | None = None,
                store=None) -> GlobalStoryMap | None:
    ctx = UnderstandingContext(novel, store=store, policy=policy)
    return ctx.ustore.load_global(ctx.version_id)
