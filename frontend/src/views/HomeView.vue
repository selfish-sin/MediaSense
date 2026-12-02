<script setup>
import { ref, onMounted, onUnmounted, onActivated, computed, watch, nextTick } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useJobStore } from '../stores/jobStore'
import { useSettingsStore } from '../stores/settingsStore'
import { useModelStore } from '../stores/modelStore'
import { jobsApi, summaryApi } from '../utils/api'
import {
  buildPrecheckPayload,
  canSubmit,
  configFingerprint,
  describePrecheck,
  evaluatePrecheck,
} from '../utils/precheck'
import socket, {
  onAiToken, onAiDone, onPreview, onAiThinking,
  continueSummary,
} from '../utils/socket'
import { useBatchProgress } from '../composables/useBatchProgress'
import { isTerminalStatus } from '../utils/batchProgress'
import { useJobRestore } from '../composables/useJobRestore'
import { useJobCancel } from '../composables/useJobCancel'
import { createFailureNotifier } from '../utils/errorNotice'
// 提交成功的轻响：有后端凭据（接口已接受）才响，失败不响（失败另有提示音）
import { playSound } from '../utils/sound'
import { isSubmitShortcut } from '../utils/shortcut'
import BackendLogPanel from '../components/BackendLogPanel.vue'
import HomeAdvancedOptions from '../components/HomeAdvancedOptions.vue'
import HomeGoalPanel from '../components/HomeGoalPanel.vue'
import HomeInputPanel from '../components/HomeInputPanel.vue'
import HomeResultPanel from '../components/HomeResultPanel.vue'
import HomeTokenPanel from '../components/HomeTokenPanel.vue'
import JobProgressPanel from '../components/JobProgressPanel.vue'
import SplitPromptPanel from '../components/SplitPromptPanel.vue'
import ChatPanel from '../components/ChatPanel.vue'

const jobStore = useJobStore()
const router = useRouter()
const route = useRoute()
const settings = useSettingsStore()
const modelStore = useModelStore()

// 后台静默拉取失败提示（连续 3 次才提示一次，成功即重置，避免刷屏）
const statusCheckNotifier = createFailureNotifier('任务状态检查失败，请确认后端服务正常')

// ============ 输入区域状态 ============
// ★ 输入内容持久化到 sessionStorage（F5刷新不丢，关标签页清空）
const INPUT_STORAGE_KEY = 'yt_tool_input_state'

function saveInputState() {
  try {
    sessionStorage.setItem(INPUT_STORAGE_KEY, JSON.stringify({
      inputType: inputType.value,
      inputUrl: inputUrl.value,
      inputText: inputText.value,
      batchUrls: batchUrls.value,
      batch_id: batchResult.value?.batch_id || null,
    }))
  } catch { /* sessionStorage 不可用时静默降级 */ }
}

function loadInputState() {
  try {
    const raw = sessionStorage.getItem(INPUT_STORAGE_KEY)
    if (raw) {
      const s = JSON.parse(raw)
      if (s.inputType) inputType.value = s.inputType
      if (s.inputUrl) inputUrl.value = s.inputUrl
      if (s.inputText) inputText.value = s.inputText
      if (s.batchUrls) batchUrls.value = s.batchUrls
      if (s.batch_id) {
        batchResult.value = { batch_id: s.batch_id, count: 0, skipped: 0, summary: null }
        refreshBatchStatus()
      }
    }
  } catch { /* sessionStorage 不可用时静默降级 */ }
}

const inputType = ref('url')  // url / file / text / batch
const inputUrl = ref('')
const inputText = ref('')
const batchUrls = ref('')
// 重新处理的来源任务，仅用于提示和配置回填，不代表当前运行任务
const rerunSourceJobId = ref(null)

// 输入内容变化时持久化
watch([inputType, inputUrl, inputText, batchUrls], () => saveInputState(), { deep: true })

// 模型是否被用户手动改过（决定是否用「默认模型」填充）
const modelTouched = ref(false)
// ★ 2026-10-17：只有空值算「没选过」。原先把 glm-4.5-air / deepseek-v4-flash 也当旧默认，
//   但这两个 key 已从模型库删除，按字数自动切换到它们会让工作台提交一个不存在的模型。
function isLegacyModelSelection(key) {
  return !key
}
// ★ 2026-12-02：显式选择要跨刷新保留，自动填入的管理页默认模型不钉死。
function markModelTouched() {
  modelTouched.value = true
  settings.markModelChoiceExplicit()
}

// ── 转录引擎提示文案（engineHint/speakerDiarizationDesc/transcribeLanguageHint）
//    随高级选项卡迁至 components/HomeAdvancedOptions.vue（2026-09-12 slice-2） ──

// ★ Socket 监听解绑函数集合（onUnmounted 时逐个调用，只移除本组件注册的 handler）
let socketUnsubs = []

// ── 任务进度：已拆为 components/JobProgressPanel.vue（socket 监听/展开与滚动状态组件内自持） ──

// ── 系统日志：已拆为 components/BackendLogPanel.vue（useBackendLogs 组件内自持） ──

// ★ 批量任务结果与进度：Socket.IO batch_progress 实时推送为主；
//   socket 断开时降级为低频（10s）HTTP 轮询，重连后补拉一次对齐状态
// 逻辑抽离到 composables/useBatchProgress（socket 绑定+降级轮询自管理）
const { batchResult, refreshBatchStatus, syncWithSocket } = useBatchProgress()

// 跳转到任务详情页（批量任务的子任务点击）
function viewBatchJob(jobId) {
  router.push(`/result/${jobId}`)
}

// 进度卡模板引用：滚动/展开由 JobProgressPanel.reveal() 负责
const progressPanelRef = ref(null)

