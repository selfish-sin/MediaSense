# 数学公式渲染 - Design

## 架构

### 前端（A）

- `utils/markdown.js` 保持唯一渲染入口，内部维护**两个实例**：
  - `md`：现状实例（无公式），流式期间用；
  - `mdMath`：`md.use(katexPlugin, { throwOnError: false, enableFencedBlocks: false })`，最终态用。
  - 两个实例共用同一个 fence 渲染规则（抽出 `applyFenceRule(instance)` 避免复制）。
- `renderMarkdown(text, { math = true })`：按开关选实例；默认 `true`。
- `main.js` 引入 `katex/dist/katex.min.css`（vite 打包字体，离线可用）。CSS 只在应用入口引，不进 `utils/markdown.js`，避免测试/工具侧载样式。
- 流式控制：`useRafMarkdown(source, { shouldUseMath })` 与 `useMarkdownListCache(items, getText, { shouldUseMath(item) })`。
  - 两者都要 watch `shouldUseMath`：流式结束若最后一帧文本没变，也必须重渲染一次，否则公式永远出不来。
  - 调用方：`ResultView` → `!isStreaming`；`HomeResultPanel` → `jobStatus !== 'summarizing'`；`ChatPanel` → `!(msg === activeMsg && streaming)`。

### 后端（B）

- HTML 导出走 **MathML**（`latex2mathml`，纯 Python，已装 3.81.0）：`<math xmlns=...>` 浏览器原生渲染，无需 JS/CSS/字体，离线可用。
- 渲染位置在 `md_render._runs_html()`（行内 run 文本）与 `_blocks_html()` 的段落分支（块级 `$$` 整个段落）。
  转义顺序：先把文本切成「公式 / 普通文本」片段，普通片段 `html_lib.escape`，公式片段走 `latex2mathml.converter.convert()`；转换失败降级为 `<code>` 原样（可见，不静默）。
- `render_html(job, text, *, math=True)`：PDF 的 weasyprint 路径调 `math=False`（weasyprint 不支持 MathML，避免输出乱排）。
- 纯文本降级 `_latex_to_plain()`：去 `$`/`$$` 定界符；`\frac{a}{b}`→`a/b`；常见命令映射（\times ×、\cdot ·、\le ≤、\ge ≥、\alpha α…）；`^{}`/`_{}` 退化为 `^( )`/`_( )`；剩余命令名保留。供 docx / fpdf2 / txt 三处使用（`_runs` 解析时就替换，四渲染器共享块结构，故改在 `_text_of()` 单点）。

## 契约

- 前端：`renderMarkdown(text: string, options?: { math?: boolean }): string`（向后兼容，默认值保持现状行为的意义上"更丰富"）。
- 后端：`render_html(job, text, math: bool = True)`；`md_render` 其余对外函数签名不变。

## 数据模型

无变更。

## 回滚形态

`git revert` 单个提交即可；无 DB / 文件格式变更。

## 协作模式

垂直切片：切片 1（前端渲染 + 流式）→ 切片 2（后端 HTML MathML + 纯文本降级）。
