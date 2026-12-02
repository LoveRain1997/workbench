# H3 视频工作流适配手册（从 ComfyUI JSON 到可执行 graph_plan）

> 2026-11-29 由「极速工作流 pi-H3-DWD（pi-Flow 2/4 步 + DWD 解码）→ graph_plan_turbo.json」实战沉淀。
> 目标：拿到任何 ComfyUI 工作流 JSON，都能在 30~60 分钟内转成引擎可执行的 plan 并接入多工作流切换。

## 0. 全景流程（六步）

```
ComfyUI 工作流 JSON（可能嵌套子图/首尾帧/自定义插件）
  │ ①展平子图                tools/build_turbo_ref2va_workflow.py（builder 模板）
  │ ②按业务改接               fl2va首尾帧 → Ref2VA 9槽 / 输出统一 VHS_VideoCombine
  │ ③机械转换                 tools/make_graph_plan.py --workflow --comfyui --packs
  │ ④plan 补丁                绑定面 + model_files + active_outputs + 转换器盲区修正
  │ ⑤结构校验                 可达性/绑定对位/模型文件存在（脚本见 §5）
  │ ⑥接入切换                 engine/ 放文件即出现在 /api/media/videoplans 下拉
```

## 1. 关键结构与概念

### 1.1 ComfyUI UI 格式 JSON
- 节点：`nodes[]`（id/type/widgets_values/mode：0=active 4=bypass）；链接：`links[]` = `[id, src, src_slot, dst, dst_slot, type]`
- **子图**：`definitions.subgraphs[]`；实例节点 type=子图 uuid。子图内部用两个伪节点：
  - `-10` = 子图输入（origin_slot = `subgraph.inputs[]` 槽序）
  - `-20` = 子图输出（target_slot = `subgraph.outputs[]` 槽序）
  - 子图可嵌套（实例的 inputs 既有外部 link 又有内部 linkIds）
- **实例 widgets_values 顺序 = 子图 widget 输入槽序**（不是内部节点的 widget 序）——展平时把实例值回填给内部对应 widget 输入（未接外部链时，内部节点保留自身 widgets 即可，仅当实例值≠内部默认时才需回填/物化 Primitive 节点）
- 带 `widget: {name}` 的输入槽 = widget 覆盖位；无 link 时吃实例值或节点自身 widget

### 1.2 graph_plan.json（引擎执行计划）
```json
{ "version":2, "workflow":"显示名",
  "nodes": { "<id>": {"class_type","state":"active|bypass","outputs","output_node",
                       "function":"EXECUTE_NORMALIZED(V3)|真实函数名(V1)","inputs":{...}} },
  "bindings": {...11 键...}, "model_files": {...4 键...}, "active_outputs": ["89"] }
```
- `inputs` 两种形态：`{"v": 值}` widget 值 / `{"l":[src,slot]}` 链接
- **V3 节点（io.ComfyNode，function=EXECUTE_NORMALIZED）**：autogrow 子输入用点名 `ref_images.ref_image_0`（执行器组装成 dict）；**DynamicCombo 子字段同样点名** `selection.selection` / `selection.tau`（组装成 `{"selection":..,"tau":..}`）
- **V1 节点**：数字后缀点名 → list（`prefix.0/prefix.1` 按序收集）

### 1.3 引擎绑定面（视频服务 11 键，plan 补丁必注入）
| 键 | 绑定目标 | 说明 |
|---|---|---|
| prompt | `Text`(PrimitiveStringMultiline).value | 独立 Text 节点，别烘在条件节点里 |
| duration_s | `Float`(PrimitiveFloat).value | 经帧数公式 `max(5,round(a*24))+(5-max(5,round(a*24))%17)%17` → length |
| seed_a / seed | `RandomNoise.noise_seed` | |
| aspect_ratio / megapixels_v | `ResolutionSelector.aspect_ratio / .megapixels` | 请求级 "9:16"/0.3 直接覆盖 |
| audio_vae_name | 音频 `VAELoader.vae_name` | |
| unet_name / clip_name / vae_name | 三大 loader | model_files 同名覆盖 |
| save_prefix | `VHS_VideoCombine.filename_prefix` | 产物扫描 `{prefix}_*.mp4` |

