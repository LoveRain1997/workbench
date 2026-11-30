# -*- coding: utf-8 -*-
"""五阶段上下文策略（P4）：每个提交声明自己的上下文形态，Builder 按声明工作。

声明（registry decl.context_policy）：
    {"program": "nce", "mode": "full"|"retrieve", "top_k": 8,
     "entity_ids": [], "extra_keywords": []}

- ``full``：全本直塞（与旧行为同形状，预算换算统一走 budget 模块）；
- ``retrieve``：检索增强——"全本小说" 替换为检索片段集（带章节位置标注），
  上下文不足（片段装不进预算且没有全本兜底）如实标 insufficient。

策略只描述「要什么」，不内置提交名——门函数/Builder 不认识提交 id（同
deterministic_gates 的声明驱动原则）。各阶段缺省策略由 ``stage_default`` 给出
（未声明的提交 = 旧行为，runner 不走 Builder）。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContextPolicy:
    program: str = "nce"
    mode: str = "full"                # full | retrieve
    top_k: int = 8
    entity_ids: tuple[str, ...] = ()
    extra_keywords: tuple[str, ...] = ()
    budget_tokens: int = 0            # 0 = 沿用档案 context 换算

    @classmethod
    def from_dict(cls, d: dict | None) -> "ContextPolicy | None":
        d = d or {}
        if (d.get("program") or "") != "nce":
            return None               # 非 NCE 策略 = 旧行为
        return cls(
            program="nce",
            mode=str(d.get("mode") or "full"),
            top_k=int(d.get("top_k") or 8),
            entity_ids=tuple(d.get("entity_ids") or ()),
            extra_keywords=tuple(d.get("extra_keywords") or ()),
            budget_tokens=int(d.get("budget_tokens") or 0),
        )
