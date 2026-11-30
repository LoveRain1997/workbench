<template>
  <div>
    <div class="wb-page-head">
      <div>
        <div class="wb-title">{{ $t('projects.head.title') }}</div>
        <div class="wb-sub">{{ $t('projects.head.sub', { n: projects.length }) }}</div>
      </div>
      <div class="wb-actions">
        <el-input v-if="projects.length > 2" v-model="kw" size="small" clearable placeholder="搜索项目名…"
                  style="width:180px" :prefix-icon="Search" />
        <el-select v-if="projects.length > 1" v-model="sortBy" size="small" style="width:130px">
          <el-option value="updated" :label="$t('projects.sort.updated')" />
          <el-option value="created" :label="$t('projects.sort.created')" />
          <el-option value="name" :label="$t('projects.sort.name')" />
        </el-select>
        <el-button size="default" plain @click="openTrash">{{ $t('projects.head.recycle') }}</el-button>
        <el-button type="primary" @click="open"><el-icon style="margin-right:4px"><Plus /></el-icon>新建项目</el-button>
      </div>
    </div>

    <div v-if="!projects.length" class="empty-guide">
        <el-empty :description="$t('projects.empty.none')">
          <div class="empty-actions">
            <el-button type="primary" @click="open"><el-icon style="margin-right:4px"><Plus /></el-icon>{{ $t('projects.empty.newWithNovel') }}</el-button>
            <el-button :loading="loadingExample" @click="loadExample">{{ $t('projects.empty.loadExample') }}</el-button>
          </div>
          <div class="dim-note" style="margin-top:10px">{{ $t('projects.empty.exampleNote') }}</div>
        </el-empty>
      </div>
    <!-- 卡片网格：CSS grid + align-items:start——卡片保持自然高度，行距均匀
         （旧 el-row/el-col 拉伸列但卡片不跟随，矮卡下方出现大空隙，2026-11-30 反馈） -->
    <div class="proj-grid">
      <el-card v-for="p in sortedProjects" :key="p" shadow="never" class="wb-proj"
               :class="{ 'is-current': p === store.pid }">
          <div class="wb-proj-cover" @click="goPipeline(p)">
            <img v-if="coverOf(p)" :src="mediaUrl(p, coverOf(p))" class="cover-img" alt=""
                 @error="e => { e.target.style.display = 'none' }" />
            <svg v-else viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="rgba(255,255,255,.8)" stroke-width="1.5">
              <path d="M4 5h16v14H4z"/><path d="M4 9h16M8 5v4M16 5v4"/>
            </svg>
            <el-tag size="small" effect="dark" class="cover-aspect">{{ aspectOf(p) === '16:9' ? '横屏' : '竖屏' }}</el-tag>
            <el-tag v-if="p === store.pid" size="small" type="success" effect="dark" class="wb-proj-enter">{{ $t('projects.card.current') }}</el-tag>
          </div>
          <div class="wb-proj-name" @click="goPipeline(p)">{{ p }}</div>
          <div class="wb-proj-updated dim-note" v-if="updatedAtOf(p)">最近编辑 {{ updatedAtOf(p) }}</div>
          <!-- 真实聚合（GET /api/projects/summary 一次请求）：x/5 阶段 + 阶段圆点（三态色）+ 待生成/成片计数 -->
          <div class="wb-proj-sub wb-heading" @click="goPipeline(p)">
            <template v-if="summary[p]">
              <span :class="{ 'stage-full': summary[p].stages_done === '5/5' }">{{ summary[p].stages_done }} 阶段</span>
              <span class="stage-dots">
                <i v-for="k in STAGE_KEYS" :key="k" class="stage-dot"
                   :class="dotCls((summary[p].stages || {})[k])" :title="k + '：' + ((summary[p].stages || {})[k] || 'pending')"></i>
              </span>
              <span class="agg-chip" :class="{ zero: !pendingAssets(summary[p]) }"
                    :title="'还没出图的：角色 ' + assetPending(summary[p], 'characters') + ' 张 · 场景 ' + assetPending(summary[p], 'scenes') + ' 张（镜头参考图是可选的，没算在内）'">待生成 {{ pendingAssets(summary[p]) }}</span>
              <span class="agg-chip" :class="{ zero: !videoDone(summary[p]) }"
                    :title="'已生成镜头数（videos/<段>.mp4 落盘计数）'">成片 {{ videoDone(summary[p]) }} 镜</span>
            </template>
            <template v-else-if="summary[p] === null">{{ $t('projects.card.backendDown') }}</template>
            <template v-else>{{ $t('projects.card.stagesLoading') }}</template>
          </div>
          <!-- P1-05：唯一主操作「继续制作」；其余收进更多菜单 -->
          <div class="wb-proj-ops" @click.stop>
            <el-button size="small" type="primary" @click="goPipeline(p)">{{ nextLabel(p) }}</el-button>
            <el-dropdown trigger="click" @command="cmd => onProjCmd(cmd, p)">
              <el-button size="small" plain>{{ $t('projects.card.more') }}</el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="guide">制作引导（一步一步）</el-dropdown-item>
                  <el-dropdown-item command="arrange">{{ $t('projects.card.openArrange') }}</el-dropdown-item>
                  <el-dropdown-item command="queue">{{ $t('projects.card.openQueue') }}</el-dropdown-item>
                  <el-dropdown-item command="delete" divided style="color: var(--el-color-danger)">{{ $t('projects.card.del') }}</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </el-card>
    </div>

    <!-- P2 回收站：归档清单 / 恢复 / 彻底删除 -->
    <el-dialog v-model="trashVisible" :title="$t('projects.head.recycleTip')" width="520px">
      <div v-if="trashLoading" class="dim-note">{{ $t('projects.trash.reading') }}</div>
      <el-empty v-else-if="!trashRows.length" :description="$t('projects.trash.empty')" />
      <div v-else class="trash-list">
        <div v-for="row in trashRows" :key="row.dir" class="trash-row">
          <div class="trash-info">
            <div class="wb-heading">{{ row.name }}</div>
            <div class="dim-note">归档于 {{ row.mtime }} · {{ row.dir }}</div>
          </div>
          <div class="trash-ops">
            <el-button size="small" type="primary" plain @click="restoreRow(row)">{{ $t('projects.trash.restore') }}</el-button>
            <el-button size="small" type="danger" plain @click="purgeRow(row)">{{ $t('projects.trash.purge') }}</el-button>
          </div>
        </div>
      </div>
    </el-dialog>

    <!-- ============ 新建项目：一个页面搞定（项目名 + 小说，其余全自动） ============ -->
    <el-dialog v-model="dlg" width="680px" :close-on-click-modal="false" @closed="resetWizard">
      <template #header>
        <div class="nw-head">
          <div class="nw-title">新建项目</div>
          <div class="nw-sub">{{ $t('projects.wizard.intro') }}</div>
        </div>
      </template>

      <div class="nw-body">
        <!-- ① 项目名 -->
        <div class="nw-sec">
          <div class="nw-sec-k">① 项目名</div>
          <el-input v-model="form.name" size="large" placeholder="项目名（如：我的第一部短剧）"
                    maxlength="60" @keydown.enter="create" />
        </div>

        <!-- ② 小说原文：选文件 + 常驻粘贴编辑区（粘贴后不再消失，可继续改） -->
        <div class="nw-sec">
          <div class="nw-sec-k">② 小说原文</div>
          <div class="book-pick" :class="{ 'has-book': bookFile || bookChars }" @click="bookFileRef?.click()">
            <el-icon :size="26"><Document /></el-icon>
            <div v-if="bookFile || bookChars" class="book-pick-info">
              <div class="book-pick-name">{{ bookFile ? bookFile.name : '已粘贴小说原文' }}</div>
              <div class="book-pick-sub">{{ bookChars.toLocaleString() }} 字 · {{ bookFile ? '点击重新选择文件' : '点击选择 .txt 文件' }}</div>
            </div>
            <div v-else class="book-pick-info">
              <div class="book-pick-name">{{ $t('projects.wizard.pickTxt') }}</div>
              <div class="book-pick-sub">{{ $t('projects.wizard.encHint') }}</div>
            </div>
          </div>
          <input ref="bookFileRef" type="file" accept=".txt" style="display:none" @change="onBookFile" />
          <div class="nw-paste-box">
            <div class="nw-paste-label">也可以直接粘贴 / 编辑 <span v-if="bookChars" class="nw-paste-count">{{ bookChars.toLocaleString() }} 字</span></div>
            <el-input v-model="form.bookText" type="textarea" :rows="7"
                      placeholder="把小说原文粘贴到这里……（选了 .txt 文件的话，内容已自动填入，可再修改）" />
          </div>
        </div>

        <!-- ③ 制作要求：三条硬约束（进 LLM 全链）+ 画风锚 -->
        <div class="nw-sec">
          <div class="nw-sec-k">③ 制作要求 <span class="nw-sec-hint">都能先用默认值，之后随时可改</span></div>
          <div class="nw-cons">
          <div class="nw-cons-row">
            <div class="nw-cons-k">{{ $t('projects.wizard.aspect') }}</div>
            <el-radio-group v-model="form.aspect" size="small">
              <el-radio-button value="9:16">{{ $t('projects.wizard.aspectPortrait') }}</el-radio-button>
              <el-radio-button value="16:9">{{ $t('projects.wizard.aspectLandscape') }}</el-radio-button>
            </el-radio-group>
            <span class="nw-cons-hint">{{ $t('projects.wizard.aspectHint') }}</span>
          </div>
          <div class="nw-cons-row">
            <div class="nw-cons-k">{{ $t('projects.wizard.maxShot') }}</div>
            <el-input-number v-model="form.maxShotSeconds" :min="2" :max="60" :step="1" :precision="0"
                             size="small" style="width:110px" />
            <span class="nw-cons-unit">{{ $t('projects.wizard.sec') }}</span>
            <span class="nw-cons-hint">{{ $t('projects.wizard.maxShotHint') }}</span>
          </div>
          <!-- 提示词语言（2026-11-29 定案「只有提示词是英语」）：仅控制喂给模型的提示词字段；
               角色名/对白等人读内容始终中文 -->
          <div class="nw-cons-row">
            <div class="nw-cons-k">{{ $t('projects.wizard.promptLang') }}</div>
            <el-radio-group v-model="form.promptLang" size="small">
              <el-radio-button value="en">{{ $t('projects.wizard.langEn') }}</el-radio-button>
              <el-radio-button value="zh">{{ $t('projects.wizard.langZh') }}</el-radio-button>
            </el-radio-group>
            <span class="nw-cons-hint">{{ $t('projects.wizard.promptLangHint') }}</span>
          </div>
          <!-- 画风锚 UX 重构（2026-11-29 用户反馈"无法明确知道是否用图覆盖了选项"）：
               显式二选一模式，上传参考图自动切换到参考图模式并提示——状态可见、因果明确 -->
          <div class="nw-cons-row">
            <div class="nw-cons-k">{{ $t('projects.wizard.styleAnchor') }}</div>
            <el-radio-group v-model="form.styleMode" size="small">
              <el-radio-button value="preset">{{ $t('projects.wizard.modePreset') }}</el-radio-button>
              <el-radio-button value="image">{{ $t('projects.wizard.modeImage') }}</el-radio-button>
            </el-radio-group>
            <template v-if="form.styleMode === 'preset'">
              <el-select v-model="form.stylePreset" size="small" style="width:150px" @change="onPresetChange"
                         placeholder="选择预设" clearable>
                <el-option v-for="(txt, k) in STYLE_PRESETS" :key="k" :value="k" :label="PRESET_LABEL[k]" />
                <el-option value="custom" :label="$t('projects.wizard.presetCustom')" />
              </el-select>
              <el-tag v-if="form.anchorFile" size="small" type="warning" effect="plain"
                      :title="$t('projects.wizard.imageNotActiveTip')">{{ $t('projects.wizard.imageNotActive') }}</el-tag>
            </template>
            <template v-else>
              <el-upload :show-file-list="false" accept="image/png,image/jpeg,image/webp"
                         :auto-upload="false" :on-change="onAnchorPick">
                <el-button size="small" plain type="primary">{{ anchorUrl ? '换一张' : '上传参考图' }}</el-button>
              </el-upload>
              <img v-if="anchorUrl" :src="anchorUrl" class="nw-anchor-img" :class="{ active: true }" />
              <span v-else class="nw-cons-hint">{{ $t('projects.wizard.imageNotUploaded') }}</span>
            </template>
          </div>
          <el-input v-if="styleAnchorVisible" v-model="form.styleAnchor"
                    type="textarea" :rows="2" style="margin-top:4px"
                    :placeholder="form.styleMode === 'preset'
                      ? '英文画风描述（选预设自动填，可改）'
                      : '英文画风描述（可留空——AI 会先识图分析参考图，与文字一并锁定）'" />
          <div class="nw-cons-hint" style="margin-top:2px">{{ styleAnchorHint }}</div>
          </div>
        </div>

        <!-- 导入后自动预览（只读事实，无估算）：集数等 AI 分析 -->
        <div v-if="bookChars" class="nw-auto">
          <div class="nw-auto-row"><span class="nw-auto-k">{{ $t('projects.wizard.segLimit') }}</span>
            <span class="nw-auto-v">单段 {{ form.maxShotSeconds }} 秒</span></div>
          <div class="nw-auto-row"><span class="nw-auto-k">{{ $t('projects.wizard.frameSpec') }}</span>
            <span class="nw-auto-v">{{ form.aspect === '9:16' ? '竖屏' : '横屏' }} {{ form.aspect }}</span></div>
          <div class="nw-auto-row"><span class="nw-auto-k">提示词语言</span>
            <span class="nw-auto-v">{{ form.promptLang === 'en' ? '英语' : '中文' }}</span></div>
          <div class="nw-auto-row"><span class="nw-auto-k">{{ $t('projects.wizard.style') }}</span>
            <span class="nw-auto-v">{{ styleAnchorPreview }}</span></div>
          <div class="nw-auto-note">{{ $t('projects.wizard.autoNote') }}</div>
        </div>

        <el-alert v-if="wizError" type="error" :closable="false" :title="wizError" style="margin-top:12px" />
      </div>

      <template #footer>
        <el-button :disabled="creating" @click="dlg = false">{{ $t('projects.wizard.cancel') }}</el-button>
        <el-button type="primary" size="large" :loading="creating" :disabled="!form.name.trim()"
                   @click="create">{{ $t('projects.wizard.create') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Document, Search } from '@element-plus/icons-vue'
import { api, mediaUrl } from '../api'
import { projectStore as store, setCurrent, refreshList } from '../store/project'
import { useI18n } from 'vue-i18n'

const router = useRouter()
/* 项目列表 = 全局 store 单一来源（删除/新建都走 refreshList，全站下拉同步干净） */
const { t } = useI18n()
const projects = computed(() => store.list)
const dlg = ref(false)

/* P1-05（审查报告）：搜索 + 排序 + 真实封面 + 唯一主操作 */
const kw = ref('')
const sortBy = ref('updated')
const sortedProjects = computed(() => {
  let list = projects.value.filter(p => !kw.value.trim() || p.includes(kw.value.trim()))
  if (sortBy.value === 'updated') {
    list = [...list].sort((a, b) => (mtimeOf(b) || 0) - (mtimeOf(a) || 0))
  } else if (sortBy.value === 'name') {
    list = [...list].sort((a, b) => a.localeCompare(b, 'zh'))
  }   // created = store.list 原始序（后端目录序 ≈ 创建序）
  return list
})
const summary = reactive({})       // pid → summary 行 | null（不可达）
const coverOf = p => (summary[p] || {}).cover || ''
const aspectOf = p => (summary[p] || {}).aspect || '9:16'
const updatedAtOf = p => (summary[p] || {}).updated_at || ''
/* 排序键：summary.updated_at（"YYYY-MM-DD HH:MM" 字典序即时间序）；无则 0 落底 */
const mtimeOf = p => (summary[p] || {}).updated_at || ''

function nextLabel(p) {
  const s = summary[p]
  if (!s) return '打开项目'
  if (s.stages_done === '5/5') return '继续制作'
  const bad = STAGE_KEYS.find(k => s.stages?.[k] === 'error' || s.stages?.[k] === 'gate_fail')
  if (bad) return '修复失败阶段'
  const next = STAGE_KEYS.find(k => s.stages?.[k] !== 'done')
  return next ? `继续：${STAGE_TITLE[next]}` : '继续制作'
}
const STAGE_TITLE = { outline: '大纲', characters: '角色', art: '美术', script: '剧本', storyboard: '分镜' }
function onProjCmd(cmd, p) {
  if (cmd === 'guide') { setCurrent(p); router.push(`/guide/${encodeURIComponent(p)}`) }
  else if (cmd === 'arrange') router.push(`/arrange/${p}`)
  else if (cmd === 'queue') router.push(`/queue/${p}`)
  else if (cmd === 'delete') del(p)
}
function goPipeline(p) {
  setCurrent(p)
  router.push(`/pipeline/${p}`)
}

async function loadSummary() {
  try {
    const d = await api.projectsSummary()
    const rows = (d && d.projects) || []
    for (const p of projects.value) {
      const hit = rows.find(r => r.name === p)
      summary[p] = (hit && !hit.error) ? hit : null
    }
  } catch {
    for (const p of projects.value) summary[p] = null
  }
}
watch(projects, () => { loadSummary() })   // 列表变化（新建/删除/跨页返回）→ 重拉聚合
function dotCls(status) {
  return status === 'done' ? 'done'
    : (status === 'error' || status === 'gate_fail') ? 'bad'
    : ''
}
const pendingAssets = s => {
  const a = (s || {}).assets || {}
  return ((a.characters || {}).pending || 0) + ((a.scenes || {}).pending || 0)
}
const assetPending = (s, k) => (((s || {}).assets || {})[k] || {}).pending || 0
const videoDone = s => (((s || {}).assets || {}).frames || {}).videos_done || 0

// 2026-11-29 二次定案：向导收「项目名 + 小说 + 三条硬约束」（画幅/单段上限/画风锚）——
// 三约束进 LLM 全链；集数零展示零估算（后端静默按体量占位，正式分集以 AI 分析为准）；
// 质量/分辨率/清晰度不在此选（生成时按需覆盖）。
const STYLE_PRESETS = {
  anime: 'anime cel-shaded, clean lineart, vibrant flat colors, soft shading, high contrast',
  realistic: 'photorealistic, cinematic lighting, 35mm film, shallow depth of field, high detail',
  ink: 'Chinese ink wash painting style, muted palette, brush texture, minimal color',
  render3d: 'stylized 3D render, soft global illumination, subsurface scattering, clean shapes',
}
const PRESET_LABEL = { anime: '动漫赛璐璐', realistic: '写实电影感', ink: '国风水墨', render3d: '3D 渲染' }
const form = reactive({ name: '', bookText: '', aspect: '9:16', maxShotSeconds: 15,
                        promptLang: 'en',
                        styleMode: 'preset', stylePreset: '', styleAnchor: '', anchorFile: null })
const creating = ref(false)
const wizError = ref('')
const bookChars = computed(() => form.bookText.trim().length)
// 小说文件选择（用户定调：导入小说=打开文件，不是粘贴全文）
const bookFileRef = ref(null)
const bookFile = ref(null)
const anchorUrl = ref('')
function onPresetChange(k) {
  if (k && k !== 'custom') form.styleAnchor = STYLE_PRESETS[k] || ''
  if (!k) form.styleAnchor = ''
}
function onAnchorPick(file) {
  form.anchorFile = file.raw || null
  anchorUrl.value = file.raw ? URL.createObjectURL(file.raw) : ''
  // 关键交互（用户反馈）：在预设模式下传图 = 明确的覆盖意图 → 自动切换模式并告知
  if (form.styleMode !== 'image') {
    form.styleMode = 'image'
    ElMessage.info(t('projects.toasts.switchImageMode'))
  }
}
/* 模式派生：textarea 可见性 / 提示 / 预览——单一事实源，避免模板里写长三元 */
const styleAnchorVisible = computed(() => form.styleMode === 'image'
  || !!(form.stylePreset || form.styleAnchor))
const styleAnchorHint = computed(() => form.styleMode === 'preset'
  ? '预设模式：以选择的风格文案锁定全链画风' + (form.anchorFile ? '；已上传的参考图此刻不生效' : '')
  : '参考图模式：AI 先识图分析画风（比文字更准），分析结果与文字一并锁定全链')
const styleAnchorPreview = computed(() => form.styleMode === 'image'
  ? (anchorUrl.value ? 'AI 识图分析参考画风图（已覆盖预设）' : '参考图模式——待上传')
  : (form.styleAnchor ? '按预设/画风锚文本锁定' : '暂未锁定（可选预设或传参考图）'))

/* 体量估算已撤出 UI（2026-11-29）：集数完全交给大纲阶段 AI 分析，创建页零估算零展示 */

function onBookFile(ev) {
  const f = ev.target.files?.[0]
  if (!f) return
  if (!f.name.toLowerCase().endsWith('.txt')) {
    ElMessage.warning(t('projects.toasts.txtOnly'))
    return
  }
  const reader = new FileReader()
  reader.onload = () => {
    form.bookText = String(reader.result || '')
    // 保留真实 File 对象（createProjectFull 需要原始 File 走 multipart UploadFile 通道）
    bookFile.value = { name: f.name, size: f.size, file: f }
  }
  reader.readAsText(f, 'utf-8')
}

function open() { dlg.value = true }
function resetWizard() {
  wizError.value = ''
  creating.value = false
  Object.assign(form, { name: '', bookText: '', aspect: '9:16', maxShotSeconds: 15,
                        promptLang: 'en',
                        styleMode: 'preset', stylePreset: '', styleAnchor: '', anchorFile: null })
  anchorUrl.value = ''
  bookFile.value = null
  if (bookFileRef.value) bookFileRef.value.value = ''
}

const loadingExample = ref(false)
async function loadExample() {
  if (loadingExample.value) return
  loadingExample.value = true
  try {
    const r = await api.createExampleProject()
    await refreshList()
    loadSummary()
    ElMessage.success(r.existed ? t('projects.toasts.exampleExists', { name: r.name }) : t('projects.toasts.exampleLoaded', { name: r.name }))
  } catch (e) { ElMessage.error(e.message || t('projects.toasts.exampleFail')) }
  finally { loadingExample.value = false }
}

async function del(name) {
  // P2（审查报告）：删除=归档可恢复（回收站语义）；二次确认区分归档与彻底删除
  try {
    await ElMessageBox.confirm(
      t('projects.toasts.archivedConfirm', { name }),
      t('projects.toasts.archivedTitle', { name }),
      { type: 'warning', confirmButtonText: t('projects.toasts.archiveOk'), cancelButtonText: t('projects.wizard.cancel'),
        distinguishCancelAndClose: true,
        showCancelButton: true, showConfirmButton: true })
  } catch { return }
  try {
    await api.archiveProject(name)
    await refreshList()
    loadSummary()
    ElMessage.success(t('projects.toasts.archived', { name }))
  } catch (e) { ElMessage.error(e.message) }
}

/* P2 回收站抽屉：归档清单 / 恢复 / 彻底删除 */
const trashVisible = ref(false)
const trashLoading = ref(false)
const trashRows = ref([])
async function openTrash() {
  trashVisible.value = true
  trashLoading.value = true
  try { trashRows.value = (await api.archivedList()).projects || [] }
  catch (e) { notifyErrorMsg(e) }
  finally { trashLoading.value = false }
}
function notifyErrorMsg(e) { ElMessage.error(e && e.message ? e.message : String(e)) }
async function restoreRow(row) {
  try {
    await api.restoreArchived(row.dir)
    ElMessage.success(t('projects.toasts.restored', { name: row.name }))
    await refreshList(); loadSummary()
    trashRows.value = trashRows.value.filter(x => x.dir !== row.dir)
  } catch (e) { notifyErrorMsg(e) }
}
async function purgeRow(row) {
  try {
    await ElMessageBox.confirm(
      t('projects.toasts.purgeConfirm', { name: row.name, dir: row.dir }),
      t('projects.toasts.purgeTitle'), { type: 'error', confirmButtonText: t('projects.trash.purge'), cancelButtonText: t('projects.wizard.cancel') })
  } catch { return }
  try {
    await api.purgeArchived(row.dir)
    trashRows.value = trashRows.value.filter(x => x.dir !== row.dir)
    ElMessage.success(t('projects.toasts.purged'))
  } catch (e) { notifyErrorMsg(e) }
}

async function create() {
  creating.value = true
  wizError.value = ''
  try {
    // 三条硬约束随建档下发（进 LLM 全链）；集数/质量/分辨率不给——后端默认/推断
    const r = await api.createProjectFull({
      name: form.name.trim(),
      book_text: form.bookText,
      book_file: bookFile.value ? bookFile.value.file : null,
      aspect: form.aspect,
      maxShotSeconds: form.maxShotSeconds,
      promptLang: form.promptLang,
      style_anchor: form.styleAnchor,
      style_anchor_file: form.styleMode === 'image' ? form.anchorFile : null,
    })
    dlg.value = false
    ElMessage.success(t('projects.toasts.created', { name: r.name }))
    setCurrent(r.name)      // 新建即当前（localStorage 记忆，跨页一致）
    await refreshList()
    // 小白模式定案（2026-11-30）：新建项目一律进制作引导——引导页内有「切换到专业模式」入口，
    // 不再按记忆的 wb_mode 直跳流水线（新手被丢进专业页体验极差）
    router.push(`/guide/${encodeURIComponent(r.name)}`)
  } catch (e) {
    wizError.value = e.message
  } finally { creating.value = false }
}

onMounted(async () => { await refreshList(); loadSummary() })
</script>

<style scoped>
.empty-guide { margin-top: 40px; }
.empty-actions { display: flex; gap: 10px; justify-content: center; }
/* 项目卡片网格：自然高度 + 均匀间距（修复矮卡下方大空隙） */
.proj-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
             gap: 16px; align-items: start; }
