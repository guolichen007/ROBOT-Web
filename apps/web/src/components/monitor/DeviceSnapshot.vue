<script setup lang="ts">
import { computed } from 'vue'
import { robotModeLabel, streamStateLabel, supportStateLabel, taskTypeLabel } from '@/lib/ui-labels'
import { previewAlarmLabel, previewAlarmValueText, type PreviewAlarmEntry } from '@/lib/measurements'
import type { RobotState, StreamInfo, Task } from '@/types'

const props = defineProps<{ robot?: RobotState; task?: Task; stream?: StreamInfo; freshness: string }>()
const freshnessClass = computed(() => {
  if (props.freshness.includes('实时')) return 'ok'
  if (props.freshness.includes('延迟')) return 'warn'
  return 'danger'
})

// G1-R1：V1 只读设备（未接入底盘）在线时不得显示"待命"——只读监测语义。
const v1ReadonlyMonitoring = computed(
  () =>
    props.robot?.agent_protocol === 'VEHICLE_AGENT_V1' &&
    props.robot?.agent_state?.status?.programs?.chassis !== true,
)
const mode = computed(() => {
  if (props.robot?.estop_active) return robotModeLabel('ESTOP')
  if (props.task?.type === 'EXTINGUISH') return robotModeLabel('EXTINGUISHING')
  if (props.task?.type === 'RETURN_DOCK') return robotModeLabel('RETURNING')
  if (props.task) return robotModeLabel('PATROLLING')
  if (props.robot?.online_state === 'ONLINE' && v1ReadonlyMonitoring.value) return '只读监测'
  return robotModeLabel(props.robot?.online_state === 'ONLINE' ? 'IDLE' : undefined)
})
const rightDetection = computed(() => {
  const profile = props.robot?.sensor_profiles?.find((p) => p.nominal_side?.toUpperCase() === 'RIGHT')
  if (!profile) return '未接入'
  return supportStateLabel(profile.support_state)
})
// W3 §6.1: 阈值提示只读展示——服务端权威触发（严格 >），前端不自行判断、不触发任何动作
const preview = (key: 'battery' | 'smoke' | 'temperature'): PreviewAlarmEntry | undefined =>
  props.robot?.preview_alarms?.[key] as PreviewAlarmEntry | undefined
const hintOf = (key: 'battery' | 'smoke' | 'temperature') => previewAlarmLabel(preview(key))
const rows = computed(() => [
  { label: '机器人编号', value: props.robot?.vehicle_id || '--' },
  { label: '当前模式', value: mode.value },
  { label: '当前任务', value: props.task ? taskTypeLabel(props.task.type) : '空闲' },
  { label: '任务编号', value: props.task?.task_code || '--' },
  { label: '右侧检测', value: rightDetection.value },
  { label: '视频状态', value: streamStateLabel(props.stream?.state) },
  {
    label: '电量',
    value: previewAlarmValueText(preview('battery')),
    hint: hintOf('battery'),
    basis: preview('battery')?.basis,
  },
  {
    label: '烟雾',
    value: previewAlarmValueText(preview('smoke')),
    hint: hintOf('smoke'),
    basis: preview('smoke')?.basis,
  },
  {
    label: '温度',
    value: previewAlarmValueText(preview('temperature')),
    hint: hintOf('temperature'),
    basis: preview('temperature')?.basis,
  },
])
const BASIS_TEXT: Record<string, string> = {
  LIVE: '实时',
  STALE: '陈旧',
  NOT_CONNECTED: '未连接',
  ERROR: '错误',
  UNSUPPORTED: '不支持',
  UNKNOWN: '未知',
  NO_CHANNEL: '无通道',
  NO_VERIFIED_SOURCE: '无已验证来源',
  UNVERIFIED_UNIT: '单位待验证',
}
</script>

<template>
  <section class="panel device-snapshot">
    <div class="ds-head">
      <span>设备快照</span>
      <small :class="freshnessClass">● {{ freshness }}</small>
    </div>
    <dl class="ds-grid">
      <div v-for="row in rows" :key="row.label" :data-testid="`ds-${row.label}`">
        <dt>{{ row.label }}</dt>
        <dd>
          {{ row.value }}
          <small v-if="'basis' in row && row.basis && !row.hint" class="ds-basis" data-testid="ds-basis">{{
            BASIS_TEXT[row.basis] || row.basis
          }}</small>
          <small v-if="'hint' in row && row.hint" class="ds-hint" data-testid="ds-hint">{{ row.hint }}</small>
        </dd>
      </div>
    </dl>
  </section>
</template>

<style scoped>
.ds-hint {
  display: block;
  color: #b42323;
  font-weight: 600;
}
.ds-basis {
  display: block;
  color: var(--yd-text-3);
  font-weight: 400;
}
</style>
