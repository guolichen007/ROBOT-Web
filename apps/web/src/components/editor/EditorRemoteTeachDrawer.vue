<script setup lang="ts">
/**
 * 地图编辑器 · 远程视频监控与实车遥控采点抽屉
 * - 双路视频：复用 VideoSurveillancePanel（RGB + 雷达深度图/红外热成像一键切换）
 * - 实时位姿：显示当前选中车辆的世界坐标 (x, y, yaw)、在线与定位状态，一键画布居中
 * - 远程遥控：复用 ManualControl（受 robot.control.manual 权限与服务端就绪态严格门控）
 * - 实车采点：远程遥控车辆行驶至目标车位/路口后，一键以车辆实时位姿设为巡检点/巡逻点/返航点/待命点
 */
import { computed, onMounted, ref } from 'vue'
import ManualControl from '@/components/ManualControl.vue'
import VideoSurveillancePanel from '@/components/monitor/VideoSurveillancePanel.vue'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'
import { trackUiClick } from '@/lib/ui-audit'
import type { PointKind } from '@/lib/scene-editor'
import type { RobotState, StreamInfo } from '@/types'

const props = defineProps<{
  vehicleId: string
  isDraft: boolean
  sceneId: string | null
  teachEligible?: boolean
}>()

const emit = defineEmits<{
  'update:vehicleId': [value: string]
  'focus-robot': [pose: { x: number; y: number; yaw: number }]
  'record-pose-point': [payload: { kind: PointKind; x: number; y: number; yaw: number; vehicleId: string }]
  'check-teach': [vehicleId: string]
  close: []
}>()

const auth = useAuthStore()
const monitor = useMonitorStore()
const controlNotice = ref('')
const controlTone = ref<'ok' | 'warn' | 'danger' | ''>('')

onMounted(() => {
  if (!monitor.snapshot.robots.length) {
    void monitor.start().catch(() => {})
  }
})

const vehicles = computed<RobotState[]>(() => monitor.snapshot.robots)

const selectedRobot = computed<RobotState | undefined>(() => {
  const id = props.vehicleId.trim()
  if (id) {
    const found = vehicles.value.find((r) => r.vehicle_id === id)
    if (found) return found
  }
  return monitor.robot ?? vehicles.value[0]
})

const selectedStreams = computed<StreamInfo[]>(() => {
  const r = selectedRobot.value
  if (!r) return []
  return monitor.snapshot.streams.filter((s) => s.robot_id === r.id)
})

const hasLivePose = computed(() => {
  const r = selectedRobot.value
  return Boolean(r && typeof r.x === 'number' && typeof r.y === 'number' && Number.isFinite(r.x) && Number.isFinite(r.y))
})

const yawDeg = computed(() => {
  const theta = selectedRobot.value?.theta ?? 0
  return ((theta * 180) / Math.PI).toFixed(1)
})

function onVehicleSelect(event: Event): void {
  const next = (event.target as HTMLSelectElement).value
  emit('update:vehicleId', next)
  if (next) monitor.selectRobot(next)
}

function onControlNotice(message: string, tone?: string): void {
  controlNotice.value = message
  controlTone.value = (tone as 'ok' | 'warn' | 'danger') || ''
}

function focusOnMap(): void {
  const r = selectedRobot.value
  if (!r || typeof r.x !== 'number' || typeof r.y !== 'number') return
  emit('focus-robot', { x: r.x, y: r.y, yaw: typeof r.theta === 'number' ? r.theta : 0 })
  trackUiClick('EDITOR_FOCUS_ROBOT', { target: r.vehicle_id, robotId: r.vehicle_id })
}

function recordPoint(kind: PointKind): void {
  const r = selectedRobot.value
  if (!r || typeof r.x !== 'number' || typeof r.y !== 'number' || !props.isDraft) return
  emit('record-pose-point', {
    kind,
    x: r.x,
    y: r.y,
    yaw: typeof r.theta === 'number' ? r.theta : 0,
    vehicleId: r.vehicle_id,
  })
  trackUiClick('EDITOR_TEACH_POSE_POINT', { target: `${r.vehicle_id}:${kind}`, robotId: r.vehicle_id, detail: { kind } })
}