- `model_files`：`diffusion / text_encoder / vae / audio_vae`（文件名放 models 根对应子目录 `diffusion_models/ text_encoders/ vae/ loras/`，缺失会在装载时报错——**先核实存在**）
- `active_outputs`：`["<输出节点id>"]`，输出节点必须 `output_node: true`

## 2. 转换器盲区与必打补丁（血泪清单）

### 2.1 被链住的 widget 仍占 widgets_values 槽位 ⭐最易踩
转换器按 INPUT_TYPES 顺序消费 widgets_values，**链住的 widget 字段也消费一个槽位**（对齐 ComfyUI 前端存储习惯）。
→ **最稳做法：widgets_values 从源工作流原样保留，不要手工删"被链住"的值**。
（例：pi-Flow Scheduler `[2, 0, 0.93, 0.6]` 中 steps/max_raw_t 已链接，仍要占第 1/3 槽；手工删成 `[0, 0.6]` 导致 min_raw_t 吃 0.6。）

### 2.2 DynamicCombo 子字段不占 INPUT_TYPES 位
`BlockSparseAttention` 的 selection（sol-attn/vsa）各带隐藏子 widget（tau/keep_percent），UI widgets 多一个元素、INPUT_TYPES 没有对应字段 → 转换器整体错一格。
→ **plan 补丁**：node inputs 改成点名（见 1.2），值对齐源工作流语义：
```python
n['20']['inputs'] = {'model': ..., 'selection.selection': {'v':'sol-attn'},
  'selection.tau': {'v':1}, 'start_percent':{'v':0}, 'end_percent':{'v':1},
  'dense_blocks':{'v':'0, 1'}, 'min_tokens':{'v':12288}, 'extra_tokens':{'v':256},
  'sink_conditioning':{'v':'exact_kv_and_rows'}, 'verbose':{'v':False}}
```
（配套执行器修复：`wf_runtime._gather_kwargs` 对 V3 点名 **widget 值** 也组装 dict——2026-11-29 已修，别回退。）

### 2.3 bypass 节点必须有 inputs[0]
执行器透传沿 `inputs` 第一条链上溯。bypass 的 LoraLoader 若漏接 model，上游 UNETLoader 整体不可达（结构校验 35/36 抓住）。

### 2.4 首尾帧(fl2va) ↔ 全能参考(Ref2VA) 改接
- fl2va：`MiniMaxH3ImageToVideo(clip, vae, prompt, w, h, length, first_frame, last_frame)`
- Ref2VA：`MiniMaxH3ReferenceToVideo(clip, vae, audio_vae, prompt, w, h, length, ref_image_size, ref_images.ref_image_0..8)`
- 改接清单：换节点类 + 9 个 `LoadImage`（widgets=`refslot-N.png`，**引用不存在文件**→引擎记为缺失槽→请求 refs 按槽位序注入，全部 mode=0 active）+ 独立 `Text` 提示词节点 + 独立 `Float` 时长节点（供绑定）
- Ref2VA 允许空槽（引擎自动摘除空槽消费链接），refs 上限 8 张

### 2.5 输出节点统一
非 VHS 输出（CreateVideo/SaveVideo 等 V3 API 节点）产物落盘口径不明 → 统一换 `VHS_VideoCombine`：`images←解码节点`，`audio←VAEDecodeAudio`，widgets `[24, 0, "前缀", "video/h264-mp4", false, true]`。

### 2.6 vendor 快照
工作流引用的自定义节点插件必须拷进 `services/h3-video-service/vendor_plugins/<包名>/`（排除 .git/__pycache__/tests；目录名连字符可直接被 `importlib.import_module` 加载）。转换期 `--packs-dir --packs` 指向同目录。

