# Frontend Spec（Vue3 + Element Plus + Pinia）

## Pre-Development Checklist

改任何 frontend 代码前确认：

- [ ] 读过 `CONTEXT.md` 文件索引表
- [ ] 构建产物输出到 `backend/static/`（同源 SPA），改完源码需 rebuild 才会反映到后端托管页面
- [ ] 涉及 Socket.IO 时读过 `utils/socket.js`——`onXxx` 辅助函数返回解绑函数，组件卸载时必须逐个调用

## 核心约定

### 组件纪律

- 视图文件超过 ~800 行考虑拆分：逻辑块抽 composable（`src/composables/`）、UI 块抽子组件
- **新增子组件优先"纯展示 + 事件上抛"**（受控组件）：数据由父组件/状态源提供，操作以 `emit` 上抛，父组件保留实际逻辑。范例：`BatchResultPanel`、`HomeFileUploadList`（上传文件列表：每行 文件名/大小/状态/进度条/移除/重试，只用既有 `--app-*` token，不新造色系与卡片样式）
- **卡片标题行按所在页面选形态（2026-10-29 对齐）**：工作台卡片用 `el-card` 的 `#header` + 全局 `.card-head-row`/`.card-head-actions`（`BackendLogPanel`、`JobProgressPanel`）；**详情页/独立卡用卡片体内的标题行**——`TranscriptProvenance.prov-head`、`AiCallChain.call-chain-head`（图标主色 + 12px 次级色文字 + 右侧 `margin-left:auto` 的动作区），`JobLogPanel` 照此写。别在详情页套 `#header`：会多一条整宽分隔线、标题还会变成工作台那种渐变粗体，和同页其它卡一眼两套。同理**不要在 `app-card` 上再写 `border: … !important`**（会覆盖皮肤的 `--app-glass-border`）。
- **批量面板的"当前任务"跟踪要防并行抖动**：`BatchResultPanel` 原按"批量严格串行"设计（任何时刻至多一个子任务在跑）。批量文件走全局处理槽位时可能有 2 个子任务同时在跑，两个子任务的事件交错会让详情块来回跳 → 规则：**当前跟踪的任务未终态时不抢切**（终态后由 `pickActiveJobId` 顺延）
- socket 监听解绑函数收进数组，`onUnmounted`/`onDeactivated` 统一清理，禁止跨组件残留监听
- 定时器（轮询）同样必须在 `onDeactivated`/`onUnmounted` 回收；HomeView 被 `keep-alive` 缓存，恢复逻辑放 `onActivated`

### 页面状态保持（全站 keep-alive，2026-10-17 固化）

需求：在页面 A（滚到某处、填了表单、选了 tab）切去别的菜单再回来，**A 仍是 A，不用重新调**。

- **缓存表是 `App.vue` 的 `CACHED_VIEWS`**，`:include` 用 SFC 文件名推断出的组件名
  （`<script setup>` 编译期写 `__name`）。新增视图想「切走不丢状态」就得把名字加进去。
- **`keep-alive` 不保存滚动容器的 `scrollTop`** —— 缓存的只是组件实例，而本项目滚动容器是
  `App.vue` 的 `.app-main`（el-main），它在 keep-alive **之外**；组件切走/切回时 el-main 子节点被整体
  替换，浏览器会把滚动位置归零。所以「回来还是原样」必须配 `composables/useScrollMemory.js`，
  只开 keep-alive 会得到"内容在、位置丢"的半成品。
- **记忆 key 用 `route.path` 不含 query**：`HomeView` 的 `?rerun=jobId` 是「同一页面换任务」，
  计入 key 会导致切回时取不到记忆。
- **切页后有 300ms 滚动静默窗**（`useScrollMemory` 的 `settleMs`）：容器子节点被整体替换时浏览器
  会把 `scrollTop` 归零并**异步派发 scroll**（实测切页后 ~60ms 才到），那时 `route.path` 已是新页面。
  不屏蔽就会把旧页记忆删成 0 / 写到新页上，表现为「切回来仍在顶部」。同理，`watch` 里补记旧页位置时
  读到的 0 不能当成「用户滚回顶部」清记忆，只有真实 `scroll` 事件（不在静默窗内）才清。
