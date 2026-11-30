# 切级生成完整设计（Cut-Level Generation）

- 版本：Rev.1.0 · 2026-11-29
- 状态：P1-P3 已全部落地（2026-11-29）；P4 待实施（成片重拼可直接重跑 POST /api/compose/run，无新端点需求）
- 关联：`WORKFLOW-ADAPT-PLAYBOOK.md` §7（fl2v 续接已接入）；Continuity-Aware 分镜规划（段级已上线）

## 0. 一句话

把「切（Cut）」从**纯规划信息**升级为**可独立生成、可单独返工的产物单位**：硬切边界 → 逐切独立生成 + 段内拼接；连续边界 → 尾帧链（复用 fl2v）。返工粒度从 15 秒段降到 3 秒切。

## 1. 分层产物树与术语

```
Beat（节拍，剧本层，无产物）
  └─ Cut（切，导演层，2~5s）        ← 本设计新增产物能力
       └─ Segment（段，shotId，≤单段上限15s）   videos/E01-01.mp4
            └─ Episode（集）                    videos/ep01-final.mp4
```

| 概念 | 代码位置 | 产物 |
|---|---|---|
| Beat | script.json 节拍，cut.beats 认领 | 无 |
| **Cut** | storyboard.json `segments[].cuts[]` | **新增** `videos/E01-01-c01.mp4 …` |
| Segment | h3plan shots / storyboard segments | `videos/E01-01.mp4`（整段或逐切拼接版） |
| Episode | compose 成片 | `ep01-final.mp4` |

## 2. 段的三种生成模式（路由规则）

| 模式 | 触发条件 | 产物 | 画质特征 |
|---|---|---|---|
| **whole 整段**（现状默认） | 用户选整段 / 未启用切级 | `E01-01.mp4` 一次生成 | 模型内剪辑，切间过渡最自然 |
| **per-cut 逐切独立** | 切间 boundary=hard_cut | 每切独立生成 → 段内 concat | 每切完整构图自由度（画质优先） |
| **per-cut + 尾帧链** | 切间 boundary=continuous_take | 切 N 锚定切 N-1 尾帧（fl2v） | 同机位长镜头跨切不断 |

**路由原则（Continuity-Aware 的切级延伸）**：
- 切间 hard_cut（默认）→ 独立生成，互不锚定
- 切间 continuous_take → 切 N 用切 N-1 尾帧（与段级续接同一 fl2v 通道）
- 第 1 切恒 hard_cut（它是段的起点）；连续运动跨**段**的场景走段级 continuation（已有），不与切级链混用

## 3. 数据契约

### 3.1 storyboard.json（LLM 产出）——已落地 ✅
```jsonc
"cuts": [{
  "boundary": "hard_cut|continuous_take",   // 第1切恒hard_cut；之后默认hard_cut
                                            // continuous_take 仅限同机位连续运动且摄影机不切
  "beats": [1,4], "seconds": 4.5,
  "size": "...", "camera": "...", "desc": "ENGLISH six-beat paragraph（自足，含handoff）"
  // 其余字段不变
}]
```
**关键事实：`desc` 本来就是自足的六拍英文动作句**（含 camera placement/opening state/handoff）——它直接就是单切生成提示词，**LLM 无需产出任何新内容**。

### 3.2 段的切产物清单（sidecar，新增）
`videos/E01-01.cuts.json`（生成/重拼时程序维护）：
```jsonc
{
  "shotId": "E01-01",
  "mode": "per-cut",                  // whole | per-cut
  "cuts": [
    {"idx": 1, "file": "videos/E01-01-c01.mp4", "seconds": 4.5,
     "boundary_in": "hard_cut", "seed": 123, "job": "j2026...", "mtime": "..."}
  ],
  "concat_ok": true,                  // 全部切产物齐 & 已重拼段
  "dirty": false                      // 任一切重生成后段未重拼 = true
}
```
**段产物状态机**：`whole`（整段版）→ 逐切生成中 `partial` → 全齐+重拼 `per-cut/concat_ok`。任一切重生成 → `dirty=true`（审片页角标提示"该段有新切未重拼"）。

### 3.3 h3plan（程序派生）——已透传 ✅
`seg_to_shot` 输出 `cutBoundaries: ["hard_cut", ...]`（与 cuts 序号对齐）。

## 4. 单切生成链路

### 4.1 请求形状
```
POST /api/storyboard/{pid}/h3cut/{shotId}/{cutIdx}   （新增端点，复用 H3ShotRunIn）
{
  "seconds": 4.5,               // 缺省=该切 seconds（程序权威重算值）
  "seed": 123,                  // 缺省=随机；台词切建议固定 seed 保口型稳定
  "chain": false,               // true=锚定前一切成片尾帧（boundary=continuous_take 时自动）
  "prompt": "本次覆盖",          // 缺省=拼装的该切提示词
  "aspect_ratio": ..., "megapixels": ..., "video_plan": ...   // 同单镜口径
}
```

### 4.2 单切提示词拼装 `prompt_for_cut(root, shot_id, cut_idx)`（新增）
- **主体** = 该切 `desc`（自足六拍句，含机位/开场状态/动作/交接）
- **头部** = 段级拼装头复用（参考图声明 `<Picture k>`、Subject 槽位映射——与 `_build_h3_prompt` 同源函数参数化）
- **上下文注入**（一句话，编译期拼接非 LLM 产物）：前切 `boundary=hard_cut` 时加 `Hard cut from the previous shot.`；continuous 时加 `Continuous take from the previous shot — inherit position and motion.`
- **@ 兜底解析 / refs 派生**：与单镜完全同口径（段级参考图整体复用）

