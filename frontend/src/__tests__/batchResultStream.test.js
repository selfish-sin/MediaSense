/**
 * 批量面板「当前产出」流式正文（2026-11-01）。
 *
 * 用户反馈：批量跑起来后**看不到中途生成的过程**，只能等子任务结束后点进历史详情页
 * 看成品。根因有两层：HomeView.onAiToken 只认 currentJobId（批量子任务不匹配），
 * 面板本身也只有进度条 + 日志，没有正文区。这里钉死面板自己的订阅行为。
 */
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const socketMocks = vi.hoisted(() => ({ token: null, log: null, progress: null, thinking: null }))

vi.mock('../utils/socket', () => ({
  onAiToken: (cb) => {
    socketMocks.token = cb
    return () => { socketMocks.token = null }
  },
  onAiThinking: (cb) => {
    socketMocks.thinking = cb
    return () => { socketMocks.thinking = null }
  },
  onLog: (cb) => {
    socketMocks.log = cb
    return () => { socketMocks.log = null }
  },
  onProgress: (cb) => {
    socketMocks.progress = cb
    return () => { socketMocks.progress = null }
  },
}))

import BatchResultPanel from '../components/BatchResultPanel.vue'

// jsdom 没有实现 scrollIntoView；面板在切任务时会调用它（列表行滚进可视区），
// 不补这个桩会以 unhandled rejection 形式污染整轮测试结果。
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {}
}

function batchResult(overrides = {}) {
  return {
    batch_id: 'b1',
    summary: {
      batch_id: 'b1',
      total: 2,
      completed: 0,
      failed: 0,
      cancelled: 0,
      running: 1,
      jobs: [
        { id: 'j1', status: 'summarizing', title: '第一个' },
        { id: 'j2', status: 'pending', title: '第二个' },
      ],
    },
    ...overrides,
  }
}

function mountPanel(props = {}) {
  return mount(BatchResultPanel, { props: { batchResult: batchResult(), ...props } })
}

describe('BatchResultPanel 当前产出', () => {
  beforeEach(() => {
    socketMocks.token = null
    socketMocks.thinking = null
    socketMocks.log = null
    socketMocks.progress = null
  })

  it('当前跟踪的子任务流式 token 实时追加到「当前产出」', async () => {
    const wrapper = mountPanel()
    await nextTick()

    socketMocks.token({ job_id: 'j1', token: '开头一段', done: false })
    await nextTick()
    expect(wrapper.find('.batch-stream-text').text()).toBe('开头一段')

    socketMocks.token({ job_id: 'j1', token: '，接着写', done: false })
    await nextTick()
    expect(wrapper.find('.batch-stream-text').text()).toBe('开头一段，接着写')
    expect(wrapper.find('.batch-stream').text()).toContain('当前产出')
  })

  it('★ done=True 那次带的是完整正文，必须替换而不是追加', async () => {
    const wrapper = mountPanel()
    await nextTick()

    socketMocks.token({ job_id: 'j1', token: '增量', done: false })
    await nextTick()
    socketMocks.token({ job_id: 'j1', token: '完整成品正文', done: true })
    await nextTick()

    expect(wrapper.find('.batch-stream-text').text()).toBe('完整成品正文')
  })

  it('批次外的任务（如工作台单任务）不串台', async () => {
    const wrapper = mountPanel()
    await nextTick()

    socketMocks.token({ job_id: 'other-job', token: '别的任务的输出', done: false })
    await nextTick()

    expect(wrapper.find('.batch-stream').exists()).toBe(false)
  })

  it('切换到下一个子任务时清空正文（不与上一个任务混在一起）', async () => {
    const wrapper = mountPanel()
    await nextTick()

    socketMocks.token({ job_id: 'j1', token: '第一个任务的正文', done: false })
    await nextTick()
    expect(wrapper.find('.batch-stream-text').text()).toBe('第一个任务的正文')

    // j1 完成、j2 开始跑 → 当前跟踪切到 j2，正文必须清空
    const next = batchResult()
    next.summary.jobs[0].status = 'completed'
    next.summary.jobs[1].status = 'summarizing'
    next.summary.completed = 1
    await wrapper.setProps({ batchResult: next })
    await nextTick()

    expect(wrapper.find('.batch-stream').exists()).toBe(false)
  })

  it('没有 token 时不占用版面（不渲染空块）', async () => {
    const wrapper = mountPanel()
    await nextTick()
    expect(wrapper.find('.batch-stream').exists()).toBe(false)
  })

  it('★ 思考型模型先只吐 reasoning：也要有东西可看，并标明是思考过程', async () => {
    // 真机实测（2026-11-01，minimax）：先吐几分钟 reasoning_content，ai_token 一条都没有。
    // 只订阅正文时面板看起来"卡住不动"，仍然看不到过程。
    const wrapper = mountPanel()
    await nextTick()

    socketMocks.thinking({ job_id: 'j1', token: '先想一下这个问题…', done: false })
    await nextTick()

    expect(wrapper.find('.batch-stream').text()).toContain('AI 思考中')
    expect(wrapper.find('.batch-stream').text()).toContain('思考过程，正文随后出现')
    expect(wrapper.find('.batch-stream-text').classes()).toContain('thinking')
    expect(wrapper.find('.batch-stream-text').text()).toBe('先想一下这个问题…')
  })

  it('正文一旦出现就顶掉思考过程（标签切回「当前产出」）', async () => {
    const wrapper = mountPanel()
    await nextTick()

    socketMocks.thinking({ job_id: 'j1', token: '思考…', done: false })
    await nextTick()
    socketMocks.token({ job_id: 'j1', token: '正式正文', done: false })
    await nextTick()

    expect(wrapper.find('.batch-stream').text()).toContain('当前产出')
    expect(wrapper.find('.batch-stream-text').text()).toBe('正式正文')
    expect(wrapper.find('.batch-stream-text').classes()).not.toContain('thinking')
  })
})
