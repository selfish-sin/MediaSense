/**
 * 联网检索管理页的展示纯函数（2026-10-23）
 *
 * 抽成纯函数而不是写在 .vue 里，是为了能单测：链路顺序、状态标签、预算说明
 * 都属于"用户据此判断为什么失败"的关键文案，错一个词就会误导排查方向。
 */

/** 后端 key → 展示名（顺序不在这里决定，链路由后端 API 的 `chain` 给出） */
export const PROVIDER_LABELS = {
  ollama: 'Ollama',
  tavily: 'Tavily',
  firecrawl: 'Firecrawl',
  ddgs: 'DuckDuckGo',
}

const KEY_SOURCE_LABELS = {
  db: '页面配置',
  env: '环境变量',
  config: 'config.py',
  '': '未配置',
}

export function keySourceLabel(source) {
  return KEY_SOURCE_LABELS[source || ''] || '未配置'
}

/** 后端卡片的状态徽标：停用 > 未配 Key > 参与检索（停用时不提示补 Key，避免误导） */
export function providerStateTag(provider) {
  if (!provider) return { text: '未知', type: 'info' }
  if (!provider.enabled) return { text: '已停用', type: 'info' }
  if (!provider.has_key) return { text: '未配置 Key', type: 'warning' }
  return { text: '参与检索', type: 'success' }
}

/** 当前生效链路的展示名；空链路要能一眼看出「一个后端都没配」 */
export function chainLabel(chain) {
  const keys = Array.isArray(chain) ? chain.filter(Boolean) : []
  if (!keys.length) return '当前没有可用的搜索后端'
  return keys.map((key) => PROVIDER_LABELS[key] || key).join(' → ')
}

/**
 * 参与公平切片的级数：只算 HTTP 后端。
 * DuckDuckGo 不参与切片（它走独立的兜底预留），把它算进分母会让前三级各少拿一份。
 */
export function httpLevelCount(chain) {
  if (!Array.isArray(chain)) return 0
  return chain.filter((key) => key && key !== 'ddgs').length
}

/**
 * 每级大致能分到的时间（秒）。
 * 公平切片口径：剩余预算 ÷ HTTP 级数（下限 SEARCH_MIN_SLICE=3s）。
 * 返回 null = 预算已关闭（逐级回各自默认超时，无法给出上限）。
 */
export function fairSliceSeconds(totalBudget, levelCount, minSlice = 3) {
  const budget = Number(totalBudget)
  const levels = Number(levelCount)
  if (!budget || budget <= 0 || levels <= 0) return null
  return Math.max(minSlice, budget / levels)
}

/**
 * 最坏等待秒数 = 总预算 + 兜底预留（DDGS 只在前面全失败时才跑，允许超预算）。
 * 预算关闭时没有上限（返回 null，UI 要说明「可能很久」）。
 */
export function worstCaseSeconds(totalBudget, ddgsReserve = 0) {
  const budget = Number(totalBudget)
  if (!budget || budget <= 0) return null
  return budget + (Number(ddgsReserve) || 0)
}

/** 自检结果的标题/类型（成功 / 0 条 / 失败分开说，别把"没搜到"说成"连不上"） */
export function testResultSummary(result) {
  if (!result) return { type: 'info', title: '' }
  if (result.ok) {
    return {
      type: 'success',
      title: `${PROVIDER_LABELS[result.provider] || result.provider || '检索'} 返回 ${result.sources?.length || 0} 条来源（${result.elapsed}s）`,
    }
  }
  if (result.error) return { type: 'error', title: `检索失败（${result.elapsed}s）` }
  return { type: 'warning', title: '没有返回结果' }
}
