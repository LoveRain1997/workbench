# 当前实现权威口径（Rev.3.2 · 2026-11-21）

> 目的：把「用户定稿的需求」与「代码实际行为」锁成一份文档，防止旧口径残留在注释/门/契约里
> 造成重大误会。**与代码不一致时以代码为准**，并按 §13 已废弃口径清单与 §14/§14.1 修复记录核对。
> **基准声明（2026-11-21 用户确认）**：Rev.3.1 核心批次 1–6（P0 门白名单 / G4-1 秒数权威化 /
> G4-2 delivery / voice 键 / slots v2 / DESC v2.1）**已落地**，是当前实现基准——后续讨论不得
> 将其当作待办方案。test_h3_chain 49/49 全绿 + 跨实现集成测试通过；该结果证明代码结构与
> 离线测试通过，**不代表真实多段 GPU 生成的画面与听感已验收**（边界保留，见 §14.2）。
> **正式排除项（2026-11-21 用户定稿，不做）**：智能分镜 PySceneDetect、face_refine 面部精修、
> Refine 二采放大、Semantic Bridge、SelfLift、二次采样——当前产品形态明确不支持，不得出现在
> 待办或 UI 假控件中。

---

## 0. 一句话总纲

一个 Segment = **一次 H3 生成任务（请求 ≤15s）**，内部用 `[Shot k]` + 时间点承载多个时间轴
Cut（cut.seconds = Σ认领节拍秒数，**程序权威**；单台词拍可 <2 或 >5）；参考集 = Full-reference
六段提示词，**Picture 编号 = 现存参考文件的注入位次（有场景图时场景占 Picture 1，缺图时人物
从 Picture 1 起）**，Subject 与 Picture 是独立编号体系、由 Subject Slots v2 统一映射；
MOSS 首帧**不是**前置；续接 = 上段成片**尾 22 帧** AddGuide；拼接 = 全部段成功后的
**外部 ffmpeg**（保留 H3 原生声音）。

---

## 1. 全链流水线与产物链

```
book.txt（小说）
  → outline.json        大纲（提交 outline；人物 id C01… 出生设定权威）
  → cast.json           角色卡（按姓名存图 images/character/<名>.png + voice.prompt 唯一声源）
  → art.json            场景/道具（场景按 id 存图 images/scene/<id>.png）
  → script.json         分集剧本（scene.flow 节拍：{action} / {speaker, line, delivery}，speaker=角色 id 或 VO）
  → storyboard.json     分镜（episodes[].segments[].cuts[]，含程序拼装的 seg.h3Prompt）
  → h3-prompt.json      正式 H3 提示词（双出口：自动喂 + 用户可调，per-shot）
  → videos/<segId>.mp4  每段 H3 成片（E01-01 命名）
  → ep01-final.mp4      compose 合成（仅全部段成功后）
```

两条生成通路并存且同构：
- **生成台提交**（submissions/runner.py，UI 主路径）：四件套 → LLM → 组装 → 门 → 修复 ≤2 轮 → 落盘
- **流水线页**（storyboard_fix.stage_storyboard，shuohao 驱动）：seed → 逐批 LLM fill → validate → 拼装 → repair → 导出 h3pack

两条通路最终都走 `storyboard_fix._build_h3_prompt / _rebuild_h3_prompts`（结构说了算，不让 LLM 写提示词框架）。

---

## 2. 分镜业务逻辑（storyboard，Rev.3.1 权威秒数口径）

- **节拍认领**：每个 cut 的 `beats:[from,to]`（整数，含两端，单拍 `[n,n]`）认领该场第 from..to 拍；
  本次任务 claimRange 内的节拍被**恰好一个**分镜认领、按顺序、连续（coverage）。
- **时长（G4-1 程序权威）**：`cut.seconds = Σ认领节拍 seconds`——**由程序按 seed 节拍表重算**
  （LLM 声明值仅作草稿；seed 是唯一权威源，Python 不复算 CPS）。边界规则（**C 规则定稿**）：
  **单个完整台词拍可独立成切并保留原始秒数（可 <2 如 0.4s、可 >5 如 7.6s；<1s 仅 advisory
  提示 H3 执行风险，不拦截）**；多拍切必须 2–5（装不下拆切）。
  **每段 Σseconds ≤ 15**（=maxShotSeconds，超限在生成入口报 CONFIG）。场次 >45s 由
  `_scene_chunks` 拆成多批（段不跨场次）。**H3 实际输出时长按帧格略长于请求——已定稿不裁剪
  不校正**（§9）。