### 4.3 执行路由（复用现有件全部）
| 环节 | 复用 |
|---|---|
| 尾帧锚定（continuous 切间） | `_extract_tail_frame` + 服务端 fl2v 分支（今天已接入） |
| 参考图 | `_video_refs_for_shot`（段级锚点图整体） |
| 服务请求 | `client.build_shot_video(first_frame=…)` |
| 拼接 | `compose.concat_clips`（-c copy 同引擎零损耗） |
| 台词适配 | dialogue-fit 本来按切校验（切 seconds=认领节拍秒数和） |

### 4.4 段重拼与成片重拼
- **段重拼**：`cuts.json` 全齐 → concat → 覆盖 `E01-01.mp4`（旧版入 history 快照，同 `_finalize_write` 口径）
- **成片重拼**：段变化 → 成片 `ep01-final.mp4` 标 dirty，一键重拼（全 ffmpeg，零模型调用）
- **配音注意**：配音轨按段/集叠加（voice.py 口径），切重生成会改变段内口型时间——**台词切重生成建议固定同 seed + 同 desc**（近似还原），或接受轻微漂移；非台词切无此约束

## 5. 质量门与对账

| 门 | 内容 | 状态 |
|---|---|---|
| boundary 值域 | 第 1 切恒 hard_cut；枚举校验 | **P2 加进 `_continuity_issues` 同款程序门** |
| 切秒数 | 程序按认领节拍权威重算（已有） | ✅ 现状 |
| dialogue-fit | 台词秒 ≤ 切 seconds（已有） | ✅ 现状 |
| 段长对账 | concat 后实际时长 vs 段 seconds——**已知漂移**：服务端 duration 按帧网格 snap，每切 ±0.2s；concat 段长以产物为准，规划值仅基线（advisory 不拦） | P2 落 advisory |
| 续接理由 | 段级已有 | ✅ |

## 6. API 汇总（P2）

```
GET  /api/storyboard/{pid}/h3cuts/{shotId}        → 切清单+产物状态（cuts.json 派生）
POST /api/storyboard/{pid}/h3cut/{shotId}/{cutIdx} → 单切生成（job）
POST /api/storyboard/{pid}/h3concat/{shotId}       → 段重拼（纯 ffmpeg）
POST /api/storyboard/{pid}/reconcat-ep/{ep}        → 成片重拼（纯 ffmpeg）
```

## 7. 前端（P3）

1. **分镜卡 / 生成台切列表**：每切一行——`c01 · 4.5s · 硬切 | 提示词缩略 | [单独生成] [锚定上切生成(continuous时)]`；段头显示模式徽标（整段 / 逐切 3/4）
2. **审片批注绑切**：批注时若播放位置落在某切（按 cuts.json 累计秒数近似），记录 `cutIdx`；转返工预填进单切生成台
3. **时间轴段内刻度**（纯视觉）：已生成段块按 cutBoundaries 秒数比例画细分线——展示切镜节奏，**不做精确 seek 承诺**（切边界在 mp4 里无锚点，仅近似 offset）
4. **dirty 角标**：段卡「有新切未重拼」→ 一键段重拼

## 8. 返工闭环（最终形态）

```
看片批注（可绑切） → 转返工 → 生成台（预填该切）→ 只重生成该切 3s
  → 段 dirty → 一键段重拼（ffmpeg）→ 集 dirty → 一键成片重拼（ffmpeg）
```
全链重生成范围 = 被批注的那 3 秒；其余切/段/配音零调用。

## 9. 迁移与兼容

- 旧项目 storyboard 无 `cuts[].boundary` → 程序默认全 hard_cut（等价"可逐切"），不强制重跑分镜
- 旧段已有整段产物 → 模式标记 `whole`，不自动拆切；用户对某切返工时才启用 per-cut 路径
- `cuts.json` 不存在 → 全部按 whole 处理（零回归）

## 10. 实施分期

| 期 | 内容 | 状态 |
|---|---|---|
| P1 | LLM 契约（cuts[].boundary）+ h3plan 透传 | ✅ 已落地 |
| P2 | `prompt_for_cut` + `runH3Cut` + cuts.json + 段重拼 + boundary 程序门（_continuity_issues 第1切/枚举/续接=continuous_take） | ✅ 已落地（2026-11-29，E01-01-c01 端到端实测） |
| P3 | 前端切列表/段重拼按钮/dirty 提示 + 批注绑切（cutIdx 落点切→转返工直指单切+高亮）+ 时间轴段内刻度（纯视觉） | ✅ 已落地 |
| P4 | 成片流水线集成（compose 感知段来源） | 待做——重拼可直接重跑 POST /api/compose/run |

## 11. 开放问题（实施 P2 前拍板）

1. **帧网格漂移**：服务端 duration 按 17n+5 snap，切产物实际时长 ≈±0.2s——concat 段长以产物为准接受漂移，还是强制切秒数对齐网格（改 LLM 重算）？建议：接受漂移 + advisory。
2. **台词切重生成**：同 seed 同 desc 近似还原 vs 口型漂移接受——建议先接受，实测后定。
3. **切产物清理**：整段重生成（whole）后旧切产物是否保留——建议保留（回退用），cuts.json 标 stale。