const teachButtons: { kind: PointKind; label: string; desc: string }[] = [
  { kind: 'INSPECTION', label: '打巡检点', desc: '用于车位/路线巡检停靠' },
  { kind: 'TRANSIT', label: '打巡逻过渡点', desc: '用于路口/转弯引导' },
  { kind: 'RETURN_HOME', label: '设返航点', desc: '用于自动返航待命' },
  { kind: 'WAITING', label: '设待命点', desc: '用于安全等待区' },
]
</script>

<template>
  <aside class="editor-teach-drawer" data-testid="se-remote-teach-drawer" aria-label="远程视频与遥控采点">
    <header class="drawer-head">
      <div>
        <h2>远程视频与遥控采点</h2>
        <p class="drawer-sub">边看实时视频边遥控车辆到位，一键采集精准巡逻点</p>
      </div>
      <button type="button" class="drawer-close" data-testid="se-remote-teach-close" @click="emit('close')">
        收起
      </button>
    </header>

    <!-- 车辆选择与实时位姿卡 -->
    <section class="drawer-section">
      <div class="vehicle-pick-row">
        <label class="pick-label" for="se-drawer-vehicle">联动车辆</label>
        <select
          id="se-drawer-vehicle"
          class="pick-select"
          :value="selectedRobot?.vehicle_id ?? vehicleId"
          data-testid="se-drawer-vehicle-select"
          @change="onVehicleSelect"
        >
          <option v-if="!vehicles.length" value="">暂无已授权车辆</option>
          <option v-for="v in vehicles" :key="v.vehicle_id" :value="v.vehicle_id">
            {{ v.vehicle_id }} · {{ v.name }} ({{ v.online_state }})
          </option>
        </select>
        <button
          type="button"
          class="mini-btn"
          :disabled="!hasLivePose"
          data-testid="se-drawer-focus-robot"
          @click="focusOnMap"
        >
          地图居中
        </button>
      </div>

      <div v-if="selectedRobot" class="pose-telemetry" data-testid="se-drawer-pose">
        <span class="pose-chip" :class="selectedRobot.online_state === 'ONLINE' ? 'ok' : 'warn'">
          {{ selectedRobot.online_state }}
        </span>
        <span class="pose-chip">定位 {{ selectedRobot.localization_status || 'UNKNOWN' }}</span>
        <span class="pose-chip">电量 {{ Math.round(selectedRobot.battery ?? 0) }}%</span>
        <span class="pose-coords">
          X {{ typeof selectedRobot.x === 'number' ? selectedRobot.x.toFixed(2) : '--' }}m · Y
          {{ typeof selectedRobot.y === 'number' ? selectedRobot.y.toFixed(2) : '--' }}m · Yaw {{ yawDeg }}°
        </span>
      </div>
      <p v-else class="drawer-hint">当前账号下尚未连接车辆遥测，可继续在地图上人工标点。</p>
    </section>

    <!-- 双路实时视频：可见光 + 雷达深度/红外一键切换 -->
    <section class="drawer-section">
      <VideoSurveillancePanel :streams="selectedStreams" compact />
    </section>

    <!-- 一键实车采点 -->
    <section class="drawer-section" data-testid="se-drawer-teach-actions">
      <div class="section-head">
        <h3>以当前车辆位姿打点</h3>
        <button
          v-if="sceneId && selectedRobot"
          type="button"
          class="mini-btn"
          data-testid="se-drawer-check-teach"
          @click="emit('check-teach', selectedRobot.vehicle_id)"
        >
          校核车端资格
        </button>
      </div>
      <div class="teach-btn-grid">
        <button
          v-for="item in teachButtons"
          :key="item.kind"
          type="button"
          class="teach-action-btn"
          :disabled="!isDraft || !hasLivePose"
          :title="item.desc"
          :data-testid="`se-drawer-teach-${item.kind}`"
          @click="recordPoint(item.kind)"
        >
          <strong>{{ item.label }}</strong>
          <small>{{ item.desc }}</small>
        </button>
      </div>
      <p v-if="!isDraft" class="drawer-hint warn">当前为只读发布版本，请先点击「复制为新草稿」再采点。</p>
      <p v-else-if="teachEligible" class="drawer-hint ok">
        车端在线且地图校验和一致：可直接以实时位姿写入场景草稿（支持一步撤销）。
      </p>
      <p v-else class="drawer-hint">
        采点将使用当前遥测位姿写入草稿（支持撤销），正式上线前仍需保存并通过「发布前校验」。
      </p>
    </section>

    <!-- 远程遥控移动（严格权限与安全门控） -->
    <section class="drawer-section" data-testid="se-drawer-remote-control">
      <div class="section-head">
        <h3>远程遥控到位（示教驾驶）</h3>
        <span class="safety-tag">按住移动 · 松手即停</span>
      </div>
      <template v-if="auth.can('robot.control.manual')">
        <ManualControl :robot="selectedRobot" :show-safety="true" @notice="onControlNotice" />
        <p v-if="controlNotice" class="drawer-hint" :class="controlTone">{{ controlNotice }}</p>
      </template>
      <p v-else class="drawer-hint warn">当前账号无「手动控制 (robot.control.manual)」权限，仅可查看视频与标点。</p>
    </section>
  </aside>
