<template>
  <div>
    <div class="wb-page-head">
      <div>
        <div class="wb-title">流水线 · {{ currentName || '加载中…' }}</div>
        <div class="wb-sub">固定流程：大纲 → 角色 → 美术 → 剧本 → 分镜（每步生成后自动检查，不合格会告诉你哪里要改）· 镜头参考图和提示词在导演台完成</div>
      </div>
      <div class="wb-actions">
        <el-select :model-value="store.pid" size="small" class="proj-pick"
                   placeholder="选择项目" @change="switchProject">
          <el-option v-for="p in store.list" :key="p" :value="p" :label="p" />
        </el-select>
        <span v-if="store.pid" class="cur-chip" title="当前项目（全局记忆，跨页一致）">✓ {{ currentName }}</span>
        <!-- 导出中心（2026-11-30 重设计）：导演包/资料包/物料包用途并排说明，不再藏在下拉里 -->
        <ExportCenter v-if="store.pid" mode="pipeline" :pid="store.pid" @import-skill="pickSkillResult" />
        <input ref="skillFileRef" type="file" accept=".zip" style="display:none" @change="onSkillResultFile" />
        <el-button :loading="running" :disabled="!nextKey || running" type="primary" @click="runNext">{{ runLabel }}</el-button>
      </div>
    </div>

    <el-steps :active="activeIdx" align-center>
      <el-step v-for="s in stages" :key="s.key" :title="s.title" :status="stageStatus(s)">
        <template #description>
          <div class="step-desc">
            <span class="st-tag" :class="'st-is-' + stageStatus(s)">{{ stageDesc(s) }}</span>
            <el-tooltip v-if="s.detail && s.detail.last_error" placement="top" effect="dark">
              <template #content>
                <span style="display:inline-block;max-width:360px;white-space:pre-wrap">失败原因（last_error）：{{ s.detail.last_error }}</span>
              </template>
              <el-tag size="small" type="danger" effect="plain" class="st-extra">
                失败 ×{{ (s.detail.errors || 0) + (s.detail.gate_fail || 0) }}
              </el-tag>
            </el-tooltip>
          </div>
          <!-- 每阶段独立生成按钮：已完成/当前可跑阶段均可单独重跑（确认台模式，与主按钮同链路） -->
          <div class="step-run">
            <el-button size="small" type="primary" plain
                       :loading="running && runningStage === s.key"
                       :disabled="running || library.demo"
                       @click="runStage(s.key)">
              {{ s.detail && s.detail.status === 'done' ? '重新生成' : '生成' }}
            </el-button>
          </div>
        </template>
      </el-step>
    </el-steps>

    <div v-if="birthText" class="birth-line wb-heading">
      出生设定（全链只读）：{{ birthText }}<span class="dim-note">——大纲集数 / 剧本节奏 / 成片对账以此为准</span>
    </div>

    <!-- P1-06（审查报告）：五阶段全部完成时给出明确下一步——日志面板不再"尚无日志"干等 -->
    <el-alert v-if="nextKey === '' && !running" type="success" :closable="false" style="margin-top:16px">
      <template #title>五阶段全部完成——接下来的生产在「导演台」继续</template>
      <div class="done-cta">
        <span class="dim-note">
          关键帧 / 镜头提示词 / 视频生成 / 审片批注都在导演台完成；任务进度随时看调度中心。
        </span>
        <span class="cta-btns">
          <el-button type="primary" size="small" @click="goArrange">进入导演台</el-button>
          <el-button size="small" plain @click="goQueue">查看调度中心</el-button>
        </span>
      </div>
    </el-alert>
    <el-alert v-else-if="nextKey && !running" type="info" :closable="false" style="margin-top:16px"
      :title="`下一步：执行「${stages.find(s => s.key === nextKey)?.title}」——点右上主按钮确认后启动`" />

    <!-- 统一进度协议渲染：el-progress + 当前步骤文案（job 轮询驱动，不再干等） -->
    <el-card v-if="job && job.status === 'running'" shadow="never" style="margin-top:18px">
      <div class="prog-row">
        <el-progress class="prog-bar" :percentage="pct < 0 ? 50 : pct" :indeterminate="pct < 0"
          :duration="2" :stroke-width="14" :format="pctFmt" />
        <div class="prog-text">
          <span class="wb-heading">{{ prog.step || '执行中' }}</span>
          <span v-if="prog.total" class="prog-xy">{{ prog.done }}/{{ prog.total }}</span>
          <span v-if="prog.detail" class="prog-detail">{{ prog.detail }}</span>
        </div>
      </div>
    </el-card>

    <el-alert v-if="lastErr" type="error" :closable="false" style="margin-top:18px"
      :title="`[${lastErr.code}] ${lastErr.hint || '执行失败'}`"
      :description="lastErr.detail || undefined">
      <!-- LLM 未配置/鉴权失败（CONFIG）：直接给入口，引导先去设置页填档案 -->
      <div v-if="lastErr.code === 'CONFIG'" class="err-llm-guide">
        <span>还没有可用的 LLM 档案——五阶段全部需要 LLM 执行。先到「设置」填好 API Key / base_url / model 并测试连接，再回来点执行。</span>
        <el-button size="small" type="primary" @click="goSettings">去设置 LLM</el-button>
      </div>
    </el-alert>
    <el-alert v-if="stopped" type="warning" :closable="false" style="margin-top:18px"
      title="任务已被停止（cancelled）"
      description="已完成的单元缓存保留——重新点击执行将从断点继续，不会重复消耗 LLM 额度。" />
    <el-card shadow="never" style="margin-top:18px">
      <template #header>
        <div class="log-head">
          <span class="wb-heading">执行日志流
            <span v-if="job && job.taskId" class="log-task">task_id {{ job.taskId }}</span>
          </span>
          <span v-if="running" class="log-live">
            <span class="wb-dot ok"></span>{{ runningStage || '任务' }} 执行中 · 每 2 秒刷新
          </span>
        </div>
      </template>

      <!-- 固定进度条：日志/思维链滚动时始终钉在此处可见 -->
      <div v-if="job && job.status === 'running'" class="pin-progress">
        <el-progress class="pin-bar" :percentage="pct < 0 ? 50 : pct" :indeterminate="pct < 0"
          :duration="2" :stroke-width="10" :format="pctFmt" />
        <span class="pin-step">{{ prog.step || '执行中' }}</span>
        <span v-if="prog.total" class="prog-xy">{{ prog.done }}/{{ prog.total }}</span>
        <span class="pin-detail">{{ prog.detail }}</span>
        <el-button size="small" type="danger" plain :loading="stopping" @click="stopJob">停止生成</el-button>
      </div>

      <!-- 滚动思维链：LLM 推理增量实时流（reasoning delta，2s 轮询刷新） -->
      <el-collapse v-if="thinkingText" v-model="thinkOpen" class="extra-box">
        <el-collapse-item name="t">
          <template #title>
            <span class="extra-title">🧠 思维链（LLM 推理实时流）
              <span class="dim-note">{{ thinkingChars }} 字 · 只保留最新一段</span>
            </span>
          </template>
          <pre ref="thinkEl" class="think-stream">{{ thinkingText }}</pre>
        </el-collapse-item>
      </el-collapse>

      <!-- 当前实际提交给 LLM 的提示词（单元级全文落 records，面板为预览） -->
      <el-collapse v-if="lastPrompt" v-model="promptOpen" class="extra-box">
        <el-collapse-item name="p">
          <template #title>
            <span class="extra-title">📝 当前实际提交的提示词 · {{ lastPrompt.label }}
              <span class="dim-note">system {{ lastPrompt.systemChars }} 字 + user {{ lastPrompt.userChars }} 字 · {{ lastPrompt.at }}</span>
            </span>
          </template>
          <div class="prompt-bar">
            <el-button size="small" text type="primary" @click.stop="promptDlg = true">放大查看</el-button>
            <span v-if="lastPrompt.truncated" class="dim-note">预览截断至 8000 字 · 全文已落单元记录 prompt_sent（单元深度记录可查）</span>
          </div>
          <pre class="prompt-stream">{{ lastPrompt.preview }}</pre>
        </el-collapse-item>
      </el-collapse>

      <pre ref="logEl" class="log-stream">{{ logText || (nextKey === '' && !running
        ? '五阶段已完成——本页没有执行日志。历史任务请到「生成调度」查看；下一步到导演台继续制作。'
        : '尚未执行——点右上主按钮打开执行确认台，确认后才会启动阶段任务。') }}</pre>
    </el-card>

    <!-- 提示词放大查看 -->
    <el-dialog v-model="promptDlg" title="当前实际提交的提示词（预览）" width="880px" top="6vh">
      <div v-if="lastPrompt" class="dlg-meta">
        <span class="wb-heading">{{ lastPrompt.label }}</span>
        <span class="dim-note"> · system {{ lastPrompt.systemChars }} 字 + user {{ lastPrompt.userChars }} 字 · 提交于 {{ lastPrompt.at }}</span>
        <div v-if="lastPrompt.truncated" class="dim-note" style="margin-top:4px">
          此处为前 8000 字预览；完整 prompt 已落盘单元记录（records/&lt;unit_id&gt;.json 的 prompt_sent 字段）。
        </div>
      </div>
      <pre v-if="lastPrompt" class="prompt-stream" style="max-height:62vh">{{ lastPrompt.preview }}</pre>
    </el-dialog>

    <!-- 统一生成台（方案 G0+G1）：「执行：下一阶段」先打开 LLMTaskForm 预览/确认模式
         （阶段名/规则摘要/schema/参数），用户点确认才 startJob——job 流不变 -->
    <GenerationWorkbench ref="gw" @pipeline-confirm="onPipelineConfirm" />
  </div>
