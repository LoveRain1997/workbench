# Workbench 本地 H3 图片与视频推理服务剥离完整技术方案

- **版本**：Rev.3.0（2026-11-27）
- **基线**：用户评审版 B+（Vendor Snapshot + 完整递归依赖闭包）
- **范围**：`D:\ComfyExe\workbench`
- **交付形态**：`services/h3-image-service`、`services/h3-video-service` 两个独立 Git 仓库 + Workbench Client 接入

---

## 0. 核心定义（本项目正式口径，逐字采用）

> 本项目保留现有 ComfyUI 环境中成熟的 Python、PyTorch、CUDA 模型运行基础，以及 ComfyUI/models 的模型资产目录。
>
> 新建 H3 Image Service 和 H3 Video Service，采用独立 Python 运行时、独立 FastAPI Controller 和独立 PyTorch Engine 子进程。
>
> 两个服务直接负责模型加载、推理、采样、LoRA、VAE、显存管理及结果处理，不再依赖 ComfyUI 的 Workflow、节点系统和执行框架。
>
> ComfyUI 仅保留为历史模型资产的来源和默认目录位置，不参与新系统的运行。

**一句话**：不是把 ComfyUI 搬进两个微服务，也不是重新实现 PyTorch 推理内核；而是**直接复制 ComfyUI 已实现的模型执行代码，保留实现、剥离框架**，把模型执行能力变成我们自己维护的独立服务。

### 0.1 "自研"的正确含义（防止误解）

| 自研 | 不自研（直接复制） |
|---|---|
| 服务封装（FastAPI Controller） | H3 模型架构 `model.py` |
| 进程管理（Engine 子进程启停） | Attention / RoPE / `attention.py` |
| API 契约与任务状态机 | Quant Ops `quant_ops.py` / `ops.py` |
| GPU Lease / 配置体系 | `model_management.py` / `model_patcher.py` |
| Workbench Client 与资产回填 | LoRA 加载注入、VAE、Offload / 显存管理 |

**不重新发明模型架构、采样器、权重加载器和显存管理。** 自研的是服务层，不是 PyTorch 推理内核。

### 0.2 方案选型（A / B+ / C）

| 方案 | 做法 | 判断 |
|---|---|---|
| A | 只复制 4 个模型文件 | ❌ 不可行。`model.py` 依赖 `comfy.model_management` / `comfy.ops` / `comfy.quant_ops` / `comfy.patcher_extension` / `comfy.ldm.modules.attention`，缺一个都跑不起来 |
| **B+** | **复制模型实现及完整递归依赖闭包，保留原包路径，逐步剥离框架层** | ✅ **选定** |
| C | 整个 ComfyUI 内核 + 执行框架全复制 | ❌ 初期不需要，等于把工作流系统一起搬进来，违背核心定义 |

B+ 的精确定义：**Vendor Snapshot + dependency closure**。逐字复制源文件，保留 `comfy.ops` 等原始 import 路径（绝不批量改名为 `engine.ops`，否则内部绝对 import 失效），后续改动以独立 patch 记录。

---

## 1. 实施原则（八步法）

```
第一步：固定 ComfyUI 上游 Commit
第二步：提取 H3 Image / H3 Video 模型入口
第三步：递归扫描 comfy.* import
第四步：形成最小依赖文件清单
第五步：保留原始包路径复制到 vendor/
第六步：扫描运行期动态依赖和全局状态
第七步：排除 Node / Workflow / UI 执行层
第八步：在独立 Python 环境启动验证
```

**关键警告**：Python import 扫描只能找出静态依赖。`importlib` 动态导入、插件注册、全局配置和路径查找也必须检查——**不能仅凭 import 闭包完整就宣称可运行**。

---

## 2. Vendor Snapshot 设计

### 2.1 目录结构（两个仓库各自一份）

```
h3-image-service/
├── app/                          # 自研：API、任务状态
│   ├── main.py
│   ├── api/{health,images,tasks,runtime}.py
│   ├── controller/{task_store,engine_supervisor}.py
│   └── core/{config,errors,logging}.py
│
├── vendor/                       # 复制：ComfyUI 模型执行代码
│   └── comfy/
│       ├── __init__.py
│       ├── ldm/
│       │   ├── minimax/{model,vae,audio_vae,controlnet}.py   （image 只需 image 相关）
│       │   ├── common_dit.py
│       │   └── modules/attention.py
│       ├── ops.py
│       ├── quant_ops.py
│       ├── model_management.py
│       ├── model_patcher.py
│       ├── model_sampling.py
│       ├── model_prefetch.py
│       ├── patcher_extension.py
│       ├── rmsnorm.py
│       └── ...（递归闭包其余文件）
│
├── engine/                       # 自研：调用 vendor 的推理封装
│   ├── loader.py                 # 权重路径配置、调用 comfy 加载器
│   ├── device.py                 # 运行设备控制（不修改 vendor 源码）
│   └── runner.py                 # 推理入口，组装 comfy 调用参数
│
├── patches/                      # 独立补丁，不改 vendor 原件
│   ├── 0001-model-path-config.patch
│   ├── 0002-runtime-device-control.patch
│   └── 0003-remove-comfy-ui-dependencies.patch
│
├── runtime/                      # 嵌入式 Python
├── config/
├── vendor-manifest.json
└── pyproject.toml
```

`h3-video-service` 采用相同结构，`vendor/comfy/ldm/minimax/` 下包含 FL2VA / Ref2VA 所需全部模型文件。

### 2.2 保留原始包路径（硬要求）

- `vendor/comfy/ops.py` 里的 import 保持 `comfy.xxx`
- 服务启动时把 `vendor/` 加入 `sys.path`，使 `import comfy.ops` 解析到 vendor 副本
- **禁止**批量重命名 `comfy.ops` → `engine.ops`（内部绝对 import 会断）
- 修改需求一律通过 `patches/` 记录，必要时在启动时打 patch

### 2.3 Vendor Manifest

每个服务维护 `vendor-manifest.json`：

```json
{
  "upstream": "https://github.com/Comfy-Org/ComfyUI",
  "source_revision": "固定 Git Commit",
  "vendor_mode": "dependency_closure",
  "entrypoints": [
    "comfy/ldm/minimax/model.py",
    "comfy/ldm/minimax/vae.py"
  ],
  "patches": [],
  "file_hash_manifest": {
    "comfy/ops.py": "sha256:...",
    "comfy/model_management.py": "sha256:..."
  },
  "external_deps": ["comfy_aimdo", "comfy_kitchen", "einops", "psutil", "torch"],
  "generated_at": "2026-11-27T..."
}
```

用途：上游更新时能分清"哪些来自上游、哪些是自己的改动"，并用 hash 检测 vendor 被误改。

### 2.4 双仓库共享策略

- 两个仓库**各自保留一份相同版本的 Vendor Snapshot**
- 通过 `source_revision` + 同步脚本保持核心代码版本一致
- 不建第三个共享 Git 仓库
- 代价：共享内核少量代码重复；收益：两个服务完全独立安装、独立运行、可各自调参

---

## 3. 剥离边界

### 3.1 保留（逐字复制）

| ComfyUI 模块 | 处理 |
|---|---|
| MiniMax 模型架构（`model.py`） | 原样复制 |
| `audio_vae.py` / `vae.py` / `controlnet.py` | 原样复制 |
| Attention / RoPE（`attention.py`） | 原样复制 |
| Quant Ops（`quant_ops.py` / `ops.py`） | 原样复制 |
| Model Management（`model_management.py`） | 原样复制后逐步配置化 |
| Model Patcher / Model Sampling | 原样复制 |
| Model Prefetch / Patcher Extension | 原样复制 |
| LoRA 加载与注入 | 保留成熟实现 |
| VAE 加载与解码 | 保留成熟实现 |
| Offload / 显存管理 | 保留成熟实现 |

**特别强调**：不要自行重写 `model_management`、`model_patcher`、`quant_ops`。这些模块承担权重补丁、设备搬运、量化算子、显存管理，比表面复杂；复用成熟实现比重写后对比输出可靠得多。

### 3.2 剥离（不复制）

| ComfyUI 模块 | 处理 |
|---|---|
| Workflow Executor（`execution.py`） | 剥离 |
| Node Registry（`nodes.py` / `comfy_extras/`） | 剥离 |
| PromptServer | 剥离 |
| UI / Web Server | 剥离 |
| 工作流 JSON | 剥离 |

### 3.3 运行期动态依赖检查（第六步）

