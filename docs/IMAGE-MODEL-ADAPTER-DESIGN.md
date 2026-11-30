# 图片目标模型适配设计 · MiniMax-H3-Image 调研与档案化改造

**日期**：2026-11-28　**状态**：已实施（同日全链落地；实施记录见文末）
**上游决策**：转 H3 语法靠后、执行适配层编译（上轮定稿）；本文把该决策落成可换模型的具体机制。

---

## 一、调研结论：MiniMax-H3-Image 对生图显著有利

来源：https://huggingface.co/MiniMaxAI/MiniMax-H3-Image （官方模型页）

**先说一个关键事实**：本地 vendored 栈已经是这个家族——`services/h3-image-service/engine/graph_plan.json`
= "Minimax H3 Image精准Sigma文生图"（`minimax_h3_image_pruned_bf16` DiT + Qwen3-VL int8 TE + 官方 VAE）。
HF 页是它的官方完整版与官方用法说明（完整 BF16 68.65GB DiT + 66.7GB TE，本地用 pruned/int8 变体是正确的）。

### 1. 对流水线的五大增益

| # | 官方能力 | 对流水线的意义 |
|---|---------|--------------|
| 1 | **统一 T2I + 编辑单 checkpoint，最多 16 张参考图** | 人物/场景/道具图确定后，帧生成直接引用它们出图（图生图），**一致性官方原生支持**，不需要 IPAdapter 等额外节点——正是此前「不要反复用文字提示词、引用已确定资产」需求的官方答案 |
| 2 | **`<Picture 1>`…`<Picture n>` 按参考图上传顺序编号**（官方 Edit 语法：参考图顺序即编号） | 与流水线已定 H3 语法**完全同源**。适配层编译器 = 把中性 refs 列表按序编号，零发明成本 |
| 3 | **6 步蒸馏、guidance=1、不支持 negative_prompt**（传了直接拒） | 现契约已删 negative/steps/cfg，天然匹配；param 白名单照抄官方约束即可 |
| 4 | **官方尺寸比例表**（16:9→5472×3072、9:16→3072×5472、2:3→…，最佳 ~16MP；API `size` 必填 WIDTHxHEIGHT、4–20MP） | 现 `_snap_size(512²)` 是通用 snap 数学（面积 0.26MP，远低于官方 4MP 有效下限）。尺寸解析应进档案：H3 档案按官方表取推荐档，通用档案保留 snap16 |
| 5 | **短提示词官方走 H3-Image-Context-IR 扩写**（API `/v1/h3_image_context_ir` 或本地 PE 模型 17.9GB NVFP4；官方期望详细英文全图描述） | 流水线分镜描述是中文短句 → 留 `prompt_lang: raw | context_ir` 扩写档位（默认 raw，先跑通；质量不足再开） |

### 2. 成本与风险

- 完整模型 BF16 68.65GB DiT + ~66.7GB TE：本地**必须**用 pruned/int8 变体（现状已是），显存不足如实报 `MEDIA_INSUFFICIENT_VRAM` 纪律不变。
- License：MiniMax-H3 Community License，商用需按协议申请书面授权（本地自用无碍，上线分发需过审）。
- 官方 API（platform.minimax.cn `/v1/images/generations` JSON、`/v1/images/edits` multipart）可作为**无 GPU 兜底路线**预留。

---

## 二、设计：目标模型档案（ImageModelProfile）+ 服务端编译器

### 分层（契约层永不含模型语法）

```
契约层（模型无关）        imgqueue → POST /v1/execute
                          { prompt: 中文指令, refs: [{kind, file}]有序, ratio, seed }
                              │
适配层（换模型只动这）    image 服务内 engine/profile.py
                          · syntax: refs 顺序编号 <Picture 1>… / Edit <Picture 1>. 简写
                          · size:   ratio → 官方比例表（H3）/ snap16（通用）
                          · params: 白名单（H3 拒收 negative/steps/cfg）
                          · prompt_lang: raw | context_ir（预留）
                              │
执行层（plan=家族权威源） graph_plan.json（H3 文生图，现有）
                          graph_plan_h3_edit.json（官方 Edit 模板，新增）
                          graph_plan_moss.json（换家族示例，已有）
                              │
provider 可插拔           WorkflowImageEngine（本地）| MinimaxApiProvider（预留）
                          | _SimulateProvider（机制测试）
```

