import { describe, expect, it } from 'vitest'
import {
  DEFAULT_EXPORT_CONTENTS,
  buildBatchExportPayload,
  canSubmitExport,
  contentCount,
  exportPreviewText,
  isMediaOverLimit,
  skippedSummary,
} from '../utils/exportOptions'

const MB = 1024 * 1024

function preview(overrides = {}) {
  return {
    job_count: 3,
    exportable_count: 2,
    total_bytes: 100 * MB,
    total_size_desc: '100.0 MB',
    media_bytes: 0,
    limit_bytes: 2048 * MB,
    counts: { result: 2, subtitle: 1 },
    skipped: [],
    samples: [],
    ...overrides,
  }
}

describe('exportOptions', () => {
  it('默认只导结果', () => {
    expect(DEFAULT_EXPORT_CONTENTS).toEqual(['result'])
  })

  it('组请求体时复制数组，confirm_large 默认 false', () => {
    const ids = ['j1', 'j2']
    const payload = buildBatchExportPayload({ jobIds: ids, contents: ['result', 'subtitle'], format: 'md' })
    expect(payload).toEqual({
      job_ids: ['j1', 'j2'],
      contents: ['result', 'subtitle'],
      format: 'md',
      confirm_large: false,
    })
    payload.job_ids.push('j3')
    expect(ids).toEqual(['j1', 'j2'])
  })

  it('体积告警只看媒体字节，结果正文再大也不触发', () => {
    expect(isMediaOverLimit(preview({ media_bytes: 3 * 1024 * MB }))).toBe(true)
    expect(isMediaOverLimit(preview({ media_bytes: 0, total_bytes: 99 * 1024 * MB }))).toBe(false)
    expect(isMediaOverLimit(null)).toBe(false)
  })

  it('预估文案包含数量/体积/跳过', () => {
    expect(exportPreviewText(null)).toContain('正在估算')
    const text = exportPreviewText(preview({ skipped: [{ job_id: 'j9' }] }))
    expect(text).toContain('已选 3 项')
    expect(text).toContain('预计 100.0 MB')
    expect(text).toContain('可导出 2 项')
    expect(text).toContain('跳过 1 项')
  })

  it('内容数量读取 counts，缺省为 0', () => {
    expect(contentCount(preview(), 'result')).toBe(2)
    expect(contentCount(preview(), 'audio')).toBe(0)
    expect(contentCount(null, 'result')).toBe(0)
  })

  it('提交守卫：没内容/没预估/无可导任务都不行', () => {
    const base = { preview: preview(), contents: ['result'] }
    expect(canSubmitExport(base)).toBe(true)
    expect(canSubmitExport({ ...base, contents: [] })).toBe(false)
    expect(canSubmitExport({ ...base, preview: null })).toBe(false)
    expect(canSubmitExport({ ...base, preview: preview({ exportable_count: 0 }) })).toBe(false)
    expect(canSubmitExport({ ...base, submitting: true })).toBe(false)
  })

  it('超媒体上限必须二次确认才能提交', () => {
    const over = preview({ media_bytes: 3 * 1024 * MB })
    const base = { preview: over, contents: ['audio'] }
    expect(canSubmitExport(base)).toBe(false)
    expect(canSubmitExport({ ...base, confirmedLarge: true })).toBe(true)
  })

  it('跳过摘要最多列 3 个', () => {
    const skipped = ['a', 'b', 'c', 'd'].map((title) => ({ title }))
    expect(skippedSummary(preview({ skipped }))).toContain('a、b、c 等 4 项')
    expect(skippedSummary(preview())).toBe('')
  })
})
