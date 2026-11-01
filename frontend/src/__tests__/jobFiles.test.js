import { describe, it, expect } from 'vitest'
import {
  FILE_LABELS,
  EXPORT_FORMATS,
  buildJobFiles,
  filterJobFiles,
  jobFileDownloadUrl,
} from '../utils/jobFiles'

describe('buildJobFiles', () => {
  it('把 job.files 映射成可读行（含大写扩展名）', () => {
    const rows = buildJobFiles({
      result_md: 'D:/data/jobs/a/视频__summary.md',
      srt: 'D:/data/jobs/a/bilibili_subtitle.srt',
      audio: 'D:/data/jobs/a/视频.m4a',
    })
    expect(rows).toEqual([
      { key: 'result_md', path: 'D:/data/jobs/a/视频__summary.md', label: 'AI总结', ext: 'MD' },
      { key: 'srt', path: 'D:/data/jobs/a/bilibili_subtitle.srt', label: '字幕文件', ext: 'SRT' },
      { key: 'audio', path: 'D:/data/jobs/a/视频.m4a', label: '纯音频', ext: 'M4A' },
    ])
  })

  it('跳过空值与非字符串（历史任务里有 null 占位）', () => {
    const rows = buildJobFiles({ srt: '', txt: null, audio: 123, video: 'a.mp4' })
    expect(rows.map((r) => r.key)).toEqual(['video'])
  })

  it('未登记的键原样显示 key（不隐藏历史遗留产物）', () => {
    const rows = buildJobFiles({ legacy_thing: 'a.bin' })
    expect(rows[0].label).toBe('legacy_thing')
    expect(rows[0].ext).toBe('BIN')
  })

  it('入参非法时返回空数组而不是抛错', () => {
    expect(buildJobFiles(null)).toEqual([])
    expect(buildJobFiles(undefined)).toEqual([])
    expect(buildJobFiles('x')).toEqual([])
  })

  it('纯净/校正前原文也有中文名（此前落到 key 上）', () => {
    expect(FILE_LABELS.txt_clean).toBe('纯净文本')
    expect(FILE_LABELS.txt_raw).toBe('校正前原文')
  })
})

describe('filterJobFiles', () => {
  const rows = buildJobFiles({
    result_md: 'a.md', srt: 'a.srt', txt: 'a.txt', txt_clean: 'a_clean.txt', audio: 'a.m4a',
  })

  it('按输出素材勾选过滤，txt 组覆盖纯净版', () => {
    const out = filterJobFiles(rows, ['result_md', 'txt'])
    expect(out.map((r) => r.key)).toEqual(['result_md', 'txt', 'txt_clean'])
  })

  it('★ 不传 outputOptions 时不过滤（详情页要看真实产出的全部素材）', () => {
    expect(filterJobFiles(rows, null)).toHaveLength(5)
    expect(filterJobFiles(rows, undefined)).toHaveLength(5)
  })

  it('未登记键始终展示，不静默隐藏', () => {
    const withLegacy = [...rows, { key: 'legacy', path: 'x.bin', label: 'legacy', ext: 'BIN' }]
    const out = filterJobFiles(withLegacy, ['srt'])
    expect(out.map((r) => r.key)).toEqual(['srt', 'legacy'])
  })
})

describe('EXPORT_FORMATS', () => {
  it('覆盖后端支持的四种导出格式，且都带「导出」前缀', () => {
    // 统一「下载」下拉里素材与导出混在一起，不带前缀会与「AI总结 (MD)」这类素材项混淆
    expect(EXPORT_FORMATS.map((f) => f.format)).toEqual(['docx', 'pdf', 'html', 'txt'])
    for (const f of EXPORT_FORMATS) expect(f.label.startsWith('导出')).toBe(true)
  })
})

describe('jobFileDownloadUrl', () => {
  const file = { key: 'srt', path: 'D:/data/a.srt', label: '字幕文件', ext: 'SRT' }

  it('带 job_id + label 时后端才给可读下载名', () => {
    const url = jobFileDownloadUrl(file, 'job-1')
    expect(url.startsWith('/api/download/file?')).toBe(true)
    expect(url).toContain('job_id=job-1')
    expect(url).toContain(`label=${encodeURIComponent('字幕文件')}`)
    expect(url).toContain(`path=${encodeURIComponent('D:/data/a.srt')}`)
  })

  it('缺 path 返回空串（调用方据此跳过，不发无效请求）', () => {
    expect(jobFileDownloadUrl({ label: 'x' }, 'j')).toBe('')
    expect(jobFileDownloadUrl(null, 'j')).toBe('')
  })
})