- **台词适配**：认领节拍的台词秒数 ≤ 该切 seconds（dialogue-fit；A' 下 seconds=Σ拍 ≥ 台词和，
  恒成立）。
- **运镜词表**：camera 只能取 H3 官方 19 词（Static Shot/Push In/…/Roll Counterclockwise），
  官方词原形必须落在自己 [Shot k] 段落（camera-phrase 门；缺词程序补句，一段只允许一种
  运镜行为）。
- **字段语言**：frame/shot/blocking/soundscape/music 中文；desc/soundscapeEn/musicEn 全英文。
  desc 按 DESC SPEC v2.1 六拍结构（机位→blocking→动作含末态→运镜原形一次→handoff→对白
  引入），动态长度指导 35-55/45-75/65-95 词（非硬门）。
- **三个拼装期私有键**：`_desc`（英文切镜正文）、`_soundscapeEn/_musicEn`——落盘前 `_strip_private` 剥除；
  修复轮丢失 `_desc` 时从既有 h3Prompt 的 [Shot k] 段落剥回（`_desc_from_prompt`）。
- **说话人注入**（`_attach_speakers`）：从**剧本节拍**（经 `_cut_dialogues`，返回
  `(speaker, text, delivery)` 三元组——delivery 是本句表演执行提示，随 seed/payload 全链透传，
  由 LLM 英文转译进 desc，**永不进声线字段**）取 speaker；经 `name_by_id` 解析显示名后查
  cast 卡（**voice.prompt 修复**：旧实现按裸 id 查卡永远 miss）；段内说话人按首次出场序得
  稳定 ID `S1/S2…`（`_speakerIds` **双键**：id 与显示名同映射）；未知 speaker 走 unresolved
  降级路径 + 门警告（**不 VO 化、不绑主角**）；voice.prompt 注入段级 soundscape 声线一致性行
  （显示名 + 英文声线，同角色跨段同声线）。
- **段 id**：程序生成 `E{ep:02d}-{序号:02d}`；`_rebuild_h3_prompts` 同时置 `_continuation = i > 1`
  （第 2..N 段 = 续接段）。

---

## 3. H3 提示词权威结构（Full-reference 六段，程序逐字拼装；Rev.3.1 slots 单源）

来源 `storyboard_fix._build_h3_prompt(seg, beats_by_scene, root)`；**Picture/Subject 编号的唯一
权威源 = `h3plan.seg_subject_slots(root, seg, speakers, name_by_id)`**——roster = 分镜声明人物 ∪
实际出场说话人，每个槽位记录 subject/kind/name/picture/file/has_image/speaks；参考图收集仍由
`seg_ref_plan` 承担（场景/人物现存文件），**声明行、subject_definitions、retention_analysis、
detailed_description 说话人映射、张量注入五处全部由 slots 驱动，不再各自编号**。

### 3.1 参考声明行（首行）
`h3_reference_line(scene_names, char_names)`（名字 = 槽位中有 picture 的项，按注入顺序）：
- **有场景图时**：`…Picture 1: scene design sheet of <场景> (spatial layout and props follow this
  sheet); Picture 2: character design sheet of <人物> (character appearance follows this sheet).`
  （场景在前，人物续排，主角在前）
- **场景缺图、人物有图时**：人物直接从 **Picture 1** 起编（张量注入顺序即如此——声明行与
  注入严格一致，混合降级编号错位已在 slots v2 修复）
- **无任何参考图时诚实降级**：`…no reference images are attached to this segment;
  character appearance and the environment follow the design sheets defined in subject_definitions.`

### 3.2 六段（顺序即契约）
1. **subject_definitions**（程序段，slots 驱动）：`<Subject 1>` = 场景（**恒在**；有图引用其
   Picture 槽位，无图降级为身份描述）；`<Subject 2..>` = 人物按 roster 序（有图引用各自
   Picture 槽位——**Subject 与 Picture 是两个独立编号体系，由 slots 统一映射，不是固定 +2
   关系**；无图人物给降级身份行，不虚构 Picture 引用；main/secondary 身份外观锚定、动作表情
   可变）。
