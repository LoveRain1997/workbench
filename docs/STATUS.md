# 项目宪法 · 单一进度源（每次开工先读此文件）

**项目**：D:\ComfyExe\workbench · 小说→短剧导演工作台 · 2026-11-14
**最新刷新**：2026-11-28（图片目标模型档案化 + 关键帧规划 + UI 第 6/7 阶段）。业务/契约口径以 `docs/CURRENT-DESIGN.md`（Rev.3.2，2026-11-21）为准；生成层新口径以 `docs/GENERATION-RUNTIME-REV1.md` 为准；图片适配层口径以 `docs/IMAGE-MODEL-ADAPTER-DESIGN.md` 为准；本文件只管进度与纪律，旧口径冲突按「代码 > 新文档 > CURRENT-DESIGN > 早期快照」。

## 定稿决策（不再讨论）
1. **生成引擎层解耦（2026-11-24 最新定稿，覆盖旧决策 1）**：新增 `backend/generation/` 统一生成层——业务只提交语义参数，节点/模型/采样器全部由 Workflow Profile 决定；图片/视频只有 `image.generate`/`video.generate` 两种标准能力。**项目改用清爽的 ComfyUI Server 对接（POST /prompt、/history、/view、WS），进程内直调后端全部移除**（git 历史存档：backend/engine/direct.py、engine/moss.py、engine/registry.py、glue/adapters/*、pipeline/h3video.py，旧调用链本轮零改动、待迁移后清理）。GPU 互斥在 HttpComfyDriver 以 gpu_resource_group 信号量保留。
2. 分发四件套：runtime/python + engine_snapshot + pylibs + plugins
3. 流程=代码（node 直调 shuohao 七脚本+质量门），AI 只在 JSON 契约内填内容
4. 主链 5 阶段：outline→characters→art→script→storyboard（**站位砍掉**）
5. 分镜=一幕戏镜头表；逐镜最小单元生成；参数全从 JSON 提取
6. 配音独立层（不依赖 H3）；MOSS **不支持 i2i**（一致性=提示词固化+Qwen3-VL 审图；参考图仅 H3 视频线）
7. 项目出生设定 project.json（aspect/tier/maxShotSeconds，Rev.2 起含 episodes/minutesPerEpisode）
8. 前后端分离 + UI/业务分离；TDD（测试先行）；MVP 串行，agent ≤2 并发
9. LLM 多平台（GLM Coding Plan 现役；429 立即停止不重试不降级；长输出截断→拆粒度；D7 不静默跨模型 failover）；**全 API 接入**——进程内 llama_cpp 直调已移除，本地模型也走 llama-server/Ollama/LM Studio 的 OpenAI 兼容 API；档案保存时**模型名称必填，不能后补**
10. 导演三诉求已排：变体画廊/变更传播看板/围读模式
11. Rev.3.1 定稿：Segment=一次 H3 任务（≤15s 请求），段内 [Shot k]+时间点承载多 Cut；H3 原生声音直出，独立配音管线退役；MOSS 首帧非前置；续接=上段尾 22 帧锚定（Rev.1 起 22 只作为 Profile defaults.anchor_frame_count 存在一处）；拼接=外部 ffmpeg（-c copy 不裁剪）

## 当前状态（实测，2026-11-24）
- **固化提交**：`11bbcf7` 胶水层 → `d139776` 引擎/稳健层 → `70edab0` 管线 Rev.3.1 → `2d64fbb` API/导演态 → `0a61626` 前端 Rev.3；本文件与审计/设计文档为收尾提交。
- **管线**：六段 Full-reference 提示词、字段级 P0 门、Σ节拍权威秒数、delivery 透传、Subject Slots v2、DESC v2.1、续接/拼接全部落地；真实多段 GPU 画面/听感尚未按 §14.2 三组案例验收。
- **引擎**：MOSS 本机直调 + 采样参数（steps/cfg/sampler/scheduler）端到端；H3 两模式（直接生成/续接上段）；CPU Torch 明确 DEVICE 报错；每段 finally 卸载显存。
- **稳健层**：429/RATE_LIMIT 立即停、TRUNCATED 分类、网络失败不静默 failover、重启残留 running → INTERRUPTED、错误前端分类呈现。
- **UI**：四台（分镜导演台/资料库/编排库/调度）+ 生成工作台/批量工作台/资产抽屉；三态审核、阶段富化、备份校验端点已接；分镜导演台「更多工具」新增「导出导演包（H3）」。
- **导演包导出**：`pipeline/mmxpack.py` + `GET /api/mmxpack/{pid}?ep=N` → `*.mmxpack.zip`（ComfyUI MiniMax H3 Director 可导入）：一个 Segment=一个素材组，Picture 槽位与六段提示词同源，frameCount 按 17k+5 帧格，中文资产名改 ASCII 槽位名，不写 timeline.json；5 个 TDD 用例绿。
- **LLM 设置改造（2026-11-24）**：对标 Open WebUI Connections / LibreChat custom endpoints / LobeHub provider 配置——`settings.validate_provider` 保存前校验（名称/格式/API 地址/模型名必填，http(s) 前缀）；`POST /api/llm/providers/validate` 支持 probe 真连 + 拉 `/models`；设置页补「编辑」按钮与全字段弹窗（含接入方式/上下文/最大输出/模型名必填校验）；旧 llama_cpp 档案显式标红迁移提示，调用时报 CONFIG 不静默降级。空模型名在调用前拒绝；流式 API 返回空内容明确报「检查 /v1 与模型名」并立即停（p04 连续空响应根因治理）。9 个 TDD 用例绿。
- **桌面壳（2026-11-24）**：`desktop/` Electron 壳已落地——自动拉起 `runtime/python` 的 `backend/api.py`、轮询 `/api/projects` 健康检查、加载 `site/dist`、退出清理子进程；Windows NSIS 安装包 + 便携版 exe 已构建到 `dist-electron/`，便携版 `--smoke` 通过。外部数据目录 `%APPDATA%/WorkBenchDirector`（`config/desktop.json` 可改 python/projectsDir），projects 只引用不复制；后端三处 PROJECTS_DIR / 日志 / 配置均支持 `WB_*` 环境变量外置。1 个 TDD 用例。
- **免编译开发版（2026-11-24）**：`desktop/make_dev_shell.js` 生成 `desktop/dev-shell/导演工作台-开发版.exe`（358MB Electron 运行时 + `resources/app` shim，产物不入库）。shim 注入 `WB_DEV_ROOT` 后 require 源码 `desktop/main.js`；`main.js` 改为按「含 backend/api.py」自动探测 ROOT，因此后端 py / main.js / config.json 改动**重启即生效、零编译**。`WB_SITE_URL` + 自动拉起 vite(9200) 让前端源码热更新，vite 不可用则回退 `site/dist`。项目根 `启动开发版.bat` 为双击入口（首次运行自动生成壳，并清掉 `ELECTRON_RUN_AS_NODE`）。实测：改完 main.js 不重新生成壳直接 `--smoke` 通过。
- **自包含分发（2026-11-24）**：`build_runtime.py`（TECH §11 四件套）产出 `dist-runtime/` 绿色目录 **5.82 GiB / 68498 文件**：Electron 运行时 + `resources/{app,backend,site-dist}` + `runtime/python`（打包解释器）+ `engine_snapshot`（ComfyUI 核心白名单 + 661MB `custom_nodes` 实体）+ `pylibs`/`plugins` 清单 + `paths.yaml`（`%RESOURCES%` 启动时具体化到 dataDir）。模型只路径引用不复制；`llm.yaml` 密钥排除；支持 `--dry-run` / `--check` / `--probe` / `--models`。完整构建 19 项自检全绿、包内 python `import` 通过；隔离 `WB_DATA_DIR` 冒烟通过且生成的 `desktop.json` 指向**包内解释器**而非本机。11 个 TDD 用例绿。
- **桌面壳白屏根因修复（2026-11-24）**：用户报「启动没反应」——实测后端 9100 正常、窗口也创建了，但窗口一片空白。**根因**：Vite 默认 `base:'/'` 使 `site/dist/index.html` 产出 `/assets/xxx` 绝对路径，Electron `loadFile()` 从 `file://` 加载时被解析到盘符根 → JS/CSS 全 404 → Vue 未挂载。`--smoke` 只验后端 200 从未验前端渲染，故漏检。修复：`site/vite.config.js` 设 `base:'./'`（hash 路由兼容）+ `index.html` 改标题「导演工作台」/相对 favicon；重新 build 并同步 `site-dist` 到自包含包、轻量版便携版；`main.js` 增加 `desktop-startup.log` 全阶段日志、`did-fail-load`/console 错误捕获、`#app` 挂载检测、`--verify` 验收模式（打印 `FRONTEND_OK`）、白屏时弹可见错误框；顺带把 `stopBackend` 杀 vite 改用 `spawnSync`（异步 taskkill 在 `app.exit()` 前来不及执行，导致 9200 残留、下次热更新失效）。`build_runtime.py --check` 增 2 项白屏防回归自检。三个 exe（自包含/便携/开发版）`--verify` 全部 `FRONTEND_OK`、端口干净释放。另修一个自包含性缺陷：三形态共用 `%APPDATA%/WorkBenchDirector`，`resolvePaths()` 首次把本机 `python` 路径写死进外部 `desktop.json`，导致自包含包被串到本机解释器；现首次只固定 `projectsDir`，python 交回各形态内置 `config.json`（轻量版=本机 / 自包含包=`%RESOURCES%` 包内），隔离数据目录实测 BOOT 日志指向包内 `runtime/python/python.exe`。用户仍可手动在 `desktop.json` 加 python 覆盖。
- **Generation Runtime Rev.1（2026-11-24，生成引擎层解耦第一期）**：`backend/generation/` 九件套落地——contracts（三层参数契约、extra=forbid 拒工作流载荷、9 态 JobStatus、无外部音频输入）、profiles（WorkflowProfile/capabilities/limits/版本元数据）、registry（激活版本 + api_json_hash 校验，JSON 变动强制新版本）、compiler（命名槽位绑定，业务代码不再写 `wf["7"]["inputs"]["text"]=...`；UNSUPPORTED_PARAMETER 不静默）、capabilities（动态能力描述，null=未绑定）、runtime_config（image/video 分离、同 gpu_resource_group 互斥、auto_execute=false）、drivers（**仅 HttpComfyDriver**：/prompt /queue /history /view /upload /object_info /system_stats /interrupt；进程内直调已按用户决定移除、git 存档）、jobs（9 态状态机 + 幂等键去重 + 复用 robust/jobs 线程/进度/日志 + generation_jobs.json 快照 + 重启残留→interrupted）、facade（/api/generation/{capabilities,workflows,images,videos,compile-preview,jobs,cancel,retry,runtime/health}，api.py 两行挂载）。两个占位 Profile：`image.storyboard_grid@1.0.0`（pending_bindings，api_workflow 指向 engine_m1/m1_workflow.json）、`video.reference_segment@1.0.0`（pending_json，defaults.anchor_frame_count=22 唯一出现处）。诚实失败：Profile 未接线时创建任务不执行，blockers 给待补清单。契约文档 `docs/GENERATION-RUNTIME-REV1.md`（含下一阶段 7 项接入清单）。**40 个 TDD 用例全绿**。
- **Generation Runtime Rev.2 接线（2026-11-24 晚）**：Profile 版本纪律首次真实演练——`image.storyboard_grid@1.1.0` **ready**（m1_workflow.json 全量 input_bindings + api_json_hash 登记，编译产物与旧 moss.py 注入点逐项等价有测试锁定；`sampler→sampler_name` 字段映射在绑定层完成）；`video.reference_segment@1.1.0` **pending_bindings**——新工具 `scripts/export_generation_workflows.py` 从 h3video.py 导出 t2v 基线并改写为 **r2v Server 原生形态**（参考图 LoadImage 引用 + Runtime `/upload/image` 上传编排，替代进程内张量内联），`workflows/api/video.reference_segment.v1.json`（2r/15/14 连线正确、length=107 帧格、SaveVideo mp4），prompt/width/height/target_frames→length/seed→11.noise_seed 已绑，references/continuation/audio_output/fps 待真机验证后出 1.2.0。registry.json active 切 1.1.0，1.0.0 占位保留可查。配套 `scripts/start_comfyui_server.py`（读 paths.yaml 拉起 ComfyUI Server --port 8188 --extra-model-paths-config，--check 体检通过）。新增端到端执行链测试（mock driver + auto_execute=true：created→queued→running→completed、prompt_id/文件回写），顺带修掉 facade/runner 重复 QUEUED 转换冲突。**43 个 generation 用例全绿**。
- **Generation Runtime Rev.2 真机验证（2026-11-25 凌晨）**：**解耦链路实测走通**——`scripts/start_comfyui_server.py` 拉起 ComfyUI Server（0.46.3，20s 就绪）→ 后端带 `WB_GENERATION_RUNTIME` 临时配置（auto_execute=true）→ `POST /api/generation/images`（image.storyboard_grid@1.1.0，320×320，seed=42）→ 35s 内 completed，产物 320×320 RGB PNG（147KB）落 ComfyUI output。事件流完整可追溯：created→queued→running→`prompt_id=4c88ff87-…`→/history 轮询→completed。HttpComfyDriver（/prompt /history /system_stats）真机可用；运行时配置外置（WB_GENERATION_RUNTIME）实测生效。**已知边界**：产物仍在 ComfyUI output 目录，/view 下载归档到项目资产（Asset Service）为下一步；视频 1.2.0 仍待真机验证。
- **三层解耦定稿与全量实施（2026-11-25 凌晨，用户确认「模型与工作流解耦：图片不只有 MOSS、视频不只有 H3」）**：**能力 → 工作流注册表 → 模型槽位**三层彻底分离。①路由：`workflows/routing.json`（by_purpose + default），业务请求 `workflow_id` 改**可选**，缺省按用途自动路由；retry 锁定原工作流不随路由漂移。②Profile 语义修正：`required_models` 清空（探测提示性质），模型依赖正式声明改为 `model_slots`（image 3 槽 / video 5 槽含嵌套 `4.lora_1.lora`），具体文件名只存在于 `runtime.model_selection`，`apply_model_slots` 为 compiler/probing 共享实现；`purpose_tags` 声明适用用途。③能力动态化：capabilities 输出 `is_default`/`purpose_tags`/`model_slots`（current+template）/`routing` 摘要。④参数探测（用户定调「所有参数都得测试」）：`generation/probing.py` + `POST /workflows/{id}/probe`——节点类/绑定字段/类型/枚举/模型挂载/插件依赖/输出节点逐项对照真实 Server（数据源 `/object_info` 的 `*_name` 枚举，零写死）；`GET /runtime/models` 动态发现本机模型清单（unet 11 / clip 6 / vae 8 / loras 9）；`GET|PUT /runtime/config`（base_url / auto_execute / model_selection 保存即生效）。真机实测：image 1.1.0 24 项全绿、video 1.1.0 45 项全绿（11 个 H3 插件节点 + 5 个 H3 模型全部确认挂载）、槽位切换编译产物随动。⑤前端：api.js 增 7 个 generation API；设置页新区块 5「生成引擎（ComfyUI 对接）」——Server 地址编辑/检测连接/模型槽位下拉切换（候选=本机实际挂载）/工作流逐项探测报告；测试夹具 `object_info_sample.json`（真机 0.46.3 截取 26 节点类）。**64 个 generation 用例全绿；全量 246 通过 / 3 跳过 / 4 失败**（qwen_edit 既有红灯，无回归）。
- **测试**（runtime python，默认离线套件）：**225 通过 / 3 跳过 / 4 失败**。失败仅剩 `qwen_edit` 未实装 4（模型 TE/VAE 缺失，TDD 红灯占位），与基线一致无回归。
- **图片目标模型档案化 + 关键帧规划 + UI 第 6/7 阶段（2026-11-28，用户定稿「全部开始改造」）**：
  - **调研**：MiniMax-H3-Image（HF 官方页）= 本地 vendored 家族本尊；官方 Edit 语义（≤16 参考图、`<Picture n>` 按注入顺序编号、无负词/6步/cfg=1、官方比例表）正是「人物/场景图确定后帧生成引用出图」的官方答案。设计文档 `docs/IMAGE-MODEL-ADAPTER-DESIGN.md`。
  - **适配层**：`services/h3_shared/profile.py`（ImageModelProfile：h3_image 官方语义 / generic_snap16 兜底）——契约层（imgqueue → /v1/execute）只发 prompt+refs 有序+ratio+seed，`<Picture n>` 编译/尺寸解析/参数白名单全部在服务端档案（plan JSON 顶层 `profile` 键声明，graph_plan.json=h3_image / graph_plan_moss.json=generic）。vendor 官方 ComfyUI 模板发现 `MiniMaxH3ImageConditioning` 节点本身支持 autogrow images 输入 → **单 plan 双模式**（refs 空=纯文生图，refs 非空=图生图）：plan 静态预留 16 个 LoadImage 槽位（ref-1..16），执行器新增 set_link/clear_input 动态接线，模型栈缓存跨请求常驻不弹。imgqueue 帧条目自动携带 refs（复用 h3plan.seg_ref_plan：场景在前人物在后，与视频管线 Picture 编号同源；恒读 image.file 当前指针=手动上传图优先；缺失文件跳过不回退文字）。换模型=换 plan JSON+换 profile+yaml 一行，契约/UI 零改动。
  - **关键帧规划（A 方案）**：`pipeline/keyframes.py`——storyboard 后轻量 LLM（low 档 operation=keyframe_planning）按剧情挑关键切 → storyboard.json `keyframePlan`（指纹=切 frame+人物，分镜变更自动 stale 回落全量）；无 LLM 程序兜底每段第一切（source 诚实标注）。imgqueue kind=frame 按生效计划过滤。API：job 类型 `keyframes` + `GET /api/keyframes/{pid}`。
  - **UI 入口（B 方案，2026-11-28 用户纠正后定稿）**：关键帧 / H3 提示词**不在流水线总览阶段条**——靠后在**导演台（Arrange）**完成：⑥ 生成组新增「关键帧计划」行（状态徽章 未规划/生效 N 切/分镜已变更 + 规划按钮，job 轮询）；H3 提示词块四态徽章（已编辑 > LLM 精修 > 程序拼装 > 未生成，refined 溯源=提交记录 done）+ **「跑 LLM 精修（该镜）」就地按钮**（POST /api/submissions/{pid}/h3_prompt/run unit_key=该镜）。audit.stage_detail h3_prompt 聚合（total/with_prompt/refined/edited）保留作数据源。
  - **四类资产同构（2026-11-28 下午定稿）**：imgqueue 补 `kind=prop`（1:1，art.json props[].image 回填，backfill_one 场景/道具双清单定位）；资料库恢复「关键帧」页签（四类完全同构：版本链/参数/三态/上传/引用；关键切徽标=kfPicks，非关键切灰显可选）；prop/frame 生成通道解禁（AssetOps/genQueue/批量台）；导演台依赖门 = assetReadiness 徽标（人物 x/6 · 场景 x/5 · 道具 x/3 + 去资料库跳转）+ benchGenH3 软门（列缺口可继续）。主旅程：分镜过门 → 资料库补齐设定图（版本链挑版）→ 导演台规划关键帧 → 关键帧出图 → H3 提示词 → 视频。
  - **环境**：backend venv 装 openai（此前全 LLM 调用静默失败根因）；关键帧规划实测通过（原神穿越 source=llm，209 切挑 18，覆盖 17/54 段）。**414 通过 / 1 失败**（c_gate 既有）。
  - **顺带修复**：api._job_imgqueue 给 imgqueue.run 传已删除参数（negative_override/steps/cfg/sampler/scheduler）的运行时 TypeError；image 服务 argparse 补 `--input-root`（supervisor 一直会传，缺定义=启动即崩）；graph_plan.json vendored 模板残留的违规示例提示词默认值已清理。config/media-services.yaml 增 image.plan/megapixels 与 minimax_api 预留节。**412 通过 / 2 失败**（openai 模块未装、c_gate 既有问题，与基线一致）；vite build 通过。
- **运行态**：后端 9100 / 前端 9200 当前未启动；现有项目 `原神穿越`、`妹妹来自日本`。上次运行日志（11-21 22:42）显示后者缺 `h3-prompt.json`，自定义 LLM 档案 p04 连续空响应。
- **仓库卫生**：`backend/config/llm.yaml`（含密钥）与 `projects/` 已在 .gitignore；`projects_backup/` 用户资料、门日志、input/temp 临时图与截图证据均保持未跟踪，不入库。

## 卡点与下一步（严格按序）
1. **真机验证视频工作流（Rev.2 → 1.2.0）**：`scripts/start_comfyui_server.py` 拉起 ComfyUI Server → 用 `compile-preview` 产物经 `POST /api/generation/images`（auto_execute=true）实测图片出图 → 视频模板真机验证 LoadImage 引用/AUTOGROW/AddGuide 链 → 补 references/continuation/audio_output/fps 绑定与 limits → `video.reference_segment@1.2.0` ready。
2. **调用方迁移**（提案 §十一：接通→迁移→回归→再删）：imgqueue / H3Shot / H3Chain / GenerationWorkbench / 前端切到 `/api/generation/*`，回归通过后整体删除旧执行器（engine/direct+moss+registry、glue/adapters、pipeline/h3video——git 已存档）。
3. **qwen_edit 第二摄影机**：HF API 查真实 TE/VAE 路径重下 → 实现 engine/qwen_edit.py → 4 红灯转绿 → registry 注册切换（无模型文件前不假装完成）。
2. **真实环境验收**（CURRENT-DESIGN §14.2）：GLM/第三方 API 档案填好模型名后实测 outline→script 门；H3 链式多段真渲染；compose 审片台成片；三组画面对照。
3. **§14.3 增强项**（方案就绪、独立验收）：anchors/lighting 注入、visual_signature、镜头多样性 advisory。
4. **真机分发验收**：把 `dist-runtime/` 整个目录拷到未装 ComfyUI/Python 的机器，配置 `model_dirs` 后跑一次出图（本机无法模拟「无本机依赖」环境）；如需单文件安装包，把 build_runtime 产物接入 electron-builder 的 `extraResources`（当前 `npm run dist` 仍是轻量版，不含 5.3GB runtime）。

## 推荐辅助 skill（下次会话）
`/handoff`（跨会话交接）· `/make-plan`（修复 1 的实现计划）· `/milestone-review`（MVP-1 验收审查）
已用：prototype(one-shot)/browser-use(验收)/video-forge 经验(compose)。

## 硬纪律（用户定稿，违反=返工）

1. **测试必须走前端 UI**——禁止 CLI/curl 后台跑管线测试。理由：绕过前端=绕过错误显示=用户看不到 429/门失败/截断，等于白跑。正确做法：打开编排库/流水线页 → 点按钮触发 job → 前端轮询进度和错误面板。（单元测试 pytest 例外）
2. **前端必须明确报错**——LLM 429 / 门失败 / max_tokens 截断 / 网络超时，每类都在前端红色面板显示分类码+人话 hint+重试按钮（robust/errors.py 已分类，api.js errorCopy 已映射，notifyError 已实现）。
3. **projects/ 是用户资料**——agent 清理禁碰（cleanup 白名单已加）；阶段产物双副本镜像（projects_backup/）；不用 git 管用户资料；密钥配置 llm.yaml 永不入库。
4. **py 脚本全通用化**——项目专属脚本删除；项目名/路径从参数传入。
5. **固化纪律**——提交按「胶水层→引擎/稳健层→管线→API→前端→文档」分批，显式 git add；用户资料/临时产物/日志不入库。

## 关键文件索引
`docs/README.md`（文档索引）· `docs/STATUS.md`（本文件）· `docs/PRD.md`（需求）· `docs/CURRENT-DESIGN.md`（实现权威口径）· `docs/PIPELINE-SYNC-RULES.md`（改动联动矩阵+教训）· `docs/WORKFLOW-ADAPT-PLAYBOOK.md`（引擎适配手册）
`backend/pipeline/{storyboard_fix,h3plan,h3prompt,h3video,compose,exim,mmxpack,runner}.py` · `backend/glue/*` · `backend/engine/{direct,moss,registry}.py` · `backend/robust/{errors,jobs}.py` · `backend/api.py`
`backend/config/settings.py`（档案校验/KeyMask）· `backend/llm/{client,presets}.py`（全 API 调用）· `site/src/pages/{Arrange,Settings,Queue,Library}.vue` · `site/src/components/generation/*`
`build_runtime.py`（自包含四件套 + 白屏自检）· `desktop/{main,make_dev_shell}.js` · `site/vite.config.js`（`base:'./'` 决定 file:// 不白屏）· `启动工作台.bat`（浏览器版）· `启动开发版.bat`（免编译 exe）· `dist-runtime/导演工作台.exe`（自包含绿色包）· `backend/tests/test_desktop_frontend.py`（白屏防回归）
