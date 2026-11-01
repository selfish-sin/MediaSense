<script setup>
import { ref, computed, onActivated, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Eye, Search, ArrowDown } from 'lucide-vue-next'
import { jobsApi } from '../utils/api'
import BatchExportDialog from '../components/BatchExportDialog.vue'
import {
  ACTIVE_JOB_STATUSES,
  buildRerunRoute,
  buildRestoreRoute,
  getJobActionModel,
} from '../utils/jobActions'
import { jobStatusLabel, jobStatusTagType } from '../utils/jobStatus'
import { effectiveModelKey, modelKeyLabel } from '../utils/modelDisplay'
import { useModelStore } from '../stores/modelStore'
import { failureLabel, failureTitle } from '../utils/jobFailure'
import { isDialogCancel } from '../utils/errorNotice'
import { useContainerWidth } from '../composables/useContainerWidth'
import { useJobCancel } from '../composables/useJobCancel'
import { HISTORY_COLUMN_BREAKPOINTS, resolveTableLayout } from '../utils/tableLayout'

const router = useRouter()
const modelStore = useModelStore()

// 取消统一实现（等后端回执 + 同任务在飞不重发 + 失败可见）；结束后重拉列表对齐真实状态
const { cancelJobWithConfirm } = useJobCancel({ onSettled: () => loadJobs() })

const jobs = ref([])
const total = ref(0)
const loading = ref(false)
const page = ref(1)
const pageSize = ref(20)
const selectedJobs = ref([])  // 表格勾选的任务（row-key + reserve-selection 跨页/跨筛选累积）
const tableRef = ref(null)    // 用于 clearSelection / toggleRowSelection
// 「全选当前筛选结果」模式：一次性把筛选命中的**全部**任务纳入选择（跨页，无需逐页勾）
const selectAllMode = ref(false)
const allFilteredJobs = ref([])
const selectAllLoading = ref(false)
// ★ 全选集合建立时的筛选签名（关键词+状态）：筛选一变，集合与表格里看到的就不是一回事了
const selectAllSignature = ref('')
const SELECT_ALL_CAP = 2000   // 安全上限，避免误选上万条后一次批量删除/ZIP

