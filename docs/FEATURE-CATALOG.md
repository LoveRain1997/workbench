# 导演工作台 · 功能集合（Feature Catalog）

> 目的：把工作台**全部功能**按两个维度罗列清楚，作为以后做功能取舍、去重、取舍分析的基础素材。
> - **产品 Skill 集**＝用户视角：页面上能看到、能点、能感知的功能（"它能帮我干什么"）。
> - **专业 Skill 集**＝技术视角：引擎、管线、质量门、契约等底层能力（"它靠什么实现"）。
> - 每个功能给唯一编号（Pxx / Txx），便于分析中互相引用。
>
> 依据：`docs/PRD.md`（F1–F11 需求定稿）、`docs/CURRENT-DESIGN.md`（Rev.3.2 实现权威口径）、
> 前端 `site/src/pages/*` + `components/*`、后端 `backend/api.py` 全部路由、`backend/pipeline/*` 模块。
> 与文档冲突时**以代码为准**（CURRENT-DESIGN §首部口径）。

---

## 一、产品 Skill 集（用户视角 · 按页面/场景）

### P0 项目与新建（Projects.vue）
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P01 | 项目列表与搜索 | 按名称搜索、按更新时间/创建序排序、看每项目的阶段进度点与待生成数 | `GET /api/projects`、`/api/projects/summary` |
| P02 | 新建项目向导 | 填项目名+小说（txt 或粘贴）、画幅（9:16/16:9）、单段上限、画风锚（预设或参考图）、提示词语言（英/中，默认英） | `POST /api/projects/full` |
| P03 | 示例项目 | 一键载入内置演示项目 | `POST /api/projects/example` |
| P04 | 项目删除/归档/恢复 | 软删进回收站、可恢复、可彻底删除 | `DELETE /api/projects/{pid}`、`/api/projects-archived/*` |
| P05 | 打开项目进流水线 | 新建即当前项目，直接进入流水线页 | 前端 `goPipeline()` |

### P1 流水线（Pipeline.vue）
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P10 | 五阶段流水线 | 大纲→角色→美术→剧本→分镜顺序执行，断点续跑（跳过已完成） | `GET /api/pipeline/{pid}`、`POST /api/stage/{pid}/{n}/run` |
| P11 | 阶段产物查看 | 查看每个阶段生成的 JSON 契约、日志、阶段历史 | `GET /api/stage/{pid}/{n}/artifacts`、`GET /api/history/*` |
| P12 | 下一步执行 | 自动推导下一个该跑的阶段，一键执行 | `runNext()` |
| P13 | 资料包导出 | 把小说+规则+skills 打包给外部 AI 代跑 | `GET /api/skillpack/{pid}` |
| P14 | 结果包导入 | 把外部 AI 做的 JSON 导回，只补缺失阶段，逐阶段质量门复验 | `POST /api/skillpack/{pid}/import` |
| P15 | 物料包导出/导入 | 导出/回填产物（角色图/场景图/首帧/配音）与契约覆盖 | `GET /api/export/{pid}`、`POST /api/import/{pid}` |
| P16 | 导演包导出 | 导出给 ComfyUI 导演台用的包 | `GET /api/mmxpack/{pid}` |

### P2 资料库（Library.vue）
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P20 | 四类资产管理 | 角色/场景/道具/镜头参考图，统一的卡片网格（版本链、参数、三态、上传） | `GET /api/library/{pid}` |
| P21 | 筛选与搜索 | 按状态（缺失/已出图/生成中）、主角配角、名称搜索，四页签共享 | 前端 `fState`/`filter` |
| P22 | 生成新版本 | 单卡生成图（确认前零调用），自定义提示词/参数 | `POST /api/imgqueue/run` |
| P23 | 批量生成/补齐缺失 | 串行逐张生成，可盘点缺失明细后确认补齐 | 前端 `BatchWorkbench` |
| P24 | 资产详情抽屉 | 外貌全文、Prompt、历史版本、分级引用、指令单、字段补全 | `components/generation/AssetDetailDrawer.vue` |
| P25 | 手动上传/反推提示词 | 上传图片进版本链；从已有图反推出提示词 | `POST /api/library/{pid}/asset/{kind}/{aid}/upload`、`/reverse` |
| P26 | 画风锚提取 | 从参考图提取画风文本，之后每张图自动注入 | `POST /api/style-anchor/distill/{pid}` |
| P27 | 原始契约 JSON 编辑 | 直接查看/美化/校验/保存 outline、cast、art | `GET/PUT /api/library/{pid}/raw/{name}` |
| P28 | 三视图管理 | 角色设定图的生成/设为主图 | `GET/POST /api/library/{pid}/character/{aid}/views/*` |
| P29 | 重点镜头徽标 | 资料库里标出导演台挑出的重点镜头 | `GET /api/keyframes/{pid}` |

