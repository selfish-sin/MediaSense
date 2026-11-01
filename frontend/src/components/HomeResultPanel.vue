<script setup>
/**
 * 结果卡片（HomeView 拆分二阶段 slice-B，2026-09-12）
 * - 自持结果区全部交互：图文/思维导图 Tab、在线编辑、导出、下载素材、重新总结、复制、思考过程
 * - 数据源为 jobStore（resultText/aiTokens/streamingThinking/currentJobId）与 settingsStore（summaryType）
 * - expose reset()：父组件提交新任务时复位（editMode=false + resultTab='markdown'，与原 handleSubmit 语义一致）
 */
import { ref, computed, watch, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Pencil, Check, X, Copy, Loader2, ArrowDown } from 'lucide-vue-next'
import { useJobStore } from '../stores/jobStore'
import { useSettingsStore } from '../stores/settingsStore'
import { jobsApi, exportApi, resultApi } from '../utils/api'
import { buildSamePromptPayload } from '../utils/jobActions'
import { buildJobFiles, filterJobFiles, jobFileDownloadUrl, EXPORT_FORMATS } from '../utils/jobFiles'
import { copyText } from '../utils/clipboard'
import { useRafMarkdown } from '../composables/useMarkdownRender'
import { createFailureNotifier } from '../utils/errorNotice'
import ResummarizeControl from './ResummarizeControl.vue'
import AiCallChain from './AiCallChain.vue'
import TranscriptProvenance from './TranscriptProvenance.vue'

const jobStore = useJobStore()
const settings = useSettingsStore()

// 思维导图渲染：markmap 体积较大，切到思维导图 Tab 时再动态加载
let transformer = null

const resultCardRef = ref(null)
const isProcessing = computed(() => jobStore.isProcessing)
// ★ 思考型模型占位（2026-10-05）：思考已滚动而正文未出时，正文区给明确反馈而非空白
const isThinkingPending = computed(() =>
  jobStore.isProcessing && !jobStore.resultText && !!jobStore.streamingThinking
)

// ★ rAF 节流渲染 Markdown：每帧最多渲染一次，避免高频 token 推送导致 O(n) 重渲染堆积
// （逻辑抽离到 composables/useMarkdownRender，组件卸载时自清 rAF 回调）
// 总结流式期间不解析公式（$ 未闭合会闪），流式结束后一次性渲染 KaTeX
const { html: renderedResult } = useRafMarkdown(
  () => jobStore.resultText,
  { shouldUseMath: () => jobStore.jobStatus !== 'summarizing' },
)

// ============ 结果区 Tab 管理 ============
// markdown / mindmap
const resultTab = ref('markdown')

// 是否有思维导图内容（只在明确选择 mindmap 类型时显示）
const hasMindmap = computed(() => {
  if (!jobStore.resultText) return false
  return settings.selectedSummaryType === 'mindmap'
})

// ============ 思维导图渲染 ============
const mindmapRef = ref(null)
let markmapInstance = null

async function renderMindmap() {
  if (!mindmapRef.value || !jobStore.resultText) return
  // markmap 动态加载：仅首次进入思维导图 Tab 时拉取，缩小首包体积
  const [{ Transformer }, { Markmap }] = await Promise.all([
    import('markmap-lib'),
    import('markmap-view'),
  ])
  // 动态加载期间组件可能已卸载/切换 Tab
  if (!mindmapRef.value || !jobStore.resultText) return
  if (!transformer) {
    try {
      transformer = new Transformer()
    } catch (e) {
      console.error('Failed to init Transformer:', e)
      resultTab.value = 'markdown'
      return
    }
  }
  const { root } = transformer.transform(jobStore.resultText)
  if (!markmapInstance) {
    markmapInstance = Markmap.create(mindmapRef.value, { autoFit: true }, root)
  } else {
    markmapInstance.setData(root)
    markmapInstance.fit()
  }
}

watch([resultTab, () => jobStore.resultText], () => {
  if (resultTab.value === 'mindmap' && hasMindmap.value) {
    nextTick(() => renderMindmap())
  }
})

// 切换 Tab 时如果思维导图不可用，回退到 markdown
watch(hasMindmap, (val) => {
  if (!val && resultTab.value === 'mindmap') resultTab.value = 'markdown'
})

// ============ 任务关联文件列表（下载素材：字幕/音频/视频等） ============
// 后台静默拉取失败提示（连续 3 次才提示一次，成功即重置，避免刷屏）
const jobFilesNotifier = createFailureNotifier('任务文件列表加载失败')
const _jobFiles = ref([])

