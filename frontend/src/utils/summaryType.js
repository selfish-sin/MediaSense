/**
 * 总结类型（summary_type）显示名
 *
 * 后端 jobs.summary_type 是历史遗留的「等效类型」键（由 prompt_builder.
 * dimensions_to_legacy_summary_type 推导），只用于兼容与日志。直接显示裸 key
 * 会让结果页出现 "summary / chapter" 这类英文，和维度选择器里的中文名对不上。
 *
 * 映射值与 backend/config.py 的 SUMMARY_TYPES.name 保持一致（那是遗留字段的
 * 权威来源）；未知 key 原样返回——宁可露出 key，也不要把信息吞成「未知」。
 */
const SUMMARY_TYPE_LABELS = Object.freeze({
  summary: '综合总结',
  chapter: '章节总结',
  core: '核心要点',
  notes: '学习笔记',
  mindmap: '思维导图',
  qa: '问答整理',
  timeline: '时间线梳理',
  debate: '观点碰撞',
  critique: '批判分析',
  ramble: '话题漫谈',
  tutorial: '步骤提炼',
  news: '资讯整理',
  quick: '快速判断',
  custom: '自定义',
  modular: '模块化',
  deep_research: '深度研究',
})

export function summaryTypeLabel(type) {
  if (!type) return '-'
  return SUMMARY_TYPE_LABELS[type] || type
}
