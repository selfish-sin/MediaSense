import { describe, it, expect } from 'vitest'
import {
  HISTORY_ROOT,
  inHistoryDomain,
  resolveHistoryMenuTarget,
  historyMenuJumpState,
  isHistoryMenuJump,
  resolveResultBackTarget,
} from '../utils/navMemory'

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

describe('historyMenuJumpState / isHistoryMenuJump', () => {
  it('标记只带一个来源键，不污染路由本身', () => {
    const state = historyMenuJumpState()
    expect(state).toEqual({ fromHistoryMenu: true })
    expect(isHistoryMenuJump(state)).toBe(true)
  })

  it('普通 history.state（vue-router 自带字段）不算记忆跳转', () => {
    expect(isHistoryMenuJump({ back: '/', current: '/result/job-1', position: 3 })).toBe(false)
    expect(isHistoryMenuJump(null)).toBe(false)
    expect(isHistoryMenuJump(undefined)).toBe(false)
  })
})

describe('resolveResultBackTarget（结果页「返回」）', () => {
  it('侧栏「历史记录」记忆跳转进来的 → 回列表（不能 back 回菜单页）', () => {
    expect(resolveResultBackTarget({
      back: '/', current: '/result/job-1', position: 5, ...historyMenuJumpState(),
    })).toEqual({ type: 'push', path: HISTORY_ROOT })
  })

  it('从列表/别的详情正常进来的 → 真的返回上一页', () => {
    expect(resolveResultBackTarget({ back: '/history', current: '/result/job-1' })).toEqual({ type: 'back' })
  })

  it('从工作台批量面板打开的（上一页是工作台）→ 真的返回工作台', () => {
    expect(resolveResultBackTarget({ back: '/', current: '/result/job-1' })).toEqual({ type: 'back' })
  })

  it('深链/刷新进来（没有应用内上一页）→ 回列表，不能把用户甩出应用', () => {
    expect(resolveResultBackTarget({ back: null, current: '/result/job-1' })).toEqual({ type: 'push', path: HISTORY_ROOT })
    expect(resolveResultBackTarget(null)).toEqual({ type: 'push', path: HISTORY_ROOT })
  })
})