// 取消任务唯一实现（REST + 回执 + 失败可见）：工作台提交行/预览卡/批量面板共用
const { isCancelling, cancelJobRequest, cancelJobWithConfirm } = useJobCancel({
  onSettled: () => {
    progressPanelRef.value?.refreshQueue?.()
    if (batchResult.value?.batch_id) refreshBatchStatus()
  },
})

/** 提交后滚到任务进度（工作台第一眼）——等 DOM 更新（组件挂载）后再调用 */
function scrollToJobProgress() {
  nextTick(() => progressPanelRef.value?.reveal())
}

/** 批量提交后滚到批量进度面板（大进度条 + 当前子任务实时进度都在那里） */
function scrollToBatchProgress() {
  nextTick(() => {
    document.getElementById('batch-progress-section')?.scrollIntoView({
      behavior: 'smooth',
      block: 'start',
    })
  })
}

// 批量任务进行期间，进度统一由 BatchResultPanel（大进度条 + 当前子任务详情）承载，
// 单任务进度卡隐藏，避免同一时刻两处「任务进度」互相干扰
// ★ 批量文件（文件上传页多选提交）与批量 URL 共用同一个批量面板，同样隐藏单任务进度卡
const showSingleProgress = computed(() =>
  !(batchResult.value && (inputType.value === 'batch' || inputType.value === 'file')))

// ★ 等待确认的转录预览任务（同一时刻可以有多个）：后端进入 preview 会**释放处理槽位**
//   （backend/main.py:1195-1200），所以任务 A 停在待确认时，任务 B 照样能跑到预览。
//   预览卡只跟踪 currentJobId 一个，B 的 preview 事件会把 A 的正文顶掉，A 就再没有确认入口
//   （结果页无确认、历史页只有取消），只能等后端 1 小时超时自动继续（backend/main.py:1205）。
//   这里把每个待确认任务都记下来，在预览卡里按任务逐个给确认/取消。
//   注：批量面板的 confirm-preview 只对批量子任务有效，而批量固定不做预览确认
//   （backend/routers/jobs_batch.py 强制 preview_before_summary=False），挡不住这里的单任务场景。
const pendingPreviews = ref([])  // [{ jobId, title, text }]

// 预览卡当前跟踪的那个由 jobStore 呈现，这里只列「别的」仍待确认的任务
const otherPendingPreviews = computed(() =>
  pendingPreviews.value.filter(p => p.jobId !== jobStore.currentJobId))

/** 任务已离开 preview 态（确认继续 / 被取消 / 已出结果）→ 不再是待确认项 */
function dropPendingPreview(jobId) {
  if (!jobId) return
  pendingPreviews.value = pendingPreviews.value.filter(p => p.jobId !== jobId)
}

// ============ 组件挂载 ============
onMounted(async () => {
    await Promise.all([
    settings.init(),
    modelStore.loadModels(),
  ])
  // 追问模型列表由 ChatPanel 自行加载

  // 本地偏好里记的「是否手动选过模型」决定这次是否跟随管理页默认
  modelTouched.value = settings.modelChoiceExplicit
  // ★ 默认模型：用户在模型管理页设置了默认模型且当前未手动选过时，工作台默认选中它
  if (!modelTouched.value && isLegacyModelSelection(settings.selectedModel) && modelStore.defaultModel) {
    settings.selectedModel = modelStore.defaultModel
  }
  // ★ 2026-11-02（U9）：偏好里记住的模型可能已在模型管理页删除。
  //   直接提交一个不存在的 key 会让任务在 AI 阶段才失败 —— 这里当场回落到默认模型。
  if (settings.selectedModel && modelStore.models.length
      && !modelStore.models.some(m => m.key === settings.selectedModel)) {
    settings.selectedModel = modelStore.defaultModel || ''
  }

  // 恢复输入内容（sessionStorage）
  loadInputState()

  // ★ 路由参数处理（rerun / restore 检测 + 任务恢复）
  await handleRouteQuery()

  // 全局快捷键：Ctrl/Cmd + Enter 直接提交（不用滚到底部提交按钮）
  window.addEventListener('keydown', handleShortcutKeydown)

  // ============ Socket 事件监听 ============
  // ★ 关键改动：preview 事件不再仅限 currentJobId，任何任务进入 preview 都自动切换跟踪
  // onProgress/onLog 监听已随进度卡迁至 components/JobProgressPanel.vue（2026-09-12 slice-4）
  socketUnsubs.push(onAiToken((data) => {
    if (data.job_id === jobStore.currentJobId) {
      jobStore.appendAiToken(data)
    }
  }))
  socketUnsubs.push(onAiThinking((data) => {
    if (data.job_id === jobStore.currentJobId) {
      jobStore.appendAiThinking(data)
    }
  }))

  socketUnsubs.push(onAiDone((data) => {
    if (data.job_id === jobStore.currentJobId) {
      // ★ 来源信息（transcript_meta/ai_call_chain）只在任务详情里有：终态后补拉一次，
      //   流式任务不走 loadJob（不扰动结果区状态），只刷新这两个展示字段
      jobStore.refreshMeta(data.job_id)
      if (data.success) {
        _realTimeComplete = true       // ★ 标记实时完成
        jobStore.jobStatus = 'completed'
        jobStore.isProcessing = false
        // ★ 仅生成字幕等无流式输出的任务没有 ai_token 渐进填充，done 时补拉任务
        //   （result_text=转录文本，结果区/下载素材才有内容；总结任务已有流式文本则跳过）
        if (!jobStore.resultText) {
          // loadJob 内部失败会重新抛出：必须挂 catch，否则是悬空 Promise（unhandled rejection）。
          // 失败时任务已 completed 但 result_text 没补回来，结果区会长期停在「暂无结果」→ 必须可见
          jobStore.loadJob(data.job_id).catch((err) => {
            jobStore.addLog(`补拉任务结果失败: ${err?.message || '未知错误'}`)
            statusCheckNotifier.fail()
            ElMessage.error(`任务已完成但结果拉取失败，请刷新页面重试：${err?.message || '未知错误'}`, { duration: 8000 })
          })
        }
        jobStore.addLog('AI处理完成')
        tokenPanelRef.value?.refresh()  // 刷新Token统计
      } else {
        // ★ 失败必须"可见"：写日志 + 弹窗 + 落到失败态（此前只有日志行，
        //   结果区又命中"暂无结果"空态，用户表现为"只转圈、没提示"）
        jobStore.addLog(`处理失败: ${data.error || '未知原因'}`)
        jobStore.setFailed(data.error)
        ElMessage.error(`任务失败: ${data.error || '未知原因'}`, { duration: 8000 })
      }
    }
    // 批量子任务完成时刷新批量进度
    if (batchResult.value?.batch_id) {
      refreshBatchStatus()
    }
    // 任务已离开 preview 态（确认后开始总结 / 被取消 / 已出结果）→ 不再是待确认项
    dropPendingPreview(data.job_id)
  }))
  socketUnsubs.push(onPreview((data) => {
    // ★ 核心：preview 事件自动切换跟踪到该任务
    // 不管是不是当前 currentJobId，都切换过来让用户确认
    if (data.job_id !== jobStore.currentJobId) {
      console.log('[Preview自动切换] 从', jobStore.currentJobId, '切换到', data.job_id)
    }
    jobStore.currentJobId = data.job_id
    jobStore.setPreview(data)
    jobStore.isProcessing = true
    jobStore.saveState()
    // 记下每一个待确认任务（预览卡只跟踪 currentJobId 一个，见 pendingPreviews 注释）
    pendingPreviews.value = [
      ...pendingPreviews.value.filter(p => p.jobId !== data.job_id),
      { jobId: data.job_id, title: data.title || '', text: data.text || '' },
    ]
    // 滚动到预览区域
    nextTick(() => {
      document.getElementById('preview-section')?.scrollIntoView({ behavior: 'smooth' })
    })
  }))
  // 批量进度 socket 订阅与日志轮询由 useBatchProgress / useBackendLogs 自管理
})