### 为什么这样切

- **契约层零模型知识**：`<Picture n>` 编译只发生在 image 服务进程内。换模型（如换成不带该语法的模型）= 换 profile + 换 plan，imgqueue 与 UI 一行不改。
- **plan 已是现成的家族切换机制**（graph_plan.json / graph_plan_moss.json 双家族并存验证过）：本次只新增「Edit 版 plan」，不动引擎执行器。
- **refs 有序性是契约的一部分**：H3 官方语义是「参考图上传顺序即编号」，所以 refs 必须在契约层就有稳定顺序，服务端只做编译不做排序决策。

### 落地改动清单（按依赖序）

1. **契约扩展**（backend/pipeline/imgqueue.py + backend/media/media_client.py）
   - `H3ImageClient.build_image_edit(prompt, refs, ratio, seed)`：refs=[{kind, file}] 有序列表进 payload；`build_text_to_image` 保留（refs 为空时等价）。
   - frame 条目组装 refs：优先 `cut.refs`（keyframePlan 落地后由关键帧规划写入）；无则按段内已有人物/场景 `image.file` 当前指针兜底组装——**恒读 file 当前指针**，手动上传图优先语义延续；file 缺失的 ref 直接跳过（不回退文字描述）。
   - 请求带 `ratio`（字符串），width/height 改为可选 size_hint——尺寸决定权交给档案。
2. **服务端档案**（services/h3_shared/profile.py 或 image 服务 engine/profile.py）
   - `ImageModelProfile`：syntax/size/params/prompt_lang 四段；内置 `h3_image` 与 `generic_snap16` 两个实现；plan JSON 顶层可声明 `profile`（缺省 generic）。
   - kernel `_parse_request` 扩展：解析 refs（校验本机路径存在）+ ratio；image 特化层在 `provider.generate` 前调 profile 编译出（最终 prompt、最终 w×h、param 白名单过滤）。
3. **引擎 refs 分支**（services/h3-image-service/engine/inference.py + 新 plan）
   - vendor 官方 ComfyUI **Edit 模板** → `tools/make_h3_edit_plan.py` 生成 `graph_plan_h3_edit.json`（model_files 同 H3 栈；LoadImage×N 节点 + bindings: refs_1..n）。
   - `WorkflowImageEngine.generate(..., refs=[])`：refs 非空 → edit plan（逐张 LoadImage 注入），空 → 现有 T2I plan。
   - `_SimulateProvider` 接受 refs 并忽略（产物照旧 simulated:true）。
4. **配置**（config/media-services.yaml）
   - `image` 段加 `plan: graph_plan.json`（默认）；预留 `minimax_api: {api_base, api_key}` 节（不配置即不启用 API 路线）。
5. **测试**（fixture/simulate 路径，不启动模型）
   - refs 编译单测：[{character,a},{scene,b}] → prompt 含 `<Picture 1>`/`<Picture 2>` 按序；
   - `build_image_edit` payload 形状单测；simulate 端到端跑通 edit 请求形状。

### 换模型的操作面（设计验收标准）

| 要做的事 | 动哪里 |
|---------|-------|
| 换同家族模型文件 | 改 plan JSON 顶层 `model_files`（现机制） |
| 换模型家族（不同语法） | 新 plan JSON + 新 profile（syntax/size/params）+ yaml `plan` 指向它 |
| 开官方 API 兜底 | 配 yaml `minimax_api` + MinimaxApiProvider（预留） |
| 契约/UI | **零改动** |