- **菜单 = 区块入口，永远去该区块的根页面**（`utils/navMemory.js` 顶部注释有完整来龙去脉）：
  点「历史记录」**永远进列表**，不做任何「回到上次详情」的记忆跳转。
  2026-10-18 曾按记忆跳回详情（起因是「从详情切去模型管理再点历史，回了列表第一页」丢位置），
  但实测副作用更糟：从工作台点历史会落到一篇旧详情；详情页「返回」只能 back() 回菜单页，
  形成「菜单页 ⇄ 详情页」死循环（2026-10-21 用户报告）。丢位置的原始诉求已由
  keep-alive + `useScrollMemory` 覆盖（列表实例带页码/关键词/滚动位置一起缓存）。
- **★ 窄屏页头不能让标题被压成竖排（2026-11-02）**：`.page-header` 是 `flex-wrap` + 右侧操作区，
  `.page-header-text` 若只有 `flex: 1 1 0%; min-width: 0`，760px 下会缩到十几 px ——
  标题与说明**一个字一行**竖着排，整张卡被撑到 700px 高（真机实测，历史页）。必须给可读下限
  `min-width: min(220px, 100%)`：宽度不够时整块换行，而不是把文字挤成竖条。
- **★ 吸顶工具栏要有窄屏退路（2026-11-02）**：结果页 `.result-toolbar` 在 1080px 是单行 49px（可吸顶），
  但 ≤900px 会折成 3 行，吸顶等于吃掉半屏正文 → 媒体查询里改回 `position: static`。
- **★ 结果页「返回」禁止裸 `router.back()`**（2026-10-21 修）：深链/刷新进来时没有应用内上一页
  （`history.state.back == null`），back() 会把用户甩出应用或原地不动。
  统一走 `navMemory.resolveResultBackTarget(window.history.state)`：无上一页 → `push('/history')`，
  其余才 back（列表→详情、工作台批量面板→详情、详情→详情都靠这条）。
- **★ 缓存的结果页实例不能被全局路由带着跑**：`route` 是全局响应式对象，keep-alive 挂起的旧 `ResultView`
  同样会收到 `route.params.jobId` 变化。`watch` 里必须双保险：`route.path !== ownPath` 直接 return
  （已被新实例接管），`newId === job.value?.id` 也 return（切回来是同一条任务，不重拉、不重置 tab/版本/搜索）。
  漏判的实测症状：A→B 发两遍 `GET /api/jobs/B`，回到 A 先闪一帧 B 的正文。
  **同一条纪律适用于 socket 回调**：结果页的 `onAiToken/onAiThinking/onAiDone` 用 setup 期快照的
  `ownJobId`，不能用 `route.params.jobId`（缓存期间它指向别的页面 → 丢掉自己的流、或把别人的 token 写进本页）。
- **缓存视图的数据要「切回时自己续上」**：`onMounted` 只跑一次，后台会变的数据必须补拉——
  `HistoryView` 切回静默重拉列表（`loadJobs({ silent: true })`，不亮整表 loading、不动页码/关键词/勾选），
  `ResultView` 只在任务**非终态**时补拉（已结束的保持原样，不重置 tab/版本/搜索）。
  首次挂载也会触发 `onActivated`，要跳过以免与 `onMounted` 重复请求。
- **列表翻页要防越界**：删掉末页最后一条后页码会停在已不存在的页（表格空白、用户不知为何），
  `loadJobs` 里按 `Math.ceil(total / pageSize)` 回退到真实末页并重拉一次（只重试一次，别递归）。
- **路由必须有兜底**：`main.js` 末尾 `{ path: '/:pathMatch(.*)*', redirect: '/' }`。后端 `serve_vue_spa`
  对任意路径都返回 index.html，缺这条时手输错路径/`/result` 漏 id 会渲染成「壳在、内容空白」的假死页。
