# ux-trust-fixes — 操作反馈可信度修复（第一批 U1–U4）

## Goal

把工作台/结果页四个「界面说了不算」的行为改成后端确认后才算：提交不重复、取消有回执、转录各版本独立、复制对象跟随当前页面。证据来自 `C:/Users/21886/.codex/visualizations/2026/11/01/…/MediaSense-UX-review-2026-11-01.md` 的 P1 四条，本轮只做 P1（U5–U8 的布局调整留到下一批）。

## Requirements

- **U1 提交单飞**：`HomeView.handleSubmit` 全函数级单飞锁；按钮 loading、快捷键守卫、批量 URL / 批量文件分支共用同一把锁；请求返回（成功或失败）后才释放。
- **U2 取消统一**：工作台所有取消入口（提交行「取消」、预览卡「取消」、批量面板「取消」「取消剩余」）收敛到同一套逻辑——`POST /api/jobs/{id}/cancel` 真正返回后才显示「已取消」；请求期间按钮 loading 且不可重复点；失败保留任务卡与状态，给出可行动原因。
  - 预览「确认继续」同样要回执：`continue_summary` 走 socket ack，后端明确回 `{ok:true}` / `{ok:false, error}`；未确认前不把状态改成 summarizing。
- **U3 转录版本独立**：转录三个版本（校正后 / 校正前原文 / 纯净）分别记录 loading / ready / error / 缺失；某一版本读取失败只该版本报错并可重试；**不得**在所选版本为空或失败时回落显示另一版本正文。
- **U4 复制跟随当前页**：结果页主操作复制按钮按当前 tab 切换文案与对象（`复制总结` / `复制转录`）；无可复制内容时说明原因而不是静默禁用。

## Acceptance Criteria

- [ ] 同一批次请求未返回时，连续点击提交按钮 / 快捷键只发出一次请求；请求失败后输入保留、可再次提交（回归 `homeSubmitSingleFlight`）。
- [ ] 取消请求失败时任务卡与进度仍在、有错误提示，可再次取消；成功时任务进入 cancelled 且任务卡保留（回归 `homeJobCancel`）。
- [ ] 预览确认在 socket ack 成功后才转 summarizing；超时/失败给出原因并保留预览可重试。
- [ ] 所选转录版本读取失败时只显示该版本的失败原因 + 重试；重试成功后显示正确版本；内容为空时显示空态而不是别的版本正文（回归 `resultTranscriptVersions`）。
- [ ] 转录 tab 的复制拿到的是转录正文，总结 tab 拿到的是总结正文；无内容时提示原因（回归 `resultCopyTarget`）。
- [ ] `cd frontend && npm run test`、`npm run build` 通过；`python -m pytest backend/tests -q` 定向通过。

## 不做项

- 不动提示词正文、维度/配方体系。
- 不做 U5–U8 的页面布局重排（工作台流程缩短、仅字幕模式、历史筛选、章节目录），留待第二批单独任务。
- 不改 CORS / 本机限制等安全边界；不新增数据表。
- 不引入新的取消语义（取消仍是「安全点停止」，不是强杀）。

## 影响范围

- `frontend/src/views/HomeView.vue`、`components/JobProgressPanel.vue`、`views/ResultView.vue`
- 新增 `frontend/src/composables/useJobCancel.js`、`composables/useTranscriptVersions.js`
- `frontend/src/utils/socket.js`（`continueSummary` 增加 ack Promise）
- `backend/socket_handlers.py`（`continue_summary` 返回 ack 结果）

## 追加范围（用户本轮追加「体验层面也做」，U5–U8）

- **U5 缩短工作台流程**：卡片顺序改为 输入 → 任务目标 → 总结配置 → 高级选项 → 开始；完整维度 + 提示词预览默认收起并记住展开状态（localStorage `yt_tool_dimension_panel_expanded`）；仅字幕模式隐藏总结配置卡与「AI 加工」区；说话人分离在不支持的引擎下禁用并说明。
- **U6 失败状态常驻**：`settingsStore` 暴露 `configError`/`asrStatusError`（工作台常驻提示 + 重试）；历史页与结果页加载失败常驻原因 + 重试，后台刷新失败保留旧数据并标「更新失败 + 上次成功时间」。
- **U7 历史页加强查找**：状态快捷筛选（全部/处理中/已完成/失败/已取消；「处理中」走后端 `statuses` 多值参数）；三个清空动作收进「管理」下拉；筛选变化同步使「全选当前筛选」失效。
- **U8 长文阅读**：总结章节目录（h2/h3 ≥3 时从已渲染 DOM 生成，可折叠、点击跳段）；转录 tab 可搜索（命中高亮 + 上下翻）；结果页加载失败常驻。

## 风险与回滚

- 风险等级：**M2**（跨前端两页 + 后端 socket 契约，需切片）。
- 不可逆操作：无（不动 DB、不删文件）。
- 回滚：按切片逐个 revert；socket ack 是**新增**回包，旧客户端不传 callback 行为不变。
