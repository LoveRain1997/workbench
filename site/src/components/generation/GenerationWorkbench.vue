<template>
  <!-- 统一生成台（方案 §2）：宽屏三栏抽屉。核心纪律：
       普通生成按钮不直接执行模型——先打开本生成台；确认生成前不调用任何模型；
       「本次使用」= 默认态，覆盖值只随本次运行下发，不写回正式契约数据；
       「保存为默认」= 二次确认后才落契约（assetSetPrompt / h3prompt PUT / submissionsSpecSave）。 -->
  <el-drawer v-model="visible" size="80%" :title="task ? task.title : '生成台'" class="gw-drawer"
             :close-on-click-modal="false" destroy-on-close :before-close="requestClose">
    <div class="gw-body" v-if="task">
      <!-- 规格加载失败：诚实降级（不冒充可用） -->
      <el-alert v-if="loadErr" type="error" :closable="false" class="gw-loaderr"
                :title="loadErr.title" :description="loadErr.hint" />

      <div class="gw-cols">
        <!-- ============ 左栏：任务上下文 ============ -->
        <aside class="gw-col gw-left">
          <div class="gw-col-title">任务上下文</div>
          <div v-for="row in ctxRows" :key="row.label" class="ctx-row">
            <div class="ctx-label">{{ row.label }}</div>
            <div class="ctx-value" :class="{ mono: row.mono, prot: row.protected }">
              <el-tag v-if="row.protected" size="small" type="info" effect="plain" class="prot-tag">受保护 · 只读</el-tag>
              <span :class="{ clamp6: row.clamp }">{{ row.value }}</span>
            </div>
          </div>
        </aside>

        <!-- ============ 中栏：Prompt 编辑区（三表单按 task type 切换） ============ -->
        <section class="gw-col gw-mid">
          <!-- ================= 图片任务（ImageTaskForm） ================= -->
          <template v-if="task.type === 'image'">
            <div class="gw-col-title">提示词编辑
              <span class="dim">这里改的内容只对本次生成有效，留空就用原来的</span>
              <el-button size="small" text type="primary" style="margin-left:8px"
                         @click="form.positive = contractBase.positive"
                         title="放弃这次的修改，恢复成原来的提示词">恢复原值</el-button>
            </div>
            <div class="f-label">正向提示词 positive
              <span class="dim" style="margin-left:6px">@ 可引用项目资产图（角色/场景/道具）——@ 显示为带小图的引用块，随本次请求下发为参考图</span>
            </div>
            <div class="mention-wrap" style="position:relative">
              <!-- @ 引用富文本（公共 MentionEditor）：@名称=带缩略图 chip；提交时前端解析 refs + 剥 @ -->
              <MentionEditor v-model="form.positive" :pid="task.pid" :pool="mentionPool"
                             :placeholder="positivePlaceholder" />
            </div>
            <!-- 镜头动作：分镜契约只读标注（中文提示块已按单一语言规则移除 2026-11-29——
                 契约 prompt 即 positive 编辑区内容，不再重复展示） -->
            <div v-if="task.type === 'image' && task.kind === 'grid' && task.asset && task.asset.action" class="prot-block">
              <div class="prot-head"><el-tag size="small" type="info" effect="plain">只读</el-tag>镜头动作（来自分镜，不可改）</div>
              <p class="prot-text">{{ task.asset.action }}</p>
            </div>
          </template>

          <!-- ================= LLM 任务（LLMTaskForm） ================= -->
          <template v-else-if="task.type === 'llm' && spec">
            <div class="gw-col-title">
              提交规格 · {{ spec.id }}
              <el-tag size="small" effect="plain" type="info">unit: {{ spec.unit || 'whole' }}</el-tag>
              <el-tag v-if="task.runMode === 'pipeline'" size="small" effect="dark" type="primary">流水线预览模式</el-tag>
            </div>
            <!-- 受保护：规则原文摘要（只读） -->
            <div class="prot-block">
              <div class="prot-head">
                <el-tag size="small" type="info" effect="plain">受保护 · 只读</el-tag>
                规则原文摘要（{{ ruleNames }} · 共 {{ ruleLines }} 行，运行时原文下发）
                <el-link type="primary" :underline="false" class="fold-link" @click="rulesOpen = !rulesOpen">
                  {{ rulesOpen ? '收起原文' : '展开原文' }}
                </el-link>
              </div>
              <pre v-show="rulesOpen" class="prot-pre">{{ rulesFull }}</pre>
              <p v-if="!rulesOpen" class="prot-text clamp3">{{ rulesSummary }}</p>
            </div>
            <!-- 受保护：schema（只读） -->
            <div class="prot-block">
              <div class="prot-head">
                <el-tag size="small" type="info" effect="plain">受保护 · 只读</el-tag>
                JSON schema（质量门校验依据）
                <el-link type="primary" :underline="false" class="fold-link" @click="schemaOpen = !schemaOpen">
                  {{ schemaOpen ? '收起' : '展开' }}
                </el-link>
              </div>
              <pre v-show="schemaOpen" class="prot-pre">{{ schemaText }}</pre>
              <p v-if="!schemaOpen" class="prot-text dim">输出格式是固定的，检查不通过会告诉你哪里不对（这次生成不能改格式）。</p>
            </div>
            <!-- 受保护：默认系统提示词（只读） -->
            <div class="prot-block">
              <div class="prot-head"><el-tag size="small" type="info" effect="plain">受保护 · 只读</el-tag>默认系统提示词（defaults.system_prompt）</div>
              <p class="prot-text clamp3">{{ sysDefault || '（空——后端 registry 默认兜底）' }}</p>
            </div>
            <!-- 可编辑：导演补充指令 -->
            <div class="f-label">导演补充指令 <span class="dim">可编辑 · 以独立小节追加到 user prompt 尾部，仅本次运行生效（规则原文/契约/权威块不动）</span></div>
            <el-input v-model="form.instruction" type="textarea" :rows="4"
                      placeholder="例：本集悬念放在第 3 场结尾；C02 台词全部改为反问句……（留空 = 不追加）" />
          </template>

          <!-- ================= 视频任务：单镜（VideoTaskForm） ================= -->
          <template v-else-if="task.type === 'video' && planShot">
            <div class="gw-col-title">单个镜头 · {{ planShot.shotId }} <span class="dim">这里改的只供本次生成，留空就用原来保存的</span></div>
            <!-- 审片闭环（Rev.3.0 Sprint 2）：批注「转返工」打开本台时带 prefill——已预填进下方导演指令区 -->
            <el-alert v-if="task.prefill" type="warning" :closable="false" class="gw-note"
                      title="返工模式 · 已按审片批注预填导演指令（上方标注块，可直接修改）"
                      description="确认生成前零模型调用；只改 prompt 本次覆盖，不写回契约。" />
            <!-- 受保护：h3plan 上下文（首帧降级定稿：frameFile=null，keyframeFile=已生成首图回显） -->
            <div class="vctx">
              <div class="vctx-row">
                <span class="vctx-k">上段锚点</span>
                <template v-if="prevShotInfo">
                  <span class="mono">{{ prevShotInfo.shotId }}</span>
                  <el-tag size="small" :type="prevShotInfo.videoExists ? 'success' : 'info'" effect="plain">
                    {{ prevShotInfo.videoExists ? '已有成片（可续接）' : '缺成片（续接需先生成上段）' }}
                  </el-tag>
                </template>
                <span v-else class="dim">本集第一段——没有上段可续接（用直接模式生成）</span>
              </div>
              <div class="vctx-row" v-if="(planShot.charRefs || []).length || (planShot.sceneRefs || []).length">
                <span class="vctx-k">参考图</span>
                <span class="mono dim">{{ refListText }}</span>
              </div>
              <div class="vctx-row" v-if="shotPromptDoc">
                <span class="vctx-k">默认提示词</span>
                <span class="dim">h3-prompt.json{{ shotPromptDoc.edited ? '（用户已编辑过）' : '' }} · 已预填到下方编辑框</span>
              </div>
            </div>
            <div class="f-label">生成方式 <span class="dim">两模式：直接生成 / 续接上段</span></div>
            <el-radio-group v-model="form.mode" class="mode-group">
              <el-radio value="direct" class="mode-radio">
                <span class="mode-name">直接生成视频</span>
                <span class="mode-desc">使用人物、场景参考及镜头提示词直接生成完整视频段——无需单独生成图片</span>
              </el-radio>
              <el-radio value="chain" :disabled="chainDisabled" class="mode-radio">
                <span class="mode-name">续接上一视频段</span>
                <span class="mode-desc" :class="{ bad: chainDisabled }">接上一段的结尾继续生成（这一段不带参考图）{{ chainDisabled ? '——' + chainBlockReason + '（暂不可用）' : '' }}</span>
              </el-radio>
            </el-radio-group>
            <!-- 分镜宫格（2026-11-30 关键帧退役）：imgqueue kind=grid 段级单卡直出，非必经步骤；生成后 gridImage 回显 -->
            <div class="f-label" style="margin-top:10px">镜头参考图（可选） <span class="dim">让构图更准——不生成也能出片</span></div>
            <div class="kf-row">
              <template v-if="planShot.gridImage">
                <el-tag size="small" type="success" effect="plain">已有参考图</el-tag>
                <span class="mono dim">{{ shortFile(planShot.gridImage) }}</span>
              </template>
              <span v-else class="dim">没有镜头参考图：会用人物、场景设定图直接生成（也可以先补一张）</span>
              <el-button size="small" plain :loading="kfBusy" @click="genKeyframe">生成分镜宫格图</el-button>
            </div>
            <!-- 切级生成（2026-11-29）：逐切独立/锚定上切/段重拼——返工粒度=单切 -->
            <div class="f-label" style="margin-top:10px">切级（{{ cutInfo.cuts.length }} 切 · 共 {{ cutInfo.totalSeconds }}s）
              <span class="dim">来源：{{ cutInfo.mode === 'per-cut' ? '逐切' : '整段' }}{{ cutInfo.dirty ? ' · ⚠ 有新切未重拼' : '' }}</span>
              <span style="float:right">
                <el-button size="small" text type="primary" :disabled="!canConcat || cutConcat" :loading="cutConcat"
                           title="全部切成片拼接覆盖段成片（纯 ffmpeg，零模型调用）"
                           @click="concatSeg">段重拼</el-button>
              </span>
            </div>
            <div class="cut-list">
              <div v-for="c in cutInfo.cuts" :key="c.idx" class="cut-row"
                   :class="{ 'cut-hit': task && Number(task.cutIdx) === c.idx }">
                <span class="cut-idx mono">c{{ String(c.idx).padStart(2, '0') }}</span>
                <span class="cut-meta dim">{{ c.seconds }}s · {{ c.boundary === 'continuous_take' ? '连续' : '硬切' }}</span>
                <el-tag size="small" :type="c.exists ? 'success' : 'info'" effect="plain">
                  {{ c.exists ? '已成片' : '未生成' }}
                </el-tag>
                <el-button size="small" plain :loading="cutBusy === c.idx" @click="genCut(c)">
                  {{ c.exists ? '重生成该切' : (c.idx > 1 && c.boundary === 'continuous_take' ? '锚定上切生成' : '生成该切') }}
                </el-button>
              </div>
            </div>
            <div class="f-label">画面提示词 prompt（本次覆盖）
              <span class="dim" style="margin-left:6px">@ 可引用资产图——显示为带小图的引用块；服务端自动剥 @ 解析为参考图</span>
              <span style="float:right">
                <el-button size="small" text type="primary" :loading="gwAi.running"
                           :disabled="library.demo || !task" title="按该镜默认提示词跑 AI 优化（不含导演指令预填）——候选确认后写入本次覆盖"
                           @click="gwRefinePrompt">AI 优化</el-button>
                <el-button size="small" text :type="gwTrans.on ? 'warning' : 'info'" :loading="gwTrans.loading"
                           :disabled="!task" :title="gwTrans.on ? '切回原文（编辑态）' : '查看译文（只读，不进入生成链路）'"
                           @click="gwToggleTranslate">{{ gwTrans.on ? '原文' : '译' }}</el-button>
              </span>
            </div>
            <MentionEditor v-if="!gwTrans.on" v-model="form.prompt" :pid="task.pid" :pool="mentionPool" :min-height="132"
                           placeholder="留空 = 该镜默认提示词（h3-prompt.json > promptEn/action 兜底）" />
            <div v-else class="gw-trans-view">
              <div class="dim" style="margin-bottom:4px">译文 · 只读查看（{{ gwTrans.lang }}）· 不写回契约、不进入生成链路 · 点「原文」切回编辑</div>
              <pre class="gw-trans-pre">{{ gwTrans.text || '（翻译中…）' }}</pre>
            </div>
            <details class="acting-checklist">
              <summary class="f-label" style="cursor:pointer">文戏自检（多人对白镜 · 提示词质量）</summary>
              <div class="ac-body dim">
                每句台词：说话人 + 行动动词（对谁做什么）+ 听者反应（被哪个词击中、反应延迟 0.2–0.4s、是否想插话）；
                接话从 正常接/抢话/打断(残句)/迟接 四选一，禁匀速轮流念稿；一句最多一个主重音，
                心理停顿写清停在哪个词前与停顿期间的表情；时间窗按语速核算（正常约 4 字/秒、激动 5–6、克制 2.5–3）；
                续接段开头 1–2 秒先演上段情绪残留；禁止项写本段最可能的 2–4 种误演。
              </div>
            </details>
          </template>

          <!-- ================= 视频任务：链式多镜（VideoTaskForm.chain） ================= -->
          <template v-else-if="task.type === 'video-chain' && plan">
            <div class="gw-col-title">
              链式段清单 · {{ epScopeLabel }} · 已选 {{ selectedCount }}/{{ chainShots.length }} 段
              <span class="dim">按分镜顺序生成，后段自动链上段产物锚点</span>
            </div>
            <div class="chain-list">
              <label v-for="(s, i) in chainShots" :key="s.shotId" class="chain-item"
                     :class="{ off: s.overLimit, on: isSelected(s.shotId) }">
                <input type="checkbox" :disabled="s.overLimit || running" :checked="isSelected(s.shotId)"
                       @change="toggleShot(s.shotId)" />
                <span class="ci-idx wb-heading">{{ i + 1 }}</span>
                <span class="ci-id mono">{{ s.shotId }}</span>
                <span class="ci-sec wb-heading">{{ s.seconds }}s</span>
                <el-tag v-if="s.overLimit" size="small" type="danger" effect="plain">超过 {{ plan.maxShotSeconds }} 秒（不能选）</el-tag>
                <el-tag v-else-if="s.gridImage" size="small" type="success" effect="plain">有宫格图</el-tag>
                <el-tag v-if="s.videoExists" size="small" type="warning" effect="plain">已有成片（重生成覆盖）</el-tag>
              </label>
            </div>
            <!-- 首段缺宫格图不再拦截——直接模式可生成；宫格=可选辅助入口 -->
            <el-alert v-if="firstSelectedNoKeyframe" type="info" :closable="false" class="gw-note"
                      title="第一段没有分镜宫格图，也能直接生成">
              <template #default>
                <div>第一段 {{ firstSelectedShot?.shotId }} 没有分镜宫格图——会用人物、场景的设定图直接生成，可以正常出片。</div>
                <div style="margin-top:6px;display:flex;gap:8px;align-items:center">
                  <el-button size="small" plain :loading="chainKfBusy" @click="genChainFirstKeyframe">生成分镜宫格图</el-button>
                  <span class="dim">想让镜头设计更准可以先生成；不生成也不影响这次出片。</span>
                </div>
                <div class="dim" style="margin-top:6px">生成后这里会自动显示；已填的草稿和勾选都会保留。</div>
              </template>
            </el-alert>
            <!-- 段 Prompt 预览 + 编辑（2026-11-28）：这里就是视频引擎实际使用的最终提示词
                 （h3-prompt.json 自动喂）；改完「保存为该镜默认」即生效。未生成的镜到导演台「AI 生成 H3 提示词」（单镜/批量） -->
            <details class="chain-prompt-preview">
              <summary class="f-label" style="cursor:pointer">各段视频提示词（实际出片用的，可改）</summary>
              <div v-for="s in chainShots" :key="'p' + s.shotId" class="cpp-row">
                <div class="cpp-head mono">
                  {{ s.shotId }} · {{ chainPromptOf(s.shotId) ? '已就绪' : '未生成（生成视频会回退 shot 描述兜底）' }}
                  <el-button size="small" text type="primary"
                             :disabled="chainPromptOf(s.shotId) === (chainPromptDraft[s.shotId] ?? '')"
                             @click="saveChainPrompt(s.shotId)">保存为该镜默认</el-button>
                </div>
                <MentionEditor v-model="chainPromptDraft[s.shotId]" :pid="task.pid" :pool="mentionPool"
                               :min-height="110"
                               placeholder="（该镜还没有镜头提示词——到导演台选中该镜点「AI 优化」，或用「批量生成（未生成的镜）」）" />
              </div>
            </details>
            <el-alert type="info" :closable="false" class="gw-note" title="链式语义"
                      description="每段时长 = 各自分镜 seconds（不累计）；执行模式 = 逐段独立生成（服务端尾帧锚点续接待接入——如实标注，不伪装链式衔接）；单段失败即停，已产出段保留。要改某段提示词：在上方直接编辑并「保存为该镜默认」；要 AI 重新生成：到导演台该镜点「AI 优化」。" />
          </template>

          <!-- 规格加载中 -->
          <div v-else-if="task.type === 'llm' || task.type === 'video' || task.type === 'video-chain'" class="gw-loading">
            <el-skeleton animated :rows="5" />
          </div>

          <!-- ============ 最终编译结果预览（预览/校验打开时，零模型调用） ============ -->
          <template v-if="previewOn">
            <div class="preview-block">
              <div class="gw-col-title" style="margin-top:14px">最终编译结果预览 <el-tag size="small" type="success" effect="plain">校验通过 {{ issues.some(i => i.level === 'error') ? '失败' : 'OK' }}</el-tag></div>
              <div v-for="iss in issues" :key="iss.text" class="iss-row" :class="'is-' + iss.level">{{ iss.text }}</div>
              <!-- PromptDiff（交付 3）：契约默认 vs 本次生效值 逐行差异（手写 LCS，无外部库） -->
              <div v-if="task.type === 'image' && promptDiff && promptDiff.same" class="diff-same">
                与契约默认一致（正向提示词本次未做有效改动）
              </div>
              <div v-else-if="task.type === 'image' && promptDiff && !promptDiff.same" class="pv-diff">
                <div class="diff-head">
                  <b>基础 vs 本次 差异视图</b>
                  <span class="diff-legend">
                    <i class="lg lg-chg">~ 修改行</i><i class="lg lg-del">- 删除行</i><i class="lg lg-add">+ 新增行</i>
                  </span>
                  <span class="dim">基准=契约默认 positive；本次留空 = 用契约默认（不进差异）</span>
                </div>
                <div class="diff-body">
                  <div v-for="(r, i) in promptDiff.rows" :key="i" class="diff-row" :class="'d-' + r.t">
                    <span class="diff-mark">{{ r.t === 'add' ? '+' : r.t === 'del' ? '-' : '~' }}</span>
                    <span class="diff-ln mono">{{ r.t === 'add' ? (r.b ?? '') : (r.a ?? '') }}</span>
                    <span class="diff-text">{{ r.text === '' ? '（空行）' : r.text }}</span>
                  </div>
                </div>
              </div>
              <div v-for="row in previewRows" :key="row.k" class="pv-row">
                <span class="pv-k">{{ row.k }}</span>
                <span class="pv-v" :class="{ mono: row.mono, pre: row.pre }">{{ row.v }}</span>
              </div>
              <div class="pv-row" v-if="payloadJson">
                <span class="pv-k">发送请求体</span>
                <pre class="pv-json">{{ payloadJson }}</pre>
              </div>
            </div>
          </template>
        </section>

        <!-- ============ 右栏：模型与参数 ============ -->
        <aside class="gw-col gw-right">
          <div class="gw-col-title">模型与参数</div>
          <!-- 模型档案名 -->
          <div class="eng-card">
            <div class="eng-row">
              <span class="wb-dot" :class="engineReady ? 'ok' : 'warn'"></span>
              <b>{{ engineName || '生图/视频引擎' }}</b>
            </div>
            <div class="eng-sub">{{ engineSub }}</div>
            <div class="eng-row" style="margin-top:6px" v-if="task.type === 'llm'">
              <span class="wb-dot" :class="llmOk ? 'ok' : 'err'"></span>
              <b>{{ llmName || 'LLM 档案' }}</b>
            </div>
            <div class="eng-sub" v-if="task.type === 'llm'">{{ llmOk ? 'LLM 已配置（lastTest 通过）' : 'LLM 未测试/未激活——到「设置」页确认' }}</div>
          </div>

          <!-- ---- 图片参数 ---- -->
          <template v-if="task.type === 'image'">
            <div class="f-label">数量 count</div>
            <el-input-number v-model="form.count" :min="1" :max="12" :step="1" style="width:100%" />
            <div class="f-hint">默认 1；N &gt; 1 时种子互不相同，全部候选进「历史版本」链</div>
            <div class="f-label">画面比例</div>
            <el-select v-model="form.ratio" size="default" filterable allow-create default-first-option>
              <el-option v-for="r in ratioOptions" :key="r" :value="r" :label="r" />
            </el-select>
            <div class="f-label">分辨率</div>
            <el-select v-model="form.mpImg" size="default" style="width:100%">
              <el-option v-for="mp in MP_OPTIONS" :key="mp" :value="mp" :label="mpLabel(mp, form.ratio, 'image')" />
            </el-select>
            <el-button size="small" plain class="apply-all-btn" @click="applySizeToAll('image')">
              把比例和分辨率应用到全部图片
            </el-button>
            <div class="f-label">seed</div>
            <el-input-number v-model="form.seedImg" :min="0" :max="4294967295" :step="1" placeholder="自动"
                             style="width:100%" :value-on-null="null" />
            <div class="f-hint">留空（null）= 引擎自动取种子</div>
          </template>

          <!-- ---- LLM 参数 ---- -->
          <template v-else-if="task.type === 'llm'">
            <template v-if="task.runMode !== 'pipeline'">
              <div class="f-label">数量 count</div>
              <el-input-number v-model="form.countLlm" :min="1" :max="5" :step="1" style="width:100%" />
              <div class="f-hint">N &gt; 1 = N 次独立 LLM 调用（串行，互不共享上下文）</div>
              <el-collapse class="adv">
                <el-collapse-item title="高级参数" name="adv">
                  <div class="f-label">temperature</div>
                  <el-input-number v-model="form.temperature" :min="0" :max="2" :step="0.1" :precision="2"
                                   style="width:100%" :value-on-null="null" placeholder="默认" />
                  <div class="f-label">max_tokens</div>
                  <el-input-number v-model="form.maxTokens" :min="256" :max="32768" :step="256"
                                   style="width:100%" :value-on-null="null" placeholder="默认" />
                  <div class="f-hint">留空 = 提交注册表默认值；覆盖只随本次运行下发</div>
                </el-collapse-item>
              </el-collapse>
            </template>
            <template v-else>
              <el-alert type="info" :closable="false" class="gw-note"
                        title="流水线阶段" description="确认后回到流水线页开始这一步——进度和日志都在那里看，这里只做检查把关。" />
            </template>
          </template>

          <!-- ---- 视频参数（单镜 / 链式共用尺寸与 lowvram 语义） ---- -->
          <template v-else-if="task.type === 'video' || task.type === 'video-chain'">
            <template v-if="task.type === 'video'">
              <div class="f-label">时长 seconds</div>
              <el-input-number v-model="form.seconds" :min="1" :max="maxSeconds" :step="0.5" style="width:100%" />
              <div class="f-hint">
                分镜 {{ planShot ? planShot.seconds : '—' }}s · 单镜上限 {{ maxSeconds }}s（超限后端 CONFIG 拦截）
              </div>
              <div class="f-label">seed</div>
              <el-input-number v-model="form.seedVid" :min="0" :max="4294967295" :step="1" placeholder="自动"
                               style="width:100%" :value-on-null="null" />
            </template>
            <div class="f-label">画面比例</div>
            <el-select v-model="form.vAspect" size="default" style="width:100%">
              <el-option v-for="r in VIDEO_ASPECTS" :key="r" :value="r" :label="r" />
            </el-select>
            <div class="f-label">分辨率</div>
            <el-select v-model="form.vMp" size="default" style="width:100%">
              <el-option v-for="mp in MP_OPTIONS" :key="mp" :value="mp" :label="mpLabel(mp, form.vAspect || projRes.video_aspect || '9:16', 'video')" />
            </el-select>
            <el-button size="small" plain class="apply-all-btn" @click="applySizeToAll('video')">
              把比例和分辨率应用到全部视频
            </el-button>
            <div class="f-label">视频工作流</div>
            <el-select v-model="form.vPlan" size="default" style="width:100%">
              <el-option value="" label="跟随设置页默认" />
              <el-option v-for="p in videoPlans" :key="p.name" :value="p.name" :label="p.label || p.workflow || p.name" />
            </el-select>
            <el-collapse class="adv">
              <el-collapse-item title="高级参数" name="adv">
                <div class="adv-row">
                  <el-switch v-model="form.lowvram" />
                  <span>lowvram 降档（权重流式进出显存，小显存防段错误）</span>
                </div>
                <div class="adv-row" v-if="task.type === 'video-chain'">
                  <el-switch v-model="form.concat" />
                  <span>concat 收尾拼接（全部段成功后 ffmpeg 合样本）</span>
                </div>
                <div class="f-hint" style="margin-top:6px">每段视频要跑几分钟，确认后可以在后台慢慢生成，不用守在这里。</div>
              </el-collapse-item>
            </el-collapse>
          </template>
        </aside>
      </div>

      <!-- AI 优化新旧对照（候选确认）——对齐编排库交互 -->
      <el-dialog v-model="gwDiff.open" title="AI 优化提示词 · 新旧对照（候选确认）" width="760px" append-to-body>
        <div class="gw-diff-cols">
          <div class="gw-diff-col">
            <div class="f-label">当前（本次覆盖）</div>
            <pre class="gw-trans-pre">{{ gwDiff.old || '（空——留空用该镜默认）' }}</pre>
          </div>
          <div class="gw-diff-col">
            <div class="f-label">AI 优化版（候选 · 已落该镜默认）</div>
            <pre class="gw-trans-pre">{{ gwDiff.new }}</pre>
          </div>
        </div>
        <template #footer>
          <el-button @click="gwDiff.open = false">关闭</el-button>
          <el-button type="primary" @click="gwDiffApply">应用 AI 版（写入本次覆盖）</el-button>
        </template>
      </el-dialog>

      <!-- ============ 候选结果区（job 轮询完成后渲染产物；不自动写回正式位） ============ -->
      <section class="gw-results" v-if="phase !== 'edit'">
        <div class="gw-col-title">候选结果</div>
        <div v-if="phase === 'running'" class="res-running">
          <!-- 2026-11-28 用户定案：进度条删除（引擎无 step 级回调，百分比只会误导）——
               按钮本身 loading + 纯文字状态即可 -->
          <span class="res-run-text">{{ progressText || '正在生成中…' }}</span>
        </div>
        <el-alert v-else-if="phase === 'error'" type="error" :closable="false"
                  :title="`[${runError && runError.code || 'HTTP'}] ${(runError && (runError.hint || runError.message)) || '执行失败'}`"
                  :description="(runError && runError.detail) || undefined" />

        <template v-else-if="phase === 'done'">
          <!-- 图片候选：逐个列出（N 张全部进历史链），「设为当前」走 assetSetFile -->
          <template v-if="task.type === 'image'">
            <div v-if="!imgCandidates.length" class="dim">生成结束但没有成功产物（失败明细见后端日志 logs/wb.log）。</div>
            <div class="cand-grid">
              <div v-for="(c, i) in imgCandidates" :key="c.file + i" class="cand-card">
                <img :src="mediaUrl(task.pid, c.file)" loading="lazy" @error="c._err = true"
                     :alt="'候选 ' + (i + 1)" />
                <div class="cand-meta">
                  <span class="mono" :title="c.file">{{ shortFile(c.file) }}</span>
                  <span class="dim">seed {{ c.seed ?? '—' }}</span>
                </div>
                <el-button size="small" type="primary" plain :disabled="c.file === currentAssetFile || c._err"
                           :loading="settingCurrent === c.file" @click="setCurrentCandidate(c)">
                  {{ c.file === currentAssetFile ? '当前版本' : '设为当前' }}
                </el-button>
                <el-button size="small" plain @click="regenFrom(c)">以此配置重新生成</el-button>
              </div>
            </div>
            <div class="dim res-note">全部候选已进该资产「历史版本」链；「设为当前」= assetSetFile 写回契约 file 字段（不动 prompt/history）。</div>
          </template>

          <!-- LLM 候选：N 次独立调用逐次结果 -->
          <template v-else-if="task.type === 'llm'">
            <div class="llm-run-list">
              <div v-for="r in llmRuns" :key="r.i" class="llm-run" :class="{ ok: r.ok, bad: !r.ok }">
                <span class="wb-heading">第 {{ r.i }}/{{ llmRunTotal }} 次调用</span>
                <el-tag size="small" :type="r.ok ? 'success' : 'danger'" effect="plain">{{ r.ok ? '检查通过' : '没通过' }}</el-tag>
                <span v-if="r.ok" class="dim mono">{{ llmResultBrief(r.result) }}</span>
                <span v-else class="dim">{{ r.error && (r.error.hint || r.error.message) }}</span>
              </div>
            </div>
            <div class="dim res-note" v-if="task.runMode !== 'pipeline'">产物已按提交契约落盘（资料库/导演台刷新可见）；多次调用各自独立落盘互不覆盖时以后端提交语义为准。</div>
          </template>

          <!-- 视频候选：单镜 / 链式逐段 -->
          <template v-else>
            <template v-if="task.type === 'video'">
              <div v-if="videoResult" class="vid-card">
                <div class="vid-row"><span class="pv-k">产物</span><span class="mono">{{ shortFile(videoResult.file) }}</span>
                  <el-tag size="small" type="success" effect="plain">已落正式位 videos/{{ task.shotId }}.mp4</el-tag></div>
                <div class="vid-row"><span class="pv-k">时长</span><b>{{ videoResult.seconds }}s</b>
                  <span class="dim">· {{ videoResult.size }} · seed {{ videoResult.seed }} · {{ videoResult.elapsed_s }}s 完成</span></div>
                <div class="vid-row" v-if="videoResult.chain"><span class="pv-k">锚点</span>
                  <span class="dim">chain={{ videoResult.chain.mode }} · 引导帧 {{ videoResult.chain.guideFrames }}</span></div>
              </div>
              <div class="dim res-note">视频段会直接保存到项目里，合成成片时就从这里取，不用手动设成当前。</div>
            </template>
            <template v-else>
              <div class="chain-res" v-if="chainVideoResults.length">
                <div v-for="(r, i) in chainVideoResults" :key="r.shotId + i" class="llm-run" :class="{ ok: r.ok, bad: !r.ok }">
                  <span class="mono">{{ r.shotId }}</span>
                  <el-tag size="small" :type="r.ok ? 'success' : 'danger'" effect="plain">{{ r.ok ? '完成' : '失败' }}</el-tag>
                  <span v-if="r.ok" class="dim">{{ r.seconds }}s · {{ shortFile(r.file) }}</span>
                </div>
              </div>
              <el-alert v-if="chainError" type="warning" :closable="false" class="gw-note"
                        :title="`链式在 ${chainError.failedShot} 断点即停（后段依赖前段产物）`"
                        :description="chainError.error" />
              <div class="dim res-note">每段均落正式位 videos/&lt;shotId&gt;.mp4；断点前的段保留可用。</div>
            </template>
          </template>
        </template>
      </section>

      <!-- ============ 底部按钮行（方案 §2.4） ============ -->
      <footer class="gw-foot">
        <el-button :disabled="running" @click="saveDraft">保存草稿</el-button>
        <el-tag v-if="draftRestored" size="small" type="warning" effect="plain" class="draft-tag">已恢复草稿</el-tag>
        <!-- 模板（另存为模板 / 从模板载入）：图片/LLM 表单可用——模板是独立副本，与「保存为默认」互不影响 -->
        <el-button v-if="canTemplate" :disabled="running" @click="saveAsTemplate">另存为模板</el-button>
        <el-select v-if="canTemplate" v-model="tplPick" placeholder="从模板载入" size="default"
                   style="width:150px" :loading="templatesLoading"
                   @focus="loadTemplateList" @visible-change="v => v && loadTemplateList()" @change="loadTemplate" clearable>
          <el-option v-for="t in templates" :key="t.id" :value="t.id"
                     :label="t.name + (t.scope === 'global' ? '（全局）' : '')" />
        </el-select>
        <span class="foot-gap"></span>
        <!-- 写回语义：本次使用（默认态） / 保存为默认（二次确认） -->
        <el-button :type="saveMode === 'session' ? 'primary' : 'default'" :disabled="running"
                   @click="saveMode = 'session'">本次使用</el-button>
        <el-button :type="saveMode === 'default' ? 'warning' : 'default'" :disabled="running || saveDefaultBlocked"
                   @click="pickSaveDefault">保存为默认</el-button>
        <el-button :type="previewOn ? 'success' : 'default'" :disabled="running" @click="previewOn = !previewOn">预览/校验</el-button>
        <el-button type="primary" :loading="running" :disabled="confirmDisabled" @click="doConfirm">{{ confirmLabel }}</el-button>
      </footer>
    </div>
  </el-drawer>
