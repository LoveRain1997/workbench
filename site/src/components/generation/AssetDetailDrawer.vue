<template>
  <!-- 资产详情 Drawer（Rev.3.0 Sprint 3 交付 2 / 资料手动维护增强）：资料卡瘦身后的「长文本 / 可追溯」承载层。
       七区块：① 基础信息 ② 设定与字段补全（白名单可编辑 · assetPatch，结构键不动）
       ③ 图片（手动上传归一版本链 + 视觉反推提示词草稿）
       ④ Prompt 全文（可看可改 + 保存为默认·二次确认 assetSetPrompt）
       ⑤ 历史版本（缩略图/seed/ts + 设为当前 assetSetFile + 单版本反推）
       ⑥ 下游引用（rerun 红 / review 黄 / info 灰 分级展示，镜号跳编排库）
       ⑦ 导演三态 + 生成新版本。
       dependents 在 Drawer 打开时懒加载（走 Library 注入的共享缓存，卡片徽标同步）。 -->
  <el-drawer v-model="visible" size="55%" :title="title" class="ad-drawer" destroy-on-close>
    <div class="ad-body" v-if="ctx">
      <!-- ===================== ① 基础信息 ===================== -->
      <section class="ad-block" data-block="base">
        <div class="ad-btitle">① 基础信息</div>
        <div class="ad-name-row">
          <span class="ad-name">{{ ctx.asset.name || ctx.asset.id }}</span>
          <span class="ad-id mono">{{ ctx.asset.id || ctx.asset.name }}</span>
          <el-tag size="small" :type="kindTag.type" :effect="kindTag.effect">{{ kindTag.label }}</el-tag>
          <el-tag v-if="extraTag" size="small" :type="extraTag.type" :effect="extraTag.effect">{{ extraTag.label }}</el-tag>
        </div>
        <div class="ad-chips" v-if="infoTags.length">
          <el-tag v-for="t in infoTags" :key="t" size="small" type="info" effect="plain">{{ t }}</el-tag>
        </div>
        <p class="ad-oneliner" v-if="oneLiner">{{ oneLiner }}</p>
        <div class="ad-chips" v-if="castChips.length">
          <span class="ad-k">出场角色</span>
          <el-tag v-for="c in castChips" :key="c" size="small" effect="plain">{{ c }}</el-tag>
        </div>
      </section>

      <!-- ===================== ② 设定与字段补全（白名单可编辑） ===================== -->
      <section class="ad-block" data-block="setting">
        <div class="ad-btitle">
          ② 设定与字段补全
          <el-tag v-if="fieldSpecs.length" size="small" effect="plain" type="info">只改白名单字段</el-tag>
          <span class="ad-flex-gap"></span>
          <el-button v-if="fieldSpecs.length" size="small" text :disabled="demo || !fieldDirty"
                     @click="syncFieldDraft">撤销修改</el-button>
          <el-button v-if="fieldSpecs.length" size="small" type="primary" plain :loading="fieldSaving"
                     :disabled="demo || !fieldDirty" @click="saveFields">保存补全</el-button>
        </div>
        <template v-if="ctx.type === 'grid'">
          <div class="ad-field-grid">
            <div class="ad-field is-wide">
              <label class="ad-field-label">分段剧情（每行一个镜头，可直接改）</label>
              <el-input v-model="gridText" type="textarea" :rows="12" :disabled="demo"
                        placeholder="每行对应分镜里的一个镜头，改完点「保存补全」写回分镜" />
            </div>
          </div>
          <div class="ad-honest">
            这里改的就是分镜的镜头剧情，保存后直接写回 storyboard.json；流水线只是辅助开发，导演台是主战场。
            <span v-if="fieldDirty" class="ad-dirty">有未保存修改</span>
          </div>
        </template>
        <template v-else>
          <div class="ad-field-grid">
            <div v-for="s in fieldSpecs" :key="s.k" class="ad-field" :class="{ 'is-wide': !!s.area }">
              <label class="ad-field-label">{{ s.label }}
                <span v-if="s.list" class="ad-dim">（逗号分隔）</span>
              </label>
              <el-input v-if="s.area" v-model="fieldDraft[s.k]" type="textarea" :rows="s.area"
                        :disabled="demo" :placeholder="s.ph || ''" />
              <el-input v-else v-model="fieldDraft[s.k]" :disabled="demo" :placeholder="s.ph || ''" />
            </div>
          </div>
          <div class="ad-honest">
            保存走 assetPatch：只合并上述白名单字段（角色 persona.* 自动归位），
            image / history / anchors / usage 等结构键完全不碰——手动补全不会破坏契约结构。
            <span v-if="fieldDirty" class="ad-dirty">有未保存修改</span>
          </div>
        </template>
        <div v-if="demo" class="ad-honest">演示数据（后端未启动）——字段补全已禁用。</div>
      </section>

      <!-- ===================== ③ 图片（手动上传归一 + 视觉反推） ===================== -->
      <section class="ad-block" data-block="image">
        <div class="ad-btitle">
          ③ 图片
          <el-tag v-if="currentFile" size="small" effect="plain" type="success">已挂图</el-tag>
          <span class="ad-dim">手动上传与自动出图同一版本链归一：落 images/&lt;类型&gt;/ + history 追加 + 当前 file 指向最新</span>
        </div>
        <div class="ad-img-row">
          <div class="ad-img-prev">
            <el-image v-if="currentFile && !imgErr" :src="imgUrl" fit="cover" class="ad-thumb-img"
                      :preview-src-list="[imgUrl]" preview-teleported hide-on-click-modal
                      @error="imgErr = true" />
            <div v-else class="ad-img-ph">{{ imgErr ? '图片加载失败' : '还没有图片' }}</div>
          </div>
          <div class="ad-img-side">
            <div class="ad-k">当前文件</div>
            <div class="mono ad-img-file">{{ currentFile ? shortFile(currentFile) : '—' }}</div>
            <div class="ad-act-row" style="margin-top:10px">
              <el-upload :show-file-list="false" :http-request="onUpload" :before-upload="beforeUpload"
                         accept="image/png,image/jpeg,image/webp,image/gif" :disabled="demo || uploading">
                <el-button size="small" type="primary" plain :loading="uploading" :disabled="demo">
                  {{ currentFile ? '上传替换' : '手动上传图片' }}
                </el-button>
              </el-upload>
              <el-button size="small" type="success" plain :loading="reversing === CURRENT"
                         :disabled="demo || !currentFile" @click="reverseFrom('')">
                视觉反推提示词
              </el-button>
            </div>
            <div class="ad-honest" style="margin-top:8px">
              「视觉反推」调用设置页勾选「多模态」的 LLM 档案看图生成提示词草稿（当前档案优先）；
              结果只回填到 ④ 编辑区，核对或手改后点「保存为默认」才写契约——也可以完全不反推、直接手填。
            </div>
            <div v-if="uploading" class="ad-dim" style="margin-top:6px">正在上传并归一历史版本…</div>
          </div>
        </div>
      </section>

      <!-- ===================== ④ Prompt 全文（可看可改 + 保存为默认） ===================== -->
      <section class="ad-block" data-block="prompt">
        <div class="ad-btitle">
          ④ Prompt 全文
          <el-button size="small" text @click="copyPrompt" :disabled="!promptEdit.positive">复制</el-button>
          <el-button size="small" text type="primary" :loading="trans.loading" @click="toggleTranslate">译</el-button>
          <el-button size="small" text @click="resetPromptEdit"
                     :disabled="demo || promptUnchanged" title="丢弃编辑，恢复为契约原文">恢复契约值</el-button>
          <el-button size="small" type="warning" plain :disabled="demo || !canSavePrompt || promptUnchanged"
                     @click="saveAsDefault">保存为默认</el-button>
          <span class="ad-dim">可手动填写，也可用 ③ 视觉反推生成草稿——「保存为默认」写回契约（二次确认）</span>
        </div>
        <!-- 译文视图（2026-11-29 单一语言规则）：只读查看层——不写回契约、不进生成链路 -->
        <template v-if="trans.on">
          <div class="ad-k">译文（{{ trans.lang === 'zh' ? '中文' : 'English' }} · 只读查看）</div>
          <p class="ad-pre">{{ trans.text }}</p>
          <el-button size="small" text @click="trans.on = false">← 返回原文编辑</el-button>
        </template>
        <template v-else>
        <template v-if="ctx.type === 'grid'">
          <div class="ad-k">refs 参考清单
            <span class="ad-dim">出图时由服务端按有图资产自动注入（场景 → 人物 → 道具），与提示词 Picture 声明对位</span>
          </div>
          <!-- 2026-11-30 用户定案：refs 渲染为带缩略图 chip——一眼看清本段宫格引用了哪些图 -->
          <div class="ad-refs" v-if="gridRefChips.length">
            <span v-for="r in gridRefChips" :key="r.key" class="ref-chip" :class="{ miss: !r.file }"
                  :title="r.file ? (r.kindLabel + '参考图 · ' + r.label) : '该引用当前没有设定图（出图前先生成）'">
              <img v-if="r.file" :src="mediaUrl(store.pid, r.file)" loading="lazy" :alt="r.label">
              <span v-else class="ref-chip-ph">无图</span>
              <span class="ref-chip-kind">{{ r.kindLabel }}</span>
              <span class="ref-chip-name">{{ r.label }}</span>
            </span>
          </div>
          <div class="ad-k" style="margin-top:8px">出图提示词全文
            <span class="ad-dim">全局模板 + 本段剧情/panel 计划程序拼装——资产名自动渲染为带图 @ 引用块（虚线，底稿不变、复制即原文）</span>
          </div>
          <MentionEditor v-model="promptEdit.positive" :pid="store.pid" :pool="gridPool" :min-height="300"
                         placeholder="本段还没有可拼装的出图提示词（分镜剧情为空）" />
        </template>
        <template v-else>
          <div class="ad-k">positive</div>
          <el-input v-model="promptEdit.positive" type="textarea" :rows="7" :disabled="demo"
                    placeholder="契约正向提示词" />
          <div class="ad-k" style="margin-top:10px">negative</div>
          <el-input v-model="promptEdit.negative" type="textarea" :rows="4" :disabled="demo"
                    placeholder="契约负向提示词" />
        </template>
        </template>
        <div v-if="demo" class="ad-honest">当前是内置演示数据（后端未启动）——保存为默认需要后端，已禁用。</div>
      </section>

      <!-- ===================== ⑤ 历史版本 ===================== -->
      <section class="ad-block" data-block="history">
        <div class="ad-btitle">⑤ 历史版本
          <el-tag size="small" effect="plain" type="info">共 {{ versionTotal }} 版 · 当前第 {{ versionNo }} 版</el-tag>
          <span class="ad-dim">生成 N 张 = N 条版本链；手动上传同样入链；「设为当前」= assetSetFile 写回契约 file</span>
        </div>
        <div v-if="!historyRows.length" class="ad-empty">
          还没有历史版本——点「生成新版本」打开生成台，或在上方 ③ 手动上传图片，版本（文件/seed/时间）都会留在这里。
        </div>
        <div v-else class="ad-hist-list">
          <div v-for="(e, i) in historyRows" :key="e.file + i" class="ad-hist-row"
               :class="{ 'is-cur': e.file === currentFile }">
            <img v-if="!thumbErr[e.file]" class="ad-hist-thumb" :src="thumbUrl(e.file)" loading="lazy"
                 @error="thumbErr[e.file] = true" :alt="'版本 ' + e.no" />
            <span v-else class="ad-hist-thumb ad-thumb-ph">加载失败</span>
            <span class="ad-hist-meta">
              <span class="mono" :title="e.file">{{ e.short }}</span>
              <span class="ad-dim">{{ e.base ? '基础版本（无链记录）' : `seed ${e.seed ?? '—'} · ${e.ts || '—'}` }}</span>
            </span>
            <el-button size="small" text type="primary" :loading="reversing === e.file" :disabled="demo"
                       title="用这一版图片做视觉反推，结果回填到 ④ 编辑区"
                       @click="reverseFrom(e.file)">反推</el-button>
            <span v-if="e.file === currentFile" class="ad-cur-tag">当前</span>
            <el-button v-else size="small" type="primary" plain :loading="restoring === e.file"
                       :disabled="demo" @click="setCurrent(e)">设为当前</el-button>
            <el-button size="small" text type="danger" :loading="deleting === e.file" :disabled="demo"
                       :title="e.file === currentFile
                         ? '删除当前版本：删后指针回落到历史最新一条，删空则该资产回「未生成」态'
                         : '删除该版本：摘出历史链并删除磁盘文件'"
                       @click="deleteVersion(e)">删</el-button>
          </div>
        </div>
      </section>

      <!-- ===================== ⑥ 下游引用（分级展示） ===================== -->
      <section class="ad-block" data-block="deps">
        <div class="ad-btitle">⑥ 被哪些镜头用到
          <el-tag v-if="deps && deps.rerun" size="small" type="danger" effect="dark">{{ deps.rerun }} 项已过期</el-tag>
          <el-tag v-if="deps && deps.review" size="small" type="warning" effect="dark">{{ deps.review }} 项待复核</el-tag>
          <el-tag v-if="deps && deps.info" size="small" type="info" effect="plain">{{ deps.info }} 项仅提示</el-tag>
        </div>
        <div v-if="depsLoading" class="ad-empty">正在读取引用关系…</div>
        <div v-else-if="depsError" class="ad-empty">读取失败：{{ depsError }}</div>
        <div v-else-if="ctx.type === 'grid'" class="ad-empty">
          分镜宫格没有下游段引用；如需查上游引用关系请看分镜卡的出场角色/场景。
        </div>
        <div v-else-if="!deps || !deps.total" class="ad-empty">
          暂无下游镜头引用该资产。
        </div>
        <template v-else>
          <div class="ad-dep-list">
            <div v-for="(d, i) in deps.items" :key="d.shotId + i" class="ad-dep-row" :class="'sev-' + d.severity"
                 :title="d.reason">
              <!-- info 行不放状态标签（2026-11-29 用户定案：没生成就是普通引用，不做状态噪音） -->
              <el-tag v-if="d.severity !== 'info'" size="small" :type="sevTag(d.severity).type" effect="dark">
                {{ sevTag(d.severity).label }}
              </el-tag>
              <a class="ad-shot mono" href="javascript:void 0" :title="'跳编排库查看 ' + d.shotId"
                 @click="goArrange(d)">{{ d.shotId }}</a>
              <span class="ad-dep-ep">第 {{ d.ep }} 集</span>
              <span class="ad-dep-via">{{ d.via && d.via !== 'segment' ? d.via : '' }}</span>
              <el-tag v-if="d.video" size="small" type="success" effect="plain">已成片</el-tag>
            </div>
          </div>
          <div class="ad-dim" style="margin-top:6px">修改后不自动重跑；悬停行可看原因。</div>
        </template>
      </section>

      <!-- ===================== ⑦ 生成新版本 ===================== -->
      <section class="ad-block ad-actions" data-block="actions">
        <div class="ad-btitle">⑦ 生成</div>
        <div class="ad-act-row">
          <el-button size="small" type="primary" :disabled="!canGenerate" @click="emitGenerate"
                     :title="genBtnTitle">生成新版本</el-button>
        </div>
        <div class="ad-dim" style="margin-top:6px">
          重生成会出新版本（旧版本全部保留在「历史版本」，当前显示切换为最新一张）。
        </div>
      </section>
    </div>
  </el-drawer>
