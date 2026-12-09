<template>
  <div class="scene-viewport-3d" :data-mode="effectiveMode" :data-fallback="fallbackReason || 'none'">
    <header class="vp-toolbar">
      <div class="vp-mode-group">
        <button
          v-for="m in (['3D', '2D', 'RAW'] as const)"
          :key="m"
          type="button"
          class="vp-btn"
          :class="{ active: effectiveMode === m }"
          :data-testid="`mode-${m}`"
          @click="setMode(m)"
        >
          {{ m }}
        </button>
      </div>
      <div v-if="effectiveMode === '3D'" class="vp-camera-group">
        <button
          v-for="corner in (['NW', 'NE', 'SE', 'SW'] as const)"
          :key="corner"
          type="button"
          class="vp-btn vp-btn-sm"
          :class="{ active: cameraCorner === corner }"
          :data-testid="`corner-${corner}`"
          @click="setCorner(corner)"
        >
          {{ corner }}
        </button>
      </div>
      <div class="vp-badges">
        <span v-if="reviewStatus !== 'CONFIRMED_DISPLAY'" class="vp-badge vp-badge-warn" data-testid="preview-badge">
          {{ reviewStatus }}
        </span>
        <span class="vp-badge vp-badge-neutral" data-testid="occupancy-badge">OCCUPANCY: UNKNOWN</span>
        <span v-if="fallbackReason" class="vp-badge vp-badge-err" data-testid="fallback-badge">
          2D FALLBACK ({{ fallbackReason }})
        </span>
      </div>
    </header>

    <div class="vp-stage" @click="handleStageClick">
      <canvas ref="canvasRef" class="vp-canvas" width="960" height="540" />
      <div class="vp-slot-overlay">
        <button
          v-for="slot in parkingSlots"
          :key="slot.slot_id"
          type="button"
          class="vp-slot-chip"
          :class="{ selected: selectedSlotId === slot.slot_id }"
          :data-testid="`slot-${slot.slot_id}`"
          @click.stop="selectSlot(slot.slot_id)"
        >
          {{ slot.code }}
        </button>
      </div>
    </div>

    <footer class="vp-statusbar">
      <span>Vehicle: {{ vehicleId || 'NONE' }}</span>
      <span>Triangles: {{ meshStats.totalTriangles }}</span>
      <span>DoubleSided: {{ meshStats.allDoubleSided ? 'YES' : 'NO' }}</span>
      <span v-if="selectedSlotId">Selected: {{ selectedSlotId }} (READ-ONLY)</span>
    </footer>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { parseGlbBinary, type ParsedGlbScene } from '@/lib/scene3d/glb-loader'
import {
  MAP_TO_GLTF_R,
  ROUND5_ORIGIN_XYZ,
  mapToGltf,
  vehicleHeadingGltf,
  type Mat3,
  type Vec3,
} from '@/lib/scene3d/math'

export interface ViewportSlot {
  slot_id: string
  code: string
  center_x: number
  center_y: number
  polygon: Array<{ x: number; y: number }>
}

export interface ViewportPose {
  x: number
  y: number
  yaw: number
  state: 'LIVE' | 'STALE' | 'UNKNOWN' | 'HIDDEN'
}

const props = withDefaults(
  defineProps<{
    vehicleId?: string | null
    glbBuffer?: ArrayBuffer | null
    originXyz?: Vec3
    rotation?: Mat3
    reviewStatus?: 'SAMPLE_PREVIEW' | 'CANDIDATE_UNREVIEWED' | 'CONFIRMED_DISPLAY'
    parkingSlots?: ViewportSlot[]
    vehiclePose?: ViewportPose | null
    selectedSlotId?: string | null
    initialMode?: '3D' | '2D' | 'RAW'
  }>(),
  {
    vehicleId: null,
    glbBuffer: null,
    originXyz: () => ROUND5_ORIGIN_XYZ,
    rotation: () => MAP_TO_GLTF_R,
    reviewStatus: 'SAMPLE_PREVIEW',
    parkingSlots: () => [],
    vehiclePose: null,
    selectedSlotId: null,
    initialMode: '3D',
  },
)

