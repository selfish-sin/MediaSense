<script setup>
import { ref, computed, onActivated, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowLeft, Search, Loader2, ExternalLink, FileText, Cpu, RefreshCcw, ChevronUp, ChevronDown, ArrowDown } from 'lucide-vue-next'
import { jobsApi, exportApi } from '../utils/api'
import { useModelStore } from '../stores/modelStore'
import { effectiveModelKey, modelKeyLabel } from '../utils/modelDisplay'
import { summaryTypeLabel } from '../utils/summaryType'
import { useRafMarkdown } from '../composables/useMarkdownRender'
import { useJobCancel } from '../composables/useJobCancel'
import { renderInline } from '../utils/markdown'
import { copyText } from '../utils/clipboard'
import { createFailureNotifier, isDialogCancel } from '../utils/errorNotice'
import { buildRerunRoute, buildRestoreRoute, getJobActionModel, buildSamePromptPayload } from '../utils/jobActions'
import { buildJobFiles, jobFileDownloadUrl, EXPORT_FORMATS } from '../utils/jobFiles'
import { isActiveJobStatus, jobStatusLabel, jobStatusTagType } from '../utils/jobStatus'
import { resolveResultBackTarget } from '../utils/navMemory'
import ResummarizeControl from '../components/ResummarizeControl.vue'
import AiCallChain from '../components/AiCallChain.vue'
import TranscriptProvenance from '../components/TranscriptProvenance.vue'
import QualityStrip from '../components/QualityStrip.vue'
import JobLogPanel from '../components/JobLogPanel.vue'
import ChatPanel from '../components/ChatPanel.vue'
import {
  onAiToken, onAiDone, onAiThinking,
} from '../utils/socket'

const route = useRoute()
const router = useRouter()
const modelStore = useModelStore()

// 版本历史拉取失败提示（连续 3 次才提示一次）
const summaryHistoryNotifier = createFailureNotifier('总结版本历史加载失败')

const job = ref(null)
const loading = ref(false)
// ★ 详情加载失败常驻（U6）：只弹一条会消失的 message 时，页面下方会继续显示
//   「该任务没有结果文本」，用户分不清是任务为空还是接口挂了。
const loadError = ref('')
const searchText = ref('')
// 结果区容器引用（★ 模板 ref="resultSectionRef" 必须有同名顶层声明）
const resultSectionRef = ref(null)
// ★ Socket 监听解绑函数集合（卸载时逐个调用，只移除本组件注册的 handler）
let socketUnsubs = []
// ★ 区分「本页点重新总结」与「在结果页旁听首页提交的任务」：
//   两者都走同一条 ai_token 流，但完成提示的措辞不同。
let streamStartedHere = false

// 流式输出状态
const isStreaming = ref(false)
const streamingText = ref('')
const streamingThinking = ref('')
const showThinking = ref(true)
// ★ 总结历史版本（从后端 API 加载，持久化）
const summaryHistory = ref([])
const activeVersion = ref(0)  // 0 = 最新（job.result_text），其他 = 历史版本号
// 当前激活版本的结果文本（非当前版本时从 history 加载）
const activeVersionResult = ref(null)
// ★ 切版本时的加载态：正文最长 2 万多字，拉取 + markdown 渲染有一帧空窗。
//   旧实现加载期间回落显示最新版，页面看着"点了没反应"——用户因此以为版本切换是坏的。
const versionLoading = ref(false)

// 追问聊天逻辑已抽离到 ChatPanel 组件（SSE 流式 / 思考过程 / 引用源 / 编辑重发）

// 思维导图
const mindmapLoading = ref(false)
const mindmapReady = ref(false)
// 当前已渲染的导图属于哪个总结版本（0 = 最新版）。导图是基于某一版正文生成的，
//   切版本后旧导图不再对得上 → 必须与 mindmapReady 一起作废，否则标签写着 v1、图却是 v2 的。
const mindmapVersion = ref(0)
const mindmapContainer = ref(null)

// ============ 转录文本 tab ============
// ★ 校正后文本(txt)与原文(txt_raw)独立展示，不再混入 result_text
//   - transcriptTab: 'transcript' 时显示转录区
//   - transcriptView: 'corrected'(校正后) / 'raw'(校正前原文) / 'clean'(纯净阅读版)
//   - hasCorrection: 是否做过 AI 校正（有 txt_raw 备份）
// ★ 2026-11-02（U3）：三个版本各自独立记录状态，读取失败**不再伪装成空数据**。
//   旧实现只在 `res.ok` 时写文本、却照样标记 loaded，且 displayTranscript 在所选版本为空时
//   回退到 transcriptText —— 用户选「校正前原文」读到的其实是校正后正文，标签与内容不一致。
const TRANSCRIPT_VIEWS = {
  corrected: { fileKey: 'txt', label: '校正后' },
  raw: { fileKey: 'txt_raw', label: '校正前原文' },
  clean: { fileKey: 'txt_clean', label: '纯净' },
}

const transcriptView = ref('corrected')  // 默认看校正后
/** 每个版本：idle / loading / ready / error / absent（absent=任务里没有这个版本） */
const transcriptStates = ref({
  corrected: { status: 'idle', error: '' },
  raw: { status: 'idle', error: '' },
  clean: { status: 'idle', error: '' },
})
const transcriptTexts = ref({ corrected: '', raw: '', clean: '' })
// 换任务时递增，用于丢弃上一个任务的迟到回包
let transcriptEpoch = 0
const transcriptReqIds = { corrected: 0, raw: 0, clean: 0 }

const transcriptState = computed(() =>
  transcriptStates.value[transcriptView.value] || { status: 'idle', error: '' })
const transcriptViewLabel = computed(() =>
  TRANSCRIPT_VIEWS[transcriptView.value]?.label || '转录')
const transcriptLoading = computed(() => transcriptState.value.status === 'loading')
// ★ 当前视图的正文：只读这一个版本，**不做跨版本回退**
const displayTranscript = computed(() => transcriptTexts.value[transcriptView.value] || '')
// 转录正文用 v-html 渲染而不是文本插值：搜索要往 DOM 插 <mark>，
// Vue 管理的文本节点会在下次 patch 时把高亮拆坏/覆盖（总结区此前就是 v-html 才没这问题）。
const transcriptBodyRef = ref(null)
function escapeHtmlText(text) {
  return String(text || '').replace(/[&<>]/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]
  ))
}
const transcriptHtml = computed(() => escapeHtmlText(displayTranscript.value))

// 主 tab：summary / mindmap / transcript
const resultTab = ref('summary')

// 是否做过 AI 校正：有 txt_raw 备份文件即视为校正过
const hasCorrection = computed(() => !!(job.value?.files?.txt_raw))
// 是否有纯净文本（txt_clean，所有转录任务都有；校对开启时基于校正后文本）
const hasClean = computed(() => !!(job.value?.files?.txt_clean))
// 校正统计（后端持久化，仅校正过的任务有）
const correctionStats = computed(() => job.value?.correction_stats || null)
// AI 调用链（兜底环）：只在真的换过模型时才有内容，否则会套出一个空卡片
const showCallChain = computed(
  () => Array.isArray(job.value?.ai_call_chain) && job.value.ai_call_chain.length > 1
)
const correctionNeedReview = computed(() => {
  const s = correctionStats.value
  if (!s) return false
  return !!(s.failed_chunks || s.integrity_warnings || s.length_warnings)
})

// ★ 当前显示的结果（流式输出时显示 streamingText，否则根据 activeVersion 显示）
const displayResult = computed(() => {
  if (isStreaming.value) return streamingText.value
  if (activeVersion.value > 0 && activeVersionResult.value) {
    return activeVersionResult.value.result_text || ''
  }
  return job.value?.result_text || ''
})

// ★ 当前激活版本的总结类型（用于信息栏显示）
const activeSummaryType = computed(() => {
  if (activeVersion.value > 0 && activeVersionResult.value) {
    return activeVersionResult.value.summary_type || '-'
  }
  return job.value?.summary_type || '-'
})

// ★ 实际产出这份正文的模型：早期数据里 job.model 记「首选」（请求的那个），
//   真正生成正文的是调用链里最后一个成功的模型。直接显示 job.model 时，首选 503、
//   兜底成功的结果页仍写着首选模型 —— 用户看到的就是「换了模型但实际没换」。
const actualModelKey = computed(() =>
  effectiveModelKey(job.value?.ai_call_chain, job.value?.model))

// 本次请求的模型（候选链第一项；没有链时就是 job.model）
const requestedModelKey = computed(() => {
  const chain = job.value?.ai_call_chain
  if (Array.isArray(chain) && chain.length) return chain[0]?.model || ''
  return job.value?.model || ''
})

// 历史版本存的是该版本自己的模型（调用链只属于最新一次运行，不能拿来推断旧版本）
const activeModelKey = computed(() => {
  if (activeVersion.value > 0 && activeVersionResult.value) {
    return activeVersionResult.value.model || ''
  }
  return actualModelKey.value
})

const activeModel = computed(() => modelKeyLabel(modelStore.models, activeModelKey.value) || '-')

// 版本 chip 里的模型：最新版对应 job 的最近一次运行，可用它的调用链还原实际模型
// （历史数据只把「首选」写进了版本行，直接显示会指向一个已经 503 的模型）
function versionModelKey(item) {
  if (!item) return ''
  if (item.version === job.value?.summary_version) {
    return effectiveModelKey(job.value?.ai_call_chain, item.model)
  }
  return item.model || ''
}

// 发生了换模型重试时，给「模型」补一句可解释说明（hover 可见）
const modelFallbackHint = computed(() => {
  if (activeVersion.value > 0) return ''
  const chain = job.value?.ai_call_chain
  const requested = requestedModelKey.value
  if (!Array.isArray(chain) || chain.length < 2) return ''
  if (!requested || !activeModelKey.value || requested === activeModelKey.value) return ''
  return `首选 ${modelKeyLabel(modelStore.models, requested)} 失败后已兜底到当前模型`
})

// rAF 节流渲染 Markdown（重新总结流式输出逐 token 追加，避免每次追加全量重渲染）
// 流式期间不解析公式（$ 未闭合会闪），总结结束后再一次性渲染 KaTeX
const { html: renderedResult } = useRafMarkdown(
  () => displayResult.value,
  { shouldUseMath: () => !isStreaming.value },
)