</template>

<script setup>
/* 统一生成台（方案 G0+G1）：三任务表单按 task.type 切换，不是同一张表单。
 * 打开入口（页面接入）：
 *   image       —— Library.vue 卡片「生成…」（prompt 预填契约值，数量默认 1）
 *   llm         —— Pipeline.vue「执行：下一阶段」预览/确认模式（runMode='pipeline'，确认→startJob）
 *                  + 通用 submission 模式（确认→submissionRun，N 次独立调用）
 *   video       —— Arrange.vue 剧本模式每镜「生成 H3」（单镜）
 *                  + Arrange.vue 审片模式批注「转返工」（单镜 + cfg.prefill 导演指令预填）
 *   video-chain —— Arrange.vue 顶部「生成视频段」（链式段清单，确认→runH3Chain）
 * 纪律：确认生成前不调用任何模型；本次覆盖不写回正式数据；「保存为默认」二次确认后才落契约。 */
import { ref, reactive, computed, nextTick, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, req, notifyError, pollJob, mediaUrl, errorCopy } from '../../api'
import { projectStore as store, library, restoreAssetVersion, refreshLibraryQuiet, updateAsset } from '../../store/project'
import { MP_OPTIONS, VIDEO_ASPECTS, mpLabel, imgSize, videoSize } from '../../utils/resolution'
import MentionEditor from './MentionEditor.vue'

