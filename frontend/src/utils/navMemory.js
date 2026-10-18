/**
 * 侧栏「历史记录」菜单的记忆规则。
 *
 * 历史域 = `/history`（列表）+ `/result/:jobId`（详情，侧栏高亮也把它算作历史）。
 * 需求：在历史详情页切去模型管理再点「历史记录」，回到刚才那篇详情，而不是列表第一页。
 * 但人已经在历史域里时点「历史」，仍必须回列表 —— 否则没有入口离开详情页。
 */

export const HISTORY_ROOT = '/history'

/** 该路径是否属于历史域（列表或结果详情） */
export function inHistoryDomain(path) {
  if (!path) return false
  return path === HISTORY_ROOT || path.startsWith('/result/')
}

/**
 * 点侧栏「历史记录」时应导航到哪。
 *
 * @param {string} currentPath 当前路由 path（不含 query）
 * @param {string} lastHistoryPath 上次离开历史域时停留的完整路径（可能带 query）
 * @returns {string}
 */
export function resolveHistoryMenuTarget(currentPath, lastHistoryPath) {
  if (inHistoryDomain(currentPath)) return HISTORY_ROOT
  if (lastHistoryPath && inHistoryDomain(lastHistoryPath.split('?')[0])) return lastHistoryPath
  return HISTORY_ROOT
}
