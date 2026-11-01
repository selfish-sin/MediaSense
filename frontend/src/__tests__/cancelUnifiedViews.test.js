/**
 * 详情页 / 历史页的取消也走 useJobCancel（U2 补齐，2026-11-02）
 *
 * 真机故障模拟发现的缺口：详情页自己写了一套 confirm→POST→改状态，
 * **没有 loading、不去重**；历史页行内「取消」同样没有在飞保护。
 * 验收：请求在飞期间按钮显示「正在取消…」且重复点击只发一次；失败保留原状态。
 */
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ResultView from '../views/ResultView.vue'
import HistoryView from '../views/HistoryView.vue'

const apiMocks = vi.hoisted(() => ({
  get: vi.fn(),
  getSummaryHistory: vi.fn(),
  getSummaryVersion: vi.fn(),
  summarize: vi.fn(),
  generateMindmap: vi.fn(),
  retry: vi.fn(),
  cancel: vi.fn(),
  logs: vi.fn().mockResolvedValue({ lines: [], total: 0, has_more: false, keep_limit: 1000 }),
  list: vi.fn(),
  batchDelete: vi.fn(),
  batchCancel: vi.fn(),
  batchDiskInfo: vi.fn(),
  delete: vi.fn(),
}))
const messageMocks = vi.hoisted(() => ({ error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn() }))
const confirmMocks = vi.hoisted(() => ({ confirm: vi.fn() }))

vi.mock('element-plus', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    ElMessage: {
      error: messageMocks.error, warning: messageMocks.warning,
      success: messageMocks.success, info: messageMocks.info,
    },
    ElMessageBox: { confirm: confirmMocks.confirm, prompt: vi.fn() },
  }
})

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { jobId: 'job-1' }, query: {}, path: '/result/job-1' }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), replace: vi.fn().mockResolvedValue(undefined) }),
}))

vi.mock('../utils/socket', () => ({
  default: { on: vi.fn(), off: vi.fn(), emit: vi.fn(), connected: true },
  onAiToken: () => vi.fn(),
  onAiDone: () => vi.fn(),
  onAiThinking: () => vi.fn(),
  onLog: () => vi.fn(),
}))

vi.mock('../utils/api', () => ({
  jobsApi: apiMocks,
  exportApi: { docx: vi.fn(), pdf: vi.fn(), html: vi.fn(), txt: vi.fn(), batch: vi.fn() },
  modelsApi: { list: vi.fn().mockResolvedValue({ models: [], default: '' }) },
}))
vi.mock('../utils/clipboard', () => ({ copyText: vi.fn() }))

function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function summarisingJob() {
  return {
    id: 'job-1', status: 'summarizing', title: '运行中任务', summary_version: 1,
    result_text: '', files: {}, model: 'm', summary_type: 'summary',
  }
}

async function mountResult() {
  setActivePinia(createPinia())
  apiMocks.get.mockResolvedValue(summarisingJob())
  apiMocks.getSummaryHistory.mockResolvedValue({ versions: [] })
  const wrapper = shallowMount(ResultView)
  await flushPromises()
  return wrapper
}

async function mountHistory() {
  setActivePinia(createPinia())
  apiMocks.list.mockResolvedValue({
    jobs: [{ id: 'job-1', title: '运行中任务', status: 'summarizing', model: 'm' }],
    total: 1,
  })
  apiMocks.batchDiskInfo.mockResolvedValue({ jobs: [], total_size_bytes: 0 })
  const wrapper = shallowMount(HistoryView)
  await flushPromises()
  return wrapper
}

describe('结果页取消：loading + 去重 + 失败保留状态', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    confirmMocks.confirm.mockResolvedValue('confirm')
  })

  it('请求在飞期间 isCancelling 为真，重复点击只发一次', async () => {
    const pending = deferred()
    apiMocks.cancel.mockReturnValue(pending.promise)
    const wrapper = await mountResult()

    const p1 = wrapper.vm.handleTaskAction('cancel')
    const p2 = wrapper.vm.handleTaskAction('cancel')
    await flushPromises()

    expect(apiMocks.cancel).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.isCancelling('job-1')).toBe(true)

    pending.resolve({ success: true })
    await p1
    await p2
    await flushPromises()

    expect(wrapper.vm.isCancelling('job-1')).toBe(false)
    expect(wrapper.vm.job.status).toBe('cancelled')
  })

  it('取消失败：状态仍是处理中，给错误提示（不谎报已取消）', async () => {
    apiMocks.cancel.mockRejectedValue(new Error('取消请求超时（后端未响应）'))
    const wrapper = await mountResult()

    await wrapper.vm.handleTaskAction('cancel')
    await flushPromises()

    expect(wrapper.vm.job.status).toBe('summarizing')
    expect(messageMocks.error).toHaveBeenCalled()
    expect(messageMocks.success).not.toHaveBeenCalled()
  })

  it('确认框里点取消：不发请求', async () => {
    confirmMocks.confirm.mockRejectedValueOnce('cancel')
    const wrapper = await mountResult()

    await wrapper.vm.handleTaskAction('cancel')
    await flushPromises()

    expect(apiMocks.cancel).not.toHaveBeenCalled()
  })
})

describe('历史页取消：等回执 + 去重 + 失败不静默', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    confirmMocks.confirm.mockResolvedValue('confirm')
  })

  it('成功后重拉列表', async () => {
    apiMocks.cancel.mockResolvedValue({ success: true })
    const wrapper = await mountHistory()
    const before = apiMocks.list.mock.calls.length

    await wrapper.vm.handleCancel('job-1')
    await flushPromises()

    expect(apiMocks.cancel).toHaveBeenCalledWith('job-1')
    expect(apiMocks.list.mock.calls.length).toBeGreaterThan(before)
  })

  it('在飞期间重复点只发一次请求', async () => {
    const pending = deferred()
    apiMocks.cancel.mockReturnValue(pending.promise)
    const wrapper = await mountHistory()

    const p1 = wrapper.vm.handleCancel('job-1')
    const p2 = wrapper.vm.handleCancel('job-1')
    await flushPromises()

    expect(apiMocks.cancel).toHaveBeenCalledTimes(1)

    pending.resolve({ success: true })
    await p1
    await p2
  })

  it('失败给出错误，不当成功处理', async () => {
    apiMocks.cancel.mockRejectedValue(new Error('只能取消正在处理或等待确认的任务'))
    const wrapper = await mountHistory()

    await wrapper.vm.handleCancel('job-1')
    await flushPromises()

    expect(messageMocks.error).toHaveBeenCalled()
    expect(messageMocks.success).not.toHaveBeenCalled()
  })
})
