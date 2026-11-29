<script setup lang="ts">
// WEB-R3 active scene mission (server task record only). Status / phase come from the platform's
// persisted task and the executor's feedback; a vehicle SUCCEEDED claim stays "待终态确认" until
// the platform confirms it with its own pose. Pause / resume are not wired on the SIM executor
// contract: shown as unavailable with the reason, never emulated with another command.
import { computed } from 'vue'
import type { Task } from '@/types'
const props = defineProps<{ task: Task; busy?: boolean; canCancel: boolean }>()
defineEmits<{ cancel: [] }>()
const KIND: Record<string, string> = {
  PATROL: '巡检',
  NAVIGATE_TO_POINT: '目标导航',
  RETURN_HOME: '返航',
}
const STATUS: Record<string, string> = {
  QUEUED: '已提交 · 等待执行器接受',
  ACCEPTED: '执行器已接受',
  EXECUTING: '执行中',
  SUCCEEDED: '已完成（平台已确认）',
  FAILED: '失败',
  CANCELLED: '已取消',
}
const params = computed(() => (props.task.parameters_json || {}) as Record<string, unknown>)
const v21 = computed(() => (params.value.v21 || {}) as Record<string, unknown>)
const phaseLabel = computed(() => {
  const phase = props.task.phase
  if (phase === 'SUCCEEDED_UNCONFIRMED') return '车端报告完成 · 待平台终态确认'
  if (phase === 'WAITING_OBSTACLE') return '等待障碍'
  if (phase === 'PAUSED') return '车端暂停'
  return ''
})
</script>
<template>
  <div class="scene-mission-strip" data-testid="scene-mission-strip" :data-status="task.status">
    <strong>{{ KIND[String(params.mission_kind)] || '场景任务' }} {{ task.task_code }}</strong>
    <span data-testid="scene-mission-status">{{ STATUS[task.status] || task.status }}</span>
    <span v-if="phaseLabel" class="phase">{{ phaseLabel }}</span>
    <span v-if="v21.waypoint_total">航点 {{ v21.waypoint_index ?? '—' }} / {{ v21.waypoint_total }}</span>
    <span v-if="params.cancel_requested_at" class="phase">已请求取消 · 等待执行器回执</span>
    <small>执行器：{{ params.executor === 'SIM_EXECUTOR' ? 'SIM 模拟执行器（非 Gazebo）' : '未知' }}</small>
    <small>暂停/恢复：SIM 合同未接入</small>
    <button
      type="button"
      class="text-button"
      data-testid="scene-mission-cancel"
      :disabled="!canCancel || busy || Boolean(params.cancel_requested_at)"
      @click="$emit('cancel')"
    >
      取消任务
    </button>
  </div>
</template>
<style scoped>
.scene-mission-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  padding: 6px 12px;
  border-top: 1px solid var(--yd-border);
  background: var(--yd-primary-soft);
  font-size: 12px;
  color: var(--yd-text-2);
}
.scene-mission-strip strong {
  color: var(--yd-text);
}
.scene-mission-strip .phase {
  color: #9a5a00;
}
.scene-mission-strip button {
  margin-left: auto;
}
</style>
