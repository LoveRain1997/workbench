# Novel Context Engine · 契约、审计与落地（合并版）

> 2026-11-30 文档整合：由四份同主题文档按时间线合并，原文未删改。
> 各部分内部对 `NOVEL_CONTEXT_ENGINE_*.md` 的引用，均指本文对应部分。
> **结论冲突时以「第一部分 · P1 数据契约 Rev.1.1（冻结版）」为准。**

| 部分 | 内容 | 状态 |
|---|---|---|
| 一 | P1 数据契约 Rev.1.1 | 冻结版，权威 |
| 二 | P0 审计与实施记录 | 已实施（P0-1A~E） |
| 三 | 格式侦察契约（P0-1E） | 已实现，真实 LLM 未实测 |
| 四 | 落地计划与阶段划分 | 历史规划，进度以 STATUS.md 为准 |

---

## 第一部分 · P1 数据契约 Rev.1.1（冻结版）

> 实体/结构单位/证据/缓存/接口的最终契约。与其他部分冲突时以本部分为准。

原始文档：`NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md`

# Novel Context Engine — P1 数据契约 Rev.1.1（冻结版）

**版本**：Rev.1.1（Rev.1.0 经架构评审后修订）
**上一版**：`NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md` Rev.1.0 → 本文取代之

**Rev.1.1 修订了什么**（每条都有对应评审意见）：

| # | 修订 | 原因 |
| --- | --- | --- |
| 1 | Chapter → **Narrative Unit**（结构节点 + 分析单元） | Rev.1.0 假设小说一定有"章"；P0 审计证明真实样本的 9 个节点里**没有一个是章** |
| 2 | 新增 **NovelEntity**（独立小说实体 ID） | Rev.1.0 用下游资产 ID（C001/S01/P01），与五阶段形成**循环依赖** |
| 3 | 新增 **Evidence Resolver**（程序生成 Span） | 模型不能自己编造 span_id 与字符偏移 |
| 4 | 缓存键**去掉 source_version_id**，拆成语义缓存 + 版本绑定 | Rev.1.0 的缓存键会让单章修改**作废全书缓存** |
| 5 | CharacterState 知识语义修正（unaware/suspects/knows/undetermined），concealment 独立 | Rev.1.0 的 unknown 与 concealed 语义重叠 |
| 6 | Relation 增加实体类型与方向性 | 有向关系与对称关系混在一个枚举里，会产生自相矛盾的重复记录 |
| 7 | 明确 **Source Integrity vs Claim Support** 两个验证维度 | "引用是真的" ≠ "事实是真的"，必须拆开 |
| 8 | 实体计数 7 → **9**；`paragraph_range` → `paragraph_ids`；时间统一 UTC ISO 8601；dataclass ≠ Schema 验证 | 评审小修正 #1~#4 |

**配套文档**：`NOVEL_CONTEXT_ENGINE_P0_AUDIT.md`（P0 现状与缺口）、
`NOVEL_CONTEXT_ENGINE_FORMAT_DISCOVERY.md`（P0-1E 格式侦察契约）、
`NOVEL_CONTEXT_ENGINE_IMPL_PLAN.md`（整体路线）

> **实现状态（2026-11-27）**：P1-1 ~ P1-7 的代码与测试已落地（`novel_context/understanding/`），
> `novel_context` 全包 **225 条测试全过、0 条 xfail**。
> **P1-0 / P1-8 仍缺**（没有 ≥20 万字长篇样本，也没有独立人工标注的问题集）；
> **所有 LLM 步骤从未在真实模型上跑过**，只用假模型与脚本化模型验证过。
> 本文 §0 ~ §7 是**契约原文**，保持不动；实现与原文不一致的地方逐条列在 §8.2，不回改原文。

---

## 0. 五条不可协商的边界

1. **P1 只产出"候选引用"，不产出"已核验事实"。**
   `EvidenceRef.verification_status` 在 P1 恒为 `pending`；严格核验是 P2 的事。
2. **叙事顺序 ≠ 故事内时间。** 两者在数据上分开存，不允许用结构顺序推断故事时间。
3. **全书摘要不取代章节原文。** `GlobalStoryMap` 是导航层，
   每条跨单元结论都必须能指回具体单元的 `NarrativeUnitAnalysis` 与原文 Span。
4. **小说实体 ID ≠ 生产资产 ID。** 理解层用自己的 `NCHAR_* / NLOC_* / NPROP_* / NEVT_*`，
   与业务资产的映射在资产审核阶段建立（§4.3）。
5. **模型不产生坐标。** 模型只给 `paragraph_id + quote`，
   精确 Span 由程序生成（§3 Evidence Resolver）。

---

## 1. 分层与文件布局

```
projects/<pid>/novel_context/
  versions/<version_id>/            # P0（64 位 digest 目录）
    manifest.json  source.txt  source.raw  structure.json  spans/
  understanding/<version_id>/       # P1 新增
    global.json                     # GlobalStoryMap
    units/UNIT_ACT_001.json         # NarrativeUnitAnalysis
    entities.json                   # NovelEntity 注册表
    relations.json                  # 跨单元 Relation
    states.json                     # 跨单元 CharacterState
    evidence_refs.json              # EvidenceRef（引用候选）
    cache_index.json                # 语义缓存 + 依赖图（§6）
```

**版本绑定**：P1 每个产物都写 `novel_version_id`。
**跨版本不混用**：P2 读取时检查版本一致，否则判 `SOURCE_VERSION_MISMATCH`。

> 实际落盘比上面多几项（`units.json`、`reconciliation.json`、跨版本的 `_cache/` 与 `_raw/` 等），
> 完整布局见 §8.1「实施落点」。多出来的每一项都是为了"不静默"。

---

## 2. 三层结构单位（P0 已落地，P1 直接消费）

```
StructuralNode          P0：原文结构树（有层级，不等于章节）
├── document / section / body_root / appendix / character_reference
├── volume / act / chapter / scene
└── prologue / epilogue / extra / unknown_section

AnalysisUnit            P1：从结构节点派生的"一次分析的范围"
├── unit_id / unit_type / parent_node_id
├── source_range / paragraph_ids / unit_hash
└── （无结构的文本用 synthetic）

NarrativeUnitAnalysis   P1：一次分析的产物（替代 Rev.1.0 的 ChapterAnalysis）
```

**Analysis Unit 选择策略**（P1-1 实现，规则固定）：

1. 优先选**有明确叙事内容的最细结构节点**；
2. 父节点若存在多个内容子节点，**默认不重复分析父节点全文**；
3. 没有进一步结构的正文节点可作为分析单元；
4. 空标题、目录、人物介绍等节点**不能**自动成为剧情分析单元；
5. 完全没有结构的文本，允许按连续文本块建立临时单元，`unit_type=synthetic`。

> 策略 2 是关键：正文根下有五幕时，**分析五个幕，不分析正文根**——
> 否则同一段文字被分析两遍，成本翻倍且结论会重复。

---

## 3. 实体定义（9 类）

### 3.1 EvidenceRef（引用候选）

```json
{
  "evidence_ref_id": "EREF_010_0001",
  "span_id": "SPAN_251157529103",
  "unit_id": "UNIT_ACT_001",
  "paragraph_id": "PAR_031",
  "quote": "原文片段（逐字，相对规范化文本）",
  "evidence_role": "direct_evidence",
  "verification_status": "pending",
  "note": "支撑『白素贞得知身世』这一事实"
}
```

| `evidence_role` | 取值 |
| --- | --- |
| | `direct_evidence` / `supporting_evidence` / `contradicting_evidence` / `foreshadowing_evidence` / `reveal_evidence` / `context_evidence` |

**Evidence Resolver**（程序侧，P1-1 实现）：模型只产出
`paragraph_id + quote`，程序负责：

1. 校验 `paragraph_id` 存在；
2. 在该段落内精确定位 `quote`（逐字匹配，相对**规范化文本**）；
3. 处理重复引用与歧义（多处命中且无法消歧 → 报 `ambiguous`，**不猜**）；
4. 创建 Span（带 `quote_hash` + 前后锚点 + `source_version_id`）；
5. 产出 `EvidenceRef`（`verification_status=pending`）。

模型找不到精确引用时，允许产出 `unresolved_evidence` 警告，
**但不得补造原文位置**。

### 3.2 Evidence（正式实体，P2 建立，P1 先占位）

```json
{
  "evidence_id": "EVIDENCE_001",
  "evidence_ref_id": "EREF_010_0001",
  "span_id": "SPAN_251157529103",
  "fact_id": "FACT_010_003",
  "evidence_role": "direct_evidence",
  "source_integrity": {"status": "verified", "detail": ""},
  "claim_support": {"status": "supports", "reason": ""}
}
```

**两个验证维度必须分开**（Rev.1.1 §7）：

| 维度 | 问题 | 取值 |
| --- | --- | --- |
| `source_integrity` | 引用是真的吗？（版本、Span、Hash、逐字） | `verified` / `mismatch` / `stale` |
| `claim_support` | 这段原文**支持**这条事实吗？ | `supports` / `contradicts` / `insufficient` / `ambiguous` |

> "原文里确实有这句话" ≠ "原文证明她已经知道了"——
> 后者可能只能证明"有所怀疑"。**P2 不得把两者混为一谈。**

### 3.3 Fact（事实断言）

```json
{
  "fact_id": "FACT_010_003",
  "basis_type": "explicit",
  "description": "白素贞得知许仙并非凡人",
  "subject_entity_ids": ["NCHAR_001"],
  "object_entity_ids": ["NCHAR_002"],
  "predicate": "learns_identity_of",
  "evidence_refs": ["EREF_010_0001"],
  "confidence": 0.9,
  "status": "candidate"
}
```

| 字段 | 取值 | 规则 |
| --- | --- | --- |
| `basis_type` | `explicit` / `inferred` / `unresolved` | **事实依据类型**（不是解析状态）。`inferred` 不得被改写成 `explicit`；`unresolved` 表示原文没说，**保留未知** |
| `status` | `candidate` / `confirmed` / `contradicted` / `superseded` | **解析状态**，与 `basis_type` 正交。P1 只产出 `candidate`；`confirmed` 由 P2 核验后授予 |
| `confidence` | 0.0–1.0 | **模型自评，不等于真实性**。禁止仅凭 `confidence ≥ 0.95` 通过任何门 |

> Rev.1.0 用一个 `fact_type` 同时表达"事实性质"和"解析状态"，
> 导致 `unresolved` 既像依据类型又像状态。Rev.1.1 拆成 `basis_type` + `status`。

### 3.4 NovelEntity（小说实体）— **Rev.1.1 新增**

```json
{
  "entity_id": "NCHAR_001",
  "entity_type": "character",
  "canonical_name": "白素贞",
  "aliases": ["白娘子", "娘子"],
  "first_seen_unit_id": "UNIT_ACT_001",
  "mention_refs": ["MENT_001", "MENT_002"],
  "evidence_refs": ["EREF_001"],
  "resolution_status": "candidate"
}
```

| `entity_type` | ID 前缀 | 说明 |
| --- | --- | --- |
| `character` | `NCHAR_` | 人物 |
| `location` | `NLOC_` | 地点 |
| `prop` | `NPROP_` | 道具 |
| `event` | `NEVT_` | 事件（跨单元的稳定事件实体） |

| `resolution_status` | 含义 |
| --- | --- |
| `candidate` | 模型提出，尚未消歧 |
| `confirmed` | 已核对上下文 |
| `merged` | 与另一实体合并（**保留原实体与合并记录，不覆盖历史**） |
| `split` | 一个实体被拆成多个 |
| `unresolved` | 证据不足，**保留未知** |

**为什么必须独立于业务资产**：五阶段顺序是
`outline → characters → art → script → storyboard`，
而理解层在**生产阶段之前**建立全书认知——此时 `C001 / S01 / P01`
可能还不存在。若理解层依赖这些 ID，就形成循环依赖：

```
Novel Understanding → 需要 C001/S01/P01 → Characters/Art 才产出它们
                ↑                                  ↓
                └──────── Characters/Art 又依赖 Novel Understanding ┘
```

### 3.5 CharacterMention（角色出现）

```json
{
  "mention_id": "MENT_001",
  "unit_id": "UNIT_ACT_001",
  "paragraph_id": "PAR_031",
  "entity_id": "NCHAR_001",
  "surface_name": "白素贞",
  "matched_aliases": ["娘子"],
  "actions": ["推开门", "回头"],
  "state_hints": ["警觉"],
  "evidence_refs": ["EREF_010_0001"],
  "unresolved_entity": false
}
```

- `entity_id` 指向**小说实体**（不是 `C001`）。
- 无法归属的只填 `surface_name` 并标 `unresolved_entity: true`（**不许硬塞进某实体**）。

### 3.6 Event（事件）

```json
{
  "event_id": "EVT_001",
  "unit_id": "UNIT_ACT_001",
  "paragraph_ids": ["PAR_031", "PAR_032"],
  "event_type": "reveal",
  "description": "人物发现秘密",
  "participant_entity_ids": ["NCHAR_001", "NCHAR_002"],
  "location_entity_id": "NLOC_001",
  "prop_entity_ids": [],
  "narrative_order": 3,
  "story_time": {"kind": "unknown", "value": null, "anchor_event_id": null},
  "cause_event_ids": [],
  "consequence_event_ids": [],
  "facts": [],
  "evidence_refs": ["EREF_010_0001"],
  "status": "candidate"
}
```

**`narrative_order` 与 `story_time` 必须分开**：

| 字段 | 含义 |
| --- | --- |
| `narrative_order` | 叙述顺序 = 单元内出现次序。**仅表示"读者先看到哪一条"** |
| `story_time.kind` | `absolute` / `relative` / `relative_to_event` / `unknown` |
| `story_time.value` | 仅 `absolute` / `relative` 时有意义 |
| `story_time.anchor_event_id` | `relative_to_event` 时的锚点事件 |

`story_time.kind == "unknown"` 合法且常见——**原文没说的时间不许编**。

### 3.7 Relation（关系）— **Rev.1.1 增加方向性**

```json
{
  "relation_id": "REL_001",
  "source_entity_type": "event",
  "source_entity_id": "EVT_010",
  "target_entity_type": "event",
  "target_entity_id": "EVT_003",
  "relation_type": "foreshadows",
  "directionality": "directed",
  "status": "candidate",
  "confidence": 0.75,
  "cross_unit": true,
  "evidence_refs": ["EREF_010_0001", "EREF_003_0002"]
}
```

| `directionality` | 规则 |
| --- | --- |
| `directed` | 有方向：`caused_by` / `leads_to` / `foreshadows` / `reveals` / `holds` / `transferred_to` / `located_at` |
| `symmetric` | 对称：`allies_with` / `conflicts_with` / `sibling_of` |

**程序必须按方向性去重**：对称关系只存一条（按 entity_id 排序取字典序小的在前），
禁止出现 A→B 与 B→A 两条互相矛盾的记录。

| `status` | 语义 |
| --- | --- |
| `candidate` | 模型提出，尚未核对（P1 的常态） |
| `confirmed` | 已核对原文与上下文（**P2 授予**） |
| `contradicted` | 与其他单元证据冲突 |
| `unresolved` | 证据不足，**保留未知** |

### 3.8 CharacterState（人物状态）— **Rev.1.1 修正语义**

```json
{
  "state_id": "STATE_010",
  "entity_id": "NCHAR_001",
  "unit_id": "UNIT_ACT_001",
  "anchor_event_id": "EVT_010",
  "valid_from_event": "EVT_010",
  "valid_until_event": null,
  "knowledge": [
    {"knowledge_item_id": "KNOW_001", "topic": "许仙的真实身份",
     "knowledge_state": "suspects", "evidence_refs": ["EREF_010_0001"]}
  ],
  "concealment": {
    "is_concealed": true,
    "concealed_from_entity_ids": ["NCHAR_002"],
    "evidence_refs": ["EREF_010_0002"]
  },
  "emotional_state": "警觉",
  "held_prop_entity_ids": [],
  "relationships": [
    {"target_entity_id": "NCHAR_002", "relation": "师徒", "status": "candidate"}
  ],
  "evidence_refs": ["EREF_010_0001"],
  "status": "candidate"
}
```

**知识状态取值**（Rev.1.1 修正语义重叠）：

| `knowledge_state` | 含义 |
| --- | --- |
| `unaware` | **有证据表明**人物尚不知道 |
| `suspects` | 人物有所怀疑 |
| `knows` | 人物已经知道 |
| `undetermined` | **原文没有说明**人物是否知道 |

> Rev.1.0 的 `unknown` 无法区分"人物不知道"与"原文没说"——
> 前者需要证据，后者是证据缺失。现在拆开。
> `concealed`（知道但隐瞒）不再是知识状态，而是**人物对信息采取的行为**，
> 独立成 `concealment` 结构。

### 3.9 NarrativeUnitAnalysis（单元分析）— **替代 ChapterAnalysis**

```json
{
  "analysis_id": "ANA_001",
  "unit_id": "UNIT_ACT_001",
  "unit_type": "act",
  "unit_hash": "sha256:...",
  "novel_version_id": "NVL_...",
  "parser_version": "structure-v3",
  "overview": "本单元概要",
  "scenes": [
    {"scene_id": "SC_001", "paragraph_ids": ["PAR_031", "PAR_032"],
     "summary": "场景摘要", "evidence_refs": ["EREF_010_0001"]}
  ],
  "mentions": [],
  "events": [],
  "facts": [],
  "relations": [],
  "states": [],
  "foreshadowing_candidates": [{"description": "...", "evidence_refs": ["EREF_010_0002"]}],
  "reveals": [{"description": "...", "evidence_refs": ["EREF_010_0003"]}],
  "continuity_notes": ["许仙的药箱在上一单元是空的，这里是满的"],
  "open_questions": ["白素贞为何隐瞒身份"],
  "provenance": {},
  "warnings": []
}
```

- `unit_type` 取自结构节点类型（`act` / `chapter` / `section` / `synthetic` …）。
- `overview` 是**导航摘要**，不得替代 `events` / `facts` / `evidence_refs`。
- `unit_hash` 变化即意味着该单元分析失效。

### 3.10 GlobalStoryMap（全书理解）

