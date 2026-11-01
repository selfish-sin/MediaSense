/**
 * 历史页状态筛选 + 加载失败常驻（U7 / U6）
 *
 * 背景：列表只支持关键词，找「昨天失败的那一条」只能翻页；三个「清空」和搜索平铺在一层。
 * 验收：状态筛选传到后端并与关键词叠加；筛选变化让「全选当前筛选」失效；
 *       加载失败不吞成「暂无任务」，而是常驻原因 + 重试。
 */
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import HistoryView from '../views/HistoryView.vue'

const apiMocks = vi.hoisted(() => ({
  list: vi.fn(),
  batchDelete: vi.fn(),
  batchCancel: vi.fn(),
  batchDiskInfo: vi.fn(),
  delete: vi.fn(),
}))
const messageMocks = vi.hoisted(() => ({
  error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn(),
}))

vi.mock('element-plus', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    ElMessage: {
      error: messageMocks.error, warning: messageMocks.warning,
      success: messageMocks.success, info: messageMocks.info,
    },
    ElMessageBox: { confirm: vi.fn().mockResolvedValue('confirm'), prompt: vi.fn() },
  }
})

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('../utils/api', () => ({ jobsApi: apiMocks, exportApi: { batch: vi.fn() } }))
vi.mock('../stores/modelStore', () => ({
  useModelStore: () => ({ models: [], loadModels: vi.fn() }),
}))

function job(id, status = 'completed') {
  return { id, title: `任务 ${id}`, status, platform: 'bili', model: 'm', created_at: '2026-10-13 10:00:00' }
}

async function mountView() {
  // 取消已统一走 useJobCancel → 组件 setup 会取 jobStore，必须有 active pinia
  setActivePinia(createPinia())
  apiMocks.list.mockResolvedValue({ jobs: [job(1)], total: 1 })
  const wrapper = shallowMount(HistoryView)
  await flushPromises()
  return wrapper
}

describe('HistoryView 状态筛选（U7）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMocks.batchDiskInfo.mockResolvedValue({ jobs: [], total_size_bytes: 0 })
    apiMocks.batchDelete.mockResolvedValue({ deleted_count: 0, message: 'ok' })
  })

  it('默认（全部）不带 status 参数', async () => {
    await mountView()
    expect(apiMocks.list).toHaveBeenCalled()
    const params = apiMocks.list.mock.calls.at(-1)[0]
    expect(params.status).toBeUndefined()
    expect(params.statuses).toBeUndefined()
  })

  it('切到「失败」：请求带 status=failed，并回到第 1 页', async () => {
    const wrapper = await mountView()
    wrapper.vm.page = 3
    // el-radio-group 的真实顺序：v-model 先写回，再触发 change
    wrapper.vm.statusFilter = 'failed'
    wrapper.vm.handleStatusFilter()
    await flushPromises()

    const params = apiMocks.list.mock.calls.at(-1)[0]
    expect(params.status).toBe('failed')
    expect(wrapper.vm.page).toBe(1)
  })

  it('「处理中」：用 statuses 传 5 个活跃状态的合集（单值 status 查不出来）', async () => {
    const wrapper = await mountView()
    wrapper.vm.statusFilter = 'active'
    wrapper.vm.handleStatusFilter()
    await flushPromises()

    const params = apiMocks.list.mock.calls.at(-1)[0]
    expect(params.status).toBeUndefined()
    expect(params.statuses.split(',')).toEqual([
      'pending', 'downloading', 'transcribing', 'preview', 'summarizing',
    ])
  })

  it('状态筛选与关键词叠加，且全选也用同一套参数', async () => {
    const wrapper = await mountView()
    wrapper.vm.searchQuery = '任务'
    wrapper.vm.statusFilter = 'completed'
    wrapper.vm.handleStatusFilter()
    await flushPromises()

    const listParams = apiMocks.list.mock.calls.at(-1)[0]
    expect(listParams.keyword).toBe('任务')
    expect(listParams.status).toBe('completed')

    await wrapper.vm.handleSelectAllFiltered()
    const selectAllParams = apiMocks.list.mock.calls.at(-1)[0]
    expect(selectAllParams.status).toBe('completed')
    expect(selectAllParams.keyword).toBe('任务')
  })

  it('筛选变化让「全选当前筛选」失效（批量操作不会作用到旧范围）', async () => {
    apiMocks.list.mockResolvedValue({ jobs: [job(1), job(2)], total: 2 })
    const wrapper = await mountView()
    await wrapper.vm.handleSelectAllFiltered()
    expect(wrapper.vm.selectAllMode).toBe(true)

    wrapper.vm.statusFilter = 'failed'
    wrapper.vm.handleStatusFilter()
    await flushPromises()

    expect(wrapper.vm.selectAllMode).toBe(false)
    expect(messageMocks.warning).toHaveBeenCalledWith(expect.stringContaining('失效'))
  })
})

describe('HistoryView 加载失败常驻 + 重试（U6）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMocks.batchDiskInfo.mockResolvedValue({ jobs: [], total_size_bytes: 0 })
  })

  it('首次加载失败：loadError 有原因，不是只弹一条会消失的提示', async () => {
    apiMocks.list.mockRejectedValue(new Error('Network Error'))
    setActivePinia(createPinia())
    const wrapper = shallowMount(HistoryView)
    await flushPromises()

    expect(wrapper.vm.loadError).toContain('Network Error')
    expect(wrapper.vm.jobs).toEqual([])
  })

  it('后台刷新失败：保留已有数据，并标注是更新失败', async () => {
    const wrapper = await mountView()
    expect(wrapper.vm.jobs).toHaveLength(1)

    apiMocks.list.mockRejectedValue(new Error('timeout'))
    await wrapper.vm.loadJobs({ silent: true })
    await flushPromises()

    expect(wrapper.vm.jobs).toHaveLength(1)
    expect(wrapper.vm.loadError).toContain('更新失败')
  })

  it('重试成功后清空错误并刷新时间', async () => {
    apiMocks.list.mockRejectedValue(new Error('Network Error'))
    setActivePinia(createPinia())
    const wrapper = shallowMount(HistoryView)
    await flushPromises()
    expect(wrapper.vm.loadError).not.toBe('')

    apiMocks.list.mockResolvedValue({ jobs: [job(1)], total: 1 })
    await wrapper.vm.loadJobs()
    await flushPromises()

    expect(wrapper.vm.loadError).toBe('')
    expect(wrapper.vm.lastLoadedAt).not.toBe('')
  })
})