</template>

<script setup>
import { ref, computed, reactive, nextTick, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, req, notifyError } from '../api'
import ExportCenter from '../components/ExportCenter.vue'
import { projectStore as store, currentName, setCurrent, initStore, library } from '../store/project'
import GenerationWorkbench from '../components/generation/GenerationWorkbench.vue'

const gw = ref(null)               // 统一生成台（LLMTaskForm 预览/确认模式）

const route = useRoute()
const router = useRouter()
const stages = reactive([
  { key: 'outline', title: '大纲', done: false, detail: null },
  { key: 'cast', dk: 'characters', title: '角色', done: false, detail: null },   // dk=后端状态键（提交 id ≠ 状态键）
  { key: 'art', title: '美术', done: false, detail: null },
  { key: 'script_scenes', dk: 'script', title: '剧本', done: false, detail: null },
  { key: 'storyboard', title: '分镜', done: false, detail: null },
  // 2026-11-28 用户纠正：关键帧 / H3 提示词不在总览阶段条——靠后在导演台（Arrange）完成
])
const birth = ref(null)            // project.json 出生设定（aspect/tier/maxShotSeconds/episodes/minutesPerEpisode）
const running = ref(false)
const runningStage = ref('')
const error = ref('')
const lastErr = ref(null)          // {code, hint, detail}（job.error 协议）
const job = ref(null)              // 当前轮询的 job 行
const logs = ref([])
const logEl = ref(null)
const stopping = ref(false)        // 停止请求发送中
const stopped = ref(false)         // 最近一次任务被用户停止（cancelled）
let timer = null

