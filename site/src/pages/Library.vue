<template>
  <div class="lib-page" :style="projRatioStyle">
    <div class="wb-page-head">
      <div>
        <div class="wb-title">资料库</div>
        <div class="wb-sub">
          <el-tag size="small" effect="dark" class="proj-tag">{{ library.project.name || '加载中…' }}</el-tag>
          <template v-if="library.phase === 'ready'">
            <span>角色 {{ characters.length }} · 场景 {{ scenes.length }} · 道具 {{ propsData.length }} · 分镜宫格 {{ grids.length }}</span>
            <img v-if="styleAnchor.url" :src="styleAnchor.url" class="anchor-thumb"
                 :title="styleAnchor.text ? '画风锚点已蒸馏为文本（每次出图拼进提示词；锚图只作提炼素材，不进生成参考）' : '画风锚点图仅作提炼素材——点击标签先蒸馏出画风文本'"
                 @click="previewAnchor" />
            <el-tag v-if="styleAnchor.url" size="small"
                    :type="styleAnchor.text ? 'success' : 'warning'" effect="plain"
                    style="cursor:pointer"
                    @click="styleAnchor.text ? previewAnchor() : distillStyle()">{{
              styleAnchor.text ? '画风已固定' : '还没提取画风——点这里提取' }}</el-tag>
            <span v-if="runningLabel" class="run-label">
              <el-icon class="spin"><Loading /></el-icon>{{ runningLabel }}
            </span>
          </template>
        </div>
      </div>
      <div class="wb-actions">
        <el-select :model-value="store.pid" size="small" class="proj-pick"
                   placeholder="选择项目" @change="switchProject">
          <el-option v-for="p in store.list" :key="p" :value="p" :label="p" />
        </el-select>
        <el-button type="primary" :icon="batchState.on || genBusy ? VideoPause : VideoPlay"
                   :loading="batchState.on && batchAbort"
                   :disabled="library.phase !== 'ready' || library.demo"
                   @click="batchState.on ? (batchAbort = true) : (genBusy ? stopGen() : openBatch('all'))">
          {{ batchState.on ? `停止 ${batchState.done}/${batchState.total}` : (genBusy ? '停止生成' : '全部生成') }}
        </el-button>
        <el-button :icon="MagicStick" plain :disabled="library.phase !== 'ready' || !!genBusy || library.demo"
                   @click="openBatch('missing')">补齐缺失</el-button>
        <el-button :icon="Document" plain :disabled="library.phase !== 'ready' || library.demo || !store.pid"
                   title="直接查看/编辑 cast.json / art.json / outline.json（保存前校验 JSON）"
                   @click="openRaw">契约 JSON</el-button>
        <el-button type="primary" plain :icon="ArrowRight"
                   :disabled="library.phase !== 'ready' || !store.pid"
                   @click="$router.push('/arrange/' + store.pid)">前往分镜导演台</el-button>
      </div>
    </div>

    <!-- 后端不可达 + 内置演示项目：诚实横幅（明示是演示数据，不冒充真实档案） -->
    <el-alert v-if="library.phase === 'ready' && library.demo" type="warning" :closable="false" class="demo-banner">
      <template #title>
        <span class="demo-banner-title">
          无法连接服务——正在展示《{{ library.project.name }}》内置演示数据。
          <el-button size="small" type="warning" plain style="margin-left: 10px" @click="reloadCurrent">重试</el-button>
        </span>
        <span class="demo-banner-hint">启动后端：双击项目根目录 run_backend.bat（或命令行 python backend/api.py），成功后点重试即可加载真实档案。</span>
      </template>
    </el-alert>

    <!-- 加载中：骨架屏 -->
    <div v-if="library.phase === 'loading'" class="skel-grid">
      <div v-for="i in 6" :key="i" class="skel-card">
        <el-skeleton animated>
          <template #template>
            <div class="skel-top">
              <el-skeleton-item variant="image" style="width: 108px; height: 132px; border-radius: 10px" />
              <div style="flex: 1">
                <el-skeleton-item variant="text" style="width: 40%" />
                <el-skeleton-item variant="text" style="margin-top: 10px" />
                <el-skeleton-item variant="text" style="width: 62%; margin-top: 10px" />
                <el-skeleton-item variant="text" style="margin-top: 10px" />
              </div>
            </div>
            <el-skeleton-item variant="text" style="margin-top: 16px" />
            <el-skeleton-item variant="text" style="width: 72%; margin-top: 10px" />
            <el-skeleton-item variant="text" style="width: 55%; margin-top: 10px" />
          </template>
        </el-skeleton>
      </div>
    </div>

    <!-- 加载失败：红色面板 + 原因 + 重试（永不渲染成空数据） -->
    <div v-else-if="library.phase === 'error'" class="err-panel">
      <div class="err-title">{{ library.error.title }}</div>
      <div class="err-hint">{{ library.error.hint }}</div>
      <div v-if="library.error.detail" class="err-detail">{{ library.error.detail }}</div>
      <el-button type="warning" @click="reloadCurrent">重试</el-button>
    </div>

    <!-- 就绪：数据 / 中性空态（发生了什么 + 为什么 + 下一步）。
         卡片瘦身定稿（Rev.3.0 Sprint 3）：卡面只留 主图/名称/ID/类型标签/一句话描述/当前版本/审核三态/生产引用数；
         外貌全文/金句/完整 prompt/历史/引用/指令单 全部进「详情」Drawer。
         2026-11-28 定稿：恢复「关键帧」页签——四类资产（人物/场景/道具/关键帧）完全同构管理
         （版本链/参数/三态/上传一体），关键切徽标来自导演台「规划关键帧」。 -->
    <!-- P1-03（审查报告）：可操作筛选栏——状态（缺失/已出图/生成中）+ 名称搜索 + 主角；四类页签共享 -->
    <div v-if="library.phase === 'ready'" class="lib-filter">
      <el-radio-group v-model="fState" size="small">
        <el-radio-button value="">全部</el-radio-button>
        <el-radio-button value="missing">缺失（无图）</el-radio-button>
        <el-radio-button value="ready">已出图</el-radio-button>
        <el-radio-button value="running">生成中</el-radio-button>
      </el-radio-group>
      <el-radio-group v-if="tab === 'char'" v-model="fImp" size="small" style="margin-left:10px">
        <el-radio-button value="">全部角色</el-radio-button>
        <el-radio-button value="protagonist">主角</el-radio-button>
        <el-radio-button value="supporting">配角</el-radio-button>
        <el-radio-button value="minor">客串</el-radio-button>
      </el-radio-group>
      <el-input v-model="fKw" size="small" clearable placeholder="搜索名称/ID…" style="width:170px;margin-left:10px" />
      <span class="dim-note" style="margin-left:8px">
        命中 {{ filteredCount }} / 总 {{ totalCount }}<template v-if="fState === 'missing'"> · 补齐缺失按钮可直接批量出图</template>
      </span>
    </div>

    <el-tabs v-if="library.phase === 'ready'" v-model="tab" class="lib-tabs">
      <!-- ===================== 角色 ===================== -->
      <el-tab-pane :label="`角色 ${characters.length}`" name="char">
        <WbEmpty v-if="!characters.length" :title="emptyTips.char.title" :hint="emptyHint('角色', '角色卡')"
                 action-text="去流水线生成" @action="goPipeline" />
        <div v-if="filterEmpty" class="filter-empty">
          当前筛选无命中——<el-link type="primary" :underline="false" @click="clearFilter">清除筛选</el-link>
        </div>
        <div class="card-grid" v-else>
          <el-card v-for="c in filteredCharacters" :id="'card-' + c.id" :key="c.id" shadow="never"
                   class="arc-card" :class="{ 'flash-target': highlightId === c.id }">
            <div class="char-top">
              <div class="portrait">
                <el-image v-if="c.image.file && !imgErr(keyOf('character', c))"
                          :src="assetImg('character', c)" fit="cover" class="thumb-img"
                          :preview-src-list="[assetImg('character', c)]" preview-teleported
                          hide-on-click-modal @error="onImgErr('character', c)" />
                <div v-else class="portrait-svg" v-html="portraitSvg(c, c.id)" aria-hidden="true"></div>
                <span v-if="isRunning('character', c)" class="run-veil">
                  <el-icon class="spin"><Loading /></el-icon>出图中…
                </span>
              </div>
              <div class="char-info">
                <div class="name-row">
                  <span class="name wb-heading">{{ c.name }}</span>
                  <span class="id-chip wb-heading">{{ c.id }}</span>
                  <el-tag size="small" :type="imp(c.importance).type" :effect="c.importance === 'protagonist' ? 'dark' : 'plain'">
                    <el-icon v-if="c.importance === 'protagonist'" style="vertical-align: -2px"><StarFilled /></el-icon>
                    {{ imp(c.importance).label }}
                  </el-tag>
                </div>
                <div class="one-liner" v-if="c.oneLiner">{{ c.oneLiner }}</div>
                <div class="desc-line" v-if="descOf('character', c)">
                  <span class="desc-text" :title="descOf('character', c)">{{ descOf('character', c) }}</span>
                  <el-link type="primary" :underline="false" class="fold-link"
                           @click="openDetail('character', c)">展开全文</el-link>
                </div>
                <div class="meta-row">
                  <el-tag size="small" effect="plain" class="wb-heading">{{ versionLabel('character', c) }}</el-tag>
                  <el-tag v-if="depsBadge('character', c)" size="small"
                          :type="depsBadge('character', c).type" :effect="depsBadge('character', c).effect">
                    {{ depsBadge('character', c).text }}
                  </el-tag>
                </div>
              </div>
            </div>

            <div class="card-foot">
              <!-- 操作分组（两组两行）：主行=生成新版本/详情；次行=导演三态·历史·引用·指令单 -->
              <AssetOps type="character" :asset="c" />
            </div>
          </el-card>
        </div>
      </el-tab-pane>

      <!-- ===================== 场景 ===================== -->
      <el-tab-pane :label="`场景 ${scenes.length}`" name="scene">
        <WbEmpty v-if="!scenes.length" :title="emptyTips.scene.title" :hint="emptyHint('场景', '场景图')"
                 action-text="去流水线生成" @action="goPipeline" />
        <div v-if="filterEmpty" class="filter-empty">
          当前筛选无命中——<el-link type="primary" :underline="false" @click="clearFilter">清除筛选</el-link>
        </div>
        <div class="card-grid" v-else>
          <el-card v-for="s in filteredScenes" :id="'card-' + s.id" :key="s.id" shadow="never"
                   class="arc-card" :class="{ 'flash-target': highlightId === s.id }">
            <div class="name-row">
              <span class="id-chip wb-heading">{{ s.id }}</span>
              <span class="name wb-heading">{{ s.name }}</span>
              <el-tag v-if="s.primary" size="small" type="primary" effect="dark">主场景</el-tag>
            </div>

            <div class="scene-body">
              <div class="scene-main">
                <div class="desc-line">
                  <span class="desc-text" :title="s.summary">{{ s.summary || '（无设计意图）' }}</span>
                  <el-link type="primary" :underline="false" class="fold-link"
                           @click="openDetail('scene', s)">展开全文</el-link>
                </div>
                <div class="meta-row">
                  <el-tag size="small" effect="plain" class="wb-heading">{{ versionLabel('scene', s) }}</el-tag>
                  <el-tag v-if="depsBadge('scene', s)" size="small"
                          :type="depsBadge('scene', s).type" :effect="depsBadge('scene', s).effect">
                    {{ depsBadge('scene', s).text }}
                  </el-tag>
                </div>
              </div>
              <div class="scene-thumb" :class="{ 'is-empty': !s.image.file }">
                <el-image v-if="s.image.file && !imgErr(keyOf('scene', s))"
                          :src="assetImg('scene', s)" fit="cover" class="thumb-img"
                          :preview-src-list="[assetImg('scene', s)]" preview-teleported
                          hide-on-click-modal @error="onImgErr('scene', s)" />
                <span v-else class="thumb-ph">设定图待生成</span>
                <span v-if="isRunning('scene', s)" class="run-veil">
                  <el-icon class="spin"><Loading /></el-icon>出图中…
                </span>
              </div>
            </div>

            <div class="card-foot">
              <AssetOps type="scene" :asset="s" />
            </div>
          </el-card>
        </div>
      </el-tab-pane>

      <!-- ===================== 道具 ===================== -->
      <el-tab-pane :label="`道具 ${propsData.length}`" name="prop">
        <WbEmpty v-if="!propsData.length" :title="emptyTips.prop.title" :hint="emptyHint('道具', '道具图')"
                 action-text="去流水线生成" @action="goPipeline" />
        <div v-if="filterEmpty" class="filter-empty">
          当前筛选无命中——<el-link type="primary" :underline="false" @click="clearFilter">清除筛选</el-link>
        </div>
        <div class="card-grid" v-else>
          <el-card v-for="p in filteredProps" :id="'card-' + p.id" :key="p.id" shadow="never"
                   class="arc-card" :class="{ 'flash-target': highlightId === p.id }">
            <div class="name-row">
              <span class="id-chip wb-heading">{{ p.id }}</span>
              <span class="name wb-heading">{{ p.name }}</span>
              <el-tag size="small" type="info" effect="plain">{{ p.scale }}</el-tag>
            </div>

            <div class="scene-body">
              <div class="scene-main">
                <div class="desc-line">
                  <span class="desc-text" :title="p.summary">{{ p.summary || '（无戏剧功能描述）' }}</span>
                  <el-link type="primary" :underline="false" class="fold-link"
                           @click="openDetail('prop', p)">展开全文</el-link>
                </div>
                <div class="meta-row">
                  <el-tag size="small" effect="plain" class="wb-heading">{{ versionLabel('prop', p) }}</el-tag>
                  <el-tag v-if="depsBadge('prop', p)" size="small"
                          :type="depsBadge('prop', p).type" :effect="depsBadge('prop', p).effect">
                    {{ depsBadge('prop', p).text }}
                  </el-tag>
                </div>
              </div>
              <div class="scene-thumb" :class="{ 'is-empty': !p.image.file }">
                <el-image v-if="p.image.file && !imgErr(keyOf('prop', p))"
                          :src="assetImg('prop', p)" fit="cover" class="thumb-img"
                          :preview-src-list="[assetImg('prop', p)]" preview-teleported
                          hide-on-click-modal @error="onImgErr('prop', p)" />
                <span v-else class="thumb-ph">道具图待生成</span>
                <span v-if="isRunning('prop', p)" class="run-veil">
                  <el-icon class="spin"><Loading /></el-icon>出图中…
                </span>
              </div>
            </div>

            <div class="card-foot">
              <AssetOps type="prop" :asset="p" />
            </div>
          </el-card>
        </div>
      </el-tab-pane>

      <!-- ===================== 分镜宫格（2026-11-30 关键帧退役：每段一张自适应宫格图） ===================== -->
      <el-tab-pane :label="`分镜宫格 ${grids.length}`" name="grid">
        <WbEmpty v-if="!grids.length" :title="emptyTips.grid.title"
                 hint="完成「分镜」这一步后，每段剧情在这里生成一张自适应分镜宫格图——LLM 先做导演级镜头规划（几格/每格什么镜头），再一张图画出整段镜头序列。"
                 action-text="前往导演台" @action="$router.push('/arrange/' + store.pid)" />
        <div v-if="filterEmpty" class="filter-empty">
          当前筛选无命中——<el-link type="primary" :underline="false" @click="clearFilter">清除筛选</el-link>
        </div>
        <div class="card-grid" v-else>
          <el-card v-for="f in filteredGrids" :id="'card-' + f.id" :key="f.id" shadow="never"
                   class="arc-card" :class="{ 'flash-target': highlightId === f.id }">
            <div class="scene-body">
              <div class="scene-main">
                <div class="name-row">
                  <span class="id-chip wb-heading">{{ f.id }}</span>
                  <el-tag v-if="f.panelCount" size="small" type="success" effect="dark">{{ f.panelCount }} 格规划</el-tag>
                  <el-tag v-if="f.stale" size="small" type="warning" effect="plain"
                          :title="'分镜内容改过——宫格规划已过期，到导演台重新规划后再出图更准'">规划已过期</el-tag>
                  <el-tag v-if="gridMissingRefs(f).length" size="small" type="warning" effect="plain"
                          :title="'少参考图：' + gridMissingRefs(f).join('、') + '——出图时不带这些图做参考，人物和场景可能和设定不一样'">少参考图</el-tag>
                  <el-tag v-if="f.ep" size="small" effect="plain">第 {{ f.ep }} 集</el-tag>
                </div>
                <div class="desc-line">
                  <span class="desc-text" :title="f.prompt">{{ f.action || f.prompt || '（这段还没有画面说明）' }}</span>
                  <el-link type="primary" :underline="false" class="fold-link"
                           @click="openDetail('grid', f)">展开全文</el-link>
                </div>
                <div class="meta-row">
                  <el-tag size="small" effect="plain" class="wb-heading">{{ versionLabel('grid', f) }}</el-tag>
                </div>
                <div class="meta-row">
                  <el-tag v-for="cid in (f.characters || []).slice(0, 4)" :key="cid"
                          size="small" effect="plain" type="info">{{ sceneName(cid) || cid }}</el-tag>
                </div>
              </div>
              <div class="scene-thumb" :class="{ 'is-empty': !f.file }">
                <el-image v-if="f.file && !imgErr(keyOf('grid', f))"
                          :src="assetImg('grid', f)" fit="cover" class="thumb-img"
                          :preview-src-list="[assetImg('grid', f)]" preview-teleported
                          hide-on-click-modal @error="onImgErr('grid', f)" />
                <span v-else class="thumb-ph">宫格图待生成</span>
                <span v-if="isRunning('grid', f)" class="run-veil">
                  <el-icon class="spin"><Loading /></el-icon>出图中…
                </span>
              </div>
            </div>
            <div class="card-foot">
              <AssetOps type="grid" :asset="f" />
              <!-- 宫格图视频参考开关（2026-12-01）：与导演台同一份 gridUse 状态 -->
              <el-button v-if="f.file" size="small" style="margin-left:auto"
                         :type="f.use ? 'success' : 'warning'" plain
                         :disabled="gridUseBusy === f.id"
                         @click="toggleGridUse(f)">
                {{ gridUseBusy === f.id ? '切换中…'
                   : (f.use ? '出视频：使用 ✓' : '出视频：未使用') }}</el-button>
            </div>
          </el-card>
        </div>
      </el-tab-pane>
    </el-tabs>

    <!-- 统一生成台（方案 G0+G1）：卡片「生成新版本」只打开此台，确认前零模型调用 -->
    <GenerationWorkbench ref="gw" @done="onGwDone" />

    <!-- 批量生成台（方案 §4.6）：全部生成/补齐缺失的统一清单确认台，执行走本页串行锁 -->
    <BatchWorkbench ref="bw" @confirm="onBatchConfirm" />

    <!-- 资产详情 Drawer（Rev.3.0 Sprint 3 交付 2）：外貌全文/Prompt/历史/分级引用/指令单的承载层 -->
    <AssetDetailDrawer ref="ad" @generate="onDrawerGenerate" @changed="onDrawerChanged" />

    <!-- 卡片级手动上传：隐藏 input，点卡上「上传」后选择图片 → 与自动出图同一版本链归一 -->
    <input ref="fileInput" type="file" accept="image/png,image/jpeg,image/webp,image/gif"
           class="hidden-file" @change="onPickFile" />

    <!-- 原始契约 JSON 编辑器（美化 / 校验 / 保存，保存前本地 + 后端双重校验） -->
    <el-dialog v-model="rawDlg" title="原始契约 JSON" width="880px" top="5vh" destroy-on-close>
      <div class="raw-bar">
        <el-radio-group v-model="rawName" size="small" @change="loadRaw">
          <el-radio-button v-for="o in RAW_NAMES" :key="o.k" :value="o.k">{{ o.t }}</el-radio-button>
        </el-radio-group>
        <span class="raw-state">{{ rawState }}</span>
        <span class="raw-gap"></span>
        <el-button size="small" :disabled="rawLoading" @click="formatRaw">美化</el-button>
        <el-button size="small" :disabled="rawLoading" @click="validateRaw">校验</el-button>
        <el-button size="small" type="primary" :loading="rawSaving" :disabled="rawLoading" @click="saveRaw">保存</el-button>
      </div>
      <el-input v-model="rawText" type="textarea" :rows="22" class="json-editor" spellcheck="false"
                :disabled="rawLoading" placeholder="加载中 / 该契约文件尚未生成" />
      <div class="raw-note">
        保存前先本地校验 JSON 合法性，后端再用 json.loads 二次校验——坏 JSON 明确拒绝、不会写坏契约；
        保存成功后自动按统一缩进落盘并刷新资料库。结构键（image/history/anchors…）在这里可直接改，
        单卡片补全请用详情 Drawer 的「② 字段补全」以免手误。
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
/* 资料库 = 资产管理中心（全站唯一生成入口）：
 * - 卡片瘦身（Rev.3.0 Sprint 3 交付 1）：卡面只留 主图/名称/ID/类型标签/一句话描述
 *   （外貌原文截 1 行 + 展开全文进 Drawer）/当前版本/审核三态/生产引用数（懒加载缓存）；
 * - 操作分组两组两行：主行 [生成新版本][详情]，次行 [确认][退回]·[历史][引用][指令单]
 *   （历史/引用/指令单全部打开详情 Drawer 对应区块）；
 * - 顶部 [全部生成]（批量逐张串行，绝不并发）[补齐缺失]（先盘点缺失明细再确认补齐）；
 * - 生成调 POST /api/imgqueue/run（count 透传），完成后 store.updateAsset 局部回填 →
 *   编排库引用 chip 等 reactive 依赖立即同步（页面零直接 fetch 回填）。
 * 数据源 = store.library（全站唯一源）；本页只持有 UI 状态（tab/高亮/生成进行态/引用缓存）。 */
