<script setup lang="ts">
// W2-V: SIM 语音事件投影展示（不是车载扬声器验证）。
// 真正车载播报由车端本地状态驱动；浏览器“试听”仅为预览，不控制车辆。
import { VOICE_TEXT, type VoiceCode } from '@/lib/voice-profile'

defineProps<{
  code: VoiceCode | null
  phase: string | null
}>()
defineEmits<{ audition: [code: VoiceCode] }>()
const PHASE_LABEL: Record<string, string> = {
  EXECUTING: '运行中',
  WAITING_OBSTACLE: '遇障停止等待',
  REPLANNING: '重规划中',
  PAUSED: '已暂停',
}
</script>

<template>
  <div class="voice-chip" data-testid="voice-status-chip">
    <template v-if="code">
      <span class="voice-code" :data-code="code">{{ code }}</span>
      <span class="voice-text">{{ VOICE_TEXT[code] }}</span>
      <button
        type="button"
        class="voice-audition"
        data-testid="voice-audition"
        :title="'试听（浏览器预览，不代表车载扬声器已验证）'"
        @click="$emit('audition', code)"
      >
        试听
      </button>
    </template>
    <template v-else>
      <span class="voice-off" data-testid="voice-off"
        >车载播报：{{ phase ? PHASE_LABEL[phase] || phase : '无有效任务' }} · 无投影事件</span
      >
    </template>
    <small>模拟投影 · 车载实播待车端合同</small>
  </div>
</template>

<style scoped>
.voice-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 4px 10px;
  border: 1px solid var(--yd-border);
  border-radius: var(--yd-radius-sm);
  background: var(--yd-surface);
  font-size: 12px;
}
.voice-code {
  font-weight: 700;
  padding: 0 6px;
  border-radius: 4px;
  background: var(--yd-primary-soft);
  color: var(--yd-primary);
}
.voice-text {
  color: var(--yd-text);
}
.voice-off {
  color: var(--yd-text-3);
}
.voice-audition {
  border: 1px solid var(--yd-border-strong);
  border-radius: 4px;
  background: none;
  color: var(--yd-primary);
  cursor: pointer;
  font: inherit;
  font-size: 12px;
}
.voice-chip small {
  color: var(--yd-text-3);
}
</style>
