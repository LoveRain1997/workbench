# -*- coding: utf-8 -*-
"""跨单元分析步骤（P1-3 ~ P1-6）共用的小工具。

这几个步骤（Global Reader / 跨单元关系 / 人物状态 / 全书校准）形态相同：
吃"各单元已读出的东西"，吐"带句柄的结论"，程序再把句柄换成证据。
共用的部分收在这里，免得每个步骤各写一遍、各走各样：

- :func:`call_with_repair`：带修复轮的模型调用（不静默）；
- :func:`budget_tokens`：这次调用最多能吃多少 token；
- :func:`event_index` / :func:`entity_table` / :func:`unit_digests`：把单元分析压成提示词里的表。

**这些步骤都不让模型直接引用原文。** 模型只引用事件 / 实体 / 单元的 ID；
证据由程序从被引用的事件上取——于是每条跨单元结论天然可回溯，
也不会出现"全书理解阶段编了一句原文"的情况。
"""

from __future__ import annotations

from dataclasses import dataclass

from novel_context.understanding.cache import estimate_tokens
from novel_context.understanding.model import ModelGateway
from novel_context.understanding.registry import EntityRegistry
from novel_context.understanding.schema import (
    ENTITY_CHARACTER,
    ENTITY_EVENT,
    ENTITY_LOCATION,
    ENTITY_PROP,
)

# 网关没有声明上下文大小时的保守假设（不假设大上下文，避免把提示词硬塞爆）
ASSUMED_CONTEXT_TOKENS = 32768
# 预留输出 + 安全余量：上下文里至少留这么大一块给模型写答案
OUTPUT_RESERVE_TOKENS = 4096

TYPE_LABELS = {
    ENTITY_CHARACTER: "人物", ENTITY_LOCATION: "地点", ENTITY_PROP: "道具",
    ENTITY_EVENT: "事件",
}


@dataclass(frozen=True)
class ModelReply:
    """一次（可能含修复轮的）模型调用留下的东西。"""
    data: dict                          # 最好那一轮的输出
    problems: tuple[str, ...]           # 修复轮之后仍存在的问题
    rounds: int                         # 实际调用次数
    raw: tuple[dict, ...]               # 每一轮的原始输出


def call_with_repair(gateway: ModelGateway, system: str, user: str, check, *,
                     max_repair_rounds: int = 0) -> ModelReply:
    """调模型；``check(data)`` 返回问题列表（空 = 通过）。有问题就带着问题清单再问。

    修复轮不一定更好——只有问题变少才采纳，否则保留上一轮的结果。
    所有轮次的原始输出都留着，交调用方落盘。
    """
    raw: list[dict] = []

    def ask(prompt: str):
        data = gateway(system, prompt)
        raw.append(data)
        return data, tuple(check(data) or ())

    best_data, best_problems = ask(user)
    rounds = 1
    while best_problems and rounds <= max_repair_rounds:
        data, problems = ask(user + repair_section(best_problems))
        rounds += 1
        if len(problems) < len(best_problems):
            best_data, best_problems = data, problems
        else:
            best_problems = best_problems + (
                "修复轮没有让输出变得更好，已保留上一轮的结果",)
            break
    return ModelReply(best_data, best_problems, rounds, tuple(raw))


def repair_section(problems) -> str:
    items = "\n".join(f"- {p}" for p in problems)
    return ("\n\n## 上一轮输出的问题（逐条修正后，重新输出**完整的** JSON）\n" + items +
            "\n\n拿不准、没有依据的条目请直接删除，不要编造 ID。")


def budget_tokens(gateway: ModelGateway, ratio: float) -> int:
    """这次调用的输入上限（token）：模型上下文 × 比例 − 输出余量。"""
    context = gateway.context_tokens or ASSUMED_CONTEXT_TOKENS
    return max(1024, int(context * ratio) - OUTPUT_RESERVE_TOKENS)


def provenance_of(reply: ModelReply, gateway: ModelGateway, *, analysis_type: str,
                  prompt_revision: str, prompt_hash: str, novel_version_id: str) -> dict:
    from novel_context.source.version import utc_now_iso
    from novel_context.understanding.schema import make_provenance

    return make_provenance(
        analysis_type, model_id=gateway.model_id, provider_id=gateway.provider_id,
        prompt_revision=prompt_revision, prompt_sha256=prompt_hash,
        generation_config=dict(gateway.generation_config or {}),
        novel_version_id=novel_version_id, created_at=utc_now_iso(),
        token_usage={"rounds": reply.rounds, "estimated": True})


# ---------------------------------------------------------------- 索引与摘要

def event_index(analyses) -> dict:
    """event_id → {unit_id, evidence_refs, order, description, participants, type}。"""
    out = {}
    for analysis in analyses:
        for e in analysis.events:
            if e.evidence_refs:                     # 没证据的事件不进跨单元步骤
                out[e.event_id] = {
                    "unit_id": analysis.unit_id, "evidence_refs": e.evidence_refs,
                    "order": e.narrative_order, "description": e.description,
                    "participants": e.participant_entity_ids, "type": e.event_type,
                    "location": e.location_entity_id, "props": e.prop_entity_ids,
                }
    return out


def name_of(registry: EntityRegistry, entity_id: str | None) -> str:
    """实体的显示名；已被合并的实体顺着 ``merged_into`` 找到保留方。"""
    if not entity_id:
        return ""
    entity = registry.get(registry.root_of(entity_id))
    return entity.display_name if entity else entity_id


