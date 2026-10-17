# 数学公式渲染（LaTeX / KaTeX）

## Goal

让 AI 结果与追问里出现的 `$…$`（行内）、`$$…$$`（块级）LaTeX 真正渲染成数学排版：
界面用 KaTeX，导出的 HTML 用 MathML（浏览器原生，不依赖 JS/CDN）。

## Requirements

- 前端渲染单点 `utils/markdown.js` 接入 KaTeX：结果区、首页结果面板、追问聊天三处自动生效，不新增第二套渲染入口。
- 流式输出期间不渲染公式（token 追加中途 `$` 未闭合会闪错误/每帧全量 KaTeX 重排卡顿），流式结束后一次性渲染。
- `$$…$$` 块级公式居中独占一行；行内公式跟随文字基线。
- 导出的 HTML 内联 MathML（浏览器原生支持，离线可用、不引外部 CDN）。
- docx / PDF / TXT 不支持数学排版：公式降级为可读纯文本（去定界符 + 常见符号/分式替换），不得把 `$\frac{a}{b}$` 原样丢进成品件。
- 代码块 / 行内代码里的 `$` 不当公式。
- 本次**不改**提示词正文（`_output_discipline()` 里「不用 LaTeX」那条属用户资产，是否放开另行确认）。

## Acceptance Criteria

- [ ] `renderMarkdown('$x^2$')` 输出含 `katex` 类名，不再出现字面 `$x^2$`。
- [ ] `renderMarkdown('$$\\frac{a}{b}$$')` 输出 `katex-display` 块（居中）。
- [ ] `renderMarkdown('$x^2$', { math: false })` 保持字面文本（流式路径）。
- [ ] 围栏代码块里的 `$x$` 不被渲染。
- [ ] `render_html(job, '$E=mc^2$')` 含 `<math` 且不含字面 `$E=mc^2$`。
- [ ] `render_docx/render_pdf/render_text` 遇到公式不再出现 `\frac{` 等反斜杠命令。
- [ ] `npm run test` 全绿；`pytest backend/tests/test_export_render.py` 全绿；`npm run build` 通过。

## 不做项

- 不做 PDF / docx 的真实数学排版（需 LaTeX 或 OMML 转换链，成本远高于收益）。
- 不做公式编辑器、不做行内 `\(...\)` / `\[...\]` 之外的更多定界符。
- 不改提示词纪律正文。

## 风险与回滚

- 等级：M1（前端渲染 + 后端导出 + 依赖，跨模块但方案清晰）。
- 风险：KaTeX 字体使前端产物增大约 1MB；MathML 在极旧浏览器（Chrome <109）不渲染，退化为可读文本。
- 回滚：删除 `package.json` 两个依赖 + `markdown.js` 的 `.use()`；后端移除 `_math_*` 分支即恢复原状。
