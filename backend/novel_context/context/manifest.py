# -*- coding: utf-8 -*-
"""Context Manifest（P4）：本次上下文的成分表——能解释「这次为什么这么贵」。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ContextManifest:
    """本次上下文的成分表——能解释「这次为什么这么贵、装了什么、扔了什么」。

    验收基线要求（2026-11-27）：预算必须可解释、可复现——换算系数与预算来源
    必须落进 manifest（0.9×0.6 是**估算策略**，不是精确 tokenizer 结果）。
    """
    version_id: str = ""
    stage: str = ""
    unit_key: str = ""
    mode: str = "full"
    source_version_id: str = ""
    source_text_hash: str = ""          # 原文内容指纹（版本一致性可查）
    query: str = ""                     # 检索 query（retrieve 模式）
    channels: dict = field(default_factory=dict)     # 各通道命中数（lexical/entity/dense）
    fragments: list[dict] = field(default_factory=list)  # 实际选中的片段（含来源 chunk/offset）
    discarded_fragments: int = 0        # 超预算被舍弃的片段数（可复现的裁剪记录）
    upstream_keys: list[str] = field(default_factory=list)
    upstream_fingerprint: str = ""      # 上游产物内容指纹（风险4：上游变了→上下文失效可判定）
    total_chars: int = 0
    total_tokens_est: int = 0
    budget_chars: int = 0
    budget_basis: str = ""              # 预算来源说明（如 "ctx_tokens×0.9×0.6"）
    novel_chars: int = 0                # 全本直塞时为截断后长度
    trimmed: bool = False
    insufficient: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "version_id": self.version_id, "stage": self.stage,
            "unit_key": self.unit_key, "mode": self.mode,
            "source_version_id": self.source_version_id,
            "source_text_hash": self.source_text_hash,
            "query": self.query, "channels": self.channels,
            "fragments": self.fragments,
            "discarded_fragments": self.discarded_fragments,
            "upstream_keys": self.upstream_keys,
            "upstream_fingerprint": self.upstream_fingerprint,
            "total_chars": self.total_chars,
            "total_tokens_est": self.total_tokens_est,
            "budget_chars": self.budget_chars,
            "budget_basis": self.budget_basis,
            "novel_chars": self.novel_chars,
            "trimmed": self.trimmed,
            "insufficient": self.insufficient,
            "warnings": list(self.warnings),
        }