const jobFiles = computed(() => {
  if (!jobStore.currentJobId) return []
  // ★ 输出素材过滤（v4 起真实生效）：高级选项勾选 = 这里展示哪些产物。
  //   映射与「下载素材」标签统一在 utils/jobFiles.js（详情页共用同一份）。
  return filterJobFiles(_jobFiles.value, settings.outputOptions)
})

async function loadJobFiles(jobId) {
  if (!jobId) { _jobFiles.value = []; return }
  try {
    const job = await jobsApi.get(jobId)
    _jobFiles.value = buildJobFiles(job.files)
    jobFilesNotifier.ok()
  } catch {
    jobFilesNotifier.fail()
    _jobFiles.value = []
  }
}

function downloadJobFile(file) {
  const url = jobFileDownloadUrl(file, jobStore.currentJobId)
  if (!url) return
  window.open(url, '_blank')
}

/** 统一「下载」下拉的命令分发（素材 / 文档导出） */
function handleDownloadCommand(cmd) {
  if (!cmd || !cmd.type) return
  if (cmd.type === 'file') { downloadJobFile(cmd.file); return }
  if (cmd.type === 'export') { handleExport(cmd.format) }
}

// 任务完成时加载文件列表
watch(() => jobStore.jobStatus, (val) => {
  if (val === 'completed' && jobStore.currentJobId) {
    loadJobFiles(jobStore.currentJobId)
  }
})

// ============ 结果在线编辑 ============
// ★ 2026-11-02（U9）：编辑草稿按任务存 sessionStorage（同标签页刷新/切页不丢）。
//   此前只在内存：切去历史页再回来、或提交新任务（reset 退出编辑）后，
//   改了一半的正文直接消失且没有任何提示。
const EDIT_DRAFT_KEY = 'yt_tool_result_edit_draft'
function readEditDraft(jobId) {
  if (!jobId) return null
  try {
    const raw = sessionStorage.getItem(EDIT_DRAFT_KEY)
    const d = raw ? JSON.parse(raw) : null
    return d && d.jobId === jobId && typeof d.text === 'string' ? d.text : null
  } catch {
    return null   // 隐私模式/坏 JSON：当作没有草稿
  }
}
function writeEditDraft(jobId, text) {
  if (!jobId) return
  try { sessionStorage.setItem(EDIT_DRAFT_KEY, JSON.stringify({ jobId, text })) } catch { /* ignore */ }
}
function clearEditDraft(jobId) {
  try {
    const raw = sessionStorage.getItem(EDIT_DRAFT_KEY)
    const d = raw ? JSON.parse(raw) : null
    if (!d || !jobId || d.jobId === jobId) sessionStorage.removeItem(EDIT_DRAFT_KEY)
  } catch { /* ignore */ }
}

const editMode = ref(false)
const editText = ref('')
const savingEdit = ref(false)
// 草稿合并写（长正文每次按键都 JSON.stringify 会卡主线程）
let draftTimer = null
watch(editText, (text) => {
  if (!editMode.value || !jobStore.currentJobId) return
  clearTimeout(draftTimer)
  draftTimer = setTimeout(() => writeEditDraft(jobStore.currentJobId, text), 400)
})

function enterEditMode() {
  const draft = readEditDraft(jobStore.currentJobId)
  editText.value = typeof draft === 'string' ? draft : jobStore.resultText
  if (typeof draft === 'string') ElMessage.info('已恢复上次未保存的编辑草稿')
  editMode.value = true
  resultTab.value = 'markdown'
}
function cancelEdit() {
  // 取消 = 明确放弃这次草稿（否则下次进编辑又冒出「已恢复草稿」，像幽灵）
  clearEditDraft(jobStore.currentJobId)
  editMode.value = false
  editText.value = ''
}
async function saveEdit() {
  if (!editText.value.trim()) { ElMessage.warning('内容不能为空'); return }
  savingEdit.value = true
  try {
    if (jobStore.currentJobId) {
      await resultApi.editResult(jobStore.currentJobId, editText.value)
    }
    jobStore.resultText = editText.value
    clearEditDraft(jobStore.currentJobId)
    editMode.value = false
    ElMessage.success('已保存')
  } catch (err) {
    // ★ 后端没存上就不能改前端正文：此前失败也照旧写 resultText 并退出编辑，只弹一条 warning，
    //   结果是刷新 / 导出 / 重新总结拿到的仍是旧文本，且用户以为已经改完了（无恢复入口）。
    //   改为：保留编辑态与编辑框内容（= 重试入口），本地正文保持不变，失败原因说清。
    ElMessage.error(`保存失败：${err?.message || '未知错误'}。未保存的内容仍保留在编辑框里，可直接重试或取消`, { duration: 8000 })
  } finally {
    savingEdit.value = false
  }
}