2. **summary**：`[reference generation] The target video shows <Subject 2> … within the persistent
   environment of <Subject 1>. …`；**续接段（_continuation）在最前面注入官方块**
   `[reference generation + video continuation]\nThis segment continues directly from the preceding
   segment. …`（H3_CONTINUATION，声明从上一段结束的精确运动状态进入）。
3. **retention_analysis**：逐 `<Subject N>` 一行 `fully_preserved`（无图人物注明 identity carried
   by the descriptions）。
4. **detailed_description**：`[Shot 1] {sizePhrase} — <desc>`（无时间戳；sizePhrase =
   SHOT_SIZE_EN[cut.size]，**cut.size 程序注入复活**）；`[Shot k≥2] At 00:SS.mmm, the camera cuts
   to: {sizePhrase} — <desc>`（时刻 = cutStarts，**权威秒数口径下切点落在节拍边界**）；运镜官方
   词未落在该段落时程序补 `The camera executes <cam>.`（一段只允许一种运镜行为）；desc 由
   LLM 按 SPEC v2.1 六拍撰写（含 delivery 英文转译）；台词行：
   - 有说话人：`<Subject n> (Sx), speaking in [stable voice identity, timbre, language, accent, and
     delivery], says: <d>[Chinese] 台词逐字</d>`（n 由 slots 双键解析：显示名与 outline id 都映射
     到同一 Subject 号；**未解析说话人走 slots 降级槽，不自动绑主角**）
   - VO：`The narration (VO) says in an off-screen voiceover: <d>[Chinese] …</d>`
5. **overall_soundscape**：`Character voice consistency — <显示名>: <voice.prompt>; …` + 段级环境
   声（soundscapeEn）——**delivery 不进此段**（voice.prompt 是长期身份，delivery 是本次执行）。
6. **non_diegetic_music**：musicEn 或 N/A。

### 3.3 程序门（h3prompt.program_gate，对账清单；Rev.3.1 字段级白名单）
h3_prompt 提交的 Python 门（不走 skill .mjs），逐镜检查：
1. **程序段重建-扣减白名单**：参考声明行 / subject_definitions / retention_analysis / 声线行由
   **同一组纯函数重建**，与 prompt 逐区**精确比对**——完全一致才豁免角色名检查；被改写 →
   单独报「程序段被改写」且该区**不豁免**（剩余文本继续受检）；
2. `subject_definitions:` 存在；
3. 每个切镜有 `[Shot k]`；
4. 六段字段**按序**出现（H3_FIELDS）；
5. 认领节拍台词逐字进 `<d>[Chinese] …</d>`；
6. **禁角色名只查 LLM 区**：summary / detailed_description / non_diegetic_music / soundscape
   正文（`<d>` 台词区与已豁免程序段除外）——**程序可合法写名，LLM 不得擅自在镜头正文写名**；
7. 续接段（plan 顺序 i>0）summary 含官方续接块 `[reference generation + video continuation]`。
`strict=False`（params.system_prompt 覆盖运行）或 sd25 风格：只查非空。
**旧 journal 体「CONTINUITY FROM / TRANSITION OUT」已退役，不再是门条件。**
分镜提交路径的 mjs `prompt-no-names` 门同步含程序段白名单（`h3NameCheckText`）。

### 3.4 双出口
- h3-prompt.json = **自动喂**（h3video/gateway 经 `prompt_for_shot` 取用）+ **用户可调**
  （API 读/改；`edited` 标记防重拼覆盖）。
- 提示词解析优先级（生成时）：`prompts[i] 显式 > h3-prompt.json（含编辑版）> shot.promptEn/action 兜底`。

---

## 4. H3 两模式定稿（唯一交互口径）

| | 模式 A：直接生成 | 模式 B：续接上段 |
|---|---|---|
| 入参 | chain=False | chain=True（prev_shot 缺省 = 同集前一段，`h3plan.prev_shot_id`） |
| 首帧 | 不需要（`shot.frameFile = None`） | 不需要（锚点 = 上段成片尾 22 帧） |
| 参考 | 场景图 + 人物图 + prompt（RefToVideo） | 同左 + 上段尾 22 帧锚定 |
| 校验 | overLimit → CONFIG | 上段缺成片 → FILE（明确报，不静默降级） |

