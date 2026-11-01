/**
 * 任务产物文件（「下载素材」）单点实现。
 *
 * 背景（2026-11-01）：这套 key→中文名映射原先只写在 `HomeResultPanel` 里，
 * 于是工作台有「下载素材」而下拉、历史详情页 `ResultView` **一个下载入口都没有**
 * （用户只能靠导出 Word/PDF/HTML/TXT 拿到总结正文，字幕/转录/音频彻底拿不到）。
 * 现在两侧共用这一份，避免第三处再抄一遍。
 *
 * 后端契约：`GET /api/download/file?path=&job_id=&label=`（job_id+label 同时给
 * 才会用「视频名_素材类型.ext」这种可读下载名）。
 */

/** 产物键 → 界面显示名（未登记的键原样显示 key，历史遗留产物也不隐藏） */
export const FILE_LABELS = {
  result_md: 'AI总结',
  srt: '字幕文件',
  txt: '转录文本',
  txt_clean: '纯净文本',
  txt_raw: '校正前原文',
  audio: '纯音频',
  video: '视频文件',
  translated_srt: '翻译字幕',
  translation: '翻译文本',
}

/**
 * 高级选项「输出素材」勾选键 → 归属的产物键。
 * txt 组覆盖其衍生文件（纯净版 / 校正前备份）。
 */
export const FILE_GROUP_KEYS = {
  result_md: ['result_md'],
  srt: ['srt'],
  txt: ['txt', 'txt_clean', 'txt_raw'],
  audio: ['audio'],
  video: ['video'],
}

/**
 * `job.files`（`{key: 绝对路径}`）→ 可渲染的行对象数组。
 * 空值/非字符串路径一律跳过（历史任务里存在 `null` 占位）。
 */
export function buildJobFiles(files) {
  if (!files || typeof files !== 'object') return []
  const out = []
  for (const [key, path] of Object.entries(files)) {
    if (!path || typeof path !== 'string') continue
    const ext = path.split('.').pop()?.toUpperCase() || '?'
    out.push({ key, path, label: FILE_LABELS[key] || key, ext })
  }
  return out
}

/**
 * 按「输出素材」勾选过滤。
 *
 * ★ `outputOptions` 传 null/undefined 时**不过滤**——详情页要看到该任务当时真实产出的
 *   全部素材（历史任务与当前工作台的勾选无关，过滤会让人以为文件丢了）。
 * ★ 未登记键（历史遗留）始终展示，不静默隐藏。
 */
export function filterJobFiles(list, outputOptions) {
  if (!Array.isArray(list)) return []
  if (!Array.isArray(outputOptions)) return list
  const keyToGroup = new Map(
    Object.entries(FILE_GROUP_KEYS).flatMap(([group, keys]) => keys.map((k) => [k, group])),
  )
  return list.filter((f) => {
    const group = keyToGroup.get(f.key)
    return group ? outputOptions.includes(group) : true
  })
}

/**
 * 拼下载 URL（纯函数，便于单测）。缺 path 返回空串，调用方直接跳过。
 * 带 job_id + label 时后端会给出「视频名_素材类型.ext」这种可读文件名。
 */
export function jobFileDownloadUrl(file, jobId) {
  if (!file?.path) return ''
  const params = new URLSearchParams({ path: file.path })
  if (jobId) params.set('job_id', jobId)
  if (file.label) params.set('label', file.label)
  return `/api/download/file?${params.toString()}`
}

/**
 * 统一「下载」下拉里的文档导出项（2026-11-01 二版）。
 *
 * 用户反馈「下载素材」和 Word/PDF/HTML/TXT 分成两处按钮、不好找，现合并为一个下拉。
 * 这里只放**排版文档导出**（走 `/api/export/*`，含文档信息块/目录），
 * 任务真实产物（字幕/转录/音视频）由 `buildJobFiles` 出，两组语义不要混。
 */
export const EXPORT_FORMATS = [
  { format: 'docx', label: '导出 Word (.docx)' },
  { format: 'pdf', label: '导出 PDF' },
  { format: 'html', label: '导出 HTML' },
  { format: 'txt', label: '导出 TXT' },
]
