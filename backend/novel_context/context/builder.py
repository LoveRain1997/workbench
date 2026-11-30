# -*- coding: utf-8 -*-
"""build_context（P4）：统一入口——产出与 runner._context_json 同形状的数据块。

mode=full：``{"全本小说": …截断后全文, "运行参数": …, "上游数据": …}``（旧行为形状）。
mode=retrieve：``{"小说上下文": {"说明": …, "片段": [{"位置": "第X章·CHUNK_00012",
    "原文": …}]}, …}``——检索片段代替全本；片段装不进预算 → ``insufficient=True``
    （调用方据此进 insufficient_context，不硬塞）。
"""
from __future__ import annotations

from novel_context.context.budget import (
    CHARS_PER_TOKEN,
    NOVEL_SHARE,
    estimate_tokens,
    head_tail_trim,
)
from novel_context.context.manifest import ContextManifest
from novel_context.context.policies import ContextPolicy


def build_context(task_ref: dict, *, novel, upstream: dict,
                  policy: ContextPolicy, budget_chars: int = 0,
                  authority: dict | None = None,
                  retrieval_service=None) -> "ContextPackage":
    """构建上下文包。``novel`` 为 None 时上游/参数照常、小说块缺失如实告警。"""
    stage = str(task_ref.get("stage") or "")
    unit_key = str(task_ref.get("unit_key") or "")
    mf = ContextManifest(stage=stage, unit_key=unit_key,
                         source_version_id=getattr(novel, "version_id", "") if novel else "")
    if novel is not None:
        mf.source_text_hash = novel.version.canonical_text_hash
    # 预算可解释（验收基线·风险3）：basis 写明换算策略——0.9×0.6 是估算，非精确 tokenizer
    if budget_chars:
        mf.budget_chars = budget_chars
        mf.budget_basis = "调用方显式指定 budget_chars"
    elif policy.budget_tokens:
        mf.budget_chars = int(policy.budget_tokens * CHARS_PER_TOKEN * NOVEL_SHARE)
        mf.budget_basis = (f"policy.budget_tokens({policy.budget_tokens}) × "
                           f"CHARS_PER_TOKEN({CHARS_PER_TOKEN}) × NOVEL_SHARE({NOVEL_SHARE})"
                           "——估算策略，非精确 tokenizer")
    mf.query = str(task_ref.get("query") or "")
    # 上游指纹（验收基线·风险4 轻量版）：上游内容变化 → 上下文失效可判定
    import hashlib
    _up = upstream or {}
    mf.upstream_keys = sorted(_up.keys())
    if _up:
        blob = "\n".join(json_block(v) for _, v in sorted(_up.items()))
        mf.upstream_fingerprint = "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    data: dict = {}
    if authority:
        data["运行参数"] = {"params": authority}

    # ---- 小说块 ----
    if novel is None:
        mf.warnings.append("novel 未提供——上下文不含小说内容（如实标注，不伪造）")
    elif policy.mode == "retrieve":
        frags, insufficient = _retrieve_fragments(task_ref, novel, policy, budget_chars,
                                                  retrieval_service, mf)
        data["小说上下文"] = {
            "说明": "检索增强上下文：与本次任务相关的原文片段（完整原文不在提示词内）",
            "片段": frags,
        }
        mf.insufficient = insufficient
        if insufficient:
            mf.warnings.append("检索片段超出预算——insufficient_context（不硬塞）")
    else:
        book = novel.canonical_text
        trimmed = len(book) > mf.budget_chars > 0
        if trimmed:
            book = head_tail_trim(book, mf.budget_chars)
            mf.trimmed = True
        data["全本小说"] = book
        mf.novel_chars = len(book)

    # ---- 上游数据 ----
    injected = {sid: upstream[sid] for sid in (task_ref.get("context_from") or [])
                if sid in (upstream or {})}
    if injected:
        data["上游数据"] = injected
        mf.upstream_keys = list(injected.keys())

    mf.total_chars = sum(len(json_block(v)) for v in data.values())
    mf.total_tokens_est = estimate_tokens("".join(json_block(v) for v in data.values()))
    return ContextPackage(data=data, manifest=mf.to_dict(),
                          insufficient=mf.insufficient, warnings=list(mf.warnings))


def json_block(v) -> str:
    import json
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(v)


class ContextPackage:
    def __init__(self, data: dict, manifest: dict, insufficient: bool, warnings: list):
        self.data = data
        self.manifest = manifest
        self.insufficient = insufficient
        self.warnings = warnings

    def to_json(self) -> str:
        import json
        return json.dumps(self.data, ensure_ascii=False)


def _retrieve_fragments(task_ref, novel, policy: ContextPolicy, budget_chars: int,
                        retrieval_service, mf: ContextManifest):
    """检索片段：Budget 内装多少算多少；装不下 → insufficient。"""
    from novel_context.retrieval import EvidenceRetrievalService, build_index, plan_query

    if retrieval_service is None:
        from novel_context.retrieval.index_builder import load_index
        idx = load_index(novel)
        if idx is None or idx.stale_reason:
            # 版本绑定（P4 验收基线·风险2）：过期/缺失索引重建，不用旧索引冒充最新
            if idx is not None:
                mf.warnings.append(f"检索索引过期已重建（{idx.stale_reason}）")
            idx = build_index(novel, ustore=None)
            novel.store.save_retrieval_index(novel.version_id, idx.to_dict())
        retrieval_service = EvidenceRetrievalService(idx)
    query = " ".join([str(task_ref.get("query") or "")] + list(policy.extra_keywords))
    qs = plan_query(query, entity_ids=policy.entity_ids, top_k=max(policy.top_k, 8))
    result = retrieval_service.retrieve(qs)
    mf.mode = "retrieve"
    mf.channels = dict(result.channels)
    mf.warnings.append(f"检索通道: {result.channels}")

    frags: list[dict] = []
    used = 0
    discarded = 0
    for h in result.hits:
        frag_chars = len(h.text) + 40
        if budget_chars and used + frag_chars > budget_chars:
            discarded += 1              # 装不下就不装——不用截碎片段硬塞
            continue
        frags.append({"位置": f"{_node_title(novel, h.node_id)}·{h.chunk_id}",
                      "原文": h.text})
        used += frag_chars
        mf.fragments.append({"chunk_id": h.chunk_id, "node_id": h.node_id,
                             "start_offset": h.start_offset, "end_offset": h.end_offset,
                             "chars": len(h.text), "sources": h.sources,
                             "rrf_score": h.rrf_score})
    mf.discarded_fragments = discarded
    if not frags:
        return [], True                 # 一条都装不下/没命中 → insufficient
    return frags, False


def _node_title(novel, node_id: str) -> str:
    node = novel.structure.node_by_id(node_id)
    return (node.title if node is not None and getattr(node, "title", "") else node_id or "?")