### P3 导演台 · 分镜台本模式（Arrange.vue · script）
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P30 | 台词↔镜头对照 | 剧本节拍按镜头列出，未入镜/重复/时序一目了然 | 前端 `shotClaims(sh)` |
| P31 | 逐拍编辑 | 点拍行编辑台词/动作/秒数，保存写回剧本契约 | `PATCH /api/script/{pid}/beat` |
| P32 | 台词超时提示 | 台词字数÷语速 vs 镜头秒数，超限标红 | 前端 `dialogueOver()` |
| P33 | 景别色标与运镜 | 大远景→特写按颜色区分，显示运镜 | 前端 `sizeLabel()` |

### P4 导演台 · 镜头工作台（Arrange.vue · bench）
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P40 | 镜头导航树 | 集→段→切三级，显示时长/切数/三态（提示词/参考图/视频） | 前端 `benchCards` |
| P41 | 画面编辑区 | 看参考图、改原料（出场角色/场景/道具/动作）、改秒数 | `PATCH /api/storyboard/{pid}/segment/{seg_id}` |
| P42 | 提示词面板 | 完整视频提示词终稿、AI 生成/自动拼装/手动编辑/保存默认 | `GET/PUT /api/h3prompt/{pid}/{shot_id}` |
| P43 | 提示词批量优化 | 本集/全项目批量 AI 优化，逐镜串行、可中断续跑 | `POST /api/h3prompt/{pid}/batch-generate` |
| P44 | 提示词组装与翻译 | 按镜头重新拼装、整体翻译到目标语言 | `POST /api/h3prompt/{pid}/assemble-all`、`/translate` |
| P45 | 生成视频段 | 单镜生成、链式连续生成（接上一段结尾）、批量逐段生成 | `POST /api/storyboard/{pid}/h3video/{shot_id}`、`/h3video-chain` |
| P46 | 逐切生成 | 对单个切镜单独生成视频（切级粒度） | `POST /api/storyboard/{pid}/h3cut/{shot_id}/{cut_idx}` |
| P47 | 重点镜头规划 | AI 挑选哪些镜头值得先出参考图 | `POST /api/storyboard/plan/{pid}` |
| P48 | 规则/提示词规格查看 | 查看每个提交的提示词全文、规则原文、质量门数量 | `GET /api/submissions/spec` |

### P5 导演台 · 审片（Arrange.vue · review）
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P50 | 成片播放 | 播放 epXX-final.mp4 或分段连播，章节时间轴跳转 | `GET /api/media-stream/{pid}/{fpath}` |
| P51 | 批注 | 在时间轴上打点批注、编辑、删除、标记已处理 | `GET/POST/PUT/DELETE /api/review/{pid}/notes/*` |
| P52 | 合成成片 | 把已有视频段合成为本集成片 | `POST /api/compose/run` |