// ★ 任务加载请求序号：同一路由记录内换任务（浏览器前进/后退 /result/A ⇄ /result/B、连点两个历史任务）
//   会复用同一个组件实例，两次 loadJob 的响应可能乱序到达，慢的旧响应会把页面覆盖成另一个任务。
let loadJobSeq = 0

async function loadJob() {
  const jobId = route.params.jobId
  if (!jobId) return
  const reqId = ++loadJobSeq
  loading.value = true
  loadError.value = ''
  try {
    const jobData = await jobsApi.get(jobId)
    // 回包时已切到别的任务 → 丢弃，绝不覆盖用户正在看的任务
    if (reqId !== loadJobSeq || route.params.jobId !== jobId) return
    job.value = jobData
    // 失败/取消时自动展开技术信息（原因、来源、日志都在里面）
    techOpen.value = ['failed', 'cancelled'].includes(jobData.status)
    await loadSummaryHistory()
    // ★ do_summary=false 或无总结结果但有转录文本时，默认落到转录 tab
    //   避免结果页空荡荡，让用户能看到转录/校正内容
    const hasSummary = !!(job.value?.result_text)
    const hasTranscript = !!(job.value?.files?.txt)
    if (!hasSummary && hasTranscript) {
      resultTab.value = 'transcript'
      ensureDefaultTranscriptView()
      loadTranscript()
    }
  } catch (err) {
    if (reqId !== loadJobSeq || route.params.jobId !== jobId) return
    loadError.value = `任务详情加载失败：${err?.message || err}`
    // ★ 换任务失败时不能继续展示**上一条任务**的正文/版本/转录：
    //   错误卡说的是 B 加载失败，页面里却是 A 的内容，比空白更容易误读。
    if (job.value?.id !== jobId) {
      job.value = null
      summaryHistory.value = []
      activeVersion.value = 0
      activeVersionResult.value = null
      isStreaming.value = false
      streamingText.value = ''
      resetTranscriptState()
      clearHits()
      nextTick(buildToc)
    }
  } finally {
    // 只有最后一次请求才有权复位 loading
    if (reqId === loadJobSeq) loading.value = false
  }
}

async function loadSummaryHistory() {
  const jobId = route.params.jobId
  if (!jobId) return
  try {
    const res = await jobsApi.getSummaryHistory(jobId)
    // 拉取期间已切到别的任务 → 版本列表也不能落到当前页面上
    if (route.params.jobId !== jobId) return
    summaryHistory.value = res.versions || []
    summaryHistoryNotifier.ok()
  } catch {
    if (route.params.jobId !== jobId) return
    summaryHistoryNotifier.fail()
    summaryHistory.value = []
  }
}

// 版本正文请求序号：快速点 v2 再点 v3 时两个请求并发在飞，只有最后一次的响应可以写入，
// 否则先发后到的 v2 会把 activeVersion 已是 3 的正文覆盖成 v2（导出/思维导图仍按 v3 生成）。
let versionReqSeq = 0

// 切换到指定版本
async function switchToVersion(version) {
  if (!version) {
    // 切回最新版（job.result_text）——同时作废在飞请求，否则旧响应会把历史正文塞回来
    versionReqSeq++
    activeVersion.value = 0
    activeVersionResult.value = null
    versionLoading.value = false
    resetSearch()
    return
  }
  if (version === job.value?.summary_version && job.value?.result_text) {
    // 就是当前最新版
    versionReqSeq++
    activeVersion.value = 0
    activeVersionResult.value = null
    versionLoading.value = false
    resetSearch()
    return
  }
  if (version === activeVersion.value && activeVersionResult.value) return  // 已加载过，不重复拉
  activeVersion.value = version
  activeVersionResult.value = null  // 先清空，避免短暂显示旧版本数据
  versionLoading.value = true
  // 思维导图是基于**某个版本正文**生成的：切版本后旧导图已对不上，标记为需重生成
  //   （invalidateMindmap 同时作废在飞的导图请求：它回包的是旧版本正文，写进来等于把旧版钉在新版本上）
  invalidateMindmap()
  // 搜索命中位置是按正文逐字算的下标，换版本后旧下标会指向别的文字 → 清掉重来
  resetSearch()
  // 从后端加载该版本的全文
  const reqId = ++versionReqSeq
  try {
    const res = await jobsApi.getSummaryVersion(route.params.jobId, version)
    // 回包时已经切到别的版本（或切回最新版）→ 丢弃，绝不覆盖用户正在看的正文
    if (reqId !== versionReqSeq || activeVersion.value !== version) return
    if (res?.result_text) {
      activeVersionResult.value = res
    } else {
      // result_text 为空也表示加载失败（数据可能未保存成功）
      ElMessage.warning(`版本 v${version} 的结果为空，可能保存时出错`)
      activeVersion.value = 0
    }
  } catch (err) {
    // 失败同理：已被新切换取代就什么都不做，否则也不要把用户从当前版本弹走
    if (reqId !== versionReqSeq || activeVersion.value !== version) return
    ElMessage.error('加载版本失败: ' + err.message)
    activeVersion.value = 0
  } finally {
    // 只有最后一次请求才有权复位 loading，避免先完成的请求提前关掉转圈
    if (reqId === versionReqSeq) versionLoading.value = false
  }
}

// 换版本/清空搜索共用：清高亮，关键词还在就按新正文重算（实现见下方「搜索」区）
function resetSearch() {
  clearHits()
  if (searchText.value.trim()) doSearch()
}

// ★ 当前查看的版本号（0 = 最新版）。导出/思维导图都要跟它走：
//   页面停在 v1 就导出 v1，否则用户看到的和拿到的不是同一份。
const currentVersionNo = computed(() => activeVersion.value || 0)

function goBack() {
  // 判断规则见 utils/navMemory.js 的 resolveResultBackTarget：
  // 记忆跳转进来的（上一页是菜单页）/ 深链进来的，一律回历史列表，裸 back() 会把人送错地方。
  const target = resolveResultBackTarget(window.history.state)
  if (target.type === 'push') {
    router.push(target.path)
    return
  }
  router.back()
}

// ============ 重新总结 ============
// 相同提示词（沿用任务原始 dimensions/options），仅更换 AI 模型；跳过下载/转录直接重跑 AI 步骤
function handleResummarize(model) {
  const jobId = route.params.jobId
  if (!jobId || !job.value) return
  if (!model) {
    ElMessage.warning('请选择 AI 模型')
    return
  }
  // 重置流式输出状态
  activeVersion.value = 0
  streamingThinking.value = ''
  activeVersionResult.value = null
  versionLoading.value = false
  resetSearch()
  isStreaming.value = true
  streamingText.value = ''
  streamStartedHere = true

  // 滚动到结果区
  nextTick(() => {
    resultSectionRef.value?.scrollIntoView({ behavior: 'smooth' })
  })

  // 相同提示词：透传任务原始 dimensions/options，只改 model
  const payload = buildSamePromptPayload(job.value, model)

  // 异步提交重新总结请求（整包透传 model + 原始提示词配置）
  jobsApi.summarize(jobId, payload).then(res => {
    // HTTP 返回后，结果已通过 socket 流式推送完毕
    if (res?.result_text) {
      job.value.result_text = res.result_text
      if (res.summary_type) job.value.summary_type = res.summary_type
      if (res.dimensions) job.value.dimensions = res.dimensions
      // ★ 模型/版本号/调用链必须一起回填：此前只更新正文，页面上「模型」还停在
      //   上一次的 key、版本号也停在旧值 —— 换了模型重跑，看到的仍是旧标签。
      if (res.model) job.value.model = res.model
      if (res.summary_version) job.value.summary_version = res.summary_version
      if (Array.isArray(res.ai_call_chain)) {
        job.value.ai_call_chain = res.ai_call_chain.length > 1 ? res.ai_call_chain : null
      }
    }
    isStreaming.value = false
    streamingText.value = ''
    streamStartedHere = false
    // ★ 重新加载历史版本列表
    loadSummaryHistory()
  }).catch(err => {
    const detail = err?.response?.data?.detail
    const msg = Array.isArray(detail)
      ? detail.map(d => d.msg || JSON.stringify(d)).join('; ')
      : (detail || err.message)
    ElMessage.error(`重新总结失败: ${msg}`)
    isStreaming.value = false
    streamingText.value = ''
    streamStartedHere = false
  })
}

// ★ 本实例绑定的任务/路由（keep-alive 下每个 /result/* 各占一个实例，见 App.vue 的 viewKey）。
//   缓存期间 `route` 会指向**别的**页面，socket 回调 / 判活都必须用这两个快照，不能用全局 route。
const ownPath = route.path
const ownJobId = route.params.jobId

// ============ Socket.IO 流式输出监听 ============
onMounted(() => {
  loadJob()
  // ★ 模型列表/默认模型（重新总结弹窗、思维导图等需要）
  if (!modelStore.models.length) modelStore.loadModels()

  // ★ 在结果页「旁听」正在跑的任务：普通任务从首页提交，跳到本页时 isStreaming
  //   仍是 false，旧实现把本任务的 ai_token 全过滤掉，看起来就是总结不实时。
  //   只在看最新版时接管；正在翻历史版本时不抢用户正在读的内容。
  const ensureStreaming = () => {
    if (isStreaming.value || !job.value || activeVersion.value !== 0) return
    isStreaming.value = true
    streamingText.value = ''
    streamingThinking.value = ''
  }

  // 监听流式 token（done=true 时 token 是完整全文，必须覆盖而非追加）
  socketUnsubs.push(onAiToken((data) => {
    if (data.job_id !== ownJobId) return
    ensureStreaming()
    if (!isStreaming.value) return
    if (data.done) {
      const full = data.token || (Array.isArray(data.tokens) ? data.tokens.join('') : '')
      if (full) streamingText.value = full
    } else {
      const pieces = Array.isArray(data.tokens)
        ? data.tokens
        : (data.token ? [data.token] : [])
      if (pieces.length) streamingText.value += pieces.join('')
    }
  }))
  socketUnsubs.push(onAiThinking((data) => {
    if (data.job_id !== ownJobId) return
    ensureStreaming()
    if (isStreaming.value && data.token) {
      streamingThinking.value += data.token
    }
  }))

  socketUnsubs.push(onAiDone((data) => {
    if (data.job_id !== ownJobId || !isStreaming.value) return
    if (data.success) {
      ElMessage.success(streamStartedHere ? '重新总结完成' : '总结已完成')
    } else {
      ElMessage.error(`处理失败: ${data.error || ''}`)
    }
    isStreaming.value = false
    streamingText.value = ''
    streamingThinking.value = ''
    streamStartedHere = false
    // 旁听路径没有 HTTP 回包可回填结果，终态后拉一次详情拿最终正文/模型/版本
    loadJob()
  }))
})

