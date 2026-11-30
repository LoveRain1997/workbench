# -*- coding: utf-8 -*-
"""原文层服务门面：一次调用完成「读原文 → 定版本 → 切结构 → 原子发布」。

后续所有阶段（理解 / 证据 / 检索 / Context Builder）都从这里拿
「当前生效的原文版本 + 结构」，不允许各自去读 book.txt——
否则版本口径会分叉，证据也就无从校验。

与格式侦察（P0-1E）的衔接有两条路，别混用：

- **首次索引就带 Profile**：``index_novel(..., format_profile=...)`` ——
  Profile 驱动的结构树随版本一起原子发布，之后 ``load_indexed`` 读到的就是它；
- **版本已发布后才拿到 Profile**：用 :func:`parse_with_profile` 在**内存里**
  重新解析。已发布版本的 ``structure.json`` **不改写**——
  那会让已绑定的 Span 的 ``node_id`` 对上新结构里的另一个节点。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from pathlib import Path

from novel_context.positions import CanonicalSource
from novel_context.source.store import NovelContextStore, store_for_book
from novel_context.source.structure import (
    NovelStructure,
    PARSER_VERSION,
    PROFILE_PARSER_VERSION,
    build_structure,
)
from novel_context.source.version import NovelVersion, build_version

log = logging.getLogger("workbench.novel_context.service")


@dataclass(frozen=True)
class IndexedNovel:
    """一次索引的结果。

    ``canonical_text`` 是所有 offset 的唯一坐标系；
    ``source`` 携带三种文本状态与三个指纹。
    """

    novel_id: str
    version: NovelVersion
    structure: NovelStructure
    canonical_text: str
    source: CanonicalSource
    store: NovelContextStore | None = None

    @property
    def version_id(self) -> str:
        return self.version.version_id

    @property
    def profile_applied(self) -> bool:
        """结构树是否由格式 Profile 驱动（而不是内置固定规则兜底）。"""
        return self.structure.parser_version == PROFILE_PARSER_VERSION


def read_source(path: Path) -> bytes:
    """读原文**原始字节**（不加工，加工交给 decode_source）。"""
    return Path(path).read_bytes()


def index_novel(
    book_path: Path,
    *,
    novel_id: str | None = None,
    store: NovelContextStore | None = None,
    persist: bool = True,
    format_profile=None,
) -> IndexedNovel:
    """索引一本小说。

    ``persist=False`` 时只在内存里建结构，不落盘（评测 / 临时校验用）。

    ``format_profile`` 给了就**按 Profile 解析**（Profile 优先，内置规则兜底）。
    版本**首次发布**时，Profile 驱动的结构树随版本一起落盘；
    版本**已经发布过**则以磁盘上的 ``structure.json`` 为准——
    已发布版本的结构不会被换 Profile 的重解析悄悄替换（要重解析用
    :func:`parse_with_profile`，只产出内存结果）。
    """
    book_path = Path(book_path)
    raw = read_source(book_path)
    pid = novel_id or book_path.parent.name
    version, source = build_version(pid, raw)
    structure = build_structure(source.canonical_text, version.version_id,
                                format_profile=format_profile)
    target_store = store if store is not None else store_for_book(book_path)
    if persist:
        with target_store.index_lock():
            already_published = target_store.version_dir(version.version_id).is_dir()
            target_store.publish_version(
                replace(version, node_count=len(structure.nodes)),
                canonical_text=source.canonical_text,
                raw_bytes=source.raw_bytes,
                structure=structure,
            )
            if already_published:
                stored = target_store.load_structure(version.version_id)
                if stored is not None:
                    if (format_profile is not None
                            and stored.parser_version != structure.parser_version):
                        log.warning(
                            "版本 %s 已按 %s 发布，磁盘结构保持不变；"
                            "本次 Profile 解析结果只在内存里（见 parse_with_profile）",
                            version.display_id, stored.parser_version)
                    structure = stored
            elif structure.parser_version == PROFILE_PARSER_VERSION:
                target_store.save_format_profile(
                    format_profile, version_id=version.version_id)
    return IndexedNovel(
        novel_id=pid,
        version=replace(version, node_count=len(structure.nodes)),
        structure=structure,
        canonical_text=source.canonical_text,
        source=source,
        store=target_store if persist else None,
    )


def parse_with_profile(novel: IndexedNovel, format_profile) -> IndexedNovel:
    """用格式 Profile 重新解析，得到**新的** :class:`IndexedNovel`（纯内存）。

    - 不改动已发布版本目录（``structure.json`` 保持发布时的样子）；
    - ``canonical_text`` 与版本身份不变——坐标系没有变，只是结构树换了。
    """
    structure = build_structure(novel.canonical_text, novel.version_id,
                                format_profile=format_profile)
    if structure.parser_version == PARSER_VERSION:
        log.info("Profile 没有可用规则，已退回 %s 兜底解析", PARSER_VERSION)
    return replace(
        novel,
        version=replace(novel.version, node_count=len(structure.nodes)),
        structure=structure,
    )


def load_indexed(
    book_path: Path,
    *,
    novel_id: str | None = None,
    store: NovelContextStore | None = None,
) -> IndexedNovel:
    """读取当前生效版本；本地没有或与磁盘文件不一致时现场重建索引。

    **判据是 raw_source_hash**（文件身份），不是规范化文本：
    只改了换行也要重建版本（历史不丢），但语义层仍可按 canonical_text_hash 复用。
    """
    book_path = Path(book_path)
    target_store = store if store is not None else store_for_book(book_path)
    raw = read_source(book_path)
    pid = novel_id or book_path.parent.name
    version, source = build_version(pid, raw)

    saved = target_store.load_version(version.version_id)
    structure = target_store.load_structure(version.version_id)
    if saved is not None and structure is not None:
        stored_text = target_store.read_source(version.version_id)
        if stored_text is not None and stored_text == source.canonical_text:
            return IndexedNovel(
                novel_id=pid,
                version=saved,
                structure=structure,
                canonical_text=stored_text,
                source=source,
                store=target_store,
            )
    return index_novel(book_path, novel_id=pid, store=target_store)