import { ref, reactive, computed, onMounted, watch, nextTick, h, markRaw } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox, ElButton } from 'element-plus'
import { ArrowRight, StarFilled, VideoPlay, VideoPause, MagicStick, Loading, Document } from '@element-plus/icons-vue'
import { api, notifyError, pollJob, mediaUrl, errorText } from '../api'
import { projectStore as store, library, setCurrent, initStore,
         loadLibrary, refreshLibraryQuiet, updateAsset } from '../store/project'
import { outline } from '../data/samples'
import GenerationWorkbench from '../components/generation/GenerationWorkbench.vue'
import BatchWorkbench from '../components/generation/BatchWorkbench.vue'
import AssetDetailDrawer from '../components/generation/AssetDetailDrawer.vue'

const route = useRoute()
const router = useRouter()
const tab = ref('char')
const highlightId = ref(null)
const gw = ref(null)               // 统一生成台（卡片「生成新版本」入口，确认前零模型调用）
const bw = ref(null)               // 批量生成台（全部生成/补齐缺失入口）
const ad = ref(null)               // 资产详情 Drawer（瘦身卡的长文本承载层）

/* ---------- 打开生成台（Image Workbench）：prompt 预填当前契约值，数量默认 1；
 *  原「生成图片 / 生成 ×3」直达执行入口已拆除——数量是台内数值输入，
 *  导演确认资产的二次确认逻辑移到生成台「确认生成」之前执行。 ---------- */
