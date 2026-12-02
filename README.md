# ComfyExe Workbench · 小说 → 短剧 AI 导演工作台

把一部小说自动改编成可发布的竖屏短剧：**LLM 五阶段流水线（大纲→角色→美术→剧本→分镜）+ 质量门 + 角色/场景/道具资产图 + 自适应分镜宫格 + H3 视频生成**。AI 自动打底全部产物，导演在工作台上对每个节点微调、重跑、定稿——「AI 自动打底 + 导演全程可微调」是产品的灵魂交互。

![分镜导演台](docs/screenshots/07-director-bench.png)

> **给 AI agent 的话**：本项目提供完整 CLI（`backend/cli.py`），你不需要打开浏览器就能驱动全流程——见下方 [CLI：AI 命令行接入](#cli-ai-命令行接入)。

---

## 核心能力

| 能力 | 说明 |
|---|---|
| **五阶段流水线** | outline → cast → art → script → storyboard，每阶段 LLM 产出标准 JSON 契约，21+ 道质量门逐阶段校验，不过门不出盘 |
| **资产图生成** | 角色三视图 / 场景设定图 / 道具图，画风唯一通道 = `style.anchor` 文本锚点（锚图只作蒸馏输入，杜绝画风污染） |
| **自适应分镜宫格** | 逐段 LLM 导演级 panel 规划 + 三道质量门（覆盖率/差异度/时间连续）+ 程序兜底，图片模型只负责视觉化 |
| **H3 视频生成** | 内嵌生图/视频双服务（vendor ComfyUI 内核），Ref2VA 参考注入、段间续接、切级生成、成片合成 |
| **三种导出包** | AI 资料包（给云端 AI 跑五阶段）/ 导演包（给 ComfyUI H3 Director 插件直接出片）/ 物料包（外部生成产物回填） |
| **断点续跑** | job 机制：LLM 429 / 门失败 / 中断后重跑自动跳过已完成单元；重生成全部版本化（`_v{n}` + history 链） |

## 界面导览

### 1 · 项目总览与新建向导

新建只收「项目名 + 小说 txt」：集数、单集时长由小说体量自动推断，画幅/单段上限/画风锚点一屏定完，其他全部走默认、生成时按需覆盖。

| 项目总览 | 新建向导 |
|---|---|
| <img src="docs/screenshots/01-projects.png" width="100%"/> | <img src="docs/screenshots/02-new-project.png" width="100%"/> |

### 2 · 五阶段流水线

大纲 → 角色 → 美术 → 剧本 → 分镜，每步「生成 → 过质量门 → 落盘」，出生设定（画幅/档位/单段上限/集数/画风锁）全链只读；右上「资料包」一键把小说 + 流水线能力 + 出生设定打给云端 AI 代跑，回传结果过本地同款质量门落盘。

| 流水线主界面 | 资料包导出/导入 |
|---|---|
| <img src="docs/screenshots/03-pipeline.png" width="100%"/> | <img src="docs/screenshots/04-skillpack.png" width="100%"/> |

### 3 · 资料库（资产枢纽）

角色 / 场景 / 道具 / 分镜帧四类资产，卡片展示契约要点与生成状态；每个资产可单图重生成（版本化 `_v{n}` + history 链），原始契约 JSON 随时可查——数据永远以契约为准，图片只是契约的视觉化。

| 角色契约与资产 | 场景契约与资产 |
|---|---|
| <img src="docs/screenshots/05-library-characters.png" width="100%"/> | <img src="docs/screenshots/06-library-scenes.png" width="100%"/> |

### 4 · 分镜导演台（主战场）

三栏工作区：左侧剧集/场次导航，中间分镜卡与关键帧画面，右侧提示词工作区（语义章节解析、参考素材、生成器）。检查器里每一项都来自契约 + 程序权威秒数，导演改的是「节点」，不是「碰运气重roll」。

| 检查器 · 提示词工作区 | 审片 · 成片播放 |
|---|---|
| <img src="docs/screenshots/08-inspector-prompt.png" width="100%"/> | <img src="docs/screenshots/09-review.png" width="100%"/> |

审片页支持对当前镜打批注（8 类问题下拉 + 转工单），批注可直接驱动重新生成：

| 审片批注面板 | 生成调度（全项目队列） |
|---|---|
| <img src="docs/screenshots/10-review-notes.png" width="100%"/> | <img src="docs/screenshots/11-queue.png" width="100%"/> |

### 5 · 设置

LLM 多档案管理（base_url / api_key / model / 最大输出），密钥只存本地、永不入库；生图/视频引擎状态实时可见。

![设置 · LLM 档案表](docs/screenshots/12-settings.png)

## 架构一览

```
site/          Vue3 + Vite + Element Plus 前端（纯渲染，零业务逻辑）
backend/       Python FastAPI（9100）
  ├─ pipeline/    五阶段管线 + 质量门 + 分镜/宫格规划 + h3 提示词 + 导出导入(exim/skillpack/mmxpack)
  ├─ llm/         全 API LLM 调用（多档案 + KeyMask 脱敏 + token 预算）
  ├─ robust/      统一错误协议 + job 机制
  ├─ novel_context/ 小说上下文引擎（格式侦察/证据/检索）
  ├─ cli.py       ★ AI 命令行入口
  └─ config/      llm.yaml（密钥，永不入库）+ settings.py（档案校验）
services/      生图 / 视频双服务（vendor ComfyUI 内核 + supervisor 按需拉起 + 空闲自动卸显存）
projects/      用户项目数据（不入库）
docs/          设计文档索引（docs/README.md）+ 界面截图（docs/screenshots/）
```

## 快速开始（分发版：三步走）

### 0. 环境要求

- **Windows 10/11**；NVIDIA GPU（真正出图/出视频需要，仅跑 LLM 五阶段不需要）
- 已 clone 本仓库（或下载 zip 解压）；**不需要**预装 Python——`install.bat` 会下载便携版到 `services/runtime/python/`
- Node.js 18+ **仅前端构建需要**：有 Node 就自动 `npm install + build`；没有也能启动（会提示你装 Node 或直接用已构建好的 `site/dist`）
- 一个 OpenAI 兼容的 LLM API（五阶段流水线用）

### 1. 一键安装（依赖 + 配置模板）

双击 **`install.bat`**。它自动做四件事：

| 步骤 | 内容 |
|---|---|
| 1/4 | 从 `*.example` 模板创建本地配置（`backend/config/llm.yaml`、`config/engine-mode.yaml`、`config/server-settings.yaml`）——**从不覆盖已有真值** |
| 2/4 | 下载便携 Python 3.13.12 + pip（国内镜像，跳过已存在） |
| 3/4 | `pip install -r backend/requirements.txt`（后端依赖）。**媒体服务的 torch 全家桶不在这里**——走第 2 节的服务路线 |
| 4/4 | 有 Node 则 `npm install + npm run build` 产出 `site/dist`（前端构建产物） |

可选：`install.bat desk` 额外装 Electron 桌面壳依赖。

### 2. 配置 LLM 与生成引擎

**LLM（必须）**：启动后到「设置」页填 provider（base_url / api_key / model），或直接编辑 `backend/config/llm.yaml`（模板见 `backend/config/llm.yaml.example`）。密钥只存本地、永不入库。未配置时流水线报 `[CONFIG]` 并引导到设置页。

**生成引擎（出图/视频才需要）**，二选一：

- **comfyapi（推荐，默认）**：`config/engine-mode.yaml` 保持 `mode: comfyapi`，自己启动一个 ComfyUI，`base_url` 指向它（默认 `http://127.0.0.1:8188`）。此时本仓库的媒体服务依赖**不用装**——Req2VA 这类工作流直接提交给外部 CF。
- **local（内嵌服务）**：把 `config/engine-mode.yaml` 改成 `mode: local`，由后端 supervisor 按需拉起 `services/h3-image-service`（8121）/ `services/h3-video-service`（8122）。这需要 GPU 且要装内嵌运行时：`services/runtime/python/` 需自备含 torch 的 Python 环境（分发包不含模型权重与 torch  wheels；依赖清单见 `services/h3-image-service/requirements.txt` 与 `vendor/requirements.txt`）。空闲 300s 自动卸显存——**服务进程不在是常态，不是崩溃**。
- 模型权重不入库：`models/` 是本机模型仓的 junction，设置页「模型设置」可改指向。

### 3. 启动

双击 **`打开工作台.bat`**（无黑窗，后端没起会拉起 + 自动开浏览器）；停止用 `退出工作台.bat`。访问 **http://127.0.0.1:9100**（后端直接托管 site/dist，不需要 vite）。

> 源码开发者：改了 `site/` 后需重跑 `cd site && npm run build`；后端 `python backend/api.py`。CLI 与 AI agent 接入见下节。

### 4. 跑第一个项目

界面：新建项目（名称 + 小说 txt）→ 流水线逐阶段「生成」→ 完成后进「导演台」生成资产图/分镜宫格/视频。

命令行：见下节。

## CLI：AI 命令行接入

所有调用走运行中的后端 HTTP（job 锁 / 质量门 / 断点续跑全部生效，不绕过执行链路）。

```bash
python backend/cli.py help              # 完整帮助
python backend/cli.py status            # 后端/项目总览
```

### 典型 AI 工作流（全程命令行）

```bash
# 1. 建项目（小说全文）
python backend/cli.py project create --name 我的项目 --book D:/novels/book.txt

# 2. 跑流水线（缺省自动从下一未完成阶段续跑全链；也可 --stage outline 单跑）
python backend/cli.py run 我的项目            # 逐行吐日志，跑到终态退出（退出码 0/1）

# 3. 查状态 / 资产
python backend/cli.py project status 我的项目
python backend/cli.py assets 我的项目         # 各类资产多少有图

# 4a. 导出 AI 资料包 → 发给外部 AI（WorkBuddy 等）按包内 SKILL.md 跑五阶段 → 拿回 result.zip
python backend/cli.py export skillpack 我的项目 -o skillpack.zip
python backend/cli.py import skillpack 我的项目 result.zip

# 4b. 导出导演包 → 本机 ComfyUI 的 MiniMax H3 Director 插件「导入导演包」直接出片
python backend/cli.py export mmxpack 我的项目

# 4c. 导出物料包 → 外部生成产物后回填
python backend/cli.py export bundle 我的项目
python backend/cli.py import bundle 我的项目 bundle.json

# 机器可读输出（任何命令加 --json）
python backend/cli.py project status 我的项目 --json
```

### 行为约定（AI 集成必读）

- **退出码**：`0` 成功 · `1` 业务失败（错误含 `[CODE] hint`，如 `[CONFIG]` = LLM 未配置、`[RATE_LIMIT]` = 额度用尽）· `2` 后端不可达。
- **后端未启动**：先 `python backend/api.py`（或 `run_backend.bat`），端口 9100。
- `run` 是轮询式：逐行输出 job 日志，终态（done/error/cancelled）才退出；`--json` 在终态输出完整 job JSON。
- 中文项目名/路径已做 URL 编码处理，可直接传。

## 三种导出包（互不通用）

| 包 | 格式 | 去处 |
|---|---|---|
| **AI 资料包** | `skillpack.zip`（SKILL.md + 小说 + 全量出生设定 + 画风锚 + 五阶段规则 + 原版质量门脚本） | 发给外部 AI agent，按手册跑五阶段，回传 `result.zip` 导入（本地已有内容永不覆盖，过门才落盘） |
| **导演包** | `*.mmxpack.zip`（pack.json + asset_groups/NN + Picture 槽位媒体） | 本机 ComfyUI 插件 [ComfyUI_MiniMaxH3_Director](https://github.com/AIMixer/ComfyUI_MiniMaxH3_Director)（作者 [B 站主页](https://space.bilibili.com/1997403556)）点「导入导演包」直接出片 |
| **物料包** | `bundle.zip`（全部契约 JSON + 待生成清单） | 外部模型/人工生成产物后回填（过质量门才落盘） |

工作台界面右上「导出中心」提供同能力（三种包并排说明用途）。

## 关键机制（给协作者/AI 的话）

- **质量门**：每阶段产物过门才落盘；门失败带结构化错误（阶段/违规明细/修复建议），前端红色面板展示。
- **提示词语言纪律**：LLM 产出单一语言（默认英语，省 token）；机器提示词字段一律英文，画风由服务端统一注入。
- **画风唯一通道**：`style.anchor` 文本；锚点图永不进生成 refs（只作视觉蒸馏输入）。
- **版本化**：凡重生成 → `_v{n}` 递增 + history 链；单图可删（删当前版本回落 history）。
- **改动联动**：改流水线任何一环前先过 [`docs/PIPELINE-SYNC-RULES.md`](docs/PIPELINE-SYNC-RULES.md) 的联动同步矩阵（LLM 流水分析改动必须同步导出 skill 包等）。
- **服务拓扑**：一律访问 `http://127.0.0.1:9100`（后端托管 site/dist）；媒体服务按需拉起、空闲自动卸载显存。

## 文档

| 文档 | 内容 |
|---|---|
| [`docs/README.md`](docs/README.md) | 文档分层索引（14 份现行文档） |
| [`docs/STATUS.md`](docs/STATUS.md) | 项目宪法：定稿决策、硬纪律、关键文件索引 |
| [`docs/PRD.md`](docs/PRD.md) | 产品需求 v1.0（含行业对拍附录） |
| [`docs/CURRENT-DESIGN.md`](docs/CURRENT-DESIGN.md) | 当前实现权威口径 |
| [`docs/PIPELINE-SYNC-RULES.md`](docs/PIPELINE-SYNC-RULES.md) | 改动联动矩阵与工程教训 |
| [`docs/WORKFLOW-ADAPT-PLAYBOOK.md`](docs/WORKFLOW-ADAPT-PLAYBOOK.md) | ComfyUI 工作流适配手册 + 引擎性能经验 |

## 仓库说明

- **发布边界**：源码 + 配置模板 + 前端源码入库；LLM 密钥、用户项目（`projects*/`）、生成产物（`output/`）、模型权重（`models/`）、内嵌 Python 运行时（`services/runtime/`）、前端构建产物（`site/dist/`）、node_modules 均**不入库**。新用户按上面「一键安装」三步补齐依赖与配置即可。
- `projects/`、`projects_backup/`、`backend/config/llm.yaml`（密钥）、`output/`、日志与临时产物均不入库（见 `.gitignore`）。
- `services/*/vendor/` 内嵌 ComfyUI 内核（GPL-3.0）：分发时需遵守其开源义务；vendor 关键文件有指纹守卫（`backend/tests/test_vendor_bridge.py`），CF 升级不同步会红灯。
- 测试：`cd backend && python -m pytest`（质量门/导出导入/契约回归）。

## License

项目代码许可随发布定案；`services/*/vendor/` 下的 ComfyUI 内核代码遵循 **GPL-3.0**（上游 LICENSE 同目录）。