- **跨页跳转要带目的地参数**：`router.push('/templates')` 只会落到「上次停留的 Tab」（首次是默认 Tab），
  与按钮文案说的目的地不符。入口一律 `{ path:'/templates', query:{ tab:'library'|'modules' } }`；
  目标页读 `route.query.tab` 初始化 + `watch` query 变化（同 path 复用缓存实例，只能靠 query 触发），
  并把手动切 Tab 的当前值 `router.replace` 回 query —— 否则 URL 停在旧 Tab 时，下次同样的 query 不再触发 watch。
- **「去处理/继续」类按钮必须带任务上下文**：`push('/')` 到的是「没有这个任务」的空白工作台，
  必须 `push(buildRestoreRoute(id))`（`/?restore=id`）让工作台把该任务/配置载回来。
- **`max` 是全局 LRU 上限，不是「结果页最多 N 个」**：5 个菜单页实例固定占位 + 最近若干结果页
  （`CACHE_MAX=12`）。被淘汰的实例会走真正的 `onUnmounted`，资源正常释放。
- **★ 被缓存视图里的定时器 / window 监听必须挂 `onActivated`/`onDeactivated`，不能只写
  `onUnmounted`/`onBeforeUnmount`** —— 缓存后切走只触发 deactivated，onUnmounted 不触发，
  表现为「切到别的页面后后台还在打接口 / 在任意页面按快捷键仍触发聊天操作」。
  已按此改造：`StorageCleanupView`（1.2s 状态轮询）、`ChatPanel`（全局 keydown）、
  `AsrLocalPanel`（2s 下载轮询）、`AsrCloudPanel`（resize）、`useContainerWidth`（ResizeObserver）。
  `useBatchProgress`/`useJobQueue`/`useBackendLogs` 早就写对了，是范例。
- **例外：`ResultView` / `ChatPanel` 的流式总结故意不在 onDeactivated 里中断** ——
  切走时 AI 继续生成，回来还在转（正合需求）。要中断才会 `abortCtrl.abort()`，那是 onUnmounted 的语义。
- 测试注意：组件级 composable 测试**必须卸载 app**（`app.unmount()`），否则残留的 watcher 与
  延迟回调会跨用例写脏下一个用例的桩对象，表现为随机的 `scrollTop` 归零。

### Composable（2026-08-27 从 HomeView 拆出）

- `useBackendLogs`：日志面板——增量拉取(delta 超界回退全量重载，禁止静默丢弃)、连续失败 ≥3 次才告警一次(成功重置计数)；**2026-12-04 起默认展开并立即拉取**（用户反馈「日志理应显示」），收起才停轮询；无任务时整卡由 `HomeView` 的 `hasWork` 隐藏，不在 composable 里重复判空
- `useBatchProgress`：批量进度——默认订阅 Socket.IO `batch_progress` 事件，断线降级 10s 轮询、恢复后停表；新增批量面板字段改 summary 结构即可
- `useFileUploadQueue`：**多选上传队列**（2026-10-20）——`addFiles/remove/retry/clear/getReadyFiles/removeByPaths`；上传并发 2、逐文件进度、单个失败不阻断其余、失败可单独重试；**上传请求不设客户端超时**（单文件允许 8GB，120s 写死超时会让 1GB 以上必失败，上限由后端 `MAX_UPLOAD_SIZE` 兜底）；**api 必须静态 import**（动态 `import()` 在并发上传时第二个请求不 settle，表现为第二个文件永远停在「上传中 0%」）；依赖注入 `upload/notify` 供单测替换
- `useJobRestore`：路由参数回填(`?rerun=jobId` 等)，依赖通过参数注入(route/router/store 等)，不直接 import
- `useJobQueue`：处理队列快照(`GET /api/jobs/queue`)，progress/log 事件 debounce 刷新，断线降级 10s 轮询
- 新 composable 必须先补 `src/__tests__/` 测试再迁移视图代码；mock 用注入/stub，不引真实后端

### 复制与格式化（2026-09-17 固化）

- **复制唯一入口** `utils/clipboard.js` 的 `copyText()`（成功/失败都给 ElMessage）。任何新的复制按钮都调它，
  不要再各写一份 `navigator.clipboard` 逻辑。