</template>

<script setup>
/* 资产详情 Drawer：由 Library.vue 打开（open(cfg)），cfg = { type, asset, depsStore, loadDeps, anchor }。
 * - asset 是 store.library 里的响应式对象（生成/设为当前/上传后视图自动同步）；
 * - depsStore 是 Library 的 dependents 共享缓存（卡片徽标与 Drawer 详情同源）；
 * - loadDeps(type, asset) 打开时懒加载 dependents（有缓存秒回）。
 * 后端契约：assetPatch（白名单字段补全）/ assetUploadImage（手动上传归一版本链）/
 * assetReverse（多模态 LLM 视觉反推，只回填编辑区）/ assetSetPrompt（保存为默认）/
 * assetSetFile（设为当前）/ assetDependents（分级 dependents）。
 * 结构保护：补全只走白名单（image/history/anchors/usage 等结构键后端拒绝改写）；
 * 反推结果不直接写盘，必须经用户确认后「保存为默认」。演示数据禁一切写操作。 */
import { ref, reactive, computed, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, req, mediaUrl, notifyError } from '../../api'
import { projectStore as store, library, refreshLibraryQuiet, restoreAssetVersion } from '../../store/project'
import MentionEditor from './MentionEditor.vue'

const emit = defineEmits(['generate', 'changed'])

