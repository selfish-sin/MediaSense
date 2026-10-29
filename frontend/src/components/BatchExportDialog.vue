<script setup>
/**
 * 批量导出弹窗（2026-10-29）
 *
 * 目的：把「点一下直接下 ZIP、只能导结果」升级成「选内容 → 看体积 → 再导出」。
 * - 体积/可用数量/命名样例都来自后端 preview（命名规则只有后端一份，预览不会和实际包对不上）
 * - 含音视频且超过媒体上限时，必须勾「仍然导出」，请求才带 confirm_large
 * - 打包完成后浏览器直下下载 URL（GB 级包不经过前端内存）
 */
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Download, FolderTree, Loader2 } from 'lucide-vue-next'
import { exportApi, triggerDownload } from '../utils/api'
import {
  DEFAULT_EXPORT_CONTENTS,
  DEFAULT_EXPORT_FORMAT,
  EXPORT_CONTENT_OPTIONS,
  EXPORT_FORMAT_OPTIONS,
  buildBatchExportPayload,
  canSubmitExport,
  contentCount,
  exportPreviewText,
  isMediaOverLimit,
  skippedSummary,
} from '../utils/exportOptions'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  jobs: { type: Array, default: () => [] },
})
const emit = defineEmits(['update:modelValue'])

const contents = ref([...DEFAULT_EXPORT_CONTENTS])
const format = ref(DEFAULT_EXPORT_FORMAT)
const preview = ref(null)
const loadingPreview = ref(false)
const previewError = ref('')
const submitting = ref(false)
const confirmedLarge = ref(false)

let previewTimer = null
let previewSeq = 0
// 打开弹窗时的重置不应触发「内容变化 → 重新预估」（否则首屏会打两次 preview 请求）
let resetting = false

const visible = computed({
  get: () => props.modelValue,
  set: (value) => emit('update:modelValue', value),
})

const jobIds = computed(() => (props.jobs || []).map((job) => job.id).filter(Boolean))
const resultSelected = computed(() => contents.value.includes('result'))
const overLimit = computed(() => isMediaOverLimit(preview.value))
const previewText = computed(() => exportPreviewText(preview.value))
const skippedText = computed(() => skippedSummary(preview.value))
const canSubmit = computed(() => canSubmitExport({
  preview: preview.value,
  contents: contents.value,
  submitting: submitting.value,
  confirmedLarge: confirmedLarge.value,
}))

const mediaSizeText = computed(() => {
  const bytes = Number(preview.value?.media_bytes) || 0
  return bytes >= 1024 ** 3
    ? `${(bytes / 1024 ** 3).toFixed(1)} GB`
    : `${(bytes / 1024 ** 2).toFixed(1)} MB`
})
const limitSizeText = computed(() => `${((Number(preview.value?.limit_bytes) || 0) / 1024 ** 3).toFixed(1)} GB`)

function resetState() {
  resetting = true
  contents.value = [...DEFAULT_EXPORT_CONTENTS]
  format.value = DEFAULT_EXPORT_FORMAT
  preview.value = null
  previewError.value = ''
  confirmedLarge.value = false
  submitting.value = false
  nextTick(() => { resetting = false })
}

function schedulePreview() {
  clearTimeout(previewTimer)
  previewTimer = setTimeout(loadPreview, 250)
}

async function loadPreview() {
  if (!visible.value || jobIds.value.length === 0) return
  const seq = ++previewSeq
  loadingPreview.value = true
  previewError.value = ''
  try {
    const res = await exportApi.batchPreview(buildBatchExportPayload({
      jobIds: jobIds.value,
      contents: contents.value,
      format: format.value,
    }))
    if (seq !== previewSeq) return
    preview.value = res
  } catch (err) {
    if (seq !== previewSeq) return
    preview.value = null
    previewError.value = err?.message || '导出预估失败'
  } finally {
    if (seq === previewSeq) loadingPreview.value = false
  }
}

async function submit() {
  if (!canSubmit.value) return
  submitting.value = true
  try {
    const res = await exportApi.batch(buildBatchExportPayload({
      jobIds: jobIds.value,
      contents: contents.value,
      format: format.value,
      confirmLarge: overLimit.value && confirmedLarge.value,
    }))
    triggerDownload(res.download_url)
    const skipped = res.skipped?.length ? `，跳过 ${res.skipped.length} 项` : ''
    ElMessage.success(`已开始下载：${res.filename}（${res.included} 个任务${skipped}）`)
    visible.value = false
  } catch (err) {
    ElMessage.error('导出失败：' + (err?.message || err))
  } finally {
    submitting.value = false
  }
}

watch(visible, (open) => {
  if (open) {
    resetState()
    loadPreview()
  } else {
    clearTimeout(previewTimer)
    previewSeq += 1
  }
})

watch([contents, format], () => {
  if (resetting) return
  confirmedLarge.value = false
  schedulePreview()
}, { deep: true })

onUnmounted(() => {
  clearTimeout(previewTimer)
  previewSeq += 1
})
</script>

