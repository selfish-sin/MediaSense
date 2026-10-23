import { describe, it, expect } from 'vitest'
import {
  chainLabel,
  fairSliceSeconds,
  httpLevelCount,
  keySourceLabel,
  providerStateTag,
  testResultSummary,
  worstCaseSeconds,
} from '../utils/webSearchConfig'

describe('chainLabel', () => {
  it('按后端返回的顺序渲染，不自己重排', () => {
    expect(chainLabel(['tavily', 'ollama'])).toBe('Tavily → Ollama')
  })

  it('空链路给出可行动文案（不是空白）', () => {
    expect(chainLabel([])).toBe('当前没有可用的搜索后端')
    expect(chainLabel(null)).toBe('当前没有可用的搜索后端')
  })

  it('未知 key 原样显示，不吞掉', () => {
    expect(chainLabel(['bing'])).toBe('bing')
  })
})

describe('providerStateTag', () => {
  const base = { key: 'ollama', enabled: true, has_key: true }

  it('正常参与检索', () => {
    expect(providerStateTag(base)).toEqual({ text: '参与检索', type: 'success' })
  })

  it('停用优先于未配 Key（停用了就不该催用户填 Key）', () => {
    expect(providerStateTag({ ...base, enabled: false }).text).toBe('已停用')
  })

  it('启用但没 Key → 未配置', () => {
    expect(providerStateTag({ ...base, has_key: false })).toEqual(
      { text: '未配置 Key', type: 'warning' })
  })
})

describe('keySourceLabel', () => {
  it('四种来源各自有别，未知值不装懂', () => {
    expect(keySourceLabel('db')).toBe('页面配置')
    expect(keySourceLabel('env')).toBe('环境变量')
    expect(keySourceLabel('config')).toBe('config.py')
    expect(keySourceLabel('')).toBe('未配置')
    expect(keySourceLabel('weird')).toBe('未配置')
  })
})

describe('预算说明', () => {
  it('关闭预算时不给上限（null，UI 会说明"可能很久"）', () => {
    expect(worstCaseSeconds(0)).toBeNull()
    expect(worstCaseSeconds(null)).toBeNull()
    expect(fairSliceSeconds(0, 3)).toBeNull()
  })

  it('公平切片 = 预算 ÷ HTTP 级数，且不低于 3s 的最小切片', () => {
    expect(fairSliceSeconds(25, 3)).toBeCloseTo(8.33, 1)
    expect(fairSliceSeconds(10, 4)).toBe(3)
  })

  it('没有参与级数时不算切片（避免除零给出假精确值）', () => {
    expect(fairSliceSeconds(25, 0)).toBeNull()
  })

  it('最坏等待 = 预算 + 兜底预留（DDGS 允许超预算）', () => {
    expect(worstCaseSeconds(25, 12)).toBe(37)
    expect(worstCaseSeconds(25, 0)).toBe(25)
  })

  it('DDGS 不计入切片分母：它走独立预留，算进去会让前三级各少拿一份', () => {
    expect(httpLevelCount(['ollama', 'tavily', 'firecrawl', 'ddgs'])).toBe(3)
    expect(httpLevelCount(['ollama'])).toBe(1)
    expect(httpLevelCount([])).toBe(0)
    expect(httpLevelCount(null)).toBe(0)
  })
})

describe('testResultSummary', () => {
  it('成功要带来源数与耗时', () => {
    const s = testResultSummary({ ok: true, provider: 'tavily', sources: [{}, {}], elapsed: 1.2 })
    expect(s.type).toBe('success')
    expect(s.title).toContain('Tavily')
    expect(s.title).toContain('2 条')
    expect(s.title).toContain('1.2s')
  })

  it('失败要说失败并带耗时', () => {
    const s = testResultSummary({ ok: false, provider: 'ollama', elapsed: 20, error: '超时' })
    expect(s.type).toBe('error')
    expect(s.title).toContain('20s')
  })

  it('空结果不算失败（0 条 ≠ 连不上）', () => {
    expect(testResultSummary({ ok: false, error: '' }).type).toBe('warning')
  })
})
