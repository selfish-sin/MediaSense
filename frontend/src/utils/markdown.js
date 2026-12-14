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

/**
 * 引用角标：把正文里的 `[1]`、`[2]` 渲染成可点击的上标角标。
 *
 * 只在调用方给出「来源条数上限」（env.citeMax）时启用——只有追问里那些带 sources
 * 的回答才这么做，结果区/思维导图等渲染路径行为完全不变。无对应链接定义时
 * markdown-it 把 `[1]` 当纯文本，这里在 core 阶段改写 inline 子 token；
 * 代码块与行内代码不走 text token 这条路径，天然免疫。
 * 超出上限的编号（模型幻觉出 [9]）保持原文，避免点出死链。
 *
 * 点击行为由容器上的事件委托接（HTML 经 v-html 注入，绑不了 Vue 事件），
 * 与 utils/codeCopy.js 同一套路。
 */
function applyCitationRule(instance) {
  instance.core.ruler.push('md_citation_badges', (state) => {
    const max = Number(state.env && state.env.citeMax) || 0
    if (max <= 0) return
    for (const block of state.tokens) {
      if (block.type !== 'inline' || !block.children) continue
      const children = block.children
      // 倒序替换：splice 会让后面的下标失效
      for (let i = children.length - 1; i >= 0; i -= 1) {
        const child = children[i]
        if (child.type !== 'text' || !child.content.includes('[')) continue
        const replaced = []
        let last = 0
        for (const m of child.content.matchAll(/\[(\d{1,2})\]/g)) {
          const n = Number(m[1])
          if (n < 1 || n > max) continue
          if (m.index > last) {
            const text = new state.Token('text', '', 0)
            text.content = child.content.slice(last, m.index)
            replaced.push(text)
          }
          const badge = new state.Token('cite_badge', '', 0)
          badge.meta = { n }
          replaced.push(badge)
          last = m.index + m[0].length
        }
        if (!replaced.length) continue
        if (last < child.content.length) {
          const tail = new state.Token('text', '', 0)
          tail.content = child.content.slice(last)
          replaced.push(tail)
        }
        children.splice(i, 1, ...replaced)
      }
    }
  })
  instance.renderer.rules.cite_badge = (tokens, idx) =>
    `<sup class="md-cite" data-cite="${tokens[idx].meta.n}">${tokens[idx].meta.n}</sup>`
}

// 两个实例共用同一套配置与代码块规则，唯一差别是是否解析 $…$ / $$…$$：
//  - mdMath：最终态（结果区、聊天的历史消息）用，公式渲染成 KaTeX；
//  - md：流式输出期间用——token 追加中途 `$` 常未闭合，逐帧 KaTeX 全量重排既卡又闪。
const md = new MarkdownIt(BASE_OPTIONS)
applyFenceRule(md)
applyCitationRule(md)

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
applyCitationRule(mdMath)
if (katexPlugin) {
  // enableFencedBlocks：```` ```math ```` 围栏内容本身是公式，不当代码块
  mdMath.use(katexPlugin, { throwOnError: false, enableFencedBlocks: true })
} else {
  // 不静默退化：公式会按原文显示，必须让排查的人一眼看到原因
  console.error('[markdown] KaTeX 插件加载失败（模块形态不符），数学公式将按原文显示')
}

/**
 * 行内代码里整段就是一个公式的情况：`$A \neq A$`。
 *
 * 模型经常把公式塞进反引号（提示词要的是裸 `$…$`），而按「代码里的 $ 不是公式」
 * 的通用规则，页面会原样显示 `$A \neq A$`——用户看到的就是一串「乱码」。
 * 这里只解包**整段**都是公式的行内代码；`$HOME`、`$5 到 $10`、`\$x\$` 都不匹配。
 * @returns {string|null} 解包后的公式文本；不是整段公式则 null（保留代码原样）
 */
function unwrapMathCode(body) {
  const m = /^\$(?!\$)([^$\n]+)\$$/.exec(body)
  if (!m) return null
  const latex = m[1]
  // 纯数字/金额（`$5$`）不当公式，避免把美元金额渲染成数学式
  if (/^[\d.,\s]+$/.test(latex)) return null
  return `$${latex}$`
}