// ============ 重新总结 ============
// 相同提示词（沿用任务原始 dimensions/options），仅更换 AI 模型；跳过下载/转录直接重跑 AI 步骤
async function handleResummarize(model) {
  // 重置流式输出状态
  jobStore.aiTokens = []
  jobStore.resultText = ''
  jobStore.jobStatus = 'summarizing'
  jobStore.isProcessing = true
  // 滚动到结果栏
  nextTick(() => {
    resultCardRef.value?.$el?.scrollIntoView({ behavior: 'smooth' })
  })

  const targetJobId = jobStore.currentJobId
  if (!targetJobId) {
    ElMessage.error('没有任务ID，无法重新总结')
    jobStore.setFailed('没有任务ID，无法重新总结')
    return
  }

  // 相同提示词：取任务原始 dimensions/options 透传，只改 model；
  // 拿不到任务详情时仅传 model，后端自动回退原始配置
  const payload = { model }
  try {
    const job = await jobsApi.get(targetJobId)
    Object.assign(payload, buildSamePromptPayload(job, model))
  } catch { /* 忽略详情拉取失败，仅传 model */ }

  jobsApi.summarize(targetJobId, payload).then(() => {
    // 结果通过 socket 流式推送，无需在此处理 result_text
    console.log('[重新总结] API 调用成功，等待 socket 流式输出')
  }).catch(err => {
    ElMessage.error(`重新总结失败: ${err?.message || err}`)
    jobStore.setFailed(`重新总结失败: ${err?.message || err}`)
  })
}

// ============ 失败态：重试（2026-10-05）============
// ★ 失败横幅的动作复用既有 jobActions 约定（failed → 断点续传 / 从头重试），
//   与 ResultView/HistoryView 同一套语义，不另造按钮。
const hasFailed = computed(() => jobStore.jobStatus === 'failed')
const retrying = ref(false)

// 调用链的可视化已抽到 AiCallChain 组件（首页 + 结果详情页共用），
// 判定"是否要显示"的规则跟着组件走，这里不再重复一份。

async function handleRetry(force) {
  const jobId = jobStore.currentJobId
  if (!jobId) {
    ElMessage.error('没有任务ID，无法重试')
    return
  }
  if (retrying.value) return

  if (force) {
    // 从头重试会删掉该任务已有文件，必须显式确认（与 ResultView 同文案）
    try {
      await ElMessageBox.confirm(
        '从头重试会删除该任务已有文件并完全重新处理。确认？',
        '从头重试',
        { type: 'warning' }
      )
    } catch {
      return  // 用户取消：保持失败态，不做任何状态变更
    }
  }

  retrying.value = true
  try {
    await jobsApi.retry(jobId, force)
    ElMessage.success(force ? '已从头重新处理' : '已断点续传')
    // 立即回到处理中：失败横幅不应在重试后继续挂着，等 progress/done 事件接管
    jobStore.jobStatus = 'pending'
    jobStore.jobError = ''
    jobStore.isProcessing = true
    jobStore.addLog(force ? '已从头重新处理' : '已断点续传')
  } catch (err) {
    // 重试请求本身失败：仍是失败态，但必须把原因给出来
    jobStore.setFailed(`重试请求失败: ${err?.message || err}`)
    ElMessage.error(`重试失败: ${err?.message || err}`)
  } finally {
    retrying.value = false
  }
}

// ============ 导出 ============
async function handleExport(format) {
  if (!jobStore.currentJobId) { ElMessage.warning('没有可导出的任务'); return }
  try {
    const res = await exportApi[format](jobStore.currentJobId)
    if (res.success) {
      ElMessage.success('导出成功')
    } else {
      ElMessage.info(res.message || '导出功能待实现')
    }
  } catch (err) {
    ElMessage.error(err.message)
  }
}

// 复制结果
async function copyResult() {
  return copyText(jobStore.resultText)
}

// ============ 思考过程显隐 ============
const showThinking = ref(true)

// ============ 父组件接口 ============
/** 提交新任务时复位结果区（等价原 handleSubmit 的 editMode=false + resultTab='markdown'）
 *  ★ 草稿**不清**：新任务不该抹掉上一条任务未保存的编辑，回到该任务仍可继续改。
 */
function reset() {
  editMode.value = false
  resultTab.value = 'markdown'
}
defineExpose({ reset })
</script>

