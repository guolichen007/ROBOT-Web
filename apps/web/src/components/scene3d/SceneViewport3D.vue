<template>
  <div
    class="scene-viewport-3d"
    :data-mode="effectiveMode"
    :data-renderer="rendererKind"
    :data-fallback="fallbackReason || 'none'"
    :data-sample-isolated="isConfirmedDisplay ? 'false' : 'true'"
    :data-pcd-sha256="pcdLod?.sourceSha256 || ''"
    :data-pcd-raw-points="pcdLod?.rawPointCount ?? 0"
    :data-pcd-lod-points="pcdLod?.lodPointCount ?? 0"
    :data-pcd-voxel-m="pcdLod?.voxelSizeM ?? 0"
    :data-gpu-pcd-points="uploadedPcdCount"
    :data-gpu-renderer="gpuRendererLabel"
  >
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
        <button
          v-if="pcdLod"
          type="button"
          class="vp-btn"
          :class="{ active: showPcdLayer }"
          data-testid="toggle-pcd"
          @click="togglePcdLayer"
        >
          PCD LOD ({{ pcdLod.lodPointCount }})
        </button>
        <select
          v-if="pcdLod"
          v-model="pcdColorMode"
          class="vp-select"
          data-testid="pcd-color-mode"
          aria-label="点云着色模式"
          @change="renderFrame()"
        >
          <option value="MONO">单色</option>
          <option value="INTENSITY">强度分位</option>
          <option value="HEIGHT">高程 Z</option>
        </select>
      </div>
      <div v-if="effectiveMode === '3D' || effectiveMode === 'RAW'" class="vp-camera-group">
        <button
          v-for="corner in (['NW', 'NE', 'SE', 'SW', 'TOP'] as const)"
          :key="corner"
          type="button"
          class="vp-btn vp-btn-sm"
          :class="{ active: cameraCorner === corner }"
          :data-testid="`corner-${corner}`"
          @click="setCorner(corner)"
        >
          {{ corner }}
        </button>
        <button
          type="button"
          class="vp-btn vp-btn-sm"
          data-testid="camera-reset"
          @click="resetCamera()"
        >
          重置
        </button>
      </div>
      <div class="vp-badges">
        <span
          v-if="!isConfirmedDisplay"
          class="vp-badge vp-badge-warn"
          data-testid="preview-badge"
        >
          {{ reviewStatus }}
        </span>
        <span class="vp-badge vp-badge-neutral" data-testid="occupancy-badge">
          OCCUPANCY: UNKNOWN
        </span>
        <span class="vp-badge vp-badge-info" data-testid="renderer-badge">
          {{ rendererKind }}
        </span>
        <span v-if="fallbackReason" class="vp-badge vp-badge-err" data-testid="fallback-badge">
          2D FALLBACK ({{ fallbackReason }})
        </span>
      </div>
    </header>

    <div
      v-if="!isConfirmedDisplay"
      class="vp-identity-banner"
      data-testid="detached-identity-banner"
      role="status"
    >
      SAMPLE_PREVIEW / DETACHED / NAVIGATION_USE=false — 未验证 MappingSession 与 TF 身份；仅展示点云本身，已隔离实时车辆、车位、路线、报警及导航操作
    </div>

    <div
      class="vp-stage"
      @click="handleStageClick"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointerleave="onPointerUp"
      @wheel.prevent="onWheel"
    >
      <canvas ref="canvasRef" class="vp-canvas" :width="canvasWidth" :height="canvasHeight" />
      <div v-if="isConfirmedDisplay && parkingSlots.length > 0" class="vp-slot-overlay">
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
      <span>Vehicle: {{ isConfirmedDisplay ? (vehicleId || 'NONE') : 'ISOLATED (PREVIEW)' }}</span>
      <span>Triangles: {{ meshStats.totalTriangles }}</span>
      <span>
        PCD: {{ pcdLod ? `${pcdLod.lodPointCount}/${pcdLod.rawPointCount} (${pcdLod.voxelSizeM}m, GPU:${uploadedPcdCount})` : '0' }}
      </span>
      <span>DoubleSided: {{ meshStats.allDoubleSided ? 'YES' : 'NO' }}</span>
      <span>GPU: {{ gpuRendererLabel }}</span>
      <span v-if="pcdLod?.sourceSha256" data-testid="pcd-sha-short">
        SHA: {{ pcdLod.sourceSha256.slice(0, 12) }}
      </span>
      <span v-if="isConfirmedDisplay && selectedSlotId">Selected: {{ selectedSlotId }} (READ-ONLY)</span>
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
  validateDisplaySceneManifest,
  type DisplaySceneManifest,
  type Mat3,
  type Vec3,
} from '@/lib/scene3d/math'
import type { ParsedPcdLod } from '@/lib/scene3d/pcd-loader'
import { vehicleModelGeometry } from '@/lib/vehicle-model'

export interface ViewportSlot {
  slot_id: string
  code: string
  center_x: number
  center_y: number
  polygon: Array<{ x: number; y: number }>
}

export interface ViewportRoute {
  route_id: string
  code: string
  points: Array<{ x: number; y: number }>
}

export interface ViewportAlarm {
  id: string
  label?: string
  x: number
  y: number
  severity?: string
}

export interface ViewportPose {
  x: number
  y: number
  yaw: number
  state: 'LIVE' | 'STALE' | 'UNKNOWN' | 'HIDDEN'
}

export type CameraPreset = 'NW' | 'NE' | 'SE' | 'SW' | 'TOP'
export type PcdColorMode = 'MONO' | 'INTENSITY' | 'HEIGHT'

