# -*- coding: utf-8 -*-
"""查询规划（P3）：任务描述 → QuerySpec。

程序版规划器（无 LLM 依赖，可离线）：从查询文本抽关键词（去停用词、保留
原文片段作为 phrase 短语）。LLM 版 planner（按书找"该问什么"）属 P6 评测
范畴——接口预留（``plan_query`` 的 ``llm_caller`` 参数），不伪造语义规划。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 中文/通用停用词（最小集：只挡噪音，不追求语言学正确）
_STOPWORDS = frozenset(
    "的了是在和与就都很都到说要去也你还我们你们他们她们它这那有个一二三不没"
    "吗呢吧啊呀哦嘛之或但因为所以如果虽然然后于是接着最后终于非常十分"
    "the a an of to in on and or is are was were be been this that it".split())


@dataclass
class QuerySpec:
    """一次检索的完整描述。``dense`` 通道由 embedding caller 可用性决定，不由这里硬编码。"""
    query: str = ""
    keywords: tuple[str, ...] = ()        # 分词后的查询词（BM25 用）
    phrases: tuple[str, ...] = ()         # 原文片段（整串包含匹配，宽松）
    entity_ids: tuple[str, ...] = ()      # 指定实体（Entity 通道）
    top_k: int = 12
    rrf_k: int = 60
    use_dense: bool = False
    extra: dict = field(default_factory=dict)


def extract_keywords(query: str, *, max_terms: int = 24) -> tuple[str, ...]:
    """中文轻量分词：去停用词单字 + 相邻双字组（bigram）。

    无外部分词器依赖；bigram 对中文检索召回稳定（IMPL_PLAN：中文分词需自测——
    评测留 P6）。英文/数字按连续串保留。
    """
    import re
    terms: list[str] = []
    for seg in re.findall(r"[0-9A-Za-z_]+|[\u4e00-\u9fff]+", query or ""):
        if re.fullmatch(r"[0-9A-Za-z_]+", seg):
            if seg.lower() not in _STOPWORDS and len(seg) > 1:
                terms.append(seg.lower())
            continue
        # 中文段：双字组
        for i in range(len(seg) - 1):
            bg = seg[i:i + 2]
            if bg[0] in _STOPWORDS or bg[1] in _STOPWORDS:
                continue
            terms.append(bg)
        if len(seg) == 1 and seg not in _STOPWORDS:
            terms.append(seg)
    # 保序去重，截断
    seen: set = set()
    out: list[str] = []
    for t in terms:
        if t not in seen:
            seen.add(t)
            out.append(t)
        if len(out) >= max_terms:
            break
    return tuple(out)


def plan_query(query: str, *, entity_ids=(), top_k: int = 12, rrf_k: int = 60,
               use_dense: bool = False, llm_caller=None) -> QuerySpec:
    """构造 QuerySpec。``llm_caller`` 预留 LLM 版规划（P6）；None 时纯程序规划。"""
    kw = extract_keywords(query)
    phrases = tuple(s.strip() for s in (query or "").split("，")
                    if len(s.strip()) >= 4)[:4]
    return QuerySpec(query=query or "", keywords=kw, phrases=phrases,
                     entity_ids=tuple(entity_ids or ()),
                     top_k=top_k, rrf_k=rrf_k, use_dense=use_dense)
