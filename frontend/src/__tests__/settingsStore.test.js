import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const apiMocks = vi.hoisted(() => ({ status: vi.fn() }))

vi.mock('../utils/api', () => ({
  summaryApi: { deepConfig: vi.fn() },
  asrApi: { status: apiMocks.status },
}))

import { useSettingsStore } from '../stores/settingsStore'
import { summaryApi } from '../utils/api'

describe('settingsStore 默认转录引擎（消费后端 recommended_engine）', () => {
  let consoleSpy

  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    vi.clearAllMocks()
    consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    consoleSpy.mockRestore()
  })

  it('免费优先：免费引擎可用时默认引擎落 cloud_free（不再强制 local）', async () => {
    apiMocks.status.mockResolvedValue({
      cloud_configured: true, free_configured: true, firered_ready: false,
      recommended_engine: 'cloud_free', model: 'mimo',
    })
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    expect(store.advancedOptions.transcribe_engine).toBe('cloud_free')
    expect(store.freeCloudAvailable).toBe(true)
  })

  it('仅配置免费档：默认 cloud_free', async () => {
    apiMocks.status.mockResolvedValue({
      cloud_configured: false, free_configured: true, firered_ready: false,
      recommended_engine: 'cloud_free',
    })
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    expect(store.advancedOptions.transcribe_engine).toBe('cloud_free')
  })

  it('云端全不可用：按推荐落 local', async () => {
    apiMocks.status.mockResolvedValue({
      cloud_configured: false, free_configured: false, firered_ready: false,
      recommended_engine: 'local',
    })
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    expect(store.advancedOptions.transcribe_engine).toBe('local')
  })

  it('用户已手选引擎（firered）：不被推荐覆盖', async () => {
    const store = useSettingsStore()
    store.touchEngine()
    store.advancedOptions.transcribe_engine = 'firered'
    apiMocks.status.mockResolvedValue({
      cloud_configured: true, free_configured: true, firered_ready: true,
      recommended_engine: 'cloud_free',
    })
    await store.loadCloudAsrStatus()
    expect(store.advancedOptions.transcribe_engine).toBe('firered')
  })

  it('用户主动选了付费档 cloud：状态刷新也不被推荐覆盖', async () => {
    const store = useSettingsStore()
    store.touchEngine()
    store.advancedOptions.transcribe_engine = 'cloud'
    apiMocks.status.mockResolvedValue({
      cloud_configured: true, free_configured: true, firered_ready: false,
      recommended_engine: 'cloud_free',
    })
    await store.loadCloudAsrStatus()
    expect(store.advancedOptions.transcribe_engine).toBe('cloud')
  })

  it('引擎占位值是免费档（不是付费 cloud）', () => {
    const store = useSettingsStore()
    expect(store.advancedOptions.transcribe_engine).toBe('cloud_free')
  })

  it('旧后端缺 recommended_engine 字段：保持占位（免费档），不误降 local 也不落付费档', async () => {
    apiMocks.status.mockResolvedValue({
      cloud_configured: true, free_configured: false, firered_ready: false,
    })
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    expect(store.advancedOptions.transcribe_engine).toBe('cloud_free')
  })

  it('status 请求失败：保守落 local 兜底', async () => {
    apiMocks.status.mockRejectedValue(new Error('Network Error'))
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    expect(store.advancedOptions.transcribe_engine).toBe('local')
  })
})

describe('settingsStore 任务目标/字幕来源映射（仅生成字幕模式）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  it('默认：jobGoal=summary、subtitleSource=auto', () => {
    const store = useSettingsStore()
    expect(store.jobGoal).toBe('summary')
    expect(store.subtitleSource).toBe('auto')
  })

  it('jobGoal 切 subtitle_only → doSummary 同步为 false（提交 payload 复用既有字段）', () => {
    const store = useSettingsStore()
    store.jobGoal = 'subtitle_only'
    expect(store.doSummary).toBe(false)
    expect(store.jobGoal).toBe('subtitle_only')
  })

  it('jobGoal 切回 summary → doSummary 恢复 true', () => {
    const store = useSettingsStore()
    store.doSummary = false
    expect(store.jobGoal).toBe('subtitle_only')
    store.jobGoal = 'summary'
    expect(store.doSummary).toBe(true)
  })

  it('subtitleSource=transcribe → force_transcribe=true（跳过平台字幕直接转录）', () => {
    const store = useSettingsStore()
    store.subtitleSource = 'transcribe'
    expect(store.advancedOptions.force_transcribe).toBe(true)
    expect(store.subtitleSource).toBe('transcribe')
  })

  it('subtitleSource=auto → force_transcribe=false（优先平台字幕，拿不到回退转录）', () => {
    const store = useSettingsStore()
    store.advancedOptions.force_transcribe = true
    expect(store.subtitleSource).toBe('transcribe')
    store.subtitleSource = 'auto'
    expect(store.advancedOptions.force_transcribe).toBe(false)
  })
})

