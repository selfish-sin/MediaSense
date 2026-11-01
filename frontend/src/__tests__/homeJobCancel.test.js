/**
 * 工作台取消 / 预览确认的反馈可信度（U2）
 *
 * 背景：提交行的「取消」原来 socket emit 后立刻 reset + 提示「任务已取消」，
 * 后端没收到也一样；预览「确认继续」同样在 emit 后立刻改成 summarizing。
 * 验收：只有后端确认（REST 200 / socket ack）才改状态；失败保留任务卡并给出原因。
 */
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import HomeView from '../views/HomeView.vue'

const apiMocks = vi.hoisted(() => ({
  get: vi.fn(),
  getLogs: vi.fn().mockResolvedValue({ logs: [] }),
  batchStatus: vi.fn().mockResolvedValue({ batch_id: null }),
  batchDiskInfo: vi.fn(),
  queue: vi.fn().mockResolvedValue({ running: [], pending: [] }),
  running: vi.fn().mockResolvedValue([]),
  list: vi.fn().mockResolvedValue({ jobs: [] }),
  cancel: vi.fn(),
  batchCancel: vi.fn(),
  submit: vi.fn(),
  batch: vi.fn(),
  batchFiles: vi.fn(),
}))
const socketMocks = vi.hoisted(() => ({
  continueSummary: vi.fn(),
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
    ElMessageBox: { confirm: confirmMocks.confirm },
  }
})

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: {}, query: {} }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), replace: vi.fn().mockResolvedValue(undefined) }),
}))

vi.mock('../utils/socket', () => ({
  default: { on: vi.fn(), off: vi.fn(), emit: vi.fn(), connected: true },
  onAiToken: () => vi.fn(),
  onAiThinking: () => vi.fn(),
  onAiDone: () => vi.fn(),
  onPreview: () => vi.fn(),
  onBatchProgress: () => vi.fn(),
  onProgress: () => vi.fn(),
  onLog: () => vi.fn(),
  onSocketConnect: () => vi.fn(),
  onSocketDisconnect: () => vi.fn(),
  continueSummary: socketMocks.continueSummary,
}))

vi.mock('../utils/api', () => ({
  jobsApi: apiMocks,
  exportApi: { docx: vi.fn(), pdf: vi.fn(), html: vi.fn(), txt: vi.fn(), batch: vi.fn() },
  modelsApi: { list: vi.fn().mockResolvedValue({ models: [], default: '' }) },
  chatApi: {
    sessions: vi.fn().mockResolvedValue({ sessions: [] }),
    createSession: vi.fn().mockResolvedValue({ id: 's1' }),
    sessionHistory: vi.fn().mockResolvedValue({ messages: [] }),
    streamChat: vi.fn(),
    deleteMessages: vi.fn(), deleteMessage: vi.fn(), deleteFrom: vi.fn(),
    deleteSession: vi.fn(), renameSession: vi.fn(), activateVariant: vi.fn(),
    clearSessionMessages: vi.fn(),
  },
  tokenApi: { usage: vi.fn().mockResolvedValue({ total_tokens: 0 }), history: vi.fn().mockResolvedValue({ items: [] }) },
  summaryApi: { deepConfig: vi.fn().mockResolvedValue({}), defaults: vi.fn().mockResolvedValue({}) },
  asrApi: { status: vi.fn().mockResolvedValue({}) },
}))

function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

async function mountView() {
  setActivePinia(createPinia())
  const wrapper = shallowMount(HomeView, {
    global: {
      stubs: {
        JobProgressPanel: { template: '<div />', methods: { reveal() {}, refreshQueue() {} } },
        HomeTokenPanel: { template: '<div />', methods: { refresh() {} } },
        HomeResultPanel: { template: '<div />', methods: { reset() {} } },
      },
    },
  })
  await flushPromises()
  return wrapper
}

/** 造一个「正在总结」的当前任务 */
function trackRunningJob(wrapper) {
  const store = wrapper.vm.jobStore
  store.currentJobId = 'job-1'
  store.jobStatus = 'summarizing'
  store.isProcessing = true
  return store
}