### P6 生成工作台与任务队列
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P60 | 三合一生成台 | 图片/视频/流水线阶段三类任务统一确认界面，确认前零模型调用 | `components/generation/GenerationWorkbench.vue` |
| P61 | @资产引用 | 提示词里 @ 角色/场景/道具，带缩略图 chip 随请求下发参考图 | `MentionEditor.vue` |
| P62 | 本次覆盖 vs 保存默认 | 改参数只影响本次；二次确认后才写回正式数据 | `POST /api/library/{pid}/asset/{kind}/{aid}/prompt` |
| P63 | 任务列表与详情 | 看所有任务的进度、日志、错误、参数 | `GET /api/jobs`、`GET /api/jobs/{job_id}` |
| P64 | 任务取消/重跑 | 取消进行中任务；同参数重跑（保留旧行可追溯） | `POST /api/jobs/{job_id}/cancel`、`/rerun` |

### P7 设置与系统
| 编号 | 功能 | 用户能做什么 | 关键入口 |
|---|---|---|---|
| P70 | LLM 供应商配置 | 11 平台档案、密钥掩码、测试连接、拉模型列表、主动启用（不自动切换） | `/api/llm/providers/*` |
| P71 | 模型仓 | 盘点 provider/adapter/model、能力探测、健康检查、绑定配置 | `/api/model-hub/*` |
| P72 | 生图模板配置 | 角色图三视图等模板的增删改查 | `/api/generation/templates` |
| P73 | 通知设置 | 任务完成/失败时通知开关 | `GET/PUT /api/settings/notify` |
| P74 | 媒体服务管理 | 查看/重启/停止 image、video 服务；重启后端 | `/api/media-services/*`、`/api/system/restart-backend` |
| P75 | 项目级设置 | 每项目的参数覆盖/恢复默认 | `GET/PUT /api/project/{pid}/settings` |

---

## 二、专业 Skill 集（技术视角 · 按能力域）

### T0 内容生成管线
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T01 | 五阶段固化管线 | outline→cast→art→script→storyboard，每阶段产物过门才落盘 | `pipeline/stages.py`、`shuohao.py` |
| T02 | 提交公式（四件套） | 全本小说 + 规则原文 + JSON schema + 系统提示词 → 标准 JSON | `submissions/runner.py` |
| T03 | 声明式注册表 | unit/rules/schema/gates/batch_context/context_from/output_file，新增阶段=加声明 | `submissions/spec` + `backend/config` |
| T04 | 两条生成通路 | ①生成台提交（runner）②流水线页（storyboard_fix/shuohao），最终都走同一 h3Prompt 拼装 | `runner.py`、`storyboard_fix.py` |
| T05 | 批次推理与修复循环 | 批次拆分→LLM fill→validate→违规原文回喂修复≤2轮→过门落盘 | `shuohao.py` |
| T06 | 小说理解引擎 | 逐字引文、上下文分块/分卷、角色/场景识别 | `pipeline/analysis.py`、`novel.py` |

### T1 质量门体系
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T10 | skill 原版校验器 | 5 个 shuohao skill 的 validate 本地实跑（结构/枚举/引文/语言分工/三视图等） | `C:\Users\Administrator\.zcode\skills\shuohao-skills\skills` |
| T11 | 确定性门 | 出生设定对账、秒数权威 G4-1、delivery、连续性、生成难点预警等程序化检查 | `submissions/deterministic_gates.py` |
| T12 | 规则规划器 | 声明驱动的上下文策略/门配置 | `submissions/rule_planner.py` |
| T13 | 结构化错误 | 违规逐条 + stage/code/violations/hint，喂回修复 | `robust/errors.py` |

### T2 图片生成引擎
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T20 | 进程内直调 | 不拉 ComfyUI 服务/端口，直调引擎 | `engine_m1/`、`services/h3-image-service` |
| T21 | 三档效率 | draft / balanced-fp8 / lowvram-tiled | PRD F6 |
| T22 | 显存策略 | 批量队列常驻、ensure_vram 安全阀（<4G 卸载重载）、空闲 watchdog | PRD F6 |
| T23 | 一致性方案 | MOSS 不支持 i2i → 提示词固化 + Qwen3-VL 视觉审图 | PRD D2 |
| T24 | 第二摄影机 | Qwen-Image-Edit 2509（支持 1–3 参考图），档案级切换 | PRD F6 |
| T25 | 参考图注入/编号 | Picture 编号=注入位次，Subject Slots v2 独立编号 | CURRENT-DESIGN §0 |

