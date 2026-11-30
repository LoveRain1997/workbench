# -*- coding: utf-8 -*-
"""理解层服务门面（契约 Rev.1.1 §7）。

对外只暴露几个动词；它们都从 :class:`IndexedNovel`（P0 的原文层）出发，
**不各自去读 book.txt**——版本口径不分叉，证据才校验得了。

=================================  ==========================================================
接口                               职责
=================================  ==========================================================
:func:`read_unit`                  单元精读。语义缓存命中直接复用；证据按当前版本重新绑定
:func:`read_units`                 批量精读（只重建 / 同步一次注册表，比逐个调快得多）
:func:`rebind_evidence`            把语义分析重新绑定到当前版本的原文证据（不调模型）
:func:`resolve_entities`           实体消歧：程序重建 + 可选的模型合并轮
:func:`changed_units`              比较两版原文，返回需要重新分析的单元
:func:`dirty_scope`                传播脏标记：哪些关系 / 状态 / 单元需要重算
=================================  ==========================================================

**增量语义**（契约 §6，P1-7）：改一个单元，只有它的 ``unit_hash`` 变 →
只有它的语义缓存键变；别的单元的语义分析照样命中，只是把证据重新绑定一遍
（纯程序计算，0 次 LLM 调用）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from novel_context.service import IndexedNovel
from novel_context.source.store import NovelContextStore
from novel_context.understanding.binding import bind_unit_analysis, rebuild_registry
from novel_context.understanding.cache import (
    DEP_ANALYSIS,
    STATUS_MISSING,
    CacheIndex,
    load_index,
    save_index,
)
from novel_context.understanding.model import ModelGateway, as_gateway
from novel_context.understanding.registry import EntityRegistry
from novel_context.understanding.schema import (
    ANALYSIS_UNIT_READING,
    EvidenceRef,
    NarrativeUnitAnalysis,
    NovelEntity,
)
from novel_context.understanding.store import UnderstandingStore
from novel_context.understanding.unit_reader import (
    SemanticUnitAnalysis,
    read_unit_semantics,
    unit_semantic_cache_key,
)
from novel_context.understanding.units import (
    AnalysisUnit,
    UnitPolicy,
    UnitManifest,
    build_analysis_units,
)


@dataclass(frozen=True)
class ReadingPolicy:
    """理解层策略。``units`` 决定单元怎么切，其余是模型调用与预算策略。"""

    units: UnitPolicy = field(default_factory=UnitPolicy)
    # 输出不合 schema / 引用定位不出来时，最多让模型修几轮
    max_repair_rounds: int = 1
    # 提示词 + 输出最多占模型上下文的比例（Global Reader 的 auto 策略用）
    context_budget_ratio: float = 0.5

    def to_dict(self) -> dict:
        return {"units": self.units.to_dict(),
                "max_repair_rounds": self.max_repair_rounds,
                "context_budget_ratio": self.context_budget_ratio}


# ---------------------------------------------------------------- 上下文

class UnderstandingContext:
    """一次理解操作的上下文：原文 + 单元清单 + 语义缓存 + 注册表。

    必须有持久化存储——语义缓存是跨版本复用的前提，纯内存上下文没法证明
    "第二次运行 0 次 LLM 调用"。
    """

    def __init__(self, novel: IndexedNovel, *, store: NovelContextStore | None = None,
                 policy: ReadingPolicy | None = None):
        self.novel = novel
        self.store = store if store is not None else novel.store
        if self.store is None:
            raise ValueError(
                "理解层需要持久化存储：请用 index_novel(persist=True) 建立原文层，"
                "或显式传入 store")
        self.ustore = UnderstandingStore(self.store)
        self.policy = policy or ReadingPolicy()
        self.manifest: UnitManifest = self._load_manifest()
        self.index: CacheIndex = load_index(self.ustore, self.version_id)
        self.index.version_id = self.version_id
        self._entries: dict[str, SemanticUnitAnalysis | None] = {}
        self.llm_calls = 0

    # ---- 原文 / 单元 ----
    @property
    def version_id(self) -> str:
        return self.novel.version_id

    @property
    def text(self) -> str:
        return self.novel.canonical_text

    @property
    def structure(self):
        return self.novel.structure

    def unit(self, unit_id: str) -> AnalysisUnit | None:
        return self.manifest.unit_by_id(unit_id)

    def _load_manifest(self) -> UnitManifest:
        """单元清单是原文 + 结构 + 策略的纯函数；落盘的那份仍适用就复用，否则重建。"""
        fresh = build_analysis_units(self.structure, self.text,
                                     policy=self.policy.units)
        saved = self.ustore.load_manifest(self.version_id)
        if saved is not None and saved.fingerprint() == fresh.fingerprint():
            return saved
        self.ustore.save_manifest(fresh)
        return fresh

    # ---- 语义缓存 ----
    def entry_for(self, unit: AnalysisUnit,
                  gateway: ModelGateway | None = None) -> SemanticUnitAnalysis | None:
        """取单元的语义缓存条目（不调模型）。

        优先按**当前模型 / 提示词算出的键**直接查——这样在另一个版本里也能命中；
        没有网关时退回本版本的 ``cache_index``。
        """
        if unit.unit_id in self._entries:
            return self._entries[unit.unit_id]
        entry = None
        if gateway is not None:
            entry = self._cache_lookup(
                unit_semantic_cache_key(unit, self.text, structure=self.structure,
                                        gateway=gateway), unit)
        if entry is None:
            state = self.index.unit_state(unit.unit_id) or {}
            if state.get("unit_hash") == unit.unit_hash and state.get("semantic_cache_key"):
                entry = self._cache_lookup(state["semantic_cache_key"], unit)
        if entry is None:
            # 断点恢复兜底（验收基线·风险4）：index_state 异常丢失时，直接扫缓存目录
            # 按 (unit_hash, semantic_cache_key) 匹配恢复——缓存文件在就能复用，
            # 不因状态入口丢失而整批重烧 LLM。
            entry = self._recover_from_cache(unit, gateway)
        self._entries[unit.unit_id] = entry
        return entry

    def _recover_from_cache(self, unit: AnalysisUnit,
                            gateway: ModelGateway | None) -> SemanticUnitAnalysis | None:
        """扫单元缓存目录兜底恢复（只在 index 状态缺失时才走到，成本可忽略）。"""
        cand_key = None
        if gateway is not None:
            cand_key = unit_semantic_cache_key(unit, self.text, structure=self.structure,
                                               gateway=gateway)
        cache_dir = self.ustore.cache_dir(ANALYSIS_UNIT_READING)
        if not cache_dir.is_dir():
            return None
        for path in sorted(cache_dir.glob("*.json")):
            data = self.ustore.read_json(path)
            if not data or data.get("unit_hash") != unit.unit_hash:
                continue
            if cand_key is not None and data.get("semantic_cache_key") == cand_key:
                return SemanticUnitAnalysis.from_dict(data)
            if data.get("unit_id") == unit.unit_id and cand_key is None:
                return SemanticUnitAnalysis.from_dict(data)
        return None

    def _cache_lookup(self, key: str, unit: AnalysisUnit) -> SemanticUnitAnalysis | None:
        data = self.ustore.cache_get(ANALYSIS_UNIT_READING, key)
        if not data or data.get("semantic_cache_key") != key or data.get("unit_hash") != unit.unit_hash:
            return None                      # 键对不上或正文对不上：不算命中
        return SemanticUnitAnalysis.from_dict(data)

    def ensure_entry(self, unit: AnalysisUnit, gateway: ModelGateway | None, *,
                     force: bool = False) -> SemanticUnitAnalysis | None:
        """缓存命中就复用；未命中且有模型就精读。都没有返回 ``None``。"""
        entry = None if force else self.entry_for(unit, gateway)
        if entry is None:
            if gateway is None:
                return None
            outcome = read_unit_semantics(
                unit, self.text, structure=self.structure, gateway=gateway,
                source_version_id=self.version_id,
                max_repair_rounds=self.policy.max_repair_rounds)
            self.llm_calls += outcome.rounds
            self._cache_put(outcome, unit)
            entry = outcome.entry
        self._entries[unit.unit_id] = entry
        self.index.set_unit(unit.unit_id, unit_hash=unit.unit_hash,
                            semantic_cache_key=entry.semantic_cache_key)
        # 断点恢复（验收基线·风险4）：每单元完成即落盘恢复入口——
        # 异常中断不再丢 index_state，重跑可逐单元复用，不整批重烧。
        from novel_context.understanding.cache import save_index
        save_index(self.ustore, self.index)
        return entry

    def _cache_put(self, outcome, unit: AnalysisUnit) -> None:
        entry = outcome.entry
        self.ustore.cache_put(ANALYSIS_UNIT_READING, entry.semantic_cache_key, entry.to_dict())
        # 模型原始输出（含修复轮）单独留底，不混进分析产物
        self.ustore.write_json(
            self.ustore.raw_dir(self.version_id) / f"{unit.unit_id}.json",
            {"unit_id": unit.unit_id, "unit_hash": entry.unit_hash,
             "semantic_cache_key": entry.semantic_cache_key, "rounds": outcome.rounds,
             "problems": list(outcome.problems), "unresolved": list(outcome.unresolved),
             "raw": list(outcome.raw)})

    def entries(self) -> list[tuple[AnalysisUnit, SemanticUnitAnalysis]]:
        """已有语义缓存条目的单元，按单元顺序。"""
        out = []
        for unit in self.manifest.units:
            entry = self._entries.get(unit.unit_id)
            if entry is None and unit.unit_id not in self._entries:
                entry = self.entry_for(unit)
            if entry is not None:
                out.append((unit, entry))
        return out

    # ---- 注册表重建 + 绑定 ----
    def saved_merges(self) -> list[dict]:
        """上一轮已应用的模型合并请求（entities.json 里留着，重建之后要重放）。"""
        data = self.ustore.read_json(self.ustore.entities_path(self.version_id)) or {}
        return [dict(m) for m in (data.get("applied_merges") or [])]

    def sync(self) -> EntityRegistry:
        """从所有已有条目**整体重建**注册表，再把每个单元绑定到当前版本。

        全程不调模型。任何一个单元新增 / 变更都可能让后面的实体 ID 平移，
        所以绑定是对**全部**已有条目重做的——这正是"语义缓存不失效、绑定重算"。
        """
        pairs = self.entries()
        previous = self.ustore.read_json(self.ustore.entities_path(self.version_id)) or {}
        registry = rebuild_registry(pairs, applied_merges=previous.get("applied_merges") or ())
        # 拆分提案只登记不执行，但必须跨重建保留——否则下一次 sync 就悄悄没了
        registry.split_proposals = [dict(p) for p in (previous.get("split_proposals") or [])]
        registry.clear_attachments()

        evidence_refs: list[dict] = []
        bound_ids: set[str] = set()
        spans_dir = self.store.version_dir(self.version_id) / "spans"
        for unit, entry in pairs:
            result = bind_unit_analysis(
                entry, unit=unit, structure=self.structure, text=self.text,
                source_version_id=self.version_id, registry=registry)
            self.ustore.save_unit(result.analysis)
            for span in result.spans:
                if not (spans_dir / f"{span.span_id}.json").is_file():
                    self.store.save_span(self.version_id, span)
            evidence_refs.extend(e.to_dict() for e in result.analysis.evidence_refs)
            bound_ids.add(unit.unit_id)

        for unit in self.manifest.units:
            if unit.unit_id not in bound_ids:
                self.index.units[unit.unit_id] = {
                    "unit_hash": unit.unit_hash, "semantic_cache_key": None,
                    DEP_ANALYSIS: [], "status": STATUS_MISSING,
                    "updated_at": self.index.updated_at,
                }

        payload = {"novel_version_id": self.version_id, **registry.to_dict()}
        if "entity_resolution" in previous:        # 模型消歧轮的留底，随注册表一起延续
            payload["entity_resolution"] = previous["entity_resolution"]
        self.ustore.write_json(self.ustore.entities_path(self.version_id), payload)
        self.ustore.write_json(
            self.ustore.evidence_refs_path(self.version_id),
            {"novel_version_id": self.version_id, "analysis_type": ANALYSIS_UNIT_READING,
             "verification_status": "pending", "evidence_refs": evidence_refs})
        save_index(self.ustore, self.index)
        return registry

    # ---- 读取已落盘的产物 ----
    def analyses(self) -> list[NarrativeUnitAnalysis]:
        out = []
        for unit in self.manifest.units:
            analysis = self.ustore.load_unit(self.version_id, unit.unit_id)
            if analysis is not None and analysis.unit_hash == unit.unit_hash:
                out.append(analysis)
        return out

    def evidence_refs(self) -> list[EvidenceRef]:
        data = self.ustore.read_json(self.ustore.evidence_refs_path(self.version_id)) or {}
        return [EvidenceRef.from_dict(e) for e in (data.get("evidence_refs") or [])]


# ---------------------------------------------------------------- 服务接口

def _context(novel, store, policy) -> UnderstandingContext:
    return UnderstandingContext(novel, store=store, policy=policy)


def read_unit(novel: IndexedNovel, unit_id: str, *, provider, policy=None, force=False,
              store: NovelContextStore | None = None) -> NarrativeUnitAnalysis:
    """单元精读。语义缓存命中直接复用；原文绑定按当前版本重新生成。"""
    ctx = _context(novel, store, policy)
    unit = ctx.unit(unit_id)
    if unit is None:
        raise KeyError(f"版本 {novel.version_id[:12]}… 里没有单元 {unit_id!r}")
    gateway = as_gateway(provider) if provider is not None else None
    if ctx.ensure_entry(unit, gateway, force=force) is None:
        raise RuntimeError(f"单元 {unit_id} 的语义缓存未命中，且没有提供可用的模型")
    ctx.sync()
    return ctx.ustore.load_unit(ctx.version_id, unit_id)


def read_units(novel: IndexedNovel, *, provider, unit_ids=None, policy=None, force=False,
               store: NovelContextStore | None = None) -> list[NarrativeUnitAnalysis]:
    """批量精读。只重建 / 同步一次注册表。

    ``unit_ids=None`` 读全部单元；给了 ``provider`` 才会调模型——不给时只复用语义缓存，
    读不到的单元不出现在结果里（用于"看看已经理解了多少"）。
    """
    ctx = _context(novel, store, policy)
    gateway = as_gateway(provider) if provider is not None else None
    wanted = set(unit_ids) if unit_ids else None
    for unit in ctx.manifest.units:
        if wanted is not None and unit.unit_id not in wanted:
            continue
        ctx.ensure_entry(unit, gateway, force=force)
    ctx.sync()
    out = []
    for unit in ctx.manifest.units:
        if wanted is not None and unit.unit_id not in wanted:
            continue
        analysis = ctx.ustore.load_unit(ctx.version_id, unit.unit_id)
        if analysis is not None and analysis.unit_hash == unit.unit_hash:
            out.append(analysis)
    return out


def rebind_evidence(novel: IndexedNovel, unit_id: str, analysis=None, *, policy=None,
                    store: NovelContextStore | None = None) -> NarrativeUnitAnalysis:
    """把复用的语义分析重新绑定到当前版本的原文证据（不调模型）。

    ``analysis`` 可以是语义缓存条目，也可以是旧版本里已绑定的单元分析
    （凭它记下的 ``semantic_cache_key`` 去缓存里取条目）。缓存里没有就明确报错——
    已绑定的分析是有损的，还原不出实体句柄，**不猜**。
    """
    ctx = _context(novel, store, policy)
    unit = ctx.unit(unit_id)
    if unit is None:
        raise KeyError(f"版本 {novel.version_id[:12]}… 里没有单元 {unit_id!r}")
    entry = None
    if isinstance(analysis, SemanticUnitAnalysis):
        if analysis.unit_hash != unit.unit_hash:
            raise ValueError("语义分析与当前单元正文不一致（unit_hash 不同），不能绑定")
        entry = analysis
    else:
        key = getattr(analysis, "semantic_cache_key", "") or None
        if key:
            entry = ctx._cache_lookup(key, unit)
        if entry is None:
            entry = ctx.entry_for(unit)
    if entry is None:
        raise LookupError(
            f"单元 {unit_id} 的语义缓存不存在：原文可能已变，需要重新精读（read_unit）")
    ctx._entries[unit_id] = entry
    ctx.index.set_unit(unit_id, unit_hash=unit.unit_hash,
                       semantic_cache_key=entry.semantic_cache_key)
    ctx.sync()
    return ctx.ustore.load_unit(ctx.version_id, unit_id)


def resolve_entities(novel: IndexedNovel, *, provider=None, unit_ids=None, policy=None,
                     force=False, store: NovelContextStore | None = None) -> list[NovelEntity]:
    """实体消歧：先从各单元声明重建注册表（纯程序），再按需做一轮模型合并。

    模型那一轮只是**提议**合并：请求先经 :func:`validate_merge_request` 校验，
    通过的才应用；拆分只登记提案，首版不自动执行。
    返回**未被合并掉**的实体（合并进别人的仍留在注册表里，带 ``merged_into``）。
    """
    ctx = _context(novel, store, policy)
    gateway = as_gateway(provider) if provider is not None else None
    wanted = set(unit_ids) if unit_ids else None
    for unit in ctx.manifest.units:
        if wanted is None or unit.unit_id in wanted:
            ctx.ensure_entry(unit, gateway, force=force)
    ctx.sync()
    if gateway is not None:
        from novel_context.understanding.relations import model_merge_round

        model_merge_round(ctx, gateway, force=force)
    data = ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id)) or {}
    registry = EntityRegistry.from_dict(data)
    return registry.live()


# ---------------------------------------------------------------- 增量

def changed_units(old_novel: IndexedNovel, new_novel: IndexedNovel, *, policy=None,
                  store_old: NovelContextStore | None = None,
                  store_new: NovelContextStore | None = None) -> list[str]:
    """比较两版原文，返回**新版本里**正文发生变化的单元 ID（按单元顺序）。

    判据是 ``unit_hash``（对去首尾空白的单元正文取的指纹），与位置无关：
    只在前面插入一章，后面单元只是平移，不算变化。
    """
    old_ctx = _context(old_novel, store_old, policy)
    new_ctx = _context(new_novel, store_new, policy)
    old_hashes = {u.unit_hash for u in old_ctx.manifest.units}
    return [u.unit_id for u in new_ctx.manifest.units if u.unit_hash not in old_hashes]


def _units_of(ids) -> set[str]:
    return {x for x in (ids or ()) if x}


def dirty_scope(relations, states, changed_ids) -> dict:
    """传播脏标记（契约 §6.4）。

    改动一个单元，真实受影响的是：它自己的单元理解、依赖它的关系候选、
    受影响的人物状态，以及涉及这些关系的全书校准结果。
    **与它有关系的其他单元不需要重跑 Unit Reader**——它们的语义缓存没失效，
    列在 ``affected_units`` 里只表示跨单元关系要重算。
    """
    changed = _units_of(changed_ids)
    dirty_relations = [r.relation_id for r in relations
                       if changed & _units_of(getattr(r, "dependency_unit_ids", ()))]
    dirty_states = [s.state_id for s in states
                    if changed & _units_of(getattr(s, "dependency_unit_ids", ()))]
    affected: set[str] = set()
    for r in relations:
        if r.relation_id in dirty_relations:
            affected |= _units_of(getattr(r, "dependency_unit_ids", ()))
    return {
        "changed_units": sorted(changed),
        "dirty_relations": dirty_relations,
        "dirty_states": dirty_states,
        "affected_units": sorted(affected - changed),
        "global_reconciliation": bool(changed),
    }


# ---------------------------------------------------------------- 编排

#: ``understand()`` 的全部步骤，按执行顺序
UNDERSTAND_STEPS = ("units", "entities", "relations", "states", "global", "reconcile")


def understand(novel: IndexedNovel, *, provider, steps=None, strategy: str = "auto",
               policy: ReadingPolicy | None = None, force: bool = False,
               store: NovelContextStore | None = None) -> dict:
    """把一部小说读成完整理解：单元 → 实体消歧 → 跨单元关系 → 人物状态 → 全书 → 校准。

    返回一份摘要：每一步产出了多少、留了多少条告警、**一共调了多少次模型**。
    每一步各自走语义缓存——重跑时原文没变的部分是 0 次调用；
    改了一个单元，只有那个单元、以及依赖"单元分析集合"的跨单元步骤会重算。

    ``steps`` 缺省跑全部；只想看单元就给 ``["units"]``。
    """
    from dataclasses import replace as _replace

    from novel_context.understanding.global_reader import read_global
    from novel_context.understanding.reconciler import reconcile
    from novel_context.understanding.relations import build_relations, load_relations
    from novel_context.understanding.states import extract_states

    wanted = tuple(steps) if steps else UNDERSTAND_STEPS
    unknown = [s for s in wanted if s not in UNDERSTAND_STEPS]
    if unknown:
        raise ValueError(f"未知步骤 {unknown}（可选 {' / '.join(UNDERSTAND_STEPS)}）")

    gateway = as_gateway(provider)
    counter = {"calls": 0}
    base_caller = gateway.caller

    def counting(system: str, user: str):
        counter["calls"] += 1
        return base_caller(system, user)

    gateway = _replace(gateway, caller=counting)
    common = {"policy": policy, "store": store}
    report: dict = {"version_id": novel.version_id, "display_id": novel.version.display_id,
                    "char_count": len(novel.canonical_text), "steps": {}}

    def note(step: str, **fields) -> None:
        report["steps"][step] = fields

    analyses = []
    if "units" in wanted:
        analyses = read_units(novel, provider=gateway, force=force, **common)
        registry = load_registry(novel, **common)
        note("units", analyzed=len(analyses),
             missing=[u.unit_id for u in load_manifest(novel, **common).units
                      if u.unit_id not in {a.unit_id for a in analyses}],
             events=sum(len(a.events) for a in analyses),
             facts=sum(len(a.facts) for a in analyses),
             evidence_refs=len(load_evidence_refs(novel, **common)),
             entities=len(registry.live()) if registry else 0,
             warnings=sum(len(a.warnings) for a in analyses))
    if "entities" in wanted:
        live = resolve_entities(novel, provider=gateway, force=force, **common)
        data = store_read(novel, **common)
        note("entities", live=len(live),
             merged=len([e for e in (load_registry(novel, **common).entities.values())
                         if e.resolution_status == "merged"]),
             split_proposals=len((data or {}).get("split_proposals") or []),
             alias_conflicts=len((data or {}).get("conflicts") or []))
    if "relations" in wanted:
        relations = build_relations(novel, provider=gateway, force=force, **common)
        note("relations", cross_unit=len(relations),
             by_type={t: sum(1 for r in relations if r.relation_type == t)
                      for t in sorted({r.relation_type for r in relations})},
             cached_reload=len(load_relations(novel, **common)))
    if "states" in wanted:
        states = extract_states(novel, provider=gateway, force=force, **common)
        note("states", total=len(states),
             cross_unit=sum(1 for s in states if s.origin == "state_extraction"))
    if "global" in wanted:
        story_map = read_global(novel, provider=gateway, strategy=strategy, force=force, **common)
        report["global_id"] = story_map.global_id
        note("global", strategy=story_map.strategy, arcs=len(story_map.major_arcs),
             stages=len(story_map.plot_stages), conflicts=len(story_map.main_conflicts),
             key_characters=len(story_map.key_characters),
             important_events=len(story_map.important_events),
             coverage=dict(story_map.coverage), warnings=len(story_map.warnings))
    if "reconcile" in wanted:
        reconciled = reconcile(novel, provider=gateway, force=force, **common)
        note("reconcile", contradictions=len(reconciled.contradictions),
             foreshadowing=len(reconciled.foreshadowing_map),
             unresolved_questions=len(reconciled.unresolved_questions),
             warnings=len(reconciled.warnings))
    report["llm_calls"] = counter["calls"]
    return report


def store_read(novel: IndexedNovel, *, policy=None, store=None) -> dict | None:
    """读取本版本 ``entities.json`` 的原始内容（编排摘要用）。"""
    ctx = _context(novel, store, policy)
    return ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id))


# ---------------------------------------------------------------- 读取已落盘产物

def load_manifest(novel: IndexedNovel, *, policy=None,
                  store: NovelContextStore | None = None) -> UnitManifest:
    return _context(novel, store, policy).manifest


def load_analyses(novel: IndexedNovel, *, policy=None,
                  store: NovelContextStore | None = None) -> list[NarrativeUnitAnalysis]:
    return _context(novel, store, policy).analyses()


def load_registry(novel: IndexedNovel, *, store: NovelContextStore | None = None,
                  policy=None) -> EntityRegistry | None:
    ctx = _context(novel, store, policy)
    data = ctx.ustore.read_json(ctx.ustore.entities_path(ctx.version_id))
    return EntityRegistry.from_dict(data) if data else None


def load_evidence_refs(novel: IndexedNovel, *, policy=None,
                       store: NovelContextStore | None = None) -> list[EvidenceRef]:
    return _context(novel, store, policy).evidence_refs()


def load_cache_index(novel: IndexedNovel, *, policy=None,
                     store: NovelContextStore | None = None) -> CacheIndex:
    ctx = _context(novel, store, policy)
    return load_index(ctx.ustore, ctx.version_id)
