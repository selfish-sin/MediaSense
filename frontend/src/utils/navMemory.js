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

/** 侧栏「历史记录」跳到详情页时写进 history.state 的标记键 */
export const HISTORY_MENU_JUMP_KEY = 'fromHistoryMenu'

/** 记忆跳转要带的路由 state（只标记来源，不改路由本身） */
export function historyMenuJumpState() {
  return { [HISTORY_MENU_JUMP_KEY]: true }
}

export function isHistoryMenuJump(historyState) {
  return Boolean(historyState && historyState[HISTORY_MENU_JUMP_KEY])
}

/**
 * 结果详情页「返回」按钮该去哪。
 *
 * ★ 不能用裸 `router.back()`：
 *   1) 从侧栏「历史记录」按记忆跳进详情时，上一页是**别的菜单**（工作台/模型/模板/存储），
 *      back() 会退回那个菜单；用户再点「历史记录」又被送回本页 —— 菜单页 ⇄ 详情页
 *      死循环，永远到不了列表（2026-10-21 用户报告）。
 *   2) 深链/刷新进来时没有应用内上一页（`back == null`），back() 会把用户甩出应用。
 *
 * @param {object|null} historyState window.history.state
 * @returns {{type:'back'}|{type:'push', path:string}}
 */
export function resolveResultBackTarget(historyState) {
  if (isHistoryMenuJump(historyState)) return { type: 'push', path: HISTORY_ROOT }
  if (!historyState || !historyState.back) return { type: 'push', path: HISTORY_ROOT }
  return { type: 'back' }
}