const router = useRouter()
const visible = ref(false)
const ctx = ref(null)                // { type, asset, depsStore, loadDeps }
const restoring = ref('')
const promptEdit = reactive({ positive: '', negative: '' })
const thumbErr = reactive({})        // 历史版本缩略图加载失败标记（file → true）
let promptResetTimer = null

const demo = computed(() => library.demo)
const TYPE_LABEL = { character: '角色', scene: '场景', prop: '道具', grid: '分镜宫格' }

function open(cfg) {
  ctx.value = cfg
  visible.value = true
  restoring.value = ''
  imgErr.value = false
  uploading.value = false
  reversing.value = ''
  for (const k of Object.keys(thumbErr)) delete thumbErr[k]
  resetPromptEdit()
  syncFieldDraft()
  // dependents 懒加载（有缓存就显示，无缓存拉一次——卡片徽标共享同一份缓存）
  if (typeof cfg.loadDeps === 'function' && cfg.type !== 'grid') cfg.loadDeps(cfg.type, cfg.asset)
  // 指令单/历史/引用 入口带 anchor：滚动到对应区块
  if (cfg.anchor) {
    clearTimeout(promptResetTimer)
    promptResetTimer = setTimeout(() => {
      const el = document.querySelector(`.ad-drawer [data-block="${cfg.anchor}"]`)
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }, 320)
  }
}
function close() { visible.value = false }
defineExpose({ open, close })