// ★ keep-alive 切回来：已结束的任务保持原样（不重拉、不重置 tab/版本）；
//   还在跑的任务补拉一次 —— 详情页不订阅 progress 事件，切走期间完成/失败时
//   不补拉就会一直显示旧状态（「转录中」永远转下去 / 结果出来了也看不到）。
onActivated(() => {
  if (job.value && isActiveJobStatus(job.value.status)) loadJob()
})

// ★ 路由参数变化时（如从 /result/jobA 跳到 /result/jobB），重新加载数据
watch(() => route.params.jobId, (newId, oldId) => {
  // ★ 必须判「这条路由还是不是我」：route 是全局响应式对象，被 keep-alive 挂起的旧实例
  //   同样会收到 jobId 变化。不判活就会让缓存里的详情页去加载别人家的任务
  //   （实测 A→B 会发两遍 GET /api/jobs/B，且回到 A 时先闪一帧 B 的内容）。
  if (route.path !== ownPath) return
  // ★ 回到同一条任务（keep-alive 从别的页面切回来）不算「换任务」：不重拉、不重置
  //   版本/搜索/tab/转录滚动 —— 否则「切走再回来还是原样」对结果页就不成立。
  if (!newId || newId === job.value?.id) return
  if (newId && newId !== oldId) {
    activeVersion.value = 0
    activeVersionResult.value = null
    versionLoading.value = false
    isStreaming.value = false
    streamingText.value = ''
    streamingThinking.value = ''
    invalidateMindmap()
    resultTab.value = 'summary'
    // 重置转录状态（三个版本各自重置，迟到回包由 transcriptEpoch 丢弃）
    resetTranscriptState()
    transcriptView.value = 'corrected'
    if (mindmapContainer.value) mindmapContainer.value.innerHTML = ''
    loadJob()
  }
})

onBeforeUnmount(() => {
  // ★ 只移除本组件注册的 socket 监听（不用全局 removeAllListeners，避免误清 keep-alive 的 HomeView 监听）
  socketUnsubs.forEach(off => off())
  socketUnsubs = []
  // 目录跳转的落点高亮定时器：不清理会在已卸载的 DOM 上查找节点
  clearTimeout(tocFlashTimer)
  tocFlashTimer = null
})

// 追问聊天逻辑已迁移至 ChatPanel 组件

// ============ 导出 ============
// ★ 传当前查看的版本号：页面停在 v1 就导出 v1。此前不传版本，后端永远取 jobs.result_text，
//   用户看到的正文是 v1、下载到的却是 v2，且文档信息里的模型/标签也是 v2 的。
async function handleExport(format) {
  if (!job.value) return
  try {
    const res = await exportApi[format](job.value.id, currentVersionNo.value || undefined)
    if (res.success !== false) {
      ElMessage.success(activeVersion.value > 0 ? `已导出 v${activeVersion.value}` : '导出成功')
    }
  } catch (err) {
    ElMessage.error(err.message)
  }
}

// ============ 下载素材（2026-11-01）============
// 此前详情页**没有任何下载入口**：只有导出 Word/PDF/HTML/TXT（且只含总结正文），
// 字幕/转录/音频/视频完全拿不到。产物映射与首页共用 utils/jobFiles.js。
// ★ 这里**不按 outputOptions 过滤**：历史任务要能看到当时真实产出的全部素材，
//   用当前工作台的勾选去裁它只会让人以为文件丢了。
const jobFiles = computed(() => buildJobFiles(job.value?.files))

function downloadJobFile(file) {
  const url = jobFileDownloadUrl(file, job.value?.id)
  if (!url) return
  window.open(url, '_blank')
}

/** 统一「下载」下拉的命令分发（素材 / 文档导出 / 预览） */
function handleDownloadCommand(cmd) {
  if (!cmd || !cmd.type) return
  if (cmd.type === 'file') { downloadJobFile(cmd.file); return }
  if (cmd.type === 'export') { handleExport(cmd.format); return }
  if (cmd.type === 'preview') { handlePreviewHtml() }
}

// ============ 一键复制 ============
// ★ 切版本加载窗口内 displayResult 会回落成最新版（见上面 displayResult 的注释），
//   而版本标签已经是「正在查看 vN」。正文区有 versionLoading 遮罩，但复制/预览是两条旁路，
//   不挡就会把最新版正文当成用户正在看的那一版拿走。
async function handleCopyResult() {
  if (versionLoading.value) {
    ElMessage.warning('版本正文加载中，请等加载完成后再复制')
    return
  }
  if (!displayResult.value) {
    ElMessage.warning('没有可复制的总结正文（可先重新总结或到工作台重做）')
    return
  }
  return copyText(displayResult.value)
}

// ★ 2026-11-02（U4）：主复制按钮跟随当前 tab。此前它恒定复制总结正文——
//   用户正在读转录，点上方「一键复制」拿到的却是总结，同屏两个复制入口对象还要猜。
const copyButtonLabel = computed(() =>
  resultTab.value === 'transcript' ? '复制转录' : '复制总结')

async function handleCopyCurrent() {
  return resultTab.value === 'transcript' ? copyTranscript() : handleCopyResult()
}