export interface ViewportRenderStats {
  sourceSha256: string | null
  rawPointCount: number
  validFiniteCount: number
  lodPointCount: number
  voxelSizeM: number
  uploadedGpuPointCount: number
  rendererKind: 'WEBGL2' | 'CANVAS2D_FALLBACK'
  gpuRendererLabel: string
  parseDurationMs: number
  uploadDurationMs: number
  firstVisibleFrameMs: number | null
  fallbackReason: string | null
}

const props = withDefaults(
  defineProps<{
    vehicleId?: string | null
    scopeKey?: string | null
    manifest?: DisplaySceneManifest | null
    actualDisplaySha256?: string | null
    glbBuffer?: ArrayBuffer | null
    pcdLod?: ParsedPcdLod | null
    originXyz?: Vec3
    rotation?: Mat3
    reviewStatus?: 'SAMPLE_PREVIEW' | 'CANDIDATE_UNREVIEWED' | 'CONFIRMED_DISPLAY'
    parkingSlots?: ViewportSlot[]
    routes?: ViewportRoute[]
    alarms?: ViewportAlarm[]
    vehiclePose?: ViewportPose | null
    selectedSlotId?: string | null
    initialMode?: '3D' | '2D' | 'RAW'
    canvasWidth?: number
    canvasHeight?: number
    orbitYawOffsetRad?: number
    /** When true (default), unavailable WebGL2 emits WEBGL2_UNAVAILABLE fallback immediately. */
    strictWebgl2?: boolean
  }>(),
  {
    vehicleId: null,
    scopeKey: null,
    manifest: null,
    actualDisplaySha256: null,
    glbBuffer: null,
    pcdLod: null,
    originXyz: () => ROUND5_ORIGIN_XYZ,
    rotation: () => MAP_TO_GLTF_R,
    reviewStatus: 'SAMPLE_PREVIEW',
    parkingSlots: () => [],
    routes: () => [],
    alarms: () => [],
    vehiclePose: null,
    selectedSlotId: null,
    initialMode: '3D',
    canvasWidth: 1196,
    canvasHeight: 720,
    orbitYawOffsetRad: 0,
    strictWebgl2: true,
  },
)

// Strictly read-only UI selection events — NEVER dispatches any vehicle downlink command (WEB-11)
const emit = defineEmits<{
  (e: 'select-slot', slotId: string): void
  (e: 'mode-change', mode: '3D' | '2D' | 'RAW'): void
  (e: 'fallback', reason: string): void
  (e: 'render-stats', stats: ViewportRenderStats): void
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
const requestedMode = ref<'3D' | '2D' | 'RAW'>(props.initialMode)
const cameraCorner = ref<CameraPreset>('SW')
const showPcdLayer = ref<boolean>(false)
const pcdColorMode = ref<PcdColorMode>('INTENSITY')
const fallbackReason = ref<string | null>(null)
const parsedScene = ref<ParsedGlbScene | null>(null)
const rendererKind = ref<'WEBGL2' | 'CANVAS2D_FALLBACK'>('CANVAS2D_FALLBACK')
const gpuRendererLabel = ref<string>('UNAVAILABLE')
const uploadedPcdCount = ref<number>(0)
const uploadDurationMs = ref<number>(0)
const firstVisibleFrameMs = ref<number | null>(null)
const manifestValid = ref<boolean>(false)

// Interactive camera offsets (orbit yaw, pitch scale, zoom scale, pan XZ)
const userYawOffset = ref<number>(0)
const userZoomScale = ref<number>(1.0)
const userPanX = ref<number>(0)
const userPanZ = ref<number>(0)
let pointerDrag: { x: number; y: number; button: number; moved: boolean } | null = null
let lastMvp: Float32Array | null = null
let mountedAtMs = 0

// WebGL2 GPU resources (disposed cleanly on unmount & asset swap)
let gl: WebGL2RenderingContext | null = null
let meshProg: WebGLProgram | null = null
let pcdProg: WebGLProgram | null = null
let lineProg: WebGLProgram | null = null
let glBuffers: WebGLBuffer[] = []
let meshDrawItems: Array<{ vbo: WebGLBuffer; ibo: WebGLBuffer; count: number; isVertical: boolean }> = []
let pcdVbo: WebGLBuffer | null = null
let pcdIntVbo: WebGLBuffer | null = null
let pcdCount = 0

const hasValidGlb = computed(() => Boolean(parsedScene.value && parsedScene.value.totalTriangles > 0))
const hasValidPcd = computed(() => Boolean(props.pcdLod && props.pcdLod.lodPointCount > 0))
const hasBaseGeometry = computed(() => hasValidGlb.value || hasValidPcd.value)

/**
 * WP3 Identity Gate:
 * Semantic overlays (LIVE vehicle, parking slots, routes, alarms, slot picking) are STRICTLY
 * gated on CONFIRMED_DISPLAY with a validated DisplaySceneManifest matching vehicle context & SHA.
 * SAMPLE_PREVIEW / DETACHED renders ONLY base geometry (point cloud / GLB).
 */
const isConfirmedDisplay = computed(
  () => props.reviewStatus === 'CONFIRMED_DISPLAY' && manifestValid.value,
)

const effectiveMode = computed<'3D' | '2D' | 'RAW'>(() => {
  if ((requestedMode.value === '3D' || requestedMode.value === 'RAW') && fallbackReason.value) {
    return '2D'
  }
  return requestedMode.value
})

const meshStats = computed(() => ({
  totalTriangles: parsedScene.value?.totalTriangles ?? 0,
  allDoubleSided:
    (parsedScene.value?.meshes.length ?? 0) > 0 &&
    parsedScene.value!.meshes.every((m) => m.doubleSided),
}))

function triggerFallback(reason: string) {
  fallbackReason.value = reason
  emit('fallback', reason)
}

function setMode(m: '3D' | '2D' | 'RAW') {
  requestedMode.value = m
  if ((m === '3D' || m === 'RAW') && !hasBaseGeometry.value && !fallbackReason.value) {
    triggerFallback('NO_BASE_GEOMETRY')
  }
  emit('mode-change', effectiveMode.value)
  renderFrame()
}

function setCorner(c: CameraPreset) {
  cameraCorner.value = c
  userYawOffset.value = 0
  renderFrame()
}

function resetCamera() {
  userYawOffset.value = 0
  userZoomScale.value = 1.0
  userPanX.value = 0
  userPanZ.value = 0
  renderFrame()
}

function togglePcdLayer() {
  showPcdLayer.value = !showPcdLayer.value
  renderFrame()
}

function selectSlot(slotId: string) {
  if (!isConfirmedDisplay.value) return
  emit('select-slot', slotId)
}

function onPointerDown(ev: PointerEvent) {
  pointerDrag = { x: ev.clientX, y: ev.clientY, button: ev.button, moved: false }
}

function onPointerMove(ev: PointerEvent) {
  if (!pointerDrag) return
  const dx = ev.clientX - pointerDrag.x
  const dy = ev.clientY - pointerDrag.y
  if (Math.hypot(dx, dy) > 3) pointerDrag.moved = true
  pointerDrag.x = ev.clientX
  pointerDrag.y = ev.clientY
  if (ev.shiftKey || pointerDrag.button === 2) {
    userPanX.value -= dx * 0.15 * userZoomScale.value
    userPanZ.value -= dy * 0.15 * userZoomScale.value
  } else {
    userYawOffset.value += dx * 0.008
  }
  renderFrame()
}

function onPointerUp() {
  pointerDrag = null
}

function onWheel(ev: WheelEvent) {
  const factor = ev.deltaY > 0 ? 1.12 : 0.89
  userZoomScale.value = Math.max(0.15, Math.min(4.0, userZoomScale.value * factor))
  renderFrame()
}

function projectToCanvas(p: Vec3, mvp: Float32Array, w: number, h: number): [number, number] | null {
  const x = mvp[0] * p[0] + mvp[4] * p[1] + mvp[8] * p[2] + mvp[12]
  const y = mvp[1] * p[0] + mvp[5] * p[1] + mvp[9] * p[2] + mvp[13]
  const cw = mvp[3] * p[0] + mvp[7] * p[1] + mvp[11] * p[2] + mvp[15]
  if (cw <= 1e-5) return null
  const ndcX = x / cw
  const ndcY = y / cw
  return [(ndcX * 0.5 + 0.5) * w, (0.5 - ndcY * 0.5) * h]
}

function pointInPoly2d(px: number, py: number, poly: Array<[number, number]>): boolean {
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0]
    const yi = poly[i][1]
    const xj = poly[j][0]
    const yj = poly[j][1]
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-12) + xi
    if (intersect) inside = !inside
  }
  return inside
}

