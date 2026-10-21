# AI 生成前端 · 一次性出效果提示词

> 用法：把下面「提示词正文」整段粘给 AI（Claude / Cursor / Cline / Codex 等），
> 先把「变量区」里的 `【】` 填掉。末尾附「精简版」，只想要一段话时用那个。

---

## 变量区（先填这里）

```
【产品名 / 一句话目标】
【目标用户 & 典型使用场景】
【核心页面清单】（3–6 个，写页面名 + 这个页面要解决什么）
【运行环境】桌面 Web / 移动 Web / 桌面+响应式
【数据】全部走本地 mock / 对接已有接口（接口文档在此：…）
【UI 文案语言】简体中文 / English
【主色偏好】indigo 冷调 / emerald 绿调 / neutral 灰调（不填则默认 indigo）
【暗色模式】需要 / 不需要（不填则需要）
```

---

## 提示词正文（整段复制）

### 0. 角色与执行方式

你是一名资深前端工程师，同时承担设计系统实现者的职责。
你的目标不是"把功能写出来"，而是**交付一个看起来像成熟产品、且由统一设计系统支撑的界面**。

- 这是一次性交付任务。**不要停下来问我问题**，按文末「默认假设」执行，并在最终报告里写明你做了哪些假设。
- 先在开头用不超过 20 行输出：技术栈确认、目录结构、页面清单、实现顺序。然后直接开始写代码，中间不要复述计划。
- 所有要求都必须**可判定**。我不会检查"优雅""现代""有质感"这类形容词，只检查下面写出来的具体数值、具体库、具体清单。

### 1. 技术栈（固定，不得替换、不得再引入同类库）

| 关注点 | 选型 | 说明 |
|---|---|---|
| 框架 | React 18 + TypeScript（`strict: true`） | 不用 `any`（必要时 `unknown` + 类型收窄） |
| 构建 | Vite | |
| 样式 | Tailwind CSS | 禁止再引入 Sass / Less / styled-components / CSS-in-JS |
| 组件 | **shadcn/ui**（Radix UI + CVA + tailwind-merge） | 组件源码拷进 `src/components/ui/`，不在线依赖 registry |
| 图标 | **lucide-react** | 全站唯一图标来源 |
| 动画 | **motion**（Framer Motion 的新包名） | 只用 `motion` 这一个包，不并存 `framer-motion` |
| 分栏布局 | **react-resizable-panels** | |
| 拖拽排序 | **@dnd-kit/core` + `@dnd-kit/sortable` | |
| 状态管理 | **zustand** | 不并存 redux / jotai / mobx / jotai |
| 服务端数据 | **@tanstack/react-query** | |
| 表单 | **react-hook-form` + `zod` | |
| 路由 | **react-router-dom** | |
| 工具类 | `clsx` + `tailwind-merge`（与 CVA 配套，不算重复依赖） | 不要 `lodash` 全量引入 |

**技术栈之外的任何新依赖，必须在最终报告里逐条列出并说明为什么现成库不够用。**

### 2. 依赖纪律（硬约束，逐条可查）

1. **一个职责只允许一个库。** 上表里同一职责不得出现第二个实现。
2. **禁止整套 UI 框架与 shadcn 并存**：MUI、Ant Design、Chakra、Mantine、PrimeReact、Element Plus、Vuetify —— 一个都不许出现。
3. **禁止同类第二套**：react-beautiful-dnd、@hello-pangea/dnd、framer-motion（旧包名）、redux-toolkit、immer（除非真的需要不可变更新）、unocss、prettier-plugin-tailwindcss（可选，不算重复）。
4. **禁止用图表库做简单统计**：能用 CSS/SVG 画的不许引入 ECharts / Chart.js；真需要图表时优先轻量方案，且说明理由。
5. **不许直接抄组件源码时改乱**：shadcn 组件拷进仓库后，优先用 `variant` / `size` prop 扩展；只有当变体表达不了才改源码，且改完在报告里点名。
6. **版本写进 `package.json`，锁 major 版本**，不用 `latest`。
7. 组件库源码、工具函数、mock 数据**必须进仓库**，不依赖运行时 CDN / 在线 registry。

### 3. 设计系统（先定令牌，再写组件 —— 这一节决定好不好看）

