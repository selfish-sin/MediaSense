<script setup>
/**
 * 输入区卡片（HomeView 拆分二阶段 slice-A，2026-09-12）
 * - 输入类型/内容状态由父组件持有（handleSubmit/useJobRestore/sessionStorage 依赖），
 *   经 4 个 v-model 双向绑定（inputType/inputUrl/inputText/batchUrls）
 * - 上传交互内聚本组件：多选 → 逐个上传（并发 2）→ 列表显示每个文件的状态；
 *   队列逻辑在 composables/useFileUploadQueue，父组件通过 expose 取已上传好的文件
 * - 批量面板 BatchResultPanel 事件原样转发：refresh / view-job / confirm-preview / cancel-preview / cancel-job / cancel-batch
 * - 提交不落在本组件：URL 单行框回车 / 头部快捷键提示均只 emit('submit')，由 HomeView 走同一套 handleSubmit
 */
import { ref, computed } from 'vue'
import { UploadCloud } from 'lucide-vue-next'
import { useFileUploadQueue } from '../composables/useFileUploadQueue'
import { shortcutHint } from '../utils/shortcut'
import BatchResultPanel from './BatchResultPanel.vue'
import HomeFileUploadList from './HomeFileUploadList.vue'

const props = defineProps({
  inputType: { type: String, required: true },
  inputUrl: { type: String, required: true },
  inputText: { type: String, required: true },
  batchUrls: { type: String, required: true },
  batchResult: { type: Object, default: null },
})

const emit = defineEmits([
  'update:inputType',
  'update:inputUrl',
  'update:inputText',
  'update:batchUrls',
  'refresh',
  'view-job',
  'confirm-preview',
  'cancel-preview',
  'cancel-job',
  'cancel-batch',
  'submit',
])

// 头部快捷键提示（macOS 显示 ⌘，其余 Ctrl）
const shortcutText = shortcutHint(navigator.platform || navigator.userAgent || '')

// ── 双向绑定代理（保持模板 v-model 书写形态与原 HomeView 一致） ──
const inputTypeModel = computed({
  get: () => props.inputType,
  set: (v) => emit('update:inputType', v),
})
const inputUrlModel = computed({
  get: () => props.inputUrl,
  set: (v) => emit('update:inputUrl', v),
})
const inputTextModel = computed({
  get: () => props.inputText,
  set: (v) => emit('update:inputText', v),
})
const batchUrlsModel = computed({
  get: () => props.batchUrls,
  set: (v) => emit('update:batchUrls', v),
})

// ── 文件上传（多选 → 逐个上传 → 列表） ──
// 队列逻辑（并发 2 / 进度 / 重试 / 移除）全在 composable 里，本组件只负责接线与展示
const uploadRef = ref(null)
const queue = useFileUploadQueue()
// 解构出顶层 ref：模板里会自动 unwrap（queue.items 是对象里的 ref，模板不会自动解）
const {
  items: uploadItems,
  remove: removeUploadFile,
  retry: retryUploadFile,
  clear: clearUploadFiles,
  getReadyFiles,
  removeByPaths,
} = queue

/** 选中新文件：入队并开始上传（每个文件独立状态，失败不影响其它文件） */
function handleFileChange(file) {
  if (file.status !== 'ready') return
  queue.addFiles([file.raw])
  // 内部列表始终清空：不展示未上传成功的文件，也保证同一文件可以重新选择
  uploadRef.value?.clearFiles?.()
}

// ── 供父组件（HomeView 提交时）取用 ──
/** 已上传完成、可提交的文件 */
function removeSubmitted(paths) {
  removeByPaths(paths)
}
defineExpose({ getReadyFiles, removeSubmitted })

// 单行 URL 输入框内回车直接提交（多行输入框不接管回车，避免吞掉换行；
// 多行场景统一用全局 Ctrl + Enter）。输入法候选确认的回车不触发。
function handleUrlEnter(e) {
  if (e.isComposing) return
  emit('submit')
}
</script>

