<template>
  <div class="arr-page">
    <!-- ================= Rev.3.0 顶部分区：标题区 / 进度行 / 四页签+工具行（不再全部堆一行） ================= -->
    <div class="dc-head">
      <!-- 标题区：H1 + 项目上下文副行 -->
      <div class="dc-title-zone">
        <h1 class="dc-title">分镜导演台</h1>
        <span class="foot-spacer"></span>
        <!-- 项目已保存徽标：无未保存编辑常显绿；检查器有未保存编辑变黄 -->
        <span class="dc-save-badge" :class="unsavedEdits ? 'dirty' : 'clean'">
          <span class="dc-save-dot"></span>{{ unsavedEdits ? '有未保存编辑' : '项目已保存' }}
        </span>
      </div>
      <div class="dc-subline">
        <template v-if="currentName">{{ currentName }}</template>
        <template v-else>加载中…</template>
        <template v-if="currentEp != null"> / EP{{ String(currentEp).padStart(2, '0') }}</template>
        <template v-if="headAspect"> / {{ headAspect }}</template>
        <template v-if="headMinutes"> / {{ headMinutes }} 分钟</template>
      </div>
      <!-- 进度行：context.progress 五段（绿=完成 黄=需复核 蓝=进行中 红=失败 灰=未开始） -->
      <div class="dc-progress-row">
        <template v-if="progressChips.length">
          <template v-for="(chip, i) in progressChips" :key="chip.key">
            <span v-if="i" class="dc-prog-sep">·</span>
            <span class="dc-prog-chip" :class="'p-' + chip.cls">{{ chip.label }}</span>
          </template>
        </template>
        <span v-else class="dim-note">工作流进度需要后端上下文（{{ library.demo ? '当前为内置演示数据' : '端点未就绪' }}）</span>
        <span class="dim-note inline-note">资产图到资料库生成</span>
      </div>
      <!-- 四页签 + 次级工具行（规则/物料包收进「更多工具」，不再占主行） -->
      <div class="dc-tabs-row">
        <el-radio-group v-model="viewMode" class="dc-tabs">
          <el-radio-button value="script">剧本</el-radio-button>
          <el-radio-button value="bench">分镜</el-radio-button>
          <el-radio-button value="review">审片成片</el-radio-button>
        </el-radio-group>
        <span class="foot-spacer"></span>
        <el-select :model-value="store.pid" size="small" class="proj-pick"
                   placeholder="切换项目" @change="switchProject">
          <el-option v-for="p in store.list" :key="p" :value="p" :label="p" />
        </el-select>
        <!-- 导出中心（2026-11-30 重设计）：导演包/物料包显眼入口，用途与 skill 资料包明确区分 -->
        <ExportCenter v-if="store.pid" mode="arrange" :pid="store.pid" :disabled="library.phase !== 'ready'"
                      @import-bundle="openImport" />
        <el-dropdown trigger="click" @command="onToolCommand" class="dc-tools">
          <el-button :icon="MoreFilled">更多工具</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="spec"><el-icon><MagicStick /></el-icon>提示词与规则</el-dropdown-item>
              <el-dropdown-item command="library" :disabled="!store.pid"><el-icon><FolderOpened /></el-icon>前往资料库</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <!-- 后端不可达 + 内置演示项目：诚实横幅（明示演示数据，可重试） -->
    <el-alert v-if="library.phase === 'ready' && library.demo" type="warning" :closable="false" class="demo-banner">
      <template #title>
        <span class="demo-banner-title">
          无法连接服务——正在展示《{{ library.project.name }}》内置演示数据。
          <el-button size="small" type="warning" plain style="margin-left: 10px" @click="reloadCurrent">重试</el-button>
        </span>
        <span class="demo-banner-hint">启动后端：双击项目根目录 run_backend.bat（或命令行 python backend/api.py），成功后点重试即可加载真实档案。</span>
      </template>
    </el-alert>

    <!-- 加载中：骨架屏 -->
    <div v-if="library.phase === 'loading'" class="arr-skeleton">
      <el-skeleton animated :rows="4" />
      <el-skeleton animated :rows="3" style="margin-top: 18px" />
    </div>

    <!-- 加载失败：原因 + 重试（永不渲染成空数据） -->
    <div v-else-if="library.phase === 'error'" class="err-panel">
      <div class="err-title">{{ library.error.title }}</div>
      <div class="err-hint">{{ library.error.hint }}</div>
      <div v-if="library.error.detail" class="err-detail">{{ library.error.detail }}</div>
      <el-button type="warning" @click="reloadCurrent">重试</el-button>
    </div>

    <template v-else>
      <!-- 情节卡未就绪：诚实空态（发生了什么 + 为什么 + 下一步） -->
      <WbEmpty v-if="!episodesAll.length" class="arr-empty"
               title="情节卡还没有就绪——分镜导演台以情节卡驱动"
               :hint="library.demo
                 ? '内置演示数据只有角色/场景样本，没有情节卡与分镜。启动后端加载真实项目后，这里会列出 outline.json 的每一集（梗概/钩子/出场人物）。'
                 : '选集列表的数据源是 outline.json 的 episodes（每集梗概/钩子/出场人物/场景）。先去流水线完成「大纲」阶段生成 outline.json，这里就会列出每一集。'"
               :action-text="library.demo ? '启动后端后重试' : '去流水线生成大纲'"
               :tone="library.demo ? 'warn' : 'neutral'"
               @action="library.demo ? reloadCurrent() : goPipeline()" />

      <!-- ============ Rev.3.0 三栏：左=纯导航树 ｜ 中央=页签主画布 ｜ 右=检查器（分镜页签内置） ============ -->
      <div class="dc-body" v-else>
        <!-- ===== 左栏：集列表（一行一集，展开概要）→ 场次列表 → 本集资产与调度（折叠） ===== -->
        <aside class="dc-left">
          <div class="col-title wb-heading">剧集导航 · {{ episodesAll.length }} 集</div>
          <div class="ep-nav">
            <div v-for="row in epNavRows" :key="row.ep" class="ep-nav-item"
                 :class="{ active: currentEp === row.ep }">
              <div role="button" tabindex="0" class="ep-nav-row"
                   :title="row.hasDetail ? ('第 ' + row.ep + ' 集 · 点击' + (epExpand[row.ep] ? '收起' : '展开') + '情节详情') : ('第 ' + row.ep + ' 集 → 选为当前集')"
                   @click="epRowClick(row)" @keydown.enter="epRowClick(row)">
                <span class="ep-nav-no wb-heading">EP{{ String(row.ep).padStart(2, '0') }}</span>
                <span class="ep-nav-meta">
                  参考图 <b :class="{ done: row.framesDone && row.framesDone === row.framesTotal }">{{ row.framesDone }}/{{ row.framesTotal }}</b>
                  · {{ row.segments }} 段 · {{ row.seconds }}s
                </span>
              </div>
              <!-- 展开区：情节卡详情（钩子/悬念/梗概），不再是平行整卡 -->
              <div v-if="epExpand[row.ep] && row.hasDetail" class="ep-nav-detail">
                <div v-if="row.hook" class="epd-line"><b>钩子</b>{{ row.hook }}</div>
                <div v-if="row.suspense" class="epd-line"><b>悬念</b>{{ row.suspense }}</div>
                <div v-if="row.synopsis" class="epd-line"><b>梗概</b>{{ row.synopsis }}</div>
              </div>
            </div>
          </div>

          <!-- 场次列表：点击过滤中央画布到该场次 -->
          <div class="col-title wb-heading" style="margin-top: 14px">场次 · {{ currentEp != null ? 'EP' + String(currentEp).padStart(2, '0') : '—' }}</div>
          <div class="scene-nav2" v-if="benchSceneGroups.length">
            <button type="button" class="sc2-row" :class="{ on: !sceneFilter }" @click="sceneFilter = ''">
              <span class="sc2-name">全部场次</span>
              <span class="sc2-meta">{{ benchCards.length }} 段 · {{ benchTotalSecs }}s</span>
            </button>
            <button v-for="grp in benchSceneGroups" :key="grp.key" type="button" class="sc2-row"
                    :class="{ on: sceneFilter === grp.key }"
                    :title="'过滤画布到 ' + (grp.sceneId ? sceneName(grp.sceneId) : '未分场') + ' 并滚动定位'"
                    @click="pickScene(grp)">
              <span class="sc2-id wb-heading">{{ grp.sceneId || '未分场' }}</span>
              <span class="sc2-name">{{ grp.sceneId ? sceneName(grp.sceneId) : '段未关联场次' }}</span>
              <span class="sc2-meta">{{ grp.cards.length }} 段 · {{ grp.secs }}s</span>
            </button>
            <div class="dim-note sc2-note" v-if="sceneFilter">已过滤：只显示所选场次——点「全部场次」恢复</div>
          </div>
          <div v-else class="dim-note sc2-note">本集还没有场次（先在流水线完成该集「分镜」阶段）</div>

          <!-- 本集资产与调度：出场人物 / 场景 / crowdPlan 折叠为紧凑块 -->
          <el-collapse v-if="currentEpData" v-model="assetOpen" class="asset-collapse">
            <el-collapse-item name="asset" title="本集资产与调度">
              <template v-if="currentEpData.characterIds && currentEpData.characterIds.length">
                <div class="ce-label">出场人物 · {{ currentEpData.characterIds.length }}（点 chip 去资料库查看/出图）</div>
                <div class="chip-row">
                  <button v-for="cid in currentEpData.characterIds" :key="cid" type="button" class="ref-chip"
                          :class="refDone('character', cid) ? 'is-done' : 'is-todo'"
                          :title="charName(cid) + '（' + (refDone('character', cid) ? '已出图' : '待出图') + '）→ 去资料库'"
                          @click="goCard(cid)">
                    <span class="ref-dot"></span>{{ charName(cid) }}
                  </button>
                </div>
              </template>
              <template v-if="currentEpData.sceneIds && currentEpData.sceneIds.length">
                <div class="ce-label" style="margin-top: 8px">场景 · {{ currentEpData.sceneIds.length }}</div>
                <div class="chip-row">
                  <button v-for="sid in currentEpData.sceneIds" :key="sid" type="button" class="ref-chip scene"
                          :class="refDone('scene', sid) ? 'is-done' : 'is-todo'"
                          :title="sceneName(sid) + '（' + (refDone('scene', sid) ? '已出图' : '待出图') + '）→ 去资料库'"
                          @click="goCard(sid)">
                    <span class="ref-dot"></span>{{ sid }} {{ sceneName(sid) }}
                  </button>
                </div>
              </template>
              <template v-if="currentEpData.crowdPlan">
                <div class="ce-label" style="margin-top: 8px">分场调度 · crowdPlan</div>
                <div class="crowd-plan">{{ currentEpData.crowdPlan }}</div>
              </template>
              <div v-if="!(currentEpData.characterIds || []).length && !(currentEpData.sceneIds || []).length && !currentEpData.crowdPlan"
                   class="dim-note">该集情节卡还没有人物/场景/调度信息</div>
            </el-collapse-item>
          </el-collapse>
        </aside>

        <!-- ===== 中央 + 右检查器：四页签主画布 ===== -->
        <div class="dc-main" v-if="currentEpData">

          <!-- ============ 剧本模式：台词 ↔ 分镜台本比对 ============ -->
          <section class="block script-block" v-if="viewMode === 'script'">
            <template v-if="scriptScene">
              <div class="block-title">
                <span class="block-no wb-heading">④</span>剧本模式 · 台词 ↔ 分镜台本
                <el-select v-model="scriptSceneIdx" size="small" class="scene-pick">
                  <el-option v-for="(s, si) in scriptScenes" :key="si" :value="si"
                             :label="`${s.sceneId || '场' + (si + 1)} ${sceneName(s.sceneId)} · ${(s.flow || []).length} 拍${dupSceneId(scriptScenes, s.sceneId) ? '（' + (si + 1) + '）' : ''}`" />
                </el-select>
                <el-tag size="small" effect="plain" v-if="scriptScene.lighting">{{ scriptScene.lighting }}</el-tag>
                <span class="dim-note" v-if="!sceneShots.length">本幕暂无分镜段（先在流水线完成该集「分镜」阶段）</span>
              </div>

              <!-- 幕合计 vs 节奏预算 -->
              <div class="scene-budget">
                <div class="budget-row">
                  <span>分镜合计 <b class="wb-heading">{{ sceneSeconds.toFixed(1) }}s</b></span>
                  <span class="dim-note">／</span>
                  <span>剧本节奏预算 <b class="wb-heading">{{ sceneBudget.toFixed(1) }}s</b></span>
                  <span class="dim-note">台词 {{ scriptParams.charsPerSecond }} 字/s · 动作 {{ scriptParams.actionSeconds }}s · 容差 ±{{ Math.round((scriptParams.tolerance ?? 0.15) * 100) }}%</span>
                  <span class="budget-state" :class="'bs-' + budgetState">{{ budgetLabel }}</span>
                </div>
                <div class="budget-bar">
                  <div class="budget-tol" :style="tolStyle"></div>
                  <div class="budget-fill" :class="'bf-' + budgetState" :style="{ width: budgetPct + '%' }"></div>
                </div>
              </div>

              <div class="script-cols">
                <!-- 左：剧本节拍流 -->
                <div class="flow-col">
                  <div class="col-head wb-heading">剧本节拍流 · {{ scriptScene.flow.length }} 拍</div>
                  <div class="flow-list">
                    <div v-for="(b, i) in scriptScene.flow" :key="i" class="flow-row"
                         :id="'beatrow-' + i" :class="flowRowCls(i)" @click="onBeatClick(i)">
                      <span class="beat-no wb-heading">{{ i + 1 }}</span>
                      <div class="beat-body">
                        <template v-if="b.speaker">
                          <div class="beat-line">
                            <span class="beat-speaker">{{ charName(b.speaker) }}</span>
                            <span class="beat-text">「{{ b.line }}」</span>
                          </div>
                          <div class="beat-delivery" v-if="b.delivery">{{ b.delivery }}</div>
                        </template>
                        <div v-else class="beat-action">{{ resolveNames(b.action) }}</div>
                      </div>
                      <div class="beat-claims">
                        <template v-if="(beatClaims[i] || []).length > 1">
                          <el-tooltip :content="`这句${b.speaker ? '台词' : '动作'}被 ${beatClaims[i].length} 个镜头重复拍——分镜要求不重不漏，点右侧镜头核对`"
                                      placement="top">
                            <el-tag size="small" type="danger" effect="dark" class="dup-chip">重复拍摄 ×{{ beatClaims[i].length }}</el-tag>
                          </el-tooltip>
                        </template>
                        <button v-for="sh in beatClaims[i] || []" :key="sh.key"
                                class="claim-chip wb-heading" :class="{ hot: activeShot === sh.key }"
                                :title="'定位 ' + sh.key" @click.stop="focusShot(sh.key)">{{ sh.key }}</button>
                        <span v-if="!(beatClaims[i] || []).length" class="unclaimed-chip">未入镜</span>
                      </div>
                    </div>
                  </div>
                </div>

                <!-- 右：分镜台本（storyboard.json 只读比对） -->
                <div class="shot-col">
                  <div class="col-head">
                    <span class="wb-heading">分镜台本 · {{ sceneShots.length }} 镜 · 合计 {{ sceneSeconds.toFixed(0) }}s</span>
                  </div>
                  <div class="shot-scroll">
                    <div class="shot-table" v-if="sceneShots.length">
                      <div class="shot-thead">
                        <span>镜号</span><span>秒数</span><span>景别</span><span>运镜</span>
                        <span>出场角色</span><span>画面动作 / 对应台词</span><span>参考画面</span><span>视频</span>
                      </div>
                      <div v-for="sh in sceneShots" :key="sh.key" class="shot-row" :class="shotRowCls(sh)"
                           :id="'shotrow-' + sh.key" @click="onShotClick(sh)">
                        <span class="shot-id wb-heading">{{ sh.key }}</span>
                        <span class="shot-sec">
                          <b class="wb-heading">{{ sh.seconds }}s</b>
                          <span class="sec-est" :class="{ over: dialogueOver(sh) > 0 }">台词 {{ dialogueSecs(sh).toFixed(1) }}s</span>
                          <span v-if="dialogueOver(sh) > 0" class="over-tag">台词超时 +{{ dialogueOver(sh).toFixed(1) }}s</span>
                        </span>
                        <span class="shot-size"><span class="size-chip" :class="'sz-' + sh.size">{{ sizeLabel(sh.size) }}</span></span>
                        <span class="shot-cam" :title="sh.camera">{{ sh.camera || '—' }}</span>
                        <span class="shot-chars">
                          <el-tag v-for="c in sh.characters || []" :key="c" size="small" effect="plain">{{ charName(c) }}</el-tag>
                        </span>
                        <span class="shot-body">
                          <span class="shot-action" :title="resolveNames(sh.shot || sh.action)">{{ resolveNames(sh.shot || sh.action) || '—' }}</span>
                          <span class="shot-claims" v-if="shotClaims(sh).length">
                            <span v-for="c in shotClaims(sh)" :key="c.idx" class="shot-claim"
                                  :class="{ hot: activeBeat === c.idx, act: !c.beat.speaker }"
                                  @click.stop="focusBeat(c.idx)">
                              <button class="claim-no wb-heading">拍{{ c.idx + 1 }}</button>
                              <span class="claim-quote"
                                    :title="c.beat.speaker ? charName(c.beat.speaker) + '「' + c.beat.line + '」' : '（动作）' + resolveNames(c.beat.action || '')">{{ c.beat.speaker ? charName(c.beat.speaker) + '「' + c.beat.line + '」' : '（动作）' + resolveNames(c.beat.action || '') }}</span>
                            </span>
                          </span>
                          <span class="shot-claims dim-note" v-else>— 本镜没有对应台词 —</span>
                        </span>
                        <span class="shot-frame">
                          <!-- 2026-11-30 关键帧退役：段级宫格图状态回显 -->
                          <el-tooltip :content="sh.gridImage ? '已有分镜宫格图：' + sh.gridImage : '没有宫格图——直接出视频不需要它，生成的可以让画面更统一'" placement="top">
                            <el-tag size="small" :type="sh.gridImage ? 'success' : 'info'" effect="plain">
                              {{ sh.gridImage ? '有宫格图' : '直接生成' }}
                            </el-tag>
                          </el-tooltip>
                        </span>
                        <span class="shot-h3">
                          <!-- 方案 G0：每段行「生成 H3」只打开生成台（单镜 VideoTaskForm），确认前零模型调用 -->
                          <el-button size="small" type="primary" plain :icon="VideoCamera"
                                     :disabled="library.demo"
                                     @click.stop="openShotH3(sh)"
                                     :title="'这一段 ' + (sh.segCuts || 1) + ' 个镜头会合成一条视频：' + sh.segId">生成视频</el-button>
                        </span>
                      </div>
                    </div>
                    <div v-else class="dim-note no-shots">这一幕还没有镜头——先在流水线完成本集「分镜」阶段。</div>
                  </div>
                  <div class="size-legend dim-note">
                    景别颜色：大远景=蓝紫 · 全景=蓝 · 中景=绿 · 近景=橙 · 特写=粉 ｜ 台词按剧本里的对应节拍归到镜头 ｜ 台词念完的时间超过镜头时长会标红
                  </div>
                </div>
              </div>
            </template>
            <WbEmpty v-else class="sb-empty" title="该集还没有剧本"
                     hint="本集剧本还没生成——先在流水线完成这一集的「剧本」阶段，再回来对照台词和镜头。" />
          </section>

          <!-- ============ 分镜页签（2026-11-28 文档版三栏）：左=段导航 | 中=当前段编辑区（画面预览+按切编辑）| 右=检查器标签页 ============
               概念三级：场次 Scene → 视频段 Segment（一次 H3 生成单元）→ 切镜 Cut（卡上切镜清单逐条可点 → 检查器定位）。
               数据源 = store.library.shots（段/切全字段）+ GET h3plan（成片/提示词/上限）+ review node 态（key=段 id）。
               所有编辑经 PATCH /api/storyboard/:pid/segment/:seg_id（本端点是唯一写入口，UI 不提供 JSON 文本域）。 -->
          <section class="block bench-block" v-else-if="viewMode === 'bench'">
            <div class="block-title">
              <span class="block-no wb-heading">▶</span>分镜 · 本集 {{ benchCards.length }} 段 / {{ benchTotalSecs }}s
              <el-tag v-if="benchMaxShot != null" size="small" effect="plain" type="info">单段上限 {{ benchMaxShot }}s</el-tag>
              <span class="dim-note">左侧选段 → 中央看画面改原料 → 右侧检查器编译提示词 / 生成</span>
              <span class="head-actions">
                <!-- 集级操作（UI-4 收口）：批量是集级动作，不与单段主 CTA 争抢；
                     服务端尾帧锚点续接待接入——如实标注「逐段独立」不伪装链式 -->
                <el-dropdown trigger="click" @command="onEpAction">
                  <el-button :disabled="library.phase !== 'ready' || library.demo">
                    集级操作<el-icon style="margin-left:6px"><ArrowDown /></el-icon>
                  </el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="batch-video">批量生成视频段（逐段独立 · 本集）</el-dropdown-item>
                      <el-dropdown-item command="batch-prompt">批量 AI 优化提示词（未生成的镜）</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </span>
            </div>

            <WbEmpty v-if="!benchCards.length" class="bench-empty"
                     title="本集还没有镜头"
                     hint="先在流水线完成这一集的「分镜」阶段，这里就会出现镜头列表、画面编辑区和提示词面板。"
                     action-text="去流水线生成该集分镜" @action="goPipeline()" />

            <div v-else class="bench-wrap">
              <div class="bench-cols" :class="{ 'no-nav': navCollapsed, 'no-insp': inspCollapsed }">
                <!-- ===== 左：分镜段导航（定位 · 单行一段：镜号 / 时长·切数 / 三状态点） ===== -->
                <div class="bench-nav" v-if="!navCollapsed">
                  <div class="nav-head wb-heading">分镜段 · {{ benchCards.length }} 段 / {{ benchTotalSecs }}s
                    <button type="button" class="nav-fold" title="收起导航（编辑区加宽）" @click="navCollapsed = true">«</button>
                  </div>
                  <div class="nav-scroll">
                    <template v-for="grp in canvasGroups" :key="grp.key">
                      <div class="nav-scene dim-note">{{ grp.sceneId || '未分场' }}{{ grp.sceneId ? ' ' + sceneName(grp.sceneId) : '' }} · {{ grp.cards.length }} 段</div>
                      <button v-for="card in grp.cards" :key="card.sg.id" type="button" class="nav-seg"
                              :id="'bench-card-' + card.sg.id"
                              :class="{ sel: benchSelId === card.sg.id }"
                              :title="card.sg.id + ' · ' + card.total + 's · ' + card.cuts.length + ' 切'"
                              @click="selectBenchCard(card)">
                        <span class="ns-id wb-heading">{{ card.sg.id }}</span>
                        <span class="ns-meta">{{ card.total }}s · {{ card.cuts.length }}切</span>
                        <span class="ns-dots">
                          <i class="ns-dot" :class="{ ok: card.gridImage }" title="分镜宫格图" />
                          <i class="ns-dot" :class="{ ok: card.promptReady }" title="提示词" />
                          <i class="ns-dot" :class="{ ok: card.videoExists }" title="成片" />
                        </span>
                      </button>
                    </template>
                  </div>
                </div>

                <!-- ===== 中：当前分镜编辑区（画面预览 → 按切内容 → 摄影参数 → 声音/台词） ===== -->
                <div class="bench-editor" v-if="benchSel">
                  <div class="seg-head-bar">
                    <b class="wb-heading">{{ benchSel.sg.id }}</b>
                    <span class="dim-note">{{ benchSel.total }}s · {{ benchSel.cuts.length }} 切{{ benchSel.sg.sceneId ? ' · ' + sceneName(benchSel.sg.sceneId) : '' }}</span>
                    <span class="mini-chip" :class="benchSel.videoExists ? 'ok' : ''">{{ benchSel.videoExists ? '成片✓' : '待生成' }}</span>
                    <span class="foot-spacer"></span>
                    <el-button-group>
                      <el-button size="small" :disabled="!benchPrevCard" title="上一段"
                                 @click="selectBenchCard(benchPrevCard)">◀</el-button>
                      <el-button size="small" :disabled="!benchNextCard" title="下一段"
                                 @click="selectBenchCard(benchNextCard)">▶</el-button>
                    </el-button-group>
                    <el-button v-if="navCollapsed" size="small" text title="展开导航"
                               @click="navCollapsed = false">» 导航</el-button>
                  </div>

                  <div class="frame-preview">
                    <img v-if="benchSel.gridImage" :src="mediaUrl(pid, benchSel.gridImage)"
                         :alt="benchSel.sg.id + ' 分镜宫格图'">
                    <div v-else class="fp-empty">
                      <div class="fp-t">还没有分镜宫格图</div>
                      <div class="dim-note">直接出视频不需要它；生成一张能让整段镜头设计更统一</div>
                      <el-button size="small" type="primary" plain @click="openCardFirstFrame(benchSel)">生成分镜宫格图</el-button>
                    </div>
                  </div>

                  <div class="ed-scroll">
                    <!-- 导演台重构（2026-11-29 用户定案）：切镜紧凑卡——默认全部摘要、点卡头展开唯一编辑，
                         textarea 自适应高度无内滚，滚动只发生在页面主容器（不再有固定高小窗） -->
                    <div class="pw-block">
                      <div class="pw-block-t">切镜 · {{ benchDraft.cuts.length }} 切
                        <span class="dim-note">点卡头展开编辑 · 其他切自动收起（内容不丢失）· 参考图=画面提示词 · 镜头正文=动作说明</span></div>
                      <div v-for="(d, i) in benchDraft.cuts" :key="i" class="cut-card"
                           :id="'insp-cut-p' + i" :class="{ 'cut-flash': focusCutIdx === i, open: expandedCut === i }">
                        <button type="button" class="cut-card-head" @click="toggleCutCard(i)">
                          <b class="cut-tag wb-heading">切 {{ i + 1 }} · {{ cutKey(benchSel, i) }}</b>
                          <span class="cut-sec wb-heading">{{ d.seconds }}s</span>
                          <span class="cut-fold dim-note">{{ expandedCut === i ? '收起 ▲' : '展开 ▼' }}</span>
                        </button>
                        <div v-if="expandedCut !== i" class="cut-brief">
                          <div class="cb-line">{{ d.frame || d.shot || '（画面描述空）' }}</div>
                          <div class="cb-line dim-note">{{ [d.camera, d.size, d.lens].filter(Boolean).join(' · ') || '（摄影参数空）' }}</div>
                        </div>
                        <div v-else class="cut-edit-body">
                          <label class="ov-field"><span>画面描述（frame · 人物/动作/构图）</span>
                            <el-input v-model="d.frame" type="textarea" :autosize="{ minRows: 2 }"
                                      placeholder="这一切画面里发生什么（人物/动作/构图）" /></label>
                          <label class="ov-field" style="margin-top:6px"><span>镜头正文（shot · 机位/走位/衔接）</span>
                            <el-input v-model="d.shot" type="textarea" :autosize="{ minRows: 2 }"
                                      placeholder="镜头如何拍（机位/走位/衔接）" /></label>
                          <div class="cam-grid" style="margin-top:6px">
                            <label class="ov-field"><span>运镜 camera</span>
                              <el-select v-model="d.camera" size="small" filterable allow-create default-first-option placeholder="选择或输入">
                                <el-option v-for="op in CAMERA_OPTIONS" :key="op" :value="op" :label="op" />
                              </el-select></label>
                            <label class="ov-field"><span>景别 size</span>
                              <el-select v-model="d.size" size="small" filterable allow-create default-first-option placeholder="选择或输入">
                                <el-option v-for="op in SIZE_OPTIONS_CN" :key="op" :value="op" :label="op" />
                              </el-select></label>
                            <label class="ov-field cam-lens"><span>镜头 lens</span>
                              <el-input v-model="d.lens" size="small" placeholder="如 35mm / 长焦" /></label>
                            <label class="ov-field"><span>秒数</span>
                              <el-input-number v-model="d.seconds" :min="0.5" :max="60" :step="0.5" :precision="1"
                                               size="small" class="sec-num" style="width:100%" /></label>
                          </div>
                        </div>
                      </div>
                      <div class="cam-sum dim-note" :class="{ over: benchDraftOver }">
                        段总时长 <b>{{ benchDraftTotal }}s</b> ／ 上限 {{ benchMaxShot ?? '—' }}s{{ benchDraftOver ? ' —— 超限，保存将被拒绝（CONFIG）' : '' }}
                      </div>
                    </div>
                    <div class="pw-block">
                      <div class="pw-block-t">声音 · 段级 soundscape</div>
                      <el-input v-model="benchDraft.soundscape" type="textarea" :rows="2"
                                placeholder="环境声 / 音乐氛围（如：雨夜街道，远处车流）" />
                    </div>
                    <div class="pw-block">
                      <div class="pw-block-t">剧情节拍 / 台词 <span class="dim-note">✎ 可编辑 · 保存写回剧本契约（script.json）</span></div>
                      <template v-if="benchSelFlow">
                        <div v-for="(c, i) in benchSel.cuts" :key="i" class="plot-cut">
                          <div class="cut-tag wb-heading">{{ cutKey(benchSel, i) }}
                            <span class="dim-note">认领节拍 {{ fmtBeats(c.beats) }}</span></div>
                          <template v-if="benchCutClaims(c, benchSelFlow).length">
                            <div v-for="cl in benchCutClaims(c, benchSelFlow)" :key="cl.idx" class="beat-edit">
                              <span class="claim-no wb-heading">拍{{ cl.idx + 1 }}</span>
                              <span v-if="cl.beat.speaker" class="snd-speaker">{{ charName(cl.beat.speaker) }}</span>
                              <el-input v-if="cl.beat.speaker" v-model="cl.beat.line" size="small" placeholder="台词" />
                              <el-input v-else v-model="cl.beat.action" size="small" placeholder="动作" />
                              <el-button size="small" text type="primary" :loading="beatSaving[cl.idx]"
                                         @click="saveBeat(cl, benchSel.sg)">存</el-button>
                            </div>
                          </template>
                          <div v-else class="dim-note">— 本切未认领节拍（纯画面切） —</div>
                        </div>
                      </template>
                      <div v-else class="dim-note">该集没有剧本（script.json）——节拍不可用；先在流水线完成该集「剧本」阶段。</div>
                    </div>
                  </div>
                  <div class="ed-foot">
                    <span class="diff-note" :class="{ dirty: benchDirty }">{{ benchDiffLabel }}</span>
                    <el-button type="primary" size="small" :icon="CircleCheckFilled"
                               :disabled="!benchDirty || benchSaving || library.demo" :loading="benchSaving"
                               @click="saveBenchSeg">保存原料修改</el-button>
                  </div>
                  <el-alert v-if="benchSavedFlash" type="warning" :closable="false" class="insp-flash"
                            title="已保存——画面或秒数改了：这个镜头的提示词、参考图和成片要重新检查一遍（不会自动重做）" />
                </div>
                <div v-else class="insp-empty">
                  <el-icon class="insp-empty-icon"><VideoCamera /></el-icon>
                  <b>分镜编辑区</b>
                  <p>点左侧任意分镜段，这里显示：当前镜头画面预览 + 按切编辑（画面/摄影/秒数）+ 声音与台词。</p>
                </div>

                <!-- ===== 右：检查器（标签页：提示词 | 参考素材 | 生成设置）—— P1-02 可折叠（localStorage 记忆） ===== -->
                <div class="bench-insp" :class="{ collapsed: inspCollapsed }" v-if="benchSel && !inspCollapsed">
                  <button type="button" class="insp-fold" title="收起检查器（中央画布占满）"
                          @click="inspCollapsed = true">»</button>
                  <el-tabs v-model="inspTab" class="insp-tabs">
                    <!-- 提示词：终稿编辑器为主角；生成动作在「生成设置」，翻译=只读查看切换（2026-11-29 用户定案） -->
                    <el-tab-pane label="提示词" name="prompt">
                      <div class="pw-title wb-heading">完整视频提示词 · 终稿
                        <span class="dim-note">{{ (benchPrompt.text || '').length }} 字</span>
                        <el-tag v-if="benchPrompt.saved" size="small" type="success" effect="plain">已编辑（默认）</el-tag>
                        <el-tag v-else-if="benchPrompt.refined" size="small" type="success" effect="plain">AI 生成版</el-tag>
                        <el-tag v-else-if="benchPrompt.source === 'assembled'" size="small" type="warning" effect="plain">按镜头自动拼好</el-tag>
                        <el-tag v-else size="small" type="info" effect="plain">还没做</el-tag>
                        <span class="pw-tools">
                          <el-button size="small" text type="primary" :loading="assembleRunning"
                                     :disabled="library.demo" @click="assembleNow">重新生成</el-button>
                          <el-button size="small" text :loading="benchPrompt.running" :disabled="library.demo"
                                     @click="benchRefinePrompt">AI 优化</el-button>
                          <el-button size="small" text :type="transView.on ? 'warning' : 'info'"
                                     :loading="transView.loading" :disabled="!benchSel"
                                     @click="toggleTranslate"
                                     :title="transView.on ? '切回原文（编辑态）' : '查看译文（只读，仅供查看，不进入生成）'">
                            {{ transView.on ? '原文' : '译' }}</el-button>
                        </span>
                      </div>
                      <!-- 切镜联动：中间聚焦哪一切，这里明确显示（提示词仍为整镜粒度） -->
                      <div v-if="benchSel && expandedCut >= 0" class="pw-cut-link dim-note">
                        当前聚焦切镜：切 {{ expandedCut + 1 }} · {{ cutKey(benchSel, expandedCut) }} —— 本镜提示词为整镜粒度；单切重生成在「生成设置」
                      </div>
                      <div v-if="benchPrompt.loading" class="dim-note" style="padding: 8px 2px">读取中…</div>
                      <!-- 译文只读视图（2026-11-29 定案：翻译只方便查看，不混入生成流程） -->
                      <div v-else-if="transView.on" class="trans-view">
                        <div class="dim-note" style="padding: 4px 2px">
                          译文 · 只读查看（{{ transView.lang }}）· 不会写回该镜默认、不进入生成链路 · 点「原文」切回编辑
                        </div>
                        <pre class="ai-diff-pre">{{ transView.text || '（翻译中…）' }}</pre>
                      </div>
                      <!-- 提示词预览模式（2026-11-29 用户定案）：语义章节组织 + 截显，长文本不再直塞窄栏 -->
                      <template v-else-if="!promptFull && promptLen > 0">
                        <div class="pw-meta">
                          <span class="mini-chip">{{ promptLen }} 字</span>
                          <span class="mini-chip">单段上限 {{ benchMaxShot ?? '—' }}s</span>
                          <span class="mini-chip">{{ benchSel.cuts.length }} 切</span>
                        </div>
                        <div class="pw-sections">
                          <div v-for="sec in benchPromptSections" :key="sec.key" class="pw-sec">
                            <div class="pw-sec-t wb-heading">{{ sec.title }}</div>
                            <div class="pw-sec-desc dim-note">{{ sec.desc }} · {{ sec.n }} 行</div>
                          </div>
                          <div v-if="!benchPromptSections.length" class="pw-clamp dim-note">{{ (benchPrompt.text || '').slice(0, 400) }}…</div>
                        </div>
                        <el-button class="pw-open-full" type="primary" plain size="small"
                                   @click="promptFull = true">展开完整提示词（大窗编辑 · 全文可搜可复制）</el-button>
                      </template>
                      <!-- 空提示词：窄栏内直接给小编辑器起步 -->
                      <MentionEditor v-else-if="!promptFull" v-model="benchPrompt.text" :pid="pid" :pool="benchMentionPool"
                                     :min-height="120" class="prompt-text"
                                     placeholder="（还没有提示词——点「重新生成」按原料拼装；输入 @ 引用资产图）" />
                      <div class="dim-note pw-note">生成/保存动作在「生成设置」· 编辑权最高（edited 永不被覆盖）· 预览不截断数据</div>
                    </el-tab-pane>

                    <!-- 参考素材：绑定关系卡片 + 缺图警示 -->
                    <el-tab-pane label="参考素材" name="refs">
                      <div class="pw-block">
                        <div class="pw-block-t">人物（随分镜声明派生 · 出图时随段下发）</div>
                        <div class="chip-row">
                          <button v-for="ch in benchRefChars" :key="ch.id" type="button" class="ref-chip"
                                  :class="ch.done ? 'is-done' : 'is-todo'"
                                  :title="ch.name + '（' + (ch.done ? '已出图' : '待出图') + '）→ 去资料库'"
                                  @click="goCard(ch.id)"><span class="ref-dot"></span>{{ ch.name }}</button>
                          <span v-if="!benchRefChars.length" class="dim-note">本段切镜未引用角色</span>
                        </div>
                        <div class="chip-row" style="margin-top:6px">
                          <button v-for="sc in benchRefScenes" :key="sc.id" type="button" class="ref-chip scene"
                                  :class="sc.done ? 'is-done' : 'is-todo'"
                                  :title="sc.name + '（' + (sc.done ? '已出图' : '待出图') + '）→ 去资料库'"
                                  @click="goCard(sc.id)"><span class="ref-dot"></span>{{ sc.id }} {{ sc.name }}</button>
                        </div>
                        <!-- P1-09（审查报告）：引用素材从路径清单改为可预览缩略图卡——看图确认绑定，不再读路径 -->
                        <div v-for="grp in benchRefGroups" :key="grp.title" class="ref-thumb-row">
                          <span class="dim-note ref-thumb-t">{{ grp.title }}</span>
                          <div class="ref-thumbs">
                            <el-image v-for="(f, i) in grp.files" :key="f + i"
                                      :src="mediaUrl(pid, f)" fit="cover" class="ref-thumb"
                                      :preview-src-list="grp.files.map(x => mediaUrl(pid, x))"
                                      :initial-index="i" preview-teleported hide-on-click-modal
                                      :title="f">
                              <template #error><div class="ref-thumb ref-thumb-err">缺</div></template>
                            </el-image>
                          </div>
                          <span class="dim-note">{{ grp.files.length }} 张</span>
                        </div>
                      </div>
                      <div class="pw-block pw-warn" v-if="benchRefsMissing.length">
                        <div class="pw-block-t">⚠ 缺参考图</div>
                        <div class="dim-note">{{ benchRefsMissing.join('、') }} 设定图还没生成——相关镜头出图时不会带这些参考，画面可能和设定不一样</div>
                        <el-button size="small" text type="primary"
                                   @click="router.push('/library/' + pid + '?tab=char')">去资料库补图</el-button>
                      </div>
                      <div class="pw-block">
                        <div class="pw-block-t">链式锚点 · 上一段尾帧</div>
                        <div v-if="benchPrevCard" class="anchor-row">
                          <div v-if="benchPrevTail" class="anchor-thumb">
                            <img :src="mediaUrl(pid, benchPrevTail)" :alt="benchPrevCard.sg.id + ' 尾帧'">
                          </div>
                          <div class="anchor-txt dim-note">
                            {{ benchPrevCard.sg.id }} · {{ benchPrevTail ? '有尾帧可续接' : '上段缺成片——先用直接模式生成上段' }}
                          </div>
                        </div>
                        <div v-else class="dim-note">本集第一段——直接模式（无上段可续接）</div>
                      </div>
                      <div class="pw-block">
                        <div class="pw-block-t">镜头参考图（可选）</div>
                        <div class="gen-row">
                          <el-tag size="small" :type="kfTagType" effect="plain">计划：{{ kfLabel }}</el-tag>
                          <el-tag size="small" :type="assetReady ? 'success' : 'warning'" effect="plain">{{ assetReadyLabel }}</el-tag>
                        </div>
                        <div class="gen-row" style="margin-top:6px">
                          <el-tag size="small" :type="benchSel.gridImage ? 'success' : 'info'" effect="plain">
                            {{ benchSel.gridImage ? '该段已有宫格图' : '没有 · 直接生成视频不需要它' }}</el-tag>
                          <el-button size="small" type="info" plain
                                     @click="openCardFirstFrame(benchSel)">生成分镜宫格图</el-button>
                          <!-- 宫格图视频参考开关（2026-12-01）：使用=出视频把宫格图殿后注入为构图锚点 -->
                          <el-button v-if="benchSel.gridImage" size="small"
                                     :type="benchSel.gridUse ? 'success' : 'warning'" plain
                                     :disabled="gridUseBusy === benchSel.id"
                                     @click="toggleGridUse(benchSel)">
                            {{ gridUseBusy === benchSel.id ? '切换中…'
                               : (benchSel.gridUse ? '出视频：使用宫格图 ✓' : '出视频：未使用宫格图') }}</el-button>
                        </div>
                        <div v-if="benchSel.gridImage" class="ref-thumb-row">
                          <span class="dim-note ref-thumb-t">分镜宫格图</span>
                          <div class="ref-thumbs">
                            <el-image :src="mediaUrl(pid, benchSel.gridImage)" fit="cover" class="ref-thumb"
                                      :preview-src-list="[mediaUrl(pid, benchSel.gridImage)]"
                                      preview-teleported hide-on-click-modal :title="benchSel.gridImage" />
                          </div>
                        </div>
                      </div>
                    </el-tab-pane>

                    <!-- 生成设置：当前段唯一 Primary CTA -->
                    <el-tab-pane label="生成设置" name="gen">
                      <div class="pw-block">
                        <div class="pw-block-t">生成信息</div>
                        <div class="gen-meta dim-note">
                          模型：视频引擎（本地 GPU）· 段时长 <b>{{ benchSel.total }}s</b> ／ 上限 {{ benchMaxShot ?? '—' }}s
                          · {{ benchSel.cuts.length }} 切{{ benchSel.sg.sceneId ? ' · 场次 ' + sceneName(benchSel.sg.sceneId) : '' }}
                        </div>
                        <div class="gen-meta dim-note" v-if="benchRefsMissing.length" style="color:#FCA5A5">
                          ⚠ 引用审计：{{ benchRefsMissing.length }} 张参考图缺失（见「参考素材」标签）
                        </div>
                      </div>
                        <el-button type="primary" class="insp-btn" :icon="VideoCamera" :disabled="library.demo"
                                   @click="benchGenH3(benchSel)">生成 {{ benchSel.sg.id }} 视频</el-button>
                        <el-button class="insp-btn" plain :disabled="library.demo || !benchDirtyPrompt"
                                   @click="benchSavePrompt">保存编辑为该镜默认</el-button>
                        <div class="dim-note pw-note">生成打开生成台确认参数后执行（确认前零模型调用），进度在「生成调度」页跟踪；「保存编辑」把提示词页签的未保存修改写为该镜默认。</div>
                    </el-tab-pane>
                  </el-tabs>
                </div>
                <!-- P1-02：检查器折叠态——收起后中央画布占满，锚定条随时展开 -->
                <div v-else-if="benchSel" class="bench-insp-collapsed">
                  <el-button size="small" plain @click="inspCollapsed = false">展开检查器</el-button>
                  <span class="dim-note">提示词 / 参考素材 / 生成设置已收起（中央画布占满）</span>
                </div>

                <!-- 提示词全屏编辑器（P2 用户定案）：position:fixed 大窗，编辑同一数据源（v-model 直连，edited 永不被覆盖） -->
                <teleport to="body">
                  <div v-if="promptFull" class="pw-full-mask" @click="promptFull = false"></div>
                  <div v-if="promptFull" class="pw-fullscreen">
                    <div class="pw-full-head">
                      <b class="wb-heading">完整视频提示词 · {{ benchSel.sg.id }}</b>
                      <span class="dim-note">{{ promptLen }} 字</span>
                      <span class="foot-spacer"></span>
                      <el-button size="small" text type="primary" :loading="assembleRunning"
                                 :disabled="library.demo" @click="assembleNow">重新生成</el-button>
                      <el-button size="small" text :loading="benchPrompt.running" :disabled="library.demo"
                                 @click="benchRefinePrompt">AI 优化</el-button>
                      <el-button size="small" text :type="transView.on ? 'warning' : 'info'"
                                 :loading="transView.loading" :disabled="!benchSel"
                                 @click="toggleTranslate">{{ transView.on ? '原文' : '译' }}</el-button>
                      <el-button size="small" text @click="copyPromptFull">复制全文</el-button>
                      <el-button size="small" type="primary" @click="promptFull = false">完成（收起）</el-button>
                    </div>
                    <MentionEditor v-if="!transView.on" v-model="benchPrompt.text" :pid="pid" :pool="benchMentionPool"
                                   :min-height="520" class="pw-full-editor"
                                   placeholder="（还没有提示词——点「重新生成」按原料拼装；输入 @ 引用资产图）" />
                    <pre v-else class="ai-diff-pre pw-full-editor">{{ transView.text || '（翻译中…）' }}</pre>
                    <div class="dim-note" style="margin-top:6px">
                      浏览器 Ctrl+F 可全文搜索 · 编辑权最高（edited 永不被覆盖）· 生成/保存动作在「生成设置」
                    </div>
                  </div>
                </teleport>
              </div>
            </div>
          </section>

          <!-- ============ 审片工作台（Rev.3.0 Sprint 2）：播放器 + 章节时间轴 + 批注面板 ============
               导演返工入口（参考 Frame.io）：看片 → 批注 → 定位镜头 → 转返工（打开生成台 VideoTaskForm 预填导演指令）。
               播放两态：ep{NN}-final.mp4 存在（mediaUrl 探测 + video onerror 回退）→ 成片模式；否则分段连播（video Ended 接下段）。
               批注走 /api/review/:pid/notes（唯一业务写入）。 -->
          <section class="block rv-block" v-else-if="viewMode === 'review'">
            <div class="block-title">
              <span class="block-no wb-heading">④</span>审片 · 第 {{ currentEp }} 集
              <el-tag v-if="rvProbing" size="small" effect="plain" type="info">探测成片…</el-tag>
              <el-tag v-if="rvShots.length" size="small" effect="plain"
                      :type="rvPlayerMode === 'final' ? 'success' : 'info'">
                {{ rvPlayerMode === 'final' ? `成片模式 · ep${rvPadEp}-final.mp4` : `分段连播 · ${rvPlayableCount}/${rvShots.length} 段有视频` }}
              </el-tag>
              <el-tag v-if="rvOpenTotal" size="small" type="warning" effect="plain">待处理批注 {{ rvOpenTotal }}</el-tag>
              <span class="dim-note">看片 → 批注 → 转返工（确认前零模型调用）</span>
              <span class="head-actions">
                <el-button type="primary" plain :icon="VideoPlay" @click="openH3">把视频合成成片</el-button>
              </span>
            </div>

            <!-- 本集没有分镜段：诚实空态 -->
            <WbEmpty v-if="!rvShots.length" class="bench-empty"
                     title="本集还没有分镜段——审片以分镜段序列驱动"
                     hint="审片页的数据源是 storyboard.json segments（h3plan 派生）。先在流水线完成该集「分镜」阶段，这里就会出现章节时间轴、播放器与批注面板。"
                     action-text="去流水线生成该集分镜" @action="goPipeline()" />

            <!-- 有段但全都没视频：诚实空态（不假装播放器） -->
            <WbEmpty v-else-if="!rvPlayableCount" class="bench-empty"
                     title="该集还没有任何视频段——去镜头工作台生成"
                     :hint="`本集 ${rvShots.length} 个镜头都还没有视频。到镜头工作台逐个生成后再回来审片；批注要等视频出来才能用。`"
                     action-text="去镜头工作台" @action="viewMode = 'bench'" />

            <div v-else class="rv-cols">
              <!-- ===== 左：播放器 + 章节时间轴 ===== -->
              <div class="rv-left">
                <div class="rv-stage">
                  <video v-if="rvBlobUrl" ref="rvVideoEl" :key="rvBlobUrl" :src="rvBlobUrl" controls playsinline
                         controlslist="nodownload noplaybackrate" disablepictureinpicture
                         class="rv-video" @ended="onRvEnded" @timeupdate="onRvTime" @error="onRvVideoErr"></video>
                  <div v-else class="rv-novid">
                    <el-icon><VideoCamera /></el-icon>
                    <span v-if="rvFetching">视频载入中…</span>
                    <span v-else-if="rvSrcUrl">视频载入失败——刷新重试或重新生成该段</span>
                    <span v-else>当前段（{{ rvCurShot && rvCurShot.shotId }}）还没有视频文件</span>
                    <span class="dim-note">点时间轴上有视频的段继续看片，或去镜头工作台生成</span>
                  </div>
                </div>
                <div v-if="rvVideoErr" class="rv-err-note">
                  {{ rvPlayerMode === 'final' ? '成片加载失败——已回退分段连播模式' : `视频段加载失败（${rvCurShot && rvCurShot.shotId}）——文件可能已被移动或损坏` }}
                </div>

                <!-- 当前段信息行 + 段级导演三态（审片页直接确认/退回） -->
                <div class="rv-now">
                  <span class="rv-now-id wb-heading">{{ rvCurShot && rvCurShot.shotId }}</span>
                  <span class="dim-note" v-if="rvCurShot">{{ rvCurShot.seconds }}s · {{ rvCurShot.cuts || 1 }} 切{{ rvCurShot.sceneId ? ' · ' + sceneName(rvCurShot.sceneId) : '' }}{{ rvCurShot.videoExists ? '' : ' · 无视频' }}</span>
                  <span class="rv-clock mono">{{ fmtClock(rvCurTime) }}</span>
                  <span class="foot-spacer"></span>
                  <template v-if="rvCurShot">
                    <el-button size="small" type="warning" plain :icon="VideoCamera"
                               :disabled="library.demo" @click="rvRerunCurrent">重新生成该段</el-button>
                    <span class="dim-note">批注绑定当前段与播放时刻</span>
                  </template>
                </div>

                <!-- 章节时间轴：段宽 = seconds 比例 · 已生成段显示关键帧缩略图（片段效果）· 深灰 = 无视频 -->
                <div class="tl-bar rv-tl">
                  <button v-for="(s, i) in rvShots" :key="s.shotId" type="button" class="tl-seg"
                          :class="[rvSegCls(s, i)]"
                          :style="{ flexGrow: Math.max(s.seconds, 0.5) }"
                          :title="s.shotId + ' · ' + s.seconds + 's'
                            + (s.videoExists ? ' · 已生成 · 点击' + (rvPlayerMode === 'final' ? 'seek 到段起点' : '跳到此段') : ' · 未生成')
                            + (rvNoteCount(s.shotId) ? ' · 批注 ' + rvNoteCount(s.shotId) + ' 条（待处理 ' + rvOpenCount(s.shotId) + '）' : '')"
                          @click="rvJump(i)">
                    <img v-if="s.videoExists" class="tl-thumb"
                         :src="mediaUrl(pid, 'images/frame/' + s.shotId + '-c00.png')"
                         alt="" @error="e => { e.target.style.display = 'none' }" />
                    <span v-if="s.videoExists" class="tl-shade"></span>
                    <!-- 段内切刻度（切级生成 2026-11-29，纯视觉）：cutSeconds 累计比例细线，展示切镜节奏 -->
                    <span v-for="(t, k) in rvCutTicks(s)" :key="'cut' + k" class="tl-cut"
                          :style="{ left: t + '%' }"></span>
                    <span class="tl-txt" :class="{ center: !s.videoExists }">
                      <b class="tl-label">{{ s.shotId }}</b>
                      <i class="tl-sec">{{ s.videoExists ? s.seconds + 's' : '未生成' }}<template v-if="rvNoteCount(s.shotId)"> · 批{{ rvNoteCount(s.shotId) }}</template></i>
                    </span>
                  </button>
                  <div class="rv-cursor" :style="{ left: rvCursorPct + '%' }" v-if="rvShots.length"></div>
                </div>
              </div>

              <!-- ===== 右：批注面板（当前段 / 全部） ===== -->
              <aside class="rv-panel">
                <div class="rp-head">
                  <b class="wb-heading">批注面板</b>
                  <el-radio-group v-model="rvNoteScope" size="small">
                    <el-radio-button value="seg">该段</el-radio-button>
                    <el-radio-button value="all">全部</el-radio-button>
                  </el-radio-group>
                  <span class="dim-note rp-scope-label">{{ rvNoteScope === 'seg' ? (rvCurShot ? rvCurShot.shotId : '') : `第 ${currentEp} 集` }}</span>
                </div>

                <!-- 添加批注：kind 下拉（8 类）+ 严重程度（P2）+ 文本 + 绑定当前段与播放时刻 -->
                <div class="rp-add">
                  <div class="rp-add-row">
                    <el-select v-model="rvNewKind" size="small" class="rp-kind">
                      <el-option v-for="k in NOTE_KINDS" :key="k.value" :value="k.value" :label="k.label" />
                    </el-select>
                    <el-select v-model="rvNewSeverity" size="small" style="width:104px">
                      <el-option value="blocker" label="🔴 阻塞" />
                      <el-option value="major" label="🟠 较重" />
                      <el-option value="minor" label="🟡 轻微" />
                      <el-option value="normal" label="普通" />
                    </el-select>
                    <span class="dim-note rp-bind">绑定 <b>{{ rvCurShot ? rvCurShot.shotId : '—' }}</b> @ {{ fmtClock(rvCurTime) }}</span>
                  </div>
                  <el-input v-model="rvNewText" type="textarea" :rows="2"
                            placeholder="写下问题，点「转返工」预填进生成台" />
                  <div class="rp-add-foot">
                    <el-button size="small" type="primary" :icon="Document"
                               :disabled="!rvNewText.trim() || library.demo || rvAdding" :loading="rvAdding"
                               @click="addReviewNote">添加批注</el-button>
                  </div>
                </div>

                <div v-if="rvNotesErr" class="dim-note warn-text rp-err">批注服务不可用：{{ rvNotesErr }}（新增/状态流转暂不可用，播放与三态不受影响）</div>

                <!-- 批注列表：kind 标签 · 原文 · timecode · 状态（open 黄 / resolved 绿 / wontfix 灰） -->
                <div class="rp-list">
                  <div v-if="rvNotesLoading" class="dim-note rp-none">正在读取批注…</div>
                  <div v-else-if="!rvListedNotes.length" class="dim-note rp-none">
                    暂无{{ rvNoteScope === 'seg' ? '本段' : '本集' }}批注——看片时发现问题直接在上方写下并绑定当前段。
                  </div>
                  <div v-else>
                    <div v-for="n in rvListedNotes" :key="n.id" class="rp-note" :class="'st-' + (n.status || 'open')">
                      <div class="rp-note-top">
                        <el-tag size="small" effect="plain" class="rp-kind-tag">{{ kindLabel(n.kind) }}</el-tag>
                        <span v-if="n.timecode != null" class="rp-tc mono">{{ Number(n.timecode).toFixed(1) }}s</span>
                        <span v-if="n.cutIdx" class="rp-tc mono rp-cut" :title="'播放时刻落点切——转返工直指单切生成'">切 c{{ String(n.cutIdx).padStart(2, '0') }}</span>
                        <span v-if="n.severity && n.severity !== 'normal'" class="rp-sev" :class="'sev-' + n.severity"
                              :title="'严重程度：' + ({ blocker: '阻塞', major: '较重', minor: '轻微' }[n.severity] || n.severity)">{{ { blocker: '🔴', major: '🟠', minor: '🟡' }[n.severity] || '' }}</span>
                        <el-tag size="small" effect="plain" :type="n.status === 'open' ? 'warning' : n.status === 'resolved' ? 'success' : 'info'">
                          {{ statusLabel(n.status) }}
                        </el-tag>
                        <span class="foot-spacer"></span>
                        <button v-if="n.status === 'open'" class="rv-btn ok" @click="resolveNote(n)">标记已处理</button>
                        <button v-else class="rv-btn" @click="reopenNote(n)">重开</button>
                        <button class="rv-btn danger" @click="delNote(n)">删除</button>
                      </div>
                      <div class="rp-text">{{ n.text }}</div>
                      <div class="rp-note-foot">
                        <span class="dim-note">{{ n.shotId }} · {{ n.ts }}</span>
                        <el-button size="small" type="warning" plain :icon="VideoCamera"
                                   :disabled="library.demo || n.status !== 'open'" @click="noteToRework(n)"
                                   title="打开生成台（该段）· 批注文本预填进导演指令区——确认前零模型调用">转返工</el-button>
                      </div>
                    </div>
                  </div>
                </div>
              </aside>
            </div>
          </section>
            <!-- AI 优化差异候选（UI-4 文档 3.4）：新旧对照，用户接受后才覆盖 -->
            <el-dialog v-model="aiDiff.open" title="AI 优化提示词 · 新旧对照（候选确认）" width="860px"
                       :close-on-click-modal="false">
              <div class="ai-diff-cols">
                <div class="ai-diff-col">
                  <div class="pw-block-t">当前原稿（应用后将被替换）</div>
                  <pre class="ai-diff-pre">{{ aiDiff.old || '（空）' }}</pre>
                </div>
                <div class="ai-diff-col">
                  <div class="pw-block-t">AI 优化版（候选 · 已在后端暂存）</div>
                  <pre class="ai-diff-pre hot">{{ aiDiff.new || '（空）' }}</pre>
                </div>
              </div>
              <template #footer>
                <el-button :loading="aiDiff.applying" @click="aiDiffRevert">恢复原稿（设为默认）</el-button>
                <el-button type="primary" @click="aiDiffApply">应用 AI 版（设为默认）</el-button>
              </template>
            </el-dialog>


        </div>
      </div>
    </template>

    <!-- 统一生成台（方案 G0+G1）：链式段清单 / 单镜 H3 打开此台，确认前零模型调用 -->
    <GenerationWorkbench ref="gw" @done="onGwDone" />

    <!-- ============ H3 出片 Dialog（合成已有段） ============ -->
    <el-dialog v-model="h3Visible" title="合成已有段" width="560">
      <p class="h3-desc">
        真调 compose.compose 合成器：收集 videos/ 中该集视频段 → ffmpeg 拼接 →
        配音 manifest 按秒铺轨混入 → faststart mp4（零 LLM，固化）。
        段缺失 / 超单镜上限（project.json maxShotSeconds）会在报告中列出，不静默跳过。
        （生成新的视频段请用上方「生成视频段」打开链式生成台。）
      </p>
      <div class="h3-ep-row">
        <span class="h3-ep-label">合成集数</span>
        <el-input-number v-model="h3Ep" :min="1" :max="999" size="small" />
        <span class="dim-note">先在流水线完成该集分镜并生成视频段（直接/续接均可），合成才能出片</span>
      </div>
      <template #footer>
        <el-button @click="h3Visible = false">关闭</el-button>
        <el-button type="primary" :loading="composeRunning" @click="confirmH3">确认合成成片</el-button>
      </template>
    </el-dialog>

    <!-- ============ 段编辑历史版本 Dialog（检查器「查看历史版本」入口）：storyboard.json 写前快照 ============ -->
    <el-dialog v-model="segHistVisible" title="段编辑历史版本 · storyboard.json 写前快照" width="720">
      <p class="h3-desc">
        每次保存镜头修改（PATCH）落盘前，storyboard.json 旧版自动移入 history/（滚动保留 5 份）。
        还原 = 历史版复制回工作位（当前值同样先留档，还原动作本身可撤销）。
      </p>
      <div v-if="segHistLoading" class="dim-note" style="padding: 10px 0">正在读取历史版本…</div>
      <div v-else-if="segHistErr" class="dim-note warn-text">{{ segHistErr }}</div>
      <div v-else-if="!segHistList.length" class="dim-note" style="padding: 10px 0">
        还没有历史版本——第一次保存镜头修改后，这里会出现写前快照。
      </div>
      <div v-else class="seg-hist-list">
        <div v-for="h in segHistList" :key="h.file" class="seg-hist-row">
          <span class="seg-hist-file wb-heading">{{ h.file }}</span>
          <span class="dim-note">{{ fmtHistTs(h.ts) }} · {{ (h.size / 1024).toFixed(1) }} KB</span>
          <span class="foot-spacer"></span>
          <el-button size="small" text bg :icon="Document" @click="viewHistFile(h)">查看内容</el-button>
          <el-button size="small" type="warning" plain :disabled="segHistBusy" @click="restoreHistFile(h)">还原此版本</el-button>
        </div>
      </div>
      <template v-if="segHistContent">
        <div class="ce-label" style="margin-top: 10px">快照内容 · {{ segHistContentFile }}</div>
        <pre class="seg-hist-pre">{{ segHistContent }}</pre>
      </template>
      <template #footer>
        <el-button @click="segHistVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- ============ 导入外部物料包 Dialog ============ -->
    <el-dialog v-model="importVisible" title="导入外部物料包" width="680" :close-on-click-modal="false">
      <p class="imp-hint">
        粘贴「导出物料包」拿走的完整 JSON（外部生成完可把产物相对路径填进 file / frameFile 字段，
        或把文件内嵌 base64 data 随包带回）。导入只回填产物引用；包里的契约内容改动
        （cast / art / storyboard_override）必须先过本项目质量门才会生效。
      </p>
      <div class="imp-file-row">
        <input ref="importFileEl" type="file" accept=".json,application/json" class="imp-file" @change="onImportFile" />
        <el-button size="small" :icon="FolderOpened" @click="importFileEl && importFileEl.click()">
          {{ importFileName ? '重选文件' : '选择本地 .json 文件' }}
        </el-button>
        <span v-if="importFileName" class="imp-file-name">{{ importFileName }}</span>
      </div>
      <el-input v-model="importText" type="textarea" :rows="12" class="imp-text"
                placeholder='把物料包 JSON 粘贴到这里… 例如 {"version":1, "characters":[{"name":"…","image":{"data":"<base64>"}}], …}' />
      <template #footer>
        <el-button @click="importVisible = false">取消</el-button>
        <el-button type="primary" :loading="importing" :disabled="!importText.trim()" @click="doImport">导入</el-button>
      </template>
    </el-dialog>

    <!-- ============ 提示词与规则微调 Dialog ============ -->
    <el-dialog v-model="specVisible" title="提示词与规则微调" width="1160" top="5vh"
               :close-on-click-modal="false" class="spec-dialog">
      <!-- 角色图三视图模板（独立块：角色图默认就是三视图——要求全文拼进提示词并显示，2026-11-29） -->
      <div class="tv-block">
        <div class="sec-t">
          角色图 · 三视图要求模板
          <el-tag size="small" :type="tvIsDefault ? 'info' : 'warning'" effect="plain">
            {{ tvIsDefault ? '内置默认' : '已微调' }}
          </el-tag>
          <span class="dim-note">默认拼在角色图提示词全文之后——生成台预填与批量出图同源生效；清空保存 = 不拼接</span>
          <span class="head-actions" style="margin-left:auto">
            <el-button size="small" :disabled="tvSaving" @click="resetTvTemplate">还原默认</el-button>
            <el-button size="small" type="primary" :loading="tvSaving" @click="saveTvTemplate">保存模板</el-button>
          </span>
        </div>
        <el-input v-model="tvDraft" type="textarea" :rows="4" class="spec-sys"
                  placeholder="THREE-VIEW CHARACTER MODEL SHEET …（留空 = 不拼接三视图要求）" />
      </div>

      <!-- 分镜宫格模板（独立块：每段一张自适应宫格图的出图指令全文，2026-11-30 关键帧退役） -->
      <div class="tv-block">
        <div class="sec-t">
          分镜宫格 · 出图模板（全局）
          <el-tag size="small" :type="gridTplIsDefault ? 'info' : 'warning'" effect="plain">
            {{ gridTplIsDefault ? '内置默认' : '已微调' }}
          </el-tag>
          <span class="dim-note">每段一张自适应分镜宫格图——LLM 先出 panel 镜头规划，本模板作为出图指令全文（分段剧情/panel 计划由程序拼装追加）；清空保存 = 回退内置默认</span>
          <span class="head-actions" style="margin-left:auto">
            <el-button size="small" :disabled="gridTplSaving" @click="resetGridTemplate">还原默认</el-button>
            <el-button size="small" type="primary" :loading="gridTplSaving" @click="saveGridTemplate">保存模板</el-button>
          </span>
        </div>
        <el-input v-model="gridTplDraft" type="textarea" :rows="8" class="spec-sys"
                  placeholder="ADAPTIVE CINEMATIC STORYBOARD GRID …（分段剧情与 panel 计划由程序自动追加在模板之后）" />
      </div>

      <div v-if="specState.phase === 'loading'" class="spec-skeleton">
        <el-skeleton animated :rows="6" />
      </div>

      <div v-else-if="specState.phase === 'error'" class="spec-err">
        <div class="spec-err-title">规格端点未就绪</div>
        <div class="spec-err-hint">{{ specState.error.hint }}</div>
        <div v-if="specState.error.detail" class="spec-err-detail">{{ specState.error.detail }}</div>
        <div class="dim-note">状态码 {{ specState.error.status || '网络不可达' }} · 打开后端日志 logs/wb.log 可查端点侧原因</div>
        <el-button type="warning" style="margin-top: 12px" @click="openSpec">重试</el-button>
      </div>

      <div v-else class="spec-cols">
        <div class="spec-left">
          <div class="col-head wb-heading">提交注册表 · {{ specState.registry.length }} 条</div>
          <div v-for="s in specState.registry" :key="s.id" class="spec-item"
               :class="{ active: specSelId === s.id }" @click="selectSpecSub(s.id)">
            <div class="spec-item-top">
              <b>{{ s.title || s.id }}</b>
              <span v-if="specSavedFlag(s.id)" class="spec-ov-tag">已微调</span>
            </div>
            <div class="dim-note">{{ s.id }} · {{ s.unit || 'whole' }} · {{ ruleCount(s) }} 规则</div>
          </div>
          <div class="dim-note" style="margin-top: 10px; line-height: 1.7">
            微调保存到 projects/_overrides/&lt;id&gt;.json，运行时生效；schema 与门命令不在微调范围。
          </div>
        </div>

        <div class="spec-right" v-if="specSel">
          <div class="spec-meta">
            <el-tag size="small" effect="plain">{{ specSel.id }}</el-tag>
            <el-tag size="small" effect="plain" type="info">unit: {{ specSel.unit || 'whole' }}</el-tag>
            <el-tag v-if="specSel.output_file" size="small" effect="plain" type="warning">→ {{ specSel.output_file }}</el-tag>
            <el-tag v-for="c in specSel.context_from || []" :key="c" size="small" effect="plain" type="success">依赖: {{ c }}</el-tag>
            <span class="dim-note">自动检查 × {{ (specSel.gates || []).length }}</span>
          </div>

          <div class="sec-t">系统提示词
            <span class="dim-note">{{ specSysSource }}</span>
            <span class="head-actions">
              <el-button size="small" :icon="RefreshLeft" @click="resetSpecSystem">还原默认</el-button>
            </span>
          </div>
          <el-input v-model="specDraft.system_prompt" type="textarea" :rows="4" class="spec-sys" />

          <div class="sec-t" style="margin-top: 14px">规则文件（原文，可编辑——保存进 rules_overrides）</div>
          <el-tabs v-model="specActiveRule" class="spec-rule-tabs">
            <el-tab-pane v-for="(orig, name) in specRules" :key="name" :name="name">
              <template #label>
                <span class="spec-tab-label" :class="{ dirty: isRuleDirty(name) }">
                  {{ shortRuleName(name) }}<i v-if="isRuleDirty(name)" class="spec-dot"></i>
                </span>
              </template>
              <div class="spec-rule-bar">
                <span class="dim-note">{{ name }} · 原文 {{ textLines(orig) }} 行</span>
                <span class="head-actions">
                  <el-tag v-if="isRuleDirty(name)" size="small" type="warning" effect="plain">已改（保存后生效）</el-tag>
                  <el-button size="small" text :icon="RefreshLeft" @click="resetRule(name)">还原原文</el-button>
                </span>
              </div>
              <el-input v-model="specDraft.rules[name]" type="textarea" :rows="14" class="spec-rule-text" />
            </el-tab-pane>
          </el-tabs>

          <div class="sec-t" style="margin-top: 14px">JSON schema（只读）
            <span class="dim-note">schema 变更走注册表文件（backend/pipeline/submissions/registry.json），不走此处</span>
          </div>
          <pre class="spec-schema">{{ specSchemaText }}</pre>

          <div class="spec-foot">
            <span class="dim-note">保存 = 系统提示词全文 + 改动过的规则文件（未改不下发）。</span>
            <span class="foot-spacer"></span>
            <el-button type="primary" :icon="CircleCheckFilled" :loading="specSaving" @click="saveSpec">保存微调</el-button>
          </div>
        </div>
        <div class="spec-right" v-else>
          <WbEmpty title="没有可微调的提交" hint="注册表为空——检查 backend/pipeline/submissions/registry.json。" />
        </div>
      </div>
    </el-dialog>

  </div>