.wb-proj { cursor: default; position: relative; display: flex; flex-direction: column; }
.wb-proj.is-current { border-color: rgba(34, 197, 94, 0.55); }
.wb-proj-cover { position: relative; height: 108px; border-radius: 6px; overflow: hidden; background: linear-gradient(135deg, rgba(236,72,153,.25), rgba(37,99,235,.25)); display: flex; align-items: center; justify-content: center; cursor: pointer; }
.cover-img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
.cover-aspect { position: absolute; left: 8px; bottom: 8px; z-index: 1; }
/* 当前项目「当前」徽标：盖在封面右上角 */
.wb-proj-enter { position: absolute; top: 8px; right: 8px; letter-spacing: 2px; z-index: 1; }
.wb-proj-name { font-weight: 600; margin-top: 10px; cursor: pointer; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wb-proj-updated { font-size: 11.5px; margin-top: 2px; }
.wb-proj-sub { color: var(--el-text-color-secondary); font-size: 12px; margin-top: 4px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; cursor: pointer; }
/* P1-05：唯一主操作行——继续制作 + 更多菜单 */
.wb-proj-ops { display: flex; gap: 8px; margin-top: 10px; }
.wb-proj-ops .el-button:first-child { flex: 1; }
.stage-full { color: #22C55E; }
.stage-dots { display: inline-flex; gap: 3px; align-items: center; }
.stage-dot { width: 7px; height: 7px; border-radius: 50%; background: rgba(148, 163, 184, 0.4); }
.stage-dot.done { background: #22C55E; box-shadow: 0 0 0 2px rgba(34, 197, 94, 0.18); }
.stage-dot.bad { background: #DC2626; box-shadow: 0 0 0 2px rgba(220, 38, 38, 0.18); }
/* 聚合计数 chip：待生成 / 需修改（summary 真实数据，0 时弱化） */
.agg-chip {
  font-size: 11px; padding: 1px 7px; border-radius: 999px; line-height: 1.6;
  border: 1px solid rgba(245, 158, 11, 0.45); background: rgba(245, 158, 11, 0.1); color: #FBBF24;
}
.agg-chip.warn { border-color: rgba(220, 38, 38, 0.45); background: rgba(220, 38, 38, 0.08); color: #FCA5A5; }
.agg-chip.zero { opacity: 0.45; }

/* ---- 新建项目（单页极简） ---- */
.nw-head { padding: 2px 0; }
.nw-title { font-size: 18px; font-weight: 700; }
.nw-sub { font-size: 12.5px; color: var(--el-text-color-secondary); margin-top: 4px; }
.nw-body { display: flex; flex-direction: column; gap: 14px; }
.book-pick {
  display: flex; align-items: center; gap: 14px; padding: 18px 18px;
  border: 1.5px dashed var(--el-border-color); border-radius: 10px; cursor: pointer;
  background: var(--el-fill-color-lighter); transition: border-color .15s, background .15s;
}
.book-pick:hover { border-color: var(--el-color-primary); background: var(--el-fill-color); }
.book-pick.has-book { border-style: solid; }
.book-pick-info { min-width: 0; }
.book-pick-name { font-weight: 600; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.book-pick-sub { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 3px; }
/* 新建弹窗分区（2026-11-30 美化重构：① 项目名 / ② 小说原文 / ③ 制作要求） */
.nw-sec { display: flex; flex-direction: column; gap: 10px; }
.nw-sec-k { font-size: 13px; font-weight: 600; letter-spacing: .5px; }
.nw-sec-hint { font-weight: 400; font-size: 12px; color: var(--el-text-color-placeholder); margin-left: 8px; }
/* 常驻粘贴编辑区：粘贴后不再消失，选文件内容也落进来可继续改 */
.nw-paste-box { border: 1px solid var(--el-border-color-lighter); border-radius: 10px;
                padding: 10px 12px; background: var(--el-fill-color-lighter); }
.nw-paste-label { font-size: 12.5px; color: var(--el-text-color-secondary); margin-bottom: 8px;
                  display: flex; align-items: center; gap: 8px; }
.nw-paste-count { font-size: 12px; padding: 0 8px; border-radius: 999px; line-height: 1.7;
                  border: 1px solid var(--el-color-success-light-7);
                  background: var(--el-color-success-light-9); color: var(--el-color-success); }
/* 自动规划预览：三行只读事实 + 一行说明 */
.nw-auto {
  border: 1px solid var(--el-border-color-lighter); border-radius: 10px;
  padding: 12px 16px; background: var(--el-fill-color-lighter);
}
.nw-auto-row { display: flex; align-items: baseline; gap: 12px; padding: 3px 0; }
.nw-auto-k { flex: 0 0 64px; font-size: 12.5px; color: var(--el-text-color-secondary); }
.nw-auto-v { font-size: 13.5px; font-weight: 600; }
.nw-auto-note { font-size: 12px; color: var(--el-text-color-placeholder); margin-top: 8px; padding-top: 8px;
                border-top: 1px dashed var(--el-border-color-lighter); }
/* 三条硬约束行 */
.nw-cons { border: 1px solid var(--el-border-color-lighter); border-radius: 10px; padding: 12px 16px;
           display: flex; flex-direction: column; gap: 10px; }
.nw-cons-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.nw-cons-k { flex: 0 0 64px; font-size: 12.5px; color: var(--el-text-color-secondary); }
.nw-cons-unit { font-size: 12.5px; color: var(--el-text-color-regular); }
.nw-cons-hint { font-size: 12px; color: var(--el-text-color-placeholder); flex: 1 1 100%; min-width: 0; }
.nw-anchor-img { height: 44px; border-radius: 6px; border: 1px solid var(--el-border-color); }
/* P2 回收站 */
.trash-list { display: flex; flex-direction: column; gap: 10px; }
.trash-row { display: flex; align-items: center; gap: 12px; padding: 10px 12px; border: 1px solid var(--el-border-color-lighter); border-radius: 8px; }
.trash-info { flex: 1; min-width: 0; }
.trash-ops { display: flex; gap: 8px; }
</style>