function openWorkbench(type, a) {
  if (library.demo) { ElMessage.warning('当前是内置演示数据（后端未启动）——启动后端后才能真出图'); return }
  if (!hasPrompt(type, a)) { ElMessage.warning('这张卡还没有提示词——先在流水线生成契约，或在详情 Drawer 补写后「保存为默认」'); return }
  if (type === 'grid') { generate('grid', a); return }   // 宫格提示词服务端组装（模板+panel 规划），GW 逐段覆写无意义
  const img = a.image || {}
  const refFiles = []
  if (type === 'grid') {
    for (const cid of (a.characters || [])) {
      const c = library.characters.find(x => x.id === cid || x.name === cid)
      if (c && c.image && c.image.file) refFiles.push(c.image.file)
    }
  }
  // 角色图默认三视图（2026-11-29 用户定案）：预填提示词直接拼上三视图要求全文——
  // 生成台所见即所得（后端批量路径同源拼接，模板在「提示词与规则微调」可编辑）
  const doOpen = (promptText) => {
    gw.value.open({
      type: 'image',
      pid: store.pid,
      kind: type,
      aid: genIdOf(type, a),
      title: `生成图片 · ${TYPE_LABEL[type]} ${a.name || a.id}`,
      asset: {
        name: a.name || a.id,
        prompt: promptText,
        negativePrompt: type === 'grid' ? '' : (img.negativePrompt || ''),
        promptLocal: type === 'grid' ? '' : (img.promptLocal || ''),
        upstream: type === 'grid'
          ? `分段剧情：${a.action || '—'}`
          : (type === 'character' ? ((a.persona && a.persona.appearance) || '') : (a.summary || a.oneLiner || '')),
        refFiles,
      },
    })
  }
  const basePrompt = type === 'grid' ? (a.prompt || '') : (img.prompt || '')
  if (type !== 'character') { doOpen(basePrompt); return }
  api.charImageTemplate()
    .then(d => {
      const tv = (d && d.text) || ''
      doOpen(basePrompt && tv && !basePrompt.includes('THREE-VIEW CHARACTER MODEL SHEET')
        ? basePrompt.replace(/\s+$/, '') + '\n\n' + tv : (basePrompt || tv))
    })
    .catch(() => doOpen(basePrompt))
}

/* ---------- 资产详情 Drawer 接入：open(cfg) 共享本页 depsStore；
 *  Drawer 写操作经事件回流（generate → 打开生成台）。 ---------- */
function openDetail(type, a, anchor = '') {
  ad.value.open({ type, asset: a, depsStore, loadDeps: loadDepsCount, anchor })
}
function onDrawerGenerate({ type, asset }) {
  openWorkbench(type, asset)
}
async function onGwDone() {
  invalidateDeps()   // 生成可能改变 rerun/review/info 分级（file 从缺到有）→ 引用缓存失效重算
  // 生成完成（图片/视频）后静默重拉资料库——否则新图不出现、计数不更新（2026-11-30 用户反馈）
  if (store.pid) await refreshLibraryQuiet(store.pid)
}
function onDrawerChanged({ type, asset } = {}) {
  invalidateDeps()                       // prompt/字段/文件变化 → 引用分级重算
  if (type && asset) loadDepsCount(type, asset)
}

/* ---------- 卡片级手动上传（与自动出图同一版本链归一，走后端 upload 端点） ---------- */
const fileInput = ref(null)
const pendingUpload = ref(null)
const uploadingKey = ref('')
const UPLOAD_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif']
function openUpload(type, a) {
  if (library.demo) { ElMessage.warning('演示数据（后端未启动）——需要后端才能上传'); return }
  if (uploadingKey.value) { ElMessage.warning('已有图片在上传，请稍候'); return }
  pendingUpload.value = { type, asset: a }
  if (fileInput.value) {
    fileInput.value.value = ''
    fileInput.value.click()
  }
}
async function onPickFile(ev) {
  const f = ev.target.files && ev.target.files[0]
  const p = pendingUpload.value
  ev.target.value = ''
  if (!f || !p) return
  if (!UPLOAD_TYPES.includes(f.type)) { ElMessage.warning('只支持 PNG / JPG / WEBP / GIF'); return }
  if (f.size > 20 * 1024 * 1024) { ElMessage.warning('图片超过 20MB——请先压缩再上传'); return }
  const key = keyOf(p.type, p.asset)
  uploadingKey.value = key
  try {
    const r = await api.assetUploadImage(store.pid, p.type, p.asset.id || p.asset.name, f)
    await refreshLibraryQuiet(store.pid)
    invalidateDeps()
    ElMessage.success(`已上传并归入版本链：${String(r.file || '').split('/').pop()}`)
  } catch (e) {
    notifyError(e, '上传图片失败')
  } finally {
    uploadingKey.value = ''
    pendingUpload.value = null
  }
}

/* ---------- 原始契约 JSON：美化 / 校验 / 保存（坏 JSON 前端先拦，后端再二次校验） ---------- */
const RAW_NAMES = [
  { k: 'cast', t: 'cast.json · 角色' },
  { k: 'art', t: 'art.json · 场景/道具' },
  { k: 'outline', t: 'outline.json · 大纲' },
]
const rawDlg = ref(false)
const rawName = ref('cast')
const rawText = ref('')
const rawState = ref('')
const rawLoading = ref(false)
const rawSaving = ref(false)

