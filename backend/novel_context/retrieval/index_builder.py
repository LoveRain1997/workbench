# -*- coding: utf-8 -*-
"""检索索引与索引构建（P3）：段落聚合 chunk + 倒排 + 实体表，文件型落盘。

chunk 划分：按段落边界聚合到目标长度（默认 800 字），不跨章（node_id 断开）——
检索 Chunk ≠ 章节，但也不跨证据单位，保证 chunk 区间能直接落成 Span。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from novel_context.retrieval.channels import BM25Index
from novel_context.retrieval.query_planner import extract_keywords

CHUNK_TARGET_CHARS = 800


@dataclass
class RetrievalIndex:
    """可落盘的检索索引（全部 JSON 兼容；chunk 全文随索引走，区间可回溯原文）。

    版本绑定（P3 验收基线·风险2）：索引记录源版本的 canonical_text_hash 与
    结构统计；``stale_reason`` 非空 = 索引已过期，**拒绝使用**（不静默当最新）。
    """
    version_id: str = ""
    canonical_text_hash: str = ""     # 源版本内容指纹（版本变化检测）
    chunks: list[dict] = field(default_factory=list)     # chunk_id/node/start/end/len/text
    chunk_text: dict[str, str] = field(default_factory=dict)
    entity_by_id: dict[str, dict] = field(default_factory=dict)
    vectors: dict[str, list] = field(default_factory=dict)  # dense 可选
    bm25: BM25Index | None = None
    stats: dict = field(default_factory=dict)
    stale_reason: str = ""            # 非空 = 过期（版本/正文变化），禁止检索

    @property
    def chunk_by_id(self) -> dict[str, dict]:
        return {c["chunk_id"]: c for c in self.chunks}

    def check_stale(self, novel) -> str:
        """对照当前原文版本判定索引是否过期；返回原因（空串=新鲜）。"""
        if self.version_id and self.version_id != novel.version_id:
            return f"version_id 不一致：索引 {self.version_id[:12]} vs 当前 {novel.version_id[:12]}"
        if self.canonical_text_hash and \
                self.canonical_text_hash != novel.version.canonical_text_hash:
            return "canonical_text_hash 不一致——原文内容已变化"
        if self.stats.get("paragraph_count") and \
                self.stats["paragraph_count"] != len(novel.structure.paragraphs):
            return f"段落数不一致：索引 {self.stats['paragraph_count']} vs 当前 {len(novel.structure.paragraphs)}"
        return ""

    def to_dict(self) -> dict:
        """落盘形态：倒排 postings 展开（bm25 内部结构一并序列化）。"""
        return {
            "version_id": self.version_id,
            "canonical_text_hash": self.canonical_text_hash,
            "chunks": self.chunks,
            "entity_by_id": self.entity_by_id,
            "vectors": self.vectors,
            "postings": {t: dict(p) for t, p in (self.bm25.postings.items() if self.bm25 else [])},
            "doc_len": dict(self.bm25.doc_len) if self.bm25 else {},
            "stats": self.stats,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "RetrievalIndex":
        idx = cls(version_id=str(d.get("version_id") or ""),
                  canonical_text_hash=str(d.get("canonical_text_hash") or ""),
                  chunks=list(d.get("chunks") or []),
                  entity_by_id=dict(d.get("entity_by_id") or {}),
                  vectors=dict(d.get("vectors") or {}),
                  stats=dict(d.get("stats") or {}))
        idx.chunk_text = {c["chunk_id"]: (c.get("text") or "") for c in idx.chunks}
        if d.get("postings"):
            bm = BM25Index({cid: () for cid in idx.chunk_text})
            bm.postings = {t: dict(p) for t, p in d["postings"].items()}
            bm.doc_len = dict(d.get("doc_len") or {})
            bm.n_docs = max(len(bm.doc_len), 1)
            bm.avg_len = sum(bm.doc_len.values()) / max(len(bm.doc_len), 1)
            idx.bm25 = bm
        return idx


def build_index(novel, ustore=None) -> RetrievalIndex:
    """从 IndexedNovel 构建检索索引（纯程序，可离线）。"""
    text = novel.canonical_text
    struct = novel.structure
    chunks: list[dict] = []
    doc_terms: dict[str, tuple] = {}
    buf: list = []
    buf_node = None
    buf_start = 0

    def _flush(end: int):
        nonlocal buf, buf_node, buf_start
        if not buf:
            return
        cid = f"CHUNK_{len(chunks) + 1:05d}"
        start, stop = buf_start, end
        chunk_text = text[start:stop]
        chunks.append({"chunk_id": cid, "node_id": buf_node,
                       "start_offset": start, "end_offset": stop,
                       "len": stop - start, "text": chunk_text})
        doc_terms[cid] = extract_keywords(chunk_text, max_terms=400)
        buf, buf_node = [], None

    for p in struct.paragraphs:
        if buf_node is None:
            buf_node, buf_start = p.node_id, p.start_offset
        elif p.node_id != buf_node or (p.end_offset - buf_start) > CHUNK_TARGET_CHARS:
            _flush(p.start_offset)
            buf_node, buf_start = p.node_id, p.start_offset
        buf.append(p.paragraph_id)
        if (p.end_offset - buf_start) >= CHUNK_TARGET_CHARS:
            _flush(p.end_offset)
            buf_node = None
    _flush(struct.paragraphs[-1].end_offset if struct.paragraphs else 0)

    # 实体表：优先用理解产物 entities.json（含 aliases/importance），缺省空
    entity_by_id: dict = {}
    if ustore is not None:
        data = ustore.read_json(ustore.entities_path(novel.version_id)) or None
        if data:
            items = data if isinstance(data, list) else data.get("entities") or []
            for e in items:
                eid = e.get("entity_id") or ""
                if eid:
                    entity_by_id[eid] = {"name": e.get("name") or e.get("display_name") or "",
                                         "aliases": list(e.get("aliases") or []),
                                         "importance": float(e.get("importance") or 1.0)}

    idx = RetrievalIndex(version_id=novel.version_id,
                         canonical_text_hash=novel.version.canonical_text_hash,
                         chunks=chunks,
                         chunk_text={c["chunk_id"]: c["text"] for c in chunks},
                         entity_by_id=entity_by_id)
    idx.bm25 = BM25Index(doc_terms)
    idx.stats = {"chunks": len(chunks), "terms": len(idx.bm25.postings),
                 "entities": len(entity_by_id),
                 "paragraph_count": len(struct.paragraphs)}
    return idx


def load_index(novel) -> RetrievalIndex | None:
    """读回已落盘索引；没有返回 None。过期索引**照常返回**但带 stale_reason——
    调用方（EvidenceRetrievalService）据它拒绝检索，不静默当最新用。"""
    path = novel.store.retrieval_index_path(novel.version_id)
    data = novel.store.read_json(path) if path.is_file() else None
    if not data:
        return None
    idx = RetrievalIndex.from_dict(data)
    idx.stale_reason = idx.check_stale(novel)
    return idx
