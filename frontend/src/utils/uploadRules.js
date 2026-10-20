// 与后端 backend/routers/jobs.py 的 MAX_UPLOAD_SIZE 保持一致：单文件 8GB 上限
// （流式落盘；云端 ASR 由静音分片绕开单次 1h/50MB API 限制，本地 Whisper 分片转录支持长音频）
export const MAX_UPLOAD_SIZE = 8 * 1024 ** 3

// 与后端 backend/routers/jobs_batch.py 的 MAX_BATCH_FILES 保持一致：一次最多 30 个文件
export const MAX_BATCH_FILES = 30

export function formatSizeGB(bytes) {
  return (bytes / 1024 ** 3).toFixed(2)
}

// 人类可读的体积（列表行用）：<1GB 显示 MB，其余显示 GB
export function formatSize(bytes) {
  const n = Number(bytes) || 0
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(n < 10 * 1024 ** 2 ? 1 : 0)} MB`
  return `${(n / 1024 ** 3).toFixed(2)} GB`
}

// 返回拒绝原因文案；null 表示允许上传
export function uploadRejectReason(name, size) {
  if (size > MAX_UPLOAD_SIZE) {
    return `文件「${name}」超过 8GB 上限（约 ${formatSizeGB(size)}GB），已拒绝上传`
  }
  return null
}

// 批量文件数量上限的拒绝原因；null 表示允许
export function batchSizeRejectReason(count) {
  if (count > MAX_BATCH_FILES) {
    return `一次最多上传 ${MAX_BATCH_FILES} 个文件（当前 ${count} 个），请分批处理`
  }
  return null
}
