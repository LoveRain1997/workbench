<template>
  <!-- 批量生成台（方案 §4.6）：「全部生成 / 补齐缺失」的统一确认台。
       核心纪律与统一生成台一致：打开台零模型调用；每对象数量是数值输入；
       已导演确认资产默认勾掉并标注；确认 = 串行逐张 runImgQueue（沿用页面串行锁）。 -->
  <el-drawer v-model="visible" size="74%" :title="title" class="bw-drawer" :close-on-click-modal="false"
             destroy-on-close>
    <div class="bw-body" v-if="rows">
      <!-- 任务摘要（§2.5：对象数 ≠ 输出数——输出 = Σ每项数量） -->
      <div class="bw-summary">
        <el-tag size="small" effect="plain">选中对象 <b>{{ checkedRows.length }}</b> / {{ rows.length }}</el-tag>
        <el-tag size="small" type="success" effect="plain">预计输出 <b>{{ totalTasks }}</b> 张（Σ 每项数量）</el-tag>
        <el-tag v-if="skippedNoPrompt" size="small" type="danger" effect="plain">跳过（缺提示词/通道未就绪）{{ skippedNoPrompt }}</el-tag>
        <span class="bw-mp">
          <span class="f-label" style="margin:0">分辨率</span>
          <el-select v-model="mp" size="small" style="width:200px">
            <el-option value="" :label="`项目默认（${projRes.image_mp || 1} MP）`" />
            <el-option v-for="mpv in MP_OPTIONS" :key="mpv" :value="mpv"
                       :label="mpLabel(mpv, projAspect, 'image')" />
          </el-select>
        </span>
        <el-tag size="small" type="info" effect="plain">逐张串行 · GPU 绝不并发</el-tag>
        <span class="foot-gap"></span>
        <!-- 视图过滤（2026-11-28）：未补齐 / 全部——切换不改勾选，全选只作用于可见行 -->
        <span class="bw-scope">
          <el-button size="small" :type="scope === 'missing' ? 'primary' : 'default'" plain
                     @click="scope = 'missing'">未补齐 {{ missingCount }}</el-button>
          <el-button size="small" :type="scope === 'all' ? 'primary' : 'default'" plain
                     @click="scope = 'all'">全部 {{ rows.length }}</el-button>
        </span>
      </div>
      <!-- 任务算式总览 -->
      <div class="bw-formula">
        <span class="wb-heading">任务数算式</span>
        <span class="f-parts">
          <template v-if="checkedRows.length">
            <span v-for="(r, i) in checkedRows" :key="r.uid" class="f-part">{{ r.count }}<i v-if="i < checkedRows.length - 1"> +</i></span>
          </template>
          <span v-else class="f-part zero">0</span>
        </span>
        <span class="f-eq">= <b class="wb-heading">{{ totalTasks }}</b> 张</span>
        <span class="dim-note">（对象 {{ rows.length }} 个 · 已勾选 {{ checkedRows.length }} 个 · 逐张串行，GPU 绝不并发）</span>
        <span class="foot-gap"></span>
        <!-- 批量套用统一数量（§2.5）：全部可生成行的 count 一次设为 N -->
        <span class="uni-count" title="把全部可生成对象的数量一次性设为同一个 N（输出数 = Σ 每项数量）">
          <span class="dim">统一数量</span>
          <el-input-number v-model="uniCount" :min="1" :max="12" :step="1" size="small" style="width: 92px" />
          <el-button size="small" plain @click="applyUniCount">套用到全部行</el-button>
        </span>
        <el-button size="small" plain @click="checkAll(true)">
          {{ scope === 'missing' ? '全选未补齐' : '全选（全部重生成）' }}
        </el-button>
        <el-button size="small" plain @click="checkAll(false)">全不选</el-button>
      </div>

      <div class="bw-note">
        每行 = 一个生成对象：勾选框决定是否进入本次批次；数量是数值输入（每对象出 N 张，种子互不相同，全部进历史版本链）。
        <b>导演已确认的资产默认勾掉</b>（重生成会出新版本，需你主动勾选）；已出图对象行内标注，勾上=重生成（旧版本全部保留）。
        展开「Prompt 本次覆盖」可对单项临时改提示词——只随本批生效，不写回契约。
      </div>

      <!-- 任务清单（scope=missing 时只显示未补齐行） -->
      <div class="bw-list">
        <!-- 按类型分组（角色/场景/道具/关键帧）：每组独立全选/全不选——批量补齐按类心 -->
        <template v-for="g in groups" :key="g.type">
          <div class="bw-group-head">
            <span class="bw-group-title">{{ g.label }}</span>
            <span class="dim-note">已选 {{ g.checked }} / {{ g.total }}</span>
            <span class="foot-gap"></span>
            <el-button size="small" text type="primary" @click="checkGroup(g, true)">全选</el-button>
            <el-button size="small" text @click="checkGroup(g, false)">全不选</el-button>
          </div>
          <div v-for="r in g.items" :key="r.uid" class="bw-row" :class="{ off: !r.hasPrompt, on: r.checked }">
          <div class="bw-row-main">
            <input type="checkbox" class="bw-check" :disabled="!r.hasPrompt || !r.canGen" :checked="r.checked"
                   @change="r.checked = !r.checked" />
            <span class="bw-kind" :class="'k-' + r.type">{{ r.kindLabel }}</span>
            <span class="bw-id mono">{{ r.id }}</span>
            <span class="bw-name">{{ r.name }}</span>
            <el-tag v-if="!r.hasPrompt" size="small" type="danger" effect="plain">缺提示词（不可生成）</el-tag>
            <el-tag v-if="!r.canGen" size="small" type="info" effect="plain">出图通道未就绪</el-tag>
            <el-tag v-if="r.done" size="small" type="success" effect="plain">已有图（勾上=重生成，历史保留）</el-tag>
            <span class="foot-gap"></span>
            <span class="bw-count-label">数量</span>
            <el-input-number v-model="r.count" :min="1" :max="12" :step="1" size="small" style="width:110px"
                             :disabled="!r.checked" />
            <el-button size="small" text bg :type="r.expanded ? 'primary' : 'info'" @click="r.expanded = !r.expanded">
              {{ r.expanded ? '收起覆盖' : 'Prompt 本次覆盖' }}
            </el-button>
          </div>
          <div v-if="!r.expanded" class="bw-prompt-brief" :title="r.prompt">
            {{ r.prompt ? r.prompt.slice(0, 110) + (r.prompt.length > 110 ? '…' : '') : '（该对象还没有提示词——先在流水线生成契约）' }}
          </div>
          <div v-else class="bw-override">
            <div class="f-label">正向提示词 <span class="dim">留空 = 契约默认（{{ r.prompt ? '已有契约 prompt' : '契约缺 prompt' }}）</span></div>
            <el-input v-model="r.positive" type="textarea" :rows="3"
                      :placeholder="r.prompt ? r.prompt.slice(0, 80) + '…' : '契约默认'" />
            <div class="f-label">负向提示词 <span class="dim">留空 = 契约默认负向词</span></div>
            <el-input v-model="r.negative" type="textarea" :rows="2" placeholder="契约默认负向词" />
            <div class="bw-ov-params">
              <div>
                <div class="f-label">画幅 ratio</div>
                <el-select v-model="r.ratio" size="small" filterable allow-create style="width:120px">
                  <el-option v-for="x in ratioOptions(r)" :key="x" :value="x" :label="x + (x === r.ratioDefault ? '（契约）' : '')" />
                </el-select>
              </div>
              <div>
                <div class="f-label">seed <span class="dim">留空自动</span></div>
                <el-input-number v-model="r.seed" :min="0" :max="4294967295" :step="1" size="small"
                                 style="width:160px" :value-on-null="null" placeholder="自动" />
              </div>
            </div>
            <div class="dim-note">覆盖只随本批这一项下发（imgqueue 本次覆盖语义），不写回契约、不影响其他行。</div>
          </div>
        </div>
        </template>
      </div>

      <!-- 底部：确认（执行交给页面串行锁） -->
      <footer class="bw-foot">
        <span class="dim-note">确认后按清单顺序逐张串行执行（每张完成立即回填资料库）；中途可点停止，已完成张保留。</span>
        <span class="foot-gap"></span>
        <el-button :disabled="running" @click="visible = false">取消</el-button>
        <el-button type="primary" :disabled="!totalTasks" @click="confirm">
          确认生成 {{ totalTasks }} 张（串行）
        </el-button>
      </footer>
    </div>
  </el-drawer>