### T3 视频生成与成片
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T30 | H3 分段生成 | 一段=一次 H3 任务（≤15s），段内 [Shot k] + 时间点承载多 Cut | `pipeline/storyboard.py` |
| T31 | 尾帧续接 | 上段成片尾 22 帧 AddGuide 链式续接（fl2v） | CURRENT-DESIGN §0 |
| T32 | 切级生成 | 单个 Cut 独立生成 | `h3cut/{shot_id}/{cut_idx}` |
| T33 | 外部 ffmpeg 拼接 | 全部段成功后 concat，保留 H3 原生声音，faststart | `pipeline/compose.py` |
| T34 | 声音（H3 直出） | 声线唯一来源 cast.voice.prompt，按出场角色程序引用，跨段逐字一致 | PRD F8 / D13 |
| T35 | 视频计划 | 每段视频的提示词/参考/参数计划 | `GET /api/media/videoplans` |

### T4 提示词体系
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T40 | h3Prompt 程序拼装 | 结构（镜头框架/编号/秒数/声线）由代码拼，不让 LLM 写框架 | `pipeline/h3prompt.py`、`storyboard_fix.py` |
| T41 | 双出口 | 自动喂生成 + 单独输出给用户可调（per-shot 持久化） | `h3-prompt.json` |
| T42 | 提示词风格随档案 | H3 复杂格式 / sd2.5 白话时间轴 | PRD D12 |
| T43 | 提示词增强/翻译 | 全集/所选镜终稿一键增强或翻目标语言 | `pipeline/prompt_enhance.py`、`/api/llm/translate` |
| T44 | @引用编译 | 提示词里的 @资产解析为参考图下发 | `GenerationWorkbench.vue` |

### T5 分镜业务
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T50 | 节拍认领 | cut.beats 认领剧本第 n..m 拍，cut.seconds=Σ认领拍秒数（程序权威） | CURRENT-DESIGN §2 |
| T51 | 概念三级 | 场次 Scene → 视频段 Segment → 切镜 Cut | `pipeline/storyboard.py` |
| T52 | 分镜保存/修复 | 段级唯一写入口，连续性校验、切点秒数对账 | `POST /api/storyboard/{pid}/save`、`storyboard_fix.py` |
| T53 | 重点镜头规划 | AI 挑关键切，其余切靠参考图+文字 | `pipeline/keyframes.py` |

