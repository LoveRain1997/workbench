# -*- coding: utf-8 -*-
"""文件存储：版本目录 / 原文快照 / 结构 / Span（Rev.1.0 §2.2 / P0-1A）。

本仓库没有数据库（无 Postgres / SQLite），全部产物是 JSON 文件——
Novel Context Engine 沿用同一套存储纪律，不为它单独引入一套存储引擎。

**目录布局**::

    novel_context/
      versions/<version_id>/        # version_id = 完整 64 位 digest（内部身份）
        manifest.json               # 不可变：版本身份 + 三种 Hash + 元信息
        source.txt                  # 规范化文本（坐标基准）
        source.raw                  # 原始字节（可还原历史源文件）
        structure.json              # 结构树
        spans/<span_id>.json        # 证据片段
      current.json                   # 可变：当前生效版本（**最后更新**）
      index_state.json               # 可变：索引操作状态（last_indexed_at 等）
      .staging/                      # 临时发布区

**发布协议**（解决"读到半成品"与"并发覆盖"）：

1. 在 ``.staging/<version_id>.<pid>.<ts>/`` 写全部文件
2. 回读校验（文本 Hash / 结构可解析 / manifest 一致）
3. **原子重命名**发布到 ``versions/<version_id>/``
4. 最后更新 ``current.json``

- 未完成的版本**永远不会**出现在 ``versions/`` 里；
- 同内容重复索引**幂等**（已发布且一致 → 直接复用，不重写 manifest）；
- 并发索引由原子重命名兜底：先到者发布，后到者发现目录已存在 → 校验一致即放弃自己那份；
- ``manifest.json`` **不可变**（``created_at`` 首次发布即固定），
  可变状态一律放 ``index_state.json``——否则字节级幂等不成立。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from novel_context.source.spans import EvidenceSpan
from novel_context.source.structure import NovelStructure
from novel_context.source.version import NovelVersion, utc_now_iso

log = logging.getLogger("workbench.novel_context.store")

STORE_DIRNAME = "novel_context"
LOCK_TIMEOUT = 30.0
STALE_LOCK_SECONDS = 120.0


def store_for_book(book_path: Path) -> "NovelContextStore":
    """按小说文件位置推导 store 根目录（同级 ``novel_context/``）。"""
    return NovelContextStore(Path(book_path).parent / STORE_DIRNAME)


class NovelContextStore:
    """版本 / 结构 / Span 的文件存储。"""

    def __init__(self, root: Path):
        self.root = Path(root)

    # ---- 目录 ----
    @property
    def versions_dir(self) -> Path:
        return self.root / "versions"

    @property
    def staging_dir(self) -> Path:
        return self.root / ".staging"

    @property
    def current_file(self) -> Path:
        return self.root / "current.json"

    @property
    def index_state_file(self) -> Path:
        return self.root / "index_state.json"

    def version_dir(self, version_id: str) -> Path:
        return self.versions_dir / version_id

    # ---- 发布 ----
    def publish_version(
        self,
        version: NovelVersion,
        *,
        canonical_text: str,
        raw_bytes: bytes,
        structure: NovelStructure,
        spans: list[EvidenceSpan] | None = None,
    ) -> Path:
        """原子发布一个版本（幂等）。"""
        target = self.version_dir(version.version_id)
        if target.is_dir():
            existing = self.load_version(version.version_id)
            if existing and existing.canonical_text_hash == version.canonical_text_hash:
                # 幂等：同一内容已发布过 —— 不重写 manifest，只更新可变状态
                self.touch_index_state(version.version_id)
                return target
            raise ValueError(
                f"版本 {version.display_id} 已存在但内容不一致，拒绝覆盖"
                f"（既有 {existing.canonical_text_hash if existing else '?'} "
                f"vs 新 {version.canonical_text_hash}）")

        self.staging_dir.mkdir(parents=True, exist_ok=True)
        # 每次调用独占一个暂存目录（并发时互不干扰，也互不误删）
        staging = Path(tempfile.mkdtemp(prefix=f"{version.version_id}.", dir=self.staging_dir))
        try:
            (staging / "source.txt").write_text(canonical_text, encoding="utf-8")
            (staging / "source.raw").write_bytes(raw_bytes)
            self._write_json(staging / "structure.json", structure.to_dict())
            spans_dir = staging / "spans"
            spans_dir.mkdir(exist_ok=True)
            for span in (spans or []):
                self._write_json(spans_dir / f"{span.span_id}.json", span.to_dict())
            self._write_json(staging / "manifest.json", version.to_dict())

            self._verify_staging(staging, version)

            # rename 要求目标父目录存在
            self.versions_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.rename(staging, target)          # 原子发布
            except OSError:
                # 并发：别人先发布了 → 校验一致就放弃自己这份
                existing = self.load_version(version.version_id)
                if existing and existing.canonical_text_hash == version.canonical_text_hash:
                    log.info("版本 %s 已由其他进程发布，复用", version.display_id)
                    self.touch_index_state(version.version_id)
                    return target
                raise
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

        self.touch_index_state(version.version_id)
        self.set_current(version.version_id)
        log.info("版本已发布：%s → %s", version.display_id, target)
        return target

    def _verify_staging(self, staging: Path, version: NovelVersion) -> None:
        """发布前回读校验——防止把写坏的文件发布成正式版本。"""
        from novel_context.positions import sha256_hex

        text = (staging / "source.txt").read_text(encoding="utf-8")
        if f"sha256:{sha256_hex(text)}" != version.canonical_text_hash:
            raise ValueError(f"版本 {version.display_id} 文本 Hash 校验失败，拒绝发布")
        manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("version_id") != version.version_id:
            raise ValueError("版本 manifest 与版本身份不一致，拒绝发布")
        json.loads((staging / "structure.json").read_text(encoding="utf-8"))

    # ---- 读 ----
    def load_version(self, version_id: str) -> NovelVersion | None:
        data = self._read_json(self.version_dir(version_id) / "manifest.json")
        return NovelVersion.from_dict(data) if data else None

    def load_structure(self, version_id: str) -> NovelStructure | None:
        data = self._read_json(self.version_dir(version_id) / "structure.json")
        return NovelStructure.from_dict(data) if data else None

    def load_span(self, version_id: str, span_id: str) -> EvidenceSpan | None:
        data = self._read_json(self.version_dir(version_id) / "spans" / f"{span_id}.json")
        return EvidenceSpan.from_dict(data) if data else None

    def read_source(self, version_id: str) -> str | None:
        """读取该版本的规范化文本（坐标基准）。"""
        p = self.version_dir(version_id) / "source.txt"
        return p.read_text(encoding="utf-8") if p.is_file() else None

    def read_raw(self, version_id: str) -> bytes | None:
        """读取该版本的原始字节（可还原历史源文件）。"""
        p = self.version_dir(version_id) / "source.raw"
        return p.read_bytes() if p.is_file() else None

    def list_versions(self) -> list[NovelVersion]:
        if not self.versions_dir.is_dir():
            return []
        out: list[NovelVersion] = []
        for d in sorted(self.versions_dir.iterdir()):
            if not d.is_dir():
                continue
            data = self._read_json(d / "manifest.json")
            if data:
                out.append(NovelVersion.from_dict(data))
        out.sort(key=lambda v: v.created_at)
        return out

    def list_spans(self, version_id: str) -> list[EvidenceSpan]:
        spans_dir = self.version_dir(version_id) / "spans"
        if not spans_dir.is_dir():
            return []
        out: list[EvidenceSpan] = []
        for p in sorted(spans_dir.glob("*.json")):
            data = self._read_json(p)
            if data:
                out.append(EvidenceSpan.from_dict(data))
        return out

    # ---- 当前版本 / 可变状态 ----
    def current_version_id(self) -> str | None:
        data = self._read_json(self.current_file)
        return str(data.get("current_version_id")) if data else None

    def set_current(self, version_id: str) -> None:
        self._write_json(self.current_file, {
            "current_version_id": version_id,
            "updated_at": utc_now_iso(),
        })

    def touch_index_state(self, version_id: str) -> None:
        """记录本次索引（可变状态，不污染不可变的 manifest）。"""
        state = self._read_json(self.index_state_file) or {}
        versions = state.get("versions") or {}
        entry = versions.get(version_id) or {}
        entry["last_indexed_at"] = utc_now_iso()
        entry["index_count"] = int(entry.get("index_count") or 0) + 1
        versions[version_id] = entry
        state["versions"] = versions
        self._write_json(self.index_state_file, state)

    # ---- Span 写入（版本目录内） ----
    def save_span(self, version_id: str, span: EvidenceSpan) -> Path:
        return self._write_json(
            self.version_dir(version_id) / "spans" / f"{span.span_id}.json",
            span.to_dict())

    # ---- 格式 Profile（P0-1E）----
    @property
    def format_profiles_dir(self) -> Path:
        return self.root / "format_profiles"

    def save_format_profile(self, profile, *, version_id: str | None = None) -> Path:
        """保存格式 Profile。

        Profile 按自己的 ``profile_id``（内容寻址：缓存键前缀）落盘——
        同一本书、同一模型、同一提示词重新发现 → 同名文件，**幂等覆盖**。

        ``version_id`` 给了就同时写一个指针文件把版本与 Profile 关联起来。
        注意指针**只记录关联**：已发布版本的 ``structure.json`` 不会被改写
        （否则已绑定的 Span 的 ``node_id`` 会与新结构对不上）。
        """
        path = self._write_json(
            self.format_profiles_dir / f"{profile.profile_id}.json",
            profile.to_dict())
        if version_id:
            self._write_json(
                self.version_dir(version_id) / "format_profile.json",
                {"profile_id": profile.profile_id,
                 "cache_key": profile.cache_key,
                 "source_version_id": profile.source_version_id,
                 "linked_at": utc_now_iso()})
        return path

    def load_format_profile(self, profile_id: str):
        """按 ``profile_id`` 读取格式 Profile；不存在返回 ``None``。"""
        from novel_context.format.profile import DocumentFormatProfile

        data = self._read_json(self.format_profiles_dir / f"{profile_id}.json")
        return DocumentFormatProfile.from_dict(data) if data else None

    def load_format_profile_for(self, version_id: str):
        """读取与某个版本关联的格式 Profile（没有关联返回 ``None``）。"""
        pointer = self._read_json(self.version_dir(version_id) / "format_profile.json")
        if not pointer or not pointer.get("profile_id"):
            return None
        profile = self.load_format_profile(str(pointer["profile_id"]))
        return profile

    # ---- 并发锁 ----
    @contextmanager
    def index_lock(self, timeout: float = LOCK_TIMEOUT):
        """项目级文件锁：并发索引同一项目时串行化。

        锁是**尽力而为**：即使锁因异常未释放（超过 ``STALE_LOCK_SECONDS``），
        原子重命名发布仍保证不会产生半成品或覆盖。
        """
        self.root.mkdir(parents=True, exist_ok=True)
        lock_path = self.root / ".index.lock"
        deadline = time.time() + timeout
        while True:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, f"{os.getpid()}".encode("ascii"))
                finally:
                    os.close(fd)
                break
            except FileExistsError:
                try:
                    age = time.time() - lock_path.stat().st_mtime
                    if age > STALE_LOCK_SECONDS:
                        lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.time() > deadline:
                    raise TimeoutError(f"等待索引锁超时（{timeout}s）：{lock_path}")
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    # ---- Node 分卷映射（P0-1D）----
    @property
    def volume_mappings_dir(self) -> Path:
        return self.root / "volume_mappings"

    def save_volume_mapping(self, version_id: str, payload: dict) -> Path:
        """保存某一版本的 Node 分卷映射。

        映射依赖外部的 ``vol-NN.txt``，不是版本自身的派生物，所以放在版本目录**之外**
        （版本目录发布后不可变），按版本各存一份、覆盖更新。
        """
        return self._write_json(self.volume_mappings_dir / f"{version_id}.json",
                                {"novel_version_id": version_id, **payload})

    def load_volume_mapping(self, version_id: str) -> dict | None:
        return self._read_json(self.volume_mappings_dir / f"{version_id}.json")

    # ---- 检索索引（P3，派生数据，与分卷映射同理放版本目录外、覆盖更新） ----
    @property
    def retrieval_dir(self) -> Path:
        return self.root / "retrieval"

    def retrieval_index_path(self, version_id: str) -> Path:
        return self.retrieval_dir / f"{version_id}.json"

    def save_retrieval_index(self, version_id: str, payload: dict) -> Path:
        return self._write_json(self.retrieval_index_path(version_id),
                                {"novel_version_id": version_id, **payload})

    # ---- 通用 JSON 读写 ----
    def write_json(self, path: Path, data) -> Path:
        """原子写 JSON。理解层等派生数据复用同一套写纪律，不各写各的。"""
        return self._write_json(path, data)

    def read_json(self, path: Path):
        """读 JSON；不存在或损坏返回 ``None``（损坏会记 warning，不抛）。"""
        return self._read_json(path)

    # ---- 内部 ----
    @staticmethod
    def _write_json(path: Path, data: dict) -> Path:
        """原子写 JSON。

        临时文件名必须**每次唯一**（pid + 线程 id）：固定名字会让并发写入互相
        抢占同一个 tmp 文件，Windows 上直接报"另一个程序正在使用此文件"。
        replace 遇到 Windows 共享冲突时短暂重试——最后一个写入者获胜，
        对可变状态文件（index_state / current）这是正确语义。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(
            f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            for attempt in range(6):
                try:
                    tmp.replace(path)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return path

    @staticmethod
    def _read_json(path: Path) -> dict | None:
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            log.warning("读取 %s 失败：%s", path, e)
            return None
