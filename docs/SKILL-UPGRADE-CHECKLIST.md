# Skill 导演能力逐文件升级清单（2026-11-30 外部评审 → 底盘实测校准）

> 来源：用户对 shuohao-skills 全包的专业评审。每一条都已在底盘实测核对（标注 ✅证实 / ⚠️实测不符）。
> 技能基座：`C:\Users\Administrator\.zcode\skills\shuohao-skills\skills\`；联动同步矩阵见 `PIPELINE-SYNC-RULES.md`。

## 执行进度

- **第三批"完整修复"（2026-11-30 深夜已完成，遗留清零）**：
  - ✅ **frame→frameBrief 全链改名**：writer 全改（skill schema/SKILL.md/渡口样例 32 处），reader 双键 frameBrief??frame（mjs 8 处 + workbench 7 处 py 读入口）；旧项目数据行为级验证正常。schema.md 明确 frameBrief=画面事实 brief、最终英文出图提示词由程序编译（呼应根目录"分镜宫格提示词程序拼装"原则）。
  - ✅ **运镜冲突门落码**：逐 [Shot k] 运动词×静止词并存拦截 + camera 字段与正文双向相反拦截（camera-language.md 规则进 gateReport）。
  - ✅ **渡口样例运镜冲突重建**：14 个冲突段按 camera 字段为准修复、9 个 cameraPosition 运动混用改物理机位、32 处 frame 改名——残留 0。
  - ✅ selftest：storyboard 336 全绿（含新门）+ characters 333 全绿；py_compile 6 文件；后端重启。
  - ⏸ **P2 语义层**（空间连续性/视线匹配/动作可执行性/镜头目的）：按评审定案保留人工复核——已写成 dialogue-coverage/blocking/camera-language 的导演规则与自检清单，不做字符串扫描假装能查。

- **第二批（2026-11-30 深夜已完成，"全部修改"）**：
  - ✅ **h3plan/storyboard_fix 拼装升级（P0-3 workbench 侧）**：Subject 连续重复根源修复（同切多句台词每镜每说话人只锚一次）+ stability 枚举直译进正文 + `_collapse_subject_dups` 防御层（替罪羊 E01-02 实测 4560→4476、重复清零）；mmxpack 导出前兜底坍缩存量数据。
  - ✅ **导演五模块落盘**：scene-geography / blocking / dialogue-coverage / camera-language / editing-grammar（novel-storyboard/references）。
  - ✅ **拉片 skill**：skills/film-shot-analysis（SKILL.md + 六 references：逐镜十维度拆解 → 导演意图 → 镜头配方 recipe；学语法不抄画风）。
  - ✅ **shot-writing 动作分档**（废"一律低缓"）+ **SKILL.md**：detailed_description 每镜承接 lens/cameraPosition/composition/eyeline/focus 英文转译。
  - ✅ **scene-pass 朝代四档** + **prop-pass 四类道具**。
  - ✅ **@ 关联全链路审计**：前端 MentionEditor → 图片流 resolve_at_mentions → 视频流 Subject/Picture → Seedance @图片k → 宫格服务端注入——"@ 永不发给模型"全线一致，refs 上限 16 对齐。
- **明确遗留（下一批，已标注）**：① frame→frameBrief 更名（波及 skill schema + mjs 门 + workbench 五读入口 + 存量数据，需独立迁移任务）② 运镜冲突代码门（规则已入 camera-language.md，实现待做）③ 渡口-storyboard.json 运镜冲突样例重建 ④ 语义级质量门（空间连续性/视线匹配等，评审 P2）。

- **第一批 P0（2026-11-30 晚已完成）**：
  - ✅ **P0-0 H3 图片映射冲突**（评审补充发现，✅证实）：`exportPack` 旧映射「Picture 1 = f1.png 首帧」与 h3Prompt「Picture 1 = scene design sheet」直接冲突。已重写为 **Rev.3.2 双用途契约**：设定图（场景→人物→道具）拷为 `ref-<n>.png` 作为身份参考在前，分镜图 f1..fN 作为构图锚点殿后，导出程序按实际上传清单追加「Storyboard anchors」声明块逐 [Shot k] 对位；manifest 新增 `references`（设定图入包+缺图标注）。涉及 `novel-storyboard.mjs` exportPack + CLI 输出 + `h3-prompt.md` + `frame.md` + selftest（336 项全绿）。
  - ✅ **P0-1 角色三视图**（✅证实）：`sheet.md` 全量替换（16:9 三等宽全身：正面/严格 90° 侧面/背面，A-Pose 空手，无半身无细节条）；`profile-pass.md` 第 6 条、`schema.md`（sheet 字段+版面节）、`SKILL.md` 描述同步；渡口样例四角色 `image.prompt/sheet/promptLocal` 程序化重建（剥皮箱/竹篙/扁担/口袋等手持道具 + 剥构图/灯光/景深/调色尾巴 + sheet 换新模板）；`渡口-cast.md` 重渲染（旧版残留 0）；质量门+selftest 重写（333 项全绿）；**workbench `CHAR_SHEET_TEMPLATE_DEFAULT` 同步**（补 hands-empty / PROPORTIONS / ground line）并重启后端。
  - ✅ **P0 Subject 连续重复门**（新发现 bug，✅证实）：替罪羊 E01-02 实证 `<Subject 2>×5` 连续重复 → `novel-storyboard.mjs` validate 新增拦截。
  - ✅ **语言契约 + style.anchor 澄清**：`AGENTS.md` 追加按消费模型定义的语言契约表（H3-Image 英文 / H3 Video 英文+台词原文 / Seedance 中文 / promptLang 独立）；三个 `h3-prompt-writing.md` 标明 style.anchor 由调用方提供（本仓库不存储）。
- **已先行完成（本次会话早前）**：gridplan panel 导演字段（coverage/blocking/camera）+ 出图模板 §2 调度强制模块 + 宫格 Prompt 编辑器富文本化——覆盖 P1-3/P1-4 的**图片侧**；视频侧 h3plan 拼装升级仍待做。

---

## P0-1 角色三视图规范冲突（✅证实）

评审属实：`novel-characters/references/sheet.md` 当前规定「左 34% 半身像 + 右三视图 + 底部细节条」拼板，与用户定案标准（16:9 三等宽全身、正面/严格侧面/背面、A-Pose、无半身无细节条）完全冲突。样例里还有 A-Pose 与持皮箱并存的自相矛盾（渡口-cast.json 实测含"皮箱"✅）。

| 文件 | 改动 |
|---|---|
| `novel-characters/references/sheet.md` | **整体替换**版面规范：一张 16:9 横画布一次生成、三等宽竖分区（左正面/中严格侧面/右背面）、全身不裁脚、中性 A-Pose 双手完整可见、三视图身份/服装/比例/色彩完全一致、纯白平光；禁半身像/细节条/道具展示格/为填版面缩小人物。**身份与状态分离**：三视图只管身份+常态服装；持物/战斗/受伤/换装=独立剧情资产 |
| `novel-characters/references/schema.md` | `image.sheet` 描述契约同步（去掉 bust/detail-strip 字段语义，新增 a_pose / full_body / strict_profile 检查点） |
| `novel-characters/examples/渡口-cast.json` | 样例同步：image.prompt/sheet 去景别·光向·景深词；删"手提皮箱"与 A-Pose 的冲突（皮箱移到状态资产） |
| `scripts/novel-characters.mjs` + `selftest.mjs` | 质量门改版：禁 bust/细节条词、必须含 strict profile 与 A-Pose 断言；selftest 用例更新 |
| **workbench 联动** | `backend/pipeline/imgqueue.py` 的 `CHAR_SHEET_TEMPLATE_DEFAULT`（本地角色出图模板）+ `projects/_overrides/char-image-template.txt` 同步为新版式；`_FRAMING_RE` 读出口保留 |

## P0-2 Picture/Subject 参考职责（✅证实）

评审属实：`novel-storyboard/references/h3-prompt.md` 把 Picture 1 恒定为场景、2+ 恒定为人物并禁正文 `<Picture N>`；而官方 Full-reference 区分两种用途——**身份参考**（Subject 定义，说明来自哪张图）与**镜头图片锚点**（Picture 本身代表某镜头/首帧/构图参考）。宫格图/分镜图作为切点锚点接入时两者冲突。

| 文件 | 改动 |
|---|---|
| `novel-storyboard/references/h3-prompt.md` | 固定映射 → **按用途分配**：身份参考走 subject_definitions（说明来源 Picture）；构图/首帧锚点才用 `<Picture N>` 并声明对应镜头；两类可并存，编号按官方注入顺序 |
| `novel-storyboard/references/frame.md` | 与 h3-prompt.md 的冲突统一：分镜（宫格）图作为切点锚点的绑定方式写死（哪张图锚哪些切、怎么在正文引用） |
| `scripts/novel-storyboard.mjs` + `selftest.mjs` | 质量门：正文 `<Picture N>` 从"一律禁止"改为"仅锚点用法放行+必须带镜头声明"；新增锚点-镜头绑定校验 |
| **workbench 联动** | `services/h3_shared/profile.py` 声明块措辞分两类职责（身份 sheet vs 构图锚点）；视频 Ref2VA 参考链（场景→人物→风格）评估宫格图锚点槽位接入 |

## P0-3 导演信息没有进入 H3 视频提示词（✅证实 + 发现新 bug）

评审属实且在 workbench 侧同样成立：schema 每切必填的 `lens/cameraPosition/composition/eyeline/focus/stability` 与段级 `blocking`，**实测全部没有进入最终 h3Prompt**（替罪羊 E01-02 detailed_description 只有 "Medium shot + tracking shot" 泛词；六个字段 0 命中）。分镜数据有摄影机信息 ≠ H3 拿到了。

**额外发现（评审没有的 bug）**：detailed_description 出现 `<Subject 2> <Subject 2> <Subject 2> <Subject 2> <Subject 2>` 五连重复（`backend/pipeline/h3plan.py` 拼装缺陷）。

| 文件 | 改动 |
|---|---|
| `backend/pipeline/h3plan.py` | ① detailed_description 拼装升级：每镜强制携带 人物空间位置/机位方向/视线/运镜起止状态（源=cut 六字段+段 blocking）；② 修 `<Subject N>` 连续重复 bug；③ 六字段与 blocking 进不了正文时的诚实降级标注 |
| `novel-storyboard/references/h3-prompt.md` | detailed_description 生成规则同步（官方 Full-reference 七要素逐镜落位） |
| `novel-storyboard/references/seedance-prompt.md` | 拼装器保留（已逐项输出），标注两协议共用同一导演数据源 |
| 质量门（`novel-storyboard.mjs` + workbench h3 校验） | 新断言：lens/cameraPosition/composition/eyeline 的内容必须能在 detailed_description 中检索到（同源词校验），否则判不合格 |

## P1-4 场景空间地图 + 逐镜人物调度（评审成立）

| 文件 | 改动 |
|---|---|
| `novel-staging/references/read-pass.md`（或新增 `scene-geography.md`） | 场景空间地图：地标位置关系、进出通道、前/中/后景分区、机位可行区、**轴线与 180 度规则**（后续镜头屏幕左右关系的锚） |
| `novel-storyboard/references/schema.md` | `blocking` 从段级单条开场站位 → 逐镜"起状态→路径→止状态+视线落点"；新增 `coverage`（master/two_shot/OTS/clean_single/reaction/insert/POV/eyeline_match/match_on_action/reveal）——**与今天 gridplan 已落地的 coverage/blocking/camera 字段对齐命名**，宫格规划可直接复用分镜层导演数据 |
| `novel-storyboard/references/storyboard-pass.md` | 调度质量门：相邻镜人物位置/朝向连续性校验（不能门口→凭空窗边） |

## P1-5 动作戏分档（✅证实一刀切规则）

| 文件 | 改动 |
|---|---|
| `novel-storyboard/references/shot-writing.md` | "优先低缓连续小动作"→ 按戏剧类型分档：文戏维持现有保守档；动作/追逐/修仙对抗启用动作戏模式（蓄势-发力方向-路径-命中/闪避-冲击反应-特效空间对应-摄影机同步） |

## P1-6 拉片方法论（新增）

| 文件 | 改动 |
|---|---|
| `novel-storyboard/references/film-analysis.md`（新增） | 逐镜拆解十维度（时间/景别/机位/构图/运镜起止/表演/调度/剪辑/声音/镜头目的）→ 组合归纳导演意图 → 迁移规则（学语法不抄画面）。对应评审"凡人拉片"方向 |

## P1-7 样例与规则一致性（部分⚠️）

- 渡口-cast.json 含景别/光向/皮箱冲突 ✅ → 随 P0-1 一起改。
- "scene image.tags 默认含 cinematic" ⚠️**实测不符**：渡口-art.json 全文 0 处 cinematic、tags 也无——此条需再核 `profile-pass.md` 是否有该默认值，核实前不改。
- 无字声明（无文字时声明 no text）样例未统一落实 ✅ → 三个 examples 统一补声明。

## 执行顺序建议

1. **P0-3 h3plan.py**（含 Subject 重复 bug）——workbench 侧立即可修，直接影响当前项目的视频提示词质量；
2. **P0-1 三视图**（sheet.md 全替换 + workbench CHAR_SHEET_TEMPLATE 联动）；
3. **P0-2 参考职责**（h3-prompt.md + frame.md + 质量门）；
4. P1-4 → P1-5 → P1-6 → P1-7；
5. 每步完成后过联动矩阵：exim 导出包 + selftest 333 项 + workbench 读入口（imgqueue/h3plan/gridplan）三处同步。