- **MOSS 首帧不是分镜生成的前置**；`keyframeFile` 仅作已生成首图的展示回显（历史文件保留不删）。
- 一个 Segment = 一次 H3 任务；**一个 Cut ≠ 一个 H3 任务**（切镜在段内用 [Shot k]+时间点表达）。
- 首段没有上段可续接 → 用模式 A。

---

## 5. 引擎注入真相（h3video.h3_workflow_api）

### 5.1 张量顺序（与提示词编号严格同源；Rev.3.1 条件化口径）
`ref2v` 分支（MiniMaxH3ReferenceToVideo）：`tensors = [首帧?] + scene_refs + char_refs` →
`ref_images: {ref_image_0..}`——**Picture 编号 = 现存文件在注入顺序中的位次**：
- **有场景图时**：Picture 1..k = 场景设定图，Picture k+1.. = 人物设定图（主角在前）；
- **场景图缺失时**：人物图**直接占据 Picture 1 起的槽位**（提示词参考声明行与
  subject_definitions 由 slots 驱动同步使用同一编号——不允许无条件的「Picture 1..k 是场景」
  旧口径）；
- 正常路径下 frameFile=None，首帧张量不出现；参考集模式下首帧图让出 frame-0 槽位、降级为
  外观参考。
- 判定：`ref2v = bool(char_refs or scene_refs) or (ref_name and chain_anchor)`。

### 5.2 三种工作流形态
1. **基线首帧锚定**（无参考集、有首帧图）：LoadImage → AddGuide(frame_idx=0)（原样保留）。
2. **链式续接**（prev_tail 张量）：`_read_video_tail(尾 22 帧)` + `_add_guide_noise(蓝本 206 同式，
   seed=0)` → 张量内联 AddGuide(frame_idx=0)；T≥5 锚定 17k+5 合法 clip，T<5 取首帧单帧锚定；
   **程序化直解，工作流不含 VHS_* 节点**（用户定案绕过 VHS 插件）。只有尾帧图时降档单帧 keyframe。
3. **纯文生视频**（无参考无锚点）：CLIPTextEncode + EmptyMiniMaxH3LatentAV 直连（AddGuide 无
   image/audio 会报错——模式 A 允许此形态）。

### 5.3 时长语义（定调②）
`length = align_frame_count(round(seconds×24))`（17k+5 帧格；4s→107 帧）；**链式注入不改变、
不累计、不继承本段时长**；不裁输出帧（官方 26 帧裁剪不采纳，SaveVideo 全量落盘）。
实际成片时长恒 ≥ 请求（4s→4.46s / 15s→15.08s）——**已定稿不裁剪不校正**，拼接按实际文件
时长走（§9）；"15s 上限"仅约束生成请求参数与入口校验。

### 5.4 采样/解码链（蓝本同序）
UNETLoader→H3PowerLoraStack(turbo lora)→SigmaShift→BlockSparseAttention→ModelAttentionBackend；
CLIPLoader→(RefToVideo | TextEncode)→RandomNoise/KSamplerSelect/BasicScheduler/BasicGuider→
SamplerCustomAdvanced→LTXVSeparateAVLatent→VAEDecode(+Audio)→CreateVideo(原生音频内联)→SaveVideo(mp4)。

---

## 6. 链式生成与显存纪律

- **单段 job**（`/api/storyboard/{pid}/h3video/{seg}` → `_job_h3shot`）：TaskRequest(video_generator)
  → Gateway → H3 Adapter；**finally 里 `direct.unload()`**——成功失败都卸载（用户纪律：生成完成即清显存）。
- **链式 job**（`/api/storyboard/{pid}/h3video-chain` → `_job_h3chain`）：
  - shot_ids 强制按 plan 顺序重排；off-plan/重复/超限 → FILE/CONFIG 预检；
  - 第 1 段 chain=False；第 N 段 prev = 第 N-1 段（`videos/<prev>.mp4` 必须存在）；
  - **每段 finally `direct.unload()` + logline**；单段失败即停（后段失去正确锚点），已产出段保留；
  - artifacts 注册进 sessions（追溯）。