/* 统一进度协议：{stage, step, done, total, detail} */
const prog = computed(() => (job.value && job.value.progress) || {})
const pct = computed(() => {
  const p = prog.value
  if (!p || !p.total) return -1                 // 总量未知 → indeterminate 转条
  return Math.min(100, Math.round((p.done / p.total) * 100))
})
const pctFmt = () => pct.value < 0 ? '' : `${pct.value}%`

const activeIdx = computed(() => {
  const i = stages.findIndex(s => !s.done)
  return i === -1 ? stages.length : i
})
const nextKey = computed(() => stages.find(s => !s.done)?.key || '')
const runLabel = computed(() => running.value ? '执行中…'
  : (nextKey.value ? `执行：${stages.find(s => s.key === nextKey.value).title}` : '全部完成'))
const logText = computed(() => logs.value.join('\n'))

/* 日志面板增强态（job 轮询协议扩展字段）：思维链滚动流 + 当前实际提示词 */
const thinkOpen = ref(['t'])
const promptOpen = ref(['p'])
const promptDlg = ref(false)
const thinkEl = ref(null)
const thinkingText = computed(() => (job.value && job.value.thinking) || '')
const thinkingChars = computed(() => thinkingText.value.length)
const lastPrompt = computed(() => (job.value && job.value.lastPrompt) || null)
/* 思维链自动滚到底（字符串长度变化即触发） */
watch(thinkingChars, () => nextTick(() => {
  if (thinkEl.value && thinkOpen.value.includes('t')) {
    thinkEl.value.scrollTop = thinkEl.value.scrollHeight
  }
}))

