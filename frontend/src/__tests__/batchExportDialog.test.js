import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiMocks = vi.hoisted(() => ({ batchPreview: vi.fn(), batch: vi.fn() }))
const downloadMocks = vi.hoisted(() => ({ triggerDownload: vi.fn() }))
const messageMocks = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))

vi.mock('../utils/api', () => ({
  exportApi: apiMocks,
  triggerDownload: downloadMocks.triggerDownload,
}))

vi.mock('element-plus', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    ElMessage: { success: messageMocks.success, error: messageMocks.error },
  }
})

import BatchExportDialog from '../components/BatchExportDialog.vue'

const MB = 1024 * 1024

function preview(overrides = {}) {
  return {
    job_count: 2,
    exportable_count: 2,
    total_bytes: 2 * MB,
    total_size_desc: '2.0 MB',
    media_bytes: 0,
    limit_bytes: 2048 * MB,
    counts: { result: 2, subtitle: 1 },
    skipped: [],
    samples: ['01_2026-10-29_B站_第一集 解说_综合总结'],
    format: 'md',
    ...overrides,
  }
}

function mountDialog(jobs = [{ id: 'j1' }, { id: 'j2' }]) {
  return mount(BatchExportDialog, {
    props: { modelValue: false, jobs },
    global: { stubs: { teleport: true } },
  })
}

async function open(wrapper) {
  await wrapper.setProps({ modelValue: true })
  await flushPromises()
}

function submitButton(wrapper) {
  return wrapper.findAll('button').find((btn) => btn.text().includes('导出（'))
}

describe('BatchExportDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMocks.batchPreview.mockResolvedValue(preview())
    apiMocks.batch.mockResolvedValue({
      download_url: '/api/export/archive?path=x&name=y',
      filename: '第一集 解说等2篇_20261029.zip',
      included: 2,
      skipped: [],
    })
  })

  it('打开即预估，并显示体积、数量与文件夹样例', async () => {
    const wrapper = mountDialog()
    await open(wrapper)

    expect(apiMocks.batchPreview).toHaveBeenCalledTimes(1)
    expect(apiMocks.batchPreview.mock.calls[0][0]).toMatchObject({
      job_ids: ['j1', 'j2'],
      contents: ['result'],
      format: 'md',
    })
    expect(wrapper.text()).toContain('已选 2 项')
    expect(wrapper.text()).toContain('预计 2.0 MB')
    expect(wrapper.text()).toContain('01_2026-10-29_B站_第一集 解说_综合总结')
  })

  it('按钮只说真正会导出的数量（部分任务无内容时不虚报）', async () => {
    apiMocks.batchPreview.mockResolvedValue(preview({
      job_count: 2,
      exportable_count: 1,
      skipped: [{ job_id: 'j2', title: '第二集', reason: '无可用内容（缺：AI总结）' }],
    }))
    const wrapper = mountDialog()
    await open(wrapper)

    expect(submitButton(wrapper).text()).toContain('导出（1 项）')
    expect(wrapper.text()).toContain('将跳过：第二集')
  })

  it('提交时带勾选内容与格式，成功后触发下载并关闭', async () => {
    const wrapper = mountDialog()
    await open(wrapper)

    // 勾选「字幕文件」
    const checkboxes = wrapper.findAll('.export-content-item')
    const subtitle = checkboxes.find((item) => item.text().includes('字幕文件'))
    await subtitle.find('input').setValue(true)
    await flushPromises()

    await submitButton(wrapper).trigger('click')
    await flushPromises()

    expect(apiMocks.batch).toHaveBeenCalledTimes(1)
    expect(apiMocks.batch.mock.calls[0][0].contents).toContain('subtitle')
    expect(apiMocks.batch.mock.calls[0][0].confirm_large).toBe(false)
    expect(downloadMocks.triggerDownload).toHaveBeenCalledWith('/api/export/archive?path=x&name=y')
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual([false])
  })

  it('超媒体上限：未确认时按钮禁用，确认后才带 confirm_large 提交', async () => {
    apiMocks.batchPreview.mockResolvedValue(preview({ media_bytes: 3 * 1024 * MB }))
    const wrapper = mountDialog()
    await open(wrapper)

    expect(submitButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('超过单次打包上限')

    const confirm = wrapper.find('.export-confirm-large input')
    await confirm.setValue(true)
    await flushPromises()

    expect(submitButton(wrapper).attributes('disabled')).toBeUndefined()
    await submitButton(wrapper).trigger('click')
    await flushPromises()
    expect(apiMocks.batch.mock.calls[0][0].confirm_large).toBe(true)
  })

  it('预估失败时显示错误且不能导出', async () => {
    apiMocks.batchPreview.mockRejectedValue(new Error('后端不可用'))
    const wrapper = mountDialog()
    await open(wrapper)

    expect(wrapper.text()).toContain('后端不可用')
    expect(submitButton(wrapper).attributes('disabled')).toBeDefined()
  })

  it('切换内容会重新预估，并重置「仍然导出」确认', async () => {
    apiMocks.batchPreview.mockResolvedValue(preview({ media_bytes: 3 * 1024 * MB }))
    const wrapper = mountDialog()
    await open(wrapper)

    const confirm = wrapper.find('.export-confirm-large input')
    await confirm.setValue(true)
    expect(apiMocks.batchPreview).toHaveBeenCalledTimes(1)

    const audio = wrapper.findAll('.export-content-item').find((item) => item.text().includes('纯音频'))
    await audio.find('input').setValue(true)
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 300))
    await flushPromises()

    expect(apiMocks.batchPreview.mock.calls.length).toBeGreaterThan(1)
    const lastPayload = apiMocks.batchPreview.mock.calls.at(-1)[0]
    expect(lastPayload.contents).toContain('audio')
    expect(wrapper.find('.export-confirm-large input').element.checked).toBe(false)
  })
})