function handleStageClick(ev?: MouseEvent) {
  // WP3: Strictly no semantic picking in SAMPLE_PREVIEW / DETACHED mode (zero downlink, zero creation)
  if (!isConfirmedDisplay.value) return
  if (pointerDrag?.moved) return
  if (!ev || !canvasRef.value || !lastMvp || props.parkingSlots.length === 0) return
  const rect = canvasRef.value.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return
  const sx = ((ev.clientX - rect.left) / rect.width) * canvasRef.value.width
  const sy = ((ev.clientY - rect.top) / rect.height) * canvasRef.value.height
  const w = canvasRef.value.width
  const h = canvasRef.value.height

  for (const slot of props.parkingSlots) {
    if (slot.polygon.length < 3) continue
    const screenPoly: Array<[number, number]> = []
    for (const pt of slot.polygon) {
      const q = mapToGltf([pt.x, pt.y, 0.15], props.originXyz, props.rotation)
      const sp = projectToCanvas(q, lastMvp, w, h)
      if (sp) screenPoly.push(sp)
    }
    if (screenPoly.length >= 3 && pointInPoly2d(sx, sy, screenPoly)) {
      selectSlot(slot.slot_id)
      return
    }
  }
  let bestId: string | null = null
  let bestDist = 28
  for (const slot of props.parkingSlots) {
    const q = mapToGltf([slot.center_x, slot.center_y, 0.15], props.originXyz, props.rotation)
    const sp = projectToCanvas(q, lastMvp, w, h)
    if (!sp) continue
    const d = Math.hypot(sp[0] - sx, sp[1] - sy)
    if (d < bestDist) {
      bestDist = d
      bestId = slot.slot_id
    }
  }
  if (bestId) selectSlot(bestId)
}

function compileShader(ctx: WebGL2RenderingContext, type: number, src: string): WebGLShader {
  const s = ctx.createShader(type)!
  ctx.shaderSource(s, src)
  ctx.compileShader(s)
  if (!ctx.getShaderParameter(s, ctx.COMPILE_STATUS)) {
    const log = ctx.getShaderInfoLog(s)
    ctx.deleteShader(s)
    throw new Error(`SHADER_COMPILE_FAILED:${log}`)
  }
  return s
}

