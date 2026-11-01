/**
 * 结果页主复制按钮跟随当前内容（U4）
 *
 * 背景：工具栏「一键复制」恒定复制 displayResult（总结正文），转录 tab 下它照样显示，
 * 用户正在读转录、点上方复制拿到的却是总结。验收：复制对象与当前可见正文一致；
 * 无可复制内容时说明原因（而不是静默禁用）。
 */
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ResultView from '../views/ResultView.vue'

const apiMocks = vi.hoisted(() => ({
  get: vi.fn(),
  getSummaryHistory: vi.fn(),
  getSummaryVersion: vi.fn(),
  screenshots: vi.fn(),
  summarize: vi.fn(),
  generateMindmap: vi.fn(),
  logs: vi.fn().mockResolvedValue({ lines: [], total: 0, has_more: false, keep_limit: 1000 }),
}))
const messageMocks = vi.hoisted(() => ({ error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn() }))
const clipboardMocks = vi.hoisted(() => ({ copyText: vi.fn() }))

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
  useRoute: () => ({ params: { jobId: 'job-1' }, query: {} }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), replace: vi.fn() }),
}))

vi.mock('../utils/socket', () => ({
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
vi.mock('../utils/clipboard', () => ({ copyText: clipboardMocks.copyText }))

const FILES = { txt: '/data/job/a.txt', txt_raw: '/data/job/a_raw.txt' }

function okResponse(text) {
  return { ok: true, status: 200, text: () => Promise.resolve(text) }
}

async function mountView({ resultText = '总结正文', files = FILES } = {}) {
  setActivePinia(createPinia())
  apiMocks.get.mockResolvedValue({
    id: 'job-1',
    status: 'completed',
    summary_version: 1,
    result_text: resultText,
    files,
  })
  apiMocks.getSummaryHistory.mockResolvedValue({ versions: [{ version: 1 }] })
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(okResponse('校正后正文'))))
  const wrapper = shallowMount(ResultView)
  await flushPromises()
  return wrapper
}

describe('ResultView 复制对象跟随当前内容（U4）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.unstubAllGlobals()
  })

  it('总结 tab：复制的是总结正文，按钮文案为「复制总结」', async () => {
    const wrapper = await mountView()

    expect(wrapper.vm.copyButtonLabel).toBe('复制总结')
    await wrapper.vm.handleCopyCurrent()

    expect(clipboardMocks.copyText).toHaveBeenCalledWith('总结正文')
  })

  it('转录 tab：复制的是转录正文，按钮文案为「复制转录」', async () => {
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()

    expect(wrapper.vm.copyButtonLabel).toBe('复制转录')

    await wrapper.vm.handleCopyCurrent()

    expect(clipboardMocks.copyText).toHaveBeenCalledWith('校正后正文')
  })

  it('转录读取失败时复制：提示原因，不复制空内容', async () => {
    const wrapper = await mountView()
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({
      ok: false, status: 404, json: () => Promise.resolve({ detail: '文件不存在' }),
    })))
    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()

    await wrapper.vm.handleCopyCurrent()

    expect(clipboardMocks.copyText).not.toHaveBeenCalled()
    expect(messageMocks.warning).toHaveBeenCalled()
  })

  it('总结为空时复制：说明原因而不是静默无反应', async () => {
    // 没有转录文件 → 页面停在总结 tab（有转录时后端引导到转录 tab，复制对象自然跟着变）
    const wrapper = await mountView({ resultText: '', files: { srt: '/data/job/a.srt' } })

    expect(wrapper.vm.resultTab).toBe('summary')
    await wrapper.vm.handleCopyCurrent()

    expect(clipboardMocks.copyText).not.toHaveBeenCalled()
    expect(messageMocks.warning).toHaveBeenCalled()
  })
})
