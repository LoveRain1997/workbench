<template>
  <el-container style="height: 100vh">
    <!-- P0-01 全局运行时异常条：未捕获错误红条 + 可展开复制堆栈 -->
    <div v-if="rtError" class="rt-err-bar">
      <span class="rt-err-msg">⚠ {{ t('app.errorBanner.label') }}{{ rtError }}</span>
      <el-button size="small" text type="danger" @click="copyRtError">{{ t('common.actions.copyDetail') }}</el-button>
      <el-button size="small" text @click="rtError = ''">关闭</el-button>
    </div>
    <el-aside :width="asideCollapsed ? '56px' : '184px'" class="wb-aside" :class="{ collapsed: asideCollapsed }">
      <div class="wb-brand">
        <div class="wb-logo">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round">
            <rect x="2" y="6" width="14" height="12" rx="2" fill="none"/>
            <path d="M16 10l6-3v10l-6-3z" fill="#fff" stroke="none"/>
          </svg>
        </div>
        <div class="wb-name" v-show="!asideCollapsed">导演工作台</div>
        <button type="button" class="wb-fold" :title="asideCollapsed ? '展开侧栏' : '收起侧栏'"
                @click="asideCollapsed = !asideCollapsed">{{ asideCollapsed ? '»' : '«' }}</button>
      </div>
      <el-menu router :default-active="$route.path" class="wb-menu"
               :collapse="asideCollapsed" :collapse-transition="false">
        <el-menu-item index="/">
          <el-icon><Files /></el-icon><template #title>{{ $t('app.menu.projects') }}</template>
        </el-menu-item>
        <el-menu-item :index="guideLink">
          <el-icon><Compass /></el-icon><template #title>制作引导</template>
        </el-menu-item>
        <el-menu-item :index="libLink">
          <el-icon><FolderOpened /></el-icon><template #title>{{ $t('app.menu.library') }}</template>
        </el-menu-item>
        <el-menu-item :index="arrangeLink">
          <el-icon><Film /></el-icon><template #title>{{ $t('app.menu.arrange') }}</template>
        </el-menu-item>
        <el-menu-item :index="queueLink">
          <el-icon><VideoPlay /></el-icon><template #title>{{ $t('app.menu.queue') }}</template>
        </el-menu-item>
        <el-menu-item :index="danceLink">
          <el-icon><Film /></el-icon><template #title>舞蹈流水线</template>
        </el-menu-item>
        <el-menu-item index="/settings">
          <el-icon><Setting /></el-icon><template #title>{{ $t('app.menu.settings') }}</template>
        </el-menu-item>
      </el-menu>
      <div class="wb-nav-foot">
        <template v-if="!asideCollapsed">
          <!-- 引擎状态：每引擎一行（点 + 名称 + 状态右对齐），窄栏不换行不挤压（2026-11-29 用户反馈重排） -->
          <div class="eng-rows">
            <div class="eng-row" v-for="e in engRows" :key="e.name" :title="e.tip">
              <span class="wb-dot" :class="e.cls"></span>
              <span class="eng-name">{{ e.name }}</span>
              <span class="eng-state" :class="{ off: e.off }">{{ e.state }}</span>
            </div>
          </div>
          <div class="eng-foot">
            <span class="wb-heading">{{ mediaLabel }}</span>
            <el-tooltip :content="t('app.engine.restartTip')" placement="top">
              <el-button link size="small" :loading="restarting" :icon="RefreshRight"
                         @click="restartBackend">{{ t('app.engine.restart') }}</el-button>
            </el-tooltip>
          </div>
          <!-- 引擎实时任务（10s 轮询）：执行 <jobId>/模型装载中/空闲；孤儿可立刻终止 -->
          <div v-if="orphanKinds.length" style="font-size:11px;margin-top:4px">
            <el-button link size="small" type="danger"
                       :title="t('app.engine.killOrphanTip')"
                       @click="killEngine(orphanKinds[0])">{{ t('app.engine.killOrphan') }}</el-button>
          </div>
        </template>
        <template v-else>
          <div class="wb-dots-col">
            <span class="wb-dot" :class="mediaOk.image ? 'ok' : 'err'" :title="t('app.engine.image')"></span>
            <span class="wb-dot" :class="mediaOk.video ? 'ok' : 'err'" :title="t('app.engine.video')"></span>
            <span class="wb-dot" :class="llmOk ? 'ok' : 'err'" :title="t('app.engine.llm')"></span>
          </div>
          <el-button link size="small" :loading="restarting" :icon="RefreshRight"
                     title="重启后端" @click="restartBackend" />
        </template>
      </div>
    </el-aside>
    <el-main class="wb-main" :style="asideCollapsed ? 'padding:16px 14px' : undefined">
      <router-view />
    </el-main>
  </el-container>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Files, VideoPlay, Setting, FolderOpened, Film, RefreshRight, Compass } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { req } from './api'