```json
{
  "global_id": "GLOBAL_NVL_...",
  "novel_version_id": "NVL_...",
  "strategy": "chapter_rolling",
  "premise": "一句话故事前提",
  "major_arcs": [{"id": "ARC_1", "name": "...", "unit_refs": ["UNIT_ACT_001"], "evidence_refs": ["EREF_001"]}],
  "plot_stages": [{"stage": "setup", "unit_refs": ["UNIT_ACT_001"], "summary": "..."}],
  "main_conflicts": [{"description": "...", "participant_entity_ids": ["NCHAR_001"], "evidence_refs": ["EREF_010_0001"]}],
  "key_characters": [{"entity_id": "NCHAR_001", "role": "protagonist", "arc": "...",
                      "state_span": {"from": "STATE_001", "to": "STATE_030"}}],
  "important_events": [{"event_id": "EVT_010", "unit_id": "UNIT_ACT_001",
                         "description": "...", "evidence_refs": ["EREF_010_0001"]}],
  "relationship_overview": [{"source_entity_id": "NCHAR_001", "target_entity_id": "NCHAR_002",
                              "relation": "师徒", "changed_at": ["EVT_010"], "evidence_refs": ["EREF_010_0001"]}],
  "world_rules": [{"rule": "...", "evidence_refs": ["EREF_002_0001"]}],
  "major_locations": [{"entity_id": "NLOC_001", "name": "...", "first_unit_id": "UNIT_ACT_002"}],
  "important_objects": [{"entity_id": "NPROP_001", "name": "...", "first_unit_id": "UNIT_ACT_002",
                         "evidence_refs": ["EREF_002_0002"]}],
  "foreshadowing_map": [{"setup": {"event_id": "EVT_003", "unit_id": "UNIT_ACT_000"},
                          "payoff": {"event_id": "EVT_010", "unit_id": "UNIT_ACT_001"},
                          "status": "candidate", "evidence_refs": ["EREF_003_0001", "EREF_010_0001"]}],
  "unresolved_questions": ["作者是否在别处说明过原因"],
  "contradictions": [{"description": "两单元对同一设定说法不同",
                       "evidence_refs": ["EREF_003_0003", "EREF_020_0001"]}],
  "unit_refs": ["UNIT_ACT_001", "UNIT_ACT_002"],
  "coverage": {"units_total": 120, "units_analyzed": 120, "units_missing": []},
  "provenance": {}
}
```

每条跨单元结论都必须带 `evidence_refs` 或 `unit_refs`，能被 P2 一路回溯到原文 Span。
`coverage.units_missing` 显式记录没读到的单元——**不许假装全书都读了**。

---

## 4. 生产资产映射（Rev.1.1 新增）

### 4.1 映射表

```json
{
  "mapping_id": "MAP_001",
  "novel_entity_id": "NCHAR_001",
  "asset_ref": {"asset_type": "character", "asset_id": "C001"},
  "mapping_status": "approved",
  "created_at": "2026-11-26T06:00:00Z"
}
```

| `mapping_status` | 含义 |
| --- | --- |
| `proposed` | 系统建议（模型或规则提出） |
| `approved` | 人工审核通过 |
| `rejected` | 审核否决 |
| `superseded` | 被另一条映射取代 |

### 4.2 映射时机与规则

- **映射在业务资产审核时建立**，不在全书理解时强制建立；
- 两套 ID **不需要相同，也不应该强求相同**；
- `Characters` 负责形成正式角色资产，`Art` 负责场景与道具资产；
- `Script` / `Storyboard` 同时使用业务资产 ID 与对应的小说事实关系；
- 资产层引用理解层结论时，通过 `novel_entity_id` 反查，**不通过 ID 相同来隐式关联**。

### 4.3 为什么这条边界重要

它决定了**小说理解层能不能在现有五阶段之前独立建立**。
没有这条边界，理解层要么等资产（顺序错），要么抢用资产 ID（数据层与业务层混淆）。

---

## 5. Provenance（每项分析都可追溯）

```json
{
  "analysis_type": "unit_reading",
  "model_id": "nvidia/nemotron-3.5-lightning:free",
  "provider_id": "openrouter",
  "prompt_revision": "unit-reader-v1",
  "prompt_sha256": "sha256:...",
  "schema_revision": "narrative-unit-analysis-v1",
  "generation_config": {"temperature": 0.2, "max_tokens": 32000, "seed": null},
  "token_usage": {"input": 0, "output": 0},
  "novel_version_id": "NVL_...",
  "created_at": "2026-11-26T06:00:00Z"
}
```

- **四个必填项**：`model_id` / `prompt_revision`(+hash) / `schema_revision` / `novel_version_id`；
- **时间统一 UTC ISO 8601**（`2026-11-26T06:00:00Z`），避免不同机器时区导致比较与重放问题；
- 缺任一项 → 该分析结果视为**不可重放**，P2 不得据此授予 `confirmed`。

> **dataclass ≠ Schema 验证。** dataclass 只保证字段存在；
> 枚举取值、引用完整性、字段间关系（`valid_from_event` 必属同一实体等）
> 必须由显式的运行时校验（JSON Schema 或严格校验函数）约束。
> `schema_revision` 集中定义，校验器与它绑定。

---

## 6. 缓存与增量（Rev.1.1 重构）

### 6.1 四层缓存

```
Semantic Analysis Cache   模型是否需要重新理解这个单元
Source Binding            理解结果如何绑定当前原文版本
Global Reconciliation Cache 跨单元关系是否需要重新校准
Artifact Manifest         当前项目使用的是哪一个版本的理解结果
```

### 6.2 语义缓存键（**不含 source_version_id**）

```
semantic_cache_key = sha256({
    "analysis_type":     analysis_type,
    "unit_hash":         canonical_unit_hash,
    "parser_version":    parser_version,
    "prompt_hash":       prompt_sha256,
    "schema_revision":   schema_revision,
    "model_id":          model_id,
    "generation_config": canonical_generation_config,
    "context_dependency_hash": context_dependency_hash,
})
```

**为什么去掉 `source_version_id`**：Rev.1.0 把它放进缓存键，导致
"改第 50 章 → 整本书版本变 → 100 个单元的缓存键全变 → 全书重跑"，
与"单章修改只重算该章"直接冲突。

| analysis_type | `unit_hash` | `context_dependency_hash` |
| --- | --- | --- |
| `unit_reading` | 该单元规范化正文的 sha256 | 空（**首版不引入全局上下文**） |
| `global_reading` | 全书规范化正文的 sha256 | 章节分析集合的聚合 hash |
| `global_reconciliation` | 全部单元分析集合的聚合 hash | 候选集合的聚合 hash |

> **首版 Unit Reader 不引入 GlobalStoryMap**：跨章信息交给 Reconciler。
> 否则全局理解一变，全部单元缓存失效——那正是 Rev.1.0 的问题换个形式重现。
> 若将来确实要引入，`context_dependency_hash` 必须随之变化。

### 6.3 版本绑定（Source Binding）

语义结果可复用，**原文证据必须重新绑定当前版本**：

```
V1 / UNIT_010
   ├── semantic_cache_key = AAA
   └── EvidenceRef → V1 Span

V2 / UNIT_010        （正文未变）
   ├── semantic_cache_key = AAA      ← 复用，不重跑模型
   └── EvidenceRef → V2 Span         ← 重新绑定
```

流程：

1. 新版本中单元正文未变 → 复用 `semantic_cache_key` 相同的语义分析；
2. 在新版本里**重新解析** Span（按新版本的 `paragraph_id` + `quote` 定位）；
3. 重新生成 `EvidenceRef` 的版本绑定；
4. 检查所有引用都指向新版本原文；
5. 形成新版本下的 Analysis Artifact。

> 若正文变了（`unit_hash` 变）→ 重新执行 Unit Reader。

### 6.4 依赖图：三类依赖分开

| 依赖类型 | 含义 | 例子 |
| --- | --- | --- |
| `analysis_dependency` | 某个分析任务实际读了什么 | Unit Reader 只读本单元原文 → 无跨单元依赖 |
| `relation_dependency` | 某条关系依赖哪些事件 | 伏笔关系依赖两个单元的事件 |
| `asset_dependency` | 哪个生产资产引用了哪些事实 | 角色卡引用了 `FACT_010` |

**不要把这三种合成一个简单的 `depends_on`**：那会让"改第五章"错误地作废第十章。

修改第五章的真实影响范围：

1. 第五章单元理解（`unit_hash` 变）；
2. 与第五章关联的关系候选（`relation_dependency`）；
3. 受影响的人物状态；
4. 涉及这些关系的全书校准结果。

**不一定**需要重新运行第十章的 Unit Reader。

```json
{
  "novel_version_id": "NVL_...",
  "units": {
    "UNIT_ACT_001": {"unit_hash": "sha256:...", "semantic_cache_key": "sha256:...",
                     "analysis_dependency": [], "status": "current"},
    "UNIT_ACT_002": {"unit_hash": "sha256:...", "semantic_cache_key": "sha256:...",
                     "analysis_dependency": ["UNIT_ACT_001"], "status": "dirty"}
  }
}
```

---

## 7. P1 服务接口草案

```python
# novel_context/understanding/service.py

def read_unit(novel, unit_id, *, provider, policy=None, force=False) -> NarrativeUnitAnalysis:
    """单元精读。语义缓存命中直接复用；原文绑定按当前版本重新生成。"""

def read_global(novel, *, provider, strategy="auto", policy=None, force=False) -> GlobalStoryMap:
    """全书理解。strategy=auto 按模型真实可用上下文自动选 full_context / unit_rolling。"""

def reconcile(novel, *, provider, candidate_scope=None, force=False) -> GlobalStoryMap:
    """跨单元校准。输出必须能回到单元证据。"""

def build_relations(novel, unit_ids=None, *, provider) -> list[Relation]:
    """跨单元关系识别（伏笔 / 因果 / 道具流转）。按方向性去重。"""

def extract_states(novel, unit_ids=None, *, provider) -> list[CharacterState]:
    """人物状态抽取（带事件锚点与证据）。"""

def resolve_entities(novel, *, provider, unit_ids=None) -> list[NovelEntity]:
    """实体消歧（合并 / 拆分 / 保留 unresolved），保留合并记录不覆盖历史。"""

def rebind_evidence(novel, unit_id, analysis) -> NarrativeUnitAnalysis:
    """把复用的语义分析重新绑定到当前版本的原文证据。"""

def changed_units(old_novel, new_novel) -> list[str]:
    """比较两版原文，返回需要重新分析的单元集合。"""

def dirty_scope(relations, states, changed_ids) -> dict:
    """传播脏标记：哪些关系 / 状态 / 单元需要重算。"""
```

**接口边界**：

- 理解层**不**做检索——它只读"给它什么"，检索是 P3 的事；
- 理解层**不**核验证据——核验是 P2 的事；
- 理解层**不**产出业务资产——角色卡、美术、剧本仍是五阶段的产物；
- 理解层**不**改写原文——原文是唯一事实源；
- 理解层**不**产生坐标——坐标由 Evidence Resolver 生成。

---

## 8. 实施顺序（Rev.1.1）

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| **P0-1A** | 快照、三 Hash、版本身份、原子发布 | ✅ 已完成 |
| **P0-1B** | 结构树、标题正文分离、Span 版本绑定 | ✅ 已完成 |
| **P0-1C** | 版本错配检测 | ✅ 已完成 |
| **P0-1D** | Node Volume ↔ Python Structure 映射 | ✅ 已完成（2026-11-27） |
| **P0-1E** | LLM 格式侦察（Document Format Discovery） | ✅ 已完成（2026-11-27）；真实 LLM 通道待跑 |
| **P1-0** | 评测准备：长篇样本 + 人工标注问题集 | ⬜ **仍缺，阻塞 P1 验收** |
| **P1-1** | 契约骨架：9 类实体 + 校验器 + Analysis Unit 选择 + Evidence Resolver | ✅ 已完成 |
| **P1-2** | Unit Reader（逐单元精读，不引入全局上下文） | ✅ 已完成 |
| **P1-3** | Global Reader（双路径） | ✅ 已完成 |
| **P1-4** | 跨单元 Relation + NovelEntity 消歧 | ✅ 已完成 |
| **P1-5** | CharacterState（含知识状态与 concealment） | ✅ 已完成 |
| **P1-6** | Global Reconciliation | ✅ 已完成 |
| **P1-7** | 缓存分层 + 依赖图 + 证据重绑定 | ✅ 已完成 |
| **P1-8** | 评测执行 | ⬜ 阻塞于 P1-0（样本与标注集缺失） |

### 全局验收（每个任务都要满足）

- **可重放**：同一 `semantic_cache_key` 必须产出同一结果；
- **可追溯**：任一结论都能沿
  `GlobalStoryMap → NarrativeUnitAnalysis → EvidenceRef → Span → 原文` 走通；
- **可增量**：改一个单元不得作废无关单元的语义缓存；
- **不越界**：不改 `runner.py` / `registry.json` / 五阶段契约 / System Prompt 组装；
- **不越权**：P1 不产出 `confirmed`（那是 P2 的权限）；
- **不编造**：模型不产坐标；引用解析不出就报 `ambiguous` / `unresolved_evidence`；
- **不静默**：输出不合 schema → 修复轮；修后仍不合则记 `warnings` 并保留原始输出。

### 8.1 实施落点（2026-11-27）

契约里的每一条都已经在代码里有对应落点。下表是**代码位置 → 测试位置**的对照，
方便评审时逐条核对"契约写了、代码做了、测试锁住了"。

| 阶段 | 落点（模块） | 测试 |
| --- | --- | --- |
| P0-1D | `source/volume_mapping.py`——四种结果 `exact`/`partial`/`ambiguous`/`unmapped` + 整体覆盖统计 | `test_novel_context_volume_mapping.py`（15 条：A 四种结果 / B 卷边界 / C 文本基准不同 / D 读取与落盘） |
| P0-1E | `format/scanner.py` · `format/compiler.py` · `format/profile.py` · `format/discovery.py` · `format/samples.py` · `format/benchmark.py` | `test_novel_context_format.py`（63 条 + 1 条 opt-in） |
| P1-1 | `understanding/schema.py`（9 类实体 + 校验器）· `understanding/units.py`（Analysis Unit Builder）· `understanding/evidence.py`（Evidence Resolver）· `understanding/registry.py`（NovelEntity 声明） | `test_novel_context_understanding.py` A / B / C / D 节 |
| P1-2 | `understanding/unit_reader.py`（逐单元精读）· `understanding/binding.py`（语义分析 → 绑定到具体版本） | 同上 E 节 |
| P1-3 | `understanding/global_reader.py`（双路径 `full_context` / `unit_rolling`，放不下就 `ContextBudgetExceeded`） | 同上 G 节 |
| P1-4 | `understanding/relations.py`（跨单元关系）· `understanding/registry.py`（消歧轮） | 同上 C / F 节 |
| P1-5 | `understanding/states.py`（知识状态与 concealment + 跨单元状态链） | 同上 H 节 |
| P1-6 | `understanding/reconciler.py`（跨单元校准） | 同上 I 节 |
| P1-7 | `understanding/cache.py`（语义缓存键 + 依赖图）· `understanding/store.py`（产物布局）· `understanding/service.py`（增量编排） | 同上 E 节（缓存部分） |
| 服务面 | `understanding/service.py`——`understand()` 的步骤顺序固定为 `units → entities → relations → states → global → reconcile` | 同上 |

**产物布局**（`understanding/store.py`；契约 §1 的实际形态）：

```
projects/<pid>/novel_context/
  versions/<version_id>/            # P0：原文、结构、Span（发布后不可变）
    manifest.json  source.txt  source.raw  structure.json  spans/
    format_profile.json             #   指针：这个版本关联的格式 Profile（若有）
  format_profiles/<profile_id>.json # P0-1E：格式 Profile（内容寻址）
  volume_mappings/<version_id>.json # P0-1D：Node 分卷映射（依赖外部分卷文件，所以不进版本目录）
  understanding/<version_id>/       # P1：绑定到**具体版本**的理解产物
    units.json                      #   单元清单 + 未覆盖正文 + 混入的目录行 + 策略
    units/UNIT_ACT_001.json         #   NarrativeUnitAnalysis（含该单元的 EvidenceRef 表）
    global.json                     #   GlobalStoryMap
    entities.json                   #   NovelEntity 注册表（合并记录、拆分提案、别名歧义都在）
    relations.json                  #   跨单元 Relation
    states.json                     #   人物状态（单元内的已串链 + 跨单元的）
    evidence_refs.json              #   EvidenceRef（引用候选，pending）
    reconciliation.json             #   全书校准报告
    cache_index.json                #   语义缓存键 + 依赖图 + 状态
  understanding/_cache/<analysis_type>/<key>.json   # 语义缓存：**不属于任何版本**
  understanding/_raw/<version_id>/…                 # 模型每一轮的原始输出（修复轮也留）
```

比契约 §1 多出来的几项，每一项都是为了"不静默"：

- `units.json`——哪些正文没被当成单元、为什么（书名元信息、人物表、太短的容器前导……逐条写原因）；
- `reconciliation.json`——被回答的未决问题与答案。契约的 `GlobalStoryMap` 没有存放它们的栏位，
  不擅自给契约加字段，另存一份；
- `_raw/`——模型每一轮的原始输出。修复后仍不合 schema 的结论留在 `warnings` 里，原始输出在这里；
- `_cache/` 放在版本目录**之外**——§6.2 的直接后果：缓存键不含 `source_version_id`。

**回归（2026-11-27）**：`novel_context` 全包 **225 passed / 0 xfail**，
另有 2 条 opt-in 的真实 LLM 用例默认不选（`pytest.ini` 的 `llm` 标记）。

### 8.2 实现与契约原文的落点差异（逐条）

§0 ~ §7 是契约原文，下面是实现对它做的**解释、补全或偏离**。读代码时以这一节为准。

**模型看到的段落号是单元内相对编号，不是全书的 `PAR_xxx`**

§0 第 5 条写"模型只给 `paragraph_id + quote`"。实现里模型看到的是 `[P01]`、`[P02]`…
（单元内从 1 起的相对编号），程序换算成全书唯一的 `PAR_xxx` 写进 `EvidenceRef.paragraph_id`。
原因：全书段落号按位置编号，前面插入一段后面全部平移；如果提示词里带全书段落号，
单元的提示词就与位置有关，"可重放"（同一缓存键对应同一提示词）和"可增量"都守不住。

**ID 全部由程序按"单元序号 + 单元内序号"分配**

| 对象 | 单元内 | 跨单元 |
| --- | --- | --- |
| 分析 / 场景 / 出场 / 事件 / 事实 | `ANA_001` / `SC_001_001` / `MENT_001_001` / `EVT_001_001` / `FACT_001_001` | — |
| EvidenceRef | `EREF_001_0001`（单元序号 3 位 + 序号 4 位） | — |
| 关系 | `REL_001_001` | `RELX_<内容哈希 12 位>` |
| 人物状态 / 认知条目 | `STATE_001_001` / `KNOW_001_001_01` | `STATE_X_<哈希>` / `KNOW_X_<哈希>` |

模型只给单元内的句柄：`entity_key`（实体）、证据的 `key`、事件的 `order`。
实体 ID（`NCHAR_001` …）由注册表按"单元顺序 × 声明顺序"确定性地分配，可以随时整体重建。

**`Event.facts` 存的是 `fact_id`**，指向同一份 `NarrativeUnitAnalysis.facts`（事实平铺在单元分析上，
事件通过 ID 引用，不嵌套重复）。