/* 视频工作流档案清单（2026-12-01）：官方长视频/极速视频，''=跟随设置页默认；
   默认值由设置页选（后端 /api/engine/workflow-defaults），这里只做本次覆盖 */
const videoPlans = ref([])
let plansLoaded = false
async function loadVideoPlans() {
  if (plansLoaded) return
  plansLoaded = true
  try { videoPlans.value = (await api.videoPlans()).plans || [] } catch { /* 清单失败不挡生成 */ }
}
function planLabel(name) {
  const hit = videoPlans.value.find(p => p.name === name)
  return hit ? (hit.label || hit.workflow || hit.name) : (name || '')
}

/* ---- 生成台就地 AI 优化 / 译文查看（对齐编排库 2026-11-29 用户需求）----
 * AI 优化：submissionUnitRun h3_prompt job（按该镜默认跑）→ 候选对照 → 应用=写入本次覆盖；
 * 译：h3PromptTranslate job → 只读译文视图（不写回契约、不进生成链路），切「原文」回编辑。 */
const gwAi = reactive({ running: false })
const gwDiff = reactive({ open: false, old: '', new: '' })
async function gwRefinePrompt() {
  const t = task.value
  if (!t || gwAi.running || library.demo) return
  gwAi.running = true
  const prev = String(form.prompt || '')
  try {
    const r = await api.submissionUnitRun(t.pid, 'h3_prompt', { unit_key: t.shotId, force: true })
    const job = await pollJob(r.job_id)
    if (job.status === 'error') { notifyError(job.error || {}, `${t.shotId} AI 优化失败`); return }
    const rr = await api.h3PromptGet(t.pid, t.shotId)
    const newText = String((rr && rr.prompt) || '').trim()
    if (!newText || newText === prev.trim()) {
      ElMessage.info(`${t.shotId} AI 优化完成但与当前文本一致——无需处理`)
      return
    }
    gwDiff.old = prev
    gwDiff.new = newText
    gwDiff.open = true
  } catch (e) { notifyError(e, '启动 AI 优化失败') }
  finally { gwAi.running = false }
}
function gwDiffApply() {
  form.prompt = gwDiff.new
  gwDiff.open = false
  ElMessage.success('已应用 AI 优化版（写入本次覆盖，不写回契约）')
}

const gwTrans = reactive({ on: false, loading: false, text: '', shotId: '', hash: '', lang: 'en' })
async function gwToggleTranslate() {
  const t = task.value
  if (!t || gwTrans.loading) return
  if (gwTrans.on) { gwTrans.on = false; return }              // 切回原文（编辑态）
  const text = String(form.prompt || '')
  const hash = text.length + ':' + text.slice(0, 64)
  if (gwTrans.shotId === t.shotId && gwTrans.hash === hash && gwTrans.text) {
    gwTrans.on = true
    return
  }
  gwTrans.loading = true
  try {
    const lang = (library.project && library.project.promptLang) || 'en'
    const r = await api.h3PromptTranslate(t.pid, lang, [t.shotId])
    if (!r.job_id) { ElMessage.warning(r.message || '没有可翻译的内容'); return }
    const job = await pollJob(r.job_id)
    if (job.status === 'error') { notifyError(job.error || {}, '翻译失败'); return }
    const c = ((job.result || {}).candidates || []).find(x => x.shotId === t.shotId)
    if (!c || !c.ok || !c.new) {
      ElMessage.warning('翻译失败：' + ((c && c.error) || 'LLM 返回为空'))
      return
    }
    gwTrans.text = c.new
    gwTrans.shotId = t.shotId
    gwTrans.hash = hash
    gwTrans.lang = r.lang || lang
    gwTrans.on = true
  } catch (e) { notifyError(e, '翻译失败') }
  finally { gwTrans.loading = false }
}

const emit = defineEmits(['done', 'pipeline-confirm'])

/* ---------- 抽屉与任务状态 ---------- */
const visible = ref(false)
const task = ref(null)
const phase = ref('edit')            // edit | running | done | error
const saveMode = ref('session')      // session=本次使用（默认态）| default=保存为默认
const previewOn = ref(false)
const draftRestored = ref(false)
const loadErr = ref(null)            // {title, hint}（规格/计划加载失败）
const running = ref(false)
const progressText = ref('')
const progressPct = ref(-1)
const runError = ref(null)
const jobResult = ref(null)          // 终态 job.result（结果区渲染数据源）
const settingCurrent = ref('')
const rulesOpen = ref(false)
const schemaOpen = ref(false)

/* ---------- 规格数据（按需拉取，全部只读端点） ---------- */
const spec = ref(null)               // submissionsSpec registry 条目（llm）
const sysDefault = ref('')           // defaults.system_prompt
const plan = ref(null)               // h3plan（video/video-chain）
const shotPromptDoc = ref(null)      // h3prompt 单镜默认提示词（video 预填）
const engineName = ref('')
const engineReady = ref(false)
const llmName = ref('')
const llmOk = ref(false)

/* ---------- 表单（三表单字段隔离，open 时按 type 重置/预填） ---------- */
const form = reactive({
  // image（P4：H3 固定 6 步 / cfg 1 / 无负词——采样与负向参数已随旧执行路线退役）
  positive: '', ratio: '', seedImg: null, count: 1, mpImg: '',      // mpImg ''=项目默认

  // llm
  instruction: '', countLlm: 1, temperature: null, maxTokens: null,
  // video 单镜（首帧降级定稿：mode=direct|chain 两模式；chain 旧字段由 applyDraft 迁移）
  prompt: '', seconds: 5, mode: 'direct', seedVid: null,
  // video 共用
  size: '256x448', lowvram: false, vAspect: '', vMp: '',            // 画幅/MP ''=项目默认（分辨率 UI 直达）
  vPlan: '',                                                        // 视频工作流档案 ''=跟随设置页默认（2026-12-01）

  // video-chain
  selected: [], concat: false,
})
const llmRuns = ref([])              // submission N 次独立调用逐次结果
const llmRunTotal = ref(1)

/* 项目分辨率出生设定（project.json resolution）——MP/画幅留空时回落这里 */
const projRes = computed(() => (library.project && library.project.resolution) || {})
const SIZE_OPTIONS = ['256x448', '448x256', '512x896', '896x512']
// 角色图默认三视图 → 必须 16:9 横版（历史契约里的 2:3 一律忽略，见 initTask）
const RATIO_DEFAULT = { character: '16:9', scene: '16:9', prop: '1:1', frame: '9:16' }
const RATIO_ALL = ['1:1', '2:3', '3:4', '9:16', '16:9', '4:3', '3:2', '21:9']

/* ---- 比例/分辨率偏好（localStorage 自动记住，无需勾选；2026-11-30 用户定案） ----
 * 结构 { image:{ratio,mp}, video:{aspect,mp} }。每次打开生成台自动回填上次选择；
 * 「应用到全部图片/视频」= 把当前选择存为全局偏好，后续所有同类任务都用这套。 */
const SIZE_PREF_KEY = 'wb-size-pref:v1'
function loadSizePref() {
  try { return JSON.parse(localStorage.getItem(SIZE_PREF_KEY) || '{}') || {} } catch { return {} }
}
function saveSizePref(pref) {
  try { localStorage.setItem(SIZE_PREF_KEY, JSON.stringify(pref)) } catch { /* 隐私模式忽略 */ }
}
function applySizeToAll(kind) {
  const pref = loadSizePref()
  if (kind === 'image') {
    pref.image = { ratio: form.ratio, mp: form.mpImg }
    ElMessage.success('已应用到全部图片：以后出图都用这个比例和分辨率')
  } else {
    pref.video = { aspect: form.vAspect, mp: form.vMp }
    ElMessage.success('已应用到全部视频：以后生成视频都用这个比例和分辨率')
  }
  saveSizePref(pref)
}
const KIND_LABEL = { character: '角色', scene: '场景', prop: '道具', frame: '关键帧' }

/* ---------- @ 资产引用（2026-11-29 起全站公共组件 MentionEditor.vue） ----------
 * 正向提示词 / 画面提示词 / 链式各段：@名称 = 带缩略图 chip（组件内双向同步）。
 * 这里只保留提交语义：mentionPool（引用池）+ parseMentionRefs / stripMentionGlyphs。
 * 图片流：前端解析 refs 随请求下发 + 剥 @；视频流：服务端 resolve_at_mentions
 * 统一兜底（@ 永不发给模型）。 */
const mentionPool = computed(() => {
  const pool = []
  const withImg = (kind, list) => {
    for (const a of (list || [])) {
      const file = (a.image && a.image.file) || ''
      if (!file) continue
      pool.push({ kind, label: a.name || a.id, id: a.id || '', file, key: kind + ':' + (a.id || a.name) })
    }
  }
  withImg('character', library.characters)
  withImg('scene', library.scenes)
  withImg('prop', library.props)
  return pool
})

