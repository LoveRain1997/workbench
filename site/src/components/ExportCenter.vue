<template>
  <el-popover placement="bottom-end" :width="448" trigger="click" popper-class="export-center-pop">
    <template #reference>
      <el-button size="small" type="primary" plain :icon="Download" :disabled="disabled || !pid">
        导出中心 ▾
      </el-button>
    </template>

    <div class="ec-wrap">
      <div class="ec-head">
        <div class="ec-title">导出中心 · 选对包再下载</div>
        <div class="ec-sub">同一个项目，不同去处——按用途选，不要混用。</div>
      </div>

      <!-- ① AI 资料包（首位）：用外部 AI 完成流水线 -->
      <div v-if="mode === 'pipeline'" class="ec-card">
        <div class="ec-card-head">
          <el-icon class="ec-icon"><Document /></el-icon>
          <div class="ec-card-body">
            <div class="ec-name">AI 资料包 <span class="ec-ext">skillpack.zip</span><span class="ec-badge ec-badge-brand">用外部 AI 完成流水线</span></div>
            <div class="ec-desc">
              下载 zip 发给外部 AI，它按包内 SKILL.md 跑完五阶段（大纲→角色→美术→剧本→分镜），
              回传结果包后导入到本项目。不知道怎么弄？点「帮助」看分步教程。
            </div>
          </div>
        </div>
        <div class="ec-actions">
          <el-button size="small" type="primary" plain @click="downloadSkill">下载资料包</el-button>
          <el-button size="small" plain @click="helpVisible = true">帮助</el-button>
          <el-button size="small" plain @click="emit('import-skill')">导入结果包…</el-button>
        </div>
      </div>

      <!-- ① 物料包（导演台模式首位）：外部生成产物回填 -->
      <div v-if="mode === 'arrange'" class="ec-card">
        <div class="ec-card-head">
          <el-icon class="ec-icon"><FolderOpened /></el-icon>
          <div class="ec-card-body">
            <div class="ec-name">物料包 <span class="ec-ext">bundle.zip</span><span class="ec-badge ec-badge-alt">外部回填</span></div>
            <div class="ec-desc">
              给外部模型 / 人工生成物料用：包内是全部流水线契约与待生成清单。
              生成后把产物填回包里，用「导入物料包」带回来（过质量门才落盘）。
            </div>
          </div>
        </div>
        <div class="ec-actions">
          <el-button size="small" plain :loading="busy === 'bundle'" :disabled="disabled" @click="downloadBundle">下载物料包</el-button>
          <el-button size="small" plain @click="emit('import-bundle')">导入物料包…</el-button>
        </div>
      </div>

      <!-- ② 导演包：本机 ComfyUI 插件导入出片（普通卡片，不抢首位） -->
      <div class="ec-card">
        <div class="ec-card-head">
          <el-icon class="ec-icon"><VideoCamera /></el-icon>
          <div class="ec-card-body">
            <div class="ec-name">导演包 <span class="ec-ext">.mmxpack.zip</span><span class="ec-badge ec-badge-alt">本机 ComfyUI 插件出片</span></div>
            <div class="ec-desc">
              给本机 ComfyUI 的 MiniMax H3 Director 插件用：插件工具栏点「导入导演包」，
              按分镜段、参考图和提示词直接生成视频。
            </div>
            <div class="ec-links">
              <a href="https://github.com/AIMixer/ComfyUI_MiniMaxH3_Director" target="_blank" rel="noopener">插件 GitHub</a>
              <span class="ec-link-sep">·</span>
              <a href="https://space.bilibili.com/1997403556" target="_blank" rel="noopener">作者 B 站主页</a>
            </div>
          </div>
        </div>
        <div class="ec-actions">
          <el-button size="small" plain :loading="busy === 'mmx'" :disabled="disabled" @click="downloadMmx">
            下载导演包
          </el-button>
        </div>
      </div>

      <div class="ec-foot">三种包互不通用：资料包只给 AI agent，导演包只给 ComfyUI 插件，物料包只做产物回填。</div>
    </div>

    <!-- AI 资料包使用教程（用户工作流：发 zip 给 AI → 回传 result.zip → 导入） -->
    <el-dialog v-model="helpVisible" title="AI 资料包 · 使用教程" width="620" append-to-body>
      <div class="eh-steps">
        <div class="eh-step">
          <span class="eh-no">1</span>
          <div>
            <b>下载资料包</b>
            <p>点「下载资料包」拿到 <span class="ec-mono">skillpack.zip</span>——内含 SKILL.md 执行手册、小说全文和五阶段规则。</p>
          </div>
        </div>
        <div class="eh-step">
          <span class="eh-no">2</span>
          <div>
            <b>把 zip 原样发给外部 AI</b>
            <p>打开 WorkBuddy / 任意 AI 对话，<b>上传 zip 文件</b>并附下面这段提示词发送：</p>
          </div>
        </div>
        <div class="eh-step">
          <span class="eh-no">3</span>
          <div>
            <b>AI 跑完五阶段并回传结果包</b>
            <p>AI 按包内手册产出 outline → cast → art → script → storyboard 五份契约 JSON（每阶段过质量门），最后打包成 <span class="ec-mono">result.zip</span> 发回给你。</p>
          </div>
        </div>
        <div class="eh-step">
          <span class="eh-no">4</span>
          <div>
            <b>导入到项目</b>
            <p>点「导入结果包…」选择 result.zip——本地已有的阶段自动跳过（永不覆盖），过质量门才落盘。</p>
          </div>
        </div>
      </div>
      <div class="eh-hint-block">
        <div class="eh-hint-head">
          <span>发给 AI 时附上这段提示词：</span>
          <el-button size="small" type="primary" plain @click="copySkillHint">复制</el-button>
        </div>
        <el-input :model-value="SKILL_HINT" type="textarea" :rows="7" readonly class="eh-hint-text" />
      </div>
    </el-dialog>
  </el-popover>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Download, Document, VideoCamera, FolderOpened } from '@element-plus/icons-vue'
