<template>
  <div>
    <div class="wb-page-head">
      <div>
        <div class="wb-title">生成调度中心</div>
        <div class="wb-sub">全部后台任务一览（只读）· 每 3s 轮询 · 引擎忙闲与显存可见</div>
      </div>
      <div class="wb-actions">
        <el-select :model-value="store.pid" size="small" class="proj-pick"
                   placeholder="选择项目" @change="switchProject">
          <el-option v-for="p in store.list" :key="p" :value="p" :label="p" />
        </el-select>
        <span v-if="store.pid" class="cur-chip" title="当前项目（全局记忆，跨页一致）">✓ {{ currentName }}</span>
        <el-radio-group v-model="scope" size="small">
          <el-radio-button value="project">当前项目</el-radio-button>
          <el-radio-button value="all">全部项目</el-radio-button>
        </el-radio-group>
        <el-button :icon="Refresh" size="default" @click="loadJobs">刷新</el-button>
      </div>
    </div>

    <!-- ============ 引擎卡（2026-11-28 重做）：生图/视频双服务真实状态 + 重启 ============ -->
    <div class="engine-row">
      <el-card v-for="sv in ['image', 'video']" :key="sv" shadow="never" class="engine-card">
        <div class="eng-top">
          <span class="wb-dot" :class="svcDot(sv)"></span>
          <b>{{ sv === 'image' ? '生图引擎（图像服务）' : '视频引擎（视频服务）' }}</b>
          <el-tag size="small" :type="svcStateTag(sv).type" effect="plain" class="busy-tag">
            {{ svcStateTag(sv).text }}
          </el-tag>
          <span class="foot-gap"></span>
          <el-button size="small" plain :icon="Refresh" :loading="restarting === sv"
                     @click="restartService(sv)">重启</el-button>
        </div>
        <template v-if="mediaHealth[sv] && mediaHealth[sv].up">
          <div class="eng-line">
            <span>模式</span>
            <el-tag size="small" :type="mediaHealth[sv].mode === 'vendor' ? 'success' : 'info'" effect="plain">
              {{ mediaHealth[sv].mode === 'vendor' ? 'vendor（真实模型）' : (mediaHealth[sv].mode || '?') }}
            </el-tag>
            <span class="dim-note">·</span>
            <span>模型</span>
            <el-tag size="small" :type="mediaHealth[sv].model_state === 'ready' || mediaHealth[sv].model_state === 'busy' ? 'success' : 'info'" effect="plain">
              {{ { ready: '已就绪', busy: '生成中', loading: '装载中', unloaded: '未装载（首图时装载）' }[mediaHealth[sv].model_state] || mediaHealth[sv].model_state }}
            </el-tag>
            <span v-if="mediaHealth[sv].degraded_reason" class="dim-note" style="color: var(--el-color-danger)">
              {{ mediaHealth[sv].degraded_reason }}
            </span>
          </div>
          <div class="eng-line dim-note">已运行 {{ Math.round(mediaHealth[sv].uptime_s || 0) }} 秒 · 模型常驻（批量不重载）</div>
        </template>
        <div class="eng-line dim-note" v-else>
          未启动——触发生成时自动拉起（{{ sv === 'image' ? '自带 runtime 解释器' : 'H3 视频栈' }}），模型首图时装载
        </div>
      </el-card>
      <el-card shadow="never" class="engine-card">
        <div class="eng-top">
          <span class="wb-dot" :class="runningCount ? 'warn' : 'ok'"></span>
          <b>任务水位</b>
        </div>
        <div class="eng-line">
          <span>进行中 <b class="wb-heading">{{ runningCount }}</b> 个</span>
          <span class="dim-note">·</span>
          <span>最近 {{ jobs.length }} 条（上限 20）</span>
        </div>
        <div class="eng-line dim-note">
          running 任务行内可「停止」（后端 request_cancel：imgqueue 每张边界生效；视频不再等待当前段返回）；已结束的任务行内有「重跑」——参数随任务行留存的直接同参数重放，没有的跳对应页。
        </div>
      </el-card>
    </div>

    <!-- ============ 任务列表 ============ -->
    <el-card shadow="never" style="margin-top:14px">
      <template #header>
        <div class="list-head">
          <span class="wb-heading">任务列表 <span v-if="pollOn" class="live-tag"><span class="wb-dot ok"></span>每 3s 轮询</span></span>
          <span class="dim-note">重跑语义：参数会跟着任务保存（出图/提交/合成/生成参考图/流水线），重跑时用同样的参数开一个新任务，旧行保留可追溯；断点随各自工作队列（已完成条目跳过）；生成台临时参数不可回放 → 跳发起页。</span>
        </div>
      </template>

      <el-empty v-if="!jobs.length" description="最近没有任务（跑一次流水线或生成一张图后这里会出现任务行）" />
      <template v-else>
        <!-- §9.1 分组过滤：任务类型 + 状态 -->
        <div class="q-filters">
          <el-radio-group v-model="typeFilter" size="small">
            <el-radio-button value="">全部</el-radio-button>
            <el-radio-button v-for="k in Object.keys(KIND_LABEL)" :key="k" :value="k">{{ KIND_LABEL[k] }}</el-radio-button>
          </el-radio-group>
          <el-radio-group v-model="statusFilter" size="small" style="margin-left:10px">
            <el-radio-button value="">全部状态</el-radio-button>
            <el-radio-button value="running">进行中/排队</el-radio-button>
            <el-radio-button value="done">成功</el-radio-button>
            <el-radio-button value="error">失败</el-radio-button>
          </el-radio-group>
        </div>
        <el-table :data="filteredJobs" size="default" row-key="jobId">
        <!-- §9.2 明细内嵌行展开（expand 列）——详情与被点行严格对位，全部/筛选态均不漂移 -->
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="job-detail">
              <template v-if="row.error">
                <div class="jd-row err">
                  <span class="jd-k">失败原因 [{{ row.error.code }}]</span>
                  <span>{{ row.error.hint || row.error.detail || '（无）' }}</span>
                </div>
                <div v-if="row.error.detail" class="jd-row">
                  <span class="jd-k">技术明细</span>
                  <pre class="jd-pre">{{ row.error.detail }}</pre>
                </div>
              </template>
              <div class="jd-row">
                <span class="jd-k">日志（最近 {{ (row.log || []).length }} 行）</span>
                <pre class="jd-pre">{{ (row.log || []).slice(-12).join('\n') || '（无日志）' }}</pre>
              </div>
              <div class="jd-row dim-note">
                started {{ row.createdAt }} · updated {{ row.updatedAt }} · task_id {{ row.jobId }}
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="任务" min-width="180">
          <template #default="{ row }">
            <!-- §9.2 可读任务名主列（jobId 退到 title 悬浮） -->
            <span class="jname" :title="row.jobId + '（点击复制）'" @click="copyJobId(row.jobId)">{{ readableName(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="类型" width="92">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" :type="KIND_TAG[row.kind] || 'info'">{{ KIND_LABEL[row.kind] || row.kind }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="引擎 / 模态" width="170">
          <template #default="{ row }">
            <span class="eng-cell" :title="ENGINE_HINT[row.kind] || ''">{{ engineOf(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="project" label="项目" min-width="120" show-overflow-tooltip />
        <el-table-column label="阶段 / 目标" width="150">
          <template #default="{ row }">
            <span>{{ stageLabel(row.stage) || row.label || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag size="small" :type="row.status === 'done' ? 'success' : row.status === 'error' ? 'danger' : 'primary'"
                    :effect="row.status === 'running' ? 'dark' : 'plain'">
              {{ stateOf(row) === 'queued' ? '排队中' : STATUS_LABEL[row.status] || row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="进度" min-width="170">
          <template #default="{ row }">
            <template v-if="row.progress && row.progress.total">
              <el-progress :percentage="pct(row)" :stroke-width="9" :format="() => `${row.progress.done}/${row.progress.total}`" />
              <div class="prog-detail dim-note" :title="row.progress.detail">{{ row.progress.step }} · {{ row.progress.detail }}</div>
            </template>
            <template v-else>
              <div class="prog-detail dim-note" :title="row.progress && row.progress.detail">{{ (row.progress && (row.progress.step || row.progress.detail)) || '—' }}</div>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="耗时" width="92">
          <template #default="{ row }">
            <span class="wb-heading">{{ elapsed(row) }}</span>
          </template>
        </el-table-column>
        <!-- P1-04（审查报告）：错误码列紧凑展示——人类可读原因/技术明细/建议全在展开区，主表不再被长文本撑高 -->
        <el-table-column label="错误码" width="120">
          <template #default="{ row }">
            <el-tooltip v-if="row.error" placement="top" effect="dark">
              <template #content>
                <span style="display:inline-block;max-width:420px;white-space:pre-wrap">{{ row.error.hint || row.error.detail || '（无）' }}</span>
              </template>
              <el-tag size="small" type="danger" effect="plain">{{ row.error.code || 'INTERNAL' }}</el-tag>
            </el-tooltip>
            <span v-else class="dim-note">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="{ row }">
            <!-- 停止：running 任务行内直接可停（imgqueue 每张边界生效；h3video 丢弃当前段等待） -->
            <el-button v-if="row.status === 'running'" size="small" type="danger" plain
                       @click="stopJob(row)">停止</el-button>
            <!-- 重跑：参数随任务行留存的 job 同参数重放（imgqueue/submission/compose/gridplan/pipeline 全覆盖）；
                 无 params（旧任务/生成台 session 类）→ 诚实跳转发起页 -->
            <template v-if="canRerun(row)">
              <el-button size="small" type="primary" plain :disabled="row.status === 'running'"
                         :loading="rerunning === row.jobId" @click="rerunJob(row)">重跑</el-button>
            </template>
            <el-tooltip v-else placement="top"
                        :content="RERUN_HINT[row.kind] || '该类型任务的完整参数不随任务行下发——到对应页重新发起'">
              <el-button size="small" plain :disabled="row.status === 'running'" @click="goSource(row)">去{{ SOURCE_PAGE[row.kind] || '发起页' }}</el-button>
            </el-tooltip>
          </template>
        </el-table-column>
      </el-table>
      </template>
    </el-card>
  </div>
</template>

<script setup>
/* 生成调度中心（方案 §4.7 / §6.3）：job 流只读调度视图。
 * - 任务列表 GET /api/jobs?project=&limit=20，每 3s 轮询刷新；
 * - 引擎卡 GET /api/media-services/health（双服务真实 /health 聚合，3s 轮询）；
 *   busy = 有进行中的 imgqueue/h3 类任务（后端无独立 busy 端点——从 job 流推导，诚实标注）；
 * - 行操作：pipeline 类可同参数重跑（stage 在任务行上）；其余类型参数不可回放 → 跳对应页；
 * - 行内停止按钮（2026-11-28：request_cancel + 视频可取消 execute 已落地）。 */
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { api, req, notifyError } from '../api'
import { projectStore as store, currentName, setCurrent, initStore } from '../store/project'

const route = useRoute()
const router = useRouter()
initStore()   // 确保项目下拉列表就绪（与 App.vue 共享同一次引导请求）

const scope = ref('project')
const jobs = ref([])
let timer = null
let pollSeq = 0

/* §9.1 分组过滤 + §9.2 可读任务名 */
const typeFilter = ref('')
const statusFilter = ref('')
const filteredJobs = computed(() => jobs.value.filter(j =>
  (!typeFilter.value || j.kind === typeFilter.value)
  && (!statusFilter.value || j.status === statusFilter.value)))
const LABEL_LEGACY = [[/^H3 链式生成/, '连续生成'], [/^H3 切级/, '切级'], [/^H3 生成/, '生成视频段'], [/^H3 提示词/, '镜头提示词']]
const STAGE_LABEL = {
  outline: '大纲', characters: '角色', art: '美术', script: '剧本', storyboard: '分镜',
  h3prompt: '镜头提示词', gridplan: '宫格规划', imgqueue: '生图', compose: '成片合成',
  h3video: '视频段生成', h3cut: '切级生成', h3shot: '分镜视频', h3chain: '连续生成',
  generation: '生成台', submission: '提交',
}
const stageLabel = st => (st && STAGE_LABEL[st]) || ''

function readableName(row) {
  const kindLabel = KIND_LABEL[row.kind] || row.kind
  if (row.label && row.label !== row.kind) {
    for (const [re, rep] of LABEL_LEGACY) {       // 历史任务名去 H3 前缀（仅展示层）
      if (re.test(row.label)) return row.label.replace(re, rep)
    }
    return row.label
  }
  if (row.kind === 'pipeline' && row.stage) return `管线 · ${row.stage}`
  return kindLabel
}
async function copyJobId(id) {
  try { await navigator.clipboard.writeText(id); ElMessage.success('task_id 已复制：' + id) }
  catch { ElMessage.info(id) }
}
/* §9.2 QUEUED/RUNNING 区分：已排队未进入首步（无进度点）= 排队 */
function stateOf(row) {
  if (row.status !== 'running') return row.status
  const p = row.progress || {}
  return (p.step && p.step !== '排队') || p.total ? 'running' : 'queued'
}

/* ---------- 引擎卡（2026-11-28 重做）：双服务真实 /health + 重启 ---------- */
const mediaHealth = ref({})
const restarting = ref('')
async function loadMediaHealth() {
  try { mediaHealth.value = await api.mediaServicesHealth() }
  catch { /* 后端不可达：保持上次状态 */ }
}
function svcDot(sv) {
  /* 颜色语义（#4）：绿=服务健康（装载中/生成中都是正常工作态）；红=down/degraded；
   * 黄只留给真警告（degraded 用红，这里不再有黄）。 */
  const h = mediaHealth.value[sv]
  if (!h || !h.up || h.status === 'degraded') return 'err'
  return 'ok'
}
function svcStateTag(sv) {
  /* 忙闲语义（#4/#5）：忙=工作中（蓝色 run），空闲=绿；警告只留 degraded。 */
  const h = mediaHealth.value[sv]
  if (!h || !h.up) return { type: 'info', text: '未启动' }
  if (h.status === 'degraded') return { type: 'danger', text: 'degraded' }
  const busy = runningCount.value > 0
  return { ready: { type: 'success', text: '空闲（模型常驻）' },
           loading: busy ? { type: 'primary', text: '任务进行中 · 模型装载' }
                         : { type: 'info', text: '模型装载中' },
           busy: busy ? { type: 'primary', text: '任务进行中 · 生成中' }
                      : { type: 'success', text: '空闲（模型常驻）' },
           unloaded: { type: 'info', text: '空闲（未装载）' } }[h.model_state]
    || { type: 'info', text: h.model_state || '?' }
}
async function restartService(sv) {
  try {
    await ElMessageBox.confirm(
      `重启${sv === 'image' ? '生图' : '视频'}引擎会终止当前服务进程（进行中的生成任务失败）——模型下次出图时重新装载（首次装载耗时较长）。继续？`,
      '重启引擎', { confirmButtonText: '重启', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  restarting.value = sv
  try {
    await api.mediaServiceRestart(sv)
    ElMessage.success(`${sv === 'image' ? '生图' : '视频'}引擎已重启——模型下次生成时装载`)
    await loadMediaHealth()
  } catch (e) {
    notifyError(e, '重启失败')
  } finally { restarting.value = '' }
}
const gpuBusy = computed(() => jobs.value.some(j => j.status === 'running'
  && ['imgqueue', 'pipeline'].includes(j.kind)
  && ['imgqueue', 'h3video', 'h3video-chain', 'h3chain', 'compose', 'generation'].includes(j.stage || '')))

/* ---------- 展示辅助 ---------- */
const KIND_LABEL = { pipeline: '流水线', imgqueue: '生图', compose: '合成', submission: '提交', h3chain: '连续生成' }
const KIND_TAG = { pipeline: 'primary', imgqueue: 'warning', compose: 'success', submission: 'info' }
/* §2.9 P0-08：任务行引擎/模态列（job 行不下发 adapter——按 kind 诚实映射 + 活跃档案名）。
   注意：<script setup> 顶层不能 await（会变 async setup 需要 Suspense，否则整页空白）——
   档案名挂 onMounted 异步回填。 */
const ENGINE_HINT = {
  imgqueue: '生图引擎（本地图像服务）',
  submission: 'LLM 文本链（活跃 LLM 档案 · glue.gateway llm adapter）',
  pipeline: '流水线：文本 / 生图 / 视频按阶段组合',
  h3chain: '视频引擎（画面 + 原声一体生成）',
  compose: '视频拼接（不调用模型，保留原声）',
}
const llmName = ref('')
function engineOf(row) {
  if (row.kind === 'imgqueue') return '生图引擎'
  if (row.kind === 'submission') return `LLM · ${llmName.value || '活跃档案'}`
  if (row.kind === 'h3chain') return '视频引擎'
  if (row.kind === 'compose') return 'ffmpeg 拼接'
  if (row.kind === 'pipeline') return row.stage === 'h3video' || row.stage === 'h3chain' ? '视频引擎'
    : row.stage === 'imgqueue' ? '生图引擎' : 'LLM / 混合管线'
  return '—'
}
const STATUS_LABEL = { running: '执行中', done: '已完成', error: '失败', cancelled: '已停止' }
const SOURCE_PAGE = { imgqueue: '资料库', submission: '编排库', compose: '编排库', h3chain: '编排库', pipeline: '流水线页' }
const RERUN_HINT = {
  imgqueue: '生图任务的 kind/id/count/prompt 覆盖不随任务行下发（参数不可回放）——到资料库在对应卡片上重新发起',
  submission: '提交任务的参数覆盖不随任务行下发——到导演台该镜「AI 优化」或生成台「生成视频段」重跑',
  compose: '合成任务的集数不随任务行下发——到编排库「合成已有段」重新发起',
  h3chain: '链式生成的段序列不随任务行下发——到编排库「生成视频段」重新发起',
  generation: '生成台 session 任务——到资料库卡片重新打开生成台',
}

function pct(row) {
  const pr = row.progress || {}
  if (!pr.total) return 0
  return Math.min(100, Math.round(((pr.done || 0) / pr.total) * 100))
}
function elapsed(row) {
  const t1 = parseTs(row.createdAt)
  const t2 = row.status === 'running' ? Date.now() : (parseTs(row.updatedAt) || t1)
  if (!t1 || !t2) return '—'
  const s = Math.max(0, Math.round((t2 - t1) / 1000))
  return s >= 60 ? `${Math.floor(s / 60)}m${s % 60}s` : `${s}s`
}
function parseTs(v) {
  if (!v) return null
  const t = new Date(String(v).replace(' ', 'T')).getTime()
  return Number.isFinite(t) ? t : null
}

/* ---------- 数据加载：任务列表 + 引擎能力（3s 轮询） ---------- */
async function loadJobs() {
  const seq = ++pollSeq
  try {
    const proj = scope.value === 'project' ? store.pid : ''
    const d = await api.jobs(proj, 20)
    if (seq !== pollSeq) return
    jobs.value = d.jobs || []
  } catch { /* 后端不可达：保留上次列表（3s 后重试） */ }
}
const runningCount = computed(() => jobs.value.filter(j => j.status === 'running').length)

function startPoll() {
  stopPoll()
  loadJobs()
  loadMediaHealth()
  timer = setInterval(() => { loadJobs(); loadMediaHealth() }, 3000)
}
function stopPoll() { if (timer) { clearInterval(timer); timer = null } }

/* ---------- 行操作 ---------- */
async function stopJob(row) {
  /* 停止运行中任务：后端 request_cancel 打标记——imgqueue 在每张边界退出；
   * 视频任务不再等待当前段 HTTP 返回（服务端 GPU 计算无法中途打断，要硬停请用引擎卡「重启」）。 */
  try {
    const r = await api.jobCancel(row.jobId)
    if (r.ok) {
      ElMessage.success('已请求停止——将在最近的安全点退出（已完成部分保留）')
      await loadJobs()
    } else {
      ElMessage.warning(r.reason || '无法停止（任务可能已结束）')
    }
  } catch (e) { notifyError(e, '停止失败') }
}
const rerunning = ref('')
/** 可重跑判定：job 行存有可回放 params（新任务都会存；_too_large/生成台 session 类没有）。 */
function canRerun(row) {
  return !!(row && row.params && !row.params._too_large && row.kind !== 'generation')
}
async function rerunJob(row) {
  /* 同参数重跑：后端按任务行留存的 params 重放（新 job，旧行保留可追溯；
   * 断点语义随各自 worker——imgqueue 已完成条目跳过 / submission 断点续跑不重复烧 LLM）。 */
  if (rerunning.value) return
  rerunning.value = row.jobId
  try {
    const r = await api.jobRerun(row.jobId)
    ElMessage.success(`已重新开始——这一行的进度会实时刷新`)
    await loadJobs()
  } catch (e) { notifyError(e, '重跑失败') }
  finally { rerunning.value = '' }
}
function goSource(row) {
  const pid = row.project || store.pid
  if (!pid) { ElMessage.warning('该任务没有项目信息——先到项目总览选择项目'); return }
  const page = row.kind === 'imgqueue' ? '/library/' : '/arrange/'
  setCurrent(pid)
  router.push(page + encodeURIComponent(pid))
}
/* ---------- URL ↔ store 双向同步（全站一致） ---------- */
function switchProject(p) { if (p) setCurrent(p) }
watch(() => route.params.pid, v => { if (v && v !== store.pid) setCurrent(v) }, { immediate: true })
watch(() => store.pid, v => {
  if (v && route.params.pid !== v) router.replace({ path: '/queue/' + v })
  loadJobs()
})
watch(scope, () => loadJobs())

onMounted(() => {
  startPoll()
  api.providers().then(p => { llmName.value = ((p.providers || []).find(x => x.id === p.active_id) || {}).name || '' })
                 .catch(() => { llmName.value = '' })   // 引擎列的活跃 LLM 档案名（§2.9）
})
onUnmounted(stopPoll)
</script>

<style scoped>
.proj-pick { width: 210px; }
.q-filters { display: flex; align-items: center; margin-bottom: 10px; flex-wrap: wrap; gap: 6px; }
.jname { cursor: pointer; font-weight: 600; font-size: 12.5px; }
.jname:hover { color: var(--accent-blue); }
.eng-cell { font-size: 12px; color: var(--el-text-color-secondary); }
.engine-row { display: grid; grid-template-columns: 1fr 320px; gap: 14px; margin-top: 2px; }
.engine-card :deep(.el-card__body) { padding: 12px 16px; }
.eng-top { display: flex; align-items: center; gap: 8px; font-size: 13.5px; flex-wrap: wrap; }
.busy-tag { margin-left: 4px; }
.eng-line { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--el-text-color-regular); margin-top: 7px; flex-wrap: wrap; }
.eng-kv { color: var(--el-text-color-regular); }
.live-tag { display: inline-flex; align-items: center; gap: 5px; font-size: 11.5px; color: var(--el-color-success); margin-left: 10px; font-weight: 400; }
.list-head { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.list-head .dim-note { font-weight: 400; flex: 1; min-width: 280px; }
.mono { font-family: var(--wb-font-heading); }
.jid { font-size: 11px; color: var(--el-text-color-secondary); }
.prog-detail { font-size: 11px; margin-top: 3px; max-width: 240px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* 失败/日志明细折叠区 */
.job-detail {
  margin: 8px 0 4px; padding: 10px 14px; border: 1px dashed var(--el-border-color);
  border-radius: 8px; background: var(--el-fill-color-lighter);
}
.jd-row { display: flex; flex-direction: column; gap: 3px; margin-bottom: 8px; font-size: 12px; line-height: 1.65; color: var(--el-text-color-regular); }
.jd-row.err { color: #FCA5A5; }
.jd-k { font-size: 11px; letter-spacing: 1px; color: var(--el-text-color-placeholder); font-family: var(--wb-font-heading); }
.jd-pre {
  margin: 0; padding: 7px 9px; font-size: 11px; line-height: 1.6; max-height: 180px; overflow: auto;
  color: var(--el-text-color-secondary); font-family: var(--wb-font-heading);
  background: rgba(255, 255, 255, 0.03); border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px; white-space: pre-wrap; word-break: break-all;
}
@media (max-width: 1100px) { .engine-row { grid-template-columns: 1fr; } }
</style>