def unit_digests(ctx, registry: EntityRegistry, unit_ids=None) -> list[dict]:
    """把单元分析压成给模型看的摘要。**只带有证据的结论。**"""
    wanted = set(unit_ids) if unit_ids else None
    out = []
    for unit in ctx.manifest.units:
        if wanted is not None and unit.unit_id not in wanted:
            continue
        analysis = ctx.ustore.load_unit(ctx.version_id, unit.unit_id)
        if analysis is None or analysis.unit_hash != unit.unit_hash:
            continue
        out.append({
            "unit_id": unit.unit_id, "unit_type": unit.unit_type, "title": unit.title,
            "overview": analysis.overview,
            "events": [{
                "event_id": e.event_id, "order": e.narrative_order, "type": e.event_type,
                "description": e.description,
                "participants": [name_of(registry, x) for x in e.participant_entity_ids],
                "location": name_of(registry, e.location_entity_id),
                "props": [name_of(registry, x) for x in e.prop_entity_ids],
                "story_time": (e.story_time.kind if e.story_time.value is None
                               else f"{e.story_time.kind}: {e.story_time.value}"),
            } for e in analysis.events if e.evidence_refs],
            "facts": [{"fact_id": f.fact_id, "description": f.description,
                       "basis_type": f.basis_type, "confidence": f.confidence}
                      for f in analysis.facts if f.evidence_refs],
            "states": [{"entity": name_of(registry, s.entity_id),
                        "knowledge": [f"{k.topic}={k.knowledge_state}" for k in s.knowledge],
                        "emotional_state": s.emotional_state,
                        "concealed": s.concealment.is_concealed}
                       for s in analysis.states if s.evidence_refs and s.knowledge],
            "foreshadowing_candidates": [x.get("description", "")
                                         for x in analysis.foreshadowing_candidates
                                         if x.get("evidence_refs")],
            "reveals": [x.get("description", "") for x in analysis.reveals
                        if x.get("evidence_refs")],
            "continuity_notes": list(analysis.continuity_notes),
            "open_questions": list(analysis.open_questions),
        })
    return out


def entity_table(registry: EntityRegistry, analyses=()) -> list[dict]:
    """注册表 → 提示词里的实体表（含每个实体被哪些单元的哪些事件 / 出场提到）。"""
    units_of: dict[str, list[str]] = {}
    for analysis in analyses:
        mentioned = [m.entity_id for m in analysis.mentions if m.entity_id]
        for e in analysis.events:
            mentioned += list(e.participant_entity_ids) + list(e.prop_entity_ids)
            if e.location_entity_id:
                mentioned.append(e.location_entity_id)
        for eid in dict.fromkeys(mentioned):
            bucket = units_of.setdefault(eid, [])
            if analysis.unit_id not in bucket:
                bucket.append(analysis.unit_id)
    rows = []
    for entity in registry.live():
        row = {"entity_id": entity.entity_id, "type": entity.entity_type,
               "name": entity.canonical_name, "aliases": list(entity.aliases),
               "units": units_of.get(entity.entity_id) or [entity.first_seen_unit_id],
               "evidence_refs": list(entity.evidence_refs)[:6]}
        summary = next((s.get("summary") for s in entity.summaries if s.get("summary")), "")
        if summary:
            row["summary"] = summary
        rows.append(row)
    return rows


def render_entity_table(rows: list[dict]) -> str:
    lines = ["## 实体表（ID 不可改写）"]
    for r in rows:
        bits = [f"{r['type']}"]
        if r.get("aliases"):
            bits.append("别名：" + "、".join(r["aliases"]))
        bits.append("出自单元：" + "、".join(r["units"]))
        if r.get("summary"):
            bits.append(r["summary"])
        lines.append(f"- {r['entity_id']} {r['name']}（{'｜'.join(bits)}）")
    return "\n".join(lines)


def render_unit_digests(digests: list[dict]) -> str:
    lines = ["## 单元摘要（只列有原文证据的结论；ID 不可改写）"]
    for d in digests:
        lines.append(f"### {d['unit_id']}｜{d['unit_type']}｜{d['title']}")
        lines.append(f"概要：{d['overview']}")
        for e in d["events"]:
            who = "、".join(e["participants"]) or "—"
            where = f"｜地点：{e['location']}" if e["location"] else ""
            props = f"｜道具：{'、'.join(e['props'])}" if e["props"] else ""
            lines.append(f"- 事件 {e['event_id']}（order {e['order']}｜{e['type']}｜"
                         f"时间：{e['story_time']}）{e['description']}｜人物：{who}{where}{props}")
        for f in d["facts"]:
            lines.append(f"- 事实 {f['fact_id']}（{f['basis_type']}｜{f['confidence']}）{f['description']}")
        for s in d["states"]:
            if s["knowledge"] or s["emotional_state"]:
                lines.append(f"- 状态 {s['entity']}：{'；'.join(s['knowledge'])}"
                             f"｜情绪：{s['emotional_state']}"
                             + ("｜有所隐瞒" if s["concealed"] else ""))
        for desc in d["foreshadowing_candidates"]:
            lines.append(f"- 伏笔候选：{desc}")
        for desc in d["reveals"]:
            lines.append(f"- 揭示：{desc}")
        for note in d["continuity_notes"]:
            lines.append(f"- 需核对：{note}")
        for q in d["open_questions"]:
            lines.append(f"- 未决问题：{q}")
        lines.append("")
    return "\n".join(lines)


def fits(text: str, budget: int) -> bool:
    return estimate_tokens(text) <= budget


def windowed(items: list, render, budget: int) -> list[list]:
    """把条目按"渲染后不超预算"切成若干窗口（保持顺序）。"""
    windows: list[list] = []
    for item in items:
        if windows and estimate_tokens(render(windows[-1] + [item])) <= budget:
            windows[-1].append(item)
        else:
            windows.append([item])
    return windows
