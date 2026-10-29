<script setup>
/**
 * 任务处理日志（历史详情页回看，2026-10-29）
 *
 * 数据来源：后端 `job_logs`（`socket_handlers.emit_log` 单点落库）+ 当前任务运行中的
 * socket `log` 事件增量。工作台那份实时日志只活在本浏览器 localStorage（每任务 200 条、
 * 只留 10 个任务），换设备/清缓存就没了 —— 这块区域才是「当时怎么跑的」的权威记录。
 *
 * 行为：
 * - 首次/换任务：拉最近 200 条；失败/取消默认展开，其余收起
 * - 运行中：实时追加（只认自己的 jobId）；转终态后以服务端为准重拉一次（实时行没有 id）
 * - 「加载更早」按 before_id 分页，前置插入时保持视口位置不跳
 * - 老任务（后端返回空数组）整卡不渲染：一张「0 条」的空卡片只是噪音
 * - 所在视图被 keep-alive 缓存：切走解绑 socket（否则后台还在收事件），
 *   切回重订阅 + 运行中的任务补拉一次（失活期间漏掉的实时行不会自己回来）
 */
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { Copy, FileText } from 'lucide-vue-next'
import { jobsApi } from '../utils/api'
import { copyText } from '../utils/clipboard'
import { onLog } from '../utils/socket'
import { isActiveJobStatus } from '../utils/jobStatus'

const props = defineProps({
  jobId: { type: String, default: '' },
  status: { type: String, default: '' },
})

const PAGE_SIZE = 200
const MAX_LIVE_LINES = 1000

const lines = ref([])
const total = ref(0)
const hasMore = ref(false)
const keepLimit = ref(0)
const loading = ref(false)
const loadingMore = ref(false)
const error = ref('')
const expanded = ref(false)
const autoScroll = ref(true)
const logRef = ref(null)

let unsubLog = null
let skipAutoScroll = false
let initialized = false
// keep-alive：首次挂载后 Vue 会紧接一次 onActivated，那一次不要重复拉取
let firstActivate = true
// 用户亲手点过折叠头之后，不再由「状态变化」替他自动展开/收起
let userToggled = false

const isActive = computed(() => isActiveJobStatus(props.status))
const visible = computed(() => lines.value.length > 0 || !!error.value)
const multiRun = computed(() => {
  const runs = new Set(lines.value.map((line) => line.run).filter(Boolean))
  return runs.size > 1
})

