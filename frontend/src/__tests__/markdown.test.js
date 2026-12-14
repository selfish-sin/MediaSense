import { describe, it, expect } from 'vitest'
import { renderMarkdown, renderPlainText, renderInline } from '../utils/markdown'

describe('markdown utils', () => {
  it('renderMarkdown returns empty for falsy input', () => {
    expect(renderMarkdown('')).toBe('')
    expect(renderMarkdown(null)).toBe('')
    expect(renderMarkdown(undefined)).toBe('')
  })

  it('renderMarkdown renders headings', () => {
    const html = renderMarkdown('# Hello')
    expect(html).toContain('<h1>')
    expect(html).toContain('Hello')
  })

  it('renderMarkdown renders lists', () => {
    const html = renderMarkdown('- item1\n- item2')
    expect(html).toContain('<ul>')
    expect(html).toContain('<li>')
    expect(html).toContain('item1')
  })

  it('renderMarkdown renders bold', () => {
    const html = renderMarkdown('**bold text**')
    expect(html).toContain('<strong>')
  })

  it('renderMarkdown renders code blocks', () => {
    const html = renderMarkdown('```\ncode\n```')
    expect(html).toContain('<code>')
  })

  // ★ 代码块带「复制」按钮容器（utils/codeCopy.js 全局委托消费 data-md-code-copy）
  it('renderMarkdown wraps fenced code with copy button', () => {
    const html = renderMarkdown('```python\nprint(1)\n```')
    expect(html).toContain('data-md-code-copy')
    expect(html).toContain('md-code-block')
    expect(html).toContain('<span class="md-code-lang">python</span>')
    expect(html).toContain('language-python')
    expect(html).toContain('print(1)')
  })

  it('renderMarkdown escapes html inside fenced code', () => {
    const html = renderMarkdown('```\n<script>alert(1)</script>\n```')
    expect(html).not.toContain('<script>')
    expect(html).toContain('&lt;script&gt;')
  })

  it('renderMarkdown defaults code lang label to text', () => {
    const html = renderMarkdown('```\nplain\n```')
    expect(html).toContain('<span class="md-code-lang">text</span>')
  })

  it('renderMarkdown linkifies URLs', () => {
    const html = renderMarkdown('visit https://example.com')
    expect(html).toContain('href')
  })

  it('escapes raw HTML from untrusted result text', () => {
    const html = renderMarkdown('<img src=x onerror=alert(1)>')
    expect(html).not.toContain('<img')
    expect(html).toContain('&lt;img')
  })

  // ★ 数学公式：行内 $…$、块级 $$…$$，以及流式期间的字面保留
  it('renders inline math with KaTeX', () => {
    const html = renderMarkdown('质能方程 $E=mc^2$ 成立')
    expect(html).toContain('katex')
    expect(html).not.toContain('$E=mc^2$')
  })

  it('renders block math as display mode', () => {
    const html = renderMarkdown('$$\\frac{a}{b}$$')
    expect(html).toContain('katex-display')
    expect(html).toContain('katex-mathml')
    expect(html).not.toContain('$$')
  })

  it('keeps math literal when math disabled (streaming path)', () => {
    const html = renderMarkdown('$x^2$', { math: false })
    expect(html).not.toContain('katex')
    expect(html).toContain('$x^2$')
  })

  it('renders native \\(...\\) inline delimiters', () => {
    const html = renderMarkdown('行内 \\(a+b\\) 结束')
    expect(html).toContain('katex')
    expect(html).not.toContain('\\(')
  })

  it('renders native \\[...\\] block delimiters', () => {
    const html = renderMarkdown('\\[c^2\\]')
    expect(html).toContain('katex-display')
  })

  it('renders ```math fenced block as formula, not code', () => {
    const html = renderMarkdown('```math\n\\frac{a}{b}\n```')
    expect(html).toContain('katex')
    expect(html).not.toContain('md-code-block')
  })

  it('renders multi-line native \\[...\\] delimiters', () => {
    const html = renderMarkdown('\\[\n a^2 + b^2 = c^2\n\\]')
    expect(html).toContain('katex')
    expect(html).not.toContain('\\[')
    expect(html).not.toContain('\\]')
  })

  it('renderInline renders math without <p> wrapper (mindmap nodes)', () => {
    const html = renderInline('关系 $a>b$ 成立')
    expect(html).toContain('katex')
    expect(html.startsWith('<p>')).toBe(false)
  })

  it('keeps escaped dollar as plain text', () => {
    const html = renderMarkdown('美元 \\$5 与 $x$ 的价格')
    expect(html).toContain('$5')
  })

  it('does not parse math inside fenced code', () => {
    const html = renderMarkdown('```\n$x^2$\n```')
    expect(html).not.toContain('katex')
    expect(html).toContain('$x^2$')
  })

  // ★ 模型常把公式塞进反引号（`$A \neq A$`），按代码渲染会让用户看到未渲染的
  //   反斜杠命令。整段就是公式的行内代码必须解包交给 KaTeX。
  it('unwraps inline code that is entirely a formula', () => {
    const html = renderMarkdown('并借 `$A \\neq A$` 与 `$A=A+BA$` 概括')
    expect(html).toContain('katex')
    expect(html).toContain('≠')
    expect(html).not.toContain('<code>')
  })

  // ★ CommonMark 的中文坑：闭合 `**` 前是标点、后是汉字时不成立，页面露出字面 `**`
  it('renders bold whose closing delimiter follows a Chinese punctuation', () => {
    const html = renderMarkdown('**一句话结论：**这份内容')
    expect(html).toContain('<strong>一句话结论：</strong>')
    expect(html).not.toContain('**')
    expect(html).not.toContain('\u200B')
  })

  it('keeps normal bold untouched', () => {
    const html = renderMarkdown('**要点**：说明\n\n**原文复述**')
    expect(html.match(/<strong>/g)).toHaveLength(2)
    expect(html).not.toContain('\u200B')
  })

  it('drops stray ** at the end of a heading', () => {
    expect(renderMarkdown('## 立论评估**')).toContain('<h2>立论评估</h2>')
  })

  // ★ 同一批符号混着写：`$A$` 走公式、`BA` 走行内代码，页面上灰底等宽夹在数学里像乱码
  it('unwraps a code symbol that appears inside a formula', () => {
    const src = '借 `$A \\neq A$` 与 `$A=A+BA$` 概括；原文没有定义 `$A$`、`BA` 与“差异”。'
    const html = renderMarkdown(src)
    expect(html).toContain('katex')
    expect(html).not.toContain('<code>BA</code>')
  })

  it('keeps code identifiers that no formula mentions', () => {
    const html = renderMarkdown('公式 `$A=BA$` 之外，`API` 与 `$PATH` 仍是代码')
    expect(html).toContain('<code>API</code>')
    expect(html).toContain('<code>$PATH</code>')
  })

  it('keeps inline code when the dollar is not a paired formula', () => {
    const html = renderMarkdown('价格 `$5` 与 `$10`，命令 `$HOME`')
    expect(html).not.toContain('katex')
    expect(html).toContain('<code>$5</code>')
    expect(html).toContain('<code>$HOME</code>')
  })

  it('renderPlainText returns empty for falsy input', () => {
    expect(renderPlainText('')).toBe('')
    expect(renderPlainText(null)).toBe('')
  })

  it('renderPlainText renders inline markdown', () => {
    const html = renderPlainText('**bold**')
    expect(html).toContain('<strong>')
  })

  // ★ 引用角标（2026-12-14）：追问里带 sources 的回答把 [1] 渲染成可点上标
  it('turns [N] into clickable badges only when citeMax is set', () => {
    const html = renderMarkdown('结论见 [1]，旁证见 [2]。', { citeMax: 2 })

    expect(html).toContain('class="md-cite"')
    expect(html).toContain('data-cite="1"')
    expect(html).toContain('data-cite="2"')
    expect(html).toContain('>1</sup>')
  })

  it('leaves [N] as plain text without citeMax', () => {
    const html = renderMarkdown('结论见 [1]。')

    expect(html).not.toContain('md-cite')
    expect(html).toContain('[1]')
  })

  it('keeps out-of-range citation numbers as plain text', () => {
    // 模型幻觉出 [9]、但只有 2 条来源：保持原文，不做死链角标
    const html = renderMarkdown('幻觉来源 [9]', { citeMax: 2 })

    expect(html).not.toContain('md-cite')
    expect(html).toContain('[9]')
  })

  it('does not touch [N] inside inline code or fenced code', () => {
    const inline = renderMarkdown('数组 `a[1]` 与正文 [1]', { citeMax: 2 })
    expect(inline).toContain('<code>a[1]</code>')
    expect(inline.match(/md-cite/g)).toHaveLength(1)

    const fenced = renderMarkdown('```\nx[1]\n```', { citeMax: 2 })
    expect(fenced).not.toContain('md-cite')
  })
})