</template>

<script setup>
/* 分镜导演台（Rev.3.0 交互结构重设计）——信息架构：故事信息降级为导航、资产信息收缩为辅助、镜头操作为主角。
 *
 * 页面结构（§二线框）：
 * - 顶部分区：标题区（H1 + 项目副行）→ 进度行（context.progress 五段语义色 + 项目已保存徽标）
 *   → 四页签（剧本 | 分镜 | 视频生成 | 审片成片，默认分镜）→ 次级工具行（规则/物料包收进「更多工具」下拉）；
 * - 左栏 = 纯导航树：集列表（EP{NN} · 关键帧 x/y（可选） · 段数 · 秒数，展开情节卡详情）→ 场次列表（点击过滤画布）
 *   → 「本集资产与调度」折叠块（人物/场景/crowdPlan）；
 * - 中央（分镜页签）= 视频段大卡纵向堆叠：头行状态徽标 + 副行（秒/切数）+ 切镜清单（点切镜 → 检查器定位）
 *   + 卡上主按钮（生成当前视频段 = 打开生成台预填，确认前零模型调用）；默认自动选中第一个待处理段；
 * - 右栏 = 镜头检查器：六组整体保留（画面/摄影可编辑 → segPatch；声音/参考/生成/剧情只读），
 *   头部加强（关键帧预览回显 + 生成信息 + 编辑提示词/查看历史版本入口）；
 * - 底部时间轴/连续性已移除（2026-11-28 用户定案：无用）。
 *
 * 业务逻辑全部保留（原四模式映射进页签）：bench=分镜 / script=剧本 / video=补齐队列+链式生成+合成 / review=审片成片。
 * 数据源 = store.library（全站唯一源 reactive）+ GET /api/arrange/:pid/context（顶部分区与集列表）
 * + GET h3plan（成片/提示词/上限）+ review node 三态；生成完成后 store.updateAsset 局部回填。 */
