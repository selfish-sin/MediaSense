import { describe, it, expect } from 'vitest'
import { HISTORY_ROOT, inHistoryDomain, resolveHistoryMenuTarget } from '../utils/navMemory'

describe('inHistoryDomain', () => {
  it('列表页与结果详情页属于历史域', () => {
    expect(inHistoryDomain('/history')).toBe(true)
    expect(inHistoryDomain('/result/job-1')).toBe(true)
  })

  it('其它菜单/工作台不属于历史域', () => {
    expect(inHistoryDomain('/')).toBe(false)
    expect(inHistoryDomain('/models')).toBe(false)
    expect(inHistoryDomain('/templates')).toBe(false)
    expect(inHistoryDomain('/results')).toBe(false)
    expect(inHistoryDomain('')).toBe(false)
    expect(inHistoryDomain(undefined)).toBe(false)
  })
})

describe('resolveHistoryMenuTarget', () => {
  it('已在历史域内点历史 → 回列表（唯一的离开入口）', () => {
    expect(resolveHistoryMenuTarget('/result/job-1', '/result/job-1')).toBe(HISTORY_ROOT)
    expect(resolveHistoryMenuTarget('/history', '/history')).toBe(HISTORY_ROOT)
  })

  it('从别的菜单点历史 → 回到上次停留的那篇详情', () => {
    expect(resolveHistoryMenuTarget('/models', '/result/job-1')).toBe('/result/job-1')
  })

  it('从别的菜单点历史且上次停在列表 → 回列表', () => {
    expect(resolveHistoryMenuTarget('/models', '/history')).toBe(HISTORY_ROOT)
  })

  it('没有记忆（首次访问）→ 回列表', () => {
    expect(resolveHistoryMenuTarget('/models', '')).toBe(HISTORY_ROOT)
  })

  it('记忆不是历史域路径（脏数据）→ 回列表', () => {
    expect(resolveHistoryMenuTarget('/models', '/models')).toBe(HISTORY_ROOT)
  })

  it('记忆带 query 时原样带回', () => {
    expect(resolveHistoryMenuTarget('/', '/result/job-1?tab=transcript')).toBe('/result/job-1?tab=transcript')
  })
})
