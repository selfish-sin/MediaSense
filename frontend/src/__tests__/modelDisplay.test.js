import { describe, it, expect } from 'vitest'
import { effectiveModelKey, modelDisplayName, modelKeyLabel } from '../utils/modelDisplay'

const MODELS = [
  { key: 'gemini-3-8-flash-high', engine: '随想', name: 'gemini-4-argon-thinking' },
  { key: 'gpt-6-astra', engine: '浮生云算', name: 'gpt-6.1-sol' },
  { key: 'no-engine', engine: '', name: '裸名称' },
]

describe('modelDisplayName', () => {
  it('有引擎时显示「引擎-名称」', () => {
    expect(modelDisplayName(MODELS[0])).toBe('随想-gemini-4-argon-thinking')
  })

  it('无引擎时只显示名称', () => {
    expect(modelDisplayName(MODELS[2])).toBe('裸名称')
  })

  it('空对象返回空串', () => {
    expect(modelDisplayName(null)).toBe('')
    expect(modelDisplayName({})).toBe('')
  })
})

describe('modelKeyLabel', () => {
  it('按 key 查到配置时返回「引擎-名称」', () => {
    expect(modelKeyLabel(MODELS, 'gpt-6-astra')).toBe('浮生云算-gpt-6.1-sol')
  })

  it('模型已删除时退回 key 本身（不能显示空白）', () => {
    expect(modelKeyLabel(MODELS, 'deleted-model')).toBe('deleted-model')
  })

  it('空 key / 空列表安全', () => {
    expect(modelKeyLabel(MODELS, '')).toBe('')
    expect(modelKeyLabel(null, 'x')).toBe('x')
  })
})

describe('effectiveModelKey', () => {
  it('兜底成功时取链里最后一个成功的模型', () => {
    const chain = [
      { model: 'primary', ok: false, reason: 'HTTP 503' },
      { model: 'fallback', ok: true, reason: '' },
    ]
    expect(effectiveModelKey(chain, 'primary')).toBe('fallback')
  })

  it('无链时用任务记录的模型', () => {
    expect(effectiveModelKey(null, 'primary')).toBe('primary')
    expect(effectiveModelKey([], 'primary')).toBe('primary')
  })

  it('链里全失败也没有成功项时退回请求模型', () => {
    const chain = [{ model: 'primary', ok: false, reason: 'HTTP 500' }]
    expect(effectiveModelKey(chain, 'primary')).toBe('primary')
  })

  it('空请求模型返回空串（调用方回退成占位符）', () => {
    expect(effectiveModelKey(null, '')).toBe('')
  })
})
