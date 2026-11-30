# -*- coding: utf-8 -*-
"""NovelEntity 注册表（P1-1 声明 / P1-4 消歧）。

理解层用自己的实体 ID（``NCHAR_* / NLOC_* / NPROP_* / NEVT_*``），
与业务资产 ID（``C001 / S01 / P01``）**解耦**——后者要等五阶段产出，
理解层若依赖它们就形成循环依赖（契约 §3.4）。

**模型不产生实体 ID。** 模型在每个单元里用 ``entity_key`` 指代实体
（"白素贞"），并声明它的类型、正名与别名；全局 ID 由本模块按
"单元顺序 × 声明顺序"确定性地分配：

- 同一本书、同样的各单元声明 → 同样的 ID（可重放）；
- 注册表可以随时从各单元的声明**整体重建**，代价是纯程序计算，不调模型。

**跨单元合并保持保守**（"不许硬塞进某实体"）。两条声明合并为同一候选实体，
只认两种强信号：

1. 同类型且**正名相同**；
2. 新声明的**正名**是既有实体的**别名**，或新声明的某个别名是既有实体的**正名**
   ——即"这一单元管她叫白娘子，而上一单元说过白素贞也叫白娘子"。

别名与别名的交集（两边都带"娘子"这种泛称）**不构成合并依据**；
同一别名指向多个实体时判为歧义，**不合并**，并记入 ``conflicts`` 上报。

**合并记录不覆盖历史**：被合并的实体留在注册表里，``resolution_status=merged``、
``merged_into`` 指向保留方，合并经过追加在保留方的 ``merge_history`` 里。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from novel_context.source.version import utc_now_iso
from novel_context.understanding.schema import (
    ENTITY_ID_PREFIXES,
    ENTITY_SCHEMA_REVISION,
    ENTITY_TYPES,
    NovelEntity,
    STATUS_CANDIDATE,
    is_entity_id,
)

MERGED = "merged"
SPLIT = "split"


@dataclass(frozen=True)
class EntityDeclaration:
    """模型对一个单元里某个实体的声明（**语义层**：只有 ``entity_key``，没有全局 ID）。"""
    entity_key: str = ""
    entity_type: str = ""
    canonical_name: str = ""
    aliases: tuple[str, ...] = ()
    role: str = ""
    summary: str = ""

    def to_dict(self) -> dict:
        return {
            "entity_key": self.entity_key, "entity_type": self.entity_type,
            "canonical_name": self.canonical_name, "aliases": list(self.aliases),
            "role": self.role, "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "EntityDeclaration":
        d = d or {}
        return cls(
            entity_key=str(d.get("entity_key") or "").strip(),
            entity_type=str(d.get("entity_type") or "").strip(),
            canonical_name=str(d.get("canonical_name") or "").strip(),
            aliases=tuple(sorted({str(a).strip() for a in (d.get("aliases") or ())
                                  if str(a).strip()})),
            role=str(d.get("role") or "").strip(),
            summary=str(d.get("summary") or "").strip(),
        )

    def problems(self) -> list[str]:
        out = []
        if not self.entity_key:
            out.append("entity_key 为空")
        if self.entity_type not in ENTITY_TYPES:
            out.append(f"entity_type 非法：{self.entity_type!r}")
        if not self.canonical_name:
            out.append("canonical_name 为空")
        return out


def declaration_problems(decl: dict) -> list[str]:
    """校验模型给的实体声明（非法声明不会被登记，问题返回给修复轮）。"""
    return EntityDeclaration.from_dict(decl).problems()


class EntityRegistry:
    """全书的小说实体注册表。"""

    def __init__(self):
        self.entities: dict[str, NovelEntity] = {}
        # (unit_id, entity_key) → entity_id：模型在每个单元里用的句柄 → 全局实体
        self.by_key: dict[tuple[str, str], str] = {}
        self.conflicts: list[dict] = []
        self.split_proposals: list[dict] = []
        # 已应用的模型合并请求（原文）。注册表随时会从各单元声明**整体重建**，
        # 不把这些请求留下，重建之后合并就悄悄丢了。
        self.applied_merges: list[dict] = []
        self._counters: dict[str, int] = {}

    # ---- 查询 ----
    def get(self, entity_id: str) -> NovelEntity | None:
        return self.entities.get(entity_id)

    def resolve(self, unit_id: str, entity_key: str) -> str | None:
        """模型句柄 → 全局实体 ID；该单元没声明过这个句柄返回 ``None``。"""
        return self.by_key.get((unit_id, str(entity_key or "").strip()))

    def types(self) -> dict[str, str]:
        return {eid: e.entity_type for eid, e in self.entities.items()}

    def live(self) -> list[NovelEntity]:
        """没被合并掉的实体（合并进别人的仍留在 ``entities`` 里，但不再单独引用）。"""
        return [e for e in self.entities.values()
                if e.resolution_status != MERGED or not e.merged_into]

    def root_of(self, entity_id: str) -> str:
        """沿 ``merged_into`` 找到最终保留的实体。"""
        seen: set[str] = set()
        cur = entity_id
        while cur in self.entities and cur not in seen:
            seen.add(cur)
            nxt = self.entities[cur].merged_into
            if not nxt:
                break
            cur = nxt
        return cur

    def unit_keys(self, unit_id: str) -> dict[str, str]:
        """某个单元里用过的全部句柄 → 实体 ID（按声明顺序）。"""
        out: dict[str, str] = {}
        for (uid, key), eid in self.by_key.items():
            if uid == unit_id:
                out.setdefault(key, eid)
        return out

    # ---- 登记 ----
    def declare(self, unit_id: str, decl: EntityDeclaration | dict) -> str:
        """登记一条声明，返回它对应的实体 ID。同一单元重复声明同一句柄 → 幂等。"""
        d = decl if isinstance(decl, EntityDeclaration) else EntityDeclaration.from_dict(decl)
        bad = d.problems()
        if bad:
            raise ValueError(f"非法实体声明：{bad}")
        hit = self.by_key.get((unit_id, d.entity_key))
        if hit:
            return hit

        note = ({"unit_id": unit_id, "role": d.role, "summary": d.summary}
                if (d.role or d.summary) else None)
        match_id = self._find_match(d, unit_id)
        if match_id is None:
            eid = self._new_id(d.entity_type)
            self.entities[eid] = NovelEntity(
                entity_id=eid, entity_type=d.entity_type,
                canonical_name=d.canonical_name, aliases=d.aliases,
                first_seen_unit_id=unit_id, resolution_status=STATUS_CANDIDATE,
                summaries=(note,) if note else (),
            )
        else:
            cur = self.entities[match_id]
            merged_aliases = tuple(sorted(set(cur.aliases) | set(d.aliases)))
            self.entities[match_id] = replace(
                cur, aliases=merged_aliases,
                summaries=cur.summaries + ((note,) if note else ()))
            eid = match_id
        self.by_key[(unit_id, d.entity_key)] = eid
        return eid

    def _new_id(self, entity_type: str) -> str:
        prefix = ENTITY_ID_PREFIXES[entity_type]
        self._counters[prefix] = self._counters.get(prefix, 0) + 1
        return f"{prefix}{self._counters[prefix]:03d}"

    def _find_match(self, d: EntityDeclaration, unit_id: str) -> str | None:
        """跨单元匹配。只认强信号；弱信号（别名∩别名）不算，歧义不合并。"""
        exact = [eid for eid, e in self.entities.items()
                 if e.entity_type == d.entity_type and e.canonical_name == d.canonical_name]
        if exact:
            return self.root_of(exact[0])

        alias_hits = []
        for eid, e in self.entities.items():
            if e.entity_type != d.entity_type:
                continue
            # 只拿**仍单独存在**的实体做别名匹配；已被合并的实体由 root_of 归并
            if e.resolution_status == MERGED and e.merged_into:
                continue
            if d.canonical_name and d.canonical_name in e.aliases:
                alias_hits.append(eid)
            elif any(a and a == e.canonical_name for a in d.aliases):
                alias_hits.append(eid)
        roots = sorted({self.root_of(x) for x in alias_hits})
        if len(roots) == 1:
            return roots[0]
        if len(roots) > 1:
            self.conflicts.append({
                "unit_id": unit_id, "entity_key": d.entity_key,
                "canonical_name": d.canonical_name, "aliases": list(d.aliases),
                "candidates": roots,
                "note": "正名/别名同时指向多个既有实体，无法确定——不合并，另立候选",
            })
        return None

    # ---- 绑定时回填 ----
    def attach(self, entity_id: str, *, mention_id: str | None = None,
               evidence_refs: tuple[str, ...] = ()) -> None:
        """把一条出处（出场 / 证据）挂到实体上。重复挂载幂等。"""
        e = self.entities.get(entity_id)
        if e is None:
            return
        mentions = e.mention_refs + ((mention_id,) if mention_id and
                                     mention_id not in e.mention_refs else ())
        refs = e.evidence_refs + tuple(r for r in evidence_refs if r not in e.evidence_refs)
        self.entities[entity_id] = replace(e, mention_refs=mentions, evidence_refs=refs)

    def clear_attachments(self) -> None:
        """重新绑定前清空出处（声明与合并记录不动）。"""
        for eid, e in list(self.entities.items()):
            self.entities[eid] = replace(e, mention_refs=(), evidence_refs=())

    # ---- 模型驱动的消歧（P1-4）----
    def apply_merges(self, merges: list[dict]) -> list[dict]:
        """应用一批合并。``merges`` 每项：``{"keep": id, "merged": [id…], "reason", "evidence_refs"}``。

        返回实际应用的记录。非法的合并（实体不存在、类型不同、自己并自己）**跳过并原样返回**
        ——由调用方作为告警上报，不静默吞掉。
        """
        applied: list[dict] = []
        for m in merges or []:
            if not isinstance(m, dict):
                continue
            keep_id = str(m.get("keep") or "")
            if self.entities.get(keep_id) is None:
                continue
            keep_id = self.root_of(keep_id)           # 保留方自己已被合并 → 顺着并到最终保留方
            keep = self.entities[keep_id]
            targets = [str(x) for x in (m.get("merged") or []) if x]
            if not targets:
                continue
            history = []
            for tid in targets:
                cur = self.entities.get(tid)
                if (cur is None or tid == keep_id or cur.resolution_status == MERGED
                        or cur.entity_type != keep.entity_type):
                    continue
                # 历史不覆盖：被合并的实体原样留着，只多记 merged_into
                self.entities[tid] = replace(
                    cur, resolution_status=MERGED, merged_into=keep_id)
                for key, eid in list(self.by_key.items()):
                    if eid == tid:
                        self.by_key[key] = keep_id
                keep = replace(
                    keep, aliases=tuple(sorted(set(keep.aliases) | set(cur.aliases))))
                history.append({
                    "merged_entity_id": tid, "canonical_name": cur.canonical_name,
                    "reason": str(m.get("reason") or ""),
                    "evidence_refs": [str(x) for x in (m.get("evidence_refs") or [])],
                    "merged_at": utc_now_iso(),
                })
            if history:
                self.entities[keep_id] = replace(
                    keep, merge_history=keep.merge_history + tuple(history))
                applied.append({"keep": keep_id, "merged": [h["merged_entity_id"] for h in history],
                                "reason": str(m.get("reason") or "")})
                self.applied_merges.append({
                    "keep": keep_id,
                    "merged": [h["merged_entity_id"] for h in history],
                    "reason": str(m.get("reason") or ""),
                    "evidence_refs": [str(x) for x in (m.get("evidence_refs") or [])],
                })
        return applied

    def replay_merges(self) -> list[dict]:
        """重建之后把已应用的合并重放一遍（请求里的实体已不存在时自然跳过）。"""
        requests, self.applied_merges = self.applied_merges, []
        return self.apply_merges(requests)

    def record_split_proposal(self, proposal: dict) -> None:
        """拆分提案**只登记不执行**：自动拆分需要逐条改写出场归属，首版不做，
        留给人工复核——实体保持原状，不冒充已拆分。"""
        self.split_proposals.append(dict(proposal))

    # ---- 持久化 ----
    def to_dict(self) -> dict:
        return {
            "schema_revision": ENTITY_SCHEMA_REVISION,
            "entities": [e.to_dict() for e in self.entities.values()],
            "keys": [
                {"unit_id": uid, "entity_key": key, "entity_id": eid}
                for (uid, key), eid in self.by_key.items()
            ],
            "conflicts": [dict(c) for c in self.conflicts],
            "split_proposals": [dict(p) for p in self.split_proposals],
            "applied_merges": [dict(m) for m in self.applied_merges],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "EntityRegistry":
        reg = cls()
        data = data or {}
        for e in data.get("entities") or []:
            ent = NovelEntity.from_dict(e)
            reg.entities[ent.entity_id] = ent
            prefix = ENTITY_ID_PREFIXES.get(ent.entity_type, "")
            if prefix and ent.entity_id.startswith(prefix):
                try:
                    n = int(ent.entity_id[len(prefix):])
                except ValueError:
                    continue
                reg._counters[prefix] = max(reg._counters.get(prefix, 0), n)
        for k in data.get("keys") or []:
            reg.by_key[(str(k.get("unit_id") or ""), str(k.get("entity_key") or ""))] = \
                str(k.get("entity_id") or "")
        reg.conflicts = [dict(c) for c in (data.get("conflicts") or [])]
        reg.split_proposals = [dict(p) for p in (data.get("split_proposals") or [])]
        reg.applied_merges = [dict(m) for m in (data.get("applied_merges") or [])]
        return reg


def validate_merge_request(merges, registry: EntityRegistry) -> list[str]:
    """校验模型给的合并请求，返回问题列表。"""
    out: list[str] = []
    for i, m in enumerate(merges or []):
        if not isinstance(m, dict):
            out.append(f"merges[{i}] 不是对象")
            continue
        keep = str(m.get("keep") or "")
        if not is_entity_id(keep) or registry.get(keep) is None:
            out.append(f"merges[{i}]：keep {keep!r} 不是注册表里的实体")
        for tid in m.get("merged") or []:
            t = str(tid)
            cur = registry.get(t)
            if not is_entity_id(t) or cur is None:
                out.append(f"merges[{i}]：待合并实体 {t!r} 不存在")
            elif t == keep:
                out.append(f"merges[{i}]：不能把实体并入自己")
            elif registry.get(keep) is not None and \
                    cur.entity_type != registry.get(keep).entity_type:
                out.append(f"merges[{i}]：{t} 与 {keep} 类型不同，不能合并")
    # 同一个实体被并进两个不同的保留方 → 自相矛盾
    claimed: dict[str, str] = {}
    for m in merges or []:
        if not isinstance(m, dict):
            continue
        keep = str(m.get("keep") or "")
        for tid in m.get("merged") or []:
            if tid in claimed and claimed[tid] != keep:
                out.append(f"{tid} 被要求同时并入 {claimed[tid]} 与 {keep}，自相矛盾")
            claimed[tid] = keep
    return out
