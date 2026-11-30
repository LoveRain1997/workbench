# ComfyUI Generation Runtime Rev.1 —— 生成引擎层解耦（2026-11-24 定稿）

> **一句话**：导演工作台只负责描述生成任务（语义参数），ComfyUI 负责执行工作流；
> 图片（`image.generate`）与视频（`video.generate`）是仅有的两种标准生成能力，
> 用什么模型、节点、采样器，由 Workflow Profile 配置决定，业务代码里零硬编码。

## 一、与旧架构的关系（用户 2026-11-24 定稿）

| 决定 | 内容 |
|---|---|
| **方向以最新为准** | `docs/STATUS.md` 旧定稿决策 1「进程内直调、不启 ComfyUI 服务/端口」**作废**。项目改用清爽的 ComfyUI Server 对接（`POST /prompt` / `/history` / `/view` / WS `/ws`）。 |
| **进程内直调移除** | 新 Runtime 不提供进程内后端。整套实现存档于 git 历史：`backend/engine/direct.py`（反向求值 + gpu_mutex）、`backend/engine/moss.py`、`backend/engine/registry.py`、`backend/glue/adapters/*`、`backend/pipeline/h3video.py`（H3 22 节点 Python 拼装 / 22 帧锚点）。`git log -- <path>` 可随时找回。 |
| **不能先删后补**（提案 §十一） | 旧调用链（api.py 旧路由 / imgqueue / GenerationWorkbench / 测试）本轮**零改动**继续可用；统一 Runtime 接通、调用方全部迁移、回归通过之后，旧执行器整体删除。 |

## 二、三层参数（解耦的关键）

| 层次 | 内容 | 归属 |
|---|---|---|
| 业务参数 | 提示词、参考图、尺寸、数量、时长、seed 策略 | `generation/contracts.py`（导演工作台唯一可提交的东西） |
| 工作流参数 | 节点 ID、节点输入、模型文件、采样器、工作流特殊设置 | Workflow Profile（`generation/profiles.py` + `workflows/*.json`） |
| 运行时参数 | ComfyUI 地址、任务 ID、队列、进度、GPU、输出文件 | Runtime 配置（`generation/runtime_config.py` + `runtime.json`） |

硬规则：
- 所有请求模型 `extra="forbid"`，并递归拒绝 metadata 夹带 `class_type/workflow/nodes/...` 载荷——前端永远不能提交节点 ID 或工作流 JSON。
- `prompt` 是编译后的完整提示词，Runtime 不理解小说 / 分镜 / 六段式。
- seed 策略由业务决定（`contracts.default_seed` 可替换），Runtime 不擅自随机。
- 工作流不支持的高级参数 → `UNSUPPORTED_PARAMETER`（422），绝不静默忽略。
- 无任何外部音频输入（契约中不存在 `reference_audio/audio_file` 字段）。
- `22` 帧锚点只在 `workflows/video.reference_segment/1.0.0.json` 的 `defaults.anchor_frame_count` 出现一次。

## 三、代码地图（backend/generation/）

| 文件 | 职责 |
|---|---|
| `contracts.py` | 全部业务契约 + 枚举 + `JobStatus`（9 态）+ `GenerationError`（统一错误码）+ `target_frames()` |
| `profiles.py` | `WorkflowProfile` / capabilities / limits / `InputBinding` / `WorkflowVersionMeta` / `capability_view()` |
| `registry.py` | 加载 `workflows/`、激活版本（`registry.json`）、`api_json_hash` 校验（JSON 变动必须生成新版本） |
| `compiler.py` | 命名槽位绑定（`input_bindings`）→ API Workflow JSON；能力/限制校验；编译快照；`UNSUPPORTED_PARAMETER` |
| `capabilities.py` | 动态能力描述（`null` = 尚未绑定，不代表无限制） |
| `runtime_config.py` | image/video 分离服务配置、GPU 资源组、`auto_execute`、`WB_GENERATION_RUNTIME` 环境变量 |
| `drivers.py` | `HttpComfyDriver`（唯一真实后端：官方 API 全端点 + 组内并发信号量）+ `PendingDriver`（未接线占位） |
| `jobs.py` | 9 态状态机 + 幂等去重 + 编译快照/输入资产版本/实际输出持久化；复用 `robust/jobs.py` 的线程/进度/日志/错误分类 |
| `facade.py` | `/api/generation/*` 路由 + `install(app)`（api.py 只加两行） |
| `workflows/` | `registry.json`（激活版本）+ `<workflow_id>/<version>.json`（Profile） |

## 四、参数契约要点

- 公共必填：`request_id`、`project_id`、`target_type`、`target_id`、`workflow_id`、`prompt`、`idempotency_key`（幂等键由调用方生成，服务端不代生成，重复提交直接复用既有任务）。
- 图片：`purpose`（generic/character/character_view/scene/prop/storyboard_grid/keyframe）、`width/height`（可空=Profile 默认）、`seed_strategy`（fixed/increment 必须显式给 seed）、`output_format`、`references[]{asset_id, role, order, strength?}`（order 必须唯一，业务层统一维护）、`mask_asset_id?`、`advanced?`（steps/cfg/sampler/scheduler/denoise/clip_skip/batch_size，None=Profile 默认）。
- 视频：`episode_id/segment_id`、`width/height/duration_ms/fps` 必填；`duration_ms` 是业务权威时长，`target_frames` 仅是推导目标，最终必须保存 `actual_frames/actual_duration_ms`；参考角色固定四件套 + keyframe/style/other；一个 Segment 一个任务，宫格不拆 Cut（多张 `storyboard_grid` 直接 422）；`continuation{mode, previous_segment_id, previous_video_asset_id, anchor{side, frame_count?}}`；`audio_output.mode`（workflow_default/enabled/disabled，输出策略而非输入音频）。

