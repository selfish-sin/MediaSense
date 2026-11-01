/**
 * 任务取消的唯一实现（2026-11-02）
 *
 * 背景：取消入口曾有三套语义——
 *  - 工作台提交行「取消」：socket emit 后**立即** reset + 提示「任务已取消」，
 *    后端是否收到、连接是否在线全都不管，失败时界面已经清空，用户失去追踪上下文；
 *  - 进度卡「取消任务」：确认框 + 等 `POST /jobs/{id}/cancel` 返回，失败可见；
 *  - 批量面板「取消」：直接 REST 但提示文案与状态处理各不相同。
 * 现在统一到本 composable：
 *  - 只有后端确认（REST 返回 200）才写终态并提示「任务已取消」；
 *  - 在飞期间同一任务不重复发请求（幂等，按钮接 `isCancelling` 显示 loading）；
 *  - 失败不改本地状态——任务卡与进度照旧可见，用户可以再点一次；
 *  - **不 reset jobStore**：任务卡要保留（cancelled 是终态，不是「没跑过」）。
 */
import { reactive } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useJobStore } from '../stores/jobStore'
import { jobsApi } from '../utils/api'
import { isDialogCancel } from '../utils/errorNotice'

export function useJobCancel({ onSettled, onCancelled } = {}) {
  const jobStore = useJobStore()
  /** 正在请求取消的任务（同一任务在飞期间不再发第二次） */
  const pendingIds = reactive(new Set())

  function isCancelling(jobId) {
    return !!jobId && pendingIds.has(jobId)
  }

  /**
   * 发取消请求并等回执（无确认框；调用方自己决定是否加确认）。
   * @returns {Promise<boolean>} true = 后端已确认取消
   */
  async function cancelJobRequest(jobId) {
    if (!jobId) return false
    if (pendingIds.has(jobId)) return false
    pendingIds.add(jobId)
    try {
      await jobsApi.cancel(jobId)
      // 只动「当前跟踪的任务」：别的任务取消不该改本页状态（批量面板自己刷新）
      if (jobStore.currentJobId === jobId) {
        jobStore.jobStatus = 'cancelled'
        jobStore.isProcessing = false
        jobStore.progress.msg = '任务已取消'
        jobStore.addLog('任务已取消')
      }
      // 视图自己的副本（结果页的 job.value / 历史页的列表行）由调用方就地更新，
      // 不复用 jobStore —— 详情页的 job 是本地 ref，不是 store 里跟踪的那一条。
      try {
        onCancelled?.(jobId)
      } catch {
        /* 视图侧更新失败不影响取消结果（下次拉取会对齐） */
      }
      ElMessage.success('任务已取消')
      return true
    } catch (err) {
      // 失败必须可见：保留任务卡与进度，让用户能重试或看日志
      ElMessage.error(`取消失败：${err?.message || err}`)
      return false
    } finally {
      pendingIds.delete(jobId)
      try {
        onSettled?.(jobId)
      } catch {
        /* 刷新失败不影响取消结果本身（下一次轮询会对齐） */
      }
    }
  }

  /** 带确认框的取消（确认框被主动取消不算错误） */
  async function cancelJobWithConfirm(jobId, {
    title = '取消任务',
    message = '取消将终止后端所有处理步骤（下载/转录/AI 加工），任务状态变为「已取消」。确认？',
    confirmButtonText = '确认取消',
    cancelButtonText = '继续等待',
  } = {}) {
    if (!jobId) return false
    try {
      await ElMessageBox.confirm(message, title, {
        type: 'warning', confirmButtonText, cancelButtonText,
      })
    } catch (err) {
      if (!isDialogCancel(err)) ElMessage.error(err?.message || err)
      return false
    }
    return cancelJobRequest(jobId)
  }

  return { isCancelling, cancelJobRequest, cancelJobWithConfirm }
}
