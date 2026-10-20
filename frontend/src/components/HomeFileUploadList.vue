<script setup>
/**
 * 上传文件列表（多选上传后的队列视图）
 *
 * 纯展示组件：数据由父组件的 useFileUploadQueue 提供，操作以事件上抛。
 * 视觉沿用上传区同一套 token 与字号层级（12–13px），不引入新色系、不新增卡片。
 */
import { computed } from 'vue'
import { Check, X, RefreshCw, UploadCloud } from 'lucide-vue-next'
import { formatSize } from '../utils/uploadRules'

const props = defineProps({
  items: { type: Array, required: true },
})
const emit = defineEmits(['remove', 'retry', 'clear'])

const totalSize = computed(() => props.items.reduce((sum, i) => sum + (i.size || 0), 0))
const doneCount = computed(() => props.items.filter(i => i.status === 'done').length)

function statusText(item) {
  switch (item.status) {
    case 'queued': return '等待上传'
    case 'uploading': return `上传中 ${item.progress}%`
    case 'done': return '已上传'
    case 'error': return item.error ? `上传失败：${item.error}` : '上传失败'
    default: return ''
  }
}
function statusClass(item) {
  switch (item.status) {
    case 'done': return 'ok'
    case 'error': return 'err'
    case 'uploading': return 'busy'
    default: return 'idle'
  }
}
</script>

<template>
  <div v-if="items.length" class="upload-list">
    <div class="upload-list-head">
      <span class="upload-list-meta">
        {{ items.length }} 个文件 · {{ formatSize(totalSize) }}
        <span v-if="doneCount" class="upload-list-done">已上传 {{ doneCount }}</span>
      </span>
      <el-button size="small" text @click="emit('clear')">清空</el-button>
    </div>

    <div v-for="item in items" :key="item.uid" class="upload-row">
      <el-icon class="upload-row-icon"><UploadCloud /></el-icon>
      <div class="upload-row-main">
        <div class="upload-row-name" :title="item.name">{{ item.name }}</div>
        <div class="upload-row-sub">
          <span class="upload-row-size">{{ formatSize(item.size) }}</span>
          <span class="upload-row-status" :class="statusClass(item)">
            <el-icon v-if="item.status === 'done'" :size="12"><Check /></el-icon>
            {{ statusText(item) }}
          </span>
        </div>
        <div v-if="item.status === 'uploading'" class="upload-row-bar">
          <div class="upload-row-bar-fill" :style="{ width: `${item.progress}%` }" />
        </div>
      </div>
      <div class="upload-row-actions">
        <el-button
          v-if="item.status === 'error'"
          size="small"
          text
          @click="emit('retry', item.uid)"
        >
          <el-icon :size="12"><RefreshCw /></el-icon>重试
        </el-button>
        <el-icon class="upload-row-remove" :size="13" title="移除" @click="emit('remove', item.uid)">
          <X />
        </el-icon>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 列表与上传区同卡片内，视觉层级压在提示行之下 */
.upload-list {
  margin-top: 10px;
  padding: 8px 10px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--app-progress-meter-bg, var(--app-hover-bg));
}
.upload-list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}
.upload-list-meta {
  font-size: 12px;
  color: var(--app-text-secondary);
}
.upload-list-done {
  margin-left: 8px;
  color: #67c23a;
}
.upload-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 0;
  border-top: 1px solid var(--app-border);
}
.upload-row:first-of-type {
  border-top: none;
}
.upload-row-icon {
  color: var(--app-text-secondary);
  margin-top: 2px;
  flex-shrink: 0;
}
.upload-row-main {
  flex: 1;
  min-width: 0;
}
.upload-row-name {
  font-size: 12px;
  color: var(--app-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.upload-row-sub {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 2px;
  font-size: 11px;
  color: var(--app-text-secondary);
}
.upload-row-status {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}
.upload-row-status.ok { color: #67c23a; }
.upload-row-status.err { color: var(--el-color-danger, #f56c6c); }
.upload-row-status.busy { color: var(--el-color-primary, #409eff); }
.upload-row-bar {
  margin-top: 4px;
  height: 4px;
  border-radius: 2px;
  background: var(--app-border);
  overflow: hidden;
}
.upload-row-bar-fill {
  height: 100%;
  border-radius: 2px;
  background: linear-gradient(90deg, var(--app-accent-1, #38bdf8), var(--app-accent-2, #818cf8));
  transition: width 0.2s ease;
}
.upload-row-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.upload-row-remove {
  cursor: pointer;
  color: var(--app-text-secondary);
}
.upload-row-remove:hover {
  color: var(--el-color-danger, #f56c6c);
}
</style>