<template>
  <el-card id="result-section" ref="resultCardRef" class="wb-card result-card" shadow="never">
    <template #header>
      <div style="display: flex; justify-content: space-between; align-items: center;">
        <span class="wb-card-title">结果</span>
        <div style="display: flex; gap: 8px; align-items: center;">
          <!-- 流式输出状态指示 -->
          <el-tag v-if="isProcessing && jobStore.jobStatus === 'summarizing'" type="warning" size="small" effect="plain">
            AI 生成中...
          </el-tag>
          <!-- 重新总结内联控件：相同提示词，换模型直接重跑 AI 步骤 -->
          <ResummarizeControl
            v-if="jobStore.resultText && !editMode"
            :disabled="isProcessing"
            button-type="warning"
            @submit="handleResummarize"
          />
        </div>
      </div>
    </template>

    <!-- ★ 失败横幅（2026-10-05）：失败必须「可见可行动」。
         独立于下方 v-if 链（自己的 v-if，不参与 else-if 串联）——失败时无论有没有
         部分文本都要出现；且失败 + 无文本时不再退化成「暂无结果，提交任务后在此展示」，
         那正是此前"失败看不出来"的根因。样式沿用 ResultView 的 el-alert 约定。 -->
    <el-alert v-if="hasFailed" type="error" :closable="false" show-icon style="margin-bottom: 12px;">
      <template #title>处理失败：{{ jobStore.jobError }}</template>
      <div style="margin-top: 8px;">
        断点续传会沿用已下载 / 已转录的部分；从头重试会删除本任务已有文件并完整重跑。
        <div style="display: flex; gap: 8px; margin-top: 10px; align-items: center; flex-wrap: wrap;">
          <el-button size="small" type="primary" :loading="retrying" @click="handleRetry(false)">断点续传</el-button>
          <el-button size="small" :loading="retrying" @click="handleRetry(true)">从头重试</el-button>
        </div>
      </div>
    </el-alert>

    <!-- ★ AI 调用链（兜底环）：只在发生换模型重试时出现。
         兜底环最怕"配了却看不见有没有用"——这里告诉用户这次实际调了谁、哪个挂了、为什么。
         形态与结果详情页共用 AiCallChain 组件，两处不会跑偏。 -->
    <AiCallChain :chain="jobStore.aiCallChain" />

    <!-- ★ 转录来源说明（2026-10-07 结果可解释性）：字幕/识别、实际引擎、缓存复用、降级。
         与结果详情页共用 TranscriptProvenance 组件。 -->
    <TranscriptProvenance :meta="jobStore.transcriptMeta" />

    <!-- 无结果时的空状态（失败态不说"提交任务后在此展示"，避免误导） -->
    <el-empty
      v-if="!jobStore.resultText && !isProcessing"
      :description="hasFailed ? '本次处理未产出结果' : '暂无结果，提交任务后在此展示'"
      :image-size="60"
    />

    <!-- 处理中但还没开始AI输出 -->
    <div v-else-if="isProcessing && !jobStore.resultText && jobStore.aiTokens.length === 0" style="text-align: center; padding: 40px; color: #909399;">
      <el-icon class="is-loading" style="font-size: 24px;"><Loader2 /></el-icon>
      <div style="margin-top: 8px;">{{ jobStore.progress.msg || '处理中...' }}</div>
    </div>

    <!-- 流式输出 / 结果展示 -->
    <div v-else>
      <!-- 工具栏 -->
      <div v-if="jobStore.resultText && !editMode" style="display: flex; align-items: center; gap: 8px; margin-bottom: 12px; flex-wrap: wrap;">
        <el-radio-group v-model="resultTab" size="small">
          <el-radio-button value="markdown">图文</el-radio-button>
          <el-radio-button v-if="hasMindmap" value="mindmap">思维导图</el-radio-button>
        </el-radio-group>
        <div style="flex: 1;" />
        <!-- ★ 统一「下载」入口（2026-11-01 二版）：素材下拉 + Word/PDF/HTML/TXT
             原先分两处，用户反馈"分开了不好找"。上半是任务真实产物，分隔线后是导出。 -->
        <el-dropdown v-if="jobFiles.length || jobStore.resultText" size="small" @command="handleDownloadCommand">
          <el-button size="small">
            下载<el-icon class="el-icon--right"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-for="f in jobFiles" :key="f.key" :command="{ type: 'file', file: f }">
                {{ f.label }} ({{ f.ext }})
              </el-dropdown-item>
              <el-dropdown-item
                v-for="(fmt, i) in EXPORT_FORMATS"
                :key="fmt.format"
                :command="{ type: 'export', format: fmt.format }"
                :divided="i === 0 && jobFiles.length > 0"
              >{{ fmt.label }}</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button size="small" :icon="Pencil" @click="enterEditMode">编辑</el-button>
        <el-button size="small" :icon="Copy" @click="copyResult">复制</el-button>
      </div>

      <!-- 编辑模式 -->
      <!-- 思考过程（流式/总结时显示） -->
      <div v-if="jobStore.streamingThinking" class="thinking-panel">
        <div class="thinking-head" @click="showThinking = !showThinking">
          <span class="thinking-label">AI 思考过程</span>
          <el-button size="small" text>{{ showThinking ? '收起' : '展开' }}</el-button>
        </div>
        <pre v-if="showThinking" class="thinking-body">{{ jobStore.streamingThinking }}</pre>
      </div>

      <div v-if="editMode">
        <el-input v-model="editText" type="textarea" :rows="20" />
        <div style="text-align: center; margin-top: 12px;">
          <el-button type="primary" :icon="Check" :loading="savingEdit" @click="saveEdit">保存</el-button>
          <el-button :icon="X" @click="cancelEdit">取消</el-button>
        </div>
      </div>

      <!-- Markdown / 流式输出视图 -->
      <template v-else-if="resultTab === 'markdown'">
        <div v-if="isThinkingPending" class="thinking-pending">
          <el-icon class="is-loading"><Loader2 /></el-icon>
          <div style="margin-top: 8px;">
            模型思考中…（已思考 {{ jobStore.streamingThinking.length }} 字），正文将在思考完成后显示
          </div>
        </div>
        <div
          v-else
          class="markdown-body"
          v-html="renderedResult"
          style="line-height: 1.8; font-size: 14px;"
        />
      </template>

      <!-- 思维导图视图 -->
      <div v-else-if="resultTab === 'mindmap'" style="width: 100%; height: 520px; position: relative; background: #1a1a1a; border-radius: 8px;">
        <svg ref="mindmapRef" style="width: 100%; height: 100%; border-radius: 8px;"></svg>
      </div>
    </div>
  </el-card>
