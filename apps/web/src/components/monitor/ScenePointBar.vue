<script setup lang="ts">
// WEB-R2 generic scene target (V2.1 point) selection bar. Selecting a scene point is a display
// fact only: navigation to it needs a vehicle-loaded scene AND the server's navigate_to_point
// decision — publishing a scene is never a motion authorisation, so the reason stays visible.
import type { ServerPoint } from '@/lib/scene-api'
defineProps<{ point: ServerPoint; disabledReason: string }>()
defineEmits<{ cancel: [] }>()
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
      <small>{{ disabledReason }}</small>
    </div>
    <t-button disabled>前往该点</t-button><button class="text-button" @click="$emit('cancel')">取消</button>
  </div>
</template>
