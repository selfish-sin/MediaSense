/**
 * 模型显示名：有引擎时显示「引擎-名称」（如 阿里云-qwen-plus），无引擎直接显示名称
 * 所有展示模型名的地方统一走这里，保证「引擎-模型」命名一致
 */
export function modelDisplayName(m) {
  if (!m) return ''
  const engine = (m.engine || '').trim()
  return engine ? `${engine}-${m.name}` : (m.name || '')
}

/**
 * 模型 key → 显示名（「引擎-名称」）。
 *
 * 列表里查不到（模型已删除）时退回 key 本身：历史任务引用的模型可能早被删了，
 * 显示空白会让「这份结果是哪个模型生成的」彻底丢失。
 */
export function modelKeyLabel(models, key) {
  if (!key) return ''
  const m = (models || []).find((x) => x.key === key)
  return m ? modelDisplayName(m) : key
}

/**
 * 这份结果真正由哪个模型产出。
 *
 * 兜底环换过模型时，`jobs.model` 在早期数据里记的是「首选」（请求的那个），
 * 真正生成正文的是调用链里最后一个成功的模型。新数据已在落库时写入实际模型，
 * 这里再按链推导一次，保证历史任务也能显示对。
 */
export function effectiveModelKey(chain, requested) {
  if (Array.isArray(chain)) {
    for (let i = chain.length - 1; i >= 0; i--) {
      if (chain[i]?.ok && chain[i].model) return chain[i].model
    }
  }
  return requested || ''
}