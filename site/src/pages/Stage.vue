<template>
  <div>
    <el-page-header :content="`阶段 ${n} · ${title}`" @back="$router.push(`/pipeline/${$route.params.pid}`)" />

    <el-row :gutter="16" style="margin-top:16px">
      <el-col :span="10">
        <el-card header="输入">
          <el-input v-if="n === 1" v-model="inputText" type="textarea" :rows="14"
            placeholder="粘贴小说原文（第一阶段：大纲解析）" />
          <div v-else>
            <el-alert type="success" :closable="false"
              :title="`自动携带上游产物：${upstreamTitles}`" />
            <el-input v-model="inputText" type="textarea" :rows="6" style="margin-top:12px"
              placeholder="补充说明（可空）" />
          </div>
          <el-button type="primary" style="margin-top:12px" :loading="running" @click="run">
            执行（当前 LLM：{{ activeName }}）
          </el-button>
        </el-card>
      </el-col>

      <el-col :span="14">
        <el-card header="产物 JSON">
          <el-empty v-if="!result" description="尚未执行" />
          <pre v-else style="margin:0;white-space:pre-wrap;font-size:12px;max-height:60vh;overflow:auto">{{ pretty }}</pre>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api, req, notifyError } from '../api'
import { projectStore as store, setCurrent, initStore } from '../store/project'

const route = useRoute()
const n = computed(() => Number(route.params.n))
const title = ref('')
const upstreamTitles = ref('')
const inputText = ref('')
const running = ref(false)
const result = ref(null)
const pretty = computed(() => JSON.stringify(result.value, null, 1))
const activeName = ref('')

const STAGE_TITLES = { 1: '大纲', 2: '角色', 3: '美术', 4: '剧本', 5: '站位', 6: '分镜' }

/* URL → store：进入页面时把路由 pid 同步进全局 store（其他页随之一致） */
watch(() => route.params.pid, v => { if (v && v !== store.pid) setCurrent(v) }, { immediate: true })

async function loadPipeline() {
  const pid = route.params.pid
  if (!pid) return
  const data = await req(`/api/pipeline/${encodeURIComponent(pid)}`)
  const s = data.stages.find(x => x.n === n.value)
  title.value = s?.title || STAGE_TITLES[n.value] || ''
  try {
    const art = await req(`/api/stage/${encodeURIComponent(pid)}/${n.value}/artifacts`)
    result.value = art.result
  } catch { /* 尚无产物 */ }
}

async function run() {
  running.value = true
  try {
    const r = await req(`/api/stage/${encodeURIComponent(route.params.pid)}/${n.value}/run`, {
      method: 'POST', body: JSON.stringify({ input_text: inputText.value }),
    })
    result.value = r.result
    ElMessage.success(`阶段 ${n.value} 完成，JSON 已落盘`)
  } catch (e) { notifyError(e, `阶段 ${n.value} 执行失败`) } finally { running.value = false }
}

onMounted(async () => {
  initStore()
  const pv = await api.providers()
  const act = pv.providers.find(p => p.id === pv.active_id)
  activeName.value = act?.name || '未配置'
  await loadPipeline()
})
</script>
