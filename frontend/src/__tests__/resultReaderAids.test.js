/**
 * 结果页长文阅读辅助：章节目录 + 转录搜索（U8）
 *
 * 背景：长总结只能一路滚；转录 tab 直接隐藏了搜索框（`v-if="resultTab !== 'transcript'"`）。
 * 验收：总结有 ≥3 个标题时出现可折叠目录且可跳段；转录正文可搜索、命中数正确。
 */
import { flushPromises, mount } from '@vue/test-utils'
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

const LONG_RESULT = [
  '## 第一章 开场',
  '第一章的内容。',
  '## 第二章 展开',
  '第二章的内容。',
  '### 2.1 小节',
  '小节内容。',
  '## 第三章 结论',
  '第三章的内容。',
].join('\n\n')

const TRANSCRIPT = '第一句转录文本\n第二句转录文本\n第三句无关内容'

function okResponse(text) {
  return { ok: true, status: 200, text: () => Promise.resolve(text) }
}

async function mountView({ resultText = LONG_RESULT, files = { txt: '/data/job/a.txt' } } = {}) {
  setActivePinia(createPinia())
  apiMocks.get.mockResolvedValue({
    id: 'job-1', status: 'completed', summary_version: 1,
    result_text: resultText, files,
  })
  apiMocks.getSummaryHistory.mockResolvedValue({ versions: [{ version: 1 }] })
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(okResponse(TRANSCRIPT))))
  // attachTo：目录跳转用 document.getElementById，元素必须在文档里
  const wrapper = mount(ResultView, {
    attachTo: document.body,
    global: {
      // 只桩掉会自己打接口的重组件；el-card/markdown 等要真实渲染才能断言 DOM
      stubs: { ChatPanel: true, JobLogPanel: true },
    },
  })
  await flushPromises()
  return wrapper
}

/** markdown 是 rAF 异步渲染的：等一两帧再断言 DOM */
async function waitFrames(times = 3) {
  for (let i = 0; i < times; i++) {
    await new Promise((resolve) => setTimeout(resolve, 20))
    await flushPromises()
  }
}

// jsdom 没实现 scrollIntoView：组件里跳转/翻命中都会调它，不打桩会抛未捕获异常
beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn()
})

describe('ResultView 章节目录（U8）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.unstubAllGlobals()
  })

  it('标题 ≥3 个时生成目录，二级/三级都收进来', async () => {
    const wrapper = await mountView()
    await waitFrames()

    expect(wrapper.vm.tocItems).toHaveLength(4)
    expect(wrapper.vm.tocItems[0]).toMatchObject({ level: 2, text: '第一章 开场' })
    expect(wrapper.vm.tocItems.some(i => i.level === 3 && i.text === '2.1 小节')).toBe(true)
  })

  it('标题不足 3 个时不占位（单章节短文不该冒出一个目录块）', async () => {
    const wrapper = await mountView({ resultText: '## 只有一个标题\n\n正文内容' })
    await waitFrames()

    expect(wrapper.vm.tocItems).toHaveLength(1)
  })

  it('点目录项跳到对应标题（标题元素带 id）', async () => {
    const wrapper = await mountView()
    await waitFrames()

    const target = wrapper.vm.tocItems[1]
    const el = document.getElementById(target.id)
    expect(el).not.toBeNull()
    const scrollSpy = vi.fn()
    el.scrollIntoView = scrollSpy

    wrapper.vm.jumpToHeading(target.id)

    expect(scrollSpy).toHaveBeenCalled()
  })

  it('点目录项高亮落点标题，1.6s 后自动撤掉', async () => {
    const wrapper = await mountView()
    await waitFrames()

    const target = wrapper.vm.tocItems[1]
    const el = document.getElementById(target.id)

    vi.useFakeTimers()
    try {
      wrapper.vm.jumpToHeading(target.id)
      expect(el.classList.contains('result-heading-flash')).toBe(true)

      vi.advanceTimersByTime(1700)
      expect(el.classList.contains('result-heading-flash')).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('连点目录不同条目：只保留最新一个高亮', async () => {
    const wrapper = await mountView()
    await waitFrames()

    const [first, second] = wrapper.vm.tocItems
    const el1 = document.getElementById(first.id)
    const el2 = document.getElementById(second.id)

    vi.useFakeTimers()
    try {
      wrapper.vm.jumpToHeading(first.id)
      wrapper.vm.jumpToHeading(second.id)

      expect(el1.classList.contains('result-heading-flash')).toBe(true)
      expect(el2.classList.contains('result-heading-flash')).toBe(true)

      vi.advanceTimersByTime(1700)
      expect(document.querySelectorAll('.result-heading-flash')).toHaveLength(0)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('ResultView 转录搜索（U8）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.unstubAllGlobals()
  })

  it('转录 tab 里搜索：命中数与实际出现次数一致', async () => {
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await waitFrames()

    wrapper.vm.searchText = '转录文本'
    wrapper.vm.doSearch()
    await waitFrames()

    expect(wrapper.vm.searchHits.length).toBe(2)
  })

  it('切回总结 tab 后按总结正文重算（两个 tab 各搜各的）', async () => {
    const wrapper = await mountView()
    await wrapper.vm.switchToTranscriptTab()
    await waitFrames()

    wrapper.vm.searchText = '转录文本'
    wrapper.vm.doSearch()
    await waitFrames()
    expect(wrapper.vm.searchHits.length).toBe(2)

    wrapper.vm.resultTab = 'summary'
    await waitFrames()

    expect(wrapper.vm.searchHits.length).toBe(0)
  })

  it('转录还没加载就搜索：给出可行动提示，不静默', async () => {
    const wrapper = await mountView()
    wrapper.vm.resultTab = 'transcript'
    wrapper.vm.searchText = '任意词'

    wrapper.vm.doSearch()
    await flushPromises()

    expect(messageMocks.info).toHaveBeenCalled()
  })
})
