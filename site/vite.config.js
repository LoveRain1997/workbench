import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  // Electron 桌面壳用 win.loadFile() 从 file:// 加载首页；Vite 默认 base:'/' 会生成
  // /assets/xxx 绝对路径，在 file:// 下被解析到盘符根 → JS/CSS 全 404 → 窗口白屏。
  // 相对路径对 http(vite dev server)/局域网部署同样兼容；项目是 hash 路由，无 history 回退问题。
  base: './',
  plugins: [vue()],
  build: {
    // P0-01（审查报告）：生产构建保留 sourcemap——线上运行时异常（如 'Ks' TDZ）可映射回源码定位
    sourcemap: true,
  },
})