/**
 * 解析前的公式预处理，两件事：
 * 1. 原生定界符兜底：模型偶尔写 `\(…\)` / `\[…\]` 而不是提示词要求的 `$…$`，
 *    逐字符扫描换成 $ 定界符——必须跳过代码（围栏内整行、行内代码段），
 *    否则 shell 里的 `\(` 之类会被误改。`\[…\]` 允许跨行（`\(…\)` 不允许）。
 * 2. 解包被反引号包住的整段公式（见 unwrapMathCode）。
 */
function normalizeMathDelimiters(text) {
  if (!text.includes('`') && !text.includes('\\(') && !text.includes('\\[')) return text
  const out = []
  let i = 0
  let inFence = false
  let lineStart = true
  while (i < text.length) {
    const rest = text.slice(i)
    if (lineStart && (rest.startsWith('```') || rest.startsWith('~~~'))) {
      const nl = text.indexOf('\n', i)
      const stop = nl === -1 ? text.length : nl
      out.push(text.slice(i, stop))
      inFence = !inFence
      i = stop
      if (i < text.length) { out.push('\n'); i += 1 }
      lineStart = true
      continue
    }
    if (inFence) {
      const nl = text.indexOf('\n', i)
      const stop = nl === -1 ? text.length : nl
      out.push(text.slice(i, stop))
      i = stop
      if (i < text.length) { out.push('\n'); i += 1 }
      lineStart = true
      continue
    }
    if (text[i] === '`') {
      const close = text.indexOf('`', i + 1)
      const stop = close === -1 ? text.length : close + 1
      const code = close === -1 ? null : unwrapMathCode(text.slice(i + 1, close))
      out.push(code === null ? text.slice(i, stop) : code)
      i = stop
      lineStart = false
      continue
    }
    if (rest.startsWith('\\[')) {
      const close = text.indexOf('\\]', i + 2)
      if (close !== -1) {
        out.push('$$', text.slice(i + 2, close), '$$')
        i = close + 2
        lineStart = false
        continue
      }
    }
    if (rest.startsWith('\\(')) {
      const close = text.indexOf('\\)', i + 2)
      const body = close === -1 ? '' : text.slice(i + 2, close)
      if (close !== -1 && !body.includes('\n')) {
        out.push('$', body, '$')
        i = close + 2
        lineStart = false
        continue
      }
    }
    out.push(text[i])
    lineStart = text[i] === '\n'
    i += 1
  }
  return out.join('')
}

const ZWSP = '\u200B'
const PUNCT_RE = /[\p{P}\p{S}]/u
const isPunct = (ch) => PUNCT_RE.test(ch)
const isSpace = (ch) => /\s/.test(ch)

/**
 * 单行内：给 CommonMark 判为「无法成立」的 `**` 定界符前插入零宽空格。
 * 规则与 markdown-it 的 isPunctChar / isWhiteSpace 保持一致（Unicode P/S 算标点）。
 */
function patchEmphasisLine(line) {
  const codeRanges = []
  for (let i = 0; i < line.length; i += 1) {
    if (line[i] !== '`') continue
    const close = line.indexOf('`', i + 1)
    if (close === -1) break
    codeRanges.push([i, close])
    i = close
  }
  const inCode = (p) => codeRanges.some(([a, b]) => p > a && p < b)

  const positions = []
  for (let i = 0; i + 1 < line.length; i += 1) {
    if (line[i] !== '*' || line[i + 1] !== '*') continue
    if (inCode(i)) continue
    positions.push(i)
    i += 1
  }
  if (positions.length < 2) return line

  // 插入点：定界符起点（前置）或终点（后置）
  const insertAt = new Set()
  positions.forEach((p, idx) => {
    const prev = p > 0 ? line[p - 1] : ''
    const next = p + 2 < line.length ? line[p + 2] : ''
    if (idx % 2 === 1) {
      // 闭合 `**`：right-flanking = 前非空白 且 (前非标点 或 后为空白/标点)
      const ok = prev && !isSpace(prev) && (!isPunct(prev) || (next && (isSpace(next) || isPunct(next))))
      if (!ok && prev && isPunct(prev)) insertAt.add(p)
    } else {
      // 开 `**`：left-flanking = 后非空白 且 (后非标点 或 前为空白/标点)
      const ok = next && !isSpace(next) && (!isPunct(next) || (prev && (isSpace(prev) || isPunct(prev))))
      if (!ok && next && isPunct(next)) insertAt.add(p + 2)
    }
  })
  if (!insertAt.size) return line

  let res = ''
  for (let i = 0; i < line.length; i += 1) {
    if (insertAt.has(i)) res += ZWSP
    res += line[i]
  }
  if (insertAt.has(line.length)) res += ZWSP
  return res
}