const positivePlaceholder = computed(() =>
  `留空 = 契约默认（${task.value && task.value.asset && task.value.asset.prompt ? '已有契约 prompt' : '该卡暂无契约 prompt'}）。输入 @ 引用资产图`)

/** 提交前解析 @ 引用：按出现顺序（去重）→ 显式 refs；解析不到现存图的 @ 原样保留（诚实）。 */
/** frame 预填自动带 @（2026-11-28）：把自动派生链里的参考资产显式 @ 出来，
 *  让「哪些图会随本次请求下发」在提示词里可见可编辑；已 @ 过的不重复追加。
 *  只标注有现存图的资产（没图的 @ 了也不进 refs——诚实原则）。 */
function withAutoMentions(t, text) {
  if (t.kind !== 'grid' || !text) return text
  const a = t.asset || {}
  const want = []
  if (a.sceneId) {
    const s = (library.scenes || []).find(x => x.id === a.sceneId)
    if (s && s.image && s.image.file) want.push(s.name || s.id)
  }
  for (const cid of (a.characters || [])) {
    const c = (library.characters || []).find(x => x.id === cid || x.name === cid)
    if (c && c.image && c.image.file) want.push(c.name || cid)
  }
  // 道具（2026-11-30 补齐）：与服务端 refs 注入顺序（场景→人物→道具）对齐——
  // 剧情关键道具（手机/杯子）是画面必需物，漏 @ 会被依赖门提示
  for (const prid of (a.props || [])) {
    const pr = (library.props || []).find(x => x.id === prid || x.name === prid)
    if (pr && pr.image && pr.image.file) want.push(pr.name || prid)
  }
  const missing = want.filter(n => !text.includes('@' + n))
  if (!missing.length) return text
  return text.replace(/\s*$/, '') + '\n\n' + missing.map(n => '@' + n).join(' ')
}

/** 2026-11-28 用户定案：@ 是前端引用语法，永不直接发给模型——解析成 refs 后，
 *  已解析成功的 `@名称` 剥掉 @ 只留名称（文本自然可读 + 参考图由 refs 张量注入）。 */
function stripMentionGlyphs(text, refs) {
  let out = String(text || '')
  for (const r of refs) out = out.split('@' + r.name).join(r.name)
  return out
}

function parseMentionRefs(text) {
  const out = []
  const seen = new Set()
  for (const m of String(text || '').matchAll(/@([^\s@<]+)/g)) {
    const name = m[1]
    const hit = mentionPool.value.find(x => x.label === name)
    if (hit && !seen.has(hit.key)) { seen.add(hit.key); out.push({ kind: hit.kind, name: hit.label, file: hit.file }) }
  }
  return out
}

/* ---------- 打开入口（页面唯一调用点；2026-11-28 重建——P4 外科手术误删后按当前表单形状恢复） ---------- */
function open(cfg) {
  task.value = cfg
  visible.value = true
  phase.value = 'edit'
  previewOn.value = false
  draftRestored.value = false
  running.value = false
  runError.value = null
  jobResult.value = null
  progressText.value = ''
  progressPct.value = -1
  llmRuns.value = []
  saveMode.value = 'session'
  rulesOpen.value = false
  schemaOpen.value = false
  loadErr.value = null
  spec.value = null
  plan.value = null
  shotPromptDoc.value = null
  form.positive = ''; form.seedImg = null; form.count = 1; form.mpImg = ''; form.ratio = ''
  form.instruction = ''; form.countLlm = 1; form.temperature = null; form.maxTokens = null
  form.prompt = ''; form.mode = 'direct'; form.seedVid = null; form.size = '256x448'
  form.lowvram = false; form.selected = []; form.concat = false; form.vAspect = '9:16'; form.vMp = 1
  if (task.value.type === 'video' || task.value.type === 'video-chain') loadVideoPlans()
  form.vPlan = ''
  // 关闭守卫基线：打开瞬间先按空表单对齐（规格加载失败的早退路径也算「无未保存编辑」）
  const emptyBase = snapForm()
  contractSnap.value = emptyBase
  savedSnap.value = emptyBase
  nextTick(() => initTask())
}
defineExpose({ open })

/* ---------- 任务初始化：契约预填 → 草稿覆盖（草稿优先级最高） ---------- */
const contractBase = reactive({ positive: '' })   // 契约预填值（「恢复原值」锚点，§4.4）
async function initTask() {
  const t = task.value
  loadEngines()
  try {
    if (t.type === 'image') {
      const a = t.asset || {}
      form.positive = withAutoMentions(t, a.prompt || '')
      contractBase.positive = form.positive
      // 角色图三视图强制 16:9（忽略历史契约里的 2:3——三视图横向排布才对）
      form.ratio = t.kind === 'character' ? '16:9' : (a.ratio || RATIO_DEFAULT[t.kind] || '')
      form.count = 1
    } else if (t.type === 'llm') {
      const d = await api.submissionsSpec()
      spec.value = (d.registry || []).find(s => s.id === t.unitId) || null
      sysDefault.value = String((d.defaults || {}).system_prompt || '')
      if (!spec.value) {
        loadErr.value = { title: '提交规格未找到', hint: `submissions/spec 注册表里没有 ${t.unitId}——检查后端 registry.json。` }
        return
      }
    } else if (t.type === 'video') {
      const d = await api.h3Plan(t.pid)
      plan.value = d
      const shot = (d.shots || []).find(s => String(s.shotId) === String(t.shotId))
      if (!shot) {
        loadErr.value = { title: '镜头不在计划中', hint: `h3plan 里没有 ${t.shotId}——先在流水线完成该集「分镜」阶段。` }
        return
      }
      form.seconds = Math.max(1, Math.min(Number(shot.seconds) || 5, maxSeconds.value))
      // 切级清单（2026-11-29）：每切秒数/边界/产物状态——单切生成/段重拼入口
      loadCuts(t).catch(() => { cutInfo.value = { cuts: [], mode: 'whole', dirty: false, concatOk: false, totalSeconds: 0 } })
      // 续接自动选中（Continuity-Aware 2026-11-29）：分镜标 continuation → 默认续接模式；
      // 用户草稿（applyDraft）可覆盖；上段不可续接时 applyDraft 守卫回落直接模式
      if (String((shot.continuity || {}).mode || '') === 'continuation') form.mode = 'chain'
      try {
        const row = await api.h3PromptGet(t.pid, t.shotId)
        shotPromptDoc.value = row
        form.prompt = String(row.prompt || '')
      } catch { /* 该镜还没有提示词条目——留空 = 引擎兜底（诚实缺省） */ }
    } else if (t.type === 'video-chain') {
      const d = await api.h3Plan(t.pid)
      plan.value = d
      const list = chainShots.value
      form.selected = list.filter(s => !s.overLimit).map(s => s.shotId)   // 默认勾选本集全部可用段
    }
    // 比例/分辨率偏好回填：上次选择 > 项目出生设定（资产档 1MP；角色三视图 2MP 面板预算）> 留空
    const pref = loadSizePref()
    if (t.type === 'image') {
      if (t.kind !== 'character' && pref.image && pref.image.ratio) form.ratio = pref.image.ratio
      const projMp = Number(projRes.value.image_mp) || 1
      const kindMp = t.kind === 'character' ? Math.max(projMp, 2) : projMp
      form.mpImg = (pref.image && pref.image.mp !== undefined && pref.image.mp !== '')
        ? pref.image.mp
        : kindMp                              // 项目默认直接亮在选择框里
    } else if ((t.type === 'video' || t.type === 'video-chain')) {
      if (pref.video && pref.video.aspect) form.vAspect = pref.video.aspect
      form.vMp = (pref.video && pref.video.mp !== undefined && pref.video.mp !== '')
        ? pref.video.mp
        : (projRes.value.video_mp ?? '')
    }
    contractSnap.value = snapForm()   // 契约预填基线（applyDraft 前，各任务类型统一在此定格）
    applyDraft()   // 草稿覆盖契约预填（用户上次编辑优先）
    applyReworkPrefill()   // 审片闭环（Rev.3.0 Sprint 2）：批注转返工的导演指令预填（显式动作，优先级高于草稿）
    savedSnap.value = snapForm()   // 打开完成基线：契约预填+草稿+返工预填之后（此刻无未保存编辑）
  } catch (e) {
    loadErr.value = { title: '生成台规格加载失败', hint: (e && (e.hint || e.message)) || String(e) }
  }
}

/* ---------- 审片批注 → 返工预填：cfg.prefill 文本合成进单镜 prompt（本次覆盖） ---------- */
function applyReworkPrefill() {
  const t = task.value
  if (!t || t.type !== 'video' || !t.prefill) return
  const dir = String(t.prefill).trim()
  if (!dir) return
  const base = String(form.prompt || '').trim()
  form.prompt = base
    ? `【返工指令 · 来自审片批注】\n${dir}\n\n—— 以下为该镜默认提示词（可直接修改）——\n${base}`
    : `【返工指令 · 来自审片批注】\n${dir}`
}
async function loadEngines() {
  // P4：image→media:image 档案 / video→media:video（health = 对应 h3 服务 /health，未在线首次生成会自动拉起）
  try {
    const profId = task.value.type === 'image' ? 'media:image' : 'media:video'
    const g = await req('/api/model-hub/providers')
    const prof = (g.profiles || []).find(p => p.profile_id === profId)
    engineName.value = (prof && prof.name) || ''
    const s = await req(`/api/model-hub/models/${profId}/health-check`, { method: 'POST' })
    engineReady.value = !!(s && s.ok)
  } catch { engineName.value = ''; engineReady.value = false }
  try {
    const p = await req('/api/llm/providers')
    const act = (p.providers || []).find(x => x.id === p.active_id)
    llmName.value = (act && act.name) || ''
    llmOk.value = !!(act && act.lastTest && act.lastTest.ok)
  } catch { llmName.value = '' }
}

/* ---------- 草稿（localStorage，只存可编辑字段） ---------- */
function draftKey() {
  const t = task.value
  const tail = t.type === 'image' ? `${t.kind}:${t.aid}`
    : t.type === 'video' ? `shot:${t.shotId}`
    : t.type === 'video-chain' ? `chain:${t.ep ?? 'all'}`
    : `stage:${t.unitId}`
  return `wb-gw-draft:v1:${t.type}:${store.pid}:${tail}`
}
function draftPayload() {
  const t = task.value
  if (t.type === 'image') return { positive: form.positive, ratio: form.ratio, seed: form.seedImg, count: form.count }
  if (t.type === 'llm') return { instruction: form.instruction, count: form.countLlm, temperature: form.temperature, maxTokens: form.maxTokens }
  if (t.type === 'video') return { prompt: form.prompt, seconds: form.seconds, mode: form.mode, seed: form.seedVid, size: form.size, lowvram: form.lowvram }
  return { selected: form.selected, size: form.size, lowvram: form.lowvram, concat: form.concat }
}
function applyDraft() {
  try {
    const raw = localStorage.getItem(draftKey())
    if (!raw) return
    const d = JSON.parse(raw)
    Object.assign(form, d || {})
    if (task.value.type === 'video-chain' && !Array.isArray(form.selected)) form.selected = []
    // 旧草稿迁移：chain 布尔（链式开关时代）→ mode 两模式；上段不可续接时回落直接模式
    if (task.value.type === 'video') {
      if (!form.mode) form.mode = d && d.chain ? 'chain' : 'direct'
      if (form.mode !== 'direct' && chainDisabled.value) form.mode = 'direct'
    }
    draftRestored.value = true
  } catch { /* 损坏草稿：忽略，按契约预填走 */ }
}
function saveDraft() {
  try {
    localStorage.setItem(draftKey(), JSON.stringify(draftPayload()))
    savedSnap.value = snapForm()
    ElMessage.success('草稿已保存（仅存本浏览器 localStorage，不影响后端契约）')
  } catch { ElMessage.warning('草稿保存失败（浏览器存储不可用）') }
}

/* ---------- 关闭未保存提示：dirty = 表单值≠契约预填 且 当前值≠已保存草稿基线 ---------- */
const contractSnap = ref('')
const savedSnap = ref('')
const snapForm = () => JSON.stringify(draftPayload())
const isDirty = computed(() => {
  if (!task.value) return false
  const cur = snapForm()
  return cur !== savedSnap.value && cur !== contractSnap.value
})
function requestClose(done) {
  if (!isDirty.value) { done(); return }
  ElMessageBox.confirm(
    '生成台有未保存的编辑（相对契约预填与已保存草稿都不一样）。\n\n'
    + '· 保存草稿：写入本浏览器 localStorage，下次打开自动恢复（不影响后端契约）；\n'
    + '· 放弃编辑：直接关闭，本次修改丢失（之前保存过的草稿保留）；\n'
    + '· 取消（×）：留在生成台继续编辑。',
    '关闭生成台 · 有未保存编辑', {
      distinguishCancelAndClose: true,
      confirmButtonText: '保存草稿',
      cancelButtonText: '放弃编辑',
      type: 'warning',
    })
    .then(() => {
      // 防御（2026-11-29）：saveDraft 抛错也不能吞掉 done()——否则确认框已关、
      // 生成台遮罩残留，整页菜单全部点不动（用户只能重启前端）
      try { saveDraft(); savedSnap.value = snapForm() }
      catch (e) { console.error('保存草稿失败（仍关闭生成台）', e) }
      done()
    })
    .catch(act => { if (act === 'cancel') done() })   // close（右上角×/ESC）= 取消 → 留在台内
}