import { projectStore, initStore } from './store/project'

/* 引导/专业模式（2026-11-30 用户定案）：引导模式为默认，专业模式为原界面。
 * 启动时无记录则弹一次切换提示，选择记住（localStorage wb_mode）；
 * 专业界面可随时切回（导航「制作引导」/ 引导页右上角「切换到专业模式」）。 */
async function askModeOnce() {
  const saved = localStorage.getItem('wb_mode')
  if (saved) return
  const isGuide = location.hash.startsWith('#/guide')
  const pid = projectStore.pid
  try {
    await ElMessageBox.confirm(
      '<b>制作引导</b>：一步一步带你做完一部短剧，适合新手（默认）。<br><b>专业模式</b>：直接操作流水线、导演台和资料库，适合熟练后。<br><br><span style="color:var(--el-text-color-secondary)">选择会记住；以后可随时在左侧导航或页面里切换。</span>',
      '选择你的使用方式',
      { confirmButtonText: '用制作引导（推荐）', cancelButtonText: '直接用专业模式',
        dangerouslyUseHTMLString: true, type: 'info' })
    localStorage.setItem('wb_mode', 'guide')
    if (!isGuide && pid) location.hash = '#/guide/' + encodeURIComponent(pid)
  } catch (action) {
    if (action === 'cancel') {
      localStorage.setItem('wb_mode', 'pro')
      if (isGuide) location.hash = '#/pipeline' + (pid ? '/' + encodeURIComponent(pid) : '')
    }
    // 关闭（close）不记录——下次启动再问
  }
}

// 全局侧栏折叠（2026-11-28 用户需求：变窄 + 可折叠；localStorage 记忆）
const ASIDE_KEY = 'wb_aside_collapsed'
const asideCollapsed = ref(localStorage.getItem(ASIDE_KEY) === '1')
watch(asideCollapsed, v => {
  localStorage.setItem(ASIDE_KEY, v ? '1' : '0')
})
// 手机窄屏兼容（2026-11-29）：<768px 自动折叠侧栏为图标列（仍可手动展开）
const isNarrow = ref(window.innerWidth < 768)
const _onResize = () => {
  isNarrow.value = window.innerWidth < 768
  if (isNarrow.value) asideCollapsed.value = true
}
onMounted(() => { window.addEventListener('resize', _onResize); _onResize() })
onBeforeUnmount(() => window.removeEventListener('resize', _onResize))

/* P0-01（审查报告）全局运行时异常捕获：未捕获错误/Promise 拒绝 → 顶部红条展示（可展开复制）。
 * 配合 vite sourcemap——堆栈里的产物行号可映射回源码定位（如 'Ks' TDZ 类循环依赖）。 */
const rtError = ref('')
const rtErrorStack = ref('')
function captureRtError(msg, stack) {
  rtError.value = String(msg).slice(0, 220)
  rtErrorStack.value = String(stack || '').slice(0, 2500)
  console.error('[rt-error]', msg, stack || '')
}
onMounted(() => {
  window.addEventListener('error', ev => {
    if (ev.message) captureRtError(ev.message, (ev.error && ev.error.stack) || '')
  })
  window.addEventListener('unhandledrejection', ev => {
    const r = ev.reason
    captureRtError((r && (r.message || r.code)) || '未处理的 Promise 拒绝',
                   (r && (r.stack || r.detail)) || String(r))
  })
})
async function copyRtError() {
  const txt = `${rtError.value}\n\n${rtErrorStack.value}`
  try { await navigator.clipboard.writeText(txt); ElMessage.success('错误详情已复制') } catch { /* 拒绝时静默 */ }
}

// 双媒体服务真实状态（/api/media-services/health：up + model_state）；MOSS 旧文案已废
const mediaOk = ref({ image: false, video: false })
const { t } = useI18n()
const mediaLabel = ref('')
const restarting = ref(false)
const llmOk = ref(false)
const llmName = ref('LLM')

