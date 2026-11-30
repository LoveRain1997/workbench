import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import App from './App.vue'
import router from './router'
import { i18n } from './locales'
import './styles/design-tokens.css'   // 设计系统 token 唯一来源（§6.6.9：组件一律消费 --ds-* 变量）
import './style.css'

const app = createApp(App)
/* 渲染错误全局兜底：sessionStorage 留痕（跨刷新可查），控制台照常输出。
 * 没有它，单个卡片 slot 渲染抛错只会让该卡静默消失，极难排查。 */
app.config.errorHandler = (err, inst, info) => {
  try {
    const log = JSON.parse(sessionStorage.getItem('wb-err') || '[]')
    log.push(String((err && (err.stack || err.message)) || err).slice(0, 600) + ' | info=' + info)
    sessionStorage.setItem('wb-err', JSON.stringify(log.slice(-6)))
  } catch { /* 隐私模式等：忽略 */ }
  console.error('[wb-errorHandler]', err, info)
}
app.use(ElementPlus, { locale: zhCn }).use(i18n).use(router).mount('#app')

/* 动态 chunk 加载失败自动恢复（2026-11-29）：后端 rebuild 换 hash 后，旧页签仍引用
 * 已删除的 assets/*.js → "Failed to fetch dynamically imported module"。
 * vite:preloadError 统一捕获 → 强制整页重载拉新 index.html；sessionStorage 防重载死循环。 */
window.addEventListener('vite:preloadError', () => {
  const key = 'wb-preload-reload-at'
  const last = Number(sessionStorage.getItem(key) || 0)
  if (Date.now() - last > 10000) {          // 10s 内只自动重载一次，防回环
    sessionStorage.setItem(key, String(Date.now()))
    window.location.reload()
  }
})
