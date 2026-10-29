/**
 * 批量导出选项的单点定义与纯函数（2026-10-29）。
 *
 * 原因：导出弹窗里有「内容勾选 → 请求体、体积告警、按钮可用性」三处判断，
 * 散在组件里既不好测也容易漂移；这里只放数据与纯函数，组件负责渲染。
 * 命名预览由后端 `POST /export/batch/preview` 的 `samples` 提供，
 * **前端不复制命名规则**（否则预览与实际 ZIP 迟早对不上）。
 */

export const EXPORT_CONTENT_OPTIONS = [
  { key: 'result', label: 'AI 总结', desc: '当前版本的总结正文' },
  { key: 'meta', label: '任务信息', desc: '标题 / 平台 / 链接 / 模型 / 时间' },
  { key: 'transcript', label: '转录文本', desc: '校正后的完整文本' },
  { key: 'clean', label: '纯净文本', desc: '去除时间戳与说话人' },
  { key: 'raw', label: '校正前原文', desc: '仅做过校对的任务有' },
  { key: 'subtitle', label: '字幕文件', desc: '.srt 字幕' },
  { key: 'audio', label: '纯音频', desc: '体积较大' },
  { key: 'video', label: '视频原件', desc: '体积最大，需二次确认' },
]

export const EXPORT_FORMAT_OPTIONS = [
  { value: 'md', label: 'Markdown' },
  { value: 'docx', label: 'Word' },
  { value: 'pdf', label: 'PDF' },
  { value: 'html', label: 'HTML' },
  { value: 'txt', label: '纯文本' },
]

export const DEFAULT_EXPORT_CONTENTS = ['result']
export const DEFAULT_EXPORT_FORMAT = 'md'

/** 组请求体：只传后端认识的字段，confirm_large 只在超限时才有意义 */
export function buildBatchExportPayload({ jobIds = [], contents, format, confirmLarge = false }) {
  return {
    job_ids: [...jobIds],
    contents: [...(contents || [])],
    format: format || DEFAULT_EXPORT_FORMAT,
    confirm_large: !!confirmLarge,
  }
}

/** 媒体总量是否超过后端上限（只用 media_bytes：结果正文再大也不该触发素材警报） */
export function isMediaOverLimit(preview) {
  if (!preview) return false
  const media = Number(preview.media_bytes) || 0
  const limit = Number(preview.limit_bytes) || 0
  return limit > 0 && media > limit
}

/** 「已选 N 项 · 预计 X · 跳过 M 项」 */
export function exportPreviewText(preview) {
  if (!preview) return '正在估算导出体积…'
  const parts = [
    `已选 ${preview.job_count ?? 0} 项`,
    `预计 ${preview.total_size_desc || '0 B'}`,
  ]
  if (preview.exportable_count != null && preview.exportable_count !== preview.job_count) {
    parts.push(`可导出 ${preview.exportable_count} 项`)
  }
  if (preview.skipped?.length) {
    parts.push(`跳过 ${preview.skipped.length} 项`)
  }
  return parts.join(' · ')
}

/** 某类内容在选中任务里的可用数量（用于复选框后缀提示） */
export function contentCount(preview, key) {
  return Number(preview?.counts?.[key]) || 0
}

/**
 * 导出按钮能否点：
 * - 至少选一项内容
 * - 预估完成且至少有一个可导任务
 * - 超媒体上限时必须先勾「仍然导出」
 */
export function canSubmitExport({ preview, contents, submitting = false, confirmedLarge = false }) {
  if (submitting) return false
  if (!contents || contents.length === 0) return false
  if (!preview) return false
  if ((preview.exportable_count ?? 0) <= 0) return false
  if (isMediaOverLimit(preview) && !confirmedLarge) return false
  return true
}

/** 跳过原因摘要（最多 3 条，避免弹窗被长列表撑爆） */
export function skippedSummary(preview) {
  const skipped = preview?.skipped || []
  if (!skipped.length) return ''
  const names = skipped.slice(0, 3).map((item) => item.title || item.job_id || '未命名')
  const suffix = skipped.length > 3 ? ` 等 ${skipped.length} 项` : ''
  return `${names.join('、')}${suffix}`
}