// keep-alive: 批量进度与系统日志的轮询启停由各自 composable 的
// onActivated/onDeactivated 钩子处理，这里只保留任务相关的恢复逻辑
onActivated(async () => {
  // ★ 2026-12-02：从模型管理页改完默认模型切回来，未手动选过就跟随最新默认；
  //   放在 handleRouteQuery 之前，让 rerun/restore 的任务模型仍能覆盖它。
  if (!modelTouched.value && modelStore.defaultModel
      && settings.selectedModel !== modelStore.defaultModel) {
    settings.selectedModel = modelStore.defaultModel
  }
  // keep-alive 切回时处理路由参数（rerun / restore）
  await handleRouteQuery()

  // 检查任务是否已完成（切页期间可能跑完了）
  // ★ 必须同时对账 failed：此前只认 completed，任务在切走期间失败时
  //   isProcessing 永远停在 true → 永久转圈且无任何提示（静默失败的一种形态）
  if (jobStore.currentJobId && jobStore.isProcessing) {
    jobsApi.get(jobStore.currentJobId).then(job => {
      statusCheckNotifier.ok()
      if (job.status === 'completed' && jobStore.jobStatus !== 'completed') {
        jobStore.jobStatus = 'completed'
        jobStore.isProcessing = false
        jobStore.resultText = job.result_text || jobStore.resultText
        jobStore.addLog('任务已完成')
        tokenPanelRef.value?.refresh()
      } else if (job.status === 'failed' && jobStore.jobStatus !== 'failed') {
        jobStore.addLog(`任务失败: ${job.error || '未知原因'}`)
        jobStore.setFailed(job.error)
        ElMessage.error(`任务失败: ${job.error || '未知原因'}`, { duration: 8000 })
      }
    }).catch(() => statusCheckNotifier.fail())
  }
})

// 组件销毁时清理（keep-alive 不会触发，但路由从缓存中移除时会触发）
onUnmounted(() => {
  // ★ 只移除本组件注册的 socket 监听（不用全局 removeAllListeners，避免误清 keep-alive 其他组件）
  socketUnsubs.forEach(off => off())
  socketUnsubs = []
  window.removeEventListener('keydown', handleShortcutKeydown)
})

// ============ 配置加载失败：常驻提示 + 重试（U6）============
const retryingConfig = ref(false)
async function retryConfig() {
  if (retryingConfig.value) return
  retryingConfig.value = true
  try {
    await settings.init()
    if (settings.configError || settings.asrStatusError) {
      ElMessage.warning('仍有配置没加载成功，请先确认后端服务正常')
    } else {
      ElMessage.success('配置已重新加载')
    }
  } finally {
    retryingConfig.value = false
  }
}

