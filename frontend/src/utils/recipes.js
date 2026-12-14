/**
 * 维度配方工具（SplitPromptPanel 与 DimensionSelector 共用）
 */

// 维度列表（顺序即 UI 展示顺序，与后端 prompt_builder.DIMENSION_ORDER 一一对应，改动必须两边同步）
// 顺序逻辑（2026-12-14）：人设与认知 → 内容类型 → 分析立场 → 深度与篇幅 → 输出形态 → 纠错纪律
// 2026-10-11：删「输出语言」；「认知规则」→「分析立场」、「输出格式」→「输出形态」。
// 2026-10-17：删「语气」。
// 2026-12-14：mode 正文并入 role、word_count 正文并入 depth，8 → 6 维。
// 注意：这里只决定展示顺序与名称，历史任务残留的 mode/word_count 键由后端静默忽略。
// matchRecipeKey 只比较配方定义过的维度——配方未定义的维度不影响高亮。
export const DIMENSION_KEYS = ['role', 'content_type', 'rules', 'depth', 'output', 'speech_fix']

/**
 * 返回与给定维度选择完全一致的预设配方 key；无匹配返回 ''
 * @param {Array} recipes 预设配方列表
 * @param {Record<string, string>} dims 维度选择 { dimKey: moduleKey }
 */
export function matchRecipeKey(recipes, dims) {
  if (!dims || !recipes?.length) return ''
  const match = recipes.find((r) =>
    r.dimensions && DIMENSION_KEYS
      .filter((k) => r.dimensions[k] !== undefined)
      .every((k) => (r.dimensions[k] || '') === (dims[k] || '')),
  )
  return match ? match.key : ''
}
