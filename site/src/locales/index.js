/* vue-i18n 入口：单一 zh-CN 语言包（结构标准，后续加 locale 只需新增目录）。
 * 命名空间：common（跨页通用）/ app（全局壳）/ projects（项目总览+新建向导）/
 * queue / pipeline / settings / library / arrange / drawer / gen（生成台）——迁移时逐步补。 */
import { createI18n } from 'vue-i18n'
import common from './zh-CN/common'
import app from './zh-CN/app'
import projects from './zh-CN/projects'

const messages = {
  'zh-CN': { common, app, projects },
}

export const i18n = createI18n({
  legacy: false,            // Composition API（<script setup> 里用 const { t } = useI18n()）
  locale: 'zh-CN',
  fallbackLocale: 'zh-CN',
  messages,
  missingWarn: false,       // 迁移期：缺键静默（避免控制台刷屏），迁移完可打开排查
  fallbackWarn: false,
})
