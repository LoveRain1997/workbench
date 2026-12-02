/** 后端 API 封装：site 层零业务逻辑，只发请求拿 JSON（分离硬规则）。
 *
 * 稳健层协议（backend/robust 定义，前端只渲染）：
 * - 错误：HTTP detail={code, hint, detail} —— code 分类码 / hint 人话修复指引 / detail 技术明细
 *   （fetch 抛错兜底 NETWORK；未识别 detail 兜底 code=HTTP）
 * - job：POST /api/jobs → {job_id, taskId}；GET /api/jobs/{id} →
 *   {status, done, progress:{stage,step,done,total,detail}, log[], error:{code,hint,detail}|null, result}
 */
// 局域网部署：后端主机跟随页面主机；Electron 桌面壳通过 preload 注入固定地址
// （file:// 页面 location.hostname 为空，不能拼出 http://:9100）
const BASE = (typeof window !== 'undefined' && window.__WORKBENCH_API_BASE__)
  || `http://${location.hostname || '127.0.0.1'}:9100`

async function req(path, opts = {}) {
  let r
  try {
    // FormData（图片上传）不设 Content-Type——浏览器自动带 multipart boundary
    const isForm = typeof FormData !== 'undefined' && opts.body instanceof FormData
    const headers = isForm ? {}
      : { 'Content-Type': 'application/json', ...(opts.headers || {}) }
    r = await fetch(BASE + path, { ...opts, headers })
  } catch (net) {
    throw {
      code: 'NETWORK',
      hint: '无法连接后端（' + BASE + '）：确认后端已启动（run_backend.bat）',
      detail: String((net && net.message) || net),
      message: '后端连接失败', status: 0,
    }
  }
  if (!r.ok) {
    const body = await r.json().catch(() => ({}))
    const d = body && body.detail
    if (d && typeof d === 'object') {
      throw {
        code: d.code || 'INTERNAL', hint: d.hint || '', detail: d.detail || '',
        message: (`[${d.code}] ${d.hint || d.detail || ''}`).trim(), status: r.status,
      }
    }
    const text = typeof d === 'string'
      ? d
      : (Array.isArray(d) ? d.map(x => x.msg || JSON.stringify(x)).join('; ') : `HTTP ${r.status}`)
    throw { code: 'HTTP', hint: text, detail: '', message: text, status: r.status }
  }
  return r.json()
}

/** 任意错误 → 单行人话（el-message 用）；结构化错误展示用 notifyError */
function errorText(e) {
  if (e && typeof e === 'object') return e.hint || e.message || e.detail || String(e)
  return String(e || '未知错误')
}

/** 错误分类 → 用户语言（title/hint/retry）。页面错误面板直接渲染 errorCopy(e)
 *  hint 以后端下发为准（errors.py HINTS 是权威文案），这里补 title 与重试语义。 */
const ERROR_COPY_MAP = {
  NETWORK: { title: '无法连接服务', hint: '后端没有启动或端口不可达。启动方法：双击项目根目录的 run_backend.bat（或命令行运行 python backend/api.py），然后点「重试」。', retry: true },
  RATE_LIMIT: { title: 'LLM 额度用完（429）', hint: '任务已立即停止（不重试不降级）。等到额度重置，或到「设置」页切换到其他平台档案后重跑。', retry: true },
  TRUNCATED: { title: '输出预算耗尽', hint: '到设置页调大该档案「最大输出」（思维模型建议 ≥16384），并核对「上下文」是否等于服务端实际窗口——明细里有两者对照。', retry: false },
  INPUT_LIMIT: { title: '输入超出上下文窗口', hint: '输入 token 超过服务端窗口：到设置页把档案「上下文」改成服务端实际值、并给「最大输出」留余量——明细里有两者对照。', retry: false },
  LLM_FORMAT: { title: 'LLM 返回格式异常', hint: '未返回合法 JSON（已自动重试 2 次）：重跑该阶段通常可恢复；频繁出现请换模型。', retry: true },
  GATE_FAIL: { title: '质量门未通过', hint: '按违规提示修内容后重跑该阶段（断点续跑，已过部分不重算）。', retry: true },
  VRAM: { title: '显存不足/显卡报错', hint: '降低分辨率或时长，勾选 lowvram 降档重试，或先卸载其他占用显存的模型。', retry: true },
  DEVICE: { title: 'GPU 环境不可用', hint: '当前 Torch 是 CPU 版或驱动异常，本地生图/H3 无法执行。安装 CUDA 版 torch（引擎页环境检测可确认）后再试。', retry: false },
  OOM: { title: '内存不足', hint: '缩小任务规模（更小批次/分卷）后重试。', retry: true },
  MODEL_MISSING: { title: '模型文件缺失', hint: '到「设置」页检查该档案的模型路径，或到「引擎」页确认模型仓挂载。', retry: false },
  FILE: { title: '文件还没有生成', hint: '该阶段需要的产物文件还没生成。先在流水线完成对应阶段，再回来刷新。' },
  CONFIG: { title: '配置还没完成', hint: '请先到「设置」页配置并激活 LLM / 生图档案，然后重试。' },
  HTTP: { title: '服务返回了错误', hint: '稍后重试；若持续失败，请查看后端日志 logs/wb.log。', retry: true },
}
function errorCopy(e) {
  const code = (e && e.code) || 'HTTP'
  const base = ERROR_COPY_MAP[code] || ERROR_COPY_MAP.HTTP
  return {
    code,
    title: base.title,
    hint: (e && (e.hint || e.message)) || base.hint,
    detail: (e && e.detail) || '',
    retry: base.retry !== false,
    status: (e && e.status) || 0,
  }
}

