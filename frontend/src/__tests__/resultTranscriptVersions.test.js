/**
 * 结果页转录各版本独立状态（U3）
 *
 * 背景：旧 loadTranscript 只在 `res.ok` 时写文本、却照样标记 loaded；displayTranscript
 * 在所选版本内容为空时回退到 transcriptText。于是「选校正前原文 / 纯净」读到的可能是
 * 校正后正文，标签与内容不一致；主文件读取失败则显示「无转录文本」且不再重试。
 * 验收：失败只影响该版本且可重试；空内容就是空，不换成别的版本。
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
vi.mock('../utils/clipboard', () => ({ copyText: vi.fn() }))

const FILES = {
  txt: '/data/job/a.txt',
  txt_raw: '/data/job/a_raw.txt',
  txt_clean: '/data/job/a_clean.txt',
}

function okResponse(text) {
  return { ok: true, status: 200, text: () => Promise.resolve(text) }
}

function errorResponse(status, detail) {
  return {
    ok: false,
    status,
    text: () => Promise.resolve(''),
    json: () => Promise.resolve({ detail }),
  }
}

/** 按 path 关键字路由 fetch 回包（每个版本各自可控） */
function mockFetchByFile(map) {
  const fn = vi.fn((url) => {
    const decoded = decodeURIComponent(String(url))
    for (const [needle, res] of Object.entries(map)) {
      if (decoded.includes(needle)) return Promise.resolve(res)
    }
    return Promise.resolve(errorResponse(404, '文件不存在'))
  })
  vi.stubGlobal('fetch', fn)
  return fn
}

async function mountView(files = FILES) {
  setActivePinia(createPinia())
  apiMocks.get.mockResolvedValue({
    id: 'job-1',
    status: 'completed',
    summary_version: 1,
    result_text: '总结正文',
    files,
  })
  apiMocks.getSummaryHistory.mockResolvedValue({ versions: [{ version: 1 }] })
  const wrapper = shallowMount(ResultView)
  await flushPromises()
  return wrapper
}

describe('ResultView 转录各版本独立状态（U3）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.unstubAllGlobals()
  })

  it('校正版读取成功：显示校正后正文', async () => {
    mockFetchByFile({ a_raw: okResponse('校正前'), a_clean: okResponse('纯净'), 'a.txt': okResponse('校正后') })
    const wrapper = await mountView()

    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()

    expect(wrapper.vm.transcriptView).toBe('corrected')
    expect(wrapper.vm.transcriptState.status).toBe('ready')
    expect(wrapper.vm.displayTranscript).toBe('校正后')
  })

  it('校正前原文读取失败：只报该版本错误，绝不回落显示校正后正文', async () => {
    mockFetchByFile({
      a_raw: errorResponse(404, '文件不存在'),
      a_clean: okResponse('纯净'),
      'a.txt': okResponse('校正后'),
    })
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()

    wrapper.vm.transcriptView = 'raw'
    await flushPromises()

    expect(wrapper.vm.transcriptState.status).toBe('error')
    expect(wrapper.vm.transcriptState.error).toContain('文件不存在')
    // 关键：不把校正后正文冒充成「校正前原文」
    expect(wrapper.vm.displayTranscript).toBe('')
    expect(wrapper.vm.transcriptStates.corrected.status).toBe('ready')
    expect(wrapper.vm.transcriptTexts.corrected).toBe('校正后')
  })

  it('失败后重试成功：加载到正确版本', async () => {
    const fetchFn = mockFetchByFile({
      a_raw: errorResponse(500, '读取超时'),
      a_clean: okResponse('纯净'),
      'a.txt': okResponse('校正后'),
    })
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()

    wrapper.vm.transcriptView = 'raw'
    await flushPromises()
    expect(wrapper.vm.transcriptState.status).toBe('error')

    // 后端恢复：同一个文件这次能读到
    fetchFn.mockImplementation((url) => {
      const decoded = decodeURIComponent(String(url))
      if (decoded.includes('a_raw')) return Promise.resolve(okResponse('真正的校正前原文'))
      if (decoded.includes('a_clean')) return Promise.resolve(okResponse('纯净'))
      return Promise.resolve(okResponse('校正后'))
    })

    await wrapper.vm.retryTranscript()
    await flushPromises()

    expect(wrapper.vm.transcriptState.status).toBe('ready')
    expect(wrapper.vm.displayTranscript).toBe('真正的校正前原文')
  })

  it('版本内容为空就是空：不换成别的版本正文', async () => {
    mockFetchByFile({
      a_raw: okResponse(''),
      a_clean: okResponse('纯净'),
      'a.txt': okResponse('校正后'),
    })
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()

    wrapper.vm.transcriptView = 'raw'
    await flushPromises()

    expect(wrapper.vm.transcriptStates.raw.status).toBe('ready')
    expect(wrapper.vm.displayTranscript).toBe('')
  })

  it('主转录文件读取失败：记录错误并可重试（不再静默标记已加载）', async () => {
    mockFetchByFile({
      'a.txt': errorResponse(403, '只能访问data目录内的文件'),
      a_clean: okResponse('纯净'),
    })
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()

    expect(wrapper.vm.transcriptState.status).toBe('error')
    expect(wrapper.vm.transcriptState.error).toContain('只能访问data目录')
  })

  it('切换任务后迟到的回包不写进新任务', async () => {
    let releaseSlow
    const slow = new Promise((resolve) => { releaseSlow = resolve })
    vi.stubGlobal('fetch', vi.fn(() => slow))
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await flushPromises()
    expect(wrapper.vm.transcriptState.status).toBe('loading')

    // 模拟换任务：重置 epoch
    wrapper.vm.resetTranscriptState()

    releaseSlow(okResponse('旧任务的转录'))
    await flushPromises()

    expect(wrapper.vm.transcriptTexts.corrected).toBe('')
    expect(wrapper.vm.transcriptStates.corrected.status).toBe('idle')
  })
})