/* ---------- 上下文左栏（任务上下文行） ---------- */
const maxSeconds = computed(() => Number((plan.value && plan.value.maxShotSeconds) || 15))
const planShot = computed(() => {
  const t = task.value
  if (!t || t.type !== 'video' || !plan.value) return null
  return (plan.value.shots || []).find(s => String(s.shotId) === String(t.shotId)) || null
})
const prevShotInfo = computed(() => {
  const t = task.value
  const shot = planShot.value
  if (!t || t.type !== 'video' || !shot || !plan.value) return null
  const epList = (plan.value.shots || []).filter(s => s.ep === shot.ep)
  const idx = epList.findIndex(s => String(s.shotId) === String(shot.shotId))
  return idx > 0 ? epList[idx - 1] : null
})
const refListText = computed(() => {
  const s = planShot.value
  if (!s) return ''
  const bits = [...(s.sceneRefs || []), ...(s.charRefs || [])].map(shortFile)
  if ((s.styleRefs || []).length) bits.push(`${s.styleRefs.length} 张风格参考（只转风格）`)
  if ((s.extractRefs || []).length) bits.push(`${s.extractRefs.length} 张构图参考（仅文字约束·不注入）`)
  return bits.join('、') || '—'
})
const ratioDefault = computed(() => (task.value && RATIO_DEFAULT[task.value.kind]) || '')
const ratioOptions = computed(() => {
  const d = ratioDefault.value
  return d && !RATIO_ALL.includes(d) ? [d, ...RATIO_ALL] : RATIO_ALL
})
const engineSub = computed(() => {
  const t = task.value
  if (!t) return ''
  if (t.type === 'video' || t.type === 'video-chain')
    return 'H3 专用视频工作流 · video:h3_local · 画面+声音原生（D13）——与生图档案(MOSS)相互独立'
  if (t.type === 'image') return '生图档案 · ' + (engineName.value || 'H3 生图') + ' · '
    + (engineReady.value ? '服务在线' : '服务未在线（首次生成自动拉起，装载需数分钟）')
  return '本任务不调用本机引擎'
})
const currentAssetFile = computed(() => {
  const t = task.value
  if (!t || t.type !== 'image') return ''
  const key = { character: 'characters', scene: 'scenes', prop: 'props', frame: 'frames' }[t.kind]
  const item = (library[key] || []).find(x => x.id === t.aid || x.name === t.aid)
  if (!item) return ''
  return t.kind === 'grid' ? (item.file || '') : ((item.image && item.image.file) || '')
})

const ctxRows = computed(() => {
  const t = task.value
  if (!t) return []
  if (t.type === 'image') return imageCtx.value
  if (t.type === 'llm') return llmCtx.value
  if (t.type === 'video') return videoCtx.value
  return chainCtx.value
})
const imageCtx = computed(() => {
  const t = task.value
  const a = t.asset || {}
  const rows = [
    { label: '目标对象', value: `${KIND_LABEL[t.kind] || t.kind} ${t.aid}${a.name ? ' · ' + a.name : ''}` },
    { label: '上游数据摘要', value: a.upstream || '—', protected: true, clamp: true },
    { label: '当前正式版本', value: currentAssetFile.value || '未生成（占位）', mono: !!currentAssetFile.value },
    { label: '参考资产', value: (a.refFiles || []).length ? a.refFiles.map(shortFile).join('、') : '无（独立出图）', mono: true },
  ]
  return rows
})
const llmCtx = computed(() => {
  const t = task.value
  const s = spec.value || {}
  const rows = [
    { label: '目标对象', value: `提交 ${s.id || t.unitId}${s.title ? ' · ' + s.title : ''}${t.runMode === 'pipeline' ? '（流水线阶段）' : ''}` },
    { label: '输出产物', value: s.output_file || '—', mono: true },
    { label: '依赖上游', value: (s.context_from || []).join('、') || '无（直接读 book.txt）' },
    { label: '规则文件', value: Object.keys(s.rules_text || {}).join('、') || '—', protected: true, mono: true },
    { label: '自动检查', value: `${(s.gates || []).length} 项${s.deterministic_gate ? ' + 数据对账' : ''}（生成时自动跑）` },
  ]
  if (t.stageDone !== undefined) rows.push({ label: '当前正式版本', value: t.stageDone ? '已生成（重跑会重新覆盖该阶段产物）' : '未生成' })
  return rows
})
const videoCtx = computed(() => {
  const t = task.value
  const s = planShot.value
  if (!s) return [{ label: '目标对象', value: t.shotId }]
  return [
    { label: '目标对象', value: `${s.shotId} · 第 ${s.ep} 集 · ${s.cuts || 1} 切` },
    { label: '分镜时长', value: `${s.seconds}s（上限 ${maxSeconds.value}s${s.overLimit ? ' —— 超限，确认禁用' : ''}）` },
    { label: '分镜宫格图（可选）', value: s.gridImage ? shortFile(s.gridImage) : '没有——会用人物、场景设定图直接生成', mono: !!s.gridImage },
    { label: '上段锚点', value: prevShotInfo.value
        ? `${prevShotInfo.value.shotId}（${prevShotInfo.value.videoExists ? '已有成片，可续接' : '缺成片——续接需先生成上段'}）`
        : '本集第一段（无上段，直接模式生成）' },
    { label: '参考图', value: refListText.value, mono: true },
    { label: '当前正式版本', value: s.videoExists ? `videos/${s.shotId}.mp4（重生成覆盖）` : '未生成', mono: true },
    { label: '提示词状态', value: s.promptReady ? 'h3-prompt.json 已有该镜默认' : '无默认提示词（promptEn/action 兜底）' },
  ]
})
const chainCtx = computed(() => {
  const t = task.value
  const list = chainShots.value
  return [
    { label: '目标对象', value: `第 ${t.ep ?? '全部'} 集 · ${list.length} 段 · 已选 ${selectedCount.value} 段` },
    { label: '单镜上限', value: `${maxSeconds.value}s（超限段禁选，后端 CONFIG 同步拦截）` },
    { label: '前后衔接', value: `第 1 段直接生成（有参考图会更稳）；后面的段会接着上一段的画面继续` },
    { label: '时长语义', value: '每段 = 各自分镜 seconds（不累计）；失败断点即停，已产出段保留' },
  ]
})

/* ---------- 链式段清单 ---------- */
const chainShots = computed(() => {
  const t = task.value
  if (!plan.value) return []
  return (plan.value.shots || []).filter(s => t.ep == null || Number(s.ep) === Number(t.ep))
})
const selectedCount = computed(() => form.selected.length)
const isSelected = id => form.selected.includes(id)
function toggleShot(id) {
  const i = form.selected.indexOf(id)
  if (i >= 0) form.selected.splice(i, 1)
  else form.selected.push(id)
}
const firstSelectedShot = computed(() => {
  for (const s of chainShots.value) if (isSelected(s.shotId)) return s
  return null
})
/* 首段缺宫格图=中性说明（直接模式可生成），不再是硬拦截 */
const firstSelectedNoKeyframe = computed(() => {
  const f = firstSelectedShot.value
  return !!(f && !f.gridImage)
})
const epScopeLabel = computed(() => {
  const t = task.value
  if (!t) return ''
  return t.ep != null ? `第 ${t.ep} 集` : `全部 ${chainShots.value.length} 段`
})

/* ---------- 分镜宫格（可选辅助）：imgqueue kind=grid 段级单卡直出 → 重拉 h3plan 回显。
 *  按钮语义=可选辅助：仅用户主动点击才排队；不生成也能直接生成视频段。 ---------- */
const kfBusy = ref(false)
const chainKfBusy = ref(false)
async function genKeyframeFor(pid, segId) {
  const r = await api.runImgQueue(pid, 'grid', { id: segId })
  const job = await pollJob(r.job_id)
  if (job.status === 'error') throw job.error || { code: 'INTERNAL', hint: '引擎执行失败' }
  const res = job.result || {}
  if (res.total === 0) {
    // 显式提示（用户反馈假成功教训）：队列没跑任何条目时如实告知原因
    ElMessage.warning(res.message || `${segId} 没有进入生成队列（检查分镜里该段是否有切段）`)
    return false
  }
  plan.value = await api.h3Plan(pid)   // 重拉计划：gridImage 回显同步
  return true
}
async function genKeyframe() {
  const t = task.value
  if (!t || t.type !== 'video' || kfBusy.value) return
  kfBusy.value = true
  try {
    const ok = await genKeyframeFor(t.pid, t.shotId)   // 段 id = shotId
    if (ok) ElMessage.success(`段 ${t.shotId} 分镜宫格图已生成`)
  } catch (e) {
    notifyError(e, '宫格生成失败')
  } finally { kfBusy.value = false }
}
async function genChainFirstKeyframe() {
  const t = task.value
  const f = firstSelectedShot.value
  if (!t || t.type !== 'video-chain' || !f || chainKfBusy.value) return
  chainKfBusy.value = true
  try {
    const ok = await genKeyframeFor(t.pid, f.shotId)
    if (ok) ElMessage.success(`段 ${f.shotId} 分镜宫格图已生成——第一段镜头设计会更稳（也可以随时直接生成）`)
  } catch (e) {
    notifyError(e, '宫格生成失败')
  } finally { chainKfBusy.value = false }
}
/* 段 Prompt 预览 + 编辑（h3-prompt.json 自动喂 = 视频引擎实际使用的最终提示词）：
 * chainPromptCache = 落盘正式版；chainPromptDraft = 编辑草稿；保存走 h3PromptSet（写回该镜默认）。 */
const chainPromptCache = reactive({})
const chainPromptDraft = reactive({})
async function ensureChainPrompts() {
  for (const s of chainShots.value) {
    if (chainPromptCache[s.shotId] !== undefined) continue
    chainPromptCache[s.shotId] = ''
    chainPromptDraft[s.shotId] = ''
    try {
      const r = await api.h3PromptGet(task.value.pid, s.shotId)
      const p = (r && (r.prompt || '')).trim()
      chainPromptCache[s.shotId] = p
      chainPromptDraft[s.shotId] = p
    } catch { chainPromptCache[s.shotId] = '' }
  }
}
const chainPromptOf = id => chainPromptCache[id] || ''
const chainPromptSaving = reactive({})
async function saveChainPrompt(shotId) {
  if (chainPromptSaving[shotId]) return
  const text = String(chainPromptDraft[shotId] ?? '').trim()
  if (!text) { ElMessage.warning('提示词为空——空文本不落盘（要移除请到导演台处理）'); return }
  chainPromptSaving[shotId] = true
  try {
    await api.h3PromptSet(task.value.pid, shotId, text)
    chainPromptCache[shotId] = text
    ElMessage.success(`${shotId} 已保存为该镜默认——本次/链式生成自动取用`)
  } catch (e) {
    notifyError(e, `${shotId} 保存提示词失败`)
  } finally { chainPromptSaving[shotId] = false }
}
watch(() => task.value && task.value.type === 'video-chain', v => { if (v) ensureChainPrompts() }, { immediate: true })

/* ---------- 校验（预览/校验与确认共用；error 禁确认，warn 提示） ---------- */
const issues = computed(() => {
  const t = task.value
  if (!t || loadErr.value) return []
  const out = []
  if (t.type === 'image') {
    if (saveMode.value === 'default' && !form.positive.trim())
      out.push({ level: 'error', text: '「保存为默认」需要非空正向提示词（后端 CONFIG 校验）' })
    if (!form.positive.trim() && !(t.asset && t.asset.prompt))
      out.push({ level: 'error', text: '正向提示词为空且契约没有默认 prompt——无法生成' })
    if (!form.positive.trim() && (t.asset && t.asset.prompt))
      out.push({ level: 'info', text: '正向词留空：本次使用契约默认 prompt' })
  } else if (t.type === 'llm') {
    if (!spec.value) out.push({ level: 'error', text: '提交规格未加载，无法下发' })
    if (form.instruction.trim())
      out.push({ level: 'ok', text: '补充指令以 params.director_note 下发（追加 user prompt 尾部独立小节，规则原文/契约/权威块不动）' })
  } else if (t.type === 'video') {
    const s = planShot.value
    if (!s) out.push({ level: 'error', text: '镜头不在 h3plan 中' })
    else {
      if (s.overLimit) out.push({ level: 'error', text: `段时长 ${s.seconds}s 超单镜上限 ${maxSeconds.value}s——先在分镜调整该段切镜（出生设定全链只读）` })
      if (Number(form.seconds) > maxSeconds.value) out.push({ level: 'error', text: `时长 ${form.seconds}s 超单镜上限 ${maxSeconds.value}s` })
      // 首帧降级定稿：缺关键帧不再视为错误——直接模式 info 提示；只有续接上段的锚点缺失是真实 error
      if (form.mode === 'chain') {
        if (!prevShotInfo.value) out.push({ level: 'error', text: '本集第一段没有上段可续接——请用直接模式生成' })
        else if (!prevShotInfo.value.videoExists) out.push({ level: 'error', text: `上段成片不存在：videos/${prevShotInfo.value.shotId}.mp4（先生成上一段，或改用直接模式）` })
      } else if (!s.keyframeFile) {
        out.push({ level: 'info', text: '没有镜头参考图：会用人物、场景设定图直接生成（也可以先补一张）' })
      }
    }
  } else if (t.type === 'video-chain') {
    if (!selectedCount.value) out.push({ level: 'error', text: '未选择任何段' })
    // 首段缺关键帧=中性说明（已在中栏 info 块展示），不再进 error 校验；真实 error 只留超上限
    const over = chainShots.value.filter(s => isSelected(s.shotId) && s.overLimit)
    if (over.length) out.push({ level: 'error', text: `选中段含超上限段：${over.map(s => s.shotId).join('、')}` })
  }
  return out
})
const hasError = computed(() => issues.value.some(i => i.level === 'error'))
const confirmDisabled = computed(() => running.value || !!loadErr.value || hasError.value
  || (task.value && task.value.type === 'llm' && !spec.value && task.value.runMode !== 'pipeline'))

/* ---------- 单镜两模式（直接生成 / 续接上段）：续接仅在上段有成片时可选 ---------- */
const chainDisabled = computed(() => {
  if (!prevShotInfo.value) return true                       // 本集第一段：无上段
  return !prevShotInfo.value.videoExists                     // 上段无成片：禁用 + 原因
})
const chainBlockReason = computed(() => {
  if (!prevShotInfo.value) return '本集第一段：没有上段可续接'
  if (!prevShotInfo.value.videoExists) return `上段成片缺失：videos/${prevShotInfo.value.shotId}.mp4`
  return ''
})