const title = computed(() => {
  const c = ctx.value
  if (!c) return '资产详情'
  return `资产详情 · ${TYPE_LABEL[c.type] || c.type} ${c.asset.name || c.asset.id}`
})

/* ---------- ① 基础信息 ---------- */
const kindTag = computed(() => {
  const t = ctx.value ? ctx.value.type : ''
  return t === 'character' ? { label: '角色', type: 'primary', effect: 'plain' }
    : t === 'scene' ? { label: '场景', type: 'primary', effect: 'plain' }
    : t === 'prop' ? { label: '道具', type: 'info', effect: 'plain' }
    : { label: '分镜首帧', type: 'warning', effect: 'plain' }
})
const extraTag = computed(() => {
  const c = ctx.value
  if (!c) return null
  const a = c.asset
  if (c.type === 'character') {
    const v = a.importance
    return v === 'protagonist' ? { label: '主角', type: 'danger' }
      : v === 'supporting' ? { label: '配角', type: 'warning' }
      : v === 'minor' ? { label: '客串', type: 'info' } : null
  }
  if (c.type === 'scene' && a.primary) return { label: '主场景', type: 'primary' }
  if (c.type === 'prop' && a.scale) return { label: a.scale, type: 'info' }
  if (c.type === 'grid') return { label: `第 ${a.ep} 集`, type: 'info' }
  return null
})
const infoTags = computed(() => {
  const c = ctx.value
  if (!c) return []
  const a = c.asset
  if (c.type === 'character') {
    return [...(a.aliases || []), ...((a.persona && a.persona.personality) || [])].slice(0, 12)
  }
  if (c.type === 'scene') return [`出场集数 ${((a.usage || {}).episodes || []).length}`]
  if (c.type === 'prop') return ((a.relatedScenes || []).slice(0, 8))
  return [(a.sceneId ? '场景 ' + a.sceneId : '未挂场景')]
})
const oneLiner = computed(() => {
  const c = ctx.value
  if (!c) return ''
  const a = c.asset
  return c.type === 'character' ? (a.oneLiner || '') : (a.summary || '')
})
const castChips = computed(() => {
  const c = ctx.value
  if (!c || c.type !== 'grid') return []
  return (c.asset.characters || []).map(cid => charName(cid))
})
function charName(cid) {
  const hit = library.characters.find(x => x.id === cid || x.name === cid)
  return hit ? hit.name : cid
}

/* ---------- 宫格 @ 引用（2026-11-30 用户定案：提示词编辑器富文本化） ----------
 * gridPool = 本段宫格实际引用的有图资产（场景 → 人物 → 道具，与服务端注入顺序一致）
 * ——传入 MentionEditor 后，提示词里出现的资产名自动渲染为带缩略图 @ 引用块，
 * 不改底稿（serialize 还原原名，复制/保存即原文）。
 * gridRefChips = refs 清单（后端 _ref_names，"场景/S01" 前缀格式）→ 带图 chip 渲染，
 * 没图的引用诚实标「无图」。 */
const GRID_KIND_LABEL = { character: '角色', scene: '场景', prop: '道具' }
function _findAsset(kind, key) {
  const list = kind === 'scene' ? library.scenes
    : kind === 'character' ? library.characters : library.props
  return (list || []).find(x => x.id === key || x.name === key) || null
}
function _imgOf(hit) { return (hit && hit.image && hit.image.file) || '' }
const gridPool = computed(() => {
  const c = ctx.value
  if (!c || c.type !== 'grid') return []
  const a = c.asset
  const out = []
  const push = (kind, hit) => {
    if (!hit) return
    const file = _imgOf(hit)
    if (!file) return
    out.push({ kind, label: hit.name || hit.id, id: hit.id || '', file,
               key: kind + ':' + (hit.id || hit.name) })
  }
  if (a.sceneId) push('scene', _findAsset('scene', a.sceneId))
  for (const cid of (a.characters || [])) push('character', _findAsset('character', cid))
  for (const prid of (a.props || [])) push('prop', _findAsset('prop', prid))
  return out
})
const gridRefChips = computed(() => {
  const c = ctx.value
  if (!c || c.type !== 'grid') return []
  const out = []
  for (const raw of (c.asset.refs || [])) {
    const s = String(raw)
    const isScene = s.startsWith('场景/')
    // 后端场景引用名双层前缀："场景/scene S01"（seg_ref_plan 产物）——
    // 剥掉外层"场景/"后还要剥内层"scene "才能按 id（S01）/名匹配到场景资产
    let key = (isScene ? s.slice(3) : s).replace(/^scene\s+/i, '').trim()
    const kind = isScene ? 'scene'
      : _findAsset('character', key) ? 'character'
      : _findAsset('prop', key) ? 'prop' : (isScene ? 'scene' : 'character')
    const hit = _findAsset(kind, key)
    out.push({ key: s,
               label: (hit && (hit.name || hit.id)) || key,
               kindLabel: GRID_KIND_LABEL[kind] || kind,
               file: _imgOf(hit) })
  }
  return out
})