</template>

<script setup>
/* 批量生成台（§4.6）：任务清单（类型/ID/Prompt 摘要/数量/勾选）+ 单项 Prompt 本次覆盖。
 * 由 Library.vue 打开（buildBatchTasks(mode) 构建清单）并监听 confirm 事件——
 * 执行仍走 Library 的串行锁（genBusy + runImgQueue job 轮询），本台只做确认与清单编辑。 */
import { ref, reactive, computed } from 'vue'
import { ElMessage } from 'element-plus'
import { MP_OPTIONS, mpLabel } from '../../utils/resolution'
import { library } from '../../store/project'

const emit = defineEmits(['confirm'])

const visible = ref(false)
const running = ref(false)
const mode = ref('all')
const mp = ref('')                                    // 全局分辨率 MP（''=项目出生设定）
const projRes = computed(() => (library.project && library.project.resolution) || {})
const projAspect = computed(() => (library.project && library.project.aspect) || '9:16')
const rows = reactive([])
const RATIO_DEFAULT = { character: '16:9', scene: '16:9', prop: '1:1', grid: '16:9' }
const RATIO_ALL = ['1:1', '2:3', '3:4', '9:16', '16:9', '4:3', '3:2', '21:9']

const title = computed(() => mode.value === 'missing'
  ? '批量生成台 · 补齐缺失（默认只看未补齐，可切全部）'
  : '批量生成台 · 全部对象清单（全选 = 全部重生成）')