先建立 `src/lib/design-tokens.ts`（或 Tailwind theme 扩展），所有页面只消费令牌，不写魔法值。

- **排版 · 字体**：正文与界面用 `Inter`（或 `Geist`）；中文回退 `-apple-system, "PingFang SC", "Microsoft YaHei", sans-serif`；数字/表格列用 `font-variant-numeric: tabular-nums`。
- **排版 · 字号阶梯**（只用这十档）：`12 / 13 / 14 / 16 / 18 / 20 / 24 / 30 / 36 / 48`
- **排版 · 行高**：正文 `1.6`，标题 `1.25`，密排表格 `1.4`
- **排版 · 字重**：只用 `400 / 500 / 600`（标题 600，正文 400，控件 500），不用 700+ 和 200
- **排版 · 行宽**：正文最大行宽 `65ch`；长文段落才限宽，界面容器不限
- **排版 · 大小写**：标题用**句式大小写**，禁止 `uppercase`（中文场景尤其禁止）
- **间距**：只用 `4 / 8 / 12 / 16 / 24 / 32 / 48 / 64`（Tailwind 的 1/2/3/4/6/8/12/16）
- **圆角**：`sm 6px / md 8px / lg 12px / xl 16px`；**全局禁止超过 16px**，禁止把按钮做成胶囊（`rounded-full` 只用于状态点、头像、开关）
- **阴影**：只保留两级 —— `sm` 给卡片与输入框，`lg` 给浮层/弹层/拖拽项；**禁止彩色投影、禁止多层叠影**
- **色彩 · 中性色**：单一灰阶（`zinc` 或 `slate`，二选一，全站不混用）
- **色彩 · 强调色**：**只有一个**主色（indigo / emerald / neutral 三选一，写进变量），用于主按钮、选中态、链接、聚焦环
- **色彩 · 语义色**：`success / warning / danger / info` 各一档，禁止自造第五种彩色
- **色彩 · 深浅双模**：浅色与深色两套都要实现（用 CSS 变量切换，`class` 策略），对比度 ≥ 4.5:1
- **色彩 · 背景**：大面积背景禁止用纯 `#fff` / `#000`，各留一层灰
- **层级**：`z-index` 固定为 dropdown 30 / sticky 40 / overlay 50 / modal 60 / toast 70 / tooltip 80，不许随手写 `9999`
- **动效参数**：时长 `150ms`（微交互）/ `200ms`（面板切换）/ `250ms`（弹层进出）；缓动统一 `cubic-bezier(0.16, 1, 0.3, 1)`（ease-out），只做 `transform` 与 `opacity`，禁做位移动画
- **图表色板**：固定 6 色顺序循环，不按语义猜色

**视觉禁令（逐条会被检查）**
- 禁玻璃拟态、禁霓虹/大面积渐变、禁渐变文字
- 禁 emoji 当图标或状态指示（用 Lucide）
- 禁三种以上强调色同屏
- 禁 landing 页式「居中大标题 + 副标题 + 两个大按钮」套在工具型界面上
- 禁纯装饰性大插画、禁无意义动图
- 禁「一个卡片里再套卡片再套一层边框」的嵌套层级

### 4. 各库的使用规范（什么时候用，什么时候不要用）

**shadcn/ui**
- 所有基础控件从 `src/components/ui/` 取，**不许直接写裸 `<button>` / `<input>` 并手写样式**（纯语义标签如 `<label>` `<h2>` 除外）
- 已有变体能表达的，不改源码

**lucide-react**
- 尺寸只用 `16 / 20 / 24`；同一层级内尺寸统一
- 同一区域内图标 `strokeWidth` 一致（默认 2；密集区可 1.75，不许同区混用）
- 纯图标按钮必须有 `aria-label` + Tooltip（用 shadcn `Tooltip`）
- 填充态图标（`fill`）不许与线性态图标同区混用

**motion**
- 只给**有状态变化**的地方用：列表进出、面板展开收起、弹层出现、拖拽落位、数字变化
- 纯 hover / focus / 展开用 CSS 就够，不要塞 JS 动画
- 列表重排用 `layout` + `LayoutGroup`；进出场用 `AnimatePresence`
- 必须尊重 `prefers-reduced-motion`：命中时全部动画降为 0ms/纯 opacity
- 不给每个元素加动画；一屏内的动效元素 ≤ 3 处

