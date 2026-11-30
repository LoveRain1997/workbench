# -*- coding: utf-8 -*-
"""检索通道（P3）：BM25 词法 / Entity 实体 / Dense 向量（诚实缺席）。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class Hit:
    """单条检索命中。``sources`` 记录命它的是哪些通道（RRF 融合依据）。"""
    chunk_id: str
    node_id: str
    start_offset: int
    end_offset: int
    text: str
    sources: dict = field(default_factory=dict)   # channel -> 原始得分
    rrf_score: float = 0.0
    rank: int = 0

    def to_dict(self) -> dict:
        return {"chunk_id": self.chunk_id, "node_id": self.node_id,
                "start_offset": self.start_offset, "end_offset": self.end_offset,
                "text": self.text, "sources": self.sources,
                "rrf_score": round(self.rrf_score, 6), "rank": self.rank}


# ---- BM25 词法通道 ----

class BM25Index:
    """文件型倒排索引 + BM25 评分（k1=1.5, b=0.75）。

    ``doc_terms`` 由 build_index 产出（chunk_id -> 分词 tuple）；倒排与 IDF
    在构建时算好，检索时只做查表，不重扫全库。
    """

    K1 = 1.5
    B = 0.75

    def __init__(self, doc_terms: dict[str, tuple[str, ...]]):
        self.doc_len = {cid: len(t) for cid, t in doc_terms.items()}
        self.n_docs = max(len(doc_terms), 1)
        self.avg_len = sum(self.doc_len.values()) / self.n_docs
        self.postings: dict[str, dict[str, int]] = {}
        for cid, terms in doc_terms.items():
            tf: dict = {}
            for t in terms:
                tf[t] = tf.get(t, 0) + 1
            for t, f in tf.items():
                self.postings.setdefault(t, {})[cid] = f

    def _idf(self, term: str) -> float:
        df = len(self.postings.get(term, {}))
        return math.log((self.n_docs - df + 0.5) / (df + 0.5) + 1.0)

    def search(self, terms, *, top_k: int = 12) -> list[tuple[str, float]]:
        scores: dict[str, float] = {}
        for t in terms:
            posting = self.postings.get(t)
            if not posting:
                continue
            idf = self._idf(t)
            for cid, f in posting.items():
                dl = self.doc_len.get(cid, 1)
                denom = f + self.K1 * (1 - self.B + self.B * dl / self.avg_len)
                scores[cid] = scores.get(cid, 0.0) + idf * f * (self.K1 + 1) / denom
        ranked = sorted(scores.items(), key=lambda x: -x[1])[:top_k]
        return ranked


# ---- Entity 实体通道 ----

def entity_search(index, entity_ids, *, top_k: int = 12) -> list[tuple[str, float]]:
    """实体 → chunk：实体别名/提及在 chunk 文本中的出现次数加权。

    ``index`` 是 RetrievalIndex；实体信息来自 P1 entities.json（name/aliases）。
    """
    if not entity_ids:
        return []
    ent = index.entity_by_id or {}
    weights: dict[str, float] = {}
    for eid in entity_ids:
        info = ent.get(eid)
        if not info:
            continue          # 指定的实体不在登记册——不猜，跳过
        names = [info.get("name") or ""] + list(info.get("aliases") or [])
        names = [n for n in names if n and len(n) >= 2]
        for cid, text in index.chunk_text.items():
            hit_w = sum(text.count(n) for n in names)
            if hit_w:
                weights[cid] = weights.get(cid, 0.0) + hit_w * info.get("importance", 1.0)
    ranked = sorted(weights.items(), key=lambda x: -x[1])[:top_k]
    return ranked


# ---- Dense 向量通道（诚实缺席）----

DENSE_NOT_AVAILABLE = "NOT_AVAILABLE"


def dense_search(index, query_spec, embedding_caller=None, *, top_k: int = 12):
    """向量通道。``embedding_caller(texts)->list[vector]`` 可插拔。

    未配置 caller 或索引无向量时**如实**返回 ``DENSE_NOT_AVAILABLE``——
    绝不静默降级成词法结果冒充向量检索。
    """
    if embedding_caller is None or not index.vectors:
        return DENSE_NOT_AVAILABLE
    try:
        qvec = embedding_caller([query_spec.query])[0]
    except Exception as e:      # noqa: BLE001 —— embedding 服务故障如实上报
        raise RuntimeError(f"DENSE_EMBEDDING_FAILED: {e}") from e
    scored = []
    for cid, vec in index.vectors.items():
        dot = sum(a * b for a, b in zip(qvec, vec))
        na = math.sqrt(sum(a * a for a in qvec)) or 1.0
        nb = math.sqrt(sum(b * b for b in vec)) or 1.0
        scored.append((cid, dot / (na * nb)))
    scored.sort(key=lambda x: -x[1])
    return scored[:top_k]


# ---- RRF 融合 ----

def rrf_fuse(channel_rankings: dict[str, list[tuple[str, float]]], *, k: int = 60,
             top_k: int = 12) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion：score = Σ 1/(k + rank_i)。通道缺席自然不贡献。"""
    fused: dict[str, float] = {}
    sources: dict[str, dict] = {}
    for channel, ranking in channel_rankings.items():
        if ranking == DENSE_NOT_AVAILABLE or not ranking:
            continue
        for rank, (cid, raw) in enumerate(ranking, start=1):
            fused[cid] = fused.get(cid, 0.0) + 1.0 / (k + rank)
            sources.setdefault(cid, {})[channel] = raw
    ranked = sorted(fused.items(), key=lambda x: -x[1])[:top_k]
    return [(cid, (score, sources.get(cid, {}))) for cid, score in ranked]