**`NarrativeUnitAnalysis` 多一张 `evidence_refs` 表**：该单元的全部 EvidenceRef 对象；
其余各项里的 `evidence_refs` 字段都是指向这张表的 ID。另带 `semantic_cache_key`（§6）。

**Evidence Resolver 的定位结果有六种**，比 §3.1 的描述更细：
`resolved`（指定段落内唯一命中）、`resolved_in_unit`（模型把段落号写错了，但在本单元正文内唯一命中——
位置是逐字验证过的，段落号由程序改正并告警）、`ambiguous`（多处命中，**不猜**）、
`not_found`、`bad_paragraph`、`empty_quote`。后四种不产出 EvidenceRef，只留告警。
程序会补一类**它自己能核验**的出处：某次出场没有任何已解析证据时，若出场名在该段里逐字唯一出现，
据此生成一条 `context_evidence`，并在 `note` 里写明是程序定位的。

**程序不给没有锚点的结论发证据**：跨单元关系、跨单元状态、全书理解、校准这四步，
模型只引用事件 / 实体 / 单元的 ID，**不直接引用原文**——证据由程序从被引用的事件上取。
给不出依据事件、或依据全在同一个单元的"跨单元"结论，一律不成立，原因逐条写进 `warnings`。

**§3.10 的 `"strategy": "chapter_rolling"` 是笔误**（§7 的服务签名写的是 `unit_rolling`）。
实现的取值是 `full_context` / `unit_rolling`，`auto` 按模型档案声明的上下文大小自动选；
显式要求 `full_context` 却放不下时抛 `ContextBudgetExceeded`，不悄悄换策略。

**`foreshadowing_map` 与 `contradictions` 不是 Global Reader 产生的**：
前者来自跨单元关系里的伏笔配对，后者来自全书校准。只跑 Global Reader 时这两栏是空的。

**P1-4 的实体消歧分两层**。程序层只认两种强信号：同类型且正名相同；新声明的正名是既有实体的别名
（或反之）。别名与别名的交集（两边都带"娘子"这种泛称）**不构成合并依据**；
同一别名指向多个实体时判为歧义，不合并，记入 `conflicts` 上报。
模型层只能**提议**合并，请求先过 `validate_merge_request`，通过的才应用；
拆分只登记提案，首版不自动执行。被合并的实体原样留在注册表里（`merged_into` + `merge_history`）。

**P1-5 的状态串链是程序做的**：某状态没写"有效到哪"时，接到该人物**下一个被记录的状态**为止。
原文只说了"从某事件起"，"直到下一个状态为止"是程序按叙述顺序接出来的导航性候选，
不改变任何原文断言；跨单元补出来的状态 `origin` 记为 `state_extraction`，并用
`validate_cross_unit_state` 单独校验（它不在任何单元分析里）。

**§6.2 的缓存表只列了三种分析类型**，实现有六种（另加 `relation_building` / `state_extraction` /
`entity_resolution`）。有两个步骤**自己的输出会改变自己的输入**——实体消歧轮（合并之后实体表就变了）
和全书校准（校准后的图替换了原图）。它们不能用缓存键判断"做过没有"，否则每调一次都会再去问模型、
永远收敛不到 0 次调用；实现看的是图上记着的单元分析指纹（`unit_fingerprint`）。

**§6.4 的三类依赖**：`analysis_dependency` 与关系依赖已经落进数据——
每条跨单元关系 / 状态都带 `dependency_unit_ids`，`dirty_scope` 据此传播脏标记；
`asset_dependency` 要等 P2 有了生产资产引用才有东西可记，暂未实现。

**§7 的服务签名与实际一致，补了三个入口**：`read_units`（批量，只重建一次注册表——
比逐个调 `read_unit` 快得多，长书应当用它）、`understand`（编排：单元 → 实体消歧 → 跨单元关系 →
人物状态 → 全书 → 校准，返回每一步的产物数量与**模型调用总次数**）；
`provider` 既可以传 `llm.yaml` 的档案字典，也可以传 `ModelGateway` 或任意 callable（测试用假模型）。

### 8.3 全局验收 → 锁住它的证据

"每个任务都要满足"的七条，逐条对到测试上（`test_novel_context_understanding.py`，除非另注）。
**这些测试用的都是假模型**——它们证明的是程序的不变量，不是模型的表现。

| 验收 | 证据 |
| --- | --- |
| **可重放** | `test_second_run_makes_zero_llm_calls`（同输入 → 同结果、0 次调用）；`test_unit_prompt_and_cache_key_are_position_independent`（提示词与缓存键都不含位置、不含版本号） |
| **可追溯** | `_assert_traceable`（E 节每条端到端用例都调：EvidenceRef → Span → 原文逐字走通）；`_global_drops`（G 节：全书理解的每条结论都带真实证据）；真实书上的独立复核脚本 `temp/nce_audit/smoke_understand.py` |
| **可增量** | `test_changing_one_unit_only_rereads_that_unit`（改第二幕只重跑第二幕，第一幕语义复用、证据按新版本重绑）；`test_shifting_positions_neither_rereads_nor_changes_the_semantic_key`（位置平移 0 次调用）；`test_dirty_scope_propagates_only_through_declared_dependencies` |
| **不越界** | 全仓检索：没有任何包外模块依赖 `novel_context`；`runner.py` / `registry.json` / 五阶段契约 / System Prompt 组装本次一行未动（工作区里 `runner.py` 的未提交改动早于本次工作） |
| **不越权** | `test_validator_rejects_contract_violations`（`confirmed`、非 `pending` 各被校验器拒绝）；`test_states_are_chained_across_units_without_calling_a_model`（串链后的状态仍是 `candidate`） |
| **不编造** | `test_resolver_never_fabricates_a_position`；`test_unfixable_quote_leaves_no_fabricated_position`；`test_model_cannot_inject_coordinates_or_global_ids`；`test_cross_unit_relations_take_their_evidence_from_cited_events`；`test_cross_unit_states_are_anchored_to_events_the_character_takes_part_in`；`test_reconcile_keeps_only_two_sided_contradictions` |
| **不静默** | `test_repair_round_fixes_unresolvable_quotes`；`test_stale_quote_for_a_changed_unit_triggers_a_repair_round`（修不好就留告警与每一轮的原始输出）；`test_benchmark_reports_blind_spots_instead_of_hiding_thems`（格式测试） |

### 8.4 已知限制（实现层面的，不是契约的）

- **只重跑 Global Reader 会覆盖校准结果**：`reconcile` 把校准后的图写进 `global.json`；
  之后再单独跑一次 `read_global`，`global.json` 会被未校准的图覆盖
  （`reconciliation.json` 仍在）。要保留校准结果，请跑完整的 `understand` 或再跑一次 `reconcile`。
- **每次 `sync()` 都会把所有已有单元重新绑定一遍**（纯程序计算，不调模型），
  因为任何一个单元的增改都可能让后面的实体 ID 平移。逐个调 `read_unit` 是 O(n²) 的；
  长书请用 `read_units` / `understand`，它们只同步一次。
- **跨单元步骤的缓存键依赖单元 ID 与实体 ID**，而这两者按位置 / 顺序编号。
  在书的前面插入一个单元，会让跨单元关系、人物状态、全书理解、校准全部重算
  （单元精读不受影响）。这与 §6.2 对 `global_reading` 的定义一致，但值得知道。
- **Unit Reader 的 `continuity_notes` 看不到其他单元**——首版不引入全局上下文，
  所以它只能记"本单元内部前后不一致"或"需要在别处核对的点"，真正的跨单元矛盾要靠校准那一步。

> ⚠️ **P1 代码落地 ≠ P1 验收通过**。P1-8（评测执行）仍被 P1-0 阻塞：
> 仓库内没有 ≥20 万字长篇样本，也没有独立人工标注的问题集。
> 上表证明的是"契约被实现了、被测试锁住了"，**不是**"理解质量达标了"。

---

## 9. 已知阻塞

| 依赖 | 状态 | 说明 |
| --- | --- | --- |
| P0 位置协议 + 版本管理 | ✅ 可用 | P0-1A/B/C 已落地；P0-1D/E 也已落地，全包 225 条测试全绿 |
| P0-1E 格式侦察 | ✅ 已实现 | Profile 驱动优先、固定规则兜底；**真实 LLM 通道从未跑过**（所有 LLM 步骤只用假模型验证） |
| 长篇样本（P1-0） | ❌ 缺失 | 仓库内最大样本 3,684 字符；**不补样本，P1 无法验收** |
| 人工标注问题集（P1-0） | ❌ 缺失 | 同上；五种格式的评测用的是**合成样本 + 手写真值**，不是独立人工标注 |
| Node 卷映射（P0-1D） | ✅ 已做 | 四种结果齐全；已用**真正的 Node** 交叉验证四种分卷形态 |
| 第二轮采样 | ⬜ 未实现 | 第一轮只看书的前两个候选单元；书中途换标题写法仍看不见 |
| 扫描器盲区 | ⬜ 已知 | 形似标题但扫描器不报候选的行（如错别字标题「弟五章」）整条链路都看不见 |


---

## 第二部分 · P0 审计与实施记录

> 原文版本与定位层的审计、确定性缺陷清单 F-01~F-10、P0-1A~E 实施记录。

原始文档：`NOVEL_CONTEXT_ENGINE_P0_AUDIT.md`

# Novel Context Engine — P0 补充审计报告

**审计对象**：`backend/novel_context/`（P0 原文版本与定位，首版实现）
**审计方式**：只读审计源码 + 新增测试 + 真机数据 + 与 Node 分卷技能实测对照
**审计时的约束**：只新增测试与文档，缺口以 strict-xfail 登记

**结论**：P0 的**位置协议层是可靠的**，但**版本管理与文件存储层存在 10 个确定性缺口**，
其中 4 个会直接导致「历史事实无法回溯」「版本身份失真」。

> ## 📌 P0-1 执行结果（本文档已更新至 2026-11-27）
>
> 审计后已实施 **P0-1A / P0-1B / P0-1C**，随后又完成 **P0-1D / P0-1E**（见 §6、§9）。
> **F-01 ~ F-15 的缺口登记全部关闭**，登记册 `tests/test_novel_context_p0_gaps.py` 已清空
> （现在只剩一条守卫测试：不许有未登记的 xfail）。
>
> > **「登记关闭」≠「已实测」**：F-15 的缺口登记已关闭（占位 xfail 换成了 opt-in 正式用例），
> > 但真实模型上**从未跑过**——下面表格如实分开记。
>
> | 缺口 | 状态 | 落地方式 |
> | --- | --- | --- |
> | F-01 无原文快照 | ✅ 已修 | 版本目录化 `versions/<version_id>/`，含 `source.txt` + `source.raw` |
> | F-02 短 hash 即身份 | ✅ 已修 | `version_id` = 完整 64 位 digest；`display_id` = `NVL_<12>` 仅显示 |
> | F-03 无 raw/decoded hash | ✅ 已修 | **三 Hash**：raw / decoded / canonical，版本身份用 raw |
> | F-04 结构无层级 | ✅ 已修 | 结构树 + `node_type` / `parent_id`（现在 13 种类型，新增 `scene`） |
> | F-05 标题计入正文段 | ✅ 已修 | 段落带 `is_heading` / `heading_level`，标题行不再混算 |
> | F-06 重定位版本绑错 | ✅ 已修 | `relocate_span(..., source_version_id=)`；不给版本则**不产出 Span** |
> | F-07 无法检测版本错配 | ✅ 已修 | `verify_span(..., source_version_id=)` → `SOURCE_VERSION_MISMATCH` |
> | F-08 发布非原子 | ✅ 已修 | 暂存区 → 回读校验 → **原子重命名**发布 → 最后更新 `current.json` |
> | F-09 非字节幂等 | ✅ 已修 | `manifest.json` **不可变**；可变状态移到 `index_state.json` |
> | F-10 Node 卷映射 | ✅ 已修 | `source/volume_mapping.py`：exact / partial / ambiguous / unmapped，定不准的不猜 |
> | F-11 结构层级未由格式侦察驱动 | ✅ 已修 | P0-1E：Profile 驱动的结构解析（`structure-v3-profile`），固定规则兜底 |
> | F-12 Analysis Unit 选择策略未实现 | ✅ 已修 | P1-1：`understanding/units.py`（见 P1 契约文档） |
> | F-13 场景分隔符未进结构树 | ✅ 已修 | 已编译的分隔符规则在结构树里占 `scene` 节点 |
> | F-14 五格式评测集与 7 项指标缺失 | ✅ 已建 | `format/benchmark.py`；合成样本 + 编写真值，**非独立人工标注** |
> | F-15 真实 LLM 通道未实测 | ✅ 已建（用例）· ⬜ **未实测** | opt-in 正式用例已备好（`pytest -m llm`，默认不选）；**用例存在 ≠ 跑过**——真实模型上尚未跑过 |
>
> 现状：**`novel_context` 全包 225 条测试全过、0 条 xfail**，ruff 全绿。
> 结构解析器版本：固定规则 `structure-v3`，Profile 驱动 `structure-v3-profile`。

---

## 1. 审计方法

| 手段 | 说明 |
| --- | --- |
| 源码审计 | 逐文件核对 `positions.py` / `source.version` / `source.structure` / `source.spans` / `source.store` / `service.py` |
| 新增测试 | `tests/test_novel_context_position_protocol.py`（17 条，位置协议补测） |
| 缺口登记 | `tests/test_novel_context_p0_gaps.py`（10 条 strict-xfail，把缺口变成可执行检查） |
| 真机数据 | `projects/原神穿越/book.txt`（3,684 字符） |
| 跨系统对照 | Node `novel-outline.mjs` 的 `detectChapters` / `chunkVolumes` 与 Python `structure.py` 同样本对跑 |

探针脚本（只读，不改实现；产物写临时目录，不碰真实项目）：`backend/temp/nce_audit/`

| 脚本 | 用途 |
| --- | --- |
| `probe_node_chunk.mjs` / `probe_py_structure.py` / `probe_p0_gaps.py` | 审计当时的三件套 |
| `smoke_understand.py` | 在真实《原神穿越》上走完整理解流水线（**脚本化假模型**走 CLI 路径），并独立复核磁盘上的证据 |
| `verify_volume_mapping.py` | 用**真正的 Node** 分四种形态分卷，再用 Python 映射回结构节点 |

---

## 2. §A 版本管理审计（10 项逐条核查）

| # | 审查项 | 结论 | 证据 |
| --- | --- | --- | --- |
| A-1 | 版本目录是否保存不可变原文快照 | ❌ **未保存** | `store.py:55-60` 只写版本元信息与结构索引；原文永远从 `book.txt` 现读（`service.py:30`） |
| A-2 | 旧版本在 `book.txt` 修改后是否仍能完整读取 | ❌ **不能** | 实测：改 `book.txt` 后旧版本记录仍在，但原文不可恢复（`probe_p0_gaps.py` → `old_original_text_recoverable: false`） |
| A-3 | 完整 SHA-256 是否用于内部版本身份 | ❌ **短 hash 即身份** | `version.py:67` `version_id_for()` 截断为 12 位；该 id 直接作为存储路径键（`store.py:56`） |
| A-4 | 原始文件 Hash 与解码文本 Hash 是否区分 | ❌ **只有一个** | `version.py:73` 只算规范化后文本的 sha256；无 raw hash |
| A-5 | 解码/BOM/换行/Unicode 处理是否固定且有版本记录 | ⚠️ **部分** | `positions.py:20` 有 `normalization_version`，但**没有 raw hash**（→ 规范化盲区，见 §3 F-03） |
| A-6 | Span 坐标是否绑定具体版本 | ✅ **是** | `spans.py:24` `EvidenceSpan.source_version_id` 必填 |
| A-7 | 旧 Span 重定位后是否保留历史记录 | ⚠️ **不覆盖，但版本绑定错了** | 重定位返回**新** span_id（偏移变了），不覆盖旧文件；但新 Span 沿用**旧** `source_version_id`（`spans.py:177`）→ F-06 |
| A-8 | 相同内容重复索引是否幂等 | ⚠️ **内容幂等，字节不幂等** | version_id 稳定；但 `created_at` 每次刷新（`version.py:73`）→ 版本文件字节每次都变 → F-09 |
| A-9 | 多进程同时索引是否可能产生半成品或覆盖 | ⚠️ **单文件安全，多文件不安全** | `store.py:101` 逐文件 tmp+replace（不会写坏单个文件），但版本元信息与结构**不是一个原子单元** → F-08 |
| A-10 | 文件写入中断后是否可能暴露不完整版本 | ⚠️ **读路径有兜底，直读路径没有** | `service.py:75` `load_indexed` 发现缺任一文件会重建；但直接调 `load_version` + `load_structure` 的调用方会看到不一致的一对 |

**小结**：A-1/A-2/A-3/A-4 四项为**必须补齐**（否则 P1/P2 生成的证据无法绑定稳定版本）；
A-5/A-7/A-8/A-9/A-10 为**工程加固**。

---

## 3. 确定性缺陷清单（F-01 ~ F-10）

> 每条都对应 `tests/test_novel_context_p0_gaps.py` 里的一条 strict-xfail 测试。
> 修复实现后，该测试会变成 XPASS(strict) 报错，提醒同步更新契约与文档。

### F-01 版本目录缺不可变原文快照 🔴 高

- **位置**：`source/store.py:55-60`（`save_version` / `save_structure`）、`service.py:30`（`read_source`）
- **现象**：版本只存元信息 + 偏移索引，原文永远指向用户当前的 `book.txt`。
- **后果**：用户改小说后，**旧版本原文不可读**，旧版本证据无法核验，
  「某次剧本引用的是哪一版原文」只剩一个 hash，无法回溯内容。
- **最小修复**：
  1. `store.save_version(version, source_text)` 增加原文快照写入；
  2. 版本目录改为 `versions/<version_id>/`（含 `source.txt` / `manifest.json` / `structure.json` / `spans/`）；
  3. `read_source` 优先读版本快照，只有显式要求"最新原文"时才读 `book.txt`。

### F-02 内部版本身份用了 12 位短 hash 🟡 中

- **位置**：`source/version.py:67`
- **现象**：`version_id = "NVL_" + sha256[:12]`，且直接用作目录/文件名。
- **后果**：48 bit 空间在当前规模无实际碰撞风险，但**版本身份与显示名耦合**——
  一旦要按 digest 前缀做查找、或要支持多算法摘要，显示名即身份就会出问题。
- **最小修复**：拆成两个字段——`version_id`（内部身份 = 完整 64 位 digest）与
  `display_id`（= `NVL_<12位>`，仅用于人读与目录名）；存储路径用 `version_id`。

### F-03 未区分 raw_source_hash 与 decoded_text_hash 🔴 高

