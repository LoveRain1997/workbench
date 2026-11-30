# 导演工作台 · 小说转短剧（交互原型 Brief）

## In your words

「MOSS=第一台摄影机，不是摄影机。我拆分出来小说转短剧，是需要场景图和人物图的，你根据拆分出来 json 一张张补齐，动漫」「根据 skill 里面的 html 做好档案，本次导演台需要资料库和编排库。选中对应的情节，筛选出场人物和场景，进入编排，然后循环生成，最后接入 comfyui 里面的 h3 视频模型」

## 定位

小说→短剧的**导演台**。资料库（角色/场景/道具档案卡，shuohao skill 真实 JSON 结构）+ 编排库（选情节→自动筛出场人物/场景→逐张补齐队列→循环生成→回填高亮）。图全部**动漫风**占位（代码绘制，逐角色不同剪影）。MOSS 只是第一台摄影机——原型中生成=模拟按钮，真引擎（进程内直调）已另行就绪。

**数据源**：「妹妹来自日本」真实 JSON 切片（card-*.json / art.json / eps-*.json / staging-blocking.txt / quotes-picked.json），不是编造假数据。

## Look and references

- 沿用 shuohao 报告视觉语言：暗色导航底（#191d21）+ 白卡档案 + badge 标签 + 关系图节点（gdot/gedge 风格）
- 图片位=动漫风代码绘制占位：每角色独立剪影（发色/发型/服装色来自 persona），场景卡=色块透视示意；待生成=虚线框+「待生成」，生成中=进度动画，完成=落位
- 深色导演台基调 *(provisional)*；参考：《妹妹来自日本》五份 HTML 报告（cast-report 关系图谱/char 卡/art-report 场景卡/staging 可拖俯视平面）

## First minute

打开导演台→资料库·角色页：滑过角色卡（凌娜：银发精灵坠凡，动漫立绘占位）→ 场景页：S01 霍家客厅卡（设计意图+anchors+lighting）→ 切「编排库」→ 情节列表（第 1 集：双胞胎进门修罗场，hook 高亮）→ 点选 → 右侧自动筛出该集出场人物 5 人+场景 2 处（徽标高亮）→ 点「进入编排」。

## Core loop

选情节 → 看出场人物/场景/站位 → 补齐队列（该集缺的图逐张列出：角色图→场景图→分镜图，比例逐条来自 JSON）→ 逐张生成（单张点跑 / 自动连跑；每张：指令单预览→生成动画→落位）→ 回填 JSON 高亮 → 下一张 → 该集齐片 → 「H3 出片」按钮亮起。

## Features

- [ ] F1 资料库·角色页：真实 card JSON 渲染（aliases/persona 原文 appearance/personality badge），动漫立绘占位逐角色不同
- [ ] F2 资料库·场景页：art.json scenes 渲染（设计意图 summary/anchors/lighting/image.prompt 指令单/usage 集数）
- [ ] F3 资料库·道具页：props（戏剧功能 summary/scale/anchors）+ 关系图谱页（gdot/gedge）
- [ ] F4 编排库：情节列表（synopsis/hook/suspense）+ 选集自动筛出场人物（characterIds）+场景（sceneIds）
- [ ] F5 补齐队列：该集缺图清单（角色图 2:3 / 场景图 16:9 / 分镜图，比例逐条来自 JSON），显示指令单预览
- [ ] F6 逐张生成模拟：单张点跑 + 自动连跑 + 进度动画 + 完成落位（动漫占位浮现）
- [ ] F7 回填高亮：生成完写回档案卡/情节卡（image 字段闪绿 + 待生成→已补齐）
- [ ] F8 H3 视频出口：齐片集数「出片」按钮→示意页 (thin stand-in)

## Your systems

- 资料库检索：按 importance/出场集筛选 — in the slice
- 编排站位视图：staging-blocking 逐场站位文字+简易平面示意 — thin stand-in
- H3 视频生成 — thin stand-in（出口按钮+示意页）

## Out of scope

- 真引擎调用（后端进程内直调已另行就绪）— grow it
- H3 真视频生成 / 漫画出口 — grow it
- 多项目管理 / 真实回写磁盘 — grow it

## Challenge（验收要点）

补齐队列必须体现「一张张」：队列逐条独立、可单跑可连跑、每张完成即时回填可见——不出现「批量塞给模型」的任何暗示。比例/提示词全部来自 JSON 字段，界面不得出现手填参数框。

## Build order

① 三区布局骨架（资料库/编排库/补齐队列）② 资料库档案卡渲染（真实 JSON+动漫占位剪影）③ 选情节筛选+补齐队列 ④ 逐张生成模拟+回填高亮 ⑤ H3 出口示意