/* ---------- ② 设定与字段补全（白名单 · assetPatch） ---------- */
/* 与后端 _PATCH_FIELDS 一一对应：结构键（image/history/anchors/usage）不在其中，改不动也不会被破坏。
   角色的 persona.* 由后端自动归位到 persona 子对象，前端按扁平 key 编辑即可。 */
const PERSONA_KEYS = ['gender', 'ageRange', 'identity', 'appearance',
                      'personality', 'temperament', 'motivation', 'arc']
const FIELD_SPECS = {
  character: [
    { k: 'oneLiner', label: '一句话', ph: '一句话概括该角色' },
    { k: 'aliases', label: '别名', list: true, ph: '如 小美，阿美' },
    { k: 'gender', label: '性别' },
    { k: 'ageRange', label: '年龄段' },
    { k: 'identity', label: '身份' },
    { k: 'appearance', label: '外貌原文', area: 5 },
    { k: 'personality', label: '性格', list: true, ph: '如 倔强，心软' },
    { k: 'temperament', label: '气质' },
    { k: 'motivation', label: '动机' },
    { k: 'arc', label: '成长弧', area: 3 },
  ],
  scene: [
    { k: 'name', label: '名称' },
    { k: 'summary', label: '场景描述', area: 4 },
  ],
  prop: [
    { k: 'name', label: '名称' },
    { k: 'summary', label: '道具描述', area: 4 },
    { k: 'scale', label: '体量', ph: '如 小型 / 中型 / 大型' },
  ],
}
const fieldDraft = reactive({})
const fieldSaving = ref(false)
const gridText = ref('')                 // 宫格分段剧情（每行一个镜头，段级 cutTexts）
const fieldSpecs = computed(() => {
  const c = ctx.value
  return c ? (FIELD_SPECS[c.type] || []) : []
})
const settingText = computed(() => {
  const c = ctx.value
  if (!c) return ''
  const a = c.asset
  if (c.type === 'grid') return (a.cutTexts || []).join('\n')
  return ''
})
function rawField(a, k) {
  return PERSONA_KEYS.includes(k) ? ((a.persona || {})[k]) : a[k]
}
function _draftText(v, isList) {
  if (isList) return Array.isArray(v) ? v.join('，') : (v || '')
  return v == null ? '' : String(v)
}
function syncFieldDraft() {
  for (const k of Object.keys(fieldDraft)) delete fieldDraft[k]
  const c = ctx.value
  if (!c) return
  if (c.type === 'grid') { gridText.value = settingText.value; return }
  for (const s of fieldSpecs.value) {
    fieldDraft[s.k] = _draftText(rawField(c.asset, s.k), !!s.list)
  }
}
const fieldDirty = computed(() => {
  const c = ctx.value
  if (!c) return false
  if (c.type === 'grid') return gridText.value !== settingText.value
  return fieldSpecs.value.some(s =>
    String(fieldDraft[s.k] ?? '') !== String(_draftText(rawField(c.asset, s.k), !!s.list)))
})
function _splitList(txt) {
  return String(txt || '').split(/[,，、]/).map(x => x.trim()).filter(Boolean)
}
async function saveFields() {
  const c = ctx.value
  if (!c || demo.value || !fieldDirty.value) return
  const fields = {}
  if (c.type === 'grid') {
    fields.cutTexts = gridText.value.split('\n')
  } else {
    for (const s of fieldSpecs.value) {
      fields[s.k] = s.list ? _splitList(fieldDraft[s.k]) : String(fieldDraft[s.k] ?? '').trim()
    }
  }
  fieldSaving.value = true
  try {
    await api.assetPatch(store.pid, c.type, c.asset.id || c.asset.name, fields)
    await refreshLibraryQuiet(store.pid)
    reResolveAsset()
    syncFieldDraft()
    _emitChanged()
    ElMessage.success('字段补全已写回契约（结构键未改动）')
  } catch (e) { notifyError(e, '保存补全失败') } finally { fieldSaving.value = false }
}