function stageStatus(s) {
  // §8.2 detail.status 优先（error/gate_fail 显式红标），running/next 兜底过程态
  const st = s.detail && s.detail.status
  if (running.value && s.key === (prog.value.stage || runningStage.value)) return 'process'
  if (st === 'done') return 'success'
  if (st === 'error' || st === 'gate_fail') return 'error'
  if (s.done) return 'success'
  if (s.key === (runningStage.value || nextKey.value)) return 'process'
  return 'wait'
}
function stageDesc(s) {
  if (running.value && s.key === (prog.value.stage || runningStage.value)) {
    return prog.value.step ? `执行中：${prog.value.step}` : '执行中…'
  }
  const st = s.detail && s.detail.status
  if (st === 'done') return '质量门已过'
  if (st === 'gate_fail') return '未过质量门（需修内容重跑）'
  if (st === 'error') return '执行出错'
  if (s.done) return '质量门已过'
  if (s.key === nextKey.value) return running.value ? '排队中' : '待执行'
  return st === 'pending' ? '未生成' : ''
}
/* 出生设定权威值（deterministic_check.authority，如 episodes=4 · minutes_per_episode=3） */
function authorityText(s) {
  const a = s.detail && s.detail.authority
  if (!a || typeof a !== 'object' || !Object.keys(a).length) return ''
  return Object.entries(a).map(([k, v]) => `${k}=${v}`).join(' · ')
}
const birthText = computed(() => {
  const b = birth.value
  if (!b || !Object.keys(b).length) return ''
  const parts = []
  if (b.aspect) parts.push(b.aspect)
  if (b.tier) parts.push(b.tier + ' 档')
  if (b.maxShotSeconds) parts.push(`单镜≤${b.maxShotSeconds}s`)
  if (b.episodes) parts.push(`${b.episodes} 集`)
  if (b.minutesPerEpisode) parts.push(`每集 ${b.minutesPerEpisode} 分钟`)
  return parts.join(' · ')
})

/* 项目切换唯一入口 = 全局 store（写 localStorage、全站一致）；URL 由 store watcher 对齐 */
function switchProject(p) {
  if (p) setCurrent(p)
}

async function load() {
  if (!store.pid) return
  try {
    const st = await req(`/api/pipeline-status/${encodeURIComponent(store.pid)}`)
    // §8.2：detail.<stage>.detail 富状态（status/units/errors/gate_fail/authority/
    // deterministic_passed/last_error/last_ts）；旧布尔键兜底（detail 缺失时）。
    // dk：提交 id（cast/script_scenes）≠ 后端状态键（characters/script）
    for (const s of stages) {
      const det = ((st.detail || {})[s.dk || s.key] || {}).detail || null
      s.detail = det
      s.done = det ? det.status === 'done' : !!st[s.dk || s.key]
    }
    birth.value = st.birth || null
  } catch { /* 新项目全空 */ }
}

/* 「执行：下一阶段」（方案 G0/G1）：按钮只打开生成台 LLMTaskForm 预览/确认模式
 *  （阶段名/规则原文摘要/schema 只读 + 导演补充指令可编辑）——用户点「确认执行」才 startJob */
