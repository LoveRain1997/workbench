# -*- coding: utf-8 -*-
"""宽松匹配启发式（P2 复用 runner 的引文对齐思路，独立实现避免 pipeline 反向依赖）。

与 ``pipeline/submissions/runner.py`` 的 ``_norm_text`` / ``_book_sentence_index`` /
``_fix_quote_verbatim`` 同款语义：去标点/空白归一后找包含关系。定位重试用——
重建出来的 Span 仍须通过 ``verify_span`` 严格校验。
"""
from __future__ import annotations

import re

# 去标点/空白（与 runner._PUNCT_RE 同源语义）
_PUNCT_RE = re.compile(r"[\s，。！？：；「」『』\"“”'‘’（）()、—…·,.;:!?\-—]")


def normalize_for_match(s: str) -> str:
    """去标点归一（宽松匹配坐标系）。"""
    return _PUNCT_RE.sub("", s or "")


def sentence_index(text: str) -> list[str]:
    """分句索引（保真原句——含原始标点）。"""
    return [m.group(0).strip() for m in re.finditer(r"[^。！？\n]*[。！？]", text or "")
            if len(m.group(0).strip()) >= 6]


def align_quote_to_text(quote: str, text: str) -> tuple[str, int, int] | None:
    """把非逐字引文对齐回原文：归一后找包含关系的原句。

    返回 ``(原句, start, end)``（start/end 是该句在 text 的 code point 区间）；
    找不到或命中多处（歧义）返回 ``None``——不猜。
    """
    q = normalize_for_match(quote)
    if not q:
        return None
    hits: list[tuple[str, int, int]] = []
    for m in re.finditer(r"[^。！？\n]*[。！？]", text or ""):
        s = m.group(0).strip()
        if len(s) < 6:
            continue
        ns = normalize_for_match(s)
        if not ns:
            continue
        if q in ns or ns in q:
            # 命中区取整句（引文可能是句中片段——对齐单位是句）
            start = m.start() + (len(m.group(0)) - len(m.group(0).lstrip()))
            end = start + len(s)
            hits.append((s, start, end))
    if len(hits) != 1:
        return None          # 0 = 找不到；>1 = 歧义，不猜
    return hits[0]
