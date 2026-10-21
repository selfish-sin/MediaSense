/**
 * 历史域导航规则。
 *
 * 历史域 = `/history`（列表）+ `/result/:jobId`（详情，侧栏高亮也把它算作历史）。
 *
 * ★ 侧栏「历史记录」永远进列表（2026-10-21 定稿）。
 *   2026-10-18 曾实现「按记忆跳回上次那篇详情」，起因是「详情 → 模型管理 → 点历史记录，
 *   回到了列表第一页」丢了位置。但实测该行为带来两个更糟的问题：
 *     ①从工作台（有任务在跑）点历史记录 → 落到一篇旧详情，而不是列表；
 *     ②详情页「返回」只会 back()，退回那个菜单页；再点历史又被送回详情 —— 死循环。
 *   而「丢位置」这个原始诉求已由 keep-alive + useScrollMemory 覆盖：列表实例被缓存，
 *   切回来就是上次的页码/关键词/滚动位置，不需要再靠「跳详情」来保留上下文。
 *   菜单 = 区块入口，语义必须可预测；要回到刚才那篇，走列表或浏览器后退。
 */

export const HISTORY_ROOT = '/history'

/** 该路径是否属于历史域（列表或结果详情） */
export function inHistoryDomain(path) {
  if (!path) return false
  return path === HISTORY_ROOT || path.startsWith('/result/')
}

/**
 * 结果详情页「返回」按钮该去哪。
 *
 * ★ 不能裸用 `router.back()`：深链/刷新进来时没有应用内上一页（`back == null`），
 *   back() 会把用户甩出应用（或原地不动）。这种情况统一回历史列表。
 *   其余情况（列表→详情、工作台批量面板→详情、详情→详情）真正的上一页就是正确去处。
 *
 * @param {object|null} historyState window.history.state
 * @returns {{type:'back'}|{type:'push', path:string}}
 */
export function resolveResultBackTarget(historyState) {
  if (!historyState || !historyState.back) return { type: 'push', path: HISTORY_ROOT }
  return { type: 'back' }
}
