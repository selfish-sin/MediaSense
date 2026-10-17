/**
 * Markdown 渲染节流与缓存
 *
 * 流式输出场景（AI token 高频追加）下直接在模板里调 renderMarkdown 会让
 * 每个新 token 触发一次 O(n) 全量重渲染；这里统一收口成两种模式：
 *  - useRafMarkdown：单文本，rAF 每帧最多渲染一次（工作台结果区）
 *  - useMarkdownListCache：消息列表，逐条缓存 + 变化条目按帧节流（追问聊天）
 */
import { ref, reactive, watch, onUnmounted } from 'vue'
import { renderMarkdown } from '../utils/markdown'

/**
 * 单文本 rAF 节流渲染
 * @param {() => string} source 文本来源（getter 或 ref 的 .value 访问器）
 * @param {{ shouldUseMath?: () => boolean }} [options]
 *   shouldUseMath=false 时按纯文本保留 $…$（流式 token 中途 `$` 未闭合，
 *   逐帧 KaTeX 全量重排既卡又闪错误）；状态翻转必须触发一次重渲染——
 *   总结结束时最后一帧文本可能没变，不监听它就永远停在字面公式。
 * @returns {{ html: import('vue').Ref<string> }}
 */
export function useRafMarkdown(source, options = {}) {
  const shouldUseMath = options.shouldUseMath || (() => true)
  const html = ref('')
  let rafId = null

  function schedule() {
    if (rafId !== null) return // 已有等待中的渲染
    rafId = requestAnimationFrame(() => {
      rafId = null
      html.value = renderMarkdown(source() || '', { math: shouldUseMath() })
    })
  }

  watch(source, schedule, { immediate: true })
  watch(shouldUseMath, schedule)
  onUnmounted(() => {
    if (rafId !== null) {
      cancelAnimationFrame(rafId)
      rafId = null
    }
  })

  return { html }
}

/**
 * 消息列表渲染缓存：内容未变的条目直接命中，变化条目按帧合并重渲染
 * @param {() => Array} items 列表来源（getter）
 * @param {(item: any) => string} getText 取条目文本
 * @param {{ shouldUseMath?: (item: any) => boolean }} [options]
 *   逐条判定是否启用公式渲染（流式中的那条消息先按纯文本走）
 * @returns {{ htmlOf: (item: any) => string }} 模板里 v-html="htmlOf(msg)"
 */
export function useMarkdownListCache(items, getText, options = {}) {
  const shouldUseMath = options.shouldUseMath || (() => true)
  // item 对象引用 -> { text, math, html }；reactive 化让模板读取被依赖追踪
  const cache = reactive(new Map())
  let rafId = null

  function renderPass() {
    rafId = null
    const live = new Set(items() || [])
    for (const [item, entry] of cache) {
      if (!live.has(item)) {
        cache.delete(item)
        continue
      }
      const text = getText(item) || ''
      const math = shouldUseMath(item)
      if (entry.text !== text || entry.math !== math) {
        entry.text = text
        entry.math = math
        entry.html = renderMarkdown(text, { math })
      }
    }
  }

  function schedule() {
    if (rafId !== null) return
    rafId = requestAnimationFrame(renderPass)
  }

  function htmlOf(item) {
    const text = getText(item) || ''
    const math = shouldUseMath(item)
    const hit = cache.get(item)
    if (!hit) {
      // 首次出现：同步渲染，避免新消息闪一帧空白
      cache.set(item, { text, math, html: renderMarkdown(text, { math }) })
      return cache.get(item).html
    }
    if (hit.text !== text || hit.math !== math) schedule() // 流式更新：帧内节流
    return hit.html
  }

  watch(items, schedule)
  // 流式结束只翻 streaming 标志、文本不再变化时，也必须重渲染一次（否则公式不出）
  watch(() => (items() || []).map((item) => (shouldUseMath(item) ? 1 : 0)).join(''), schedule)
  onUnmounted(() => {
    if (rafId !== null) {
      cancelAnimationFrame(rafId)
      rafId = null
    }
  })

  return { htmlOf }
}