</template>

<style scoped>
.editor-teach-drawer {
  width: 356px;
  flex: 0 0 356px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: #ffffff;
  border: 1px solid var(--yd-border-strong, #cbd5e1);
  border-radius: 10px;
  padding: 12px;
  overflow-y: auto;
  box-shadow: 0 4px 18px rgb(15 23 42 / 8%);
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid #e2e8f0;
}

.drawer-head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: #0f172a;
}

.drawer-sub {
  margin: 2px 0 0;
  font-size: 11px;
  color: #64748b;
}

.drawer-close {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 12px;
  cursor: pointer;
}

.drawer-close:hover {
  background: #e2e8f0;
}

.drawer-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px dashed #e2e8f0;
}

.drawer-section:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.section-head h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  color: #1e293b;
}

.safety-tag {
  font-size: 10px;
  font-weight: 600;
  color: #b45309;
  background: #fef3c7;
  border: 1px solid #fcd34d;
  border-radius: 999px;
  padding: 2px 8px;
}

.vehicle-pick-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.pick-label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  white-space: nowrap;
}

.pick-select {
  flex: 1 1 auto;
  min-width: 0;
  height: 30px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 0 6px;
  font-size: 12px;
  background: #ffffff;
}

.mini-btn {
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: #1d4ed8;
  border-radius: 6px;
  padding: 4px 8px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.mini-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.pose-telemetry {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  align-items: center;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 6px 8px;
  font-size: 11px;
}

.pose-chip {
  padding: 1px 6px;
  border-radius: 4px;
  font-weight: 600;
  background: #e2e8f0;
  color: #334155;
}

.pose-chip.ok {
  background: #dcfce7;
  color: #166534;
}

.pose-chip.warn {
  background: #fef3c7;
  color: #92400e;
}

.pose-coords {
  width: 100%;
  font-family: var(--yd-mono, monospace);
  color: #0f172a;
  font-weight: 600;
}

.teach-btn-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}

.teach-action-btn {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  background: #f8fafc;
  color: #0f172a;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.teach-action-btn:hover:not(:disabled) {
  border-color: #2563eb;
  background: #eff6ff;
}

.teach-action-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.teach-action-btn strong {
  font-size: 12px;
  color: #1d4ed8;
}

.teach-action-btn small {
  font-size: 10px;
  color: #64748b;
  line-height: 1.3;
}

.drawer-hint {
  margin: 0;
  font-size: 11px;
  color: #64748b;
  line-height: 1.45;
}

.drawer-hint.ok {
  color: #15803d;
}

.drawer-hint.warn {
  color: #b45309;
}

.drawer-hint.danger {
  color: #b91c1c;
}
</style>