</template>

<style scoped>
/* 结果卡样式（自 HomeView 迁入，2026-09-12 slice-B） */
.result-card {
  min-height: 200px;
}

/* Markdown — 跟随主题 */
.markdown-body {
  color: var(--app-text);
}
.markdown-body :deep(h1) {
  font-size: 1.5em; font-weight: 650; margin: 16px 0 8px;
  color: var(--app-text-heading);
  border-bottom: 1px solid var(--app-border);
  padding-bottom: 6px;
}
.markdown-body :deep(h2) { font-size: 1.3em; font-weight: 650; margin: 14px 0 6px; color: var(--app-text-heading); }
.markdown-body :deep(h3) { font-size: 1.1em; font-weight: 600; margin: 12px 0 4px; color: var(--app-text-heading); }
.markdown-body :deep(p) { margin: 8px 0; color: var(--app-text); }
.markdown-body :deep(ul), .markdown-body :deep(ol) { padding-left: 24px; margin: 8px 0; }
.markdown-body :deep(code) {
  background: var(--app-code-bg);
  color: var(--app-code-text);
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.9em;
}
.markdown-body :deep(pre) {
  background: var(--app-log-bg);
  color: var(--app-log-text);
  padding: 12px 14px;
  border-radius: 8px;
  overflow-x: auto;
  border: 1px solid var(--app-border);
}
.markdown-body :deep(blockquote) {
  border-left: 4px solid var(--app-accent-1);
  padding-left: 16px;
  color: var(--app-text-secondary);
  margin: 8px 0;
}
.markdown-body :deep(table) { border-collapse: collapse; width: 100%; margin: 8px 0; }
.markdown-body :deep(th), .markdown-body :deep(td) {
  border: 1px solid var(--app-border);
  padding: 8px 12px;
  text-align: left;
  color: var(--app-text);
}
.markdown-body :deep(th) {
  background: var(--app-table-header-bg);
  font-weight: 600;
}

/* 思考过程 */
.thinking-panel {
  margin-bottom: 12px;
  border: 1px dashed rgba(var(--app-accent-1-rgb), 0.55);
  border-radius: 10px;
  background: var(--app-thinking-bg);
}
/* 思考期占位：正文未出时给等待一个可见反馈 */
.thinking-pending {
  padding: 40px 0;
  text-align: center;
  color: var(--app-text-secondary);
  font-size: 14px;
}
.thinking-pending .is-loading {
  width: 24px;
  height: 24px;
}
.thinking-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 10px;
  cursor: pointer;
}
.thinking-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--app-thinking-text);
}
.thinking-body {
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

</style>
