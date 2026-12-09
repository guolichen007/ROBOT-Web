<template>
  <div
    class="scene-viewport-3d"
    :data-mode="effectiveMode"
    :data-renderer="rendererKind"
    :data-fallback="fallbackReason || 'none'"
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
      </div>
      <div v-if="effectiveMode === '3D'" class="vp-camera-group">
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
      </div>
      <div class="vp-badges">
        <span
          v-if="reviewStatus !== 'CONFIRMED_DISPLAY'"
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

    <div class="vp-stage" @click="handleStageClick">
      <canvas ref="canvasRef" class="vp-canvas" :width="canvasWidth" :height="canvasHeight" />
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
      <span>PCD Points: {{ pcdLod ? `${pcdLod.lodPointCount}/${pcdLod.rawPointCount}` : '0' }}</span>
      <span>DoubleSided: {{ meshStats.allDoubleSided ? 'YES' : 'NO' }}</span>
      <span>GPU: {{ gpuRendererLabel }}</span>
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
  validateDisplaySceneManifest,
  type DisplaySceneManifest,
  type Mat3,
  type Vec3,
} from '@/lib/scene3d/math'
import type { ParsedPcdLod } from '@/lib/scene3d/pcd-loader'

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

const props = withDefaults(
  defineProps<{
    vehicleId?: string | null
    scopeKey?: string | null
    manifest?: DisplaySceneManifest | null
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
  }>(),
  {
    vehicleId: null,
    scopeKey: null,
    manifest: null,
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
const cameraCorner = ref<CameraPreset>('SW')
// Q11: Default lightweight GLB primary view; raw PCD LOD is opt-in on demand.
const showPcdLayer = ref<boolean>(false)
const fallbackReason = ref<string | null>(null)
const parsedScene = ref<ParsedGlbScene | null>(null)
const rendererKind = ref<'WEBGL2' | 'CANVAS2D_FALLBACK'>('CANVAS2D_FALLBACK')
const gpuRendererLabel = ref<string>('UNAVAILABLE')
let lastMvp: Float32Array | null = null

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

function setCorner(c: CameraPreset) {
  cameraCorner.value = c
  renderFrame()
}

function togglePcdLayer() {
  showPcdLayer.value = !showPcdLayer.value
  renderFrame()
}

function selectSlot(slotId: string) {
  emit('select-slot', slotId)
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
    const xi = poly[i][0], yi = poly[i][1]
    const xj = poly[j][0], yj = poly[j][1]
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-12) + xi
    if (intersect) inside = !inside
  }
  return inside
}

function handleStageClick(ev?: MouseEvent) {
  // Q11: Real geometric 3D spatial picking synced with 2D slot_id (strictly read-only, zero downlink).
  if (!ev || !canvasRef.value || !lastMvp || props.parkingSlots.length === 0) return
  const rect = canvasRef.value.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return
  const sx = ((ev.clientX - rect.left) / rect.width) * canvasRef.value.width
  const sy = ((ev.clientY - rect.top) / rect.height) * canvasRef.value.height
  const w = canvasRef.value.width
  const h = canvasRef.value.height

  // 1. Exact projected polygon hit test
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
  // 2. Nearest projected slot center within 28px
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
    if (!ctx) return
    gl = ctx
    rendererKind.value = 'WEBGL2'
    const dbg = ctx.getExtension('WEBGL_debug_renderer_info')
    if (dbg) {
      gpuRendererLabel.value = String(ctx.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || 'WEBGL2')
    } else {
      gpuRendererLabel.value = String(ctx.getParameter(ctx.RENDERER) || 'WEBGL2')
    }

    // Double-sided candidate surface shader (uses screen-space dFdx/dFdy normal with abs(dot))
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
      out float vInt;
      void main() {
        vInt = aInt;
        gl_Position = uMvp * vec4(aPos, 1.0);
        gl_PointSize = 2.2;
      }`
    const pcdFs = `#version 300 es
      precision mediump float;
      in float vInt;
      out vec4 fragColor;
      void main() {
        vec3 col = mix(vec3(0.22, 0.46, 0.68), vec3(0.75, 0.92, 1.0), clamp(vInt, 0.0, 1.0));
        fragColor = vec4(col, 0.82);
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
      fallbackReason.value = 'WEBGL_CONTEXT_LOST'
      rendererKind.value = 'CANVAS2D_FALLBACK'
      emit('fallback', 'WEBGL_CONTEXT_LOST')
    })
  } catch {
    gl = null
    rendererKind.value = 'CANVAS2D_FALLBACK'
  }
}

function disposeGpuBuffers() {
  if (!gl) return
  for (const b of glBuffers) gl.deleteBuffer(b)
  glBuffers = []
  meshDrawItems = []
  if (pcdVbo) gl.deleteBuffer(pcdVbo)
  if (pcdIntVbo) gl.deleteBuffer(pcdIntVbo)
  pcdVbo = null
  pcdIntVbo = null
  pcdCount = 0
}

function uploadSceneToGpu() {
  if (!gl) return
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
  }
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

