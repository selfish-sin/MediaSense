/**
 * 质量状态展示口径（2026-11-18 / 5.2）。
 *
 * 后端 `services/quality_state.py` 是唯一事实来源：这里只做「怎么显示」，
 * 不重新推断状态。complete / unrecorded / cancelled 一律不新增常驻元素。
 */

export const STATE_LABEL = {
  complete: '已完成',
  partial: '部分完成',
  review: '需复核',
  failed: '生成失败',
  cancelled: '已取消',
  unrecorded: '',
}

const VISIBLE_STATES = new Set(['partial', 'review', 'failed'])

const ACTION_LABEL = {
  retry_correction_units: '重试回退的校正块',
  retry_failed_units: '仅重试失败单元',
  review_transcript: '查看校正回退块',
  retry_job: '重新总结',
}

/** 结果页只对 review_transcript 直接可执行；其余动作等 5.3 的块级重试落地。 */
const INLINE_ACTIONS = new Set(['review_transcript'])

export function buildQualityStrip(job) {
  const state = job?.quality_state || job?.quality_status || ''
  if (!VISIBLE_STATES.has(state)) return { visible: false }

  const gaps = Array.isArray(job?.quality_gaps) ? job.quality_gaps : []
  const details = gaps.map((gap) => gap?.detail).filter(Boolean)
  const action = job?.quality_primary_action || ''
  const inline = INLINE_ACTIONS.has(action)

  return {
    visible: true,
    state,
    tone: state === 'failed' ? 'error' : 'warn',
    text: job?.quality_summary || STATE_LABEL[state] || '质量状态未知',
    details,
    action: inline ? action : '',
    actionLabel: inline
      ? (job?.quality_primary_action_label || ACTION_LABEL[action] || '查看')
      : '',
    hint: inline ? '' : (ACTION_LABEL[action] || ''),
  }
}

/** 供列表/导出复用：一条短标签（unrecorded 返回空串，不占位）。 */
export function qualityLabel(job) {
  const state = job?.quality_state || job?.quality_status || ''
  return STATE_LABEL[state] || ''
}