import { ref, reactive, computed, watch, onUnmounted, nextTick, h } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage, ElMessageBox, ElButton } from 'element-plus'
import { Document, Picture, VideoCamera, VideoPlay, VideoPause, CircleCheckFilled,
         Download, RefreshLeft, Upload, FolderOpened, MagicStick, MoreFilled, Clock,
         ArrowDown, ArrowUp } from '@element-plus/icons-vue'
import { api, notifyError, errorText, errorCopy, pollJob, mediaUrl, mediaStreamUrl } from '../api'
import ExportCenter from '../components/ExportCenter.vue'
import { projectStore as store, library, currentName, setCurrent, initStore,
         loadLibrary, refreshLibraryQuiet, updateAsset } from '../store/project'
import GenerationWorkbench from '../components/generation/GenerationWorkbench.vue'
import MentionEditor from '../components/generation/MentionEditor.vue'

const router = useRouter()
const route = useRoute()
initStore()   // 确保项目下拉列表就绪（与 App.vue 共享同一次引导请求）

/* ---------- 统一生成台（方案 G0+G1） ----------
 * 「生成视频段」= 链式工作台（h3plan 段清单 + 每段状态/锚点依赖，勾选范围=本集，确认=runH3Chain）；
 * 剧本模式每段行「生成 H3」= 单镜 VideoTaskForm（确认=runH3Shot）。
 * 打开生成台零模型调用——确认生成前不碰引擎。 */
const gw = ref(null)
function openChainWorkbench() {
  if (library.demo) { ElMessage.warning('当前是内置演示数据（后端未启动）——启动后端后才能生成'); return }
  gw.value.open({
    type: 'video-chain',
    pid: pid.value,
    ep: currentEp.value != null ? Number(currentEp.value) : null,
    title: `连续生成视频段${currentEp.value != null ? ` · 第 ${currentEp.value} 集` : ' · 全部段'}`,
  })
}
function openShotH3(sh) {
  if (library.demo) { ElMessage.warning('当前是内置演示数据（后端未启动）——启动后端后才能生成'); return }
  gw.value.open({
    type: 'video',
    pid: pid.value,
    shotId: sh.segId,          // H3 生成单元 = 段（段内各切共用一段视频）
    title: `生成视频段 · ${sh.segId}（${sh.segCuts} 切）`,
  })
}
function onGwDone(d) {
  // H3 段落正式位 videos/<shotId>.mp4——library 无视频字段，无需回填；提示合成入口即可
  if (d && (d.type === 'video' || d.type === 'video-chain')) {
    ElMessage.success('视频段已落 videos/ 正式位——可用「合成已有段」出成片')
    if (viewMode.value === 'review') loadBenchPlan()   // 审片页返工完成后：刷新段视频态（videoExists）
  }
}

/* 项目维度：全局唯一来源 = projectStore；页面只负责 URL ↔ store 双向同步 */
const pid = computed(() => store.pid)

/* ---------- 统一空态组件（与资料库同款）：发生了什么 + 为什么 + 下一步 ---------- */
const WbEmpty = {
  name: 'WbEmpty',
  props: { title: String, hint: String, actionText: String, tone: { type: String, default: 'neutral' } },
  emits: ['action'],
  setup(props, { emit }) {
    return () => h('div', { class: 'wb-empty' + (props.tone === 'warn' ? ' is-warn' : '') }, [
      h('div', {
        class: 'wb-empty-icon',
        innerHTML: '<svg viewBox="0 0 48 48" width="44" height="44"><rect x="6" y="10" width="36" height="28" rx="4" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M6 20 h36" stroke="currentColor" stroke-width="2.4"/><circle cx="24" cy="30" r="6" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M24 26 v8 M20 30 h8" stroke="currentColor" stroke-width="2"/></svg>',
      }),
      h('div', { class: 'wb-empty-title' }, props.title),
      props.hint ? h('div', { class: 'wb-empty-hint' }, props.hint) : null,
      props.actionText
        ? h(ElButton, { type: props.tone === 'warn' ? 'warning' : 'primary', plain: props.tone !== 'warn', class: 'wb-empty-btn', onClick: () => emit('action') }, () => props.actionText)
        : null,
    ])
  },
}

function reloadCurrent() {
  loadLibrary(store.pid)
}
function goPipeline() {
  router.push('/pipeline/' + store.pid)
}
/* 项目切换唯一入口 = 全局 store；URL 由 store watcher 对齐 */
function switchProject(p) {
  if (p) setCurrent(p)
}

/* ---------- 名称映射（全站唯一源 store.library） ---------- */
const charById = computed(() => Object.fromEntries(library.characters.map(c => [c.id, c])))
const sceneById = computed(() => Object.fromEntries(library.scenes.map(s => [s.id, s])))
const charName = id => (charById.value[id] || {}).name || id
const sceneName = id => (sceneById.value[id] || {}).name || id
const propById = computed(() => Object.fromEntries((library.props || []).map(p => [p.id, p])))
const propName = id => (propById.value[id] || {}).name || id
/* 自由叙述文本里的内部编号 → 可读名字（数据存编号、界面看名字）。
   只用于 action/shot 等叙述文本；结构化字段与台词原文不走这里。 */
const resolveNames = t => String(t ?? '').replace(
  /(?<![A-Za-z0-9_-])([CSP]\d{2,3})(?![A-Za-z0-9_-])/g,
  (_, id) => id[0] === 'C' ? charName(id) : id[0] === 'S' ? sceneName(id) : propName(id)
)
/** 引用 chip 状态点：该角色/场景在资料库里是否已有图（生成完成 updateAsset 后立即反映） */
const refDone = (kind, id) => {
  const a = kind === 'character'
    ? library.characters.find(c => c.id === id || c.name === id)
    : library.scenes.find(s => s.id === id)
  return !!a && !!(a.image && a.image.file)
}
/** chip → 资料库定位（带 tab 直落对应页签并滚动高亮该卡）。
 *  首帧降级定稿：资料库「分镜首帧」页签已移除——关键帧 id 不再带 tab（角色/场景定位不受影响）。 */
function goCard(id) {
  const tab = /^C/i.test(id) ? 'char' : /^S/i.test(id) ? 'scene' : ''
  router.push({ path: '/library/' + pid.value, query: tab ? { card: id, tab } : { card: id } })
}

/* ==================================================================
   顶部分区（Rev.3.0）：一次拿全 GET /api/arrange/{pid}/context?ep=N
   （progress 五段 / episodes 集行 / project 出生设定）；选集按需 refetch（ep 参数）。
   失败诚实降级：进度行退化为提示文案（不假装数据），集行计数回退 library 派生值。
   ================================================================== */
const ctx = reactive({ loaded: false, failed: false, project: null, progress: null, episodes: [], scenes: [] })
async function loadCtx() {
  if (!pid.value || library.demo) { ctx.loaded = true; ctx.failed = false; ctx.progress = null; ctx.episodes = []; return }
  try {
    const d = await api.arrangeContext(pid.value, currentEp.value != null ? currentEp.value : undefined)
    ctx.project = d.project || null
    ctx.progress = d.progress || null
    ctx.episodes = d.episodes || []
    ctx.scenes = d.scenes || []
    ctx.loaded = true
    ctx.failed = false
  } catch { ctx.failed = true; ctx.progress = null }
}
// watch 在下方「currentEp」声明之后挂载（immediate 回调引用它——避免 TDZ）

/* 副行：妹妹来自日本 / EP01 / 9:16 / 2 分钟（context.project 优先，缺省段位诚实省略） */
const headAspect = computed(() => (ctx.project && ctx.project.aspect) || library.project.aspect || '')
const headMinutes = computed(() => {
  const m = ctx.project && ctx.project.minutesPerEpisode
  return m != null ? Number(m) : (library.project.minutesPerEpisode != null ? Number(library.project.minutesPerEpisode) : '')
})

/* 进度行：五段语义色（绿=完成 黄=需复核 蓝=进行中 红=失败 灰=未开始） */
const PROG_RAW_LABEL = { pending: '未开始', done: '已完成', gate_fail: '质量门未过', error: '执行失败' }
function progLabel(v) { return PROG_RAW_LABEL[v] || v || '未开始' }
function progClass(v) {
  const s = String(v || '')
  if (s === 'done' || /已确认|已完成|已合成/.test(s)) return 'ok'
  if (/需复核|要复核/.test(s)) return 'warn'
  if (/编辑中|生成中/.test(s)) return 'run'
  if (/gate_fail|error/.test(s)) return 'err'
  return 'todo'
}
const progressChips = computed(() => {
  const p = ctx.progress
  if (!p) return []
  return [
    { key: 'script', label: '剧本' + progLabel(p.script), cls: progClass(p.script) },
    { key: 'assets', label: '资产' + progLabel(p.assets), cls: progClass(p.assets) },
    { key: 'storyboard', label: '分镜' + progLabel(p.storyboard), cls: progClass(p.storyboard) },
    { key: 'video', label: '视频' + progLabel(p.video), cls: progClass(p.video) },
    { key: 'final', label: '成片' + progLabel(p.final), cls: progClass(p.final) },
  ]
})

/* 「项目已保存」徽标：检查器有未保存编辑（草稿 diff 非空）→ 黄；否则绿 */
const unsavedEdits = computed(() => benchDirty.value)

/* 次级工具行：「更多工具」下拉命令分发（导出/导入已移到顶部「导出中心」） */
function onToolCommand(cmd) {
  if (cmd === 'spec') openSpec()
  else if (cmd === 'library') router.push('/library/' + store.pid)
}

/* ==================================================================
   左栏导航（Rev.3.0）：集列表一行一集（EP{NN} · 关键帧 x/y（可选） · 段数 · 秒数），
   情节卡详情（钩子/悬念/梗概）收进集行展开区；计数优先 context.episodes，
   缺失时回退 library 派生值（frames/shots）。首帧降级定稿：关键帧计数仅信息展示（可选锚定回显）。
   ================================================================== */
const episodesAll = computed(() => library.episodes || [])
const currentEp = ref(null)
const epExpand = reactive({})       // 集行展开区（情节卡详情）
const assetOpen = ref([])           // 「本集资产与调度」折叠块（默认收起）
const currentEpData = computed(() => episodesAll.value.find(e => e.ep === currentEp.value) || null)

/* 顶部分区数据：进度/副行/集行计数（选集按需 refetch ep 参数；挂载在 currentEp 声明之后） */
watch([() => library.phase, () => store.pid, currentEp], () => loadCtx(), { immediate: true })

/** 本集段数 / 秒数 / 成片数（library.shots 派生——context 缺失时的回退与全量刷新源） */
const segsByEp = computed(() => {
  const m = {}
  for (const x of (library.shots || [])) {
    const segs = (x.segments || []).filter(s => s.cuts && s.cuts.length)
    if (segs.length) m[x.ep] = (m[x.ep] || []).concat(segs)
  }
  return m
})
function epSegMeta(epNo) {
  const segs = segsByEp.value[epNo] || []
  const secs = Math.round(segs.reduce((t, s) => t + (s.cuts || []).reduce((a, c) => a + (Number(c.seconds) || 0), 0), 0) * 10) / 10
  const videos = segs.filter(s => !!benchPlanBy.value[String(s.id)]?.videoExists).length
  return { segments: segs.length, seconds: secs, videos }
}
/** 左栏集行：outline 全集 ∪ context 计数（firstFrames "x/y"），详情字段来自情节卡 */
const epNavRows = computed(() => {
  const ctxBy = Object.fromEntries((ctx.episodes || []).map(e => [e.ep, e]))
  return episodesAll.value.map(e => {
    const c = ctxBy[e.ep]
    const meta = epSegMeta(e.ep)
    let framesDone, framesTotal
    if (c && c.firstFrames) {
      const m = /^(\d+)\/(\d+)$/.exec(String(c.firstFrames))
      if (m) { framesDone = Number(m[1]); framesTotal = Number(m[2]) }
    }
    if (framesTotal == null) { framesTotal = epFrameTotal(e.ep); framesDone = epDone(e.ep) }
    return {
      ep: e.ep,
      framesDone, framesTotal,
      segments: c ? c.segments : meta.segments,
      seconds: c ? c.seconds : meta.seconds,
      videos: c ? c.videos : meta.videos,
      hook: e.hook, suspense: e.suspense, synopsis: e.synopsis,
      hasDetail: !!(e.hook || e.suspense || e.synopsis),
    }
  })
})

const framesByEp = computed(() => {
  const m = {}
  for (const f of library.grids) (m[f.ep] = m[f.ep] || []).push(f)
  return m
})
const epFrameTotal = epNo => (framesByEp.value[epNo] || []).length
const epDone = epNo => (framesByEp.value[epNo] || []).filter(f => f.file).length

function selectEp(n) { currentEp.value = n }

/** 集行点击（2026-11-28 用户定案：箭头按钮移除）——选为当前集 + 有详情的集自动展开/收起 */
function epRowClick(row) {
  if (currentEp.value !== row.ep) selectEp(row.ep)
  if (row.hasDetail) epExpand[row.ep] = !epExpand[row.ep]
}
/* 数据就绪 / 切项目后：自动选中第一集（有分镜的集优先） */
watch(() => library.phase, p => {
  if (p !== 'ready') return
  const eps = episodesAll.value
  if (!eps.length) { currentEp.value = null; return }
  if (eps.some(e => e.ep === currentEp.value)) return
  const withShots = eps.find(e => epFrameTotal(e.ep))
  currentEp.value = (withShots || eps[0]).ep
}, { immediate: true })

