import { flushPromises, mount } from '@vue/test-utils'
import { KeepAlive, defineComponent, h, nextTick, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiMocks = vi.hoisted(() => ({ logs: vi.fn() }))
const socketMocks = vi.hoisted(() => ({ handler: null }))
const clipboardMocks = vi.hoisted(() => ({ copyText: vi.fn() }))

vi.mock('../utils/api', () => ({ jobsApi: apiMocks }))
vi.mock('../utils/socket', () => ({
  onLog: (cb) => {
    socketMocks.handler = cb
    return () => { socketMocks.handler = null }
  },
}))
vi.mock('../utils/clipboard', () => ({ copyText: clipboardMocks.copyText }))

import JobLogPanel from '../components/JobLogPanel.vue'

function page(lines, hasMore = false, total = lines.length) {
  return { lines, total, has_more: hasMore, keep_limit: 1000 }
}

function line(id, msg, time = '2026-10-29 08:12:33', run = 1) {
  return { id, run, time, msg }
}

function mountPanel(props = {}) {
  return mount(JobLogPanel, {
    props: { jobId: 'j1', status: 'completed', ...props },
  })
}

/** v-show 的展开态：读 inline style（jsdom 的 getComputedStyle 会缓存旧值，不可靠） */
function bodyExpanded(wrapper) {
  const style = wrapper.find('.job-log-body').attributes('style') || ''
  return !style.includes('display: none')
}

/** 折叠头改成「收起/展开」文字按钮（与工作台两张日志卡一致），不再整行可点 */
function toggleButton(wrapper) {
  return wrapper.findAll('button').find((btn) => ['收起', '展开'].includes(btn.text()))
}

describe('JobLogPanel（历史详情页处理日志）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    socketMocks.handler = null
    apiMocks.logs.mockResolvedValue(page([]))
  })

  it('按 jobId 拉最近 200 条，并把 UTC 时间转成本地时间', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, '开始处理任务 j1')]))
    const wrapper = mountPanel()
    await flushPromises()

    expect(apiMocks.logs).toHaveBeenCalledWith('j1', { limit: 200 })
    // UTC 08:12:33 + 东八区 = 16:12:33（vitest 固定 TZ=Asia/Shanghai）
    expect(wrapper.text()).toContain('16:12:33')
    expect(wrapper.text()).toContain('开始处理任务 j1')
  })

  it('已完成默认收起，失败默认展开', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, 'x')]))

    const done = mountPanel({ status: 'completed' })
    await flushPromises()
    expect(done.find('.job-log-body').isVisible()).toBe(false)

    const failed = mountPanel({ status: 'failed' })
    await flushPromises()
    expect(failed.find('.job-log-body').isVisible()).toBe(true)
  })

  it('没有日志（老任务）不渲染空卡片', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    expect(wrapper.find('.job-log-card').exists()).toBe(false)
  })

  it('加载更早：用当前首行 id 作 before_id，旧日志插到前面', async () => {
    apiMocks.logs.mockResolvedValueOnce(page([line(3, 'c'), line(4, 'd')], true, 4))
    const wrapper = mountPanel({ status: 'failed' })
    await flushPromises()

    apiMocks.logs.mockResolvedValueOnce(page([line(1, 'a'), line(2, 'b')], false, 4))
    const moreBtn = wrapper.findAll('button').find((btn) => btn.text().includes('加载更早'))
    expect(moreBtn).toBeTruthy()
    await moreBtn.trigger('click')
    await flushPromises()

    expect(apiMocks.logs).toHaveBeenLastCalledWith('j1', { limit: 200, before_id: 3 })
    expect(wrapper.findAll('.job-log-line .log-msg').map((node) => node.text()))
      .toEqual(['a', 'b', 'c', 'd'])
    // 没有更早的了 → 按钮消失
    expect(wrapper.findAll('button').some((btn) => btn.text().includes('加载更早'))).toBe(false)
  })

  it('运行中只追加本任务的实时日志，别人的忽略', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, '旧日志')]))
    const wrapper = mountPanel({ status: 'transcribing' })
    await flushPromises()

    socketMocks.handler({ job_id: 'other', msg: '别人的日志' })
    await flushPromises()
    expect(wrapper.text()).not.toContain('别人的日志')

    socketMocks.handler({ job_id: 'j1', msg: '⬇️ 下载进行中' })
    await flushPromises()
    expect(wrapper.text()).toContain('⬇️ 下载进行中')
  })

  it('终态任务不再追加实时日志', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, '已完成')]))
    const wrapper = mountPanel({ status: 'completed' })
    await flushPromises()

    socketMocks.handler({ job_id: 'j1', msg: '迟到的日志' })
    await flushPromises()
    expect(wrapper.text()).not.toContain('迟到的日志')
  })

  it('状态转终态后以服务端为准补拉一次', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, 'x')]))
    const wrapper = mountPanel({ status: 'transcribing' })
    await flushPromises()
    expect(apiMocks.logs).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ status: 'completed' })
    await flushPromises()
    expect(apiMocks.logs).toHaveBeenCalledTimes(2)
  })

  it('复制全部：按「[时间] 正文」拼行', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, '第一行'), line(2, '第二行')]))
    const wrapper = mountPanel({ status: 'failed' })
    await flushPromises()

    const copyBtn = wrapper.findAll('button').find((btn) => btn.text().includes('复制全部'))
    await copyBtn.trigger('click')
    expect(clipboardMocks.copyText).toHaveBeenCalledTimes(1)
    const text = clipboardMocks.copyText.mock.calls[0][0]
    expect(text).toContain('[16:12:33] 第一行')
    expect(text).toContain('第二行')
  })

  it('status 异步到位才变成失败：仍然默认展开（详情页先有 job 才有 status）', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, 'x')]))
    const wrapper = mountPanel({ status: '' })
    await flushPromises()
    expect(bodyExpanded(wrapper)).toBe(false)

    // 真实页面顺序：挂载时 job 还没加载完 → status=''，随后 GET /jobs/{id} 回来才是 failed
    await wrapper.setProps({ status: 'failed' })
    await flushPromises()
    expect(bodyExpanded(wrapper)).toBe(true)
  })

  it('用户手动收起后，状态再来变化不自动替他展开', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, 'x')]))
    const wrapper = mountPanel({ status: 'failed' })
    await flushPromises()
    expect(bodyExpanded(wrapper)).toBe(true)

    await toggleButton(wrapper).trigger('click')
    expect(bodyExpanded(wrapper)).toBe(false)

    await wrapper.setProps({ status: 'transcribing' })
    await flushPromises()
    expect(bodyExpanded(wrapper)).toBe(false)
  })

  it('keep-alive 切走解绑监听、切回重订阅并补拉（缓存视图不触发 onUnmounted）', async () => {
    apiMocks.logs.mockResolvedValue(page([line(1, '已有一行')]))
    const show = ref(true)
    const Host = defineComponent({
      setup() {
        return () => h(KeepAlive, null, {
          default: () => (show.value
            ? h(JobLogPanel, { jobId: 'j1', status: 'transcribing' })
            : h('div', 'other-view')),
        })
      },
    })

    const wrapper = mount(Host)
    await flushPromises()
    expect(socketMocks.handler).not.toBeNull()
    expect(apiMocks.logs).toHaveBeenCalledTimes(1)

    show.value = false
    await nextTick()
    // 失活：不再收日志（否则切到别的页面还在后台吃事件）
    expect(socketMocks.handler).toBeNull()

    show.value = true
    await nextTick()
    await flushPromises()
    // 切回：重新订阅 + 运行中的任务补拉一次（失活期间漏掉的实时行不会自己回来）
    expect(socketMocks.handler).not.toBeNull()
    expect(apiMocks.logs).toHaveBeenCalledTimes(2)
  })
})
