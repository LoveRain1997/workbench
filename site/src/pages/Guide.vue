<template>
  <div class="guide-page" v-if="state">
    <!-- 页头：项目名 + 模式切换 -->
    <div class="g-head">
      <div>
        <h2>制作引导 <span class="dim">· {{ state.project.name }}</span></h2>
        <div class="g-sub">一步一步来，每步做完自动进入下一步。随时可以<a class="link" @click="goPro">切换到专业模式</a>。</div>
      </div>
      <el-button size="small" plain @click="reopenGuide" v-if="allDone">重新走一遍引导</el-button>
    </div>

    <!-- 步骤条（只显示当前版本可见的步骤，编号动态计算） -->
    <el-steps :active="activeIdx" align-center class="g-steps" finish-status="success" process-status="process">
      <el-step v-for="s in visibleSteps" :key="s.key" :title="s.title"
               :status="stepDotStatus(s)" :description="s.desc"
               :style="{ cursor: (state.steps[s.key]?.status || 'pending') !== 'pending' ? 'pointer' : 'not-allowed' }"
               @click="jumpTo(s.key)" />
    </el-steps>

    <!-- 全局任务进度条（有后台任务时） -->
    <el-card v-if="runningJob" class="g-job" shadow="never">
      <div class="g-job-row">
        <el-icon class="is-loading"><Loading /></el-icon>
        <b>{{ runningJob.label || runningJob.stage || '任务' }}</b>
        <span class="dim">{{ jobDetail }}</span>
        <el-progress :percentage="jobPct" style="flex:1" :stroke-width="10" />
        <el-button size="small" text type="danger" @click="cancelJob(runningJob.id)">停止</el-button>
      </div>
    </el-card>

    <!-- ============ 每一步的卡片（只渲染当前步，一屏一主按钮） ============ -->
    <el-card class="g-card" shadow="never">

      <!-- ① 导入小说 -->
      <template v-if="cur === 'import'">
        <h3>第一步：导入小说</h3>
        <template v-if="st.import.status === 'succeeded'">
          <el-result icon="success" title="小说已导入"
                     :sub-title="`原文 ${Math.round((st.import.chars||0)/1000)} 千字，基础分析完成`" />
          <div style="display:flex;gap:10px">
            <el-button type="primary" size="large" @click="next">下一步：{{ STEP_TITLES[state.recommendedNext] || '继续' }}</el-button>
            <el-button size="large" plain @click="openBookImport">重新导入小说</el-button>
          </div>
        </template>
        <el-empty v-else description="还没有小说原文——请先在项目总览新建项目并粘贴小说" />
      </template>

      <!-- ② 选择内容生成方式（唯一分支） -->
      <template v-else-if="cur === 'choose_method'">
        <h3>选择内容生成方式</h3>
        <div class="dim" style="margin-bottom:14px">决定「谁来写大纲、角色、剧本和分镜」。后面的图片、视频和成片都由这台电脑完成。</div>
        <div class="g-branch">
          <!-- A：本机 AI（原生 div 卡——el-card 组件在此处渲染异常，见 2026-11-30 排查） -->
          <div class="g-opt" :class="{ sel: branchPick === 'local' }" @click="branchPick = 'local'">
            <div class="g-opt-t">在这台电脑上生成 <span v-if="branch.configured" class="g-oktag">AI 助手已连接</span></div>
            <div class="dim">速度快、不用出门，但需要先连接一个 AI 助手（一次配置，之后都用它）。</div>
            <div v-if="branchPick === 'local'" class="g-opt-foot" @click.stop>
              <!-- 未配置 → 跳设置页连接（2026-11-30 反馈：内嵌表单体验差，配置归设置页管） -->
              <button v-if="!branch.configured" type="button" class="g-btn g-btn-primary"
                      @click="goSettingsForLlm">去设置页连接 AI 助手</button>
              <button v-else type="button" class="g-btn g-btn-primary" @click="pickBranch('local')">就用这台电脑生成，下一步</button>
            </div>
          </div>
          <!-- B：外部 AI -->
          <div class="g-opt" :class="{ sel: branchPick === 'external' }" @click="branchPick = 'external'">
            <div class="g-opt-t">交给其他 AI 写</div>
            <div class="dim">把小说和制作说明交给任意 AI 助手（如网页版 ChatGPT / DeepSeek），先帮你写好剧本和分镜。完成后导回工作台，后面的图片、视频和成片仍由这台电脑完成。</div>
            <div v-if="branchPick === 'external'" class="g-opt-foot" @click.stop>
              <div class="dim" style="margin-bottom:8px">① 先下载资料包发给任意 AI 助手，让它按里面的说明做完（可随时重新下载）<br>② 下载过之后，把 AI 给你的结果文件（.zip）导回来：</div>
              <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
                <input type="file" accept=".zip" style="display:none" ref="packInput" @change="onResultFileInput" />
                <!-- 导入前必须先下载过资料包（2026-11-30 用户反馈：顺序不能反）；下载按钮永远可点=支持二次下载 -->
                <button type="button" class="g-btn" :class="packDownloaded ? 'g-btn-primary' : ''"
                        :disabled="packBusy || !packDownloaded"
                        :title="packDownloaded ? '' : '请先点「下载制作资料包」'"
                        @click="packInput?.click()">
                  {{ packBusy ? '检查中…' : (packDownloaded ? '导入结果包 (.zip)' : '先下载资料包，才能导入结果') }}</button>
                <button type="button" class="g-btn" :class="packDownloaded ? '' : 'g-btn-primary'" :disabled="packBusy"
                        @click="downloadPack">{{ packDownloaded ? '重新下载资料包' : '下载制作资料包' }}</button>
              </div>
              <!-- 导入失败：结构化错误报告（2026-11-30 用户反馈要看到报错信息） -->
              <div v-if="packErrors.length" class="g-pack-errors">
                <div class="g-err-head">导入未通过（{{ packErrors.length }} 个阶段有问题）——把下面明细发给 AI 修复后重新导出：</div>
                <div v-for="e in packErrors" :key="e.stage + e.code" class="g-err-item">
                  <div class="g-err-title">【{{ e.stage }}】{{ e.code }}　{{ e.message }}</div>
                  <div v-if="(e.violations || []).length" class="g-err-body">
                    <div v-for="(v, vi) in e.violations" :key="vi" class="g-err-line">· {{ v }}</div>
                  </div>
                  <div v-if="e.hint" class="g-err-hint">修复建议: {{ e.hint }}</div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </template>

      <!-- ③ 生成剧本素材 -->
      <template v-else-if="cur === 'content'">
        <h3>生成剧本素材</h3>
        <div class="dim" style="margin-bottom:12px">大纲 → 角色 → 场景美术 → 剧本 → 分镜，五份内容逐个生成，每份都自动检查。</div>
        <div class="g-stage-list">
          <div v-for="(v, k) in st.content.stages" :key="k" class="g-stage-row">
            <el-icon v-if="v === 'succeeded'" color="#67c23a"><CircleCheckFilled /></el-icon>
            <el-icon v-else-if="v === 'failed'" color="#f56c6c"><CircleCloseFilled /></el-icon>
            <el-icon v-else class="is-loading"><Loading /></el-icon>
            <span>{{ stageTitle(k) }}</span>
            <el-tag size="small" :type="v === 'succeeded' ? 'success' : v === 'failed' ? 'danger' : 'info'" effect="plain">
              {{ v === 'succeeded' ? '好了' : v === 'failed' ? '没通过，需要重试' : '等待中' }}
            </el-tag>
          </div>
        </div>
        <el-button type="primary" size="large" :disabled="!!runningJob" @click="runContent">
          {{ st.content.status === 'partial' ? '继续生成没完成的部分' : st.content.status === 'failed' ? '重试' : '开始生成' }}
        </el-button>
        <span v-if="st.content.status === 'blocked'" class="dim" style="margin-left:10px">{{ st.content.reason }}</span>
      </template>

      <!-- ④ 生成角色和场景图片（可跳过） -->
      <template v-else-if="cur === 'assets'">
        <h3>生成角色和场景图片</h3>
        <!-- 完成态（2026-11-30 用户实测：图已全生成，本步还摆着"开始生成"按钮） -->
        <template v-if="st.assets.status === 'succeeded'">
          <div class="dim" style="margin-bottom:12px">
            角色图 {{ st.assets.characters_total }} 张、场景图 {{ st.assets.scenes_total }} 张已全部就绪——
            直接进入下一步生成视频（出图可随时去资料库补生成或重生成）。
          </div>
          <el-button type="primary" size="large" @click="cur = 'videos'">下一步：生成视频</el-button>
          <el-button size="large" @click="goLibrary">去资料库查看/重生成图片</el-button>
        </template>
        <template v-else>
          <div class="dim" style="margin-bottom:12px">
            缺 {{ st.assets.characters_missing }} 张角色图、{{ st.assets.scenes_missing }} 张场景图。
            这些图是生成视频时的参考——没有它们，画面里的人物和场景可能对不上。
          </div>
          <div style="display:flex;gap:10px;align-items:center">
            <el-button type="primary" size="large" :disabled="!!runningJob" @click="runAssets">开始生成图片</el-button>
            <el-button size="large" @click="skipAssets">跳过（画面质量会差一些）</el-button>
          </div>
        </template>
      </template>

      <!-- ⑥ 生成视频段 -->
      <template v-else-if="cur === 'videos'">
        <h3>生成视频</h3>
        <div class="dim" style="margin-bottom:12px">
          共 {{ st.videos.total }} 段。已生成 {{ st.videos.ready }} 段<template v-if="st.videos.promptMissing">，{{ st.videos.promptMissing }} 段还在准备提示词</template>。
          一段一段排着生成，不会互相抢显卡；已完成的不会重做。
        </div>
        <el-button type="primary" size="large" :disabled="!!runningJob" @click="runVideos">
          {{ st.videos.status === 'partial' ? '继续生成（已完成的自动跳过）' : '开始生成全部视频' }}
        </el-button>
        <span v-if="st.videos.status === 'blocked'" class="dim" style="margin-left:10px">{{ st.videos.reason }}</span>
      </template>

      <!-- ⑦ 合成并下载成片 -->
      <template v-else-if="cur === 'final'">
        <h3>合成成片</h3>
        <el-table :data="st.final.episodes" size="small" style="max-width:640px">
          <el-table-column label="集数" width="90">
            <template #default="{ row }">第 {{ row.ep }} 集</template>
          </el-table-column>
          <el-table-column label="状态" width="150">
            <template #default="{ row }">
              <el-tag size="small" :type="row.status === 'succeeded' ? 'success' : row.status === 'ready' ? 'primary' : 'info'" effect="plain">
                {{ row.status === 'succeeded' ? '已完成' : row.status === 'ready' ? '可以合成' : `视频 ${row.segmentsReady}/${row.segmentsTotal} 段` }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作">
            <template #default="{ row }">
              <el-button v-if="row.status === 'succeeded'" size="small" text type="primary" @click="playEp(row)">播放</el-button>
              <el-button v-if="row.status === 'succeeded'" size="small" text @click="downloadEp(row)">下载</el-button>
              <el-button v-if="row.status === 'ready'" size="small" type="primary" plain :disabled="!!runningJob" @click="composeEp(row)">合成这一集</el-button>
              <span v-if="row.status === 'pending'" class="dim">等视频段生成完</span>
            </template>
          </el-table-column>
        </el-table>
        <div style="margin-top:14px;display:flex;gap:10px">
          <el-button type="primary" size="large" :disabled="!!runningJob || !st.final.episodes.some(e => e.status === 'ready')"
                     @click="composeAll">合成全部待合成集</el-button>
          <el-button size="large" plain @click="goPro">去专业模式继续加工</el-button>
        </div>
      </template>
    </el-card>

    <!-- 视频播放抽屉（blob 源反 IDM；关闭即 revoke） -->
    <el-dialog v-model="player.show" :title="player.title" width="640px" destroy-on-close @close="closePlayer">
      <div v-if="player.loading" style="text-align:center;padding:30px 0" class="dim">成片加载中…</div>
      <video v-else-if="player.url" :src="player.url" controls autoplay style="width:100%" />
      <div v-else style="text-align:center;padding:30px 0" class="dim">成片不存在或加载失败</div>
    </el-dialog>

    <!-- 重新导入小说：选 .txt（自动识别编码）或直接粘贴，保存后覆盖 book.txt -->
    <el-dialog v-model="bookEdit.show" title="重新导入小说" width="720px" :close-on-click-modal="false">
      <div class="dim" style="margin-bottom:10px">
        重新选择小说文件或直接粘贴修改，保存后覆盖项目原文。
        如果之前已经生成过大纲、剧本或视频，改动后需要重跑对应步骤。
      </div>
      <div class="g-book-tools">
        <input ref="bookFileRef" type="file" accept=".txt" style="display:none" @change="onBookFilePick" />
        <button type="button" class="g-btn" @click="bookFileRef?.click()">选择 .txt 文件导入</button>
        <span v-if="bookEdit.fileName" class="dim">{{ bookEdit.fileName }} · {{ bookEdit.text.length.toLocaleString() }} 字</span>
        <span v-else-if="bookEdit.text" class="dim">当前 {{ bookEdit.text.length.toLocaleString() }} 字</span>
      </div>
      <el-input v-model="bookEdit.text" type="textarea" :rows="16" placeholder="把小说原文粘贴到这里……" />
      <template #footer>
        <el-button :disabled="bookEdit.busy" @click="bookEdit.show = false">取消</el-button>
        <el-button type="primary" :loading="bookEdit.busy" @click="saveBook">保存并覆盖</el-button>
      </template>
    </el-dialog>
  </div>
  <div v-else class="guide-loading"><el-icon class="is-loading" :size="28"><Loading /></el-icon></div>
</template>

<script setup>
import { ref, computed, reactive, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Loading, CircleCheckFilled, CircleCloseFilled } from '@element-plus/icons-vue'
import { api, mediaStreamUrl, req } from '../api'
import { projectStore } from '../store/project'

const route = useRoute()
const router = useRouter()
const pid = computed(() => decodeURIComponent(route.params.pid || projectStore.pid || ''))

const state = ref(null)
const cur = ref('import')          // 当前展示的步骤（可手动跳转；按项目持久化，见 curStepKey）
const branchPick = ref(null)
const packDownloaded = ref(false)   // 按项目持久化（localStorage），刷新不丢——见 packDlKey
const packBusy = ref(false)
const packInput = ref(null)
const packErrors = ref([])
let pollTimer = null
let restoredForPid = ''            // 本次会话已为哪个 pid 恢复过步骤（防重复覆盖手动跳转）

const STEP_TITLES = { import: '导入小说', choose_method: '选择生成方式', content: '生成剧本素材',
                      assets: '生成图片', keyframes: '重点镜头', videos: '生成视频', final: '合成成片' }
const STAGE_TITLES = { outline: '故事大纲', cast: '角色设定', art: '场景美术',
                       script_scenes: '剧本', storyboard: '分镜' }
const stageTitle = k => STAGE_TITLES[k] || k

const st = computed(() => state.value?.steps || {})
const branch = computed(() => state.value?.branch || {})   // branch 在 state 顶层，不在 steps
const visibleSteps = computed(() =>
  (state.value?.visibleSteps || []).map(k => ({ key: k, title: STEP_TITLES[k] || k })))
const activeIdx = computed(() => visibleSteps.value.findIndex(s => s.key === cur.value))
const allDone = computed(() => state.value?.recommendedAction === 'all_done')

function stepDotStatus(s) {
  const v = st.value[s.key]?.status
  if (s.key === cur.value) return 'process'
  if (v === 'succeeded') return 'success'
  if (v === 'skipped' || v === 'retired') return 'success'
  if (v === 'failed' || v === 'partial') return 'error'
  return 'wait'
}

/* ---- 数据加载与轮询：有后台任务时 2s 轮询，静默时不打扰 ---- */
/* 步骤记忆（2026-11-30 用户反馈"引导模式没记住当前步骤"）：按项目存 localStorage
 * ——手动跳转即写入；重进引导页恢复上次所在步骤；没存过的项目回退 recommendedNext。 */
function curStepKey() { return `wb_guide_step_${pid.value || '_'}` }
function packDlKey() { return `wb_guide_pack_dl_${pid.value || '_'}` }
watch(cur, v => { try { localStorage.setItem(curStepKey(), v) } catch { /* 隐私模式忽略 */ } })
watch(packDownloaded, v => {
  try { v ? localStorage.setItem(packDlKey(), '1') : localStorage.removeItem(packDlKey()) }
  catch { /* 隐私模式忽略 */
  }
})
function restorePackDownloaded() {
  try { packDownloaded.value = !!localStorage.getItem(packDlKey()) }
  catch { packDownloaded.value = false }
}

function restoreStep(recommended) {
  if (restoredForPid === pid.value) return          // 已恢复过：不覆盖用户当前所在步骤
  restoredForPid = pid.value
  let saved = null
  try { saved = localStorage.getItem(curStepKey()) } catch { /* 忽略 */ }
  cur.value = saved || recommended || 'import'
  restorePackDownloaded()                           // 资料包下载记录同样按项目恢复
}

async function load(keepStep = true) {
  try {
    const s = await api.guideState(pid.value)
    state.value = s
    projectStore.pid = pid.value
    if (!keepStep || restoredForPid !== pid.value) restoreStep(s.recommendedNext)
    if (s.branch.chosen) branchPick.value = s.branch.chosen
    schedulePoll()
  } catch (e) {
    ElMessage.error(e.message || '加载引导状态失败')
  }
}
function schedulePoll() {
  clearTimeout(pollTimer)
  const busy = (state.value?.activeJobs || []).length > 0
  pollTimer = setTimeout(load, busy ? 2000 : 8000)
}
onMounted(load)
onBeforeUnmount(() => clearTimeout(pollTimer))
watch(pid, () => { if (pid.value) load(false) })

/* ---- 任务进度 ---- */
const runningJob = computed(() => (state.value?.activeJobs || [])[0] || null)
const jobPct = computed(() => {
  const p = runningJob.value?.progress
  if (!p || !p.total) return runningJob.value ? 5 : 0
  return Math.round(((p.done || 0) / p.total) * 100)
})
const jobDetail = computed(() => {
  const p = runningJob.value?.progress
  if (!p) return ''
  return [p.detail, p.total ? `（${p.done || 0}/${p.total}）` : ''].filter(Boolean).join(' ')
})
async function cancelJob(id) {
  try { await req(`/api/jobs/${id}/cancel`, { method: 'POST' }); ElMessage.info('已请求停止') }
  catch (e) { ElMessage.error(e.message || '停止失败') }
}

/* ---- 步骤跳转：已解锁的步（状态非 pending）自由跳——失败/部分完成也能点回去重跑
 * （2026-11-30 反馈：旧规则只许往回跳，一旦回到前面的步就再也点不回失败步，"回不去再生成"） ---- */
function jumpTo(key) {
  const stx = state.value?.steps?.[key]?.status
  if (!key || key === cur.value) return
  if (stx && stx !== 'pending') cur.value = key
}
function next() {
  // 推进到系统推荐的下一步（当前步已完成后 recommendedNext 即指向下一步）
  cur.value = state.value?.recommendedNext || cur.value
  load()
}

/* ---- ② 分支选择 ---- */
async function pickBranch(mode) {
  await api.guideBranch(pid.value, mode)
  ElMessage.success(mode === 'local' ? '好，就在这台电脑上生成' : '好，交给其他 AI 写')
  await load()
  cur.value = state.value?.recommendedNext || 'content'
}

/* ---- ② A：未连接 AI 助手 → 跳设置页（配置归设置页管，回来后自动识别） ---- */
function goSettingsForLlm() {
  router.push('/settings?back=guide')
}

function goLibrary() {
  router.push(`/library/${encodeURIComponent(pid.value)}`)
}

/* ---- ② B：外部 AI 资料包 ---- */
async function downloadPack() {
  packBusy.value = true
  try {
    const { blob, filename } = await api.exportSkillpack(pid.value)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.style.display = 'none'
    document.body.appendChild(a)          // Electron file:// 下必须挂到 DOM，click 才触发下载
    a.click()
    // 不能立刻 revoke：blob 还没被读取完就撤销会导致 Electron 静默失败（浏览器表面上"没反应"）
    setTimeout(() => { document.body.removeChild(a); URL.revokeObjectURL(url) }, 3000)
    packDownloaded.value = true
    ElMessage.success('资料包已下载——把它发给任意 AI 助手')
  } catch (e) { ElMessage.error(e.hint || e.message || '导出失败') }
  finally { packBusy.value = false }
}
async function onResultFileInput(ev) {
  const file = ev.target?.files?.[0]
  ev.target.value = ''                    // 允许重复选择同一文件
  if (!file) return
  packBusy.value = true
  packErrors.value = []
  try {
    let r = await api.importSkillpack(pid.value, file)
    // 静默跳过兜底（2026-11-30 用户实测坑）：本地权威永不覆盖是默认语义，但
    // 全部阶段被跳过时用户看到"检查通过"以为换新了——实际什么都没导入。
    // 明确问一次：整套替换（旧版留档 history）还是保持本地。
    if (r.ok && (r.skipped || []).length) {
      const names = r.skipped.map(s => s.stage).join('、')
      try {
        await ElMessageBox.confirm(
          `本地已有这些阶段的契约：${names}——默认导入保持本地不覆盖（你这次导入实际没有替换任何内容）。` +
          '包内是一套自洽新结果的话，选「整套替换」会用包内版本过质量门后覆盖本地，旧版自动留档 history/ 可还原。',
          '导入被本地权威跳过', { confirmButtonText: '整套替换', cancelButtonText: '保持本地', type: 'warning' })
        r = await api.importSkillpack(pid.value, file, true)
      } catch { /* 保持本地 */ }
    }
    // 一致性分歧：包内是一套自洽生成、本地已有早期版本 → 问用户是否整套替换
    if (!r.ok && (r.errors || []).some(e => e.code === 'CONSISTENCY_MISMATCH')) {
      try {
        await ElMessageBox.confirm(
          '本地已有早期结果，包内是一套更新的完整生成（各阶段互相配套）。' +
          '整套替换会用包内版本覆盖本地同名契约，旧版自动留档到 history/ 可随时还原。',
          '检测到两代结果', { confirmButtonText: '整套替换', cancelButtonText: '保持本地', type: 'warning' })
        r = await api.importSkillpack(pid.value, file, true)
      } catch { /* 用户选择保持本地：错误面板已展示明细 */ }
    }
    if (r.ok) {
      ElMessage.success('结果包检查通过，剧本素材已就位')
      packErrors.value = []
      await load()
      cur.value = state.value?.recommendedNext || 'content'
    } else {
      // 结构化错误报告直接展示（阶段/违规明细/修复建议），不只弹一句 toast
      packErrors.value = r.errors || []
      ElMessage.error(`结果包未通过（${(r.errors || []).length} 个阶段有问题）——明细见下方`)
      load()
    }
  } catch (e) {
    packErrors.value = [{ stage: '导入', code: e.code || 'ERROR',
                          message: e.hint || e.message || '导入失败：确认拿到的是 .zip 结果文件',
                          violations: [], hint: '' }]
    ElMessage.error(e.hint || e.message || '导入失败：确认拿到的是 .zip 结果文件')
  }
  finally { packBusy.value = false }
}

/* ---- ③ 内容生成：全链 job（自动续跑缺失阶段） ---- */
async function runContent() {
  await api.startJob({ kind: 'pipeline', project: pid.value, params: {} })
  ElMessage.success('已开始——可以关掉页面，回来接着看进度')
  load()
}

/* ---- ④ 图片 / ⑥ 视频：适配层动作 ---- */
async function runAssets() {
  const r = await api.guideGenerateAssets(pid.value)
  ElMessage.success(r.message || '已开始生成图片')
  load()
}
async function skipAssets() {
  await api.guideSkip(pid.value, 'assets', true, 'user_skipped')
  ElMessage.info('已跳过——需要时可在资料库补生成')
  load()
}
async function runVideos() {
  const r = await api.guideGenerateVideos(pid.value)
  if (r.message) { ElMessage.success(r.message); load(); return }
  ElMessage.success('已开始生成视频——一段一段来，可以关掉页面')
  load()
}

/* ---- ⑦ 合成 ---- */
async function composeEp(row) {
  await api.startJob({ kind: 'compose', project: pid.value, params: { ep: row.ep } })
  ElMessage.success(`第 ${row.ep} 集开始合成`)
  load()
}
async function composeAll() {
  for (const row of st.value.final.episodes.filter(e => e.status === 'ready')) {
    await api.startJob({ kind: 'compose', project: pid.value, params: { ep: row.ep } })
  }
  ElMessage.success('已开始逐集合成')
  load()
}
const player = reactive({ show: false, title: '', url: '', loading: false })
/** 成片播放走 blob（2026-11-30 反 IDM）：直连 /api/media/....mp4 会被迅雷/IDM
 *  按扩展名+媒体类型嗅探弹下载窗（用户实测"一进入界面就唤起下载软件"）。
 *  与 Arrange 审片播放器同通道：media-stream 端点（octet-stream + .s 伪装后缀）
 *  fetch→blob→objectURL，IDM 网络层钩不到 blob 源。关闭时 revoke。 */
async function playEp(row) {
  player.title = `第 ${row.ep} 集成片`
  player.show = true
  player.loading = true
  if (player.url) { URL.revokeObjectURL(player.url); player.url = '' }
  try {
    const r = await fetch(mediaStreamUrl(pid.value, row.file))
    if (!r.ok) throw new Error(String(r.status))
    player.url = URL.createObjectURL(await r.blob())
  } catch { player.url = '' }
  player.loading = false
}
function closePlayer() {
  if (player.url) { URL.revokeObjectURL(player.url); player.url = '' }
  player.show = false
}
function downloadEp(row) {
  const a = document.createElement('a')
  a.href = mediaStreamUrl(pid.value, row.file)
  a.download = row.file
  a.click()
}

/* ---- ① 重新导入小说：选 .txt（编码自动识别）或粘贴 → 覆写 book.txt ---- */
const bookEdit = reactive({ show: false, busy: false, text: '', fileName: '' })
const bookFileRef = ref(null)
async function openBookImport() {
  try {
    const r = await api.guideBookGet(pid.value)
    bookEdit.text = r.text || ''
    bookEdit.fileName = ''
    bookEdit.show = true
  } catch (e) { ElMessage.error(e.message || '读取小说失败') }
}
async function onBookFilePick(ev) {
  const f = ev.target?.files?.[0]
  ev.target.value = ''                    // 允许重复选择同一文件
  if (!f) return
  const buf = await f.arrayBuffer()
  let text = new TextDecoder('utf-8').decode(buf)
  if (text.includes('\uFFFD')) {          // utf-8 解不动 → 按 GBK 系再试
    try { text = new TextDecoder('gb18030').decode(buf) } catch { /* 保持原结果 */ }
  }
  bookEdit.text = text
  bookEdit.fileName = f.name
}
async function saveBook() {
  if (!bookEdit.text.trim()) { ElMessage.warning('小说原文不能是空的'); return }
  bookEdit.busy = true
  try {
    await api.guideBookSave(pid.value, bookEdit.text)
    ElMessage.success('小说已重新导入（如已生成过大纲/剧本，建议重跑生成）')
    bookEdit.show = false
    load()
  } catch (e) {
    ElMessage.error(e.message || '保存失败')
  } finally { bookEdit.busy = false }
}

/* ---- 模式切换 ---- */
function goPro() {
  localStorage.setItem('wb_mode', 'pro')
  router.push(`/pipeline/${encodeURIComponent(pid.value)}`)
}
async function reopenGuide() {
  await api.guideReset(pid.value)
  localStorage.removeItem('wb_mode_guide_done')
  cur.value = 'import'
  load(false)
}
</script>

<style scoped>
.guide-page { max-width: 1200px; margin: 0 auto; }   /* 引导流程保持居中阅读宽度；920→1200（2026-11-30 反馈右侧留白过多） */
.g-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 6px; }
.g-head h2 { margin: 0 0 4px; }
.g-sub { color: var(--el-text-color-secondary); font-size: 13px; }
.link { color: var(--el-color-primary); cursor: pointer; margin: 0 2px; }
.g-steps { margin: 18px 0 20px; }
.g-job { margin-bottom: 14px; }
.g-job-row { display: flex; gap: 10px; align-items: center; }
.g-card { min-height: 340px; }
.g-card h3 { margin: 0 0 8px; }
.g-branch { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
.g-opt { cursor: pointer; border: 1px solid var(--el-border-color-light); border-radius: 8px;
         padding: 14px 16px; background: var(--el-bg-color); transition: border-color .15s, box-shadow .15s; }
.g-opt:hover { border-color: var(--el-color-primary-light-5); box-shadow: var(--el-box-shadow-light); }
.g-opt.sel { outline: 2px solid var(--el-color-primary); outline-offset: -1px; }
.g-oktag { display: inline-block; margin-left: 6px; padding: 1px 8px; border-radius: 4px;
           font-size: 12px; color: var(--el-color-success);
           background: var(--el-color-success-light-9); border: 1px solid var(--el-color-success-light-7); }
.g-opt-t { font-weight: 600; margin-bottom: 6px; }
.g-opt-foot { margin-top: 14px; }
.g-btn { height: 32px; padding: 0 14px; border-radius: 6px; font-size: 13px; cursor: pointer;
         border: 1px solid var(--el-border-color); background: var(--el-bg-color);
         color: var(--el-text-color-primary); }
.g-btn:disabled { opacity: .5; cursor: not-allowed; }
.g-btn-primary { background: var(--el-color-primary); border-color: var(--el-color-primary);
                 color: #fff; }
.g-btn-primary:hover:not(:disabled) { opacity: .88; }
.g-stage-list { display: flex; flex-direction: column; gap: 8px; margin: 12px 0 16px; max-width: 420px; }
.g-book-tools { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.g-stage-row { display: flex; gap: 10px; align-items: center; }
.g-stage-row .el-tag { margin-left: auto; }
.guide-loading { display: flex; justify-content: center; padding: 120px 0; }
.dim { color: var(--el-text-color-secondary); font-size: 13px; }
@media (max-width: 768px) { .g-branch { grid-template-columns: 1fr; } }
/* 结果包导入错误报告（2026-11-30） */
.g-pack-errors { margin-top: 12px; max-width: 560px; }
.g-err-head { font-size: 13px; font-weight: 600; color: #f56c6c; margin-bottom: 8px; }
.g-err-item { border: 1px solid rgba(245, 108, 108, 0.35); border-radius: 8px; padding: 8px 10px; margin-bottom: 8px; }
.g-err-title { font-size: 12px; font-weight: 600; }
.g-err-body { margin-top: 4px; }
.g-err-line { font-size: 12px; line-height: 1.6; color: var(--el-text-color-regular); word-break: break-all; }
.g-err-hint { margin-top: 4px; font-size: 12px; color: var(--el-text-color-secondary); }
</style>
