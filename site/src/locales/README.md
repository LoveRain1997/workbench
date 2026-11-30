# vue-i18n 文案迁移指南

结构：`src/locales/` = 语言包唯一来源。

```
locales/
  index.js          # createI18n（legacy:false, zh-CN），main.js 里 app.use(i18n)
  zh-CN/
    common.js       # 跨页通用：按钮/状态/引用计数（common.actions.* common.states.* common.refs.*）
    app.js          # 全局壳 App.vue（app.menu.* app.engine.* app.errorBanner.*）
    projects.js     # 项目总览+新建向导（projects.head/sort/empty/card/trash/wizard/toasts）
    queue.js        # 生成调度（待迁移）
    pipeline.js     # 流水线（待迁移）
    settings.js     # 设置（待迁移）
    library.js      # 资料库（待迁移）
    arrange.js      # 分镜导演台（待迁移）
```

## 用法

- `<script setup>`：`const { t } = useI18n()` → `t('projects.toasts.created', { name: r.name })`
- 模板插值：`{{ $t('projects.head.sub', { n: projects.length }) }}`
- 动态属性：`:title="$t('...')"`、`:label="$t('...')"`、`:placeholder="$t('...')"`
- 带变量：语言包里 `'被 {n} 个镜头引用'`，调用 `t('common.refs.cited', { n: total })`

## 已迁移

- [x] App.vue（全局壳，全量）
- [x] Projects.vue（总览+向导，全量：页头/排序/空态/卡片/回收站/向导表单/toast/确认框）

## 待迁移清单（按同模式做）

- [ ] Pipeline.vue / Queue.vue / Settings.vue / Library.vue / Arrange.vue / GenerationWorkbench.vue / AssetDetailDrawer.vue / BatchWorkbench.vue
- 迁移同时顺手执行文案人话化：不留开发纪要（§/P0-xx/日期）、去英文内部术语（job→任务、fixture/vendor 不出现在 UI）、引用计数用「被 N 个镜头引用」句式、tooltip 只保留用户需要的因果说明。

## 纪律

1. 新增 UI 文案一律先写进语言包再引用——禁止模板里裸写中文串（code comment 里的中文不受限）。
2. key 用语义命名（`projects.wizard.aspect`），不用行号键。
3. 文案变更只改语言包，不回改模板。