除静态 import 外，必须检查：
- `importlib.import_module` 动态导入
- 节点/算子插件注册（若 vendor 代码里有）
- 全局配置读取（路径、设备、quantization flag）
- `folder_paths` 类路径查找（改为服务配置）
- `comfy.model_management` 里的全局状态初始化

---

## 4. 许可证合规（P0 前置）

- ComfyUI 官方仓库使用 **GPL-3.0**
- 复制代码本身允许；但如作为修改版对外分发，必须遵守 GPL-3.0 的**源码提供、版权声明、许可证义务**
- **不能通过重新命名文件或更换目录规避**
- 若两个仓库未来要闭源商业分发，必须在代码迁入前处理许可证问题
- 参考：ComfyUI 官方 LICENSE

---

## 5. 现状分析（源码实证）

### 5.1 图片生成链路

**主入口**：`POST /api/imgqueue/run`（`backend/api.py:2819-2840`）

```
site/src/api.js:211 → POST /api/imgqueue/run
  → jobs_create → wb_jobs.submit
  → _job_imgqueue → pipeline/imgqueue.py:98-209
  → glue.gateway.execute → glue/adapters/moss_adapter.py:125-171
  → engine/moss.py:79-136（9 节点 workflow 构造）
  → engine/direct.py:272-310（进程内 ComfyUI 执行）
```

**5 个生图入口**（改造都要覆盖）：`/api/imgqueue/run`、`/api/library/{pid}/character/{aid}/views/generate`、`/api/storyboard/{pid}/grid/{seg_id}`、`/api/generation/sessions/{id}/run`、`/api/generation/images`（新 Runtime，未启用）。

**workflow 注入点**（`engine/moss.py:79-106`）：UNETLoader/CLIPLoader/VAELoader 文件名、正负提示词、`width/height`（ratio + base 512 对齐 16）、KSampler（seed/steps/cfg/sampler/scheduler）、SaveImage prefix。

**返回**：`saved_files` → `projects/<pid>/images/<kind>/` → `cast.json`/`art.json`/`storyboard.json` 回填。

### 5.2 视频生成链路

**主入口**：`POST /api/storyboard/{pid}/h3video/{shot_id}`（`api.py:1742-1758`）

```
api.js:271 runH3Shot → POST
  → _job_h3video（api.py:1694-1739）
  → H3VideoAdapter.execute（asyncio.to_thread）
  → pipeline/h3video.py:491-643 generate_shot
  → engine/direct.execute
```

**H3 参数**（`h3video.py:127-269`）：`prompt`、`length=align_frame_count(seconds×24)`、`width/height`、`noise_seed`、`ref_images` 张量（场景→宫格→人物→风格）、链式尾 22 帧加噪 0.5 + 同步音频 → `MiniMaxH3AddGuide`。模型/采样器写死：8 步 turbo、lcm、sgm_uniform、fps 24。

**返回**（`h3video.py:624-643`）：`{shotId, ok, file, seconds, frames, size, seed, elapsed_s, vram_peak_gb, prompt, ref}`，落盘 `projects/<pid>/videos/<shotId>.mp4`。

### 5.3 从耦合到服务化的改造点

| 当前耦合 | 服务化改造 |
|---|---|
| `engine/direct.py` workflow 执行 | Engine 子进程调用 vendor 模型代码，不构造 workflow |
| ComfyUI 模型加载器 | vendor `model_management` 原样复用，路径改配置 |
| `jobs.report()` 直写日志 | 服务端任务状态 + HTTP 轮询 |
| `h3video.py` 直读 storyboard.json | 请求体传 shot dict |
| `direct.gpu_mutex` 进程内锁 | 跨进程文件 Lease |

### 5.4 环境实测

| 项 | 实测值 |
|---|---|
| GPU | RTX 5080 16 GB，已用 15.6 GB（basalt，不可改） |
| 模型目录 | `E:\Users\Administrator\Documents\ComfyUI\models`（`D:\ComfyUI\models` 不存在） |
| 权重 | pruned/int4_int8_convrot/int8HQ，`minimax_h3_image_pruned_bf16.safetensors` 578 张量，metadata `pdd_steps:6` |
| 内核源码 | `D:\ComfyExe\MOSS全能王_优化文生图\engine_snapshot\comfy\`，327 文件 / ~17,000 行 |
| Python | workbench `.venv` Anaconda 3.13.5；Topaz 验证 Python 3.12 商业打包可行 |
| 工作区 git | 110 个未提交改动 |
| 运行进程 | 后端 PID 25004、Vite 9200、basalt 两实例 |

---

## 6. 架构设计

### 6.1 总体架构

```
Workbench（业务层，不改业务语义）
  api.py / imgqueue.py / submissions/runner.py
        ↓ HTTP