function runNext() {
  if (running.value || !nextKey.value) return
  runStage(nextKey.value)
}

/* P1-06 完成态引导跳转（导演台 / 调度中心） */
function goArrange() { router.push(`/arrange/${store.pid}`) }
function goQueue() { router.push(`/queue/${store.pid}`) }
/* LLM 未配置报错引导：直接跳设置页填档案 */
function goSettings() { router.push('/settings') }

/* 每阶段独立生成：同一条确认台链路（runNext 是「下一阶段」便捷入口） */
function runStage(stageKey) {
  if (running.value || !stageKey) return
  const st = stages.find(s => s.key === stageKey)
  gw.value.open({
    type: 'llm',
    runMode: 'pipeline',
    pid: store.pid,
    unitId: stageKey,
    title: `执行确认 · 阶段「${st ? st.title : stageKey}」`,
    stageDone: st ? st.done : undefined,
  })
}

/* 生成台确认回调：startJob（kind=pipeline，stage=该阶段）——现有 job 流不变。
 * director_note = 导演补充指令（追加 user prompt 尾部独立小节，规则原文/契约/权威块不动；
 * 留空不传，行为与旧版完全一致）。 */
async function onPipelineConfirm({ stage, director_note } = {}) {
  if (running.value || !stage) return
  error.value = ''
  lastErr.value = null
  stopped.value = false
  logs.value = []
  try {
    const params = { stage }
    if (director_note) params.director_note = director_note
    const r = await api.startJob({ kind: 'pipeline', project: store.pid, params })
    running.value = true
    runningStage.value = stage
    job.value = { taskId: r.taskId, status: 'running', progress: { step: '排队' } }
    logs.value = [`[${new Date().toLocaleTimeString()}] 已启动 job ${r.job_id}：阶段 ${stage}（task_id ${r.taskId}，后台线程执行，每 2s 轮询）`]
    poll(r.job_id)
  } catch (e) {
    error.value = e.message
    notifyError(e, '任务启动失败')
  }
}

function poll(jobId) {
  stopPoll()
  timer = setInterval(async () => {
    let j
    try { j = await api.job(jobId) } catch (e) { return fail(e) }
    job.value = j
    if (Array.isArray(j.log) && j.log.length) logs.value = j.log
    runningStage.value = j.status === 'running' ? (j.stage || runningStage.value) : ''
    if (j.done) {
      stopPoll()
      running.value = false
      stopping.value = false
      if (j.status === 'cancelled') {
        stopped.value = true
        ElMessage.info('任务已停止；已完成部分保留缓存，可断点续跑')
      } else if (j.status === 'error') {
        lastErr.value = j.error || { code: 'INTERNAL', hint: '执行失败', detail: '' }
        error.value = `[${lastErr.value.code}] ${lastErr.value.hint || ''}`
        notifyError(j.error || {}, `阶段 ${j.stage || nextKey.value} 执行失败`)
      } else {
        stopped.value = false
        ElMessage.success(`全部检查通过：${(j.result && j.result.stages || []).join(' → ') || nextKey.value}`)
        await load()
      }
    }
  }, 2000)
}

/* 停止生成：POST cancel → worker 在安全点（单元边界/LLM 流间隙）退出，终态 cancelled */
/* ---- 资料包导出/结果包导入（2026-11-29）：小说+流水线能力 ↔ 云端 agent 五阶段产物 ---- */
const skillFileRef = ref(null)
const skillImporting = ref(false)

function pickSkillResult() { skillFileRef.value && skillFileRef.value.click() }