// ── 2026-10-18：后端缩减档位后，本地自定义配方里的失效键要清掉 ──
describe('settingsStore 本地自定义配方清理', () => {
  const DIMS = {
    mode: { modules: [{ key: 'general' }, { key: 'tcm' }] },
    output: { modules: [{ key: 'summary' }, { key: 'chapters' }] },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    vi.clearAllMocks()
    vi.spyOn(console, 'warn').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('清掉已下线档位，保留配方本身与仍存在的键，并写回 localStorage', async () => {
    localStorage.setItem('yt_tool_user_recipes', JSON.stringify([
      { key: 'usr_a', name: 'A', dimensions: { output: 'qa', mode: 'general' } },
    ]))
    summaryApi.deepConfig.mockResolvedValue({ dimensions: DIMS, recipes: [], defaults: {} })

    const store = useSettingsStore()
    await store.loadDeepConfig()

    expect(store.userRecipes).toHaveLength(1)                       // 配方不整条丢
    expect(store.userRecipes[0].dimensions).toEqual({ mode: 'general' })  // qa 已删
    expect(JSON.parse(localStorage.getItem('yt_tool_user_recipes'))[0].dimensions)
      .toEqual({ mode: 'general' })
  })

  it('没有失效键时不写回 localStorage', async () => {
    localStorage.setItem('yt_tool_user_recipes', JSON.stringify([
      { key: 'usr_b', name: 'B', dimensions: { output: 'chapters', mode: 'tcm' } },
    ]))
    summaryApi.deepConfig.mockResolvedValue({ dimensions: DIMS, recipes: [], defaults: {} })

    const store = useSettingsStore()
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    await store.loadDeepConfig()

    expect(store.userRecipes[0].dimensions).toEqual({ output: 'chapters', mode: 'tcm' })
    expect(setItem).not.toHaveBeenCalledWith('yt_tool_user_recipes', expect.anything())
  })
})

describe('settingsStore 配置加载失败可见（U6）', () => {
  let consoleSpy

  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    vi.clearAllMocks()
    consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    consoleSpy.mockRestore()
  })

  it('deepConfig 失败：configError 带原因（页面据此提示而不是显示成默认值）', async () => {
    summaryApi.deepConfig.mockRejectedValue(new Error('Network Error'))
    const store = useSettingsStore()
    await store.loadDeepConfig()
    expect(store.configError).toBe('Network Error')
  })

  it('deepConfig 成功：清空上一次的 configError', async () => {
    summaryApi.deepConfig.mockRejectedValueOnce(new Error('Network Error'))
    const store = useSettingsStore()
    await store.loadDeepConfig()
    expect(store.configError).toBe('Network Error')

    summaryApi.deepConfig.mockResolvedValue({ dimensions: {}, recipes: [], defaults: {} })
    await store.loadDeepConfig()
    expect(store.configError).toBe('')
  })

  it('ASR 状态失败：asrStatusError 可见，且引擎保守落 local', async () => {
    apiMocks.status.mockRejectedValue(new Error('Network Error'))
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    expect(store.asrStatusError).toBe('Network Error')
    expect(store.advancedOptions.transcribe_engine).toBe('local')
  })

  it('ASR 状态成功：清空 asrStatusError', async () => {
    apiMocks.status.mockRejectedValueOnce(new Error('Network Error'))
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    apiMocks.status.mockResolvedValue({ recommended_engine: 'cloud_free' })
    await store.loadCloudAsrStatus()
    expect(store.asrStatusError).toBe('')
  })
})
