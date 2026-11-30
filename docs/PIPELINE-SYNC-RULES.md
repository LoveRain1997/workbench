# 流水线改动联动规则与教训（2026-11-30 定稿）

> 来源：饭点项目连续迭代中用户逐条纠正的教训。每条 = 踩过的坑 → 固化的规则。
> **改任何一环之前先过一遍「联动同步矩阵」——漏一边就是用户下次要骂的地方。**

## 一、联动同步矩阵（改了左边，右边必须跟着动）

| 改了什么 | 必须同步 | 不同步的后果（实际踩过） |
|---|---|---|
| **LLM 流水线概念/分析要求**（模板、铁律、规划逻辑、契约字段） | **导出 skill 包**（exim：bundle 字段、pending 清单、物料引用收集、导入回填链） | 导出包缺新概念/缺铁律，外部生成无从下手（宫格模板教训） |
| 引擎级修复（bootstrap/显存/内核接线） | **另一媒体服务**（生图↔视频同 vendor 同 runtime）+ **comfy-workflow-exe skill 基座** | 修了生图视频照旧慢；打包 exe 复现全部问题 |
| CF vendor 升级 | **两服务 bootstrap 接线** + `vendor-bridge-manifest --refresh` + 守卫测试 | 静默退化 6 倍耗时（185s vs 34s） |
| 契约字段/概念退役（如 keyframe→grid） | **全站清理**：imgqueue/api/audit/前端 store+页面文案/pending/导出包/测试 | 残根变成 404、空引用、假状态标签 |
| 后端 api.py/pipeline | **重启后端**（确认无任务在跑） | 改动"没生效" |
| 前端 .vue/.js | **npm run build** + 用户刷新 | 改动"没生效" |
| 媒体服务 plan/graph | **杀掉媒体服务进程**（plan 启动时缓存，supervisor 按需拉起） | 新配置静默不用 |
| UI 上出现的新状态/警告 | **悬浮说明用人话**（说清"这是什么+要干什么"） | 用户："不要给些莫名其妙的描述" |
| **导演包契约**（pack.json / group.json / Picture 槽位 / 媒体路径） | **插件 `director/pack.py` 导入端**（`minimax-h3-director-pack` v1、ASCII 路径、refs 结构）；改前端导出入口时同步 `ExportCenter.vue` 文案 | 插件"导入导演包"失败或槽位错位 |
| **导出入口**（导演包 / AI 资料包 / 物料包三者） | **显式区分用途**（「导出中心」组件每项写明去处与格式后缀），不许再藏进「更多工具」下拉 | 用户："和 skill 的 zip 导出做出区分，藏得太深了" |

## 二、设计定案（用户拍板，不许回退）

1. **开发阶段不留旧格式兼容**——概念替换就删干净（"没有旧格式的说法"）。残根不是兼容是债。
2. **画风唯一生成通道 = 文本**（style.anchor）；锚点图永不进 refs，只作蒸馏输入。图像 conditioning 内容风格不可分，声明约束挡不住污染。
3. **重生成必须版本化**：同名覆盖 + URL 不变 + 浏览器缓存 = 永远看到老图。凡目标位已有图 → `_v{n}` 递增 + history append。
4. **关键帧退役 → 自适应分镜宫格**：LLM 先做导演决策（panel 计划 = 导演权威），图片模型只负责视觉化；三道质量门（覆盖率/差异度/连续性）程序把守，不过带反馈重试一次再程序兜底（诚实标 source）。
5. **只有一张图也要可删**：删当前版本 → 指针回落 history 最新一条；删空 → 清指针回「未生成」态。
6. **UI 信息在控件本身呈现**（选择器选项直接显示实际输出尺寸），不靠旁注文案重复。
7. **导出中心三包必须显式区分**（2026-11-30 用户定案）：导演包 `*.mmxpack.zip` = 给本机 ComfyUI H3 Director 插件直接出片；AI 资料包 `skillpack.zip` = 给外部 agent 跑五阶段拿回结果包；物料包 `bundle.zip` = 外部生成产物回填。三种都是 zip，界面每项写清用处 + 后缀，入口放页面顶部不藏下拉。
8. **导演包格式契约**（`backend/pipeline/mmxpack.py` ↔ 插件 `director/pack.py`，实测 33 段导入通过）：`format=minimax-h3-director-pack` v1、`taskType=r2v`；zip 全 ASCII 路径；`pack.json` + `shared_params/` + `asset_groups/NN/group.json`（refs 的 `imageFile` 用 `asset_groups/NN/PictureN.ext`，`index` 从 0 起）；不写 `timeline.json`（插件从 group 无损组装）。**`pack.json.widgets.task_type` 必须留空**——插件 combo 合法值是「键 — 标签」格式（`r2v — 参考主体生视频(Reference to Video)`），填裸键会被导入端直接采用（跳过 `_task_combo` 转换）→ ComfyUI combo 校验失败 → `invalid prompt / prompt_outputs_failed_validation`（2026-11-30 实测踩坑）。插件路径：`E:/comfycache/ComfyUI/ComfyUI/custom_nodes/ComfyUI_MiniMaxH3_Director`（GitHub: AIMixer/ComfyUI_MiniMaxH3_Director）。