/** 统一错误渲染：el-notification 显示 code + hint，技术明细折叠 */
function notifyError(e, title = '执行失败') {
  import('vue').then(({ h }) => import('element-plus').then(({ ElNotification }) => {
    const code = (e && e.code) || 'HTTP'
    const hint = errorText(e)
    const detail = (e && e.detail) || ''
    ElNotification.error({
      title: `${title} [${code}]`,
      message: h('div', null, [
        h('p', { style: 'margin:0 0 6px;font-weight:600;line-height:1.5' }, hint),
        detail
          ? h('details', { style: 'font-size:12px;color:var(--el-text-color-secondary)' }, [
              h('summary', { style: 'cursor:pointer;user-select:none' }, '技术明细'),
              h('pre', {
                style: 'white-space:pre-wrap;margin:6px 0 0;max-height:160px;overflow:auto;font-family:monospace',
              }, detail),
            ])
          : null,
      ]),
      duration: 0, showClose: true,
    })
  }))
}

/** job 轮询直至终态（done=true），每 tick 回调最新 job；返回终态 job */
/* ---- Windows 标准通知 · 前端通道（2026-11-29 双通道去重的前端侧） ----
 * 页面在线（浏览器 / Electron exe）时由 pollJob 观察状态迁移弹 Web Notification
 * （Electron 映射原生 Toast，浏览器走系统通知）；点击跳转调度中心。
 * 后端 WinRT Toast 只在页面关闭时补位（glue.notify touch_ui 协议），不会双弹。 */
let _notifyCfg = null
let _notifyCfgAt = 0

async function notifyCfg() {
  if (_notifyCfg && Date.now() - _notifyCfgAt < 60000) return _notifyCfg
  try {
    _notifyCfg = await req('/api/settings/notify')
    _notifyCfgAt = Date.now()
  } catch { _notifyCfg = { enabled: true, on_job_done: true, on_job_error: true } }
  return _notifyCfg
}

function _notifyClickUrl(job) {
  const pid = job && (job.project || '')
  return `${location.origin}/#/queue/${encodeURIComponent(pid)}`
}

function webNotify(job, prev) {
  try {
    if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return
    if (prev && prev.status === 'running' && job.status !== 'running' && job.status !== prev.status) {
      const longEnough = true                       // 前端只对它盯过的 job 弹（onTick 消费者已选）
      if (!longEnough) return
      const project = job.project || '任务'
      let title, body
      if (job.status === 'done') { title = `✓ 生成完成 · ${project}`; body = (job.progress && job.progress.detail || '').slice(0, 100) }
      else if (job.status === 'cancelled') { title = `⏹ 任务已停止 · ${project}`; body = '已完成部分保留缓存，可断点续跑' }
      else { const e = job.error || {}; title = `✗ 生成失败 · ${project}`; body = `[${e.code || 'ERROR'}] ${e.hint || ''}`.slice(0, 120) }
      const n = new Notification(title, { body, tag: job.jobId })
      n.onclick = () => { window.focus(); location.hash = `#/queue/${encodeURIComponent(job.project || '')}` }
    }
  } catch { /* 通知永不影响主流程 */ }
}

async function pollJob(jobId, onTick, { interval = 2000 } = {}) {
  const cfg = await notifyCfg()
  let prev = null
  for (;;) {
    const job = await api.job(jobId)
    if (onTick) onTick(job)
    if (cfg && cfg.enabled && (job.status === 'done' ? cfg.on_job_done
        : job.status !== 'running' ? cfg.on_job_error : false)) {
      webNotify(job, prev)
    }
    prev = job
    if (job.done) return job
    await new Promise(res => setTimeout(res, interval))
  }
}

export { req, notifyError, pollJob, errorText, errorCopy }

/** 项目内产物文件 → 后端直读 URL（编排库卡片显示真图：images/character/xxx.png 等） */
export function mediaUrl(pid, file) {
  if (!pid || !file) return ''
  const rel = String(file).replace(/\\/g, '/').split('/').map(encodeURIComponent).join('/')
  return `${BASE}/api/media/${encodeURIComponent(pid)}/${rel}`
}

/** 视频拉流 URL（反 IDM 拦截，2026-11-29）：octet-stream + URL 伪装后缀 ".s"
 *  （不含 .mp4 结尾）——前端 fetch→blob→objectURL 播放，IDM 钩子不识别 blob 源 */
export function mediaStreamUrl(pid, file) {
  return mediaUrl(pid, file) ? `${BASE}/api/media-stream/${encodeURIComponent(pid)}/${String(file).replace(/\\/g, '/').split('/').map(encodeURIComponent).join('/')}.s` : ''
}