- **位置**：`source/version.py:73`（只算规范化文本 hash）、`positions.py:23`（`normalize_text`）
- **实测后果**（`probe_p0_gaps.py`）：

  | 输入 | version_id |
  | --- | --- |
  | LF 原文 | `NVL_82d68361690c` |
  | 同一原文换成 CRLF | `NVL_82d68361690c` |
  | 同一原文前面加 BOM | `NVL_82d68361690c` |

  **三种不同字节的文件映射到同一个版本**。换行/BOM/Unicode 形式变化**不产生新版本**，
  磁盘文件已变而版本身份未变——旧 Span 仍然"有效"，但它引用的位置已不属于磁盘上的文本。
- **最小修复（已按评审建议扩展为三 Hash）**：

  | 字段 | 计算对象 | 作用 |
  | --- | --- | --- |
  | `raw_source_hash` | 原始文件字节 | 判断用户上传的文件是否发生**任何**变化 → **版本身份用它** |
  | `decoded_text_hash` | 解码后、尚未规范化的文本 | 判断实际解码出的 Unicode 文本 |
  | `canonical_text_hash` | 规定规范化后的文本 | **位置 / 段落 / Span / 检索的坐标基准** |

  这样同时满足两件事：
  1. 改换行 / BOM / Unicode 形式 → **产生新版本**，文件修改历史不丢；
  2. 规范化后正文相同的两版 → **语义分析可复用**（不因换行变化重跑全书记忆）。

  > 附带约束：Evidence 所谓「逐字」= **相对规范化文本逐字一致**。
  > 除非额外维护位置映射，否则不能声称它与原始字节或未规范化文本完全相同。

### F-04 结构节点无层级与类型 🟠 中高

- **位置**：`source/structure.py:21`（`_CHAPTER_PATTERNS`）、`structure.py:150`（`_is_chapter_title`）
- **现象**：`_CHAPTER_PATTERNS` 是**扁平正则**，命中的行一律当作"章节"。
  真机《原神穿越》9 个节点分别是：书名 / 出场人物 / 故事正文 / 第一~五幕 / 附录——
  **没有一个是"第N章"**（该书根本没有 `第N章`）。
- **后果**：`CH001`~`CH009` 的语义完全不是"章"。P1 若按"章"做逐章理解，
  会把"出场人物"当成一章去精读，把"第一幕"当成一章——**理解粒度与业务语义错位**。
- **最小修复**：改为**层级解析**——按 markdown 标题级别 + 中文编号词分类：

  | node_type | 判定依据 | 例 |
  | --- | --- | --- |
  | `document` | 文档首节点 / 一级标题 | `《和五位姐姐的悠闲一天》` |
  | `section` | 二级标题且非正文根 | `出场人物`、`这个故事适合测试 H3 的地方` |
  | `body_root` | 正文根节点 | `故事正文` |
  | `act` | `第N幕` | `第一幕：早晨，谁来叫你起床？` |
  | `chapter` | `第N章/回/节` | `第一章 渡口` |
  | `prologue_epilogue` | `楔子/序章/尾声/番外` | `楔子 雾` |
  | `unknown_section` | 无法归类 | 保留，不强行归类为章 |

  每个节点带 `node_type` / `parent_id` / `parser_version`，形成可嵌套的树。

### F-05 段落边界不区分标题与正文 🟡 中

- **位置**：`source/structure.py:191`（`segment_paragraphs`）
- **现象**：章节标题行本身被算作该章第 1 段。真机例：`CH002_P001` 的正文是
  `## **出场人物**`（标题行），不是正文。
- **后果**：按"首段/第 N 段"取证会取到标题；段落计数也会整体偏移。
- **最小修复**：段落增加 `is_heading` 标记与 `heading_level`；标题行不参与正文段落编号
  （或单列 `headings` 集合），章节正文段落从 P001 重新起编。

### F-06 重定位后的 Span 仍挂在旧版本 ID 上 🔴 高

- **位置**：`source/spans.py:177`（`relocate_span` → `make_span(..., source_version_id=span.source_version_id)`）
- **现象**：重定位在新原文里找到了正确区间，但新 Span 声明自己属于**旧版本**。
- **后果**：新坐标 + 旧版本身份 = **证据与版本自相矛盾**。P2 的 Source Gate
  若按 `source_version_id` 校验，会把这条证据判成"版本错配"，或（更糟）
  在不做版本校验时把新坐标挂到旧版本上，污染历史。
- **最小修复**：`relocate_span(new_text, span, *, source_version_id=...)` 增加参数，
  由调用方显式传入**新版本 id**；缺省时返回 `RelocationResult(status="relocated",
  span=None)` + 明确说明"未指定目标版本，不产出 Span"，
  **禁止静默沿用旧版本 id**。

### F-07 无法检测原文版本错配 🟠 中高

- **位置**：`source/spans.py:120`（`verify_span(text, span)`）
- **现象**：`verify_span` 只比对"文本 vs 引用"，**不校验"这份文本是不是 span 所属版本"**。
- **后果**：设计 §11.1 的 `SOURCE_VERSION_MISMATCH` 失败码**没有实现**。
  用旧版本原文去校验新版本 Span 时，只要文字碰巧对得上就会通过。
- **最小修复**：`verify_span(text, span, *, source_version_id=None)`；
  传入当前版本 id 时先比对 `span.source_version_id`，不一致直接返回
  `SPAN_VERSION_MISMATCH`（对应设计里的 `SOURCE_VERSION_MISMATCH`）。

### F-08 版本目录缺少原子发布 / 完成标记 / current.json 🟠 中高

- **位置**：`source/store.py:55-62`（三个独立文件的写入）
- **现象**：版本元信息、结构、Span 是**三次独立写入**，中间崩溃会留下半套。
  逐文件 tmp+replace 只保证"单个文件不会写坏"，不保证"版本作为一个整体可见"。
- **实测**：`probe_p0_gaps.py` 写入半截 `structure.json` 后，
  `load_structure` 返回 `None` 并记 warning（**不崩** ✓），
  `load_indexed` 自动重建（✓）——但**直接读 `load_version` + `load_structure`
  的调用方会看到不一致的一对**（谁读到取决于调用顺序）。
- **最小修复**（设计建议的发布协议）：
  1. 在 `.staging/<version_id>/` 写全部文件；
  2. 校验 hash 与结构自洽；
  3. 写完成标记；
  4. 原子重命名发布到 `versions/<version_id>/`；
  5. 最后更新 `current.json`（**最后一步**，未完成的版本永远不会被当作 active）。

### F-09 重复索引不是字节级幂等 🟡 中

- **位置**：`source/version.py:73`（`created_at=time.strftime(...)`）
- **现象**：同内容重复索引，version_id 与内容都稳定，但 `created_at` 每次刷新 →
  版本文件字节每次都变。
- **后果**：无法用"文件内容哈希"判断两次索引是否等价；缓存命中判断与
  "是否需要重建"逻辑会误判。
- **最小修复**：`created_at` 改为**首次创建时写入并复用**（读到已有版本记录则保留原值），
  另加 `last_indexed_at` 记录本次索引时间。

### F-10 Python 结构与 Node 分卷之间没有映射 🟠 中高

详见 §5。根因是 F-04（Python 侧节点语义不对）+ 两侧文本基准不同。

---

## 4. §B 位置协议补测结果

新增 `tests/test_novel_context_position_protocol.py`（17 条，全绿），覆盖审查要求的每一项：

| 审查要求 | 测试 | 结论 |
| --- | --- | --- |
| emoji 与补充平面字符 | `test_emoji_in_paragraph_offsets` | ✅ 段落偏移仍逐字回读正确 |
| UTF-16 代理对 | `test_utf16_roundtrip_never_splits_surrogate_pair` | ✅ 往返一致；从代理对中间切回会吸附到完整字符边界 |
| 组合字符 | `test_combining_marks_are_normalized_and_offsets_follow_normalized_text` | ✅ NFC 合并后长度变 1，偏移跟随规范化文本 |
| 中文与英文混合 | `test_mixed_chinese_english_paragraph_offsets` | ✅ |
| CRLF 与 LF | `test_crlf_and_lf_yield_identical_structure` | ✅ 结构与偏移完全一致 |
| BOM | `test_bom_does_not_shift_offsets` | ✅ 不产生偏移漂移 |
| 重复原文片段 | `test_anchor_disambiguates_when_window_boundaries_differ` | ✅ 锚点窗口不同 → 可消歧 |
| 前后锚点同时重复 | `test_both_anchors_duplicated_still_refuses_to_guess` | ✅ **报 ambiguous，不猜** |
| 原文删除后无法重定位 | `test_relocation_after_deletion_is_not_found` | ✅ `not_found` |
| 原文部分修改后的错误候选 | `test_relocation_after_partial_edit_is_drifted_not_wrong` | ✅ `drifted`，不给错误坐标 |
| 超长段落 | `test_very_long_paragraph_keeps_exact_offsets` | ✅ 5 万字单段偏移精确 |
| 空章节 / 无标题正文 | `test_chapter_heading_line_counts_as_first_paragraph` | ⚠️ **没有真正的空章**；标题行被算作正文段落（F-05） |
| 三种位置概念区分 | `test_three_coordinate_systems_are_distinct` / `test_byte_slice_of_emoji_is_not_valid_text` | ✅ code point / UTF-16 / UTF-8 字节明确分离 |

**补测未覆盖、仍需补的**（列入 §7 清单）：
- 锚点在**跨段边界**（锚点同时落在两个不同段落）时的评分行为；
- 超长单行（无换行、10 万字一行）的段落切分耗时与内存；
- `from_utf16_offsets` 传入**非法**（负数 / 超出长度）输入的边界行为；
- 位置协议在**非 Python 消费方**（前端 JS）的往返一致性（需要真实前端调用）。

---

## 5. §C Python Structure vs Node `stage_chunk` 对照（实测）

### 5.1 Node 侧语义（源码）

`novel-outline.mjs`：

| 位置 | 事实 |
| --- | --- |
| `:89-90` | `CHAPTER_RE` = `第[0-9零一二三四五六七八九十百千两]+[章回节卷部]` \| `楔子` \| `序章` \| `尾声` \| `番外` \| `Chapter\s+\d+` |
| `:97-103` | `detectChapters` 取正则命中行，返回 `{title, start}` |
| `:109` | `clean = text.replace(/\r\n/g,'\n').trim()` —— **两端 trim** |
| `:115-126` | 章节数 < 2 → **mode='size'**：按 20,000 字切、500 字重叠 |
| `:133-137` | mode='chapter'：每 15 章一卷，最多 60 卷 |
| `:1591-1600` | CLI `chunk` 只输出 `vol-NN.txt` 纯文本，**不记录原文偏移** |

### 5.2 同样本实测对照

| | Node `detectChapters` | Python `segment_chapters` |
| --- | --- | --- |
| **真实《原神穿越》**（3,684 字符） | **0 个** → `mode='size'` → 1 卷（全文） | **9 个**（全是 markdown 标题） |
| **混合标记样本**（楔子/序章/第N章/##幕/尾声/番外/Chapter N） | **11 个**（含 **4 个误报**：「第一章正文。」「第二章正文。」「尾声正文。」「番外正文。」——正文行以"第一章/尾声/番外"开头被当成标题） | **5 个** |

### 5.3 逐条回答

1. **Python 识别的节点是否全部是真正的章节？**
   ❌ **否。** 9 个节点分别是：书名（document）、出场人物（section）、
   故事正文（body_root）、第一~五幕（act）、H3 测试说明（section）。
   **没有一个是"章"。**该书本身没有 `第N章`。

2. **`故事正文` / `第一幕` 层级如何识别？**
   ❌ **当前完全不识别层级。** 只靠"标题行"正则（`structure.py:21`），
   markdown 的**级别信息被丢弃**——而级别恰恰是这本书记载语义的地方
   （`#` 文档 / `##` 章节 / `###` 幕）。

3. **Volume / Act / Chapter / Section 有无清晰区分？**
   ❌ **无。** 只有扁平的 `Chapter`（`structure.py:60`）。

4. **Node 分卷的原文范围如何映射到 Python 结构节点？**
   ⚠️ **对真实书无法映射。** Node 侧只有 1 个 `vol-00.txt`（全文），
   Python 侧有 9 个节点——是**包含关系，不是切分关系**。
   Node 产物**不记录偏移**（`:1599` 只写纯文本），所以只能靠内容匹配回推。
   对含 `第N章` 的书，Node 的卷边界 = 章首偏移，与 Python 的章边界理论上一致，
   但两侧**文本基准不同**（Node trim、Python 不 trim）→ 偏移对不上。

5. **是否存在两套结构对同一原文产生不同边界？**
   ✅ **是，两类差异：**
   - **(a) 文本基准差异**：Node `trim()` 两端，Python 只做 BOM/CRLF/NFC 规范化。
     实测混合样本 raw=135 / Node clean=134 / Python norm=135 → **首尾差 1 字符**。
   - **(b) 边界切分差异**：Node 只认 `第N章` 系；Python 还认 markdown 标题。
     对真实书，Node 完全不切（size 兜底），Python 切成 9 段——**边界完全不同**。

### 5.4 权威范围建议（不改动 Node 技能）

> 下表是审计当时的建议原文，保留作对照。表里"待 F-01 / F-04 修复后"的两处现在都已成立
> （见 §6、§9）；分卷到结构节点的映射也已落地，见表后的说明。

| 结构 | 负责者 | 权威范围 |
| --- | --- | --- |
| 小说原文 | Source Store | 唯一原文（**待 F-01 修复后含版本快照**） |
| 分卷 Volume | 现有 Node `stage_chunk` | 业务分卷（喂上下文用，**不含坐标权威**） |
| 标题与章节结构 | Python Structure | 原文定位结构（**待 F-04 修复后有层级**） |
| 自然段 Paragraph | Python Structure | 原文定位结构 |
| Retrieval Chunk | 后续 Retrieval 层 | 检索单位 |
| Evidence Span | Source Store | 精确原文位置 |

**不要求改 Node 技能**，只要求 Python 侧能给出
`Node 卷 → Python 节点` 的映射（按内容区间归并，映射关系可存可查）。

> ✅ 已落地（P0-1D，2026-11-27）：`novel_context/source/volume_mapping.py`。
> 映射按内容定位，结果分 `exact` / `partial` / `ambiguous` / `unmapped` 四种，定不准的不猜；
> 落盘在 `novel_context/volume_mappings/<version_id>.json`——放在版本目录**之外**，
> 因为映射依赖外部的分卷文件，不是版本自身的派生物。
>
> 顺带一个比 §5.3 当时量到的更严重的事实：那次的"文本基准差异"是在 135 字的混合样本上量的，
> 结论是"首尾差 1 字符"。真实《原神穿越》的行尾是损坏的 `\r\r\n`——
> Node 保留落单的 `\r`，Python 把它当换行，两侧相差 **195 个换行**，
> 逐字匹配只能对上开头 20 个字符。映射靠"行尾折叠"才对上，
> 并把定位依据如实记为 `line_endings_folded`，不冒充逐字命中。

---

## 6. 处置（已执行）

**P0-1（A ~ E 五个子批次全部完成）**：

| 子批次 | 内容 | 覆盖缺口 | 状态 |
| --- | --- | --- | --- |
| **P0-1A** | 版本目录化 + 不可变原文快照 + 三 Hash + 完整 digest 内部身份 + 原子发布 + 幂等 | F-01, F-02, F-03, F-08, F-09 | ✅ 已完成 |
| **P0-1B** | 结构层级化（node_type / parent_id）+ 标题/正文分离 + Span 版本重绑 | F-04, F-05, F-06 | ✅ 已完成 |
| **P0-1C** | 版本错配检测（`SOURCE_VERSION_MISMATCH`） | F-07 | ✅ 已完成 |
| **P0-1D** | Node 卷 ↔ Python 节点映射（`exact`/`partial`/`ambiguous`/`unmapped`） | F-10 | ✅ 已完成（2026-11-27） |
| **P0-1E** | LLM 格式侦察（Document Format Discovery） | F-11, F-13, F-14 | ✅ 已完成（2026-11-27）；F-15 真实 LLM 实测待跑 |

**P1 契约已按评审意见升级为 Rev.1.1**（见 `NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md`）：
契约不要求 P0-1 完成即可冻结——P1 产出的 `EvidenceRef` 指向 `span_id`，
P0-1 落地后 Span 自动带版本绑定；Rev.1.1 同时把"章节"降级为"分析单元"，
不再假设小说一定有章。P1-1 ~ P1-7 的代码与测试也已落地，见该文档 §8。

---

## 7. 测试清单（原"需要补测"清单的当前状态）

最初的 T-01 ~ T-15，以及后续新增的条目。⬜ 的仍是真缺口，不拿别的东西顶替。

| # | 用例 | 依赖 | 状态 |
| --- | --- | --- | --- |
| T-01 | 版本快照：改 `book.txt` 后旧版本原文仍可读且 hash 一致 | F-01 修复 | ✅ 已写 |
| T-02 | raw/decoded hash：BOM / CRLF 变化必须产生**不同**版本身份 | F-03 修复 | ✅ 已写 |
| T-03 | 幂等：同内容重复索引，版本文件字节完全一致 | F-09 修复 | ✅ 已写 |
| T-04 | 原子发布：模拟写入中断，不得出现"可见但不完整"的版本 | F-08 修复 | ✅ 已写 |
| T-05 | 并发：多个发布者同时索引同一项目，结果一致且无半成品 | F-08 修复 | ✅ 已写（4 线程） |
| T-06 | 层级：真实书解析出 document/section/body_root/act，**不得**出现 act 被当章 | F-04 修复 | ✅ 已写 |
| T-07 | 层级：`楔子/序章/尾声/番外` 被识别为独立节点（对齐 Node 语义） | F-04 修复 | ✅ 已写 |
| T-08 | Node 对齐：Node `detectChapters` 命中集与 Python 命中集的差异可枚举 | F-04 + 映射 | 🔶 **卷映射已做**（`test_novel_context_volume_mapping.py` 15 条，并用真实 Node 交叉验证 4/4）；`detectChapters` 那 4 类误报的**命中集差异枚举**仍未写成测试 |
| T-09 | 版本错配：用旧版本原文校验新版本 Span → `SOURCE_VERSION_MISMATCH` | F-07 修复 | ✅ 已写 |
| T-10 | 重定位版本绑定：重定位后的 Span `source_version_id` 为新版本 | F-06 修复 | ✅ 已写 |
| T-11 | 长篇真实样本：《原神穿越》之外的长篇（≥ 20 万字）索引性能与正确性 | 需准备样本 | ⬜ **仍缺样本**。测试里用到了 120 章的合成书，但它不是真实长篇，也远不到 20 万字 |
| T-12 | 前端往返：JS `slice` 切出的偏移与 Python code point 偏移一致 | 需前端调用 | ⬜ **仍缺环境** |
| T-13 | 三 Hash：raw / decoded / canonical 三者关系（BOM、CRLF 各自影响谁） | F-03 修复 | ✅ 已写 |
| T-14 | 结构可被 Profile 驱动（不再只靠固定规则） | P0-1E | ✅ 已写（`test_novel_context_format.py` E / I 节） |
| T-15 | Analysis Unit 选择策略（父节点不与子节点重复分析） | P1-1 | ✅ 已写（`test_novel_context_understanding.py` A 节） |
| T-16 | 五种文档格式 × 7 项指标 | P0-1E-6 | ✅ 已写（同上 J 节）；**合成样本 + 编写真值，不是独立人工标注** |
| T-17 | 真实 LLM 通道（格式发现 + 单元精读） | 可达的模型档案 | ⬜ opt-in 用例已备好，**尚未在真实模型上跑过** |
| T-18 | 语义缓存：同输入二次运行 0 次调用；改一个单元只重算该单元；位置平移不重读 | P1-7 | ✅ 已写（假模型，E 节） |
| T-19 | 可回溯：任一结论沿 EvidenceRef → Span → 原文走通 | P1-1 / P1-2 | ✅ 已写（含真实书的独立复核脚本 `temp/nce_audit/smoke_understand.py`） |
| T-20 | 第二轮采样（书中途换标题格式） | P0-1E | ⬜ **功能未实现**，无从写起（见格式侦察文档 §5） |