/* ---------- 最终编译预览 ---------- */
const composedSystemPrompt = computed(() => {
  // 导演补充指令走 params.director_note（追加 user 尾部、规则原文不退位）——
  // 系统提示词保持默认本体；此处仅作预览展示「默认系统提示词（未改动）+ 指令分节」
  const ins = form.instruction.trim()
  if (!ins) return ''
  return (sysDefault.value ? sysDefault.value + '\n\n' : '') + '【导演补充指令（本次生成有效）】\n' + ins
})
const videoWH = computed(() => {
  const [w, h] = String(form.size || '256x448').split('x').map(n => parseInt(n, 10))
  return { width: w > 0 ? w : 256, height: h > 0 ? h : 448 }
})
const previewRows = computed(() => {
  const t = task.value
  if (!t) return []
  const wb = saveMode.value === 'default' ? '保存为默认（写回契约）' : '本次使用（不写回正式数据）'
  if (t.type === 'image') {
    return [
      { k: '最终正向', v: form.positive.trim() || `（契约默认）${(t.asset && t.asset.prompt) || ''}`, pre: true },
      { k: '画幅', v: `${form.ratio}（契约 ${RATIO_DEFAULT[t.kind]}）` },
      { k: '数量 / seed', v: `${form.count} 张 / ${form.seedImg ?? '自动'}` },
      { k: '采样', v: 'H3 固定 6 步 / cfg 1（服务冻结图内置，不可调）' },
      { k: '写回语义', v: wb },
      { k: '发送端点', v: 'POST /api/imgqueue/run（job 化）', mono: true },
    ]
  }
  if (t.type === 'llm') {
    const rows = [
      { k: '提交', v: `${t.unitId}${t.runMode === 'pipeline' ? '（流水线阶段 job：确认后由流水线页 startJob）' : '（单提交重跑）'}` },
      { k: '最终系统提示词', v: composedSystemPrompt.value || '（默认——不追加指令）', pre: true },
      { k: '规则原文 / schema', v: '原样下发，本次不可改（受保护）' },
    ]
    if (t.runMode !== 'pipeline') rows.push({ k: '调用次数', v: `${form.countLlm} 次独立调用（串行，互不共享上下文）` })
    rows.push({ k: '写回语义', v: t.runMode === 'pipeline' ? '补充指令只随本次 job 下发' : wb })
    return rows
  }
  if (t.type === 'video') {
    return [
      { k: '时长', v: `${form.seconds}s（分镜 ${planShot.value ? planShot.value.seconds : '—'}s / 上限 ${maxSeconds.value}s）` },
      { k: '尺寸', v: `${videoWH.value.width}×${videoWH.value.height}` },
      { k: '生成方式', v: form.mode === 'chain'
          ? `续接上一视频段——上段 ${prevShotInfo.value ? prevShotInfo.value.shotId : ''} 尾帧锚定（22 帧）`
          : '直接生成——人物/场景参考 + 镜头提示词（无需单独生成图片）' },
      { k: '关键帧（可选）', v: (planShot.value && planShot.value.keyframeFile) ? shortFile(planShot.value.keyframeFile) : '未生成（可选锚定，不影响生成）' },
      { k: 'seed', v: form.seedVid ?? '自动' },
      { k: '写回语义', v: `${wb}（prompt 覆盖只随本次生成；${saveMode.value === 'default' ? '已选保存为该镜默认' : '保存为该镜默认请点「保存为默认」'}）` },
      { k: '发送端点', v: 'POST /api/storyboard/…/h3video/' + t.shotId + '（job 化）', mono: true },
    ]
  }
  return [
    { k: '段序列', v: chainShots.value.filter(s => isSelected(s.shotId)).map(s => `${s.shotId}(${s.seconds}s)`).join(' → ') || '（未选择）', pre: true },
    { k: '尺寸', v: `${videoWH.value.width}×${videoWH.value.height}` },
    { k: '锚点依赖', v: '首段=首帧图锚定；后段=上段产物尾帧（自动）' },
    { k: '发送端点', v: 'POST /api/storyboard/…/h3video-chain（job 化）', mono: true },
  ]
})
const payloadJson = computed(() => {
  const t = task.value
  if (!t) return ''
  const { width, height } = videoWH.value
  try {
    if (t.type === 'image') return JSON.stringify({
      project: t.pid, kind: t.kind, id: t.aid,
      positive: form.positive.trim() || null,
      ratio: form.ratio || null, seed: form.seedImg, count: form.count,
    }, null, 1)
    if (t.type === 'llm') {
      if (t.runMode === 'pipeline') return JSON.stringify({ kind: 'pipeline', project: t.pid, params: { stage: t.unitId, ...(composedSystemPrompt.value ? { system_prompt: composedSystemPrompt.value } : {}) } }, null, 1)
      return JSON.stringify({ params: { ...(composedSystemPrompt.value ? { system_prompt: composedSystemPrompt.value } : {}), ...(form.temperature != null ? { temperature: form.temperature } : {}), ...(form.maxTokens != null ? { max_tokens: form.maxTokens } : {}) } }, null, 1)
    }
    if (t.type === 'video') return JSON.stringify({
      seconds: form.seconds, width, height, lowvram: form.lowvram, chain: form.mode === 'chain',
      prev_shot: form.mode === 'chain' && prevShotInfo.value ? prevShotInfo.value.shotId : undefined,
      seed: form.seedVid, prompt: form.prompt.trim() || null,
    }, null, 1)
    return JSON.stringify({
      shot_ids: chainShots.value.filter(s => isSelected(s.shotId)).map(s => s.shotId),
      width, height, chain: true, concat: form.concat, lowvram: form.lowvram,
    }, null, 1)
  } catch { return '' }
})

/* ---------- PromptDiff（交付 3）：契约默认 vs 本次生效值 逐行差异（手写 LCS，无外部库）。
 *  对齐规则：LCS 公共行保留；相邻 删+增 配对成「修改行」（黄），单独删=红、单独增=绿；
 *  本次生效值 = form.positive（留空 = 契约默认，与确认生成的下发语义一致，空值不进差异）。 ---------- */
function diffLines(aText, bText) {
  const a = String(aText || '').replace(/\r\n/g, '\n').split('\n')
  const b = String(bText || '').replace(/\r\n/g, '\n').split('\n')
  const n = a.length
  const m = b.length
  const dp = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }
  const rows = []
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) { rows.push({ t: 'same', text: a[i], a: i + 1, b: j + 1 }); i++; j++ }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { rows.push({ t: 'del', text: a[i], a: i + 1 }); i++ }
    else { rows.push({ t: 'add', text: b[j], b: j + 1 }); j++ }
  }
  while (i < n) { rows.push({ t: 'del', text: a[i], a: i + 1 }); i++ }
  while (j < m) { rows.push({ t: 'add', text: b[j], b: j + 1 }); j++ }
  for (let k = 0; k < rows.length - 1; k++) {
    const c = rows[k]
    const d2 = rows[k + 1]
    if ((c.t === 'del' && d2.t === 'add') || (c.t === 'add' && d2.t === 'del')) {
      c.t = 'chg'; d2.t = 'chg'; k++
    }
  }
  return rows
}
const promptDiff = computed(() => {
  const t = task.value
  if (!t || t.type !== 'image' || !previewOn.value) return null
  const base = String(contractBase.positive || '').replace(/\r\n/g, '\n')
  const cur = String(form.positive || '').replace(/\r\n/g, '\n')
  const eff = cur.trim() ? cur : base          // 留空 = 契约默认
  if (eff === base) return { same: true }
  return { same: false, rows: diffLines(base, eff) }
})

/* ---------- 规则原文摘要（LLM 表单只读区） ---------- */
const rulesFull = computed(() => {
  const rt = (spec.value && spec.value.rules_text) || {}
  return Object.entries(rt).map(([name, text]) => `===== ${name} =====\n${text}`).join('\n\n') || '（无规则文件）'
})
const rulesSummary = computed(() => {
  const rt = (spec.value && spec.value.rules_text) || {}
  const first = Object.values(rt)[0] || ''
  const lines = String(first).split('\n').filter(l => l.trim()).slice(0, 6)
  return lines.join('\n') || '（空）'
})
const ruleNames = computed(() => Object.keys((spec.value && spec.value.rules_text) || {}).join('、') || '—')
const ruleLines = computed(() => {
  const rt = (spec.value && spec.value.rules_text) || {}
  return Object.values(rt).reduce((t, x) => t + String(x).split('\n').length, 0)
})
const schemaText = computed(() => {
  const sc = spec.value && spec.value.schema
  if (sc == null) return '（该提交未声明 schema）'
  try { return JSON.stringify(sc, null, 2) } catch { return String(sc) }
})

/* ---------- 按钮行 ---------- */
const saveDefaultBlocked = computed(() => {
  const t = task.value
  if (!t) return true
    if (t.type === 'image') return !form.positive.trim()
  if (t.type === 'llm') return false
  if (t.type === 'video') return !form.prompt.trim()          // 该镜默认提示词保存需要非空
  return true                                                  // 链式无单镜默认可保存
})
const confirmLabel = computed(() => {
  const t = task.value
  if (!t) return '确认生成'
  if (running.value) return '执行中…'
  if (t.type === 'image') return `确认生成 ${form.count} 个候选`
  if (t.type === 'llm') return t.runMode === 'pipeline' ? '确认执行（启动阶段 job）'
    : `确认执行（${form.countLlm} 次独立调用）`
  if (t.type === 'video') return '确认生成视频段'
  return `确认链式生成 ${selectedCount.value} 段`
})

function pickSaveDefault() {
  const t = task.value
  const scope = t.type === 'image'
    ? `把当前正向/负向提示词写回 ${KIND_LABEL[t.kind]} ${t.aid} 的契约条目（assetSetPrompt），后续生成默认使用。`
    : t.type === 'llm'
      ? '把「默认系统提示词 + 补充指令」保存为该提交的微调默认（projects/_overrides/），此后每次运行生效。'
      : `把当前提示词保存为 ${t.shotId} 的镜默认（h3-prompt.json，edited 标记），链式/单镜生成自动取用。`
  ElMessageBox.confirm(scope + '\n\n本次覆盖不写回正式数据——只有点了「保存为默认」并确认后才落契约。继续？',
    '保存为默认 · 二次确认', { confirmButtonText: '保存为默认', cancelButtonText: '仅本次使用', type: 'warning' })
    .then(() => { saveMode.value = 'default'; ElMessage.success('已切换为「保存为默认」——点「确认生成」时落契约') })
    .catch(() => { saveMode.value = 'session' })
}

/* ---------- 确认生成（唯一执行入口；此前零模型调用） ---------- */
async function doConfirm() {
  const t = task.value
  if (!t || running.value || hasError.value) return
  runError.value = null
  try {
    if (t.type === 'image') await runImage(t)
    else if (t.type === 'llm') await runLlm(t)
    else if (t.type === 'video') await runVideo(t)
    else await runChain(t)
  } catch (e) {
    phase.value = 'error'
    runError.value = errorCopy(e)
    notifyError(e, '生成失败')
  } finally {
    running.value = false
    progressText.value = ''
    progressPct.value = -1
    // 生成成功后表单基线对齐（本次覆盖已被该次运行消费）——关闭时不再弹未保存提示
    if (phase.value === 'done') savedSnap.value = snapForm()
  }
}

/* ---- 图片：runImgQueue（本次覆盖透传）+ 可选 assetSetPrompt 落默认 ---- */

/** 关键帧依赖门数据源（与 Library 同口径）：该切期望引用但设定图缺失的名字列表。
 *  缺参考图 = 服务端按纯文生图编译（无一致性锚定）——如实提示，不静默降级。 */
function frameMissingRefs(fid) {
  const f = (library.frames || []).find(x => x.id === fid)
  if (!f) return []
  const miss = []
  if (f.sceneId) {
    const s = (library.scenes || []).find(x => x.id === f.sceneId)
    if (!s || !(s.image && s.image.file)) miss.push(`场景 ${f.sceneId}`)
  }
  for (const cid of (f.characters || [])) {
    const c = (library.characters || []).find(x => x.id === cid || x.name === cid)
    if (!c || !(c.image && c.image.file)) miss.push(`人物 ${cid}`)
  }
  return miss
}

async function runImage(t) {
  // 关键帧依赖门（2026-11-28）：缺参考图 → 明确列出 + 二次确认（生成台是单卡生成唯一执行入口）
  if (t.kind === 'frame') {
    const miss = frameMissingRefs(t.aid)
    if (miss.length) {
      try {
        await ElMessageBox.confirm(
          `该镜引用的设定图缺失：${miss.join('、')}。\n\n缺参考图将按纯文生图生成——人物/场景外观没有一致性锚定，与最终设定图风格可能不一致。建议先到资料库补齐设定图。仍要现在生成吗？`,
          '关键帧缺少参考图', {
            confirmButtonText: '仍要生成（没有参考图）', cancelButtonText: '取消', type: 'warning',
          })
      } catch { return }
    }
  }
  if (saveMode.value === 'default') {
    await api.assetSetPrompt(t.pid, t.kind, t.aid, form.positive.trim())
    ElMessage.success(`已保存为 ${KIND_LABEL[t.kind]} ${t.aid} 的契约默认提示词`)
  }
  // 后端 running 任务防呆（2026-11-28）：引擎串行（MEDIA_GPU_BUSY）——后端 job 随页面刷新还活着，
  // 前端不知道；有在跑的 imgqueue 任务时先劝退。
  try {
    const r0 = await api.jobs(t.pid, 10)
    const run = (r0.jobs || []).find(j => j.status === 'running' && j.kind === 'imgqueue')
    if (run) {
      ElMessage.warning(`后端还有生图任务在跑（${run.progress?.detail || '进行中'}）——等它结束或先停止再发起`)
      return
    }
  } catch { /* 后端不可达：放行（会诚实失败） */ }
  running.value = true
  phase.value = 'running'
  progressText.value = '图片生成排队中…'
  tickProgress._t0 = Date.now()
  const mentionRefs = parseMentionRefs(form.positive)      // @ 引用 → 显式参考（后端置于自动派生前）
  const r = await api.runImgQueue(t.pid, t.kind, {
    id: t.aid,
    positive: stripMentionGlyphs(form.positive, mentionRefs).trim() || null,   // @ 永不发给模型
    ratio: form.ratio || null,
    seed: form.seedImg,
    count: form.count,
    megapixels: form.mpImg === '' ? null : form.mpImg,   // ''=项目出生设定
    refs: mentionRefs,
  })
  const job = await pollJob(r.job_id, j => tickProgress(j, '图片生成'))
  if (job.status === 'error') throw job.error || { code: 'INTERNAL', hint: '引擎执行失败' }
  jobResult.value = job.result || {}
  phase.value = 'done'
  const item = ((job.result || {}).results || []).find(x => x.id === t.aid)
  if (item && item.ok) {
    // store 局部回填（file=最新一张 + 全部候选 append 历史链）→ 两页 reactive 立即反映
    updateAsset(t.kind, t.aid, { file: item.file, historyAdd: item.history })
    ElMessage.success(`${t.aid} 出图 ${imgCandidates.value.length} 张完成——请在候选区挑选「设为当前」`)
    emit('done', { type: 'image', kind: t.kind, aid: t.aid })
  } else {
    ElMessage.warning('生成结束但没有成功产物（失败明细见后端日志 logs/wb.log）')
  }
}