/* 引擎实时任务可视化（2026-11-28 用户定案「UI 时刻能复原引擎在跑的任务」）：
 * /health current={tag,started}（tag=后端 jobId 随请求下发）+ 后端聚合的 orphan 判定。
 * 孤儿（引擎在跑但后端无对应 job）→ 红色「终止」按钮立刻杀进程树释放显存。 */
const engineInfo = ref({ image: null, video: null })   // {up, model_state, current, orphan}
const orphanKinds = computed(() => ['image', 'video'].filter(k => engineInfo.value[k]?.orphan))

function engineText(kind) {
  const e = engineInfo.value[kind]
  if (!e || !e.up) return t('app.engine.offline')
  const cur = e.current
  if (cur && cur.tag) return (e.orphan ? '⚠ ' + t('app.engine.orphanJob', { tag: '' }) : '') + t('app.engine.runningJob', { tag: cur.tag }) + (cur.started ? ' ' + cur.started : '')
  const st = e.model_state
  return st === 'loading' ? t('app.engine.loadingModel') : st === 'busy' ? t('app.engine.running') : st === 'unloading' ? t('app.engine.unloading') : t('app.engine.idle')
}

/* 侧栏引擎状态行（2026-11-29 重排）：每引擎一行，状态词右对齐 */
/* 侧栏引擎状态行（2026-11-29 重排）：每引擎一行，状态词右对齐。
 * 媒体引擎（生图/视频）是 supervisor 按需拉起的——进程不在 ≠ 故障，
 * 显示"按需待命"灰点（2026-11-29 用户疑问"为啥一直离线"纠正），LLM 离线才是真红。 */
const engRows = computed(() => {
  const mediaRow = (name, kind, tip) => {
    const up = mediaOk.value[kind]
    return {
      name, tip,
      cls: up ? 'ok' : 'idle',
      state: up ? engineText(kind) : t('app.engine.onDemand'),
      off: false,
    }
  }
  return [
    mediaRow(t('app.engine.image'), 'image', t('app.engine.imageTip')),
    mediaRow(t('app.engine.video'), 'video', t('app.engine.videoTip')),
    { name: t('app.engine.llm'), cls: llmOk.value ? 'ok' : 'err', state: llmOk.value ? (llmName.value || '在线') : t('app.engine.offline'),
      off: !llmOk.value, tip: '大语言模型（流水线/提示词生成）' },
  ]
})

async function refreshHealth() {
  try {
    const d = await req('/api/media-services/health')
    mediaOk.value.image = !!(d.image && d.image.up)
    mediaOk.value.video = !!(d.video && d.video.up)
    engineInfo.value = { image: d.image || null, video: d.video || null }
    const up = ['image', 'video'].filter(k => mediaOk.value[k]).length
    const imgMode = d.image && d.image.up ? (d.image.mode || '') : ''
    mediaLabel.value = up === 2 ? t('app.engine.upBoth') + (imgMode ? ' · ' + imgMode : '')
      : up === 1 ? t('app.engine.upOne') + (imgMode ? ' · ' + imgMode : '') : t('app.engine.upNone')
  } catch { mediaOk.value = { image: false, video: false }; engineInfo.value = { image: null, video: null } }
}

async function killEngine(kind) {
  try {
    const r = await req('/api/media-services/stop/' + kind, { method: 'POST' })
    ElMessage.success(r.msg || t('app.engine.stopped'))
    refreshHealth()
  } catch (e) { ElMessage.error('终止失败：' + (e?.message || e)) }
}

// 资料库/编排库/生图队列菜单链接：统一带全局当前项目 pid（store，localStorage 记忆）；
// store 还没就绪（无项目）时落到无 pid 路径，由路由守卫兜底
const withPid = base => base + (projectStore.pid ? '/' + encodeURIComponent(projectStore.pid) : '')
const guideLink = computed(() => withPid('/guide'))
const libLink = computed(() => withPid('/library'))
const arrangeLink = computed(() => withPid('/arrange'))
const queueLink = computed(() => withPid('/queue'))
const danceLink = computed(() => withPid('/dance'))

/* 重启后端 + 刷新前端：POST /api/system/restart-backend（后端派生分离进程自重启）。
 * 两阶段等待（2026-11-30 用户实测"重启后界面不刷新"根因：旧进程死前还有 ~2s
 * 存活窗口——单阶段探活第一次就打到旧进程 → 过早 reload 拿到旧状态）：
 *   阶段一：等旧进程真的下线（探活失败，最长 10s；一直活着也继续走阶段二）；
 *   阶段二：等新进程就绪（最长 60s），通了才整页刷新。 */
