import MarkdownIt from 'markdown-it'
import katexPluginImport from '@vscode/markdown-it-katex'

// 创建 markdown-it 实例
const BASE_OPTIONS = {
  // AI 输出、转录文本和用户编辑内容都可能包含任意字符串，禁止原始 HTML。
  html: false,
  linkify: true,    // 自动识别链接
  typographer: true, // 排版优化
  breaks: true,     // 换行转 <br>
}

/**
 * 代码块渲染：包一层带「复制」按钮的容器。
 *
 * 按钮**不带任何 onClick**——HTML 是经 v-html 注入的，Vue 事件绑不上去；
 * 若在 ChatPanel / ResultView / HomeResultPanel 各接一遍逻辑必然漂移，
 * 漏接的那个页面就是个假按钮。故统一由 utils/codeCopy.js 在 document 上挂一次
 * 事件委托（data-md-code-copy），所有 markdown 渲染处自动可用。
 */
function applyFenceRule(instance) {
  const escapeHtml = (text) => instance.utils.escapeHtml(text || '')
  instance.renderer.rules.fence = (tokens, idx) => {
    const token = tokens[idx]
    const lang = ((token.info || '').trim().split(/\s+/)[0]) || ''
    const langAttr = lang ? ` class="language-${escapeHtml(lang)}"` : ''
    return (
      '<div class="md-code-block">' +
        '<div class="md-code-head">' +
          `<span class="md-code-lang">${escapeHtml(lang || 'text')}</span>` +
          '<button type="button" class="md-code-copy" data-md-code-copy>复制</button>' +
        '</div>' +
        `<pre class="md-code-pre"><code${langAttr}>${escapeHtml(token.content)}</code></pre>` +
      '</div>'
    )
  }
}

// 两个实例共用同一套配置与代码块规则，唯一差别是是否解析 $…$ / $$…$$：
//  - mdMath：最终态（结果区、聊天的历史消息）用，公式渲染成 KaTeX；
//  - md：流式输出期间用——token 追加中途 `$` 常未闭合，逐帧 KaTeX 全量重排既卡又闪。
const md = new MarkdownIt(BASE_OPTIONS)
applyFenceRule(md)

/**
 * CJS/ESM 互操作：@vscode/markdown-it-katex 是 CommonJS 包，打包器（rolldown/vite）
 * 可能把默认导出包成 { default: fn } 甚至两层；直接 `md.use(x)` 会抛
 * `e.apply is not a function`（markdown-it 内部就是 plugin.apply(...)），
 * 且因为发生在 chunk 顶层，表现为整个视图懒加载失败、只剩 console 里的 TypeError。
 */
function resolveMarkdownPlugin(mod) {
  let current = mod
  for (let depth = 0; depth < 3 && current && typeof current !== 'function'; depth += 1) {
    current = current.default
  }
  return typeof current === 'function' ? current : null
}

const katexPlugin = resolveMarkdownPlugin(katexPluginImport)

const mdMath = new MarkdownIt(BASE_OPTIONS)
// ★ 顺序不能反：enableFencedBlocks 是插件包一层 md.renderer.rules.fence 实现的，
//   先 applyFenceRule 再 use，插件的包装才会 fallback 到我们的代码块渲染；
//   反过来会把插件包装覆盖掉，```math 又变回普通代码块。
applyFenceRule(mdMath)
if (katexPlugin) {
  // enableFencedBlocks：```` ```math ```` 围栏内容本身是公式，不当代码块
  mdMath.use(katexPlugin, { throwOnError: false, enableFencedBlocks: true })
} else {
  // 不静默退化：公式会按原文显示，必须让排查的人一眼看到原因
  console.error('[markdown] KaTeX 插件加载失败（模块形态不符），数学公式将按原文显示')
}

/**
 * LaTeX 原生定界符兜底：模型偶尔写 `\(…\)` / `\[…\]` 而不是提示词要求的 `$…$`。
 * 这里在解析前换成 $ 定界符——必须跳过代码（围栏内整行、行内代码段），
 * 否则 shell 里的 `\(` 之类会被误改。跨行的 `\[…\]` 不支持（按行处理，够用）。
 */
function normalizeMathDelimiters(text) {
  if (!text.includes('\\(') && !text.includes('\\[')) return text
  let inFence = false
  return text
    .split('\n')
    .map((line) => {
      if (/^\s*(```|~~~)/.test(line)) {
        inFence = !inFence
        return line
      }
      if (inFence) return line
      return line
        .split(/(`[^`]*`)/) // 奇数下标是行内代码，保持原样
        .map((seg, index) => {
          if (index % 2 === 1) return seg
          return seg
            .replace(/\\\[([^\]]*?)\\\]/g, (_, body) => `$$${body}$$`)
            .replace(/\\\(([^)]*?)\\\)/g, (_, body) => `$${body}$`)
        })
        .join('')
    })
    .join('\n')
}

/**
 * 渲染 Markdown
 * @param {string} text
 * @param {{ math?: boolean }} [options] math=false 时按纯文本保留 $…$（流式期间用）
 */
export function renderMarkdown(text, { math = true } = {}) {
  if (!text) return ''
  if (!math) return md.render(text)
  return mdMath.render(normalizeMathDelimiters(text))
}

// 渲染纯文本（转义HTML）
export function renderPlainText(text) {
  if (!text) return ''
  return md.renderInline(text)
}

export default md
