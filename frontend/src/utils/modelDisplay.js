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
 * 「名称」是不是自动派生值（= 当前/切换前的模型ID，或为空）。
 *
 * 用于「换模型时要不要同步名称」：模型管理里编辑模型、用「获取模型列表 → 选用」
 * 换了模型ID 后，名称栏原来会一直留着上一个模型的名字（各处都是
 * `if (!form.name) form.name = ...`，有值就永不更新），用户每次都得手动删掉重打。
 *
 * 判定规则：名称**为空**或**仍等于切换前的模型ID** → 视为自动派生，跟着新模型走；
 * 否则说明用户手工起过名字（如「通义千问-Plus」对 `qwen-plus`），保留不动。
 */
export function isAutoDerivedName(currentName, prevModelId) {
  const cur = String(currentName || '').trim()
  if (!cur) return true
  const prev = String(prevModelId || '').trim()
  return !!prev && cur === prev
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