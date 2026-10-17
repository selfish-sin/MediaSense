# math formula rendering - Implementation Plan

## 执行清单

1. [ ] 前端：`utils/markdown.js` 双实例 + `renderMarkdown(text, { math })` → 验证: `npm test -- markdown`
2. [ ] 前端：`main.js` 引 `katex/dist/katex.min.css`；`npm run build` 产物含字体
3. [ ] 前端流式：`useMarkdownRender.js` 两个 composable 支持 `shouldUseMath` 并 watch 该状态
4. [ ] 前端调用点：`ResultView.vue` / `HomeResultPanel.vue` / `ChatPanel.vue` 传流式判定
5. [ ] 前端测试：`__tests__/markdown.test.js` 补行内/块级/代码块/流式四例
6. [ ] 后端：`md_render._text_html()`（MathML）+ 块级 `$$` 段落分支 + `render_html(..., math=)`；PDF 传 `math=False`
7. [ ] 后端：`_latex_to_plain()` 供 docx / fpdf2 / txt 使用（去反斜杠命令）
8. [ ] 后端测试：`test_export_render.py` 补 HTML MathML / docx 纯文本 / txt 无 `\frac` 三例
9. [ ] 依赖：`backend/requirements.in` + `requirements.txt` 加 `latex2mathml`
10. [ ] 验证：`pytest backend/tests/test_export_render.py`、`npm run test`、`npm run build`
11. [ ] 归档：CONTEXT.md 文件索引 + 坑点（流式跳过公式、PDF 不支持 MathML）

## 切片

- slice-01：前端渲染与流式控制
- slice-02：后端 HTML MathML 与纯文本降级