**react-resizable-panels**
- 只用于高信息密度的工作台（列表 + 详情 / 日志 + 预览 / 文件树 + 内容）
- 面板尺寸**持久化到 localStorage**，刷新后恢复；提供「重置布局」入口
- 拖拽把手要有 `aria-label`，键盘可调（`keyboardResizeBy`）
- 移动端（< 768px）降级为上下堆叠或 Tab 切换，不硬塞可拖拽分栏
- 给每个面板设最小/最大宽度约束，防内容被挤没

**dnd-kit**
- 只用于**顺序或分组真的会变**的场景；静态列表不要上拖拽
- 必须开 `KeyboardSensor` + `sortableKeyboardCoordinates`，键盘可完成排序
- 必须有**非拖拽的等价路径**（上移/下移按钮，或右键菜单排序）
- 拖拽时提供占位/投影反馈，松手有落位动画（交给 motion）
- 不与 react-resizable-panels 的拖拽把手产生事件冲突（事件边界隔离）

**zustand**
- 只有**跨组件共享的 UI 状态**进 store：侧栏开合、当前选中项、面板尺寸、主题、筛选条件
- **服务端数据不进 zustand**，走 TanStack Query（避免两份真相）
- store 按领域拆文件，不做一个巨型 store
- 组件里用细粒度 selector（`useStore(s => s.x)`），不用 `useStore()` 全量订阅
- 派生状态用 selector 计算，不在 store 里存两份

### 5. 实现纪律

- **不许发明 API**：所有 import 的组件、props、hook、函数，必须是已安装包的真实导出。不确定就去 `node_modules` 或官方文档核对，**不许凭印象写 API**。报告里列一份「用到的非显然 API」清单及其出处。
- 目录：`src/components/{ui,layout,features}/`、`src/hooks/`、`src/lib/`、`src/stores/`、`src/types/`、`src/data/`（mock）
- 单个组件文件 ≤ 200 行，超了就按职责拆分
- 所有颜色/间距/圆角走令牌；唯一例外是 `1px` 分隔线
- 文案集中在 `src/lib/i18n.ts` 或 `src/lib/strings.ts`，不散落在组件里
- mock 数据集中在 `src/data/`，**不硬编码在组件内**
- 每个交互元素四态齐全：`hover / focus-visible / active / disabled`
- `focus-visible` 用主色 2px 环（`ring-2 ring-offset-2`），不允许 `outline: none` 不补
- 所有 `async` 区域实现四态：**loading（骨架屏）/ empty（说明 + 主行动按钮）/ error（可读原因 + 重试按钮）/ success**
- 列表加载用骨架屏，不用转圈 spinner
- 表单用 zod 做校验，错误信息放在字段下方，`aria-invalid` + `aria-describedby`
- 无 `console.log` 残留，无 `TODO`，无「Coming soon」占位页
- 注释只写「为什么」，不写「做了什么」

### 6. 交互与状态完整性

- 每个页面都要有**空状态设计**（图标 + 一句说明 + 一个主行动按钮），不是白屏
- 破坏性操作（删除、覆盖）需要二次确认，确认弹层写清后果
- 长耗时操作要有进度反馈（不确定进度用 indeterminate，确定进度给百分比）
- 异步通知用 `aria-live="polite"`，错误用 `role="alert"`
- 快捷键：`Cmd/Ctrl + K` 命令面板、`?` 快捷键说明、`Esc` 关闭浮层（若页面有这些入口，行为必须一致）

### 7. 响应式与无障碍

- 断点：`sm 640 / md 768 / lg 1024 / xl 1280`；移动端 **< 768px**
- 移动端：表格转卡片列表、侧栏转抽屉、多栏转堆叠、hover 才出现的操作改常驻或长按
- 375px 宽度下不得出现横向滚动
- 语义标签正确（一个 h1、多级标题不跳级）、表单控件都有 label
- 键盘可完成主流程（建/改/删/提交），Tab 顺序符合视觉顺序
- 对比度 ≥ 4.5:1（正文）、≥ 3:1（大字与图标）

### 8. 交付物