- **可测的格式化一律抽纯函数模块**（`utils/chatExport.js` 是范例：`buildAiText` / `buildConversationMarkdown` /
  `parseChatTime`），组件只负责取数据 + 调 `copyText()`。写在 `.vue` 里就没法单测。
- **云知声官方请求体导入（2026-12-04）**：`utils/asrOfficialImport.js` 是 U2-ASR 官方 JSON/curl 解析的单点；只认纯 JSON、json 代码块、官方整段 curl 的 `--data` / `--data-raw` / `--data-binary`，花括号配对必须跳过 JSON 字符串里的 `}`。`AsrCloudPanel` 的「复制官方示例 JSON」复用 `copyText()`；「导入到表单」按专用规则一次落对 `api=unisound_async` / `engine=cloud` / `endpoint=https://maas-api.unisound.com/v1` / `model=u2-asr`，`file_id/model/format/sample_rate/channel` 仍由后端运行时覆盖。**不做通用 curl / 多厂商 parser**；单测见 `src/__tests__/asrOfficialImport.test.js`。
- **时间戳坑点**：后端 SQLite `CURRENT_TIMESTAMP` 落库为 **UTC 的 "YYYY-MM-DD HH:MM:SS"（无时区标记）**，
  `new Date()` 会按本地时区解析，东八区会整整差 8 小时 → 必须补 `Z` 按 UTC 读（`parseChatTime`）。
- **v-html 注入的 DOM 不接 Vue 事件**：markdown-it 渲染出的代码块「复制」按钮靠
  `utils/codeCopy.js` 在 document 上挂**一次**委托（`data-md-code-copy`）。
  禁止在某个组件里只给自己接一份——漏接的页面按钮就是死按钮（本项目已为"假按钮"踩过坑）。
- `el-tooltip` / `el-popover` 包裹**内部带 `v-if`** 的元素时，条件为假会触发
  `[ElOnlyChild] no valid child node found` 警告 → `v-if` 要提到 tooltip 外层。

### 样式作用域与 flex 布局（2026-11-03 固化）

- **scoped 样式碰不到 `v-html` 注入的节点**：`<style scoped>` 会给选择器最后一段加 `[data-v-xxx]`，
  而 `v-html` 渲染出来的 DOM 没有该属性 ⇒ 规则**一条都不命中，且不报任何错**（静默失效）。
  只要样式块是 scoped、目标是 v-html 内容，就必须穿透：`.markdown-body :deep(.result-heading-flash)`。
  已踩过：`.search-hit` 四条高亮规则从上线起全部没生效，一直用浏览器默认亮黄底黑字；转录 tab
  的作用域是 `.transcript-text`，连"写错但碰运气"的机会都没有。
- **`max-height + overflow-y` 的纵向 flex 容器里，带 `overflow:hidden` 的子项会被压扁**：
  子项主轴上的 `min-height: auto` 会退化为 0，`flex-shrink` 把 N 条压到只剩 padding 的高度
  （章节目录 39 条标题被压成每条 8px，文字只露顶部一条，看上去"全是点儿"）。
  容器该滚动、子项该保持高度时，子项必须 `flex: 0 0 auto`。
- **卡片外的工具条要和卡片正文列对齐**：直接贴容器边会与卡片正文（内边距 20px）差 21px，看着"掉出去一截"；
  但两侧同时缩 20px 会在 1080 宽把最后一个按钮挤到第二行 ⇒ **只缩左边，右边仍贴卡片外框**。

### 操作反馈可信度（2026-11-02 固化）

用户点的每个「成功」都必须有后端凭据，否则界面在说谎：