async function onSkillResultFile(ev) {
  const f = ev.target && ev.target.files && ev.target.files[0]
  ev.target.value = ''
  if (!f || !store.pid || skillImporting.value) return
  skillImporting.value = true
  try {
    const fd = new FormData()
    fd.append('pack_file', f)
    const r = await req(`/api/skillpack/${encodeURIComponent(store.pid)}/import`,
                        { method: 'POST', body: fd })
    if (r.ok) {
      // written=真正落盘 / skipped=本地已有跳过（P1 修复 2026-11-29：全 skip 不再谎报"补齐"）
      const written = r.written
        || (r.applied || []).filter(s => !(r.skipped || []).some(x => x.stage === s))
      const nSkip = (r.skipped || []).length
      const head = written.length
        ? `导入完成：落盘补齐 ${written.length} 阶段（${written.join(' → ')}）`
        : '导入完成：包内各阶段本地均已存在，未写入任何文件（包内结构已校验，权威数据未动）'
      ElMessage.success(head + (nSkip ? `；本地已有契约跳过 ${nSkip} 阶段（不覆盖）` : ''))
      await load()
    } else {
      // 结构化错误清单：逐条展示（stage/code/违规/修复建议）——可直接反馈给云端 AI 修改
      const lines = (r.errors || []).map(e =>
        `【${e.stage}】${e.code}\n${e.message || ''}`
        + ((e.violations || []).length ? `\n违规明细:\n· ${e.violations.slice(0, 8).join('\n· ')}` : '')
        + (e.hint ? `\n修复建议: ${e.hint}` : ''))
      ElMessageBox.alert(lines.join('\n\n') || '导入失败', '导入结果包失败（结构化错误）',
        { customStyle: { maxWidth: '720px' }, confirmButtonText: '知道了' })
        .catch(() => {})
    }
  } catch (e) {
    notifyError(e, '导入失败')
  } finally { skillImporting.value = false }
}

async function stopJob() {
  if (!job.value || !job.value.jobId || stopping.value) return
  stopping.value = true
  try {
    await api.jobCancel(job.value.jobId)
    ElMessage.success('已请求停止——等待当前调用到安全点后退出（长 LLM 调用秒级中断）')
  } catch (e) {
    stopping.value = false
    notifyError(e, '停止失败')
  }
}
function fail(e) {
  stopPoll()
  running.value = false
  error.value = e.message
  notifyError(e, 'job 轮询失败')
}
function stopPoll() { if (timer) { clearInterval(timer); timer = null } }

/* 页面刷新后恢复仍在跑的 job（最近一条 pipeline 任务，jobs.json 快照兜底）。
   新鲜度守卫：后端重启后快照里冻结的 running 行不会推进，超过 3 分钟的跳过，
   避免页面卡在「执行中」永等（后端不复活快照任务是设计行为）。 */
async function resume() {
  if (running.value || !store.pid) return
  try {
    const { jobs } = await api.jobs(store.pid, 5)
    // 流水线视图只认 5 阶段任务（2026-11-29 用户定案：关键帧/H3 提示词/生图/生视频
    // 在导演台与调度中心完成——不再恢复进流水线页，避免「h3video 执行中」混入总览）
    const stageKeys = new Set(stages.map(s => s.key))
    const fresh = (x) => Date.now() - new Date(String(x.updatedAt || '').replace(' ', 'T') + '+08:00').getTime() < 30 * 60 * 1000
    const live = jobs.find(x => x.status === 'running' && fresh(x) && stageKeys.has(x.stage))
    if (live) {
      running.value = true
      runningStage.value = live.stage || ''
      job.value = live
      logs.value = [`[${new Date().toLocaleTimeString()}] 检测到进行中的 job ${live.jobId}（${live.kind}），恢复轮询（task_id ${live.taskId}）`]
      poll(live.jobId)
    }
  } catch { /* 后端未起等——静默 */ }
}

/* 日志流自动滚到底 */
watch(() => logs.value.length, () => nextTick(() => {
  if (logEl.value) logEl.value.scrollTop = logEl.value.scrollHeight
}))

onMounted(() => { initStore(); load(); resume() })
onUnmounted(stopPoll)
/* URL → store：进入页面 / 直接改地址栏时，把路由 pid 同步进全局 store（其他页随之一致） */
watch(() => route.params.pid, v => { if (v && v !== store.pid) setCurrent(v) }, { immediate: true })
/* store → 数据 + URL：全局切换项目（下拉/跨页）→ 重置状态重载；地址栏对齐 */
watch(() => store.pid, v => {
  if (v && route.params.pid !== v) router.replace({ path: '/pipeline/' + v })
  stopPoll()
  running.value = false
  runningStage.value = ''
  error.value = ''
  lastErr.value = null
  job.value = null
  logs.value = []
  birth.value = null
  for (const s of stages) { s.detail = null; s.done = false }   // 切项目先清旧阶段态再重拉
  load(); resume()
})
</script>

