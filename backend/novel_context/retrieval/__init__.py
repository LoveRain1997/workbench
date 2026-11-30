# -*- coding: utf-8 -*-
"""混合检索层（P3）：Query Planner → BM25 / Entity / Dense → RRF → Reranker → 结果。

架构决策（IMPL_PLAN §3.2）：
- **文件型索引**（倒排 + chunk 表，JSON 落盘到 NovelContextStore），不引入数据库/向量库；
- **服务接口隔离**：``EvidenceRetrievalService.retrieve(query_spec)``——将来换
  pgvector/向量库只换实现，不动 Pipeline；
- **Dense 诚实失败**：embedding caller 未配置时 dense 通道标 ``NOT_AVAILABLE``，
  绝不静默假装检索过；Reranker 同理（默认 identity，不伪造重排）；
- 检索 Chunk ≠ 章节：chunk = 段落聚合（目标 ~800 字，按段落边界切），带
  node_id（所属章）与 code point 区间（证据可直接回溯 Span）。
"""
from novel_context.retrieval.service import (  # noqa: F401
    EvidenceRetrievalService,
    RetrievalResult,
)
from novel_context.retrieval.index_builder import build_index, load_index  # noqa: F401
from novel_context.retrieval.query_planner import QuerySpec, plan_query  # noqa: F401
