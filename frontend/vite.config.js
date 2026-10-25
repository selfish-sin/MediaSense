import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'

export default defineConfig({
  plugins: [
    vue(),
    // Element Plus 自动导入（不需要手动 import 每个组件）
    AutoImport({
      resolvers: [ElementPlusResolver()],
    }),
    Components({
      resolvers: [ElementPlusResolver()],
    }),
  ],
  resolve: {
    alias: [
      // ★ 必须把包名钉到 ESM 入口。`@vscode/markdown-it-katex` 是 CommonJS（require("katex")），
      //   会解析到 dist/katex.js；业务代码 `import katex` 走 dist/katex.mjs。rolldown 处理
      //   CJS 版时把 `\uD800` 这类转义写成了非法 UTF-8（产物里是 U+FFFD），符号/词法表随之
      //   出错——表现是 `\neq` 被拆成 `\n` + `eq`，页面上出现红色「未定义命令」。
      //   钉成同一份 ESM 后只剩一个 KaTeX 实例，也顺带省掉重复打包。
      { find: /^katex$/, replacement: 'katex/dist/katex.mjs' },
    ],
  },
  server: {
    port: 5173,
    proxy: {
      // 开发时前端请求代理到后端（用 127.0.0.1 而非 localhost：Node 会把 localhost 解析为 ::1，
      // 后端监听的是 IPv4，代理会连不上）
      '/api': {
        target: 'http://127.0.0.1:7001',
        changeOrigin: true,
      },
      '/ws': {
        target: 'http://127.0.0.1:7001',
        changeOrigin: true,
        ws: true,  // WebSocket proxy
      },
    },
  },
  build: {
    outDir: '../backend/static',
    emptyOutDir: true,
  },
  base: '/',
})