/**
 * 中文强调兜底：CommonMark 的 `**` 要求闭合处「前非标点，或后为空白/标点」。
 * 模型爱把冒号/括号包进粗体写成 `**一句话结论：**正文`、`**type（类型）**是可…`，
 * 闭合 `**` 前是标点、后是汉字 ⇒ 整对定界符退化成字面 `**`，页面上就是「错码」。
 *
 * 处理：在判为不能成立的定界符旁塞一个零宽空格让规则成立，渲染完再把零宽空格删掉
 * （renderMarkdown 里做），成品文本和复制内容都不含不可见字符。
 * 另外清掉标题行尾部手滑多写的 `**`（`## 立论评估**`）。
 */
function fixCjkEmphasis(text) {
  if (!text || !text.includes('**')) return text
  const out = []
  let inFence = false
  for (const line of text.split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence
      out.push(line)
      continue
    }
    if (inFence || !line.includes('**')) {
      out.push(line)
      continue
    }
    let work = line
    // 标题尾部多写的 `**`（模型想把标题加粗）：`## 立论评估**` → `## 立论评估`
    if (/^#{1,6}\s/.test(work)) work = work.replace(/^(#{1,6}\s+[^*]+?)\*\*\r?$/, '$1')
    out.push(patchEmphasisLine(work))
  }
  return out.join('\n')
}

/** 渲染后清掉补丁用的零宽空格 */
const stripZwsp = (html) => (html.includes(ZWSP) ? html.split(ZWSP).join('') : html)

/**
 * 同一批符号里模型会混着写：`$A$`、`BA`（不带美元）。后者按行内代码渲染成灰底等宽，
 * 夹在一串数学符号中间就像「乱码BA」。这里只在**该串确实出现在某个公式里**时才把
 * 反引号换成公式定界符——`BA` 见于 `$A=A+BA$` ⇒ 转 `$BA$`；正文里的 `API`/`$PATH`
 * 不满足该条件，继续当代码。判据是全文公式的字母序列，不猜语义。
 */
function unifyCodeSymbol(text) {
  if (!text.includes('`') || !text.includes('$')) return text
  const maths = []
  let fence = false
  for (const line of text.split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) {
      fence = !fence
      continue
    }
    if (fence) continue
    const bare = line.replace(/`[^`\n]*`/g, ' ')
    for (const m of bare.matchAll(/\$([^$\n]{1,200})\$/g)) maths.push(m[1])
  }
  if (!maths.length) return text
  const blob = maths.join('\u0000')

  const out = []
  fence = false
  for (const line of text.split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) {
      fence = !fence
      out.push(line)
      continue
    }
    if (fence || !line.includes('`')) {
      out.push(line)
      continue
    }
    out.push(
      line.replace(/`([A-Za-z][A-Za-z0-9]{0,5})`/g, (whole, name) => {
        const token = new RegExp(`(?:^|[^A-Za-z0-9])${name}(?:[^A-Za-z0-9]|$)`)
        return token.test(blob) ? `$${name}$` : whole
      }),
    )
  }
  return out.join('\n')
}

/**
 * 渲染 Markdown
 * @param {string} text
 * @param {{ math?: boolean, citeMax?: number }} [options]
 *   math=false 时按纯文本保留 $…$（流式期间用）；
 *   citeMax>0 时把 `[1]`…`[citeMax]` 渲染成可点击角标（追问的回答带 sources 时传）
 */
export function renderMarkdown(text, { math = true, citeMax = 0 } = {}) {
  if (!text) return ''
  const src = fixCjkEmphasis(unifyCodeSymbol(normalizeMathDelimiters(text)))
  const env = { citeMax }
  if (!math) return stripZwsp(md.render(src, env))
  return stripZwsp(mdMath.render(src, env))
}

// 渲染纯文本（转义HTML）
export function renderPlainText(text) {
  if (!text) return ''
  return md.renderInline(text)
}

/**
 * 行内渲染（不包 <p>）：思维导图节点这类短文本用，顺带支持 $…$ 公式。
 * 仍走同一套 html:false 配置，安全性不变。
 */
export function renderInline(text, { math = true } = {}) {
  if (!text) return ''
  const src = fixCjkEmphasis(unifyCodeSymbol(normalizeMathDelimiters(text)))
  if (!math) return stripZwsp(md.renderInline(src))
  return stripZwsp(mdMath.renderInline(src))
}

export default md
