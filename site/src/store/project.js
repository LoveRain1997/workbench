/** 全局项目 Store（reactive 单例）：全站唯一的「当前项目」+「资料数据」来源。
 *
 * 修复三大缺陷：
 * - 选择不记忆：pid 持久化到 localStorage('wb-current-pid')，重启浏览器仍恢复；
 * - 无全局源：所有页面下拉/数据加载统一读这里，跨页切换项目全站一致；
 * - 删除残留：refreshList() 重拉列表，当前 pid 被删 → 自动切到剩余第一个，
 *   其他页面下次进入下拉/数据自然干净。
 *
 * 职责分离定稿（用户批评：编排库和资料库重叠）：
 * - library reactive = 全站唯一资料数据源（角色/场景/道具/分镜首帧），Library 和
 *   Arrange 都只读这里（computed），页面组件零直接 fetch 回填；
 * - 生成只在资料库：生成完成后 store.updateAsset 局部回填 → 两页立即反映；
 * - 任一页的导入/树执行/H3 完成后统一调 refreshLibraryQuiet → 全站同步。
 *
 * 用法：
 *   import { projectStore, library, currentName, setCurrent, refreshList, initStore,
 *            loadLibrary, refreshLibraryQuiet, updateAsset, restoreAssetVersion } from '../store/project'
 *   projectStore.pid / library.characters（页面 computed 直接读）
 *   setCurrent(pid)          // 切换项目（下拉 @change 等），写 store + localStorage
 *   refreshList()            // 重拉 GET /api/projects；当前 pid 不在列表 → 自动切 list[0]（或清空）
 *   initStore()              // 启动引导（App.vue onMounted 调一次；重复调用去重）
 *   loadLibrary(pid)         // 重拉资料（404=中性空态 / NETWORK=演示数据，规则见下）
 *   refreshLibraryQuiet(pid) // 静默重拉（不闪骨架屏，失败不打扰）——任何 mutation 后的同步入口
 *   updateAsset(type, id, { file, historyAdd })  // 生成完成后局部回填（history 全部 append）
 *   restoreAssetVersion(type, id, entry)         // 「历史版本设为当前」store 侧回填
 *
 * pid 同步规则：启动时先从 localStorage 同步播种（路由守卫立即可用），
 * initStore() 拉到列表后再校验：不在列表 → list[0]；列表空 → 清空。
 */
import { reactive, computed } from 'vue'
import { req, errorCopy } from '../api'
import { characters as sampleCharacters, scenes as sampleScenes, props as sampleProps } from '../data/samples'

const PID_KEY = 'wb-current-pid'

function readSavedPid() {
  try { return localStorage.getItem(PID_KEY) || '' } catch { return '' }
}
function writeSavedPid(pid) {
  try {
    if (pid) localStorage.setItem(PID_KEY, pid)
    else localStorage.removeItem(PID_KEY)
  } catch { /* 隐私模式等：忽略 */ }
}

/** 单例状态：pid=当前项目（=== 项目名，本项目 pid 即 name）；name=档案里的展示名；list=全部项目名 */
export const projectStore = reactive({
  // 同步播种：模块加载即恢复上次选择，路由守卫在首帧就能带 pid 重定向
  pid: readSavedPid(),
  name: '',
  list: [],
})

/** 当前项目展示名：档案名优先，退回 pid */
export const currentName = computed(() => projectStore.name || projectStore.pid || '')

/** 切换当前项目：写 store + localStorage（唯一入口，页面下拉 @change 都走这里） */
export function setCurrent(pid) {
  const next = pid || ''
  if (projectStore.pid !== next) projectStore.name = ''   // 换项目：旧档案名作废，等页面重拉
  projectStore.pid = next
  writeSavedPid(next)
}

/** 页面加载到项目档案后回填展示名（library 端点的 project.name） */
export function setCurrentName(name) {
  projectStore.name = name || ''
}

/** 重拉项目列表；当前 pid 已被删 → 自动切到剩余第一个（list 空则清空） */
export async function refreshList() {
  let list = []
  try {
    const r = await req('/api/projects')
    list = (r.projects || []).slice()
  } catch { list = [] }   // 后端不可达：列表置空（诚实降级，下拉不再显示已删残留）
  projectStore.list = list
  if (!list.includes(projectStore.pid)) setCurrent(list[0] || '')
}

let initPromise = null
/** 启动引导：GET /api/projects 填 list + 校验恢复的 pid（重复调用共享同一次请求） */
export function initStore() {
  if (initPromise) return initPromise
  initPromise = refreshList().then(() => loadLibrary(projectStore.pid))
  return initPromise
}

// ==================================================================
// 资料数据（全站唯一源）：角色 / 场景 / 道具 / 分镜首帧，Library 和 Arrange 共用。
// 生成只在资料库（/library）：生成完成 updateAsset 回填 → 两页 reactive 立即反映。
// ==================================================================

export const library = reactive({
  phase: 'loading',        // loading | ready | error
  error: null,             // errorCopy(e) 格式 {title, hint, detail, retry}
  demo: false,             // true: 后端不可达 → 内置演示数据（横幅明示，不冒充真实档案）
  emptyKind: '',           // '' | 'no-project' | 'no-contract'（中性空态细分）
  project: { pid: '', name: '' },
  characters: [],          // [{id, name, ..., image:{prompt,file}, history:[{file,seed,ts}]}]
  scenes: [],              // [{id, name, ..., image, history}]
  props: [],               // [{id, name, ..., image, history}]
  grids: [],               // [{id, ep, sceneId, seconds, action, prompt, file, panelCount, planSource, stale, characters, history}]（段级宫格）
  episodes: [],            // [{ep, synopsis, hook, suspense, sceneIds, characterIds, crowdPlan}]（outline.json，编排库选集）
  script: null,            // {params, episodes:[{ep, scenes:[{sceneId, lighting, characters, flow}]}]}（剧本模式）
  shots: [],               // [{ep, segments:[{id, sceneIndex, sceneId, cuts:[...]}]}]（分镜台本）
})

