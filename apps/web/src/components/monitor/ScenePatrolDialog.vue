<script setup lang="ts">
// WEB-R3 开始巡检 confirmation: the operator picks a route of the CURRENT scene version and sees
// the server admission before confirming. Nothing is chosen by legacy plan names.
import { computed, ref, watch } from 'vue'
import type { MissionAdmission, ServerScene } from '@/lib/scene-api'
import { reasonCodeLabel } from '@/lib/ui-labels'
const props = defineProps<{
  scene: ServerScene
  vehicleId: string
  admission: MissionAdmission | null
  busy?: boolean
}>()
const emit = defineEmits<{ close: []; confirm: [routeId: string] }>()
// WEB-R4 P1-03: per route, what the executor cannot honour (corridor, closed loop) — such a route
// is shown with its reason and cannot be confirmed (never silently ignored)
const routeReasons = (id: string): string[] =>
  props.admission?.routes?.find((r) => r.route_id === id)?.reasons ?? []
const firstExecutable = () =>
  props.scene.routes.find((r) => !routeReasons(r.route_id).length)?.route_id ??
  props.scene.routes[0]?.route_id ??
  ''
const routeId = ref(firstExecutable())
watch(
  () => props.scene.scene_id,
  () => (routeId.value = firstExecutable()),
)
const selectedRouteReasons = computed(() => routeReasons(routeId.value).map((c) => reasonCodeLabel(c) || c))
const route = computed(() => props.scene.routes.find((r) => r.route_id === routeId.value))
const stops = computed(() => route.value?.points.filter((p) => p.arrival === 'STOP').length ?? 0)
const entry = computed(() => props.admission?.actions.patrol_start)
const reasons = computed(() =>
  (entry.value?.reasons ?? ['ADMISSION_UNKNOWN']).map((c) => reasonCodeLabel(c.split(':').pop()) || c),
)
const code = (id: string) => props.scene.points.find((p) => p.point_id === id)?.code ?? '?'
</script>
<template>
  <div
    class="scene-dialog-backdrop"
    role="dialog"
    aria-modal="true"
    aria-label="开始巡检"
    data-testid="patrol-dialog"
  >
    <section class="scene-dialog">
      <h3>开始巡检</h3>
      <dl>
        <dt>执行车辆</dt>
        <dd>{{ vehicleId }}</dd>
        <dt>导航地图</dt>
        <dd>{{ scene.map_code }}</dd>
        <dt>场景版本</dt>
        <dd>
          {{ scene.version }} · rev {{ scene.revision }} ·
          {{ scene.status === 'PUBLISHED' ? '已发布' : scene.status === 'DRAFT' ? '草稿预览' : '已归档' }}
        </dd>
        <dt>巡检路线</dt>
        <dd>
          <select v-model="routeId" data-testid="patrol-route">
            <option
              v-for="r in scene.routes"
              :key="r.route_id"
              :value="r.route_id"
              :disabled="routeReasons(r.route_id).length > 0"
            >
              {{ r.code }}{{ r.closed ? '（闭合·单圈）' : ''
              }}{{ routeReasons(r.route_id).length ? ' · 不可执行' : '' }}
            </option>
          </select>
        </dd>
      </dl>
      <p v-if="route" class="meta" data-testid="patrol-route-summary">
        {{ route.points.length }} 个航点 · {{ stops }} 停靠 / {{ route.points.length - stops }} 经过 ·
        {{ code(route.points[0]?.point_id) }} → {{ code(route.points[route.points.length - 1]?.point_id) }} ·
        <template v-if="route.closed"
          >完成一圈后回到起点 {{ code(route.points[0]?.point_id) }} 停靠并结束 ·
        </template>
        实际可通行性待车端验证
      </p>
      <p v-if="selectedRouteReasons.length" class="warn" data-testid="patrol-route-reasons">
        该路线当前执行器不能执行：{{ selectedRouteReasons.join('、') }}
      </p>
      <p v-if="!entry?.allowed" class="warn" data-testid="patrol-reasons">
        当前不满足任务创建资格：{{ [...new Set(reasons)].join('、') }}
      </p>
      <footer>
        <button type="button" class="text-button" @click="emit('close')">取消</button>
        <t-button
          :disabled="!entry?.allowed || !route || busy || selectedRouteReasons.length > 0"
          data-testid="patrol-confirm"
          @click="emit('confirm', routeId)"
          >确认开始巡检</t-button
        >
      </footer>
    </section>
  </div>
</template>
<style scoped>
.scene-dialog-backdrop {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: grid;
  place-items: center;
  background: rgba(20, 34, 60, 0.32);
}
.scene-dialog {
  width: min(460px, 92vw);
  padding: 18px 20px;
  border-radius: var(--yd-radius-lg);
  background: #fff;
  box-shadow: var(--yd-shadow-md);
}
.scene-dialog h3 {
  margin: 0 0 12px;
  font-size: 16px;
}
.scene-dialog dl {
  display: grid;
  grid-template-columns: 80px 1fr;
  gap: 6px 10px;
  margin: 0;
  font-size: 13px;
}
.scene-dialog dt {
  color: var(--yd-text-3);
}
.scene-dialog .meta {
  font-size: 12px;
  color: var(--yd-text-2);
}
.scene-dialog .warn {
  padding: 8px 10px;
  border-radius: 6px;
  font-size: 12px;
  color: #9a5a00;
  background: var(--yd-warning-soft);
}
.scene-dialog footer {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  margin-top: 14px;
}
</style>
