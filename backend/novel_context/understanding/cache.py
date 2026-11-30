# -*- coding: utf-8 -*-
"""语义缓存键与依赖图（契约 Rev.1.1 §6）。

**缓存键里没有** ``source_version_id``——这是 Rev.1.1 相对 Rev.1.0 的关键修订：
把版本号放进缓存键，会让"改第 50 章 → 整本书版本变 → 所有单元的键全变 →
全书重跑"，与"单章修改只重算该章"直接冲突。

::

    semantic_cache_key = sha256({
        analysis_type, unit_hash, parser_version, prompt_hash,
        schema_revision, model_id, generation_config,
        context_dependency_hash,
    })

各分析类型的 ``unit_hash`` / ``context_dependency_hash``（契约 §6.2）：

=========================  ===========================  =============================
analysis_type              unit_hash                    context_dependency_hash
=========================  ===========================  =============================
unit_reading               该单元规范化正文的 sha256    空（**首版不引入全局上下文**）
global_reading             全书规范化正文的 sha256      单元分析集合的聚合 hash
relation_building          全书 hash                    单元分析集合的聚合 hash
state_extraction           全书 hash                    单元分析集合的聚合 hash
global_reconciliation      单元分析集合的聚合 hash      候选集合的聚合 hash
=========================  ===========================  =============================

"可重放"要求**同一个键对应同一份提示词**，所以进提示词的东西都必须与位置无关：
段落用单元内相对编号（``P01``），不用全书 ``PAR_xxx``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from novel_context.positions import sha256_hex
from novel_context.source.version import utc_now_iso
from novel_context.understanding.schema import ANALYSIS_TYPES
from novel_context.understanding.store import UnderstandingStore

# 契约 §6.4：三类依赖必须分开记，不能合成一个 depends_on
DEP_ANALYSIS = "analysis_dependency"      # 这个分析实际读了什么
DEP_RELATION = "relation_dependency"      # 这条关系依赖哪些单元的事件
DEP_ASSET = "asset_dependency"            # 哪个生产资产引用了哪些事实（P2+ 才有）

STATUS_CURRENT = "current"
STATUS_DIRTY = "dirty"
STATUS_MISSING = "missing"


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def semantic_cache_key(
    *,
    analysis_type: str,
    unit_hash: str,
    parser_version: str,
    prompt_hash: str,
    model_id: str,
    generation_config: dict | None = None,
    context_dependency_hash: str = "",
) -> str:
    """语义缓存键。``analysis_type`` 决定用哪个 schema_revision，两者必须绑定。"""
    from novel_context.understanding.schema import SCHEMA_REVISION_FOR

    if analysis_type not in ANALYSIS_TYPES:
        raise ValueError(f"未知 analysis_type：{analysis_type!r}")
    payload = {
        "analysis_type": analysis_type,
        "unit_hash": unit_hash,
        "parser_version": parser_version,
        "prompt_hash": prompt_hash,
        "schema_revision": SCHEMA_REVISION_FOR[analysis_type],
        "model_id": model_id,
        "generation_config": canonical_json(generation_config or {}),
        "context_dependency_hash": context_dependency_hash or "",
    }
    return "sha256:" + sha256_hex(canonical_json(payload))


def aggregate_hash(items) -> str:
    """一组条目的聚合 hash（顺序无关——单元顺序变化不应让"分析集合"的指纹变）。"""
    parts = sorted(
        item if isinstance(item, str) else canonical_json(item)
        for item in items if item is not None)
    return "sha256:" + sha256_hex(canonical_json(parts))


def estimate_tokens(text: str) -> int:
    """粗算 token：CJK ≈ 1 token/字，其余 ≈ 4 字符/token。只用于量级预算，不当精确值。"""
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f"
              or "\uff00" <= ch <= "\uffef")
    return cjk + max(1, (len(text) - cjk) // 4)


def digest_fingerprint(entries) -> str:
    """单元分析集合的指纹：每个单元取 ``(unit_id, unit_hash, semantic_cache_key)``。

    只认语义内容，不认版本号——同一批单元理解换到新版本，指纹不变。
    """
    return aggregate_hash(
        (e.get("unit_id"), e.get("unit_hash"), e.get("semantic_cache_key"))
        for e in entries)


@dataclass
class CacheIndex:
    """某个版本的语义缓存键 + 依赖图 + 状态（落盘为 ``cache_index.json``）。"""

    version_id: str = ""
    # unit_id → {unit_hash, semantic_cache_key, analysis_dependency, status, updated_at}
    units: dict = field(default_factory=dict)
    # analysis_type → {semantic_cache_key, context_dependency_hash, depends_on, status, …}
    artifacts: dict = field(default_factory=dict)
    updated_at: str = ""

    def set_unit(self, unit_id: str, *, unit_hash: str, semantic_cache_key: str,
                 status: str = STATUS_CURRENT) -> None:
        self.units[unit_id] = {
            "unit_hash": unit_hash,
            "semantic_cache_key": semantic_cache_key,
            DEP_ANALYSIS: [],                      # 首版 Unit Reader 不读其他单元
            "status": status,
            "updated_at": utc_now_iso(),
        }
        self.touch()

    def unit_state(self, unit_id: str) -> dict | None:
        return self.units.get(unit_id)

    def set_artifact(self, analysis_type: str, *, semantic_cache_key: str,
                     context_dependency_hash: str = "", depends_on=(),
                     status: str = STATUS_CURRENT, **extra) -> None:
        self.artifacts[analysis_type] = {
            "semantic_cache_key": semantic_cache_key,
            "context_dependency_hash": context_dependency_hash,
            "depends_on": sorted(depends_on or ()),
            "status": status,
            "updated_at": utc_now_iso(),
            **extra,
        }
        self.touch()

    def artifact(self, analysis_type: str) -> dict | None:
        return self.artifacts.get(analysis_type)

    def mark_dirty(self, unit_ids=(), artifacts=()) -> None:
        for uid in unit_ids:
            if uid in self.units:
                self.units[uid]["status"] = STATUS_DIRTY
        for name in artifacts:
            if name in self.artifacts:
                self.artifacts[name]["status"] = STATUS_DIRTY
        self.touch()

    def touch(self) -> None:
        self.updated_at = utc_now_iso()

    def summary(self) -> dict:
        def count(bucket: dict) -> dict:
            out: dict[str, int] = {}
            for v in bucket.values():
                status = v.get("status", STATUS_MISSING)
                out[status] = out.get(status, 0) + 1
            return out

        return {"units": count(self.units), "artifacts": count(self.artifacts),
                "updated_at": self.updated_at}

    def to_dict(self) -> dict:
        return {
            "version_id": self.version_id,
            "units": self.units,
            "artifacts": self.artifacts,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> "CacheIndex":
        data = data or {}
        return cls(
            version_id=str(data.get("version_id") or ""),
            units=dict(data.get("units") or {}),
            artifacts=dict(data.get("artifacts") or {}),
            updated_at=str(data.get("updated_at") or ""),
        )


def load_index(store: UnderstandingStore, version_id: str) -> CacheIndex:
    idx = CacheIndex.from_dict(store.read_json(store.cache_index_path(version_id)))
    idx.version_id = version_id
    return idx


def save_index(store: UnderstandingStore, index: CacheIndex) -> Path:
    index.touch()
    return store.write_json(store.cache_index_path(index.version_id), index.to_dict())
