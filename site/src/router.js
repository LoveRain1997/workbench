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
  { path: '/settings', name: 'settings', component: () => import('./pages/Settings.vue'), meta: { title: '设置' } },
]

const router = createRouter({ history: createWebHashHistory(), routes })

/* 全局项目路由守卫：/library /arrange /pipeline /queue 无 pid 段时
   redirect 到带 projectStore.pid 的路径；store.pid 也为空才落 /（项目总览去新建）。
   pid 在 URL 上但与 store 不一致时放行——由页面 onMounted/立即 watch 把 store.pid 同步成 URL 值。 */
const PID_ROUTES = ['guide', 'library', 'arrange', 'pipeline', 'queue']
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