- 完整可运行工程：`package.json` + 源码 + `README.md`（怎么装、怎么跑、环境变量）
- `.env.example` 列出所有环境变量（无真实密钥）
- `README` 里写清：技术栈与版本、目录结构、可用脚本、已知限制
- 最终回复附：
  1. **实现说明** —— 关键设计决策及理由、库选型理由、砍掉了哪些库及原因、替代实现方式
  2. **新增依赖清单** —— 每个包 + 用途 + 为什么必须
  3. **假设清单** —— 你替我做的决定
  4. **已知限制** —— 没做完的、简化了的、你不确定的地方

### 9. 交付前自检清单（逐条实际执行，结果写进最终回复）

```
[ ] npm run build 通过，无 TS 错误
[ ] npm run lint 通过
[ ] 依赖树里没有第二个同类实现（贴出 npm ls 关键行）
[ ] 全站图标来自 lucide-react，无 emoji
[ ] 无魔法色值 / 圆角 / 间距，全部走令牌
[ ] 所有交互元素有 hover / focus-visible / active / disabled
[ ] 每个数据区都有 loading / empty / error 三态
[ ] 浅色 + 深色模式都可用
[ ] 375px 宽度无横向溢出
[ ] 主流程可纯键盘完成
[ ] 全局无 console.log / TODO / 占位页
[ ] 用到的每个第三方 API 都真实存在（附核对方式）
[ ] prefers-reduced-motion 生效
[ ] 每个页面的空状态都已实现
```

未通过的项**照实列出并说明**，不要写成"基本通过"。

### 10. 默认假设（我不问，你直接按这个做）

- 桌面优先，同时保证 768px 以下可用
- 默认浅色为主、深色跟随系统
- 数据全部本地 mock，结构贴近真实接口（含延迟、错误分支）
- 默认路由：`/` 概览、`/list` 列表、`/detail/:id` 详情、`/settings` 设置
- 英文技术词保留原文（API、Token、URL 等），其余 UI 文案走中文
- 不引入后端、不写鉴权逻辑，只留接口调用层与错误态

---

## 精简版（只想要一段话时用这个）

```
用 React 18 + TypeScript(strict) + Vite + Tailwind + shadcn/ui 构建【产品】。
组件只用 shadcn/ui，图标只用 lucide-react，动画只用 motion，
分栏只用 react-resizable-panels，拖拽只用 dnd-kit，状态只用 zustand，
服务端数据只用 TanStack Query。一个职责只允许一个库，禁止混用第二套
UI 框架或同类库，禁止新增未说明的依赖。

先定设计令牌再写组件：Inter + 中文回退、字号 12–48 十档、行高 1.6、
间距 4–64 八档、圆角 ≤16px、阴影两级、单一灰阶 + 单一主色 + 四个语义色、
浅深双模式、动效 150–250ms ease-out。禁止玻璃拟态、渐变堆砌、emoji 图标、
多强调色、卡片套卡片。

交付要求：组件源码进仓库、类型严格、不许发明 API、mock 数据独立目录、
每个数据区有 loading/empty/error 三态、四态齐全的交互元素、375px 不溢出、
键盘可完成主流程、支持 prefers-reduced-motion。

不要反问我，按默认假设执行，末尾附：实现说明、新增依赖清单、假设清单、
已知限制，以及逐条执行的自检清单结果（未通过项照实列出）。
```

---

## 相对你原稿的改动点（便于回溯）

| 原稿 | 补了什么 | 为什么 |
|---|---|---|
| 「统一设计语言」 | 变成可判定的令牌表（字号/间距/圆角/阴影/色彩/动效参数） | 原稿只有目标没标准，AI 会各页各写，最后仍不统一 |
| 「指定好各种库」 | 加版本、职责边界、加「一个职责只允许一个库」+ 禁用清单 | 原稿没防重复依赖的手段，oneshot 最常见的失败是库越加越多 |
| 无 | 每库加「什么时候不要用」 | 拖拽/分栏/动画硬塞会让界面噪，反而难看 |
| 无 | 加依赖纪律、禁发明 API、禁 emoji、禁魔法值 | 这几条是 AI 产物显得廉价的最常见原因 |
| 无 | 加空/加载/错三态、响应式、无障碍、reduced-motion | 上线即用的底线，也是验收清单的来源 |
| 无 | 加自检清单 + 假设清单（不许反问） | oneshot 没验收就会停在「能跑但没品」；不问问题才是一句话交付 |
| 无 | 加反面视觉禁令 | 「好看」这件事，禁令比形容词管用 |