/* ---- LLM：pipeline 模式 emit 交还流水线页；submission 模式 N 次独立调用 ---- */
async function runLlm(t) {
  const ins = form.instruction.trim()          // 导演补充指令 → params.director_note（规则原文不退位，§3.5）
  if (t.runMode === 'pipeline') {
    // 预览/确认模式：用户确认才 startJob——job 流仍在流水线页（不改变现有流）
    emit('pipeline-confirm', { stage: t.unitId, director_note: ins || undefined })
    visible.value = false
    return
  }
  if (saveMode.value === 'default' && sysDefault.value) {
    // 保存为默认：只保存系统提示词本体（指令是本次语义，不写回微调默认）
    await api.submissionsSpecSave({ submission_id: t.unitId, system_prompt: sysDefault.value, rules_overrides: {} })
    ElMessage.success(`已保存为 ${t.unitId} 的系统提示词微调默认`)
  }
  running.value = true
  phase.value = 'running'
  llmRunTotal.value = form.countLlm
  llmRuns.value = []
  for (let i = 1; i <= form.countLlm; i++) {
    progressText.value = `第 ${i}/${form.countLlm} 次独立调用（串行）`
    progressPct.value = Math.round(((i - 1) / form.countLlm) * 100)
    try {
      const params = {}
      if (ins) params.director_note = ins
      if (form.temperature != null) params.temperature = form.temperature
      if (form.maxTokens != null) params.max_tokens = form.maxTokens
      const r = await api.submissionRun(t.pid, t.unitId, params)
      const job = await pollJob(r.job_id, j => tickProgress(j, `提交 ${t.unitId}`))
      if (job.status === 'error') {
        llmRuns.value.push({ i, ok: false, error: job.error })
        runError.value = errorCopy(job.error || {})
        phase.value = 'error'
        notifyError(job.error || {}, `第 ${i} 次调用失败`)
        return
      }
      llmRuns.value.push({ i, ok: true, result: job.result })
    } catch (e) {
      llmRuns.value.push({ i, ok: false, error: e })
      runError.value = errorCopy(e)
      phase.value = 'error'
      notifyError(e, `第 ${i} 次调用失败`)
      return
    }
  }
  phase.value = 'done'
  ElMessage.success(`${t.unitId} 完成 ${form.countLlm} 次独立调用`)
  emit('done', { type: 'llm', unitId: t.unitId })
}

/* ---- 切级生成（2026-11-29）：清单加载 / 单切生成（job 轮询）/ 段重拼 ---- */
const cutInfo = ref({ cuts: [], mode: 'whole', dirty: false, concatOk: false, totalSeconds: 0 })
const cutBusy = ref(0)
const cutConcat = ref(false)
async function loadCuts(t) {
  const d = await api.h3Cuts(t.pid, t.shotId)
  cutInfo.value = d
}
const canConcat = computed(() => cutInfo.value.cuts.length > 0
  && cutInfo.value.cuts.every(c => c.exists)
  && (cutInfo.value.dirty || !cutInfo.value.concatOk))
async function genCut(c) {
  const t = task.value
  cutBusy.value = c.idx
  try {
    const { width, height } = videoWH.value
    const r = await api.runH3Cut(t.pid, t.shotId, c.idx, {
      width, height, seed: form.seedVid,
      aspect_ratio: form.vAspect || undefined, megapixels: form.vMp === '' ? null : (form.vMp || undefined),
      workflow: form.vPlan || undefined,     // ''=跟随设置页默认（工作流档案）
    })
    const job = await pollJob(r.job_id, j => tickProgress(j, `镜头 ${String(c.idx).padStart(2, '0')}`))
    if (job.status === 'error') throw job.error || { code: 'INTERNAL', hint: '镜头生成失败' }
    ElMessage.success(`${t.shotId}-c${String(c.idx).padStart(2, '0')} 已生成（${job.result?.anchored ? '接上一段结尾' : '单独生成'}）`)
    await loadCuts(t)
    emit('done', { type: 'video', shotId: t.shotId, cut: c.idx })
  } catch (e) {
    ElMessage.error((e && (e.message || e.hint)) || '切级生成失败')
  } finally { cutBusy.value = 0 }
}
async function concatSeg() {
  const t = task.value
  cutConcat.value = true
  try {
    await api.h3Concat(t.pid, t.shotId)
    ElMessage.success(`${t.shotId} 段重拼完成（${cutInfo.value.cuts.length} 切拼接）`)
    await loadCuts(t)
    emit('done', { type: 'video', shotId: t.shotId })
  } catch (e) {
    ElMessage.error((e && (e.message || e.hint)) || '段重拼失败')
  } finally { cutConcat.value = false }
}

/* ---- 单镜 H3：runH3Shot（本次覆盖透传）+ 可选 h3PromptSet 落该镜默认 ---- */
async function runVideo(t) {
  if (saveMode.value === 'default' && form.prompt.trim()) {
    await api.h3PromptSet(t.pid, t.shotId, form.prompt.trim())
    ElMessage.success(`已保存为 ${t.shotId} 的镜默认提示词（h3-prompt.json，edited 标记）`)
  }
  running.value = true
  phase.value = 'running'
  progressText.value = `生成 ${t.shotId} 排队中（单段数分钟）…`
  const { width, height } = videoWH.value
  const r = await api.runH3Shot(t.pid, t.shotId, {
    seconds: form.seconds, width, height, lowvram: form.lowvram,
    chain: form.mode === 'chain', prevShot: form.mode === 'chain' && prevShotInfo.value ? prevShotInfo.value.shotId : undefined,
    seed: form.seedVid, prompt: form.prompt.trim(),
    aspect_ratio: form.vAspect || undefined,             // ''=项目出生设定
    megapixels: form.vMp === '' ? null : (form.vMp || undefined),
    workflow: form.vPlan || undefined,                   // ''=跟随设置页默认（工作流档案）
  })
  const job = await pollJob(r.job_id, j => tickProgress(j, `生成视频 ${t.shotId}`))
  if (job.status === 'error') throw job.error || { code: 'INTERNAL', hint: '引擎执行失败' }
  jobResult.value = job.result || {}
  phase.value = 'done'
  ElMessage.success(`${t.shotId} 视频段已生成（videos/${t.shotId}.mp4）`)
  refreshLibraryQuiet(t.pid)
  emit('done', { type: 'video', shotId: t.shotId })
}

/* ---- 链式 H3：runH3Chain（按分镜顺序，每段各自 seconds） ---- */
async function runChain(t) {
  running.value = true
  phase.value = 'running'
  const ids = chainShots.value.filter(s => isSelected(s.shotId)).map(s => s.shotId)
  progressText.value = `连续生成 ${ids.length} 段（第 1 段数分钟起步）…`
  const { width, height } = videoWH.value
  const r = await api.runH3Chain(t.pid, ids, { width, height, lowvram: form.lowvram, concat: form.concat,
    aspect_ratio: form.vAspect || undefined, megapixels: form.vMp === '' ? null : (form.vMp || undefined),
    workflow: form.vPlan || undefined })
  const job = await pollJob(r.job_id, j => tickProgress(j, '连续生成视频'))
  if (job.status === 'error') throw job.error || { code: 'INTERNAL', hint: '引擎执行失败' }
  jobResult.value = job.result || {}
  const res = jobResult.value
  phase.value = 'done'
  if (res.ok) ElMessage.success(`链式完成：${ids.length} 段全部落 videos/`)
  else ElMessage.warning(`链式在 ${(res.error && res.error.failedShot) || '—'} 断点即停（已产出段保留）`)
  refreshLibraryQuiet(t.pid)
  emit('done', { type: 'video-chain', ep: t.ep, shots: ids })
}

/* ---------- 进度打点 / 结果区辅助 ---------- */
function tickProgress(job, label) {
  const pr = job && job.progress
  if (pr && pr.total) progressPct.value = Math.min(100, Math.round(((pr.done || 0) / pr.total) * 100))
  else progressPct.value = -1
  // #7：单条目 job（1/1 静止）→ 诚实的不确定态：显示已耗时（模型采样无中间进度）
  if (pr && pr.total === 1 && (pr.done || 0) <= 1) {
    const secs = Math.round((Date.now() - (tickProgress._t0 || (tickProgress._t0 = Date.now()))) / 1000)
    progressText.value = `${label} · ${pr.detail || pr.step || '模型采样中'}（采样无中间进度 · 已 ${secs}s）`
    return
  }
  tickProgress._t0 = null
  progressText.value = `${label} · ${(pr && (pr.step || pr.detail)) || '执行中'}${pr && pr.total ? ` ${pr.done || 0}/${pr.total}` : ''}`
}
const imgCandidates = computed(() => {
  // runImgQueue count>1：results=[{id, ok, file, history:[本次新增 N 条]}]——history 即本次候选
  const t = task.value
  if (!t || t.type !== 'image') return []
  const item = (((jobResult.value || {}).results) || []).find(x => x.id === t.aid)
  if (!item) return []
  return (item.history && item.history.length ? item.history : [{ file: item.file, seed: item.seed }]).filter(c => c && c.file)
})
const videoResult = computed(() => (jobResult.value && jobResult.value.ok ? jobResult.value : null))
const chainVideoResults = computed(() => ((jobResult.value && jobResult.value.results) || []))
const chainError = computed(() => (jobResult.value && jobResult.value.error) || null)

/* ---------- 候选「设为当前」（图片）：assetSetFile 持久化 + store 回填 ---------- */
async function setCurrentCandidate(c) {
  const t = task.value
  if (!t || !c.file) return
  settingCurrent.value = c.file
  try {
    await api.assetSetFile(t.pid, t.kind, t.aid, c.file)
    restoreAssetVersion(t.kind, t.aid, c)
    ElMessage.success(`已设为当前：${shortFile(c.file)}`)
  } catch (e) {
    notifyError(e, '设为当前失败')
  } finally {
    settingCurrent.value = ''
  }
}

/* ---------- Prompt 模板（另存为模板 / 从模板载入，§0.1-4） ----------
 * 模板是独立副本（scope=project 跟随项目 / global 跨项目），与「保存为默认」互不影响：
 * 载入只把模板 body 填进可编辑的 prompt 字段，写回语义仍由 本次使用/保存为默认 决定。 */
const templates = ref([])
const templatesLoading = ref(false)
const tplPick = ref('')
const canTemplate = computed(() => {
  const t = task.value
  return !!t && (t.type === 'image' || t.type === 'llm')
})
const tplTaskType = computed(() => (task.value && task.value.type === 'image') ? 'image' : 'llm')

async function loadTemplateList() {
  if (!canTemplate.value) return
  templatesLoading.value = true
  try {
    const d = await api.templates(task.value.pid || undefined, tplTaskType.value)
    templates.value = (d && d.templates) || []
  } catch { templates.value = [] } finally { templatesLoading.value = false }
}

async function saveAsTemplate() {
  const t = task.value
  if (!t || !canTemplate.value) return
  const body = t.type === 'image' ? form.positive.trim() : form.instruction.trim()
  if (!body) {
    ElMessage.warning(t.type === 'image'
      ? '正向提示词为空——先填再另存为模板' : '导演补充指令为空——先填再另存为模板')
    return
  }
  let name = ''
  try {
    const r = await ElMessageBox.prompt(
      t.type === 'image' ? '把当前正向提示词保存为模板（独立副本，不改契约、不改默认）：'
        : '把当前导演补充指令保存为模板（独立副本，不改微调默认）：',
      '另存为模板', { confirmButtonText: '保存模板', cancelButtonText: '取消',
                      inputPlaceholder: '模板名（如：夜戏冷色调 / 悬念钩子风格）', inputValue: '' })
    name = String(r.value || '').trim()
  } catch { return }
  if (!name) { ElMessage.warning('模板名不能为空'); return }
  try {
    await api.templateSave(t.pid || undefined, {
      name, body, task_type: tplTaskType.value,
      task_role: t.type === 'image' ? 'image_generator' : 'script_writer',
      note: `来源：${t.title || t.unitId || t.aid || ''}（${new Date().toLocaleString()}）`,
      scope: 'project',
    })
    ElMessage.success(`模板已保存：${name}（project 级，载入只填 prompt 字段）`)
    loadTemplateList()
  } catch (e) { notifyError(e, '保存模板失败') }
}

function loadTemplate(id) {
  if (!id) return
  const t = templates.value.find(x => x.id === id)
  if (!t) return
  if (task.value && task.value.type === 'image') form.positive = String(t.body || '')
  else if (task.value && task.value.type === 'llm') form.instruction = String(t.body || '')
  ElMessage.success(`已载入模板「${t.name}」——写回语义不变（仍是本次覆盖，点「保存为默认」才落契约）`)
}

/* ---------- 「以此配置重新生成」：候选 → 按本次请求参数 + 候选 seed 预填 ----------
 * （快照通道随 generation sessions 退役；预填只改编辑区，点「生成」才排队） */
async function regenFrom(c) {
  const t = task.value
  if (!t || t.type !== 'image') return
  applyRegenPrefill({ positive: form.positive, seed: c.seed ?? null, count: 1 })
}
function applyRegenPrefill({ positive, seed, count }) {
  form.positive = positive || ''
  form.seedImg = seed ?? null
  form.count = count || 1
  phase.value = 'edit'
  previewOn.value = false
  saveMode.value = 'session'
  running.value = false
  runError.value = null
  jobResult.value = null
  progressText.value = ''
  progressPct.value = -1
  ElMessage.info('已按该候选的配置预填（改完点「生成」才排队）')
}

function llmResultBrief(result) {
  if (!result) return '完成'
  if (result.stages) return `stages: ${result.stages.join(' → ')}`
  if (result.ok) return '产物已落盘'
  return JSON.stringify(result).slice(0, 120)
}
function shortFile(f) {
  return String(f || '').replace(/\\/g, '/').split('/').pop()
}
</script>

<style scoped>
/* ---- 切级生成列表 ---- */
.cut-list { display: flex; flex-direction: column; gap: 6px; margin-top: 6px; }
.cut-row { display: flex; align-items: center; gap: 10px; padding: 6px 10px;
           border: 1px solid var(--el-border-color-lighter); border-radius: 8px;
           background: var(--el-fill-color-lighter); }
.cut-idx { font-size: 12px; font-weight: 700; color: var(--el-text-color-primary); flex: 0 0 34px; }
.cut-meta { font-size: 12px; flex: 1; min-width: 0; }
.cut-row .el-button { margin-left: auto; }
/* 批注转返工直指单切：目标切高亮（cfg.cutIdx，2026-11-29） */
.cut-row.cut-hit { border-color: var(--el-color-warning); box-shadow: 0 0 0 1px var(--el-color-warning-light-5) inset; background: var(--el-color-warning-light-9); }

