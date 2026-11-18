/**
 * 任务前预检的前端口径（2026-11-18 / 3.2）。
 *
 * 原则：
 * - 只把 block / warn 抬到用户面前；info 收进详情，避免每次提交都弹提示；
 * - 预检请求失败不能装成「通过」：调用方必须显示可重试的提示；
 * - 确认结果绑定配置指纹，配置变了要重新确认，避免「确认过一次就一路放行」。
 */

export const LEVELS = { BLOCK: 'block', WARN: 'warn', INFO: 'info' }

/** 提交前请求体：dimensions 必有；text_chars 只在「文本输入」时给（下载前不知道时长）。 */
export function buildPrecheckPayload({ dimensions, model = '', textChars = null } = {}) {
  const payload = { dimensions: { ...(dimensions || {}) }, model: model || '' }
  if (Number.isFinite(textChars) && textChars > 0) payload.text_chars = Math.trunc(textChars)
  return payload
}

/** 配置指纹：维度 + 模型拼一行，用于判断确认是否过期。 */
export function configFingerprint({ dimensions, model = '', textChars = null } = {}) {
  const dims = Object.keys(dimensions || {})
    .sort()
    .map((key) => `${key}=${dimensions[key]}`)
    .join(',')
  return `${dims}|model=${model || ''}|chars=${textChars ?? ''}`
}

/** 把后端报告拆成 UI 需要的三档；未知 level 归入 info，不吞掉。 */
export function evaluatePrecheck(report) {
  const items = Array.isArray(report?.items) ? report.items : []
  const byLevel = (level) => items.filter((item) => item.level === level)
  const blocking = byLevel(LEVELS.BLOCK)
  const warnings = byLevel(LEVELS.WARN)
  const infos = items.filter((item) => item.level !== LEVELS.BLOCK && item.level !== LEVELS.WARN)
  return {
    available: Boolean(report && typeof report === 'object'),
    blocked: blocking.length > 0 || report?.ok === false,
    blocking,
    warnings,
    infos,
    needsConfirm: blocking.length === 0 && warnings.length > 0,
  }
}

/** 一行摘要（用于确认弹窗标题与日志）。 */
export function summarizePrecheck(report) {
  const result = evaluatePrecheck(report)
  const first = result.blocking[0] || result.warnings[0]
  if (!first) return '预检通过'
  return first.message
}

/** 确认弹窗正文：每条问题一行，带位置与建议动作。 */
export function describePrecheck(report) {
  const result = evaluatePrecheck(report)
  return [...result.blocking, ...result.warnings]
    .map((item) => {
      const where = item.location ? `（${item.location}）` : ''
      const action = item.action ? `\n建议：${item.action}` : ''
      return `• ${item.message}${where}${action}`
    })
    .join('\n')
}

/** 预检结果是否可放行（block 一律不放行）。 */
export function canSubmit(report) {
  return !evaluatePrecheck(report).blocked
}
