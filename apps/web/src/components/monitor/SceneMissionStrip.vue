<script setup lang="ts">
// WEB-R3 active scene mission (server task record only). Status / phase come from the platform's
// persisted task and the executor's feedback; a vehicle SUCCEEDED claim stays "待终态确认" until
// the platform confirms it with its own evidence. Pause / resume are not wired on the SIM executor
// contract: shown as unavailable with the reason, never emulated with another command.
// WEB-R4 P1-02: NEEDS_REVIEW (reboot interruption, terminal confirmation timeout, unconfirmed
// cancel) is shown with its reason and can only be closed through the controlled disposition
// (operator note + explicit on-site confirmation; the server additionally requires its own
// 3-frame stillness evidence and records the mission as FAILED, never as a success).
import { computed, ref } from 'vue'
import type { Task } from '@/types'
import { reasonCodeLabel } from '@/lib/ui-labels'
const props = defineProps<{
  task: Task
  busy?: boolean
  canCancel: boolean
  canDispose?: boolean
  linkLost?: boolean
}>()
const emit = defineEmits<{ cancel: []; dispose: [note: string] }>()
const KIND: Record<string, string> = {
  PATROL: '巡检',
  NAVIGATE_TO_POINT: '目标导航',
  RETURN_HOME: '返航',
}
const STATUS: Record<string, string> = {
  QUEUED: '已提交 · 等待执行器接受',
  ACCEPTED: '执行器已接受',
  EXECUTING: '执行中',
  NEEDS_REVIEW: '待人工核实',
  SUCCEEDED: '已完成（平台已确认）',
  FAILED: '失败',
  CANCELLED: '已取消',
}
const REVIEW: Record<string, string> = {
  INTERRUPTED_REBOOT: '车辆已重启，原任务中断；车辆是否停止未知',
  CONFIRM_TIMEOUT: '车端报告完成，但平台未能在时限内确认终态',
  CANCEL_UNCONFIRMED: '已请求取消，执行器未在时限内确认',
  TERMINAL_STOP_UNVERIFIED: '执行器报告结束，但平台尚未取得车辆静止证据',
  EXPIRED_UNCLAIMED_UNVERIFIED: '任务过期未被领取，平台尚未取得车辆静止证据',
}
const params = computed(() => (props.task.parameters_json || {}) as Record<string, unknown>)
const v21 = computed(() => (params.value.v21 || {}) as Record<string, unknown>)
// W2 §4.1: 业务策略由服务端按 mission_kind 固定（mission_view.mission_policy 权威投影）；
// 此处仅为展示映射，前端不发送 policy，也不能凭展示修改服务端语义。
const POLICY_BY_KIND: Record<string, string> = {
  PATROL: 'FOLLOW_ROUTE_STOP',
  NAVIGATE_TO_POINT: 'GOAL_NAV_AVOID',
  RETURN_HOME: 'RETURN_ROUTE_STOP',
}
const POLICY_LABEL: Record<string, string> = {
  FOLLOW_ROUTE_STOP: '固定路线 · 遇障刹停等待（不绕行）',
  GOAL_NAV_AVOID: '目标导航 · 合规避障重规划',
  RETURN_ROUTE_STOP: '返航 · 验证线路停障',
}
const policyLabel = computed(() => {
  const pol = POLICY_BY_KIND[String(params.value.mission_kind)]
  return pol ? POLICY_LABEL[pol] : null
})
const review = computed(() => (params.value.review || null) as Record<string, unknown> | null)
const inReview = computed(() => props.task.status === 'NEEDS_REVIEW')
const phaseLabel = computed(() => {
  const phase = props.task.phase
  if (inReview.value) return REVIEW[phase] || phase
  if (phase === 'SUCCEEDED_UNCONFIRMED') return '车端报告完成 · 待平台终态确认'
  if (phase === 'WAITING_OBSTACLE') return '等待障碍'
  if (phase === 'PAUSED') return '车端暂停'
  return ''
})
const lastConfirm = computed(() => {
  const code = String(review.value?.last_confirm_code || params.value.confirm_code || '')
  return code && code !== 'OK' ? reasonCodeLabel(code) || code : ''
})
const disposeOpen = ref(false)
const note = ref('')
const inspected = ref(false)
function submitDispose() {
  if (note.value.trim().length < 4 || !inspected.value) return
  emit('dispose', note.value.trim())
  disposeOpen.value = false
}
</script>
<template>
  <div class="scene-mission-strip" data-testid="scene-mission-strip" :data-status="task.status">
    <strong>{{ KIND[String(params.mission_kind)] || '场景任务' }} {{ task.task_code }}</strong>
    <span data-testid="scene-mission-status" :class="{ review: inReview }">{{
      STATUS[task.status] || task.status
    }}</span>
    <span v-if="phaseLabel" class="phase" data-testid="scene-mission-phase">{{ phaseLabel }}</span>
    <span v-if="policyLabel" data-testid="scene-mission-policy">策略：{{ policyLabel }}</span>
    <span v-if="lastConfirm && (inReview || task.phase === 'SUCCEEDED_UNCONFIRMED')" class="phase"
      >未确认原因：{{ lastConfirm }}</span
    >
    <span v-if="v21.waypoint_total">航点 {{ v21.waypoint_index ?? '—' }} / {{ v21.waypoint_total }}</span>
    <span v-if="params.cancel_requested_at && !inReview" class="phase">已请求取消 · 等待执行器回执</span>
    <span v-if="linkLost" class="phase" data-testid="scene-mission-link-lost"
      >执行器链路中断 · 任务状态不再更新，不视为正常执行</span
    >
    <small>执行器：{{ params.executor === 'SIM_EXECUTOR' ? 'SIM 模拟执行器（非 Gazebo）' : '未知' }}</small>
    <small>暂停/恢复：SIM 合同未接入</small>
    <span class="actions">
      <button
        v-if="!inReview"
        type="button"
        class="text-button"
        data-testid="scene-mission-cancel"
        :disabled="!canCancel || busy || Boolean(params.cancel_requested_at)"
        :title="canCancel ? '' : '当前账号无停止/取消权限'"
        @click="$emit('cancel')"
      >
        取消任务
      </button>
      <button
        v-if="inReview"
        type="button"
        class="text-button"
        data-testid="scene-mission-dispose-open"
        :disabled="!canDispose || busy"
        :title="canDispose ? '' : '需要调度员及以上权限'"
        @click="disposeOpen = !disposeOpen"
      >
        人工核实处置
      </button>
    </span>
    <form
      v-if="disposeOpen && inReview"
      class="dispose"
      data-testid="scene-mission-dispose"
      @submit.prevent="submitDispose"
    >
      <input
        v-model="note"
        maxlength="400"
        placeholder="核实情况（至少 4 个字）"
        data-testid="dispose-note"
      />
      <label
        ><input v-model="inspected" type="checkbox" data-testid="dispose-inspected" />
        已现场/视频确认车辆状态</label
      >
      <small>平台还将核验连续 3 帧静止证据；关闭结果记为失败，不视为成功</small>
      <button
        type="submit"
        class="text-button"
        data-testid="dispose-submit"
        :disabled="busy || note.trim().length < 4 || !inspected"
      >
        确认关闭任务
      </button>
    </form>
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
.scene-mission-strip[data-status='NEEDS_REVIEW'] {
  background: #fff4e5;
}
.scene-mission-strip strong {
  color: var(--yd-text);
}
.scene-mission-strip .phase {
  color: #9a5a00;
}
.scene-mission-strip .review {
  color: #9a5a00;
  font-weight: 600;
}
.scene-mission-strip .actions {
  margin-left: auto;
}
.dispose {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  width: 100%;
}
.dispose input[type='text'],
.dispose input:not([type]) {
  min-width: 240px;
  padding: 3px 6px;
  border: 1px solid var(--yd-border);
  border-radius: 4px;
}
</style>
