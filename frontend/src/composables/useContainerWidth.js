import { onMounted, onUnmounted, onActivated, onDeactivated, ref } from 'vue'

/**
 * 跟踪某个元素的实际内容宽度（ResizeObserver）。
 *
 * 表格响应式列布局用它拿「容器真实宽度」——窗口宽度减侧栏、减内边距这种口算容易过时。
 * 元素不存在（v-if 未渲染）或环境没有 ResizeObserver（如 jsdom）时保留 fallback，
 * 不做假响应式。
 *
 * ★ 观测必须跟 keep-alive 的生命周期走：所在视图（HistoryView / ModelsView）被
 *   App.vue 的 keep-alive 缓存，切走只触发 onDeactivated、不触发 onUnmounted。
 *   只在 onUnmounted 断开的话，observer 会一直观察着已移出文档的元素。
 *   onActivated 时要重新 measure 一次：回到页面时容器宽度可能已变（侧栏折叠/窗口缩放）。
 *
 * @param {import('vue').Ref<HTMLElement|null>} targetRef 目标元素 ref
 * @param {number} fallback 观测到之前的兜底宽度
 */
export function useContainerWidth(targetRef, fallback = 0) {
  const width = ref(fallback)
  let observer = null

  function measure() {
    const el = targetRef.value
    if (el && el.clientWidth > 0) width.value = el.clientWidth
  }

  function connect() {
    if (observer) return
    const el = targetRef.value
    if (!el || typeof ResizeObserver === 'undefined') return
    observer = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect?.width
      // 被 v-show 隐藏时宽度为 0，保留上一次有效值，避免布局来回翻档
      if (typeof w === 'number' && w > 0) width.value = w
    })
    observer.observe(el)
  }

  function disconnect() {
    observer?.disconnect()
    observer = null
  }

  onMounted(() => {
    measure()
    connect()
  })

  onActivated(() => {
    measure()
    connect()
  })
  onDeactivated(disconnect)
  onUnmounted(disconnect)

  return width
}