<style scoped>
/* ---- 生成台就地 AI 优化 / 译文查看 ---- */
.gw-trans-view { border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 8px; background: var(--el-fill-color-lighter); }
.gw-trans-pre { margin: 0; white-space: pre-wrap; word-break: break-word; font-size: 12px; line-height: 1.6; max-height: 260px; overflow: auto; font-family: inherit; }
.gw-diff-cols { display: flex; gap: 12px; }
.gw-diff-col { flex: 1; min-width: 0; }
/* ---- 三栏布局（方案 §2.2）：左=上下文 / 中=Prompt 编辑 / 右=模型与参数 ---- */
.gw-body { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.gw-loaderr { margin-bottom: 12px; }
.gw-cols {
  flex: 1; min-height: 0; display: grid;
  grid-template-columns: 270px minmax(0, 1fr) 292px;
  gap: 14px; align-items: stretch; overflow: hidden;
}
.gw-col { overflow: auto; min-height: 0; padding-right: 4px; }
.gw-left, .gw-right {
  background: var(--el-fill-color-lighter); border: 1px solid var(--el-border-color-light);
  border-radius: 10px; padding: 12px;
}
.gw-col-title { font-size: 13px; font-weight: 700; color: var(--el-text-color-regular); margin-bottom: 10px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.gw-col-title .dim { font-weight: 400; }
.dim { color: var(--el-text-color-secondary); font-size: 12px; }
.mono { font-family: var(--wb-font-heading); }

/* 左栏上下文行 */
.ctx-row { margin-bottom: 10px; }
.ctx-label { font-size: 11px; letter-spacing: 1px; color: var(--el-text-color-placeholder); margin-bottom: 3px; }
.ctx-value { font-size: 12.5px; line-height: 1.6; color: var(--el-text-color-regular); word-break: break-all; }
.ctx-value.prot { color: var(--el-text-color-secondary); }
.prot-tag { margin-right: 5px; vertical-align: -2px; }
.clamp6 { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 6; overflow: hidden; }

/* 中栏表单 */
.f-label { font-size: 12px; color: var(--el-text-color-regular); margin: 10px 0 5px; }
/* 应用到全部：独占一行、通栏、虚线弱化（2026-11-30 用户反馈按钮挤在下面像标签） */
.apply-all-btn {
  width: 100%;
  margin: 8px 0 0;
  border-style: dashed;
  justify-content: center;
  font-size: 12px;
}
.apply-all-btn + .apply-all-btn { margin-top: 6px; }
.f-label .dim { margin-left: 6px; }
.f-hint { font-size: 11.5px; line-height: 1.6; color: var(--el-text-color-placeholder); margin-top: 4px; }
.f-hint .remember-ck { margin-left: 10px; height: auto; }
.f-hint .remember-ck :deep(.el-checkbox__label) { font-size: 11.5px; color: var(--el-text-color-placeholder); padding-left: 4px; }
.prot-block {
  margin-top: 12px; padding: 9px 11px; border: 1px dashed var(--el-border-color);
  border-radius: 8px; background: rgba(148, 163, 184, 0.06);
}
.prot-head { display: flex; align-items: center; gap: 7px; font-size: 11.5px; color: var(--el-text-color-secondary); flex-wrap: wrap; }
.prot-head .fold-link { margin-left: auto; font-size: 11.5px; }
.prot-text { margin: 6px 0 0; font-size: 12px; line-height: 1.7; color: var(--el-text-color-secondary); white-space: pre-wrap; word-break: break-all; }
.prot-text.clamp3 { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; overflow: hidden; }
.prot-pre {
  margin: 6px 0 0; padding: 8px 10px; font-size: 11px; line-height: 1.6; max-height: 240px; overflow: auto;
  color: var(--el-text-color-secondary); font-family: var(--wb-font-heading);
  background: rgba(255, 255, 255, 0.03); border-radius: 6px; white-space: pre-wrap; word-break: break-all;
}
.gw-note { margin-top: 10px; }
.gw-loading { padding: 20px 4px; }

/* 单镜视频上下文 */
.vctx { margin-bottom: 4px; padding: 9px 11px; border: 1px dashed var(--el-border-color); border-radius: 8px; background: rgba(148, 163, 184, 0.06); }
.vctx-row { display: flex; align-items: flex-start; gap: 7px; font-size: 12px; line-height: 1.7; margin-bottom: 4px; flex-wrap: wrap; }
.vctx-row:last-child { margin-bottom: 0; }
.acting-checklist { margin-top: 6px; }
.acting-checklist summary { color: var(--el-text-color-secondary); }
.acting-checklist .ac-body { margin-top: 5px; line-height: 1.75; font-size: 12px; }
.vctx-k { flex: 0 0 62px; color: var(--el-text-color-placeholder); font-size: 11px; letter-spacing: 1px; }
.vctx-warn { flex: 1; min-width: 220px; padding: 5px 9px; }
.vctx-warn :deep(.el-alert__title) { font-size: 11.5px; line-height: 1.5; }
/* 两模式 radio（直接生成 / 续接上段）+ 关键帧可选辅助行 */
.mode-group { display: flex; flex-direction: column; gap: 8px; align-items: stretch; }
.mode-radio { display: flex !important; align-items: flex-start !important; gap: 8px; height: auto !important; padding: 8px 10px; border: 1px solid var(--el-border-color-lighter); border-radius: 8px; background: var(--el-fill-color-lighter); margin-right: 0 !important; }
.mode-radio :deep(.el-radio__label) { display: block; padding-left: 6px; white-space: normal; line-height: 1.5; }
.mode-name { display: block; font-size: 13px; font-weight: 700; color: var(--el-text-color-primary); }
.mode-desc { display: block; font-size: 11.5px; color: var(--el-text-color-secondary); margin-top: 2px; }
.mode-desc.bad { color: var(--el-text-color-placeholder); }
.kf-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 8px 10px; border: 1px dashed var(--el-border-color); border-radius: 8px; background: rgba(148, 163, 184, 0.06); }
.kf-row .dim { flex: 1; min-width: 160px; }

/* 链式段清单 */
.chain-list { display: flex; flex-direction: column; gap: 6px; max-height: 300px; overflow: auto; padding-right: 4px; }
.chain-item {
  display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 8px; cursor: pointer;
  border: 1px solid var(--el-border-color-lighter); background: var(--el-fill-color-lighter);
  transition: border-color 0.15s ease, background 0.15s ease;
}
.chain-item:hover { border-color: rgba(236, 72, 153, 0.4); }
.chain-item.on { border-color: rgba(37, 99, 235, 0.5); background: rgba(37, 99, 235, 0.07); }
.chain-item.off { opacity: 0.55; cursor: not-allowed; }
.ci-idx { flex: 0 0 20px; height: 20px; display: inline-flex; align-items: center; justify-content: center; border-radius: 5px; background: rgba(236, 72, 153, 0.14); color: var(--el-color-primary-light-3); font-size: 11px; }
.ci-id { font-size: 12px; color: var(--el-text-color-primary); }
.ci-sec { font-size: 12px; color: var(--el-text-color-regular); }

/* 预览块 */
.preview-block { margin-top: 8px; padding-top: 4px; border-top: 1px dashed var(--el-border-color); }
/* PromptDiff（交付 3）：修改=黄 / 删除=红 / 新增=绿，同基准行灰显 */
.diff-same {
  font-size: 12px; color: var(--el-text-color-secondary); padding: 6px 10px; margin: 6px 0;
  border-radius: 6px; background: rgba(34, 197, 94, 0.07); border: 1px solid rgba(34, 197, 94, 0.3);
}
.pv-diff { margin: 8px 0; border: 1px solid var(--el-border-color-lighter); border-radius: 8px; overflow: hidden; }
.diff-head {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 6px 10px; font-size: 12px; background: var(--el-fill-color-light);
  border-bottom: 1px solid var(--el-border-color-lighter);
}
.diff-legend { display: inline-flex; gap: 8px; }
.diff-legend .lg { font-style: normal; font-size: 11px; }
.lg-chg { color: #CA8A04; }
.lg-del { color: #DC2626; }
.lg-add { color: #16A34A; }
.diff-body { max-height: 220px; overflow: auto; }
.diff-row {
  display: flex; align-items: flex-start; gap: 8px; padding: 1px 10px;
  font-size: 11.5px; line-height: 1.65; font-family: var(--wb-font-heading);
}
.diff-mark { flex: 0 0 12px; text-align: center; user-select: none; }
.diff-ln { flex: 0 0 26px; text-align: right; color: var(--el-text-color-placeholder); font-size: 10.5px; user-select: none; }
.diff-text { flex: 1; min-width: 0; white-space: pre-wrap; word-break: break-all; }
.diff-row.d-same { color: var(--el-text-color-secondary); opacity: 0.6; }
.diff-row.d-chg { background: rgba(250, 204, 21, 0.16); color: #A16207; }
.diff-row.d-chg .diff-mark { color: #CA8A04; font-weight: 700; }
.diff-row.d-del { background: rgba(220, 38, 38, 0.14); color: #B91C1C; text-decoration: line-through; }
.diff-row.d-del .diff-mark { color: #DC2626; font-weight: 700; }
.diff-row.d-add { background: rgba(22, 163, 74, 0.13); color: #15803D; }
.diff-row.d-add .diff-mark { color: #16A34A; font-weight: 700; }
.iss-row { font-size: 12px; line-height: 1.6; padding: 3px 8px; border-radius: 6px; margin-bottom: 3px; }
.iss-row.is-error { color: #FCA5A5; background: rgba(220, 38, 38, 0.08); }
.iss-row.is-warn { color: #FBBF24; background: rgba(245, 158, 11, 0.08); }
.iss-row.is-info { color: var(--el-text-color-secondary); background: var(--el-fill-color-light); }
.pv-row { display: flex; gap: 8px; margin-bottom: 7px; align-items: flex-start; }
.pv-k { flex: 0 0 108px; font-size: 11px; letter-spacing: 1px; color: var(--el-text-color-placeholder); line-height: 1.8; }
.pv-v { font-size: 12px; line-height: 1.7; color: var(--el-text-color-regular); word-break: break-all; min-width: 0; }
.pv-v.pre { white-space: pre-wrap; }
.pv-json {
  margin: 0; padding: 8px 10px; font-size: 11px; line-height: 1.6; max-height: 180px; overflow: auto;
  color: var(--el-text-color-secondary); font-family: var(--wb-font-heading);
  background: rgba(255, 255, 255, 0.03); border: 1px solid var(--el-border-color-lighter); border-radius: 6px;
  white-space: pre-wrap; word-break: break-all;
}

/* 右栏 */
.eng-card { padding: 9px 11px; border-radius: 8px; background: rgba(255, 255, 255, 0.03); border: 1px solid var(--el-border-color-lighter); margin-bottom: 6px; }
.eng-row { display: flex; align-items: center; gap: 7px; font-size: 13px; color: var(--el-text-color-primary); }
.eng-sub { font-size: 11px; color: var(--el-text-color-placeholder); margin-top: 3px; padding-left: 15px; }

/* 链式段 Prompt 只读预览（Rev.2.0 §2.8） */
.chain-prompt-preview { margin-top: 10px; border: 1px solid var(--el-border-color-light); border-radius: 8px; padding: 8px 10px; }
.chain-prompt-preview summary { user-select: none; }
.cpp-row { margin: 8px 0; }
.cpp-head { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 4px; display: flex; align-items: center; gap: 8px; }
.cpp-edit :deep(textarea) { font-size: 11px; line-height: 1.5; font-family: var(--wb-font-heading, monospace); }
.cpp-body { margin: 0; max-height: 120px; overflow: auto; font-size: 11px; line-height: 1.5; white-space: pre-wrap;
            background: var(--el-fill-color-light); border-radius: 6px; padding: 6px 8px; color: var(--el-text-color-regular); }
.adv { margin-top: 10px; border-top: 1px dashed var(--el-border-color-light); }
.adv :deep(.el-collapse-item__header) { font-size: 12px; color: var(--el-text-color-regular); background: transparent; border-bottom: none; }
.adv :deep(.el-collapse-item__wrap) { background: transparent; border-bottom: none; }
.adv-row { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--el-text-color-regular); margin-bottom: 8px; }

/* 结果区 */
.gw-results { flex: 0 0 auto; max-height: 34vh; overflow: auto; margin-top: 10px; padding: 10px 12px; border: 1px solid var(--el-border-color-light); border-radius: 10px; background: var(--el-fill-color-lighter); }
.res-running { display: flex; align-items: center; gap: 14px; }
.res-running .el-progress { flex: 1; }
.res-run-text { font-size: 12.5px; color: var(--el-text-color-regular); white-space: nowrap; }
.cand-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 10px; }
.cand-card { display: flex; flex-direction: column; gap: 6px; padding: 8px; border: 1px solid var(--el-border-color-lighter); border-radius: 8px; background: var(--el-bg-color-overlay); }
.cand-card img { width: 100%; aspect-ratio: 9 / 16; object-fit: cover; border-radius: 6px; background: #0D1526; }
.cand-meta { display: flex; flex-direction: column; gap: 1px; font-size: 11px; }
.cand-meta .mono { color: var(--el-text-color-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.res-note { margin-top: 8px; line-height: 1.6; }
.llm-run-list, .chain-res { display: flex; flex-direction: column; gap: 5px; }
.llm-run { display: flex; align-items: center; gap: 8px; font-size: 12.5px; padding: 6px 9px; border-radius: 7px; border: 1px solid var(--el-border-color-lighter); flex-wrap: wrap; }
.llm-run.ok { border-color: rgba(34, 197, 94, 0.4); background: rgba(34, 197, 94, 0.06); }
.llm-run.bad { border-color: rgba(220, 38, 38, 0.4); background: rgba(220, 38, 38, 0.06); }
.vid-card { display: flex; flex-direction: column; gap: 6px; padding: 10px 12px; border: 1px solid rgba(34, 197, 94, 0.4); border-radius: 8px; background: rgba(34, 197, 94, 0.05); }
.vid-row { display: flex; align-items: center; gap: 8px; font-size: 12.5px; flex-wrap: wrap; }
.vid-row .pv-k { flex: 0 0 48px; }

/* 底部按钮行 */
.gw-foot {
  flex: 0 0 auto; display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--el-border-color);
}
.foot-gap { flex: 1; }
.draft-tag { margin-left: 2px; }

@media (max-width: 1100px) {
  .gw-cols { grid-template-columns: 1fr; overflow: auto; }
  .gw-col { overflow: visible; }
}
</style>

<style>
/* 抽屉体在 teleport 层（非 scoped）：铺满高度，让三栏 + 结果区 + 按钮行做满屏布局 */
.gw-drawer .el-drawer__body { padding: 14px 18px; height: 100%; box-sizing: border-box; overflow: hidden; display: flex; flex-direction: column; }
.gw-drawer .el-drawer__header { padding-bottom: 10px; border-bottom: 1px solid var(--el-border-color-light); margin-bottom: 0; }
</style>
