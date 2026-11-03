import { io } from 'socket.io-client'

// 创建 Socket.IO 连接
// 开发时通过 Vite proxy 的 /ws 路径代理到后端
// 生产时同域直接连接
const socket = io({
  path: '/ws/socket.io',
  transports: ['websocket', 'polling'],
  autoConnect: true,
  reconnection: true,
  reconnectionDelay: 1000,
  reconnectionAttempts: 10,
})

// 连接状态
socket.on('connect', () => {
  console.log('[Socket.IO] 已连接:', socket.id)
})

socket.on('disconnect', () => {
  console.log('[Socket.IO] 已断开')
})

socket.on('connect_error', (err) => {
  console.error('[Socket.IO] 连接错误:', err.message)
})

// ============ 事件监听辅助函数 ============
// ★ 每个 onXxx 返回一个解绑函数，调用方在卸载时只移除自己注册的 handler，
//    避免使用全局 removeAllListeners 误清其他组件（如 keep-alive 的 HomeView）的监听。

export function onAiDone(callback) {
  const handler = (data) => callback(data)
  socket.on('done', handler)
  return () => socket.off('done', handler)
}

export function onProgress(callback) {
  const handler = (data) => callback(data)
  socket.on('progress', handler)
  return () => socket.off('progress', handler)
}

export function onLog(callback) {
  const handler = (data) => callback(data)
  socket.on('log', handler)
  return () => socket.off('log', handler)
}

export function onAiToken(callback) {
  const handler = (data) => callback(data)
  socket.on('ai_token', handler)
  return () => socket.off('ai_token', handler)
}

export function onAiThinking(callback) {
  const handler = (data) => callback(data)
  socket.on('ai_thinking', handler)
  return () => socket.off('ai_thinking', handler)
}

export function onPreview(callback) {
  const handler = (data) => callback(data)
  socket.on('preview', handler)
  return () => socket.off('preview', handler)
}

export function onBatchProgress(callback) {
  const handler = (summary) => callback(summary)
  socket.on('batch_progress', handler)
  return () => socket.off('batch_progress', handler)
}

// 连接/断开生命周期（批量进度等依赖连接状态的逻辑用：断线降级轮询、重连补拉）
export function onSocketConnect(callback) {
  socket.on('connect', callback)
  return () => socket.off('connect', callback)
}

export function onSocketDisconnect(callback) {
  socket.on('disconnect', callback)
  return () => socket.off('disconnect', callback)
}

// ============ 事件发送辅助函数 ============

/**
 * 带 ack 的 emit（Socket.IO 原生 callback）。
 *
 * ★ 2026-11-02：原来所有「用户操作」类事件都是 fire-and-forget——前端 emit 完立刻自行
 *   把界面改成成功态。连接断开、后端不认这次操作时，界面照样宣称「已确认/已取消」，
 *   用户以为在跑其实任务原地不动。需要「说了算」的动作一律走这里，拿到服务端回执再改状态。
 *   服务端 handler 返回 dict 即回包；返回 None 则永无回执，用超时兜底（不静默挂住）。
 */
function emitWithAck(event, payload, { timeout = 6000 } = {}) {
  return new Promise((resolve, reject) => {
    if (socket.connected === false) {
      reject(new Error('与后端的实时连接已断开，请刷新页面后重试'))
      return
    }
    let settled = false
    const timer = setTimeout(() => {
      if (settled) return
      settled = true
      reject(new Error(`后端 ${Math.round(timeout / 1000)} 秒内未确认，请重试`))
    }, timeout)
    socket.emit(event, payload, (res) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      if (res && res.ok === false) reject(new Error(res.error || '后端未接受这次操作'))
      else resolve(res || { ok: true })
    })
  })
}

/**
 * 确认继续 AI 总结（转录预览后）。
 * 返回 Promise：resolve = 后端已确认放行；reject = 没送达/任务已不在预览态（原因可展示）。
 */
export function continueSummary(jobId, editedText = '', { timeout = 6000 } = {}) {
  return emitWithAck('continue_summary', { job_id: jobId, edited_text: editedText }, { timeout })
}

// ★ 2026-11-02：`cancelPreview` / `cancelJob` 两个 emit-and-forget 版本已删除。
//   它们没有任何回执，调用方只能「发完就自称已取消」——工作台曾因此在连接断开时
//   先清空界面再报成功。取消一律走 `composables/useJobCancel`（POST /api/jobs/{id}/cancel，
//   等后端返回后才改终态；预览与运行中都是同一个端点）。
//   后端 socket_handlers 里的 on_cancel_job / on_cancel_preview 保留（非本前端使用），
//   但**不要再**从前端 emit 它们。

export function editTranscript(jobId, text) {
  socket.emit('edit_transcript', { job_id: jobId, text })
}

// ★ 2026-11-03：`sendChatMessage`（emit 'chat_message'）已删除。后端那个监听是只打日志的
//   空壳，前端也没有任何调用方；真聊天走 HTTP（`utils/api.js`）+ ai_token/ai_thinking 流式事件。

// ============ 移除监听 ============
// ⚠ 已废弃：会清掉该事件的所有 handler（包括其他组件的），跨组件会误清。
//    请改用各 onXxx 返回的解绑函数。保留仅为向后兼容。
export function removeAllListeners() {
  socket.removeAllListeners('progress')
  socket.removeAllListeners('log')
  socket.removeAllListeners('ai_token')
  socket.removeAllListeners('done')
  socket.removeAllListeners('preview')
}

export default socket