export const api = {
  notifySettings: () => req('/api/settings/notify'),
  // 媒体存在性探测（JSON 应答）：不走 video/mp4 响应，绕开下载软件嗅探弹窗
  mediaProbe: (pid, file) => req(`/api/media-probe/${encodeURIComponent(pid)}/${String(file).replace(/\\/g, '/').split('/').map(encodeURIComponent).join('/')}`),
  saveNotifySettings: (patch) => req('/api/settings/notify',
    { method: 'PUT', body: JSON.stringify(patch) }),
  // 模型设置：项目内 models/（ComfyUI 结构）+ 工作流模型/LoRA 配置
  modelSettings: () => req('/api/settings/models'),
  saveModelSettings: (patch) => req('/api/settings/models',
    { method: 'PUT', body: JSON.stringify(patch) }),
  // 服务模式（局域网/浏览器访问开关）
  serverMode: () => req('/api/settings/server-mode'),
  saveServerMode: (patch) => req('/api/settings/server-mode',
    { method: 'PUT', body: JSON.stringify(patch) }),
  // 生成引擎模式（内嵌双服务 / ComfyUI API 直连）
  engineMode: () => req('/api/settings/engine-mode'),
  saveEngineMode: (patch) => req('/api/settings/engine-mode',
    { method: 'PUT', body: JSON.stringify(patch) }),
  engineSelfCheck: (patch) => req('/api/settings/engine-selfcheck',
    { method: 'POST', body: JSON.stringify(patch) }),
  engineWorkflow: (kind) => req(`/api/engine/workflow/${kind}/export`),
  // 导入自定义工作流（用户改好的 API 格式图，占位符契约）
  customWorkflowStatus: (kind) => req(`/api/engine/custom-workflow/${kind}`),
  saveCustomWorkflow: (kind, workflowText) => req(`/api/engine/custom-workflow/${kind}`,
    { method: 'PUT', body: JSON.stringify({ workflow_text: workflowText }) }),
  deleteCustomWorkflow: (kind) => req(`/api/engine/custom-workflow/${kind}`, { method: 'DELETE' }),
  // ComfyUI 自动拉起（comfyapi 模式不用先手动开 CF）
  comfyLauncher: () => req('/api/engine/comfy-launcher'),
  saveComfyLauncher: (patch) => req('/api/engine/comfy-launcher',
    { method: 'PUT', body: JSON.stringify(patch || {}) }),
  comfyLauncherStart: () => req('/api/engine/comfy-launcher/start', { method: 'POST' }),
  comfyLauncherStop: () => req('/api/engine/comfy-launcher/stop', { method: 'POST' }),
  resetModelPlan: (kind, plan) => req('/api/settings/models/reset-plan',
    { method: 'POST', body: JSON.stringify({ kind, plan }) }),
  initModelDirs: (patch) => req('/api/settings/models/init-dirs',
    { method: 'POST', body: JSON.stringify(patch || {}) }),
  linkModelSource: (source) => req('/api/settings/models/link',
    { method: 'POST', body: JSON.stringify({ source }) }),
  providers: () => req('/api/llm/providers'),
  saveProvider: (p) => req('/api/llm/providers', { method: 'PUT', body: JSON.stringify(p) }),
  deleteProvider: (id) => req(`/api/llm/providers/${id}`, { method: 'DELETE' }),
  activateProvider: (id) => req(`/api/llm/providers/${id}/active`, { method: 'POST' }),
  testProvider: (id) => req(`/api/llm/providers/${id}/test`, { method: 'POST' }),
  models: (id) => req(`/api/llm/providers/${id}/models`),
  // 弹窗内草稿拉模型：key/地址填好即拉（无需保存），失败降级手输
  draftModels: (provider) =>
    req('/api/llm/providers/draft-models', { method: 'POST', body: JSON.stringify({ provider }) }),
  // ---------- 资料库手动维护：上传归一 / 视觉反推 / 字段补全 / 原始契约 JSON ----------
  assetUploadImage: (pid, kind, aid, file) => {
    const fd = new FormData()
    fd.append('file', file)
    return req(`/api/library/${encodeURIComponent(pid)}/asset/${kind}/${encodeURIComponent(aid)}/upload`,
               { method: 'POST', body: fd })
  },
  // → {prompt, negativePrompt, provider}（只回填编辑区，落盘走 assetSetPrompt）
  assetReverse: (pid, kind, aid, file = '') =>
    req(`/api/library/${encodeURIComponent(pid)}/asset/${kind}/${encodeURIComponent(aid)}/reverse`,
        { method: 'POST', body: JSON.stringify({ file }) }),
  assetPatch: (pid, kind, aid, fields) =>
    req(`/api/library/${encodeURIComponent(pid)}/asset/${kind}/${encodeURIComponent(aid)}/patch`,
        { method: 'POST', body: JSON.stringify({ fields }) }),
  // 画风蒸馏（2026-11-30 设计定案）：锚图→画风文本（文本是唯一生成通道，锚图不进 refs）
  styleAnchorDistill: (pid) =>
    req(`/api/style-anchor/distill/${encodeURIComponent(pid)}`, { method: 'POST' }),
  libraryRaw: (pid, name) =>
    req(`/api/library/${encodeURIComponent(pid)}/raw/${name}`),
  // 角色图三视图模板（2026-11-29 用户定案：角色图默认三视图，要求全文拼进提示词并显示）
  charImageTemplate: () => req('/api/char-image-template'),
  charImageTemplateSave: (text) =>
    req('/api/char-image-template', { method: 'PUT', body: JSON.stringify({ text }) }),
  libraryRawSave: (pid, name, text) =>
    req(`/api/library/${encodeURIComponent(pid)}/raw/${name}`,
        { method: 'PUT', body: JSON.stringify({ text }) }),
  presets: () => req('/api/llm/presets'),
  // 保存前校验：model 必填；probe=true 同时真实请求 /models（无静默 failover）
  validateProvider: (provider, probe = false) =>
    req('/api/llm/providers/validate',
      { method: 'POST', body: JSON.stringify({ provider, probe }) }),
  projects: () => req('/api/projects'),
  createProject: (name) => req(`/api/projects?name=${encodeURIComponent(name)}`, { method: 'POST' }),
  createExampleProject: () => req('/api/projects/example', { method: 'POST' }),
  deleteProject: (name) => req(`/api/projects/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  // P2（审查报告）：删除=归档可恢复；hard=true 彻底删除；回收站三件套
  archiveProject: (name) => req(`/api/projects/${encodeURIComponent(name)}?hard=false`, { method: 'DELETE' }),
  deleteProjectHard: (name) => req(`/api/projects/${encodeURIComponent(name)}?hard=true`, { method: 'DELETE' }),
  archivedList: () => req('/api/projects-archived'),
  restoreArchived: (dir) => req(`/api/projects-archived/${encodeURIComponent(dir)}/restore`, { method: 'POST' }),
  purgeArchived: (dir) => req(`/api/projects-archived/${encodeURIComponent(dir)}`, { method: 'DELETE' }),
  // 新建项目向导：统一 multipart 协议（后端 Form(...)+UploadFile 单一签名）。
  // 有文件附文件；粘贴文本走 book_text 字段（此前 JSON body 会被后端 422 拒掉）
  createProjectFull: async (b) => {
    const fd = new FormData()
    fd.append('name', b.name || '')
    fd.append('aspect', b.aspect || '9:16')
    fd.append('tier', b.tier || 'low')
    fd.append('max_shot_seconds', String(b.maxShotSeconds ?? 15))
    // 出生设定：目标集数 / 单集时长（后端校验 1-100 集、1|2|3|5 分钟）——权威对账依据
    if (b.episodes != null) fd.append('episodes', String(b.episodes))
    if (b.minutesPerEpisode != null) fd.append('minutes_per_episode', String(b.minutesPerEpisode))
    // 分辨率出生设定（2026-11-28）：生成时可单独覆盖
    if (b.image_mp != null) fd.append('image_mp', String(b.image_mp))
    if (b.video_aspect) fd.append('video_aspect', b.video_aspect)
    if (b.video_mp != null) fd.append('video_mp', String(b.video_mp))
    // 画风锚（#8/#9）：统一画风串 + 参考锚点图
    if (b.style_anchor) fd.append('style_anchor', b.style_anchor)
    if (b.style_anchor_file) fd.append('style_anchor_file', b.style_anchor_file)
    if (b.book_file) fd.append('book_file', b.book_file)
    else fd.append('book_text', b.book_text || '')
    let r
    try {
      r = await fetch(`${BASE}/api/projects/full`, { method: 'POST', body: fd })
    } catch (net) {
      throw { code: 'NETWORK', hint: '无法连接后端（' + BASE + '）：确认后端已启动（run_backend.bat）', detail: String(net), message: '后端连接失败', status: 0 }
    }
    if (!r.ok) {
      const body = await r.json().catch(() => ({}))
      const d = body && body.detail
      throw {
        code: (d && d.code) || 'HTTP', hint: (d && d.hint) || `HTTP ${r.status}`,
        detail: (d && d.detail) || '', message: (d && (d.hint || d.detail)) || `HTTP ${r.status}`,
        status: r.status,
      }
    }
    return r.json()
  },
  // 长任务 job：启动 → 轮询进度/日志流/错误
  startJob: (b) => req('/api/jobs', { method: 'POST', body: JSON.stringify(b) }),
  job: (id) => req(`/api/jobs/${id}`),
  jobCancel: (id) => req(`/api/jobs/${id}/cancel`, { method: 'POST' }),
  // 同参数重跑已结束的 job（参数随任务行留存时可用；运行中/无 params 会被 409 诚实拒绝）
  jobRerun: (id) => req(`/api/jobs/${id}/rerun`, { method: 'POST' }),
  jobs: (project, limit = 20) => req(`/api/jobs?project=${encodeURIComponent(project || '')}&limit=${limit}`),
  // submission 运行端点（重跑能力保留在生成台「生成 H3」与导演台「AI 生成 H3 提示词」；拆分树 UI 已移除）
  submissionRun: (pid, unitId, params) => req(`/api/submissions/${encodeURIComponent(pid)}/${encodeURIComponent(unitId)}/run`,
    { method: 'POST', body: JSON.stringify({ params: params || {} }) }),
  // 单单元重跑（per-shot 提交如 h3_prompt）：unit_key 指定该镜，force 强制重跑（断点缓存跳过语义相反）
  submissionUnitRun: (pid, unitId, opts = {}) => req(`/api/submissions/${encodeURIComponent(pid)}/${encodeURIComponent(unitId)}/run`,
    { method: 'POST', body: JSON.stringify({ params: opts.params || {}, force: !!opts.force, unit_key: opts.unit_key || null }) }),
  // 提示词与规则微调：注册表全量（规则原文/JSON schema/系统提示词默认/已存覆盖）+ 保存微调
  // GET → {registry:[{id,unit,rules,schema,gates,context_from,output_file,rules_text}], saved, defaults}
  // POST body={submission_id, system_prompt, rules_overrides} → 落 projects/_overrides/<id>.json
  submissionsSpec: () => req('/api/submissions/spec'),
  submissionsSpecSave: (body) => req('/api/submissions/spec', { method: 'POST', body: JSON.stringify(body) }),
  // 关键帧计划状态（导演台徽章数据源）：{planned, active, stale, source, ts, picks}
  gridplanState: (pid) => req(`/api/gridplan/${encodeURIComponent(pid)}`),
  // 分镜宫格全局模板（微调弹窗编辑；空覆盖=内置默认）
  gridTemplate: () => req('/api/storyboard-grid-template'),
  gridTemplateSave: (text) =>
    req('/api/storyboard-grid-template', { method: 'PUT', body: JSON.stringify({ text }) }),
  // 真引擎端点（全部 job 化，返回 {job_id}）
  // runImgQueue：资料库「生成图片」（生成唯一入口）。opts.id 指定单张（点卡片出图）；
  // opts.count>1 = 每条目出 N 张（「生成 ×3」，种子互不相同，全部版本进 history 链）；
  // opts.positive/negative/ratio/seed 为本次运行覆盖（只随本次生效，不写回契约）
  runImgQueue: (project, kind, opts = {}) => req('/api/imgqueue/run', {
    method: 'POST',
    body: JSON.stringify({
      project, kind,
      id: opts.id || null,
      positive: opts.positive || null,
      negative: opts.negative || null,
      ratio: opts.ratio || null,
      seed: (opts.seed ?? null) === '' ? null : (opts.seed ?? null),
      ...(opts.count != null ? { count: opts.count } : {}),
      // 批量包批（#3 方案 B）：batch_items=[{kind,id,count,overrides}] 单 job 串行跑完整清单
      ...(Array.isArray(opts.batch_items) && opts.batch_items.length ? { batch_items: opts.batch_items } : {}),
      // @ 引用（GW 提示词 @ 资产）：显式 refs 优先于后端自动派生
      ...(Array.isArray(opts.refs) && opts.refs.length ? { refs: opts.refs } : {}),
      // 分辨率面积 MP（批量台统一设置；null = 项目出生设定）
      ...(opts.megapixels != null ? { megapixels: opts.megapixels } : {}),
      // 未补齐视图防呆：跳过已有图条目（false/缺省 = 全部重生成语义）
      ...(opts.skip_done ? { skip_done: true } : {}),
      // Rev.3.1-P0：MOSS KSampler 采样参数（null = 引擎工作流默认，不下发字段）
      ...(opts.steps != null ? { steps: opts.steps } : {}),
      ...(opts.cfg != null ? { cfg: opts.cfg } : {}),
      ...(opts.sampler ? { sampler: opts.sampler } : {}),
      ...(opts.scheduler ? { scheduler: opts.scheduler } : {}),
    }),
  }),
  // MOSS 采样参数选项（单源 = engine.moss 枚举，取自已安装 ComfyUI 真实节点定义）
  samplingOptions: () => req('/api/image/sampling-options'),
  // 资料库「历史版本设为当前」：把选中 history 项的 file 写回契约条目（cast/art/storyboard）
  assetSetFile: (pid, kind, aid, file) =>
    req(`/api/library/${encodeURIComponent(pid)}/asset/${encodeURIComponent(kind)}/${encodeURIComponent(aid)}/file`,
        { method: 'POST', body: JSON.stringify({ file }) }),
  assetHistoryDelete: (pid, kind, aid, file) =>
    req(`/api/library/${encodeURIComponent(pid)}/asset/${encodeURIComponent(kind)}/${encodeURIComponent(aid)}/history`,
        { method: 'DELETE', body: JSON.stringify({ file }) }),
  // ============ 审片批注（Rev.3.0 Sprint 2 审片工作台）：批注 CRUD（用户数据，落 review_notes.json） ============
  // GET ?shotId=&status= → {notes:[{id,shotId,ep,timecode,kind,text,status,ts}]}（ts 倒序）
  // POST body={shotId,text,ep?,timecode?,kind?}（kind: 剧情|表演|摄影|画面|连续性|声音|节奏|general）
  // PUT  body={status?('open'|'resolved'|'wontfix'), text?} / DELETE → {ok}
  reviewNotes: (pid, params = {}) => {
    const q = []
    if (params.shotId) q.push('shotId=' + encodeURIComponent(params.shotId))
    if (params.status) q.push('status=' + encodeURIComponent(params.status))
    return req(`/api/review/${encodeURIComponent(pid)}/notes` + (q.length ? '?' + q.join('&') : ''))
  },
  reviewNoteAdd: (pid, body) => req(`/api/review/${encodeURIComponent(pid)}/notes`,
    { method: 'POST', body: JSON.stringify(body) }),
  reviewNoteSet: (pid, noteId, body) => req(`/api/review/${encodeURIComponent(pid)}/notes/${encodeURIComponent(noteId)}`,
    { method: 'PUT', body: JSON.stringify(body) }),
  reviewNoteDel: (pid, noteId) => req(`/api/review/${encodeURIComponent(pid)}/notes/${encodeURIComponent(noteId)}`,
    { method: 'DELETE' }),
  runVoice: (project, ep) => req('/api/voice/run', { method: 'POST', body: JSON.stringify({ project, ep }) }),
  runCompose: (project, ep) => req('/api/compose/run', { method: 'POST', body: JSON.stringify({ project, ep }) }),
  // ============ H3 视频段（生成台专用，全部 job 化） ============
  // GET h3plan：镜头计划全量（生成台段清单数据源）。
  // → {source, maxShotSeconds, shots:[{shotId, ep, sceneId, frameFile(null), keyframeFile, seconds,
  //    overLimit, cuts, charRefs[], sceneRefs[], video, videoExists, promptReady}]}
  // 首帧降级定稿：frameFile 恒 null（MOSS 首帧不再是 H3 锚定）；keyframeFile=已生成首图回显（仅展示）。
  h3Plan: (pid) => req(`/api/storyboard/${encodeURIComponent(pid)}/h3plan`),
  // 单镜 H3 生成：POST → {job_id}（GET /api/jobs/{id} 轮询）。
  // 两模式（前端 UI radio 直接映射到现有后端参数，无新端点/新字段）：
  // · 直接生成（默认）——不传 chain：人物/场景参考 + prompt 纯参考生成（无首帧也放行）；
  // · 续接上一视频段——opts.chain=true + opts.prevShot=上段 id（上段成片尾 22 帧锚定；
  //   上段缺成片 → 后端 FILE 错明确报，UI 已提前禁用该选项）。
  // opts.prompt = 本次覆盖（只随本次生效，不写回契约——保存为该镜默认走 h3PromptSet）；
  // opts.seconds 超过 project.json maxShotSeconds 后端 CONFIG 拦截（前端同样先拦）。
  runH3Shot: (pid, shotId, opts = {}) => req(`/api/storyboard/${encodeURIComponent(pid)}/h3video/${encodeURIComponent(shotId)}`, {
    method: 'POST',
    body: JSON.stringify({
      seconds: opts.seconds ?? null,
      width: opts.width ?? 256,
      height: opts.height ?? 448,
      lowvram: !!opts.lowvram,
      chain: !!opts.chain,
      ...(opts.prevShot ? { prev_shot: opts.prevShot } : {}),
      seed: (opts.seed ?? null) === '' ? null : (opts.seed ?? null),
      prompt: (opts.prompt || '').trim() || null,   // 空 = 默认（h3-prompt.json > promptEn/action）
      video_workflow: opts.workflow || null,        // 工作流档案（''=跟随设置默认）
    }),
  }),
  // ---- 切级生成（2026-11-29，docs/CUT-LEVEL-GENERATION-DESIGN.md） ----
  // 切清单：每切秒数/边界/产物状态 + 段来源模式与 dirty 标记
  h3Cuts: (pid, shotId) => req(`/api/storyboard/${encodeURIComponent(pid)}/h3cuts/${encodeURIComponent(shotId)}`),
  // 单切生成（job）：continuous 边界后端自动锚前切尾帧；prompt 空 = 程序拼装该切
  runH3Cut: (pid, shotId, cutIdx, opts = {}) => req(`/api/storyboard/${encodeURIComponent(pid)}/h3cut/${encodeURIComponent(shotId)}/${cutIdx}`, {
    method: 'POST',
    body: JSON.stringify({
      seconds: opts.seconds ?? null,
      width: opts.width ?? 256,
      height: opts.height ?? 448,
      chain: !!opts.chain,
      seed: (opts.seed ?? null) === '' ? null : (opts.seed ?? null),
      prompt: (opts.prompt || '').trim() || null,
      video_workflow: opts.workflow || null,        // 工作流档案（''=跟随设置默认）
    }),
  }),
  // 段重拼（纯 ffmpeg）：全部切产物齐才可调
  h3Concat: (pid, shotId) => req(`/api/storyboard/${encodeURIComponent(pid)}/h3concat/${encodeURIComponent(shotId)}`, { method: 'POST' }),
  // 多镜链式生成：shot_ids 按分镜顺序（后端强制按 h3plan 顺序重排）；每段时长=各自分镜
  // seconds（不累计）；opts.concat=true 收尾 ffmpeg 拼接样本。
  // 首段=直接模式（无锚也可生成，纯参考兜底）；第 N 段自动链第 N-1 段产物（上段缺成片即停）。
  runH3Chain: (pid, shotIds, opts = {}) => req(`/api/storyboard/${encodeURIComponent(pid)}/h3video-chain`, {
    method: 'POST',
    body: JSON.stringify({
      shot_ids: shotIds,
      seconds: opts.seconds ?? null,
      width: opts.width ?? 256,
      height: opts.height ?? 448,
      chain: opts.chain !== false,
      concat: !!opts.concat,
      lowvram: !!opts.lowvram,
      video_workflow: opts.workflow || null,        // 工作流档案（''=跟随设置默认）
    }),
  }),
  // H3 单镜提示词：GET 预填（含 edited 标记）/ PUT 保存为该镜默认（h3-prompt.json 持久化，
  // 链式生成自动取用改后文本）——与 runH3Shot 的 prompt 本次覆盖相对。
  h3PromptGet: (pid, shotId) => req(`/api/h3prompt/${encodeURIComponent(pid)}/${encodeURIComponent(shotId)}`),
  h3PromptSet: (pid, shotId, prompt) => req(`/api/h3prompt/${encodeURIComponent(pid)}/${encodeURIComponent(shotId)}`,
    { method: 'PUT', body: JSON.stringify({ prompt }) }),
  // 项目设置（PUT 只动出现的键）：resolution 块 = 分辨率全局化（一处设置全项目记住）
  projectSettings: (pid, patch) => req(`/api/projects/${encodeURIComponent(pid)}/settings`,
    { method: 'PUT', body: JSON.stringify(patch) }),
  // 视频工作流 plan 清单（多工作流 2026-11-29）：engine/ 下 .json
  videoPlans: () => req('/api/media/videoplans'),
  // 工作流档案（2026-12-01）：清单+通用默认（设置页） / 设置通用默认
  workflowProfiles: () => req('/api/engine/workflow-profiles'),
  setWorkflowDefault: (kind, id) => req('/api/engine/workflow-defaults', {
    method: 'PUT', body: JSON.stringify({ kind, id }),
  }),
  // 批量「中文视频提示词 → H3 英文提示词」：单 job 逐镜串行（shot_ids 缺省=全部未生成镜；断点续跑跳过已完成）
  h3PromptBatch: (pid, shotIds = [], force = false) =>
    req(`/api/h3prompt/${encodeURIComponent(pid)}/batch-generate`,
        { method: 'POST', body: JSON.stringify({ shot_ids: shotIds, force }) }),
  // 生成提示词（秒出不烧 LLM）：结构权威拼装单段；已有编辑版时只返回草稿（conflict=true 不落盘）
  h3PromptAssemble: (pid, shotId) =>
    req(`/api/h3prompt/${encodeURIComponent(pid)}/${encodeURIComponent(shotId)}/assemble`, { method: 'POST' }),
  // 全部镜自动拼装落盘（存量项目缺行兜底；edited/AI 行不动）
  h3PromptAssembleAll: (pid) =>
    req(`/api/h3prompt/${encodeURIComponent(pid)}/assemble-all`, { method: 'POST' }),
  // 统一翻译（2026-11-29）：全部/所选镜终稿一次性转目标语言（缺省=项目 promptLang）。
  // 候选流——job 结果带 old/new 对照，应用走 h3PromptSet 由用户确认，本端点不落盘。
  h3PromptTranslate: (pid, lang = '', shotIds = []) =>
    req(`/api/h3prompt/${encodeURIComponent(pid)}/translate`,
        { method: 'POST', body: JSON.stringify({ lang, shot_ids: shotIds }) }),
  // 剧情节拍/台词写回（提示词工作台·原料栏）：PATCH script.json 该拍文本（不增删节拍）
  scriptBeat: (pid, body) => req(`/api/script/${encodeURIComponent(pid)}/beat`,
    { method: 'PATCH', body: JSON.stringify(body) }),
  // 段级镜头编辑（Rev.3.0 分镜导演台·镜头工作台唯一写入口，导演不改 JSON）：
  // PATCH body={cuts:[{index, frame?, shot?, camera?, size?, lens?, seconds?}], soundscape?}
  // → {ok, shotId, changed[], seconds_total, maxShotSeconds, note}
  // 后端契约校验：seconds 0<s≤60、段总时长 ≤ maxShotSeconds（超限 CONFIG 错）、
  // camera/size 非空保留原值；写前 history 快照可回滚。
  segPatch: (pid, segId, body) =>
    req(`/api/storyboard/${encodeURIComponent(pid)}/segment/${encodeURIComponent(segId)}`,
        { method: 'PATCH', body: JSON.stringify(body) }),
  // 「保存为资产默认」持久化（生成台专用）：编辑后的提示词写回契约条目
  // （character→cast.json / scene|prop→art.json / frame→storyboard.json cut.frame）。
  // 与 runImgQueue 的 positive/negative「本次覆盖」语义相对——只在用户明确点
  // 「保存为默认」并二次确认后才调用；prompt 不能为空（后端 CONFIG 校验）。
  assetSetPrompt: (pid, kind, aid, prompt, negativePrompt = '') =>
    req(`/api/library/${encodeURIComponent(pid)}/asset/${encodeURIComponent(kind)}/${encodeURIComponent(aid)}/prompt`,
        { method: 'POST', body: JSON.stringify({ prompt: prompt || '', negativePrompt: negativePrompt || '' }) }),
  // ============ 项目总览聚合（§8.1）：一次请求全带，替代项目卡懒拉 pipeline-status ============
  // → {projects:[{name, stages:{outline:'done'|...}, stages_done:'5/5',
  //    assets:{characters:{total,pending},scenes:{...},frames:{total,pending,videos_done}},
  //    review:{approved,revise,pending}, episodes}]}
  projectsSummary: () => req('/api/projects/summary'),
  // ============ 下游引用清单（G2）：资产 → 引用它的分镜段 ============
  // → {kind, id, dependents:[{shotId, ep, video(是否已成片), via}]}
  assetDependents: (pid, kind, aid) =>
    req(`/api/library/${encodeURIComponent(pid)}/asset/${encodeURIComponent(kind)}/${encodeURIComponent(aid)}/dependents`),
  // ============ Prompt 模板（另存为模板/从模板载入，scope=project|global） ============
  // GET → {templates:[{id,name,body,task_type,task_role,scope,created_at}]}
  templates: (pid, taskType) => {
    const q = []
    if (pid) q.push('project=' + encodeURIComponent(pid))
    if (taskType) q.push('task_type=' + encodeURIComponent(taskType))
    return req('/api/generation/templates' + (q.length ? '?' + q.join('&') : ''))
  },
  templateSave: (pid, body) =>
    req('/api/generation/templates' + (pid ? '?project=' + encodeURIComponent(pid) : ''),
        { method: 'POST', body: JSON.stringify(body) }),
  templateDelete: (templateId, pid, scope = 'project') => {
    const q = []
    if (pid) q.push('project=' + encodeURIComponent(pid))
    q.push('scope=' + encodeURIComponent(scope))
    return req(`/api/generation/templates/${encodeURIComponent(templateId)}?` + q.join('&'),
      { method: 'DELETE' })
  },
  // ============ 快照重生成（§7.2「以此配置重新生成」）：旧快照 → 预填新 session draft ============
  snapshotRegenerate: (snapshotId, pid) =>
    req(`/api/generation/snapshots/${encodeURIComponent(snapshotId)}/regenerate?project=${encodeURIComponent(pid)}`,
        { method: 'POST' }),
  // ============ Model Hub（§10.2）：统一模型档案 / 能力 / 健康检查 / 角色绑定 ============
  hubProfiles: () => req('/api/model-hub/providers'),
  hubAdapters: () => req('/api/model-hub/adapters'),
  hubCapabilities: (profileId) =>
    req(`/api/model-hub/models/${encodeURIComponent(profileId)}/capabilities`),
  hubHealthCheck: (profileId) =>
    req(`/api/model-hub/models/${encodeURIComponent(profileId)}/health-check`, { method: 'POST' }),
  // 双媒体服务探活聚合 / 重启（执行队列引擎卡，2026-11-28）
  mediaServicesHealth: () => req('/api/media-services/health'),
  mediaServiceRestart: (kind) =>
    req(`/api/media-services/restart/${encodeURIComponent(kind)}`, { method: 'POST' }),
  hubCapabilityProbe: (profileId) =>
    req(`/api/model-hub/models/${encodeURIComponent(profileId)}/capability-probe`, { method: 'POST' }),
  // GET → {default:{role:profile_id}, roles_catalog:[...], project?{role:profile_id}}
  hubBindings: (pid) =>
    req('/api/model-hub/bindings' + (pid ? '?project=' + encodeURIComponent(pid) : '')),
  // PUT {task_role, profile_id}（profile_id=null 清除项目级覆盖回落系统默认）
  hubBindingSet: (pid, taskRole, profileId) =>
    req(`/api/model-hub/bindings?project=${encodeURIComponent(pid)}`, {
      method: 'PUT',
      body: JSON.stringify({ task_role: taskRole, profile_id: profileId || null }),
    }),
  // 旧 Generation Runtime（ComfyUI 解耦执行层）前端绑定已随 P4 双服务切换删除
  // （UI-5 收口 2026-11-28：零调用方；业务生图/出片只经 media-services 双服务 Client）。
  // ============ 分镜导演台一次性页面上下文（Rev.3.0 §六）：progress/episodes/scenes 树 ============
  // GET ?ep=N → {project:{aspect,tier,minutesPerEpisode,maxShotSeconds,episodes_total},
  //              progress:{script,assets,storyboard,video,final}, final:{exists,file},
  //              episodes:[{ep,firstFrames,segments,seconds,videos}], scenes:[{sceneId,name,segments,seconds,rows}]}
  // 选集时带 ep 参数按需 refetch（后端只为该集展开 scenes 树）
  arrangeContext: (pid, ep) =>
    req(`/api/arrange/${encodeURIComponent(pid)}/context` + (ep != null ? `?ep=${Number(ep)}` : '')),
  // 宫格图视频参考开关（2026-12-01：使用/未使用两态，导演台与资料库两处入口）
  gridUse: (pid, sid, use) =>
    req(`/api/storyboard/${encodeURIComponent(pid)}/${encodeURIComponent(sid)}/grid-use`, {
      method: 'POST', body: JSON.stringify({ use: !!use }),
    }),
  // ============ 阶段产物历史版本（storyboard.json 段编辑写前快照——检查器「查看历史版本」入口） ============
  // GET → {history:[{file, ts, size}]}（新→旧，每阶段滚动保留 5 份）
  historyList: (pid, stage) =>
    req(`/api/history/${encodeURIComponent(pid)}/${encodeURIComponent(stage)}`),
  historyRead: (pid, stage, fname) =>
    req(`/api/history/${encodeURIComponent(pid)}/${encodeURIComponent(stage)}/${encodeURIComponent(fname)}`),
  historyRestore: (pid, stage, fname) =>
    req(`/api/history/${encodeURIComponent(pid)}/${encodeURIComponent(stage)}/${encodeURIComponent(fname)}/restore`,
        { method: 'POST' }),
  // 外部物料往返：导出完整物料包（blob 下载）/ 导入回填（body = 包 JSON 本体）
  exportBundle: async (pid) => {
    let r
    try {
      r = await fetch(`${BASE}/api/export/${encodeURIComponent(pid)}`)
    } catch (net) {
      throw { code: 'NETWORK', hint: '无法连接后端（' + BASE + '）：确认后端已启动（run_backend.bat）', detail: String(net), message: '后端连接失败', status: 0 }
    }
    if (!r.ok) {
      const body = await r.json().catch(() => ({}))
      const d = body && body.detail
      throw {
        code: (d && d.code) || 'HTTP', hint: (d && d.hint) || `HTTP ${r.status}`,
        detail: (d && d.detail) || '', message: (d && (d.hint || d.detail)) || `HTTP ${r.status}`,
        status: r.status,
      }
    }
    const blob = await r.blob()
    const cd = r.headers.get('content-disposition') || ''
    const m = cd.match(/filename\*=UTF-8''([^;]+)/)
    const filename = m ? decodeURIComponent(m[1]) : `${pid}-bundle.json`
    return { blob, filename }
  },
  // MiniMax H3 Director 导演包（*.mmxpack.zip）：段→素材组，Picture 槽位与提示词同源
  exportMmxpack: async (pid, ep) => {
    let r
    try {
      const q = ep ? `?ep=${encodeURIComponent(ep)}` : ''
      r = await fetch(`${BASE}/api/mmxpack/${encodeURIComponent(pid)}${q}`)
    } catch (net) {
      throw { code: 'NETWORK', hint: '无法连接后端（' + BASE + '）：确认后端已启动（run_backend.bat）', detail: String(net), message: '后端连接失败', status: 0 }
    }
    if (!r.ok) {
      const body = await r.json().catch(() => ({}))
      const d = body && body.detail
      throw {
        code: (d && d.code) || 'HTTP', hint: (d && d.hint) || `HTTP ${r.status}`,
        detail: (d && d.detail) || '', message: (d && (d.hint || d.detail)) || `HTTP ${r.status}`,
        status: r.status,
      }
    }
    const blob = await r.blob()
    const cd = r.headers.get('content-disposition') || ''
    const m = cd.match(/filename\*=UTF-8''([^;]+)/)
    const filename = m ? decodeURIComponent(m[1]) : `${pid}-director.mmxpack.zip`
    return { blob, filename }
  },
  importBundle: (pid, bundle) => req(`/api/import/${encodeURIComponent(pid)}`,
    { method: 'POST', body: JSON.stringify(bundle) }),

  // ============ 引导模式（GUIDED-MODE-DESIGN.md）：状态聚合 + 选择持久化 ============
  guideState: (pid) => req(`/api/guide/${encodeURIComponent(pid)}/state`),
  guideBranch: (pid, mode) => req(`/api/guide/${encodeURIComponent(pid)}/branch`,
    { method: 'POST', body: JSON.stringify({ mode }) }),
  guideSkip: (pid, step, skip = true, reason = 'user_skipped') =>
    req(`/api/guide/${encodeURIComponent(pid)}/skip`,
      { method: 'POST', body: JSON.stringify({ step, skip, reason }) }),
  guideReset: (pid) => req(`/api/guide/${encodeURIComponent(pid)}/reset`, { method: 'POST' }),
  guideGenerateAssets: (pid) => req(`/api/guide/${encodeURIComponent(pid)}/generate-assets`, { method: 'POST' }),
  guideGenerateVideos: (pid) => req(`/api/guide/${encodeURIComponent(pid)}/generate-videos`, { method: 'POST' }),
  // 引导第 1 步：小说原文读取 / 修改（覆写 book.txt）
  guideBookGet: (pid) => req(`/api/guide/${encodeURIComponent(pid)}/book`),
  guideBookSave: (pid, text) => req(`/api/guide/${encodeURIComponent(pid)}/book`,
    { method: 'POST', body: JSON.stringify({ text }) }),
  // 云端 AI 分支：下载制作资料包（skillpack zip）/ 上传外部结果包（逐阶段检查导入）
  exportSkillpack: async (pid) => {
    let r
    try {
      r = await fetch(`${BASE}/api/skillpack/${encodeURIComponent(pid)}`)
    } catch (net) {
      throw { code: 'NETWORK', hint: '无法连接后端（' + BASE + '）', detail: String(net), message: '后端连接失败', status: 0 }
    }
    if (!r.ok) {
      const body = await r.json().catch(() => ({}))
      const d = body && body.detail
      throw { code: (d && d.code) || 'HTTP', hint: (d && d.hint) || `HTTP ${r.status}`, detail: (d && d.detail) || '', message: (d && (d.hint || d.detail)) || `HTTP ${r.status}`, status: r.status }
    }
    const blob = await r.blob()
    const cd = r.headers.get('content-disposition') || ''
    const m = cd.match(/filename\*=UTF-8''([^;]+)/)
    const filename = m ? decodeURIComponent(m[1]) : `${pid}-skillpack.zip`
    return { blob, filename }
  },
  importSkillpack: (pid, file, coherent = false) => {
    const fd = new FormData()
    fd.append('pack_file', file)
    const q = coherent ? '?coherent=true' : ''
    return req(`/api/skillpack/${encodeURIComponent(pid)}/import${q}`, { method: 'POST', body: fd })
  },
}