// ============ HTML 预览 ============
function handlePreviewHtml() {
  if (versionLoading.value) {
    ElMessage.warning('版本正文加载中，请等加载完成后再预览')
    return
  }
  const text = displayResult.value
  if (!text) { ElMessage.warning('没有可预览的内容'); return }
  const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>${job.value?.title || '摘要预览'}</title>
<style>
  body { max-width: 900px; margin: 40px auto; padding: 0 20px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; line-height: 1.8; font-size: 14px; color: #333; }
  h1 { font-size: 24px; border-bottom: 2px solid #409eff; padding-bottom: 8px; }
  h2 { font-size: 18px; margin-top: 24px; }
  h3 { font-size: 15px; }
  table { border-collapse: collapse; width: 100%; margin: 12px 0; }
  th, td { border: 1px solid #e4e7ed; padding: 8px 12px; text-align: left; }
  th { background: #f5f7fa; }
  code { background: #f0f0f0; padding: 2px 6px; border-radius: 3px; font-size: 13px; }
  pre { background: #f5f7fa; padding: 16px; border-radius: 6px; overflow-x: auto; }
  pre code { background: none; padding: 0; }
  blockquote { border-left: 3px solid #409eff; margin: 12px 0; padding: 4px 16px; color: #666; background: #f5f7fa; }
  a { color: #409eff; }
</style>
</head>
<body>
${renderedResult.value}
</body>
</html>`
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  window.open(url, '_blank')
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

// ============ 搜索 ============
// ★ 为什么必须在**渲染后的 DOM** 上做，不能拿 markdown 源码的字符下标去切 HTML：
//   markdown 渲染会把段落/表格/列表/行内代码重排，源文字符位置与 DOM 文本位置完全对不上
//   （表格单元格里多出的分隔符、列表符号都会错位）。这里统一用 TreeWalker 走文本节点，
//   在 DOM 层建 <mark>，命中数与高亮一一对应。
const resultBodyRef = ref(null)
// 命中的 <mark> 元素（文档顺序），长度即命中数
const searchHits = ref([])
const currentMatch = ref(0)

function clearHits() {
  for (const mark of searchHits.value) {
    const parent = mark.parentNode
    if (!parent) continue
    while (mark.firstChild) parent.insertBefore(mark.firstChild, mark)
    parent.removeChild(mark)
    parent.normalize()   // 合并被拆散的文本节点，避免 DOM 碎片化
  }
  searchHits.value = []
  currentMatch.value = 0
}

/**
 * 搜索作用域：总结正文 / 转录正文各搜各的（2026-11-02 U8，此前转录 tab 直接隐藏了搜索框）。
 * 两个容器都是 v-html 渲染的，DOM 改动不会被 Vue 的文本 patch 覆盖。
 */
function activeSearchRoot() {
  return resultTab.value === 'transcript' ? transcriptBodyRef.value : resultBodyRef.value
}

/** 在结果区高亮关键词，返回命中的 <mark> 元素数组（文档顺序） */
function applyHits(q) {
  clearHits()
  const root = activeSearchRoot()
  const keyword = (q || '').trim()
  if (!root || !keyword) return []

  // ★ 跳过 KaTeX 内部：`.katex-html` 是逐字符 span（插 <mark> 会拆坏排版），
  //   `.katex-mathml` 是视觉隐藏的 MathML 文本（会命中却滚不到，报“找到 N 处”却看不见）
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      return node.parentElement && node.parentElement.closest('.katex')
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT
    },
  })
  const nodes = []
  let full = ''
  while (walker.nextNode()) {
    const node = walker.currentNode
    if (!node.nodeValue) continue
    nodes.push({ node, start: full.length })
    full += node.nodeValue
  }
  const lower = full.toLowerCase()
  const needle = keyword.toLowerCase()
  const ranges = []
  let i = 0
  while ((i = lower.indexOf(needle, i)) !== -1) {
    ranges.push([i, i + needle.length])
    i += needle.length
  }

  const marks = []
  // 从后往前插：前面的插入不会影响后面节点里已算好的偏移
  for (let r = ranges.length - 1; r >= 0; r--) {
    const [s, e] = ranges[r]
    let startNode = null, startOff = 0, endNode = null, endOff = 0
    for (const item of nodes) {
      const end = item.start + item.node.nodeValue.length
      if (startNode === null && s < end) {
        startNode = item.node
        startOff = s - item.start
      }
      if (e <= end) {
        endNode = item.node
        endOff = e - item.start
        break
      }
    }
    if (!startNode || !endNode) continue
    const mark = document.createElement('mark')
    mark.className = 'search-hit'
    try {
      const range = document.createRange()
      range.setStart(startNode, startOff)
      range.setEnd(endNode, endOff)
      mark.appendChild(range.extractContents())
      range.insertNode(mark)
      marks.push(mark)
    } catch {
      // 单个命中点失败不该中断整批高亮（跨节点等边缘情况）：跳过这一处
    }
  }
  return marks.reverse()   // 收集顺序是倒的，翻回来才是文档顺序
}

/** 跳到第 n 处（1-based），加当前高亮并滚动到视野中央 */
function gotoMatch(n) {
  const hits = searchHits.value
  if (!hits.length) return
  const idx = ((n - 1) % hits.length + hits.length) % hits.length
  currentMatch.value = idx + 1
  for (const [i, el] of hits.entries()) el.classList.toggle('search-hit--current', i === idx)
  hits[idx].scrollIntoView({ behavior: 'smooth', block: 'center' })
}

/** 重新应用高亮（正文重渲染后调用：切版本、流式结束、切回总结 tab） */
function refreshHits(keepIndex = false) {
  const prev = keepIndex ? currentMatch.value : 1
  searchHits.value = applyHits(searchText.value)
  if (searchHits.value.length) {
    gotoMatch(prev > searchHits.value.length ? 1 : prev)
  }
}

function doSearch() {
  const isTranscript = resultTab.value === 'transcript'
  const hasContent = isTranscript ? !!displayTranscript.value : !!displayResult.value
  if (!searchText.value.trim() || !hasContent) {
    clearHits()
    if (searchText.value.trim()) {
      ElMessage.info(isTranscript ? '转录正文还没加载出来，稍等一下再搜' : '还没有可搜索的总结正文')
    }
    return
  }
  // markdown 是 rAF 异步渲染的，正文可能还没进 DOM → 等一拍再高亮
  nextTick(() => {
    refreshHits(false)
    if (!searchHits.value.length) ElMessage.info('未找到匹配内容')
    else ElMessage.success(`找到 ${searchHits.value.length} 处匹配`)
  })
}

function stepMatch(delta) {
  if (!searchHits.value.length) {
    ElMessage.info('没有匹配结果，先搜索一个词')
    return
  }
  gotoMatch(currentMatch.value + delta)
}

// 换版本/清空搜索共用：清高亮，关键词还在就按新正文重算
function clearSearch() {
  searchText.value = ''
  clearHits()
}

// ============ 章节目录（U8）============
// 长总结（3 千～2 万字）此前只能一路滚。目录从**已渲染的标题**里取，
// 不解析 markdown 源码：标题文本就是用户看到的那一份，不会和正文对不上。
const tocItems = ref([])
const tocOpen = ref(true)

function buildToc() {
  if (resultTab.value !== 'summary' || isStreaming.value) {
    tocItems.value = []
    return
  }
  const root = resultBodyRef.value
  if (!root) {
    tocItems.value = []
    return
  }
  const items = []
  root.querySelectorAll('h2, h3').forEach((el, i) => {
    const text = (el.textContent || '').trim()
    if (!text) return
    el.id = `result-heading-${i}`
    items.push({ id: el.id, level: el.tagName === 'H3' ? 3 : 2, text })
  })
  tocItems.value = items
}

// 跳段后给落点标题闪一下高亮：长文里只滚动不指认"落到了哪一段"，读者还得自己重新定位。
// 高亮 1.6s 自动消失，不常驻干扰阅读（标题是 v-html 内容，class 只能手加，见样式里的 :deep）
let tocFlashTimer = null
const TOC_FLASH_CLASS = 'result-heading-flash'
function jumpToHeading(id) {
  const el = id ? document.getElementById(id) : null
  if (!el) return
  el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  // 先摘再加并强制回流：同一条目连点也能重播动画，而不是"第二次没反应"
  el.classList.remove(TOC_FLASH_CLASS)
  void el.offsetWidth
  el.classList.add(TOC_FLASH_CLASS)
  clearTimeout(tocFlashTimer)
  tocFlashTimer = setTimeout(() => {
    document.querySelectorAll(`.${TOC_FLASH_CLASS}`).forEach((node) => node.classList.remove(TOC_FLASH_CLASS))
    tocFlashTimer = null
  }, 1600)
}

// 正文重新渲染（切版本、流式结束、切回总结 tab）后重新落高亮
watch(renderedResult, () => {
  if (resultTab.value === 'summary' && searchText.value.trim()) refreshHits(true)
  nextTick(buildToc)
})
// 切 tab：清掉上一份正文里的高亮，关键词还在就在新 tab 里重算（总结/转录各搜各的）
watch(resultTab, () => {
  clearHits()
  if (searchText.value.trim()) nextTick(() => refreshHits(false))
  nextTick(buildToc)
})
watch(versionLoading, (loading) => {
  if (!loading && searchText.value.trim()) refreshHits(true)
})
// 转录正文就绪/换版本后补一次高亮（进入 tab 时文本可能还在加载）
watch(transcriptHtml, () => {
  if (resultTab.value === 'transcript' && searchText.value.trim()) nextTick(() => refreshHits(true))
})
function formatTime(time) {
  if (!time) return ''
  return new Date(time).toLocaleString()
}

// ============ 技术信息折叠（U8 收尾，2026-11-02）============
// 顺序：成功任务默认收起（正文优先），失败/取消自动展开（那时最该看的是原因与日志）
const techOpen = ref(false)
// 收起时也能看到关键上下文，不必为了「这是哪个模型跑的」去展开四张卡
const techInfoHint = computed(() => {
  const parts = []
  if (job.value?.platform) parts.push(job.value.platform)
  if (job.value?.created_at) parts.push(formatTime(job.value.created_at))
  if (activeModel.value && activeModel.value !== '-') parts.push(`模型 ${activeModel.value}`)
  return parts.join(' · ')
})

// ============ 任务状态动作 ============
const taskAction = computed(() => getJobActionModel(job.value?.status))

// ★ 2026-11-02：取消统一走 useJobCancel（与工作台/进度卡同一套语义）。
//   此前详情页自己写了一套：confirm → POST → 改 job.status → 提示，**没有 loading、不去重**，
//   真机模拟慢响应时按钮可连点、界面也无「正在取消」的迹象。
const { isCancelling, cancelJobWithConfirm } = useJobCancel({
  onCancelled: (jobId) => {
    if (job.value?.id === jobId) job.value.status = 'cancelled'
  },
})

async function handleTaskAction(action) {
  if (!job.value) return
  if (action === 'cancel') {
    await cancelJobWithConfirm(job.value.id, {
      title: '取消任务',
      message: '确认取消该任务？后台处理将在安全检查点停止。',
    })
    return
  }
  if (action === 'restore') {
    await router.push(buildRestoreRoute(job.value.id))
    return
  }
  if (action === 'rerun') {
    await router.push(buildRerunRoute(job.value.id))
    return
  }
  if (action === 'resume' || action === 'forceRetry') {
    const force = action === 'forceRetry'
    try {
      if (force) {
        await ElMessageBox.confirm('从头重试会删除该任务已有文件并完全重新处理。确认？', '从头重试', { type: 'warning' })
      }
      await jobsApi.retry(job.value.id, force)
      ElMessage.success(force ? '已从头重新处理' : '已断点续传')
      await router.push(buildRestoreRoute(job.value.id))
    } catch (err) {
      if (!isDialogCancel(err)) ElMessage.error(err?.message || err)
    }
  }
}

// 到工作台重做：携带 rerun 参数回工作台，回填原任务配置重新处理
const canContinueInWorkbench = computed(() =>
  !!(job.value && (job.value.input_url || job.value.input_text || job.value.input_file))
)
function goToWorkbench() {
  if (!job.value) return
  router.push(buildRerunRoute(job.value.id))
}

// ★ 可重新总结：已完成的任务，或 AI 阶段失败但保留转录文本的任务（仅重跑 AI 步骤）
const canResummarize = computed(() => {
  if (isStreaming.value) return false
  const s = job.value?.status
  return (s === 'completed' || s === 'failed') && !!(job.value?.files?.txt)
})

// ============ 思维导图 ============

// 作废已渲染的导图：标记为需重生成，**并作废在飞请求**。
// 复用正文的 versionReqSeq（不另造第二套并发原语）：导图与正文看的是同一份「当前版本」，
// 任何一次导图作废都意味着当前版本正文变了或换了任务，在飞回包属于旧正文/旧任务——
// 写进来就是「标签写着正在查看 v1、图却是 v2 的」，比不生成更糟。
function invalidateMindmap() {
  mindmapReady.value = false
  mindmapVersion.value = 0
  versionReqSeq++
}

// 在飞导图请求是否已作废（序号或版本对不上：切版本 / 切回最新版 / 换任务）
function isStaleMindmapReq(reqSeq, reqVersion) {
  return reqSeq !== versionReqSeq || currentVersionNo.value !== reqVersion
}

async function generateMindmap() {
  if (mindmapLoading.value) return
  // ★ 无总结结果不发起请求（2026-10-06）：后端会 400，前端先给出可行动提示
  if (!job.value?.result_text) {
    ElMessage.warning('该任务没有总结结果，无法生成思维导图（可先重新总结或到工作台重做）')
    return
  }
  await nextTick()  // ★ 先等 DOM，再设 loading
  let container = mindmapContainer.value
  if (!container) {
    // 结果卡是 v-if 条件渲染，从其它 tab 切过来时可能需要再等一拍
    await nextTick()
    container = mindmapContainer.value
  }
  if (!container) { ElMessage.error('思维导图容器未能挂载，请刷新页面重试'); return }
  mindmapLoading.value = true
  mindmapReady.value = false
  // 记录本次导图基于哪一版正文：回包时据此判断是否已被切版本/换任务作废
  const reqSeq = versionReqSeq
  const reqVersion = currentVersionNo.value
  try {
    const res = await jobsApi.generateMindmap(route.params.jobId, undefined, reqVersion || undefined)
    // 作废的回包直接丢弃：不渲染、不置 mindmapReady（容器回到「未生成」占位，
    // 再点一次思维导图 tab 即按当前版本重生成）；finally 仍复位 loading，用户不会被卡住
    if (isStaleMindmapReq(reqSeq, reqVersion)) return
    if (!res?.data?.mindmap_md) {
      ElMessage.warning('思维导图生成失败：返回内容为空')
      mindmapLoading.value = false
      return
    }
    // 直接用 markmap-lib 的 Transformer 解析节点树，手写 HTML 渲染
    const { Transformer } = await import('markmap-lib')
    // 动态 import 期间也可能切了版本/换任务：写 DOM 前再校验一次
    if (isStaleMindmapReq(reqSeq, reqVersion)) return
    const transformed = new Transformer().transform(res.data.mindmap_md)
    const root = transformed?.root
    if (!root || !root.content) {
      // Transformer 解析失败 → 直接显示原始 markmap markdown
      container.innerHTML = `<pre style="padding:16px;background:#1a1a1a;color:#0f0;overflow:auto;height:100%;">${res.data.mindmap_md.replace(/</g,'&lt;')}</pre>`
      mindmapReady.value = true
      mindmapVersion.value = reqVersion
      return
    }
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark'
    const bg = isDark ? '#1a1a1a' : '#fff'
    const text = isDark ? '#e0e0e0' : '#333'
    const colors = ['#409eff', '#67c23a', '#e6a23c', '#f56c6c', '#909399']

    function renderNode(node, depth) {
      if (!node) return ''
      const indent = 20 * depth
      const color = colors[Math.min(depth, colors.length - 1)]
      let html = `<div style="margin-left:${indent}px;padding:4px 0;border-left:2px solid ${color};padding-left:8px;">`
      // 节点文本走 markdown 行内渲染（不是裸 escape）：导图里 `$…$` 公式才能排版
      html += `<div style="font-weight:600;font-size:${Math.max(12, 16-depth)}px;color:${color};cursor:pointer;" onclick="this.nextElementSibling.style.display=this.nextElementSibling.style.display==='none'?'':'none'">${renderInline(node.content || node.v || '●')}</div>`
      if (node.children && node.children.length) {
        html += `<div>${node.children.map(c => renderNode(c, depth + 1)).join('')}</div>`
      }
      html += '</div>'
      return html
    }

    const html = `<div style="padding:16px;font-family:sans-serif;font-size:14px;background:${bg};color:${text};min-height:400px;overflow:auto;">${renderNode(root, 0)}</div>`
    container.innerHTML = html
    mindmapReady.value = true
    mindmapVersion.value = reqVersion
  } catch (err) {
    ElMessage.error('思维导图生成失败: ' + (err?.message || String(err)))
  } finally {
    mindmapLoading.value = false
  }
}

function switchToMindmapTab() {
  resultTab.value = 'mindmap'
  // ★ 无总结结果：容器内显示占位说明，不自动发起生成（2026-10-06）
  if (!job.value?.result_text) return
  if (!mindmapReady.value && !mindmapLoading.value) {
    generateMindmap()
  }
}

// ============ 加载转录文本 ============
/** 清空三个版本的状态（换任务时调用，迟到回包由 transcriptEpoch 丢弃） */
function resetTranscriptState() {
  transcriptEpoch++
  transcriptStates.value = {
    corrected: { status: 'idle', error: '' },
    raw: { status: 'idle', error: '' },
    clean: { status: 'idle', error: '' },
  }
  transcriptTexts.value = { corrected: '', raw: '', clean: '' }
}

/**
 * 读某一个版本（互不影响）。
 * 失败写 `error` 且清空该版本文本——绝不回退显示别的版本（那是「标签与内容不一致」的根因）。
 */
async function loadTranscriptVersion(view, { force = false } = {}) {
  const spec = TRANSCRIPT_VIEWS[view]
  if (!spec) return
  const path = job.value?.files?.[spec.fileKey]
  if (!path) {
    transcriptStates.value[view] = { status: 'absent', error: '' }
    transcriptTexts.value[view] = ''
    return
  }
  const current = transcriptStates.value[view]
  if (!force && (current.status === 'loading' || current.status === 'ready')) return

  const epoch = transcriptEpoch
  const reqId = ++transcriptReqIds[view]
  transcriptStates.value[view] = { status: 'loading', error: '' }
  let next
  try {
    const res = await fetch(`/api/download/view?path=${encodeURIComponent(path)}`)
    if (!res.ok) {
      // 后端把原因放在 detail（文件不存在 / 越界 403），原样透出比「HTTP 404」有用
      let detail = ''
      try {
        const body = await res.json()
        detail = body?.detail || ''
      } catch { /* 非 JSON 响应体：退回状态码 */ }
      throw new Error(detail || `HTTP ${res.status}`)
    }
    const text = await res.text()
    next = { status: 'ready', error: '' }
    if (epoch === transcriptEpoch && reqId === transcriptReqIds[view]) {
      transcriptTexts.value[view] = text
    }
  } catch (err) {
    next = { status: 'error', error: err?.message || String(err) }
    if (epoch === transcriptEpoch && reqId === transcriptReqIds[view]) {
      transcriptTexts.value[view] = ''
    }
  }
  // 过期回包（已换任务 / 已发起更新的重试）不得覆盖当前状态
  if (epoch !== transcriptEpoch || reqId !== transcriptReqIds[view]) return
  transcriptStates.value[view] = next
}

/** 加载当前视图；`force` 用于失败后的「重试」 */
async function loadTranscript({ force = false } = {}) {
  await loadTranscriptVersion(transcriptView.value, { force })
}

function retryTranscript() {
  return loadTranscript({ force: true })
}

/** 首次进入转录区时按可用版本选默认视图（用户手动切过就不再改） */
function ensureDefaultTranscriptView() {
  const untouched = ['corrected', 'raw', 'clean']
    .every((v) => transcriptStates.value[v].status === 'idle')
  if (!untouched) return
  transcriptView.value = (!hasCorrection.value && hasClean.value) ? 'clean' : 'corrected'
}

/** 质量状态条的主行动：本期只接「查看校正回退块」，其余动作等块级重试（5.3）。 */
function onQualityAction(action) {
  if (action === 'review_transcript') switchToTranscriptTab()
}

function switchToTranscriptTab() {
  resultTab.value = 'transcript'
  ensureDefaultTranscriptView()
  if (transcriptState.value.status === 'idle') loadTranscript()
}

// 切换版本时懒加载（回到转录 tab 才拉，避免为看总结白读三个文件）
watch(transcriptView, (view) => {
  if (resultTab.value !== 'transcript') return
  if (transcriptStates.value[view]?.status === 'idle') loadTranscriptVersion(view)
})

// 复制转录文本（失败/加载中给可行动原因，而不是复制到空字符串）
async function copyTranscript() {
  if (transcriptLoading.value) {
    ElMessage.warning('转录正文加载中，请等加载完成后再复制')
    return
  }
  if (transcriptState.value.status === 'error') {
    ElMessage.warning(`「${transcriptViewLabel.value}」读取失败，请先重试`)
    return
  }
  if (!displayTranscript.value) {
    ElMessage.warning(`「${transcriptViewLabel.value}」没有可复制的文本`)
    return
  }
  return copyText(displayTranscript.value)
}
</script>

<template>
  <div class="page-container" v-loading="loading">
    <!-- 顶部导航 -->
    <el-card class="app-card" shadow="never">
      <div class="page-header">
        <el-button :icon="ArrowLeft" @click="goBack">返回</el-button>
        <div class="page-header-text">
          <h2 class="page-title result-title" :title="job?.title || '任务详情'">
            {{ job?.title || '任务详情' }}
          </h2>
        </div>
        <div class="page-header-actions">
          <el-tag v-if="job" :type="jobStatusTagType(job.status)" size="small" effect="plain" round>
            {{ jobStatusLabel(job.status) }}
          </el-tag>
          <el-button
            v-if="taskAction.primary === 'restore' || taskAction.primary === 'resume'"
            type="primary"
            @click="handleTaskAction(taskAction.primary)"
          >
            {{ taskAction.primaryLabel }}
          </el-button>
          <el-button
            v-if="taskAction.secondary === 'rerun' || taskAction.secondary === 'forceRetry'"
            type="warning"
            @click="handleTaskAction(taskAction.secondary)"
          >
            {{ taskAction.secondaryLabel }}
          </el-button>
          <el-button
            v-if="taskAction.canCancel"
            type="danger"
            :loading="isCancelling(job?.id)"
            @click="handleTaskAction('cancel')"
          >
            {{ isCancelling(job?.id) ? '正在取消…' : '取消任务' }}
          </el-button>
        </div>
      </div>
    </el-card>

    <!-- 详情加载失败常驻提示（U6）：下方会出现「该任务没有结果文本」，不解释就分不清是空任务还是接口挂了 -->
    <el-alert v-if="loadError" type="error" :closable="false" show-icon class="app-card load-error-card">
      <template #title>{{ loadError }}</template>
      <div style="margin-top: 8px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
        <el-button size="small" plain :loading="loading" @click="loadJob()">重试</el-button>
        <span style="font-size: 12px;">反复失败时请确认后端服务在运行（默认 7001 端口）。</span>
      </div>
    </el-alert>

    <!-- ★ 任务信息 / 来源 / 调用链 / 日志：默认收起（2026-11-02 U8 收尾）
         成功任务的正文是主角，四张技术卡把正文推到第二屏；失败/取消时自动展开，
         因为那时最该看的就是「怎么失败的」。手动开关记在本实例内，切页不重置。 -->
    <div v-if="job" class="tech-info-bar">
      <el-button size="small" text @click="techOpen = !techOpen">
        {{ techOpen ? '收起任务信息与技术细节' : '展开任务信息与技术细节' }}
        <el-icon style="margin-left: 2px; vertical-align: -2px;">
          <component :is="techOpen ? ChevronUp : ChevronDown" />
        </el-icon>
      </el-button>
      <span class="tech-info-hint">{{ techInfoHint }}</span>
    </div>

    <template v-if="job && techOpen">
    <!-- 任务信息 -->
    <el-card class="app-card" shadow="never">
      <el-descriptions v-if="job" :column="3" border size="small">
      <el-descriptions-item label="平台">{{ job.platform || '-' }}</el-descriptions-item>
      <el-descriptions-item label="总结类型">
        {{ summaryTypeLabel(activeSummaryType) }}
        <el-tag v-if="activeVersion > 0" size="small" type="warning" style="margin-left: 4px;">v{{ activeVersion }}</el-tag>
      </el-descriptions-item>
      <el-descriptions-item label="模型">
        {{ activeModel }}
        <!-- 兜底过就说清楚：这里显示的是真正生成正文的模型，不是任务记录里的首选 -->
        <el-tooltip v-if="modelFallbackHint" :content="modelFallbackHint" placement="top">
          <el-tag size="small" type="warning" effect="plain" style="margin-left: 4px;">兜底</el-tag>
        </el-tooltip>
      </el-descriptions-item>
      <el-descriptions-item label="创建时间">{{ formatTime(job.created_at) }}</el-descriptions-item>
      <el-descriptions-item label="链接" :span="2">
        <el-link
          v-if="job.input_url"
          :href="job.input_url"
          type="primary"
          target="_blank"
          :underline="false"
          style="font-size: 13px;"
        >
          <span style="word-break: break-all;">{{ job.input_url }}</span>
          <el-icon style="margin-left: 4px; vertical-align: -2px;"><ExternalLink /></el-icon>
        </el-link>
        <span v-else style="color: var(--app-text-secondary);">本地文件导入，无网页链接</span>
      </el-descriptions-item>
    </el-descriptions>
    </el-card>

    <!-- ★ 质量状态条（2026-11-18 / 5.2）：只在 partial/review/failed 出现，
         complete 与旧任务（unrecorded）不新增任何常驻元素。 -->
    <QualityStrip v-if="job" :job="job" @action="onQualityAction" />

    <!-- ★ 转录来源说明（2026-10-07 结果可解释性）：与首页结果面板共用 TranscriptProvenance。
         独立成卡：失败任务没有结果卡片，但"这份结果怎么来的"失败时同样该被看见。
         source 守卫防畸形 meta 渲染空卡（组件内部有同样的可见性判定）。 -->
    <el-card v-if="job?.transcript_meta?.source" class="app-card" shadow="never">
      <TranscriptProvenance :meta="job.transcript_meta" />
    </el-card>

    <!-- ★ AI 调用链（兜底环）：与首页结果面板共用 AiCallChain，形态/措辞完全一致。
         独立成卡而不是塞进结果区：失败任务没有结果文本，下面的结果卡片整块不渲染，
         而"这次调了谁、为什么全挂了"恰恰是失败时最该被看见的东西。 -->
    <el-card v-if="showCallChain" class="app-card" shadow="never">
      <AiCallChain :chain="job.ai_call_chain" />
    </el-card>

    <!-- ★ 处理日志（2026-10-29）：任务当时是怎么跑的（下载/转录/AI 全过程）。
         独立成卡而不是塞进结果 tab：失败任务没有结果区，日志恰恰是失败时最该看的；
         jobId 用本实例快照兜底（keep-alive 下 route 可能指向别的页面）。 -->
    <JobLogPanel :job-id="job?.id || ownJobId" :status="job?.status || ''" />
    </template>

    <!-- ★ 历史版本面板（从后端加载）。
         单版本任务不再假装"有版本可切"——原先只列一个 chip，点了等于没点，
         用户会以为版本切换坏了。现在直接说清"重新总结才会产生新版本"。 -->
    <el-card v-if="summaryHistory.length > 0" class="app-card" shadow="never">
      <div style="font-size: 13px; color: var(--app-text-secondary); margin-bottom: 8px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
        <span v-if="summaryHistory.length > 1">历史版本 ({{ summaryHistory.length }})</span>
        <span v-else>当前仅 1 个版本</span>
        <!-- 正在看哪一版：正文、复制、导出、思维导图都以它为准 -->
        <el-tag size="small" :type="activeVersion > 0 ? 'warning' : 'success'" effect="plain">
          正在查看：{{ activeVersion > 0 ? `v${activeVersion}（历史版本）` : `v${job?.summary_version || 1}（最新版）` }}
        </el-tag>
        <el-button v-if="activeVersion > 0" size="small" text type="primary" @click="switchToVersion(0)">
          返回最新版
        </el-button>
      </div>
      <!-- ★ 说明行与下方版本 chip 之间必须有间距（2026-10-21）：
           原先说明紧贴 chip，标题/说明/chip 三层文字堆成一坨，单版本时整块读不出层级 -->
      <div
        v-if="summaryHistory.length === 1"
        style="font-size: 12px; color: var(--app-text-placeholder); line-height: 1.65; margin: 0 0 12px;"
      >
        用「重新总结」换模型再生成一次，这里就会出现可对比的新版本。
      </div>
      <div style="display: flex; flex-wrap: wrap; gap: 6px;">
        <button
          v-for="item in summaryHistory"
          :key="item.version"
          type="button"
          class="version-chip"
          :class="{ active: activeVersion === item.version || (activeVersion === 0 && item.version === job?.summary_version) }"
          :aria-pressed="activeVersion === item.version || (activeVersion === 0 && item.version === job?.summary_version)"
          @click="switchToVersion(item.version)"
        >
          <span style="font-weight: 500;">v{{ item.version }}</span>
          <el-tag v-if="item.version === 1" size="small" type="success" effect="plain" style="margin: 0 4px; font-size: 10px;">基础</el-tag>
          <el-tag v-if="item.version === job?.summary_version" size="small" type="info" effect="plain" style="margin: 0 4px; font-size: 10px;">最新</el-tag>
          <span style="font-size: 11px; color: var(--app-text-secondary);">{{ summaryTypeLabel(item.summary_type) }}</span>
          <!-- ★ 版本 chip 必须带模型：这排 chip 的用途就是「换模型重生后对比」，
               只写类型的话几版看起来一模一样，用户没法判断换模型到底有没有生效 -->
          <span
            class="version-chip__model"
            :title="modelKeyLabel(modelStore.models, versionModelKey(item))"
          >{{ modelKeyLabel(modelStore.models, versionModelKey(item)) }}</span>
          <span style="font-size: 10px; color: var(--app-text-placeholder); margin-left: 4px;">{{ formatTime(item.created_at) }}</span>
          <span style="font-size: 10px; color: var(--app-text-secondary); margin-left: 4px;">{{ item.char_count }}字</span>
        </button>
      </div>
    </el-card>

    <!-- 结果展示区（固定栏，常驻显示） -->
    <div ref="resultSectionRef">

      <!-- ★ 标签切换：总结 / 思维导图 / 转录
           ★ 2026-11-02（U10）：改成原生 button + role=tab —— 原本 div 只能鼠标点，
             键盘 Tab 到不了、Enter/Space 无反应（.result-tab 负责清掉按钮默认样式） -->
      <div role="tablist" aria-label="结果内容" v-if="displayResult || isStreaming || (job?.files?.txt)" style="display: flex; align-items: center; gap: 0; margin-bottom: 12px; border-bottom: 2px solid var(--app-border);">
        <button
          type="button"
          role="tab"
          class="result-tab"
          :aria-selected="resultTab === 'summary' ? 'true' : 'false'"
          @click="resultTab = 'summary'"
          :style="{ padding: '8px 16px', cursor: 'pointer', fontWeight: resultTab === 'summary' ? 600 : 400, color: resultTab === 'summary' ? 'var(--app-accent-1)' : 'var(--app-text-secondary)', borderBottom: resultTab === 'summary' ? '2px solid var(--app-accent-1)' : '2px solid transparent', marginBottom: '-2px' }"
        ><el-icon style="vertical-align: -2px; margin-right: 4px;"><FileText /></el-icon>AI 总结</button>
        <button
          type="button"
          role="tab"
          class="result-tab"
          :aria-selected="resultTab === 'mindmap' ? 'true' : 'false'"
          @click="switchToMindmapTab"
          :style="{ padding: '8px 16px', cursor: 'pointer', fontWeight: resultTab === 'mindmap' ? 600 : 400, color: resultTab === 'mindmap' ? 'var(--app-accent-1)' : 'var(--app-text-secondary)', borderBottom: resultTab === 'mindmap' ? '2px solid var(--app-accent-1)' : '2px solid transparent', marginBottom: '-2px' }"
        ><el-icon style="vertical-align: -2px; margin-right: 4px;"><Cpu /></el-icon>思维导图</button>
        <button
          v-if="job?.files?.txt"
          type="button"
          role="tab"
          class="result-tab"
          :aria-selected="resultTab === 'transcript' ? 'true' : 'false'"
          @click="switchToTranscriptTab"
          :style="{ padding: '8px 16px', cursor: 'pointer', fontWeight: resultTab === 'transcript' ? 600 : 400, color: resultTab === 'transcript' ? 'var(--app-accent-1)' : 'var(--app-text-secondary)', borderBottom: resultTab === 'transcript' ? '2px solid var(--app-accent-1)' : '2px solid transparent', marginBottom: '-2px' }"
        ><el-icon style="vertical-align: -2px; margin-right: 4px;"><FileText /></el-icon>转录文本
          <el-tag v-if="hasCorrection" size="small" type="warning" effect="plain" style="margin-left: 4px; font-size: 10px;">已校正</el-tag>
        </button>
        <div style="flex: 1;" />
        <el-button v-if="resultTab === 'mindmap' && !mindmapLoading && mindmapReady" size="small" type="primary" text @click="generateMindmap" style="margin-right: 8px;"><el-icon style="vertical-align: -2px; margin-right: 4px;"><RefreshCcw /></el-icon>重新生成</el-button>
      </div>

      <!-- 工具栏：所有操作收在这一行（2026-11-01 三版）。
           ★ 用户反馈「下载放在标题栏末尾看着散、眼睛不好聚焦」→ 从页头挪回这里。
           ★ 因此 v-if 放宽到「有正文 / 正在流式 / 有素材」之外还要盖住转录 tab：
             仅生成字幕的任务没有总结正文，按旧条件整行不渲染，产物就永远拿不到。 -->
      <!-- ★ 左侧缩进 20px（=卡片内边距）：工具栏在卡片外，贴着容器边（x=244）时
           比卡片正文列（x=265）整体左移 21px，搜索框看着像从卡片上掉出去一截。
           只缩左边、右边仍与卡片外框齐平——两侧各让 20px 会在 1080 宽把「下载」挤到第二行 -->
      <div v-if="displayResult || isStreaming || jobFiles.length || resultTab === 'transcript'" style="display: flex; align-items: center; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; padding-left: 20px;">
        <template v-if="resultTab !== 'mindmap'">
          <el-input
            v-model="searchText"
            :placeholder="resultTab === 'transcript' ? '在转录中搜索…（Enter）' : '在总结中搜索…（Enter）'"
            size="small"
            style="width: 220px;"
            clearable
            @keyup.enter="doSearch"
            @clear="clearSearch"
          >
            <template #append>
              <el-button :icon="Search" @click="doSearch" title="搜索" />
            </template>
          </el-input>
          <!-- 命中数 + 上一处/下一处：此前搜索只显示「1/N」却没有任何翻页入口，
               计数永远停在 1，看起来像"搜到了但没反应" -->
          <template v-if="searchHits.length">
            <span style="font-size: 12px; color: var(--app-text-secondary); white-space: nowrap;">
              {{ currentMatch }}/{{ searchHits.length }}
            </span>
            <el-button-group size="small">
              <el-button :icon="ChevronUp" :disabled="searchHits.length < 2" @click="stepMatch(-1)" title="上一处（Shift+Enter）" />
              <el-button :icon="ChevronDown" :disabled="searchHits.length < 2" @click="stepMatch(1)" title="下一处" />
            </el-button-group>
            <el-button size="small" text @click="clearSearch">清除</el-button>
          </template>
        </template>
        <div style="flex: 1;" />
        <!-- 流式输出指示 -->
        <el-tag v-if="isStreaming" type="warning" size="small" effect="plain">
          <el-icon class="is-loading" style="margin-right: 2px;"><Loader2 /></el-icon>
          AI 生成中...
        </el-tag>
        <ResummarizeControl
          :model="job?.model || ''"
          :disabled="!canResummarize"
          button-type="warning"
          @submit="handleResummarize"
        />
        <el-button size="small" type="primary" plain @click="goToWorkbench" :disabled="!canContinueInWorkbench && job?.status !== 'completed'">
          到工作台重做
        </el-button>
        <!-- ★ 复制对象跟随当前内容：转录 tab 复制转录，其余复制总结（2026-11-02 U4） -->
        <el-button
          v-if="resultTab !== 'mindmap'"
          size="small"
          type="success"
          plain
          @click="handleCopyCurrent"
        >
          {{ copyButtonLabel }}
        </el-button>
        <!-- ★ 统一「下载」：素材（字幕/转录/音视频）+ 排版文档导出合并成一个下拉。
             导出的是"当前查看的版本"，所以当前停在 vN 时给出提示。 -->
        <el-dropdown size="small" @command="handleDownloadCommand">
          <el-button size="small">
            下载<el-icon class="el-icon--right"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item
                v-for="f in jobFiles"
                :key="f.key"
                :command="{ type: 'file', file: f }"
              >
                {{ f.label }} ({{ f.ext }})
              </el-dropdown-item>
              <el-dropdown-item
                v-for="(fmt, i) in EXPORT_FORMATS"
                :key="fmt.format"
                :command="{ type: 'export', format: fmt.format }"
                :divided="i === 0 && jobFiles.length > 0"
                :disabled="!displayResult || versionLoading"
              >{{ fmt.label }}</el-dropdown-item>
              <el-dropdown-item
                :command="{ type: 'preview' }"
                :disabled="!displayResult || versionLoading"
                divided
              >在浏览器预览</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <span v-if="activeVersion > 0" style="font-size: 11px; color: var(--app-text-secondary);">
          导出/导图将按 v{{ activeVersion }} 生成
        </span>
      </div>

      <!-- 结果内容 -->
      <!-- ★ mindmap 必须在条件里（2026-10-06）：任务没有总结结果时 displayResult 为 false，
           此前点思维导图 tab 卡片不渲染、容器恒为 null，必弹「容器未就绪」 -->
      <el-card v-if="displayResult || isStreaming || mindmapReady || resultTab === 'mindmap' || resultTab === 'transcript'" class="app-card" shadow="never">
        <!-- ★ 失败任务横幅：可只重跑 AI 总结步骤，无需重新下载/转录 -->
        <el-alert v-if="job?.status === 'failed'" type="error" :closable="false" show-icon style="margin-bottom: 12px;">
          <template #title>
            AI 处理失败：{{ job.error || '未知错误' }}
          </template>
          <div style="margin-top: 8px;">
            重新总结沿用本次提示词（只重跑 AI 步骤，不重新下载/转录），可换用其他 AI 模型；也可到工作台重做，改提示词后完整重跑。
            <div style="display: flex; gap: 8px; margin-top: 10px; align-items: center; flex-wrap: wrap;">
              <ResummarizeControl
                :model="job?.model || ''"
                :disabled="isStreaming"
                button-type="danger"
                plain
                @submit="handleResummarize"
              />
              <el-button size="small" type="primary" plain @click="goToWorkbench">到工作台重做</el-button>
            </div>
          </div>
        </el-alert>

        <!-- 流式输出中但还没收到内容 -->
        <div v-if="isStreaming && !streamingText" style="text-align: center; padding: 40px; color: var(--app-text-secondary);">
          <el-icon class="is-loading" style="font-size: 24px;"><Loader2 /></el-icon>
          <div style="margin-top: 8px;">AI 正在生成...</div>
        </div>
        <!-- Markdown 渲染 -->
        <!-- 思考过程（重总结流式时显示） -->
        <div v-if="streamingThinking" class="streaming-thinking-box">
          <div class="streaming-thinking-head" @click="showThinking = !showThinking">
            <span class="streaming-thinking-label">AI 思考过程</span>
            <el-button size="small" text>{{ showThinking ? '收起' : '展开' }}</el-button>
          </div>
          <pre v-if="showThinking" class="streaming-thinking-text">{{ streamingThinking }}</pre>
        </div>

        <!-- 章节目录（U8）：长总结快速跳段；标题不足 3 个时不占位。
             放在 tab 内容链之外，避免打断下面的 v-if/v-else-if 链 -->
        <div v-if="resultTab === 'summary' && !isStreaming && tocItems.length >= 3" class="toc-block">
          <div class="toc-head">
            <span class="toc-title">章节目录（{{ tocItems.length }}）</span>
            <el-button size="small" text @click="tocOpen = !tocOpen">
              {{ tocOpen ? '收起' : '展开' }}
            </el-button>
          </div>
          <div v-show="tocOpen" class="toc-list">
            <button
              v-for="item in tocItems"
              :key="item.id"
              type="button"
              class="toc-item"
              :class="{ 'toc-item--h3': item.level === 3 }"
              :title="item.text"
              @click="jumpToHeading(item.id)"
            >{{ item.text }}</button>
          </div>
        </div>

        <!-- ★ 转录文本 tab：原文/校正切换 + 校正统计 + 纯文本展示 -->
        <div v-if="resultTab === 'transcript'">
          <!-- 转录工具栏 -->
          <div style="display: flex; align-items: center; gap: 8px; margin-bottom: 12px; flex-wrap: wrap;">
            <el-radio-group v-if="hasCorrection || hasClean" v-model="transcriptView" size="small">
              <el-radio-button v-if="hasCorrection" value="corrected">校正后</el-radio-button>
              <el-radio-button v-if="hasCorrection" value="raw">校正前原文</el-radio-button>
              <el-radio-button v-if="hasClean" value="clean">纯净</el-radio-button>
            </el-radio-group>
            <span v-else style="font-size: 12px; color: var(--app-text-secondary);">无转录文本</span>
            <div style="flex: 1;" />
            <!-- 复制入口统一到上方工具栏（随 tab 切换文案），不再同屏放两个复制按钮 -->
            <span style="font-size: 12px; color: var(--app-text-secondary);">
              复制请用上方「{{ copyButtonLabel }}」
            </span>
          </div>
          <!-- 校正统计告警 -->
          <el-alert
            v-if="hasCorrection && correctionStats && correctionNeedReview && transcriptView === 'corrected'"
            type="warning"
            :closable="false"
            style="margin-bottom: 12px;"
          >
            <template #title>
              AI 校正存在需人工复核的批次：
              失败 {{ correctionStats.failed_chunks }} /
              完整性告警 {{ correctionStats.integrity_warnings }} /
              长度告警 {{ correctionStats.length_warnings }}（共 {{ correctionStats.total_chunks }} 批）
            </template>
          </el-alert>
          <!-- 校正统计（正常） -->
          <div v-if="hasCorrection && correctionStats && !correctionNeedReview && transcriptView === 'corrected'"
               style="font-size: 12px; color: #67c23a; margin-bottom: 8px;">
            ✅ AI 校正完成，{{ correctionStats.total_chunks }} 批全部通过完整性校验，改动 {{ correctionStats.changed_count || 0 }} 处
          </div>
          <!-- 逐句改动明细：语义级替换机械防线拦不住，必须可见可复核 -->
          <el-collapse v-if="hasCorrection && correctionStats && (correctionStats.changed_count || 0) > 0 && transcriptView === 'corrected'"
                       style="margin-bottom: 8px;">
            <el-collapse-item :title="`改动明细（${correctionStats.changed_count} 处）`">
              <div v-for="(d, i) in (correctionStats.changed_lines || [])" :key="i" class="correction-diff-item">
                <span class="diff-ts">{{ d.ts }}</span>
                <span class="diff-before">{{ d.before }}</span>
                <span class="diff-arrow">→</span>
                <span class="diff-after">{{ d.after }}</span>
              </div>
              <div v-if="correctionStats.changed_truncated" class="correction-diff-item" style="color: var(--app-text-secondary);">
                改动较多，仅显示前 100 处
              </div>
            </el-collapse-item>
          </el-collapse>
          <!-- 转录文本内容：按所选版本自身的状态渲染（2026-11-02 U3） -->
          <div v-if="transcriptLoading" style="text-align: center; padding: 40px; color: var(--app-text-secondary);">
            <el-icon class="is-loading" style="font-size: 24px;"><Loader2 /></el-icon>
            <div style="margin-top: 8px;">正在加载「{{ transcriptViewLabel }}」…</div>
          </div>
          <el-alert
            v-else-if="transcriptState.status === 'error'"
            type="error"
            :closable="false"
            show-icon
            class="transcript-error"
          >
            <template #title>
              读取「{{ transcriptViewLabel }}」失败：{{ transcriptState.error }}
            </template>
            <div style="margin-top: 8px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
              <el-button size="small" type="primary" plain @click="retryTranscript">重试</el-button>
              <span style="font-size: 12px; color: var(--app-text-secondary);">
                这里不会改用其他版本的内容——切换上方版本可查看仍然可读的那一份。
              </span>
            </div>
          </el-alert>
          <el-empty
            v-else-if="transcriptState.status === 'absent'"
            :description="`该任务没有「${transcriptViewLabel}」这个版本`"
          />
          <!-- 用 v-html 渲染（内容已转义）：搜索需要在 DOM 里插 <mark>，文本插值会被 Vue 的 patch 拆掉 -->
          <pre
            v-else-if="displayTranscript"
            ref="transcriptBodyRef"
            class="transcript-text"
            v-html="transcriptHtml"
          ></pre>
          <el-empty v-else :description="`「${transcriptViewLabel}」内容为空`" />
        </div>

        <div
          v-else-if="resultTab === 'summary'"
          ref="resultBodyRef"
          class="markdown-body"
          style="line-height: 1.8; font-size: 14px; position: relative; min-height: 80px;"
        >
          <!-- 切版本加载态：正文最长 2 万多字，拉取+渲染有空窗，
               不给反馈就会被读成"点了版本正文没更新" -->
          <div v-if="versionLoading" style="display: flex; align-items: center; justify-content: center; padding: 48px 0; color: var(--app-text-secondary); font-size: 13px;">
            <el-icon class="is-loading" style="margin-right: 6px;"><Loader2 /></el-icon>
            正在加载 v{{ activeVersion }}…
          </div>
          <div v-else v-html="renderedResult" />
        </div>
        <!-- 思维导图 -->
        <div v-else-if="resultTab === 'mindmap'" style="min-height: 400px; position: relative;">
          <div v-if="mindmapLoading" style="position: absolute; inset: 0; z-index: 2; display: flex; align-items: center; justify-content: center; background: rgba(255,255,255,0.85);">
            <div style="text-align: center; color: var(--app-text-secondary);">
              <el-icon class="is-loading" style="font-size: 24px;"><Loader2 /></el-icon>
              <div style="margin-top: 8px;">正在生成思维导图...</div>
            </div>
          </div>
          <div ref="mindmapContainer" class="mindmap-container" style="width: 100%; height: 560px; overflow: auto; background: #fff; border-radius: 4px;">
            <div v-if="!mindmapReady && !mindmapLoading && !job?.result_text" style="text-align: center; padding: 40px; color: var(--app-text-secondary);">
              该任务没有总结结果，无法生成思维导图（可先重新总结或到工作台重做）
            </div>
            <div v-else-if="!mindmapReady && !mindmapLoading" style="text-align: center; padding: 40px; color: var(--app-text-secondary);">
              思维导图未生成或上次生成失败，点击上方「思维导图」标签重试
            </div>
          </div>
        </div>
      </el-card>

      <!-- 空状态：加载失败时不再叠加「该任务没有结果文本」（上方错误卡已说明原因） -->
      <el-empty v-else-if="!loading && !loadError" description="该任务没有结果文本">
        <!-- ★ 必须带 restore 参数：光 push('/') 到的是「没有这个任务」的空白工作台，用户还得再去历史里找一遍 -->
        <el-button
          v-if="job?.status === 'failed'"
          type="primary"
          @click="router.push(buildRestoreRoute(job.id))"
        >去处理</el-button>
      </el-empty>
    </div>

    <!-- 错误信息 -->
    <el-alert
      v-if="job?.error"
      :title="job.error"
      type="error"
      :closable="false"
    />

    <!-- 追问聊天（ChatPanel：SSE 流式 + 思考过程 + 引用源 + 编辑/重发） -->
    <ChatPanel
      v-if="job?.status === 'completed' && !isStreaming"
      :job-id="job?.id"
    />
  </div>
</template>

<style scoped>
/* 结果页标题：占满剩余宽度、超长省略（字号/字重沿用全局 .page-title） */
.result-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-bubble-user {
  background: var(--app-accent-1);
  color: #fff;
}
.chat-bubble-ai {
  background: rgba(var(--app-dim-color, 11, 17, 32), 0.5);
  color: var(--app-text);
}
.tech-info-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin: 4px 0 12px;
}
.tech-info-hint {
  font-size: 12px;
  color: var(--app-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 结果 tab：原生 button（键盘可用）→ 清掉按钮默认外观，视觉与原 div 一致 */
.result-tab {
  border: 0;
  background: none;
  font-family: inherit;
  font-size: inherit;
  line-height: inherit;
}
.result-tab:focus-visible,
.version-chip:focus-visible {
  outline: 2px solid var(--app-accent-1);
  outline-offset: 2px;
  border-radius: 6px;
}
.version-chip {
  /* button 默认字体不继承：不写会变成浏览器默认 Serif */
  font-family: inherit;
  display: inline-flex;
  align-items: center;
  /* ★ gap 2px 会把 v1/基础/更新/类型/模型/时间/字数 挤成一串读不出边界（2026-10-21）；
     长内容允许内部换行，别让整块被压窄 */
  flex-wrap: wrap;
  max-width: 100%;
  padding: 8px 14px;
  border: 1.5px solid var(--app-border);
  border-radius: 8px;
  cursor: pointer;
  transition: all 0.2s ease;
  background: transparent;
  font-size: 12px;
  /* ★ 行内 12px：v1/基础/最新/类型/模型/时间/字数 是 7 段异构信息，8px 时读不出分组边界 */
  gap: 6px 12px;
}
.version-chip:hover {
  border-color: var(--app-accent-1);
  background: rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.08);
}
.version-chip.active {
  border-color: var(--app-accent-1);
  background: rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.15);
}
/* 版本 chip 里的模型名：太长时省略，完整名走 title 悬停 */
.version-chip__model {
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--app-text-secondary);
  margin-left: 4px;
}

/* 搜索命中高亮：<mark> 由脚本在渲染后的 DOM 上插入
   （不是 v-html 里写死的——markdown 重排后源码字符位与 DOM 位置对不上）
   ★ 两个搜索作用域（总结 .markdown-body / 转录 .transcript-text）都是 v-html 注入的，
   拿不到 scoped 的 data-v 属性 ⇒ 必须 :deep() 穿透，否则这四条规则一条都不生效，
   高亮退回浏览器默认的亮黄底黑字（暗色主题下极刺眼）。实测过的坑，别改回裸选择器。 */
.markdown-body :deep(.search-hit),
.transcript-text :deep(.search-hit) {
  background: rgba(250, 204, 21, 0.38);
  color: inherit;
  border-radius: 2px;
  padding: 0 1px;
}
.markdown-body :deep(.search-hit--current),
.transcript-text :deep(.search-hit--current) {
  background: var(--app-accent-1);
  color: #fff;
  box-shadow: 0 0 0 1px rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.5);
}
html[data-theme='dark'] .markdown-body :deep(.search-hit),
html[data-theme='dark'] .transcript-text :deep(.search-hit) {
  background: rgba(250, 204, 21, 0.32);
  color: inherit;
}
html[data-theme='dark'] .markdown-body :deep(.search-hit--current),
html[data-theme='dark'] .transcript-text :deep(.search-hit--current) {
  background: var(--app-accent-1);
  color: #0b1120;
}

/* 流式思考过程 */
.streaming-thinking-box {
  margin-bottom: 12px;
  border: 1px dashed var(--app-accent-1);
  border-radius: 8px;
  background: rgba(var(--app-accent-1-rgb), 0.06);
}
.streaming-thinking-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 10px;
  cursor: pointer;
}
.streaming-thinking-label {
  font-size: 13px;
  color: var(--app-accent-1);
}
.streaming-thinking-text {
  margin: 0;
  padding: 0 10px 10px;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--app-thinking-text);
  max-height: 300px;
  overflow-y: auto;
}

/* 转录文本 */
.transcript-text {
  margin: 0;
  padding: 16px;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 13.5px;
  line-height: 1.7;
  background: var(--app-preview-bg);
  border-radius: 6px;
  max-height: 70vh;
  overflow-y: auto;
  font-family: 'Consolas', 'Monaco', 'Source Code Pro', monospace;
}

/* 校正改动明细 */
.correction-diff-item {
  font-size: 12.5px;
  line-height: 1.8;
  padding: 2px 0;
  word-break: break-word;
}
.correction-diff-item .diff-ts {
  color: var(--app-text-secondary);
  margin-right: 6px;
  font-family: 'Consolas', 'Monaco', 'Source Code Pro', monospace;
}
.correction-diff-item .diff-before {
  color: #e6a23c;
}
.correction-diff-item .diff-arrow {
  color: var(--app-text-secondary);
  margin: 0 6px;
}
.correction-diff-item .diff-after {
  color: #67c23a;
}

/* 思维导图容器 */
.mindmap-container {
  width: 100%;
  min-height: 400px;
  background: var(--app-preview-bg);
  border-radius: 4px;
}
.mindmap-container :deep(svg) {
  width: 100% !important;
  height: auto !important;
  min-height: 400px;
}

/* ========== 章节目录（U8） ========== */
.toc-block {
  margin-bottom: 14px;
  padding: 10px 14px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--app-hover-bg, transparent);
}
.toc-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.toc-title {
  font-size: 12px;
  font-weight: 650;
  color: var(--app-text-heading);
  letter-spacing: 0.02em;
}
.toc-head .el-button {
  margin-left: auto;
}
.toc-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 8px;
  max-height: 260px;
  overflow-y: auto;
}
/* 用原生 button：鼠标/键盘都能用（U10 的可访问性要求从新控件开始守） */
.toc-item {
  display: block;
  width: 100%;
  /* ★ 绝不能省：.toc-list 是「max-height + overflow-y:auto」的纵向 flex 容器，
     而本项带 overflow:hidden ⇒ 主轴上的 auto 最小尺寸退化成 0，flex-shrink 会把
     39 个标题压成每个只剩 padding 的 8px 高，文字只剩顶部一条（看起来全是点儿）。
     目录该滚动而不是被压缩，所以显式禁止收缩。 */
  flex: 0 0 auto;
  text-align: left;
  padding: 4px 8px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--app-text);
  font-size: 12.5px;
  line-height: 1.5;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: inherit;
}
.toc-item:hover,
.toc-item:focus-visible {
  background: var(--app-chip-active-soft, rgba(64, 158, 255, 0.12));
  color: var(--app-accent-1);
  outline: none;
}
/* ★ 跳段落点高亮：标题和正文都来自 v-html，拿不到 scoped 的 data-v 属性，
   必须用 :deep() 穿透，否则规则一条都命中不了（同 scoped 块里 .search-hit 就是这个坑）。 */
.markdown-body :deep(.result-heading-flash) {
  border-radius: 4px;
  animation: result-heading-flash 1.6s ease-out;
}
/* 跳转后标题别贴着滚动容器顶边，留一口气 */
.markdown-body :deep(h2),
.markdown-body :deep(h3) {
  scroll-margin-top: 12px;
}
/* ★ 颜色别用 --app-chip-active-soft：亮色主题下它只有 0.1 透明度，白底上几乎看不见。
   直接压 accent 主色，两个主题都能看出"闪了一下"（实测亮/暗各拍过一张）。 */
@keyframes result-heading-flash {
  0% {
    background: rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.32);
    box-shadow: 0 0 0 6px rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.32);
  }
  70% {
    background: rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.2);
    box-shadow: 0 0 0 6px rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.2);
  }
  100% {
    background: transparent;
    box-shadow: 0 0 0 6px transparent;
  }
}
.toc-item--h3 {
  padding-left: 22px;
  font-size: 12px;
  color: var(--app-text-secondary);
}

/* 详情加载失败提示卡（U6） */
.load-error-card {
  margin-bottom: 12px;
}

/* 转录读取失败块（U3） */
.transcript-error {
  margin-bottom: 8px;
}
</style>
