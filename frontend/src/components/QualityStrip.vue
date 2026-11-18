<script setup>
import { computed } from 'vue'
import { AlertTriangle, CircleAlert } from 'lucide-vue-next'
import { buildQualityStrip } from '../utils/qualityStatus'

const props = defineProps({
  job: { type: Object, default: null },
})
const emit = defineEmits(['action'])

const strip = computed(() => buildQualityStrip(props.job))
const icon = computed(() => (strip.value.tone === 'error' ? CircleAlert : AlertTriangle))
</script>

<template>
  <div
    v-if="strip.visible"
    class="quality-strip"
    :class="`quality-strip--${strip.tone}`"
    role="status"
    aria-live="polite"
  >
    <el-icon class="quality-strip__icon"><component :is="icon" /></el-icon>
    <span class="quality-strip__text">{{ strip.text }}</span>
    <el-button
      v-if="strip.action"
      class="quality-strip__action"
      link
      type="primary"
      @click="emit('action', strip.action)"
    >
      {{ strip.actionLabel }}
    </el-button>
    <span v-else-if="strip.hint" class="quality-strip__hint">{{ strip.hint }}</span>
    <el-popover
      v-if="strip.details.length"
      placement="bottom-start"
      trigger="hover"
      :width="360"
    >
      <template #reference>
        <span class="quality-strip__more">详情</span>
      </template>
      <ul class="quality-strip__list">
        <li v-for="(detail, index) in strip.details" :key="index">{{ detail }}</li>
      </ul>
    </el-popover>
  </div>
</template>

<style scoped>
.quality-strip {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  margin-bottom: 12px;
  border-radius: 6px;
  border: 1px solid var(--app-border);
  background: var(--app-surface-variant, var(--app-surface));
  font-size: 13px;
  color: var(--app-text-secondary);
}
.quality-strip--warn {
  border-color: color-mix(in srgb, var(--app-warning, #b8860b) 45%, var(--app-border));
}
.quality-strip--error {
  border-color: color-mix(in srgb, var(--app-danger, #c0392b) 45%, var(--app-border));
}
.quality-strip__icon {
  color: var(--app-warning, #b8860b);
  font-size: 15px;
  flex: none;
}
.quality-strip--error .quality-strip__icon {
  color: var(--app-danger, #c0392b);
}
.quality-strip__text {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.quality-strip__action,
.quality-strip__more {
  flex: none;
  font-size: 13px;
}
.quality-strip__more {
  cursor: help;
  color: var(--app-text-tertiary, var(--app-text-secondary));
}
.quality-strip__hint {
  flex: none;
  color: var(--app-text-tertiary, var(--app-text-secondary));
}
.quality-strip__list {
  margin: 0;
  padding-left: 18px;
  line-height: 1.7;
}
</style>