- **提交类动作一律单飞**：入口函数第一行持锁、`finally` 释放（`HomeView.handleSubmit` 是范例）。**锁不能只在某个分支末尾置位**——批量分支在置位前就 `await` 返回时，slow response + 连点会重复提交整批。
- **取消/确认统一走一个实现**：取消 = `composables/useJobCancel`（REST + 等回执 + 同任务在飞不重发）；预览确认 = `utils/socket.continueSummary`（socket **ack**，服务端 handler 返回 dict，客户端 6s 超时兜底）。**禁止** `emit()` 后立刻改本地状态。
- **取消是终态，不是「没跑过」**：成功后只写 `cancelled/isProcessing=false`，**不要 `jobStore.reset()`**；失败必须保留任务卡与进度，让用户看得见、能重试。
- **同一页面同类数据各自成态**：如结果页转录三版本（corrected/raw/clean）各持 `idle/loading/ready/error/absent`，**失败/为空绝不回退到另一份数据**——「标签写 A、内容其实是 B」比报错更糟。
- **复制/下载对象跟随当前可见内容**：主操作文案随 tab 切（复制总结/复制转录）；无可复制内容时 `ElMessage.warning(原因)`，不要静默禁用按钮。
- **初次加载失败要常驻**：`loadError` + 重试 + （后台刷新）保留旧数据并标「更新失败 + 上次成功时间」；只弹一条会消失的 `ElMessage` 等于没提示。
- **需要插入 DOM 高亮的纯文本必须走 `v-html`（内容先转义）**：搜索用 TreeWalker 插 `<mark>`，若文本由 Vue 的文本插值管理，下次 patch 会把高亮拆坏/覆盖。

### 偏好持久化与键盘可达（2026-11-02 固化）

- **工作台偏好自动记住，不设「保存为默认」**：`settingsStore` 把 `selectedDimensions / selectedSummaryType /
  outputOptions / doSummary / selectedModel` 合并写进 `mediasense_workbench_prefs`（400ms 去抖）。
  恢复顺序固定：后端 defaults → 叠加本地偏好（`init()` 末尾调 `restoreWorkbenchPrefs`），
  因为「偏好里的档位是否还合法」只能靠后端维度表判断（`sanitizePrefDimensions` 丢弃已下线档位）。
- **单次任务内容不进偏好**：提示词覆盖、维度自定义指引、编辑草稿都是「这一次任务」的东西，
  写进全局偏好会让上次的临时指令悄悄变成默认。
- **恢复默认必须有落点**：`backendDefaults` 记住后端 defaults，`resetWorkbenchPrefs()` 回到它并清 storage；
  入口放在**两种任务目标下都渲染**的卡片上（仅字幕模式会隐藏总结配置卡，挂那边就点不到）。
- **可点的 chip / tab 一律用原生 `button`**（不是 div + @click）：键盘可 Tab 到、Enter/Space 可触发，
  顺带补 `aria-pressed` / `role="tab"` + `aria-selected` + `:focus-visible` 描边。
  **坑**：button 不继承字体，必须写 `font-family: inherit`，否则 chip 变浏览器默认 Serif。

### 主题 / 皮肤 / 效果（2026-10-05 固化）

- **`--app-*` token 名与语义冻结**：21 个组件直接 `var(--app-*)` 消费，改 token 名＝全站回归。新增 token 只增不改；确需改语义时先加别名过渡。
- **皮肤是纯数据**：`utils/skins/` 下每套皮肤只声明 `palette`（约 18 个原始色）或 `tokens`（全量覆盖），其余由 `utils/skin.js` 的 `DERIVE_RULES` 表驱动派生。**新增皮肤＝加数据、不改组件**；新增 token 时在 `DERIVE_RULES` 加一行即可让全部皮肤自动支持。
- **唯一写入点**：只有 `themeStore.applyVisuals()` 写 `:root` 内联样式（优先级高于样式表，故皮肤能覆盖 `App.vue` 的 `:root[data-theme=...]` 兜底）。顺序＝皮肤 token → data-theme → 效果变量 → accent（**accent 最后**，用户主色优先）。
- **效果层与皮肤层职责分离**：配色归皮肤，氛围（遮罩/暗角/玻璃/透明度）归 `utils/effects.js`；效果参数独立存 `mediasense_effects`，与背景媒体解耦。
- **遮罩必须用中性黑/白**（`--app-scrim-rgb`）——带色相的遮罩会把任何背景图统一染成同一种脏色（重构前"背景发灰蒙"的根因）。
- **玻璃卡片必须比背景亮**：dark 模式靠 `--app-glass-sheen`（极淡白高光层）+ 高光描边 + 常态投影（`--app-card-rest`）才浮得起来；深色半透明卡片在深色背景上等于隐形。
- **dark / light 是两套独立材质**（不能简单反转）：light 需要更高的不透明度（surface 基准 +12%）、更深的投影，且描边用主题深色而非白色高光。
- **皮肤导入一律走 `utils/skinSchema.normalizeSkin()`**：失败必须给可行动原因（禁止静默失败、禁止半途应用半套皮肤）；归一化只保留白名单字段，防止外部文件夹带数据。