/* ==================================================================
   关键帧补齐队列（可选辅助，非必经步骤）：只列本集未生成首图的关键帧（!file），
   逐张串行 imgqueue frame——直接生成模式无需先补关键帧（人物/场景参考即可）。
   完成后 store.updateAsset 局部回填 → 生成台 keyframeFile 回显同步点亮。
   ================================================================== */
const viewMode = ref('bench')   // 三页签（2026-11-28 合并）：bench=分镜(默认，含批量生成) / script=剧本 / review=审片成片（含合成/重生成）
/* ---------- H3 出片（真调 compose.compose，job 化）：ffmpeg 拼接 + 配音铺轨 → faststart mp4 ---------- */
const h3Visible = ref(false)
const h3Ep = ref(1)
const composeRunning = ref(false)
function openH3() {
  if (currentEp.value) h3Ep.value = currentEp.value
  h3Visible.value = true
}
async function confirmH3() {
  if (composeRunning.value || !pid.value) return
  h3Visible.value = false
  composeRunning.value = true
  try {
    const r = await api.runCompose(pid.value, h3Ep.value)
    const job = await pollJob(r.job_id)
    if (job.status === 'error') {
      notifyError(job.error || {}, '出片失败')
      return
    }
    const res = job.result || {}
    const extra = (res.missing && res.missing.length) ? `\n\n超上限拒收：\n${res.missing.join('\n')}` : ''
    ElMessageBox.alert(`成片：${res.final}\n视频段 ${res.segments} 段 · 配音 ${res.voice_lines} 行 · ${res.seconds}s${extra}`,
      '出片完成', { confirmButtonText: '知道了' })
  } catch (e) {
    if (e && typeof e === 'object') notifyError(e, '出片失败')
    else ElMessage.error(`出片失败：${errorText(e)}`)
  } finally {
    composeRunning.value = false
  }
}

/* ==================================================================
   外部物料回填（导出已移到顶部「导出中心」组件；导入回填 pipeline.exim 留在此页）
   ================================================================== */
const importVisible = ref(false)
const importing = ref(false)
const importText = ref('')
const importFileName = ref('')
const importFileEl = ref(null)

function openImport() {
  importText.value = ''
  importFileName.value = ''
  importVisible.value = true
}
function onImportFile(ev) {
  const file = ev.target && ev.target.files && ev.target.files[0]
  if (!file) return
  importFileName.value = file.name
  const reader = new FileReader()
  reader.onload = () => { importText.value = String(reader.result || '') }
  reader.onerror = () => ElMessage.error('读取文件失败')
  reader.readAsText(file, 'utf-8')
  ev.target.value = ''          // 允许重复选择同一文件
}
async function doImport() {
  let bundle
  try {
    bundle = JSON.parse(importText.value)
  } catch (e) {
    ElMessage.error('不是合法 JSON：' + (e && e.message ? e.message.slice(0, 120) : '解析失败'))
    return
  }
  importing.value = true
  try {
    const r = await api.importBundle(pid.value, bundle)
    const a = (r && r.applied) || {}
    const n = (a.characters || 0) + (a.scenes || 0) + (a.props || 0) + (a.frames || 0) + (a.voice_lines || 0)
    const parts = []
    if (a.characters) parts.push(`角色图 ${a.characters}`)
    if (a.scenes) parts.push(`场景图 ${a.scenes}`)
    if (a.props) parts.push(`道具图 ${a.props}`)
    if (a.frames) parts.push(`关键帧 ${a.frames}`)
    if (a.voice_lines) parts.push(`配音 ${a.voice_lines}`)
    const ov = Object.entries((r && r.overrides) || {}).filter(([, v]) => v).map(([k]) => k)
    ElMessage.success(`导入完成：回填 ${n} 项（${parts.join(' / ') || '无变化'}）`
      + (ov.length ? `；内容覆盖已过质量门：${ov.join('、')}` : ''))
    importVisible.value = false
    await refreshLibraryQuiet(store.pid)          // 导入成功：全站 reactive 同步（chip/队列/剧本模式立即反映）
  } catch (e) {
    notifyError(e, '导入物料包失败')
  } finally {
    importing.value = false
  }
}

/* ==================================================================
   剧本模式：台词 ↔ 分镜台本比对（script.json flow ↔ storyboard.json cuts）
   认领：cut.beats 显式认领（1-based 第几拍）；契约缺 beats 回退文本匹配。
   台词秒数校验：认领台词字数 ÷ charsPerSecond，超镜秒红标。
   ================================================================== */
const scriptParams = computed(() => (library.script && library.script.params) || {})
const scriptEp = computed(() => ((library.script && library.script.episodes) || []).find(e => e.ep === currentEp.value) || null)
const scriptScenes = computed(() => (scriptEp.value && scriptEp.value.scenes) || [])
/* 场次选择按**序号**（script scenes 里美术场景 id 可合法重复——同一场景拍多场戏；
 * sceneId 只是美术设定引用，场次身份 = ep 内 1-based 序号）。 */
const scriptSceneIdx = ref(0)
const scriptScene = computed(() => scriptScenes.value[scriptSceneIdx.value] || scriptScenes.value[0] || null)
const dupSceneId = (list, sid) => list.filter(s => s.sceneId === sid).length > 1
watch(scriptScenes, list => {
  if (scriptSceneIdx.value >= list.length) scriptSceneIdx.value = 0
}, { immediate: true })

/** 本幕分镜段：storyboard segments 按场归段（sceneId 后端已按 sceneIndex join 回来；旧数据回退 sceneIndex 匹配）。
 *  storyboard.json 的 episodes 可能按段分多条（同 ep 多条目）→ 合并全部 segments 再按场过滤。 */
const sceneSegs = computed(() => {
  const target = scriptScene.value
  if (!target) return []
  const idx = scriptScenes.value.findIndex(s => s === target) + 1            // 1-based 场次序（唯一身份）
  const allSegs = (library.shots || []).filter(x => x.ep === currentEp.value)
    .flatMap(x => x.segments || [])
  // 分组键 = sceneIndex（场次序）；sceneId 只是美术场景引用（合法重复），不能当场次键
  return allSegs.filter(sg => (sg.sceneIndex || 0) === idx
    || (!sg.sceneIndex && sg.sceneId && sg.sceneId === target.sceneId))
})
 /** 台本行 = 段内 cuts（key = 段号-cNN，与 imgqueue 关键帧 id 完全一致）。
 *  segId/segCuts：所属段（h3plan shotId 是段级 id——「生成 H3」按段生成，段内各切共用一段视频）。 */
const sceneShots = computed(() => sceneSegs.value.flatMap(sg =>
  (sg.cuts || []).map((c, ci) => ({ ...c, key: `${sg.id}-c${String(ci).padStart(2, '0')}`,
                                    segId: sg.id, segCuts: (sg.cuts || []).length }))))

const activeBeat = ref(null)
const activeShot = ref(null)

const SIZE_TIERS = [
  { value: 'extreme-wide', label: '大远景' },
  { value: 'wide', label: '全景' },
  { value: 'medium', label: '中景' },
  { value: 'close', label: '近景' },
  { value: 'extreme-close', label: '特写' },
]
const sizeLabel = s => (SIZE_TIERS.find(t => t.value === s) || {}).label || s || '—'

function normText(t) { return String(t ?? '').replace(/\s+/g, '') }
function lcsLen(a, b) {
  let best = 0
  let prev = new Array(b.length + 1).fill(0)
  for (let i = 1; i <= a.length; i++) {
    const cur = new Array(b.length + 1).fill(0)
    for (let j = 1; j <= b.length; j++) {
      cur[j] = a[i - 1] === b[j - 1] ? prev[j - 1] + 1 : 0
      if (cur[j] > best) best = cur[j]
    }
    prev = cur
  }
  return best
}
const CLAIM_LCS_MIN = 4
function beatClaimedBy(beat, idx, shot) {
  const beats = (shot.beats || []).map(Number).filter(Number.isFinite)
  if (beats.length) return beats.includes(idx + 1)          // 显式认领（1-based 节拍号）
  if (beat.speaker) return normText(shot.dialogue).includes(normText(beat.line))   // 回退：台词子串
  const a = normText(beat.action), b = normText(shot.shot || shot.action)
  if (!a || !b) return false
  return b.includes(a) || lcsLen(a, b) >= CLAIM_LCS_MIN     // 回退：动作文本匹配
}
const beatClaims = computed(() => {
  const flow = scriptScene.value ? scriptScene.value.flow : []
  return flow.map((b, i) => sceneShots.value.filter(sh => beatClaimedBy(b, i, sh)))
})
function shotClaims(sh) {
  const flow = scriptScene.value ? scriptScene.value.flow : []
  const out = []
  flow.forEach((b, idx) => { if (beatClaimedBy(b, idx, sh)) out.push({ beat: b, idx }) })
  return out
}
function dialogueSecs(sh) {
  const cps = scriptParams.value.charsPerSecond || 4.5
  const chars = shotClaims(sh).filter(c => c.beat.speaker).reduce((t, c) => t + (c.beat.line || '').length, 0)
  return chars / cps
}
const dialogueOver = sh => Math.max(0, dialogueSecs(sh) - (sh.seconds || 0))

const sceneSeconds = computed(() => sceneShots.value.reduce((t, s) => t + (s.seconds || 0), 0))
const sceneBudget = computed(() => {
  if (!scriptScene.value) return 0
  const p = scriptParams.value
  const cps = p.charsPerSecond || 4.5
  const act = p.actionSeconds ?? 2.5
  return scriptScene.value.flow.reduce((t, b) => t + (b.speaker ? (b.line || '').length / cps : act), 0)
})
const budgetRatio = computed(() => (sceneBudget.value ? sceneSeconds.value / sceneBudget.value : 0))
const budgetPct = computed(() => Math.min(100, budgetRatio.value * 100))
const budgetState = computed(() => {
  if (!sceneShots.value.length || !sceneBudget.value) return 'none'
  const tol = scriptParams.value.tolerance ?? 0.15
  const r = budgetRatio.value
  if (r >= 1 - tol && r <= 1 + tol) return 'ok'
  if (r >= 1 - 2 * tol && r <= 1 + 2 * tol) return 'warn'
  return 'bad'
})
const budgetLabel = computed(() => {
  const diff = sceneSeconds.value - sceneBudget.value
  if (budgetState.value === 'none') return '本幕未分镜'
  const d = (diff >= 0 ? '+' : '-') + Math.abs(diff).toFixed(1) + 's'
  return budgetState.value === 'ok' ? `贴合预算 ${d}` : diff > 0 ? `超预算 ${d}` : `欠 ${Math.abs(diff).toFixed(1)}s`
})
const tolStyle = computed(() => {
  const tol = scriptParams.value.tolerance ?? 0.15
  const left = Math.max(0, (1 - tol) * 100)
  const width = Math.min(100, (1 + tol) * 100) - left
  return { left: left + '%', width: width + '%' }
})
function flowRowCls(i) {
  const n = (beatClaims.value[i] || []).length
  const hot = activeBeat.value === i
    || (activeShot.value != null && n > 0 && beatClaims.value[i].some(s => s.key === activeShot.value))
  return { 'is-claimed': n === 1, 'is-unclaimed': n === 0, 'is-dup': n > 1, 'is-hot': hot }
}
function shotRowCls(sh) {
  const hot = activeShot.value === sh.key
    || (activeBeat.value != null && (beatClaims.value[activeBeat.value] || []).some(s => s.key === sh.key))
  return { 'is-hot': hot }
}
function scrollCol(sel, el) {
  /* 容器内居中滚动（不用 scrollIntoView——它会把整页也滚走） */
  const c = document.querySelector(sel)
  if (!c || !el) return
  const delta = el.getBoundingClientRect().top - c.getBoundingClientRect().top
  const target = c.scrollTop + delta - c.clientHeight / 2 + el.clientHeight / 2
  c.scrollTo({ top: Math.max(0, target), behavior: 'smooth' })
}
function onBeatClick(i) {
  activeBeat.value = activeBeat.value === i ? null : i
  if (activeBeat.value == null) return
  const first = (beatClaims.value[i] || [])[0]          // 点节拍 → 右侧首个对应镜头自动定位
  if (first) scrollCol('.script-block .shot-scroll', document.getElementById('shotrow-' + first.key))
}
function onShotClick(sh) {
  activeShot.value = activeShot.value === sh.key ? null : sh.key
  if (activeShot.value == null) return
  const first = (shotClaims(sh) || [])[0]               // 点镜头 → 左侧首个对应节拍自动定位
  if (first) scrollCol('.script-block .flow-list', document.getElementById('beatrow-' + first.idx))
}
function focusShot(key) {
  activeShot.value = key
  const el = document.getElementById('shotrow-' + key)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
}
function focusBeat(idx) {
  activeBeat.value = idx
  const el = document.getElementById('beatrow-' + idx)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
}
watch([scriptSceneIdx, currentEp, viewMode], () => { activeBeat.value = null; activeShot.value = null })

/* ==================================================================
   镜头工作台（2026-11-28 文档版）：左段导航 + 中央编辑区（画面预览/按切编辑）+ 右检查器标签页。
   数据源 = store.library.shots（段/切全字段，reactive）+ GET h3plan（成片/提示词/上限/参考图）
   + review node 态（key = 段 id，与资产键空间不冲突）。
   纪律：所有编辑经 PATCH /api/storyboard/:pid/segment/:seg_id（api.segPatch）——UI 不提供 JSON 文本域；
   「生成 H3」只打开生成台（确认前零模型调用）；h3PromptSet 二次确认后才写。
   ================================================================== */
const CAMERA_OPTIONS = ['Static Shot', 'Push In', 'Pull Back', 'Pan Left', 'Pan Right', 'Tilt', 'Tracking', 'Handheld']
const SIZE_OPTIONS_CN = ['大远景', '远景', '全景', '中景', '近景', '特写']
const SIZE_CLASS_CN = { '大远景': 'extreme-wide', '远景': 'wide', '全景': 'wide', '中景': 'medium', '近景': 'close', '特写': 'extreme-close' }
/** 景别 chip 色级：英文枚举直用，中文景别映射到同级色（未识别归中景绿） */
function sizeClass(s) {
  if (SIZE_TIERS.some(t => t.value === s)) return s
  return SIZE_CLASS_CN[s] || 'medium'
}

const benchPlan = ref({ maxShotSeconds: null, shots: [] })   // GET h3plan（成片/提示词就绪态数据源）
const benchSelId = ref('')
const inspTab = ref('prompt')         // 检查器标签（prompt | refs | gen）
/* P1-02（审查报告）：检查器可折叠——收起后中央画布占满；localStorage 记忆 */
const inspCollapsed = ref(localStorage.getItem('wb_insp_collapsed') === '1')
// 导演台工作区重构（2026-11-29 用户定案）：左右面板独立折叠 + 切镜紧凑卡 + 提示词预览/全屏分离
const navCollapsed = ref(localStorage.getItem('wb_nav_collapsed') === '1')
watch(navCollapsed, v => localStorage.setItem('wb_nav_collapsed', v ? '1' : '0'))
const expandedCut = ref(0)             // 当前展开编辑的切镜（-1=全部收起）；其余切为紧凑摘要卡
const promptFull = ref(false)          // 提示词全屏编辑模式（大窗，避免长文本挤在窄栏）
watch(inspCollapsed, v => { localStorage.setItem('wb_insp_collapsed', v ? '1' : '0') })

/* P1-09 参考素材缩略图分组：charRefs/sceneRefs/styleRefs → 统一渲染（缺图走 el-image error 槽） */
const benchRefGroups = computed(() => {
  const plan = (benchSel.value.plan || {})
  const out = []
  if ((plan.charRefs || []).length) out.push({ title: '人物图', files: plan.charRefs.map(String) })
  if ((plan.sceneRefs || []).length) out.push({ title: '场景图', files: plan.sceneRefs.map(String) })
  if ((plan.styleRefs || []).length) out.push({ title: '风格锚（只转风格）', files: plan.styleRefs.map(String) })
  return out
})
const beatSaving = reactive({})       // 剧情节拍逐拍保存态
const assembleRunning = ref(false)    // 程序拼装进行态
const benchSavedFlash = ref(false)                           // 保存成功后的「需复核」标黄提示
const benchSaving = ref(false)
const benchPrompt = reactive({ open: false, loading: false, running: false, text: '', base: '', saved: false, refined: false, err: '', source: 'none' })
const benchDirtyPrompt = computed(() => benchPrompt.text !== benchPrompt.base)

/* 终稿 @ 引用池（MentionEditor 数据源）：项目内有图的角色/场景/道具 */
const benchMentionPool = computed(() => {
  const pool = []
  const withImg = (kind, list) => {
    for (const a of (list || [])) {
      const file = (a.image && a.image.file) || ''
      if (!file) continue
      pool.push({ kind, label: a.name || a.id, id: a.id || '', file, key: kind + ':' + (a.id || a.name) })
    }
  }
  withImg('character', library.characters)
  withImg('scene', library.scenes)
  withImg('prop', library.props)
  return pool
})
const benchDraft = reactive({ soundscape: '', cuts: [] })

const benchPlanBy = computed(() => Object.fromEntries((benchPlan.value.shots || []).map(s => [String(s.shotId), s])))

/** 本集全部段 → 镜头卡（library.shots 段 + h3plan 状态合并；library reactive 即时反映编辑回填） */
const benchCards = computed(() => (library.shots || []).filter(x => x.ep === currentEp.value)
  .flatMap(x => x.segments || []).map(sg => {
    const cuts = sg.cuts || []
    const plan = benchPlanBy.value[String(sg.id)] || {}
    const gridRow = (library.grids || []).find(x => x.id === sg.id)
    const total = Math.round(cuts.reduce((t, c) => t + (Number(c.seconds) || 0), 0) * 10) / 10
    return {
      sg,
      cuts,
      plan,
      total,
      gridImage: (gridRow && gridRow.file) || plan.gridImage || '',
      size: (cuts[0] || {}).size || '',
      action: (cuts[0] || {}).frame || (cuts[0] || {}).shot || '',
      videoExists: !!plan.videoExists,
      promptReady: !!plan.promptReady,
      h3PromptAssembled: plan.h3PromptAssembled || sg.h3Prompt || '',   // 批次②-A：程序拼装版兜底
      overLimit: !!plan.overLimit,
    }
  }))

const benchSceneGroups = computed(() => {
  const out = []
  for (const card of benchCards.value) {
    const key = card.sg.sceneId || '_none'
    let g = out.find(x => x.key === key)
    if (!g) { g = { key, sceneId: card.sg.sceneId || '', cards: [], secs: 0 }; out.push(g) }
    g.cards.push(card)
    g.secs = Math.round((g.secs + card.total) * 10) / 10
  }
  return out
})
const benchTotalSecs = computed(() => Math.round(benchCards.value.reduce((t, c) => t + c.total, 0) * 10) / 10)
const benchMaxShot = computed(() => {
  const m = benchPlan.value && benchPlan.value.maxShotSeconds
  if (m != null) return Number(m)
  const p = library.project || {}
  return p.maxShotSeconds != null ? Number(p.maxShotSeconds) : null
})

/** 切镜清单 → 检查器定位的高亮下标（先声明：immediate watch 会引用） */
const focusCutIdx = ref(null)

/** 进入工作台/审片页/换集/换项目：拉 h3plan（成片+提示词态）与导演三态；重置选中 */
let _assembleAllTried = ''    // 项目 pid → 本次会话已尝试过自动补齐（防重复触发）
/** 自动补齐拼装提示词（2026-11-28「所有分镜全部自动生成」）：
 *  分镜阶段完成时后端已全量落盘；存量项目（分镜先于该功能生成）缺行时进页静默补一次。 */
async function autoAssembleAll(pid_) {
  if (!pid_ || library.demo || _assembleAllTried === pid_) return
  _assembleAllTried = pid_
  const shots = benchPlan.value.shots || []
  if (shots.length && shots.some(s => !s.promptReady)) {
    try { await api.h3PromptAssembleAll(pid_) } catch { /* 静默：下次进页再试 */ }
    loadBenchPlan()
  }
}

async function loadBenchPlan() {
  if (viewMode.value !== 'bench' && viewMode.value !== 'review') return
  if (!pid.value || library.demo) { benchPlan.value = { maxShotSeconds: null, shots: [] }; return }
  try {
    benchPlan.value = await api.h3Plan(pid.value)
    autoAssembleAll(pid.value)
  }
  catch { benchPlan.value = { maxShotSeconds: null, shots: [] } }   // h3plan 不可达：卡序列仍可用（library 数据）
}
/* P0-01：kfState 必须在此 immediate watcher 之前声明（loadKeyframes 会立即访问它） */
const kfState = ref(null)
watch([viewMode, currentEp], () => {
  benchSelId.value = ''
  benchSavedFlash.value = false
  focusCutIdx.value = null
  loadBenchPlan()
  loadKeyframes()               // 导演台关键帧计划徽章（2026-11-28：关键帧/H3 提示词入口在导演台）
  nextTick(autoSelectPending)   // Rev.3.0：换集/进分镜页 → 默认选中第一个待处理段（检查器非空）
}, { immediate: true })

/* ---------- 场次过滤（左栏场次列表 → 中央画布只显示该场次；''=全部） ---------- */
const sceneFilter = ref('')
/* 切集/切项目后所选场次不在当前集 → 自动回「全部场次」（否则画布空、用户以为分镜丢了） */
watch([currentEp, () => store.pid], () => {
  if (!sceneFilter.value) return
  const keys = (benchSceneGroups.value || []).map(g => g.key)
  if (!keys.includes(sceneFilter.value)) sceneFilter.value = ''
})
const canvasGroups = computed(() => sceneFilter.value
  ? benchSceneGroups.value.filter(g => g.key === sceneFilter.value)
  : benchSceneGroups.value)
function pickScene(grp) {
  sceneFilter.value = grp.key
  nextTick(() => scrollToScene(grp))
}

/* ---------- 默认自动选中第一个待处理视频段（无成片的第一段；关键帧回显不参与待处理判定——直接模式均可生成） ----------
 * 仅在「当前没有有效选中」时介入——绝不打断导演正在编辑的段（选中仍在列表里就保持不动）。 */
function autoSelectPending() {
  const list = benchCards.value
  if (!list.length) { benchSelId.value = ''; return }
  if (benchSelId.value && list.some(c => c.sg.id === benchSelId.value)) return
  const target = list.find(c => !c.videoExists) || list[0]
  selectBenchCard(target)
}
watch(benchCards, () => nextTick(autoSelectPending))

/* ---------- 切镜清单 → 检查器定位：展开画面/摄影组并滚动高亮到该切编辑行 ---------- */
let focusCutTimer = null
function focusCut(card, i) {
  selectBenchCard(card)
  focusCutIdx.value = i
  nextTick(() => {
    const el = document.getElementById('insp-cut-p' + i) || document.getElementById('insp-cut-c' + i)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  })
  clearTimeout(focusCutTimer)
  focusCutTimer = setTimeout(() => { focusCutIdx.value = null }, 1800)
}

/* ---------- 选中与编辑草稿（draft 只在前端；保存时算 diff → PATCH） ---------- */
const benchSel = computed(() => benchCards.value.find(c => c.sg.id === benchSelId.value) || null)
function fillBenchDraft(card) {
  benchDraft.soundscape = card.sg.soundscape || ''
  benchDraft.cuts = (card.cuts || []).map((c, i) => ({
    index: i,
    frame: c.frame || '',
    shot: c.shot || '',
    camera: c.camera || '',
    size: c.size || '',
    lens: c.lens || '',
    seconds: Number(c.seconds) || 0,
  }))
}
/* 提示词语义章节解析（预览用）：识别 subject_definitions / scene_retention / detailed_description
 * / soundscape 等小节标题行，不改动原文——纯只读派生，数据安全（2026-11-29 用户定案）。 */
const PROMPT_SEC_DESC = {
  subject_definitions: '人物身份 · 场景身份 · 参考图约束',
  scene_retention: '场景连续性 · 空间关系 · 光线一致性',
  detailed_description: '动作 · 镜头运动 · 时间顺序',
  description: '动作 · 镜头运动 · 时间顺序',
  soundscape: '环境声音与非配乐声音',
  continuity: '续接锚定 · 上一段尾帧衔接',
  negative_prompt: '禁止项（不出现的内容）',
  camera_language: '镜头语言（运镜/景别）',
  character_sheet: '角色设定图声明（Picture 引用）',
  scene_sheet: '场景设定图声明（Picture 引用）',
}
const benchPromptSections = computed(() => {
  const text = benchPrompt.text || ''
  const out = []
  const seen = new Set()
  let cur = null
  for (const line of text.split('\n')) {
    const m = line.match(/^\s*<?([a-zA-Z_][a-zA-Z_ ]{2,38})>?\s*[:：]\s*(.*)$/)
    if (m && !seen.has(m[1])) {
      seen.add(m[1])
      cur = { key: m[1], title: m[1].replace(/_/g, ' '),
              desc: PROMPT_SEC_DESC[m[1]] || (m[2] ? m[2].slice(0, 60) : '内容小节'), n: 1 }
      out.push(cur)
    } else if (cur && line.trim()) {
      cur.n += 1
    }
  }
  return out
})
function toggleCutCard(i) {
  expandedCut.value = expandedCut.value === i ? -1 : i
}
async function copyPromptFull() {
  try {
    await navigator.clipboard.writeText(benchPrompt.text || '')
    ElMessage.success(`已复制完整提示词（${(benchPrompt.text || '').length} 字）`)
  } catch { ElMessage.error('复制失败——浏览器剪贴板权限被拒') }
}
const promptLen = computed(() => (benchPrompt.text || '').length)

