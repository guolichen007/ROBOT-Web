<script setup lang="ts">
// W1 §5.3: V2 parking-slot bar. Clicking a slot on the map ONLY selects/previews it — no motion
// is ever sent from a slot click. The bar lists the same-version points associated with the slot
// (INSPECTION / FIRE_OPERATION are navigation targets); picking one opens the normal point bar,
// which is the single confirmation path before any mission is submitted.
import { computed } from 'vue'
import type { ServerPoint, ServerSlot } from '@/lib/scene-api'

const props = defineProps<{
  /** named parkingSlot: the plain `slot` prop would trip vue/no-deprecated-slot-attribute */
  parkingSlot: ServerSlot
  points: ServerPoint[]
  busy?: boolean
  /** W1: the editor entry needs map.edit; it never auto-creates a target */
  canEdit?: boolean
}>()
defineEmits<{ cancel: []; pick: [pointId: string]; edit: [] }>()

const KIND: Record<string, string> = {
  INSPECTION: '巡检点',
  FIRE_OPERATION: '消防作业点',
  RETURN_HOME: 'HOME',
  WAITING: '等待点',
  TRANSIT: '过渡点',
}
const targets = computed(() =>
  props.points.filter((p) => p.kind === 'INSPECTION' || p.kind === 'FIRE_OPERATION'),
)
const others = computed(() => props.points.filter((p) => !targets.value.includes(p)))
</script>

<template>
  <div class="map-selection-bar scene-slot-bar" data-testid="scene-slot-bar">
    <div class="scene-slot-head">
      <strong>车位 {{ parkingSlot.code }}</strong>
      <span v-if="!parkingSlot.enabled" class="slot-disabled-flag" data-testid="scene-slot-disabled"
        >已停用 · 不可作为任务目标</span
      >
      <span class="num"
        >{{ parkingSlot.polygon.length }} 顶点 · 中心 ({{ parkingSlot.center_x.toFixed(2) }},
        {{ parkingSlot.center_y.toFixed(2) }})</span
      >
    </div>
    <div v-if="targets.length" class="scene-slot-targets" data-testid="scene-slot-targets">
      <small>关联目标（选择后仍需在点位栏二次确认；点击不发送任何运动）：</small>
      <button
        v-for="p in targets"
        :key="p.point_id"
        type="button"
        class="slot-target"
        :data-testid="`scene-slot-target-${p.code}`"
        :disabled="busy"
        @click="$emit('pick', p.point_id)"
      >
        <b>{{ p.code }}</b> {{ KIND[p.kind] || p.kind }}
      </button>
    </div>
    <div v-else class="scene-slot-empty" data-testid="scene-slot-no-targets">
      <small>未配置检测/作业点：该车位不能作为导航目标（不取最近点、不默认车位中心）</small>
    </div>
    <div v-if="others.length" class="num">
      其他关联点位：{{ others.map((p) => `${p.code}(${KIND[p.kind] || p.kind})`).join('、') }}
    </div>
    <div class="scene-slot-actions">
      <button
        v-if="canEdit"
        type="button"
        class="text-button"
        data-testid="scene-slot-edit"
        @click="$emit('edit')"
      >
        编辑车位
      </button>
      <button type="button" class="text-button" data-testid="scene-slot-cancel" @click="$emit('cancel')">
        取消选择
      </button>
    </div>
  </div>
</template>

<style scoped>
.scene-slot-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.scene-slot-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.scene-slot-head strong {
  font-size: 15px;
}
.slot-disabled-flag {
  color: var(--yd-danger);
  font-size: 12px;
}
.scene-slot-targets {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.slot-target {
  padding: 4px 10px;
  border: 1px solid var(--yd-primary);
  border-radius: var(--yd-radius-sm);
  background: var(--yd-primary-soft);
  color: var(--yd-primary);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.slot-target:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.scene-slot-empty {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--yd-text-2);
}
.scene-slot-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}
.num {
  font-variant-numeric: tabular-nums;
  color: var(--yd-text-2);
  font-size: 12px;
}
</style>
