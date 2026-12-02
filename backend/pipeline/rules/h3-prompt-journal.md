# H3 提示词 · 分段续接与按需生成方法论（内化版）

> 来源：h3-prompt-journal（27 篇案例日记 + 方法论长文，本地 clone
> `D:\Users\Administrator\Downloads\h3-prompt-journal`）+ h3-commercial-short-drama SKILL.md
> （`D:\Users\Administrator\Downloads\SKILL.md` §10/§12）+ 官方长视频工作流示例提示词
> （TRANSITION OUT / CONTINUITY BRIDGE 段）。内化成本仓文档，零外部依赖。
> H3 语法与字段（对齐指令/三字段/<d> 标记/运镜词表）见 skill 原文 `h3-prompt.md` 与
> `shot-writing.md`——本文只讲**分镜结构之上**的部分：每镜一份完整提示词怎么写、
> 续接段怎么承接上一镜。

## 0. 每镜自包含（SKILL.md §12.1）

每镜的 prompt 必须完整、自包含、可单独复制：身份锁/环境锁/声音规则/时长逐镜重写。
**不写「同上/沿用上一镜」这类会让单独复制失效的引用**；也不用需要外部文档才能理解的
内部代号。模型一次生成只看得见这一条提示词。

## 1. 续接段三件套（h3-prompt-journal 固化句式，缺一不可）

上一镜存在时（任务的 `prevSegment` 非空），本镜 prompt 加两句锚定：

1. **段首承接句**（正文最前）：`CONTINUITY FROM THE PRECEDING SEGMENT: …`
   ——声明从上一镜结束的**哪个具体状态**进入：续着上一镜的视线/动作进行中/机位侧进入，
   不重新安排人物左右位置、不重置回参考图静态姿势。
   （journal 例句："Continue on S2's final eyeline from Segment 01. He is already beside
   the same column in the same relaxed three-quarter stance…"）
2. **段尾交接句**（正文最后）：`TRANSITION OUT: …`
   ——写结束瞬间的**最终身体状态**（朝向/重心/进行中的动作/手部位置），并明令
   下一段必须从这个动作进行中开始、不重置、不加黑帧/字幕卡。
   （官方示例："…handing the same descending hand path to SEG09's hand-back eye reveal."）
3. **局部视觉接力**（跨镜剪辑法）：上一镜结尾动作的**末端实物** = 下一镜开场特写的主体，
   点名到具体肢体与高度（「斜上方头部高度的过帧袖子」），不写抽象的「延续动量」；
   相邻两镜的主动力源互不重复。

## 2. 六状态承接表（SKILL.md §10，续接句里至少覆盖前三项）

| 状态 | 必须交代 |
|---|---|
| Character State | 人物位置、朝向、姿态、表情、手部状态 |
| Knowledge State | 每个角色此刻知道什么、相信什么（不许「忘记」上一镜刚获得的信息） |
| Prop State | 道具由谁持有、在哪、是否已改变状态（已放下/交出/损坏的不许无故复原） |
| Scene State | 场景、时间、光线、天气是否变化 |
| Camera State | 上一镜结束时的观察侧、屏幕方向和构图关系 |
| Emotional State | 结束情绪 = 下一镜的情绪起点 |

下一段开始时：继承上一镜结束状态；不重复已经完成的动作。

## 3. 动作链与描述密度

- 动作有因果：触发（听到/看到/意识到）→ 意图 → 可见动作 → 结果 → 后续状态。
- 动作链六段：Preparation → Initiation → Main Action → Accent → Recovery → Next Action；
  一切一个运镜，动作要在这几秒内做得完。
- 密度三档：常识动作一句话；剧情动作写触发与结果；高风险交互（接触/负重/平衡）写接触点与重心。
- 运镜禁裸术语禁度数：类型+幅度+速度写成自然动作句
  （"the camera pushes in slowly toward…"）。

## 4. 台词与声音（引用 skill 原文，此处只列硬线）

- 台词逐字进 `<d>[Chinese] …</d>`（一个标点不动）；说话人用通用身份英文引导句
  （an old ferryman…, says:），名字只许出现在台词里。
- 画外音固定句式 `says in an off-screen voiceover … while their lips remain completely closed`。
- `overall_soundscape` 1-4 句英文，不复述台词；`non_diegetic_music` 1-3 句或 N/A。
- 不新增剧本没有的人物/道具/动作/可见文字；不写画风句（画风由调用方统一附加）。

## 5. 参考图引用（<Picture N> 对位）

- Picture 编号 = 参考图挂载槽位序号（人物参考在前、场景在后，首帧/分镜图是 Picture 1）；
  标签一经分配全镜保持同义。
- 图只用于锁定身份与世界（"preserve the exact existing identity and outfit from Picture 1"
  比文字重述外貌更稳）；**少重述图里已有信息**——文字重复描述外观会让模型把文字当新设计任务。
- 每个切点行（[Shot k≥2]）引用对应 `<Picture k>` 锚定构图；正文不发明槽位里不存在的图。

## 官方 H3 契约硬规则补缺（2026-12-01，与 skill 基座 h3-prompt.md 同步）

优先级：用户硬约束 > 用户意图与可观测素材事实 > 官方 H3 契约 > 创作预设 > 参考模板。

- `(S1)` 只按首次真实发声顺序编号、跨镜稳定；群声 `(S1,S2)`；**retention_analysis 禁写 (Sx)**。
- 跨切对白 `<scenetrans>` 双侧标注；`<cutoff>` 仅结尾故意截断（本仓默认不生成，QA 见末镜前误用即报错）。
- `<Subject N>`=真正复用的可见内容；`<Picture N>` 仅当图本身是帧/构图锚；`<Video N>` 只表达整片关系；`<Audio N>` 与 Video 独立编号。
- retention 四标记：fully_preserved / partially_preserved / attribute_transfer / weak_reference；新动作/背景不是部分保留证据。
- 台词/歌词/品牌/UI/可见文字逐字保留；时间线与时长一致；参考标签跨段一致；抽象赞美词让位具体细节。

程序侧：`pipeline/h3_prompt_qa.py` 把可判定项做了确定性门（错误级进 `h3prompt.program_gate`，建议级进 `prompt_enhance` 的 QA 回环）。
