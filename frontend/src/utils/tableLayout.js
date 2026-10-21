/**
 * 表格列布局档位：按「表格容器实际宽度」判定，**不是** window.innerWidth。
 *
 * 为什么不用窗口宽度：侧栏（200px）+ `.page-container` 内边距 + 卡片内边距会吃掉
 * 200~300px，「窗口看着还行、表格容器已经很窄」是常态。Element Plus 在列宽总和
 * 超过容器时不会横向滚动，而是让 `fixed` 操作列 sticky 覆盖相邻列，表现为文字叠字
 * （历史页/模型页都踩过）。
 *
 * 三档语义：
 * - full    全列（含次要列）
 * - compact 隐藏次要列，仅留关键列
 * - narrow  次要信息并入主列第二行、操作列不再吸边（列宽总和最小，基本不需要横向滚动）
 */
// 断点 = 该档位「列宽总和」，低于它 Element Plus 就会按 fixed 布局强行压缩列宽
// （文字折行/省略/被裁，观感就是「挤到一起」）。改列 min-width 时必须同步改这里。
// 历史页 full 档（无失败列时）：40+240+80+84+120+165+176 = 905
// compact 档（含失败列时）：40+220+84+180+176 = 700
export const HISTORY_COLUMN_BREAKPOINTS = { full: 910, compact: 700 }
export const MODELS_COLUMN_BREAKPOINTS = { full: 780, compact: 590 }

/**
 * @param {number} width 表格容器宽度（px）
 * @param {{full: number, compact: number}} breakpoints
 * @returns {'full'|'compact'|'narrow'}
 */
export function resolveTableLayout(width, breakpoints) {
  const w = Number(width)
  // 宽度未知（首帧、环境不支持 ResizeObserver）时按 compact 处理：宁可少显示次要列，也不叠字
  if (!Number.isFinite(w) || w <= 0) return 'compact'
  if (w >= breakpoints.full) return 'full'
  if (w >= breakpoints.compact) return 'compact'
  return 'narrow'
}
