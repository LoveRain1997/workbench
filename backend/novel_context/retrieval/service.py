# -*- coding: utf-8 -*-
"""EvidenceRetrievalService（P3）：检索统一入口（接口隔离，Pipeline 只认它）。

``retrieve(query_spec, *, embedding_caller=None)`` → ``RetrievalResult``：
BM25 + Entity（+ Dense 可选）三通道 → RRF 融合 → Reranker（默认 identity，
不伪造重排）→ top_k 命中（带 chunk 区间，可直接落 Span）。

通道缺席如实标注：``result.channels["dense"] = "NOT_AVAILABLE"``。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from novel_context.retrieval.channels import (
    DENSE_NOT_AVAILABLE,
    Hit,
    dense_search,
    entity_search,
    rrf_fuse,
)
from novel_context.retrieval.index_builder import RetrievalIndex


@dataclass
class RetrievalResult:
    version_id: str = ""
    query: str = ""
    hits: list[Hit] = field(default_factory=list)
    channels: dict = field(default_factory=dict)   # 各通道状态/命中数
    reranked: bool = False

    def to_dict(self) -> dict:
        return {"version_id": self.version_id, "query": self.query,
                "channels": self.channels, "reranked": self.reranked,
                "hits": [h.to_dict() for h in self.hits]}


class EvidenceRetrievalService:
    """检索服务：持有已构建索引；换向量库只换本类实现，不动 Pipeline。"""

    def __init__(self, index: RetrievalIndex, *, reranker=None):
        self.index = index
        self.reranker = reranker      # 可插拔：None = identity（不重排，如实标注）

    def retrieve(self, query_spec, *, embedding_caller=None) -> RetrievalResult:
        if self.index.stale_reason:
            # 版本绑定（P3 验收基线·风险2）：过期索引拒绝检索——不静默当最新用
            raise RuntimeError(
                f"RETRIEVAL_INDEX_STALE: 检索索引已过期（{self.index.stale_reason}）"
                "——重新 build_index 后再检索，禁止拿旧索引冒充最新版本")
        qs = query_spec
        lexical = self.index.bm25.search(qs.keywords, top_k=max(qs.top_k * 2, 12)) \
            if (self.index.bm25 and qs.keywords) else []
        entity = entity_search(self.index, qs.entity_ids, top_k=max(qs.top_k * 2, 12))
        dense = dense_search(self.index, qs, embedding_caller,
                             top_k=max(qs.top_k * 2, 12)) if qs.use_dense else None
        fused = rrf_fuse({"lexical": lexical, "entity": entity, "dense": dense},
                         k=qs.rrf_k, top_k=qs.top_k)
        hits: list[Hit] = []
        for cid, (score, sources) in fused:
            meta = self.index.chunk_by_id.get(cid)
            if meta is None:
                continue
            hits.append(Hit(chunk_id=cid, node_id=meta["node_id"],
                            start_offset=meta["start_offset"],
                            end_offset=meta["end_offset"],
                            text=self.index.chunk_text.get(cid, ""),
                            sources=sources, rrf_score=score))
        reranked = False
        if self.reranker is not None and hits:
            hits = self.reranker(hits, query_spec=qs)
            reranked = True
        for i, h in enumerate(hits, start=1):
            h.rank = i
        channels = {"lexical": len(lexical), "entity": len(entity),
                    "dense": (DENSE_NOT_AVAILABLE if dense == DENSE_NOT_AVAILABLE
                              else (len(dense) if dense else 0))}
        return RetrievalResult(version_id=self.index.version_id, query=qs.query,
                               hits=hits, channels=channels, reranked=reranked)
