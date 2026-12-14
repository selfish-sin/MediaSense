import { defineStore } from 'pinia'
import { ref, computed, watch } from 'vue'
import { summaryApi, asrApi } from '../utils/api'

export const useSettingsStore = defineStore('settings', () => {
  // ============ 模块化提示词系统（9 维度） ============
  const promptDimensions = ref({})      // 9 维度的模块定义（从后端加载，含 DB 覆盖）
  // 后端给的默认维度档位：只作为「恢复默认配置」的落点（loadDeepConfig 每次刷新）
  const backendDefaults = ref({})
  // ★ 预设配方 = 后端 RECIPES + 前端本地自定义配方 + 内置配方的本地覆盖/删除/排序
  const backendRecipes = ref([])        // 后端返回的内置配方（原始值）
  const USER_RECIPES_KEY = 'yt_tool_user_recipes'
  const BUILTIN_OVERRIDES_KEY = 'yt_tool_builtin_recipe_overrides'
  const DELETED_RECIPES_KEY = 'yt_tool_deleted_recipes'
  const RECIPE_ORDER_KEY = 'yt_tool_recipe_order'

  function loadJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key)
      if (!raw) return fallback
      const parsed = JSON.parse(raw)
      return parsed ?? fallback
    } catch { return fallback }
  }
  function persistJson(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* 忽略：隐私模式/quota 下降级为不持久化 */ }
  }
  function normalizeKeyList(value) {
    if (!Array.isArray(value)) return []
    return [...new Set(value.filter((k) => typeof k === 'string' && k))]
  }
  function normalizeOverrides(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
    const out = {}
    for (const [key, item] of Object.entries(value)) {
      if (!item || typeof item !== 'object') continue
      out[key] = {
        name: typeof item.name === 'string' ? item.name : '',
        desc: typeof item.desc === 'string' ? item.desc : '',
        dimensions: item.dimensions && typeof item.dimensions === 'object' ? { ...item.dimensions } : {},
      }
    }
    return out
  }
  function loadUserRecipes() {
    const value = loadJson(USER_RECIPES_KEY, [])
    return Array.isArray(value) ? value : []
  }
  function persistUserRecipes() {
    persistJson(USER_RECIPES_KEY, userRecipes.value)
  }
  const userRecipes = ref(loadUserRecipes())  // 前端自定义配方
  // 内置配方的就地修改（key → {name, desc, dimensions}）、删除标记、显示顺序
  const builtinOverrides = ref(normalizeOverrides(loadJson(BUILTIN_OVERRIDES_KEY, {})))
  const deletedRecipes = ref(normalizeKeyList(loadJson(DELETED_RECIPES_KEY, [])))
  const recipeOrder = ref(normalizeKeyList(loadJson(RECIPE_ORDER_KEY, [])))
  function persistBuiltinOverrides() { persistJson(BUILTIN_OVERRIDES_KEY, builtinOverrides.value) }
  function persistDeletedRecipes() { persistJson(DELETED_RECIPES_KEY, deletedRecipes.value) }
  function persistRecipeOrder() { persistJson(RECIPE_ORDER_KEY, recipeOrder.value) }

  // ★ 2026-10-18：后端按使用率缩减档位后，本地自定义配方可能还引用已删除的 module_key。
  //   加载维度时清掉失效键（配方本身保留），否则应用配方会静默回退到默认档、用户看不出差别。
  function sanitizeUserRecipes(dims) {
    if (!dims || !userRecipes.value.length) return
    let changed = false
    const cleaned = userRecipes.value.map((r) => {
      const next = {}
      for (const [dimKey, modKey] of Object.entries(r.dimensions || {})) {
        const mods = dims[dimKey]?.modules || []
        if (mods.some((m) => m.key === modKey)) next[dimKey] = modKey
        else {
          changed = true
          console.warn(`[配方] ${r.name || r.key} 的 ${dimKey}=${modKey} 已下线，已从该配方移除`)
        }
      }
      return { ...r, dimensions: next }
    })
    if (changed) {
      userRecipes.value = cleaned
      persistUserRecipes()
    }
  }
  // 内置配方的本地覆盖同样清理失效档位（2026-12-13 配方可改后新增）
  function sanitizeBuiltinOverrides(dims) {
    if (!dims || !Object.keys(builtinOverrides.value).length) return
    let changed = false
    const next = {}
    for (const [key, override] of Object.entries(builtinOverrides.value)) {
      const cleaned = {}
      for (const [dimKey, modKey] of Object.entries(override.dimensions || {})) {
        const mods = dims[dimKey]?.modules || []
        if (mods.some((m) => m.key === modKey)) cleaned[dimKey] = modKey
        else {
          changed = true
          console.warn(`[配方] 内置 ${key} 的 ${dimKey}=${modKey} 已下线，已从覆盖中移除`)
        }
      }
      next[key] = { ...override, dimensions: cleaned }
    }
    if (changed) {
      builtinOverrides.value = next
      persistBuiltinOverrides()
    }
  }
  // 合并后的全部配方（供 DimensionSelector 应用条 / TemplatesView 编辑器使用）
  // 去重：避免内置配方被「另存为」前意外生成同 key 副本导致列表出现重复项
  const recipes = computed(() => {
    const seen = new Set()
    const merged = []
    for (const r of [...backendRecipes.value, ...userRecipes.value]) {
      if (!r?.key || seen.has(r.key)) continue
      seen.add(r.key)
      if (deletedRecipes.value.includes(r.key)) continue
      const override = builtinOverrides.value[r.key]
      if (override) {
        merged.push({
          ...r,
          name: override.name || r.name,
          desc: override.desc || r.desc,
          dimensions: { ...(r.dimensions || {}), ...(override.dimensions || {}) },
        })
      } else {
        merged.push(r)
      }
    }
    const order = new Map(recipeOrder.value.map((key, i) => [key, i]))
    return merged
      .map((recipe, index) => ({ recipe, index }))
      .sort((a, b) => {
        const ai = order.has(a.recipe.key) ? order.get(a.recipe.key) : Number.MAX_SAFE_INTEGER
        const bi = order.has(b.recipe.key) ? order.get(b.recipe.key) : Number.MAX_SAFE_INTEGER
        return ai - bi || a.index - b.index
      })
      .map(({ recipe }) => recipe)
  })
  // 当前选择的 6 个维度值（key → module_key）；键集/顺序与 utils/recipes.js 的 DIMENSION_KEYS 一致
  // 2026-12-14：mode 正文并入 role、word_count 正文并入 depth，8 → 6 维。
  // 注：这只是首屏占位，loadDeepConfig() 会用后端 defaults 整体覆盖
  const selectedDimensions = ref({
    role: 'general',          // 角色与认知（原 role + mode）
    content_type: 'general',
    rules: 'standard',        // 分析立场（原「认知规则」）
    depth: 'standard',        // 深度与篇幅（原 depth + word_count）
    output: 'summary',        // 输出形态（原「输出格式」）
    speech_fix: 'balanced',   // 口误与转写纠错
  })
  // 兼容字段 word_count 由 depth 派生，仅作后端历史兜底，不再是可选维度
  function wcFromDepth(depth) {
    return ({ quick: 'brief', standard: 'normal', deep: 'full', none: 'none' })[depth] || 'normal'
  }
  // ★ 维度级自定义文本（dimKey → 自定义文本，作为追加指引）
  const customDimensions = ref({})
  // ★ 完全自定义提示词（非空时覆盖一切维度拼装）
  const fullOverride = ref('')
  const useFullOverride = ref(false)

  // ============ 兼容旧系统（保留某些字段供 HomeView 过渡期使用） ============
  const summaryTypes = ref([])          // 旧：15种类型（保留 ref 避免别处引用报错，但会留空）
  const summaryOptions = ref({})        // 旧：选项配置
  // ★ 2026-10-17：不再写死模型 key（原 glm-4.5-air / deepseek-v4-flash 已弃用）。
  //   空串 = 用户没选过，由 HomeView 用模型管理页的「默认模型」填充；后端也会兜底。
  const selectedModel = ref('')
  // 用户是否在下拉里**显式**选过模型：只有显式选择才跨刷新保留；
  // 自动填入的「模型管理页默认模型」不钉死，日后管理页改默认，工作台能跟着变。
  const modelChoiceExplicit = ref(false)
  const selectedSummaryType = ref('summary')  // 兼容旧字段

  // 高级选项（保留转录相关 + 提示词覆盖；word_count/format/purpose 改从 dimensions 派生）
  // 语气维度已于 2026-10-17 删除：表达风格由所选角色承担
  const advancedOptions = ref({
    // 模块化提示词维度直接嵌在 advancedOptions 中，便于 handleSubmit 一次性提交
    dimensions: { ...selectedDimensions.value },
    word_count: 'normal',  // 兼容字段（由 dimensions.depth 派生，见 wcFromDepth）
    format: 'Markdown',
    purpose: '学习笔记',
    speaker_diarization: false,
    model_size: 'medium',
    // ★ 转录引擎：cloud_free=云端 XingChen（免费，后端推荐优先）/ cloud=云端 MiMo-ASR（付费）/
    //   firered=本地 FireRedASR2（中英最准）/ local=本地 Whisper；
    //   ★ 占位值是**免费档**（不是付费 cloud）：loadCloudAsrStatus 在用户未触碰过引擎时按
    //   /api/asr/status 的 recommended_engine 替换（免费优先）；付费档只能由用户显式选择
    //   （历史泄漏：占位 'cloud' 让"还没加载完就提交"落到付费档）。运行时失败自动回退本地。
    transcribe_engine: 'cloud_free',
    // ★ 转录设备：auto=自动探测（有GPU用GPU）/ cuda=强制CUDA(不可用回退CPU) / cpu=强制CPU（仅本地引擎）
    whisper_device: 'auto',
    // ★ 默认中文：Whisper自动识别会把中文误判成英文，强制中文避免误识别
    transcribe_language: 'zh',
    force_transcribe: false,
    ai_correct: false,
    ai_correct_model: '',
    // ★ 校正领域提示词模板：default=通用 / tcm=中医（保护经典引文与用量观点不被改写）
    ai_correct_domain: 'default',
    // ★ 忽略缓存（2026-10-06）：true 时本次任务的语音识别与 AI 加工都不复用上次缓存结果、
    //   全部重新生成（缓存内容不全或有害时用）；重新生成的新结果仍回写缓存池修复旧条目
    bypass_cache: false,
  })
  // ★ 用户是否手动动过「转录引擎」下拉：动过之后 loadCloudAsrStatus 不再用推荐值覆盖它。
  //   用显式标记而非"当前值 === 占位值"判断——后者无法把"用户主动选了付费档"与"仍是占位"分开。
  const engineTouched = ref(false)
  function touchEngine() { engineTouched.value = true }

  // 云端 ASR 可用性（/api/asr/status 同步；未配置时云端选项禁用并回落 local）
  const cloudAsrAvailable = ref(false)
  const cloudAsrModel = ref('')
  // 免费云端（engine=cloud_free，XingChen Ultra）；本地 FireRedASR 模型就绪状态
  const freeCloudAvailable = ref(false)
  const fireredReady = ref(false)
  // 云端 provider 画像（工作台引擎下拉用）：槽位内**实际生效**的 provider 名/key + 全部 provider（脱敏）。
  // 槽位内只有 enabled 且 sort_order 最小者生效，其余是备选——不在下拉里露出备选，
  // 用户新增 provider 后会以为「加了没生效」（实际是被排序挡住）。
  const cloudAsrProviderName = ref('')
  const freeAsrProviderName = ref('')
  const cloudProviderKey = ref('')
  const freeProviderKey = ref('')
  const asrProviders = ref([])

  // 功能开关
  const doSummary = ref(true)
  const previewBeforeSummary = ref(false)  // 默认不做转录预览确认（批量固定忽略此开关）

  // ★ 2026-11-02（U6）：配置加载失败要能说明白。此前只 console.error，
  //   页面上看到的是「一片默认值」——用户以为是自己的配置，其实是没加载成功。
  const configError = ref('')      // 维度/配方加载失败原因（空 = 正常）
  const asrStatusError = ref('')   // ASR 状态加载失败原因（空 = 正常）

  // ★ 任务目标（仅生成字幕模式，2026-09-13）：summary=完整处理 / subtitle_only=只出字幕不总结。
  //   后端 do_summary=false 本就「拿完文本即收尾」，这里只做语义包装：jobGoal↔doSummary、
  //   subtitleSource↔advancedOptions.force_transcribe 单点映射，组件不各自翻译布尔。
  //   来源语义（用户定稿）：auto=优先平台字幕，拿不到自动回退转录；transcribe=跳过平台字幕直接转录。
  const jobGoal = computed({
    get: () => (doSummary.value ? 'summary' : 'subtitle_only'),
    set: (v) => { doSummary.value = v === 'summary' },
  })
  const subtitleSource = computed({
    get: () => (advancedOptions.value.force_transcribe ? 'transcribe' : 'auto'),
    set: (v) => { advancedOptions.value.force_transcribe = v === 'transcribe' },
  })

  // ★ 输出素材（2026-09-13 v4 起为真实生效项）：结果页「下载素材」按勾选过滤展示；
  //   video 勾选在提交时映射为既有 options.download_video（链接任务真实下载视频原件）。
  //   默认含核心产物 md/srt/txt；「仅生成字幕」模式强制包含 srt（HomeAdvancedOptions watcher）
  const outputOptions = ref(['result_md', 'srt', 'txt'])

  // ============ 工作台偏好持久化（2026-11-02 U9）============
  // 现状：维度/任务目标/输出素材/模型只在内存，刷新即回后端 defaults —— 每次开页面都得重选。
  // 这里只持久化**跨任务稳定**的五项；提示词覆盖、维度自定义指引、编辑草稿属单次任务内容，
  // 不写进偏好（否则「上次任务的临时提示词」会悄悄变成全局默认）。
  const PREFS_KEY = 'mediasense_workbench_prefs'

  /** 只保留后端仍存在的维度键与档位（后端删档位后本地偏好不能把已失效值带回去） */
  function sanitizePrefDimensions(dims) {
    const out = {}
    for (const [dimKey, modKey] of Object.entries(dims || {})) {
      const mods = promptDimensions.value?.[dimKey]?.modules || []
      if (mods.some((m) => m.key === modKey)) out[dimKey] = modKey
    }
    return out
  }

  /** 把本地偏好叠到后端 defaults 之上；返回是否真的恢复过 */
  function restoreWorkbenchPrefs() {
    let prefs
    try {
      const raw = localStorage.getItem(PREFS_KEY)
      prefs = raw ? JSON.parse(raw) : null
    } catch {
      return false   // 隐私模式 / 坏 JSON：当作没有偏好
    }
    if (!prefs || typeof prefs !== 'object') return false

    const dims = sanitizePrefDimensions(prefs.selectedDimensions)
    if (Object.keys(dims).length) {
      selectedDimensions.value = { ...selectedDimensions.value, ...dims }
      advancedOptions.value.dimensions = { ...selectedDimensions.value }
      advancedOptions.value.word_count = wcFromDepth(selectedDimensions.value.depth)
    }
    if (prefs.selectedSummaryType) selectedSummaryType.value = prefs.selectedSummaryType
    if (Array.isArray(prefs.outputOptions) && prefs.outputOptions.length) {
      outputOptions.value = [...prefs.outputOptions]
    }
    if (typeof prefs.doSummary === 'boolean') doSummary.value = prefs.doSummary
    // 模型只恢复用户显式选过的（空串交给「模型管理里的默认模型」逻辑，别把旧 key 钉死）
    modelChoiceExplicit.value = !!prefs.modelChoiceExplicit
    if (modelChoiceExplicit.value && prefs.selectedModel) selectedModel.value = prefs.selectedModel
    return true
  }

  let prefsSaveTimer = null
  function schedulePersistPrefs() {
    clearTimeout(prefsSaveTimer)
    prefsSaveTimer = setTimeout(() => {
      try {
        localStorage.setItem(PREFS_KEY, JSON.stringify({
          selectedDimensions: selectedDimensions.value,
          selectedSummaryType: selectedSummaryType.value,
          outputOptions: outputOptions.value,
          doSummary: doSummary.value,
          selectedModel: selectedModel.value,
          modelChoiceExplicit: modelChoiceExplicit.value,
        }))
      } catch { /* quota / 隐私模式：降级为不持久化 */ }
    }, 400)
  }

  // 变化即存：用户不必点「保存为默认」，改完就是这个工作台的样子
  watch([selectedDimensions, selectedSummaryType, outputOptions, doSummary, selectedModel],
    schedulePersistPrefs, { deep: true })

  /** 恢复默认配置：清掉本地偏好并回到后端 defaults（不是「回到出厂」，模型选择也一并还给默认逻辑） */
  function resetWorkbenchPrefs() {
    try { localStorage.removeItem(PREFS_KEY) } catch { /* ignore */ }
    const defaults = backendDefaults.value
    if (defaults && Object.keys(defaults).length) {
      selectedDimensions.value = { ...defaults }
      advancedOptions.value.dimensions = { ...defaults }
      advancedOptions.value.word_count = wcFromDepth(defaults.depth)
    }
    doSummary.value = true
    previewBeforeSummary.value = false
    outputOptions.value = ['result_md', 'srt', 'txt']
    selectedModel.value = ''
    modelChoiceExplicit.value = false
    selectedSummaryType.value = 'summary'
  }

  /** 用户在「AI 模型」下拉里手动选过：标记后该选择才跨刷新保留。 */
  function markModelChoiceExplicit() {
    modelChoiceExplicit.value = true
    schedulePersistPrefs()
  }

  // ============ Actions ============
  async function loadDeepConfig() {
    try {
      const res = await summaryApi.deepConfig()
      promptDimensions.value = res.dimensions || {}
      backendRecipes.value = res.recipes || []
      sanitizeUserRecipes(promptDimensions.value)
      sanitizeBuiltinOverrides(promptDimensions.value)
      if (res.defaults) {
        backendDefaults.value = { ...res.defaults }
        selectedDimensions.value = { ...res.defaults }
        // 同步到 advancedOptions.dimensions
        advancedOptions.value.dimensions = { ...res.defaults }
        // 派生兼容字段
        advancedOptions.value.word_count = wcFromDepth(res.defaults.depth)
      }
      configError.value = ''
    } catch (err) {
      console.error('加载模块化提示词配置失败:', err)
      configError.value = err?.message || '提示词配置加载失败'
    }
  }

  // 兼容旧的 init 函数（被 HomeView onMounted 调用）
  async function init() {
    await Promise.all([loadDeepConfig(), loadCloudAsrStatus()])
    // ★ 2026-11-02（U9）：后端 defaults 之上叠加「我的工作偏好」。
    //   顺序不能反：先有 defaults 才能判断偏好里的维度/档位是否还合法（sanitize）。
    restoreWorkbenchPrefs()
  }

  // 拉取云端 ASR 配置状态：默认引擎消费后端推荐（免费优先），云端选项可用性同步
  async function loadCloudAsrStatus() {
    try {
      const res = await asrApi.status()
      cloudAsrAvailable.value = !!res.cloud_configured
      cloudAsrModel.value = res.model || ''
      freeCloudAvailable.value = !!res.free_configured
      fireredReady.value = !!res.firered_ready
      // 生效 provider 名 + 全部云端 provider（槽位内排序第一者生效，其余为备选）
      cloudAsrProviderName.value = res.provider_name || ''
      freeAsrProviderName.value = res.free_provider_name || ''
      cloudProviderKey.value = res.cloud_provider_key || ''
      freeProviderKey.value = res.free_provider_key || ''
      asrProviders.value = Array.isArray(res.providers) ? res.providers : []
      // ★ 默认引擎策略单点在后端（routers/asr.py recommended_engine）：
      //   前端只消费者——用户未手动动过引擎时才消费推荐值（免费优先），手选不被覆盖
      const recommended = res.recommended_engine
      if (recommended && !engineTouched.value) {
        advancedOptions.value.transcribe_engine = recommended
      }
      asrStatusError.value = ''
    } catch (err) {
      console.error('加载云端 ASR 状态失败:', err)
      cloudAsrAvailable.value = false
      freeCloudAvailable.value = false
      // 状态未知时不能留着上一次的 provider 画像（"假就绪"：显示着已删/已停用的 provider）
      cloudAsrProviderName.value = ''
      freeAsrProviderName.value = ''
      cloudProviderKey.value = ''
      freeProviderKey.value = ''
      asrProviders.value = []
      // 状态不可用（后端未起/网络异常）：保守落 local，不猜云端（更不猜付费档）
      if (!engineTouched.value) {
        advancedOptions.value.transcribe_engine = 'local'
      }
      // ★ 必须可见：引擎被静默改成「本地 Whisper」，用户以为云端配置没用上
      asrStatusError.value = err?.message || '转录引擎状态加载失败（已临时按本地 Whisper 处理）'
    }
  }

  // 更新某个维度的选择（key 是维度名，value 是模块 key）
  function updateDimension(dimKey, moduleKey) {
    selectedDimensions.value[dimKey] = moduleKey
    // 同步到 advancedOptions
    advancedOptions.value.dimensions = { ...selectedDimensions.value }
    // 兼容字段随 depth 派生
    if (dimKey === 'depth') advancedOptions.value.word_count = wcFromDepth(moduleKey)
  }

  // 设置维度级自定义文本（作为追加指引）
  function setCustomDimension(dimKey, text) {
    if (text && text.trim()) {
      customDimensions.value[dimKey] = text.trim()
    } else {
      delete customDimensions.value[dimKey]
    }
  }

  // 设置完全自定义提示词
  function setFullOverride(text) {
    fullOverride.value = text || ''
  }

  // 切换完全自定义模式开关
  function toggleFullOverride(on) {
    useFullOverride.value = on
  }

  // 拼装提交给后端的 custom_prompt（维度级自定义的合并）
  function buildCustomPrompt() {
    const parts = []
    for (const [dimKey, text] of Object.entries(customDimensions.value)) {
      parts.push(`【${dimKey} 自定义】\n${text}`)
    }
    return parts.join('\n\n')
  }

  // 应用预设配方
  function applyRecipe(recipe) {
    if (recipe?.dimensions) {
      // ★ merge 而非整体替换：配方未定义的维度保留当前值（内置配方含全部 6 维）
      selectedDimensions.value = { ...selectedDimensions.value, ...recipe.dimensions }
      advancedOptions.value.dimensions = { ...selectedDimensions.value }
      advancedOptions.value.word_count = wcFromDepth(recipe.dimensions.depth)
    }
  }

  // 重新加载维度（编辑器保存覆盖后调用，刷新 is_customized 标记）
  async function reloadDimensions() {
    try {
      const res = await summaryApi.dimensions()
      promptDimensions.value = res.dimensions || {}
    } catch (err) {
      console.error('重新加载维度失败:', err)
    }
  }

  // ============ 配方管理（内置就地改/删/排序 + 自定义配方） ============
  // 保存：usr_ 走自定义列表；内置配方写入 overrides（key 不变，不新增配方）
  function saveRecipe(recipe) {
    if (!recipe?.key) return
    if (recipe.key.startsWith('usr_')) {
      const idx = userRecipes.value.findIndex((r) => r.key === recipe.key)
      if (idx >= 0) {
        userRecipes.value[idx] = recipe
      } else {
        userRecipes.value.push(recipe)
      }
      persistUserRecipes()
      return
    }
    builtinOverrides.value = {
      ...builtinOverrides.value,
      [recipe.key]: {
        name: recipe.name || '',
        desc: recipe.desc || '',
        dimensions: { ...(recipe.dimensions || {}) },
      },
    }
    persistBuiltinOverrides()
  }
  function saveUserRecipe(recipe) { saveRecipe(recipe) } // 兼容旧调用

  // 删除：自定义直接移除；内置写入删除标记（可用「恢复内置」找回）
  function deleteRecipe(key) {
    if (!key) return
    if (key.startsWith('usr_')) {
      userRecipes.value = userRecipes.value.filter((r) => r.key !== key)
      persistUserRecipes()
      return
    }
    if (!deletedRecipes.value.includes(key)) {
      deletedRecipes.value = [...deletedRecipes.value, key]
      persistDeletedRecipes()
    }
  }
  function deleteUserRecipe(key) { deleteRecipe(key) } // 兼容旧调用

  // 恢复内置：清掉覆盖与删除标记；保留 recipeOrder，恢复项回到原排序位置
  function resetBuiltinRecipes() {
    builtinOverrides.value = {}
    deletedRecipes.value = []
    persistBuiltinOverrides()
    persistDeletedRecipes()
  }

  // 排序：按当前显示顺序与相邻项交换；越界 no-op
  function moveRecipe(key, delta) {
    const keys = recipes.value.map((r) => r.key)
    const i = keys.indexOf(key)
    const j = i + delta
    if (i < 0 || j < 0 || j >= keys.length) return
    ;[keys[i], keys[j]] = [keys[j], keys[i]]
    recipeOrder.value = keys
    persistRecipeOrder()
  }

  // 生成唯一配方 key
  function genRecipeKey(name) {
    const base = 'usr_' + (name || 'recipe').replace(/[^a-zA-Z0-9\u4e00-\u9fa5]+/g, '_')
    let key = base
    let i = 1
    const allKeys = new Set(recipes.value.map(r => r.key))
    while (allKeys.has(key)) { key = `${base}_${i++}` }
    return key
  }

  // 兼容旧 API（保留空实现，避免引用报错）
  async function loadSummaryTypes() {}
  async function loadSummaryOptions() {}

  return {
    // 新：模块化提示词
    promptDimensions,
    recipes,
    userRecipes,      // 2026-10-18：暴露本地配方，便于失效档位清理与测试断言
    selectedDimensions,
    customDimensions,
    fullOverride,
    useFullOverride,
    updateDimension,
    setCustomDimension,
    setFullOverride,
    toggleFullOverride,
    buildCustomPrompt,
    applyRecipe,
    reloadDimensions,
    saveRecipe,
    deleteRecipe,
    resetBuiltinRecipes,
    moveRecipe,
    saveUserRecipe,
    deleteUserRecipe,
    genRecipeKey,
    builtinOverrides,
    deletedRecipes,
    recipeOrder,
    // 兼容旧字段
    summaryTypes,
    summaryOptions,
    selectedModel,
    modelChoiceExplicit,
    markModelChoiceExplicit,
    selectedSummaryType,
    advancedOptions,
    engineTouched,
    touchEngine,
    cloudAsrAvailable,
    cloudAsrModel,
    freeCloudAvailable,
    fireredReady,
    cloudAsrProviderName,
    freeAsrProviderName,
    cloudProviderKey,
    freeProviderKey,
    asrProviders,
    doSummary,
    jobGoal,
    subtitleSource,
    previewBeforeSummary,
    outputOptions,
    configError,
    asrStatusError,
    // 工作台偏好（2026-11-02 U9）
    restoreWorkbenchPrefs,
    resetWorkbenchPrefs,
    // actions
    loadDeepConfig,
    loadCloudAsrStatus,
    init,
    loadSummaryTypes,
    loadSummaryOptions,
  }
})