import { api, notifyError } from '../api'

const props = defineProps({
  pid: { type: String, default: '' },
  disabled: { type: Boolean, default: false },
  mode: { type: String, default: 'pipeline' }, // pipeline: 资料包(首位)+导演包；arrange: 物料包(首位)+导演包
})
const emit = defineEmits(['import-skill', 'import-bundle'])
const busy = ref('')
const helpVisible = ref(false)

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

async function downloadMmx() {
  if (!props.pid || busy.value) return
  busy.value = 'mmx'
  try {
    const { blob, filename } = await api.exportMmxpack(props.pid)
    saveBlob(blob, filename)
    ElMessage.success(`导演包已下载：${filename}（在 ComfyUI 导演台点「导入导演包」）`)
  } catch (e) {
    notifyError(e, '导出导演包失败')
  } finally { busy.value = '' }
}

function downloadSkill() {
  if (!props.pid) return
  window.open(`/api/skillpack/${encodeURIComponent(props.pid)}`, '_blank')
  ElMessage.info('AI 资料包已开始下载——发给外部 AI，跑完拿回结果包再导入（用法见「帮助」）')
}

async function downloadBundle() {
  if (!props.pid || busy.value) return
  busy.value = 'bundle'
  try {
    const { blob, filename } = await api.exportBundle(props.pid)
    saveBlob(blob, filename)
    ElMessage.success(`物料包已下载：${filename}（外部生成后，用「导入物料包」带回来）`)
  } catch (e) {
    notifyError(e, '导出物料包失败')
  } finally { busy.value = '' }
}

const SKILL_HINT = `我发给你一个 zip 资料包（小说→短剧流水线）。请解压后阅读根目录 SKILL.md 并严格按它执行：
1. 用 novel/book.txt 作为唯一原文，按五阶段顺序产出契约 JSON：outline → cast → art → script → storyboard；
2. 出生设定 config/project.json 全链只读（画幅/集数/时长/语言分工以它为准，机器提示词字段一律英文）；
3. 每阶段产物必须通过质量门：有 node 环境就跑 python run_pipeline.py --gate <stage> out/<stage>.json，没有 node 就严格按 skills/novel-<stage>/references/ 规则原文自检；
4. 五阶段全部通过后，把 out/ 目录下的五个 JSON 打包成 result.zip 发回给我。不要改动包内其他文件。`

