import { createRouter, createWebHashHistory } from 'vue-router'
import { projectStore } from './store/project'

/* 带 pid 的页面统一参数名 :pid；缺段由下方守卫补全（来源 = 全局项目 store）。
   /stage 阶段工作区路由已下线（pages/Stage.vue 文件保留不删）——阶段执行统一在流水线页。 */
const routes = [
  { path: '/', name: 'projects', component: () => import('./pages/Projects.vue'), meta: { title: '项目总览' } },
  { path: '/guide/:pid?', name: 'guide', component: () => import('./pages/Guide.vue'), meta: { title: '制作引导' } },
  { path: '/pipeline/:pid?', name: 'pipeline', component: () => import('./pages/Pipeline.vue'), meta: { title: '流水线' } },
  { path: '/queue/:pid?', name: 'queue', component: () => import('./pages/Queue.vue'), meta: { title: '生成调度中心' } },
  { path: '/library/:pid?', name: 'library', component: () => import('./pages/Library.vue'), meta: { title: '资料库' } },
  { path: '/arrange/:pid?', name: 'arrange', component: () => import('./pages/Arrange.vue'), meta: { title: '分镜导演台' } },
  { path: '/dance/:pid?', name: 'dance', component: () => import('./pages/Dance.vue'), meta: { title: '舞蹈流水线' } },
  { path: '/settings', name: 'settings', component: () => import('./pages/Settings.vue'), meta: { title: '设置' } },
]

const router = createRouter({ history: createWebHashHistory(), routes })

/* 旧标签页护栏（2026-11-30）：页面常开 + hash 路由不重载 → 前端重新构建后，旧页
   lazy 加载新命名 chunk 必 404（白屏/功能失效）。识别到 chunk 加载失败自动刷新
   一次拿新构建——比让用户面对坏页面强。用 sessionStorage 防循环（新构建也缺块时）。 */
router.onError((error, to) => {
  const msg = String(error?.message || '')
  if (/Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module/i.test(msg)) {
    const key = 'wb-chunk-reload'
    if (!sessionStorage.getItem(key)) {
      sessionStorage.setItem(key, String(Date.now()))
      window.location.replace(to?.fullPath || window.location.hash.slice(1) || '/')
    }
  }
})

/* 全局项目路由守卫：/library /arrange /pipeline /queue 无 pid 段时
   redirect 到带 projectStore.pid 的路径；store.pid 也为空才落 /（项目总览去新建）。
   pid 在 URL 上但与 store 不一致时放行——由页面 onMounted/立即 watch 把 store.pid 同步成 URL 值。 */
const PID_ROUTES = ['guide', 'library', 'arrange', 'pipeline', 'queue', 'dance']
router.beforeEach((to) => {
  if (!PID_ROUTES.includes(to.name)) return true
  const p = to.params
  if (!p.pid) {
    if (!projectStore.pid) return { path: '/' }
    return { path: `/${to.name}/${encodeURIComponent(projectStore.pid)}`, query: to.query }
  }
  return true
})

export default router