## 三、工程红线（每条都真实翻过车）

1. **批量替换 assert 唯一锚点**；`return payload` 类通用尾句严禁当锚点。
2. **grep 排残留必须全词边界**（`scriptSceneId` 是 `scriptSceneIdx` 的子串——漏改直接白屏）。
3. **改执行链路必须行为级验证**：拿真实项目数据跑一遍函数，py_compile/ast 不算数。
4. **重启纪律**：重启前必须查 running/pending=0；**检查到有任务在跑就绝不能重启**（03:02 踩过：明知 running:1 还是重启了，用户任务被打断）。job 打断标记是"统一改判"，不会复跑。
5. **有任务的承诺要兑现**：失败卡写"断点续跑会自动跳过"就必须实现（批量续跑：60 分钟内被中断/停止的同项目批量，已完成对象自动跳过）。
6. **先埋点再猜测**：引擎性能问题先上 node-timing 计时；同 prompt 换 seed 对照实验一锤定音；"原生 CF 能跑快，headless 必能跑快——差异只在初始化接线"。
7. **并发写契约要串行化**（backfill 加锁）——两个 job 线程交错回填会用旧快照覆盖 file 指针（凌依 file=v1/hist=[v1,v2] 丢失更新）。
8. **验证工具**：页面级问题用 Playwright 抓 console error 定位（miniconda 版 python 匹配 chromium-1243）；别靠猜。

## 四、问题排查第一问（用户报"不对"时的固定动作）

1. 先查**进程/端口活着没、用户看的是哪个端口**（9100 = api 托管的构建产物，vite 9200 已废弃）
2. 改动**生效了吗**（后端重启了吗 / 前端构建了吗 / 媒体服务 plan 缓存了吗）
3. 是不是**假警报**（本会话实例：「重复拍摄」= 场次分组键用错 sceneId（美术场景可合法复用），假阳性——先验证数据再修 UI）
4. 数据到底写没写进去（磁盘契约 mtime + history 链 vs 页面显示）

## 五、执行后端双模式（2026-11-30「CF API 交互模式」联动矩阵）

| 改动点 | 必须同步 |
|---|---|
| `engine/graph_plan*.json` 节点/绑定 | `h3_shared/comfy_submit.py` 无需改（纯转换），但 **`plan_export.py` 导出与自检**会随 plan 变化——改输出节点（save_prefix 绑定）后跑一遍导出验证 |
| engine `inference.py` 的 generate() 编译段（set_value/bindings/refs 接驳） | **两个引擎都要**（image/video 对称）；外部分支与本地分支共用同一编译产物——改编译语义两边自动生效，禁止在外部分支里二次加工 |
| 模型/LoRA 设置回写 plan JSON（model_settings.py） | 导出的工作流图直接反映 plan 当前值——改回写逻辑后重测 `scripts/test_comfyapi_mode.py`（mock E2E，8s，无 GPU） |
| 新增节点类（vendor/comfy_extras） | 设置页自检只认 plan 里的类清单；外部 CF 缺类会在 `/prompt` 校验报 node_errors——错误已原样透出到 MEDIA_EXEC_FAILED |
| `media_services.yaml` / 引擎模式 | `config/engine-mode.yaml`（用户设置）覆盖 spawn env；改 supervisor 启动参数要检查 comfyapi 模式下 env 注入仍在 |

**红线**：`git add -A` 前必查 `.gitignore` 覆盖——`models/` 是指向本机模型仓的 junction，git 会穿透扫描几十 GB（2026-11-30 实挂 25 分钟）；后台长 git 任务超时自动挂起时先 `ls .git/index.lock` 再动手。