/* ---------- ③ 图片（手动上传归一 + 视觉反推） ---------- */
const CURRENT = '__current__'
const uploading = ref(false)
const reversing = ref('')
const deleting = ref('')
const imgErr = ref(false)
const currentFile = computed(() => {
  const c = ctx.value
  if (!c) return ''
  const a = c.asset
  return c.type === 'grid' ? (a.file || '') : ((a.image && a.image.file) || '')
})
const imgUrl = computed(() => (currentFile.value ? mediaUrl(store.pid, currentFile.value) : ''))
const MAX_UPLOAD = 20 * 1024 * 1024
const IMG_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif']
function beforeUpload(file) {
  if (!IMG_TYPES.includes(file.type)) {
    ElMessage.warning('只支持 PNG / JPG / WEBP / GIF')
    return false
  }
  if (file.size > MAX_UPLOAD) {
    ElMessage.warning('图片超过 20MB——请先压缩再上传')
    return false
  }
  return true
}
async function onUpload(opt) {
  const c = ctx.value
  if (!c || demo.value) return
  uploading.value = true
  try {
    const r = await api.assetUploadImage(store.pid, c.type, c.asset.id || c.asset.name, opt.file)
    await refreshLibraryQuiet(store.pid)
    reResolveAsset()
    imgErr.value = false
    resetPromptEdit()
    syncFieldDraft()
    _emitChanged()
    ElMessage.success(`已上传并归入版本链：${shortFile(r.file)}`)
  } catch (e) { notifyError(e, '上传图片失败') } finally { uploading.value = false }
}
async function reverseFrom(file) {
  const c = ctx.value
  if (!c || demo.value) return
  const key = file || CURRENT
  if (reversing.value) return
  reversing.value = key
  try {
    const r = await api.assetReverse(store.pid, c.type, c.asset.id || c.asset.name, file || '')
    promptEdit.positive = r.prompt || ''
    promptEdit.negative = r.negativePrompt || ''
    ElMessage.success(`已用「${r.provider}」反推——结果在 ④ Prompt 区，核对后点「保存为默认」才写契约`)
    await nextTick()
    document.querySelector('.ad-drawer [data-block="prompt"]')
      ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (e) { notifyError(e, '视觉反推失败（LLM 需在设置页勾选多模态）') } finally { reversing.value = '' }
}

/* ---------- ④ Prompt 全文（可看可改 + 保存为默认） ---------- */
const posPrompt = computed(() => ((ctx.value && ctx.value.asset.image) || {}).prompt || '')
const negPrompt = computed(() => ((ctx.value && ctx.value.asset.image) || {}).negativePrompt || '')

/* 复制 + 译（2026-11-29 单一语言规则）：译文=只读查看层，不写回契约、不进生成链路 */
const trans = reactive({ on: false, loading: false, text: '', lang: 'en', src: '' })

function copyPrompt() {
  const t = String(promptEdit.positive || '')
  if (!t) return
  navigator.clipboard.writeText(t)
    .then(() => ElMessage.success('提示词已复制到剪贴板'))
    .catch(() => {
      const ta = document.createElement('textarea')
      ta.value = t; document.body.appendChild(ta); ta.select()
      document.execCommand('copy'); ta.remove()
      ElMessage.success('提示词已复制到剪贴板')
    })
}

async function toggleTranslate() {
  if (trans.loading) return
  const text = String(promptEdit.positive || '').trim()
  if (!text) { ElMessage.warning('还没有提示词可翻译'); return }
  if (trans.on) { trans.on = false; return }                // 切回原文
  if (trans.src === text && trans.text) { trans.on = true; return }   // 缓存命中
  trans.loading = true
  try {
    const r = await req('/api/llm/translate', { method: 'POST', body: JSON.stringify({ text }) })
    trans.text = r.text || ''
    trans.lang = r.lang || 'en'
    trans.src = text
    trans.on = true
  } catch (e) {
    notifyError(e, '翻译失败（需在设置页激活 LLM 档案）')
  } finally { trans.loading = false }
}
const framePrompt = computed(() => (ctx.value && ctx.value.asset.prompt) || '')
const promptUnchanged = computed(() => {
  const c = ctx.value
  if (!c) return true
  // 宫格提示词也可编辑（2026-11-30）：流水线只是辅助开发，导演台是主战场
  if (c.type === 'grid') return (promptEdit.positive || '') === (framePrompt.value || '')
  return (promptEdit.positive || '') === (posPrompt.value || '')
    && (promptEdit.negative || '') === (negPrompt.value || '')
})
const canSavePrompt = computed(() => !!String(promptEdit.positive || '').trim())
function resetPromptEdit() {
  const c = ctx.value
  if (!c) return
  if (c.type === 'grid') promptEdit.positive = framePrompt.value || ''
  else {
    promptEdit.positive = posPrompt.value || ''
    promptEdit.negative = negPrompt.value || ''
  }
}
async function saveAsDefault() {
  const c = ctx.value
  if (!c || demo.value) return
  const aid = c.asset.id || c.asset.name
  const isGrid = c.type === 'grid'
  const pos = String(promptEdit.positive || '').trim()
  if (!pos) { ElMessage.warning('正向提示词不能为空（后端 CONFIG 校验）'); return }
  if (isGrid) { ElMessage.warning('宫格提示词由全局模板组装——到导演台「提示词与规则微调」改模板'); return }
  const scope = `把当前正向/负向提示词写回 ${TYPE_LABEL[c.type]} ${aid} 的契约条目（assetSetPrompt），此后生成默认使用。`
  try {
    await ElMessageBox.confirm(
      scope + '\n\n这是「保存为默认」的二次确认——写回后所有后续生成都会取用（历史版本不受影响）。继续？',
      '保存为默认 · 二次确认', { confirmButtonText: '保存为默认', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  try {
    await api.assetSetPrompt(store.pid, c.type, aid, pos, String(promptEdit.negative || '').trim())
    ElMessage.success(`已保存为 ${TYPE_LABEL[c.type]} ${aid} 的契约默认提示词`)
    // 契约变了 → 静默重拉全站资料；数组被替换，重新锚定本 Drawer 的 asset 引用
    await refreshLibraryQuiet(store.pid)
    reResolveAsset()
    resetPromptEdit()
    _emitChanged()
  } catch (e) { notifyError(e, '保存为默认失败') }
}
/* 通知 Library：结构/文件变化 → 引用缓存失效并重算当前资产（emit 由 Library 统一处理） */
function _emitChanged() {
  const c = ctx.value
  if (c) emit('changed', { type: c.type, asset: c.asset })
}
function reResolveAsset() {
  const c = ctx.value
  if (!c) return
  const key = { character: 'characters', scene: 'scenes', prop: 'props', grid: 'grids' }[c.type]
  const id = c.asset.id || c.asset.name
  const hit = (library[key] || []).find(x => (x.id || x.name) === id)
  if (hit) ctx.value = { ...c, asset: hit }
}

/* ---------- ⑤ 历史版本 ---------- */
const historyRows = computed(() => {
  const c = ctx.value
  if (!c) return []
  const hist = Array.isArray(c.asset.history) ? c.asset.history : []
  const rows = hist.slice().reverse().map((e, i) => ({   // 新 → 旧
    ...e, no: hist.length - i, short: shortFile(e.file),
  }))
  // 当前图即使不在链里也合成一条版本行（单图无链/基础版本）——否则唯一一张图没有删除入口
  const cur = currentFile.value
  if (cur && !rows.some(r => r.file === cur)) {
    rows.unshift({ file: cur, seed: null, ts: '', base: true, no: rows.length + 1,
                   short: shortFile(cur) })
  }
  return rows
})
const versionTotal = computed(() => {
  const c = ctx.value
  if (!c) return 0
  const hist = Array.isArray(c.asset.history) ? c.asset.history : []
  return Math.max(hist.length, currentFile.value ? 1 : 0)
})
const versionNo = computed(() => {
  const c = ctx.value
  if (!c) return 0
  const hist = Array.isArray(c.asset.history) ? c.asset.history : []
  const cur = currentFile.value
  for (let i = 0; i < hist.length; i++) if (hist[i].file === cur) return i + 1
  return cur ? versionTotal.value : 0
})
const thumbUrl = f => mediaUrl(store.pid, f)
async function setCurrent(e) {
  const c = ctx.value
  if (!c || !e.file || demo.value) return
  const aid = c.asset.id || c.asset.name
  if (restoring.value) return
  restoring.value = e.file
  try {
    await api.assetSetFile(store.pid, c.type, aid, e.file)
    restoreAssetVersion(c.type, aid, e)
    imgErr.value = false
    ElMessage.success(`已设为当前：${shortFile(e.file)}（第 ${e.no} 版）`)
  } catch (err) {
    notifyError(err, '设为当前失败')
  } finally {
    restoring.value = ''
  }
}

/* 删除版本（2026-11-30 定案：当前版本也可删）：摘链 + 删磁盘文件；
 * 删当前版本 → 指针回落到历史最新一条，删空则资产回「未生成」态 */
async function deleteVersion(e) {
  const c = ctx.value
  if (!c || !e.file || demo.value) return
  const aid = c.asset.id || c.asset.name
  const isCur = e.file === currentFile.value
  try {
    await ElMessageBox.confirm(
      `删除版本 ${shortFile(e.file)}（seed ${e.seed ?? '—'}）？
文件将从磁盘删除，不可恢复。${isCur
        ? (historyRows.value.length > 1
          ? '这是当前使用的版本——删除后自动切到历史里最新的一条。'
          : '这是当前唯一的一张图——删除后该资产回到「未生成」态（提示词保留，随时可重新生成）。')
        : `历史链剩余 ${historyRows.value.length - 1} 条。`}`,
      '删除版本', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
  } catch { return }
  deleting.value = e.file
  try {
    await api.assetHistoryDelete(store.pid, c.type, aid, e.file)
    ElMessage.success(`已删除：${shortFile(e.file)}`)
    await refreshLibraryQuiet(store.pid)      // 版本链/引用分级全站同步
  } catch (err) {
    notifyError(err, '删除失败')
  } finally { deleting.value = '' }
}

/* ---------- ⑥ 下游引用（分级展示） ---------- */
const depsEntry = computed(() => {
  const c = ctx.value
  if (!c || !c.depsStore) return null
  return c.depsStore.map[c.type + ':' + (c.asset.id || c.asset.name)] || null
})
const depsLoading = computed(() => {
  const c = ctx.value
  if (!c || !c.depsStore) return false
  return !!c.depsStore.loading[c.type + ':' + (c.asset.id || c.asset.name)]
})
const depsError = computed(() => (depsEntry.value && depsEntry.value.error) || '')
const deps = computed(() => {
  const d = depsEntry.value
  return d && d.loaded ? d : null
})
function sevTag(sev) {
  return sev === 'rerun' ? { type: 'danger', label: '已过期' }
    : sev === 'review' ? { type: 'warning', label: '待复核' }
    : { type: 'info', label: '仅提示' }
}
function goArrange(d) {
  // 镜号跳编排库（分镜导演台）：带 ep 参数（编排库按集组织）
  close()
  router.push({ path: '/arrange/' + store.pid, query: d.ep != null ? { ep: String(d.ep) } : {} })
}

/* ---------- ⑦ 导演三态 + 生成新版本 ---------- */
const canGenerate = computed(() => {
  const c = ctx.value
  if (!c || demo.value) return false
  const a = c.asset
  return !!(c.type === 'grid' ? true : a.image && a.image.prompt)
})
const genBtnTitle = computed(() => {
  const c = ctx.value
  if (!c) return ''
  if (c.type === 'prop') return '道具出图通道未就绪（imgqueue 暂支持 角色/场景/分镜）'
  if (!canGenerate.value) return '这张卡还没有提示词——先在流水线生成契约，或在上方 Prompt 区补写后「保存为默认」'
  return '打开统一生成台：prompt 编辑 / 数量 / 预览校验后确认（确认前不调用模型）'
})
function emitGenerate() {
  const c = ctx.value
  if (!c) return
  close()
  emit('generate', { type: c.type, asset: c.asset })
}

function shortFile(f) {
  return String(f || '').replace(/\\/g, '/').split('/').pop()
}
</script>

<style scoped>
.ad-body { display: flex; flex-direction: column; gap: 14px; padding-bottom: 20px; }
.ad-block {
  border: 1px solid var(--el-border-color-light); border-radius: 10px;
  background: var(--el-fill-color-lighter); padding: 12px 14px;
}
.ad-btitle {
  font-size: 13px; font-weight: 700; color: var(--el-text-color-regular);
  margin-bottom: 9px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
}
.ad-dim { font-size: 11.5px; font-weight: 400; color: var(--el-text-color-placeholder); }
.ad-k { font-size: 11px; letter-spacing: 1px; color: var(--el-text-color-placeholder); margin-bottom: 4px; }
.ad-refs { margin: 4px 0 2px; display: flex; flex-wrap: wrap; align-items: center; }
/* refs 带图 chip（2026-11-30）：一眼看清宫格引用了哪些设定图 */
.ref-chip {
  display: inline-flex; align-items: center; gap: 5px; margin: 0 6px 6px 0;
  padding: 2px 8px 2px 3px; border-radius: 999px; font-size: 11.5px;
  border: 1px solid var(--el-border-color); background: var(--el-bg-color-overlay);
  color: var(--el-text-color-primary); line-height: 18px; height: 24px;
  user-select: none; vertical-align: middle;
}
.ref-chip img {
  width: 18px; height: 18px; border-radius: 50%; object-fit: cover; flex-shrink: 0;
  background: var(--el-fill-color);
}
.ref-chip .ref-chip-ph {
  width: 18px; height: 18px; border-radius: 50%; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 8.5px; color: var(--el-color-danger);
  border: 1px dashed var(--el-color-danger); background: rgba(220, 38, 38, 0.06);
}
.ref-chip .ref-chip-kind {
  font-size: 9.5px; color: var(--el-text-color-secondary);
  border: 1px solid var(--el-border-color-lighter); border-radius: 3px; padding: 0 3px;
}
.ref-chip .ref-chip-name { font-weight: 600; max-width: 130px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ref-chip.miss { border-style: dashed; color: var(--el-text-color-secondary); }
.ad-name-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.ad-name { font-size: 16px; font-weight: 700; color: var(--el-text-color-primary); }
.ad-id {
  font-size: 11px; color: var(--el-color-primary-light-3);
  border: 1px solid rgba(236, 72, 153, 0.35); border-radius: 4px; padding: 1px 6px;
  background: rgba(236, 72, 153, 0.08);
}
.ad-chips { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; margin-bottom: 6px; }
.ad-oneliner { margin: 0; font-size: 12.5px; line-height: 1.6; color: var(--el-text-color-secondary); }
.ad-pre {
  margin: 0 0 6px; font-size: 12px; line-height: 1.7; color: var(--el-text-color-regular);
  white-space: pre-wrap; word-break: break-all;
  background: rgba(255, 255, 255, 0.03); border: 1px solid var(--el-border-color-lighter);
  border-radius: 7px; padding: 8px 10px; max-height: 260px; overflow: auto;
}
.ad-honest {
  font-size: 11.5px; line-height: 1.65; color: var(--el-text-color-secondary);
  padding: 7px 9px; border-radius: 7px; margin-top: 6px;
  background: rgba(148, 163, 184, 0.08); border: 1px dashed var(--el-border-color);
}
.ad-empty { font-size: 12px; line-height: 1.7; color: var(--el-text-color-secondary); padding: 4px 2px; }

/* ② 设定与字段补全 */
.ad-field-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 12px; }
.ad-field.is-wide { grid-column: 1 / -1; }
.ad-field-label {
  display: block; font-size: 11px; letter-spacing: 0.5px; margin-bottom: 4px;
  color: var(--el-text-color-placeholder);
}
.ad-dirty { margin-left: 8px; color: #F59E0B; font-weight: 600; }

/* ③ 图片 */
.ad-img-row { display: flex; gap: 14px; align-items: flex-start; }
.ad-img-prev {
  flex: 0 0 132px; width: 132px; height: 174px; border-radius: 9px; overflow: hidden;
  border: 1px solid var(--el-border-color); background: #0D1526;
  display: flex; align-items: center; justify-content: center;
}
.ad-img-prev img, .ad-img-prev .thumb-img { width: 100%; height: 100%; object-fit: cover; display: block; }
.ad-img-prev .thumb-img :deep(img) { width: 100%; height: 100%; object-fit: cover; cursor: zoom-in; }
.ad-img-ph { font-size: 11.5px; color: var(--el-text-color-placeholder); text-align: center; padding: 0 8px; }
.ad-img-side { flex: 1; min-width: 0; }
.ad-img-file {
  font-size: 12px; color: var(--el-text-color-primary);
  word-break: break-all; line-height: 1.5;
}

/* ④ 历史版本 */
.ad-hist-list { display: flex; flex-direction: column; gap: 7px; max-height: 300px; overflow: auto; }
.ad-hist-row {
  display: flex; align-items: center; gap: 10px; padding: 6px 9px; border-radius: 8px;
  border: 1px solid var(--el-border-color-lighter); background: var(--el-bg-color-overlay);
}
.ad-hist-row.is-cur { border-color: rgba(34, 197, 94, 0.5); background: rgba(34, 197, 94, 0.06); }
.ad-hist-thumb {
  width: 44px; height: 58px; object-fit: cover; border-radius: 6px; background: #0D1526;
  border: 1px solid var(--el-border-color-lighter); flex: 0 0 44px;
}
.ad-thumb-ph {
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 10px; color: var(--el-text-color-placeholder);
}
.ad-hist-meta { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; font-size: 11.5px; }
.ad-hist-meta .mono { color: var(--el-text-color-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ad-cur-tag {
  flex: 0 0 auto; font-size: 10.5px; color: #22C55E; border: 1px solid rgba(34, 197, 94, 0.5);
  border-radius: 4px; padding: 0 6px; line-height: 1.7; background: rgba(34, 197, 94, 0.1);
}

/* ⑤ 下游引用（severity 分级着色：rerun 红 / review 黄 / info 灰） */
.ad-dep-list { display: flex; flex-direction: column; gap: 6px; max-height: 320px; overflow: auto; }
.ad-dep-row {
  display: flex; align-items: center; gap: 9px; padding: 7px 10px; border-radius: 8px;
  font-size: 12px; flex-wrap: wrap;
  border: 1px solid var(--el-border-color-lighter); background: var(--el-bg-color-overlay);
}
.ad-dep-row.sev-rerun { border-color: rgba(220, 38, 38, 0.55); background: rgba(220, 38, 38, 0.08); }
.ad-dep-row.sev-review { border-color: rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.07); }
.ad-dep-row.sev-info { border-color: var(--el-border-color-lighter); background: var(--el-fill-color-light); opacity: 0.92; }
.ad-shot { color: var(--el-color-primary); font-weight: 600; text-decoration: none; }
.ad-shot:hover { text-decoration: underline; }
.ad-dep-ep { color: var(--el-text-color-regular); }
.ad-dep-via { color: var(--el-text-color-placeholder); font-size: 11px; }
.ad-dep-reason { flex: 1 1 100%; font-size: 11.5px; line-height: 1.55; color: var(--el-text-color-secondary); }

/* ⑥ 动作区 */
.ad-act-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.ad-flex-gap { flex: 1; }
.mono { font-family: var(--wb-font-heading); }
</style>
