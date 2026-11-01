# ux-trust-fixes — Design

## 架构 / 数据流

```
HomeView ──handleSubmit(单飞锁)──► jobsApi.submit / batch / batchFiles
        └─useJobCancel──► ElMessageBox.confirm ──► jobsApi.cancel (await) ──► jobStore 终态 + 队列/批量刷新
        └─continueSummary(jobId) ──socket ack──► backend on_continue_summary 返回 {ok, error}

ResultView ──useTranscriptVersions──► GET /api/download/view?path=… (逐版本)
          └─copy 目标由 resultTab 决定
```

## 契约

### 1. 提交单飞（HomeView）

`submitting` 从「按钮 loading」升格为**全函数单飞锁**：入口首行 `if (submitting.value) return`，随后 `submitting.value = true` + `try/finally` 释放。校验失败提前 return 也走 finally。内层原有 `submitting.value = true / finally false` 删除（避免重复置位掩盖泄漏）。

### 2. 取消（`composables/useJobCancel.js`）

```js
useJobCancel({ onSettled }) -> { cancelling(jobId) -> bool, cancelJobRequest, cancelJobWithConfirm }
cancelJobRequest(jobId) -> Promise<boolean>   // 无确认框，已在飞则直接 false
cancelJobWithConfirm(jobId, { title, message, confirmButtonText }) -> Promise<boolean>
```

- 幂等：同 jobId 在飞时不重复发请求（`reactive(new Set())`）。
- 失败必须可见：`ElMessage.error('取消失败: …')` 并返回 false；**不改本地状态**（任务卡与进度保留）。
- 成功：仅当 `jobStore.currentJobId === jobId` 时写 `jobStatus='cancelled' / isProcessing=false / progress.msg`，**不调用 reset()**（保留任务卡）；其它任务只通知 `onSettled(jobId)` 让批量面板刷新。
- 消费者：`HomeView`（提交行取消 / 预览取消 / 批量子任务取消 / 取消剩余的前置确认保持不变）、`JobProgressPanel.handleCancel`、`JobProgressPanel.handleQueueCancel` 复用同一请求函数（确认框文案各自保留，语义一致）。

### 3. 预览确认 ack（socket）

`utils/socket.js`：

```js
continueSummary(jobId, editedText = '', { timeout = 6000 } = {}) -> Promise<{ok, error?}>
```

- 未连接 → 立即 reject（可行动文案）；6s 无 ack → reject「确认超时」。
- 后端 `on_continue_summary` 返回 `{ok:true}`；`_preview_events` 里没有该 job → `{ok:false, error:'该任务已不在等待确认（可能已超时自动继续）'}`。
- 前端拿到 ok 才 `jobStatus='summarizing'`；失败时保持 preview 卡片，`ElMessage.error` 可行动原因。
- 兼容：不传 callback 的旧调用方（无）行为不变；服务端返回 dict 只影响带 ack 的请求。

### 4. 转录版本（`composables/useTranscriptVersions.js`）

状态机：`idle → loading → ready | error | absent`（`absent` = job.files 里没有这一版本）。

```js
useTranscriptVersions({ getFiles, getJobId }) -> {
  states, texts, load(view, { force }), loadAll(), reset(), textOf(view)
}
```

- `view → files key` 映射：`corrected→txt`、`raw→txt_raw`、`clean→txt_clean`（单一映射表，模板只读状态）。
- 失败：非 2xx 时读 JSON `detail` 拼成「读取失败：文件不存在（HTTP 404）」，写 `states[view].error`，`texts[view]=''`。
- **不回退**：`displayTranscript` 只返回当前 view 的 text；为空时由模板按状态渲染空态/错误块。
- 请求身份：切任务（`getJobId()` 变化）或 `force` 重试时用 request seq 丢弃旧回包。
- 默认视图：`!hasCorrection && hasClean → clean`，否则 `corrected`；首次进入转录 tab 只加载当前视图，切换视图时懒加载。

### 5. 复制目标（ResultView）

`copyTarget = computed`：`transcript` → 当前版本正文（`textOf(transcriptView)`），其余 → `displayResult`。
按钮 `v-if="resultTab !== 'mindmap'"`，文案 `复制转录 / 复制总结`，点击后：
- 加载中 → warning「转录/版本正文加载中」；
- 失败/空 → warning 具体原因；
- 成功 → `copyText()`。

## 回滚形态

按切片 revert；后端 ack 为新增返回字段，前端旧路径不依赖。无 DB 变更。

## 协作模式

前端先行，socket ack 与前端同切片提交（契约单点：`continueSummary` Promise + 后端 dict 回包），不走 Mock。

## 切片

- slice-01（U1）：HomeView 提交单飞锁 + 测试。
- slice-02（U2）：`useJobCancel` + HomeView/JobProgressPanel 收敛 + socket ack + 后端 ack + 测试。
- slice-03（U3）：`useTranscriptVersions` + ResultView 转录区改造 + 测试。
- slice-04（U4）：ResultView 复制目标随 tab + 测试。