### 2.7 vendor 字段名漂移 ⭐装完模型才发现就晚了
源工作流可能来自不同 ComfyUI 版本，**同节点的输入字段名会变**（例：BasicGuider 旧版 `positive` → 本 vendor `conditioning`）。转换器按名绑定，名字不匹配要等**模型装载完执行时**才炸（白等十几分钟）。
→ **转换后立即跑签名比对**（§5 校验脚本基础上加一段）：对每个 active 节点，`inspect.signature(cls.execute)` 参数集 ⊇ plan 输入名（点名取 `.` 前缀）。首次装载前做，秒级发现。

## 3. 可复用脚本

| 脚本 | 用途 | 复用方式 |
|---|---|---|
| `tools/make_graph_plan.py` | UI JSON → plan（INPUT_TYPES 反射机械对位） | 直接用：`--workflow <扁平JSON> --comfyui E:/comfycache/ComfyUI/ComfyUI --packs-dir services/h3-video-service/vendor_plugins --packs "包1,包2" --out engine/graph_plan_X.json` |
| `tools/build_turbo_ref2va_workflow.py` | 展平+改接 builder（本例） | **作模板改**：换源 JSON / 按新图改节点清单与链接；核心函数 `L()`(建链) `add_node()`(建节点) `wlink()`(输入槽) |
| `tools/_turbo_flat_workflow.json` | 展平中间产物 | 对比参照 |
| §5 结构校验脚本 | 转完必跑 | 直接用 |

## 4. 接入多工作流切换（plan 就绪后）