/* ---------- 视图过滤（2026-11-28 用户需求）：missing=只看未补齐 / all=全部。
 *  切换视图不改动勾选；全选只作用于当前视图的可见行。 ---------- */
const scope = ref('all')                       // 'missing' | 'all'
const missingCount = computed(() => rows.filter(r => !r.done).length)
const shownRows = computed(() => (scope.value === 'missing' ? rows.filter(r => !r.done) : rows))

/* 按类型分组（角色/场景/道具/关键帧，固定顺序）：每组独立全选——批量按类心 */
const GROUPS = [
  { type: 'character', label: '角色' },
  { type: 'scene', label: '场景' },
  { type: 'prop', label: '道具' },
  { type: 'grid', label: '分镜宫格' },
]
const groups = computed(() => GROUPS.map(g => {
  const items = shownRows.value.filter(r => r.type === g.type)
  return { ...g, items, total: items.length, checked: items.filter(r => r.checked).length }
}).filter(g => g.total > 0))
function checkGroup(g, on) {
  for (const r of g.items) r.checked = on && r.hasPrompt && r.canGen
}

/* 打开：Library 传入任务行（类型/ID/契约 prompt/状态标记），本台补齐交互字段 */
function open({ mode: m = 'all', tasks = [] } = {}) {
  mode.value = m
  scope.value = m === 'missing' ? 'missing' : 'all'
  rows.splice(0, rows.length, ...tasks.map((t, i) => ({
    uid: `r${i}`,
    type: t.type,
    kindLabel: t.kindLabel,
    id: t.id,
    name: t.name,
    prompt: t.prompt || '',
    promptLocal: t.promptLocal || '',                 // 中文提示词（人物/场景/道具设定原文）——清单摘要与覆盖参考
    done: !!t.done,
    hasPrompt: !!t.hasPrompt,
    canGen: t.canGen !== false,                       // prop 等未就绪通道由 Library 标 false
    checked: !!(t.checked ?? (t.hasPrompt && t.canGen !== false && (m === 'all' ? !t.done : true))),
    count: 1,
    expanded: false,
    positive: '',
    negative: '',
    ratio: t.ratioDefault || RATIO_DEFAULT[t.type] || '',
    ratioDefault: t.ratioDefault || RATIO_DEFAULT[t.type] || '',
    seed: null,
  })))
  visible.value = true
}
defineExpose({ open })

const checkedRows = computed(() => rows.filter(r => r.checked && r.hasPrompt && r.canGen))
const totalTasks = computed(() => checkedRows.value.reduce((t, r) => t + (Number(r.count) || 1), 0))
const skippedNoPrompt = computed(() => rows.filter(r => !r.hasPrompt || r.canGen === false).length)

function checkAll(on) {
  // 全选只作用于当前视图可见行（missing 视图=全部未补齐；all 视图=全部对象重生成）
  for (const r of shownRows.value) r.checked = on && r.hasPrompt && r.canGen
}

/* 批量套用统一数量：全部可生成行（含未勾选行，勾上即用）count 一次设 N */
const uniCount = ref(1)
function applyUniCount() {
  let n = 0
  for (const r of rows) {
    if (r.hasPrompt && r.canGen) { r.count = uniCount.value; n++ }
  }
  ElMessage.success(n
    ? `已把 ${n} 个可生成对象的数量统一设为 ${uniCount.value}（预计输出 ${checkedRows.value.reduce((t, r) => t + (Number(r.count) || 1), 0)} 张）`
    : '没有可生成对象（全部缺提示词或通道未就绪）')
}
function ratioOptions(r) {
  const d = r.ratioDefault
  return d && !RATIO_ALL.includes(d) ? [d, ...RATIO_ALL] : RATIO_ALL
}

