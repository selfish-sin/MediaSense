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
 */
export function useScrollMemory({ route, getScroller, keyOf = (p) => p }) {
  /** @type {Map<string, number>} key -> scrollTop */
  const memory = new Map()
  let restoreRaf = null

  function top() {
    const el = getScroller()
    if (!el) return 0
    return el === window ? (window.scrollY || 0) : (el.scrollTop || 0)
  }

  function remember(key) {
    const t = top()
    // 回到顶部就删掉记忆，避免留下 0 值把下一次恢复钉死在顶部
    if (t > 0) memory.set(key, t)
    else memory.delete(key)
  }

  function restore(key) {
    const el = getScroller()
    if (!el) return
    const t = memory.get(key) || 0
    if (el === window) window.scrollTo(0, t)
    else el.scrollTop = t
  }

  function onScroll() {
    remember(keyOf(route.path))
  }

  watch(() => route.path, async (newPath, oldPath) => {
    // DOM 还没换，此刻读到的仍是旧页面的位置 → 先存旧页，再恢复新页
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
