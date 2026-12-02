<script setup lang="ts">
// WEB-R3 generic scene target (V2.1 point) bar. "前往该点" is enabled only by the SERVER scene
// admission (published + loaded/confirmed + identity MATCH + pose LIVE + readiness, SIM only);
// otherwise the server reasons stay visible. A HOME point offers the return-home flow instead.
// R002 DAY06-A6 §A1: FIRE_OPERATION points additionally show the server-authoritative 1 m
// operation precheck (nominal 1 m / planned boundary gap / measured fields stay null /
// PENDING_VERIFICATION) — display only, "导航预览" never sends motion.
import { computed } from 'vue'
import type { OperationAdvisory, ServerPoint } from '@/lib/scene-api'
const props = defineProps<{
  point: ServerPoint
  canNavigate: boolean
  disabledReason: string
  busy?: boolean
  /** A1：服务端权威预检（FIRE_OPERATION 才有；null = 加载中/失败，不伪造数值） */
  operation?: OperationAdvisory | null
}>()
defineEmits<{ cancel: []; navigate: [] }>()
const KIND: Record<string, string> = {
  INSPECTION: '巡检点',
  FIRE_OPERATION: '消防作业点',
  RETURN_HOME: 'HOME',
  WAITING: '等待点',
  TRANSIT: '过渡点',
}
const SOURCE: Record<string, string> = {
  MANUAL_INPUT: '精确输入/建议编辑',
  MAP_CLICK: '地图放置',
  VEHICLE_POSE: '当前位置示教',
}
const isFireOp = computed(() => props.point.kind === 'FIRE_OPERATION')
const fmt = (v: number | null | undefined) => (v == null ? 'null' : `${v.toFixed(3)} m`)
</script>
<template>
  <div class="map-selection-bar scene-point-bar" data-testid="scene-point-bar">
    <div>
      <strong>已选择 {{ KIND[point.kind] || point.kind }} {{ point.code }}</strong
      ><span
        >x {{ point.x.toFixed(3) }} m · y {{ point.y.toFixed(3) }} m · 朝向
        {{ ((point.yaw * 180) / Math.PI).toFixed(1) }}°</span
      >
    </div>
    <div v-if="isFireOp && operation" class="op-info num" data-testid="scene-point-op">
      <small>
        名义净距 {{ operation.gaps.nominal_gap_m.toFixed(2) }} m · 计划边界距离
        {{
          operation.gaps.planned_gap_to_slot_boundary_m == null
            ? '—'
            : operation.gaps.planned_gap_to_slot_boundary_m.toFixed(3) + ' m'
        }}
        · 实测 {{ fmt(operation.gaps.measured_gap_m) }} · 最小验证
        {{ fmt(operation.gaps.minimum_verified_gap_m) }}
      </small>
      <small>
        现场验证：{{ operation.verification.status }}（
        {{ operation.verification.safe_to_deploy ? '可安全展开' : '不显示可安全展开' }}） · 来源
        {{ SOURCE[point.taught_from] || point.taught_from }} · 地图
        {{ operation.map_identity.map_code || '?' }}/{{ operation.map_identity.map_version }}
      </small>
      <small v-if="operation.checks.filter((c) => c.level === 'error').length" class="op-errors">
        预检 error：{{
          operation.checks
            .filter((c) => c.level === 'error')
            .map((c) => c.code)
            .join('、')
        }}
      </small>
      <small>门帘带为候选预览（{{ operation.envelope.door_band_candidate ? 'CANDIDATE' : '实测' }}）</small>
    </div>
    <div v-else-if="isFireOp" class="op-info" data-testid="scene-point-op-loading">
      <small>1 m 作业预检加载中…（规划值，现场验证前不显示可安全展开）</small>
    </div>
    <div>
      <small v-if="!canNavigate" data-testid="scene-point-reason">{{ disabledReason }}</small>
      <small v-else>可通行性由车端导航验证；Web 只提交业务目标（导航预览 ≠ 发运动）</small>
    </div>
    <t-button :disabled="!canNavigate || busy" data-testid="scene-point-go" @click="$emit('navigate')">{{
      point.kind === 'RETURN_HOME' ? '返航到 HOME' : '前往该点'
    }}</t-button
    ><button class="text-button" @click="$emit('cancel')">取消</button>
  </div>
</template>

<style scoped>
.op-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  border-left: 3px solid var(--yd-warning);
  background: var(--yd-warning-soft);
  border-radius: 4px;
}
.op-info small {
  line-height: 1.5;
}
.op-errors {
  color: var(--yd-danger);
  font-weight: 600;
}
</style>