describe('HomeView 取消任务的反馈可信度（U2）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    confirmMocks.confirm.mockResolvedValue('confirm')
    apiMocks.getLogs.mockResolvedValue({ logs: [] })
    apiMocks.batchStatus.mockResolvedValue({ batch_id: null })
    apiMocks.queue.mockResolvedValue({ running: [], pending: [] })
  })

  it('后端确认取消后才进入 cancelled，且保留任务卡（不清空 currentJobId）', async () => {
    apiMocks.cancel.mockResolvedValue({ success: true })
    const wrapper = await mountView()
    const store = trackRunningJob(wrapper)

    await wrapper.vm.handleCancelJob()
    await flushPromises()

    expect(apiMocks.cancel).toHaveBeenCalledWith('job-1')
    expect(store.jobStatus).toBe('cancelled')
    expect(store.isProcessing).toBe(false)
    expect(store.currentJobId).toBe('job-1')
    expect(messageMocks.success).toHaveBeenCalled()
  })

  it('取消请求失败：状态与任务卡原地保留，给出错误，可再次取消', async () => {
    apiMocks.cancel.mockRejectedValueOnce(new Error('请重启后端后重试'))
    const wrapper = await mountView()
    const store = trackRunningJob(wrapper)

    await wrapper.vm.handleCancelJob()
    await flushPromises()

    expect(store.jobStatus).toBe('summarizing')
    expect(store.isProcessing).toBe(true)
    expect(store.currentJobId).toBe('job-1')
    expect(messageMocks.error).toHaveBeenCalled()
    expect(messageMocks.success).not.toHaveBeenCalled()

    apiMocks.cancel.mockResolvedValueOnce({ success: true })
    await wrapper.vm.handleCancelJob()
    await flushPromises()
    expect(apiMocks.cancel).toHaveBeenCalledTimes(2)
    expect(store.jobStatus).toBe('cancelled')
  })

  it('取消请求在飞时重复点击只发一次请求', async () => {
    const pending = deferred()
    apiMocks.cancel.mockReturnValue(pending.promise)
    const wrapper = await mountView()
    const store = trackRunningJob(wrapper)

    const p1 = wrapper.vm.handleCancelJob()
    const p2 = wrapper.vm.handleCancelJob()
    await flushPromises()

    expect(apiMocks.cancel).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.isCancelling('job-1')).toBe(true)

    pending.resolve({ success: true })
    await p1
    await p2
    await flushPromises()

    expect(wrapper.vm.isCancelling('job-1')).toBe(false)
    expect(store.jobStatus).toBe('cancelled')
  })

  it('确认框里点「继续等待」不发取消请求', async () => {
    confirmMocks.confirm.mockRejectedValueOnce('cancel')
    const wrapper = await mountView()
    const store = trackRunningJob(wrapper)

    await wrapper.vm.handleCancelJob()
    await flushPromises()

    expect(apiMocks.cancel).not.toHaveBeenCalled()
    expect(store.jobStatus).toBe('summarizing')
    expect(messageMocks.error).not.toHaveBeenCalled()
  })
})

describe('HomeView 预览确认的反馈可信度（U2）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMocks.getLogs.mockResolvedValue({ logs: [] })
    apiMocks.batchStatus.mockResolvedValue({ batch_id: null })
    apiMocks.queue.mockResolvedValue({ running: [], pending: [] })
  })

  function trackPreviewJob(wrapper) {
    const store = wrapper.vm.jobStore
    store.currentJobId = 'job-p'
    store.jobStatus = 'preview'
    store.isProcessing = true
    store.previewText = '转录正文'
    return store
  }

  it('ack 成功后才把状态切成 summarizing', async () => {
    socketMocks.continueSummary.mockResolvedValue({ ok: true })
    const wrapper = await mountView()
    const store = trackPreviewJob(wrapper)

    await wrapper.vm.handleConfirmPreview()
    await flushPromises()

    expect(socketMocks.continueSummary).toHaveBeenCalledWith('job-p', '转录正文')
    expect(store.jobStatus).toBe('summarizing')
  })

  it('ack 失败时保持 preview（不谎报已确认），并给出原因', async () => {
    socketMocks.continueSummary.mockRejectedValue(new Error('该任务已不在等待确认'))
    const wrapper = await mountView()
    const store = trackPreviewJob(wrapper)

    await wrapper.vm.handleConfirmPreview()
    await flushPromises()

    expect(store.jobStatus).toBe('preview')
    expect(messageMocks.error).toHaveBeenCalled()
  })

  it('确认在飞时重复点击只发一次（不重复放行）', async () => {
    const pending = deferred()
    socketMocks.continueSummary.mockReturnValue(pending.promise)
    const wrapper = await mountView()
    trackPreviewJob(wrapper)

    const p1 = wrapper.vm.handleConfirmPreview()
    const p2 = wrapper.vm.handleConfirmPreview()
    await flushPromises()

    expect(socketMocks.continueSummary).toHaveBeenCalledTimes(1)

    pending.resolve({ ok: true })
    await p1
    await p2
  })
})
