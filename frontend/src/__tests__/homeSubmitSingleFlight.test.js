/**
 * 工作台提交单飞（U1）
 *
 * 背景：`submitting` 只在单任务分支末尾置位，批量 URL / 批量文件在置位前就发请求返回了，
 * 慢响应下重复点击按钮或按 Ctrl+Enter 会把同一批任务提交两次（重复排队 + 重复付费）。
 * 验收：请求在飞期间的一切重复触发只产生一次请求；返回（成功或失败）后恢复可提交。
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
const messageMocks = vi.hoisted(() => ({ error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn() }))

vi.mock('element-plus', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    ElMessage: {
      error: messageMocks.error, warning: messageMocks.warning,
      success: messageMocks.success, info: messageMocks.info,
    },
    ElMessageBox: { confirm: vi.fn() },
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
  continueSummary: vi.fn(),
  cancelPreview: vi.fn(),
  cancelJob: vi.fn(),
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

/** 切到某个输入类型并填好必填内容（绕过模板，直接改 setup 状态） */
function prepareInput(wrapper, type) {
  wrapper.vm.inputType = type
  if (type === 'url') wrapper.vm.inputUrl = 'https://example.com/v/1'
  if (type === 'batch') wrapper.vm.batchUrls = 'https://example.com/v/1\nhttps://example.com/v/2'
}

describe('HomeView 提交单飞（U1）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMocks.getLogs.mockResolvedValue({ logs: [] })
    apiMocks.batchStatus.mockResolvedValue({ batch_id: null })
    apiMocks.queue.mockResolvedValue({ running: [], pending: [] })
  })

  it('单链接：请求未返回时连点两次只提交一次，返回后可再次提交', async () => {
    const first = deferred()
    apiMocks.submit.mockReturnValue(first.promise)
    const wrapper = await mountView()
    prepareInput(wrapper, 'url')

    const p1 = wrapper.vm.handleSubmit()
    const p2 = wrapper.vm.handleSubmit()
    await flushPromises()

    expect(wrapper.vm.submitting).toBe(true)
    expect(apiMocks.submit).toHaveBeenCalledTimes(1)

    first.resolve({ job_id: 'job-1' })
    await p1
    await p2
    await flushPromises()
    expect(wrapper.vm.submitting).toBe(false)

    apiMocks.submit.mockResolvedValue({ job_id: 'job-2' })
    await wrapper.vm.handleSubmit()
    expect(apiMocks.submit).toHaveBeenCalledTimes(2)
  })

  it('批量链接：请求未返回时连点两次只发一次批量请求', async () => {
    const first = deferred()
    apiMocks.batch.mockReturnValue(first.promise)
    const wrapper = await mountView()
    prepareInput(wrapper, 'batch')

    const p1 = wrapper.vm.handleSubmit()
    const p2 = wrapper.vm.handleSubmit()
    await flushPromises()

    expect(wrapper.vm.submitting).toBe(true)
    expect(apiMocks.batch).toHaveBeenCalledTimes(1)

    first.resolve({ batch_id: 'b1', count: 2, skipped: 0, invalid_lines: [] })
    await p1
    await p2
    await flushPromises()

    expect(wrapper.vm.submitting).toBe(false)
    expect(apiMocks.batch).toHaveBeenCalledTimes(1)
  })

  it('提交失败后释放锁：输入保留，可直接重试', async () => {
    apiMocks.submit.mockRejectedValueOnce(new Error('后端 500'))
    const wrapper = await mountView()
    prepareInput(wrapper, 'url')

    await wrapper.vm.handleSubmit()
    await flushPromises()

    expect(messageMocks.error).toHaveBeenCalled()
    expect(wrapper.vm.submitting).toBe(false)
    expect(wrapper.vm.inputUrl).toBe('https://example.com/v/1')

    apiMocks.submit.mockResolvedValue({ job_id: 'job-3' })
    await wrapper.vm.handleSubmit()
    expect(apiMocks.submit).toHaveBeenCalledTimes(2)
  })

  it('校验不通过时也释放锁（不会把按钮永久卡在 loading）', async () => {
    const wrapper = await mountView()
    prepareInput(wrapper, 'url')
    wrapper.vm.inputUrl = '   '

    await wrapper.vm.handleSubmit()
    await flushPromises()

    expect(apiMocks.submit).not.toHaveBeenCalled()
    expect(messageMocks.warning).toHaveBeenCalled()
    expect(wrapper.vm.submitting).toBe(false)
  })
})