function createProgram(ctx: WebGL2RenderingContext, vsSrc: string, fsSrc: string): WebGLProgram {
  const vs = compileShader(ctx, ctx.VERTEX_SHADER, vsSrc)
  const fs = compileShader(ctx, ctx.FRAGMENT_SHADER, fsSrc)
  const p = ctx.createProgram()!
  ctx.attachShader(p, vs)
  ctx.attachShader(p, fs)
  ctx.linkProgram(p)
  ctx.deleteShader(vs)
  ctx.deleteShader(fs)
  if (!ctx.getProgramParameter(p, ctx.LINK_STATUS)) {
    const log = ctx.getProgramInfoLog(p)
    ctx.deleteProgram(p)
    throw new Error(`PROGRAM_LINK_FAILED:${log}`)
  }
  return p
}

function initWebGL2() {
  const canvas = canvasRef.value
  if (!canvas || gl) return
  try {
    const ctx = canvas.getContext('webgl2', { antialias: true, preserveDrawingBuffer: true })
    if (!ctx) {
      rendererKind.value = 'CANVAS2D_FALLBACK'
      gpuRendererLabel.value = 'UNAVAILABLE'
      if (props.strictWebgl2 && (requestedMode.value === '3D' || requestedMode.value === 'RAW')) {
        triggerFallback('WEBGL2_UNAVAILABLE')
      }
      return
    }
    gl = ctx
    rendererKind.value = 'WEBGL2'
    const dbg = ctx.getExtension('WEBGL_debug_renderer_info')
    if (dbg) {
      gpuRendererLabel.value = String(ctx.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || 'WEBGL2')
    } else {
      gpuRendererLabel.value = String(ctx.getParameter(ctx.RENDERER) || 'WEBGL2')
    }

    const meshVs = `#version 300 es
      in vec3 aPos;
      uniform mat4 uMvp;
      out vec3 vWorldPos;
      void main() {
        vWorldPos = aPos;
        gl_Position = uMvp * vec4(aPos, 1.0);
      }`
    const meshFs = `#version 300 es
      precision highp float;
      in vec3 vWorldPos;
      uniform vec3 uBaseColor;
      out vec4 fragColor;
      void main() {
        vec3 n = normalize(cross(dFdx(vWorldPos), dFdy(vWorldPos)));
        vec3 lightDir = normalize(vec3(0.45, 0.85, 0.35));
        float ndl = abs(dot(n, lightDir));
        float shade = 0.42 + 0.58 * ndl;
        fragColor = vec4(uBaseColor * shade, 1.0);
      }`
    meshProg = createProgram(ctx, meshVs, meshFs)

    const pcdVs = `#version 300 es
      in vec3 aPos;
      in float aInt;
      uniform mat4 uMvp;
      uniform float uMinY;
      uniform float uMaxY;
      out float vInt;
      out float vHeightNorm;
      void main() {
        vInt = aInt;
        vHeightNorm = clamp((aPos.y - uMinY) / max(0.001, uMaxY - uMinY), 0.0, 1.0);
        gl_Position = uMvp * vec4(aPos, 1.0);
        gl_PointSize = 2.4;
      }`
    const pcdFs = `#version 300 es
      precision mediump float;
      in float vInt;
      in float vHeightNorm;
      uniform int uColorMode;
      out vec4 fragColor;
      void main() {
        vec3 col;
        if (uColorMode == 0) {
          // Low-saturation industrial slate-cyan monochrome
          col = vec3(0.56, 0.72, 0.84);
        } else if (uColorMode == 2) {
          // Elevation ramp (muted slate-blue -> teal -> warm sand)
          col = mix(vec3(0.24, 0.44, 0.66), vec3(0.84, 0.76, 0.54), vHeightNorm);
        } else {
          // Percentile-normalized intensity ramp (never filtered by intensity >= 180)
          col = mix(vec3(0.26, 0.50, 0.72), vec3(0.82, 0.94, 1.0), clamp(vInt, 0.0, 1.0));
        }
        fragColor = vec4(col, 0.88);
      }`
    pcdProg = createProgram(ctx, pcdVs, pcdFs)

    const lineVs = `#version 300 es
      in vec3 aPos;
      uniform mat4 uMvp;
      void main() {
        gl_Position = uMvp * vec4(aPos, 1.0);
        gl_PointSize = 8.0;
      }`
    const lineFs = `#version 300 es
      precision mediump float;
      uniform vec4 uColor;
      out vec4 fragColor;
      void main() {
        fragColor = uColor;
      }`
    lineProg = createProgram(ctx, lineVs, lineFs)

    canvas.addEventListener('webglcontextlost', (e) => {
      e.preventDefault()
      rendererKind.value = 'CANVAS2D_FALLBACK'
      triggerFallback('WEBGL_CONTEXT_LOST')
    })
  } catch {
    gl = null
    rendererKind.value = 'CANVAS2D_FALLBACK'
    if (props.strictWebgl2 && (requestedMode.value === '3D' || requestedMode.value === 'RAW')) {
      triggerFallback('WEBGL2_INIT_FAILED')
    }
  }
}

function disposeGpuBuffers() {
  if (gl) {
    for (const b of glBuffers) gl.deleteBuffer(b)
    if (pcdVbo) gl.deleteBuffer(pcdVbo)
    if (pcdIntVbo) gl.deleteBuffer(pcdIntVbo)
  }
  glBuffers = []
  meshDrawItems = []
  pcdVbo = null
  pcdIntVbo = null
  pcdCount = 0
  uploadedPcdCount.value = 0
}