---

## 8. 结论分类（严格区分证据等级）

> 本节已按 2026-11-27 的实施结果更新。**"已证明"的部分现在包含修复后的行为**；
> 没证明的照旧列在"尚未验证"里，不往上挪。

**源码已经证明**
- 原文三态与三 Hash 分离；版本身份用 raw hash，显示名独立（F-02/F-03）
- 版本目录保存不可变原文快照（`source.txt` + `source.raw`）（F-01）
- 结构树有 `node_type` / `parent_id` / `heading_pattern`，13 种类型（新增 `scene`）（F-04）
- 标题行是独立标记的 heading 段落，不再混算进正文（F-05）
- 重定位必须显式指定目标版本，否则不产出 Span（F-06）
- `verify_span` 支持版本错配检测（F-07）
- 发布经暂存区 + 回读校验 + 原子重命名，`current.json` 最后更新（F-08）
- `manifest.json` 不可变，可变状态在 `index_state.json`（F-09）
- Node 卷 → Python 节点映射有四种结果，定不准的不猜（F-10）
- 模型**不能给正则**：只能选受限 `rule_type`，匹配器由程序模板生成（F-11）
- 叙事节点不会挂在人物表 / 附录下面；带页码的目录条目不是标题；
  `body_start` 只是锚；扁平的 `hierarchy` 不决定层级（`structure-v3`）

**测试已经证明**（`novel_context` 全包 **225 条全过、0 条 xfail**，ruff 全绿）
- 位置协议覆盖审查 §B 全部要求项（emoji / 代理对 / 组合字符 / CRLF / BOM /
  重复片段 / 锚点同重复 / 删除 / 部分修改 / 超长段 / 空章 / 无标题 / 三坐标分离）
- 锚点无法区分时**拒绝猜测**（报 ambiguous）
- 篡改原文必被程序判不通过（`SPAN_TEXT_MISMATCH`）
- 版本错配被独立报出（`SOURCE_VERSION_MISMATCH`），不伪装成内容不符
- 4 线程并发发布同一版本：不产生半成品，不互相覆盖
- 三种位置概念互不混用（code point / UTF-16 / UTF-8 字节）
- 五种文档格式 × 7 项指标：Profile 驱动路径**全部 100%**；固定规则的"非正文排除率"是 **70%**，
  两处在混合格式与不规范样本上（非 markdown 的"附录"、夹在正文里的目录）——是真实短板，如实保留
- 评测指标有牙齿：把一处格式判断改成通不过编译的规则，一致性掉下来，而该规则被如实登记
- 分卷映射：用**真正的 Node** 分四种形态（1 卷 / 15·15·10 三卷 / 引子归首卷 / 重叠 500 字）
  各跑一遍，全部精确映射；按章分卷时节点边界与卷边界**完全重合**
- 语义缓存：同输入二次运行 0 次模型调用；改一个单元只重算该单元；
  只在前置区域加字（位置平移）不触发任何重读
- 可回溯：任一结论沿 EvidenceRef → Span → 原文逐字走通；模型无法注入坐标或 ID
  （含直接给 `start_offset` / `span_id` / 未声明实体的尝试）
- P1 的"不越权"：任何 `status == confirmed` 都被校验器拒绝

**真实数据已经验证**
- 《原神穿越》索引：3,684 字符 / **9 个结构节点（document + character_reference
  + body_root + 5 act + section）** / 103 段，偏移逐字回读一致
- 真机重定位：插入 11 字符后旧 Span 定位失败并重新定位成功（`relocated`，指纹复核通过）
- 版本身份随字节变化：CRLF / BOM 变化**产生新版本**，而 canonical hash 不变
- Node 与 Python 同样本对照：真实书 Node 0 章 / Python 9 节点；混合样本 Node 11（含 4 误报）/ Python 5
- 真实《原神穿越》的 Node 分卷映射回 Python 结构：唯一的一卷覆盖全部 9 个节点
- 真实书上跑通完整理解流水线（脚本化假模型走 CLI 路径，固定规则与 `--discover` 两条路径）；
  独立复核脚本直接查磁盘，证据逐字回读一致
- **真实书的行尾是损坏的 `\r\r\n`**：规范化原文比 Node 的文本多 195 个换行，
  两侧行尾规范化不同（详见格式侦察文档 §6）

**尚未验证**
- **真实模型**的格式判断与精读质量——所有 LLM 步骤只用假模型和脚本化模型验证过；
  opt-in 用例从未在真实模型上跑过
- 长篇（≥ 20 万字）下的切分性能与内存表现——**仓库内没有长篇样本**
- 书中途更换标题写法（第一轮采样只看书的前两个单元；第二轮采样未实现）
- 扫描器盲区：形似标题、但扫描器不报候选的行（如错别字标题「弟五章」），整条链路都看不见
- 多**进程**并发索引（已验证多线程；跨进程仅靠原子重命名兜底，未实测）
- 前端 JS ↔ Python 坐标往返（无前端调用环境）
- `detectChapters` 命中集与 Python 命中集的差异枚举（T-08 的另一半）
- 中文 BM25 分词质量——属 P3，未启动

**下一步（尚未实现）**
- P0-1E 第二轮采样：中段、后段的格式变体
- P1-0 / P1-8：长篇样本 + 独立人工标注的问题集，以及据此执行的评测
- P2 证据核验、P3 混合检索、P4 Context Builder（见 `NOVEL_CONTEXT_ENGINE_IMPL_PLAN.md`）

---

## 9. P0-1 实施记录

**改动范围**：仅 `backend/novel_context/` 与 `backend/tests/` 下的文件，
**未触碰** `runner.py` / `registry.json` / 五阶段契约 / System Prompt 组装。

### 关键实现点（P0-1A/B/C，当时）

| 位置 | 内容 |
| --- | --- |
| `positions.py` | 新增 `CanonicalSource`（三态三指纹）、`decode_source()`；`normalize_text` 规则未变（仍 v1） |
| `source/version.py` | `version_id` = 完整 64 位 digest；`display_id` = `NVL_<12>`；三个 hash 字段；时间改 UTC ISO 8601 |
| `source/structure.py` | 结构树（`StructuralNode` + `node_type` / `parent_id` / `level` / `heading_pattern`）；段落全局连续编号 `PAR_xxx`；标题行 `is_heading` 标记；`parser_version = structure-v2` |
| `source/spans.py` | `verify_span(..., source_version_id=)` → `SOURCE_VERSION_MISMATCH`；`relocate_span(..., source_version_id=)` 不给版本则不产出 Span；新增 `rebind_span()` |
| `source/store.py` | 版本目录化 + 原子发布 + 不可变 manifest + `current.json` + `index_state.json` + 项目级锁 + 唯一临时文件名 |
| `service.py` | `index_novel` 走"字节 → 三态 → 结构 → 原子发布"；`load_indexed` 以 raw hash 判据复用 |
| `cli.py` | 新增 `versions` 子命令；`index` 输出三 Hash 与结构树；`span` / `verify` 支持版本校验 |

### 实测踩坑（已修，P0-1A/B/C 当时）

1. **表格行被误判为标题**——正文里含"角色"的 markdown 表格行被关键词分类命中。
   修正：关键词分类**只对 markdown 标题生效**，非 markdown 行只认中文编号词。
2. **标题行被重复覆盖**——标题既进 heading 段落又进正文段落。
   修正：正文扫描从标题行之后开始。
3. **固定 `.tmp` 文件名导致并发写冲突**（Windows 报"另一个程序正在使用此文件"）。
   修正：临时文件名加 pid + 线程 id；`replace` 遇共享冲突短暂重试。
4. **并发发布共用暂存目录名**——同毫秒的调用撞名并互删对方目录。
   修正：`tempfile.mkdtemp` 每次独占暂存目录。
5. **`os.rename` 目标父目录不存在**——`versions/` 未建导致发布失败。
   修正：发布前确保父目录存在。

### 回归（P0-1A/B/C，当时）

```
tests/test_novel_context.py                    46 passed
tests/test_novel_context_position_protocol.py  17 passed
tests/test_novel_context_p0_gaps.py             3 xfailed（开放缺口）
                                              ─────────────
                                              63 passed, 3 xfailed
ruff check novel_context tests/...              All checks passed
```

### P0-1D / P0-1E 实施记录（2026-11-27）

**改动范围**：仍然只在 `backend/novel_context/`、`backend/tests/`、`backend/temp/nce_audit/` 与文档内。
**没有触碰** `runner.py` / `registry.json` / 五阶段契约 / System Prompt 组装。
`novel_context` 没有任何包外模块依赖它（全仓检索确认），所以这些改动不可能波及五阶段管线。

| 位置 | 内容 |
| --- | --- |
| `format/scanner.py` | 分隔符行不走 `strip_markup`（`***` / `___` 曾被剥成空标题）；排除带页码的目录条目；`format-scanner-v2` |
| `format/compiler.py` | 未改；模型只能选受限 `rule_type` |
| `format/discovery.py` | 未改主体；`refine_with_feedback` 只送异常区域 |
| `format/samples.py`、`format/benchmark.py` | **新增**：五种格式样本 + 7 项指标 |
| `source/structure.py` | 新增 `scene` 节点；叙事节点不挂在非正文节点下；排除目录条目；`body_start` 只是锚；层级不取扁平 `hierarchy`；仅分隔符规则也走 Profile 解析。`structure-v2` → **`structure-v3`** / `structure-v3-profile` |
| `source/volume_mapping.py` | **新增**：Node 分卷映射（四种结果 + 定位依据）与整体覆盖统计 |
| `source/store.py` | Profile 落盘与版本关联；分卷映射落盘（版本目录之外） |
| `service.py` | `index_novel(format_profile=)`：Profile 随版本首次发布；已发布版本的结构不被替换；`parse_with_profile` 只产内存结果 |
| `understanding/units.py` | Analysis Unit Builder（F-12），详见 P1 契约文档 |
| `cli.py` | 新增 `map-volumes`、`format-benchmark`、`units`、`understand`、`show`；`index --profile` |

**实测踩坑（已修）**——都是把五种样本真跑一遍才暴露的，逐条有回归测试：

1. **扫描器扫不到 `***`**：`strip_markup` 把 `*` 当 markdown 强调号剥掉，标题成了空串。
   在这之前 P0-1E 对 Markdown 小说的场景分隔**实际上是不通的**，而文档与测试都没发现
   （旧测试的样本里恰好没有 `***`）。修正：分隔符行单独识别。
2. **非正文节点吞掉后面的章**：非 markdown 的书里"附录"的秩比章高，后面的章全成了它的子节点，
   又被"非正文之下不算正文"排除——不规范样本的 Profile 路径只剩 1 个章单元。修正：见上表。
3. **目录条目被当成章**：带引导点和页码的行被固定规则判成标题。修正：扫描器与固定规则都排除。
4. **`body_start` 压过类型**、**扁平 `hierarchy` 被当成层级**：修正：见上表。
5. **只有分隔符规则的 Profile 被无视**：`build_structure` 的回落条件写成了"没有标题规则就退回"，
   无标题小说的 Profile 整份失效。修正：有可用的分隔符规则也走 Profile 解析。
6. **章下、第一个分隔符之前的短正文被当成"容器前导"丢掉**：修正：并入第一个场景。
7. **场景分隔符连续出现时只算一个的判据写错**：看的是"上一个节点是不是场景"，
   两个分隔符之间隔着正文时也被误当成连续。修正：看**上一个非空行**是不是分隔符。
8. **超长切块把"标题 + 一段超长正文"切成只有标题的空壳片**：修正：标题行不参与切块判断。
9. **目录判定的粗细**：最初是"节点大半像目录就整体丢弃"，会误伤正文里夹了目录的那一章。
   修正：按段落判定，目录行单列上报（`toc_paragraphs`），非目录正文不足 50 字才整体不当单元。
10. **过宽判据在生产路径上是死的**：`compile_rules` 的两个生产调用点
    （`discover_format` / `refine_with_feedback`）漏传 `total_lines`，
    契约 §4 的"命中数 > 原文行数 × 0.5"被 `total_lines and ...` 短路掉，等于没启用
    （只剩"命中 ≥ 候选标题的 90%"那条兜底在起作用）。
    直接调用 `compile_rule` 并传行数的单元测试一直是过的，
    所以这个缺口只在真实调用路径上才看得见。
    修正：生产调用点补传 `total_lines`（`_scan_total_lines`），并把 `compiler.py` 里
    写错的注释（分母写成"候选标题数"）改正；补一条**走真实调用路径**的回归测试
    （`test_over_broad_check_is_live_on_the_production_path`：
    11/20 行 > 50% 触发行数判据，同时 11/20 个候选标题 < 90% 不触发"接近全覆盖"判据——
    只有行数判据生效时才会判过宽）。

**分卷映射时踩的坑**：

1. **Node 的分卷从 `vol-00.txt` 起编号**（不是 `vol-01`），而且对**每一卷**都做了 `trim()`
   （不只首尾两卷）——两处都是读了技能源码才核实的，此前凭印象写错了两次。
2. **真实书的行尾是 `\r\r\n`**：Node 保留落单的 `\r`，Python 把它当换行，两侧文本差 195 个字符。
   逐字匹配只能对上开头 20 个字符。修正：行尾折叠后再匹配，坐标经位置映射表换算回去；
   `match_basis` 如实记为 `line_endings_folded`，不冒充逐字。

**回归（2026-11-27）**

```
tests/test_novel_context.py                    46 passed
tests/test_novel_context_position_protocol.py  17 passed
tests/test_novel_context_p0_gaps.py              1 passed   （登记册为空；守卫测试）
tests/test_novel_context_format.py             63 passed   （另 1 条 opt-in 的真实 LLM 用例默认不选）
tests/test_novel_context_understanding.py      83 passed   （另 1 条 opt-in，同上）
tests/test_novel_context_volume_mapping.py     15 passed
                                              ─────────────
                                              225 passed, 0 xfail
ruff check novel_context tests/test_novel_context*.py    All checks passed
```

全后端套件：427 passed，14 failed，1 个收集错误（`test_h3_chain.py` 导入时找不到 `torch`）。
这 14 条失败是既有的（`torch` 缺失、`imgqueue.py` 的 `_ref` NameError、提交链断言），
与实施计划文档记载的基线逐条对得上，没有一个涉及 `novel_context`。


---

## 第三部分 · 格式侦察契约（P0-1E）

> DocumentFormatProfile / InitialStoryProfile / 规则安全编译 / 渐进式采样。

原始文档：`NOVEL_CONTEXT_ENGINE_FORMAT_DISCOVERY.md`

# Novel Context Engine — P0-1E：LLM Document Format Discovery（小说格式侦察）

**定位**：**结构解析之前**的前置能力。让模型先读小说开头，学习这本小说的
**组织方式**，再由程序按识别结果解析整本小说。

**状态**：**已实现（2026-11-27），真实 LLM 通道尚未实测。**

落地内容：Preliminary Scanner、受限规则编译器、Profile、Discovery + 异常回灌、
`structure.py` 的 Profile 接入、service 持久化、五种格式 × 7 项指标评测、CLI——
见 §8。`novel_context` 全包 **225 条测试全过、0 条 xfail**，ruff 全绿。
真实模型的格式发现写成了 opt-in 用例（`pytest -m llm`），**还没有在任何真实模型上跑过**。

当前 `structure.py`（`structure-v3`）是**确定性兜底解析器**——
它用固定规则判定标题类型，能覆盖常见格式，但遇到陌生排版仍会误判
（五种格式评测里，固定规则的"非正文排除率"是 70%，Profile 驱动是 100%，见 §7）。
P0-1E 是它的"学习式"前置。

> **实现比本契约更严的一处（§2、§4 的契约按此为准）**：
> 模型**不能给正则**——它只能从白名单里选 `rule_type` 并填写受限字段，
> 匹配器由程序模板生成。契约原文写的"模型返回 `pattern`、程序做安全检查后执行"
> **没有采用**：正则即使通过了语法检查和无嵌套量词检查，也无法保证没有灾难性回溯。
> 详见 §4。

**配套文档**：`NOVEL_CONTEXT_ENGINE_P0_AUDIT.md`（P0 现状与缺口）、
`NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md`（Rev.1.1 数据契约）、
`NOVEL_CONTEXT_ENGINE_IMPL_PLAN.md`（整体路线）

---

## 0. 为什么需要这一步

P0 审计的真机实测：《原神穿越》被固定规则解析出 9 个"章节"，
但它们实际是 **书名 / 出场人物 / 故事正文 / 第一~五幕 / 附录**——
**没有一个是"第N章"**。靠固定正则适配所有网文、Markdown 小说与自定义排版，
迟早会误判；而误判会直接改变"分析的是什么"。

**自适应能力目标**：

> 上传一本陌生小说 → 先读开头学习它的组织规则 → 生成结构 Profile
> → 程序解析全书 → 再逐步理解整本小说。

---

## 1. 五步流程

```
book.txt
   │
   ▼
[P0] Source Version ── 原文版本 / 坐标基准 / 三种 Hash
   │
   ▼
Step 0  Preliminary Scanner（程序，轻量）
   │      只找候选标题行与候选内容单元，不认定章节
   ▼
Step 1  LLM Format Discovery（读开头 1–2 个候选单元）
   │      回答「这本书是怎么组织的」而不是「讲了什么」
   ▼
Step 2  DocumentFormatProfile + InitialStoryProfile
   │
   ▼
Step 3  Python Structural Parser（程序，按 Profile 应用规则）
   │      结构树 / 单元 / 段落 / 原文位置
   ▼
Step 4  结构抽样验证与修正（LLM + 程序）
          只把有问题的局部交给模型
   ▼
[P1] Analysis Unit Builder → Unit Reader → Global Reader
```