<template>
  <el-dialog
    v-model="visible"
    title="批量导出"
    width="640px"
    class="batch-export-dialog"
    :close-on-click-modal="!submitting"
  >
    <div class="export-section">
      <div class="export-section__title">
        导出内容
        <span class="export-section__hint">每项任务一个文件夹，根目录附「清单.md」</span>
      </div>
      <el-checkbox-group v-model="contents" class="export-content-grid">
        <el-checkbox
          v-for="option in EXPORT_CONTENT_OPTIONS"
          :key="option.key"
          :value="option.key"
          class="export-content-item"
        >
          <!-- 数字徽标必须在 label 里：放到 label 外面会变成 checkbox label 的第二个
               块级子项，独自占一整行（每项三行、行高乱跳，实测见 2026-10-29 对齐修复）。 -->
          <span class="export-content-label">
            {{ option.label }}
            <span v-if="preview" class="export-content-count">
              {{ contentCount(preview, option.key) }}
            </span>
          </span>
          <span class="export-content-desc">{{ option.desc }}</span>
        </el-checkbox>
      </el-checkbox-group>
    </div>

    <div class="export-section">
      <div class="export-section__title">总结格式</div>
      <el-radio-group v-model="format" :disabled="!resultSelected" size="small">
        <el-radio-button v-for="option in EXPORT_FORMAT_OPTIONS" :key="option.value" :value="option.value">
          {{ option.label }}
        </el-radio-button>
      </el-radio-group>
      <div v-if="!resultSelected" class="export-hint-block">
        未勾选「AI 总结」时格式不生效
      </div>
    </div>

    <div class="export-section export-preview">
      <div class="export-preview__line">
        <el-icon class="is-loading" v-if="loadingPreview"><Loader2 /></el-icon>
        <span>{{ previewText }}</span>
      </div>
      <div v-if="skippedText" class="export-preview__skipped">
        将跳过：{{ skippedText }}
      </div>
      <div v-if="preview?.samples?.length" class="export-sample-list">
        <div class="export-sample-list__title">
          <el-icon><FolderTree /></el-icon>
          文件夹预览
        </div>
        <code v-for="sample in preview.samples" :key="sample">{{ sample }}</code>
      </div>
      <el-alert
        v-if="overLimit"
        type="warning"
        :closable="false"
        show-icon
        class="export-limit-alert"
        :title="`音频/视频约 ${mediaSizeText}，超过单次打包上限 ${limitSizeText}`"
        description="包会比较大且生成较慢，建议减少任务或去掉音视频。确认要继续导出请勾选下方选项。"
      />
      <el-checkbox v-if="overLimit" v-model="confirmedLarge" class="export-confirm-large">
        仍然导出（预计 {{ preview.total_size_desc }}）
      </el-checkbox>
      <div v-if="previewError" class="export-preview__error">{{ previewError }}</div>
    </div>

    <template #footer>
      <el-button :disabled="submitting" @click="visible = false">取消</el-button>
      <el-button
        type="primary"
        :icon="Download"
        :loading="submitting"
        :disabled="!canSubmit"
        @click="submit"
      >导出（{{ preview?.exportable_count ?? jobIds.length }} 项）</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.export-section + .export-section {
  margin-top: 16px;
}
.export-section__title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text-primary);
  margin-bottom: 8px;
}
.export-section__hint {
  font-size: 11px;
  font-weight: 400;
  color: var(--app-text-secondary);
}
/* 独占一行的小字提示（标题行里的 hint 是 flex 子项，不能用同一个类加外边距） */
.export-hint-block {
  margin-top: 6px;
  font-size: 11px;
  color: var(--app-text-secondary);
}
.export-content-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px 16px;
}
.export-content-item {
  height: auto;
  margin-right: 0;
  padding: 4px 0;
  align-items: flex-start;
}
/* 勾选框对齐第一行文字中线（行高 17.55、勾选框 14px → 差 1.8px），
   不做这一步时勾选框会贴着行顶，与右侧标题看上去差半个字 */
.export-content-item :deep(.el-checkbox__input) {
  margin-top: 2px;
}
.export-content-item :deep(.el-checkbox__label) {
  display: flex;
  flex-direction: column;
  gap: 1px;
  line-height: 1.35;
}
.export-content-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.export-content-count {
  display: inline-block;
  flex-shrink: 0;
  min-width: 16px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--app-subtle-bg);
  font-size: 11px;
  line-height: 16px;
  color: var(--app-text-secondary);
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.export-content-desc {
  font-size: 11px;
  color: var(--app-text-placeholder);
}
.export-preview {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--app-subtle-bg);
}
.export-preview__line {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--app-text-primary);
}
.export-preview__skipped {
  margin-top: 4px;
  font-size: 12px;
  color: var(--el-color-warning);
}
.export-preview__error {
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-color-danger);
}
.export-sample-list {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.export-sample-list__title {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: var(--app-text-secondary);
  margin-bottom: 2px;
}
.export-sample-list code {
  font-size: 11px;
  color: var(--app-text-secondary);
  word-break: break-all;
}
.export-limit-alert {
  margin-top: 10px;
}
.export-confirm-large {
  margin-top: 6px;
}
</style>