function uploadSceneToGpu() {
  if (!gl) {
    uploadedPcdCount.value = 0
    return
  }
  const t0 = typeof performance !== 'undefined' ? performance.now() : Date.now()
  disposeGpuBuffers()
  if (parsedScene.value) {
    for (const mesh of parsedScene.value.meshes) {
      const vbo = gl.createBuffer()!
      gl.bindBuffer(gl.ARRAY_BUFFER, vbo)
      gl.bufferData(gl.ARRAY_BUFFER, mesh.positions, gl.STATIC_DRAW)
      const ibo = gl.createBuffer()!
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo)
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, mesh.indices, gl.STATIC_DRAW)
      glBuffers.push(vbo, ibo)
      meshDrawItems.push({
        vbo,
        ibo,
        count: mesh.indices.length,
        isVertical: mesh.name.toLowerCase().includes('vertical'),
      })
    }
  }
  if (props.pcdLod && props.pcdLod.lodPointCount > 0) {
    pcdVbo = gl.createBuffer()!
    gl.bindBuffer(gl.ARRAY_BUFFER, pcdVbo)
    gl.bufferData(gl.ARRAY_BUFFER, props.pcdLod.positions, gl.STATIC_DRAW)
    pcdIntVbo = gl.createBuffer()!
    gl.bindBuffer(gl.ARRAY_BUFFER, pcdIntVbo)
    gl.bufferData(gl.ARRAY_BUFFER, props.pcdLod.intensities, gl.STATIC_DRAW)
    pcdCount = props.pcdLod.lodPointCount
    uploadedPcdCount.value = pcdCount
  }
  const t1 = typeof performance !== 'undefined' ? performance.now() : Date.now()
  uploadDurationMs.value = Math.round((t1 - t0) * 100) / 100
}

function mat4Multiply(a: Float32Array, b: Float32Array): Float32Array {
  const out = new Float32Array(16)
  for (let col = 0; col < 4; col++) {
    for (let row = 0; row < 4; row++) {
      out[col * 4 + row] =
        a[0 * 4 + row] * b[col * 4 + 0] +
        a[1 * 4 + row] * b[col * 4 + 1] +
        a[2 * 4 + row] * b[col * 4 + 2] +
        a[3 * 4 + row] * b[col * 4 + 3]
    }
  }
  return out
}

function mat4Perspective(fovRad: number, aspect: number, near: number, far: number): Float32Array {
  const f = 1.0 / Math.tan(fovRad / 2)
  const nf = 1 / (near - far)
  const m = new Float32Array(16)
  m[0] = f / aspect
  m[5] = f
  m[10] = (far + near) * nf
  m[11] = -1
  m[14] = 2 * far * near * nf
  return m
}

function mat4LookAt(eye: Vec3, center: Vec3, up: Vec3): Float32Array {
  let zx = eye[0] - center[0]
  let zy = eye[1] - center[1]
  let zz = eye[2] - center[2]
  let len = Math.hypot(zx, zy, zz) || 1
  zx /= len
  zy /= len
  zz /= len
  let xx = up[1] * zz - up[2] * zy
  let xy = up[2] * zx - up[0] * zz
  let xz = up[0] * zy - up[1] * zx
  len = Math.hypot(xx, xy, xz) || 1
  xx /= len
  xy /= len
  xz /= len
  const yx = zy * xz - zz * xy
  const yy = zz * xx - zx * xz
  const yz = zx * xy - zy * xx
  const m = new Float32Array(16)
  m[0] = xx; m[1] = yx; m[2] = zx; m[3] = 0
  m[4] = xy; m[5] = yy; m[6] = zy; m[7] = 0
  m[8] = xz; m[9] = yz; m[10] = zz; m[11] = 0
  m[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2])
  m[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2])
  m[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2])
  m[15] = 1
  return m
}

function validateAndLoadAssets(buf: ArrayBuffer | null | undefined) {
  parsedScene.value = null
  fallbackReason.value = null
  manifestValid.value = false

  // WP3 / Q05: Validate DisplaySceneManifest whenever supplied or required by CONFIRMED_DISPLAY
  if (props.reviewStatus === 'CONFIRMED_DISPLAY' && !props.manifest) {
    triggerFallback('CONFIRMED_DISPLAY_REQUIRES_MANIFEST')
    return
  }
  if (props.manifest) {
    const check = validateDisplaySceneManifest(
      props.manifest,
      props.actualDisplaySha256 ? { actualDisplaySha256: props.actualDisplaySha256 } : undefined,
    )
    if (!check.ok) {
      triggerFallback(`MANIFEST_INVALID:${check.errors[0] || 'UNKNOWN'}`)
      return
    }
    if (
      props.reviewStatus === 'CONFIRMED_DISPLAY' &&
      props.manifest.review_status !== 'CONFIRMED_DISPLAY'
    ) {
      triggerFallback('MANIFEST_REVIEW_STATUS_MISMATCH')
      return
    }
    if (
      props.reviewStatus === 'CONFIRMED_DISPLAY' &&
      props.vehicleId &&
      props.manifest.vehicle_context.vehicle_id !== props.vehicleId
    ) {
      triggerFallback('MANIFEST_VEHICLE_CONTEXT_MISMATCH')
      return
    }
    manifestValid.value = true
  }

  if (buf) {
    try {
      parsedScene.value = parseGlbBinary(buf, true)
    } catch (err) {
      const code = err instanceof Error ? err.message : 'GLB_LOAD_FAILED'
      triggerFallback(code)
      return
    }
  }

  const validGlb = Boolean(parsedScene.value && parsedScene.value.totalTriangles > 0)
  const validPcd = Boolean(props.pcdLod && props.pcdLod.lodPointCount > 0)

  // WP2 #6: When PCD exists without GLB, auto-enable PCD layer so point cloud is immediately visible
  if (validPcd && !validGlb) {
    showPcdLayer.value = true
  }

  // WP2 #7/#8/#9: Base geometry MUST be valid GLB or valid PCD (>0 pts); parkingSlots NEVER count!
  if ((requestedMode.value === '3D' || requestedMode.value === 'RAW') && !validGlb && !validPcd) {
    triggerFallback('NO_BASE_GEOMETRY')
  }
}

