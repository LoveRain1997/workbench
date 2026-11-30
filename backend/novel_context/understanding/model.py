# -*- coding: utf-8 -*-
"""模型网关：理解层调用模型的唯一出口。

理解层核心（schema / units / evidence / registry / reader / reconciler）
**不 import** ``backend.llm``——它只认 :class:`ModelGateway` 这个很窄的接口：

- 生产环境：:meth:`ModelGateway.for_provider` 把 ``config/llm.yaml`` 里的档案
  （``provider`` 字典）包成网关，底层走 ``llm.client.complete_json``；
- 测试 / 评测：直接塞一个假 callable，不触网。

网关同时携带**模型的真实能力档案**（``context_tokens``）：Global Reader 的
``strategy="auto"`` 靠它判断整本能不能一次读完，而不是拍脑袋。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass(frozen=True)
class ModelGateway:
    """``caller(system, user) -> dict``：输入提示词，返回已解析的 JSON 对象。"""

    caller: Callable[[str, str], dict]
    model_id: str = ""
    provider_id: str = ""
    generation_config: dict = field(default_factory=dict)
    context_tokens: int | None = None       # 模型真实可用上下文；None = 未知

    def __call__(self, system: str, user: str) -> dict:
        data = self.caller(system, user)
        if not isinstance(data, dict):
            raise ValueError(f"模型没有返回 JSON 对象，而是 {type(data).__name__}")
        return data

    @classmethod
    def for_provider(cls, provider: dict) -> "ModelGateway":
        """把 ``llm.yaml`` 里的一个档案包成网关（惰性导入，避免理解层依赖 backend.llm）。"""
        from llm.client import complete_json

        return cls(
            caller=lambda system, user: complete_json(provider, system, user),
            model_id=f"{provider.get('id') or '?'}/{provider.get('model') or '?'}",
            provider_id=str(provider.get("id") or ""),
            generation_config={
                "temperature": provider.get("temperature"),
                "max_tokens": provider.get("max_tokens"),
                "seed": provider.get("seed"),
            },
            context_tokens=_as_int(provider.get("context")),
        )


def _as_int(value) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def as_gateway(provider) -> ModelGateway:
    """接受网关或 ``provider`` 字典（契约 §7 的签名用的是 ``provider``）。"""
    if isinstance(provider, ModelGateway):
        return provider
    if isinstance(provider, dict):
        return ModelGateway.for_provider(provider)
    if callable(provider):
        return ModelGateway(caller=provider, model_id="callable")
    raise TypeError("provider 必须是 ModelGateway、llm.yaml 档案字典或 callable")
