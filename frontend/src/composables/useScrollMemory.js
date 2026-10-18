import { watch, onMounted, onBeforeUnmount, nextTick } from 'vue'

/**
 * 页面切换时记住并恢复滚动位置。
 *
 * ★ 为什么 keep-alive 不够、必须单独做这件事：
 *   keep-alive 只缓存**组件实例**（含它的 DOM 子树），**不包含滚动容器的 scrollTop**。
 *   本项目的滚动容器是 App.vue 的 `.app-main`（el-main），它本身不在 keep-alive 内；
 *   组件切走/切回时 el-main 的子节点被整体替换，浏览器会把 scrollTop 归零。
 *   所以「切走再回来还是原来那个界面」中的"滚到哪儿了"必须自己存自己放。
 *
 * 记忆 key 用 `route.path`（不含 query）：
 *   HomeView 的 `?rerun=jobId` / `?restore=` 属于"同一个页面换了任务"，
 *   若把 query 计入 key，切页回来会取不到记忆，滚动位置就被重置了。
 *
 * @param {object} deps
 * @param {import('vue').Reactive} deps.route vue-router 的 route（响应式）
 * @param {() => (HTMLElement|Window|null)} deps.getScroller 取当前真正的滚动容器
 * @param {(path: string) => string} [deps.keyOf] 自定义记忆 key，默认取 route.path
 * @param {number} [deps.settleMs] 切页后的滚动静默窗（默认 300ms），测试可调小
 */
export function useScrollMemory({ route, getScroller, keyOf = (p) => p, settleMs = 300 }) {
  /** @type {Map<string, number>} key -> scrollTop */
  const memory = new Map()
  let restoreRaf = null
  // ★ 切页后的静默窗：容器子节点被整体替换时浏览器会把 scrollTop 归零并异步派发
  //   scroll（实测在切页后 ~60ms 才到）。那时 route.path 已经是新页面，按新路径记账
  //   要么把旧页位置写到新页，要么把新页刚存/刚恢复的位置删成 0。
  let quietUntil = 0

  function top() {
    const el = getScroller()
    if (!el) return 0
    return el === window ? (window.scrollY || 0) : (el.scrollTop || 0)
  }

  /**
   * 记账。
   * @param {string} key
   * @param {number} [value] 位置，缺省读当前容器
   * @param {boolean} [clearWhenTop] 值为 0 时是否清掉记忆。只有用户真的滚回顶部才清；
   *   切页瞬间读到的 0 是布局抖动，清掉会让「切回恢复」永远从顶部开始。
   */
  function remember(key, value = top(), clearWhenTop = false) {
    if (value > 0) memory.set(key, value)
    else if (clearWhenTop) memory.delete(key)
  }

  function restore(key) {
    const el = getScroller()
    if (!el) return
    const t = memory.get(key) || 0
    if (el === window) window.scrollTo(0, t)
    else el.scrollTop = t
  }

  function onScroll() {
    if (Date.now() < quietUntil) return
    remember(keyOf(route.path), top(), true)
  }

  watch(() => route.path, async (newPath, oldPath) => {
    // DOM 还没换，此刻读到的仍是旧页面的位置 → 先存旧页，再恢复新页。
    // 注意：若浏览器已经把容器归零，这里读到 0 —— 不能当成「用户滚回顶部」清记忆。
    quietUntil = Date.now() + settleMs
    if (oldPath) remember(keyOf(oldPath))
    await nextTick()
    // nextTick 只保证 patch 完成，浏览器可能还没算完 scrollHeight；
    // 再等一帧，赋值才不会被后续布局顶回 0。
    if (restoreRaf !== null) cancelAnimationFrame(restoreRaf)
    restoreRaf = requestAnimationFrame(() => {
      restoreRaf = null
      restore(keyOf(newPath))
    })
  })

  onMounted(() => {
    // el-main 不可滚时实际滚的是 window（见 App.vue 的 scroller()），两边都挂上
    const el = getScroller()
    if (el && el !== window) el.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('scroll', onScroll, { passive: true })
  })

  onBeforeUnmount(() => {
    const el = getScroller()
    if (el && el !== window) el.removeEventListener('scroll', onScroll)
    window.removeEventListener('scroll', onScroll)
    if (restoreRaf !== null) {
      cancelAnimationFrame(restoreRaf)
      restoreRaf = null
    }
  })

  return { memory, remember, restore }
}
