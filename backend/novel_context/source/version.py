# -*- coding: utf-8 -*-
"""小说原文版本（Rev.1.0 §2.2 / P0-1A）。

原文是唯一事实源；LLM 理解是派生数据。所以"原文是哪一版"必须能被精确回答：
每一份事实、每一条证据、每一次生成都要能说清"我依据的是哪一版原文"。

**身份分离**（审计 F-02）：
- ``version_id``：内部身份 = **完整 64 位 digest**（文件字节身份）。
  用作存储目录键、引用绑定、审计对账。
- ``display_id``：``NVL_<12 位>``，**仅供人读与简短展示**，绝不参与身份判断。

**版本身份 vs 语义复用**（审计 F-03）：
- 版本身份绑 **raw_source_hash** → 用户改换行/BOM/编码形式也会产生新版本，
  文件修改历史不丢；
- 语义分析复用绑 **canonical_text_hash** → 规范化后正文相同的两版可复用理解结果。

为什么身份用 raw 而不是 canonical：如果身份用 canonical，那么
"CRLF 改 LF"这种只改换行的编辑**不产生新版本**，磁盘文件已变而版本身份未变，
旧 Span 仍然"有效"却已不指向磁盘上的文本——这正是审计实测到的失效模式。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from novel_context.positions import (
    NORMALIZATION_VERSION,
    CanonicalSource,
    decode_source,
    decode_text,
)


# 时间统一用 UTC ISO 8601（审计小修正 #3）：避免不同机器本地时区导致比较与重放问题
def utc_now_iso() -> str:
    """UTC ISO 8601 时间戳（秒精度）。"""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@dataclass(frozen=True)
class NovelVersion:
    """一个不可变的小说原文版本。"""

    novel_id: str
    version_id: str                 # 内部身份：完整 64 位 hex
    display_id: str                 # NVL_<12 位>，仅显示
    raw_source_hash: str
    decoded_text_hash: str
    canonical_text_hash: str
    normalization_version: str
    created_at: str                 # UTC ISO 8601，首次发布时固定，后续不改写
    char_count: int
    node_count: int = 0
    source_status: str = "active"
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "novel_id": self.novel_id,
            "version_id": self.version_id,
            "display_id": self.display_id,
            "raw_source_hash": self.raw_source_hash,
            "decoded_text_hash": self.decoded_text_hash,
            "canonical_text_hash": self.canonical_text_hash,
            "normalization_version": self.normalization_version,
            "created_at": self.created_at,
            "char_count": self.char_count,
            "node_count": self.node_count,
            "source_status": self.source_status,
            "meta": dict(self.meta),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "NovelVersion":
        return cls(
            novel_id=str(data.get("novel_id") or ""),
            version_id=str(data.get("version_id") or ""),
            display_id=str(data.get("display_id") or ""),
            raw_source_hash=str(data.get("raw_source_hash") or ""),
            decoded_text_hash=str(data.get("decoded_text_hash") or ""),
            canonical_text_hash=str(data.get("canonical_text_hash") or ""),
            normalization_version=str(data.get("normalization_version") or NORMALIZATION_VERSION),
            created_at=str(data.get("created_at") or ""),
            char_count=int(data.get("char_count") or 0),
            node_count=int(data.get("node_count") or 0),
            source_status=str(data.get("source_status") or "active"),
            meta=dict(data.get("meta") or {}),
        )


def version_id_for(raw_source_hash: str) -> str:
    """由 raw 文件 hash 派生内部版本身份（完整 digest，不截断）。"""
    return raw_source_hash.split(":", 1)[-1]


def display_id_for(raw_source_hash: str) -> str:
    """由 raw 文件 hash 派生显示 ID（12 位，仅人读）。"""
    return f"NVL_{raw_source_hash.split(':', 1)[-1][:12]}"


def build_version(
    novel_id: str,
    raw: bytes | str,
    *,
    node_count: int = 0,
    created_at: str | None = None,
    source_status: str = "active",
    meta: dict | None = None,
) -> tuple[NovelVersion, CanonicalSource]:
    """构造版本 + 返回三态原文。

    返回二元组而不是只返回版本，是因为**调用方必须用 ``canonical_text`` 算 offset**——
    否则算出来的位置对不上原文。原文本身不进版本对象（那是 data 层的事）。
    """
    source = decode_source(raw) if isinstance(raw, bytes) else decode_text(raw)
    version = NovelVersion(
        novel_id=novel_id,
        version_id=version_id_for(source.raw_source_hash),
        display_id=display_id_for(source.raw_source_hash),
        raw_source_hash=source.raw_source_hash,
        decoded_text_hash=source.decoded_text_hash,
        canonical_text_hash=source.canonical_text_hash,
        normalization_version=source.normalization_version,
        created_at=created_at or utc_now_iso(),
        char_count=source.char_count,
        node_count=node_count,
        source_status=source_status,
        meta=dict(meta or {}),
    )
    return version, source
