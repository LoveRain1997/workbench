# -*- coding: utf-8 -*-
"""理解层产物的文件布局（契约 Rev.1.1 §1）。

::

    novel_context/
      versions/<version_id>/            # P0：原文、结构、Span（不可变）
      understanding/<version_id>/       # P1：绑定到**具体版本**的理解产物
        units.json                      #   单元清单 + 未覆盖正文 + 策略
        units/UNIT_ACT_001.json         #   NarrativeUnitAnalysis
        global.json                     #   GlobalStoryMap
        entities.json                   #   NovelEntity 注册表
        relations.json                  #   跨单元 Relation
        states.json                     #   跨单元 CharacterState
        evidence_refs.json              #   EvidenceRef（引用候选，pending）
        cache_index.json                #   语义缓存键 + 依赖图 + 状态
      understanding/_cache/<analysis_type>/<key>.json   # 语义缓存：**不属于任何版本**
      understanding/_raw/<version_id>/…                 # 模型原始输出（修复轮也留）

语义缓存放在版本目录**之外**是契约 §6.2 的直接后果：缓存键不含
``source_version_id``，改第 50 章只让第 50 章的键变，其余单元跨版本照样命中。
"""

from __future__ import annotations

from pathlib import Path

from novel_context.understanding.schema import GlobalStoryMap, NarrativeUnitAnalysis
from novel_context.understanding.units import UnitManifest

DIRNAME = "understanding"
CACHE_DIRNAME = "_cache"
RAW_DIRNAME = "_raw"


class UnderstandingStore:
    """理解层的文件读写。所有原子写都走 :class:`NovelContextStore` 的同一套纪律。"""

    def __init__(self, novel_store):
        self.novel_store = novel_store
        self.root = Path(novel_store.root) / DIRNAME

    # ---- 目录 ----
    def version_dir(self, version_id: str) -> Path:
        return self.root / version_id

    def cache_dir(self, analysis_type: str) -> Path:
        return self.root / CACHE_DIRNAME / analysis_type

    def raw_dir(self, version_id: str) -> Path:
        return self.root / RAW_DIRNAME / version_id

    # ---- 版本内文件 ----
    def units_manifest_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "units.json"

    def unit_path(self, version_id: str, unit_id: str) -> Path:
        return self.version_dir(version_id) / "units" / f"{unit_id}.json"

    def global_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "global.json"

    def entities_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "entities.json"

    def relations_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "relations.json"

    def states_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "states.json"

    def evidence_refs_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "evidence_refs.json"

    def evidence_path(self, version_id: str) -> Path:
        """P2：EvidenceLedger（正式证据实体，入库即严格核验）。"""
        return self.version_dir(version_id) / "evidence.json"

    def cache_index_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / "cache_index.json"

    def cache_path(self, analysis_type: str, semantic_cache_key: str) -> Path:
        return self.cache_dir(analysis_type) / f"{semantic_cache_key.split(':')[-1]}.json"

    # ---- 读写 ----
    def read_json(self, path: Path):
        return self.novel_store.read_json(path)

    def write_json(self, path: Path, data) -> Path:
        return self.novel_store.write_json(path, data)

    def load_manifest(self, version_id: str) -> UnitManifest | None:
        data = self.read_json(self.units_manifest_path(version_id))
        return UnitManifest.from_dict(data) if data else None

    def save_manifest(self, manifest: UnitManifest) -> Path:
        return self.write_json(self.units_manifest_path(manifest.version_id), manifest.to_dict())

    def load_unit(self, version_id: str, unit_id: str) -> NarrativeUnitAnalysis | None:
        data = self.read_json(self.unit_path(version_id, unit_id))
        return NarrativeUnitAnalysis.from_dict(data) if data else None

    def save_unit(self, analysis: NarrativeUnitAnalysis) -> Path:
        return self.write_json(self.unit_path(analysis.novel_version_id, analysis.unit_id),
                               analysis.to_dict())

    def list_units(self, version_id: str) -> list[NarrativeUnitAnalysis]:
        folder = self.version_dir(version_id) / "units"
        if not folder.is_dir():
            return []
        out = []
        for p in sorted(folder.glob("UNIT_*.json")):
            data = self.read_json(p)
            if data:
                out.append(NarrativeUnitAnalysis.from_dict(data))
        return out

    def load_global(self, version_id: str) -> GlobalStoryMap | None:
        data = self.read_json(self.global_path(version_id))
        return GlobalStoryMap.from_dict(data) if data else None

    def save_global(self, story_map: GlobalStoryMap) -> Path:
        return self.write_json(self.global_path(story_map.novel_version_id), story_map.to_dict())

    # ---- 语义缓存（跨版本）----
    def cache_get(self, analysis_type: str, key: str):
        return self.read_json(self.cache_path(analysis_type, key))

    def cache_put(self, analysis_type: str, key: str, payload: dict) -> Path:
        return self.write_json(self.cache_path(analysis_type, key), payload)
