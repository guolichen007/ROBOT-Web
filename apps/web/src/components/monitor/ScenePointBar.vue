<script setup lang="ts">
// WEB-R3 generic scene target (V2.1 point) bar. "前往该点" is enabled only by the SERVER scene
// admission (published + loaded/confirmed + identity MATCH + pose LIVE + readiness, SIM only);
// otherwise the server reasons stay visible. A HOME point offers the return-home flow instead.
import type { ServerPoint } from '@/lib/scene-api'
defineProps<{ point: ServerPoint; canNavigate: boolean; disabledReason: string; busy?: boolean }>()
defineEmits<{ cancel: []; navigate: [] }>()
const KIND: Record<string, string> = {
  INSPECTION: '巡检点',
  FIRE_OPERATION: '消防作业点',
  RETURN_HOME: 'HOME',
  WAITING: '等待点',
  TRANSIT: '过渡点',
}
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
    <div>
      <small v-if="!canNavigate" data-testid="scene-point-reason">{{ disabledReason }}</small>
      <small v-else>可通行性由车端导航验证；Web 只提交业务目标</small>
    </div>
    <t-button :disabled="!canNavigate || busy" data-testid="scene-point-go" @click="$emit('navigate')">{{
      point.kind === 'RETURN_HOME' ? '返航到 HOME' : '前往该点'
    }}</t-button
    ><button class="text-button" @click="$emit('cancel')">取消</button>
  </div>
</template>