async function restartBackend() {
  if (restarting.value) return
  restarting.value = true
  ElMessage.info('后端重启中，页面将在就绪后自动刷新…')
  try { await req('/api/system/restart-backend', { method: 'POST' }) } catch { /* 连接随进程终止，预期内 */ }
  for (let i = 0; i < 10; i++) {
    await new Promise(r => setTimeout(r, 1000))
    try { await req('/api/projects') } catch { break }   // 旧进程下线
  }
  for (let i = 0; i < 60; i++) {
    await new Promise(r => setTimeout(r, 1000))
    try { await req('/api/projects'); location.reload(); return } catch { /* 新进程还没就绪 */ }
  }
  ElMessage.error('后端重启超时——请手动刷新页面')
  restarting.value = false
}

onMounted(async () => {
  initStore()   // 全局项目 store 引导：拉列表 + 校验 localStorage 恢复的 pid
  await refreshHealth()
  setInterval(refreshHealth, 10000)   // 引擎任务/状态 10s 轮询（时刻复原引擎在跑什么）
  askModeOnce()   // 引导/专业模式：首次启动问一次并记住
  try {
    const p = await req('/api/llm/providers')
    const act = (p.providers || []).find(x => x.id === p.active_id)
    llmName.value = act?.name?.split('（')[0] || 'LLM'
    llmOk.value = !!act?.lastTest?.ok
  } catch { llmOk.value = false }
})
</script>

<style scoped>
.wb-aside { position: relative; background: var(--el-bg-color); border-right: 1px solid var(--el-border-color-light); transition: width 0.18s ease; }
.wb-menu { border-right: none; background: transparent; }
.wb-brand { display: flex; align-items: center; gap: 8px; }
.wb-fold {
  appearance: none; margin-left: auto; width: 18px; height: 18px; flex: 0 0 auto;
  border: 1px solid var(--el-border-color); border-radius: 4px; background: transparent;
  color: var(--el-text-color-secondary); cursor: pointer; font-size: 10px; line-height: 1;
  padding: 0; display: inline-flex; align-items: center; justify-content: center;
}
.wb-fold:hover { border-color: var(--el-color-primary); color: var(--el-color-primary); }
.wb-aside.collapsed .wb-brand { justify-content: center; flex-direction: column; gap: 6px; padding: 0; }
.wb-aside.collapsed .wb-fold { margin-left: 0; }
.wb-aside.collapsed .wb-menu:not(.el-menu--collapse) { width: 100%; }
.wb-aside.collapsed .wb-menu.el-menu--collapse { width: 100%; border-right: none; }
.wb-aside.collapsed .wb-menu.el-menu--collapse .el-menu-item { padding: 0 0 0 19px !important; }
.wb-dots-col { display: flex; flex-direction: column; gap: 7px; align-items: center; padding: 4px 0; }
/* 引擎状态行（2026-11-29 重排）：一行一引擎，点+名+状态右对齐，窄栏不挤压 */
.eng-rows { display: flex; flex-direction: column; gap: 6px; }
.eng-row { display: flex; align-items: center; gap: 7px; font-size: 12px; min-width: 0; }
.eng-row .wb-dot { flex: 0 0 auto; margin-right: 0; }
.eng-name { color: var(--el-text-color-secondary); flex: 0 0 auto; }
.eng-state {
  margin-left: auto; font-size: 11px; color: var(--el-text-color-placeholder);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0;
}
.eng-state.off { color: #F87171; }
.eng-foot { display: flex; align-items: center; gap: 6px; margin-top: 8px; font-size: 11px; color: var(--el-text-color-placeholder); }
.eng-foot .el-button { margin-left: auto; padding: 2px 4px; }
/* P0-01 全局运行时异常条 */
.rt-err-bar {
  position: fixed; top: 0; left: 0; right: 0; z-index: 9999;
  display: flex; align-items: center; gap: 10px; padding: 6px 14px;
  background: var(--el-color-danger); color: #fff; font-size: 12px;
}
.rt-err-msg { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rt-err-bar .el-button { color: #fff; }
.rt-err-bar .el-button:hover { color: #fff; opacity: 0.85; }
</style>
