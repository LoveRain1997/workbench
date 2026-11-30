<template>
  <div class="mew-wrap">
    <!-- @ 引用富文本（2026-11-29 Director 双层，全站公共组件）：
         · 默认可视化：提示词里已有的资产名（池内已出图）自动渲染为 @ 引用块（虚线样式，
           底稿文本不变——复制/保存/提交永远是原文）；
         · 显式引用：输入 @ 触发菜单插入的引用块（实线 + @ 角标），@ 随文本保存，
           生成时服务端剥 @ 解析为参考图（@ 永不发给模型）。 -->
    <div ref="ceRef" class="mention-editor" contenteditable="true" spellcheck="false"
         :data-placeholder="placeholder || ''"
         :style="{ minHeight: (minHeight || 158) + 'px' }"
         @input="onInput" @keydown="onKeydown" @keyup="onKeyup" @click="onClick"></div>
    <!-- @ 引用菜单：缩略图 + 名称过滤 + 键盘导航 -->
    <div v-if="menu.open" class="mention-menu" :style="{ top: menu.top + 'px', left: menu.left + 'px' }">
      <div class="mention-title">引用资产图（↑↓ 选择 · Enter 插入 · Esc 关闭）</div>
      <div v-for="(it, i) in menu.items" :key="it.key" class="mention-item"
           :class="{ active: i === menu.active }"
           @mousedown.prevent="insertMention(it)"
           @mousemove="menu.active = i">
        <img class="mention-thumb" :src="mediaUrl(pid, it.file)" loading="lazy" :alt="it.label">
        <span class="mention-kind">{{ KIND_LABEL[it.kind] || it.kind }}</span>
        <span class="mention-label">{{ it.label }}<span v-if="it.id && it.id !== it.label" class="mention-id">{{ it.id }}</span></span>
      </div>
      <div v-if="!menu.items.length" class="mention-empty">没有匹配的资产图（本项目角色/场景/道具需已出图）</div>
    </div>
  </div>
</template>

<script setup>
/* 双向同步：CE 显示层 ↔ v-model 纯文本。外部预填（预填/恢复/翻译回填）走
 * watch 回渲染 chip；CE 输入走 serialize 回写 modelValue（_ceSelf 防回环）。
 * 可视化 chip（裸资产名）不改动底稿：serialize 还原为原名，复制即原文；
 * 显式 @ 引用（菜单插入）serialize 为 '@名称'——进入 refs 解析链路。 */
import { ref, reactive, watch, nextTick } from 'vue'
import { mediaUrl } from '../../api'

const props = defineProps({
  modelValue: { type: String, default: '' },
  pid: { type: String, default: '' },
  pool: { type: Array, default: () => [] },       // [{kind,label,file,key}] 有图资产
  placeholder: { type: String, default: '' },
  minHeight: { type: Number, default: 158 },
})
const emit = defineEmits(['update:modelValue'])

const KIND_LABEL = { character: '角色', scene: '场景', prop: '道具', frame: '关键帧' }
const ceRef = ref(null)
let _ceSelf = false
const menu = reactive({ open: false, items: [], active: 0, top: 0, left: 0 })

watch(() => props.modelValue, () => {
  if (_ceSelf) return
  nextTick(() => { if (ceRef.value) ceRender(props.modelValue) })
}, { immediate: true })

function _chipEl(it, real, token) {
  const span = document.createElement('span')
  span.className = 'm-chip' + (real ? '' : ' is-auto')
  span.setAttribute('contenteditable', 'false')
  // dataset.name 存**文本里的实际 token**（资产 name 或 id，如 S01）——
  // serialize 按它还原，保证「复制/保存/提交 = 原文」（id 标注不改写底稿）
  span.dataset.name = token || it.label
  if (real) span.dataset.at = '1'
  const at = document.createElement('span')
  at.className = 'm-chip-at'
  at.textContent = '@'
  span.appendChild(at)
  const img = document.createElement('img')
  img.src = props.pid ? mediaUrl(props.pid, it.file) : ''
  img.alt = it.label
  span.appendChild(img)
  const name = document.createElement('span')
  name.className = 'm-chip-name'
  name.textContent = it.label
  span.appendChild(name)
  return span
}

const _esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const _isWord = (c) => /[A-Za-z0-9_]/.test(c)

/** modelValue → CE DOM：
 *  ① 显式 @引用（@名称/@id 命中池）→ 实线 chip（@ 角标）；
 *  ② 裸资产名/**裸资产 id**（终稿声明块用 id——如 "scene S01"，用户 2026-11-29 报修）
 *     → 每处空闲出现都渲染为 @+超小图可视化 chip（虚线），底稿不变、复制即原文；
 *  ③ 池外 @名称 / 其他文本 → 原样（诚实）。 */