1. plan 文件放 `services/h3-video-service/engine/graph_plan_<名>.json` → 自动出现在生成台「视频工作流」下拉（`GET /api/media/videoplans`；`*.bak.json`/`_`前缀自动排除）
2. 无需改代码：请求级 `plan` → 引擎按 plan 路由，切换自动卸载旧栈（显存互斥）；同 plan 连续生成模型常驻
3. 默认 plan（服务进程 `--plan`）= `graph_plan.json`（公司版）；项目可设 `resolution.video_plan` 记住默认
4. **视频服务进程要重启才认新引擎代码**（改 engine/*.py 后：杀掉 8122 进程，下次请求自动拉起）

## 5. 结构校验（转完必跑）

```python
import json
d=json.load(open('engine/graph_plan_X.json',encoding='utf-8')); n=d['nodes']; errs=[]
# ① 链接完整性 + 槽位越界
for nid,node in n.items():
    for k,spec in node['inputs'].items():
        if 'l' in spec:
            src,slot=spec['l']
            if str(src) not in n: errs.append(f"{nid}.{k} 缺源 {src}")
            elif slot>=n[str(src)]['outputs']: errs.append(f"{nid}.{k} 槽位越界")
# ② 绑定对位
for name,b in d['bindings'].items():
    node=n.get(b['node'])
    if not node or node['class_type']!=b['class']: errs.append(f"binding {name} 失配")
# ③ 输出可达性（从 active_outputs 反推全图）
seen=set(); stack=list(d['active_outputs'])
while stack:
    cur=stack.pop()
    if cur in seen: continue
    seen.add(cur)
    for spec in n[cur]['inputs'].values():
        if 'l' in spec: stack.append(str(spec['l'][0]))
assert len(seen)==len(n), f"不可达节点: {sorted(set(n)-seen)}"   # bypass 节点漏接 inputs 会在此暴露
# ④ 模型文件存在性
from pathlib import Path
root=Path('E:/Users/Administrator/Documents/ComfyUI/models')
dirs={'diffusion':'diffusion_models','text_encoder':'text_encoders','vae':'vae','audio_vae':'vae'}
for k,f in d['model_files'].items():
    assert list(root.rglob(f)), f"缺模型 {k}:{f}"
print("OK", len(seen), "节点可达" if not errs else errs)
```

## 6. 快速适配 Checklist（拿新工作流走一遍）

1. ☐ 读源 JSON：顶层 nodes/links + `definitions.subgraphs` 层级；标出实例节点与 widget 输入槽
2. ☐ 确认业务形态：首尾帧 fl2va 还是参考图 ref2va？输出是什么节点？用到哪些自定义插件？
3. ☐ 插件缺失 → vendor 进 `vendor_plugins/`；模型文件 → 核实存在于 models 根
4. ☐ 展平+改接（抄 `build_turbo_ref2va_workflow.py` 模板）：实例 widget 回填、Ref2VA 9 槽、Text/Float 绑定节点、VHS 输出
5. ☐ `make_graph_plan.py --packs` 转换（关注 report：dropped/missing/warnings，missing 必须为空）
6. ☐ plan 补丁：bindings 11 键 + model_files + active_outputs + 盲区修正（§2.1/2.2 逐节点核对 widgets 对位）
7. ☐ §5 结构校验全绿
8. ☐ 杀 8122 视频服务进程 → 发一次最低配测试（2s / 0.3MP）行为级验证
9. ☐ 失败读 `backend/work/media/h3-video/logs/service.log`（注意：日志无时间戳，用行号+请求时间锚）
10. ☐ 生成台下拉选择新工作流实测，满意后可「记住为项目默认」

---

## 7. 续接（Continuity-Aware）实现经验（2026-11-29，fl2v 尾帧锚定已接入）

### 7.1 技术裁决
- **r2v 与 fl2v 互斥**（H3 原生约束，ComfyUI_MiniMaxH3_Director 同款裁决）：请求带参考图时 r2v 走 `MiniMaxH3ReferenceToVideo`，first_frame 会被**直接丢弃**；要首帧锚定就必须走 `MiniMaxH3ImageToVideo`（fl2v）且**不带参考图**。续接段=纯 fl2v：上段尾帧自带人物场景，延续语义完整，不损失什么。
- 参考实现：`custom_nodes/ComfyUI_MiniMaxH3_Director/nodes/conditioning.py`（use_reference 分支二选一）+ `lib/task_modes.py infer_task()`。

### 7.2 双分支共存（关键设计：零模型重载）
- **不要为续接单开 plan 文件**——两个 plan 模型栈不同会触发引擎整栈卸载重载（15~40 分钟）。正确做法：**同一 plan 内加并行分支**：
  - 新增 fl2v 节点（如 `211`：`MiniMaxH3ImageToVideo`，接线与 r2v 完全同源 clip/vae/prompt/width/height/length + `first_frame ← LoadImage`）
  - 新增首帧 LoadImage（如 `210`，`image: "firstframe.png"` 占位名）
  - plan 顶层加元数据：`"continuation": {"fl2v_node": "211", "first_frame_loader": "210", "ref_node": "<r2v id>", "ref_slots": [...]}`（服务端读这个做路由）
- 服务端 `_apply_first_frame()`：staging ASCII 哈希名 → `set_value(loader, "image", name)` → **消费链切换**（遍历全图把 `ref_node` 的 conditioning/latent 消费链接改挂 fl2v 节点，双槽都要切）→ 参考槽 bypass。`_restore_reference_branch()` 幂等回位（保存原链接）。
- 需求驱动执行器下，未接线的分支节点天然不执行——直接模式 36 节点可达、续接模式 28 节点，两分支互不污染。

### 7.3 踩过的坑（全真踩）
1. **续接分支节点 id 必须纯数字**——执行器某处对 node id 做 `int()`，`'95f'`/`'6f'` 直接 MEDIA_ENGINE_CRASHED（`invalid literal for int() with base 10`）。用 `211`/`210` 这类数字 id。
2. **first_frame loader 会被误判缺失槽**——`firstframe.png` 占位名不在 input_root，进 `_missing_loaders` 后所有无 refs 请求都会被拦。修法：缺失判定豁免 `continuation.first_frame_loader`，且 `plan_meta` 必须在 `_stage_inputs` **之前**赋值（顺序错了豁免不生效）。
3. **bypass 节点也挂在消费链上**（公司版 `115.conditioning` 是 bypass 但仍引用 r2v 输出）——消费链切换要连 bypass 消费者一起切（无害），结构校验的可达性遍历记得跳过 bypass。
4. **尾帧抽取**：`ffmpeg -sseof -0.4 -i prev.mp4 -frames:v 1 out.png`——产物 ASCII 名（PyAV EINVAL 同口径），按视频路径哈希命名可幂等复用。
5. **后端 job 里用局部 import**——`_job_h3shot` 里我引用了未导入的 `h3plan` 直接 NameError；用现成 `h3plan.prev_shot_id()` 一行搞定同集前一段。

### 7.4 请求链（端到端）
```
分镜 continuity.mode=continuation（LLM 决策 + 程序门 _continuity_issues 对账）
  → 单镜：body.chain 或分镜标记 → h3plan.prev_shot_id 定位上段 → _extract_tail_frame
  → payload{first_frame: tail.png, refs: null}（refs/first_frame 二选一，服务端分支路由）
  → 链式：逐段路由，标续接的段抽上段成片尾帧；缺上段成片 → 诚实报错停批（不静默降级）
```
服务端分支路由入口：`generate(first_frame=...)` → `_apply_first_frame`；请求字段透传链 = media_client.build_shot_video → engine/main.py `_parse_request` → inference.generate。**加新请求字段要三处同步**。

### 7.5 UI 自动选中
生成台打开单镜任务时：`shot.continuity.mode === 'continuation'` → `form.mode='chain'` 自动选中（用户草稿可覆盖；上段不可续接时草稿守卫回落 direct）。数据源 = h3plan shots 的 `continuity` 字段（`seg_to_shot` 透传）。

## 8. 引擎性能排查复盘：生图 185s→34s（2026-11-30，经验已移植视频引擎）

> 起因：生图服务首图 185~337s/张，而用户原生 CF 同模型 34s。排查三轮纠偏后定位真根因，
> 全部经验**可直接复用到视频引擎**（两服务同 vendor 0.46.3 内核 + 同 `services/runtime/python`
> 解释器 + 同款 wf_runtime bootstrap——任何引擎级修复先想另一个服务要不要同步）。

### 8.1 真根因链（三层叠加）

1. **vendor 缺 DynamicVRAM 初始化（主因，~6 倍差距）**：ComfyUI `main.py` 会调
   `comfy_aimdo.control.init_devices()` 启用 0.45+ 动态权重流式；headless bootstrap 不复刻这一步，
   `memory_management.aimdo_enabled` 恒 False → mm 走 legacy 同步分页，每张 ~185s。
   启用后（aimdo 0.6 malloc graph + 双流）对齐原生 CF 34s。
2. **comfy_aimdo lib 导入时取值绑定 bug（致命崩溃）**：aimdo 各模块 `lib = control.lib` 是
   **导入时赋值**；若 `host_buffer/model_vbar` 在 `control.init` 前被导入（服务侧 import 链先于
   bootstrap），其 lib 恒 None 且 **argtypes 绑定整块被 `if lib is not None` 跳过** → 调用时
   ctypes 默认 32 位 int 转换 → `devctx(2.1TB)` 溢出崩溃。修法：init 后 `importlib.reload`
   重放绑定块 + 兜底 `_m.lib = control.lib`。
3. **挤兑保护写死（次因）**：`disable_async_offload = True` 曾无条件设置——0.43+ 默认的
   2-stream 异步换装被白关。条件化：仅空闲 VRAM<6GB（外部应用挤兑）才 lowvram+禁异步。

### 8.2 排查方法论（比结论更值钱）

- **先埋点再猜测**：执行器逐节点计时（`[node-timing]` 埋点，>0.5s 打印），立刻看清时间花在
  装载还是采样，避免方向性浪费。
- **对照实验一锤定音**：同 prompt 换 seed 跑两次（190s vs 7.3s）→ 证明模型装载路径（分页）
  是瓶颈而非采样/模型本身，排除"模型太大"的错觉。
- **原生日志对照**：用户原生 CF 的 `prev.log` 有 `Prompt executed in 34.17s` + `dynamic staged`
  行——原生比 headless 快的证据链就藏在 vendor 里没有的初始化步骤。
- **警惕错误归因**：本轮三次被带偏（模型量化/模型大小/参数传导），每次都因"原生 CF 快"这一
  事实与假设矛盾。**原生环境能跑快的，headless 一定能跑快——差异只在初始化接线**。

### 8.3 标准修复块（两服务通用，见各自 engine/wf_runtime.py 的 ensure()）

```python
# bootstrap 顺序（顺序不能错）：
# 1) vendor 入 sys.path + PromptServer mock
# 2) VRAM 探针：free<6GB 才 lowvram + disable_async_offload（挤兑保护，条件化）
# 3) comfy_aimdo.control.init(simple_vram_headroom=None, nvml_pressure=True)
# 4) reload 所有 lib 为 None 的 comfy_aimdo.* 子模块（重放 argtypes 绑定）+ 兜底赋值
# 5) enables_dynamic_vram() and is_nvidia() → control.init_devices(...)
#    成功 → model_patcher.CoreModelPatcher = ModelPatcherDynamic; memory_management.aimdo_enabled = True
# 6) 之后才允许创建任何 ModelPatcher（0.46.3 base patcher 硬依赖 aimdo lib）
# 7) root logger 接 StreamHandler（mm 装载序列/VRAM 决策全在 INFO，排查耗时必需）
```

### 8.4 视频引擎移植记录（2026-11-30 本次）

- `h3-video-service/engine/wf_runtime.py` 按上块全量移植：条件化挤兑保护 + DynamicVRAM
  初始化 + lib reload 修复 + logging 接通 + 逐节点计时。
- 行为级验证通过：bootstrap 后 `aimdo_enabled=True`、`CoreModelPatcher=ModelPatcherDynamic`
  （kjnodes 的 triton 可选节点 ImportError 为包级非阻塞告警，3/3 插件包正常）。
- **遗留**：视频首跑的提速幅度待真机生成一镜确认（预期与生图同量级改善）。

### 8.5 CF 再次升级时的固定流程（漂移守卫已机械化）

1. 从用户 CF 目录同步 vendor（生图/视频双端，含 comfyui_version.py）；
2. `python scripts/vendor-bridge-manifest.py` → 报 DRIFT（列出新版本号与变更文件）；
3. 对照官方新 main.py 初始化段，核对/补齐两服务 `wf_runtime.py` 的 7 步标准修复块
   （§8.3）；有接口变更（函数改名/新增初始化步骤）同步修改；
4. `pytest backend/tests/test_vendor_bridge.py` —— 三道卡点全绿才算同步完成；
   （manifest 指纹比对 + 两服务 bootstrap 标记检查，任何一步缺失/失步即红）
5. `python scripts/vendor-bridge-manifest.py --refresh` 固化新指纹；
6. 行为级验证：bootstrap 后 `aimdo_enabled=True` + 同 prompt 出图对齐原生 CF 耗时。

> 守卫原理：vendor 关键文件指纹固化在 `services/<svc>/engine/vendor-bridge.json`，
> 测试比对指纹 + 检查 bootstrap 标记。vendor 一变测试必红——把「忘记同步 bootstrap」
> 从静默性能退化（185s）变成显式测试失败。

## 6. 快速通道：界面格式直拖导入 + 工作流档案（2026-12-01 定案）

**普通用户以后不需要走 §0-§5 的手工转换**。两条路分清：

| 想做的事 | 路径 |
|---|---|
| 把自己调的工作流接入生成（最常见） | 设置页「导入自定义工作流」**直接拖界面格式 JSON**（常规 Ctrl+S 保存的那份即可，不必 Dev Mode 导出） |
| 给 managed 本地引擎加冻结图 plan | 才走 §0-§5 六步（make_graph_plan.py 手转） |

### 6.1 界面格式自动转换（`services/h3_shared/workflow_convert.py`）

导入通道侦测到 `{nodes:[…], links:[…]}` 界面格式 → `ui_to_api()` 自动展开：
- **嵌套子图**：`definitions.subgraphs` 经 SubgraphInputNode(-10)/SubgraphOutputNode(-20) 伪节点桥接递归展开；实例 widget 槽位按 sg 输入**类型**（INT/FLOAT/STRING/COMBO/BOOLEAN）计数——**已转连线的 widget 槽位仍占 widgets_values 位**（本次 pi-H3-DWD 的 adapter 名错位成数字 2 就是这条没对齐，⭐最易踩，与 §2.1 同源）；
- **bypass(mode=4) 穿透**：同类型已连线输入透传；无同类型连线（如 bypass 的 LoadImage）= 边死亡，下游可选输入省略；
- **孤儿剪除**：从输出节点反推可达集，孤儿（如被占位符取代的 ResolutionSelector）落图前移除；
- MarkdownNote/Note 剪除；警告去重。

### 6.2 占位符自动接线（`comfy_submit.auto_wire` H3 兜底）

H3 族工作流是 `SamplerCustomAdvanced + MiniMaxH3ImageToVideo` 形状（无 KSampler positive 连线），旧 auto_wire 会找不到 {{PROMPT}}。已加兜底：MiniMaxH3 系节点的 prompt → {{PROMPT}}、width/height → {{WIDTH}}/{{HEIGHT}}（工作台直驱，原尺寸链被取代）；从 length 沿数学链回溯到 PrimitiveFloat → {{SECONDS}}；RandomNoise seed/LoadImage 走原有逻辑。用户工作流内已有手动占位符时完全尊重、跳过自动接线。

### 6.3 工作流档案（命名 + 通用默认 + 生成级切换）

- **档案清单**：video = `official`「官方长视频」（builtin 冻结图 graph_plan.json）+ `custom`「极速视频」（导入件）；image = `sigma`「精准Sigma文生图」。来源：`config/workflow_profiles.py`（builtin 表 + custom-workflows/{kind}.json meta）。
- **通用默认**：设置页「工作流档案·通用默认」下拉 → `config/workflow-defaults.json`；端点 `GET /api/engine/workflow-profiles`、`PUT /api/engine/workflow-defaults`。
- **生成级覆盖**：生成台「视频工作流」下拉（''=跟随默认）→ 请求体 `video_workflow` → `payload["workflow"]` → `inference.generate(workflow=)`。
- **服务端路由**：`workflow="custom"` → 占位符渲染投外置 CF（**first_frame 续接尾帧作 {{IMAGE1}} 首帧注入**，DWD 首尾帧 I2V 天然吻合）；`"builtin"` → 冻结图分支（comfyapi→编译图投外置 / managed→本地 vendor），绝不误入自定义路径；None=旧自动行为兼容。

### 6.4 本次适配踩坑补遗（与 §2 互补）

1. 子图实例 widget 错位（见 6.1 第一条）——凡子图导入后先核对 COMBO 类 widget 值是否串位；
2. bypass 的 LoadImage 不能透传（无同类型输入）——想让参考图生效必须先在 ComfyUI 里解除 bypass 再导入；
3. 外置 CF object_info 的 combo 是**双层嵌套** `v=["COMBO",[...]]`，解析别按一层取；
4. DynamicVRAM 等引擎级修复必须双服务同步（见 §8.5）——极速视频外置执行时本地引擎的优化对它不生效，属预期（CF 进程自带自己的优化栈）；
5. 9100 端口注意 Flutter DevTools（dart.exe）抢绑 → API 全 204 空响应假象。
