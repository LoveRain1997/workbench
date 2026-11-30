# -*- coding: utf-8 -*-
"""Token 预算（P4）：显式换算系数替代「把 token 当字符用」的混算。

口径（保守，宁紧勿松——上下文撑爆的下场是 OUTPUT_LIMIT/INPUT_LIMIT 硬失败）：
- CJK ≈ 1 token/字（Qwen/GLM 实测口径），英文 ≈ 0.25 token/字符；
  混合文本按 **1 token = 0.9 字** 保守换算（``CHARS_PER_TOKEN``）；
- ``novel_char_budget(ctx_tokens)``：全本小说在整窗里的字符额度 =
  可用输入窗口 × 小说占比。历史 0.6 系数（规则原文/schema/输出/历史轮留空间）
  保留为 ``NOVEL_SHARE``，与换算系数相乘——语义与旧值一致但不再假装
  "0.6 × token 数 = 字符数"。
"""
from __future__ import annotations

# CJK 混合文本保守换算：1 token ≈ 0.9 字（宁紧勿松）
CHARS_PER_TOKEN = 0.9
# 全本小说在输入窗口中的占比（其余留给规则原文/JSON 契约/schema/上游/输出预算）
NOVEL_SHARE = 0.6


def estimate_tokens(text: str) -> int:
    """粗估 token 数（混合文本保守口径；只用于预算决策，不当账单）。"""
    n = len(text or "")
    return max(1, int(n / CHARS_PER_TOKEN)) if n else 0


def novel_char_budget(ctx_tokens: int) -> int:
    """档案声明 context 后，全本小说可用的字符上限。"""
    if ctx_tokens <= 0:
        return 0
    return int(ctx_tokens * CHARS_PER_TOKEN * NOVEL_SHARE)


def head_tail_trim(text: str, max_chars: int, *, marker: str = "【……中略……】") -> str:
    """超预算头尾截断（沿用既有语义：保留开头与结尾，中间省略）。"""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    keep = (max_chars - len(marker)) // 2
    return text[:keep] + marker + text[-keep:]
