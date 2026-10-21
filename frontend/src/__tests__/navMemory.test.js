import { describe, it, expect } from 'vitest'
import { HISTORY_ROOT, inHistoryDomain, resolveResultBackTarget } from '../utils/navMemory'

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

describe('resolveResultBackTarget（结果页「返回」）', () => {
  it('从列表/别的详情正常进来的 → 真的返回上一页', () => {
    expect(resolveResultBackTarget({ back: '/history', current: '/result/job-1' })).toEqual({ type: 'back' })
  })

  it('从工作台批量面板打开的（上一页是工作台）→ 真的返回工作台', () => {
    expect(resolveResultBackTarget({ back: '/', current: '/result/job-1' })).toEqual({ type: 'back' })
  })

  it('深链/刷新进来（没有应用内上一页）→ 回列表，不能把用户甩出应用', () => {
    expect(resolveResultBackTarget({ back: null, current: '/result/job-1' })).toEqual({ type: 'push', path: HISTORY_ROOT })
    expect(resolveResultBackTarget(null)).toEqual({ type: 'push', path: HISTORY_ROOT })
    expect(resolveResultBackTarget({ current: '/result/job-1' })).toEqual({ type: 'push', path: HISTORY_ROOT })
  })
})
