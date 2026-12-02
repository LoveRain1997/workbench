<template>
  <div class="dance-page">
    <div class="dance-head">
      <h2>舞蹈流水线</h2>
      <p class="dim">上传图片与可选音乐/歌词，勾选舞蹈路线；后端自动生成任务并用统一 Runner 执行（不出分镜）。</p>
    </div>

    <el-card shadow="never" class="dance-card">
      <el-form label-width="120px">
        <el-form-item label="当前项目">
          <el-select v-model="pid" filterable placeholder="选择项目" style="width:320px">
            <el-option v-for="name in projectStore.list || []" :key="name" :label="name" :value="name" />
          </el-select>
        </el-form-item>

        <el-form-item label="舞蹈路线">
          <el-switch v-model="route" active-text="舞蹈（音乐+卡点）" inactive-text="短剧（角色/场景/道具）" />
        </el-form-item>

        <el-form-item label="参考图片">
          <input type="file" multiple accept="image/*" @change="onImages" />
          <div class="dim">已选 {{ images.length }} 张：{{ images.map(f => f.name).join('、') }}</div>
        </el-form-item>

        <el-form-item label="音乐 或 视频">
          <input type="file" accept="audio/*" @change="music = $event.target.files[0] || null" />
          <div class="dim">或直接传视频（后端自动提取音频作歌曲识别依据）</div>
          <input type="file" accept="video/*" @change="videoFile = $event.target.files[0] || null" style="margin-top:4px" />
        </el-form-item>

        <el-form-item label="歌词（可选）">
          <input type="file" accept=".txt,.srt" @change="lyrics = $event.target.files[0] || null" />
          <el-input v-model="lyricText" type="textarea" :rows="3" placeholder="或直接粘贴逐句歌词（逐字保留，不编造；无 SRT 时按均匀估划切分并如实标注）" />
        </el-form-item>

        <el-form-item label="完整 project.json（可选）">
          <input type="file" accept=".json,application/json" @change="projectFile = $event.target.files[0] || null" />
          <div class="dim">外部 AI（Skillpack）产出的完整 project.json——选了它将原样执行，上方表单全部忽略</div>
        </el-form-item>

        <el-form-item label="视频工作流（可选）">
          <input type="file" accept=".json,application/json" @change="videoWorkflow = $event.target.files[0] || null" :disabled="!!projectFile" />
          <div class="dim">不传则使用工作台设置页已导入的自定义视频工作流；必须为 API 格式（Dev Mode → Export (API)）</div>
        </el-form-item>

        <el-form-item label="生图工作流（可选）">
          <input type="file" accept=".json,application/json" @change="imageWorkflow = $event.target.files[0] || null" />
          <div class="dim">想先出角色/场景/道具图时再传；不传则只用上传的图片作视频参考</div>
        </el-form-item>

        <el-form-item label="每段秒数">
          <el-input-number v-model="seconds" :min="2" :max="15" :step="0.5" />
        </el-form-item>

        <el-form-item label="提示词">
          <el-input v-model="prompt" type="textarea" :rows="2" placeholder="留空使用默认舞蹈提示词" />
        </el-form-item>

        <el-form-item label="CF 地址">
          <el-input v-model="baseUrl" placeholder="http://127.0.0.1:8188（留空走自动发现）" style="width:360px" />
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="submitting" @click="submit">生成</el-button>
          <el-button v-if="task" @click="refresh">刷新状态</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card v-if="task" shadow="never" class="dance-card">
      <template #header>任务 {{ task }} · 状态：{{ status.status || '—' }}</template>
      <el-progress v-if="status.status === 'running'" :percentage="30" :show-text="false" />
      <p v-if="status.error" class="err">{{ status.error }}</p>
      <pre v-if="status.log && status.log.length" class="log">{{ status.log.slice(-15).join('\n') }}</pre>
      <div v-if="status.outputs && status.outputs.length" class="outputs">
        <a v-for="f in status.outputs" :key="f" :href="mediaUrl(pid, f)" target="_blank">{{ f }}</a>
      </div>
      <div v-if="status.merged">
        <a :href="mediaUrl(pid, status.merged)" target="_blank" class="merged">观看合成视频 →</a>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, onUnmounted } from 'vue'
import { ElMessage } from 'element-plus'
import { req, mediaUrl } from '../api'
import { projectStore, refreshList } from '../store/project'

const pid = ref(projectStore.pid || '')
const route = ref(true)
const images = ref([])
const music = ref(null)
const lyrics = ref(null)
const lyricText = ref('')
const videoWorkflow = ref(null)
const videoFile = ref(null)
const imageWorkflow = ref(null)
const projectFile = ref(null)
const seconds = ref(12.5)
const prompt = ref('')
const baseUrl = ref('')
const submitting = ref(false)
const task = ref('')
const status = reactive({})
let timer = null

function onImages(e) { images.value = Array.from(e.target.files || []) }
function onMusic(e) { music.value = e.target.files[0] || null }
function onVideo(e) { videoFile.value = e.target.files[0] || null }

async function submit() {
  if (!pid.value) return ElMessage.error('请先选择项目')
  if (!projectFile.value && !videoWorkflow.value && !music.value && !videoFile.value) return ElMessage.error('请至少上传音乐或视频（配合参考图片）')
  if (!projectFile.value && !music.value && !videoFile.value && !videoWorkflow.value) return ElMessage.error('请上传视频工作流 API JSON')
  submitting.value = true
  try {
    const fd = new FormData()
    fd.append('pid', pid.value)
    fd.append('route', route.value ? 'dance' : 'drama')
    fd.append('seconds', String(seconds.value))
    fd.append('prompt', prompt.value || '')
    fd.append('lyric_text', lyricText.value || '')
    fd.append('base_url', baseUrl.value || '')
    if (projectFile.value) {
      fd.append('project_file', projectFile.value)
    } else {
      images.value.forEach(f => fd.append('images', f))
      if (music.value) fd.append('music', music.value)
      if (videoFile.value) fd.append('video_file', videoFile.value)
      if (lyrics.value) fd.append('lyrics', lyrics.value)
      fd.append('video_workflow', videoWorkflow.value)
      if (imageWorkflow.value) fd.append('image_workflow', imageWorkflow.value)
    }
    const r = await req('/api/dance/run', { method: 'POST', body: fd })
    task.value = r.task
    ElMessage.success('任务已启动：' + r.task)
    await refresh()
    clearInterval(timer)
    timer = setInterval(refresh, 5000)
  } catch (e) { ElMessage.error(e?.message || String(e)) } finally { submitting.value = false }
}

async function refresh() {
  if (!task.value) return
  try { Object.assign(status, await req(`/api/dance/status/${encodeURIComponent(pid.value)}/${encodeURIComponent(task.value)}`)) }
  catch (e) { ElMessage.error(e?.message || String(e)) }
}

onMounted(async () => { await refreshList(); if (!pid.value && projectStore.list?.length) pid.value = projectStore.list[0] })
onUnmounted(() => clearInterval(timer))
</script>

<style scoped>
.dance-page { padding: 18px 22px; max-width: 980px; }
.dance-head h2 { margin: 0 0 4px; font-size: 20px; }
.dance-card { margin-top: 14px; }
.dim { color: #909399; font-size: 12px; }
.err { color: #f56c6c; }
.log { max-height: 240px; overflow: auto; background: #f6f8fa; padding: 10px; font-size: 12px; }
.outputs a, .merged { display: block; margin: 4px 0; color: #409eff; }
</style>