function openRaw() {
  rawDlg.value = true
  rawName.value = 'cast'
  loadRaw()
}
async function loadRaw() {
  if (!store.pid) return
  rawLoading.value = true
  rawState.value = '读取中…'
  try {
    const d = await api.libraryRaw(store.pid, rawName.value)
    rawText.value = d.text || ''
    rawState.value = `${d.file} · ${rawText.value.length} 字符`
  } catch (e) {
    rawText.value = ''
    rawState.value = errorText(e)
  } finally {
    rawLoading.value = false
  }
}
function formatRaw() {
  try {
    rawText.value = JSON.stringify(JSON.parse(rawText.value), null, 2)
    rawState.value = '已美化（缩进 2 空格，未保存）'
  } catch (e) { ElMessage.error('JSON 解析失败：' + e.message) }
}
function validateRaw() {
  try {
    const obj = JSON.parse(rawText.value)
    const n = obj && typeof obj === 'object' ? Object.keys(obj).length : 0
    rawState.value = `校验通过 · 顶层键 ${n} 个`
    ElMessage.success('JSON 合法')
  } catch (e) {
    rawState.value = '解析失败：' + e.message
    ElMessage.error('JSON 非法：' + e.message)
  }
}
async function saveRaw() {
  if (library.demo) { ElMessage.warning('演示数据（后端未启动）——不能写契约'); return }
  try { JSON.parse(rawText.value) } catch (e) {
    ElMessage.error('JSON 非法，未保存：' + e.message)
    return
  }
  const file = (RAW_NAMES.find(o => o.k === rawName.value) || {}).t || rawName.value
  try {
    await ElMessageBox.confirm(
      `将用编辑器内容覆盖 ${file}（写前校验 JSON，成功即生效）。\n`
      + '这会直接改契约文件——单卡片小改建议用详情 Drawer 的字段补全。继续？',
      '保存原始 JSON · 二次确认', { confirmButtonText: '保存', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  rawSaving.value = true
  try {
    await api.libraryRawSave(store.pid, rawName.value, rawText.value)
    await refreshLibraryQuiet(store.pid)
    invalidateDeps()
    await loadRaw()
    ElMessage.success(`${file} 已保存（后端已按统一缩进落盘）`)
  } catch (e) {
    notifyError(e, '保存原始 JSON 失败')
  } finally {
    rawSaving.value = false
  }
}

/* ---------- 数据只读视图：全部来自 store.library（全站唯一源，reactive 自动传播） ---------- */
const characters = computed(() => library.characters)
const scenes = computed(() => library.scenes)
const propsData = computed(() => library.props)
const grids = computed(() => library.grids)

/* ---------- 统一空态：发生了什么 + 为什么 + 下一步按钮（错误态见 err-panel，两者视觉分离） ---------- */
const WbEmpty = {
  name: 'WbEmpty',
  props: { title: String, hint: String, actionText: String, tone: { type: String, default: 'neutral' } },
  emits: ['action'],
  setup(props, { emit }) {
    return () => h('div', { class: 'wb-empty' + (props.tone === 'warn' ? ' is-warn' : '') }, [
      h('div', {
        class: 'wb-empty-icon',
        innerHTML: '<svg viewBox="0 0 48 48" width="44" height="44"><rect x="6" y="10" width="36" height="28" rx="4" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M6 20 h36" stroke="currentColor" stroke-width="2.4"/><circle cx="24" cy="30" r="6" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M24 26 v8 M20 30 h8" stroke="currentColor" stroke-width="2"/></svg>',
      }),
      h('div', { class: 'wb-empty-title' }, props.title),
      props.hint ? h('div', { class: 'wb-empty-hint' }, props.hint) : null,
      props.actionText
        ? h(ElButton, { type: props.tone === 'warn' ? 'warning' : 'primary', plain: props.tone !== 'warn', class: 'wb-empty-btn', onClick: () => emit('action') }, () => props.actionText)
        : null,
    ])
  },
}

/* ==================================================================
   资产操作区（每张卡一份，Rev.3.0 Sprint 3 操作分组定稿）：
   主行 = [生成新版本]（统一生成台）+ [详情]（详情 Drawer）；
   次行（text 小按钮）= [确认][退回]（导演三态）· [历史][引用][指令单]（打开 Drawer 对应区块）。
   生成串行：同一时刻只跑一张（genBusy 单值锁）；道具出图通道未就绪 → 按钮禁用 + 诚实提示。
   ================================================================== */
const GEN_KIND = { character: 'character', scene: 'scene', prop: 'prop', grid: 'grid' }
const GEN_ID = {
  character: a => a.name,        // imgqueue：character 按角色名（cast.json）
  scene: a => a.id,              // scene 按场景 id（art.json）
  prop: a => a.id,
  grid: a => a.id,               // grid 按段 id（storyboard.json segments）
}
const TYPE_LABEL = { character: '角色', scene: '场景', prop: '道具', grid: '分镜宫格' }

const keyOf = (type, a) => type + ':' + (a.id || a.name)
const genIdOf = (type, a) => (GEN_ID[type] || (x => x.id))(a)
const hasPrompt = (type, a) => !!(type === 'grid' ? true : a.image && a.image.prompt)   // grid：提示词由全局模板+分镜内容组装，恒有

/* 画风锚点（2026-11-30 设计定案）：锚图只作蒸馏素材展示；画风唯一生成通道 = style.anchor
 * 文本（imgqueue 拼提示词）。文本缺失时标签提供一键蒸馏（视觉 LLM 看图提炼）。 */
const styleAnchor = computed(() => {
  const st = (library.project && library.project.style) || {}
  const f = st.anchor_file || ''
  return { url: f ? mediaUrl(store.pid, f) : '', text: st.anchor || '' }
})
function previewAnchor() {
  if (!styleAnchor.value.url) return
  window.open(styleAnchor.value.url, '_blank')
}
/** 锚图 → 画风文本蒸馏（后端视觉 LLM；成功后刷新出生设定回显） */
async function distillStyle() {
  if (genBusy.value) { ElMessage.warning('已有生成在执行——稍后再试'); return }
  try {
    ElMessage.info('正在用识图模型提炼画风文本…')
    const r = await api.styleAnchorDistill(store.pid)
    if (r.ok && r.style) {
      library.project.style = { ...(library.project.style || {}), anchor: r.style }
      ElMessage.success('画风提取好了——以后每张图都会自动用上')
    } else {
      ElMessage.warning('蒸馏未完成：' + (r.reason || '未知原因'))
    }
  } catch (e) {
    ElMessage.error('蒸馏失败：' + (e.message || e.hint || JSON.stringify(e).slice(0, 120)))
  }
}
const currentFile = (type, a) => (type === 'grid' ? a.file : a.image && a.image.file) || ''

/* 卡面一句话描述：角色=外貌原文（截 1 行，全文进 Drawer）；场景/道具=设计意图；分镜=镜头动作 */
const descOf = (type, a) => {
  if (type === 'character') return (a.persona && a.persona.appearance) || ''
  if (type === 'scene' || type === 'prop') return a.summary || ''
  return a.action || a.prompt || ''
}

/* 当前版本徽标：第 N 版 / 共 M 版（M = history 长度；外部回填无 history 时按 1 版计） */
function versionLabel(type, a) {
  const hist = Array.isArray(a.history) ? a.history : []
  const cur = currentFile(type, a)
  const total = Math.max(hist.length, cur ? 1 : 0)
  if (!total) return '未出版本'
  let n = 0
  for (let i = 0; i < hist.length; i++) if (hist[i].file === cur) n = i + 1
  if (!n && cur) n = total
  return `第 ${n} 版 / 共 ${total} 版`
}

/* 外部回填（导入物料包等）只标记文件名：真图 file 未进契约时也算已完成（与编排库共用 localStorage） */
const doneMap = reactive({})
const DONE_KEY = 'wb-backfill-v1'
function loadDone() {
  try { (JSON.parse(localStorage.getItem(DONE_KEY) || '[]')).forEach(k => { doneMap[k] = true }) } catch { /* 忽略损坏缓存 */ }
}
const isDone = (type, a) => !!currentFile(type, a) || !!doneMap[a.id]

/* ---------- 宫格图视频参考开关（2026-12-01）：使用=出视频殿后注入宫格图为构图锚点 ---------- */
const gridUseBusy = ref('')
async function toggleGridUse(f) {
  if (gridUseBusy.value || library.demo) return
  gridUseBusy.value = f.id
  try {
    const r = await api.gridUse(store.pid, f.id, !f.use)
    f.use = !!r.use
    ElMessage.success(r.use
      ? `出视频时将使用该宫格图作为构图参考（${f.id}）`
      : `已切换为未使用——出视频不再带宫格图（${f.id}）`)
  } catch (e) { ElMessage.error(e?.message || '切换失败') }
  finally { gridUseBusy.value = '' }
}

/* ---------- 宫格规划状态（2026-11-30 关键帧退役）：导演台「宫格规划」的段级状态。 ---------- */
const gpState = ref({ planned: false, stale: false, done: 0, total: 0 })
async function loadGridPlan() {
  if (!store.pid || library.demo) { gpState.value = { planned: false, stale: false, done: 0, total: 0 }; return }
  try { gpState.value = await api.gridplanState(store.pid) }
  catch { gpState.value = { planned: false, stale: false, done: 0, total: 0 } }
}

/* ---------- 宫格依赖门（2026-11-30）：宫格出图引用人物/场景/道具设定图——缺失如实提示+拦截确认。
 *  缺参考图 = 服务端按纯文生图编译（无一致性锚定），与最终设定图风格可能不一致——不静默降级。 ---------- */
function gridMissingRefs(f) {
  const miss = []
  if (f.sceneId) {
    const s = scenes.value.find(x => x.id === f.sceneId)
    if (!s || !(s.image && s.image.file)) miss.push(`场景 ${f.sceneId}`)
  }
  for (const cid of (f.characters || [])) {
    const c = characters.value.find(x => x.id === cid || x.name === cid)
    if (!c || !(c.image && c.image.file)) miss.push(`人物 ${cid}`)
  }
  return miss
}

/* ---------- 生产引用数（dependents 懒加载缓存）：卡片徽标与详情 Drawer 共用同一份缓存。
 *  按当前页签懒拉（本地后端，请求轻）；生成/批量完成后失效重算（severity 随 file 变化）。 ---------- */
const depsStore = reactive({ map: {}, loading: {} })
async function loadDepsCount(type, a) {
  const key = type + ':' + (a.id || a.name)
  if (depsStore.map[key] || depsStore.loading[key] || library.demo || !store.pid) return
  depsStore.loading[key] = true
  try {
    const d = await api.assetDependents(store.pid, type, a.id || a.name)
    const items = d.dependents || []
    depsStore.map[key] = {
      loaded: true, error: '',
      total: items.length,
      rerun: items.filter(x => x.severity === 'rerun').length,
      review: items.filter(x => x.severity === 'review').length,
      info: items.filter(x => x.severity === 'info').length,
      items,
    }
  } catch (e) {
    depsStore.map[key] = { loaded: true, error: errorText(e), total: 0, rerun: 0, review: 0, info: 0, items: [] }
  } finally {
    delete depsStore.loading[key]
  }
}
function invalidateDeps() {
  for (const k of Object.keys(depsStore.map)) delete depsStore.map[k]
}
const DEP_TAB_KIND = { char: 'character', scene: 'scene', prop: 'prop' }   // frame 无下游段引用（后端恒 []）
function prefetchDepsTab() {
  const kind = DEP_TAB_KIND[tab.value]
  if (!kind || library.phase !== 'ready' || library.demo || !store.pid) return
  const arr = { character: characters.value, scene: scenes.value, prop: propsData.value }[kind] || []
  for (const a of arr) loadDepsCount(kind, a)
}
watch(tab, () => prefetchDepsTab())
watch(() => library.phase, v => { if (v === 'ready') prefetchDepsTab() })

function depsBadge(type, a) {
  const d = depsStore.map[type + ':' + (a.id || a.name)]
  if (!d || !d.loaded || d.error || !d.total) return null
  if (d.rerun) return { type: 'danger', effect: 'light', text: `被 ${d.total} 个镜头引用 · ${d.rerun} 个已过期` }
  if (d.review) return { type: 'warning', effect: 'light', text: `被 ${d.total} 个镜头引用 · ${d.review} 个待复核` }
  return { type: 'info', effect: 'plain', text: `被 ${d.total} 个镜头引用` }
}

/* ---------- 真图展示（mediaUrl 直读项目产物；加载失败回退占位，不冒充） ---------- */
const imgErrMap = reactive({})
const imgErr = key => !!imgErrMap[key]                 // 谓词：模板 v-if 用（该卡真图是否加载失败）
const onImgErr = (type, a) => { imgErrMap[keyOf(type, a)] = true }   // 处理器：@error 用
const assetImg = (type, a) => mediaUrl(store.pid, currentFile(type, a))

/* ---------- 缩略图比例跟随项目画幅（2026-11-28 用户需求）：
 *  --proj-ratio = 项目 aspect（9:16 → 9/16）；竖屏窄卡、横屏宽卡，宽度自适应。 ---------- */
const projRatioStyle = computed(() => {
  const a = String((library.project || {}).aspect || '9:16')
  const m = /^(\d+)\s*[:/]\s*(\d+)$/.exec(a)
  const w = m ? +m[1] : 9, h = m ? +m[2] : 16
  const landscape = w >= h
  return {
    '--proj-ratio': `${w} / ${h}`,
    '--thumb-w': landscape ? '168px' : '108px',
  }
})

/* ---------- 生成引擎（串行，绝不并行）：单张 / ×N 都走 imgqueue job 轮询 ---------- */
const genBusy = ref('')                    // 正在生成的卡 key（'' = 空闲；'batch' = 批量中）
const genState = reactive({})              // key → { phase: 'running'|'ok'|'fail', count }
const runningLabel = ref('')
const genProgress = reactive({})           // key → 0-100（imgqueue 按条目粒度打点）

function isRunning(type, a) { return genBusy.value === keyOf(type, a) }
const runningLabelText = computed(() => {
  if (genBusy.value === 'batch') return `批量生成中 ${batchState.done}/${batchState.total}`
  if (!genBusy.value) return ''
  const [type, id] = genBusy.value.split(':')
  return `正在生成：${TYPE_LABEL[type]} ${id}`
})

const currentImgJob = ref(null)            // 当前 imgqueue job_id——「停止生成」按钮秒级中断的数据源

/** 单张/批量生成中的「停止生成」：POST cancel → 后端 imgqueue 在条目/每张边界退出（已完成张保留）。 */
async function stopGen() {
  if (!currentImgJob.value) return
  try {
    await api.jobCancel(currentImgJob.value)
    ElMessage.success('已请求停止——当前张完成后的边界退出，已完成张保留')
  } catch (e) {
    notifyError(e, '停止失败')
  }
}

async function runImgJob(type, a, count, overrides = null, megapixels = null) {
  // overrides = {positive, negative, ratio, seed}（批量台单项「Prompt 本次覆盖」，只随本批生效）
  const ov = overrides || {}
  const r = await api.runImgQueue(store.pid, GEN_KIND[type], {
    id: genIdOf(type, a), count,
    positive: ov.positive || null,
    negative: ov.negative || null,
    ratio: ov.ratio || null,
    seed: (ov.seed ?? null) === '' ? null : (ov.seed ?? null),
    megapixels: megapixels ?? null,           // 分辨率 MP（'' 视图已转 null=项目出生设定）
    respect_plan: false,                      // UI 勾选=明确意图：关键帧计划不拦（批量勾非关键切照常出图）
  })
  currentImgJob.value = r.job_id
  let cancelSent = false
  try {
    const job = await pollJob(r.job_id, j => {
      const pr = j && j.progress
      if (pr && pr.total) genProgress[keyOf(type, a)] = Math.round(((pr.done || 0) / pr.total) * 100)
      // 批量「停止」置位 → 立即取消后端 job（后端条目/每张边界安全点退出，已完成张保留）
      if (batchAbort.value && j && !j.done && !cancelSent) {
        cancelSent = true
        api.jobCancel(r.job_id).catch(() => {})
      }
    })
    if (job.status === 'cancelled') return { cancelled: true }
    if (job.status === 'error') {
      notifyError(job.error || { code: 'INTERNAL', hint: '引擎执行失败' }, '生成失败')
      return null
    }
    return job.result || {}
  } finally {
    currentImgJob.value = null
  }
}

/** 单卡生成入口：count=1 单张 / count=3 多张（种子互不相同，全部版本进 history 链）。
 *  overrides：批量台单项本次覆盖（positive/negative/ratio/seed）。
 *  完成后 store.updateAsset 局部回填（file + history append）→ 全站 reactive 立即反映。 */
async function generate(type, a, count = 1, { silent = false, overrides = null, megapixels = null } = {}) {
  const key = keyOf(type, a)
  // 批量循环（onBatchConfirm）持有 'batch' 锁并串行调用本函数——放行；其余情况互斥
  if (genBusy.value && genBusy.value !== 'batch') {
    if (!silent) ElMessage.warning('已有一张卡在生成（串行执行，绝不并行）')
    return false
  }
  if (library.demo) {
    if (!silent) ElMessage.warning('当前是内置演示数据（后端未启动）——启动后端后才能真出图')
    return false
  }
  if (!hasPrompt(type, a)) {
    if (!silent) ElMessage.warning('这张卡还没有提示词——先在流水线生成契约，或用「指令单」确认')
    return false
  }
  // 宫格依赖门（2026-11-30）：缺参考图 → 明确列出 + 二次确认（不静默降级纯文生图）
  if (type === 'grid' && !silent) {
    const miss = gridMissingRefs(a)
    if (miss.length) {
      try {
        await ElMessageBox.confirm(
          `该段引用的设定图缺失：${miss.join('、')}。\n\n缺参考图将按纯文生图生成——人物/场景外观没有一致性锚定，与最终设定图风格可能不一致。建议先到资料库补齐设定图（人物/场景卡「生成新版本」）。仍要现在生成吗？`,
          '宫格缺少参考图', {
            confirmButtonText: '仍要生成（没有参考图）', cancelButtonText: '去补设定图', type: 'warning',
          })
      } catch { return false }
    }
  }
  // 已有图的资产重生成：一律二次确认（2026-11-27 用户要求——避免误点覆盖当前版本；
  // 旧版本全部保留在「历史版本」，当前显示切换为最新一张）
  if (!silent && currentFile(type, a)) {
    try {
      await ElMessageBox.confirm(
        `${TYPE_LABEL[type]} ${a.id || a.name} 已有图。重新生成会出新版本——当前显示切换为最新一张，旧版本全部保留在「历史版本」。继续？`,
        '重新生成确认', { confirmButtonText: '重新生成', cancelButtonText: '取消', type: 'warning' })
    } catch { return false }
  }
  genBusy.value = key
  genState[key] = { phase: 'running', count }
  runningLabel.value = ''
  try {
    const result = await runImgJob(type, a, count, overrides, megapixels)
    if (result && result.cancelled) {
      genState[key] = { phase: 'fail', count }
      if (!silent) ElMessage.warning(`已停止：${a.name || a.id}（已完成张保留在磁盘，可随时继续生成）`)
      return false
    }
    const item = (result.results || []).find(x => x.id === genIdOf(type, a))
    if (item && item.ok && item.file) {
      updateAsset(type, genIdOf(type, a), { file: item.file, historyAdd: item.history })
      genState[key] = { phase: 'ok', count }
      invalidateDeps()                           // file 从缺到有 → 引用分级可能变化
      refreshLibraryQuiet(store.pid)             // 静默重拉兜底：版本计数/当前图立即与后端对齐（2026-11-30 反馈「一直显示共 1 版」）
      if (!silent) {
        ElMessage.success(count > 1
          ? `${a.name || a.id} 出图 ${count} 张完成 — 最新一张已设为当前，全部版本进「历史版本」`
          : `${a.name || a.id} 出图完成 — 占位图已替换为真图`)
      }
      return true
    }
    genState[key] = { phase: 'fail', count }
    if (item && item.error) notifyError({ code: 'INTERNAL', hint: `${TYPE_LABEL[type]} ${a.id || a.name} 出图失败`, detail: item.error }, '生成失败')
    else if (!silent) ElMessage.warning(result.message || '生成结束但没有成功产物（失败明细见后端日志 logs/wb.log）')
    return false
  } catch (e) {
    genState[key] = { phase: 'fail', count }
    notifyError(e, '生成失败')
    return false
  } finally {
    if (genBusy.value === key) genBusy.value = ''
    runningLabel.value = ''
    delete genProgress[key]
  }
}

/* ---------- 批量：升级为批量生成台（§4.6）——清单确认后才执行，逐张串行（绝不并行）。
 *  首帧降级定稿：待生成=角色+场景（分镜首帧剔除——关键帧为可选锚定，不再是必经生产物） ---------- */
const batchState = reactive({ on: false, done: 0, total: 0 })
const batchAbort = ref(false)

const genQueue = computed(() => [
  ...characters.value.map(c => ({ type: 'character', a: c })),
  ...scenes.value.map(s => ({ type: 'scene', a: s })),
  ...propsData.value.map(p => ({ type: 'prop', a: p })),   // 2026-11-28：prop 通道就绪，进「补齐缺失」
].filter(({ type, a }) => genIdOf(type, a) && hasPrompt(type, a) && !currentFile(type, a)))

const pendingCount = computed(() => genQueue.value.length)

const RATIO_DEFAULTS = { character: '16:9', scene: '16:9', prop: '1:1', grid: '16:9' }

/** 构建批量台任务清单（mode='all' 全部对象 / 'missing' 只列缺图对象）。
 *  每行：类型/ID/名称/契约 Prompt 摘要/状态标记（已有图/导演确认/缺提示词/通道未就绪）；
 *  默认勾选 = 可生成 且 未导演确认 且（missing 模式恒选 / all 模式未出图）——已确认资产默认勾掉。
 *  首帧降级定稿：关键帧（frame）行不默认进入批量清单（恒不勾选，能力保留——用户主动勾选才生成），
 *  「补齐缺失」模式不再列关键帧行。 */
function buildBatchTasks(mode) {
  const out = []
  const push = (type, a) => {
    const done = !!currentFile(type, a)
    if (mode === 'missing' && done) return          // 补齐缺失：已出图的不列（四类同口径，含关键帧）
    const has = hasPrompt(type, a)
    const canGen = true                              // 2026-11-28：四类资产出图通道全部就绪
    // 勾选默认：补齐缺失 = 缺图就勾（四类同口径，含关键帧）；全部 = 只默认勾未补齐行
    // （关键帧在「全部」视图恒不默认勾——可选锚定语义，全选 = 主动重生成全部）
    let checked = has && canGen && (mode === 'missing' || !done)
    if (type === 'grid' && mode !== 'missing') checked = false
    out.push({
      type,
      kindLabel: TYPE_LABEL[type],
      id: genIdOf(type, a),
      name: a.name || a.id,
      prompt: type === 'grid' ? '' : ((a.image || {}).prompt || ''),
      promptLocal: type === 'grid' ? '' : ((a.image || {}).promptLocal || ''),
      done,
      hasPrompt: has,
      canGen,
      checked,
      ratioDefault: RATIO_DEFAULTS[type],
    })
  }
  characters.value.forEach(c => push('character', c))
  scenes.value.forEach(s => push('scene', s))
  propsData.value.forEach(p => push('prop', p))     // 道具行（通道已就绪，正常勾选）
  grids.value.forEach(f => push('grid', f))         // 宫格行（默认不勾，主动勾选才生成）
  return out
}

/** 打开批量生成台（全部生成 / 补齐缺失统一入口；打开台零模型调用） */
function openBatch(mode) {
  if (genBusy.value || library.demo) return
  bw.value.open({ mode, tasks: buildBatchTasks(mode) })
}

/** 批量台确认回调：串行逐对象执行（沿用 genBusy 串行锁），每对象 count 透传、单项覆盖透传。
 *  已导演确认对象在台内默认勾掉——用户主动勾上 = 主动重生成，历史版本全部保留。 */
async function onBatchConfirm({ tasks, megapixels, skipDone } = {}) {
  if (genBusy.value) { ElMessage.warning('已有生成在执行（串行锁占用）'); return }
  // 后端 running 任务防呆（2026-11-28）：引擎串行（MEDIA_GPU_BUSY），并发发起=连环秒失败。
  // 前端 genBusy 锁随页面刷新丢失，后端 job 不会——以后端为准。
  try {
    const r = await api.jobs(store.pid, 10)
    const run = (r.jobs || []).find(j => j.status === 'running')
    if (run) {
      ElMessage.warning(`后端还有任务在跑（${run.label || run.kind} · ${run.progress?.detail || '进行中'}）——等它结束或先停止，再发起批量`)
      return
    }
  } catch { /* 后端不可达：放行（会诚实失败） */ }
  // 批量宫格依赖门：缺参考图的段一次性确认（silent=true 不触发单卡门）
  // 2026-12-01 修订：同批已勾选、且排在宫格之前的设定图（角色→场景→道具→宫格串行）
  // 不算"缺"——批量是逐条实时解析最新指针的，前面的设定图出完宫格就能引用到。
  const genScenes = new Set(tasks.filter(t => t.type === 'scene').map(t => String(t.id)))
  const genChars = new Set(tasks.filter(t => t.type === 'character').map(t => String(t.id)))
  const nameOfChar = cid => (characters.value.find(x => x.id === cid || x.name === cid) || {}).name || cid
  const kfMiss = tasks.filter(t => t.type === 'grid')
    .map(t => ({ id: t.id, miss: gridMissingRefs(findLiveByGenId('grid', t.id) || {})
      .filter(m => {
        const mm = m.match(/^(场景|人物) (.+)$/)
        if (!mm) return true                        // 道具等未覆盖类型维持原判
        return mm[1] === '场景'
          ? !genScenes.has(mm[2])
          : !(genChars.has(mm[2]) || genChars.has(nameOfChar(mm[2])))
      }) }))
    .filter(x => x.miss.length)
  if (kfMiss.length) {
    try {
      await ElMessageBox.confirm(
        `有 ${kfMiss.length} 张镜头参考图缺设定图（${kfMiss.slice(0, 3).map(x => `${x.id}：${x.miss.join('、')}`).join('；')}${kfMiss.length > 3 ? '…' : ''}）。\n\n出图时不会带这些设定图，画面可能和角色/场景对不上。仍要继续吗？`,
        '批量出图缺设定图', { confirmButtonText: '继续出图', cancelButtonText: '取消', type: 'warning' })
    } catch { return }
  }
  batchState.on = true
  batchState.done = 0
  batchState.total = tasks.length
  batchAbort.value = false
  genBusy.value = 'batch'
  /* 批量包批（#3 方案 B）：单个后端 job 串行跑完整清单——进度 n/13 直达调度中心；
   * 停止 = job cancel（条目/每张边界生效）；页面刷新/路由切换不再丢批量。 */
  let cancelSent = false
  try {
    const r = await api.runImgQueue(store.pid, 'batch', {
      batch_items: tasks.map(t => ({ kind: t.type, id: t.id, count: t.count || 1, overrides: t.overrides })),
      megapixels: megapixels ?? null,
      skip_done: !!skipDone,                    // 未补齐视图：后端跳过已有图条目（断点续跑防呆）
    })
    currentImgJob.value = r.job_id
    const job = await pollJob(r.job_id, j => {
      const pr = j && j.progress
      if (pr && pr.total) {
        batchState.done = Math.min(pr.done, tasks.length)
        if (pr.detail) runningLabel.value = String(pr.detail)
      }
      if (batchAbort.value && j && !j.done && !cancelSent) {
        cancelSent = true
        api.jobCancel(r.job_id).catch(() => {})
        ElMessage.success('已请求停止——当前张完成后边界退出，已完成张保留')
      }
    })
    if (job.status === 'error') throw job.error || { code: 'INTERNAL', hint: '引擎执行失败' }
    // 回填：results 带 kind → 逐条 updateAsset（file=最新 + history 版本链）
    const res = job.result || {}
    let okTasks = 0
    for (const row of (res.results || [])) {
      if (row.ok && row.file) {
        updateAsset(row.kind, row.id, { file: row.file, historyAdd: row.history })
        okTasks++
      }
    }
    invalidateDeps()                               // file 批量变化 → 引用分级缓存失效重算
    if (job.status === 'cancelled' || batchAbort.value) {
      ElMessage.warning(`已中断：完成 ${okTasks}/${tasks.length} 个对象（已完成张保留，可随时继续）`)
    } else {
      ElMessage.success(`批量生成完成：成功 ${okTasks}/${tasks.length} 个对象`)
    }
  } catch (e) {
    notifyError(e, '批量生成失败')
  } finally {
    await refreshLibraryQuiet(store.pid)           // 批量结束统一静默重拉（兜底全站同步）
    invalidateDeps()
    genBusy.value = ''
    batchState.on = false
    runningLabel.value = ''
  }
}

function findLiveByGenId(type, id) {
  const arr = { character: characters.value, scene: scenes.value, prop: propsData.value, grid: grids.value }[type] || []
  return arr.find(x => genIdOf(type, x) === id) || null
}

/* ==================================================================
   资产操作行（每张卡右下角，两组两行）：以渲染函数承载，四类卡共用一份实现。
   ================================================================== */
const AssetOps = markRaw({
  name: 'AssetOps',
  props: { type: { type: String, required: true }, asset: { type: Object, required: true } },
  setup(props) {
    const canGen = computed(() => !library.demo)   // 2026-11-28：prop/frame 通道已就绪（四类资产同构）
    const histCount = computed(() => {
      // 含当前图：单图无版本链时也显示「历史 1」（进 Drawer 有删除/反推入口）
      const n = (Array.isArray(props.asset.history) ? props.asset.history : []).length
      return Math.max(n, currentFile(props.type, props.asset) ? 1 : 0)
    })
    const key = computed(() => keyOf(props.type, props.asset))
    const busy = computed(() => genBusy.value === key.value || genBusy.value === 'batch')
    // 「生成新版本」只打开统一生成台（数量在台内数值输入，默认 1）——不再直达执行模型
    const openWb = () => openWorkbench(props.type, props.asset)
    const openAt = anchor => openDetail(props.type, props.asset, anchor)
    return () => h('div', { class: 'asset-ops2' }, [
      // 主行：生成新版本（统一生成台） + 详情（Drawer）
      h('div', { class: 'ops-main' }, [
        h(ElButton, {
          size: 'small', type: 'primary',
          disabled: !canGen.value || !!busy.value || !hasPrompt(props.type, props.asset),
          onClick: openWb,
          title: !hasPrompt(props.type, props.asset)
            ? '这张卡还没有提示词——可在详情 Drawer 补写后「保存为默认」'
            : '打开统一生成台：prompt 编辑 / 数量数值输入 / 预览校验后确认（确认前不调用模型）',
        }, () => '生成新版本'),
        h(ElButton, { size: 'small', plain: true, onClick: () => openAt('') }, () => '详情'),
      ]),
      // 次行：历史 · 引用 · 指令单（text 小按钮，长内容全部进 Drawer）
      h('div', { class: 'ops-sub' }, [
        h(ElButton, { size: 'small', text: true, type: 'info',
                      onClick: () => openAt('history'),
                      title: '历史版本（文件/seed/时间 + 设为当前）——进详情 Drawer' },
          () => `历史 ${histCount.value}`),
        h('span', { class: 'ops-sep' }, '·'),
        h(ElButton, { size: 'small', text: true, type: 'info',
                      onClick: () => openAt('deps'),
                      title: '下游引用（rerun/review/info 分级）——进详情 Drawer' },
          () => '引用'),
        h('span', { class: 'ops-sep' }, '·'),
        h(ElButton, { size: 'small', text: true, type: 'info',
                      onClick: () => openAt('prompt'),
                      title: '指令单（Prompt 全文，可看可改可比）——进详情 Drawer' },
          () => '指令单'),
        h('span', { class: 'ops-sep' }, '·'),
        h(ElButton, { size: 'small', text: true, type: 'info',
                      loading: uploadingKey.value === key.value,
                      disabled: library.demo || !!uploadingKey.value,
                      onClick: () => openUpload(props.type, props.asset),
                      title: '手动上传/替换图片——与自动出图同一版本链归一（落 images/<类型>/ + history 追加）' },
          () => uploadingKey.value === key.value ? '上传中' : '上传'),
      ]),
    ])
  },
})

/* ---------- P1-03 资产筛选栏（状态/重要性/名称搜索，四类页签共享） ---------- */
const fState = ref('')             // '' | missing | ready | running
const fImp = ref('')               // 角色页签：'' | protagonist | supporting | minor
const fKw = ref('')
function _match(type, a) {
  const has = !!currentFile(type, a)
  if (fState.value === 'missing' && has) return false
  if (fState.value === 'ready' && !has) return false
  if (fState.value === 'running' && !isRunning(type, a)) return false
  if (type === 'character' && fImp.value && a.importance !== fImp.value) return false
  const kw = fKw.value.trim().toLowerCase()
  if (kw && !(`${a.id || ''} ${a.name || ''}`.toLowerCase().includes(kw))) return false
  return true
}
const filteredCharacters = computed(() => characters.value.filter(a => _match('character', a)))
const filteredScenes = computed(() => scenes.value.filter(a => _match('scene', a)))
const filteredProps = computed(() => propsData.value.filter(a => _match('prop', a)))
const filteredGrids = computed(() => grids.value.filter(a => _match('grid', a)))
const filteredCount = computed(() => ({
  char: filteredCharacters.value.length, scene: filteredScenes.value.length,
  prop: filteredProps.value.length, grid: filteredGrids.value.length,
}[tab.value] ?? 0))
const totalCount = computed(() => ({
  char: characters.value.length, scene: scenes.value.length,
  prop: propsData.value.length, grid: grids.value.length,
}[tab.value] ?? 0))
/* 筛选无命中（原列表非空）：中性提示，引导清筛选 */
const filterEmpty = computed(() => totalCount.value > 0 && filteredCount.value === 0)
function clearFilter() { fState.value = ''; fImp.value = ''; fKw.value = '' }

/* ---------- 页面 UI 状态 ---------- */
function switchProject(p) {
  if (p) setCurrent(p)
}
function reloadCurrent() {
  loadLibrary(store.pid)
}
function goPipeline() {
  router.push('/pipeline/' + store.pid)
}
const emptyTips = {
  char: { title: '还没有角色档案' },
  scene: { title: '还没有场景档案' },
  prop: { title: '还没有道具档案' },
  grid: { title: '还没有分镜宫格图' },
}
function emptyHint(stage, what) {
  if (library.emptyKind === 'no-project') return '这个项目刚创建，还没开始解析。去流水线导入小说并跑一遍，档案会自动生成。'
  return '「' + stage + '」这一步的产物还没生成；完成后，' + what + '会自动出现在这里。'
}

const sceneName = sid => (library.scenes.find(s => s.id === sid) || {}).name
  || (outline.scenes.find(s => s.id === sid) || {}).name || sid
const imp = v => ({
  protagonist: { label: '主角', type: 'danger' },
  supporting: { label: '配角', type: 'warning' },
  minor: { label: '客串', type: 'info' },
}[v] || { label: v || '未分级', type: 'info' })

/* ---------- 跳转高亮：/library/:pid?card=C01（编排库引用 chip 跳回这里）。
 *  首帧降级定稿：frame 页签已移除——关键帧 id 不再参与页签定位（数据保留，经编排台关键帧入口访问）。 ---------- */
function applyQuery() {
  const t = route.query.tab
  if (t && ['char', 'scene', 'prop', 'grid'].includes(t)) tab.value = t
  const id = route.query.card
  if (!id) return
  const hit = characters.value.find(c => c.id === id || c.name === id)
    || scenes.value.find(s => s.id === id) || propsData.value.find(p => p.id === id)
    || grids.value.find(f => f.id === id)
  if (!hit) return
  tab.value = id.startsWith('C') ? 'char'
    : scenes.value.some(s => s.id === id) ? 'scene'
    : propsData.value.some(p => p.id === id) ? 'prop'
    : 'grid'
  highlightId.value = id
  nextTick(() => {
    const el = document.getElementById('card-' + id)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  })
  setTimeout(() => { highlightId.value = null }, 2600)
}
onMounted(() => { loadDone(); initStore(); loadGridPlan() })
watch(() => route.query.card, () => nextTick(applyQuery), { immediate: true })
watch(() => route.query.tab, () => applyQuery)

/* URL → store：进入页面 / 直接改地址栏时，把路由 pid 同步进全局 store（其他页随之一致） */
watch(() => route.params.pid, v => { if (v && v !== store.pid) setCurrent(v) }, { immediate: true })

/* store → 数据 + URL：全局切换项目（任意页下拉 / 删除项目自动切换）→ 重拉档案，地址栏对齐 */
watch(() => store.pid, async (pid) => {
  if (pid && route.params.pid !== pid) router.replace({ path: '/library/' + pid, query: route.query })
  highlightId.value = null
  invalidateDeps()                                 // 换项目：引用缓存按项目隔离，直接失效
  await loadLibrary(pid || '')
  loadGridPlan()                               // 宫格规划状态跟随项目切换
}, { immediate: true })

/* ==================================================================
   动漫风立绘占位（内联 SVG 半身剪影）：按 persona.appearance 关键词
   决定发色 / 发型轮廓 / 服装色 / 肤色 / 体格 / 饰品，禁止 emoji。
   ================================================================== */
function shade(hex, amt) {
  const n = parseInt(hex.slice(1), 16)
  const r = Math.min(255, Math.max(0, (n >> 16) + amt))
  const g = Math.min(255, Math.max(0, ((n >> 8) & 255) + amt))
  const b = Math.min(255, Math.max(0, (n & 255) + amt))
  return '#' + ((r << 16) | (g << 8) | b).toString(16).padStart(6, '0')
}
const ACCENTS = ['#EC4899', '#2563EB', '#7C3AED', '#0EA5E9', '#F59E0B', '#10B981', '#EF4444', '#8B5CF6', '#14B8A6', '#6366F1', '#D97706', '#059669', '#E11D48', '#475569', '#A855F7']
function accentFor(id) {
  let h2 = 0
  for (const ch of String(id || '')) h2 = (h2 + ch.charCodeAt(0)) % 9973
  return ACCENTS[h2 % ACCENTS.length]
}
function portraitSpec(c) {
  const a = (c.persona && c.persona.appearance) || ''
  const g = (c.persona && c.persona.gender) || ''
  const has = (...ws) => ws.some(w => a.indexOf(w) >= 0)
  const female = g.indexOf('女') >= 0
  const hairColor = has('银色') ? '#D9DEE8'
    : has('亚麻') ? '#C9A96A'
    : has('金发') ? '#E2B44E'
    : has('染红', '杀马特') ? '#B3312F'
    : has('褐色') ? '#4A3226'
    : has('乌黑', '黑长', '黑发', '短发') ? '#181B22'
    : '#2A2E36'
  const hairStyle = has('羊角辫') ? 'buns'
    : has('马尾') ? 'ponytail'
    : has('卷发') ? 'curly'
    : has('齐肩') ? 'bob'
    : has('杀马特', '鸡窝') ? 'spiky'
    : has('长发', '披散', '披到') ? 'long'
    : 'short'
  const outfit = has('浅蓝') ? '#A9C4E4'
    : has('素白') ? '#F5F3EE'
    : has('白色OL') ? '#E8E6DE'
    : has('白衬衫') ? '#F0EFE9'
    : has('职业套装') ? '#33415E'
    : has('长裙') ? '#F3F1EC'
    : has('校服') ? '#CFE0F2'
    : has('背心') ? '#1B1E24'
    : has('牛仔') ? '#3E5A80'
    : female ? '#E9CBD3' : '#D6DDE8'
  const skin = has('小麦色') ? '#C98F66' : (female ? '#F3D9BF' : '#E9C29F')
  const acc = []
  if (has('眼镜')) acc.push('glasses')
  if (has('项链')) acc.push('gem')
  if (has('红玉坠')) acc.push('pendant')
  if (has('金属链', '链子')) acc.push('chain')
  if (has('经书', '合十')) acc.push('beads')
  return { hairColor, hairStyle, outfit, skin, acc, female, wide: has('肥胖', '微胖', '彪形') }
}
function portraitSvg(c, uid) {
  const s = portraitSpec(c)
  const gid = 'pg-' + (uid || c.id || 'x')
  const H = s.hairColor, HB = shade(H, -18), HS = shade(H, 42)
  const SK = s.skin, SKD = shade(SK, -34)
  const OF = s.outfit, OFD = shade(OF, -42)
  const AC = accentFor(c.id)
  const torso = s.wide
    ? 'M14 150 C14 112 32 86 60 84 C88 86 106 112 106 150 Z'
    : 'M22 150 C22 118 34 88 60 86 C86 88 98 118 98 150 Z'
  const collar = s.wide
    ? 'M48 86 L60 102 L72 86 L72 84 L48 84 Z'
    : 'M50 88 L60 102 L70 88 L70 86 L50 86 Z'
  let backHair = ''
  if (s.hairStyle === 'long') {
    backHair = `<path d="M36 46 C32 18 46 8 60 8 C74 8 88 18 84 46 L91 124 C70 134 50 134 29 124 Z" fill="${HB}"/>`
  } else if (s.hairStyle === 'bob') {
    backHair = `<path d="M37 44 C33 18 46 10 60 10 C74 10 87 18 83 44 L88 98 C70 108 50 108 32 98 Z" fill="${HB}"/>`
  } else if (s.hairStyle === 'curly') {
    backHair = `<path d="M37 44 C33 18 46 10 60 10 C74 10 87 18 83 44 L88 92 C70 102 50 102 32 92 Z" fill="${HB}"/>`
      + `<circle cx="40" cy="92" r="8" fill="${HB}"/><circle cx="52" cy="97" r="8" fill="${HB}"/><circle cx="64" cy="97" r="8" fill="${HB}"/><circle cx="76" cy="92" r="8" fill="${HB}"/>`
  } else if (s.hairStyle === 'ponytail') {
    backHair = `<path d="M73 30 C90 34 95 58 91 86 C89 100 82 105 77 100 C84 78 84 52 71 38 Z" fill="${HB}"/>`
  }
  let front = ''
  if (s.hairStyle === 'spiky') {
    front += `<path d="M39.5 52 L43 28 L49 41 L55 22 L60 39 L66 22 L72 41 L78 28 L80.5 52 C80.5 40 74 33 60 33 C46 33 39.5 40 39.5 52 Z" fill="${H}"/>`
  } else if (s.hairStyle === 'ponytail') {
    front += `<path d="M39.5 52 C36 24 47 15 60 15 C73 15 84 24 80.5 52 C80.5 40 72 30 60 31 C48 32 39.5 41 39.5 52 Z" fill="${H}"/>`
      + `<path d="M60 16 C57 22 54 27 50 31" stroke="${HB}" stroke-width="2" fill="none"/>`
  } else {
    front += `<path d="M39.5 52 C36 24 47 15 60 15 C73 15 84 24 80.5 52 C80.5 40 74 33 60 33 C46 33 39.5 40 39.5 52 Z" fill="${H}"/>`
  }
  if (s.hairStyle === 'long') {
    front += `<path d="M39.5 48 C36 66 35.5 88 39 110 C42.5 114 47.5 111.5 48.5 106 C45 88 44.5 64 46 46 Z" fill="${H}"/>`
      + `<path d="M80.5 48 C84 66 84.5 88 81 110 C77.5 114 72.5 111.5 71.5 106 C75 88 75.5 64 74 46 Z" fill="${H}"/>`
  } else if (s.hairStyle === 'bob') {
    front += `<path d="M39.5 48 C38 60 38 72 40.5 84 C43.5 86.5 46.5 85 47 81 C45 72 45 60 46 46 Z" fill="${H}"/>`
      + `<path d="M80.5 48 C82 60 82 72 79.5 84 C76.5 86.5 73.5 85 73 81 C75 72 75 60 74 46 Z" fill="${H}"/>`
  } else if (s.hairStyle === 'buns') {
    front += `<circle cx="38.5" cy="21" r="8.5" fill="${H}"/><circle cx="81.5" cy="21" r="8.5" fill="${H}"/>`
  } else if (s.hairStyle === 'curly') {
    front += `<circle cx="47" cy="35" r="5" fill="${H}"/><circle cx="56" cy="32.5" r="5.5" fill="${H}"/><circle cx="65" cy="33" r="5.5" fill="${H}"/><circle cx="73" cy="36" r="5" fill="${H}"/>`
  } else if (s.hairStyle === 'short') {
    front += `<path d="M40 48 L40 57 L43.5 56 L43.5 48 Z" fill="${H}"/><path d="M80 48 L80 57 L76.5 56 L76.5 48 Z" fill="${H}"/>`
  }
  const blush = s.female
    ? `<ellipse cx="49.5" cy="53" rx="3.2" ry="1.9" fill="#F2A3B1" opacity="0.4"/><ellipse cx="70.5" cy="53" rx="3.2" ry="1.9" fill="#F2A3B1" opacity="0.4"/>`
    : ''
  const accSvg = s.acc.map(k => {
    if (k === 'glasses') {
      return `<g fill="rgba(240,246,255,0.16)" stroke="#1B2433" stroke-width="2.2">`
        + `<rect x="44" y="42" width="13.5" height="10.5" rx="4"/><rect x="62.5" y="42" width="13.5" height="10.5" rx="4"/>`
        + `<path d="M57.5 46.5 L62.5 46.5" fill="none"/><path d="M44 46 L40.5 47" fill="none"/><path d="M76 46 L79.5 47" fill="none"/></g>`
    }
    if (k === 'gem') return `<path d="M48 90 Q60 99 72 90" stroke="#9FB4D8" stroke-width="1.8" fill="none"/><circle cx="60" cy="97" r="2.8" fill="#3E7BD6"/>`
    if (k === 'pendant') return `<path d="M60 86 L60 95" stroke="#7C8798" stroke-width="1.6"/><circle cx="60" cy="98" r="3" fill="#C0392B"/>`
    if (k === 'chain') return `<path d="M42 88 Q60 104 78 88" stroke="#9AA6B4" stroke-width="3" stroke-dasharray="5 3" fill="none"/>`
    if (k === 'beads') {
      return [[52, 94], [57, 96], [62, 96], [67, 94]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="2.2" fill="#7A5C3E"/>`).join('')
    }
    return ''
  }).join('')
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 150" role="img" aria-label="${c.name} 立绘">`
    + `<defs><linearGradient id="${gid}" x1="0" y1="0" x2="0.9" y2="1">`
    + `<stop offset="0" stop-color="${AC}" stop-opacity="0.34"/><stop offset="0.55" stop-color="${AC}" stop-opacity="0.10"/><stop offset="1" stop-color="#0B1120" stop-opacity="0"/>`
    + `</linearGradient></defs>`
    + `<rect width="120" height="150" fill="#111A2C"/><rect width="120" height="150" fill="url(#${gid})"/>`
    + backHair
    + `<path d="${torso}" fill="${OF}"/><path d="${collar}" fill="${OFD}"/>`
    + accSvg
    + `<path d="M53 58 L67 58 L67 80 Q60 85 53 80 Z" fill="${SK}"/><path d="M53 58 L67 58 L67 64 Q60 68 53 64 Z" fill="${SKD}" opacity="0.55"/>`
    + `<ellipse cx="60" cy="46" rx="19" ry="21" fill="${SK}"/>`
    + `<ellipse cx="41.5" cy="49" rx="3.4" ry="4.8" fill="${SK}"/><ellipse cx="78.5" cy="49" rx="3.4" ry="4.8" fill="${SK}"/>`
    + blush + front
    + `<path d="M46 25 C50 20 55 17.5 62 17" stroke="${HS}" stroke-width="2.6" fill="none" stroke-linecap="round" opacity="0.55"/>`
    + `</svg>`
}
</script>

<style scoped>
.lib-page { max-width: none; }   /* 2026-11-30 用户反馈「右侧留白太多」：去掉 1400px 帽子，卡片网格 auto-fill 自动吃满全宽 */
.proj-tag { margin-right: 6px; }

/* 画风锚点缩略图（页头 wb-sub 内联小图）：此前模板有 class 但本页从未定义样式——
   锚点图按原始分辨率渲染，高分辨率锚点图直接铺满内容区把页签/卡片顶下去
   （2026-11-29 截图实证）。钉死小尺寸：点击行为不变（新窗口看原图）。 */
.anchor-thumb {
  height: 30px; max-width: 64px; object-fit: cover; display: inline-block;
  vertical-align: middle; border-radius: 5px;
  border: 1px solid var(--el-border-color-light);
  cursor: zoom-in; margin-right: 6px;
}
.proj-pick { width: 210px; }
.run-label { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--el-color-warning); }
.demo-banner { margin-bottom: 14px; }
.demo-banner-title { font-weight: 600; }
.demo-banner-hint { display: block; font-size: 12px; color: var(--el-text-color-secondary); margin-top: 3px; font-weight: 400; }

.skel-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap: 14px; }
.skel-card { background: var(--el-bg-color-overlay); border: 1px solid var(--el-border-color-light); border-radius: 8px; padding: 16px; }
.skel-top { display: flex; gap: 14px; }

.err-panel {
  background: rgba(220, 38, 38, 0.07); border: 1px solid rgba(220, 38, 38, 0.45);
  border-radius: 12px; padding: 26px 28px; max-width: 720px; margin: 30px auto;
  text-align: center;
}
.err-title { font-size: 17px; font-weight: 700; color: #FCA5A5; margin-bottom: 10px; font-family: var(--wb-font-heading); }
.err-hint { font-size: 13.5px; line-height: 1.7; color: var(--el-text-color-regular); margin-bottom: 8px; }
.err-detail {
  font-size: 11.5px; line-height: 1.6; color: var(--el-text-color-placeholder); font-family: var(--wb-font-heading);
  background: rgba(255, 255, 255, 0.03); border-radius: 6px; padding: 8px 10px; margin-bottom: 16px;
  white-space: pre-wrap; word-break: break-all; text-align: left;
}

.lib-tabs :deep(.el-tabs__item) { font-size: 14px; }

/* P1-03 资产筛选栏 + 筛选空态 */
.lib-filter { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 0; margin-bottom: 10px; }
.filter-empty {
  padding: 40px 20px; text-align: center; font-size: 13px; color: var(--el-text-color-secondary);
  border: 1px dashed var(--el-border-color-lighter); border-radius: 10px;
}

/* 统一空态：中性（引导下一步） */
.wb-empty { display: flex; flex-direction: column; align-items: center; gap: 8px; padding: 46px 20px; text-align: center; }
.wb-empty-icon { color: var(--el-text-color-placeholder); opacity: 0.85; }
.wb-empty-title { font-size: 14.5px; font-weight: 600; color: var(--el-text-color-primary); }
.wb-empty-hint { font-size: 12.5px; line-height: 1.7; color: var(--el-text-color-secondary); max-width: 460px; }
.wb-empty-btn { margin-top: 6px; }

.card-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(400px, 100%), 1fr)); gap: 14px; }
.arc-card { background: var(--el-bg-color-overlay); }
.arc-card :deep(.el-card__body) { padding: 14px 16px; }

.flash-target { animation: wbTarget 2.4s ease; }
@keyframes wbTarget {
  0%, 55% { border-color: rgba(34, 197, 94, 0.85); box-shadow: 0 0 0 1px rgba(34, 197, 94, 0.45), 0 0 20px rgba(34, 197, 94, 0.22); }
  100% { border-color: var(--el-border-color); box-shadow: none; }
}

.name-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.name-row .name { font-size: 16px; font-weight: 700; color: var(--el-text-color-primary); }
.id-chip {
  font-size: 11px; color: var(--el-color-primary-light-3);
  border: 1px solid rgba(236, 72, 153, 0.35); border-radius: 4px; padding: 1px 6px;
  background: rgba(236, 72, 153, 0.08);
}
.char-top { display: flex; gap: 14px; margin-bottom: 4px; }
/* 角色图默认三视图（横版）→ 预览固定 16:9，不跟项目竖屏画幅裁切（2026-11-30） */
.portrait {
  position: relative; flex: 0 0 168px; width: 168px;
  aspect-ratio: 16 / 9; height: auto; border-radius: 10px; overflow: hidden;
  border: 1px solid var(--el-border-color-light); background: #111A2C;
}
.portrait img, .portrait .portrait-svg :deep(svg) { display: block; width: 100%; height: 100%; object-fit: cover; }
.portrait .thumb-img :deep(img) { width: 100%; height: 100%; object-fit: cover; cursor: zoom-in; }
.portrait-svg { width: 100%; height: 100%; }
.char-info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 7px; }
.one-liner { font-size: 12.5px; line-height: 1.55; color: var(--el-text-color-secondary); }

/* 一句话描述：外貌/设定原文截 1 行 + 「展开全文」进详情 Drawer */
.desc-line { display: flex; align-items: center; gap: 8px; min-width: 0; }
.desc-text {
  flex: 1; min-width: 0; font-size: 12.5px; line-height: 1.55; color: var(--el-text-color-regular);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.fold-link { flex: 0 0 auto; font-size: 12px; }

/* 卡面元信息行：审核三态 / 当前版本 / 生产引用数 */
.meta-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }

/* 场景 / 道具 / 分镜卡：左文右图（真图直读项目产物）。
   缩略图比例跟随项目画幅（--proj-ratio / --thumb-w 由 projRatioStyle 注入）。 */
.scene-body { display: flex; gap: 14px; margin-top: 8px; }
.scene-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
.scene-thumb {
  position: relative; flex: 0 0 var(--thumb-w, 168px); width: var(--thumb-w, 168px);
  aspect-ratio: var(--proj-ratio, 16 / 9); height: auto; border-radius: 9px; overflow: hidden;
  border: 1px solid var(--el-border-color-light); background: #0D1526; align-self: flex-start;
}
.scene-thumb img, .scene-thumb .thumb-img { display: block; width: 100%; height: 100%; }
.scene-thumb .thumb-img :deep(img) { width: 100%; height: 100%; object-fit: cover; cursor: zoom-in; }
.thumb-ph {
  position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
  font-size: 11px; color: var(--el-text-color-placeholder); background: repeating-linear-gradient(
    45deg, rgba(255, 255, 255, 0.025) 0 8px, transparent 8px 16px);
}
.run-veil {
  position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; gap: 6px;
  background: rgba(10, 16, 30, 0.55); color: #BFDBFE; font-size: 12px; z-index: 2;
}
.spin { animation: wbSpin 1s linear infinite; }
@keyframes wbSpin { to { transform: rotate(360deg); } }

.card-foot {
  display: flex; align-items: center; gap: 8px; margin-top: 12px;
  padding-top: 10px; border-top: 1px dashed var(--el-border-color-light);
}

/* 资产操作区（AssetOps 渲染函数产出的 DOM 挂在本页样式下）：两组两行 */
.asset-ops2 { display: flex; flex-direction: column; gap: 5px; width: 100%; }
.ops-main { display: flex; align-items: center; gap: 8px; }
.ops-sub { display: flex; align-items: center; gap: 2px; flex-wrap: wrap; }
.ops-sub .el-button { padding: 4px 6px; font-size: 12px; }
.ops-sep { color: var(--el-text-color-placeholder); font-size: 12px; user-select: none; }

/* 卡片手动上传：隐藏原生文件选择器 */
.hidden-file { display: none; }

/* 原始契约 JSON 编辑器 */
.raw-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.raw-state { font-size: 12px; color: var(--el-text-color-placeholder); }
.raw-gap { flex: 1; }
.raw-note {
  margin-top: 8px; font-size: 11.5px; line-height: 1.7; color: var(--el-text-color-secondary);
  background: rgba(148, 163, 184, 0.08); border: 1px dashed var(--el-border-color);
  border-radius: 7px; padding: 8px 10px;
}
.json-editor :deep(textarea) {
  font-family: Consolas, 'Cascadia Mono', Menlo, monospace;
  font-size: 12px; line-height: 1.6; white-space: pre; overflow: auto;
}
</style>