function ceRender(text) {
  const el = ceRef.value
  if (!el) return
  el.textContent = ''
  const s = String(text || '')
  const pool = props.pool || []
  // token → 资产：name 与 id 双通道（同一资产两个 token 都指向它；长 token 优先防误包）
  const names = new Map()
  for (const x of pool) {
    if (x.label) names.set(x.label, x)
    if (x.id && x.id !== x.label && !names.has(x.id)) names.set(x.id, x)
  }
  const spans = []                                 // {start, end, it, real, token}
  const taken = new Set()
  if (pool.length && s) {
    for (const m of s.matchAll(/@([^\s@<]+)/g)) {
      const it = names.get(m[1])
      if (!it) continue
      for (let i = m.index; i < m.index + m[0].length; i++) taken.add(i)
      spans.push({ start: m.index, end: m.index + m[0].length, it, real: true, token: m[1] })
    }
    // 裸资产名/id：长 token 优先，每处空闲出现都标（ASCII token 要求词边界防误包）
    const sorted = [...names.keys()].sort((a, b) => b.length - a.length)
    for (const token of sorted) {
      const asciiEdge = _isWord(token[0]) || _isWord(token[token.length - 1])
      let idx = 0
      while ((idx = s.indexOf(token, idx)) !== -1) {
        const end = idx + token.length
        let free = true
        for (let i = idx; i < end; i++) if (taken.has(i)) { free = false; break }
        if (free && asciiEdge) {
          if (idx > 0 && _isWord(s[idx - 1])) free = false
          if (free && end < s.length && _isWord(s[end])) free = false
        }
        if (free) {
          for (let i = idx; i < end; i++) taken.add(i)
          spans.push({ start: idx, end, it: names.get(token), real: false, token })
        }
        idx = end
      }
    }
    spans.sort((a, b) => a.start - b.start)
  }
  let last = 0
  for (const sp of spans) {
    if (sp.start > last) el.appendChild(document.createTextNode(s.slice(last, sp.start)))
    el.appendChild(_chipEl(sp.it, sp.real, sp.token))
    last = sp.end
  }
  if (last < s.length) el.appendChild(document.createTextNode(s.slice(last)))
  if (!el.childNodes.length) el.appendChild(document.createTextNode(''))
}

/** CE DOM → 纯文本：可视化 chip → 原名；显式 chip → '@名称'；<br>/<div>/<p> → \n。
 *  即：serialize 恒等于「用户心里的原文」——复制/保存/提交都是原文。 */
function ceSerialize() {
  const el = ceRef.value
  if (!el) return ''
  let out = ''
  const walk = (node) => {
    if (node.nodeType === Node.TEXT_NODE) { out += node.nodeValue || ''; return }
    if (node.nodeType !== Node.ELEMENT_NODE) return
    if (node.classList && node.classList.contains('m-chip')) {
      out += (node.dataset.at ? '@' : '') + (node.dataset.name || '')
      return
    }
    if (node.tagName === 'BR') { out += '\n'; return }
    const block = node.tagName === 'DIV' || node.tagName === 'P'
    if (block && out && !out.endsWith('\n')) out += '\n'
    node.childNodes.forEach(walk)
  }
  el.childNodes.forEach(walk)
  return out
}

function _caret() {
  const sel = window.getSelection()
  if (!sel || !sel.rangeCount) return null
  const r = sel.getRangeAt(0)
  if (!r.collapsed) return null
  const node = r.startContainer
  if (!node || node.nodeType !== Node.TEXT_NODE || !ceRef.value || !ceRef.value.contains(node)) return null
  return { sel, r, node, offset: r.startOffset, before: String(node.nodeValue || '').slice(0, r.startOffset) }
}

function openMenu() {
  const c = _caret()
  const m = c && c.before.match(/@([^\s@<]*)$/)
  if (!m) { menu.open = false; return }
  const ql = m[1].toLowerCase()
  const all = props.pool || []
  const items = ql ? all.filter(x => x.label.toLowerCase().includes(ql)
    || (x.id && x.id.toLowerCase().includes(ql)) || x.key.toLowerCase().includes(ql)) : all
  menu.open = true
  menu.items = items.slice(0, 24)
  menu.active = 0
  menu.top = ceRef.value.offsetHeight - 2
  menu.left = 8
  try {
    const wrap = ceRef.value.parentElement
    const rect = c.r.getBoundingClientRect()
    const wrect = wrap.getBoundingClientRect()
    menu.top = Math.max(0, rect.bottom - wrect.top + 4)
    menu.left = Math.max(0, rect.left - wrect.left)
  } catch { /* 兜底：编辑器底部 */ }
}

function onInput() {
  const text = ceSerialize()
  if (text !== props.modelValue) {
    _ceSelf = true
    emit('update:modelValue', text)
    nextTick(() => { _ceSelf = false })
  }
  openMenu()
}
function onKeyup(e) {
  if (menu.open && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) return
  if (e.key === '@') openMenu()
}
function onClick() { openMenu() }
function onKeydown(e) {
  if (!menu.open) return
  if (e.key === 'ArrowDown') { e.preventDefault(); if (menu.items.length) menu.active = (menu.active + 1) % menu.items.length }
  else if (e.key === 'ArrowUp') { e.preventDefault(); if (menu.items.length) menu.active = (menu.active - 1 + menu.items.length) % menu.items.length }
  else if (e.key === 'Enter' && menu.items.length) { e.preventDefault(); insertMention(menu.items[menu.active]) }
  else if (e.key === 'Escape') { menu.open = false }
}