### Step 0 · Preliminary Scanner（程序）

**只扫描，不认定**。产出：

```json
{
  "candidate_headings": [
    {"line_no": 1, "start_offset": 0, "end_offset": 30, "raw": "# **《和五位姐姐的悠闲一天》**",
     "markdown_level": 1, "looks_like_heading": true},
    {"line_no": 11, "start_offset": 118, "end_offset": 140, "raw": "## **出场人物**",
     "markdown_level": 2, "looks_like_heading": true}
  ],
  "candidate_units": [
    {"unit_no": 1, "start_offset": 0, "end_offset": 118, "reason": "首个候选标题之前"}
  ],
  "stats": {"total_lines": 391, "blank_lines": 120, "max_line_len": 82}
}
```

**约束**：
- 不做任何语义分类（不判断"这是幕还是章"）；
- 不产生 `node_type`；
- 只报告"哪些行看起来像标题"和"候选内容单元的边界"。

### Step 1 · LLM Format Discovery

模型读**开头的 1–2 个候选内容单元**（不是随机两章——此时还没有章），
回答一组**针对文档格式**的问题：

| 分析项 | 需要识别的内容 |
| --- | --- |
| 文档布局 | 书名 / 简介 / 人物表 / 正文 / 附录 |
| 章节格式 | `第一章`、`第1章`、`Chapter 1`、markdown 标题…… |
| 层级关系 | 卷 / 幕 / 章 / 节 之间的关系 |
| 标题格式 | 编号、标题文字、日期、特殊符号 |
| 正文开始 | 正文从哪个区域开始 |
| 段落组织 | 普通段落 / 对白 / 动作 / 空行分隔 |
| 场景分隔 | `***`、时间地点标题、场景切换标记 |
| 特殊章节 | 序章 / 楔子 / 番外 / 尾声 / 人物介绍 |
| 格式例外 | 无编号标题、正文中形似标题的文字 |

**示例**（真实书开头）：

```
# 和五位姐姐的悠闲一天
## 出场人物
## 故事正文
### 第一幕：早晨，谁来叫你起床？
### 第二幕：早餐时间
## 附录
```

模型应当识别出：
`#` 是文档标题；`出场人物` 是前置资料区；`故事正文` 是正文根节点；
`第一幕` / `第二幕` 是**幕不是章节**；`附录` 不属于主要剧情正文。

> 这正是 P0 审计 F-04 的正确答案——把书名、人物表和幕全当章节是错的。

### Step 2 · Profile（见 §2、§3）

### Step 3 · Python Structural Parser（按 Profile 解析）

结构解析器接受 Profile 作为参数：
`build_structure(text, version_id, format_profile=profile)`。
Profile 缺失时退回内置默认规则（当前 `structure-v3` 行为）。

### Step 4 · 抽样验证与修正

程序解析全文后输出**结构统计与异常**：

```json
{
  "node_counts_by_type": {"document": 1, "body_root": 1, "act": 5, "section": 1},
  "unrecognized_heading_lines": ["第 42 行的这一行看起来像标题但没被识别"],
  "anomalies": [
    {"kind": "empty_node", "node_id": "NODE_007", "note": "该节点没有任何段落"},
    {"kind": "heading_in_body", "node_id": "NODE_004", "note": "正文中出现形似标题的行"}
  ],
  "coverage": {"nodes": 9, "paragraphs": 103, "unassigned_chars": 0}
}
```

**只把这些局部交给模型判断**，不是全书重扫。
需要时扩展阅读样本（Step 2 第二轮采样）。

---

## 2. DocumentFormatProfile 契约

> **下面是实际落地的形状**（`novel_context/format/profile.py`）。
> 与最初草稿的差别：规则里没有 `pattern` 正则，取而代之的是 `rule_type` + `params`；
> `hierarchy` 只作元数据、不再决定父子关系；每条规则带着编译状态与校验结果。

```json
{
  "profile_id": "FORMAT_PROFILE_<缓存键前 12 位>",
  "source_version_id": "<64 位 digest>",
  "canonical_text_hash": "sha256:…",
  "document_type": "fiction_narrative",

  "hierarchy": ["document", "character_reference", "body_root", "act", "appendix"],

  "heading_rules": [
    {
      "rule_id": "RULE_003",
      "node_type": "act",
      "rule_type": "numbered_heading",
      "params": {"number_style": "chinese", "prefix": "第", "suffix": "幕"},
      "regex_source": "^第\\s*[零一二三四五六七八九十百千两]{1,8}\\s*幕",
      "examples": ["第一幕：早晨，谁来叫你起床？"],
      "confidence": 0.98,
      "status": "compiled",
      "match_count": 5,
      "validation": {"syntax_ok": true, "safe": true, "match_count": 5,
                     "sample_checked": 1, "sample_matched": 1}
    }
  ],

  "special_sections": [
    {"rule_id": "RULE_006", "node_type": "scene", "rule_type": "scene_separator",
     "params": {"marker": "***"}, "status": "compiled"}
  ],

  "body_start": {"candidate_heading_id": "HDG_003"},

  "paragraph_rules": {
    "preserve_blank_lines": true,
    "preserve_dialogue_paragraphs": true,
    "preserve_scene_separators": true
  },

  "uncertain_patterns": [],

  "provenance": {
    "sample_unit_ids": ["UNIT_001", "UNIT_002"],
    "scanner_version": "format-scanner-v2",
    "compiler_version": "format-rule-compiler-v1",
    "model_id": "...",
    "prompt_revision": "format-discovery-v1",
    "prompt_hash": "sha256:…",
    "created_at": null
  },
  "cache_key": "sha256:…",
  "schema_revision": "format-profile-v1"
}
```

`created_at` 刻意留空：Profile 按内容寻址，同一输入两次发现要产出字节一致的结果，
时间戳会让它每次都变。要追溯"什么时候发现的"，看版本目录里 `format_profile.json` 指针的 `linked_at`。

| 字段 | 作用 |
| --- | --- |
| `hierarchy` | 本书实际使用的类型清单。**只作元数据**——它是个扁平列表，表达不了"人物表和正文根是兄弟、幕挂在正文根下面"，也表达不了"楔子 / 章 / 番外是兄弟"；父子关系由 markdown 级别或内置秩决定 |
| `heading_rules` | 标题 → `node_type` 的映射规则。`regex_source` 是**程序模板生成**的，不是模型给的；只有 `status == compiled` 的参与解析 |
| `special_sections` | 语义上的特殊区域；场景分隔符规则（`scene_separator`）默认归在这里 |
| `body_start` | 正文起始位置，指向一个候选标题 ID。**只是锚**，不改变该标题的类型（把"第一卷"强行改成 `body_root` 会丢掉"卷"） |
| `paragraph_rules` | 段落切分偏好 |
| `uncertain_patterns` | 没通过编译的规则（`uncertain` + `rejected`），一条不落（**保留不确定，不硬套**） |
| `provenance` / `cache_key` | 可重放：扫描器版本、编译器版本、提示词指纹、模型、生成参数都进缓存键 |

**缓存键不含版本号**（`compute_profile_cache_key`）：同一本书重新导入但规范化内容相同 →
格式理解结果可复用；原文内容、扫描器、提示词、模型任一变化 → 自动重新发现。

---

## 3. InitialStoryProfile 契约

与格式识别是**两项工作**，但可复用同一批初始样本。

> **实际形状**（`InitialStoryProfile`）：人物 / 地点 / 道具只是**候选**——
> 模型给 `surface_name` 与可选的 `quote`，`entity_id`（`NCHAR_*` …）要到 P1 的注册表
> （`understanding/registry.py`）才分配，画像自己不发 ID。
> 证据由程序定位成 `QuotedEvidence`（`EVQ_*`），坐标与 ID 都不出自模型。

```json
{
  "initial_story_profile_id": "ISP_<指纹前 12 位>",
  "source_version_id": "<64 位 digest>",
  "protagonists": [{"surface_name": "白素贞", "quote": "原文里出现过的片段"}],
  "initial_characters": [{"surface_name": "许仙", "aliases": ["许先生"]}],
  "world_setting": ["设定条目"],
  "initial_locations": [{"name": "临安"}],
  "important_objects": [{"name": "油纸伞"}],
  "initial_conflicts": ["人物之间的初始对立"],
  "known_facts": [{"description": "...", "quote": "原文片段"}],
  "unresolved_questions": ["作者是否在别处说明过原因"],
  "evidence": [
    {"evidence_id": "EVQ_001", "quote": "白素贞推开窗。",
     "start_offset": 120, "end_offset": 127, "quote_hash": "sha256:…",
     "source_version_id": "<64 位 digest>", "status": "resolved"}
  ],
  "scope": "entity_candidates",
  "provides_unit_context": false,
  "unit_context_dependencies": [],
  "provenance": {"prompt_revision": "format-discovery-v1"}
}
```

**两个用途**：

1. 提前发现重要人物与特殊名称 → 为后续实体识别提供初始候选；
2. 逐单元精读时提供少量全局背景，帮助模型理解前后关系。

**两个禁止**：

- **不能当全书人物库**；
- **不能作为"全书理解已完成"的证明**——它只代表已读取的初始内容。

落在数据上的硬约束：`scope` 默认 `entity_candidates`，`provides_unit_context` 恒为 `false`。
P1 契约要求首版 Unit Reader **不引入全局上下文**，否则全局理解一变、所有单元缓存全部失效；
将来若确实要注入，必须显式声明 `unit_context_dependencies` 并计入单元缓存键。

---

## 4. 模型规则 → 程序规则（安全编译）

> **LLM 负责识别格式规律，程序负责把规律转成实际解析规则。**
> **不要直接把模型返回的正则交给程序无条件执行。**

> **实现采取的是比"检查后再执行"更靠前的做法**（`format/compiler.py`）：
> 模型返回的正则即使通过了语法检查和无嵌套量词检查，也无法保证没有灾难性回溯——
> 回溯风险来自语义组合，不只是量词嵌套。所以**模型根本没有给正则的机会**：
> 它只能从白名单里选 `rule_type` 并填写受限字段，正则由 Python 内置模板生成。
> 模型如果直接给出 `pattern` / `regex` / `regexp` / `match_pattern` 字段，
> **一律拒绝**（`free_regex_not_supported`）并转入 `uncertain_patterns`，不执行。

### 4.1 `rule_type` 白名单（六种）

| `rule_type` | 受限字段 | 生成的匹配器 |
| --- | --- | --- |
| `markdown_heading` | `markdown_level`（1..6） | 行首 `#` 的个数等于该级别 |
| `numbered_heading` | `number_style`（chinese / arabic / mixed）、`prefix`、`suffix`、`optional_suffix` | `^<prefix>\s*<数字类>{1,8}\s*<suffix>` |
| `exact_heading` | `text` | 整行恰为该文字 |
| `keyword_heading` | `keywords`（1..8 条） | 行首包含任一关键词 |
| `scene_separator` | `marker`（必须取自内置分隔符白名单） | 整行恰为该标记 |
| `known_special_section` | `keyword`（必须取自内置已知特殊章节词表） | 行首是该词 |

字面量字段（`prefix` / `suffix` / `text` / `keywords`）不许含正则元字符，长度有上限——
模型无法借字段注入正则源码。

### 4.2 编译流程（每条规则独立判定）

1. **结构检查**——`rule_type` 在白名单内、`node_type` 存在且在允许集合内；
   模型塞进来的自由正则字段在这一步就被拒绝；
2. **语法检查**——由模板生成的正则必须能编译；
3. **安全检查**——对生成结果再做一次防御性扫描（长度上限 200、嵌套量词、重复通配）；
   模板本不该触发，留作纵深防御；
4. **规模检查**——在全文候选标题上试跑：
   - 既无候选集又无示例 → `unverifiable`（"没人证伪"不等于"已验证"）；
   - 命中数 = 0 → `no_match`；
   - 命中数 > 原文**行数** × 0.5 → `too_broad`（分母是全文行数，不是候选标题数——
     否则一条正常的分章规则会因为"命中了大部分候选标题"被误判）；
   - 命中数 ≥ 候选标题的 90%（且候选不少于 4 个）→ `too_broad`；
5. **误匹配抽检**——模型给的 `examples` 必须被本规则匹配：
   一条都不匹配 → `examples_mismatch`；只匹配一部分 → `examples_partial`。

三种结果：`compiled`（参与解析）/ `uncertain`（登记待确认）/ `rejected`（结构性错误）。
通过编译的规则带着 `regex_source`、`match_count`、`validation` 写进 Profile 的 `heading_rules` /
`special_sections`，不再另设 `compiled_rules` 字段。

**未通过编译的规则不得静默丢弃**，必须出现在 `uncertain_patterns` 里
（`uncertain_patterns_from_rule_set`），并标 `requires_manual_review`。

### 4.3 规则参与解析时的适用范围

- `markdown_heading` / `numbered_heading`——形状足够精确，**全篇每行都试**；
- `exact_heading` / `keyword_heading` / `known_special_section`——靠关键词辨认，
  **只在扫描器认定的候选标题行上试**（否则正文里出现"人物""正文"等词就会被误判成标题）。

---

## 5. 渐进式采样

| 轮次 | 触发条件 | 采样范围 | 目标 | 实现 |
| --- | --- | --- | --- | --- |
| 第一轮 | 默认 | 书名 + 前置内容 + 最早两个候选叙事单元 | 识别主结构 | ✅ `select_sample_units` |
| 第二轮 | 第一轮无法判断章节格式，或后续标题格式出现差异 | 中段、后段的候选区域 | 补齐格式变体 | ⬜ **未实现** |
| 第三轮 | 程序解析后仍有异常 | **只把有问题的局部**交给模型 | 修正漏识别 / 误识别 | ✅ `validate_structure` → `select_feedback_regions` → `refine_with_feedback` |

**约束**：第一轮尚未建立章节结构，**不能依赖 `chapter_id` 取前两章**——
必须先用轻量扫描定位候选标题，或直接读原文开头样本，
再由模型判断其中哪些是真正的内容单元。

**第二轮为什么还没做、暂时影响有多大**：第一轮只看书的前两个单元，
书后面若换了标题写法（比如前 20 章是 `第一章`、之后改成 `第廿一章` 或纯数字），
第一轮看不到。第三轮的异常回灌能补上一部分——扫描器扫到了候选标题、
却没有任何规则认领它时，这一行会被报成异常交回模型。
但**扫描器自己没报成候选的行，后两轮都看不见**（见 §7 的"盲区"）。
真实的长篇、多卷、中途换格式的书，要等第二轮才能算真正覆盖。

### Step 4 产出的结构报告

`validate_structure` 对**整本书**做程序校验（不调模型），给出四类问题：

| `kind` | 含义 |
| --- | --- |
| `unrecognized_heading` / `heading_in_body` | 扫描到、却没被解析成节点的候选标题（漏识别） |
| `empty_node` | 节点里除了标题没有任何正文段落 |
| `level_conflict` | 子节点层级不高于父节点 |

同时给出 `coverage`（节点数、段落数、已归属 / 未归属字符数）。
`select_feedback_regions` 把相邻的异常合并成至多 N 个区域，
`build_feedback_prompt` **只送这些区域**及其涉及的候选标题。

---

## 6. 与现有 Node `stage_chunk` 的关系（不冲突）

| 结构 | 负责者 | 权威范围 |
| --- | --- | --- |
| 小说原文 | Source Store（P0） | 唯一原文 |
| 分卷 Volume | 现有 Node `stage_chunk` | **业务分卷**（喂上下文用，不含坐标权威） |
| 标题与结构树 | Python Structural Parser | **原文定位结构** |
| Analysis Unit | Analysis Unit Builder | **理解模型一次分析的范围** |

- **不让 LLM 接管 `stage_chunk`**；
- **不需要先修改外部 Node 技能**；
- Node Volume 可以映射到结构树，但**映射不应反过来决定结构树的定义**。

Node 分卷 → Python 节点的映射已落地（P0-1D，`novel_context/source/volume_mapping.py`），
映射不决定结构、只报告"每一卷压到了哪些节点"：

- 四种结果：`exact` / `partial` / `ambiguous` / `unmapped`，定不准的**如实标出、不猜**；
- 定位依据另记在 `match_basis` 里：`verbatim`（逐字）/ `line_endings_folded`（行尾折叠后）/ `anchors`（首尾锚点）；
- `summarize_coverage` 从结构树这一侧点名**没进任何一卷的节点**（Node 有卷数上限，超出的章不进卷）。

用真正的 Node 跑过交叉验证（`temp/nce_audit/verify_volume_mapping.py`），四种分卷形态全部精确映射：
真实《原神穿越》1 卷、40 章 → 15/15/10 三卷（节点边界与卷边界完全重合）、
引子 + 20 章 → 2 卷、无标题长文 → 2 卷（重叠区恰好 500 字）。

> **顺带发现的真实数据问题**：`projects/原神穿越/book.txt` 的行尾是损坏的 `\r\r\n`。
> Node 的规范化只替换 `\r\n` 这一对，落单的 `\r` 原样保留；
> Python 把落单的 `\r` 也当换行，于是规范化原文比 Node 的文本**多出 195 个换行**
> （原文里每个"空行"在规范化文本里是两个）。两侧文本基准因此不同——
> 这本书的分卷映射靠"行尾折叠"才对上（`match_basis = line_endings_folded`，不是逐字）。
> Python 这一侧的行为是确定的、不影响定位；但拿 Node 的文本和 Python 的偏移直接对照时，
> 必须知道这件事。

---

## 7. 验收标准

### 测试集（至少五种格式）

| 小说样本 | 要验证的能力 |
| --- | --- |
| 传统网文 | 第 N 章、第 N 卷 |
| Markdown 小说 | 标题层级、幕、章 |
| 无标题小说 | 通过内容结构确定分析单元 |
| 混合格式小说 | 人物表、正文、番外、附录 |
| 格式不规范小说 | 错误标题、缺编号、编号不连续 |

### 指标

1. 真实章节识别准确率
2. 非正文区域误识别率
3. 标题层级准确率
4. 正文起始位置准确率
5. 段落边界回读准确率
6. 结构不确定性是否被正确保留
7. **模型格式判断与程序最终解析的一致性**

> 不能只要求模型输出一个看起来合理的 Profile——
> 必须让 Python 根据 Profile 解析整本小说，再用**人工标注**核验结果。

### 7.1 评测集的实际形态（先读这段，再看分数）

评测器 `format/benchmark.py`、样本 `format/samples.py`。跑法：`python -m novel_context format-benchmark`（不调模型）。

