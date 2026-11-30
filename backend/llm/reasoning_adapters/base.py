# -*- coding: utf-8 -*-
"""适配器基类与请求对象。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ReasoningRequest:
    """适配层产出的请求级推理参数——调用层只负责合并进本次请求，不持久化。"""
    extra_params: dict                     # 并入请求体的额外字段（方言专属）
    effective_level: str                   # 本次真正实施的逻辑档位
    adapter_id: str
    diagnostics: dict = field(default_factory=dict)
    policy: object = None                  # ResolvedReasoningPolicy（追溯用）

    @property
    def degraded(self) -> bool:
        return bool(self.diagnostics.get("code"))
