# 文档索引与分层

> 2026-11-30 整合：`docs/` 精简为 14 份现行文档，过时审计/重复快照/历史存档已删除。
> 结论冲突时以「权威口径层」为准；旧文档可从 git 历史备份
> `D:/ComfyExe/_git_history_backup_20261130/workbench.git` 取回。

## 1. 权威口径层（冲突以此为准）

| 文档 | 作用 |
|---|---|
| `STATUS.md` | 项目宪法 · 单一进度源：定稿决策、硬纪律、关键文件索引；每次开工先读 |
| `PRD.md` | 产品需求 v1.0（需求仲裁基准），**含附录 A 业内对拍** |
| `CURRENT-DESIGN.md` | 当前实现权威口径 Rev.3.2：契约、质量门、已知失败基线 |

## 2. 生成与引擎层

| 文档 | 作用 |
|---|---|
| `GENERATION-RUNTIME-REV1.md` | 生成引擎层解耦（11-24 定稿）：语义参数 → Workflow Profile，ComfyUI Server 对接 |
| `IMAGE-MODEL-ADAPTER-DESIGN.md` | MiniMax-H3-Image 调研与图片模型档案化适配（已实施） |
| `H3-DUAL-SERVICE-PLAN.md` | 生图/视频双服务剥离完整技术方案（Rev.3.0） |
| `WORKFLOW-ADAPT-PLAYBOOK.md` | ComfyUI 工作流 → graph_plan 适配手册；§8 引擎性能复盘与 CF 升级流程 |
| `CUT-LEVEL-GENERATION-DESIGN.md` | 切级生成设计（P1-P3 已落地） |
| `PIPELINE-SYNC-RULES.md` | 流水线改动联动矩阵与教训全集（11-30 定稿，改任何一环先过） |

## 3. 外部能力与子系统

| 文档 | 作用 |
|---|---|
| `H3-INTEGRATION.md` | H3 参数化对接 + 提示词方法论 + easy 插件可移植机制（两文合并） |
| `NOVEL-CONTEXT-ENGINE.md` | 小说上下文引擎：P1 契约（冻结）+ P0 审计 + 格式侦察 + 落地计划（四文合并） |

## 4. 产品与体验规划

| 文档 | 作用 |
|---|---|
| `FEATURE-CATALOG.md` | 全部功能盘点（产品 Skill 集 / 专业 Skill 集，Pxx/Txx 编号） |
| `UIUX-COMMERCIAL-UPGRADE-PLAN-V2.md` | UI/UX 与商业级升级审查报告（11-29，含现状截图结论） |
| `GUIDED-MODE-DESIGN.md` | 引导模式设计稿（未实现）：小说 → 成片一路「下一步」 |