- **引擎结果**：file/seconds/frames/seed/elapsed_s/vram_peak_gb 等全量进 result.diagnostics.engine。
- `_patch_v3_output_nodes`：SaveVideo extra_pnginfo 用 **execute classmethod 守卫**（类属性注入在
  低 VRAM 部分卸载路径下会失效——Rev.3.0 GPU 链验收结论）。

---

## 7. 胶水层（glue/）与角色绑定

- **contracts.py**：TaskRequest（prompt/params/seed/context_refs/model_binding）→ TaskResult
  （artifacts/effective_parameters/usage/diagnostics）。
- **hub.py 三级绑定**：params（本次）> project.json > config/model_bindings.yaml > ROLE_DEFAULT_ADAPTER。
  角色：outline/cast/art/script/storyboard/h3_prompt/repair_writer → llm；
  image_generator → moss；video_generator / video_chain_generator → h3。
- **compilers.py**：llm_compiler（导演补充指令分节注入 user 尾部，受保护层只读）、
  moss_image_compiler、h3_prompt_compiler（双通道聚合出口）、vision_compiler（占位）。
- **gateway.py**：validate→compile→execute→snapshot；`_run` 同步桥（有活动 event loop 时丢
  ThreadPoolExecutor——ComfyUI 自举保活 loop 防嵌套 asyncio.run 崩溃）。
- **H3 Adapter 白名单**：seconds/width/height/lowvram/chain/prev_shot/shot；>30.5s 报 issue；
  三种工作流形态/槽位/尾 22 帧全在 Adapter 内部（§13 不重写工作流）。

---

## 8. LLM 与 MOSS 交互要点

- **LLM**：智谱 GLM（Coding Plan）经 gateway.llm_complete → LLMAdapter；429（RATE_LIMIT）
  **立即停止，不重试不降级**；TRUNCATED 提示拆粒度；调用快照落盘（不可变追溯）。
- **MOSS**（moss_adapter）：本机 ComfyUI 引擎直调；snap/step16 吸收在 Adapter；validate/compile/
  execute/normalize_result 四步协议；执行在 `asyncio.to_thread`。
- **demo 模式**：不调 LLM，复用项目已有 JSON——产物缺失报 CONFIG 并指路（不静默造数据）。

---

## 9. 成片 compose（compose.py）

- **时机**：全部段成功后才拼（api 层 concat=True 或 compose_run）；缺段不静默，报告列出。
- **段收集**：`videos/` 下 `ep{NN}-*` 与 `E{NN}-*` 双命名匹配，按文件名排序。
- **拼接**：concat demuxer 优先 `-c copy`（同引擎产物零损耗），失败回落 libx264+aac 重编码；
  **保留 H3 原生声音**（CreateVideo 内联音频随段带入）。
- **时长口径（2026-11-21 用户定稿）**：H3 输出时长由 17k+5 帧格决定（实际恒 ≥ 请求：
  4s→4.46s / 9s→9.42s / 15s→15.08s）；compose 只按**实际文件时长**顺序拼接——
  **不裁剪、不校正**，拼接后总时长与剧本设定时长的差异是被接受的。
  附带收益：不裁剪使 `concat -c copy` 零损耗路径永远有效（裁剪需重编码，二者互斥）。
  仅当未来平台硬限「单文件 ≤15s」时，再启用可选的 `trim_to_requested` 精确裁剪工具
  （当前不做、无代码）。
- 定调①：链式续接只改生成条件；多段是独立 mp4，**拼接永远是生成后的外部 ffmpeg**。

---

## 10. 三个状态维度