### 背景媒体（图库 / 动态 / 降级，2026-10-05 固化）

- **图片一律存 IndexedDB 的 Blob**（`utils/bgStore.js`），localStorage 只放 `{type:'image', assetId}` + 几 KB 缩略图。再出现"把 dataURL 写进 localStorage"就是回退到已踩过的坑（配额 ~5MB、base64 膨胀 1.37 倍、deep watch 卡主线程）。
- **写操作必须等事务提交**：IndexedDB 的写要在 `transaction.oncomplete` 才 resolve —— 在 request 回调里 `db.close()` 可能在 commit 前就关掉连接。读操作在 request 成功时 resolve 即可。
- **迁移必须 write-then-clean 且幂等**：先确认写入成功、再清理旧字段；失败保留旧数据继续渲染并给可见提示。
- **objectURL 只有一个创建点与一个 revoke 点**（都在 `themeStore`）；图库缩略图用 dataURL，不要给每张图都建 objectURL。
- **降级路径不删**：IndexedDB 不可用（隐私模式）时整体退回 localStorage 单图路径，并提示一次。
- **动态背景只动 CSS**（`background-position` 漂移）：不跑 `requestAnimationFrame`、不动 `transform`（`transform` 已被 `body::before` 的 scale 占用，用于遮 blur 边）；失焦切 `data-bg-paused`，`prefers-reduced-motion: reduce` 直接关掉。
- **`imageFit` 与 `color.js` 共用一次采样**：不要再写第二份降采样/中位切分；分析失败返回 `null`，不要用 0 值假装成功。
- 测试注意：涉及 Blob 存取的用例要加 `// @vitest-environment node`（jsdom 的 Blob 与 `structuredClone` 不兼容，克隆后不再是 Blob 实例）。

### 状态与 API

- 跨视图共享状态进 Pinia store（jobStore/modelStore/settingsStore/themeStore/asrStore），视图私有状态留在视图
- axios 拦截器（`utils/api.js`）统一把后端 `detail` 转成 `Error(msg)`；调用方必须 catch 并给用户可见反馈（ElMessage），禁止空 `catch {}`
- 四态覆盖：loading（按钮禁用/v-loading）、empty（空态提示）、error（可见可行动）、success
- store 失败语义分两类（`asrStore` 是范例）：**只读总览**失败落 `error` 字段并清空列表（供页面失败态，
  不展示陈旧数据），**写操作**抛错由视图 ElMessage 提示；可写 `computed` 做设置项，保存失败时显示值
  自动回到后端真值（避免"UI 已改、后端没改"的假成功）
- Element Plus 交互坑：**`el-radio-group` 的 `@change` 是在 v-model 已经写回之后触发的**，
  handler 里 `if (next === model.value) return` 这种「没变化就跳过」的去重会把每次点击都判成没变化
  （筛选器亮了但列表不刷新，2026-11-02 真机实测踩到，单测因直接调用参数而漏掉）——要么不比较，
  要么把「已应用值」单独存一个 ref 再比。
- Element Plus 交互坑：`el-select` 必须点 `.el-select__wrapper`（点外层 `.el-select` 事件不冒泡到触发器，
  下拉不会打开）；判断 popper 可见性用 `getComputedStyle(popper).display`，**不要用 `offsetParent`**
  （fixed 定位元素恒为 null）；`el-dropdown` 的菜单项会为每行都渲染并全部留在 DOM 里，
  按文案 find 会命中第一行的菜单——必须先按可见性过滤