<style scoped>
.proj-pick { width: 210px; }
/* §8.2 步骤富状态描述 */
.step-desc { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; justify-content: center; font-size: 12px; }
.step-run { margin-top: 6px; text-align: center; }
.st-tag { color: var(--el-text-color-secondary); }
.st-tag.st-is-success { color: #22C55E; }
.st-tag.st-is-error { color: #FCA5A5; font-weight: 600; }
.st-tag.st-is-process { color: var(--el-color-primary); }
.st-extra { margin: 0; }
.auth-txt { font-size: 11px; color: var(--el-text-color-placeholder); cursor: help; }
.birth-line { margin-top: 10px; text-align: center; font-size: 12px; color: var(--el-text-color-regular); }
.birth-line .dim-note { color: var(--el-text-color-placeholder); margin-left: 6px; }
/* P1-06 完成态引导卡 */
.done-cta { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.done-cta .cta-btns { margin-left: auto; display: flex; gap: 8px; }
.log-head { display: flex; align-items: center; justify-content: space-between; }
.log-live { font-size: 12px; color: var(--el-color-success); }
.log-task { font-size: 12px; color: var(--el-text-color-secondary); font-weight: 400; margin-left: 10px; }
/* 固定进度条（日志卡片内，任何滚动时可见） */
.pin-progress { display: flex; align-items: center; gap: 12px; padding: 2px 0 10px; }
.pin-bar { flex: 1; max-width: 46%; }
.pin-step { font-size: 13px; font-weight: 700; color: var(--el-text-color-primary); white-space: nowrap; }
.pin-detail { font-size: 12px; color: var(--el-text-color-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 思维链 / 提示词折叠窗格 */
.extra-box { margin-bottom: 10px; }
.extra-box :deep(.el-collapse-item__header) { height: 34px; line-height: 34px; }
.extra-title { font-size: 12.5px; font-weight: 600; }
.extra-title .dim-note { font-weight: 400; margin-left: 8px; }
.think-stream {
  margin: 0; white-space: pre-wrap; font-size: 12px; max-height: 22vh; overflow: auto;
  font-family: var(--wb-font-heading); line-height: 1.65; color: var(--el-text-color-secondary);
  background: var(--el-fill-color-light); border-radius: 6px; padding: 8px 10px;
}
.prompt-bar { display: flex; align-items: center; gap: 10px; margin-bottom: 6px; }
.prompt-stream {
  margin: 0; white-space: pre-wrap; font-size: 12px; max-height: 26vh; overflow: auto;
  font-family: var(--wb-font-heading); line-height: 1.65; color: var(--el-text-color-regular);
  background: var(--el-fill-color-light); border-radius: 6px; padding: 8px 10px;
}
.dlg-meta { margin-bottom: 8px; }
.log-stream {
  margin: 0; white-space: pre-wrap; font-size: 12px; max-height: 44vh; overflow: auto;
  font-family: var(--wb-font-heading); line-height: 1.7; color: var(--el-text-color-regular);
}
.prog-row { display: flex; align-items: center; gap: 18px; }
.prog-bar { flex: 1; }
.prog-text { display: flex; align-items: baseline; gap: 8px; min-width: 240px; justify-content: flex-end; }
.prog-xy { font-size: 13px; color: var(--el-color-primary); font-weight: 700; }
.prog-detail { font-size: 12px; color: var(--el-text-color-secondary); }
/* LLM 未配置引导行 */
.err-llm-guide { display: flex; gap: 12px; align-items: center; margin-top: 6px; font-size: var(--ds-font-size-xs); color: var(--ds-color-text-secondary); }

</style>