services/h3-image-service
  FastAPI Controller → Engine 子进程
    engine/loader.py → vendor/comfy/* （原样复制的模型代码）
        ↓ Artifact
projects/<pid>/images/<kind>/ + 资产回填

services/h3-video-service
  FastAPI Controller → Engine 子进程
    engine/loader.py → vendor/comfy/* （FL2VA/Ref2VA + VAE）
        ↓ Artifact
projects/<pid>/videos/<shotId>.mp4 + 资产回填
```

### 6.2 进程模型

```
start.bat / launcher.exe
  → Controller 进程：FastAPI + uvicorn（不加载 torch、不 import vendor）
     → Engine 子进程：独立 Python，sys.path 加 vendor/，加载 torch + comfy 模型代码
        ← HTTP / IPC 通信
```

- Controller 职责：请求校验、任务创建、Engine 启停、状态查询、文件收集、错误映射、日志
- Engine 职责：模型加载/推理/采样/显存管理（调用 vendor），不碰 HTTP
- 借鉴 Topaz Video（`neuroserver.exe` + 嵌入式 Python + FastAPI），但不借鉴其 Controller 与推理同进程的做法

### 6.3 双 Git 仓库

```
D:\ComfyExe\workbench\
├── backend/  site/
├── services/
│   ├── h3-image-service/   ← 独立 Git + 独立 vendor snapshot
│   └── h3-video-service/   ← 独立 Git + 独立 vendor snapshot
├── config/media-services.yaml
└── .gitmodules
```

Git 管理：服务代码、vendor 源码、patches、manifest、配置模板、依赖锁、API Schema、测试素材、文档。
Git 不管理：模型权重、LoRA、生成文件、用户项目素材、API Secret。

---

## 7. HTTP API 契约

### 7.1 Image Service（默认 `127.0.0.1:8121`）

```
GET  /health/live
GET  /health/ready
GET  /v1/runtime/status
GET  /v1/models
POST /v1/runtime/start
POST /v1/runtime/stop
POST /v1/tasks
GET  /v1/tasks/{task_id}
GET  /v1/tasks/{task_id}/artifact
```

**POST /v1/tasks**：

```json
{
  "operation": "text_to_image",
  "model": "moss_local",
  "vram_profile": "16g_plus",
  "prompt": "正向提示词",
  "negative_prompt": "worst quality, blurry",
  "ratio": "2:3",
  "seed": 12345,
  "count": 1,
  "sampling": {"steps": 4, "cfg": 3.5, "sampler": "er_sde", "scheduler": "simple"},
  "output_format": "png",
  "prefix": "character/C01",
  "idempotency_key": null
}
```

**任务状态**：`queued → running → completed | failed | cancelled | interrupted`

**GET /v1/tasks/{id}**：`{task_id, status, progress, artifact:{id,file,size,seed,sha256}, error, elapsed_s}`

### 7.2 Video Service（默认 `127.0.0.1:8122`）

**POST /v1/tasks**：

```json
{
  "operation": "generate",
  "vram_profile": "16g_plus",
  "shot": {
    "shotId": "E01-01", "seconds": 4.0,
    "charRefs": ["cast/C01.png"], "sceneRefs": ["art/S01.png"],
    "styleRefs": [], "gridFile": "storyboards/segments/E01-01_grid.png"
  },
  "prompt": "英文六段式 H3 prompt",
  "seconds": 4.0, "width": 256, "height": 448, "seed": 1101,
  "lowvram": false,
  "chain": {"mode": "video", "prevVideo": "E01-01", "guideFrames": 22, "noiseStrength": 0.5},
  "idempotency_key": null
}
```

**GET /v1/tasks/{id}**：`{task_id, status, progress, artifact:{id,file,seconds,frames,size,seed,sha256,vram_peak_gb}, chain, error, elapsed_s}`

### 7.3 三 ID 关联

所有日志与错误同时记录：`workbench_job_id` / `media_task_id` / `engine_request_id`。

---

## 8. 运行时与 GPU 管理

### 8.1 嵌入式 Python

每个服务自带 `runtime/`：`python312.dll` + `DLLs/` + `Lib/`（Windows embeddable 分发），独立 `uv.lock`，`version.json` 记录版本。

### 8.2 Engine 进程管理

- 记录 PID、退出码、启动命令快照
- 捕获 stdout/stderr；启动超时、健康检查间隔可配置
- 禁止 `shell=True` 拼接未校验路径
- 优雅关闭子进程树；防止重复启动多个 Engine

### 8.3 GPU 资源协调

basalt 常驻 15.6 GB 且不可改，两个服务之间必须串行：

- 文件锁实现跨进程 Lease
- 同一时刻只允许一个 Engine 占用 GPU
- 状态：`unloaded / loading / ready / busy / unloading / error`
- 配置：`lazy_load: true`、`keep_model_loaded: false`、`unload_after_idle_seconds: 300`
- 只能协调两个新服务之间，不能宣称协调了 basalt

---

## 9. Fixture 模式

配置：`execution.mode = fixture | comfy_vendor`

- 不加载模型、不初始化 CUDA、不 import vendor
- 每次创建新 Media Task / Artifact ID，返回固定 PNG/MP4
- 完整执行落盘、Artifact 下载、校验
- 视频模拟 `queued → processing → completed → artifact_download → validated`
- **禁止**在真实模型未加载时让 Fixture 假装真实生成

---

## 10. 幂等与断点恢复

**图片**：普通"再次生成"创建新任务；复用只看显式 `idempotency_key`；恢复不得无意重复提交。

**视频**：每段完成立即保存 Artifact + 输入指纹 + engine_request_id；恢复时已完成段跳过；拼接失败不重生成所有段；必须有 `SUBMIT_UNKNOWN` 状态防止断连重复提交。

---

## 11. 错误码与日志

| 错误码 | 含义 |
|---|---|
| MEDIA_MODEL_NOT_FOUND / INCOMPLETE / INCOMPATIBLE | 模型资产问题 |
| MEDIA_GPU_UNAVAILABLE / BUSY / INSUFFICIENT_VRAM | GPU 问题 |
| MEDIA_ENGINE_START_FAILED / CRASHED | Engine 问题 |
| MEDIA_REFERENCE_INVALID / LORA_INCOMPATIBLE / VAE_INCOMPATIBLE | 组件问题 |
| MEDIA_TASK_INTERRUPTED / OUTPUT_MISSING / OUTPUT_INVALID | 任务/输出问题 |

日志必记：三 ID、Provider/Model、Runtime 版本、vendor revision、模型路径、参数快照、耗时、GPU 峰值、Engine stdout/stderr、原始异常、输出 Hash。**绝不记录 Secret。**

---

## 12. 配置体系

### 12.1 Workbench `config/media-services.yaml`

```yaml
media_services:
  image: {base_url: "http://127.0.0.1:8121"}
  video: {base_url: "http://127.0.0.1:8122"}
  model_assets:
    root: "E:/Users/Administrator/Documents/ComfyUI/models"
  execution:
    image_backend: fixture   # fixture | h3_image_service
    video_backend: fixture   # fixture | h3_video_service
  gpu:
    lease_file: "backend/work/.gpu_lease"
    lease_timeout_s: 3600
```

### 12.2 各服务 `config/default.yaml`

模型路径、vendor revision、Engine 启动参数、端口、日志目录、Fixture 开关、GPU Lease 配置。

---

## 13. Workbench 接入改造

| 新增文件 | 职责 |
|---|---|
| `backend/media/image_client.py` | 图片服务 HTTP 客户端、Artifact 下载、资产回填 |
| `backend/media/video_client.py` | 视频服务 HTTP 客户端、shot dict 构造 |
| `backend/media/media_service_supervisor.py` | 服务进程启停、健康检查 |
| `backend/media/gpu_lease.py` | 跨进程 GPU Lease 客户端 |

原则：先"只增加不替换"；验证资产回填语义一致后再切 `media_execution.*_backend`；5 个生图入口 + 3 个视频入口全覆盖；不边改边跑（当前后端 PID 25004 运行中）。

---

## 14. 实施批次

### P0 · 许可证与依赖闭包冻结
- 确认 GPL-3.0 合规路径（是否闭源分发）
- 固定 ComfyUI 上游 Commit
- 自动化脚本：从 H3 Image / Video 入口递归扫描 `comfy.*` import → 最小文件清单
- 运行期动态依赖检查（importlib / 插件注册 / 全局配置 / 路径查找）
- 提交主仓库 110 个未提交改动

### P1 · 双仓库骨架 + Fixture
- 建 `services/h3-image-service`、`services/h3-video-service`
- 嵌入式 Python、FastAPI Controller、健康检查
- Fixture Provider（固定 PNG/MP4）
- Workbench Client 接入，验证 Job + 资产回填链路
- 不加载模型、不碰 GPU

### P2 · Image Service Vendor 落地
- 按闭包逐字复制 vendor 文件，保留 `comfy.*` 路径
- 生成 `vendor-manifest.json`，记录 source_revision 与 hash
- 独立 Python 环境启动验证：先导入不报错 → 再加载模型 → 再单图推理
- 以 patches 记录所有必要修改

### P3 · Video Service Vendor 落地
- 复制 FL2VA / Ref2VA / VAE / audio_vae 闭包
- 单镜 → 链式 → 合成；切断 `jobs.report()` 与项目目录直读

### P4 · Workbench 切换
- 业务 API 改走 Client；旧 ComfyUI 路径保留开关，验证一致后关闭
- 新旧执行器不能对同一任务同时触发

---

## 15. 禁止事项

1. 禁止把 `comfy.*` 批量改名为 `engine.*`（内部绝对 import 会失效）
2. 禁止边复制边重构——第一阶段逐字复制，改动走 patches
3. 禁止自行重写 `model_management` / `model_patcher` / `quant_ops`
4. 禁止复制 Workflow Executor / Node Registry / PromptServer / UI / 工作流 JSON
5. 禁止在 Workbench 主进程 import torch
6. 禁止两个服务共享 Python 虚拟环境或共享 Git 仓库
7. 禁止把模型权重提交 Git
8. 禁止让 Fixture 假装真实生成
9. 禁止自动把错误请求静默回退到旧 ComfyUI 路径
10. 禁止在没有明确幂等语义时自动重发请求
11. 禁止在当前 110 个未提交改动未处理前加 submodule
12. 禁止未确认停机窗口就切换正在运行的后端（PID 25004）
13. 禁止动 basalt
14. 禁止通过改名/换目录规避 GPL-3.0 义务

---

## 16. 借鉴 Topaz Video

**借鉴**：嵌入式 Python 运行时、FastAPI + uvicorn 服务化、按硬件切换后端目录、模型文件名编码分辨率/变体、`version.json` 版本清单。

**不借鉴**：Controller 与推理同进程（本项目必须分离）、`.pyd` 混淆（内部项目无需）、44 GB 单目录（已拆两个仓库）。

**验证事实**：Topaz 自身是 Python 3.12 + torch 2.7.0+cu128 + FastAPI 打包，证明 Windows 原生 + PyTorch 商业软件路线可行。

---

## 17. 关键源文件索引

### Workbench

| 文件 | 作用 |
|---|---|
| `backend/api.py:2819-2840` | 图片主入口 |
| `backend/api.py:1742-1758` / `1694-1739` | 视频单镜入口/worker |
| `backend/pipeline/imgqueue.py:98-209` | 图片业务编排 |
| `backend/pipeline/h3video.py:127-269` / `491-643` | workflow 构造 / generate_shot |
| `backend/pipeline/h3plan.py:165-206` | storyboard.json → shot dict |
| `backend/pipeline/submissions/runner.py:1341-1419` | 单元执行（断点缓存） |
| `backend/engine/moss.py:79-136` | 图片 workflow 注入 |
| `backend/engine/direct.py:272-310` | 进程内 ComfyUI 执行器（将被替代） |

### Vendor Snapshot 来源

| 文件 | 内容 |
|---|---|
| `D:\ComfyExe\MOSS全能王_优化文生图\engine_snapshot\comfy\ldm\minimax\model.py` | 792 行 packed-DiT 架构 |
| `...\comfy\ldm\minimax\vae.py` | 837 行 Image VAE |
| `...\comfy\ldm\minimax\audio_vae.py` | 443 行 Audio VAE |
| `...\comfy\ldm\minimax\controlnet.py` | 87 行 ControlNet |
| `...\comfy\model_management.py` | 2230 行 模型管理/显存 |
| `...\comfy\ops.py` | 1929 行 算子 |
| `...\comfy\ldm\modules\attention.py` | 1407 行 Attention |
| `...\comfy\quant_ops.py` / `patcher_extension.py` / `model_prefetch.py` / `rmsnorm.py` | 量化/补丁/预取 |
| `...\comfy\` 整体 | 327 文件 / ~17,000 行（闭包上限） |

### 环境

- 模型目录：`E:\Users\Administrator\Documents\ComfyUI\models`
- GPU：RTX 5080 16 GB，basalt 常驻 15.6 GB
- 后端进程：PID 25004；Vite：9200

---

## 18. 结论

采用 **B+ Vendor Snapshot**：

- **保留实现**：ComfyUI 模型执行代码按原样复制到两个服务，保留 `comfy.*` 包结构和 import 路径
- **剥离框架**：Workflow / Node / Server / UI 不复制
- **自研服务层**：FastAPI Controller、进程管理、API、GPU Lease、任务状态机
- **双仓库独立**：各维护一份相同 revision 的 Vendor Snapshot，不建第三个共享仓库
- **许可证前置**：GPL-3.0 义务在迁入前处理

**真实工作量**：从"重写 8000 行推理内核"降为"复制闭包 + 剥离框架 + 服务封装"。这是最节省开发时间、又不牺牲现有模型能力的方案。

一句话：**直接复制成熟代码，保留实现，剥离框架，把模型执行能力变成我们自己维护的独立服务。**

---

## 19. H3 模型调用优化与加速方案（联网调研，2026-11-27）

> 本章来自官方 MiniMax 部署文档、SGLang / vLLM-Omni 官方 recipe、MiniMax H3 社区实测汇总。
> 用途：指导两个服务的参数映射、LoRA 管理、显存策略与 Engine 配置项。

### 19.1 H3 Image：6 步蒸馏已固化，优化在画布/缓存

**硬约束（否则 HTTP 400）**：
- `num_inference_steps` 只能省略或填 **6**（PDD 输出头按 6 步校准，`pdd_sigmas` 7 个值定义 6 段去噪）
- `guidance_scale` 只能省略或填 **1**（蒸馏模型无 CFG）
- `negative_prompt` 不支持
- prompt 按原样使用，4096 token 截断；云 API 字符上限 32000
- 架构：33.1B dense single-stream DiT，50 层 / hidden 5376 / 56 heads / FFN 14336，三维 multimodal RoPE

**调用参数**：
| 参数 | 说明 |
|---|---|
| `size` | `WIDTHxHEIGHT`，支持 1:1 到 21:9；有效面积 4-20 MP，16 MP 最佳 |
| `seed` + `generator_device: "cpu"` | 保证同 seed 跨机器一致初始噪声 |
| `min_generation_area` | 默认 4194304（2048²）；小图先大画布生成再 LANCZOS 缩回，传 1024 关闭 |
| `response_format: "b64_json"` | PNG 在 `data[0].b64_json` |
| `n` | 1-10 张 |

**加速手段**：
- AdaLN timestep projection 预计算并释放权重：单卡峰值降约 24.6-24.7 GiB
- shared conditioning cache：每个 worker 512 MiB，同 prompt + 同序参考图复用文本条件与 VAE posterior moments
- MXFP8 量化 DiT + text encoder：2×B300 4K 从 2.654s → 2.065s，显存 69.2 → 40.0 GiB
- `output_compression=0`：2×H200 4K 从 8.140s → 7.211s，像素一致
- `quality=lossless`（默认）：QK-norm、RoPE fusion、cuDNN SDPA、VAE tile batching 重叠

**Prompt Expander（可选）**：
- `MiniMax-H3-Image-PE`，Qwen3.8-27B 微调，FP4 约 19 GiB，激活 bf16
- 输出 `expanded_caption` + `aspect_ratio`
- SGLang 起服务，`reasoning-parser qwen3` + xgrammar 约束 JSON schema
- 默认采样：temperature 1.0 / top_p 0.95 / top_k 20 / max_tokens 4096 / reasoning_effort xhigh
- 云端对应 `/v1/h3_image_context_ir`；`disable_prompt_enhanced: true` 可关闭（编辑模式始终开启）

**多图编辑**：1-16 张参考图，上传顺序对应 `<Picture N>`；JPG/PNG/WEBP/HEIC/HEIF，单文件 ≤64 MiB，边长 128-8192，长短边比 ≤4:1，请求体 ≤64 MiB。

### 19.2 H3 Video：五条加速路线

**路线 1 · 步数蒸馏 LoRA（首选，权重级加速，无硬件内核依赖）**

| LoRA | 任务 | 步数 | video/audio shift | 说明 |
|---|---|---|---|---|
| `minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors` | T2V/I2V | 8 | 6/3 | LightX2V Studio 默认，768p 画质首选 |
| `minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors` | T2V/I2V | 4 | 6/3 | 最快，细节偏软 |
| `minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors` | R2V | 8 | 6/3 | Ref2VA 首选，取代 544p 4步 v0.1 |
| `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` | R2V | 4 | 12/3 | 早期预览，4步音频是已知短板 |
| `minimax_h3_fl2v_turbo_4step_v0.1_768p_sla_comfyui_bf16.safetensors` | T2V/I2V | 4 | — | Turbo-SLA，85% 稀疏线性注意力，5090 约 2.5 倍 |
| larryvrh v4 step-600 EMA | 通用 | 6-8 | — | 作者推荐默认，静态/小动作细节好 |
| drbaph DMD 8步（`minimax_h3_dmd_fl2va_8step_turbo_pruned`） | FL2VA/Ref2VA | 8 | — | 快动作保持好，INT8 ConvRot 版线性分支 4.28G→2.20G |
| Kijai 降秩版（rank 20-31，182-441 MB） | 通用 | — | — | 体积小，画质略软 |

- **收益**：20步→8步约 2.5 倍；4步约 4 倍。6-8 步是甜点
- **⚠️ 最常见的错误配置**：用通用 `LoraLoaderModelOnly` + 普通 `KSampler` 挂 Turbo LoRA → 4090/4070 出现竖向梳状条纹、色彩断层、音频破音。必须用 H3 节点自带 `turbo_mode` 或专用 Turbo Sampler，LoRA 强度 1.0
- Kijai v0.1 4步：强度 0.75，采样器 `er_sde` 或 `sa_solver`

**路线 2 · 稀疏注意力（不改结果，加速完整 20 步）**
- Sage Attention：ComfyUI 文档约 2 倍；3090 实测 1.37 倍；5090 0.4 MP 75s→50s
- Sol-Attn：比 Sage 再快 1.14-1.44 倍，FeedForward 分块降 37% MLP 峰值显存；需 SM86-SM121 + Triton 3.6+
- Block Sparse Attention（ComfyUI 核心，2026-09-06 合入）：三后端 Sol-Attn / SLA / VSA；需 comfy-kitchen 0.2.33 + comfy-aimdo 0.5.2；保留 0.2-1.0 调度窗口并开 `sink_conditioning`
- VSA（FastH3）：保留约 10% 候选块（90% 稀疏），视频到视频稀疏，文字/音频保持 Dense

**路线 3 · 量化 + CUDA 13（最大单项收益）**
- 推荐组合：pruned INT8 DiT（19.5G，4bit 会损失运动细节）+ Qwen3-VL NVFP4 编码器（14.6G，比 INT8 省 10G）+ video VAE fp16（4.85G）+ audio VAE fp32（0.56G，勿删）
- **cu130 激活 INT8 卷积硬件反量化**：社区实测原始 cu129 480s → 加 Sage 261s → 仅升 cu130 **47-74s（6-8 倍）**
- 16 GB 卡：14.6G 编码器 Linux 刚好放下、Windows 放不下；RTX 50 系用 pruned NVFP4（约 11.9G 常驻）比 5-12% 内核提速更重要
- W4A8（Kijai，~12.5G，ComfyUI ≥0.31.0）：相对误差 0.073 优于 NVFP4 0.094，比纯 int8 快 1.09 倍；仍是 experimental

**路线 4 · 特征缓存 + 提前释放文本编码器**
- EasyCache：长片约 1.8 倍（3090），`end_percent` 压到 0.70 避免后段颗粒
- Spectrum：约 30%，可能改变快动作时序；两者不要叠在同一分支
- **编码一次后释放 TE**：换 seed 从 950s → 96s（3090）；消除 16-24 GB 卡每步 15-20 GB 换入换出

**路线 5 · FastH3 / TaoMate（数据中心级）**
- FastH3 Preview v1：DMD2 把 49 次去噪压到 4 次，1.49 GB LoRA；单 B200 15 秒片 47.2 秒（14.38 倍），8×B200 15.5 秒
- FastH3 8步 V2：80% 稀疏训练，Comfy-Org 重打包 `fastvideo_fasth3_8step_v2_pruned_int8_convrot`，ComfyUI 官方模板，固定 8 步 + BlockSparseAttention keep_percent 10；仅 T2V/FL2V，无 Ref2VA
- vLLM-Omni：8×B300 上 10.1 秒音视频 MP4 约 8.7 秒（比播放快）；配置 `--cfg-parallel-size 1`、VAE 仅 tile 并行、纯 Ulysses 不能省显存
- TaoMate-H3：3 步 LoRA 流式 35 fps，需 8×H20

### 19.3 官方 SGLang / vLLM-Omni API 形态（供服务契约参考）

- SGLang H3 Video：`POST /v1/videos` → `{id}`，`GET /v1/videos/{id}` 轮询，`GET /v1/videos/{id}/content` 下载
- 参数：`task` = `t2va|fl2va|ref2va`、`conditions[{type,uri,role,frame_index}]`、`target{short_edge,aspect_ratio,duration_seconds}`、`num_inference_steps`、`flow_shift=12.0`、`audio_flow_shift=3.0`、`seed`
- FL2VA 首帧 `frame_index=0`、尾帧 `frame_index=-1`；Ref2VA 最多 9 图 / 3 视频 / 3 音频，不能单独用音频
- H3 为 CFG 蒸馏模型，`--cfg-parallel-size` 必须为 1；`/health` 才是就绪判断（`/liveness` 只表示 HTTP 进程活着）
- vLLM-Omni：单一合并服务可同时加载 FL2VA + Ref2VA 并共享 TE/VAE（SGLang 需每分区一个服务）；同步 `/v1/videos/sync` 直接返回 MP4

### 19.4 本机 16 GB RTX 5080 推荐组合

```
模型：pruned INT8 DiT（19.5G）或 pruned NVFP4（11.9G 可常驻）
编码器：Qwen3-VL NVFP4 14.6G（采样前释放）
VAE：video fp16 4.85G + audio fp32 0.56G
加速：8 步 Turbo LoRA（H3 turbo_mode）+ Sage Attention（auto）
环境：CUDA 13（torch cu130）+ ComfyUI 0.30.0+
系统：32 GB 内存起步 + NVMe
草稿：0.4-0.5 MP / 5 秒；定稿回 768p/8 步
```

**避开**：v0.32.0-0.33.1 全分辨率 4 倍变慢（issue #15665）；TE-Speed（实测失真）；通用 LoraLoaderModelOnly + KSampler 挂 Turbo；2-bit 以下量化。

### 19.5 现有 AITUDOU 工作流对照（`d:\Users\Administrator\Downloads\AITUDOU-MiniMax+H3+短剧公司版本.json`）

- UI 格式：102 节点 / 77 连线 / 17 分组；核心是 `MiniMaxH3ReferenceToVideo`（Ref2VA 短剧多图参考）
- 已装加速：`MiniMaxH3MemoryEfficientSageAttentionPatch`、`LoraLoaderModelOnly` ×3、`H3SigmaRefiner`、`SelfLiftH3Sampler`、`ResolutionSelector`
- **缺口**：无 CUDA 13 证据、无"采样前释放文本编码器"节点
- **高风险**：3 个 `LoraLoaderModelOnly` + 普通 `KSampler` 组合——若挂的是 Turbo LoRA，与 19.2 节警告的错误配置吻合，需核对 `SelfLiftH3Sampler` 是否承担了专用 Turbo Sampler 职责

### 19.6 Skill 环境

WorkBuddy 已通过 Junction 挂载 zcode skills：`C:\Users\Administrator\.workbuddy\skills\zcode` → `C:\Users\Administrator\.zcode\skills`，可见 405 个 SKILL.md，其中 H3 相关 6 个（含 `h3-prompt-writing`）。新挂 skill 需重启会话后进入可用列表。

### 19.7 显存分档兼容设计（8 / 12 / 16 GB 及以上）

> **设计原则**：不是写三份独立配置，而是**一套契约 + 三档模板 + 能力协商**。
> 服务启动时探测显存选定 Profile，请求只声明需求，Engine 按 Profile 决定量化档、offload 策略与允许的最大规格。
>
> 核心认知：**低显存不是"慢一点"，而是有硬断崖**。8 GB 的定位是试错 / 抽卡 / 筛构图；12 GB 可出 480p；16 GB 是日常出片甜点。

#### 19.7.1 三档能力矩阵（Video）

| 项 | **8g** | **12g** | **16g_plus** |
|---|---|---|---|
| 代表显卡 | RTX 3070 / 4060 / 3060 Ti 8G | RTX 3060 / 4070 12G | RTX 4060Ti 16G / 5070Ti / 5080 16G / 24G+ |
| 主模型 | GGUF **Q2_K / Q3_K**（6.2-6.3 GiB）或 pruned int4 | pruned **INT8**（19.5G，靠 offload）或 GGUF Q3/Q4 | pruned **INT8** 常驻 或 **NVFP4**（11.9G 可全驻） |
| 文本编码器 | GGUF Q2（必须 offload） | NVFP4 14.6G（采样前必须释放） | NVFP4 14.6G / INT8 27G（16G 上释放，24G+ 可常驻） |
| Video VAE | fp16 4.85G 或 int8 convrot 3.2G | fp16 4.85G 或 int8 convrot | fp16 4.85G 或 int8 convrot（解码快 1.5 倍） |
| Audio VAE | **fp32 0.56G（强制）** | **fp32 0.56G（强制）** | **fp32 0.56G（强制）** |
| 系统内存 | **32 GB 底线 / 64 GB 推荐** | **32 GB 强烈建议** | 32 GB 门槛 / 64 GB 推荐 |
| 硬盘 | NVMe 60 GB+ | NVMe 60 GB+ | NVMe 100 GB+ |
| 软件 | ComfyUI ≥0.30.0 + GGUF 插件 | ComfyUI ≥0.30.0 | ComfyUI ≥0.30.0，CUDA 13 / cu130 |
| 最大画布 | **0.2-0.4 MP（736×416）** | 0.4 MP 默认；1344×768 需 Turbo | **1344×768 原生** |
| 最大时长 | 5 秒 | 5 秒 | 4-15 秒 |
| 建议步数 | 6-8（Turbo LoRA） | 8-12（Turbo） | 8-12 日常 / 20-25 定稿 |
| 允许模式 | T2V / I2V | T2V / I2V / 有限 Ref2VA | T2V / I2V / FL2VA / **Ref2VA** |
| 最大参考数 | 0-1 张图 | 1-2 张图 | 最多 9 图 / 3 视频 / 3 音频 |
| 典型 5 秒耗时 | **~292-600 秒** | **~300 秒（0.4MP）/ 1344×768 约 10 分钟** | **~109 秒（480p）/ 1344×768 约 6 分钟** |
| 定位 | 试错、抽卡、筛构图 | 低成本预览 | 日常出片 |

**社区实测依据**：
- RTX 3070 8G + 32G 内存：0.2-0.4 MP / 5 秒约 9-10 分钟
- RTX 3060 Ti 8G：736×416 / 5 秒约 292 秒
- RTX 4070 12G：544×832 / 5 秒 342 秒；4 步 + Sage 热跑 71 秒
- RTX 4060 Ti 16G：显存约 14G，480p 约 109 秒，1344×768 约 6 分钟
- **⚠️ 8g 断崖**：硬拉 1344×768 实测 31 分钟进度才 5%——内存墙，不是算力问题

#### 19.7.2 三档能力矩阵（Image）

| 项 | **8g** | **12g** | **16g_plus** |
|---|---|---|---|
| 主模型 | `Pruned-Q2_K.gguf` 6.88 GB | `Pruned-Q3_K_M.gguf` 8.91 GB 或 Q4_K_S 11.60 GB | `Pruned-Q4_K_M.gguf` 11.60 GB（甜点）/ Q5_K_M 14.10 GB / NVFP4 |
| Image VAE | **24 通道专用** fp16 1.17 GB（三档同一要求） | 同左 | 同左 |
| 文本编码器 | Qwen3-VL GGUF Q2/Q3（offload） | GGUF Q3/Q4 或 NVFP4 15.69G（offload） | NVFP4 15.69G / INT8 27.14G（16G 释放，24G+ 常驻） |
| 软件 | ComfyUI ≥0.45.0 + ComfyUI-GGUF | 同左 | 同左，可选 SGLang / vLLM-Omni |
| 生成画布 | 1-4 MP，后期 LANCZOS 放大 | 4-8 MP | **原生 4-20 MP，16 MP 最佳** |
| 参考图 | 1-4 张 | 4-8 张 | 最多 16 张 |
| 采样参数（硬约束） | `steps=6` / `cfg=1.0` / `euler` / `simple|sgm_uniform` / `denoise=1.0`（三档统一） | 同左 | 同左 |

**注意**：GGUF 文件头内嵌 `pdd_sigmas`，Unet Loader (GGUF) 开箱即用；敏感层（patchifier / PDD head / AdaLN）在三档量化中都保留 FP32。

#### 19.7.2.1 音频口径（全局约束，所有显存档位）

**声音一律由 H3 原生音轨直出，不引入 TTS、不做后期配音或混音。**

- H3 Video 原生联合生成 24 FPS 视频 + 32 kHz 立体声音频，Audio VAE 是模型的必要组件
- Audio VAE 必须用 **fp32** 版本；fp16 会导致音画不同步或无声（任何档位都不能省）
- 中文对白发音不准属于模型能力边界，通过提示词写法和参考素材改善，**不用外部 TTS 替换音轨**
- Video Service 的输出校验必须检查音轨存在且有效（ffprobe 验证 sample_rate=32000、channels=2）
- `compose.py` 的 concat 优先 `-c copy` 保留 H3 原生音轨，失败回落重编码时也保留 AAC 立体声
- 显存不足时**降分辨率/时长/步数，不降音频组件**

#### 19.7.3 服务契约：Profile 声明与能力协商

**Engine 启动时**（探测 + 固定）：

```yaml
runtime:
  vram_profile: auto        # auto | 8g | 12g | 16g_plus
  detected_vram_gb: 16.0    # 启动时 nvidia-smi 探测，写入状态
  profile_source: detected  # detected | config_override
```

**请求侧**（可选覆盖，不传则用 Engine Profile）：

```json
{
  "operation": "generate",
  "vram_profile": "16g_plus",
  "requirements": {
    "max_width": 1344,
    "max_height": 768,
    "duration_seconds": 5,
    "reference_count": 3,
    "task": "ref2va"
  }
}
```

**协商规则**：

1. 请求需求 ≤ Profile 能力 → 接受，按 Profile 模板执行
2. 请求需求 > Profile 能力 → 返回 `MEDIA_INSUFFICIENT_VRAM`，**禁止硬跑**（8g 硬拉 1344×768 是断崖）
3. 请求未声明 Profile → 用 Engine 探测值
4. 请求声明了比 Engine 更高的 Profile → 拒绝，不自动降档（避免"配置看起来开了实际没生效"）
5. 显式 `force_profile: true` 才允许强制覆盖，且必须在诊断日志记录

**响应侧**（返回实际使用的档位与降级说明）：

```json
{
  "task_id": "vid-...",
  "status": "queued",
  "effective_profile": "12g",
  "profile_negotiation": "downgraded_from_request",
  "warnings": ["ref2va 在 12g 档限制为 2 张参考图"]
}
```

#### 19.7.4 Engine 模板

每个服务维护三份模板，`config/profiles/`：

```
profiles/
├── 8g.yaml
├── 12g.yaml
└── 16g_plus.yaml
```

模板字段统一：

```yaml
profile: 8g
model:
  diffusion: "MiniMax-H3-FL2VA-Q2_K.gguf"
  text_encoder: "qwen3vl_32b_minimax_h3-Q2_K.gguf"
  video_vae: "minimax_h3_video_vae_int8_convrot.safetensors"
  audio_vae: "minimax_h3_audio_vae_fp32.safetensors"
runtime:
  lowvram: true
  reserve_vram_gb: 0.7
  release_text_encoder_before_sampling: true
  async_offload: true
limits:
  max_canvas_mp: 0.4
  max_duration_s: 5
  max_references: 1
  allowed_tasks: [t2va, i2va]
  default_steps: 8
acceleration:
  sage_attention: auto
  te_speed: false        # INT8 下失真，禁用
  turbo_lora: true
```

`16g_plus.yaml` 关键差异：`lowvram: false`（模型常驻）、`release_text_encoder_before_sampling: true`（16G 仍需释放）、`max_canvas_mp: 16`（Image）/ `1344×768`（Video）、`allowed_tasks` 全开、`cuda13: true`。

#### 19.7.5 能力探测实现要点

- 启动时 `nvidia-smi --query-gpu=memory.total` 取显存，映射到 Profile：<8 GB → 8g，8-15 GB → 12g，≥16 GB → 16g_plus
- 探测结果写入 `/v1/runtime/status`，前端可见当前档位
- **basalt 常驻占用不参与档位判定**（它是外部约束，由 GPU Lease 处理并发，不改变 Profile）
- 显存探测失败时回退到 `config.runtime.vram_profile`，并在日志标记 `profile_source: config_fallback`
- 模型文件缺失时：Engine 启动失败并返回 `MEDIA_MODEL_NOT_FOUND`，不自动换档下载

#### 19.7.6 避坑清单（按档位）

**8g**：
- 别硬拉分辨率（内存墙断崖，不是平滑变慢）
- 帧数必须 `17n + 5`
- `--lowvram` + `--reserve-vram 0.5-1.0` + 异步卸载 + TE 提前释放
- 只跑 T2V / I2V，不跑 Ref2VA 多图

**12g**：
- INT8 主模型 19.5G 靠 offload，32 GB 系统内存是硬要求
- 1344×768 必须配 Turbo LoRA，否则 10 分钟级
- GGUF 加载器需匹配 H3 架构（city96 原版无 H3 支持，需 fork）

**全档位**：
- ComfyUI ≥0.30.0（Video）/ ≥0.45.0（Image GGUF）；报"缺少 H3 节点"99% 是版本问题
- 模型"假下载"：进度条绿勾但文件截断，对照文件大小，用 `curl -L --continue-at -`
- SageAttention 是可靠加速；**TE-Speed 在 INT8 下会失真**
- 输出无声先查 audio VAE 链路（必须 fp32）
- 权重必须放 NVMe
- 进度条看采样器百分比，别看 "Estimated to finish"

---

## 20. 核心代码实现方案（基于本地插件源码实证）

> 本章来自 `E:\comfycache\ComfyUI\ComfyUI\custom_nodes` 与 `E:\comfycache\ComfyUI\ComfyUI\comfy_extras` 的实际源码分析。
> 目标：给出"不依赖 Node / Workflow / Server，直接调用 vendor comfy 核心代码完成一次 H3 生成"的最小调用链。

### 20.1 关键发现（先纠正三个认知）

1. **Turbo LoRA 不用 ComfyUI 自带的 `model_lora_keys_unet`**——它不识别 H3 的 LoRA 命名。插件手工构造 `key_map = {m: "diffusion_model.{m}.weight"}` 后调 `comfy.lora.load_lora(..., log_missing=False)`。
2. **Sage Attention patch 打的是每个 block 的 `attn.forward` 对象属性**（`model.add_object_patch(f"diffusion_model.blocks.{i}.attn.forward", ...)`），不是全局的 `optimized_attention`。
3. **你工作流里的 `SelfLiftH3Sampler` / `H3SigmaRefiner` 在本机没有 Python 定义**——`SelfLift` 的真实实现在 `comfyui-minimaxh3-easy/sampling_strategies.py` 与 `ComfyUI_MiniMaxH3_Director/director/selflift/`；`H3SigmaRefiner` 来自未安装的 `yichengup/ComfyUI-YCNodes-MiniMax-H3`，本机只有工作流引用。

### 20.2 参考资料清单（按重要性）

| 资料 | 路径 | 用途 |
|---|---|---|
| Turbo 核心（单文件 527 行） | `custom_nodes/comfyui-minimax-h3-turbo/__init__.py` | LoRA 注入 + 双时钟 sampler，**必抄** |
| Turbo AdaLN grid | `comfyui-minimax-h3-turbo/h3_silu_temb_grid.safetensors`（5.5 MB） | pruned checkpoint 运行时重注入必需 |
| 官方 H3 节点源码 | `ComfyUI/comfy_extras/nodes_minimax_h3.py` | sigma shift / latent / conditioning 的权威写法 |
| PowerLoraStack | `custom_nodes/ComfyUI-H3-PowerLoraStack/h3lora/` | 多 LoRA / AdaLN rebase / PDD 输出头（按需 vendor） |
| Sage patch | `custom_nodes/comfyui-kjnodes/nodes/ltxv_nodes.py:2079-2196` | 注意力加速（按需 vendor） |
| Veda 稀疏注意力 | `custom_nodes/veda-sparse-attention/veda_comfy/` | attention override + predictor bundle（按需 vendor） |
| SelfLift | `custom_nodes/comfyui-minimaxh3-easy/sampling_strategies.py:327+` | 低分辨率→高分辨率续采（**与 Turbo 互斥**） |

### 20.3 最小引擎调用链（Video）

```python
# === 0. vendor 环境：sys.path 加 vendor/，设置 folder_paths，不启动 server ===
import comfy.sd, comfy.utils, comfy.lora, comfy.samplers, comfy.sample
import comfy.model_management, comfy.nested_tensor, comfy.patcher_extension
from vendor.comfy_h3.turbo import _turbo_sampler, apply_turbo_lora, SHIFT_V, SHIFT_A

# === 1. 加载模型（vendor core）===
model = comfy.sd.load_diffusion_model(unet_path, model_options={})
clip  = comfy.sd.load_clip([te_path], embedding_directory=..., clip_type=...)
vae_v = comfy.sd.load_vae_patcher(video_vae_path)
vae_a = comfy.sd.load_vae_patcher(audio_vae_path)

# === 2. sigma shift：仿 MiniMaxH3SigmaShift.execute（nodes_minimax_h3.py:408-424）===
class ModelSamplingAdvanced(comfy.model_sampling.ModelSamplingAV, comfy.model_sampling.CONST): pass
m = model.clone()
ms = ModelSamplingAdvanced(model.model.model_config)
ms.set_parameters(shift=12.0, audio_shift=3.0)
if hasattr(orig, "noise_scale"): ms.set_noise_scale(orig.noise_scale)
m.add_object_patch("model_sampling", ms)
to = m.model_options["transformer_options"]
to["minimax_h3_sigma_shift_video"] = 12.0
to["minimax_h3_sigma_shift_audio"] = 3.0

# === 3. Turbo LoRA（turbo __init__.py:288-327, 464-516）===
m = apply_turbo_lora(m, lora_path, strength=1.0, low_vram=False)
# bypass: load_lora → BypassInjectionManager.add_adapter(..., strength)
#         → create_injections → set_injections("bypass_lora", ...)
# merge(low_vram): model.add_patches(loaded, strength)
# pruned base 另需 _inject_adaln_egrid（运行时 forward 补丁）

# === 4. conditioning ===
frame_count, latent_t, audio_t = temporal_shape(length)   # 帧数必须 17n+5
tokens = clip.tokenize(prompt, images=[first_frame] if i2v else None)
cond   = clip.encode_from_tokens_scheduled(tokens)
if first_frame: cond = node_helpers.conditioning_set_values(cond,
    {"minimax_keyframes": [{"resolved_frame_index": 0, "latent": vae_v.encode(...)}]})

# === 5. AV latent（NestedTensor，视频在前音频在后）===
video = torch.zeros([1, 24, latent_t, h//16, w//16], device=intermediate_device())
audio = torch.zeros([1, 32, 2, audio_t],    device=intermediate_device())
latent = {"samples": comfy.nested_tensor.NestedTensor((video, audio))}
latent["samples"] = comfy.sample.fix_empty_latent_channels(m, latent["samples"])

# === 6. sampler / guider / sigmas ===
sampler = comfy.samplers.KSAMPLER(_turbo_sampler)        # 不是 euler！
guider  = comfy.samplers.CFGGuider(m); guider.set_conds(cond, None); guider.set_cfg(1.0)
sigmas  = comfy.samplers.calculate_sigmas(m.get_model_object("model_sampling"), "simple", 4)
noise   = comfy.sample.prepare_noise(latent["samples"], seed)

# === 7. 采样（等价 SamplerCustomAdvanced.execute）===
out = guider.sample(noise, latent["samples"], sampler, sigmas,
                    denoise_mask=None, callback=None, disable_pbar=True, seed=seed)

# === 8. 解码 + 保存（原生音轨，不做 TTS）===
video_lat, audio_lat = out.unbind()
frames   = vae_v.decode(video_lat).reshape(-1, ...)[..., :3]
waveform = vae_a.decode(audio_lat)
write_video_and_audio(frames, waveform, fps=24)
```

### 20.4 六个必须遵守的坑（都有源码依据）

1. **不要复制 Node 层**：`INPUT_TYPES` / `FUNCTION` / `io.Schema` 只做参数校验和 UI；核心都是独立函数（`apply_stack`、`_turbo_sampler`、`MiniMaxH3SigmaShift.execute`、`_av_latent`）。
2. **必须保留 `comfy.patcher_extension` 语义**：Turbo 的 AdaLN 重注入、PowerLoraStack 的 branch 调度、Veda 的 hook 都依赖 `add_object_patch` / `add_wrapper_with_key` / `add_callback_with_key` / `set_additional_models`（VRAM 记账）。自研 patcher 必须等价实现。
3. **`sample_sigmas` 与 `latent_shapes` 是隐式通道**：Turbo legacy 双时钟从 conditioning 的 `model_conds["latent_shapes"]` 拆视频/音频流；PowerLoraStack 的 schedule/PDD 从 `transformer_options["sample_sigmas"]` 取进度。二者由 `CFGGuider.inner_sample` 自动写入（`samplers.py:1221,1229`）——**绕过 guider 必须手动写**。
4. **shift 是双重作用，不能手工重映射**：`shift_video` 既决定 scheduler 的 sigma（ModelSamplingAV），又通过 transformer_options 传进 DiT 反算音频时钟。新 ComfyUI 下 Turbo sampler 走 native 分支（`_native_av_schedule`），再手工映射会造成音频双重 shift 损坏。
5. **Turbo 与 SelfLift 互斥**：SelfLift 校验 `sampler_function is sample_euler`（`sampling_strategies.py:111`），Turbo sampler 不满足。服务里两者必须是互斥分支。
6. **int8 convrot 的 mlp.fc2 不走 bypass hook**：融合算子 `linear_input_act` 直接执行，Turbo 在这部分必须走 merge（`__init__.py:487-494`）。

### 20.5 可选增强的裁剪边界

| 模块 | 是否 vendor | 触发条件 |
|---|---|---|
| Turbo 核心（`__init__.py` 逻辑 + grid 文件） | **必须** | 所有 Turbo 档位 |
| PowerLoraStack `keymap.py` | 按需 | 要兼容 kohya/lycoris/peft 命名时 |
| PowerLoraStack `adaln.py` + `sidecars.py` | 按需 | LoRA 与 base 的 AdaLN basis（dense 2688 / curve 8）不一致 |
| PowerLoraStack `pdd.py` | 按需 | 使用 alibaba Acc 类 32 段输出头 LoRA |
| PowerLoraStack `branch.py` + `schedule.py` | 按需 | 量化 base 或需按步调整 LoRA 强度 |
| kjnodes Sage patch | 按需 | 12g/16g_plus 加速（8g 收益小） |
| Veda sparse attention | 按需 | 需 predictor bundle（275 MB）+ 放 Sage patch 之后 |
| SelfLift | 按需 | 低分辨率→高分辨率续采，且**不用 Turbo** |

**实施顺序建议**：先只 vendor Turbo 核心，跑通 4 步文生视频，再逐项加增强——每加一个都用同一 seed 对比输出，确认没有引入音频损坏或画质退化。

---

## 21. 单 EXE 打包与启动联动方案

> 目标：最终用户只看到**一个 exe**，双击启动、关窗退出，后端 + 两个 H3 服务全自动联动。
> 核心决策：**复用现有 Electron 壳（`desktop/main.js` + `build_runtime.py`），不新造启动器**。

### 21.1 现状：已有可用的单 EXE 骨架

现成资产（前面清理掉的只是产物，脚本和源码都在）：

| 资产 | 位置 | 作用 |
|---|---|---|
| `build_runtime.py` | 项目根 | 生成 `dist-runtime/` 自包含包（拷到任意 Windows 机器可跑） |
| Electron 壳 | `desktop/main.js`（365 行） | 拉起后端 → 健康检查 → 加载前端 → 退出清理子进程 |
| 开发壳 | `desktop/dev-shell/导演工作台-开发版.exe` | 免编译开发版 |
| 启动/退出脚本 | `启动工作台.bat` / `退出工作台.bat` | 按端口启停 9100/9200 |
| 嵌入式 Python | MOSS runtime / 包内 `runtime/python` | 自带 torch/CUDA，不依赖系统 Python |

现有壳的生命周期机制（`main.js`）：
- `startBackend()`（173-218）：`spawn(python, [api.py])` → `waitFor(/api/projects)` 健康检查
- `stopBackend()`（237-251）：`kill()` + Windows 上 `taskkill /pid /t /f` 杀进程树
- 退出钩子齐全：`window-all-closed` / `before-quit` / `process.on('exit')`（363-365）

**结论**：只需要把「两个 H3 服务」接入这套机制，不用重写打包系统。

### 21.2 进程拓扑（一个 EXE 管四个子进程）

```
导演工作台.exe（Electron 壳，唯一用户可见入口）
  ├─ backend api.py          127.0.0.1:9100   FastAPI 业务
  ├─ h3-image-service        127.0.0.1:8121   Controller + Engine 子进程
  │     └─ torch Engine（独立 python，加载 vendor/comfy）
  ├─ h3-video-service        127.0.0.1:8122   Controller + Engine 子进程
  │     └─ torch Engine（独立 python，加载 vendor/comfy）
  └─ vite / site-dist        前端（开发壳用 vite，发布包用静态 dist）
```

**关键点**：
- 后端不直接 import torch；它只作为 HTTP Client 调 8121/8122
- 两个服务的 Controller 常驻（轻量），**Engine 子进程按需加载**（lazy）
- 显存 Lease 由后端 `gpu_lease.py` 统一协调（见 19.7.5）

### 21.3 需要改动的代码（最小集）

**A. `desktop/main.js`（新增约 60 行）**

```js
const services = [
  { id: 'h3-image', port: 8121, script: 'services/h3-image-service/app/main.py', proc: null,
    health: '/health/live' },
  { id: 'h3-video', port: 8122, script: 'services/h3-video-service/app/main.py', proc: null,
    health: '/health/live' },
]

function startServices(ctx) {
  return Promise.all(services.map(s => new Promise((resolve, reject) => {
    const svcRoot = path.join(ROOT, 'services', `h3-${s.id.split('-')[1]}-service`)
    const py = pickPython()                      // 复用同一个包内解释器
    const log = fs.createWriteStream(
      path.join(ctx.dataDir, 'logs', `${s.id}.log`), { flags: 'a' })
    s.proc = spawn(py, [path.join(svcRoot, 'app', 'main.py')], {
      cwd: svcRoot, windowsHide: true,
      env: { ...process.env, PYTHONUTF8: '1',
             WB_DATA_DIR: ctx.dataDir, WB_MODELS_ROOT: CFG.modelsRoot,
             WB_VRAM_PROFILE: CFG.vramProfile || 'auto' },
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    s.proc.stdout.on('data', c => log.write(c))
    s.proc.stderr.on('data', c => log.write(c))
    s.proc.on('error', reject)
    // /health/live 通过即可（/health/ready 要等模型加载，这里不强求）
    waitFor(`http://127.0.0.1:${s.port}${s.health}`, CFG.startupTimeoutMs, s.id)
      .then(resolve, reject)
  })))
}

function stopServices() {
  for (const s of services) {
    if (s.proc && !s.proc.killed) {
      // 关键：用 /t 杀进程树，连 Engine 子进程一起带走
      spawnSync('taskkill', ['/pid', String(s.proc.pid), '/t', '/f'],
        { windowsHide: true, stdio: 'ignore', timeout: 5000 })
      s.proc = null
    }
  }
}
```

- 在 `startBackend` 之后、`loadURL` 之前插入 `await startServices(ctx)`
- `stopBackend()` 里追加 `stopServices()`（所有退出钩子自动覆盖）
- 服务启动失败**不阻断主程序**：只记日志 + 前端提示"媒体服务不可用"，后端仍能跑 LLM 任务

**B. `desktop/config.json`（新增字段）**

```json
{
  "services": {
    "enabled": true,
    "image": { "port": 8121 },
    "video": { "port": 8122 },
    "vramProfile": "auto"
  },
  "modelsRoot": "E:/Users/Administrator/Documents/ComfyUI/models"
}
```

**C. `build_runtime.py`（新增约 30 行）**

- `copy_payload()` 增加 `services/` 复制（含 `vendor/comfy` 闭包、`profiles/`、`config/`）
- `render_paths_yaml()` 增加 `model_dirs`（已有，复用）+ `services_root`
- `selfcheck()` 增加三项：`services/h3-image-service/app/main.py`、`vendor/comfy/__init__.py`、`profiles/8g.yaml` 存在
- `IGNORE_COMMON` 排除 `vendor/**/__pycache__`（避免复制垃圾）

### 21.4 打包脚本

新增 `build_all.py`（一行命令出单 EXE）：

```
python build_all.py
  ├─ 1. 生成 site/dist（npm --prefix site run build）
  ├─ 2. 复制 vendor/comfy 闭包到 services/*/vendor/（按 manifest 校验 hash）
  ├─ 3. python build_runtime.py --probe    （自包含 dist-runtime/）
  ├─ 4. cd desktop && npm run dist          （electron-builder → 单 EXE 安装包）
  └─ 5. 输出 dist/导演工作台 Setup.exe + MANIFEST
```

**关键约束**：
- 模型权重**永不打包**（体积 40-135 GB），只写路径引用到 `paths.yaml`
- vendor 代码走 Git 管理（源码），不走模型目录
- 两个服务的 `uv.lock` 独立，但共用包内 `runtime/python`（避免两份 torch，省 6 GB）

### 21.5 启动/退出时序

**启动**（双击 exe）：
```
Electron 壳启动
  → resolvePaths（含 modelsRoot / vramProfile）
  → startBackend(9100) → waitFor(/api/projects)   [现有]
  → startServices(8121/8122) → waitFor(/health/live) [新增]
  → loadURL(前端) → 完成
```
总超时沿用 `startupTimeoutMs: 90000`；服务慢于后端不阻塞窗口（降级提示）。

**退出**（关窗 / Ctrl+Q / 托盘退出）：
```
before-quit / window-all-closed
  → stopServices()  : taskkill /t /f 杀两个服务 + 各自的 Engine 子进程树 [新增]
  → stopBackend()   : kill backend + vite                                [现有]
  → app.quit()
```
**必须 `/t` 杀进程树**：Engine 是服务的子进程，只杀 Controller 会留下 torch 进程占显存。

### 21.6 防重复启动与端口冲突

- 沿用现有"按端口探测"：`netstat :9100 / :8121 / :8122`
- 服务端口被占但非本产品进程 → 启动失败并明确报错，不静默复用
- 同一台机器只允许一个壳实例（Electron `app.requestSingleInstanceLock()`，新增）

### 21.7 三种运行形态（保持一致）

| 形态 | 入口 | 服务位置 | 适用 |
|---|---|---|---|
| 开发壳 | `启动开发版.bat` | 源码 `services/` | 改代码即时生效 |
| 自包含包 | `导演工作台.exe`（dist-runtime） | 包内 `resources/services/` | 绿色分发 |
| 安装包 | `导演工作台 Setup.exe` | 安装目录 `services/` | 标准安装 |

三种形态共用同一套 `main.js` 逻辑（现有 `detectRoot()` 已自动识别）。

### 21.8 打包后自检清单

```
[ ] 单 exe 双击后 9100 / 8121 / 8122 三个端口均 LISTENING
[ ] /health/live 返回 {"status":"ok"}
[ ] 后端 /api/projects 可访问，前端正常挂载（--verify）
[ ] 退出后三个端口全部释放，无残留 python.exe（tasklist 核对）
[ ] 再次启动不报端口占用
[ ] 包内不含模型权重（体积 < 8 GB，模型走外部路径）
[ ] 换机器（无系统 Python）仍能启动（用包内 runtime/python）
```

### 21.9 明确不做

- 不做第三个"服务管理器"进程（Electron 壳就是管理器）
- 不让用户看到多个 exe 或多个黑窗口（`windowsHide: true`）
- 不在主进程 import torch
- 不把模型权重打进包
- 不重写 `build_runtime.py` / `desktop/main.js`，只增量扩展
