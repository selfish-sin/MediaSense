import { ref, computed } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../utils/api.js'
import { uploadRejectReason, batchSizeRejectReason } from '../utils/uploadRules'

/**
 * 文件上传队列（多选上传 → 逐个排队上传 → 交给后端排进处理队列）。
 *
 * 状态机：queued（待上传）→ uploading（上传中）→ done（已上传）/ error（上传失败）
 *
 * ★ 上传并发固定 2：一次多选十几个大文件时并发全开会把带宽和磁盘 IO 打满，
 *   反而比串行更慢。任一文件结束即补下一个。
 * ★ 上传**不设客户端超时**：单文件允许 8GB，而 8GB/120s 需要 68MB/s 持续带宽，
 *   原来的 120s 写死超时让 1GB 以上的文件基本必失败；上限由后端 MAX_UPLOAD_SIZE 兜底。
 * ★ 单个文件失败不阻断其余文件，可单独重试；上传阶段与处理阶段是两段式
 *   （先传完，再排进处理队列），不做上传中的任务队列化。
 *
 * 依赖注入：upload / notify 都可传入桩，方便单测不碰真实后端。
 */
export const UPLOAD_CONCURRENCY = 2

/** 默认上传实现：POST /api/jobs/upload（流式落盘，服务端返回暂存路径） */
async function defaultUpload(file, { onProgress, signal } = {}) {
  const formData = new FormData()
  formData.append('file', file)
  const res = await api.post('/jobs/upload', formData, {
    timeout: 0,               // 不设客户端超时（见上方说明）
    signal,
    onUploadProgress: (e) => {
      if (e.total) onProgress?.(Math.min(99, Math.round((e.loaded / e.total) * 100)))
    },
  })
  if (!res?.success) {
    throw new Error(res?.message || '上传失败')
  }
  return { filePath: res.file_path, fileName: res.file_name }
}

function defaultNotify(type, message) {
  if (type === 'error') ElMessage.error({ message, duration: 6000 })
  else if (type === 'warning') ElMessage.warning(message)
}

export function useFileUploadQueue(options = {}) {
  const {
    upload = defaultUpload,
    concurrency = UPLOAD_CONCURRENCY,
    notify = defaultNotify,
  } = options

  const items = ref([])
  let seq = 0
  let active = 0

  const readyItems = computed(() => items.value.filter(i => i.status === 'done'))
  const pendingCount = computed(() => items.value.filter(i => i.status === 'queued' || i.status === 'uploading').length)
  const totalSize = computed(() => items.value.reduce((sum, i) => sum + (i.size || 0), 0))

  function findItem(uid) {
    return items.value.find(i => i.uid === uid) || null
  }

  /** 加入文件并开始上传（超限/超量的当场拒绝并说明原因，不静默丢） */
  function addFiles(fileList) {
    const files = Array.from(fileList || []).filter(Boolean)
    if (files.length === 0) return

    const over = batchSizeRejectReason(items.value.length + files.length)
    if (over) {
      notify('error', over)
      return
    }

    for (const file of files) {
      const reason = uploadRejectReason(file.name, file.size || 0)
      if (reason) {
        notify('error', reason)
        continue
      }
      items.value.push({
        uid: `uf${++seq}`,
        name: file.name,
        size: file.size || 0,
        status: 'queued',
        progress: 0,
        filePath: '',
        error: '',
        raw: file,
        controller: null,
      })
    }
    pump()
  }

  /** 调度：并发不超过 concurrency，任一文件结束即补下一个 */
  function pump() {
    while (active < concurrency) {
      const next = items.value.find(i => i.status === 'queued')
      if (!next) break
      active += 1
      runUpload(next).finally(() => {
        active -= 1
        pump()
      })
    }
  }

  async function runUpload(item) {
    item.status = 'uploading'
    item.progress = 0
    item.error = ''
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
    item.controller = controller
    try {
      const res = await upload(item.raw, {
        signal: controller?.signal,
        onProgress: (pct) => { item.progress = pct },
      })
      item.status = 'done'
      item.progress = 100
      item.filePath = res?.filePath || ''
    } catch (err) {
      // 主动取消（移除/清空）不算失败，不弹错误
      if (err?.name === 'CanceledError' || err?.code === 'ERR_CANCELED') {
        item.status = 'error'
        item.error = '已取消'
        return
      }
      item.status = 'error'
      item.error = err?.message || '上传失败'
      notify('error', `「${item.name}」上传失败：${item.error}`)
    } finally {
      item.controller = null
    }
  }

  /** 移除一项（上传中则中断该请求；已上传的暂存文件由存储清理兜底回收） */
  function remove(uid) {
    const item = findItem(uid)
    if (!item) return
    try { item.controller?.abort() } catch { /* 中断失败不影响移除 */ }
    items.value = items.value.filter(i => i.uid !== uid)
  }

  /** 重试一个失败的文件 */
  function retry(uid) {
    const item = findItem(uid)
    if (!item || item.status === 'uploading') return
    item.status = 'queued'
    item.progress = 0
    item.error = ''
    pump()
  }

  /** 清空列表（上传中的请求一并中断） */
  function clear() {
    for (const item of items.value) {
      try { item.controller?.abort() } catch { /* 中断失败不影响清空 */ }
    }
    items.value = []
  }

  /** 已上传完成、可提交的文件 */
  function getReadyFiles() {
    return items.value
      .filter(i => i.status === 'done' && i.filePath)
      .map(i => ({ uid: i.uid, name: i.name, size: i.size, filePath: i.filePath }))
  }

  /** 提交成功后把这些文件从列表里摘掉（失败的留在列表里可重试） */
  function removeByPaths(paths) {
    const set = new Set(paths || [])
    if (set.size === 0) return
    items.value = items.value.filter(i => !set.has(i.filePath))
  }

  return {
    items,
    readyItems,
    pendingCount,
    totalSize,
    addFiles,
    remove,
    retry,
    clear,
    getReadyFiles,
    removeByPaths,
  }
}