---

## 三、与 A/B 方案的关系

- 本文设计 = A 方案（关键帧生成）的执行侧地基：关键帧规划产出 `cut.refs` 后，imgqueue 按本文契约直接出图生图。
- B 方案（UI 第 6 阶段「H3 提示词」）不受影响，仍按上轮方案实施。
- 建议实施顺序：本文 1→5（适配层地基，含 simulate 测试）→ A 方案关键帧规划 → B 方案 UI。

---

## 四、实施记录（2026-11-28 全链落地）

两处对原文清单的偏离（均为更好，已按此实现）：

1. **不需要独立 `graph_plan_h3_edit.json`**：vendor 里的官方节点 `MiniMaxH3ImageConditioning`
   本身就带 autogrow `images` 输入（image_1=待编辑图，prompt 用 `<Picture n>` 引用，宽高 0 时跟随
   image_1）。因此 **单 plan 双模式**：graph_plan.json 静态预留 16 个 LoadImage 槽位（`ref-1..16`），
   refs 空 → 不接线 = 纯文生图；refs 非空 → 执行器动态接线 `images.image_N` = 图生图。
   同一模型栈跨请求常驻，T2I/Edit 切换零重载。执行器相应新增 `set_link` / `clear_input`。
2. **档案落位 `services/h3_shared/profile.py`**（共享层，image 服务与测试共用）；
   plan JSON 顶层 `profile` 键声明档案（graph_plan.json=h3_image / graph_plan_moss.json=generic），
   image 服务 `--profile` 语义取消（读 plan 即可）。

已落地清单（按依赖序，全部完成）：

| # | 改动 | 文件 |
|---|------|------|
| 1 | 档案编译器（h3_image/generic + 尺寸候选搜索保比例） | `services/h3_shared/profile.py` |
| 2 | 执行器 set_link/clear_input（动态接线） | `services/h3-image-service/engine/wf_runtime.py` |
| 3 | 引擎 refs 分支 + input_dir staging（内容寻址幂等落盘） | `engine/inference.py`（`_apply_refs`/`_stage_ref`） |
| 4 | plan 静态 LoadImage×16 + profile 声明 + 清理违规残留示例文本 | `engine/graph_plan.json`（moss plan 声明 generic） |
| 5 | 服务端编译接线（refs 校验跳过缺失/截断 16/telemetry 进 artifact.compiled）+ `--input-root` | `engine/main.py` |
| 6 | `build_image_edit`（refs 有序契约）+ build_text_to_image 改 ratio 形状 | `backend/media/media_client.py` |
| 7 | imgqueue：帧 refs 组装（seg_ref_plan 同源）/cut.refs 显式声明/关键帧过滤/ratio 契约 | `backend/pipeline/imgqueue.py` |
| 8 | 关键帧规划（LLM low 档 + 程序兜底 + 指纹失效） | `backend/pipeline/keyframes.py` + `llm/reasoning.py` |
| 9 | 配置：image.plan/megapixels + minimax_api 预留 + supervisor 透传 | `config/media-services.yaml` + `media/config.py` + `media_service_supervisor.py` |
| 10 | job 类型 `keyframes` + `GET /api/keyframes/{pid}` + 修 `_job_imgqueue` 死参数 | `backend/api.py` |
| 11 | UI：阶段条 6/7 阶段 + h3_prompt 按镜进度 + Arrange 四态徽章/去流水线跑 | `Pipeline.vue` + `Arrange.vue` + `glue/audit.py` |
| 12 | 测试：profile 编译 9 例 + imgqueue refs/关键帧 5 例（simulate，零 GPU） | `tests/test_image_profile.py` + `tests/test_imgqueue.py` |

验收：`412 通过 / 2 失败`（openai 未装、c_gate 既有，与基线一致）；vite build 通过。
真机出图（vendor 模式 refs 注入）待 GPU 环境按硬纪律走前端 UI 验收。