function cornerAzimuthRad(corner: CameraPreset): number {
  switch (corner) {
    case 'NE':
      return Math.PI * 0.25
    case 'NW':
      return Math.PI * 0.75
    case 'SW':
      return -Math.PI * 0.75
    case 'SE':
      return -Math.PI * 0.25
    case 'TOP':
      return 0
  }
}

function getRenderStats(): ViewportRenderStats {
  return {
    sourceSha256: props.pcdLod?.sourceSha256 ?? null,
    rawPointCount: props.pcdLod?.rawPointCount ?? 0,
    validFiniteCount: props.pcdLod?.validFiniteCount ?? 0,
    lodPointCount: props.pcdLod?.lodPointCount ?? 0,
    voxelSizeM: props.pcdLod?.voxelSizeM ?? 0,
    uploadedGpuPointCount: uploadedPcdCount.value,
    rendererKind: rendererKind.value,
    gpuRendererLabel: gpuRendererLabel.value,
    parseDurationMs: props.pcdLod?.parseDurationMs ?? 0,
    uploadDurationMs: uploadDurationMs.value,
    firstVisibleFrameMs: firstVisibleFrameMs.value,
    fallbackReason: fallbackReason.value,
  }
}

/** Reads actual WebGL2 framebuffer pixels to prove real non-background geometry was drawn. */
function readNonBackgroundPixelCount(): { nonBgPixels: number; totalPixels: number } {
  if (!gl || !canvasRef.value) return { nonBgPixels: 0, totalPixels: 0 }
  const w = canvasRef.value.width
  const h = canvasRef.value.height
  const pixels = new Uint8Array(w * h * 4)
  gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, pixels)
  // Clear color is (0.078, 0.098, 0.137) -> ~(20, 25, 35)
  let nonBg = 0
  for (let i = 0; i < pixels.length; i += 4) {
    if (
      Math.abs(pixels[i] - 20) > 6 ||
      Math.abs(pixels[i + 1] - 25) > 6 ||
      Math.abs(pixels[i + 2] - 35) > 6
    ) {
      nonBg++
    }
  }
  return { nonBgPixels: nonBg, totalPixels: w * h }
}