<template>
  <el-card class="wb-card" shadow="never">
    <template #header>
      <div class="card-head-row">
        <span class="wb-card-title">输入</span>
        <!-- 快捷键提示放在输入区：粘完链接即可发现，无需滚到底部提交按钮。
             同时做成可点击的快捷提交入口——鼠标用户不必滚动，键盘用户仍走回车 / 快捷键。 -->
        <span class="card-head-actions">
          <el-tooltip content="按当前配置直接开始，等同底部提交按钮" placement="bottom">
            <el-button size="small" plain class="shortcut-submit" @click="emit('submit')">
              {{ shortcutText }}
            </el-button>
          </el-tooltip>
        </span>
      </div>
    </template>

    <el-radio-group v-model="inputTypeModel" class="input-type-tabs" size="default">
      <el-radio-button value="url">URL</el-radio-button>
      <el-radio-button value="batch">批量 URL</el-radio-button>
      <el-radio-button value="file">文件上传</el-radio-button>
      <el-radio-button value="text">文本粘贴</el-radio-button>
    </el-radio-group>

    <!-- URL 输入 -->
    <el-input
      v-if="inputType === 'url'"
      v-model="inputUrlModel"
      placeholder="粘贴视频 URL（回车直接开始）"
      size="large"
      clearable
      class="input-main"
      @keydown.enter="handleUrlEnter"
    >
      <template #prepend>URL</template>
    </el-input>

    <!-- 文件上传：可多选，内部列表隐藏，状态区自绘列表（每个文件一行） -->
    <el-upload
      v-else-if="inputType === 'file'"
      ref="uploadRef"
      class="input-upload"
      drag
      multiple
      :auto-upload="false"
      :show-file-list="false"
      :on-change="handleFileChange"
      accept="audio/*,video/*,.srt,.vtt,.txt,.md"
    >
      <el-icon class="upload-icon"><UploadCloud /></el-icon>
      <div class="upload-title">拖拽文件到此处，或点击上传（可多选）</div>
      <template #tip>
        <div class="upload-tip">
          支持音频、视频、字幕、TXT、Markdown，单个文件不超过 8GB；上传完成后统一提交进处理队列
        </div>
      </template>
    </el-upload>

    <!-- 已选文件列表（上传状态 / 进度 / 失败重试） -->
    <HomeFileUploadList
      v-if="inputType === 'file'"
      :items="uploadItems"
      @remove="removeUploadFile"
      @retry="retryUploadFile"
      @clear="clearUploadFiles"
    />

    <!-- 文本粘贴 -->
    <el-input
      v-else-if="inputType === 'text'"
      v-model="inputTextModel"
      type="textarea"
      :rows="6"
      resize="vertical"
      placeholder="粘贴需要总结的文本内容"
      class="input-main"
    />

    <!-- 批量URL -->
    <el-input
      v-else-if="inputType === 'batch'"
      v-model="batchUrlsModel"
      type="textarea"
      :rows="6"
      resize="vertical"
      placeholder="每行一个 URL"
      class="input-main"
    />

    <!-- 批量任务进度面板（批量 URL 与批量文件共用同一套面板） -->
    <BatchResultPanel
      v-if="batchResult && (inputType === 'batch' || inputType === 'file')"
      :batch-result="batchResult"
      @refresh="emit('refresh')"
      @view-job="(id) => emit('view-job', id)"
      @confirm-preview="(id) => emit('confirm-preview', id)"
      @cancel-preview="(id) => emit('cancel-preview', id)"
      @cancel-job="(id) => emit('cancel-job', id)"
      @cancel-batch="emit('cancel-batch')"
    />
  </el-card>
</template>

<style scoped>
/* 输入区（自 HomeView 迁入，2026-09-12 slice-A；.input-main 已提升 App.vue 全局） */
/* 头部快捷提交：保留键帽的等宽感，但明确是按钮（可点、可 Tab 到） */
.shortcut-submit {
  font-family: ui-monospace, Consolas, monospace;
  white-space: nowrap;
  height: 26px;
  padding: 0 10px;
}
.input-type-tabs {
  margin-bottom: 14px;
  display: flex;
  flex-wrap: wrap;
}
/* 选中态改用全站渐变主色：Element Plus 默认纯蓝实心与主题配色不一致 */
.input-type-tabs :deep(.el-radio-button.is-active .el-radio-button__inner) {
  background: linear-gradient(135deg, var(--app-accent-1), var(--app-accent-2)) !important;
  border-color: transparent !important;
  color: #fff !important;
  box-shadow: 0 4px 12px rgba(var(--app-accent-1-rgb, 56, 189, 248), 0.3);
}
.input-type-tabs :deep(.el-radio-button__inner:hover) {
  color: var(--app-accent-1, #38bdf8);
}
.input-type-tabs :deep(.el-radio-button.is-active .el-radio-button__inner:hover) {
  color: #fff;
}
.input-upload :deep(.el-upload-dragger) {
  border-radius: 12px;
  border-color: var(--app-border);
  background: var(--app-progress-meter-bg, transparent);
  padding: 28px 16px;
}
.upload-icon {
  font-size: 40px;
  color: var(--app-text-secondary);
}
.upload-title {
  margin-top: 8px;
  color: var(--app-text);
  font-size: 13px;
}
.upload-tip {
  font-size: 12px;
  color: var(--app-text-secondary);
  margin-top: 6px;
}
</style>
