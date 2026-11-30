# -*- coding: utf-8 -*-
"""Context Builder（P4）：五阶段上下文构建统一入口。

- ``budget``：Token 预算（修「token 当字符用」的混算——CJK 保守换算系数显式化）；
- ``policies``：五阶段各策略（全本直塞 / 检索增强）；
- ``manifest``：Context Manifest——本次上下文由什么组成、花了多少、裁了什么，
  能解释「这次为什么这么贵」；
- ``builder``：``build_context(...)`` → ``ContextPackage``——产出与
  ``runner._context_json`` 同形状的数据块（Pipeline 契约不变，IMPL_PLAN §3.2：
  只有一个收口点）。上下文不足时**如实标 insufficient**，不硬塞。
"""
from novel_context.context.builder import ContextPackage, build_context  # noqa: F401
from novel_context.context.budget import estimate_tokens, novel_char_budget  # noqa: F401