function selectBenchCard(card, scroll = false) {
  benchSelId.value = card.sg.id
  benchSavedFlash.value = false
  benchPrompt.open = false
  expandedCut.value = 0                 // 切换段落：默认展开第一切（其余收起为摘要卡）
  fillBenchDraft(card)
  if (scroll) {
    const el = document.getElementById('bench-card-' + card.sg.id)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
}
function scrollToScene(grp) {
  const el = document.getElementById('bench-scene-' + grp.key)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
const cutKey = (card, i) => `${card.sg.id}-c${String(i).padStart(2, '0')}`
const fmtBeats = b => (Array.isArray(b) && b.length) ? b.join('、') : '—'

/* ---------- diff 计算：未改动不下发（与后端 changed 语义一致；camera/size 空值=保留原值不算改动） ---------- */
const benchDirtyList = computed(() => {
  const sel = benchSel.value
  if (!sel) return []
  const out = []
  const sc = (benchDraft.soundscape || '').trim()
  if (sc && sc !== (sel.sg.soundscape || '')) out.push('soundscape')
  benchDraft.cuts.forEach((d, i) => {
    const c = sel.cuts[i] || {}
    for (const f of ['frame', 'shot', 'lens']) {
      if ((d[f] ?? '') !== (c[f] ?? '')) out.push(`切${i + 1}.${f}`)
    }
    for (const f of ['camera', 'size']) {
      const v = (d[f] ?? '').trim()
      if (v && v !== (c[f] ?? '')) out.push(`切${i + 1}.${f}`)
    }
    if (Number(d.seconds) !== Number(c.seconds || 0)) out.push(`切${i + 1}.seconds`)
  })
  return out
})
const benchDirty = computed(() => benchDirtyList.value.length > 0)
const benchDraftTotal = computed(() => Math.round(benchDraft.cuts.reduce((t, c) => t + (Number(c.seconds) || 0), 0) * 10) / 10)
const benchDraftOver = computed(() => benchMaxShot.value != null && benchDraftTotal.value > Number(benchMaxShot.value) + 0.001)
const benchDiffLabel = computed(() => {
  if (!benchSel.value) return ''
  if (!benchDirty.value) return `未改动 · 段总时长 ${benchDraftTotal.value}s`
  const names = benchDirtyList.value
  const show = names.slice(0, 4).join('、') + (names.length > 4 ? ` 等 ${names.length} 处` : '')
  return `改动 ${names.length} 处：${show} · 总 ${benchDraftTotal.value}s` + (benchDraftOver.value ? `（超上限 ${benchMaxShot.value}s！）` : '')
})

/* ---------- 保存修改：PATCH /api/storyboard/:pid/segment/:seg_id（唯一写入口） ---------- */
async function saveBenchSeg() {
  const sel = benchSel.value
  if (!sel || !benchDirty.value || benchSaving.value) return
  if (benchDraftOver.value) {
    ElMessage.warning(`段总时长 ${benchDraftTotal.value}s 超单段上限 ${benchMaxShot.value}s——请先调整各切秒数（后端 CONFIG 拦截）`)
    return
  }
  const cuts = benchDraft.cuts.map(d => {
    const orig = sel.cuts[d.index] || {}
    const body = { index: d.index }
    for (const f of ['frame', 'shot', 'lens']) {
      if ((d[f] ?? '') !== (orig[f] ?? '')) body[f] = d[f] ?? ''
    }
    for (const f of ['camera', 'size']) {
      const v = (d[f] ?? '').trim()
      if (v && v !== (orig[f] ?? '')) body[f] = v     // camera/size 空值 = 保留原值（后端同规则），不下发
    }
    if (Number(d.seconds) !== Number(orig.seconds || 0)) body.seconds = Number(d.seconds)
    return body
  })
  const payload = { cuts }
  const sc = (benchDraft.soundscape || '').trim()
  if (sc && sc !== (sel.sg.soundscape || '')) payload.soundscape = sc
  benchSaving.value = true
  try {
    const r = await api.segPatch(pid.value, sel.sg.id, payload)
    benchSavedFlash.value = true
    ElMessage.success(`已保存 ${sel.sg.id}：${((r && r.changed) || []).length} 处变更 · 段总 ${r && r.seconds_total}s——${(r && r.note) || '下游产物待复核'}`)
    await refreshLibraryQuiet(store.pid)   // 全站 reactive 同步（卡序列/剧本模式立即反映）
    loadBenchPlan()                        // 秒数/上限态刷新（h3plan seconds 求和）
  } catch (e) {
    notifyError(e, '保存镜头修改失败')
  } finally {
    benchSaving.value = false
  }
}

/* ---------- 检查器·剧情：cut.beats 直查剧本 flow（沿用剧本模式认领逻辑） ---------- */
function benchSceneFlow(sceneId, sceneIndex) {
  const scenes = scriptScenes.value || []
  if (!scenes.length) return null
  const hit = scenes.find(s => s.sceneId === sceneId)
  if (hit) return hit.flow || []
  const idx = Number(sceneIndex || 0)
  return idx >= 1 && idx <= scenes.length ? (scenes[idx - 1].flow || []) : null
}
const benchSelFlow = computed(() => {
  const sel = benchSel.value
  return sel ? benchSceneFlow(sel.sg.sceneId, sel.sg.sceneIndex) : null
})
function benchCutClaims(cut, flow) {
  if (!flow || !flow.length) return []
  return flow.map((b, i) => ({ beat: b, idx: i })).filter(x => beatClaimedBy(x.beat, x.idx, cut || {}))
}
const benchSelLineClaims = computed(() => {
  const sel = benchSel.value
  if (!sel || !benchSelFlow.value) return []
  return (sel.cuts || []).flatMap(c => benchCutClaims(c, benchSelFlow.value)).filter(x => x.beat.speaker)
})

/* ---------- 检查器·参考：切镜角色/场景 chips + 上段尾帧锚点 ---------- */
const benchRefChars = computed(() => {
  const sel = benchSel.value
  if (!sel) return []
  const ids = new Set()
  for (const c of sel.cuts) for (const x of (c.characters || [])) if (typeof x === 'string') ids.add(x)
  return [...ids].map(id => ({ id, name: charName(id), done: refDone('character', id) }))
})
const benchRefScenes = computed(() => {
  const sel = benchSel.value
  if (!sel || !sel.sg.sceneId) return []
  return [{ id: sel.sg.sceneId, name: sceneName(sel.sg.sceneId), done: refDone('scene', sel.sg.sceneId) }]
})
const benchRefsMissing = computed(() => {
  const miss = []
  for (const ch of benchRefChars.value) if (!ch.done) miss.push(ch.name + '（人物）')
  for (const sc of benchRefScenes.value) if (!sc.done) miss.push(sc.id + ' ' + sc.name + '（场景）')
  return miss
})
/* 选中段切换 → 终稿自动加载（GET 预填 / 拼装兜底）——终稿常驻可见，不再折叠 */
watch(benchSelId, () => { if (benchSel.value) benchLoadPrompt() })
const benchPrevCard = computed(() => {
  const list = benchCards.value
  const i = list.findIndex(c => c.sg.id === benchSelId.value)
  return i > 0 ? list[i - 1] : null
})
const benchNextCard = computed(() => {
  const list = benchCards.value
  const i = list.findIndex(c => c.sg.id === benchSelId.value)
  return (i >= 0 && i < list.length - 1) ? list[i + 1] : null
})
/** 段尾帧 = 段成片末帧（链式锚点提示；2026-11-30 关键帧退役——tailFrame 从成片抽取，非关键帧图） */
function tailFrameOf(card) {
  return (card && card.videoExists) ? `videos/${card.sg.id}.mp4` : ''
}
const benchPrevTail = computed(() => tailFrameOf(benchPrevCard.value))

/* ---------- 检查器·生成：H3 生成台（确认前零模型调用）/ 关键帧（可选）/ 提示词 / 导演三态 ---------- */
function benchGenH3(card) {
  if (!card) return
  // 依赖门（2026-11-28）：生成前明确列出缺口——软门（导演确认后仍可继续，历史版本保底），不硬拦
  const miss = Object.entries(assetReadiness.value).filter(([, v]) => v.total && v.have < v.total)
  const gaps = []
  if (miss.length) {
    gaps.push('设定图未齐（' + miss.map(([k, v]) => `${ASSET_LABEL[k]} ${v.have}/${v.total}`).join('、')
      + '）——缺参考图的镜会退化成纯文生图，一致性无锚定')
  }
  if (card.promptReady === false) gaps.push('该镜提示词未生成——先在提示词面板点「AI 优化」或自动拼装落盘')
  if (gaps.length && !library.demo) {
    ElMessageBox.confirm(
      gaps.join('；') + '。\n\n仍要继续生成吗？（产物可后补重跑，历史版本全部保留）',
      '生成前置检查 · ' + card.sg.id,
      { confirmButtonText: '继续生成', cancelButtonText: '先去补齐', type: 'warning' })
      .then(() => openShotH3({ segId: card.sg.id, segCuts: (card.cuts || []).length }))
      .catch(() => {})
    return
  }
  openShotH3({ segId: card.sg.id, segCuts: (card.cuts || []).length })
}

/** 视频段卡「生成分镜宫格图」：段级单卡直出（imgqueue kind=grid，only_id=段 id）——
 *  提示词由服务端组装（全局模板 + panel 规划），GW 逐段覆写无意义（2026-11-30 关键帧退役）。 */
async function openCardFirstFrame(card) {
  if (library.demo) { ElMessage.warning('当前是内置演示数据（后端未启动）——启动后端后才能生成'); return }
  if (genRunning.value) { ElMessage.warning('已有生成在执行（串行执行，绝不并行）'); return }
  const segId = card.sg.id
  const g = (library.grids || []).find(x => x.id === segId)
  if (g && g.file) {
    try {
      await ElMessageBox.confirm(`段 ${segId} 已有宫格图。重新生成会出新版本——旧版本保留在「历史版本」。继续？`,
        '重新生成确认', { confirmButtonText: '重新生成', cancelButtonText: '取消', type: 'warning' })
    } catch { return }
  }
  genRunning.value = true
  try {
    const r = await api.runImgQueue(pid.value, 'grid', { id: segId })
    const job = await pollJob(r.job_id)
    if (job.status === 'error') { notifyError(job.error || {}, '宫格生成失败'); return }
    const item = ((job.result || {}).results || [])[0]
    if (item && item.ok && item.file) {
      const hist = (library.grids || []).find(x => x.id === segId)
      if (hist) { hist.file = item.file; if (item.history) hist.history = item.history }
      ElMessage.success(`段 ${segId} 分镜宫格图已生成`)
    } else {
      ElMessage.warning((item && item.error) || '生成结束但没有成功产物（失败明细见后端日志）')
    }
  } catch (e) { notifyError(e, '宫格生成失败') }
  finally { genRunning.value = false }
}

/** 程序拼装（秒出 · 不烧 LLM）：POST /api/h3prompt/{pid}/{shot}/assemble。
 *  无编辑版 → 后端直接落盘（source=assembled）；有编辑版 → 只当草稿预填编辑器（编辑权最高，
 *  由用户手动「保存为该镜默认」决定是否覆盖）。 */
async function assembleNow() {
  const sel = benchSel.value
  if (!sel || library.demo || assembleRunning.value) return
  assembleRunning.value = true
  try {
    const r = await api.h3PromptAssemble(pid.value, sel.sg.id)
    benchPrompt.open = true
    benchPrompt.text = String(r.prompt || '')
    if (r.conflict) {
      benchPrompt.saved = false
      benchPrompt.source = 'final'
      ElMessage.info('该镜已有编辑版——拼装文本仅作草稿预填，点「保存为该镜默认」才会覆盖')
    } else {
      benchPrompt.saved = false
      benchPrompt.refined = false
      benchPrompt.source = 'assembled'
      ElMessage.success(`${sel.sg.id} 提示词已生成（结构权威版，可选跑「AI 优化」升级）`)
    }
  } catch (e) { notifyError(e, '程序拼装失败') }
  finally { assembleRunning.value = false }
}

/** 剧情节拍/台词写回（原料栏）：PATCH /api/script/{pid}/beat——只改已存在节拍文本 */
async function saveBeat(cl, sg) {
  const b = cl.beat
  const payload = { ep: Number(sg.ep ?? currentEp.value), scene_id: sg.sceneId, beat_index: cl.idx }
  if (b.speaker) payload.line = String(b.line || '')
  else payload.action = String(b.action || '')
  beatSaving[cl.idx] = true
  try {
    await api.scriptBeat(pid.value, payload)
    ElMessage.success(`拍 ${cl.idx + 1} 已写回剧本契约——该镜提示词复核提示照常`)
  } catch (e) { notifyError(e, '节拍保存失败') }
  finally { beatSaving[cl.idx] = false }
}

/* ---------- 段编辑历史版本（storyboard.json 写前快照）：GET /api/history/:pid/storyboard ---------- */
const segHistVisible = ref(false)
const segHistLoading = ref(false)
const segHistErr = ref('')
const segHistList = ref([])
const segHistBusy = ref(false)
const segHistContent = ref('')
const segHistContentFile = ref('')
function fmtHistTs(ts) {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})$/.exec(String(ts || ''))
  return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]}` : (ts || '—')
}
async function openSegHistory() {
  segHistVisible.value = true
  segHistLoading.value = true
  segHistErr.value = ''
  segHistList.value = []
  segHistContent.value = ''
  try {
    const d = await api.historyList(pid.value, 'storyboard')
    segHistList.value = (d && d.history) || []
  } catch (e) {
    segHistErr.value = errorText(e)
  } finally { segHistLoading.value = false }
}
async function viewHistFile(hItem) {
  if (segHistContentFile.value === hItem.file && segHistContent.value) { segHistContent.value = ''; segHistContentFile.value = ''; return }
  try {
    const d = await api.historyRead(pid.value, 'storyboard', hItem.file)
    segHistContent.value = JSON.stringify(d, null, 2)
    segHistContentFile.value = hItem.file
  } catch (e) {
    segHistContent.value = ''
    ElMessage.error('读取快照失败：' + errorText(e))
  }
}
async function restoreHistFile(hItem) {
  try {
    await ElMessageBox.confirm(
      `把 storyboard.json 还原到快照 ${hItem.file}？（当前值会先自动留档，还原动作本身可撤销；下游关键帧/成片引用需自行复核）`,
      '还原历史版本', { confirmButtonText: '还原', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  segHistBusy.value = true
  try {
    await api.historyRestore(pid.value, 'storyboard', hItem.file)
    ElMessage.success('已还原 ' + hItem.file + ' —— 档案已刷新')
    segHistVisible.value = false
    await refreshLibraryQuiet(store.pid)
    loadBenchPlan()
    loadCtx()
  } catch (e) {
    notifyError(e, '还原历史版本失败')
  } finally { segHistBusy.value = false }
}

async function benchLoadPrompt() {
  const sel = benchSel.value
  if (!sel) return
  benchPrompt.open = true
  benchPrompt.loading = true
  benchPrompt.err = ''
  try {
    const d = await api.h3PromptGet(pid.value, sel.sg.id)
    benchPrompt.text = String((d && (d.prompt || d.text)) || '')
    benchPrompt.base = benchPrompt.text
    benchPrompt.saved = !!(d && d.edited)
    benchPrompt.refined = !!(d && d.refined)   // B 方案徽章：LLM 精修过（h3_prompt 提交 done）
    benchPrompt.source = 'final'          // h3-prompt.json 正式版（LLM 精修/用户编辑）
  } catch (e) {
    // 批次②-A 兜底：h3-prompt.json 无该镜 → 回退显示程序拼装版（audit 下发 h3PromptAssembled），
    // 明确标注来源——不再静默空白让「编辑提示词」看似无反应
    const fallback = sel.h3PromptAssembled || sel.sg && sel.sg.h3Prompt || ''
    if (fallback && fallback !== 'demo') {
      benchPrompt.text = fallback
      benchPrompt.base = fallback
      benchPrompt.saved = false
      benchPrompt.refined = false
      benchPrompt.source = 'assembled'
      benchPrompt.err = ''
    } else {
      benchPrompt.text = ''
      benchPrompt.base = ''
      benchPrompt.saved = false
      benchPrompt.refined = false
      benchPrompt.source = 'none'
      benchPrompt.err = errorText(e)   // FILE：该镜连程序拼装版也没有（先跑 H3 提示词提交）
    }
  } finally { benchPrompt.loading = false }
}
async function benchSavePrompt() {
  const sel = benchSel.value
  if (!sel) return
  const text = (benchPrompt.text || '').trim()
  if (!text) { ElMessage.warning('提示词为空——填写后再保存为该镜默认'); return }
  try {
    await ElMessageBox.confirm(
      `把当前文本保存为 ${sel.sg.id} 的默认提示词？（h3-prompt.json 持久化，链式生成自动取用；不影响契约 cuts 内容）`,
      '保存为该镜默认', { confirmButtonText: '保存', cancelButtonText: '取消', type: 'warning' })
  } catch { return }   // 用户取消
  try {
    await api.h3PromptSet(pid.value, sel.sg.id, text)
    benchPrompt.saved = true
    benchPrompt.base = benchPrompt.text
    ElMessage.success(`已保存为 ${sel.sg.id} 默认提示词——链式生成自动取用改后文本`)
    loadBenchPlan()   // promptReady 态刷新
  } catch (e) { notifyError(e, '保存提示词失败') }
}

/* 该镜 H3 提示词 AI 生成（导演台就地完成——2026-11-28 用户纠正：不在流水线总览）：
   POST /api/submissions/{pid}/h3_prompt/run unit_key=该镜（force：重跑覆盖断点缓存），job 轮询 */
/* AI 优化差异候选流（UI-4 / 文档 3.4）：结果先进「新旧对照」候选态——
   应用 = 保留 AI 版（已是 source=ai 默认）；恢复原稿 = PUT 旧文本回写（edited=true，
   AI/拼装永不覆盖）。不直接静默覆盖当前草稿。 */
const aiDiff = reactive({ open: false, old: '', new: '', applying: false, loading: false })
async function benchRefinePrompt() {
  const sel = benchSel.value
  if (!sel || library.demo || benchPrompt.running) return
  benchPrompt.running = true
  const prevText = String(benchPrompt.text || '')
  try {
    const r = await api.submissionUnitRun(pid.value, 'h3_prompt', { unit_key: sel.sg.id, force: true })
    ElMessage.info(`已开始优化 ${sel.sg.id} 的提示词`)
    const job = await pollJob(r.job_id)
    if (job.status === 'error') { notifyError(job.error || {}, `${sel.sg.id} AI 优化失败`); return }
    benchPrompt.loading = true
    let newText = ''
    try {
      const rr = await api.h3PromptGet(pid.value, sel.sg.id)
      newText = String((rr && (rr.prompt || '')) || '').trim()
    } finally { benchPrompt.loading = false }
    if (!newText || newText === prevText.trim()) {
      ElMessage.info(`${sel.sg.id} AI 优化完成但与当前文本一致——无需处理`)
      await benchLoadPrompt()
      return
    }
    aiDiff.old = prevText
    aiDiff.new = newText
    aiDiff.open = true
  } catch (e) {
    notifyError(e, '启动 AI 优化失败')
  } finally { benchPrompt.running = false }
}
/** 应用 AI 版：后端已落盘（source=ai，是该镜默认）——刷新本地编辑器即可 */
async function aiDiffApply() {
  aiDiff.open = false
  benchPrompt.text = aiDiff.new
  benchPrompt.base = aiDiff.new
  benchPrompt.saved = false
  benchPrompt.refined = true
  benchPrompt.source = 'ai'
  ElMessage.success('已应用 AI 优化版（该镜默认）')
}

/* ===== 译文查看切换（2026-11-29 用户定案）：翻译只方便查看，不混入生成流程 =====
 * 「译」小按钮：当前镜终稿 → 目标语言（LLM 翻译，只读视图展示），切回「原文」继续编辑。
 * 译文仅缓存在内存（不写回 h3-prompt.json、不是生成参数）；原稿变化后缓存失效重译。 */
const transView = reactive({ on: false, loading: false, text: '', shotId: '', lang: 'en', srcHash: '' })

async function toggleTranslate() {
  const sel = benchSel.value
  if (!sel || transView.loading) return
  const text = String(benchPrompt.text || '')
  if (transView.on) { transView.on = false; return }          // 切回原文（编辑态）
  const hash = sel.sg.id + ':' + text.length + ':' + (text.slice(0, 64))
  if (transView.shotId === sel.sg.id && transView.srcHash === hash && transView.text) {
    transView.on = true                                       // 缓存命中：直接展示
    return
  }
  transView.loading = true
  try {
    const lang = (library.project && library.project.promptLang) || 'en'
    const r = await api.h3PromptTranslate(pid.value, lang, [sel.sg.id])
    if (!r.job_id) { ElMessage.warning(r.message || '没有可翻译的内容'); return }
    const job = await pollJob(r.job_id)
    if (job.status === 'error') { notifyError(job.error || {}, '翻译失败'); return }
    const c = ((job.result || {}).candidates || []).find(x => x.shotId === sel.sg.id)
    if (!c || !c.ok || !c.new) {
      ElMessage.warning('翻译失败：' + (c && c.error || 'LLM 返回为空'))
      return
    }
    transView.text = c.new
    transView.shotId = sel.sg.id
    transView.srcHash = hash
    transView.lang = r.lang || lang
    transView.on = true
  } catch (e) {
    notifyError(e, '翻译失败')
  } finally { transView.loading = false }
}

/** 恢复原稿：PUT 旧文本回写（edited=true——AI 版被覆盖，永不被再覆盖） */
async function aiDiffRevert() {
  const sel = benchSel.value
  aiDiff.applying = true
  try {
    await api.h3PromptSet(pid.value, sel.sg.id, aiDiff.old)
    benchPrompt.text = aiDiff.old
    benchPrompt.base = aiDiff.old
    benchPrompt.saved = true
    benchPrompt.refined = false
    benchPrompt.source = 'final'
    aiDiff.open = false
    ElMessage.success('已恢复原稿（设为该镜默认，AI/拼装不会覆盖）')
  } catch (e) {
    notifyError(e, '恢复原稿失败')
  } finally { aiDiff.applying = false }
}

/** 集级操作分发（UI-4） */
function onEpAction(cmd) {
  if (cmd === 'batch-video') openChainWorkbench()
  else if (cmd === 'batch-prompt') batchGenH3Prompts()
}

/* 批量生成 H3 提示词（2026-11-28 用户需求：中文视频提示词 → H3 英文提示词支持批量）：
   单 job 逐镜串行（镜边界可停止/断点续跑跳过已完成）；范围 = 本集未生成，本集全齐则全项目未生成 */
async function batchGenH3Prompts() {
  if (library.demo) return
  await loadBenchPlan()
  const shots = benchPlan.value.shots || []
  const epShots = shots.filter(s => currentEp.value == null || Number(s.ep) === Number(currentEp.value))
  const scope = epShots.filter(s => !s.promptReady)
  const ids = (scope.length ? scope : shots.filter(s => !s.promptReady)).map(s => s.shotId)
  if (!ids.length) { ElMessage.success('所选范围内所有镜都已有正式提示词'); return }
  const label = scope.length ? `本集 EP${currentEp.value ?? ''}` : '全项目'
  try {
    await ElMessageBox.confirm(
      `把 ${label} ${ids.length} 个未生成镜的中文提示词转成英文提示词。\n\n一个任务逐镜串行（可随时停止，已完成镜保留）；调度中心看 n/N 进度。开始吗？`,
      '批量生成英文提示词', { confirmButtonText: `生成 ${ids.length} 镜`, cancelButtonText: '取消', type: 'info' })
  } catch { return }
  try {
    const r = await api.h3PromptBatch(pid.value, ids)
    if (!r.job_id) { ElMessage.info(r.message || '没有需要生成的镜'); return }
    ElMessage.info(`批量生成已启动（${r.total} 镜）——调度中心看进度`)
    const job = await pollJob(r.job_id)
    if (job.status === 'error') throw job.error || { code: 'INTERNAL', hint: '批量生成失败' }
    const res = job.result || {}
    if (job.status === 'cancelled') ElMessage.warning(`已中断：完成 ${res.ok ?? 0}/${res.total ?? ids.length} 镜（已完成镜保留）`)
    else ElMessage.success(`批量生成完成：成功 ${res.ok ?? r.total} / 失败 ${res.failed ?? 0} 镜`)
    loadBenchPlan()
  } catch (e) { notifyError(e, '批量生成英文提示词失败') }
}

/* ---------- 宫格规划（导演台入口，2026-11-30 关键帧退役）：逐段 LLM 导演级镜头规划 ----------
 * P0-01 根因修复（2026-11-29 截图复现 'Cannot access Xs before initialization'）：
 * gpState 曾被声明在 immediate watcher 之后，watcher 立即调用 loadGridPlan() 访问它 → TDZ。
 * 声明必须早于 immediate watcher。 */
const kfRunning = ref(false)
const genRunning = ref(false)   // 段级宫格单卡生成锁（2026-11-30 关键帧退役）
const kfLabel = computed(() => {
  const d = kfState.value
  if (!d || !d.planned) return '未规划'
  if (d.stale) return '分镜已变更，建议重做'
  return `已规划 ${d.done}/${d.total} 段`
})
const kfTagType = computed(() => {
  const d = kfState.value
  if (!d || !d.planned) return 'info'
  return d.stale ? 'danger' : 'success'
})

/* 依赖门（2026-11-28）：关键帧出图/视频生成引用人物/场景/道具设定图——齐备度一目了然，缺哪类去资料库补 */
const assetReadiness = computed(() => {
  const withImg = arr => arr.filter(x => (x.image && x.image.file) || x.file).length
  return {
    character: { have: withImg(library.characters), total: library.characters.length },
    scene: { have: withImg(library.scenes), total: library.scenes.length },
    prop: { have: withImg(library.props), total: library.props.length },
  }
})
const assetReady = computed(() => Object.values(assetReadiness.value).every(v => v.total === 0 || v.have >= v.total))
const ASSET_LABEL = { character: '人物', scene: '场景', prop: '道具' }
const assetReadyLabel = computed(() => {
  const miss = Object.entries(assetReadiness.value).filter(([, v]) => v.total && v.have < v.total)
  if (!miss.length) return '设定图齐备'
  return '设定图缺 ' + miss.map(([k, v]) => `${ASSET_LABEL[k]} ${v.have}/${v.total}`).join(' · ')
})
async function loadKeyframes() {
  if (!pid.value || library.demo) { kfState.value = null; return }
  try { kfState.value = await api.gridplanState(pid.value) }
  catch { kfState.value = null }
}
async function planKeyframes() {
  if (library.demo || kfRunning.value) return
  kfRunning.value = true
  try {
    const r = await api.startJob({ kind: 'gridplan', project: pid.value, params: {} })
    ElMessage.info(`已开始逐段规划镜头序列（${r.job_id}）`)
    const job = await pollJob(r.job_id)
    if (job.status === 'error') { notifyError(job.error || {}, '宫格规划失败'); return }
    const done = ((job.result || {}).done) || 0
    const total = ((job.result || {}).total) || 0
    ElMessage.success(`宫格规划完成：${done}/${total} 段（每段 panel 序列已落盘，出图按规划渲染）`)
    await loadKeyframes()
  } catch (e) {
    notifyError(e, '启动宫格规划失败')
  } finally { kfRunning.value = false }
}

/* ==================================================================
   审片工作台（Rev.3.0 Sprint 2）：播放器 + 章节时间轴 + 批注面板（导演返工入口）。
   数据源 = h3plan（与镜头工作台共用 benchPlan，video/videoExists 派生）+ GET/POST/PUT/DELETE
   /api/review/:pid/notes（批注唯一业务写入）。
   播放两态：ep{NN}-final.mp4 探测存在（HEAD mediaUrl，video onerror 再回退）→ 成片模式；
   否则分段连播（video Ended 接下一个有视频的段；全部无视频 → 诚实空态）。
   闭环：看片 → 批注（绑定段+播放时刻）→ 转返工（gw.open video + prefill——确认前零模型调用）。
   ================================================================== */
const NOTE_KINDS = [
  { value: '剧情', label: '剧情' }, { value: '表演', label: '表演' }, { value: '摄影', label: '摄影' },
  { value: '画面', label: '画面' }, { value: '连续性', label: '连续性' }, { value: '声音', label: '声音' },
  { value: '节奏', label: '节奏' }, { value: 'general', label: '综合' },
]
const kindLabel = k => (NOTE_KINDS.find(x => x.value === k) || {}).label || k || '综合'
const NOTE_STATUS_LABEL = { open: '待处理', resolved: '已处理', wontfix: '不处理' }
const statusLabel = s => NOTE_STATUS_LABEL[s] || s || '待处理'

const rvShots = computed(() => (benchPlan.value.shots || []).filter(s => Number(s.ep) === Number(currentEp.value)))
const rvPlayableCount = computed(() => rvShots.value.filter(s => s.videoExists).length)
const rvPadEp = computed(() => String(currentEp.value ?? '').padStart(2, '0'))
const epFinalUrl = computed(() => (pid.value && currentEp.value != null) ? mediaUrl(pid.value, `ep${rvPadEp.value}-final.mp4`) : '')

const rvFinalOk = ref(false)      // 成片探测结果（HEAD mediaUrl；video onerror 再回退连播）
const rvVideoErr = ref(false)     // 当前 video 元素加载失败（成片→回退连播；分段→段级提示）
const rvCurIdx = ref(0)           // 当前段 = rvShots 下标（连播模式即播放中的段）
const rvCurTime = ref(0)          // 播放器 currentTime（秒；连播=段内时刻，成片=成片时刻）
const rvVideoEl = ref(null)

const rvPlayerMode = computed(() => (rvFinalOk.value ? 'final' : 'seg'))
const rvCurShot = computed(() => rvShots.value[rvCurIdx.value] || null)
/* 审片页单段重生成（2026-11-28 页签合并）：当前段直接打开生成台（复用 benchGenH3 前置检查链） */
function rvRerunCurrent() {
  const s = rvCurShot.value
  if (!s) return
  const card = benchCards.value.find(c => c.sg.id === s.shotId)
  if (!card) { ElMessage.warning(`本集段卡里没有 ${s.shotId}——请切到分镜页签操作`); return }
  selectBenchCard(card)
  benchGenH3(card)
}
const rvSrcUrl = computed(() => {
  if (!pid.value || library.demo) return ''
  if (rvPlayerMode.value === 'final') return epFinalUrl.value
  const s = rvCurShot.value
  return (s && s.videoExists && s.video) ? mediaUrl(pid.value, s.video) : ''
})

/** 当前播放的媒体相对路径（videos/E01-01.mp4 或 ep01-final.mp4）——blob 拉流用 */
const rvSrcFile = computed(() => {
  if (!pid.value || library.demo) return ''
  if (rvPlayerMode.value === 'final') return (currentEp.value != null) ? `ep${rvPadEp.value}-final.mp4` : ''
  const s = rvCurShot.value
  return (s && s.videoExists && s.video) ? String(s.video).replace(/\\/g, '/') : ''
})

/** 成片探测：JSON 端点（media-probe，不带媒体 content-type）——
 *  下载软件（迅雷/IDM）会嗅探 Range+video/mp4 响应弹窗拦截，故不走 media 直读 */
const rvProbing = ref(false)
async function probeEpFinal() {
  rvFinalOk.value = false
  if (!pid.value || library.demo || currentEp.value == null) return
  rvProbing.value = true
  try {
    const r = await api.mediaProbe(pid.value, `ep${rvPadEp.value}-final.mp4`)
    rvFinalOk.value = !!(r && r.ok)
  } catch { rvFinalOk.value = false }
  rvProbing.value = false
}

/** 播放走 blob（内存 URL）：下载软件抓不到 blob: 源——
 *  fetch 整段 mp4（审片段均为几 MB 级）→ objectURL，换源时 revoke */
const rvBlobUrl = ref('')
const rvFetching = ref(false)
async function loadRvVideo(file) {
  if (rvBlobUrl.value) { URL.revokeObjectURL(rvBlobUrl.value); rvBlobUrl.value = '' }
  if (!file) return
  rvFetching.value = true
  try {
    // 反 IDM：media-stream 端点（octet-stream + URL 无 .mp4 结尾），fetch→blob
    const r = await fetch(mediaStreamUrl(pid.value, file))
    if (!r.ok) throw new Error(String(r.status))
    const b = await r.blob()
    rvBlobUrl.value = URL.createObjectURL(b)
  } catch { rvBlobUrl.value = '' }
  rvFetching.value = false
}

/** 换源（跳段/回退成片）后：清错误态 + 拉新 blob；连播跳段自动起播 */
watch(rvSrcFile, (f) => { rvVideoErr.value = false; rvCurTime.value = 0; loadRvVideo(f) })
async function rvPlayTick() {
  await nextTick()
  const v = rvVideoEl.value
  if (v) { try { await v.play() } catch { /* 自动播放被浏览器拦截：用户手点播放 */ } }
}
function onRvTime() {
  const v = rvVideoEl.value
  if (v) rvCurTime.value = v.currentTime || 0
}
function onRvEnded() {
  if (rvPlayerMode.value !== 'seg') return
  // 连播：Ended → 下一个有视频的段（无视频段自动跳过；没有下一段则停在结尾）
  const next = rvShots.value.findIndex((s, i) => i > rvCurIdx.value && s.videoExists)
  if (next >= 0) { rvCurIdx.value = next; rvPlayTick() }
}
function onRvVideoErr() {
  rvVideoErr.value = true
  if (rvPlayerMode.value === 'final') rvFinalOk.value = false   // 成片加载失败 → 回退分段连播
}

/** 点击时间轴段：成片模式 seek 到段起点（seconds 累计）；连播模式跳段起播（无视频段提示） */
function rvJump(i) {
  const s = rvShots.value[i]
  if (!s) return
  if (rvPlayerMode.value === 'final') {
    let acc = 0
    for (let k = 0; k < i; k++) acc += Number(rvShots.value[k].seconds) || 0
    rvCurIdx.value = i
    const v = rvVideoEl.value
    if (v) { try { v.currentTime = acc; v.play().catch(() => {}) } catch { /* ignore */ } }
  } else {
    if (!s.videoExists) { ElMessage.info(`${s.shotId} 还没有视频——去镜头工作台生成（时间轴深灰段）`); return }
    rvCurIdx.value = i
    rvPlayTick()
  }
}

/** 段序列变化（进审片页/换集/h3plan 刷新）：尽量保持当前段，否则落第一个有视频的段 */
watch(rvShots, list => {
  const curId = rvCurShot.value && rvCurShot.value.shotId
  let idx = curId ? list.findIndex(s => s.shotId === curId) : -1
  if (idx < 0) idx = list.findIndex(s => s.videoExists)
  rvCurIdx.value = idx >= 0 ? idx : 0
})

/** 当前播放位置所在段（成片模式按 seconds 累计轴定位；连播=当前段） */
const rvPlayingIdx = computed(() => {
  if (rvPlayerMode.value === 'seg') return rvCurIdx.value
  const t = rvCurTime.value
  let acc = 0
  for (let i = 0; i < rvShots.value.length; i++) {
    const d = Number(rvShots.value[i].seconds) || 0
    if (t < acc + d - 0.001 || i === rvShots.value.length - 1) return i
    acc += d
  }
  return rvCurIdx.value
})
function rvSegCls(s, i) {
  return [{ 'rv-novid': !s.videoExists, 'rv-playing': i === rvPlayingIdx.value }]
}
const rvTotalSecs = computed(() => Math.round(rvShots.value.reduce((t, s) => t + (Number(s.seconds) || 0), 0) * 10) / 10)
/** 全局播放位置（章节轴）：连播=前段累计+段内 currentTime；成片=currentTime（≈同一累计轴） */
const rvGlobalTime = computed(() => {
  if (rvPlayerMode.value === 'final') return rvCurTime.value
  let acc = 0
  for (let k = 0; k < rvCurIdx.value; k++) acc += Number(rvShots.value[k].seconds) || 0
  const cur = rvCurShot.value
  return acc + Math.min(rvCurTime.value, cur ? (Number(cur.seconds) || 0) : 0)
})
const rvCursorPct = computed(() => (rvTotalSecs.value ? Math.min(100, Math.max(0, rvGlobalTime.value / rvTotalSecs.value * 100)) : 0))
function fmtClock(t) {
  const v = Math.max(0, Number(t) || 0)
  const m = Math.floor(v / 60)
  const s = v - m * 60
  return m + ':' + (s < 10 ? '0' : '') + s.toFixed(1)
}

/* ---------- 批注：列表 / 新增（绑定当前段与播放时刻）/ 状态流转 / 删除 ---------- */
const rvNotesAll = ref([])
const rvNotesLoading = ref(false)
const rvNotesErr = ref('')
const rvNoteScope = ref('seg')    // seg=该段 | all=本集全部
const rvNewKind = ref('general')
const rvNewSeverity = ref('normal')   // P2（审查报告）：严重程度 blocker|major|minor|normal
const rvNewText = ref('')
const rvAdding = ref(false)

async function loadReviewNotes() {
  rvNotesErr.value = ''
  if (viewMode.value !== 'review' || !pid.value || library.demo) { rvNotesAll.value = []; return }
  rvNotesLoading.value = true
  try {
    const d = await api.reviewNotes(pid.value)
    rvNotesAll.value = (d && d.notes) || []
  } catch (e) {
    rvNotesAll.value = []
    rvNotesErr.value = errorText(e)   // 端点不可达：面板诚实降级（播放与三态不受影响）
  } finally { rvNotesLoading.value = false }
}
const epOfNote = n => {
  if (n && n.ep != null) return Number(n.ep)
  const m = /^(?:E)?(\d+)-/.exec(String((n && n.shotId) || ''))
  return m ? Number(m[1]) : null
}
const rvEpNotes = computed(() => rvNotesAll.value.filter(n => epOfNote(n) === Number(currentEp.value)))
const rvNotesOf = shotId => rvEpNotes.value.filter(n => n.shotId === shotId)
const rvNoteCount = shotId => rvNotesOf(shotId).length
const rvOpenCount = shotId => rvNotesOf(shotId).filter(n => (n.status || 'open') === 'open').length
const rvOpenTotal = computed(() => rvEpNotes.value.filter(n => (n.status || 'open') === 'open').length)
const rvListedNotes = computed(() => rvNoteScope.value === 'seg'
  ? (rvCurShot.value ? rvNotesOf(rvCurShot.value.shotId) : [])
  : rvEpNotes.value)

/** 段内切刻度百分比（不含首尾边界；cutSeconds 缺失/单切 → []，纯视觉展示切镜节奏） */
const rvCutTicks = s => {
  const cs = ((s && s.cutSeconds) || []).map(Number).filter(x => x > 0)
  if (cs.length < 2) return []
  const total = cs.reduce((a, b) => a + b, 0)
  if (!total) return []
  const out = []
  let acc = 0
  for (let i = 0; i < cs.length - 1; i++) { acc += cs[i]; out.push(Math.round((acc / total) * 1000) / 10) }
  return out
}

/** 播放时刻在当前段内的落点切（1-based；cutSeconds 缺失/单切 → 1）。
 *  seg 连播模式 rvCurTime=段内秒；final 成片模式 = rvCurTime - 前段累计。 */
const rvCurCutIdx = () => {
  const s = rvCurShot.value
  if (!s) return null
  let off = Number(rvCurTime.value) || 0
  if (rvPlayerMode.value === 'final') {
    let acc = 0
    const i = rvCurIdx.value
    for (let k = 0; k < i; k++) acc += Number(rvShots.value[k].seconds) || 0
    off = Math.max(0, off - acc)
  }
  const cs = (s.cutSeconds || []).map(Number).filter(x => x > 0)
  if (cs.length < 2) return 1
  let acc2 = 0
  for (let i = 0; i < cs.length; i++) {
    acc2 += cs[i]
    if (off < acc2 - 1e-3 || i === cs.length - 1) return i + 1
  }
  return cs.length
}

async function addReviewNote() {
  const shot = rvCurShot.value
  const text = (rvNewText.value || '').trim()
  if (!shot || !text || rvAdding.value) return
  rvAdding.value = true
  try {
    const cutIdx = rvCurCutIdx()
    await api.reviewNoteAdd(pid.value, {
      shotId: shot.shotId,
      text,
      ep: Number(currentEp.value),
      timecode: Math.round((rvCurTime.value || 0) * 10) / 10,
      kind: rvNewKind.value,
      cutIdx,
      severity: rvNewSeverity.value,
    })
    rvNewText.value = ''
    await loadReviewNotes()
    const cutTag = cutIdx ? ` · 切 c${String(cutIdx).padStart(2, '0')}` : ''
    ElMessage.success(`已添加批注 · ${shot.shotId} @ ${fmtClock(rvCurTime.value)}${cutTag}——点「转返工」可直达生成台`)
  } catch (e) { notifyError(e, '添加批注失败') }
  finally { rvAdding.value = false }
}
async function setNoteStatus(n, status) {
  try {
    const d = await api.reviewNoteSet(pid.value, n.id, { status })
    const i = rvNotesAll.value.findIndex(x => x.id === n.id)
    if (i >= 0) rvNotesAll.value[i] = { ...rvNotesAll.value[i], ...(d || {}), id: n.id }
    ElMessage.success(status === 'resolved' ? '批注已标记处理' : '批注已重开')
  } catch (e) { notifyError(e, '更新批注状态失败') }
}
const resolveNote = n => setNoteStatus(n, 'resolved')
const reopenNote = n => setNoteStatus(n, 'open')
async function delNote(n) {
  try {
    await ElMessageBox.confirm(
      `删除这条批注？（${kindLabel(n.kind)} · ${n.shotId}${n.timecode != null ? ' @ ' + Number(n.timecode).toFixed(1) + 's' : ''}）`,
      '删除批注', { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' })
  } catch { return }   // 用户取消
  try {
    await api.reviewNoteDel(pid.value, n.id)
    rvNotesAll.value = rvNotesAll.value.filter(x => x.id !== n.id)
    ElMessage.success('批注已删除')
  } catch (e) { notifyError(e, '删除批注失败') }
}

/* ---------- 转返工（闭环关键）：批注 → 生成台 VideoTaskForm（该段）预填导演指令 ---------- */
function noteToRework(n) {
  if (!n) return
  if (library.demo) { ElMessage.warning('当前是内置演示数据（后端未启动）——不能打开生成台'); return }
  const shot = rvShots.value.find(s => s.shotId === n.shotId)
  if (!shot) { ElMessage.warning(`批注对应镜头 ${n.shotId} 不在当前集计划中`); return }
  const kindTag = n.kind && n.kind !== 'general' ? `【${n.kind}】` : ''
  const tc = n.timecode != null ? `（${Number(n.timecode).toFixed(1)}s 处）` : ''
  const cutTag = n.cutIdx ? `（返工目标：切 c${String(n.cutIdx).padStart(2, '0')}——生成台切级区可单切重生成）` : ''
  gw.value.open({
    type: 'video',
    pid: pid.value,
    shotId: n.shotId,
    cutIdx: n.cutIdx || undefined,
    title: `返工生成 · ${n.shotId}（审片批注转返工）`,
    prefill: `${kindTag}${n.text}${tc}${cutTag}`,   // GenerationWorkbench applyReworkPrefill 合成进 prompt 本次覆盖
  })
}

/* 进审片页 / 换集：探测成片 + 拉批注 + 清播放态（h3plan/三态由上方共用 watch 拉取） */
watch([viewMode, currentEp], () => {
  if (viewMode.value !== 'review') return
  rvCurTime.value = 0
  rvNewText.value = ''
  probeEpFinal()
  loadReviewNotes()
})

/* ==================================================================
   提示词与规则微调（系统提示词 + JSON 规划规则全在前端暴露）
   GET /api/submissions/spec → {registry, saved, defaults}
   POST /api/submissions/spec {submission_id, system_prompt, rules_overrides}
   ================================================================== */
const specVisible = ref(false)
const specState = reactive({ phase: 'unset', error: null, registry: [], saved: {}, defaults: {} })
const specSelId = ref('')
const specActiveRule = ref('')
const specSaving = ref(false)
const specDraft = reactive({ system_prompt: '', rules: {} })

const specSel = computed(() => specState.registry.find(s => s.id === specSelId.value) || null)
const specRules = computed(() => (specSel.value && specSel.value.rules_text) || {})
const specSchemaText = computed(() => {
  const sc = specSel.value && specSel.value.schema
  if (sc == null) return '（该提交未声明 schema）'
  try { return JSON.stringify(sc, null, 2) } catch { return String(sc) }
})
const specSysSource = computed(() => {
  const saved = specState.saved[specSelId.value]
  if (saved && saved.system_prompt) return '· 当前值来自已保存的微调' + (saved.updated_at ? '（' + saved.updated_at + '）' : '')
  return '· 当前值是默认（defaults.system_prompt）'
})
function ruleCount(s) { return Object.keys((s && s.rules_text) || {}).length }
function shortRuleName(name) { return String(name || '').replace(/^skill:/, '') }
function textLines(t) { return String(t ?? '').split('\n').length }
function isRuleDirty(name) {
  return String(specDraft.rules[name] ?? '') !== String(specRules.value[name] ?? '')
}
function specSavedFlag(id) {
  const sv = specState.saved[id]
  if (!sv) return false
  return !!(String(sv.system_prompt || '').trim() || Object.keys(sv.rules_overrides || {}).length)
}

async function fetchSpec() {
  const d = await api.submissionsSpec()
  specState.registry = d.registry || []
  specState.saved = d.saved || {}
  specState.defaults = d.defaults || {}
  specState.phase = 'ready'
}
/* 草稿回填：已保存微调 > 原文/默认（重开对话框验证持久化的数据通道） */
function fillSpecDraft() {
  const saved = specState.saved[specSelId.value] || {}
  specDraft.system_prompt = String(saved.system_prompt ?? specState.defaults.system_prompt ?? '')
  const rules = {}
  for (const [name, orig] of Object.entries(specRules.value)) {
    const ov = (saved.rules_overrides || {})[name]
    rules[name] = String(ov ?? orig ?? '')
  }
  specDraft.rules = rules
  if (!specActiveRule.value || !(specActiveRule.value in specRules.value)) {
    specActiveRule.value = Object.keys(specRules.value)[0] || ''
  }
}
/* 宫格图视频参考开关（2026-12-01）：两态按钮——使用=视频参考殿后注入宫格图（构图锚点） */
const gridUseBusy = ref('')
async function toggleGridUse(sh) {
  if (gridUseBusy.value) return
  gridUseBusy.value = sh.id
  try {
    const r = await api.gridUse(pid.value, sh.id, !sh.gridUse)
    sh.gridUse = !!r.use
    ElMessage.success(r.use
      ? `E 段宫格图将在出视频时作为构图参考注入（${sh.id}）`
      : `已切换为未使用——出视频不再带宫格图（${sh.id}）`)
  } catch (e) { ElMessage.error(e?.message || '切换失败') }
  finally { gridUseBusy.value = '' }
}

async function openSpec() {
  specVisible.value = true
  specState.phase = 'loading'
  specState.error = null
  loadTvTemplate()                       // 三视图模板独立加载（不依赖规格端点）
  loadGridTemplate()                     // 分镜宫格模板独立加载（2026-11-30 关键帧退役）
  try {
    await fetchSpec()
    if (!specState.registry.some(s => s.id === specSelId.value)) {
      specSelId.value = (specState.registry[0] || {}).id || ''
    }
    fillSpecDraft()
  } catch (e) {
    specState.phase = 'error'
    specState.error = errorCopy(e)   // {title, hint, detail, status} → 降级面板全量展示
  }
}

/* ---------- 角色图三视图模板（微调弹窗独立块，2026-11-29 用户定案） ---------- */
const tvDraft = ref('')
const tvSaving = ref(false)
const tvIsDefault = ref(true)
async function loadTvTemplate() {
  try {
    const d = await api.charImageTemplate()
    tvDraft.value = (d && d.text) || ''
    tvIsDefault.value = !!(d && d.isDefault)
  } catch { /* 弹窗其余部分不受影响 */ }
}
async function saveTvTemplate() {
  if (tvSaving.value) return
  tvSaving.value = true
  try {
    const d = await api.charImageTemplateSave(tvDraft.value)
    tvIsDefault.value = !!(d && d.isDefault)
    ElMessage.success('三视图模板已保存——角色图生成预填与批量出图同源生效')
  } catch (e) { notifyError(e, '保存失败') }
  finally { tvSaving.value = false }
}
async function resetTvTemplate() {
  try {
    await ElMessageBox.confirm('清空覆盖文件，回退到内置默认三视图模板？', '还原默认', { type: 'warning' })
  } catch { return }
  tvDraft.value = ''
  await saveTvTemplate()
}

/* ---------- 分镜宫格模板（微调弹窗独立块，2026-11-30 关键帧退役：全局出图指令） ---------- */
const gridTplDraft = ref('')
const gridTplSaving = ref(false)
const gridTplIsDefault = ref(true)
async function loadGridTemplate() {
  try {
    const d = await api.gridTemplate()
    gridTplDraft.value = (d && d.text) || ''
    gridTplIsDefault.value = !!(d && d.isDefault)
  } catch { /* 弹窗其余部分不受影响 */ }
}
async function saveGridTemplate() {
  if (gridTplSaving.value) return
  gridTplSaving.value = true
  try {
    const d = await api.gridTemplateSave(gridTplDraft.value)
    gridTplIsDefault.value = !!(d && d.isDefault)
    ElMessage.success('宫格模板已保存——每段宫格图出图同源生效（分段剧情/panel 计划程序拼装）')
  } catch (e) { notifyError(e, '保存失败') }
  finally { gridTplSaving.value = false }
}
async function resetGridTemplate() {
  try {
    await ElMessageBox.confirm('清空覆盖文件，回退到内置默认宫格模板？', '还原默认', { type: 'warning' })
  } catch { return }
  gridTplDraft.value = ''
  await saveGridTemplate()
}
function selectSpecSub(id) {
  specSelId.value = id
  fillSpecDraft()
}
function resetSpecSystem() { specDraft.system_prompt = String(specState.defaults.system_prompt || '') }
function resetRule(name) { specDraft.rules[name] = String(specRules.value[name] ?? '') }

/* 保存微调：系统提示词全文 + 与原文有差异的规则文件（未改不下发，覆盖文件保持最小） */
async function saveSpec() {
  if (!specSelId.value || specSaving.value) return
  const overrides = {}
  for (const name of Object.keys(specDraft.rules)) {
    if (isRuleDirty(name)) overrides[name] = specDraft.rules[name]
  }
  specSaving.value = true
  try {
    await api.submissionsSpecSave({
      submission_id: specSelId.value,
      system_prompt: specDraft.system_prompt,
      rules_overrides: overrides,
    })
    specState.saved[specSelId.value] = {
      system_prompt: specDraft.system_prompt, rules_overrides: overrides,
      updated_at: new Date().toLocaleString(),
    }
    ElMessage.success(`已保存微调：${specSelId.value} → projects/_overrides/${specSelId.value}.json`
      + `（规则覆盖 ${Object.keys(overrides).length} 项），运行时生效`)
  } catch (e) {
    notifyError(e, '保存微调失败')
  } finally {
    specSaving.value = false
  }
}

/* URL → store：进入页面 / 直接改地址栏时，把路由 pid 同步进全局 store（其他页随之一致） */
watch(() => route.params.pid, v => { if (v && v !== store.pid) setCurrent(v) }, { immediate: true })

/* store → 数据 + URL：全局切换项目（任意页下拉 / 删除项目自动切换）→ 重拉档案，地址栏对齐 */
watch(() => store.pid, async (v) => {
  if (v && route.params.pid !== v) router.replace({ path: '/arrange/' + v })
  currentEp.value = null
  await loadLibrary(v || '')
}, { immediate: true })

</script>

<style scoped>
.arr-page { max-width: none; }   /* 2026-11-30 用户反馈「右侧留白太多」：去掉 1560px 帽子，正文列 1fr 自动吃满 */
.proj-pick { width: 200px; }
.inline-note { margin-left: 8px; }
.run-label { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--el-color-warning); }
.foot-spacer { flex: 1; }

/* ==================================================================
   Rev.3.0 顶部分区：标题区 / 进度行 / 四页签+工具行 —— 四行分区各占一行，
   white-space: nowrap + flex 不换行（1280 宽实测不换行不挤压）
   ================================================================== */
.dc-head { margin-bottom: 14px; }
.dc-title-zone { display: flex; align-items: center; gap: 12px; flex-wrap: nowrap; }
.dc-title {
  margin: 0; font-size: 21px; line-height: 1.25; letter-spacing: 1px;
  color: var(--el-text-color-primary); font-family: var(--wb-font-heading);
}
.dc-save-badge {
  display: inline-flex; align-items: center; gap: 6px; font-size: 11.5px;
  font-family: var(--wb-font-heading); border-radius: 999px; padding: 2px 11px; line-height: 1.9;
  border: 1px solid; white-space: nowrap;
}
.dc-save-badge.clean { color: #4ADE80; border-color: rgba(34, 197, 94, 0.45); background: rgba(34, 197, 94, 0.08); }
.dc-save-badge.clean .dc-save-dot { background: #22C55E; }
.dc-save-badge.dirty { color: #FBBF24; border-color: rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.08); }
.dc-save-badge.dirty .dc-save-dot { background: #F59E0B; }
.dc-save-dot { width: 7px; height: 7px; border-radius: 50%; flex: 0 0 auto; }
.dc-subline {
  margin-top: 3px; font-size: 12.5px; color: var(--el-text-color-secondary);
  letter-spacing: 0.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  display: flex; align-items: center; gap: 8px;
}
.dc-progress-row {
  display: flex; align-items: center; gap: 7px; flex-wrap: nowrap;
  margin-top: 8px; white-space: nowrap; overflow: hidden;
}
.dc-prog-sep { color: var(--el-text-color-placeholder); flex: 0 0 auto; }
.dc-prog-chip {
  flex: 0 0 auto; font-size: 11.5px; font-family: var(--wb-font-heading);
  border-radius: 4px; padding: 0 8px; line-height: 1.9; border: 1px solid;
}
.dc-prog-chip.p-ok { color: #4ADE80; border-color: rgba(34, 197, 94, 0.45); background: rgba(34, 197, 94, 0.08); }
.dc-prog-chip.p-warn { color: #FBBF24; border-color: rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.08); }
.dc-prog-chip.p-run { color: #93C5FD; border-color: rgba(37, 99, 235, 0.45); background: rgba(37, 99, 235, 0.08); }
.dc-prog-chip.p-err { color: #FCA5A5; border-color: rgba(220, 38, 38, 0.5); background: rgba(220, 38, 38, 0.08); }
.dc-prog-chip.p-todo { color: var(--el-text-color-placeholder); border-color: var(--el-border-color); background: transparent; }
.dc-tabs-row { display: flex; align-items: center; gap: 10px; flex-wrap: nowrap; margin-top: 12px; }
.dc-tabs { flex: 0 0 auto; }
.dc-tabs .el-radio-button :deep(.el-radio-button__inner) { padding: 8px 18px; font-size: 13px; }
.dc-tools { flex: 0 0 auto; }

/* ==================================================================
   Rev.3.0 三栏：左=纯导航树（sticky 滚动） ｜ 中央=页签主画布 ｜ 右=检查器（分镜页签内部列）
   ================================================================== */
.dc-body { display: grid; grid-template-columns: 284px minmax(0, 1fr); gap: 14px; align-items: start; }
.dc-left {
  position: sticky; top: 8px;
  max-height: calc(100vh - 60px); overflow: auto;
  padding: 10px 10px 14px; border-radius: 12px;
  background: var(--el-bg-color-overlay); border: 1px solid var(--el-border-color-light);
}
.dc-main { min-width: 0; }
.col-title { font-size: 13px; letter-spacing: 1.5px; color: var(--el-text-color-regular); font-weight: 700; margin-bottom: 9px; }

/* ---- 左栏：集导航（一行一集 + 展开情节卡详情） ---- */
.ep-nav { display: flex; flex-direction: column; gap: 6px; }
.ep-nav-item {
  border: 1px solid var(--el-border-color-light); border-radius: 9px;
  background: var(--el-fill-color-lighter); overflow: hidden;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.ep-nav-item:hover { border-color: rgba(236, 72, 153, 0.5); }
.ep-nav-item.active {
  border-color: var(--el-color-primary);
  box-shadow: 0 0 0 1px rgba(236, 72, 153, 0.4);
  background: rgba(236, 72, 153, 0.07);
}
.ep-nav-row {
  display: flex; flex-direction: column; gap: 4px; width: 100%;
  padding: 8px 10px; cursor: pointer; user-select: none; text-align: left;
}
.ep-nav-no { font-size: 12px; color: var(--el-color-primary-light-3); flex: 0 0 auto; }
.ep-nav-meta {
  flex: 1; min-width: 0; font-size: 11px; color: var(--el-text-color-secondary);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.ep-nav-meta b { color: var(--el-text-color-primary); font-family: var(--wb-font-heading); }
.ep-nav-meta b.done { color: #4ADE80; }
.ep-nav-detail { border-top: 1px dashed var(--el-border-color-lighter); padding: 8px 10px 9px; }
.epd-line { font-size: 11px; line-height: 1.65; color: var(--el-text-color-secondary); margin-top: 4px; }
.epd-line:first-child { margin-top: 0; }
.epd-line b {
  color: var(--el-color-primary-light-3); margin-right: 6px; flex: 0 0 auto;
}

/* ---- 左栏：场次列表（点击过滤中央画布） ---- */
.scene-nav2 { display: flex; flex-direction: column; gap: 5px; }
.sc2-row {
  appearance: none; display: flex; align-items: center; gap: 6px; width: 100%;
  padding: 7px 10px; border-radius: 8px; cursor: pointer; text-align: left;
  border: 1px solid transparent; background: var(--el-fill-color-lighter);
  color: var(--el-text-color-regular); font-size: 12px;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.sc2-row:hover { border-color: rgba(236, 72, 153, 0.4); }
.sc2-row.on {
  border-color: var(--el-color-primary); background: rgba(236, 72, 153, 0.08);
}
.sc2-row.on .sc2-name { color: var(--el-text-color-primary); }
.sc2-id { font-size: 11px; color: #93C5FD; flex: 0 0 auto; }
.sc2-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
.sc2-meta { flex: 0 0 auto; font-size: 10.5px; color: var(--el-text-color-placeholder); font-family: var(--wb-font-heading); }
.sc2-note { margin-top: 6px; line-height: 1.6; }

/* ---- 左栏：本集资产与调度（折叠紧凑块） ---- */
.asset-collapse {
  margin-top: 12px; border: 1px solid var(--el-border-color-light);
  border-radius: 9px; background: var(--el-fill-color-lighter); padding: 0 10px;
}
.asset-collapse :deep(.el-collapse-item__header) {
  font-size: 12px; color: var(--el-text-color-regular); background: transparent; border-bottom: none;
}
.asset-collapse :deep(.el-collapse-item__wrap) { background: transparent; border-bottom: none; }
.asset-collapse .ce-label { margin: 2px 0 5px; }
.asset-collapse .crowd-plan { font-size: 11.5px; }

.block {
  background: var(--el-bg-color-overlay); border: 1px solid var(--el-border-color-light);
  border-radius: 12px; padding: 12px 16px; margin-bottom: 12px;
}
.block-title { display: flex; align-items: center; gap: 8px; font-size: 13.5px; font-weight: 700; color: var(--el-text-color-regular); margin-bottom: 9px; flex-wrap: wrap; }
.block-no { color: var(--el-color-primary); font-size: 13px; }
.block-title .head-actions { margin-left: auto; display: inline-flex; gap: 8px; }
.crowd-plan { font-size: 12.5px; line-height: 1.75; color: var(--el-text-color-regular); white-space: pre-wrap; }

/* 轻量引用 chip：名字 + 状态点 + 跳资料库（替代完整素材卡） */
.chip-row { display: flex; flex-wrap: wrap; gap: 7px; }
.ref-chip {
  appearance: none; display: inline-flex; align-items: center; gap: 6px; cursor: pointer;
  font-size: 12.5px; color: var(--el-text-color-regular);
  border: 1px solid var(--el-border-color); border-radius: 999px; padding: 4px 12px;
  background: var(--el-fill-color-lighter);
  transition: border-color 0.15s ease, background 0.15s ease, transform 0.15s ease;
}
.ref-chip:hover { border-color: var(--el-color-primary); transform: translateY(-1px); }
.ref-chip .ref-dot { width: 8px; height: 8px; border-radius: 50%; flex: 0 0 auto; }
.ref-chip.is-done { border-color: rgba(34, 197, 94, 0.45); }
.ref-chip.is-done .ref-dot { background: #22C55E; box-shadow: 0 0 0 2px rgba(34, 197, 94, 0.22); }
.ref-chip.is-todo .ref-dot { background: #64748B; box-shadow: 0 0 0 2px rgba(100, 116, 139, 0.22); }
.ref-chip.scene { border-style: dashed; }

/* ---- 补齐队列 ---- */
.q-note { margin: -3px 0 10px; line-height: 1.6; }
.q-empty { padding: 8px 2px; line-height: 1.7; }
.all-done-note {
  display: flex; align-items: center; gap: 8px; padding: 12px 14px; border-radius: 10px;
  border: 1px solid rgba(34, 197, 94, 0.4); background: rgba(34, 197, 94, 0.07);
  color: #4ADE80; font-size: 12.5px; line-height: 1.6;
}
.queue-list { display: flex; flex-direction: column; gap: 8px; }
.q-row {
  display: flex; align-items: center; gap: 12px; padding: 9px 12px;
  border: 1px solid var(--el-border-color-light); border-radius: 10px;
  background: var(--el-fill-color-lighter);
}
.q-row.is-flash { animation: rowFlash 1.6s ease; }
@keyframes rowFlash {
  0%, 60% { border-color: rgba(34, 197, 94, 0.85); background: rgba(34, 197, 94, 0.1); }
  100% { border-color: var(--el-border-color-light); background: var(--el-fill-color-lighter); }
}
.q-thumb {
  position: relative; flex: 0 0 86px; width: 86px; aspect-ratio: 9 / 16; max-height: 108px;
  border-radius: 8px; overflow: hidden; background: #0D1526;
  border: 1px solid var(--el-border-color-lighter);
}
.q-pending {
  position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 5px; color: var(--el-text-color-placeholder); font-size: 11px;
  background: repeating-linear-gradient(45deg, rgba(255, 255, 255, 0.025) 0 8px, transparent 8px 16px);
}
.q-pct { font-size: 15px; color: #93C5FD; }
.q-bar { position: absolute; left: 6px; right: 6px; bottom: 8px; height: 4px; border-radius: 2px; background: rgba(255, 255, 255, 0.12); overflow: hidden; }
.q-bar-fill { display: block; height: 100%; background: linear-gradient(90deg, #2563EB, #EC4899); transition: width 0.3s ease; }
.q-meta { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
.q-meta-top { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.id-chip {
  font-size: 11px; color: var(--el-color-primary-light-3);
  border: 1px solid rgba(236, 72, 153, 0.35); border-radius: 4px; padding: 0 6px;
  background: rgba(236, 72, 153, 0.08); line-height: 1.7;
}
.q-label { font-size: 12px; color: var(--el-text-color-regular); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; min-width: 100px; }
.q-prompt-ex {
  font-size: 11.5px; line-height: 1.55; color: var(--el-text-color-secondary);
  font-family: var(--wb-font-heading);
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden;
}
.q-actions { flex: 0 0 auto; display: inline-flex; align-items: center; gap: 6px; }
.sheet { display: flex; flex-direction: column; gap: 10px; }
.sheet-row { display: flex; flex-direction: column; gap: 3px; }
.sheet-k { font-size: 11px; letter-spacing: 1px; color: var(--el-color-primary-light-3); font-family: var(--wb-font-heading); }
.sheet-v { font-size: 12px; line-height: 1.6; color: var(--el-text-color-regular); white-space: pre-wrap; word-break: break-all; max-height: 150px; overflow: auto; }
.sheet-v.mono { font-family: var(--wb-font-heading); color: var(--el-text-color-secondary); }

/* ---- 剧本模式 ---- */
.scene-pick { width: 300px; }
.scene-budget { margin: 2px 0 12px; }
.budget-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12.5px; color: var(--el-text-color-regular); margin-bottom: 6px; }
.budget-state { font-size: 11.5px; font-family: var(--wb-font-heading); border: 1px solid; border-radius: 4px; padding: 0 7px; line-height: 1.8; }
.budget-state.bs-ok { color: #4ADE80; border-color: rgba(34, 197, 94, 0.5); background: rgba(34, 197, 94, 0.08); }
.budget-state.bs-warn { color: #FBBF24; border-color: rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.08); }
.budget-state.bs-bad { color: #FCA5A5; border-color: rgba(220, 38, 38, 0.5); background: rgba(220, 38, 38, 0.08); }
.budget-state.bs-none { color: var(--el-text-color-placeholder); border-color: var(--el-border-color); }
.budget-bar { position: relative; height: 8px; border-radius: 4px; background: rgba(255, 255, 255, 0.08); overflow: hidden; }
.budget-tol { position: absolute; top: 0; bottom: 0; background: rgba(34, 197, 94, 0.16); border-left: 1px dashed rgba(34, 197, 94, 0.5); border-right: 1px dashed rgba(34, 197, 94, 0.5); }
.budget-fill { position: absolute; left: 0; top: 0; bottom: 0; background: linear-gradient(90deg, #2563EB, #EC4899); transition: width 0.3s ease; }
.budget-fill.bf-ok { background: linear-gradient(90deg, #16A34A, #4ADE80); }
.budget-fill.bf-warn { background: linear-gradient(90deg, #D97706, #FBBF24); }
.budget-fill.bf-bad { background: linear-gradient(90deg, #DC2626, #F87171); }

.script-cols { display: grid; grid-template-columns: minmax(250px, 5fr) minmax(0, 7fr); gap: 12px; align-items: stretch; }
.col-head { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--el-text-color-regular); margin-bottom: 7px; font-weight: 700; }
.flow-list { display: flex; flex-direction: column; gap: 5px; max-height: calc(100vh - 330px); min-height: 320px; overflow: auto; padding-right: 4px; }
.flow-row {
  display: flex; align-items: flex-start; gap: 8px; padding: 7px 9px; border-radius: 8px; cursor: pointer;
  border: 1px solid transparent; background: var(--el-fill-color-lighter);
  transition: border-color 0.15s ease, background 0.15s ease;
}
.flow-row:hover { border-color: rgba(236, 72, 153, 0.4); }
.flow-row.is-claimed { border-color: rgba(34, 197, 94, 0.35); }
.flow-row.is-unclaimed { border-color: rgba(100, 116, 139, 0.4); background: rgba(100, 116, 139, 0.07); }
.flow-row.is-unclaimed .beat-body { opacity: 0.68; }
.flow-row.is-dup { border-color: rgba(220, 38, 38, 0.45); background: rgba(220, 38, 38, 0.07); }
.flow-row.is-hot { border-color: var(--el-color-primary); background: rgba(236, 72, 153, 0.08); }
.beat-no {
  flex: 0 0 22px; height: 22px; display: inline-flex; align-items: center; justify-content: center;
  border-radius: 6px; background: rgba(236, 72, 153, 0.14); color: var(--el-color-primary-light-3); font-size: 11px;
}
.beat-body { flex: 1; min-width: 0; }
.beat-line { font-size: 12.5px; line-height: 1.55; color: var(--el-text-color-primary); }
.beat-speaker { color: var(--el-color-primary-light-3); font-weight: 600; margin-right: 5px; white-space: nowrap; }
.beat-text { word-break: break-all; }
.beat-delivery { font-size: 11px; line-height: 1.5; color: var(--el-text-color-placeholder); margin-top: 2px; }
.beat-action { font-size: 12px; line-height: 1.55; color: var(--el-text-color-secondary); }
.beat-claims { display: flex; flex-direction: column; align-items: flex-end; gap: 3px; flex: 0 0 auto; max-width: 118px; }
.claim-chip {
  appearance: none; cursor: pointer; font-size: 10.5px; color: #93C5FD; font-family: var(--wb-font-heading);
  border: 1px solid rgba(37, 99, 235, 0.45); border-radius: 4px; padding: 0 5px; line-height: 1.7;
  background: rgba(37, 99, 235, 0.1);
}
.claim-chip.hot { color: #F9A8D4; border-color: rgba(236, 72, 153, 0.6); background: rgba(236, 72, 153, 0.15); }
.unclaimed-chip { font-size: 10.5px; color: var(--el-text-color-placeholder); border: 1px dashed var(--el-border-color); border-radius: 4px; padding: 0 5px; line-height: 1.7; }
.dup-chip { flex: 0 0 auto; }

.shot-scroll { max-height: calc(100vh - 330px); min-height: 320px; overflow: auto; padding-right: 4px; }
.shot-table { display: flex; flex-direction: column; gap: 4px; }
.shot-thead, .shot-row {
  display: grid; grid-template-columns: 96px 72px 54px 92px 108px minmax(180px, 1fr) 84px 84px;
  gap: 8px; align-items: start;
}
.shot-thead {
  position: sticky; top: 0; z-index: 1; font-size: 11px; letter-spacing: 1px;
  color: var(--el-text-color-placeholder); padding: 4px 8px;
  background: var(--el-bg-color-overlay);
}
.shot-row {
  padding: 7px 8px; border-radius: 8px; cursor: pointer;
  border: 1px solid var(--el-border-color-lighter); background: var(--el-fill-color-lighter);
  transition: border-color 0.15s ease, background 0.15s ease;
}
.shot-row:hover { border-color: rgba(236, 72, 153, 0.4); }
.shot-row.is-hot { border-color: var(--el-color-primary); background: rgba(236, 72, 153, 0.08); }
.shot-id { font-size: 12px; color: var(--el-color-primary-light-3); word-break: break-all; }
.shot-sec { display: flex; flex-direction: column; gap: 2px; font-size: 12px; color: var(--el-text-color-primary); }
.sec-est { font-size: 10.5px; color: var(--el-text-color-placeholder); }
.sec-est.over { color: #FCA5A5; }
.over-tag { font-size: 10px; color: #FCA5A5; border: 1px solid rgba(220, 38, 38, 0.5); border-radius: 3px; padding: 0 4px; line-height: 1.6; width: fit-content; }
.size-chip { font-size: 10.5px; font-family: var(--wb-font-heading); border-radius: 4px; padding: 0 6px; line-height: 1.8; border: 1px solid; }
.sz-extreme-wide { color: #C4B5FD; border-color: rgba(139, 92, 246, 0.5); background: rgba(139, 92, 246, 0.12); }
.sz-wide { color: #93C5FD; border-color: rgba(37, 99, 235, 0.5); background: rgba(37, 99, 235, 0.12); }
.sz-medium { color: #6EE7B7; border-color: rgba(16, 185, 129, 0.5); background: rgba(16, 185, 129, 0.12); }
.sz-close { color: #FCD34D; border-color: rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.12); }
.sz-extreme-close { color: #F9A8D4; border-color: rgba(236, 72, 153, 0.5); background: rgba(236, 72, 153, 0.12); }
.shot-cam { font-size: 11.5px; color: var(--el-text-color-secondary); line-height: 1.5; overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; }
.shot-chars { display: flex; flex-wrap: wrap; gap: 4px; }
.shot-body { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.shot-action { font-size: 12px; line-height: 1.55; color: var(--el-text-color-regular); overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; }
.shot-claims { display: flex; flex-direction: column; gap: 3px; }
.shot-claim {
  display: inline-flex; align-items: baseline; gap: 5px; font-size: 11px; line-height: 1.5;
  color: var(--el-text-color-secondary); cursor: pointer; border-radius: 5px; padding: 1px 4px; width: fit-content;
}
.shot-claim:hover, .shot-claim.hot { background: rgba(236, 72, 153, 0.12); }
.shot-claim.act { color: var(--el-text-color-placeholder); }
.claim-no {
  appearance: none; cursor: pointer; flex: 0 0 auto; font-size: 10px; color: #F9A8D4; font-family: var(--wb-font-heading);
  border: 1px solid rgba(236, 72, 153, 0.5); border-radius: 4px; padding: 0 5px; line-height: 1.6;
  background: rgba(236, 72, 153, 0.1);
}
.claim-quote { word-break: break-all; }
.shot-frame { display: flex; align-items: flex-start; }
.shot-h3 { display: flex; align-items: flex-start; }
.no-shots { padding: 10px 2px; line-height: 1.7; }
.size-legend { margin-top: 8px; line-height: 1.7; }
.sb-empty { background: var(--el-bg-color-overlay); border: 1px dashed var(--el-border-color); border-radius: 10px; }
.sb-empty.wb-empty { padding: 30px 18px; }

/* AI 优化差异对照 */
.ai-diff-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.ai-diff-pre {
  margin: 6px 0 0; max-height: 380px; overflow: auto; font-size: 11.5px; line-height: 1.55;
  white-space: pre-wrap; word-break: break-word;
  background: var(--el-fill-color-light); border-radius: 8px; padding: 10px 12px;
  color: var(--el-text-color-regular);
}
.ai-diff-pre.hot { background: rgba(236, 72, 153, 0.07); border: 1px solid rgba(236, 72, 153, 0.3); }

/* 统一翻译弹窗（2026-11-29） */
.trans-bar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 10px; }
/* 译文查看切换（小工具位：标题行右侧，text 级小按钮） */
.pw-tools { display: inline-flex; align-items: center; gap: 2px; margin-left: auto; }
.trans-view { min-height: 200px; }
.trans-row { border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 8px 10px; margin-bottom: 10px; }
.trans-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.trans-head .mono { font-size: 12.5px; }
.trans-err { color: var(--el-color-danger); font-size: 11.5px; }
.trans-cols { margin-top: 8px; }
.trans-cols .ai-diff-pre { max-height: 220px; }
.trans-edit :deep(.el-textarea__inner) { font-size: 11.5px; line-height: 1.55; }

/* ---- 分镜页签主画布（Rev.3.0）：视频段大卡纵向堆叠 / 检查器 / 场次时间轴 ---- */
.bench-empty { background: var(--el-bg-color-overlay); border: 1px dashed var(--el-border-color); border-radius: 10px; }
.bench-empty.wb-empty { padding: 30px 18px; }
.bench-cols { display: grid; grid-template-columns: 236px minmax(420px, 1fr) minmax(400px, 30%); gap: 10px; align-items: start; }
.bench-cols.no-nav { grid-template-columns: minmax(420px, 1fr) minmax(400px, 30%); }
.bench-cols.no-insp { grid-template-columns: 236px minmax(420px, 1fr); }
.bench-cols.no-nav.no-insp { grid-template-columns: minmax(420px, 1fr); }
/* 1280 级别：收紧导航/检查器下限（验收标准 §响应式） */
@media (max-width: 1440px) {
  .bench-cols { grid-template-columns: 210px minmax(380px, 1fr) minmax(360px, 30%); }
  .bench-cols.no-nav { grid-template-columns: minmax(380px, 1fr) minmax(360px, 30%); }
  .bench-cols.no-insp { grid-template-columns: 210px minmax(380px, 1fr); }
}

/* 手机窄屏兼容（2026-11-29）：三栏纵向堆叠，导航/编辑器/检查器各占满宽 */
@media (max-width: 768px) {
  .bench-cols, .bench-cols.no-nav, .bench-cols.no-insp, .bench-cols.no-nav.no-insp { grid-template-columns: 1fr; }
  .bench-nav { max-height: 260px; overflow: auto; }
  .bench-editor { min-height: 320px; }
  .bench-insp { max-height: none; }
  .dc-title-zone, .dc-tabs-row { flex-wrap: wrap; }
  .dc-title-zone .el-button, .dc-tabs-row .el-button { margin-left: 0; }
  /* 审片时间轴：段块纵向可滚动 */
  .rv-timeline, .rv-lane { overflow-x: auto; }
}

/* ===== 左：分镜段导航 ===== */
.bench-nav {
  background: var(--el-fill-color-lighter); border: 1px solid var(--el-border-color-light);
  border-radius: 10px; padding: 8px; display: flex; flex-direction: column; min-width: 0;
}
.nav-head { font-size: 12px; padding: 2px 4px 6px; }
.nav-scroll { max-height: calc(100vh - 190px); overflow: auto; display: flex; flex-direction: column; gap: 3px; }
.nav-scene { font-size: 10.5px; padding: 4px 4px 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.nav-seg {
  appearance: none; display: flex; align-items: center; gap: 6px; width: 100%;
  padding: 5px 7px; border: 1px solid transparent; border-radius: 7px; cursor: pointer;
  background: transparent; color: var(--el-text-color-regular); text-align: left;
  transition: background 0.12s ease, border-color 0.12s ease;
}
.nav-seg:hover { background: rgba(236, 72, 153, 0.08); border-color: rgba(236, 72, 153, 0.35); }
.nav-seg.sel { border-color: var(--el-color-primary); background: rgba(236, 72, 153, 0.1); }
.ns-id { font-size: 12px; flex: 0 0 auto; }
.ns-meta { font-size: 10.5px; color: var(--el-text-color-secondary); font-family: var(--wb-font-heading); white-space: nowrap; flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.ns-dots { display: flex; gap: 3px; flex: 0 0 auto; }
.ns-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--el-border-color); display: block; }
.ns-dot.ok { background: #4ADE80; }

/* ===== 中：当前分镜编辑区 ===== */
.bench-editor {
  background: var(--el-fill-color-lighter); border: 1px solid var(--el-border-color-light);
  border-radius: 10px; padding: 10px 12px; min-width: 0; display: flex; flex-direction: column;
}
.seg-head-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.seg-head-bar b { font-size: 14px; }
.frame-preview {
  border-radius: 8px; border: 1px solid var(--el-border-color-lighter); background: #0D1526;
  min-height: 150px; max-height: 260px; display: flex; align-items: center; justify-content: center;
  overflow: hidden; margin-bottom: 8px;
}
.frame-preview img { width: 100%; height: 100%; object-fit: contain; display: block; }
.fp-empty { display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 26px 12px; text-align: center; }
.fp-t { font-size: 13px; color: var(--el-text-color-primary); }
.ed-scroll { padding-right: 2px; }   /* 2026-11-29 重构：取消嵌套滚动——整页主滚动，切镜卡自适应高度 */
.ed-foot { display: flex; align-items: center; gap: 10px; justify-content: flex-end; padding-top: 8px; margin-top: 4px;
           border-top: 1px dashed var(--el-border-color-lighter); }

/* ===== 右：检查器标签页 ===== */
.bench-insp {
  background: var(--el-fill-color-lighter); border: 1px solid var(--el-border-color-light);
  border-radius: 10px; padding: 4px 12px 10px; min-width: 0;
}
.insp-tabs :deep(.el-tabs__header) { margin-bottom: 8px; }
.insp-tabs :deep(.el-tabs__item) { font-size: 13px; }
.insp-tabs :deep(.el-tabs__content) { overflow: visible; }
.insp-btn { width: 100%; margin-left: 0; margin-bottom: 8px; }
.insp-btn + .insp-btn { margin-left: 0; }
.gen-meta { line-height: 1.7; font-size: 12px; }
.gen-meta b { color: var(--el-text-color-primary); font-family: var(--wb-font-heading); }

/* ===== 三栏提示词工作台（原料 | 动作+参数 | 终稿） ===== */
.pw-col {
  background: var(--el-fill-color-lighter); border: 1px solid var(--el-border-color-light);
  border-radius: 10px; padding: 10px 12px; min-width: 0;
}
.pw-title { font-size: 13px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.pw-scroll { max-height: calc(100vh - 240px); overflow: auto; padding-right: 2px; }
.pw-block { background: var(--el-fill-color-blank); border: 1px solid var(--el-border-color-lighter);
            border-radius: 8px; padding: 8px 10px; margin-bottom: 8px; }
.pw-block-t { font-size: 12px; color: var(--el-text-color-regular); font-weight: 600; margin-bottom: 6px;
              display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.pw-block .dim-note { font-weight: 400; }
.pw-btn { width: 100%; margin-left: 0; margin-bottom: 6px; }
.pw-btn + .pw-btn { margin-left: 0; }
.pw-warn { border-color: rgba(245, 158, 11, 0.4); background: rgba(245, 158, 11, 0.06); }
.pw-actions { display: flex; gap: 8px; align-items: center; margin-top: 8px; flex-wrap: wrap; }
.pw-note { margin-top: 6px; font-size: 11px; }
.prompt-text { width: 100%; }
.prompt-text :deep(textarea) { font-size: 11.5px; line-height: 1.55; font-family: var(--wb-font-heading, monospace); }
.beat-edit { display: flex; align-items: center; gap: 6px; margin: 4px 0; }
.beat-edit .el-input { flex: 1; min-width: 0; }

/* 段卡 mini 形态 + 中缝折叠 */
.bench-cards.mini-cards { }
.bench-scene-head.mini { padding: 2px 4px; margin: 6px 0 4px; }
.seg-card.mini { padding: 7px 8px; margin-bottom: 6px; cursor: pointer; border-radius: 8px;
                 border: 1px solid var(--el-border-color-light); background: var(--el-fill-color-blank); }
.seg-card.mini:hover { border-color: rgba(236, 72, 153, 0.4); }
.seg-card.mini.sel { border-color: var(--el-color-primary); background: rgba(236, 72, 153, 0.07); }
.sg-head2 { display: flex; align-items: center; gap: 6px; font-size: 12px; }
.sg-sub2 { font-size: 11px; color: var(--el-text-color-secondary); margin-top: 2px; }
.mini-chips { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 4px; }
.mini-chip { font-size: 10px; font-family: var(--wb-font-heading); border-radius: 4px; padding: 0 4px;
             line-height: 1.7; border: 1px solid var(--el-border-color); color: var(--el-text-color-placeholder); }
.mini-chip.ok { color: #4ADE80; border-color: rgba(34, 197, 94, 0.4); background: rgba(34, 197, 94, 0.08); }
.cards-head { font-size: 12px; margin-bottom: 6px; }

/* 场次标题行：{场次名} · 镜头序列 · N 段 / M 秒 */
.bench-scene-head {
  display: flex; align-items: center; gap: 8px; margin: 2px 0 8px; padding: 6px 12px;
  border-radius: 8px; background: rgba(37, 99, 235, 0.07); border: 1px dashed rgba(37, 99, 235, 0.3);
}
.bench-scene-head .bsh-id { color: #93C5FD; font-size: 12px; }
.bsh-name { font-size: 12.5px; color: var(--el-text-color-primary); font-weight: 600; }
.bsh-meta { margin-left: auto; font-size: 11px; color: var(--el-text-color-secondary); font-family: var(--wb-font-heading); white-space: nowrap; }

/* 视频段卡：一段一卡（头行 → 副行 → 切镜清单 → 主按钮），纵向堆叠 */
.bench-cards { display: flex; flex-direction: column; gap: 6px; min-width: 0; max-height: calc(100vh - 140px); overflow: auto; }
.seg-card {
  border: 1px solid var(--el-border-color-light); border-radius: 12px;
  background: var(--el-fill-color-lighter); overflow: hidden; cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.seg-card:hover { border-color: rgba(236, 72, 153, 0.5); }
.seg-card.sel {
  border-color: var(--el-color-primary);
  box-shadow: 0 0 0 1px var(--el-color-primary), 0 4px 14px rgba(236, 72, 153, 0.16);
}
.seg-card.is-ok { border-color: rgba(34, 197, 94, 0.45); }
.seg-card.is-revise { border-color: rgba(220, 38, 38, 0.45); }
.sg-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 10px 12px 4px; }
.sg-id { font-size: 13.5px; color: var(--el-text-color-primary); }
.sg-sub {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 2px 12px 8px; border-bottom: 1px dashed var(--el-border-color-lighter);
}
.sg-sub-sec { font-size: 12px; color: var(--el-text-color-secondary); white-space: nowrap; }
.sg-sub-sec b { color: var(--el-text-color-primary); font-family: var(--wb-font-heading); }
.sg-sub-action {
  flex: 1; min-width: 140px; font-size: 11.5px; color: var(--el-text-color-secondary);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
/* 切镜清单：编号列表（点切镜 → 检查器定位到该切编辑） */
.sg-cuts { display: flex; flex-direction: column; padding: 4px 8px 8px; gap: 2px; }
.sg-cut {
  appearance: none; display: flex; align-items: center; gap: 8px; width: 100%;
  padding: 5px 8px; border: 1px solid transparent; border-radius: 7px;
  background: transparent; cursor: pointer; text-align: left; color: var(--el-text-color-regular);
  transition: background 0.12s ease, border-color 0.12s ease;
}
.sg-cut:hover { background: rgba(236, 72, 153, 0.08); border-color: rgba(236, 72, 153, 0.35); }
.sg-cut-no {
  flex: 0 0 auto; font-size: 10.5px; color: #F9A8D4;
  border: 1px solid rgba(236, 72, 153, 0.5); border-radius: 4px; padding: 0 5px; line-height: 1.7;
  background: rgba(236, 72, 153, 0.1);
}
.sg-cut-frame {
  flex: 1; min-width: 0; font-size: 12px; line-height: 1.5; color: var(--el-text-color-regular);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.sg-cut-sec { flex: 0 0 auto; font-size: 11px; color: #93C5FD; }
.sg-cut-meta { flex: 0 0 auto; font-size: 10.5px; white-space: nowrap; }
.sg-cut-frame-ok { flex: 0 0 auto; color: #4ADE80; font-size: 11px; font-weight: 700; }
.st-chip2 { font-size: 10px; font-family: var(--wb-font-heading); border-radius: 4px; padding: 0 5px; line-height: 1.8; border: 1px solid; }
.st-chip2.ok { color: #4ADE80; border-color: rgba(34, 197, 94, 0.4); background: rgba(34, 197, 94, 0.08); }
.st-chip2.warn { color: #FBBF24; border-color: rgba(245, 158, 11, 0.45); background: rgba(245, 158, 11, 0.08); }
.st-chip2.dim2 { color: var(--el-text-color-placeholder); border-color: var(--el-border-color); background: transparent; }
.st-chip2.rv.r-approved { color: #4ADE80; border-color: rgba(34, 197, 94, 0.45); background: rgba(34, 197, 94, 0.08); }
.st-chip2.rv.r-revise { color: #FCA5A5; border-color: rgba(220, 38, 38, 0.45); background: rgba(220, 38, 38, 0.08); }
.st-chip2.rv.r-none, .st-chip2.rv.r-pending { color: #93C5FD; border-color: rgba(37, 99, 235, 0.4); background: rgba(37, 99, 235, 0.08); }

/* 右侧镜头检查器 */
.bench-inspector {
  position: sticky; top: 8px; background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color-light); border-radius: 10px; padding: 10px 12px;
  max-height: calc(100vh - 60px); overflow: auto;
}
/* 头部加强：关键帧预览大图（已生成首图回显） + 生成信息块（模型/时长/参考资产）+ 快捷入口 */
.insp-head2 { display: flex; gap: 10px; margin-bottom: 10px; }
.insp-frame {
  flex: 0 0 72px; width: 72px; aspect-ratio: 9 / 16; max-height: 128px;
  border-radius: 8px; overflow: hidden; border: 1px solid var(--el-border-color-light);
  background: #0D1526;
}
.insp-frame img { width: 100%; height: 100%; object-fit: cover; display: block; }
.insp-frame-none {
  width: 100%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 4px; color: var(--el-text-color-placeholder); font-size: 10px;
  background: repeating-linear-gradient(45deg, rgba(255, 255, 255, 0.025) 0 8px, transparent 8px 16px);
}
.insp-geninfo { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
.gi-title { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.gi-title b { font-size: 13.5px; color: var(--el-text-color-primary); }
.gi-row { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; font-size: 11.5px; color: var(--el-text-color-secondary); }
.gi-row b { color: var(--el-text-color-primary); }
.gi-k {
  flex: 0 0 auto; font-size: 10px; letter-spacing: 1px; color: var(--el-color-primary-light-3);
  font-family: var(--wb-font-heading);
}
.gi-refs { align-items: flex-start; }

/* P1-02 检查器折叠 */
.bench-insp { position: relative; }
.insp-fold {
  position: absolute; top: 2px; right: 2px; z-index: 3; width: 20px; height: 20px;
  border: 1px solid var(--el-border-color); border-radius: 4px; background: var(--el-bg-color);
  color: var(--el-text-color-secondary); cursor: pointer; font-size: 11px; line-height: 1;
  display: inline-flex; align-items: center; justify-content: center; padding: 0;
}
.insp-fold:hover { border-color: var(--el-color-primary); color: var(--el-color-primary); }
.bench-insp-collapsed {
  display: flex; align-items: center; gap: 10px; padding: 8px 12px;
  border: 1px dashed var(--el-border-color-lighter); border-radius: 8px;
}

/* P1-09 参考素材缩略图行 */
.ref-thumb-row { display: flex; align-items: flex-start; gap: 10px; margin-top: 6px; }
.ref-thumb-t { flex: 0 0 96px; padding-top: 4px; }
.ref-thumbs { display: flex; gap: 6px; flex-wrap: wrap; flex: 1; min-width: 0; }
.ref-thumb { width: 54px; height: 54px; border-radius: 6px; border: 1px solid var(--el-border-color-lighter); cursor: zoom-in; }
.ref-thumb-err { display: flex; align-items: center; justify-content: center; font-size: 11px; color: var(--el-color-danger); background: var(--el-fill-color-lighter); cursor: default; }
.gi-chip-row { flex: 1; min-width: 0; }
.gi-chip-row .ref-chip { font-size: 11px; padding: 2px 9px; }
.gi-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 2px; }
.gi-actions .el-button { margin-left: 0; }
.cut-flash { animation: cutFlash 1.8s ease; }
@keyframes cutFlash {
  0%, 55% { background: rgba(236, 72, 153, 0.14); box-shadow: 0 0 0 1px rgba(236, 72, 153, 0.5); border-radius: 6px; }
  100% { background: transparent; }
}
.insp-collapse { border-top: none; border-bottom: none; }
.insp-collapse :deep(.el-collapse-item__header) {
  font-size: 12px; color: var(--el-text-color-regular); background: transparent;
  border-bottom: 1px dashed var(--el-border-color-lighter);
}
.insp-collapse :deep(.el-collapse-item__wrap) { background: transparent; border-bottom: none; }
.plot-cut { padding: 7px 0; border-bottom: 1px dashed var(--el-border-color-lighter); }
.plot-cut:last-child { border-bottom: none; }
.plot-claim { display: flex; align-items: baseline; gap: 5px; font-size: 11.5px; line-height: 1.55; color: var(--el-text-color-regular); margin-top: 3px; }
.plot-claim.act { color: var(--el-text-color-secondary); }
.plot-quote { word-break: break-all; }
.cut-edit { padding: 8px 0; border-bottom: 1px dashed var(--el-border-color-lighter); }

/* ---- 导演台重构（2026-11-29 用户定案）---- */
.nav-fold { margin-left: auto; background: none; border: none; color: var(--el-text-color-placeholder);
            cursor: pointer; font-size: 13px; padding: 0 4px; }
.nav-fold:hover { color: var(--el-text-color-regular); }
/* 切镜紧凑卡：默认摘要两行，选中展开全编辑 */
.cut-card { border: 1px solid var(--el-border-color-lighter); border-radius: 8px; margin-bottom: 8px;
            background: var(--el-bg-color-overlay); overflow: hidden; transition: border-color 0.12s ease; }
.cut-card.open { border-color: rgba(236, 72, 153, 0.55); }
.cut-card-head { appearance: none; display: flex; align-items: center; gap: 8px; width: 100%;
                 padding: 7px 10px; background: transparent; border: none; cursor: pointer;
                 color: var(--el-text-color-regular); text-align: left; }
.cut-card-head:hover { background: rgba(236, 72, 153, 0.06); }
.cut-sec { font-size: 12px; color: var(--el-text-color-secondary); flex: 0 0 auto; }
.cut-fold { margin-left: auto; font-size: 11px; flex: 0 0 auto; }
.cut-brief { padding: 0 10px 8px; display: flex; flex-direction: column; gap: 3px; }
.cb-line { font-size: 12.5px; line-height: 1.55; display: -webkit-box; -webkit-box-orient: vertical;
           -webkit-line-clamp: 2; overflow: hidden; overflow-wrap: anywhere; }
.cut-edit-body { padding: 2px 10px 10px; }
/* 提示词工作区：预览（章节卡）+ 全屏编辑 */
.pw-cut-link { padding: 4px 8px; background: rgba(236, 72, 153, 0.08); border-radius: 6px;
               margin-bottom: 8px; font-size: 11.5px; }
.pw-meta { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.pw-sections { display: flex; flex-direction: column; gap: 6px; margin-bottom: 8px; }
.pw-sec { border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 7px 10px;
          background: var(--el-bg-color-overlay); }
.pw-sec-t { font-size: 12.5px; }
.pw-sec-desc { font-size: 11.5px; margin-top: 2px; }
.pw-clamp { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 8; overflow: hidden;
            overflow-wrap: anywhere; line-height: 1.65; font-size: 12px; }
.pw-open-full { width: 100%; margin-left: 0; }
.pw-full-mask { position: fixed; inset: 0; background: rgba(0, 0, 0, 0.55); z-index: 999; }
.pw-fullscreen { position: fixed; inset: 24px; z-index: 1000; overflow: auto;
                 background: var(--el-bg-color); border: 1px solid var(--el-border-color-light);
                 border-radius: 12px; padding: 16px 20px 20px; box-shadow: 0 12px 48px rgba(0, 0, 0, 0.4); }
.pw-full-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
.pw-full-head b { font-size: 15px; }
.pw-full-editor { max-height: calc(100vh - 180px); overflow: auto; }
.cut-edit:last-child { border-bottom: none; }
.cut-tag { display: flex; align-items: center; gap: 6px; font-size: 11px; color: #F9A8D4; margin-bottom: 5px; flex-wrap: wrap; }
.sec-num { width: 104px; }
.ce-label { display: flex; flex-direction: column; gap: 2px; font-size: 11px; color: var(--el-text-color-placeholder); margin: 5px 0 3px; }
.cam-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
.cam-grid .cam-lens { grid-column: 1 / -1; margin: 0; }
.cam-sum { margin-top: 8px; }
.cam-sum.over { color: #FCA5A5; }
.snd-line { display: flex; align-items: baseline; gap: 5px; font-size: 11.5px; line-height: 1.6; color: var(--el-text-color-regular); margin-top: 3px; }
.snd-speaker { color: var(--el-color-primary-light-3); font-weight: 600; white-space: nowrap; }
.snd-text { word-break: break-all; }
.ref-files { font-size: 10.5px; font-family: var(--wb-font-heading); word-break: break-all; line-height: 1.6; }
.anchor-row { display: flex; gap: 8px; align-items: flex-start; }
.anchor-thumb { flex: 0 0 56px; width: 56px; aspect-ratio: 9 / 16; max-height: 100px; border-radius: 6px; overflow: hidden; border: 1px solid var(--el-border-color-lighter); background: #0D1526; }
.anchor-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.anchor-txt { flex: 1; min-width: 0; font-size: 12px; line-height: 1.6; color: var(--el-text-color-regular); }
.anchor-txt .dim-note { margin-top: 2px; }
.gen-row { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; margin-top: 7px; }
.gen-row.col { flex-direction: column; align-items: stretch; }
.prompt-bar { display: flex; align-items: center; gap: 8px; }
.prompt-bar .ce-label { flex: 1; flex-direction: row; align-items: center; gap: 6px; margin: 0; }
.prompt-bar .ce-label span:first-child { color: var(--el-text-color-placeholder); }
.prompt-text :deep(textarea) { font-family: var(--wb-font-heading); font-size: 11.5px; line-height: 1.6; }
.warn-text { color: #FBBF24; line-height: 1.6; }
.insp-foot { display: flex; align-items: center; gap: 8px; margin-top: 10px; padding-top: 9px; border-top: 1px dashed var(--el-border-color-light); }
.diff-note { flex: 1; font-size: 11px; line-height: 1.5; color: var(--el-text-color-placeholder); }
.diff-note.dirty { color: #FBBF24; }
.insp-flash { margin-top: 8px; }
.insp-empty { display: flex; flex-direction: column; align-items: center; gap: 7px; padding: 44px 16px; text-align: center; }
.insp-empty-icon { font-size: 34px; color: var(--el-text-color-placeholder); }
.insp-empty b { font-size: 14px; color: var(--el-text-color-primary); }
.insp-empty p { margin: 0; font-size: 12px; line-height: 1.7; color: var(--el-text-color-secondary); max-width: 260px; }
.insp-list { line-height: 1.7; max-width: 280px; }

.tl-bar { display: flex; gap: 4px; height: 64px; }
.tl-seg {
  flex-basis: 0; min-width: 56px; border-radius: 8px; cursor: pointer; border: 1px solid;
  display: flex; overflow: hidden; padding: 0; appearance: none;
  transition: box-shadow 0.15s ease, filter 0.15s ease;
  position: relative; color: var(--el-text-color-regular); background: rgba(148, 163, 184, 0.10);
}
.tl-thumb { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; opacity: 0.9; pointer-events: none; }
.tl-shade { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(2,6,23,0.05) 30%, rgba(2,6,23,0.78) 100%); pointer-events: none; }
.tl-txt { position: relative; z-index: 1; display: flex; flex-direction: column; justify-content: flex-end;
          align-items: flex-start; gap: 1px; padding: 0 6px 4px; min-width: 0; width: 100%; }
.tl-txt.center { justify-content: center; align-items: center; padding-bottom: 0; }
.tl-seg .tl-label, .tl-seg .tl-sec { text-shadow: 0 1px 3px rgba(0, 0, 0, 0.85); }
.tl-seg.rv-playing { box-shadow: 0 0 0 2px var(--el-color-primary); }
.tl-seg:hover { filter: brightness(1.25); }
.tl-seg.rv-none, .tl-seg.rv-pending { background: rgba(37, 99, 235, 0.16); border-color: rgba(37, 99, 235, 0.45); color: #93C5FD; }
.tl-seg.rv-approved { background: rgba(34, 197, 94, 0.16); border-color: rgba(34, 197, 94, 0.5); color: #4ADE80; }
.tl-seg.rv-revise { background: rgba(220, 38, 38, 0.14); border-color: rgba(220, 38, 38, 0.5); color: #FCA5A5; }
.tl-seg.sel { box-shadow: 0 0 0 2px var(--el-color-primary); }
.tl-label { font-size: 11.5px; font-weight: 600; font-family: var(--wb-font-heading); white-space: nowrap;
            overflow: hidden; text-overflow: ellipsis; max-width: 100%; color: #F1F5F9; line-height: 1.3; }
.tl-sec { font-size: 10.5px; font-style: normal; opacity: 0.92; white-space: nowrap; overflow: hidden;
          text-overflow: ellipsis; max-width: 100%; color: #CBD5E1; line-height: 1.3; }
/* 未生成段：可读的灰（非 placeholder），虚线框 + 居中文本 */
.tl-seg.rv-novid .tl-label { color: #B6C2D4; }
.tl-seg.rv-novid .tl-sec { color: #8B98AB; }
.tl-legend { margin-top: 7px; line-height: 1.6; }

/* ---- 审片工作台（Rev.3.0 Sprint 2）：播放器 / 章节时间轴 / 批注面板 ---- */
.rv-cols { display: grid; grid-template-columns: minmax(0, 1fr) 400px; gap: 12px; align-items: start; }
.rv-stage {
  display: flex; align-items: center; justify-content: center;
  min-height: 300px; background: #0D1526; border-radius: 12px;
  border: 1px solid var(--el-border-color-light); overflow: hidden; padding: 10px;
}
.rv-video {
  display: block; height: min(62vh, 460px); width: auto; max-width: 100%;
  object-fit: contain; background: #050B16; border-radius: 8px;
}
.rv-novid {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px;
  color: var(--el-text-color-placeholder); font-size: 13px; padding: 40px 16px; text-align: center;
}
.rv-novid .el-icon { font-size: 34px; }
.rv-err-note {
  margin-top: 8px; font-size: 12px; line-height: 1.6; color: #FBBF24;
  border: 1px dashed rgba(245, 158, 11, 0.5); border-radius: 8px; padding: 6px 10px;
}
.rv-now { display: flex; align-items: center; gap: 9px; margin-top: 10px; flex-wrap: wrap; }
.rv-now-id { font-size: 14px; color: var(--el-text-color-primary); }
.rv-clock {
  font-size: 12.5px; color: #93C5FD; font-family: var(--wb-font-heading);
  border: 1px solid rgba(37, 99, 235, 0.4); border-radius: 5px; padding: 0 7px; line-height: 1.8;
  background: rgba(37, 99, 235, 0.08);
}

/* 章节时间轴：复用镜头工作台 .tl-bar / .tl-seg 基础样式 + 审片增强（播放高亮 / 无视频灰 / 位置白线） */
.rv-tl { position: relative; height: 64px; margin-top: 10px; }
.rv-tl .tl-seg.playing { box-shadow: 0 0 0 2px #FFFFFF; filter: brightness(1.18); }
.rv-tl .tl-seg.rv-novid {
  background: rgba(100, 116, 139, 0.22); border-color: rgba(100, 116, 139, 0.55);
  border-style: dashed; color: var(--el-text-color-secondary);
}
.rv-cursor {
  position: absolute; top: -4px; bottom: -4px; width: 2px; margin-left: -1px; z-index: 2;
  background: #FFFFFF; box-shadow: 0 0 6px rgba(255, 255, 255, 0.85);
  pointer-events: none; transition: left 0.25s linear;
}
.rv-cursor::before {
  content: ''; position: absolute; top: -1px; left: -4px;
  border-left: 5px solid transparent; border-right: 5px solid transparent; border-top: 6px solid #FFFFFF;
}

/* 段内切刻度（切级生成 2026-11-29）：cutSeconds 比例细线，纯视觉展示切镜节奏 */
.tl-cut {
  position: absolute; top: 4px; bottom: 4px; width: 1px; z-index: 1;
  background: rgba(255, 255, 255, 0.55); pointer-events: none;
}

/* 批注面板 */
.rv-panel {
  position: sticky; top: 8px; background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color-light); border-radius: 10px; padding: 10px 12px;
  max-height: calc(100vh - 150px); overflow: auto;
}
.rp-head { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.rp-head b { font-size: 13.5px; color: var(--el-text-color-primary); }
.rp-head .el-radio-group { margin-left: auto; }
.rp-scope-label { flex: 0 0 auto; }
.rp-add {
  border: 1px dashed var(--el-border-color); border-radius: 8px; padding: 8px 9px;
  margin-bottom: 10px; display: flex; flex-direction: column; gap: 7px;
}
.rp-add-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rp-kind { width: 110px; flex: 0 0 auto; }
.rp-bind { flex: 1; min-width: 150px; text-align: right; }
.rp-bind b { color: var(--el-color-primary-light-3); }
.rp-add-foot { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rp-err { margin-bottom: 8px; line-height: 1.6; }
.rp-list { display: flex; flex-direction: column; gap: 7px; min-height: 40px; }
.rp-none { padding: 14px 2px; line-height: 1.7; text-align: center; }
.rp-note {
  border: 1px solid var(--el-border-color-light); border-left-width: 3px; border-radius: 8px;
  background: var(--el-bg-color-overlay); padding: 8px 10px; display: flex; flex-direction: column; gap: 6px;
}
.rp-note.st-open { border-left-color: #F59E0B; }
.rp-note.st-resolved { border-left-color: #22C55E; opacity: 0.88; }
.rp-note.st-wontfix { border-left-color: #64748B; opacity: 0.75; }
.rp-note-top { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.rp-kind-tag { font-family: var(--wb-font-heading); }
.rp-tc { font-size: 11px; color: #93C5FD; }
.rp-cut { color: #F0ABFC; background: rgba(240, 171, 252, 0.12); border-radius: 4px; padding: 1px 6px; }
.rp-sev { font-size: 12px; }
.rp-sev.sev-blocker { background: rgba(240, 116, 124, 0.16); border-radius: 4px; padding: 1px 5px; }
.rp-text { font-size: 12.5px; line-height: 1.65; color: var(--el-text-color-primary); white-space: pre-wrap; word-break: break-all; }
.rp-note-foot { display: flex; align-items: center; gap: 8px; }
.rp-note-foot .dim-note { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rp-legend { margin-top: 9px; line-height: 1.7; }
.rv-btn.danger { color: #FCA5A5; border-color: rgba(220, 38, 38, 0.45); }
.rv-btn.danger:hover { background: rgba(220, 38, 38, 0.12); border-color: rgba(220, 38, 38, 0.6); }

/* ---- 页头 / H3 ---- */
.h3-desc { font-size: 13px; line-height: 1.8; color: var(--el-text-color-regular); margin: 0 0 12px; }
.h3-ep-row { display: flex; align-items: center; gap: 10px; }

/* ---- 段编辑历史版本 Dialog（检查器「查看历史版本」入口） ---- */
.seg-hist-list { display: flex; flex-direction: column; gap: 6px; }
.seg-hist-row {
  display: flex; align-items: center; gap: 9px; padding: 7px 10px;
  border: 1px solid var(--el-border-color-light); border-radius: 8px;
  background: var(--el-fill-color-lighter);
}
.seg-hist-file { font-size: 11.5px; color: var(--el-text-color-regular); word-break: break-all; }
.seg-hist-pre {
  margin: 4px 0 0; padding: 9px 11px; font-size: 11px; line-height: 1.6; color: var(--el-text-color-secondary);
  font-family: var(--wb-font-heading); white-space: pre-wrap; word-break: break-all;
  background: rgba(255, 255, 255, 0.03); border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px; max-height: 240px; overflow: auto;
}
.h3-ep-label { font-size: 13px; color: var(--el-text-color-regular); }

/* ---- UX：演示横幅 / 骨架 / 错误面板 / 统一空态 ---- */
.demo-banner { margin-bottom: 14px; }
.demo-banner-title { font-weight: 600; }
.demo-banner-hint { display: block; font-size: 12px; color: var(--el-text-color-secondary); margin-top: 3px; font-weight: 400; }
.arr-skeleton { background: var(--el-bg-color-overlay); border: 1px solid var(--el-border-color-light); border-radius: 12px; padding: 22px 26px; }
.err-panel {
  background: rgba(220, 38, 38, 0.07); border: 1px solid rgba(220, 38, 38, 0.45);
  border-radius: 12px; padding: 26px 28px; max-width: 720px; margin: 30px auto;
  text-align: center;
}
.err-title { font-size: 17px; font-weight: 700; color: #FCA5A5; margin-bottom: 10px; font-family: var(--wb-font-heading); }
.err-hint { font-size: 13.5px; line-height: 1.7; color: var(--el-text-color-regular); margin-bottom: 8px; }
.err-detail {
  font-size: 11.5px; line-height: 1.6; color: var(--el-text-color-placeholder); font-family: var(--wb-font-heading);
  background: rgba(255, 255, 255, 0.03); border-radius: 6px; padding: 8px 10px; margin-bottom: 16px;
  white-space: pre-wrap; word-break: break-all; text-align: left;
}
.wb-empty { display: flex; flex-direction: column; align-items: center; gap: 8px; padding: 46px 20px; text-align: center; }
.wb-empty-icon { color: var(--el-text-color-placeholder); opacity: 0.85; }
.wb-empty-title { font-size: 14.5px; font-weight: 600; color: var(--el-text-color-primary); }
.wb-empty-hint { font-size: 12.5px; line-height: 1.7; color: var(--el-text-color-secondary); max-width: 460px; }
.wb-empty-btn { margin-top: 6px; }
.arr-empty { background: var(--el-bg-color-overlay); border: 1px dashed var(--el-border-color); border-radius: 12px; margin-top: 10px; }

/* 审片批注操作按钮（标记已处理 / 重开 / 删除） */
.rv-tag {
  flex: 0 0 auto; font-size: 10.5px; border-radius: 4px; padding: 0 5px; line-height: 1.7;
  border: 1px solid var(--el-border-color); color: var(--el-text-color-secondary); background: transparent;
}
.rv-tag.rv-approved { color: #22C55E; border-color: rgba(34, 197, 94, 0.5); background: rgba(34, 197, 94, 0.1); }
.rv-tag.rv-revise { color: #FCA5A5; border-color: rgba(220, 38, 38, 0.5); background: rgba(220, 38, 38, 0.1); }
.rv-btn {
  flex: 0 0 auto; font-size: 10.5px; line-height: 1.5; padding: 0 6px; border-radius: 4px;
  border: 1px solid var(--el-border-color); background: transparent; color: var(--el-text-color-regular); cursor: pointer;
}
.rv-btn.ok { color: #4ADE80; border-color: rgba(34, 197, 94, 0.45); }
.rv-btn.ok:hover { background: rgba(34, 197, 94, 0.12); }
.rv-btn.ok:disabled { opacity: 0.35; cursor: not-allowed; }
.rv-btn.warn { color: #FBBF24; border-color: rgba(245, 158, 11, 0.5); }
.rv-btn:hover { border-color: var(--el-color-primary); }

.sec-t { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--el-text-color-regular); margin-bottom: 5px; font-weight: 600; }
.ov-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
.ov-field { display: flex; flex-direction: column; gap: 3px; font-size: 11px; color: var(--el-text-color-placeholder); }
.ov-field .el-select, .ov-field .el-input-number { width: 100%; }
.ov-field.ov-wide { grid-column: 1 / -1; }

/* ---------- 外部物料往返（导出/导入） ---------- */
.imp-hint { margin: 0 0 12px; font-size: 12.5px; line-height: 1.7; color: var(--el-text-color-secondary); }
.imp-file-row { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.imp-file { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }
.imp-file-name { font-size: 12px; color: var(--el-text-color-secondary); }
.imp-text :deep(textarea) { font-family: var(--wb-font-heading); font-size: 12px; }

/* ---------- 提示词与规则微调 Dialog ---------- */
.tv-block {
  margin-bottom: 14px; padding: 10px 12px;
  background: var(--el-fill-color-lighter); border: 1px solid var(--el-border-color-light);
  border-radius: 10px;
}
.tv-block .sec-t { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.spec-skeleton { padding: 14px 6px; }
.spec-err { text-align: center; padding: 34px 24px; }
.spec-err-title { font-size: 16px; font-weight: 700; color: #FCA5A5; margin-bottom: 10px; font-family: var(--wb-font-heading); }
.spec-err-hint { font-size: 13px; line-height: 1.7; color: var(--el-text-color-regular); margin-bottom: 10px; }
.spec-err-detail {
  font-size: 11.5px; line-height: 1.6; color: var(--el-text-color-placeholder); font-family: var(--wb-font-heading);
  background: rgba(255, 255, 255, 0.03); border-radius: 6px; padding: 8px 10px; margin: 0 auto 10px;
  max-width: 640px; white-space: pre-wrap; word-break: break-all; text-align: left;
}
.spec-cols { display: grid; grid-template-columns: 252px minmax(0, 1fr); gap: 16px; align-items: start; }
.spec-left {
  background: var(--el-fill-color-lighter); border: 1px solid var(--el-border-color-light);
  border-radius: 10px; padding: 10px; max-height: 66vh; overflow: auto;
}
.spec-item {
  padding: 8px 10px; border-radius: 8px; cursor: pointer; margin-bottom: 4px;
  border: 1px solid transparent; transition: border-color 0.15s ease, background 0.15s ease;
}
.spec-item:hover { border-color: rgba(236, 72, 153, 0.4); }
.spec-item.active { border-color: var(--el-color-primary); background: rgba(236, 72, 153, 0.08); }
.spec-item-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.spec-item-top b { font-size: 13px; color: var(--el-text-color-primary); }
.spec-ov-tag {
  flex: 0 0 auto; font-size: 10px; color: #FBBF24; font-family: var(--wb-font-heading);
  border: 1px solid rgba(245, 158, 11, 0.5); border-radius: 4px; padding: 0 5px; line-height: 1.6;
  background: rgba(245, 158, 11, 0.1);
}
.spec-right { min-width: 0; }
.spec-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
.spec-right .head-actions { margin-left: auto; display: inline-flex; gap: 8px; }
.spec-sys :deep(textarea) { font-family: var(--wb-font-heading); font-size: 12.5px; line-height: 1.65; }
.spec-rule-tabs :deep(.el-tabs__header) { margin-bottom: 8px; }
.spec-tab-label { display: inline-flex; align-items: center; font-size: 12px; }
.spec-tab-label.dirty { color: #F59E0B; }
.spec-dot {
  display: inline-block; width: 6px; height: 6px; border-radius: 50%;
  background: #F59E0B; margin-left: 5px; vertical-align: middle;
}
.spec-rule-bar { display: flex; align-items: center; gap: 10px; margin-bottom: 6px; }
.spec-rule-bar .head-actions { margin-left: auto; display: inline-flex; gap: 8px; align-items: center; }
.spec-rule-text :deep(textarea) { font-family: var(--wb-font-heading); font-size: 12px; line-height: 1.6; }
.spec-schema {
  margin: 6px 0 0; padding: 8px 10px; font-size: 11px; line-height: 1.6; color: var(--el-text-color-secondary);
  font-family: var(--wb-font-heading); white-space: pre-wrap; word-break: break-all;
  background: rgba(255, 255, 255, 0.03); border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px; max-height: 200px; overflow: auto;
}
.spec-foot {
  display: flex; align-items: center; gap: 10px; margin-top: 14px; padding-top: 10px;
  border-top: 1px dashed var(--el-border-color-light);
}
.spec-foot .foot-spacer { flex: 1; }
.spin { animation: wbSpin 1s linear infinite; }
@keyframes wbSpin { to { transform: rotate(360deg); } }

@media (max-width: 1240px) {
  .dc-body { grid-template-columns: 1fr; }
  .dc-left { position: static; max-height: 340px; }
  .script-cols { grid-template-columns: 1fr; }
  .bench-cols { grid-template-columns: 1fr; }
  .rv-cols { grid-template-columns: 1fr; }
  .rv-panel { position: static; max-height: none; }
}
</style>
