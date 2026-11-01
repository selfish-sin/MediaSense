<script setup>
/**
 * 工作台「任务目标」卡片（2026-11-02，U5）
 *
 * 从 HomeAdvancedOptions 的区块①抽出来并**提到输入区正下方**：
 * 用户粘完链接第一件事是决定「要总结还是只要字幕」，这个选择决定了后面还要不要配总结维度；
 * 此前它被埋在「高级选项」里，位于总结配置之后，等于先让用户面对一堆用不上的配置。
 *
 * - 状态全在 settingsStore（jobGoal↔doSummary 单点映射），本组件不持有业务状态
 * - 输出素材随模式收敛：仅字幕模式强制包含 srt（字幕就是任务本体）
 */
import { watch } from 'vue'
import { useSettingsStore } from '../stores/settingsStore'

const settings = useSettingsStore()
// 「恢复默认配置」放在这张卡：它在两种任务目标下都渲染（总结配置卡在仅字幕模式下整卡隐藏）
const emit = defineEmits(['reset-prefs'])

// ★ 仅生成字幕模式下字幕是任务本体：输出素材强制包含 srt（结果页不可把它过滤掉）
watch(() => settings.jobGoal, (goal) => {
  if (goal === 'subtitle_only' && !settings.outputOptions.includes('srt')) {
    settings.outputOptions = [...settings.outputOptions, 'srt']
  }
}, { immediate: true })
</script>

<template>
  <el-card class="wb-card goal-card" shadow="never">
    <template #header>
      <div class="card-head-row">
        <span class="wb-card-title">任务目标</span>
        <span class="card-head-hint">先定目标，下面的配置会跟着变</span>
        <div class="card-head-actions">
          <el-button size="small" text @click="emit('reset-prefs')">恢复默认配置</el-button>
        </div>
      </div>
    </template>

    <div class="goal-body">
      <div class="mode-grid">
        <label class="mode-card" :class="{ on: settings.jobGoal === 'summary' }">
          <input v-model="settings.jobGoal" type="radio" value="summary" class="mode-input" />
          <span class="mode-dot" aria-hidden="true"></span>
          <span class="adv-switch-meta">
            <span class="adv-switch-name">总结成文</span>
            <span class="adv-switch-desc">转录/字幕 → AI 总结，结果可追问与导出</span>
          </span>
        </label>
        <label class="mode-card" :class="{ on: settings.jobGoal === 'subtitle_only' }">
          <input v-model="settings.jobGoal" type="radio" value="subtitle_only" class="mode-input" />
          <span class="mode-dot" aria-hidden="true"></span>
          <span class="adv-switch-meta">
            <span class="adv-switch-name">仅生成字幕</span>
            <span class="adv-switch-desc">只要字幕文件，不做 AI 总结</span>
          </span>
        </label>
      </div>

      <!-- ★ 具体提示：得到什么/不做什么/抽查仍开，选中即见，不留猜测 -->
      <p v-if="settings.jobGoal === 'subtitle_only'" class="adv-mode-hint">
        完成后得到 SRT 字幕 + 转录文本，可在结果页下载；不做 AI 总结、不消耗总结 token。
        B站字幕拿到后仍会做内容抽查（防旧字幕）；文本来源选「自动」时，平台字幕拿不到会自动转录。
      </p>

      <!-- ★ 输出素材随模式展开：勾选 = 结果页「下载素材」实际展示该产物；
           「视频」勾选在提交时映射为既有 options.download_video（链接任务真实下载视频原件） -->
      <div class="adv-output-block">
        <div class="adv-field-label">输出素材</div>
        <el-checkbox-group v-model="settings.outputOptions" class="adv-output-group">
          <el-checkbox
            v-if="settings.jobGoal === 'summary'"
            value="result_md"
            border
            class="adv-output-item"
          >AI 总结 (.md)</el-checkbox>
          <el-checkbox
            value="srt"
            border
            class="adv-output-item"
            :disabled="settings.jobGoal === 'subtitle_only'"
          >字幕 (.srt)</el-checkbox>
          <el-checkbox value="txt" border class="adv-output-item">转录文本 (.txt)</el-checkbox>
          <el-checkbox value="audio" border class="adv-output-item">纯音频 (.m4a)</el-checkbox>
          <el-checkbox value="video" border class="adv-output-item">视频 (.mp4)</el-checkbox>
        </el-checkbox-group>
        <p class="adv-output-hint">
          勾选 = 结果页「下载素材」中展示该产物；「视频」勾选时链接任务会下载视频原件（较大，仅在发生下载时生效）
        </p>
      </div>
    </div>
  </el-card>
</template>

<style scoped>
.goal-card :deep(.el-card__body) {
  padding-top: 14px;
}
.goal-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

/* 任务目标模式卡：2 列宽卡 */
.mode-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(380px, 1fr));
  gap: 8px;
}
.mode-card {
  /* ★ 必须相对定位：隐藏 radio(.mode-input) 是 absolute，没有定位祖先时会
     飘到文档底部，label 点击聚焦触发 scrollIntoView，页面瞬间"飞"到底 */
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 0;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--app-border);
  background: var(--app-hover-bg, transparent);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s, box-shadow 0.15s;
}
.mode-card:hover {
  border-color: rgba(var(--app-accent-1-rgb), 0.45);
}
.mode-card.on {
  border-color: rgba(var(--app-accent-1-rgb), 0.55);
  background: var(--app-chip-active-soft);
  box-shadow: 0 0 0 1px rgba(var(--app-accent-1-rgb), 0.12);
}
/* 原生 radio 视觉隐藏：label 点击切换，样式层 .mode-dot 表达选中态 */
.mode-input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}
.mode-dot {
  flex: none;
  width: 14px;
  height: 14px;
  margin-top: 2px;
  border-radius: 50%;
  border: 1.5px solid var(--app-text-secondary);
  box-sizing: border-box;
  position: relative;
}
.mode-card.on .mode-dot {
  border-color: rgb(var(--app-accent-1-rgb));
}
.mode-card.on .mode-dot::after {
  content: "";
  position: absolute;
  inset: 2.5px;
  border-radius: 50%;
  background: rgb(var(--app-accent-1-rgb));
}
.adv-switch-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.adv-switch-name {
  font-size: 13px;
  font-weight: 650;
  color: var(--app-text-heading);
  line-height: 1.3;
}
.adv-switch-desc {
  font-size: 11px;
  color: var(--app-text-secondary);
  line-height: 1.35;
}
/* 仅字幕模式提示块：得到什么/不做什么，选中即见 */
.adv-mode-hint {
  margin: 0;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px dashed var(--app-border);
  background: var(--app-hover-bg, transparent);
  font-size: 11.5px;
  color: var(--app-text-secondary);
  line-height: 1.55;
}
/* 输出素材块 */
.adv-output-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.adv-field-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--app-text);
}
.adv-output-group {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.adv-output-item {
  margin: 0 !important;
  border-radius: 8px !important;
  height: auto !important;
  padding: 8px 12px !important;
}
.adv-output-item :deep(.el-checkbox__label) {
  font-size: 12px;
  font-weight: 550;
  color: var(--app-text);
  padding-left: 6px;
}
.adv-output-hint {
  margin: 0;
  font-size: 11px;
  color: var(--app-text-secondary);
  line-height: 1.4;
}
</style>
