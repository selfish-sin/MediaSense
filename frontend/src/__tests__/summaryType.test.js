import { describe, it, expect } from 'vitest'
import { summaryTypeLabel } from '../utils/summaryType'

describe('summaryTypeLabel', () => {
  it('遗留键映射成中文名', () => {
    expect(summaryTypeLabel('summary')).toBe('综合总结')
    expect(summaryTypeLabel('chapter')).toBe('章节总结')
    expect(summaryTypeLabel('mindmap')).toBe('思维导图')
    expect(summaryTypeLabel('deep_research')).toBe('深度研究')
  })

  it('未知键原样返回（不吞掉信息）', () => {
    expect(summaryTypeLabel('usr_recipe_42')).toBe('usr_recipe_42')
  })

  it('空值回退占位符', () => {
    expect(summaryTypeLabel('')).toBe('-')
    expect(summaryTypeLabel(null)).toBe('-')
    expect(summaryTypeLabel(undefined)).toBe('-')
  })
})