**样本与标准答案是同时编写的合成样本**（`FormatSample`：文本 + 真标题及类型 + 父子关系 + 正文起点 + 分隔符数）。
这**不是独立的人工标注**——写样本的人同时写了答案，所以它证明不了"模型在真书上行不行"。
它证明的是下面两件事：

- 程序在**理想判断**下能把结构解析到多准（Profile 路径的上限）；
- 程序有没有**忠实执行**模型的格式判断（第 7 项）。

每条路径怎么跑：固定规则（`structure-v3`）直接解析；Profile 驱动用样本自带的
"正确格式判断"过一遍**真实的**发现流程（提示词 → 校验 → 编译 → 解析），只是模型换成脚本。

### 7.2 当前结果（2026-11-27）

| 指标 | 固定规则 `structure-v3` | Profile 驱动 `structure-v3-profile` |
| --- | --- | --- |
| 1 章节精确率 / 召回率 | 100% / 100% | 100% / 100% |
| 2 非正文排除率 | **70%** | **100%** |
| 3 标题层级准确率 | 100% | 100% |
| 4 正文起始位置准确率 | 100% | 100% |
| 5 段落边界回读准确率 | 100% | 100% |
| 6 结构不确定性保留 | 100% | 100% |
| 7 模型判断 ↔ 程序解析一致 | —（没有模型规则） | 100% |
| 静默丢失的正文 | 0 字 | 0 字 |
| 扫描器盲区 | 1 处 | 1 处 |

逐样本：

| 样本 | 要验证的能力 | 固定规则 | Profile 驱动 |
| --- | --- | --- | --- |
| 传统网文 | 第 N 卷 / 第 N 章；作品相关不算正文 | 3 个章单元；"作品相关"进前置元信息 | 同左，"作品相关"被识别为 `appendix` |
| Markdown 小说 | 标题层级、幕、场景分隔符 | 2 个幕；`***` 只是正文 | `***` 切出 1 个 scene；分隔符前的短正文并入第一个场景 |
| 无标题小说 | 没有标题，靠分隔符 / 连续文本块定单元 | 1 个 synthetic 单元 | 开篇 + 2 个 scene，正文一字不丢 |
| 混合格式 | 书名 / 简介 / 楔子 / 番外 / 附录是兄弟不是嵌套 | 楔子 / 章 / 番外成单元；**非 markdown 的"附录"认不出**（非正文排除率 50%） | 附录被识别并排除（100%） |
| 格式不规范 | 目录条目不是章、编号跳号、中英数字混用 | 4 个章；**目录夹在正文里认不出**（0%），3 条目录行如实上报 | 目录被识别为 `appendix` 并排除（100%） |

**固定规则的 70% 是真实短板**——它认不出非 markdown 的"附录"，也认不出夹在某一章里的目录。
这正是格式侦察要解决的问题，Profile 路径在这五个样本上把两项都补到了 100%。

**盲区如实上报**：不规范样本里的「弟五章 迷路」是个错别字标题，
扫描器的中文编号正则只认"第"，**根本不会把它报成候选**——后面的格式侦察和解析再准也看不见它。
评测不计入召回，但单独点名（`blind_spots`）。这类"形似标题、但扫描器不报候选"的行，
是目前整条链路已知够不着的地方。

**仍然缺的**（不能拿上面的分数冒充）：

- 真实长篇（≥ 20 万字）上的表现；
- 独立的人工标注（不是写样本的人自己写答案）；
- 真实模型的格式判断质量——第 7 项用的是编写的正确判断，只说明"程序忠实"，不说明"模型判断得对"。

---

## 8. 实现拆解

| 子任务 | 内容 | 状态 |
| --- | --- | --- |
| P0-1E-1 | `format/scanner.py`：Preliminary Scanner（候选标题 / 候选内容单元），`format-scanner-v2` | ✅ |
| P0-1E-2 | `format/profile.py`：DocumentFormatProfile + InitialStoryProfile 的数据结构与校验 | ✅ |
| P0-1E-3 | `format/compiler.py`：模型只能选受限 `rule_type`，匹配器由程序模板生成（**不是**"模型正则的安全编译"） | ✅ |
| P0-1E-4 | `format/discovery.py`：LLM 调用 + 第一轮采样 + Step 4 异常回灌 | ✅（第二轮采样未做，见 §5） |
| P0-1E-5 | `structure.py` 接入 `format_profile`（Profile 优先，内置规则兜底）；`service.py` 让 Profile 随版本发布 | ✅ |
| P0-1E-6 | 五种格式样本 + 7 项指标评测（`format/samples.py`、`format/benchmark.py`） | ✅ 合成样本；真实长篇 + 独立人工标注仍缺 |
| — | 真实 LLM 通道实测 | ⬜ opt-in 用例已备好，未在任何真实模型上跑过 |

**结构判定现在有两条路径**：Profile 驱动（`structure-v3-profile`）优先，
内置固定规则（`structure-v3`）兜底。回落时 `parser_version` 如实标记为固定规则的版本，不冒充用了 Profile。

### 实现过程中修掉的解析器缺陷

下面每一条都是把五种样本真跑一遍才暴露的，之前只看一本真实书看不出来：

| # | 缺陷 | 后果 | 修法 |
| --- | --- | --- | --- |
| 1 | **扫描器扫不到 `***` / `___`**：`strip_markup` 把它们当 markdown 强调号剥成空标题 | 最常见的场景分隔符对整条链路不可见，分隔符规则永远无法编译 | 分隔符行不走 `strip_markup`（`format-scanner-v2`） |
| 2 | 带页码的目录条目（`第一章 启程 …… 1`）被当成标题 | 一本书的目录变成结构树里一串空壳"章" | 扫描器与固定规则都排除目录条目 |
| 3 | **非正文节点吞掉后面的章**：非 markdown 的书里"附录"的秩（3）比章（4）高 | 后面所有的章都成了附录的子节点，又被"非正文之下不算正文"排除，**整本书的后半没了** | 叙事节点不允许挂在人物表 / 附录下面，无论级别如何都先跳出它 |
| 4 | `body_start` 压过规则给出的类型 | 正文起点标在"第一卷"上时，这一卷被改成 `body_root`，丢了"卷"的类型 | `body_start` 只是锚 |
| 5 | 扁平的 `hierarchy` 列表被当成严格层级 | 楔子 / 第一章 / 番外本是兄弟，被按列表位置套成父子 | 非 markdown 标题的层级取内置秩 |
| 6 | Profile 里只有分隔符规则时，整份 Profile 被无视 | 无标题小说退回固定规则，场景切不出来 | 有可用的分隔符规则也走 Profile 解析 |
| 7 | 隐式根节点（第一个标题之前的无名文字）被当成书名元信息 | 无标题小说开篇的正文被整体排除在分析之外 | 紧跟场景分隔符的、或足够长的，算正文 |

解析器规则变了，版本号随之从 `structure-v2` 升到 **`structure-v3`**（固定规则）与
**`structure-v3-profile`**（Profile 驱动）。语义缓存键里带着 `parser_version`，
旧版本缓存的结构不会与新规则混用。

### CLI

```
python -m novel_context format-scan       <book.txt>            # 第 0 步：候选标题 / 候选单元（不调模型）
python -m novel_context format-discover   <book.txt> --refine   # 第 1~4 步：LLM 发现 + 异常回灌 → Profile
python -m novel_context format-validate   <book.txt> --profile <p.json>   # 按 Profile 解析全书并校验
python -m novel_context format-benchmark                          # 五种格式 × 7 项指标（不调模型）
python -m novel_context understand        <book.txt> --discover  # 先做格式侦察，再按 Profile 解析并理解
```

### 怎么跑真实模型的实测

```powershell
cd D:\ComfyExe\workbench\backend
# 默认分层（L1 / L2）会排除 llm 标记，必须显式选中，并用环境变量指定档案 ID
$env:NCE_LLM_PROVIDER = "<config/llm.yaml 里的档案 id>"
.\.venv\Scripts\python.exe -m pytest -m llm tests\test_novel_context_format.py tests\test_novel_context_understanding.py
```

这两条用例只断言**无论模型表现如何都必须成立**的底线（真实书的五幕各成一个 act 节点、
"出场人物"不得被判成剧情、每条证据都能逐字回到原文、二次运行 0 次模型调用），
不规定模型必须读出什么。档案不可达时用例会**失败而不是跳过**，免得把"没跑成"当成"通过了"。


---

## 第四部分 · 落地计划与阶段划分

> Rev.1.0 目标架构逐条对照本仓库的实现现状与分阶段顺序。

原始文档：`NOVEL_CONTEXT_ENGINE_IMPL_PLAN.md`

# Novel Context Engine 落地计划（Rev.1.0 → 本仓库）

**产出定位**：把 Rev.1.0 目标架构逐条对照本仓库现有实现，回答三个问题——
哪些能力**已经存在**、哪些只需**加接口**、哪些**确实需要新建**；
并给出可执行的分阶段顺序。

**审计基准**：`backend/`（当前提交 `0cbf324`，另有 runner.py 的 System Prompt 三层组装未提交改动）。
**审计方法**：读源码 + 全仓检索，不依赖设计文档的推测。

---

## 0. 结论摘要

Rev.1.0 的架构判断成立，但**必须按本仓库现实做三处修正**（详见 §3）：

1. **本仓库没有数据库**——全仓无 `sqlite` / `sqlalchemy` / `psycopg` / `postgres`，
   产物一律是 JSON 文件。设计 §5.3 的「PostgreSQL + pgvector + ts_rank_cd」无法直接落地。
2. **现状不是「检索」，是「全本小说进 prompt」**——每个提交单元都带全本原文
   （`runner.py:418`），不是召回后按需取证据。
3. **章节切分在外部 node 技能里**——Python 侧没有结构化章节 / 自然段 / 偏移。
   （**这一条已在 P0-1A/B 修正**：Python 侧现在有结构树、自然段与 code point 区间；
   P0-1D 把 Node 分卷映射到 Python 结构节点，P0-1E 让结构判定可由 LLM 驱动。）

能力分布（21 个设计条目）：

| 判定 | 条目数 | 代表项 |
| --- | --- | --- |
| ✅ 已有，可直接复用 | 3 | 确定性质量门、Provider 档案（context/max_tokens）、提交记录持久化 |
| 🔧 只需加接口，不改业务 | 4 | Context Manifest、增量缓存、Provider 能力档案、Source Gate |
| 🆕 确实需要新建 | 14 | 原文版本、位置协议、证据实体、混合检索、Context Builder、全书/逐章理解…… |

**已交付（2026-11-27）**：P0「原文版本与定位」A~E 全落地 + P1「理解层」代码全落地——
`novel_context` 共 **225 条测试全绿、0 条 xfail**，ruff 全绿；真机《原神穿越》索引、
重定位、Node 分卷映射（真实 Node 交叉验证）、完整理解流水线均已跑通。

> **"全落地"不等于"验收通过"**，下面三件事要分开看：
>
> - **所有调用模型的步骤**（格式发现、单元精读、实体消歧、跨单元关系、全书理解、校准）
>   **从未在真实模型上跑过**，只用假模型与脚本化模型验证过程序的不变量。
>   真实 LLM 用例是 opt-in 的（`pytest -m llm`，需设 `NCE_LLM_PROVIDER`），一条都没跑过。
> - 五种格式的评测用的是**合成样本 + 编写真值**，不是独立的人工标注。
> - 仍未交付：**P1-8 评测执行**（缺 ≥20 万字长篇样本 + 独立人工标注问题集）——
>   这是当前唯一的 NCE 缺口。P2 证据 / P3 检索 / P4 Context Builder / P5 runner 收口点
>   的**代码**已由并行线落地（2026-11-27 下午，`test_nce_p2_p5_fullchain.py` 3 条全链冒烟通过），
>   同样只经过假模型验证。详见 §4 与 `NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md` §9。

---

## 1. 审计范围

已读源码：

| 文件 | 关注点 |
| --- | --- |
| `backend/pipeline/submissions/runner.py`（87KB） | 四件套拼装、上下文组装、缓存、记录、质量门修复轮 |
| `backend/pipeline/submissions/registry.json`（28KB） | 声明式提交注册表（rules/schema/gates/context_from/units_from） |
| `backend/pipeline/submissions/deterministic_gates.py` | 确定性质量门 |
| `backend/pipeline/stages.py` | 固化管线：chunk→outline→characters→art→script→storyboard |
| `backend/pipeline/shuohao.py` | 技能编排（node 直调 `.mjs` 脚本） |
| `backend/glue/contracts.py` / `gateway.py` / `hub.py` | 胶水层契约（TaskRequest / context_refs） |
| `backend/llm/client.py` / `backend/config/llm.yaml` | LLM 客户端、Provider 档案 |
| `backend/api.py`（106 个路由） | 对外接口面 |
| `projects/原神穿越/`、`projects/妹妹来自日本/` | 真实产物与原文样本 |

---

## 2. 逐条对照

### 2.1 数据与原文（设计 §2）

| 设计条目 | 仓库现状（证据） | 判定 | 落点 |
| --- | --- | --- | --- |
| 原文版本管理 `NovelVersion` | 无。`book.txt` 每次直接读（`runner.py:386-392`） | 🆕 | `novel_context/source/version.py` ✅ |
| 统一位置协议（code point 偏移） | 无。仅句级模糊匹配（`runner.py:932-949`） | 🆕 | `novel_context/positions.py` ✅ |
| 章节 / 自然段结构 + 偏移 | Python 侧无；分卷在外部技能（`stages.py:22-28` → `shuohao.py:43`） | 🆕 | `novel_context/source/structure.py` ✅ |
| 证据片段 Span（区间+指纹+锚点） | 无 | 🆕 | `novel_context/source/spans.py` ✅ |
| 版本 / 结构 / Span 存储 | 有文件存储纪律（`projects/<pid>/*.json`） | 🔧 | `novel_context/source/store.py` ✅ |
| 检索 Chunk ≠ 章节 | 不适用（还没有检索层） | ⏳ P3 | 随检索层落地 |

### 2.2 理解与证据（设计 §3、§4）

| 设计条目 | 仓库现状 | 判定 | 落点 |
| --- | --- | --- | --- |
| 全书整体阅读（global_story_map） | 无。分卷摘要只是大纲阶段的中间产物（`stages.py:31-42`） | 🆕 P1 | |
| 逐章精读（ChapterAnalysis） | 无。角色扫描按卷、按 60000 字截断喂原文（`stages.py:124`） | 🆕 P1 | |
| 跨章关系 / 全书校准 | 无 | 🆕 P1 | |
| Fact / Assertion 模型（explicit vs inferred） | 无。产物字段靠各阶段契约约定 | 🆕 P2 | |
| Evidence 实体 + 程序校验 | 引文是内嵌字符串（cast 契约 `persona.evidence`）；已有逐字对齐启发式（`runner.py:938-949`） | 🆕 实体层 + 🔧 复用对齐逻辑 | P2 |
| 证据门（高风险事实） | 无。现有门是「产物结构对不对」，不是「说得对不对」 | 🔧 | P2 接 `deterministic_gates.py` |

### 2.3 检索与上下文（设计 §5、§6、§7）

| 设计条目 | 仓库现状 | 判定 | 落点 |
| --- | --- | --- | --- |
| BM25 / Dense / Entity / 关系扩展 | 无 | 🆕 P3 | 文件型索引 + 接口隔离 |
| Query Specification | 无 | 🆕 P3 | |
| RRF / Reranker | 无 | 🆕 P3 | |
| Context Builder（统一入口） | 无。但**收口点已存在**：`_context_json`（`runner.py:411-426`） | 🆕 P4，接入点现成 | |
| 五阶段 Context Policy | 无。当前所有阶段共用同一份「全本小说 + 上游产物」 | 🆕 P4 | |
| Token 预算 | `novel_max_chars = ctx_tokens * 0.6`——**把 token 当字符用**（`runner.py:1444-1452`） | 🔧 改口径 | P4 |
| 预算溢出 / `insufficient_context` | 无。现状是头尾截断 + `【……中略……】`（`runner.py:389-391`） | 🔧 | P4 |

### 2.4 缓存、审计、门、路由（设计 §8、§9、§11、§13）

| 设计条目 | 仓库现状 | 判定 | 落点 |
| --- | --- | --- | --- |
| Analysis / Retrieval / Prompt Cache 三分 | 有单元级缓存回写（`runner.py:1070`）与产物复用 | 🔧 分层命名 | P7 |
| 增量更新依赖图 | 无 | 🆕 P7 | |
| Context Manifest | 无。但**提交记录已在持久化** `prompt_sent` / `response` / `params_used` / `gate_issues` / `status`（`runner.py:110-128`） | 🔧 挂字段即可 | P4/P7 |
| 四层质量门（Source / Understanding / Retrieval / Grounding） | 有确定性门 + 修复轮（`deterministic_gates.py`、`runner.py:1060-1114`） | 🔧 加 Source Gate | P2 |
| Provider 能力档案 | `llm.yaml` 有 `context` / `max_tokens` / `multimodal` | 🔧 补结构化字段 | P6 |
| 评测集与指标 | 无 | 🆕 P6 | |

---

## 3. 必须修正的三处偏差

### 3.1 存储：没有数据库，检索层不能照抄设计

全仓检索无任何数据库依赖。设计 §5.3 假设 PostgreSQL + pgvector，本仓库不成立。

**决策**：P3 检索层走**文件型索引**（倒排索引 + 向量文件），但**检索服务用接口隔离**
（`EvidenceRetrievalService.retrieve(query_spec, policy)`），将来换 pgvector / 向量库
只换实现，不动 Pipeline。设计 §5.3 那句「不要把业务代码绑定在某一个向量数据库的查询格式上」
在本仓库尤其成立——因为连数据库都没有。

### 3.2 上下文：现状是「全本塞进 prompt」，不是检索

```python
# runner.py:418
data: dict = {"全本小说": _book_text(root, novel_max_chars)}
```

每个提交单元都带全本原文。`novel_max_chars` 默认 `0` = 不截断；
档案声明 `context` 时按 `ctx_tokens * 0.6` 当**字符数**用（`runner.py:1450-1451`）——
一个 token 不是一个字符，中文尤其偏。

**决策**：P4 的改造**只有一个收口点**——`_context_json`。Context Builder 替换它，
五阶段的输出契约与 System Prompt 组装方式不动（设计 §14.3）。

**顺带提醒**（设计 §14.4 已指出，本仓库数据完全吻合）：
Storyboard 规则原文约 117,011 字符，而《原神穿越》正文仅 **3,684 字符**。
**规则链与证据检索是两个问题，不要混在一起解决。**

### 3.3 章节：切分在外部技能里，Python 侧拿不到结构

```python
# stages.py:22-28
def stage_chunk(book_txt: Path, workdir: Path) -> dict:
    out = shuohao.node_call("outline", "chunk", book_txt, workdir)   # node 直调 .mjs
```