/** 菜单选中 → 光标处 @query 替换为显式引用 chip（事实源经 onInput 回写 '@名称'）。 */
function insertMention(it) {
  const el = ceRef.value
  if (!el) { menu.open = false; return }
  const c = _caret()
  const m = c && c.before.match(/@([^\s@<]*)$/)
  if (!c || !m) { menu.open = false; return }
  const start = c.offset - m[0].length
  const value = String(c.node.nodeValue || '')
  c.node.nodeValue = value.slice(0, start) + value.slice(c.offset)
  const chip = _chipEl(it, true)
  const r = document.createRange()
  r.setStart(c.node, start)
  r.collapse(true)
  r.insertNode(chip)
  r.setStartAfter(chip)
  r.collapse(true)
  c.sel.removeAllRanges()
  c.sel.addRange(r)
  menu.open = false
  onInput()
}
</script>

<style>
/* 注意：不能用 scoped——chip/menu 内层元素由 document.createElement 动态创建，
   没有 data-v 属性，scoped 选择器匹配不到（曾致 chip 样式全失效、原图撑满编辑器）。
   类名全站唯一（mew- / mention-editor / m-chip），全局样式安全。 */
.mew-wrap { position: relative; }
.mention-editor {
  padding: 5px 11px; border: 1px solid var(--el-border-color); border-radius: 6px;
  background: var(--el-fill-color-blank); color: var(--el-text-color-regular);
  font-size: 13px; line-height: 1.65; font-family: inherit;
  white-space: pre-wrap; word-break: break-word; outline: none; cursor: text;
  overflow: auto; transition: border-color 0.2s, box-shadow 0.2s;
}
.mention-editor:hover { border-color: var(--el-border-color-hover); }
.mention-editor:focus { border-color: var(--el-color-primary); box-shadow: 0 0 0 1px var(--el-color-primary-light-7) inset; }
.mention-editor:empty::before {
  content: attr(data-placeholder); color: var(--el-text-color-placeholder);
  pointer-events: none; white-space: pre-wrap;
}
/* 引用 chip：@ + 超小图紧凑样式；实线=显式 @ 引用（随文本保存），
   虚线=可视化标注（底稿不变，复制即原文） */
.mention-editor .m-chip {
  display: inline-flex; align-items: center; gap: 3px; vertical-align: middle;
  margin: 0 1px; padding: 0 5px 0 3px; border-radius: 999px;
  background: var(--el-fill-color-light); border: 1px solid var(--el-border-color);
  font-size: 11px; color: var(--el-text-color-primary); user-select: none;
  cursor: default; line-height: 15px; height: 18px;
}
.mention-editor .m-chip.is-auto {
  border-style: dashed; background: transparent;
  color: var(--el-text-color-secondary);
}
.mention-editor .m-chip img {
  width: 14px; height: 14px; border-radius: 50%; object-fit: cover; flex-shrink: 0;
  background: var(--el-fill-color); pointer-events: none;
}
.mention-editor .m-chip .m-chip-at {
  font-weight: 700; font-size: 10px; color: var(--el-color-primary);
  pointer-events: none; line-height: 1;
}
.mention-editor .m-chip .m-chip-name {
  max-width: 120px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  pointer-events: none;
}
.mention-menu {
  position: absolute; z-index: 50; min-width: 220px; max-width: 320px;
  background: var(--el-bg-color-overlay); border: 1px solid var(--el-border-color-light);
  border-radius: 8px; box-shadow: var(--el-box-shadow-light); padding: 4px 0;
}
.mention-title { padding: 5px 10px 3px; font-size: 10px; color: var(--el-text-color-secondary); user-select: none; }
.mention-item { display: flex; align-items: center; gap: 8px; padding: 5px 10px; cursor: pointer; font-size: 12px; color: var(--el-text-color-regular); }
.mention-item:hover, .mention-item.active { background: var(--el-fill-color-light); color: var(--el-text-color-primary); }
.mention-thumb { width: 32px; height: 32px; object-fit: cover; border-radius: 4px; flex-shrink: 0; background: var(--el-fill-color); border: 1px solid var(--el-border-color-lighter); }
.mention-kind { font-size: 10px; color: var(--el-text-color-secondary); border: 1px solid var(--el-border-color-lighter); border-radius: 4px; padding: 0 4px; flex-shrink: 0; }
.mention-label { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mention-id { margin-left: 5px; font-weight: 400; font-size: 10px; color: var(--el-text-color-secondary); }
.mention-empty { padding: 10px 12px; font-size: 11px; color: var(--el-text-color-secondary); text-align: center; }
</style>