### 提示词维度（2026-10-11 固化）

- **`utils/recipes.js` 的 `DIMENSION_KEYS` 是前端维度展示顺序的单一事实源**，必须与后端
  `prompt_builder.DIMENSION_ORDER` 一一对应；`DimensionSelector` 与 `TemplatesView` 的维度树都读它。
  **禁止在页面里再抄一份维度列表**——`TemplatesView` 曾自己抄了一份 8 键版本且悄悄过时
  （缺 `speech_fix`），表现为"模板中心里「口误与转写纠错」维度凭空消失"（已于 2026-10-11 改为读共享常量）。
- 维度的 `label`/`desc`/`modules` 一律来自 `/api/summary/dimensions`（模板中心按 key 动态渲染），
  前端不硬编码档位名——后端改档位/改名时前端应零改动。
- 配方列表来自 `/api/summary/recipes`，**数组顺序即展示顺序**；本地自定义配方（`usr_*`）与之合并去重。
- `settingsStore.selectedDimensions` 只是首屏占位，`loadDeepConfig()` 会用后端 defaults 整体覆盖；
  **删维度后必须把该键从初值里也删掉**（否则残留键会被当成用户选择下发）。
- `matchRecipeKey` 只比对配方定义过的维度，配方未定义的维度不影响高亮——加维度不会让已有配方失效。

### Markdown 与数学公式（2026-10-17 固化）

