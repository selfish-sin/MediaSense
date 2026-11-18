import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import QualityStrip from '../components/QualityStrip.vue'
import { buildQualityStrip, qualityLabel } from '../utils/qualityStatus'

const stubs = {
  'el-icon': { template: '<i class="stub-icon"><slot /></i>' },
  'el-button': {
    props: ['link', 'type'],
    template: '<button class="stub-button" @click="$emit(\'click\')"><slot /></button>',
  },
  'el-popover': {
    template: '<span class="stub-popover"><slot /><slot name="reference" /></span>',
  },
}

function mountWith(job) {
  return mount(QualityStrip, { props: { job }, global: { stubs } })
}

describe('buildQualityStrip', () => {
  it('complete / unrecorded / 无任务都不显示', () => {
    expect(buildQualityStrip({ quality_state: 'complete' }).visible).toBe(false)
    expect(buildQualityStrip({ quality_state: 'unrecorded' }).visible).toBe(false)
    expect(buildQualityStrip(null).visible).toBe(false)
  })

  it('review 用后端摘要并给出可执行动作', () => {
    const strip = buildQualityStrip({
      quality_state: 'review',
      quality_summary: '需复核：2 个校正块回退原文',
      quality_gaps: [{ detail: '第 2 块回退原文' }],
      quality_primary_action: 'review_transcript',
      quality_primary_action_label: '查看校正回退块',
    })
    expect(strip.visible).toBe(true)
    expect(strip.tone).toBe('warn')
    expect(strip.text).toContain('回退原文')
    expect(strip.action).toBe('review_transcript')
    expect(strip.details).toEqual(['第 2 块回退原文'])
  })

  it('未落地的块级重试只提示、不给按钮', () => {
    const strip = buildQualityStrip({
      quality_state: 'review',
      quality_primary_action: 'retry_correction_units',
    })
    expect(strip.action).toBe('')
    expect(strip.hint).toBe('重试回退的校正块')
  })

  it('failed 用 error 色调', () => {
    expect(buildQualityStrip({ quality_state: 'failed' }).tone).toBe('error')
  })

  it('列表标签对 unrecorded 返回空串', () => {
    expect(qualityLabel({ quality_state: 'unrecorded' })).toBe('')
    expect(qualityLabel({ quality_state: 'partial' })).toBe('部分完成')
  })
})

describe('QualityStrip 组件', () => {
  it('complete 不渲染任何元素', () => {
    const wrapper = mountWith({ quality_state: 'complete' })
    expect(wrapper.find('.quality-strip').exists()).toBe(false)
  })

  it('review 渲染摘要与动作按钮，点击抛出 action', async () => {
    const wrapper = mountWith({
      quality_state: 'review',
      quality_summary: '需复核：1 个校正块回退原文',
      quality_primary_action: 'review_transcript',
      quality_primary_action_label: '查看校正回退块',
    })
    expect(wrapper.find('.quality-strip').exists()).toBe(true)
    expect(wrapper.text()).toContain('回退原文')
    await wrapper.find('.stub-button').trigger('click')
    expect(wrapper.emitted('action')[0]).toEqual(['review_transcript'])
  })

  it('无动作时显示提示而非按钮', () => {
    const wrapper = mountWith({
      quality_state: 'partial',
      quality_primary_action: 'retry_failed_units',
      quality_summary: '部分完成：1 个内容单元失败',
    })
    expect(wrapper.find('.stub-button').exists()).toBe(false)
    expect(wrapper.text()).toContain('仅重试失败单元')
  })
})