### T6 资料包与契约往返
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T60 | skillpack 导出 | 小说+能力+手册+全量出生设定打包给云端 agent | `pipeline/skillpack.py` |
| T61 | 结果包导入 | out/*.json 按依赖序复验落盘，上游失败连坐下游，权威数据不覆盖 | `pipeline/skillpack.py::import_result_zip` |
| T62 | 物料包 exim | 白名单回填产物引用 + 内容覆盖需过质量门 | `pipeline/exim.py` |
| T63 | 导演包 mmxpack | ComfyUI 导演台互通 | `pipeline/mmxpack.py` |
| T64 | 契约原型 | 五份 JSON 契约的结构/字段/语言分工 | 各 skill references/schema.md |

### T7 资产与引用
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T70 | 资产版本链 | 每次生成/上传进历史，可设当前、可恢复 | `pipeline/charassets.py`、`history.py` |
| T71 | 三态与待生成 | 缺失/已出图/生成中，待生成计数联动 | `pipeline/charassets.py` |
| T72 | 引用完整门 | 引用必须存在且在项目目录内（禁绝对路径/越权），引用目标对号 | `pipeline/audit_refs.py`、`ref_roles.py` |
| T73 | 依赖追踪 | 查资产被谁引用（dependents），删改前提示 | `/api/library/{pid}/asset/{kind}/{aid}/dependents` |

### T8 稳健层与运维
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T80 | job 机制 | 原子快照、断点恢复、进度协议、轮询、取消/重跑 | `robust/jobs.py` |
| T81 | 错误分类码 | NETWORK/GATE_FAIL/VRAM/CONFIG/… + 人话 hint + task_id 日志 | `robust/errors.py` |
| T82 | 全链 task_id 日志 | key 脱敏零泄漏、rotating 日志 | `backend/logs` |
| T83 | 历史留档 | 阶段产物/资产覆盖前留档，可恢复 | `pipeline/history.py` |
| T84 | LAN 部署 | 0.0.0.0 + 私网 CORS，自包含分发四件套 | PRD §4 |

### T9 模型与接口层
| 编号 | 能力 | 说明 | 实现 |
|---|---|---|---|
| T90 | LLM 适配 | 11 平台档案、密钥掩码、主动选择（不自动切换） | `backend/llm/` |
| T91 | 模型仓 | provider/adapter/model 盘点、能力探测、健康检查、绑定 | `/api/model-hub/*` |
| T92 | 媒体服务 | 安全代理（probe/stream/blob 防 IDM 抓源）、服务健康 | `/api/media*` |
| T93 | 前后端分离 | Vue3+ElementPlus / FastAPI，仅 HTTP JSON，UI 零业务 | PRD §4 |

---

## 三、功能—代码映射索引（分析用）

| 视图 | 前端入口 | 主要 API 组 | 后端模块 | 落盘契约 |
|---|---|---|---|---|
| 项目 | Projects.vue | `/api/projects*` | `project.py` | project.json |
| 流水线 | Pipeline.vue, Stage.vue | `/api/pipeline/*`, `/api/stage/*`, `/api/jobs*` | `stages.py`, `shuohao.py` | outline/cast/art/script/storyboard.json |
| 资料库 | Library.vue | `/api/library/*` | `charassets.py`, `imgqueue.py` | cast/art.json + images/* |
| 导演台·台本 | Arrange.vue(script) | `/api/script/*` | `storyboard.py` | script.json |
| 导演台·镜头 | Arrange.vue(bench) | `/api/storyboard/*`, `/api/h3prompt/*` | `storyboard.py`, `h3prompt.py` | storyboard.json, h3-prompt.json |
| 导演台·审片 | Arrange.vue(review) | `/api/review/*`, `/api/compose/*` | `review_notes.py`, `compose.py` | videos/*, epXX-final.mp4 |
| 生成台 | GenerationWorkbench.vue | `/api/imgqueue/*`, `/api/submissions/*` | `imgqueue.py`, `runner.py` | 各契约 + images/* |
| 队列 | Queue.vue | `/api/jobs*` | `robust/jobs.py` | jobs 快照 |
| 设置 | Settings.vue | `/api/llm/*`, `/api/model-hub/*` | `llm/`, 模型仓 | config/* |

---

## 四、边界与非目标（分析时的硬边界）

- **明确不做**：多用户/账号、云端部署/公网、自动模型切换兜底、漫画出口、站位独立阶段、智能分镜 PySceneDetect、face_refine、Refine 二采、Semantic Bridge、SelfLift（PRD §6 / CURRENT-DESIGN 首部）。
- **声音**：独立配音层（voice.py）移出主链，仅离线备用；主链=H3 直出（D13）。
- **MOSS 不支持 i2i**：图片一致性靠提示词固化，不靠图生图（D2）。
- **出生设定全链只读**：画幅/单段上限/集数/提示词语言在新建时定死，导入不覆盖（D10）。
- **当前实现基准**：Rev.3.2；M1 引擎 ✅、M2/M3 🟡、M4/M5 ⏳（PRD §7）。

---

## 五、后续分析可切入的角度（备选清单）

1. **功能去重**：P22/P45/P60 三处都能发起生成，是否收敛为一个入口。
2. **恒显无信息 UI**：已清理"非关键·可选出图"一类；继续审视有无类似标签。
3. **文档 vs 代码漂移**：PRD F1 写"三步向导"，实际是单页极简向导（2026-11-29 改版）——文档待同步。
4. **废弃能力残留**：voice.py/站位/独立配音层是否还在 UI 暴露假控件。
5. **里程碑缺口**：M2 script 截断修复、M3 UI 联调、M4/M5 未完成的真实待办盘点。
