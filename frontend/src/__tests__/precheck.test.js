import { describe, it, expect } from 'vitest'
import {
  buildPrecheckPayload,
  canSubmit,
  configFingerprint,
  describePrecheck,
  evaluatePrecheck,
  summarizePrecheck,
} from '../utils/precheck'

const DIMS = { role: 'general', output: 'summary' }

describe('buildPrecheckPayload', () => {
  it('只在有正数 text_chars 时带上字数', () => {
    expect(buildPrecheckPayload({ dimensions: DIMS }).text_chars).toBeUndefined()
    expect(buildPrecheckPayload({ dimensions: DIMS, textChars: 0 }).text_chars).toBeUndefined()
    expect(buildPrecheckPayload({ dimensions: DIMS, textChars: 4200.7 }).text_chars).toBe(4200)
  })

  it('复制 dimensions，避免调用方对象被后续修改', () => {
    const payload = buildPrecheckPayload({ dimensions: DIMS })
    payload.dimensions.output = 'chapters'
    expect(DIMS.output).toBe('summary')
  })
})

describe('configFingerprint', () => {
  it('维度顺序不影响指纹', () => {
    const a = configFingerprint({ dimensions: { role: 'general', output: 'summary' }, model: 'm' })
    const b = configFingerprint({ dimensions: { output: 'summary', role: 'general' }, model: 'm' })
    expect(a).toBe(b)
  })

  it('维度/模型/字数任一变化都会让指纹变化', () => {
    const base = configFingerprint({ dimensions: DIMS, model: 'm' })
    expect(configFingerprint({ dimensions: { ...DIMS, role: 'academic' }, model: 'm' })).not.toBe(base)
    expect(configFingerprint({ dimensions: DIMS, model: 'n' })).not.toBe(base)
    expect(configFingerprint({ dimensions: DIMS, model: 'm', textChars: 10 })).not.toBe(base)
  })
})

describe('evaluatePrecheck', () => {
  const report = {
    ok: true,
    items: [
      { level: 'warn', code: 'tcm_vs_standard', message: '冲突' },
      { level: 'info', code: 'cost_unknown', message: '成本未知' },
      { level: 'info', code: 'custom_unknown_level', message: '未知等级' },
    ],
  }

  it('拆出 block / warn / 其余', () => {
    const result = evaluatePrecheck(report)
    expect(result.blocking).toHaveLength(0)
    expect(result.warnings).toHaveLength(1)
    expect(result.infos).toHaveLength(2)
    expect(result.needsConfirm).toBe(true)
  })

  it('ok=false 即使没有 block 条目也不放行', () => {
    expect(canSubmit({ ok: false, items: [] })).toBe(false)
    expect(evaluatePrecheck({ ok: false, items: [] }).blocked).toBe(true)
  })

  it('空报告按可用处理但不要求确认', () => {
    const result = evaluatePrecheck({ ok: true, items: [] })
    expect(result.available).toBe(true)
    expect(result.needsConfirm).toBe(false)
  })

  it('报告缺失时视为不可用', () => {
    expect(evaluatePrecheck(null).available).toBe(false)
  })
})

describe('文案', () => {
  const report = {
    ok: false,
    items: [
      { level: 'block', message: '输出形态不存在', location: 'output.x', action: '重新选择' },
    ],
  }

  it('摘要取第一条问题', () => {
    expect(summarizePrecheck(report)).toBe('输出形态不存在')
    expect(summarizePrecheck({ ok: true, items: [] })).toBe('预检通过')
  })

  it('详情包含位置与建议', () => {
    const text = describePrecheck(report)
    expect(text).toContain('（output.x）')
    expect(text).toContain('建议：重新选择')
  })
})