function renderWebGL2() {
  if (!gl || !meshProg || !pcdProg || !lineProg || !canvasRef.value) return
  const w = canvasRef.value.width
  const h = canvasRef.value.height
  gl.viewport(0, 0, w, h)
  // Industrial graphite-slate background (~20, 25, 35)
  gl.clearColor(0.078, 0.098, 0.137, 1.0)
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
  gl.enable(gl.DEPTH_TEST)
  gl.disable(gl.CULL_FACE) // Double-sided candidate patches (R6-11)

  // WP2 #7: Camera bounds computed strictly from valid GLB or PCD bounds
  const b = parsedScene.value?.bounds ?? props.pcdLod?.boundsGltf
  if (!b) return
  const cx = (b.min[0] + b.max[0]) * 0.5 + userPanX.value
  const cy = (b.min[1] + b.max[1]) * 0.5
  const cz = (b.min[2] + b.max[2]) * 0.5 + userPanZ.value
  const span = Math.max(12, Math.hypot(b.max[0] - b.min[0], b.max[2] - b.min[2]))
  const dist = span * 0.78 * userZoomScale.value
  const isTop = effectiveMode.value === '2D' || cameraCorner.value === 'TOP'
  const az = cornerAzimuthRad(cameraCorner.value) + props.orbitYawOffsetRad + userYawOffset.value
  const eye: Vec3 = isTop
    ? [cx, cy + dist * 1.15, cz + 0.01]
    : [cx + Math.cos(az) * dist * 0.72, cy + dist * 0.55, cz + Math.sin(az) * dist * 0.72]
  const proj = mat4Perspective((45 * Math.PI) / 180, w / Math.max(1, h), 0.2, Math.max(500, span * 10))
  const view = mat4LookAt(eye, [cx, cy, cz], [0, 1, 0])
  const mvp = mat4Multiply(proj, view)
  lastMvp = mvp

  let drewGeometry = false

  // 1. Observed GLB candidate surfaces
  if (effectiveMode.value !== 'RAW' && meshDrawItems.length > 0) {
    gl.useProgram(meshProg)
    gl.uniformMatrix4fv(gl.getUniformLocation(meshProg, 'uMvp'), false, mvp)
    const posLoc = gl.getAttribLocation(meshProg, 'aPos')
    const colorLoc = gl.getUniformLocation(meshProg, 'uBaseColor')
    gl.enableVertexAttribArray(posLoc)
    for (const item of meshDrawItems) {
      gl.uniform3fv(colorLoc, item.isVertical ? [0.64, 0.73, 0.84] : [0.46, 0.52, 0.60])
      gl.bindBuffer(gl.ARRAY_BUFFER, item.vbo)
      gl.vertexAttribPointer(posLoc, 3, gl.FLOAT, false, 0, 0)
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, item.ibo)
      gl.drawElements(gl.TRIANGLES, item.count, gl.UNSIGNED_INT, 0)
      drewGeometry = true
    }
    gl.disableVertexAttribArray(posLoc)
  }

  // 2. Real PCD LOD point cloud layer (always on in RAW, auto-on when PCD is sole base geometry)
  if (pcdVbo && pcdIntVbo && pcdCount > 0 && (effectiveMode.value === 'RAW' || showPcdLayer.value)) {
    gl.useProgram(pcdProg)
    gl.uniformMatrix4fv(gl.getUniformLocation(pcdProg, 'uMvp'), false, mvp)
    gl.uniform1f(gl.getUniformLocation(pcdProg, 'uMinY'), props.pcdLod?.boundsGltf.min[1] ?? -2)
    gl.uniform1f(gl.getUniformLocation(pcdProg, 'uMaxY'), props.pcdLod?.boundsGltf.max[1] ?? 10)
    const modeInt = pcdColorMode.value === 'MONO' ? 0 : pcdColorMode.value === 'HEIGHT' ? 2 : 1
    gl.uniform1i(gl.getUniformLocation(pcdProg, 'uColorMode'), modeInt)
    const pLoc = gl.getAttribLocation(pcdProg, 'aPos')
    const iLoc = gl.getAttribLocation(pcdProg, 'aInt')
    gl.bindBuffer(gl.ARRAY_BUFFER, pcdVbo)
    gl.enableVertexAttribArray(pLoc)
    gl.vertexAttribPointer(pLoc, 3, gl.FLOAT, false, 0, 0)
    gl.bindBuffer(gl.ARRAY_BUFFER, pcdIntVbo)
    gl.enableVertexAttribArray(iLoc)
    gl.vertexAttribPointer(iLoc, 1, gl.FLOAT, false, 0, 0)
    gl.drawArrays(gl.POINTS, 0, pcdCount)
    gl.disableVertexAttribArray(pLoc)
    gl.disableVertexAttribArray(iLoc)
    drewGeometry = true
  }

  // 3. Semantic overlays (ONLY when CONFIRMED_DISPLAY with validated DisplaySceneManifest — WP3)
  if (
    isConfirmedDisplay.value &&
    (props.parkingSlots.length > 0 ||
      props.routes.length > 0 ||
      props.alarms.length > 0 ||
      (props.vehiclePose && props.vehiclePose.state === 'LIVE'))
  ) {
    gl.useProgram(lineProg)
    gl.uniformMatrix4fv(gl.getUniformLocation(lineProg, 'uMvp'), false, mvp)
    const lLoc = gl.getAttribLocation(lineProg, 'aPos')
    const cLoc = gl.getUniformLocation(lineProg, 'uColor')
    const tmpBuf = gl.createBuffer()!
    gl.bindBuffer(gl.ARRAY_BUFFER, tmpBuf)
    gl.enableVertexAttribArray(lLoc)
    // 3a. Parking slot polygons
    for (const slot of props.parkingSlots) {
      if (slot.polygon.length < 3) continue
      const verts: number[] = []
      for (const pt of slot.polygon) {
        const q = mapToGltf([pt.x, pt.y, 0.15], props.originXyz, props.rotation)
        verts.push(q[0], q[1], q[2])
      }
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(verts), gl.STREAM_DRAW)
      gl.vertexAttribPointer(lLoc, 3, gl.FLOAT, false, 0, 0)
      const sel = slot.slot_id === props.selectedSlotId
      gl.uniform4fv(cLoc, sel ? [0.13, 0.83, 0.93, 1.0] : [0.75, 0.82, 0.90, 0.95])
      gl.drawArrays(gl.LINE_LOOP, 0, slot.polygon.length)
    }
    // 3b. Patrol route polylines
    for (const route of props.routes) {
      if (route.points.length < 2) continue
      const rVerts: number[] = []
      for (const pt of route.points) {
        const q = mapToGltf([pt.x, pt.y, 0.25], props.originXyz, props.rotation)
        rVerts.push(q[0], q[1], q[2])
      }
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(rVerts), gl.STREAM_DRAW)
      gl.vertexAttribPointer(lLoc, 3, gl.FLOAT, false, 0, 0)
      gl.uniform4fv(cLoc, [0.96, 0.62, 0.04, 0.95])
      gl.drawArrays(gl.LINE_STRIP, 0, route.points.length)
    }
    // 3c. Active fire alarm spatial markers
    for (const alarm of props.alarms) {
      const base = mapToGltf([alarm.x, alarm.y, 0.15], props.originXyz, props.rotation)
      const top = mapToGltf([alarm.x, alarm.y, 2.2], props.originXyz, props.rotation)
      const aVerts = new Float32Array([base[0], base[1], base[2], top[0], top[1], top[2]])
      gl.bufferData(gl.ARRAY_BUFFER, aVerts, gl.STREAM_DRAW)
      gl.vertexAttribPointer(lLoc, 3, gl.FLOAT, false, 0, 0)
      gl.uniform4fv(cLoc, [0.94, 0.27, 0.27, 1.0])
      gl.drawArrays(gl.LINES, 0, 2)
      gl.drawArrays(gl.POINTS, 0, 2)
    }
    // 3d. WP4: Unified 3.0m x 1.5m URDF ground footprint + heading (no invented Z vehicle height)
    if (props.vehiclePose && props.vehiclePose.state === 'LIVE') {
      const geom = vehicleModelGeometry({
        x: props.vehiclePose.x,
        y: props.vehiclePose.y,
        yaw: props.vehiclePose.yaw,
        frame_id: 'map',
      })
      const groundCorners = geom.corners.map((pt) =>
        mapToGltf([pt.x, pt.y, 0.05], props.originXyz, props.rotation),
      )
      const footprintLines: number[] = []
      for (let i = 0; i < groundCorners.length; i++) {
        const j = (i + 1) % groundCorners.length
        footprintLines.push(...groundCorners[i], ...groundCorners[j])
      }
      const ctr = mapToGltf([geom.center.x, geom.center.y, 0.08], props.originXyz, props.rotation)
      const nose = mapToGltf([geom.heading.x, geom.heading.y, 0.08], props.originXyz, props.rotation)
      footprintLines.push(...ctr, ...nose)
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(footprintLines), gl.STREAM_DRAW)
      gl.vertexAttribPointer(lLoc, 3, gl.FLOAT, false, 0, 0)
      gl.uniform4fv(cLoc, [0.22, 0.74, 0.97, 1.0])
      gl.drawArrays(gl.LINES, 0, footprintLines.length / 3)
    }
    gl.disableVertexAttribArray(lLoc)
    gl.deleteBuffer(tmpBuf)
  }

  if (drewGeometry && firstVisibleFrameMs.value === null) {
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
    firstVisibleFrameMs.value = Math.round((now - mountedAtMs) * 100) / 100
  }
  emit('render-stats', getRenderStats())
}