function loadGlb(buf: ArrayBuffer | null | undefined) {
  parsedScene.value = null
  fallbackReason.value = null
  // Q05: Enforce DisplaySceneManifest validation at the real viewport entry whenever manifest is supplied
  if (props.manifest) {
    const check = validateDisplaySceneManifest(props.manifest)
    if (!check.ok) {
      const code = `MANIFEST_INVALID:${check.errors[0] || 'UNKNOWN'}`
      fallbackReason.value = code
      emit('fallback', code)
      return
    }
  }
  if (!buf) {
    if (requestedMode.value === '3D' && !props.pcdLod && props.parkingSlots.length === 0) {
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

function renderWebGL2() {
  if (!gl || !meshProg || !pcdProg || !lineProg || !canvasRef.value) return
  const w = canvasRef.value.width
  const h = canvasRef.value.height
  gl.viewport(0, 0, w, h)
  // Industrial graphite-slate background (01 §5)
  gl.clearColor(0.078, 0.098, 0.137, 1.0)
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
  gl.enable(gl.DEPTH_TEST)
  gl.disable(gl.CULL_FACE) // Double-sided candidate patches (R6-11)

  // Fit camera around observed scene bounds (or PCD bounds)
  const b = parsedScene.value?.bounds ?? props.pcdLod?.boundsGltf ?? { min: [-20, -2, -20], max: [20, 5, 20] }
  const cx = (b.min[0] + b.max[0]) * 0.5
  const cy = (b.min[1] + b.max[1]) * 0.5
  const cz = (b.min[2] + b.max[2]) * 0.5
  const span = Math.max(12, Math.hypot(b.max[0] - b.min[0], b.max[2] - b.min[2]))
  const dist = span * 0.78
  const isTop = effectiveMode.value !== '3D' || cameraCorner.value === 'TOP'
  const az = cornerAzimuthRad(cameraCorner.value) + props.orbitYawOffsetRad
  const eye: Vec3 = isTop
    ? [cx, cy + dist * 1.15, cz + 0.01]
    : [cx + Math.cos(az) * dist * 0.72, cy + dist * 0.55, cz + Math.sin(az) * dist * 0.72]
  const proj = mat4Perspective((45 * Math.PI) / 180, w / Math.max(1, h), 0.2, span * 8)
  const view = mat4LookAt(eye, [cx, cy, cz], [0, 1, 0])
  const mvp = mat4Multiply(proj, view)
  lastMvp = mvp

  // 1. Observed GLB candidate surfaces (default light-gray / vertical blue-gray)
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
    }
    gl.disableVertexAttribArray(posLoc)
  }

  // 2. Real PCD LOD point cloud layer (always on in RAW, toggleable in 3D/2D)
  if (pcdVbo && pcdIntVbo && pcdCount > 0 && (effectiveMode.value === 'RAW' || showPcdLayer.value)) {
    gl.useProgram(pcdProg)
    gl.uniformMatrix4fv(gl.getUniformLocation(pcdProg, 'uMvp'), false, mvp)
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
  }

  // 3. Parking slots, patrol routes, active alarm beacons & real-dimension vehicle footprint (Q11)
  if (
    props.parkingSlots.length > 0 ||
    props.routes.length > 0 ||
    props.alarms.length > 0 ||
    (props.vehiclePose && props.vehiclePose.state === 'LIVE')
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
    // 3b. Patrol route polylines (amber/gold)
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
    // 3c. Active fire alarm spatial markers (crimson vertical beacon + base ring)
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
    // 3d. Real-dimension vehicle footprint box (1.2m L x 0.8m W x 0.9m H) + heading arrow
    if (props.vehiclePose && props.vehiclePose.state === 'LIVE') {
      const { x, y, yaw } = props.vehiclePose
      const c = Math.cos(yaw)
      const s = Math.sin(yaw)
      const hl = 0.6
      const hw = 0.4
      const cornersWorld: Array<[number, number]> = [
        [x + c * hl - s * hw, y + s * hl + c * hw],
        [x + c * hl + s * hw, y + s * hl - c * hw],
        [x - c * hl + s * hw, y - s * hl - c * hw],
        [x - c * hl - s * hw, y - s * hl + c * hw],
      ]
      const bot = cornersWorld.map(([wx, wy]) => mapToGltf([wx, wy, 0.05], props.originXyz, props.rotation))
      const top = cornersWorld.map(([wx, wy]) => mapToGltf([wx, wy, 0.95], props.originXyz, props.rotation))
      const boxLines: number[] = []
      for (let i = 0; i < 4; i++) {
        const j = (i + 1) % 4
        boxLines.push(...bot[i], ...bot[j], ...top[i], ...top[j], ...bot[i], ...top[i])
      }
      const nose = mapToGltf([x + c * 1.4, y + s * 1.4, 0.5], props.originXyz, props.rotation)
      const ctr = mapToGltf([x, y, 0.5], props.originXyz, props.rotation)
      boxLines.push(...ctr, ...nose)
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(boxLines), gl.STREAM_DRAW)
      gl.vertexAttribPointer(lLoc, 3, gl.FLOAT, false, 0, 0)
      gl.uniform4fv(cLoc, [0.22, 0.74, 0.97, 1.0])
      gl.drawArrays(gl.LINES, 0, boxLines.length / 3)
    }
    gl.disableVertexAttribArray(lLoc)
    gl.deleteBuffer(tmpBuf)
  }
}

function renderFrame() {
  if (gl) {
    renderWebGL2()
    return
  }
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
    // Q11: Immediately clear GPU buffers & cached MVP on vehicle/session/permission change
    disposeGpuBuffers()
    lastMvp = null
    if (props.glbBuffer || props.pcdLod) {
      loadGlb(props.glbBuffer)
      uploadSceneToGpu()
    }
    renderFrame()
  },
)

watch(
  () => [props.glbBuffer, props.pcdLod, props.manifest],
  () => {
    loadGlb(props.glbBuffer)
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

defineExpose({ renderFrame, setCorner, setMode, rendererKind, gpuRendererLabel })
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
.vp-badge-info {
  background: #0c4a6e;
  color: #bae6fd;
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
  min-height: 360px;
}
.vp-canvas {
  width: 100%;
  height: auto;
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