const TYPE_KEY = { character: 'characters', scene: 'scenes', prop: 'props', grid: 'grids' }

let libSeq = 0

function _applyLibrary(d, pid) {
  library.characters = (d.characters || []).map(c => ({ ...c, id: c.id || c.name }))
  library.scenes = d.scenes || []
  library.props = d.props || []
  library.grids = d.grids || []
  library.episodes = d.episodes || []
  library.script = d.script || null
  library.shots = d.shots || []
  library.project = d.project || { pid, name: pid }
  setCurrentName(library.project.name)
}

/** 加载项目资料（全站唯一入口——Library 和 Arrange 都不自己 fetch）。
 *  404 = 项目不存在/契约未就绪 → 中性空态；NETWORK = 后端不可达 → 内置演示数据 + 横幅；
 *  其余 = error 面板（永不把失败渲染成空数据）。 */
export async function loadLibrary(pid) {
  const seq = ++libSeq
  library.phase = 'loading'
  library.demo = false
  library.emptyKind = ''
  if (!pid) {   // 守卫兜底：store 无项目（含删除项目后的清空）→ 数据全清，不残留
    library.characters = []; library.scenes = []; library.props = []; library.grids = []
    library.episodes = []; library.script = null; library.shots = []
    library.project = { pid: '', name: '' }
    library.emptyKind = 'no-project'
    library.phase = 'ready'
    return
  }
  try {
    const d = await req('/api/library/' + encodeURIComponent(pid))
    if (seq !== libSeq) return
    _applyLibrary(d, pid)
    library.demo = false   // 成功加载强制清除演示标记（防止竞态时旧错误残留）
    library.emptyKind = (library.characters.length + library.scenes.length + library.props.length)
      ? '' : 'no-contract'
    library.phase = 'ready'
  } catch (e) {
    if (seq !== libSeq) return
    const status = (e && e.status) || 0
    if (status === 404) {
      // 404 = 项目不存在或档案还没生成 → 中性空态 + 下一步（去流水线），不是错误
      const msg = ((e && e.hint) || '') + ((e && e.detail) || '')
      library.characters = []; library.scenes = []; library.props = []; library.grids = []
      library.episodes = []; library.script = null; library.shots = []
      library.project = { pid, name: pid }
      setCurrentName(pid)
      library.emptyKind = msg.indexOf('项目不存在') >= 0 ? 'no-project' : 'no-contract'
      library.phase = 'ready'
    } else if (!status) {
      // 后端不可达（NETWORK）→ 内置演示数据，横幅明示 + 重试（不冒充真实档案）
      library.characters = sampleCharacters.map(c => ({ ...c }))
      library.scenes = sampleScenes.map(s => ({ ...s }))
      library.props = sampleProps.map(p => ({ ...p }))
      library.grids = []
      library.episodes = []; library.script = null; library.shots = []   // 演示样本无情节卡/剧本/分镜
      library.project = { pid, name: pid }
      setCurrentName(pid)
      library.demo = true
      library.error = errorCopy(e)
      library.phase = 'ready'
    } else {
      library.project = { pid, name: pid }
      library.error = errorCopy(e)
      library.phase = 'error'
    }
  }
}

/** 静默重拉（生成/导入/树执行/H3 完成后的全站同步入口）：不闪骨架屏、不打扰失败。
 *  任何 mutation 完成后调用 → Library 卡片与 Arrange 引用 chip 立即同步。 */
export async function refreshLibraryQuiet(pid) {
  if (!pid) return
  const seq = ++libSeq
  try {
    const d = await req('/api/library/' + encodeURIComponent(pid))
    if (seq !== libSeq || library.phase !== 'ready') return   // 全量加载进行中/失败态：让全量规则接管
    _applyLibrary(d, pid)
  } catch { /* 静默：下次进入页面或手动刷新可见 */ }
}

/** 局部更新单条资产（全站 reactive，两页立即反映）。
 *  updates.file：新图路径——character/scene/prop 写 image.file，frame 写条目根 file；
 *  updates.historyAdd：[{file, seed, ts},...] 完整版本链（后端回填后整链返回）——直接替换。
 *  id 兼容 outline id / cast 角色名（imgqueue character 按名回填）。 */
export function updateAsset(type, id, updates) {
  const key = TYPE_KEY[type]
  if (!key || !updates) return
  const item = (library[key] || []).find(x => x.id === id || x.name === id)
  if (!item) return
  const { historyAdd, ...rest } = updates
  if (Array.isArray(historyAdd) && historyAdd.length) {
    // 2026-11-30：后端 imgqueue 回填后返回的是**完整版本链**（含兜底入链的基础版本）
    // ——整链替换，单张生成（count=1 结果此前不含 history）也能立即刷新版本计数
    item.history = historyAdd
  }
  if (rest.file !== undefined && rest.file !== null && rest.file !== '') {
    if (type === 'grid') item.file = rest.file
    else item.image = { ...(item.image || {}), file: rest.file }
    delete rest.file                                 // file 已落到正确位置，不再裸赋值
  }
  Object.assign(item, rest)
}

/** 「历史版本设为当前」store 侧回填：file 指向选中历史版本（持久化由页面调 api.assetSetFile）。 */
export function restoreAssetVersion(type, id, entry) {
  if (!entry || !entry.file) return
  updateAsset(type, id, { file: entry.file })
}