## 五、Workflow Profile 与版本管理

Profile 字段：`workflow_id / version / kind / api_workflow / status / comfyui_requirements / capabilities / input_bindings / output_bindings / limits / parameters / defaults / version_meta{api_json_hash, comfyui_version, custom_nodes, model_dependencies, ...}`。

- `status`：`ready`（可执行）/ `pending_bindings`（有 JSON、绑定留空）/ `pending_json`（等 API JSON）。
- `input_bindings`：`{业务参数名: {node, input, source?, transform?} | null}`——业务代码从此不再写 `workflow["7"]["inputs"]["text"] = prompt`；`transform` 走 `compiler.TRANSFORMS` 注册表（int/float/str/target_frames 已内置；模型专属转换如 snap_size、reference_tensors 属于工作流实现，待真实 JSON 提供）。
- **API JSON 改动 → sha256 变化 → `API_JSON_HASH_MISMATCH`（409），必须生成新版本**；历史任务永久保存当时的版本与参数快照。
- Rev.1 两个 Profile 均为占位（image 指向既有 `engine_m1/m1_workflow.json` 但绑定留空；video 无 JSON）——这正是提案要求的「input_bindings 先留空」。

## 六、统一任务生命周期

9 态：`created → queued → running → completed/failed/partial/cancelled/interrupted`；`cancel_requested` 由执行器确认后推进。非法流转 409 `INVALID_STATE_TRANSITION`。

- `job_id`（我方 `wb_job_*`）≠ `comfy_prompt_id`（ComfyUI 返回），两者都保存。
- 记录持久化 `logs/generation_jobs.json`（原子写）；重启残留非终态 → `interrupted`，不自动复跑。
- 取消：`/interrupt` 是全局中断不是精确取消，响应里显式标注 `precise=false`，不伪装。

## 七、Facade API（业务接口，非 ComfyUI 官方端点）

| Method | Path | 说明 |
|---|---|---|
| GET | `/api/generation/capabilities` | 动态能力描述（image/video 分组 + runtime 配置） |
| GET | `/api/generation/workflows`、`/workflows/{id}` | 工作流列表 / 参数说明 / 绑定诊断 |
| POST | `/api/generation/images`、`/videos` | 创建任务（契约校验 → 编译快照 → 9 态 Job） |
| POST | `/api/generation/compile-preview` | dry-run：不建任务，只出契约校验与 blocker 清单 |
| GET | `/api/generation/jobs`、`/jobs/{id}`、`/jobs/{id}/events` | 任务查询 / 状态事件流 |
| POST | `/api/generation/jobs/{id}/cancel`、`/retry` | 取消（重试=按原快照创建新任务，不覆盖历史） |
| GET | `/api/generation/runtime/health` | ComfyUI Server 健康（`/system_stats`） |

**诚实失败原则**：Profile 未接线时 `POST /images` 仍创建任务（`status=created`、`execution.enabled=false`），响应 `blockers` 列出待补项（pending_json / pending_bindings），绝不假装生成。

## 八、下一阶段：接入真实工作流（提案 §十三 7 项）

1. **图片工作流 API JSON**（`File → Export Workflow (API)`）→ 新建 Profile 版本 + 登记 hash + 填 `input_bindings`（prompt/width/height/count/seed/advanced.*）。
2. **视频工作流 API JSON** → 同上（prompt/width/height/target_frames/references/continuation 锚点/audio）。
3. 节点依赖清单 → `comfyui_requirements`（ComfyUI 版本 + 自定义节点）。
4. 图片输出示例 → `output_bindings` + 产物落盘规则。
5. 视频输出示例 → `actual_frames/actual_duration_ms/容器/编码/音频` 回填 `ActualOutput`。
6. 参数清单 → `parameters[]` / `limits`（null 全部落实为真实边界）。
7. 续接示例 → `continuation` 映射 + `anchor.frame_count` 真值。

完成后：`runtime.json` 设 `auto_execute=true`，`POST /api/generation/images|videos` 即真实出图/出片；随后按 §十一 迁移旧调用方（imgqueue / H3Shot / GenerationWorkbench / 前端），回归通过后整体删除旧执行器。

当前已有素材坐标：图片 API JSON `engine_m1/m1_workflow.json`（节点 1..9：UNETLoader/CLIPLoader/VAELoader/CLIPTextEncode×2/EmptyFlux2LatentImage/KSampler/VAEDecode/SaveImage）；视频工作流只有 Python 拼装（`backend/pipeline/h3video.py`，节点 1..20/2r/13v/14v，蓝本 JSON 不在仓库内）。