/** 24 小时制 HH:MM:SS（不用 toLocaleTimeString：会随系统 locale 出 AM/PM） */
function clockText(date) {
  const pad = (n) => String(n).padStart(2, '0')
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

/** 后端 created_at 是 UTC 的 "YYYY-MM-DD HH:MM:SS"（无时区标记），必须补 Z 再转本地 */
function fmtTime(value) {
  if (!value) return ''
  const text = String(value)
  const iso = text.includes('T') ? text : `${text.replace(' ', 'T')}Z`
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return text
  return clockText(date)
}

function scrollToBottom() {
  if (!autoScroll.value) return
  nextTick(() => {
    const el = logRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

function shouldExpandByDefault() {
  return isActive.value || props.status === 'failed' || props.status === 'cancelled'
}

function togglePanel() {
  userToggled = true
  expanded.value = !expanded.value
}

async function loadLatest() {
  if (!props.jobId) return
  loading.value = true
  error.value = ''
  try {
    const res = await jobsApi.logs(props.jobId, { limit: PAGE_SIZE })
    lines.value = (res.lines || []).map((line) => ({
      ...line,
      timeText: fmtTime(line.time),
    }))
    total.value = res.total || 0
    hasMore.value = !!res.has_more
    keepLimit.value = res.keep_limit || 0
    if (!initialized) {
      expanded.value = lines.value.length > 0 && shouldExpandByDefault()
      initialized = true
    } else if (!lines.value.length) {
      expanded.value = false
    }
    scrollToBottom()
  } catch (err) {
    error.value = err?.message || '日志加载失败'
  } finally {
    loading.value = false
  }
}

async function loadMore() {
  if (loadingMore.value || !hasMore.value) return
  const first = lines.value.find((line) => line.id)
  if (!first) return
  loadingMore.value = true
  const el = logRef.value
  const prevHeight = el?.scrollHeight || 0
  const prevTop = el?.scrollTop || 0
  skipAutoScroll = true
  try {
    const res = await jobsApi.logs(props.jobId, {
      limit: PAGE_SIZE,
      before_id: first.id,
    })
    const older = (res.lines || []).map((line) => ({
      ...line,
      timeText: fmtTime(line.time),
    }))
    lines.value = older.concat(lines.value)
    hasMore.value = !!res.has_more
    total.value = res.total ?? total.value
    await nextTick()
    // 前方插入后保持视口停在原内容上（否则会直接跳到最旧一条）
    if (el) el.scrollTop = prevTop + (el.scrollHeight - prevHeight)
  } catch (err) {
    error.value = err?.message || '更早的日志加载失败'
  } finally {
    loadingMore.value = false
    nextTick(() => { skipAutoScroll = false })
  }
}

function copyAll() {
  const text = lines.value
    .map((line) => `[${line.timeText || '-'}] ${line.msg}`)
    .join('\n')
  copyText(text)
}

function appendLive(msg) {
  const line = {
    id: null,
    run: null,
    time: null,
    timeText: clockText(new Date()),
    msg,
  }
  lines.value.push(line)
  total.value += 1
  if (lines.value.length > MAX_LIVE_LINES) {
    lines.value = lines.value.slice(-MAX_LIVE_LINES)
  }
  if (!skipAutoScroll) scrollToBottom()
}

function subscribeLive() {
  if (unsubLog) return
  // 只认自己的任务；终态任务不再追加（服务端此时已定稿，重拉一次即可）
  unsubLog = onLog((data) => {
    if (!props.jobId || data?.job_id !== props.jobId) return
    if (!isActive.value) return
    appendLive(data.msg)
  })
}

function unsubscribeLive() {
  if (unsubLog) unsubLog()
  unsubLog = null
}

onMounted(() => {
  loadLatest()
  subscribeLive()
})

// ★ ResultView 被 keep-alive 缓存（spec：onUnmounted 在缓存视图里不触发）：
//   切走必须解绑 socket 监听，否则后台一直在收别的页面的日志；切回来要补拉，
//   因为失活期间漏掉的实时行不会自己回来（只有终态任务不需要补，服务端已定稿）。
onDeactivated(unsubscribeLive)

onActivated(() => {
  if (firstActivate) {
    firstActivate = false
    return
  }
  subscribeLive()
  if (props.jobId && isActive.value) loadLatest()
})

onUnmounted(unsubscribeLive)

watch(() => props.jobId, () => {
  lines.value = []
  total.value = 0
  hasMore.value = false
  error.value = ''
  expanded.value = false
  initialized = false
  userToggled = false
  loadLatest()
})

watch(() => props.status, (next, prev) => {
  if (!props.jobId || next === prev) return
  if (isActiveJobStatus(next)) {
    if (!userToggled) expanded.value = true
    return
  }
  // ★ 详情页的 status 是异步来的：首次挂载时 job 还没加载，`loadLatest` 那一轮
  //   读到的 status 是 ''，失败任务会被判成「不展开」。状态到位后要重新判一次。
  if (!userToggled) expanded.value = lines.value.length > 0 && shouldExpandByDefault()
  // 进入终态：实时行没有 id、也可能漏事件，以服务端数据为准重拉一次
  if (prev && isActiveJobStatus(prev)) loadLatest()
})

watch(() => lines.value.length, () => {
  if (!skipAutoScroll) scrollToBottom()
})
</script>

<template>
  <!-- ★ 与详情页相邻的独立卡同一套写法（2026-10-29 对齐）：
       `TranscriptProvenance.prov-head` / `AiCallChain.call-chain-head` 都是「卡片体内一行小标题」——
       图标用主色 + 12px 次级色文字 + 右侧动作，不用 el-card 的 #header（那会多一条整宽分隔线、
       标题还会变成工作台那种渐变粗体，和同页其它卡一眼两套）。
       卡片体里只放 .log-panel（自带底色/描边，充当内层面板）。 -->
  <el-card v-if="visible" class="app-card job-log-card" shadow="never">
    <div class="job-log-head">
      <el-icon class="job-log-icon"><FileText /></el-icon>
      <span class="job-log-title">处理日志</span>
      <el-tag size="small" type="info" effect="plain">{{ total }} 条</el-tag>
      <el-tag v-if="isActive" size="small" type="warning" effect="dark">实时</el-tag>
      <span v-if="loading" class="job-log-hint">加载中…</span>
      <span v-else-if="!expanded" class="job-log-hint">下载 / 转录 / AI 全过程</span>
      <span v-if="keepLimit && total >= keepLimit" class="job-log-hint">
        仅保留最近 {{ keepLimit }} 条
      </span>
      <div class="job-log-actions">
        <el-switch v-if="expanded" v-model="autoScroll" active-text="自动滚动" size="small" />
        <el-button
          v-if="expanded && hasMore"
          size="small"
          text
          :loading="loadingMore"
          @click="loadMore"
        >加载更早</el-button>
        <el-button v-if="expanded" size="small" text :icon="Copy" @click="copyAll">复制全部</el-button>
        <el-button size="small" text @click="togglePanel">{{ expanded ? '收起' : '展开' }}</el-button>
      </div>
    </div>

    <div v-show="expanded" class="job-log-body">
      <div v-if="error" class="job-log-error">
        {{ error }}
        <el-button size="small" text type="primary" @click="loadLatest">重试</el-button>
      </div>
      <div v-else ref="logRef" class="log-panel job-history-log">
        <template v-for="(line, i) in lines" :key="line.id || `live-${i}`">
          <div
            v-if="multiRun && (i === 0 || lines[i - 1].run !== line.run)"
            class="job-log-run"
          >第 {{ line.run }} 次处理</div>
          <div class="job-log-line">
            <span class="log-time">{{ line.timeText }}</span>
            <span class="log-msg">{{ line.msg }}</span>
          </div>
        </template>
      </div>
    </div>
  </el-card>
</template>

<style scoped>
/* 卡片的边框/圆角/投影全部交给全局 .app-card —— 这里再加 border 会把皮肤的玻璃描边
   (--app-glass-border) 覆盖成实色边，同页其它卡立刻显出差异。 */
/* 标题行照抄 .prov-head / .call-chain-head：图标主色 + 12px 次级色文字，动作靠右 */
.job-log-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--app-text-secondary);
}
.job-log-icon {
  color: var(--app-accent-1);
}
.job-log-hint {
  font-size: 11px;
  color: var(--app-text-placeholder);
  letter-spacing: 0.04em;
}
.job-log-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.job-log-error {
  font-size: 13px;
  color: #f56c6c;
  padding: 2px 0 6px;
}
/* 与工作台处理日志同高（JobProgressDetail 的 maxHeight 默认 340） */
.job-history-log {
  max-height: 340px;
}
/* 逐行结构与工作台 .job-log-line 完全一致：gap 6 + .log-time 的 8px 右边距 = 14px 时间列留白 */
.job-log-line {
  display: flex;
  gap: 6px;
  padding: 3px 0;
  border-bottom: 1px solid var(--app-log-line-border);
  word-break: break-all;
}
.job-log-line:last-child {
  border-bottom: none;
}
.job-log-line .log-msg {
  color: var(--app-log-text);
  flex: 1;
}
.job-log-run {
  margin: 6px 0 4px;
  padding: 2px 8px;
  font-size: 11px;
  color: var(--app-text-secondary);
  border-left: 2px solid var(--app-accent-1);
  background: var(--app-progress-meter-bg);
  border-radius: 4px;
}
</style>
