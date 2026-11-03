import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
// Element Plus 组件/样式按需自动导入（vite.config.js 的 ElementPlusResolver）；
// 暗色变量仍全局引入，供主题切换
import 'element-plus/theme-chalk/dark/css-vars.css'
// JS API（ElMessage/ElMessageBox 以函数调用，不经模板解析器）的样式需显式引入
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/message-box/style/css'
// 数学公式排版（KaTeX）：字体经 vite 打进产物，离线可用，不依赖 CDN。
// 只在此处引入 CSS——utils/markdown.js 保持零样式副作用，便于单测。
import 'katex/dist/katex.min.css'

import App from './App.vue'
// Markdown 代码块「复制」按钮的全局事件委托（所有 v-html 渲染处自动生效）
import { installMarkdownCodeCopy } from './utils/codeCopy'
// 任务完成/失败/待确认音效：全局只挂一次（各视图分别挂会在 keep-alive 下播两遍）
import { installJobSounds } from './utils/sound'

// ★ 主题模式由 themeStore 管理（data-theme 属性 + dark class）
// 不再硬编码 dark class，支持日间/夜间切换
import './stores/themeStore'

// 路由配置
const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'home', component: () => import('./views/HomeView.vue') },
    { path: '/result/:jobId', name: 'result', component: () => import('./views/ResultView.vue') },
    { path: '/history', name: 'history', component: () => import('./views/HistoryView.vue') },
    { path: '/models', name: 'models', component: () => import('./views/ModelsView.vue') },
    { path: '/search', name: 'web-search', component: () => import('./views/WebSearchView.vue') },
    { path: '/templates', name: 'templates', component: () => import('./views/TemplatesView.vue') },
    { path: '/storage', name: 'storage', component: () => import('./views/StorageCleanupView.vue') },
    // ★ 兜底：后端 SPA fallback 对任意路径都返回 index.html，没有这条会渲染成「壳在、内容空白」的假死页面
    //   （/result 漏 id、手输错路径、旧书签指向已删路由都会落到这里）。必须放最后一条。
    { path: '/:pathMatch(.*)*', name: 'not-found', redirect: '/' },
  ],
})

// Pinia 状态管理
const pinia = createPinia()

// 创建 Vue 应用
const app = createApp(App)

app.use(router)
app.use(pinia)
// 组件级按需注册由 unplugin-vue-components 处理；语言包经 App.vue 的
// el-config-provider 全局注入，无需 app.use(ElementPlus)

installMarkdownCodeCopy()
installJobSounds()

app.mount('#app')