function confirm() {
  if (!totalTasks.value) { ElMessage.warning('没有勾选任何可生成对象'); return }
  running.value = true
  const tasks = checkedRows.value.map(r => ({
    type: r.type, id: r.id, count: Number(r.count) || 1,
    overrides: {
      positive: (r.positive || '').trim() || null,
      negative: (r.negative || '').trim() || null,
      ratio: (r.ratio || '').trim() || null,
      seed: r.seed ?? null,
    },
  }))
  // scope='missing'（未补齐视图）→ skipDone：后端跳过已有图条目（勾选状态过期/断点续跑防呆）；
  // scope='all'（全部重生成）→ 显式重画，旧图进 history 版本链
  emit('confirm', { mode: mode.value, tasks, megapixels: mp.value === '' ? null : Number(mp.value), skipDone: scope.value === 'missing' })
  running.value = false
  visible.value = false
}
</script>

<style scoped>
.bw-body { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.bw-summary { display: flex; gap: 8px; flex-wrap: wrap; margin: 10px 0 4px; }
.bw-formula {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 9px 12px; border: 1px solid rgba(37, 99, 235, 0.35); border-radius: 9px;
  background: rgba(37, 99, 235, 0.06); font-size: 12.5px;
}
.f-parts { display: inline-flex; gap: 2px; align-items: center; max-width: 46%; overflow: hidden; flex-wrap: wrap; }
.f-part { font-size: 12px; color: var(--el-color-primary-light-3); font-family: var(--wb-font-heading); }
.f-part.zero { color: var(--el-text-color-placeholder); }
.f-eq b { color: var(--el-color-primary); }
.uni-count { display: inline-flex; align-items: center; gap: 6px; }
.uni-count .dim { font-size: 11.5px; color: var(--el-text-color-secondary); }
.foot-gap { flex: 1; }
.bw-note {
  font-size: 12px; line-height: 1.7; color: var(--el-text-color-secondary);
  padding: 8px 11px; margin-top: 9px; border-radius: 8px;
  background: var(--el-fill-color-lighter); border: 1px dashed var(--el-border-color);
}
.bw-list { flex: 1; min-height: 0; overflow: auto; margin-top: 10px; display: flex; flex-direction: column; gap: 7px; padding-right: 4px; }
.bw-group-head {
  display: flex; align-items: center; gap: 10px; margin-top: 6px;
  padding: 5px 8px; border-radius: 7px; background: var(--el-fill-color);
}
.bw-group-title { font-weight: 600; font-size: 13px; color: var(--el-text-color-primary); }
.bw-row {
  border: 1px solid var(--el-border-color-lighter); border-radius: 9px;
  background: var(--el-fill-color-lighter); padding: 8px 11px;
}
.bw-row.on { border-color: rgba(37, 99, 235, 0.5); background: rgba(37, 99, 235, 0.05); }
.bw-row.off { opacity: 0.62; }
.bw-row-main { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.bw-check { width: 15px; height: 15px; accent-color: #2563EB; cursor: pointer; flex: 0 0 auto; }
.bw-check:disabled { cursor: not-allowed; }
.bw-kind {
  flex: 0 0 auto; font-size: 10.5px; border-radius: 4px; padding: 0 6px; line-height: 1.7;
  border: 1px solid rgba(236, 72, 153, 0.4); color: var(--el-color-primary-light-3);
  background: rgba(236, 72, 153, 0.08); font-family: var(--wb-font-heading);
}
.bw-id { font-size: 12px; color: var(--el-text-color-primary); font-family: var(--wb-font-heading); }
.bw-name { font-size: 12.5px; color: var(--el-text-color-regular); max-width: 200px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.bw-count-label { font-size: 11px; color: var(--el-text-color-placeholder); }
.bw-prompt-brief {
  margin-top: 6px; font-size: 11.5px; line-height: 1.6; color: var(--el-text-color-secondary);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.bw-override {
  margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--el-border-color);
}
.f-label { font-size: 12px; color: var(--el-text-color-regular); margin: 8px 0 4px; }
.f-label .dim { margin-left: 6px; font-weight: 400; }
.dim { color: var(--el-text-color-secondary); font-size: 11.5px; }
.dim-note { color: var(--el-text-color-secondary); font-size: 11.5px; }
.bw-ov-params { display: flex; gap: 22px; margin-top: 4px; }
.bw-foot {
  flex: 0 0 auto; display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--el-border-color);
}
.mono { font-family: var(--wb-font-heading); }
</style>

<style>
/* 抽屉体在 teleport 层（非 scoped） */
.bw-drawer .el-drawer__body { padding: 14px 18px; height: 100%; box-sizing: border-box; overflow: hidden; display: flex; flex-direction: column; }
.bw-drawer .el-drawer__header { padding-bottom: 10px; border-bottom: 1px solid var(--el-border-color-light); margin-bottom: 0; }
</style>