// Strictly read-only UI selection events — NEVER dispatches any vehicle downlink command (WEB-11)
const emit = defineEmits<{
  (e: 'select-slot', slotId: string): void
  (e: 'mode-change', mode: '3D' | '2D' | 'RAW'): void
  (e: 'fallback', reason: string): void
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
const requestedMode = ref<'3D' | '2D' | 'RAW'>(props.initialMode)
const cameraCorner = ref<'NW' | 'NE' | 'SE' | 'SW'>('SW')
const fallbackReason = ref<string | null>(null)
const parsedScene = ref<ParsedGlbScene | null>(null)

const effectiveMode = computed<'3D' | '2D' | 'RAW'>(() => {
  if (requestedMode.value === '3D' && fallbackReason.value) return '2D'
  return requestedMode.value
})

const meshStats = computed(() => ({
  totalTriangles: parsedScene.value?.totalTriangles ?? 0,
  allDoubleSided:
    (parsedScene.value?.meshes.length ?? 0) > 0 &&
    parsedScene.value!.meshes.every((m) => m.doubleSided),
}))

function setMode(m: '3D' | '2D' | 'RAW') {
  requestedMode.value = m
  emit('mode-change', effectiveMode.value)
  renderFrame()
}

function setCorner(c: 'NW' | 'NE' | 'SE' | 'SW') {
  cameraCorner.value = c
  renderFrame()
}

function selectSlot(slotId: string) {
  emit('select-slot', slotId)
}

function handleStageClick() {
  // Click on empty background only updates local view; zero downlink.
}

function loadGlb(buf: ArrayBuffer | null | undefined) {
  parsedScene.value = null
  fallbackReason.value = null
  if (!buf) {
    if (requestedMode.value === '3D') {
      fallbackReason.value = 'NO_GLB_ASSET'
      emit('fallback', 'NO_GLB_ASSET')
    }
    return
  }
  try {
    parsedScene.value = parseGlbBinary(buf, true)
  } catch (err) {
    const code = err instanceof Error ? err.message : 'GLB_LOAD_FAILED'
    fallbackReason.value = code
    emit('fallback', code)
  }
}

function cornerAzimuthRad(corner: 'NW' | 'NE' | 'SE' | 'SW'): number {
  switch (corner) {
    case 'NE':
      return Math.PI * 0.25
    case 'NW':
      return Math.PI * 0.75
    case 'SW':
      return -Math.PI * 0.75
    case 'SE':
      return -Math.PI * 0.25
  }
}

function renderFrame() {
  const canvas = canvasRef.value
  if (!canvas) return
  let ctx: CanvasRenderingContext2D | null = null
  try {
    ctx = canvas.getContext('2d')
  } catch {
    ctx = null
  }
  if (!ctx) return

  const w = canvas.width
  const h = canvas.height
  // Industrial graphite-slate background (01 §5)
  ctx.fillStyle = '#141923'
  ctx.fillRect(0, 0, w, h)

  const az = effectiveMode.value === '3D' ? cornerAzimuthRad(cameraCorner.value) : 0
  const tilt = effectiveMode.value === '3D' ? 0.58 : 1.0
  const cosA = Math.cos(az)
  const sinA = Math.sin(az)
  const scale = 8.0

  const project = (q: Vec3): [number, number] => {
    const rx = q[0] * cosA - q[2] * sinA
    const rz = q[0] * sinA + q[2] * cosA
    const sx = w * 0.5 + rx * scale
    const sy = h * 0.5 - (rz * tilt + q[1] * (effectiveMode.value === '3D' ? 0.8 : 0)) * scale
    return [sx, sy]
  }

  // Render observed GLB candidate triangles (double-sided)
  if (parsedScene.value && effectiveMode.value !== 'RAW') {
    ctx.strokeStyle = 'rgba(180, 198, 220, 0.28)'
    ctx.lineWidth = 0.6
    ctx.beginPath()
    for (const mesh of parsedScene.value.meshes) {
      const pos = mesh.positions
      const idx = mesh.indices
      // Sample stride for fast software projection while preserving silhouette
      const step = Math.max(1, Math.floor(mesh.triangleCount / 1500)) * 3
      for (let i = 0; i + 2 < idx.length; i += step) {
        const i0 = idx[i] * 3
        const i1 = idx[i + 1] * 3
        const i2 = idx[i + 2] * 3
        const [x0, y0] = project([pos[i0], pos[i0 + 1], pos[i0 + 2]])
        const [x1, y1] = project([pos[i1], pos[i1 + 1], pos[i1 + 2]])
        const [x2, y2] = project([pos[i2], pos[i2 + 1], pos[i2 + 2]])
        ctx.moveTo(x0, y0)
        ctx.lineTo(x1, y1)
        ctx.lineTo(x2, y2)
        ctx.lineTo(x0, y0)
      }
    }
    ctx.stroke()
  }

  // Render parking slots (world -> glTF -> screen)
  for (const slot of props.parkingSlots) {
    if (slot.polygon.length < 3) continue
    ctx.beginPath()
    slot.polygon.forEach((pt, idx) => {
      const q = mapToGltf([pt.x, pt.y, 0], props.originXyz, props.rotation)
      const [sx, sy] = project(q)
      if (idx === 0) ctx.moveTo(sx, sy)
      else ctx.lineTo(sx, sy)
    })
    ctx.closePath()
    ctx.strokeStyle = slot.slot_id === props.selectedSlotId ? '#22d3ee' : '#94a3b8'
    ctx.lineWidth = slot.slot_id === props.selectedSlotId ? 2 : 1
    ctx.stroke()
  }

  // Render vehicle pose ONLY when LIVE (never fake pose when HIDDEN/UNKNOWN)
  if (props.vehiclePose && props.vehiclePose.state === 'LIVE') {
    const q = mapToGltf([props.vehiclePose.x, props.vehiclePose.y, 0], props.originXyz, props.rotation)
    const dir = vehicleHeadingGltf(props.vehiclePose.yaw, props.rotation)
    const [vx, vy] = project(q)
    const [hx, hy] = project([q[0] + dir[0] * 1.2, q[1] + dir[1] * 1.2, q[2] + dir[2] * 1.2])
    ctx.fillStyle = '#38bdf8'
    ctx.beginPath()
    ctx.arc(vx, vy, 5, 0, Math.PI * 2)
    ctx.fill()
    ctx.strokeStyle = '#f8fafc'
    ctx.lineWidth = 2
    ctx.beginPath()
    ctx.moveTo(vx, vy)
    ctx.lineTo(hx, hy)
    ctx.stroke()
  }
}

watch(
  () => props.glbBuffer,
  (buf) => {
    loadGlb(buf)
    renderFrame()
  },
  { immediate: true },
)

watch(
  () => [props.vehicleId, props.selectedSlotId, props.parkingSlots, props.vehiclePose],
  () => renderFrame(),
)

onMounted(() => renderFrame())
onUnmounted(() => {
  parsedScene.value = null
})
</script>

<style scoped>
.scene-viewport-3d {
  display: flex;
  flex-direction: column;
  background: #141923;
  color: #e2e8f0;
  border: 1px solid #2a3444;
  border-radius: 6px;
  overflow: hidden;
}
.vp-toolbar,
.vp-statusbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  background: #1b2230;
  font-size: 12px;
}
.vp-mode-group,
.vp-camera-group,
.vp-badges {
  display: flex;
  gap: 6px;
  align-items: center;
}
.vp-btn {
  background: #273142;
  color: #cbd5e1;
  border: 1px solid #3b475c;
  border-radius: 4px;
  padding: 2px 8px;
  cursor: pointer;
}
.vp-btn.active {
  background: #0ea5e9;
  color: #0b1120;
  border-color: #38bdf8;
}
.vp-badge {
  padding: 2px 6px;
  border-radius: 3px;
  font-size: 11px;
  font-weight: 600;
}
.vp-badge-warn {
  background: #78350f;
  color: #fde68a;
}
.vp-badge-neutral {
  background: #334155;
  color: #e2e8f0;
}
.vp-badge-err {
  background: #7f1d1d;
  color: #fecaca;
}
.vp-stage {
  position: relative;
  width: 100%;
  min-height: 320px;
}
.vp-canvas {
  width: 100%;
  height: 100%;
  display: block;
}
.vp-slot-overlay {
  position: absolute;
  left: 8px;
  bottom: 8px;
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.vp-slot-chip {
  background: rgba(30, 41, 59, 0.85);
  color: #e2e8f0;
  border: 1px solid #475569;
  border-radius: 3px;
  padding: 2px 6px;
  font-size: 11px;
  cursor: pointer;
}
.vp-slot-chip.selected {
  border-color: #22d3ee;
  color: #22d3ee;
}
</style>