产物是 `vol-*.txt` 分卷纯文本，**没有**章节 ID、段落 ID、字符偏移。
原文层必须自建结构——否则 Evidence 无处安放。

> **现状修正（2026-11-27）**：这条判断仍然成立（Node 分卷依然只有纯文本），
> 但 Python 侧的结构已经自建完成——
> P0-1A/B 建了结构树与自然段（`source/structure.py`），
> P0-1D 把 Node 分卷映射到 Python 结构节点（`source/volume_mapping.py`，
> 四种结果 `exact`/`partial`/`ambiguous`/`unmapped`），
> P0-1E 让结构判定可由 LLM 驱动的 Profile 决定。
> **Node 技能一行未改**，映射是 Python 侧做的。

---

## 4. 分阶段实施顺序

> 顺序遵循设计结论：**原文定位 → 逐章理解 → 证据 → 检索 → Context Builder → 试点 → 接入 → 增量**。
> 先做向量库或先改五阶段 Prompt，都是本末倒置。

### P0-1 原文版本与定位 ✅ 已完成（A/B/C/D/E）

> **相关文档**：
> `NOVEL_CONTEXT_ENGINE_P0_AUDIT.md`（P0 审计 + 缺口 F-01~F-15 + 实施记录）、
> `NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md`（P1 契约 **Rev.1.1**）、
> `NOVEL_CONTEXT_ENGINE_FORMAT_DISCOVERY.md`（P0-1E 格式侦察契约）

| 子批次 | 内容 | 覆盖缺口 | 状态 |
| --- | --- | --- | --- |
| **P0-1A** | 版本目录化 + 不可变原文快照 + **三 Hash**（raw/decoded/canonical）+ 完整 digest 内部身份 + 原子发布 + 幂等 | F-01~F-03, F-08, F-09 | ✅ |
| **P0-1B** | 结构树（`node_type`/`parent_id`）+ 标题正文分离 + Span 版本重绑 | F-04~F-06 | ✅ |
| **P0-1C** | 版本错配检测（`SOURCE_VERSION_MISMATCH`） | F-07 | ✅ |
| **P0-1D** | Node 卷 ↔ Python 节点映射（`exact`/`partial`/`ambiguous`/`unmapped`） | F-10 | ✅ |
| **P0-1E** | LLM 格式侦察（Document Format Discovery）+ 五格式评测 | F-11, F-13, F-14 | ✅（F-15 真实 LLM 实测**待跑**） |

| 项 | 内容 |
| --- | --- |
| 新增 | `backend/novel_context/`（`positions` / `source.*` / `format.*` / `understanding.*` / `service` / `cli`） |
| 新增 | `backend/tests/test_novel_context*.py` 共 6 个文件，**225 条测试全绿、0 条 xfail** |
| 验收 | `novel_context` 225 passed / 0 xfail；ruff 全绿；真机《原神穿越》9 节点分类正确 |
| 不影响 | 五阶段、runner、registry、System Prompt 组装——**零改动**（全仓检索确认无包外模块依赖 `novel_context`） |

> **缺口登记册已清空**：F-01 ~ F-15 全部关闭，`test_novel_context_p0_gaps.py` 现在只剩一条
> 守卫测试——防止以后有人悄悄加回 xfail 而不登记。

### P1 全书 / 逐单元理解（契约 Rev.1.1）✅ 代码已落地（验收仍被 P1-0 阻塞）

- **新增** `novel_context/understanding/`：`schema` / `units` / `evidence` / `registry` /
  `unit_reader` / `binding` / `relations` / `states` / `global_reader` / `reconciler` /
  `cache` / `store` / `model` / `steps` / `service`
- **产出** `novel_context/understanding/<version_id>/{global.json, units/<UNIT>.json, entities.json, relations.json, states.json, cache_index.json}`
- **单位**：**Narrative Unit**（不是章节）——P0 审计证明真实样本没有"章"
- **实体**：**NovelEntity**（`NCHAR_*`/`NLOC_*`/`NPROP_*`/`NEVT_*`），与业务资产 ID 解耦
- **缓存**：语义缓存键**不含 `source_version_id`**；语义复用 + 证据重新绑定
- **验收** 单单元改写只重算该单元；同输入二次运行 0 次 LLM 调用；任一结论可回溯到 Span
  （这三条在**假模型下**已由测试锁定，逐条对照见 `NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md` §8.3）
- **⚠️ 未完成的**：`P1-8` 评测执行仍被 `P1-0` 阻塞——没有 ≥20 万字长篇样本，
  也没有独立人工标注的问题集。**代码落地 ≠ 质量验收通过**。
  逐条落点见 `NOVEL_CONTEXT_ENGINE_P1_CONTRACT.md` §8.1。

### P2 证据体系

- **新增** `novel_context/evidence/`：`evidence_repository` / `evidence_verifier`
- **双重状态**：`source_integrity`（引用是真的吗）与 `claim_support`（支持这条事实吗）分开
- **复用** `runner.py:938-949` 的逐字对齐启发式作为「宽松匹配」，但**证据入库一律走 P0 的 Span 校验**（严格）
- **接入点** `deterministic_gates.py` 新增 Source Gate（版本一致性 / 区间越界 / 指纹不符）
- **验收** 任何进入产物的原文引用都能被程序核验；核验不过的不许静默通过

### P3 混合检索

- **新增** `novel_context/retrieval/`：`query_planner` / `lexical_search`（BM25，中文分词需自测）/ `dense_search` / `entity_search` / `rank_fusion`（RRF）/ `reranker` / `retrieval_service`
- **前置** 造长篇样本（当前真实样本仅 3,684 字符，无法评测召回质量）
- **验收** 自建 30–50 条问题评测集，Recall@K / MRR 达标线先由样本决定

### P4 Context Builder + 预算

- **新增** `novel_context/context/`：`context_builder` / `budget_manager` / `context_manifest` / `policies/*`
- **接入点** 替换 `runner.py:411-426` `_context_json`；`runner.py:429` `_build_prompt` 保持结构不变
- **顺带** 修掉 `runner.py:1450-1451` 的 token/字符混算
- **验收** 五阶段拿到各自策略的上下文；上下文不足时进 `insufficient_context` 而不是硬塞

### P5 Script 试点 → P6 其他阶段接入

先在 script 提交上验证（它对原文依赖最重），再逐个接入 outline / characters / art / storyboard。

### P7 增量更新 + Manifest

- **新增** `novel_context/cache/`：`analysis_cache` / `retrieval_cache` / `dependency_tracker`
- **接入点** 提交记录（`runner.py:110-128`）加 `context_manifest` 字段
- **验收** 改一章 → 只重算该章理解 + 受影响的关系与资产，manifest 能解释「这次为什么这么贵」

---

## 5. 接口草案（按仓库现实修正）

设计 §10.1 的类签名方向正确，本仓库**不用 pydantic**（`glue/contracts.py` 的 pydantic 契约
属于生成任务的胶水层，小说上下文不是生成任务契约，不进那一层）。

```python
# novel_context/service.py（已落地）
def index_novel(book_path, *, novel_id=None, store=None, persist=True,
                format_profile=None) -> IndexedNovel

# P1 理解层（已落地，契约 Rev.1.1）
def build_analysis_units(structure, canonical_text, *, policy=None) -> UnitManifest
def read_unit_semantics(unit, *, provider, ...) -> SemanticUnitAnalysis
def read_global(novel, *, provider, policy) -> GlobalStoryMap
def understand(novel, *, provider, steps=None, strategy="auto",
               policy=None, force=False, store=None) -> dict

# P2 证据层
def verify_evidence(evidence: dict, novel: IndexedNovel) -> EvidenceReport

# P3 检索层
def retrieve(query_spec: dict, *, provider, top_k=12) -> RetrievalResult

# P4 上下文层
def build_context(task_ref: dict, *, novel, upstream, provider) -> ContextPackage
```

> P1 侧按 Rev.1.1 用的是 **Narrative Unit**（`read_unit` / `read_units`），
> **不是** `read_chapter`——真实样本根本没有"章"（见 P0 审计 F-04）。

---

## 6. 本次落地清单

### 代码

**原文层（P0）**

| 文件 | 职责 |
| --- | --- |
| `backend/novel_context/positions.py` | 位置协议：规范化、sha256 指纹、code point ↔ UTF-16 换算 |
| `backend/novel_context/source/version.py` | 内容寻址的原文版本（内部 64 位 digest，`NVL_<12>` 仅作显示名） |
| `backend/novel_context/source/structure.py` | 结构树 + 自然段切分（Profile 优先，`structure-v3` 兜底） |
| `backend/novel_context/source/spans.py` | Span 创建 / 校验 / 改动后重定位 / 版本重绑 |
| `backend/novel_context/source/store.py` | 文件存储（版本 / 结构 / Span / Profile），原子发布 + 不可变 manifest |
| `backend/novel_context/source/volume_mapping.py` | Node 分卷 ↔ Python 结构节点映射（P0-1D） |

**格式侦察层（P0-1E）**

| 文件 | 职责 |
| --- | --- |
| `backend/novel_context/format/scanner.py` | Preliminary Scanner：候选标题 `HDG_*` + 候选内容单元（只报形状，不做语义分类） |
| `backend/novel_context/format/compiler.py` | 受限规则编译器：6 种 `rule_type` → 匹配器（**模型自由正则一律拒绝且不执行**） |
| `backend/novel_context/format/profile.py` | `DocumentFormatProfile` / `InitialStoryProfile` / 缓存键 / 校验 |
| `backend/novel_context/format/discovery.py` | LLM 发现 + 渐进采样 + 坐标/证据 ID 程序生成 + 异常回灌 |
| `backend/novel_context/format/samples.py` | 五种文档格式样本（合成 + 手写真值） |
| `backend/novel_context/format/benchmark.py` | 7 项指标评测：固定规则 vs Profile 驱动 |

**理解层（P1）**

| 文件 | 职责 |
| --- | --- |
| `backend/novel_context/understanding/schema.py` | 9 类实体 + `GlobalStoryMap` + 严格校验器 |
| `backend/novel_context/understanding/units.py` | Analysis Unit Builder（结构树 → 一次分析的范围） |
| `backend/novel_context/understanding/evidence.py` | Evidence Resolver（段落 + 逐字引用 → Span → EvidenceRef） |
| `backend/novel_context/understanding/registry.py` | NovelEntity 声明与消歧轮 |
| `backend/novel_context/understanding/unit_reader.py` | Unit Reader（逐单元精读，**不引入全局上下文**） |
| `backend/novel_context/understanding/binding.py` | 语义分析 → 绑定到具体版本 |
| `backend/novel_context/understanding/relations.py` | 跨单元关系 |
| `backend/novel_context/understanding/states.py` | 人物状态（知识状态 + concealment + 跨单元状态链） |
| `backend/novel_context/understanding/global_reader.py` | Global Reader（双路径 `full_context` / `unit_rolling`） |
| `backend/novel_context/understanding/reconciler.py` | Global Reconciliation |
| `backend/novel_context/understanding/cache.py` | 语义缓存键 + 依赖图 |
| `backend/novel_context/understanding/store.py` | 理解层产物布局 |
| `backend/novel_context/understanding/service.py` | 理解层服务门面（`understand()` 编排 + 增量） |

**门面与入口**

| 文件 | 职责 |
| --- | --- |
| `backend/novel_context/service.py` | 原文层门面：读原文 → 定版本 → 切结构 → 落盘（可带 Profile） |
| `backend/novel_context/cli.py` | `python -m novel_context` 共 12 个子命令 |

### 关键设计取舍

- **版本号内容寻址**（内部 64 位 digest）而非自增序号：内容不变 → 版本号不变（幂等）；
  内容变 → 版本号变（旧证据仍绑旧版本，不会被覆盖）；文件存储下自增还要处理撞号。
- **指纹绑内容、Span ID 绑版本**：位置会漂移，指纹不会——判定失效看 hash，不看「看起来对」。
- **偏移只用 code point**：JS 侧按 UTF-16 code unit 索引，中文 BMP 字符 1:1，
  但 emoji 等补充平面字符占 2 个 unit，直接传会取到半个代理对 → 提供显式换算函数。
- **切分纯函数**：同一份原文永远得到同一套 offset，可重放、可校验。
- **格式侦察不产出分析单元**：Format Discovery 只回答"怎么排版"，
  "哪些结构值得独立读"是 Analysis Unit Builder 的事——两者不得互相越界。
- **模型不产坐标、不产 ID、不产正则**：坐标与证据 ID 一律程序生成；
  规则只能选受限 `rule_type`，匹配器由程序模板生成。
- **语义缓存键不含 `source_version_id`**：否则改一章会让整本书重跑，
  与"单章修改只重算该章"直接冲突。

### 用法

```powershell
cd D:\ComfyExe\workbench\backend

# —— 原文层 ——
.\.venv\Scripts\python.exe -m novel_context index ..\projects\原神穿越\book.txt
.\.venv\Scripts\python.exe -m novel_context span ..\projects\原神穿越\book.txt --paragraph PAR_005 --save
.\.venv\Scripts\python.exe -m novel_context verify ..\projects\原神穿越\book.txt --span <span.json>
.\.venv\Scripts\python.exe -m novel_context versions ..\projects\原神穿越\novel_context

# —— 格式侦察（P0-1E）——
.\.venv\Scripts\python.exe -m novel_context format-scan ..\projects\原神穿越\book.txt
.\.venv\Scripts\python.exe -m novel_context format-discover ..\projects\原神穿越\book.txt --cache-dir .\temp\profiles
.\.venv\Scripts\python.exe -m novel_context format-validate ..\projects\原神穿越\book.txt --profile <profile.json>
.\.venv\Scripts\python.exe -m novel_context format-benchmark

# —— 分卷映射（P0-1D）——
.\.venv\Scripts\python.exe -m novel_context map-volumes ..\projects\原神穿越\book.txt --volumes <分卷目录>

# —— 理解层（P1）——
.\.venv\Scripts\python.exe -m novel_context units ..\projects\原神穿越\book.txt
.\.venv\Scripts\python.exe -m novel_context understand ..\projects\原神穿越\book.txt --discover
.\.venv\Scripts\python.exe -m novel_context show ..\projects\原神穿越\book.txt --what units
```

> `understand --discover` 会先跑一遍 LLM 格式侦察，再按 Profile 解析结构、逐单元精读。
> `--steps units,entities,relations,states,global,reconcile` 可只跑其中几步；
> `--strategy auto|full_context|unit_rolling` 选全书理解策略。

> 在 `backend/` 之外调用时，`novel_context` 需要在 `PYTHONPATH` 上：
> `$env:PYTHONPATH = 'D:\ComfyExe\workbench\backend'`。

### 真机验证结果

```
《原神穿越》book.txt
  version_id      03bfa3d880c71c8943701a54052455e128d43b67cc3fc35a629b36af82b1eab6
  display_id      NVL_03bfa3d880c7
  raw_source_hash sha256:...
  canonical_hash  sha256:baf98c3c920f59236890840f5f274c35edfa201efec86ef713eab9c986a20be9
  char_count      3684
  node_count      9      （document + character_reference + body_root + 5 act + section）
  paragraph_count 103
```

**改动后重定位（真机）**：在原文开头插入 11 个字符后，旧 Span 的原坐标立即失效，
系统报告 `SPAN_TEXT_MISMATCH`，并自动重定位到新坐标 `129→140`，重新核验指纹通过：

```json
{ "verification": { "ok": false, "status": "SPAN_TEXT_MISMATCH" },
  "relocation": { "status": "relocated", "candidates": 1,
                  "detail": "唯一命中，已重新核验指纹",
                  "start_offset": 129, "end_offset": 140 } }
```

**真实 Node 交叉验证（P0-1D）**：用真正的 Node `chunkVolumes` 产出分卷，四种形态全部精确映射：

| 样本 | Node 分卷 | Python 映射 |
| --- | --- | --- |
| 真实《原神穿越》 | 字数模式 1 卷 | `exact`，覆盖全部 9 个节点（行尾折叠跨过 `\r\r\n`） |
| 40 章合成书 | 章节模式 15/15/10 → 3 卷 | 3 卷全 `exact`，每卷恰好整 15 / 15 / 10 个节点 |
| 引子 + 20 章 | 章节模式 → 2 卷 | `exact`，引子归第一卷，节点边界与卷边界完全重合 |
| 无标题长文 | 字数模式 2 卷（重叠 500 字） | `exact`，重叠区恰好 500 字 |

> 真实书的行尾是**损坏的 `\r\r\n`**：规范化原文比 Node 的文本多 195 个换行，
> 两侧文本基准不同。映射按行尾折叠后再匹配，坐标经位置映射表换算回去，
> `match_basis` 如实记为 `line_endings_folded`，**不冒充逐字命中**。

**完整理解流水线（真实书 + 脚本化假模型）**：`temp/nce_audit/smoke_understand.py`
在《原神穿越》上走完 `understand` 的全部步骤（CLI 路径），固定规则与 `--discover` 两条路径都通过；
5 个幕单元、每条证据都能逐字回读、`--discover` 下结构由 Profile 驱动（`structure-v3-profile`）。
独立复核脚本不信任流水线自报的数字，直接查磁盘。
**但模型是脚本化假模型**——它从提示词里解析出段落与 ID，再给出结构合法、引用逐字可定位的响应；
管道是真的，模型不是。所以这证明的是管道与证据定位，**不是**模型的理解质量。

**测试（2026-11-27）**：

```
tests/test_novel_context.py                    46 passed
tests/test_novel_context_position_protocol.py  17 passed
tests/test_novel_context_p0_gaps.py              1 passed   （登记册为空；守卫测试）
tests/test_novel_context_format.py             63 passed   （另 1 条 opt-in 真实 LLM，默认不选）
tests/test_novel_context_understanding.py      83 passed   （另 1 条 opt-in，同上）
tests/test_novel_context_volume_mapping.py     15 passed
                                              ─────────────
                                              225 passed, 0 xfail
ruff check novel_context tests/test_novel_context*.py    All checks passed
```

全后端套件：427 passed，14 failed，1 个收集错误（`test_h3_chain.py` 导入时找不到 `torch`）。
这 14 条失败是既有的（`torch` 缺失、`imgqueue.py` 的 `_ref` NameError、提交链断言），
与实施计划文档记载的基线逐条对得上，**没有一个涉及 `novel_context`**。

---

## 7. 明确不做

- 不改 `runner.py`（当前有 System Prompt 三层组装的未提交改动，避免冲突）
- 不改五阶段声明与输出契约（`registry.json` 一行不动）
- 不改 System Prompt 组装方式（设计 §14.3）
- 不引入数据库 / 向量库（P3 走文件型索引 + 接口隔离）
- 不提交、不推送（改动留在工作区，等指令）