// ============ 恢复默认配置（U9）============
// 偏好是自动记住的（改完即存），所以只需要一个「回到后端默认」的出口；
// 不提供「设为我的默认」按钮——那会让用户以为不点就不生效，与自动记忆矛盾。
async function handleResetPrefs() {
  try {
    await ElMessageBox.confirm(
      '恢复默认配置会清掉本机记住的任务目标、维度、模型与输出素材（不影响已提交的任务与结果）。确认？',
      '恢复默认配置',
      { type: 'warning', confirmButtonText: '恢复默认', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  settings.resetWorkbenchPrefs()
  modelTouched.value = false
  if (modelStore.defaultModel) settings.selectedModel = modelStore.defaultModel
  ElMessage.success('已恢复默认配置')
}

// ============ 桌面通知 ============
let lastNotifiedJobId = null
let _realTimeComplete = false  // ★ 标记任务是否实时完成（区分历史加载和实时完成）

watch(() => jobStore.jobStatus, (newStatus) => {
  if (newStatus === 'completed' && _realTimeComplete && jobStore.currentJobId && jobStore.currentJobId !== lastNotifiedJobId) {
    _realTimeComplete = false  // 重置，防止重复通知
    lastNotifiedJobId = jobStore.currentJobId
    if ('Notification' in window && Notification.permission === 'granted') {
      const title = jobStore.resultText.slice(0, 50).replace(/\n/g, ' ') + '...'
      new Notification('任务处理完成', {
        body: title || '点击查看结果',
        icon: '/favicon.ico',
      })
    } else if ('Notification' in window && Notification.permission !== 'denied') {
      Notification.requestPermission().then(perm => {
        if (perm === 'granted') {
          const title = jobStore.resultText.slice(0, 50).replace(/\n/g, ' ') + '...'
          new Notification('任务处理完成', {
            body: title || '点击查看结果',
            icon: '/favicon.ico',
          })
        }
      })
    }
  }
  if (newStatus === 'failed') {
    if ('Notification' in window && Notification.permission === 'granted') {
      new Notification('任务处理失败', { body: '请查看日志了解详情', icon: '/favicon.ico' })
    }
  }
})

// ============ 提交任务 ============
// 提交请求进行中：**全函数单飞锁 + 按钮 loading**。
// ★ 2026-11-02：此前 submitting 只在末尾的单任务分支置位，批量 URL（batch）与批量文件
//   （batchFiles）在置位之前就 `await` 返回了 → 慢响应下重复点击 / 快捷键会重复提交整批，
//   平白多出一批排队任务和模型调用费用。现在锁从函数第一行持到请求真正结束（成功/失败都释放），
//   按钮 loading、回车提交、Ctrl+Enter 快捷键共用这一把锁。
// ★ 不用 isProcessing 禁用按钮：任务进行中仍要能继续提交（入队后逐个处理）。
const submitting = ref(false)

async function handleSubmit() {
  if (submitting.value) return
  submitting.value = true
  try {
    await submitTask()
  } finally {
    submitting.value = false
  }
}

// ★ 任务前预检（2026-11-18 / 3.2）：block 直接拦、warn 确认一次（配置变了要重新确认）。
//   预检接口不可用时**显式告知并放行**——不能假装检查过了，也不能因为检查坏了就卡住提交。
const confirmedPrecheckFingerprint = ref('')

async function guardByPrecheck() {
  const payload = buildPrecheckPayload({
    dimensions: settings.selectedDimensions,
    model: settings.selectedModel,
    textChars: inputType.value === 'text' ? inputText.value.length : null,
  })
  let report
  try {
    const response = await summaryApi.precheck(payload)
    report = response?.data ?? response
  } catch {
    ElMessage.warning('预检不可用，本次跳过检查（不影响提交）')
    return true
  }
  if (!canSubmit(report)) {
    ElMessageBox.alert(describePrecheck(report), '配置有问题，已阻止提交', {
      confirmButtonText: '知道了',
      type: 'error',
    })
    return false
  }
  const result = evaluatePrecheck(report)
  if (!result.needsConfirm) return true
  const fingerprint = configFingerprint(payload)
  if (confirmedPrecheckFingerprint.value === fingerprint) return true
  try {
    await ElMessageBox.confirm(describePrecheck(report), '提交前确认', {
      confirmButtonText: '仍然提交',
      cancelButtonText: '返回修改',
      type: 'warning',
    })
    confirmedPrecheckFingerprint.value = fingerprint
    return true
  } catch {
    return false
  }
}

async function submitTask() {
  // 同步自定义选项值
  syncCustomToOptions()

  if (!(await guardByPrecheck())) return

  // 提示词覆盖（关闭时清除，避免粘滞覆盖维度配置）
  if (usePromptOverride.value && promptOverride.value) {
    settings.advancedOptions.edited_prompt = promptOverride.value
  } else {
    delete settings.advancedOptions.edited_prompt
  }

  // ★ 完全自定义提示词库：TemplatesView 启用时，full_override 覆盖一切维度拼装
  if (settings.useFullOverride && settings.fullOverride) {
    settings.advancedOptions.full_override = settings.fullOverride
  } else {
    delete settings.advancedOptions.full_override
  }

  // ★ 维度「+ 自定义」指引：预览用 buildCustomPrompt，提交也必须带上
  const dimCustom = settings.buildCustomPrompt()
  const baseCustom = (settings.advancedOptions.custom_prompt || '').trim()
  const mergedCustom = [dimCustom, baseCustom].filter(Boolean).join('\n\n')

  // 批量提交（批量 URL / 批量文件）共用的 options 构造：与单任务同一套参数
  function buildBatchOptions() {
    // ★ 完全自定义提示词库 + 维度自定义指引（同单任务处理）
    const opts = { ...settings.advancedOptions, dimensions: { ...settings.selectedDimensions } }
    // ★ 输出素材与单任务对齐：结果过滤字段 + 视频→download_video（既有后端选项）
    opts.output_options = [...settings.outputOptions]
    opts.download_video = settings.outputOptions.includes('video')
    if (settings.useFullOverride && settings.fullOverride) {
      opts.full_override = settings.fullOverride
    } else {
      delete opts.full_override
    }
    if (mergedCustom) {
      opts.custom_prompt = mergedCustom
    }
    if (!(usePromptOverride.value && promptOverride.value)) {
      delete opts.edited_prompt
    }
    return opts
  }

  const jobData = {
    input_type: inputType.value,
    model: settings.selectedModel,
    // ★ 模块化提示词：优先传 dimensions；summary_type 作为兼容字段保留
    summary_type: settings.selectedSummaryType,
    dimensions: { ...settings.selectedDimensions },
    options: {
      ...settings.advancedOptions,
      dimensions: { ...settings.selectedDimensions },
      output_options: [...settings.outputOptions],
      // ★ 输出素材「视频」接通既有后端选项：勾选才真实下载视频原件（默认仅音频）
      download_video: settings.outputOptions.includes('video'),
      ...(mergedCustom ? { custom_prompt: mergedCustom } : {}),
    },
    do_summary: settings.doSummary,
    force_new: inputType.value === 'url',
    preview_before_summary: settings.previewBeforeSummary,
    output_options: [...settings.outputOptions],  // 输出内容选择（结果页过滤，restore 回填用）
  }
  if (inputType.value === 'url') {
    if (!inputUrl.value.trim()) { ElMessage.warning('请输入视频URL'); return }
    jobData.input_url = inputUrl.value.trim()
  } else if (inputType.value === 'file') {
    // ★ 多选上传：已上传完成的文件（上传队列由输入面板持有）
    const ready = inputPanelRef.value?.getReadyFiles?.() || []
    if (ready.length === 0) {
      // 没有待提交文件：可能是回填的历史任务（路径不在暂存目录，只能重新上传）
      if (!uploadedFilePath.value) { ElMessage.warning('请先上传文件'); return }
      jobData.input_file_path = uploadedFilePath.value
    } else if (ready.length === 1) {
      // ★ 单个文件走既有单任务路径（行为与从前完全一致）
      jobData.input_file_path = ready[0].filePath
    } else {
      // 多个文件 → 一次排进处理队列（后端建共享 batch_id 的子任务，并发 2 其余排队）
      try {
        const res = await jobsApi.batchFiles({
          file_paths: ready.map(f => f.filePath),
          options: buildBatchOptions(),
          model: settings.selectedModel,
          summary_type: settings.selectedSummaryType,
          dimensions: { ...settings.selectedDimensions },
          do_summary: settings.doSummary,
        })
        batchResult.value = {
          batch_id: res.batch_id,
          count: res.count,
          skipped: 0,
          invalidLines: [],
          summary: null,
        }
        // 已提交的文件从列表里摘掉（没传成功的留在列表里可重试）
        inputPanelRef.value?.removeSubmitted?.(ready.map(f => f.filePath))
        ElMessage.success(`已提交 ${res.count} 个文件任务，进入处理队列（其余排队等待）`)
        playSound('submit')
        refreshBatchStatus()
        syncWithSocket(socket.connected)
        scrollToBatchProgress()
      } catch (err) {
        ElMessage.error(err.message); return
      }
      return
    }
  } else if (inputType.value === 'text') {
    if (!inputText.value.trim()) { ElMessage.warning('请输入文本内容'); return }
    jobData.input_text = inputText.value.trim()
  } else if (inputType.value === 'batch') {
    const urls = batchUrls.value.split('\n').map(u => u.trim()).filter(u => u)
    if (urls.length === 0) { ElMessage.warning('请输入至少一个URL'); return }
    // ★ 传完整参数（和单任务一致），后端负责去重+batch_id聚合
    try {
      const res = await jobsApi.batch({
        urls,
        options: buildBatchOptions(),
        model: settings.selectedModel,
        summary_type: settings.selectedSummaryType,
        dimensions: { ...settings.selectedDimensions },
        do_summary: settings.doSummary,
        // ★ 批量固定不做转录预览确认（后端 batch_submit 同样强制忽略），流程统一直通总结
      })
      batchResult.value = {
        batch_id: res.batch_id,
        count: res.count,
        skipped: res.skipped || 0, // 语义 = 无效行数（批量永不去重跳过）
        invalidLines: res.invalid_lines || [],
        summary: null,
      }
      // 非 URL 行不静默吞：行号原样告警（后端只清洗不去重，提交几行跑几行）
      if (res.invalid_lines && res.invalid_lines.length > 0) {
        const badInfo = res.invalid_lines.map(i => `第${i.line}行「${String(i.text).slice(0, 30)}」`).join('、')
        ElMessage.warning({
          message: `${res.invalid_lines.length} 行不是有效链接，未提交: ${badInfo}`,
          duration: 5000,
        })
      }
      ElMessage.success(`已提交 ${res.count} 个批量任务，将按顺序逐个执行`)
      playSound('submit')
      // 立即拉一次进度；后续由 batch_progress 推送实时更新（断线时自动降级轮询）
      refreshBatchStatus()
      syncWithSocket(socket.connected)
      scrollToBatchProgress()
      return
    } catch (err) {
      ElMessage.error(err.message); return
    }
  }

  // ★ 串行队列：任务进行中再提交 = 入队（后端按提交顺序逐个处理）
  //   入队不能重置当前任务的跟踪状态与结果区，否则用户正在看的进度/结果被冲掉
  const queueMode = isProcessing.value && !!jobStore.currentJobId

  // 重置结果区状态（仅空闲提交时；editMode/resultTab 由结果组件自持，经 expose reset 复位）
  if (!queueMode) resultPanelRef.value?.reset()

  try {
    await jobStore.submitJob(jobData, { queueMode })
    ElMessage.success(
      queueMode
        ? '已加入队列，将按顺序依次处理'
        : (rerunSourceJobId.value ? '已创建新的重新处理任务' : '任务已提交')
    )
    playSound('submit')
    rerunSourceJobId.value = null
    progressPanelRef.value?.refreshQueue()
    if (!queueMode) scrollToJobProgress()
  } catch (err) {
    ElMessage.error(err.message)
  }
}

// ============ 快捷键：Ctrl/Cmd + Enter 直接提交 ============
// 目的：在顶部输入区粘完链接即可开始，不必滚到底部提交按钮（与按钮同一入口 handleSubmit）。
// 两道守卫：
//  - 路由守卫：HomeView 被 keep-alive 缓存（App.vue include=['HomeView']），window 监听切页后仍存活，
//    只在 home 路由响应，避免历史/模型页误提交；
//  - 追问框守卫：ChatPanel 输入区内 Ctrl+Enter 语义属于聊天，不劫持以免误提交新任务。
function handleShortcutKeydown(e) {
  if (route.name !== 'home') return
  if (!isSubmitShortcut(e)) return
  if (e.target instanceof HTMLElement && e.target.closest('.chat-input-area')) return
  if (submitting.value) return
  e.preventDefault()
  handleSubmit()
}

// ============ 文件上传 ============
// 上传交互（多选/上传队列/进度/重试）在 components/HomeInputPanel.vue 内部，
// 父组件只在提交时通过 ref 取「已上传完成的文件」。
// uploadedFilePath/Name 仅供 useJobRestore 回填历史任务用（回填的路径在任务目录里，
// 不能直接再提交——需要用户重新选文件）。
const uploadedFilePath = ref('')
const uploadedFileName = ref('')
// 输入面板模板引用（取已上传文件 / 提交后摘掉已提交项）
const inputPanelRef = ref(null)

// ============ 转录预览确认/取消 ============
// ★ 2026-11-02：确认改为**等后端回执**（socket ack）。此前 emit 完立刻把状态改成 summarizing，
//   连接断开或任务已超时离开预览态时界面照旧宣称「已确认」，用户以为在跑其实任务没动。
const confirmingPreview = ref(false)

async function handleConfirmPreview() {
  const jobId = jobStore.currentJobId
  if (!jobId || confirmingPreview.value) return
  confirmingPreview.value = true
  try {
    await continueSummary(jobId, jobStore.previewText)
    jobStore.jobStatus = 'summarizing'
    jobStore.addLog('用户确认继续AI总结...')
    // 批量任务确认后刷新进度
    if (batchResult.value?.batch_id) {
      setTimeout(() => refreshBatchStatus(), 1000)
    }
  } catch (err) {
    // 保持 preview 态：预览卡还在，用户可以重试（或看清原因后自己去历史页处理）
    ElMessage.error(`确认失败：${err?.message || err}`)
  } finally {
    confirmingPreview.value = false
  }
}

async function handleCancelPreview() {
  const jobId = jobStore.currentJobId
  if (!jobId) return
  const ok = await cancelJobWithConfirm(jobId, {
    title: '取消转录预览',
    message: '取消后这个任务不会继续 AI 总结（转录文本仍留在任务记录里）。确认？',
    confirmButtonText: '取消这个任务',
  })
  if (ok) dropPendingPreview(jobId)
}

// ★ 按 jobId 确认某个任务的转录预览（批量子任务从批量面板来，
//   其它待确认的单任务从预览卡的「另有任务…」行来——两者都按 jobId 取后端 preview_text，
//   不依赖 currentJobId，因此不会确认到别的任务上）
async function confirmBatchPreview(jobId) {
  if (!jobId || confirmingPreview.value) return
  confirmingPreview.value = true
  // 先加载该任务的 preview_text
  try {
    const job = await jobsApi.get(jobId)
    if (job.status !== 'preview') {
      ElMessage.warning('该任务已不在预览状态')
      refreshBatchStatus()
      return
    }
    // 切换跟踪到该任务并发送确认
    jobStore.currentJobId = jobId
    jobStore.jobStatus = 'preview'
    jobStore.isProcessing = true
    jobStore.previewText = job.preview_text || ''
    jobStore.jobTitle = job.title || job.input_url || ''
    await continueSummary(jobId, job.preview_text || '')
    jobStore.jobStatus = 'summarizing'
    jobStore.addLog('用户确认继续AI总结...')
    jobStore.saveState()
    dropPendingPreview(jobId)
    ElMessage.success('已确认，AI总结进行中...')
    playSound('submit')
    setTimeout(() => refreshBatchStatus(), 1500)
  } catch (err) {
    ElMessage.error(`确认失败：${err?.message || err}`)
  } finally {
    confirmingPreview.value = false
  }
}

/** 取消某个待确认的预览任务（批量面板行内入口）：走后端确认，失败不移出列表 */
async function cancelBatchPreview(jobId) {
  const ok = await cancelJobRequest(jobId)
  if (ok) dropPendingPreview(jobId)
}

// ★ 批量子任务取消（2026-09-13 用户反馈：批量面板缺取消按钮）。
//   走 useJobCancel 的统一实现（REST + 回执 + 失败可见），与其它取消入口同一套语义。
async function cancelBatchJob(jobId) {
  await cancelJobRequest(jobId)
}

// 取消剩余：批量内全部未终态子任务（含排队中与运行中）一次性取消
async function cancelBatchRemaining() {
  const targets = (batchResult.value?.summary?.jobs || [])
    .filter(j => !isTerminalStatus(j.status))
    .map(j => j.id)
  if (!targets.length) return
  try {
    await ElMessageBox.confirm(
      `确定取消剩余 ${targets.length} 个任务？正在运行的任务也会中断。`,
      '取消批量任务',
      { type: 'warning', confirmButtonText: '取消这些任务', cancelButtonText: '再想想' }
    )
  } catch {
    return
  }
  try {
    const res = await jobsApi.batchCancel(targets)
    ElMessage.success(res.message || `已取消 ${res.cancelled_count} 个任务`)
  } catch (err) {
    ElMessage.error('批量取消失败: ' + (err?.message || err))
  }
  setTimeout(() => refreshBatchStatus(), 800)
}

// ============ 取消任务 ============
// ★ 2026-11-02：此前 socket emit 后立即 reset + 提示「任务已取消」——后端没收到也一样。
//   现改为等 REST 回执（useJobCancel 统一实现），并**保留任务卡**：
//   取消是终态，不是「这个任务没存在过」；失败时任务与进度原地可见，可直接重试。
async function handleCancelJob() {
  const jobId = jobStore.currentJobId
  if (!jobId) return
  await cancelJobWithConfirm(jobId)
}

// ============ 计算属性 ============
const isPreviewState = computed(() => jobStore.jobStatus === 'preview')
const isProcessing = computed(() => jobStore.isProcessing)
// 无任务时「结果 / 系统日志」是两张空卡，却占掉下方近半屏。收起后提交与产出回到同一视野；
// 失败/取消态仍显示（currentJobId 还在），用户看得见结果、能重试。
const hasWork = computed(() =>
  !!jobStore.currentJobId || !!jobStore.resultText || jobStore.isProcessing
)

// 输出素材选择已收进 settingsStore.outputOptions（v4：真实过滤结果页下载素材 + video→download_video）

// 渲染节流（useRafMarkdown）/文件列表/结果 Tab/思维导图/编辑/导出/重总结/复制：
// 已随结果区迁至 components/HomeResultPanel.vue（2026-09-12 slice-B）

// ============ 自定义选项输入（保留兼容，新系统由 DimensionSelector 管理） ============
const customPrompt = ref('')

// 同步自定义值到 advancedOptions（保留兼容入口）
function syncCustomToOptions() {
  settings.advancedOptions.custom_prompt = customPrompt.value
}

// 提示词覆盖（handleSubmit 组装与 useJobRestore 回填用；预览展示已由 DimensionSelector 承载）
const promptOverride = ref('')
const usePromptOverride = ref(false)

// ============ rerun/restore 路由参数处理与任务配置回填 ============
// 逻辑抽离到 composables/useJobRestore（依赖注入视图状态，供 onMounted/onActivated 复用）
const { handleRouteQuery } = useJobRestore({
  inputType, inputUrl, inputText,
  uploadedFilePath, uploadedFileName,
  customPrompt, promptOverride, usePromptOverride,
  rerunSourceJobId,
  settings, jobStore, route, router,
  scrollToJobProgress,
})

// ============ 结果在线编辑/重新总结/复制：已随结果区迁至 components/HomeResultPanel.vue（2026-09-12 slice-B） ============

// 结果卡模板引用：提交新任务时复位其内部 editMode/resultTab（组件 expose reset）
const resultPanelRef = ref(null)

// ============ Token 统计：已拆为 components/HomeTokenPanel.vue（数据加载组件内自持） ============
const tokenPanelRef = ref(null)

/* 追问聊天逻辑已抽离到 ChatPanel 组件，统一支持 SSE 流式/思考过程/引用源/编辑重发 */
</script>

<template>
  <div class="home-workbench">

    <!-- 配置加载失败常驻提示（U6）：只写 console 时，页面显示的"默认值"看起来就像正常状态 -->
    <el-alert
      v-if="settings.configError || settings.asrStatusError"
      type="warning"
      :closable="false"
      show-icon
      class="config-error-alert"
    >
      <template #title>工作台配置没有完整加载，下面看到的是默认值</template>
      <div class="config-error-body">
        <p v-if="settings.configError">提示词维度/配方：{{ settings.configError }}</p>
        <p v-if="settings.asrStatusError">转录引擎状态：{{ settings.asrStatusError }}</p>
        <el-button size="small" plain :loading="retryingConfig" @click="retryConfig">重试加载</el-button>
      </div>
    </el-alert>

    <!-- 输入区（已拆为 HomeInputPanel 组件，2026-09-12 slice-A） -->
    <HomeInputPanel
      ref="inputPanelRef"
      v-model:input-type="inputType"
      v-model:input-url="inputUrl"
      v-model:input-text="inputText"
      v-model:batch-urls="batchUrls"
      :batch-result="batchResult"
      @refresh="refreshBatchStatus"
      @view-job="viewBatchJob"
      @confirm-preview="confirmBatchPreview"
      @cancel-preview="cancelBatchPreview"
      @cancel-job="cancelBatchJob"
      @cancel-batch="cancelBatchRemaining"
      @submit="handleSubmit"
    />

    <!-- 任务目标：输入之后第一个决定（总结 or 只要字幕），决定下面还配什么 -->
    <!-- 「恢复默认配置」挂在这张卡上：仅字幕模式下总结配置整卡隐藏，挂在那边就点不到了 -->
    <HomeGoalPanel @reset-prefs="handleResetPrefs" />

    <!-- 总结配置：仅总结成文模式需要（仅字幕模式整卡不渲染，少看一堆用不上的维度） -->
    <el-card v-if="settings.doSummary" class="wb-card" shadow="never">
      <template #header>
        <div class="card-head-row">
          <span class="wb-card-title">总结配置</span>
          <span class="card-head-hint">选一个预设配方即可开始，完整维度按需展开</span>
        </div>
      </template>
      <SplitPromptPanel />
    </el-card>

    <!-- 高级选项（已拆为 HomeAdvancedOptions 组件） -->
    <HomeAdvancedOptions @touch-model="markModelTouched" />

    <!-- 提交按钮 -->
    <div class="submit-row">
      <!-- 按钮文案随任务目标联动：仅生成字幕模式下明示"生成字幕"，按下前最后确认一次 -->
      <!-- 任务进行中不再禁用：继续提交 = 加入队列（串行逐个处理） -->
      <el-button
        class="submit-btn"
        type="primary"
        size="large"
        :loading="submitting"
        @click="handleSubmit"
      >{{ isProcessing ? '加入队列' : (settings.jobGoal === 'subtitle_only' ? '生成字幕' : '开始处理') }}</el-button>
      <el-button
        v-if="isProcessing"
        type="danger"
        size="large"
        plain
        :loading="isCancelling(jobStore.currentJobId)"
        @click="handleCancelJob"
      >{{ isCancelling(jobStore.currentJobId) ? '正在取消…' : '取消' }}</el-button>
    </div>

    <!-- 任务进度（已拆为 JobProgressPanel 组件）；批量时由 BatchResultPanel 承载，避免重复 -->
    <JobProgressPanel v-if="showSingleProgress" ref="progressPanelRef" />

    <!-- 固定结果栏（已拆为 HomeResultPanel 组件，2026-09-12 slice-B）；
         用 v-show 而非 v-if：组件实例与 expose 的 reset()/ref 始终可用，切任务不重建 -->
    <HomeResultPanel v-show="hasWork" ref="resultPanelRef" />

    <!-- 系统日志（已拆为 BackendLogPanel 组件）；无任务时同样不占空卡 -->
    <BackendLogPanel v-show="hasWork" />

    <!-- 转录预览：卡本身只跟踪 currentJobId 一个任务；其它仍待确认的任务在卡内逐个列出，
         否则它们被后来的 preview 事件顶掉后就只剩「等后端 1 小时超时自动继续」 -->
    <el-card v-if="isPreviewState || otherPendingPreviews.length" id="preview-section" class="wb-card" shadow="never">
      <template #header>
        <div class="card-head-row">
          <span class="wb-card-title">转录预览</span>
        </div>
      </template>
      <div v-if="otherPendingPreviews.length" style="margin-bottom: 12px;">
        <div
          v-for="p in otherPendingPreviews"
          :key="p.jobId"
          style="display: flex; align-items: center; gap: 8px; margin-bottom: 6px;"
        >
          <span style="font-size: 12px; color: var(--app-text-secondary);">
            另有任务「{{ p.title || p.jobId }}」也在等待确认转录文本
          </span>
          <el-button size="small" type="primary" :loading="confirmingPreview" @click="confirmBatchPreview(p.jobId)">确认继续</el-button>
          <el-button size="small" :loading="isCancelling(p.jobId)" @click="cancelBatchPreview(p.jobId)">取消</el-button>
        </div>
      </div>
      <template v-if="isPreviewState">
        <el-input
          v-model="jobStore.previewText"
          type="textarea"
          :rows="12"
          placeholder="转录文本"
          class="input-main"
        />
        <div class="submit-row" style="margin-bottom: 0;">
          <el-button
            type="primary"
            class="submit-btn"
            style="min-width: 180px !important;"
            :loading="confirmingPreview"
            @click="handleConfirmPreview"
          >
            {{ confirmingPreview ? '正在确认…' : '确认继续 AI 总结' }}
          </el-button>
          <el-button
            size="large"
            :loading="isCancelling(jobStore.currentJobId)"
            @click="handleCancelPreview"
          >{{ isCancelling(jobStore.currentJobId) ? '正在取消…' : '取消' }}</el-button>
        </div>
      </template>
    </el-card>

    <!-- 旧的结果展示区已合并到上方固定结果栏 -->

    <!-- 追问聊天（ChatPanel：SSE 流式 + 思考过程 + 引用源 + 编辑/重发） -->
    <ChatPanel v-if="jobStore.currentJobId" :job-id="jobStore.currentJobId" />

    <!-- Token 统计面板（已拆为 HomeTokenPanel 组件） -->
    <HomeTokenPanel ref="tokenPanelRef" />

  </div>
</template>

<style scoped>
/* 内容列与 .page-container 完全一致（2026-11-03 起 max-width 统一 1200），
   只保留工作台自身更松的下边距 */
.home-workbench {
  max-width: 1200px;
  margin: 0 auto;
  padding: 24px 24px 48px;
}

/* 配置加载失败提示（U6） */
.config-error-alert {
  margin-bottom: 16px;
}
.config-error-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.5;
}
.config-error-body p {
  margin: 0;
}

.wb-card {
  margin-bottom: 16px;
  /* 透明背景 + 毛玻璃 + 圆角 + 悬停 glow 已由 App.vue 全局 .wb-card 提供 */
}
/* 通用卡片头样式已提升至 App.vue 全局（.wb-card-title/.card-head-row/.card-head-hint/.card-head-actions），
   供 HomeView 拆出的子组件共用（2026-09-12 slice-0） */

/* 输入区样式随组件迁至 components/HomeInputPanel.vue（2026-09-12 slice-A）；
   .input-main 提升至 App.vue 全局（转录预览卡复用） */

/* 批量面板样式随组件迁至 components/BatchResultPanel.vue（2026-09-12 slice-3） */

/* 高级选项卡片样式随组件迁至 components/HomeAdvancedOptions.vue（2026-09-12 slice-2）；
   .adv-field-hint 提升至 App.vue 全局（批量面板复用） */

/* 系统日志面板样式随组件迁至 components/BackendLogPanel.vue（2026-09-12 slice-1） */

/* 进度卡样式随组件迁至 components/JobProgressPanel.vue（2026-09-12 slice-4） */
/* 结果卡样式（.result-card）随组件迁至 components/HomeResultPanel.vue（2026-09-12 slice-B） */

.submit-row {
  text-align: center;
  margin: 8px 0 20px;
  display: flex;
  justify-content: center;
  gap: 12px;
  flex-wrap: wrap;
}
.submit-btn {
  min-width: 220px !important;
  height: 46px !important;
  border: none !important;
  border-radius: 12px !important;
  font-weight: 700 !important;
  letter-spacing: 0.06em;
  background: linear-gradient(135deg, var(--app-accent-1), var(--app-accent-2)) !important;
  box-shadow: 0 8px 24px rgba(var(--app-accent-1-rgb), 0.35) !important;
}
.submit-btn:hover:not(:disabled) {
  filter: brightness(1.06);
  transform: translateY(-1px);
}
.submit-btn:disabled {
  opacity: 0.75;
}

/* 日志面板基础样式（.log-panel/.log-empty/.log-time）已提升至 App.vue 全局（2026-09-12 slice-0） */
/* 任务进度日志样式随组件迁至 components/JobProgressPanel.vue（2026-09-12 slice-4） */

/* 结果卡样式（.markdown-body/.thinking-*）随组件迁至 components/HomeResultPanel.vue（2026-09-12 slice-B） */

/* Token 统计样式随组件迁至 components/HomeTokenPanel.vue（2026-09-12 slice-5） */
</style>