- **渲染唯一入口是 `utils/markdown.js` 的 `renderMarkdown(text, { math })`**：结果区/首页面板/追问都经它，不要在组件里再建 markdown-it 实例。
- **流式期间必须 `math: false`**：token 追加中途 `$` 未闭合，逐帧 KaTeX 全量重排既卡又闪错。开关经 `useRafMarkdown(source, { shouldUseMath })` / `useMarkdownListCache(items, getText, { shouldUseMath(item) })` 传入，**两者都 watch 该开关**——流式结束只翻标志、文本没变时也要重渲染一次。
- **CJS 插件必须解包默认导出**：`@vscode/markdown-it-katex` 打包后可能是 `{default: fn}`，直接 `md.use(x)` 会抛 `e.apply is not a function`，而它发生在懒加载 chunk 顶层 ⇒ 视图整体加载失败，页面只剩骨架、console 一条 TypeError。用 `resolveMarkdownPlugin()`。
- KaTeX CSS 只在 `main.js` 引入（字体经 vite 打进产物，离线可用）；`utils/markdown.js` 保持零样式副作用，便于单测。
- **KaTeX 必须钉 ESM 入口（2026-10-25，构建事故）**：`vite.config.js` 里 `resolve.alias` 把 `katex` 指到 `katex/dist/katex.mjs`。原因：`@vscode/markdown-it-katex` 是 CJS，`require("katex")` 会解析到 `dist/katex.js`；rolldown 处理该 CJS 产物时把源码里的 `\uD800` 转义写成非法 UTF-8（产物里是 U+FFFD），字符类/词法正则被改坏，表现是 **`\neq` 被拆成 `\n` + `eq`**，页面上出现红色「未定义命令」（`A≠A` 变成 `A \n eq A`）。而业务代码 `import katex` 走 mjs 是好的——所以**单测全绿、界面才犯病**。删掉这条 alias 会立刻复现。
- **中文强调要兜底（2026-10-25）**：`**一句话结论：**正文`、`**type（类型）**是可…` 这类写法，闭合 `**` 前是标点、后是汉字 ⇒ right-flanking 不成立，整对定界符退化成字面 `**`（页面上就是「错码」）。`fixCjkEmphasis()` 在判为不成立的定界符旁插零宽空格让规则成立，渲染后 `stripZwsp()` 全部删掉（成品/复制内容不含不可见字符）；标题行尾部孤立 `**`（`## 立论评估**`）顺手清掉。后端 `md_render._fix_cjk_emphasis()` 同规则，`_runs()` 生成 run 时剥零宽空格。**提示词侧同步纠正**：模板示例必须是 `**一句话结论**：`，公共纪律要求标点留在加粗外面、标题不再用 `**` 包。
- 代码块/行内代码里的 `$` 不当公式（`_text_html` 对 `code` run 跳过转换）。**唯一例外（2026-10-25）**：行内代码**整段**就是一个公式时解包（`` `$A \neq A$` `` → `$A \neq A$`）。模型经常把公式塞进反引号（提示词要的是裸 `$…$`），不解包界面就原样显示反斜杠命令，用户看到的是「乱码」。判定收得很紧：只认 `^\$\$?…\$\$?$` 整段匹配，`` `$5` ``/`` `$HOME` ``/`` `\$x\$` `` 一律保持代码。前端在 `normalizeMathDelimiters()`、后端在 `md_render._unwrap_math_code()`，两处规则必须同步改。**同批符号统一（2026-10-25）**：模型会把同一批符号写混——`$A$` 走公式、`BA` 走反引号，页面上灰底等宽夹在数学中间就是「乱码BA」。`unifyCodeSymbol()`（前端）/`_unify_code_symbol()`（后端）只在**该符号确实出现在某个公式的 LaTeX 里**时才把 `` `BA` `` 转成 `$BA$`（判据是全文公式字母序列，`API`/`$PATH` 不会命中）。
- **`applyFenceRule(mdMath)` 必须在 `mdMath.use(katexPlugin, …)` 之前**：`enableFencedBlocks` 是插件包一层 `renderer.rules.fence` 实现的，顺序反了插件包装会被覆盖，```` ```math ```` 又变回普通代码块。
- 原生定界符 `\(…\)` / `\[…\]` 由 `normalizeMathDelimiters()` 在解析前换成 `$`（跳过围栏与行内代码；**跨行的 `\[…\]` 不支持**）。这是兜底，提示词仍要求 `$…$`。
- 结果区搜索（`ResultView` 的 TreeWalker）必须跳过 `.katex` 子树：`.katex-html` 是逐字符 span（插 `<mark>` 拆坏排版），`.katex-mathml` 是视觉隐藏文本（假命中）。
- 暗色主题下 KaTeX 跟随 `currentColor`（实测 #e6e6e6 背景 #1b1b1b 分数线同色）。**验证字体别用 file://**——opaque origin 下 `@font-face` 不加载，要在 7001 同源页面看 `document.fonts`。
- 流式实测基线（2026-10-17，真实重新总结）：流式期间可见 `$` 244 个 / `.katex` 0；`done` 后 `.katex` 106 / `$` 0。**这个 0→N 的翻转就是 `shouldUseMath` watch 在起作用**，改 composable 时别把那条 watch 删了。
- 思维导图节点用 `renderInline()`（行内，不包 `<p>`），**不要退回裸 `escapeHtml`**；`renderInline` 有单测，节点普通文本实测不破。
- **模型不会因为"允许"就写公式**：默认模型在纯数学素材上仍只写公式名称，需在素材/追问里明确要求 `$…$` 才产出。验证公式渲染别指望一次普通总结。

### 构建与路由

- Vue Router history 模式，SPA fallback 由后端 `serve_vue_spa` 处理
- 深层页面刷新依赖后端路由兜底返回 index.html（勿改后端 SPA 路由的 no-cache 语义）
- **合并分支 / 切换 worktree 后必须 `npm install`**：若该分支引入了新依赖（`package.json` + lock 已更新），`node_modules` 不会自动跟上，表现为**单个测试套件 Failed Suite**（import 失败）而不是断言失败，容易被误判成代码问题。实例：合并带 `fake-indexeddb` 的分支后主仓库未装 → `bgStore.test.js` 整文件崩、vitest 从 259 掉到 237（正好差该文件的 22 个用例）。判据：**用例总数比预期少一个整文件的量**。

## Quality Check

- [ ] `cd frontend && npm run test`（vitest）全绿
- [ ] `cd frontend && npm run build` 通过；若需后端生效，产物已输出到 `backend/static/`
- [ ] 新交互无静默失败路径（catch 后用户有感知）
- [ ] 离开页面后无残留定时器/socket 监听（DevTools console 无报错）