// ============ 状态筛选（2026-11-02 U7）============
// 任务越积越多时，「找昨天失败的那一条」不该靠翻页。后端 `GET /api/jobs` 已支持
// status + keyword 联合查询；「处理中」是 5 个活跃状态的合集，用 statuses 一次查。
const STATUS_FILTERS = [
  { value: '', label: '全部' },
  { value: 'active', label: '处理中' },
  { value: 'completed', label: '已完成' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
]
const statusFilter = ref('')
const ACTIVE_STATUS_VALUES = ['pending', 'downloading', 'transcribing', 'preview', 'summarizing']

/** 筛选签名：全选集合是否还跟当前筛选一致，靠它判断 */
function listSignature() {
  return `${searchQuery.value.trim()}||${statusFilter.value}`
}

/** 列表/全选共用的查询参数（单点，避免两处各拼一套导致全选范围与列表不一致） */
function buildListParams(extra = {}) {
  const params = { ...extra }
  const q = searchQuery.value.trim()
  if (q) params.keyword = q
  if (statusFilter.value === 'active') params.statuses = ACTIVE_STATUS_VALUES.join(',')
  else if (statusFilter.value) params.status = statusFilter.value
  return params
}

// ============ 加载失败常驻提示（2026-11-02 U6）============
// 此前失败只弹一条会消失的 message，表格仍显示「暂无任务」——用户分不清
// 「确实没有数据」和「接口挂了」。现在失败原因常驻 + 重试，且不清空已有数据。
const loadError = ref('')
const lastLoadedAt = ref('')

// ★ el-radio-group 的 @change 是在 v-model 已经写回之后触发的，
//   所以这里**不能**用「next === statusFilter.value 就提前返回」去重——
//   那会让每次点击都被判成"没变化"，筛选器亮了但列表不刷新（真机实测踩到）。
function handleStatusFilter() {
  page.value = 1
  if (selectAllMode.value) {
    invalidateSelectAll('筛选已改变，「全选当前筛选」已失效：如需批量操作请重新全选')
  }
  loadJobs()
}

// 当前生效的选择集：全选模式优先，否则用表格勾选
const activeSelection = computed(() =>
  selectAllMode.value ? allFilteredJobs.value : selectedJobs.value)

/** 全选集合是否已与当前筛选脱节（表格内容变了、批量操作却还作用在旧集合上） */
function isSelectAllStale() {
  return selectAllMode.value && selectAllSignature.value !== listSignature()
}

/**
 * 让过期的「全选当前筛选」失效（只清全选那套，逐行勾选由 reserve-selection 保留）。
 * 静默失效会让人以为批量操作仍然作用在整批上，所以必须给可见提示。
 */
function invalidateSelectAll(reason) {
  if (!selectAllMode.value && !allFilteredJobs.value.length) return
  selectAllMode.value = false
  allFilteredJobs.value = []
  ElMessage.warning(reason)
}

/** 批量操作前的兜底闸门：全选集合过期时拒绝执行，绝不按旧集合删/导出 */
function guardSelectAllFresh() {
  if (!isSelectAllStale()) return false
  invalidateSelectAll('筛选条件已改变，「全选当前筛选」已失效：请重新全选后再批量操作')
  return true
}

/**
 * @param {{silent?: boolean}} [opts] silent=true 时不亮整表 loading
 *   （keep-alive 切回的后台刷新：已有数据就地更新，避免每次回来都闪一层转圈）
 */
async function loadJobs({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    const fetchPage = async (p) => jobsApi.list(buildListParams({
      limit: pageSize.value,
      offset: (p - 1) * pageSize.value,
    }))
    let res = await fetchPage(page.value)
    // ★ 删掉末页最后一条后页码会越过末页：表格空着、分页却停在已不存在的第 3 页，
    //   用户只看到「没有数据」不知为何。回退到真实末页重拉一次（只重试一次，避免递归）。
    const lastPage = Math.max(1, Math.ceil((res.total || 0) / pageSize.value))
    if (page.value > lastPage) {
      page.value = lastPage
      res = await fetchPage(page.value)
    }
    jobs.value = res.jobs || []
    total.value = res.total || 0
    loadError.value = ''
    lastLoadedAt.value = new Date().toLocaleTimeString()
  } catch (err) {
    // ★ 常驻错误 + 保留已有数据：后台静默刷新失败时表格照旧可读，
    //   只在上方标出「更新失败」，而不是把列表清空/只弹一条会消失的提示
    loadError.value = silent
      ? `列表更新失败：${err?.message || err}（下面的数据是上一次成功加载的结果）`
      : `任务列表加载失败：${err?.message || err}`
  } finally {
    // silent 刷新不动 loading：否则会提前关掉并发中的可见加载态
    if (!silent) loading.value = false
  }
}

async function handleDelete(jobId) {
  try {
    // 先查询磁盘信息
    let diskMsg = ''
    try {
      const info = await jobsApi.batchDiskInfo([jobId])
      if (info.total_size_bytes > 0) {
        diskMsg = `\n\n磁盘文件：${info.jobs[0]?.job_dir || ''}\n大小：${info.total_size_desc}`
      } else {
        diskMsg = '\n\n（无磁盘文件）'
      }
    } catch { /* 磁盘信息查询失败不阻断删除流程，diskMsg 保持默认 */ }

    await ElMessageBox.confirm(
      `确认删除此任务？` + diskMsg,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
    await jobsApi.delete(jobId, true)
    ElMessage.success('已删除（含磁盘文件）')
    // 若被删任务在选中集里，必须连表格内部勾选一起清（否则它变成"幽灵选择"，
    // 下次 selection-change 会把这个已消失的任务带回选择集）
    if (activeSelection.value.some(item => item.id === jobId)) {
      resetSelection()
    }
    await loadJobs()
  } catch (err) {
    if (!isDialogCancel(err)) {
      ElMessage.error(err?.message || err)
    }
  }
}

async function handleClearAll() {
  try {
    await ElMessageBox.confirm('确认清空所有任务？此操作不可恢复！', '警告', { type: 'error' })
    await jobsApi.clear()
    ElMessage.success('已清空')
    resetSelection()
    await loadJobs()
  } catch (err) {
    if (!isDialogCancel(err)) {
      ElMessage.error(err?.message || err)
    }
  }
}

async function handleClearByStatus(status, label) {
  try {
    await ElMessageBox.confirm(`确认清空所有「${label}」任务？此操作不可恢复！`, '警告', { type: 'error' })
    const res = await jobsApi.clearByStatus(status)
    ElMessage.success(res.message || '已清空')
    resetSelection()
    await loadJobs()
  } catch (err) {
    if (!isDialogCancel(err)) {
      ElMessage.error(err?.message || err)
    }
  }
}

// ★ 清空失败 + 取消的任务（用户要求一并清理）
async function handleClearFailed() {
  try {
    await ElMessageBox.confirm('确认清空所有「失败/取消」任务？此操作不可恢复！', '警告', { type: 'error' })
    const [r1, r2] = await Promise.all([
      jobsApi.clearByStatus('failed'),
      jobsApi.clearByStatus('cancelled'),
    ])
    const total = (r1.data?.count || 0) + (r2.data?.count || 0)
    ElMessage.success(`已清空 ${total} 个失败/取消任务`)
    resetSelection()
    await loadJobs()
  } catch (err) {
    if (!isDialogCancel(err)) {
      ElMessage.error(err?.message || err)
    }
  }
}

// 「管理」菜单：清空是低频且不可恢复的动作，不该和搜索平铺在同一层
function handleManageCommand(cmd) {
  if (cmd === 'clearCompleted') { handleClearByStatus('completed', '成功'); return }
  if (cmd === 'clearFailed') { handleClearFailed(); return }
  if (cmd === 'clearAll') { handleClearAll() }
}

function handlePageChange(p) {
  // 翻页**不清空**选择：row-key + reserve-selection 让勾选跨页累积
  page.value = p
  loadJobs()
}

function viewResult(jobId) {
  router.push(`/result/${jobId}`)
}

function actionFor(job) {
  return getJobActionModel(job.status)
}

async function handlePrimaryAction(job) {
  const action = actionFor(job).primary
  if (action === 'restore') {
    await router.push(buildRestoreRoute(job.id))
    return
  }
  if (action === 'result' || action === 'detail') {
    viewResult(job.id)
    return
  }
  if (action === 'resume') {
    await handleRetry(job.id, false)
  }
}

async function handleSecondaryAction(job) {
  const action = actionFor(job).secondary
  if (action === 'rerun') {
    await router.push(buildRerunRoute(job.id))
    return
  }
  if (action === 'forceRetry') {
    await handleRetry(job.id, true)
  }
}

// 行内「更多」下拉：command 路由到既有处理函数（次要操作/取消/详情/删除）
function handleRowCommand(cmd, row) {
  if (cmd === 'rerun' || cmd === 'forceRetry') { handleSecondaryAction(row); return }
  if (cmd === 'cancel') { handleCancel(row.id); return }
  if (cmd === 'detail') { viewResult(row.id); return }
  if (cmd === 'export') { openBatchExport([row]); return }
  if (cmd === 'delete') { handleDelete(row.id); return }
}

function formatTime(time) {
  if (!time) return ''
  return new Date(time).toLocaleString()
}

// ============ 历史列表关键词过滤 ============
const searchQuery = ref('')
const searching = ref(false)

async function doSearch() {
  const q = searchQuery.value.trim()
  if (!q) { return }
  searching.value = true
  // ★ 改关键词后表格内容就换了，全选集合还是旧关键词的那一批 —— 此时批量操作作用的
  //   对象与用户看到的完全不是一回事（曾导致按标签理解就删错）→ 关键词一变就失效。
  //   同关键词重复搜索不算变，不该白白丢掉有效选择。
  if (selectAllMode.value && selectAllSignature.value !== listSignature()) {
    invalidateSelectAll('关键词已改变，「全选当前筛选」已失效：如需批量操作请重新全选')
  }
  try {
    page.value = 1  // ★ 搜索时回到第一页
    await loadJobs()
  } catch (err) {
    ElMessage.error('搜索失败: ' + err.message)
  } finally {
    searching.value = false
  }
}

function clearSearch() {
  searchQuery.value = ''
  page.value = 1
  invalidateSelectAll('筛选已清空，「全选当前筛选」已失效：如需批量操作请重新全选')
  loadJobs()
}

// ============ 重试 ============
// ★ 重试后跳转到工作台，让用户看到处理进度（不是后台偷偷跑）
async function handleRetry(jobId, force = false) {
  try {
    if (force) {
      await ElMessageBox.confirm('从头重试会删除该任务已有文件并完全重新处理。确认？', '从头重试', { type: 'warning' })
    }
    await jobsApi.retry(jobId, force)
    ElMessage.success(force ? '已从头重新处理，正在打开工作台' : '已断点续传，正在打开工作台')
    await router.push(buildRestoreRoute(jobId))
  } catch (err) {
    if (!isDialogCancel(err)) ElMessage.error(err?.message || err)
  }
}

// ============ 彻底取消 ============
const activeStatuses = ACTIVE_JOB_STATUSES

// ★ 2026-11-02：取消统一走 useJobCancel（等回执、同任务在飞不重发、失败可见）。
//   行内入口在「更多」下拉里（菜单点了即关），所以这里不加按钮 loading，
//   靠 composable 的 pending 去重 + 成功/失败提示表达结果；列表由 onSettled 重拉。
async function handleCancel(jobId) {
  await cancelJobWithConfirm(jobId, {
    title: '彻底取消任务',
    message: '彻底取消将终止后端所有处理步骤（下载/转录/AI总结），任务状态变为"已取消"。确认？',
    confirmButtonText: '确认取消',
    cancelButtonText: '算了',
  })
}

// ============ 多选 + 批量操作 ============
function handleSelectionChange(selection) {
  selectedJobs.value = selection
  if (!selectAllMode.value) return
  // 空选择 = clearSelection 的回声，不是用户的操作，直接忽略
  if (selection.length === 0) return
  // ★ 全选模式下点行勾选 = 「从全选集合里排除这一行」。
  //   此前直接退出全选模式并清空 allFilteredJobs：500 项的选择集瞬间塌成 1 项，
  //   紧接着点批量删除就只删了那一项，且全程无任何提示 —— 绝不能静默替换。
  for (const row of selection) {
    allFilteredJobs.value = allFilteredJobs.value.filter(j => j.id !== row.id)
  }
  const excluded = selection.length
  // 表格内部勾选必须同步清掉：它与 allFilteredJobs 是两套状态，留着会变成幽灵选择
  tableRef.value?.clearSelection()
  selectedJobs.value = []
  if (allFilteredJobs.value.length === 0) {
    selectAllMode.value = false
    ElMessage.info(`已从全选中排除全部 ${excluded} 项，已退出全选模式`)
  } else {
    ElMessage.info(`已从全选中排除 ${excluded} 项，剩余 ${allFilteredJobs.value.length} 项；如需恢复请重新点「全选当前筛选」`)
  }
}

/** 清空所有选择（含表格内部勾选状态，否则会出现"已取消但勾还在"的幽灵选择） */
function resetSelection() {
  selectAllMode.value = false
  allFilteredJobs.value = []
  selectAllSignature.value = ''
  selectedJobs.value = []
  tableRef.value?.clearSelection()
}

/** 一键全选「当前筛选命中的全部任务」——跨页拉全量（后端 limit 上限 200，需分页循环） */
async function handleSelectAllFiltered() {
  selectAllLoading.value = true
  try {
    const collected = []
    let offset = 0
    let matched = 0
    while (collected.length < SELECT_ALL_CAP) {
      const res = await jobsApi.list(buildListParams({ limit: 200, offset }))
      matched = res.total || 0
      const batch = res.jobs || []
      if (!batch.length) break
      collected.push(...batch)
      offset += batch.length
      if (offset >= matched) break
    }
    if (collected.length === 0) {
      ElMessage.warning('当前筛选没有任务可选')
      return
    }
    tableRef.value?.clearSelection()
    selectedJobs.value = []
    allFilteredJobs.value = collected
    selectAllSignature.value = listSignature()
    selectAllMode.value = true
    if (matched > collected.length) {
      ElMessage.warning(`筛选命中 ${matched} 项，已全选前 ${collected.length} 项（上限 ${SELECT_ALL_CAP}）`)
    } else {
      ElMessage.success(`已全选当前筛选的 ${collected.length} 项（可跨页批量操作）`)
    }
  } catch (err) {
    ElMessage.error('全选失败: ' + err.message)
  } finally {
    selectAllLoading.value = false
  }
}

function _formatBytes(bytesVal) {
  if (!bytesVal || bytesVal <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = bytesVal
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return v.toFixed(1) + ' ' + units[i]
}

async function handleBatchCancel() {
  if (guardSelectAllFresh()) return
  const running = activeSelection.value.filter(j => activeStatuses.includes(j.status))
  if (running.length === 0) {
    ElMessage.warning('选中的任务中没有正在运行的')
    return
  }
  const others = activeSelection.value.filter(j => !activeStatuses.includes(j.status))
  let extraMsg = ''
  if (others.length > 0) {
    extraMsg = `\n（另外 ${others.length} 个非运行中状态的任务将跳过）`
  }
  try {
    await ElMessageBox.confirm(
      `将取消 ${running.length} 个正在运行的任务，终止所有后端处理步骤。确认？` + extraMsg,
      '批量取消',
      { type: 'warning', confirmButtonText: '确认取消', cancelButtonText: '算了' }
    )
    const ids = running.map(j => j.id)
    const res = await jobsApi.batchCancel(ids)
    ElMessage.success(`已取消 ${res.cancelled_count} 个任务`)
    resetSelection()
    await loadJobs()
  } catch (err) {
    if (!isDialogCancel(err)) ElMessage.error(err?.message || err)
  }
}

// ★ 2026-10-29：批量导出改为弹窗（内容可选、体积预估、文件名预览）。
//   这里只负责把选择集交给弹窗；「哪些任务有内容可导」由后端 preview 判定，
//   不再在前端按 status==='completed' 预过滤（失败任务的字幕/音频同样值得导出）。
const exportDialogVisible = ref(false)
const exportJobs = ref([])

function openBatchExport(jobs) {
  const list = (jobs || []).filter(job => job && job.id)
  if (list.length === 0) {
    ElMessage.warning('请先选择要导出的任务')
    return
  }
  exportJobs.value = list
  exportDialogVisible.value = true
}

function handleBatchExport() {
  if (guardSelectAllFresh()) return
  openBatchExport(activeSelection.value)
}

async function handleBatchDelete() {
  if (guardSelectAllFresh()) return
  if (activeSelection.value.length === 0) return
  const ids = activeSelection.value.map(j => j.id)

  // 1. 先 dry_run 获取磁盘信息
  let diskInfo
  try {
    diskInfo = await jobsApi.batchDiskInfo(ids)
  } catch (err) {
    ElMessage.error('获取磁盘信息失败: ' + err.message)
    return
  }

  // 2. 构建带文件详情的确认消息
  const jobItems = diskInfo.jobs || []
  let detailLines = jobItems.map(j => {
    const title = (j.title || j.job_id).substring(0, 40)
    const size = _formatBytes(j.size_bytes)
    const status = j.exists ? '' : ' [任务不存在]'
    return `· ${title}${status} —— ${size}`
  }).join('\n')

  const hasFileJobs = jobItems.filter(j => j.size_bytes > 0)
  let summaryLine = ''
  if (hasFileJobs.length > 0) {
    summaryLine = `\n共 ${hasFileJobs.length} 个任务有磁盘文件，总计 ${_formatBytes(diskInfo.total_size_bytes)}`
  }

  try {
    await ElMessageBox.confirm(
      `确认删除 ${ids.length} 个任务？此操作不可恢复！\n\n` +
      detailLines +
      summaryLine,
      '批量删除确认',
      {
        type: 'error',
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        dangerouslyUseHTMLString: false,
        // 消息可能很长，用自定义样式
        customClass: 'batch-delete-dialog',
      }
    )
    // 3. 真删
    const res = await jobsApi.batchDelete(ids, false, true)
    ElMessage.success(res.message || `已删除 ${res.deleted_count} 个任务`)
    resetSelection()
    await loadJobs()
  } catch (err) {
    if (!isDialogCancel(err)) ElMessage.error(err?.message || err)
  }
}

// ★ 列布局按「表格容器实际宽度」分档（不是窗口宽度：侧栏 200px + 卡片内边距会吃掉 200~300px，
//   用窗口宽度判断会在容器已经很窄时误判，Element Plus 就会用 fixed 操作列覆盖相邻列）
//   full 全列 / compact 隐藏平台·模型·创建时间 / narrow 状态并入标题单元格、操作列不吸边
const tableWrapRef = ref(null)
const tableWidth = useContainerWidth(tableWrapRef, window.innerWidth)
const layout = computed(() => resolveTableLayout(tableWidth.value, HISTORY_COLUMN_BREAKPOINTS))

// ★ 失败原因列只在当前页真有失败/取消任务时才占位（常驻空列白吃 200px，把别的列挤到折行/省略）
const hasFailureRows = computed(() => jobs.value.some(j => Boolean(failureLabel(j))))

onMounted(() => {
  loadJobs()
  // 模型列要显示「引擎-名称」：模型列表为空时先拉一次（幂等，失败只影响列文案退回 key）
  if (!modelStore.models.length) modelStore.loadModels()
})

// ★ keep-alive 缓存后 onMounted 只跑一次，而列表数据会被后台任务改变（新任务完成/失败、
//   在别处删除）：不刷新就会一直显示旧列表（提交完任务回历史找不到它）。切回时重拉，
//   页码/关键词/勾选/滚动位置都不动。首次挂载也会触发 onActivated，跳过以免重复请求。
let _firstActivation = true
onActivated(() => {
  if (_firstActivation) {
    _firstActivation = false
    return
  }
  loadJobs({ silent: true })
})
</script>

<template>
  <div class="page-container">
    <!-- 标题 + 搜索 + 清空：合并成一个工具条卡片（结构复用全局 .page-header） -->
    <el-card class="app-card" shadow="never">
      <div class="page-header">
        <div class="page-header-text">
          <h2 class="page-title">任务历史</h2>
          <p class="page-subtitle">按标题或 URL 过滤，支持批量取消 / 删除 / 导出</p>
        </div>
        <div class="page-header-actions">
          <el-input
            v-model="searchQuery"
            placeholder="按标题或 URL 过滤"
            clearable
            @keyup.enter="doSearch"
            @clear="clearSearch"
            style="width: 240px;"
          >
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <el-button type="primary" :loading="searching" @click="doSearch">搜索</el-button>
          <!-- 清空（不可恢复）收进「管理」菜单：高频查找与低频清理不同层级 -->
          <el-dropdown trigger="click" @command="handleManageCommand">
            <el-button plain>管理<el-icon class="el-icon--right"><ArrowDown /></el-icon></el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="clearCompleted">清空「已完成」任务</el-dropdown-item>
                <el-dropdown-item command="clearFailed">清空「失败/取消」任务</el-dropdown-item>
                <el-dropdown-item command="clearAll" divided>清空全部任务</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>
      <!-- 状态快捷筛选：与关键词叠加生效（「处理中」= 排队/下载/转录/待确认/总结） -->
      <div class="status-filter-row">
        <el-radio-group v-model="statusFilter" size="small" @change="handleStatusFilter">
          <el-radio-button v-for="f in STATUS_FILTERS" :key="f.value" :value="f.value">
            {{ f.label }}
          </el-radio-button>
        </el-radio-group>
        <span class="status-filter-hint">可与关键词叠加；切换筛选会重算「全选当前筛选」的范围</span>
      </div>
    </el-card>

    <!-- 任务列表（按 keyword + status 过滤） -->
    <el-card class="app-card" shadow="never">
      <!-- 加载失败常驻提示：不带重试的错误提示会消失，用户分不清「没有数据」和「接口挂了」 -->
      <el-alert v-if="loadError" type="error" :closable="false" show-icon style="margin-bottom: 12px;">
        <template #title>{{ loadError }}</template>
        <div style="margin-top: 8px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
          <el-button size="small" plain @click="loadJobs()">重试</el-button>
          <span style="font-size: 12px;">
            {{ lastLoadedAt ? `上次成功更新：${lastLoadedAt}` : '还没有成功加载过列表数据' }}
          </span>
        </div>
      </el-alert>

      <!-- 跨页选择：分页时提供"一键全选当前筛选"，否则只能一页页手点 -->
      <div v-if="total > pageSize" class="select-all-bar">
        <el-button size="small" plain :loading="selectAllLoading" @click="handleSelectAllFiltered">
          全选当前筛选（{{ total }} 项）
        </el-button>
        <span class="select-all-bar__hint">逐行勾选可跨页累积；「全选当前筛选」在关键词或状态筛选改变后失效，需重新全选</span>
      </div>

      <!-- 批量操作栏（有任务时常驻，未选中时按钮禁用；若选中才渲染，首次勾选会突然插入把表格顶下去）
           allFilteredJobs 全选模式下当前页可能为空，所以带 activeSelection 条件兜底 -->
      <div v-if="jobs.length > 0 || activeSelection.length > 0" class="batch-toolbar">
        <span class="batch-toolbar__count">
          已选 {{ activeSelection.length }} 项{{ isSelectAllStale() ? '（筛选已改，将失效）' : (selectAllMode ? '（当前筛选全部）' : '') }}
        </span>
        <el-button size="small" type="warning" :disabled="!activeSelection.length" @click="handleBatchCancel">
          批量取消（{{ activeSelection.filter(j => activeStatuses.includes(j.status)).length }}）
        </el-button>
        <el-button size="small" type="danger" :disabled="!activeSelection.length" @click="handleBatchDelete">批量删除</el-button>
        <el-button size="small" type="success" :disabled="!activeSelection.length" @click="handleBatchExport">
          批量导出（{{ activeSelection.length }}）
        </el-button>
        <el-button size="small" link :disabled="!activeSelection.length" @click="resetSelection">取消选择</el-button>
      </div>

      <div ref="tableWrapRef" class="table-wrap">
      <el-table
        ref="tableRef"
        :data="jobs"
        :row-key="row => row.id"
        v-loading="loading"
        stripe
        style="width: 100%;"
        :empty-text="(searchQuery.trim() || statusFilter) ? '没有符合当前筛选的任务' : '暂无任务'"
        @selection-change="handleSelectionChange"
      >
        <!-- reserve-selection 必须配 row-key：翻页/换筛选后已勾选项不丢失 -->
        <el-table-column type="selection" :reserve-selection="true" width="40" />
        <!-- 标题列：narrow 档位把状态标签并进本单元格第二行（少一列就不必横向滚动） -->
        <el-table-column
          prop="title"
          label="标题"
          :min-width="layout === 'narrow' ? 168 : 240"
          :show-overflow-tooltip="layout !== 'narrow'"
        >
          <template #default="{ row }">
            <div v-if="layout === 'narrow'" class="cell-stack">
              <span class="cell-stack__text" :title="row.title">{{ row.title }}</span>
              <span class="cell-stack__row">
                <el-tag :type="jobStatusTagType(row.status)" size="small" effect="plain" round>
                  {{ jobStatusLabel(row.status) }}
                </el-tag>
              </span>
            </div>
            <span v-else>{{ row.title }}</span>
          </template>
        </el-table-column>
        <el-table-column v-if="layout === 'full'" prop="platform" label="平台" min-width="80" />
        <el-table-column v-if="layout !== 'narrow'" label="状态" min-width="84">
          <template #default="{ row }">
            <el-tag :type="jobStatusTagType(row.status)" size="small" effect="plain" round>
              {{ jobStatusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <!-- 失败原因内联：不必点进详情才知道为什么失败（error 早就在列表接口里，见 jobFailure.js）
             ★ 只在当前页真有失败/取消任务时才占位：常驻一个 200px 的空列会把标题/时间挤到折行、
             把模型名挤成省略号（「文字挤到一起」的主要来源），而且绝大多数页根本没失败任务 -->
        <el-table-column
          v-if="hasFailureRows"
          label="失败原因"
          min-width="180"
          class-name="failure-col"
        >
          <template #default="{ row }">
            <span
              v-if="failureLabel(row)"
              class="failure-reason"
              :title="failureTitle(row) || failureLabel(row)"
            >{{ failureLabel(row) }}</span>
          </template>
        </el-table-column>
        <!-- 模型列：列表接口给的是 key，直接渲染会出现裸 key（与下拉里的「引擎-名称」两套叫法）；
             兜底过的任务显示真正产出结果的模型（链里最后一个成功项） -->
        <el-table-column v-if="layout === 'full'" label="模型" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            {{ modelKeyLabel(modelStore.models, effectiveModelKey(row.ai_call_chain, row.model)) || '-' }}
          </template>
        </el-table-column>
        <!-- ★ 必须 nowrap + tooltip：'2026/10/21 20:19:25' 在 150px 列里会折成两行，
             第二行还会被行高裁掉半截（看起来像文字糊在一起）。 -->
        <el-table-column
          v-if="layout === 'full'"
          label="创建时间"
          min-width="165"
          show-overflow-tooltip
        >
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <!-- 操作列：只保留主操作，「更多」下拉收纳次要操作（重新处理/取消/详情/删除）；
             narrow 档位不吸边（列宽不够时靠横向滚动，而不是覆盖相邻列） -->
        <el-table-column
          label="操作"
          :min-width="layout === 'narrow' ? 152 : 176"
          :fixed="layout === 'narrow' ? false : 'right'"
        >
          <template #default="{ row }">
            <el-button size="small" type="primary" link :icon="Eye" @click="handlePrimaryAction(row)">
              {{ actionFor(row).primaryLabel }}
            </el-button>
            <el-dropdown class="row-more-dropdown" trigger="click" @command="(cmd) => handleRowCommand(cmd, row)">
              <el-button size="small" link class="row-more-btn">
                更多<el-icon class="row-more-arrow"><ArrowDown /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item v-if="actionFor(row).secondary" :command="actionFor(row).secondary">
                    {{ actionFor(row).secondaryLabel }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="actionFor(row).canCancel" command="cancel">取消任务</el-dropdown-item>
                  <el-dropdown-item v-if="row.status === 'failed' || row.status === 'cancelled'" command="detail">查看详情</el-dropdown-item>
                  <el-dropdown-item command="export">导出本篇…</el-dropdown-item>
                  <!-- divided 必须留在「删除任务」上：它是不可逆操作，靠分隔线跟其余动作隔开 -->
                  <el-dropdown-item divided command="delete">删除任务</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
      </el-table>
      </div>

      <el-pagination
        v-if="total > pageSize"
        style="margin-top: 16px; justify-content: center;"
        :current-page="page"
        :page-size="pageSize"
        :total="total"
        layout="prev, pager, next"
        @current-change="handlePageChange"
      />
    </el-card>

    <BatchExportDialog v-model="exportDialogVisible" :jobs="exportJobs" />
  </div>
</template>

<style scoped>
/* 批量删除确认弹窗：消息可能很长，限制高度并滚动 */
:deep(.batch-delete-dialog .el-message-box__message) {
  max-height: 300px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-all;
  font-size: 13px;
  line-height: 1.6;
}

/* 操作列「更多」下拉样式（.row-more-btn/.row-more-arrow）已提升至 App.vue 全局 */

/* ========== 批量操作工具栏 ========== */
.batch-toolbar {
  display: flex;
  gap: 8px;
  align-items: center;
  /* ★ 必须允许换行：按钮默认 nowrap 撑住不缩，唯一可压缩的就是计数文字，
     不换行时它会被挤成「已/选/5/项」竖排（按钮越多越明显） */
  flex-wrap: wrap;
  padding: 10px 14px;
  border-radius: 8px;
}
/* 计数做成胶囊：不压缩、不换行，且比纯文本更像「状态」而非可点元素 */
.batch-toolbar__count {
  flex: 0 0 auto;
  white-space: nowrap;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  background: rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.16);
  color: var(--app-accent-1, #38bdf8);
}
/* flex gap 已负责间距，清掉 Element Plus 相邻按钮的 margin-left，换行后间距才均匀 */
.batch-toolbar :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* ========== 状态快捷筛选（U7） ========== */
.status-filter-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed var(--app-border);
}
.status-filter-hint {
  font-size: 11.5px;
  color: var(--app-text-secondary);
}

/* ========== 跨页全选栏 ========== */
.select-all-bar {
  margin-bottom: 12px;
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}
.select-all-bar__hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

:root[data-theme="light"] .batch-toolbar {
  background: var(--el-color-primary-light-9);
  border: 1px solid var(--el-color-primary-light-5);
}
:root[data-theme="light"] .batch-toolbar__count {
  color: var(--el-color-primary);
}

:root[data-theme="dark"] .batch-toolbar {
  background: rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.12);
  border: 1px solid rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.22);
}
:root[data-theme="dark"] .batch-toolbar__count {
  color: var(--app-accent-1, #38bdf8);
}

/* ========== 失败原因列 ========== */
/* 只在失败任务渲染一行；非失败任务单元格留空（见 jobFailure.js） */
.failure-reason {
  display: inline-block;
  max-width: 100%;
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-color-danger);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: help;
}
</style>
