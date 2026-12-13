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

describe('settingsStore 配方管理（内置可改/可删/可排序）', () => {
  const DIMS = {
    mode: { modules: [{ key: 'general' }, { key: 'tcm' }] },
    output: { modules: [{ key: 'summary' }, { key: 'chapters' }, { key: 'case_review' }] },
  }
  const BUILTINS = [
    { key: 'general_summary', name: '通用总结', desc: '', dimensions: { mode: 'general', output: 'summary' } },
    { key: 'tcm_lecture', name: '中医讲堂', desc: '', dimensions: { mode: 'tcm', output: 'chapters' } },
    { key: 'close_reading', name: '原片精读', desc: '', dimensions: { mode: 'general', output: 'summary' } },
  ]

  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    vi.clearAllMocks()
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    summaryApi.deepConfig.mockResolvedValue({ dimensions: DIMS, recipes: BUILTINS, defaults: {} })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('编辑内置配方就地更新：key 不变、数量不变、不新增 usr_ 配方', async () => {
    const store = useSettingsStore()
    await store.loadDeepConfig()
    store.saveRecipe({
      key: 'general_summary',
      name: '我的通用',
      desc: '改过的',
      dimensions: { mode: 'tcm', output: 'chapters' },
    })

    expect(store.recipes).toHaveLength(3)
    expect(store.userRecipes).toHaveLength(0)
    const recipe = store.recipes.find((r) => r.key === 'general_summary')
    expect(recipe.name).toBe('我的通用')
    expect(recipe.dimensions).toEqual({ mode: 'tcm', output: 'chapters' })
    const saved = JSON.parse(localStorage.getItem('yt_tool_builtin_recipe_overrides'))
    expect(saved.general_summary.name).toBe('我的通用')
  })

  it('删除内置后可从列表消失，恢复内置后回到原排序位置', async () => {
    const store = useSettingsStore()
    await store.loadDeepConfig()
    store.moveRecipe('close_reading', -1)          // general, close, tcm
    store.deleteRecipe('tcm_lecture')
    expect(store.recipes.map((r) => r.key)).toEqual(['general_summary', 'close_reading'])

    store.resetBuiltinRecipes()
    expect(store.recipes.map((r) => r.key))
      .toEqual(['general_summary', 'close_reading', 'tcm_lecture'])
  })

  it('上移/下移改变顺序并写回 localStorage', async () => {
    const store = useSettingsStore()
    await store.loadDeepConfig()
    expect(store.recipes.map((r) => r.key))
      .toEqual(['general_summary', 'tcm_lecture', 'close_reading'])

    store.moveRecipe('close_reading', -1)
    expect(store.recipes.map((r) => r.key))
      .toEqual(['general_summary', 'close_reading', 'tcm_lecture'])
    expect(JSON.parse(localStorage.getItem('yt_tool_recipe_order')))
      .toEqual(['general_summary', 'close_reading', 'tcm_lecture'])

    store.moveRecipe('general_summary', -1)       // 到顶后再上移：no-op
    expect(store.recipes[0].key).toBe('general_summary')
  })

  it('内置覆盖里的失效档位在加载时清理并写回', async () => {
    localStorage.setItem('yt_tool_builtin_recipe_overrides', JSON.stringify({
      general_summary: { name: '改', desc: '', dimensions: { output: 'qa', mode: 'tcm' } },
    }))
    const store = useSettingsStore()
    await store.loadDeepConfig()

    const recipe = store.recipes.find((r) => r.key === 'general_summary')
    // 覆盖里的 qa 被移除后，回落到内置基础值 output=summary
    expect(recipe.dimensions).toEqual({ mode: 'tcm', output: 'summary' })
    expect(JSON.parse(localStorage.getItem('yt_tool_builtin_recipe_overrides'))
      .general_summary.dimensions).toEqual({ mode: 'tcm' })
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

  it('云端 provider 画像：暴露生效 provider 名/key 与全部 provider（备选可见）', async () => {
    apiMocks.status.mockResolvedValue({
      cloud_configured: true, free_configured: true, firered_ready: false,
      recommended_engine: 'cloud_free',
      provider_name: '小米 MiMo-ASR（付费）',
      free_provider_name: '硅基流动 XingChen（免费）',
      cloud_provider_key: 'mimo',
      free_provider_key: 'xingchen',
      providers: [
        { key: 'mimo', name: '小米 MiMo-ASR（付费）', engine: 'cloud', enabled: true, configured: true, sort_order: 10 },
        { key: 'stepfun3', name: '阶跃 StepAudio 3 Max', engine: 'cloud', enabled: true, configured: true, sort_order: 30 },
      ],
    })
    const store = useSettingsStore()
    await store.loadCloudAsrStatus()
    expect(store.cloudAsrProviderName).toBe('小米 MiMo-ASR（付费）')
    expect(store.freeAsrProviderName).toBe('硅基流动 XingChen（免费）')
    expect(store.cloudProviderKey).toBe('mimo')
    expect(store.asrProviders.map((p) => p.key)).toEqual(['mimo', 'stepfun3'])
  })

  it('ASR 状态失败：清空 provider 画像，不留上一次的假就绪', async () => {
    apiMocks.status.mockRejectedValue(new Error('Network Error'))
    const store = useSettingsStore()
    store.asrProviders = [{ key: 'stale' }]
    store.cloudAsrProviderName = '已删掉的 provider'
    await store.loadCloudAsrStatus()
    expect(store.asrProviders).toEqual([])
    expect(store.cloudAsrProviderName).toBe('')
    expect(store.cloudProviderKey).toBe('')
    expect(store.freeCloudAvailable).toBe(false)
  })
})

// ── 工作台偏好（U9，2026-11-02）──
const PREFS_KEY = 'mediasense_workbench_prefs'

function mockDeepConfig() {
  summaryApi.deepConfig.mockResolvedValue({
    dimensions: {
      role: { modules: [{ key: 'general' }, { key: 'academic' }] },
      word_count: { modules: [{ key: '3000' }, { key: '5000' }] },
    },
    recipes: [],
    defaults: { role: 'general', word_count: '3000' },
  })
  apiMocks.status.mockResolvedValue({ recommended_engine: 'cloud_free' })
}

describe('settingsStore 工作台偏好持久化（U9）', () => {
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

  it('初始化时在后端 defaults 之上恢复偏好（维度/目标/素材/模型）', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({
      selectedDimensions: { role: 'academic', word_count: '5000' },
      doSummary: false,
      outputOptions: ['srt', 'txt'],
      selectedModel: 'x-model',
      modelChoiceExplicit: true,
      selectedSummaryType: 'chapters',
    }))
    mockDeepConfig()
    const store = useSettingsStore()
    await store.init()

    expect(store.selectedDimensions.role).toBe('academic')
    expect(store.selectedDimensions.word_count).toBe('5000')
    expect(store.doSummary).toBe(false)
    expect(store.outputOptions).toEqual(['srt', 'txt'])
    expect(store.selectedModel).toBe('x-model')
    expect(store.selectedSummaryType).toBe('chapters')
  })

  it('自动填入的默认模型不钉死：旧偏好无显式标记时不恢复，管理页改默认后工作台能跟上', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ selectedModel: 'old-auto-filled' }))
    mockDeepConfig()
    const store = useSettingsStore()
    await store.init()

    expect(store.selectedModel).toBe('')
    expect(store.modelChoiceExplicit).toBe(false)

    store.markModelChoiceExplicit()
    await new Promise((r) => setTimeout(r, 500))
    expect(JSON.parse(localStorage.getItem(PREFS_KEY)).modelChoiceExplicit).toBe(true)
  })

  it('偏好里的维度档位已下线时不带回来（后端删档位后不能把失效值写回去）', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({
      selectedDimensions: { role: 'removed_module', word_count: '5000' },
    }))
    mockDeepConfig()
    const store = useSettingsStore()
    await store.init()

    expect(store.selectedDimensions.role).toBe('general')    // 保留后端默认
    expect(store.selectedDimensions.word_count).toBe('5000') // 合法项照常恢复
  })

  it('坏 JSON 不崩：当作没有偏好，仍能正常初始化', async () => {
    localStorage.setItem(PREFS_KEY, '{not json')
    mockDeepConfig()
    const store = useSettingsStore()
    await store.init()

    expect(store.configError).toBe('')
    expect(store.selectedDimensions.role).toBe('general')
  })

  it('改动后自动写回（无需手动「保存为默认」）', async () => {
    mockDeepConfig()
    const store = useSettingsStore()
    await store.init()

    store.doSummary = false
    store.outputOptions = ['srt']
    await new Promise((r) => setTimeout(r, 500))   // 400ms 合并写

    const saved = JSON.parse(localStorage.getItem(PREFS_KEY))
    expect(saved.doSummary).toBe(false)
    expect(saved.outputOptions).toEqual(['srt'])
  })

  it('恢复默认：回到后端 defaults 并清掉本地偏好', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({
      selectedDimensions: { role: 'academic' },
      doSummary: false,
      selectedModel: 'x-model',
    }))
    mockDeepConfig()
    const store = useSettingsStore()
    await store.init()
    expect(store.selectedDimensions.role).toBe('academic')

    store.resetWorkbenchPrefs()

    expect(store.selectedDimensions.role).toBe('general')
    expect(store.doSummary).toBe(true)
    expect(store.selectedModel).toBe('')
    expect(localStorage.getItem(PREFS_KEY)).toBeNull()
  })
})