async function copySkillHint() {
  try {
    await navigator.clipboard.writeText(SKILL_HINT)
    ElMessage.success('提示词已复制——发送时记得附上 skillpack.zip 文件')
  } catch {
    ElMessage.error('复制失败（浏览器剪贴板权限），请手动选择文本复制')
  }
}
</script>

<style scoped>
.ec-wrap { display: flex; flex-direction: column; gap: 10px; }
.ec-head { padding-bottom: 4px; }
.ec-title { font-size: var(--ds-font-size-md); font-weight: var(--ds-font-weight-bold); color: var(--ds-color-text-primary); }
.ec-sub { font-size: var(--ds-font-size-xs); color: var(--ds-color-text-muted); margin-top: 3px; }
.ec-card { border: 1px solid var(--ds-color-border-subtle); border-radius: 8px; padding: 10px 12px; background: var(--ds-color-bg-raised); }
.ec-card-head { display: flex; gap: 10px; align-items: flex-start; }
.ec-icon { font-size: 20px; color: var(--ds-color-info); margin-top: 2px; }
.ec-card-body { flex: 1; min-width: 0; }
.ec-name { font-size: var(--ds-font-size-sm); font-weight: var(--ds-font-weight-bold); color: var(--ds-color-text-primary); display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.ec-ext { font-size: var(--ds-font-size-2xs); font-weight: var(--ds-font-weight-regular); color: var(--ds-color-text-secondary); font-family: var(--ds-font-mono); }
.ec-badge { font-size: var(--ds-font-size-2xs); font-weight: var(--ds-font-weight-regular); border-radius: 3px; padding: 1px 5px; }
.ec-badge-brand { color: var(--ds-color-brand); background: var(--ds-color-brand-soft); border: 1px solid var(--ds-color-border-subtle); }
.ec-badge-alt { color: var(--ds-color-text-secondary); background: var(--ds-color-bg-hover); }
.ec-desc { font-size: var(--ds-font-size-xs); line-height: 1.55; color: var(--ds-color-text-secondary); margin-top: 4px; }
.ec-links { margin-top: 5px; font-size: var(--ds-font-size-2xs); }
.ec-links a { color: var(--ds-color-info); text-decoration: none; }
.ec-links a:hover { text-decoration: underline; }
.ec-link-sep { color: var(--ds-color-text-muted); margin: 0 4px; }
.ec-actions { display: flex; gap: 8px; margin-top: 9px; padding-left: 30px; }
.ec-foot { font-size: var(--ds-font-size-2xs); color: var(--ds-color-text-muted); line-height: 1.5; border-top: 1px dashed var(--ds-color-border-subtle); padding-top: 8px; }
.ec-mono { font-family: var(--ds-font-mono); font-size: var(--ds-font-size-2xs); color: var(--ds-color-text-primary); background: var(--ds-color-bg-hover); border-radius: 3px; padding: 0 4px; }
</style>

<style>
/* 帮助教程（el-dialog append-to-body，需全局样式；--ds-* 均为 :root 级全局变量） */
.eh-steps { display: flex; flex-direction: column; gap: 12px; }
.eh-step { display: flex; gap: 10px; align-items: flex-start; }
.eh-no { flex: none; width: 22px; height: 22px; border-radius: 50%; background: var(--ds-color-brand-soft); color: var(--ds-color-brand); font-weight: var(--ds-font-weight-bold); font-size: var(--ds-font-size-xs); display: flex; align-items: center; justify-content: center; margin-top: 1px; }
.eh-step b { color: var(--ds-color-text-primary); font-size: var(--ds-font-size-sm); }
.eh-step p { margin: 3px 0 0; font-size: var(--ds-font-size-xs); line-height: 1.6; color: var(--ds-color-text-secondary); }
.eh-hint-block { margin-top: 14px; border-top: 1px dashed var(--ds-color-border-subtle); padding-top: 10px; }
.eh-hint-head { display: flex; justify-content: space-between; align-items: center; font-size: var(--ds-font-size-xs); color: var(--ds-color-text-primary); margin-bottom: 6px; }
.eh-hint-text textarea { font-family: var(--ds-font-mono); font-size: var(--ds-font-size-2xs) !important; }
</style>