| 维度 | 存储 | 内容 |
|---|---|---|
| 生产状态 | submissions/*.json + stage_detail | 五阶段 exists/detail（errors/gate_fail/deterministic/authority/last_ts） |
| 质量状态 | deterministic_check + 门报告 | 逐提交机器门结果（过≠导演满意） |
| 导演审核 | review_state.json | assets{} + nodes{}（段级）：pending/approved/revise；批注另存 review_notes.json |

审片台成片模式：ep01-final.mp4 存在时播放器切全片（GET+Range 探针——media 路由 HEAD→405 的前端适配）。

---

## 11. 错误分类与调度纪律（robust/）

- classify 家族：RATE_LIMIT(429 不重试) / TRUNCATED / DEVICE（CPU torch）→ VRAM → OOM /
  FILE / CONFIG / INTERNAL…（HTTP 状态映射齐）。
- 后端重启：load_snapshot 把滞留 running 任务**改判 INTERRUPTED**（不复跑，诚实呈现）。
- job 流只读：不提供取消（方案 §6.3 unsupported 不假装）；Queue 页明细 = el-table 原生
  expand 列（row-key=jobId，3s 轮询不丢展开态，全部/筛选态与被点行严格对位）。
- PROJECTS_DIR 权威源 = `pipeline.novel.PROJECTS_DIR`，runner 等模块**动态读**（本地快照常量
  会脱离测试 monkeypatch 与运行期改指——已回改）。

---

## 12. UI 对应关系

- **分镜导演台 Arrange**：四页签（剧本|分镜|视频生成|审片成片）；镜头工作台（两模式 radio +
  PromptDiff + 导演指令 director_note）；审片工作台（播放器/章节/批注/转返工预填）。
- **生成工作台 GenerationWorkbench**：直接生成/续接上段两模式；关键帧（可选）次级入口。
- **资料库 Library**：S3 精简卡 + AssetDetailDrawer；frame 一级页签已移除（数据/分支保留）。
- **调度 Queue**：expand 列明细内嵌行展开（Rev.3.0 §十）；依赖分级 G2（rerun/review/info）。

---

## 13. 已废弃口径清单（防误会——出现即视为 bug）

| 旧口径 | 现口径 |
|---|---|
| 每个分镜先出 MOSS 首图再生成视频 | 首帧是可选关键帧；两模式不依赖首帧 |
| `Picture k (from Shot k) aligns with …` per-cut 对齐行 | 参考声明行（有场景图时 Picture 1=场景，场景缺图时人物从 Picture 1 起）；`h3_alignment_line` 已删除 |
| `integrated_multimodal_description:` 三字段 | 官方六段（subject_definitions → … → non_diegetic_music） |
| journal 承接句 `CONTINUITY FROM` / `TRANSITION OUT` | 官方 continuation 块（H3_CONTINUATION，summary 开头） |
| 一个 Cut = 一个独立 H3 任务 | 一个 Segment = 一个 H3 任务，段内 [Shot k] 时间点切镜 |
| 工作流内 VHS 插件 / 工作流内拼接 | 程序化直解（尾 22 帧张量内联）+ 外部 ffmpeg concat |
| 参考张量「人物在前场景在后」 | **场景在前人物在后**（有场景图时 Picture 1=场景锚点；场景缺图时人物从 Picture 1 起） |
| 链式注入改变/累计本段时长 | length 只由本段 seconds 推导（定调②） |
| runner 本地 PROJECTS_DIR 常量 | 动态读 novel.PROJECTS_DIR |
| desc 写「anchor the composition of <Picture 1> first」 | DESC SPEC v2.1 六拍结构（机位→blocking→动作末态→运镜→handoff→对白引入） |
| **LLM 自填 cut.seconds** | **程序按 Σ认领节拍秒数权威重算**（seed 唯一来源；单台词拍保留原值可 <2 或 >5） |
| **Subject 固定引用 Picture 2..（pic=i+2 硬编码）** | **Subject 与 Picture 独立编号体系，seg_subject_slots 单源映射**（场景缺图人物从 Picture 1 起） |
| **未匹配说话人回落 Subject 2** | **unresolved 降级槽 + 门警告**（不绑主角、不 VO 化） |
| **禁角色名检查覆盖整个 prompt** | **字段级白名单**：程序段逐字重建比对后豁免；被改写单独报错；summary/desc/music 等 LLM 区继续全检 |
| **delivery 进分镜链即丢失** | **全链透传**（seed→payload→三元组→desc 英文转译），永不进声线字段 |
| **voice.prompt 按 id 查 cast 卡** | **id→显示名（name_by_id）→cast 显示名键**（键错配已修，声线一致性行真正生效） |
| **mjs h3-structure 查旧对齐行+三字段** | **六段口径 + h3CutSlices desc 区间窗口 + h3NameCheckText**（分镜提交路径同步） |

---

## 14. 2026-11-21 修复记录（旧口径清理 + 缺口闭合）

1. **runner._derive_h3_shots**：subjects 派生 `scene_names[0]` 空集 IndexError → 场景条目恒在
   （无图时 picture=None）；`continuation: i > 1` 未定义变量 → 按段序号 `i_seg`（与重拼口径一致）。
2. **runner assemble**：storyboard 组装/重拼**传 root**——提交台路径的参考声明不再降级为
   “无参考图”（此前只有流水线路径传了 root）。
3. **program_gate**：台词遍历解包 (speaker, text) 元组（原 str(tuple) 永不匹配）；
   续接检查换官方 continuation 块；TRANSITION OUT 检查删除；`del root` 移除（门要读参考集）。
4. **registry.json**：storyboard contract 旧 Picture 对齐句换新口径；h3_prompt system_prompt ①
   重写为 Full-reference 六段口径。
5. **storyboard_fix**：`h3_alignment_line` 死代码删除（常量已不存在，调用即 NameError）。
6. **测试**：test_h3_chain fixture 重写为六段格式（43/43 全绿）；test_submissions/test_fullflow
   的 PROJECTS_DIR patch 改为单一权威源。

**pytest 漏斗现状**：118+ 通过（h3 链 43/43、submissions 除 z_real 全绿）。
遗留 15 个失败均与本次改动无关（已用 git stash 对照 HEAD 验证同类失败在改动前即存在）：
- test_exim 6：导出/导入断言与运行时 payload 漂移（含 1 个 UnicodeDecode 环境问题）
- test_project_isolation 2~4：断言仍锁旧布尔 pipeline-status 形状（audit 富化前的旧期望）；
  jobs_list 为跨用例污染（单跑即过）
- test_qwen_edit 4：`engine.qwen_edit` 模块未实装（TDD 红灯占位）
- test_submissions::test_z_real：需真实 LLM 模式（demo 模式无 outline.json 即报，环境性）

---

## 14.1 Rev.3.1 实施记录（2026-11-21，核心批次 1–6 全部落地）

依据：当年的审计方案轮与 G4-1 定稿核查（历史审计文档已在 2026-11-30 文档整合中删除，可从 git 历史备份取回）。
**测试：test_h3_chain 49/49 全绿（含跨实现集成测试）；全量漏斗 124 通过，15 个历史漂移失败与基线一致。**

| # | 项 | 实现 |
|---|---|---|
| 1 | P0 门白名单 | program_gate 字段级**重建-扣减**：程序段（参考声明行/subject_definitions/retention_analysis/声线行）由同一组纯函数重建并逐区精确比对，一致才豁免；被改写单独报 issue 且不豁免；summary/desc/music 永检 |
| 2 | G4-1 秒数权威化 | **A'+C 规则**：`_normalize_fill` 消费 seed 节拍表重算 cut.seconds=Σ认领节拍（声明值仅草稿）；单台词拍保留原值（0.4s/7.6s 均合法）；多拍切 2–5；runner 组装路径补传 seed（流水线路径原本就传）；mjs cutLen 同语义例外 + 单台词切秒数一致性哨兵 + 亚秒/离带 advisory（不拦截） |
| 3 | G4-2 delivery | seed 输出保留 delivery（实测「尖着嗓子炸毛…」透传）→ fill payload → `_script_beats`/`_cut_dialogues` 三元组 → FILL_CONTRACT/registry 契约（英文转译进表演与引入句，不新增剧本动作）；delivery 永不进声线字段 |
| 4 | voice/speaker 键 | `_attach_speakers(+name_by_id)`：id→显示名查卡（voice.prompt 首次真正可达）；`_speakerIds` 双键；未知 speaker 走 unresolved 降级（不 VO 化） |
| 5 | Subject Slots v2 | `h3plan.seg_subject_slots`：roster=声明人物∪出场说话人；Subject/Picture 双序列解耦（**修复混合降级 pic=i+2 编号错位**——场景缺图时人物从 Picture 1 起）；五处消费方单源驱动 |
| 6 | DESC SPEC v2.1 | FILL_CONTRACT desc 六拍结构（机位→blocking→动作末态→运镜原形一次→handoff→对白引入）+ 动态长度指导；SHOT_SIZE_EN 程序注入 `Medium shot — ` 前缀（cut.size 复活）；sizePhrase 入单元 payload；mjs h3-structure 门升级六段口径（旧对齐行/三字段退役）+ h3CutSlices 窗口更新 + h3NameCheckText 白名单（分镜提交路径） |

**验收①**：60/60 集 Σseed beat.seconds ∈ targetSeconds ±15%（A' 不撞 duration 门，实测全过）。
**验收②**：跨实现集成测试（test_g41_fullflow_long_line_cross_impl）——>5s 单台词切经
Python 权威重算 → 程序拼装 → **真实 mjs validate** 全门通过，两端一致不二次拒绝；
cutStarts = 节拍时间轴（[Shot k] 切点落在节拍边界）。
**边界遗留**：15s 时长口径（已定稿不裁剪）；anchors/lighting 注入、visual_signature、
多样性 advisory = 增强项（方案就绪，独立验收）；真实画面/听感 = D（第 7 组 GPU 对照）。

### 14.2 Rev.3.1 真实生产验收方案（第 7 组，待真实 GPU）

**方法**：相同人物图/场景图/输入剧本，旧版 Prompt 与 Rev.3.1 新版 Prompt 各生成一遍，逐镜对照。
三类固定案例：

| 案例 | 验证重点 |
|---|---|
| A 单人物多镜头动作 | 景别/机位逐切变化、动作末态、视觉接力是否成立 |
| B 双人物对话 | Subject 身份绑定（S1/S2）、delivery 表演改善、voice.prompt 声线一致性、双人物不换脸 |
| C 复杂场景连续动作 + Continuation | 环境锚定（建筑/固定道具不漂移）、镜头切换、段间续接衔接 |

**对照判据（来自用户定稿）**：人物身份/脸部/服装稳定；场景建筑与固定道具不漂移；多 Cut
呈现真实景别与机位差异（非全中景+Push In）；动作有准备-发展-结果而非罗列；handoff 自然
（非模板句式）；delivery 改善表演；voice.prompt 改善声线一致。
**通过标准**：新版在上述判据上不劣于旧版且至少三项可感知改善；任何回归项记录并回溯到
具体契约条款。

### 14.3 增强项（方案就绪，独立验收，不阻塞核心链路）

anchors 注入 Subject 1（绑定 Picture 1 + 防虚构护栏）｜lighting 按剧本状态匹配注入
（191/191 场带状态，实测可打通）｜visual_signature 双人物差异锚点｜镜头多样性 advisory
（mjs recipe 哲学：只提示不设门）。

## 15. 关键文件索引

| 文件 | 职责 |
|---|---|
| pipeline/storyboard_fix.py | 分镜契约（DESC SPEC v2.1）/SHOT_SIZE_EN 注入/权威秒数重算/delivery 透传/slots 化六段拼装与重拼 |
| pipeline/h3plan.py | **seg_subject_slots（Picture/Subject 统一映射 v2）**、seg_ref_plan（参考图收集）、seg_to_shot（两模式 shot dict）、build_plan |
| pipeline/h3video.py | h3_workflow_api（三种形态/条件化张量顺序/时长）、generate_shot（模式 A 放行/卸载）、链式编排 |
| pipeline/h3prompt.py | 程序门（字段级重建-扣减白名单）、双出口、风格链（h3/sd25） |
| pipeline/compose.py | collect_segments / concat_clips（-c copy→重编码）/ compose |
| pipeline/submissions/runner.py | 提交四件套引擎（派生/组装含 seed 权威重算/门/修复/断点；h3_shot 单元含 slots+delivery+sizePhrase+voiceLines） |
| pipeline/submissions/registry.json | 提交声明（rules/contract/gates/style_instructions——v2.1 口径） |
| glue/*（contracts/hub/gateway/compilers/adapters） | 统一模型胶水层 |
| robust/{jobs,errors}.py | job 协议 / 错误分类 / INTERRUPTED 改判 |
| api.py | 91+ 路由（业务端点 + 生成台 + model-hub + notes） |
| SKILLS_ROOT/novel-storyboard.mjs | seed（delivery 透传）/validate（cutLen 例外+advisory/六段 h3-structure/h3NameCheckText 白名单） |
| site/src/pages/{Arrange,Queue,Library}.vue、components/generation/GenerationWorkbench.vue | Rev.3.0 四台 UI |