function renderFrame() {
  if (gl) {
    renderWebGL2()
    return
  }
  // Never pretend a blank Canvas2D is a real 2D navigation map; parent switches to SceneMapCanvas on fallback.
  const canvas = canvasRef.value
  if (!canvas) return
  let ctx: CanvasRenderingContext2D | null = null
  try {
    ctx = canvas.getContext('2d')
  } catch {
    ctx = null
  }
  if (!ctx) return
  ctx.fillStyle = '#141923'
  ctx.fillRect(0, 0, canvas.width, canvas.height)
}

watch(
  () => [props.scopeKey, props.vehicleId],
  () => {
    // WP2 #10: Immediately clear GPU buffers & cached MVP on vehicle/session/permission change
    disposeGpuBuffers()
    lastMvp = null
    firstVisibleFrameMs.value = null
    validateAndLoadAssets(props.glbBuffer)
    uploadSceneToGpu()
    renderFrame()
  },
)

watch(
  () => [props.glbBuffer, props.pcdLod, props.manifest, props.reviewStatus, props.actualDisplaySha256],
  () => {
    firstVisibleFrameMs.value = null
    validateAndLoadAssets(props.glbBuffer)
    uploadSceneToGpu()
    renderFrame()
  },
  { immediate: true },
)

watch(
  () => [
    props.selectedSlotId,
    props.parkingSlots,
    props.routes,
    props.alarms,
    props.vehiclePose,
    props.orbitYawOffsetRad,
  ],
  () => renderFrame(),
)

onMounted(() => {
  mountedAtMs = typeof performance !== 'undefined' ? performance.now() : Date.now()
  initWebGL2()
  uploadSceneToGpu()
  renderFrame()
})

onUnmounted(() => {
  disposeGpuBuffers()
  if (gl) {
    if (meshProg) gl.deleteProgram(meshProg)
    if (pcdProg) gl.deleteProgram(pcdProg)
    if (lineProg) gl.deleteProgram(lineProg)
    gl = null
  }
  parsedScene.value = null
})

defineExpose({
  renderFrame,
  setCorner,
  setMode,
  resetCamera,
  rendererKind,
  gpuRendererLabel,
  getRenderStats,
  readNonBackgroundPixelCount,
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
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 10px;
  background: #1b2230;
  font-size: 12px;
}
.vp-identity-banner {
  padding: 5px 10px;
  background: rgba(245, 158, 11, 0.16);
  border-top: 1px solid rgba(245, 158, 11, 0.35);
  border-bottom: 1px solid rgba(245, 158, 11, 0.35);
  color: #fcd34d;
  font-size: 12px;
  font-weight: 600;
}
.vp-mode-group,
.vp-camera-group,
.vp-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.vp-btn,
.vp-select {
  background: #273245;
  color: #e2e8f0;
  border: 1px solid #3c4b66;
  border-radius: 4px;
  padding: 3px 8px;
  font-size: 12px;
  cursor: pointer;
}
.vp-btn.active {
  background: #0ea5e9;
  border-color: #38bdf8;
  color: #0b1120;
  font-weight: 600;
}
.vp-btn-sm {
  padding: 2px 6px;
}
.vp-badge {
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
}
.vp-badge-warn {
  background: #78350f;
  color: #fde68a;
}
.vp-badge-neutral {
  background: #334155;
  color: #cbd5e1;
}
.vp-badge-info {
  background: #0c4a6e;
  color: #7dd3fc;
}
.vp-badge-err {
  background: #7f1d1d;
  color: #fecaca;
}
.vp-stage {
  position: relative;
  flex: 1;
  min-height: 420px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #141923;
  cursor: grab;
}
.vp-stage:active {
  cursor: grabbing;
}
.vp-canvas {
  width: 100%;
  height: 100%;
  display: block;
}
.vp-slot-overlay {
  position: absolute;
  left: 10px;
  bottom: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 70%;
}
.vp-slot-chip {
  background: rgba(15, 23, 42, 0.85);
  color: #e2e8f0;
  border: 1px solid #475569;
  border-radius: 4px;
  padding: 2px 8px;
  font-size: 11px;
  cursor: pointer;
}
.vp-slot-chip.selected {
  border-color: #22d3ee;
  color: #22d3ee;
}
</style>
