<script setup lang="ts">
/**
 * WEB-R2 real scene map (V2.1 storage): verified display layer + business overlay in ONE SVG
 * user space (image pixel edges). Pan / zoom / full / default / follow only move the viewBox.
 * Reference route = XML order (dashed), never a planned path; no planned path or trajectory is
 * drawn without a real source. The vehicle is drawn LIVE only on a fresh, same-boot, same-map
 * pose; stale / offline poses are a labelled ghost with their timestamp; unknown or foreign
 * poses are not drawn at all (never placed at HOME). Fire alarms carry no map identity here, so
 * they stay an independent alert and are never given an invented map position.
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { FullscreenIcon, ZoomInIcon, ZoomOutIcon } from 'tdesign-icons-vue-next'
import VehicleImageSprite, { type VehicleSpriteState } from '@/components/VehicleImageSprite.vue'
import {
  fetchLayerUrl,
  loadNavImage,
  type ConsoleView,
  type PoseState,
  type ServerPoint,
  type ServerSlot,
} from '@/lib/scene-api'
import { rasterizePgm, decodePgm, verifyNavAsset } from '@/lib/map-asset'
import {
  SceneGrid,
  collectSceneBusinessGeometry,
  matchAspect,
  scaleBar,
  zoomAt,
  type UV,
  type ViewBox,
} from '@/lib/scene-view'
import { doorBandCorners, vehicleCorners } from '@/lib/operation-geometry'
import { vehicleModelGeometry, vehicleSpriteRotationDeg, type ProjectedModel } from '@/lib/vehicle-model'
import type { PoseTrackPoint } from '@/lib/pose-track'
import { PoseBuffer, dampFollowViewBox, type PoseBufferIdentity } from '@/lib/pose-buffer'
import { computeSha256Hex, type ParsedPcdLod } from '@/lib/scene3d/pcd-loader'
import {
  checkSiteVisualCompatibility,
  resolveSiteVisualState,
  type SiteVisualManifest,
} from '@/lib/site-visual'
import siteVisualManifestJson from '@/assets/site_visual/r002-2d-v2/site_visual_manifest.json'
import siteVisualOverlayAssetUrl from '@/assets/site_visual/r002-2d-v2/site_visual_2d.webp?url'
import { R002_REGISTERED_52_SLOTS } from '@/lib/site-visual-slots'
import type { Alarm } from '@/types'

export interface SceneMapChromeMeta {
  mapCode: string
  resolution: number
  widthPx: number
  heightPx: number
  loadLabel: string
  loadTone: 'ok' | 'loading' | 'error'
  poseLabel: string
  poseTone: 'live' | 'warn' | 'muted'
  coords: { x: number; y: number } | null
  yawDeg: number | null
  follow: boolean
  isLive: boolean
  panZoomUnlocked: boolean
}

const props = withDefaults(
  defineProps<{
    view: ConsoleView
    poseState: PoseState
    alarms?: Alarm[]
    selectedPointId?: string | null
    showRoute?: boolean
    showPoints?: boolean
    /** W1 §5.3: highlighted parking slot; clicking a slot emits slotClick (never motion) */
    selectedSlotId?: string | null
    showSlots?: boolean
    /** POC-03: Parking slot code labels hidden by default on home digital twin */
    showSlotLabels?: boolean
    /** G2-C 有界位姿轨迹（仅 LIVE 入轨；boot/map/frame 边界已在 composable 内重置） */
    track?: PoseTrackPoint[]
    /** WP5: Optional detached PCD BEV diagnostic overlay (read-only SAMPLE_PREVIEW, never persisted) */
    pcdOverlayLod?: ParsedPcdLod | null
    showPcdOverlay?: boolean
    /** POC-05: Optional real URDF 3.0x1.5m ground footprint overlay under PNG sprite */
    showVehicleFootprint?: boolean
    /** POC-06: Optional deterministic SIM preview pose (explicitly marked SIM_PREVIEW, never LIVE) */
    simPreviewPose?: { x: number; y: number; yaw: number } | null
    /** POC-02: Georeferenced SITE_VISUAL overlay (default OFF; requires exact nav_map + SVG SHA match) */
    showSiteVisual?: boolean
    siteVisualManifestOverride?: SiteVisualManifest | null
    siteVisualSvgShaOverride?: string | null
    /** 操作员工作台外置栏模式：隐藏画布内浮层胶囊/元数据/图例，通过 metaChange 统一渲染到顶栏与底栏 */
    externalChrome?: boolean
    /** 当前选中巡检路径的真实世界航点（优先于默认参考线绘制，用于多条巡检路径切换实时高亮） */
    overlayRouteWaypoints?: Array<{ name: string; x: number; y: number }> | null
  }>(),
  {
    alarms: () => [],
    selectedPointId: null,
    showRoute: true,
    showPoints: true,
    selectedSlotId: null,
    showSlots: true,
    showSlotLabels: false,
    pcdOverlayLod: null,
    showPcdOverlay: false,
    showVehicleFootprint: false,
    simPreviewPose: null,
    showSiteVisual: false,
    siteVisualManifestOverride: null,
    siteVisualSvgShaOverride: null,
    externalChrome: false,
    overlayRouteWaypoints: null,
  },
)
const emit = defineEmits<{
  pointClick: [point: ServerPoint]
  slotClick: [slot: ServerSlot]
  metaChange: [meta: SceneMapChromeMeta]
}>()

const scene = computed(() => props.view.scene!)
const grid = computed(
  () =>
    new SceneGrid({
      width_px: scene.value.nav_map.width_px,
      height_px: scene.value.nav_map.height_px,
      resolution_m_per_px: scene.value.nav_map.resolution_m_per_px,
      origin: scene.value.nav_map.origin,
    }),
)
const layers = computed(() => scene.value.display_layers ?? [])
const layerKind = ref<'OPERATIONAL' | 'RAW'>('OPERATIONAL')
const activeLayer = computed(
  () => layers.value.find((l) => l.kind === layerKind.value) ?? layers.value[0] ?? null,
)
const imageUrl = ref('')
const imageError = ref('')
// A2 资产状态机：LOADING → READY / UNAVAILABLE / CHECKSUM_MISMATCH（MAP_ASSET_UNAVAILABLE 显式失败，绝不空白伪装成功）
type MapAssetState = 'LOADING' | 'READY' | 'UNAVAILABLE' | 'CHECKSUM_MISMATCH'
const assetState = ref<MapAssetState>('LOADING')
const assetSource = ref<'display-layer' | 'nav-map-raw' | 'none'>('none')
// R1-MAP-01：栅格实际加载/绘制证据（SVG image 完成解码才算绘制，非仅容器存在）
const rasterLoaded = ref(false)
function onRasterLoad(): void {
  rasterLoaded.value = true
}
function resetRaster(): void {
  rasterLoaded.value = false
  imageError.value = ''
}
watch(imageUrl, resetRaster)

const frame = ref<HTMLDivElement>()
const svg = ref<SVGSVGElement>()
const size = ref({ width: 900, height: 560 })
/** requested camera; the drawn viewBox is it matched to the viewport aspect (never drifts) */
const cam = ref<ViewBox>({ x: 0, y: 0, w: 100, h: 100 })
const vb = computed<ViewBox>(() => matchAspect(cam.value, size.value))
const follow = ref(false)
const cursor = ref<{ x: number; y: number } | null>(null)
let drag: { u: number; v: number } | null = null
let observer: ResizeObserver | undefined

const toUv = (p: { x: number; y: number }) => grid.value.worldToUv(p)
const points = computed(() => scene.value.points)
// W1 §5.3: V2 parking slots (same world transform as every other layer; click previews only)
// When on matched outdoor_2d.pgm without server slots yet, show exact geo-registered 52 slots (A-01 ~ A-52).
const slots = computed<ServerSlot[]>(() => {
  const serverSlots = scene.value.parking_slots ?? []
  if (serverSlots.length > 0) return serverSlots
  if (siteVisualCompatible.value) return R002_REGISTERED_52_SLOTS
  return []
})
const slotUv = computed(() =>
  slots.value.map((s) => ({
    slot: s,
    polygon: s.polygon
      .map((v) => toUv(v))
      .map((uv) => `${uv.u},${uv.v}`)
      .join(' '),
    center: toUv({ x: s.center_x, y: s.center_y }),
  })),
)
function onSlotClick(slot: ServerSlot): void {
  // no motion: the click only selects / previews the slot and its associated targets
  emit('slotClick', slot)
}
const pointUv = computed(() =>
  points.value.map((p) => ({
    point: p,
    uv: toUv(p),
    heading: grid.value.headingDeg(p, p.yaw),
  })),
)
/**
 * WEB-R3 label avoidance: points closer than ~34 screen px (e.g. WP08 / HOME, WP02 / WP06 / WP07
 * on corp) get their labels fanned out to distinct sides instead of stacking on each other. The
 * map geometry is untouched; only the label anchor (screen-constant offset) changes.
 */
const LABEL_SLOTS = [
  { x: 0, y: -13, anchor: 'middle' },
  { x: 0, y: 23, anchor: 'middle' },
  { x: 13, y: 4, anchor: 'start' },
  { x: -13, y: 4, anchor: 'end' },
] as const
const labelSlot = computed(() => {
  const near = 34 * k.value
  const out = new Map<string, (typeof LABEL_SLOTS)[number]>()
  pointUv.value.forEach((item, i) => {
    const used = new Set<number>()
    pointUv.value.slice(0, i).forEach((other) => {
      if (Math.hypot(other.uv.u - item.uv.u, other.uv.v - item.uv.v) < near)
        used.add(LABEL_SLOTS.indexOf(out.get(other.point.point_id)!))
    })
    const free = LABEL_SLOTS.findIndex((_, idx) => !used.has(idx))
    out.set(item.point.point_id, LABEL_SLOTS[free < 0 ? 0 : free])
  })
  return out
})
const byId = computed(() => new Map(points.value.map((p) => [p.point_id, p])))
const routeLines = computed(() =>
  scene.value.routes.map((r) => ({
    code: r.code,
    points: r.points
      .map((ref) => byId.value.get(ref.point_id))
      .filter((p): p is ServerPoint => Boolean(p))
      .map((p) => toUv(p))
      .map((uv) => `${uv.u},${uv.v}`)
      .join(' '),
  })),
)
/** A1：选中 FIRE_OPERATION 点 → 车体 + 门帘候选带预览（纯几何绘制；权威数值在点位栏预检） */
const selectedOpPolygons = computed(() => {
  const point = points.value.find((p) => p.point_id === props.selectedPointId)
  if (!point || point.kind !== 'FIRE_OPERATION') return null
  const pose = { x: point.x, y: point.y, yaw: point.yaw, frame_id: 'map' as const }
  const body = vehicleCorners(pose)
  const band = doorBandCorners(pose)
  const pts = (poly: { x: number; y: number }[]) =>
    poly
      .map((p) => toUv(p))
      .map((uv) => `${uv.u},${uv.v}`)
      .join(' ')
  return { body: pts(body), band: pts(band) }
})
/** user units per screen pixel: markers keep a constant on-screen size */
const k = computed(() => vb.value.w / Math.max(1, size.value.width))
const bar = computed(() => scaleBar(grid.value.r, 1 / k.value))
/** POC-03: merged business geometry (slot polygons + points + routes), never includes live vehicle pose */
const pointsView = () => grid.value.boundsView(collectSceneBusinessGeometry(scene.value))
const defaultView = (): ViewBox => {
  const geom = collectSceneBusinessGeometry(scene.value)
  const effectiveGeom = geom.length ? geom : slots.value.flatMap((s) => s.polygon)
  if (!effectiveGeom.length) return grid.value.full()
  const b = grid.value.boundsView(effectiveGeom, 7)
  // Compact fit around the parking lot & site boundaries (like Fig. 2) with light top chip headroom
  return { x: b.x, y: b.y - b.h * 0.06, w: b.w, h: b.h * 1.1 }
}

// ---------------------------------------------------------------- vehicle pose
const pose = computed(() => props.view.pose)
const poseUv = computed<UV | null>(() =>
  pose.value.x != null && pose.value.y != null && props.poseState !== 'HIDDEN'
    ? toUv({ x: pose.value.x, y: pose.value.y })
    : null,
)
const poseBuffer = new PoseBuffer(32)
const smoothedLivePose = ref<{ x: number; y: number; yaw: number } | null>(null)
let motionRafId = 0
let motionLastFrameMs = 0

const currentPoseIdentity = computed<PoseBufferIdentity>(() => ({
  vehicle_id: props.view.vehicle_id ?? null,
  boot_id: pose.value.boot_id ?? null,
  map_version: `${scene.value.scene_id}:${scene.value.version}`,
  mapping_session_id: (scene.value as { mapping_session_id?: string | null }).mapping_session_id ?? null,
  frame_id: pose.value.frame_id ?? null,
}))

const effectivePoseWorld = computed<{ x: number; y: number; yaw: number } | null>(() => {
  if ((props.poseState === 'LIVE' || props.poseState === 'UNVERIFIED') && smoothedLivePose.value) {
    return smoothedLivePose.value
  }
  if (pose.value.x != null && pose.value.y != null && props.poseState !== 'HIDDEN' && props.poseState !== 'UNKNOWN') {
    return { x: pose.value.x, y: pose.value.y, yaw: pose.value.theta ?? 0 }
  }
  if (props.simPreviewPose) return props.simPreviewPose
  return null
})

/** 按真实单车位尺寸（1.9m × 2.85m，保持 2:3 车模比例）在地图 UV 空间缩放，避免车模盖住多个车位 */
const slotSizedVehicleUv = computed(() => {
  if (!props.externalChrome) return null
  const r = Math.max(0.01, grid.value.r)
  return { width: 1.9 / r, height: 2.85 / r }
})

const displayPoseUv = computed<UV | null>(() =>
  effectivePoseWorld.value ? toUv({ x: effectivePoseWorld.value.x, y: effectivePoseWorld.value.y }) : null,
)
const poseSpriteRotation = computed(() =>
  effectivePoseWorld.value
    ? vehicleSpriteRotationDeg(
        grid.value,
        { x: effectivePoseWorld.value.x, y: effectivePoseWorld.value.y },
        effectivePoseWorld.value.yaw,
      )
    : 0,
)
const vehicleSpriteState = computed<VehicleSpriteState>(() => {
  if (props.poseState === 'LIVE' && effectivePoseWorld.value) return 'LIVE'
  if (props.poseState === 'UNVERIFIED' && effectivePoseWorld.value) return 'UNVERIFIED'
  if (props.poseState === 'STALE' && effectivePoseWorld.value) return 'STALE'
  if (props.poseState === 'OFFLINE' && effectivePoseWorld.value) return 'OFFLINE'
  if (props.simPreviewPose && (props.poseState === 'HIDDEN' || props.poseState === 'UNKNOWN')) {
    return 'SIM_PREVIEW'
  }
  return 'HIDDEN'
})

function stopMotionLoop(): void {
  if (motionRafId && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(motionRafId)
  }
  motionRafId = 0
  motionLastFrameMs = 0
}

function stepMotionLoop(nowMs: number): void {
  motionRafId = 0
  const dtSec = motionLastFrameMs > 0 ? (nowMs - motionLastFrameMs) / 1000 : 1 / 60
  motionLastFrameMs = nowMs

  if (props.poseState === 'LIVE' || props.poseState === 'UNVERIFIED') {
    const sampled = poseBuffer.sampleAt(Date.now(), 120)
    if (sampled) {
      smoothedLivePose.value = { x: sampled.x, y: sampled.y, yaw: sampled.yaw }
    }
  }

  if (follow.value) {
    if (!isLive.value || pcdDiagnosticActive.value || !displayPoseUv.value) {
      follow.value = false
    } else if (!drag) {
      cam.value = dampFollowViewBox(vb.value, displayPoseUv.value, dtSec, 0.22, 0.08)
    }
  }

  if (((props.poseState === 'LIVE' || props.poseState === 'UNVERIFIED') && poseBuffer.length > 0) || follow.value) {
    if (typeof requestAnimationFrame === 'function') {
      motionRafId = requestAnimationFrame(stepMotionLoop)
    }
  }
}

function ensureMotionLoop(): void {
  if (motionRafId || typeof requestAnimationFrame !== 'function') return
  if (((props.poseState === 'LIVE' || props.poseState === 'UNVERIFIED') && poseBuffer.length > 0) || follow.value) {
    motionLastFrameMs = 0
    motionRafId = requestAnimationFrame(stepMotionLoop)
  }
}
/** G2-B R002 车模：世界几何投影到 UV；无 pose / HIDDEN / 缺 yaw 一律不绘制（不画原点假车）。 */
const poseModel = computed<ProjectedModel | null>(() => {
  if (!poseUv.value || pose.value.x == null || pose.value.y == null) return null
  if (pose.value.theta == null || props.poseState === 'HIDDEN') return null
  const model = vehicleModelGeometry({
    x: pose.value.x,
    y: pose.value.y,
    yaw: pose.value.theta,
    frame_id: 'map',
  })
  const project = (p: { x: number; y: number }) => toUv(p)
  return {
    corners: model.corners.map(project),
    center: project(model.center),
    front: project(model.front),
    rear: project(model.rear),
    heading: project(model.heading),
  }
})
const isLive = computed(() => props.poseState === 'LIVE' && Boolean(poseUv.value))
const isGhost = computed(
  () => Boolean(poseUv.value) && (props.poseState === 'STALE' || props.poseState === 'OFFLINE'),
)
const timeOf = (iso: string | null) =>
  iso ? new Date(iso).toLocaleTimeString('zh-CN', { hour12: false }) : '--'

const MODE_LABEL: Record<string, string> = {
  LOADED: '场景已加载（车端确认）',
  BOUND_PUBLISHED: '已发布场景 · 未加载',
  BOUND_DRAFT_PREVIEW: '草稿预览 · 未发布 · 不可用于任务',
  BOUND_ARCHIVED: '场景已归档',
}
const identity = computed(() => props.view.map_identity)
const identityLabel = computed(() => {
  const id = identity.value
  const v = id.vehicle
  if (id.state === 'MATCH') return '地图身份一致'
  if (id.state === 'MISMATCH')
    return `地图错配：车辆 ${v.map_code ?? '?'}/${v.map_version ?? '?'} ≠ 场景 ${id.scene?.map_code}/${id.scene?.map_version}`
  if (id.state === 'UNVERIFIED')
    return id.reason === 'SCENE_CHECKSUM_NOT_REGISTERED'
      ? '地图身份未核实：场景未登记车端校验和'
      : '地图身份未核实：车辆未上报校验和'
  return '车辆地图未知'
})
const poseLabel = computed(() => {
  const p = pose.value
  switch (props.poseState) {
    case 'LIVE':
      return `位姿实时 · ${p.source ?? '来源未知'} · 接收 ${timeOf(p.received_at)}`
    case 'UNVERIFIED':
      return `位姿未核实预览 · 地图身份未核实 · 接收 ${timeOf(p.received_at)}`
    case 'STALE':
      return `位姿陈旧 · 最后观测 ${timeOf(p.observed_at ?? p.received_at)}`
    case 'OFFLINE':
      return `车辆离线 · 最后位姿 ${timeOf(p.received_at)}`
    case 'HIDDEN':
      if (p.reasons.includes('POSE_FRAME_NOT_MAP')) return `位姿坐标系 ${p.frame_id ?? '?'} 不是 map，不显示`
      return identity.value.state === 'MISMATCH' ? '地图错配，不显示车辆位姿' : '车辆地图未知，不显示位姿'
    default:
      if (p.reasons.includes('POSE_YAW_MISSING')) return '车辆朝向缺失，不显示车辆姿态'
      return '车辆位置未知（不推断、不放置到 HOME）'
  }
})
/** G2-C pose 溯源：provider/frame/时间/boot/地图身份 全量挂 title（截图证据可复核） */
const poseProvenance = computed(() => {
  const p = pose.value
  const v = identity.value.vehicle
  return [
    `状态: ${props.poseState}`,
    `provider: ${p.provider ?? p.source ?? '未知'}`,
    `frame: ${p.frame_id ?? '未知'}`,
    `观测: ${p.observed_at ?? '未知'}`,
    `接收: ${p.received_at ?? '未知'}`,
    `age: ${p.age_s ?? '未知'}s（观测 ${p.observed_age_s ?? '未知'}s）`,
    `boot: ${p.boot_id ?? '未知'}`,
    `map: ${v.map_code ?? '未知'} / checksum ${v.map_checksum ?? '未上报'}`,
    `原因: ${p.reasons.join(', ') || '无'}`,
  ].join(' · ')
})
const trackPoints = computed(() =>
  (props.track ?? []).map((p) => {
    const uv = toUv({ x: p.x, y: p.y })
    return `${uv.u},${uv.v}`
  }),
)
const vehicleAlarms = computed(() =>
  props.alarms.filter((a) => a.robot_vehicle_id === props.view.vehicle_id || !a.robot_vehicle_id),
)
const palette = computed(() => {
  const p = layers.value.find((l) => l.kind === 'OPERATIONAL')?.palette as
    | Record<string, number[]>
    | undefined
  const css = (c?: number[]) => (c ? `rgb(${c.join(',')})` : 'transparent')
  return { free: css(p?.free), occupied: css(p?.occupied), unknown: css(p?.unknown) }
})
// WEB-R4 UI: points closer than this on screen are offered as a list instead of guessing
const OVERLAP_PX = 18
const overlap = ref<{ points: ServerPoint[]; x: number; y: number } | null>(null)
function onPointClick(point: ServerPoint, event: MouseEvent): void {
  const me = pointUv.value.find((i) => i.point.point_id === point.point_id)
  const near = me
    ? pointUv.value.filter((i) => Math.hypot(i.uv.u - me.uv.u, i.uv.v - me.uv.v) / k.value <= OVERLAP_PX)
    : []
  if (near.length <= 1) {
    overlap.value = null
    emit('pointClick', point)
    return
  }
  const rect = frame.value?.getBoundingClientRect()
  // keep the whole picker inside the map frame (it flips up / left near the edges)
  const estH = 56 + near.length * 30
  const x = rect ? event.clientX - rect.left + 8 : 40
  const y = rect ? event.clientY - rect.top + 8 : 40
  overlap.value = {
    points: near.map((i) => i.point),
    x: rect ? Math.max(4, Math.min(x, rect.width - 170)) : x,
    y: rect ? Math.max(4, Math.min(y, rect.height - estH - 4)) : y,
  }
}
function pickOverlap(point: ServerPoint): void {
  overlap.value = null
  emit('pointClick', point)
}
const pointKindLabel: Record<string, string> = {
  INSPECTION: '巡检点',
  FIRE_OPERATION: '消防作业点',
  RETURN_HOME: 'HOME',
  WAITING: '等待点',
  TRANSIT: '过渡点',
}
const fireOpsConfigured = computed(() => points.value.some((p) => p.kind === 'FIRE_OPERATION'))

// ---------------------------------------------------------------- camera
function svgPoint(event: { clientX: number; clientY: number }): UV | null {
  const el = svg.value
  const ctm = el?.getScreenCTM()
  if (!el || !ctm) return null
  const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(ctm.inverse())
  return { u: p.x, v: p.y }
}
const panZoomUnlocked = ref(false)
function togglePanZoomLock(): void {
  panZoomUnlocked.value = !panZoomUnlocked.value
}
function formatSlotLabel(code: string): string {
  return code.replace(/^[A-Za-z]+-/, '')
}

function zoom(factor: number, at?: UV): void {
  if (!panZoomUnlocked.value) return
  const centre = at ?? { u: vb.value.x + vb.value.w / 2, v: vb.value.y + vb.value.h / 2 }
  cam.value = zoomAt(vb.value, factor, centre, {
    minW: 40,
    maxW: Math.max(grid.value.w, grid.value.h) * 3,
  })
}
function resetDefault(): void {
  follow.value = false
  cam.value = defaultView()
}
function full(): void {
  follow.value = false
  cam.value = grid.value.full()
}
function toggleFollow(): void {
  if (!isLive.value || pcdDiagnosticActive.value) {
    follow.value = false
    return
  }
  follow.value = !follow.value
  if (follow.value && displayPoseUv.value) {
    cam.value = dampFollowViewBox(vb.value, displayPoseUv.value, 0.22, 0.02, 0.08)
    ensureMotionLoop()
  }
}
function onWheel(event: WheelEvent): void {
  if (!panZoomUnlocked.value) return
  const at = svgPoint(event)
  if (!at) return
  event.preventDefault()
  zoom(event.deltaY < 0 ? 1.2 : 1 / 1.2, at)
}
function pointerDown(event: PointerEvent): void {
  if (!panZoomUnlocked.value) return
  if (event.target instanceof Element && event.target.closest('button, [role="button"]')) return
  const at = svgPoint(event)
  if (!at) return
  drag = at
  follow.value = false // a manual pan cancels follow; it is never forced back
  ;(event.currentTarget as Element).setPointerCapture?.(event.pointerId)
}
function pointerMove(event: PointerEvent): void {
  const at = svgPoint(event)
  if (at) cursor.value = grid.value.uvToWorld(at)
  if (!drag || !at) return
  // drag anchor stays under the pointer: shift the viewBox by the user-space difference
  cam.value = { ...vb.value, x: vb.value.x + (drag.u - at.u), y: vb.value.y + (drag.v - at.v) }
}
function pointerUp(): void {
  drag = null
}
function updateSize(): void {
  if (!frame.value) return
  size.value = { width: frame.value.clientWidth || 900, height: frame.value.clientHeight || 560 }
}

watch(
  () => scene.value.scene_id,
  () => {
    follow.value = false
    cam.value = defaultView()
    layerKind.value = layers.value.some((l) => l.kind === 'OPERATIONAL') ? 'OPERATIONAL' : 'RAW'
  },
  { immediate: true },
)
watch(
  () =>
    `${scene.value.scene_id}|${activeLayer.value?.sha256 ?? ''}|${scene.value.nav_map.image_sha256 ?? ''}`,
  async () => {
    const sceneId = scene.value.scene_id
    const layerSha = activeLayer.value?.sha256 ?? null
    imageError.value = ''
    imageUrl.value = ''
    assetState.value = 'LOADING'
    assetSource.value = 'none'
    const current = () => scene.value.scene_id === sceneId && (activeLayer.value?.sha256 ?? null) === layerSha
    const layer = activeLayer.value
    if (layer && layerSha) {
      try {
        const url = await fetchLayerUrl(sceneId, layer)
        // a slower answer for a previous scene / layer is never shown
        if (!current()) return
        imageUrl.value = url
        assetState.value = 'READY'
        assetSource.value = 'display-layer'
      } catch {
        if (!current()) return
        imageError.value = '底图加载失败'
        assetState.value = 'UNAVAILABLE'
      }
      return
    }
    // A2：没有可用 display layer → canonical nav map（PGM/PNG）作 RAW 底图后备。
    // 客户端 SHA-256 对拍 nav_image_sha256；PGM 解码栅格化，PNG/JPEG 直通；原始资产不覆盖。
    const nav = scene.value.nav_map
    if (!nav?.image_url || !nav?.image_sha256) {
      if (current()) assetState.value = 'UNAVAILABLE'
      return
    }
    try {
      const bytes = await loadNavImage(scene.value)
      if (!current()) return
      const verified = await verifyNavAsset(bytes, nav.image_sha256)
      if (verified.status === 'CHECKSUM_MISMATCH') {
        assetState.value = 'CHECKSUM_MISMATCH'
        imageError.value = '导航底图校验和不符（CHECKSUM_MISMATCH）'
        return
      }
      if (verified.status !== 'OK') throw new Error('UNSUPPORTED_NAV_ASSET')
      const kind = verified.kind
      let blob: Blob | null = null
      if (kind === 'PGM_P5' || kind === 'PGM_P2') blob = await rasterizePgm(decodePgm(bytes))
      else if (kind === 'PNG') blob = new Blob([bytes.buffer as ArrayBuffer], { type: 'image/png' })
      else blob = new Blob([bytes.buffer as ArrayBuffer], { type: 'image/jpeg' })
      if (!blob) throw new Error('RASTERIZE_FAILED')
      if (!current()) return
      imageUrl.value = URL.createObjectURL(blob)
      assetState.value = 'READY'
      assetSource.value = 'nav-map-raw'
    } catch {
      if (!current()) return
      imageError.value = '导航底图加载失败'
      assetState.value = 'UNAVAILABLE'
    }
  },
  { immediate: true },
)
const pcdDiagnosticActive = computed(
  () => Boolean(props.showPcdOverlay && props.pcdOverlayLod && props.pcdOverlayLod.lodPointCount > 0),
)
const pcdCanvasRef = ref<HTMLCanvasElement | null>(null)
const pcdBevColorMode = ref<'MONO' | 'INTENSITY' | 'HEIGHT'>('MONO')
const pcdBevOpacity = ref<number>(0.72)
const pcdBevPointSize = ref<number>(1.5)
const pcdBevDrawnCount = ref<number>(0)
const pcdBevError = ref<string>('')

function renderPcdBevOverlay(): void {
  const canvas = pcdCanvasRef.value
  if (!canvas) return
  try {
    const dpr = typeof window !== 'undefined' ? Math.max(1, window.devicePixelRatio || 1) : 1
    const cssW = Math.max(1, Math.round(size.value.width))
    const cssH = Math.max(1, Math.round(size.value.height))
    const targetW = Math.round(cssW * dpr)
    const targetH = Math.round(cssH * dpr)
    if (canvas.width !== targetW) canvas.width = targetW
    if (canvas.height !== targetH) canvas.height = targetH

    const ctx = canvas.getContext('2d')
    if (!ctx) return
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, cssW, cssH)

    if (!pcdDiagnosticActive.value || !props.pcdOverlayLod) {
      pcdBevDrawnCount.value = 0
      pcdBevError.value = ''
      return
    }

    const lod = props.pcdOverlayLod
    const mapPos = lod.mapPositions
    const intensities = lod.intensities
    const count = lod.lodPointCount
    const viewBox = vb.value
    const g = grid.value
    const scaleX = cssW / Math.max(1e-6, viewBox.w)
    const scaleY = cssH / Math.max(1e-6, viewBox.h)
    const ptSize = Math.max(1, Math.min(4, pcdBevPointSize.value))
    const half = ptSize * 0.5
    const alpha = Math.max(0.15, Math.min(1, pcdBevOpacity.value))
    const zMin = lod.boundsMap.min[2]
    const zSpan = Math.max(0.001, lod.boundsMap.max[2] - zMin)

    ctx.globalAlpha = alpha
    let drawn = 0

    if (pcdBevColorMode.value === 'MONO') {
      ctx.fillStyle = '#3b82f6'
      for (let i = 0; i < count; i++) {
        const uv = g.worldToUv({ x: mapPos[i * 3], y: mapPos[i * 3 + 1] })
        const sx = (uv.u - viewBox.x) * scaleX
        const sy = (uv.v - viewBox.y) * scaleY
        if (sx < -ptSize || sx > cssW + ptSize || sy < -ptSize || sy > cssH + ptSize) continue
        ctx.fillRect(sx - half, sy - half, ptSize, ptSize)
        drawn++
      }
    } else {
      // Bucket into 8 discrete color bins for fast batched Canvas2D rendering
      const buckets: number[][] = Array.from({ length: 8 }, () => [])
      for (let i = 0; i < count; i++) {
        const uv = g.worldToUv({ x: mapPos[i * 3], y: mapPos[i * 3 + 1] })
        const sx = (uv.u - viewBox.x) * scaleX
        const sy = (uv.v - viewBox.y) * scaleY
        if (sx < -ptSize || sx > cssW + ptSize || sy < -ptSize || sy > cssH + ptSize) continue
        const t =
          pcdBevColorMode.value === 'HEIGHT'
            ? Math.max(0, Math.min(1, (mapPos[i * 3 + 2] - zMin) / zSpan))
            : Math.max(0, Math.min(1, intensities[i] ?? 0.5))
        const bin = Math.min(7, Math.floor(t * 8))
        buckets[bin].push(sx - half, sy - half)
        drawn++
      }
      const palette =
        pcdBevColorMode.value === 'HEIGHT'
          ? ['#1d4ed8', '#2563eb', '#0284c7', '#0d9488', '#16a34a', '#ca8a04', '#ea580c', '#dc2626']
          : ['#1e3a5f', '#27517e', '#32699d', '#3e82bc', '#539bd3', '#6eb4e6', '#91ccf2', '#bae6fd']
      for (let b = 0; b < 8; b++) {
        const coords = buckets[b]
        if (coords.length === 0) continue
        ctx.fillStyle = palette[b]
        for (let k = 0; k < coords.length; k += 2) {
          ctx.fillRect(coords[k], coords[k + 1], ptSize, ptSize)
        }
      }
    }
    ctx.globalAlpha = 1
    pcdBevDrawnCount.value = drawn
    pcdBevError.value = ''
  } catch (err) {
    // WP5 #7: PCD overlay failure must NEVER break 2D PGM rendering
    pcdBevDrawnCount.value = 0
    pcdBevError.value = err instanceof Error ? err.message : 'PCD_BEV_DRAW_ERROR'
  }
}

watch(
  [pcdDiagnosticActive, () => props.pcdOverlayLod, vb, size, pcdBevColorMode, pcdBevOpacity, pcdBevPointSize],
  () => {
    renderPcdBevOverlay()
  },
  { flush: 'post' },
)

const siteVisualVerifiedSha = ref<string | null>(null)
const siteVisualBlobUrl = ref<string>('')
let siteVisualVerifySeq = 0

async function verifySiteVisualSvgAsset(): Promise<void> {
  if (props.siteVisualSvgShaOverride != null) {
    siteVisualVerifiedSha.value = props.siteVisualSvgShaOverride
    return
  }
  if (siteVisualVerifiedSha.value) return
  const seq = ++siteVisualVerifySeq
  try {
    const resp = await fetch(siteVisualOverlayAssetUrl)
    if (!resp.ok) return
    const buf = await resp.arrayBuffer()
    const sha = await computeSha256Hex(buf)
    if (seq !== siteVisualVerifySeq) return
    siteVisualVerifiedSha.value = sha
    if (siteVisualBlobUrl.value) URL.revokeObjectURL(siteVisualBlobUrl.value)
    siteVisualBlobUrl.value = URL.createObjectURL(
      new Blob([buf], { type: activeSiteVisualManifest.value.overlay_mime || 'image/png' }),
    )
  } catch {
    if (seq === siteVisualVerifySeq) siteVisualVerifiedSha.value = null
  }
}

const activeSiteVisualManifest = computed<SiteVisualManifest>(
  () => (props.siteVisualManifestOverride ?? (siteVisualManifestJson as SiteVisualManifest)),
)
const siteVisualCompat = computed(() =>
  checkSiteVisualCompatibility(
    scene.value.nav_map,
    activeSiteVisualManifest.value,
    props.siteVisualSvgShaOverride ?? siteVisualVerifiedSha.value,
  ),
)
const siteVisualCompatible = computed(() => siteVisualCompat.value.compatible)
const siteVisualEnabled = computed(() => Boolean(props.showSiteVisual))
const siteVisualState = computed(() =>
  resolveSiteVisualState({
    compatible: siteVisualCompatible.value,
    assetState: assetState.value,
    rasterLoaded: rasterLoaded.value,
    pcdDiagnosticActive: pcdDiagnosticActive.value,
    enabled: siteVisualEnabled.value,
  }),
)

watch(
  [() => props.showSiteVisual, () => scene.value.nav_map.image_sha256],
  () => {
    void verifySiteVisualSvgAsset()
  },
  { immediate: true },
)

watch(
  [
    () => props.poseState,
    () => pose.value.x,
    () => pose.value.y,
    () => pose.value.theta,
    () => pose.value.received_at,
    () => pose.value.observed_at,
    currentPoseIdentity,
  ],
  () => {
    if (props.poseState !== 'LIVE' && props.poseState !== 'UNVERIFIED') {
      follow.value = false
      smoothedLivePose.value = null
      poseBuffer.reset()
      stopMotionLoop()
      return
    }
    if (pose.value.x != null && pose.value.y != null) {
      const parsedTs = pose.value.observed_at
        ? Date.parse(pose.value.observed_at)
        : pose.value.received_at
          ? Date.parse(pose.value.received_at)
          : Date.now()
      const tsMs = Number.isFinite(parsedTs) ? parsedTs : Date.now()
      poseBuffer.push(currentPoseIdentity.value, {
        x: pose.value.x,
        y: pose.value.y,
        yaw: pose.value.theta ?? 0,
        tsMs,
      })
      const sampled = poseBuffer.sampleAt(Date.now(), 120)
      if (sampled) smoothedLivePose.value = { x: sampled.x, y: sampled.y, yaw: sampled.yaw }
      ensureMotionLoop()
    }
  },
  { immediate: true },
)
watch(pcdDiagnosticActive, (active) => {
  if (active) follow.value = false
})

onMounted(() => {
  updateSize()
  cam.value = defaultView()
  observer = new ResizeObserver(updateSize)
  if (frame.value) observer.observe(frame.value)
  renderPcdBevOverlay()
  ensureMotionLoop()
})
onUnmounted(() => {
  stopMotionLoop()
  poseBuffer.reset()
  observer?.disconnect()
  if (siteVisualBlobUrl.value) {
    URL.revokeObjectURL(siteVisualBlobUrl.value)
    siteVisualBlobUrl.value = ''
  }
})
const chromeMeta = computed<SceneMapChromeMeta>(() => {
  let loadLabel = '底图加载中'
  let loadTone: 'ok' | 'loading' | 'error' = 'loading'
  if (imageError.value) {
    loadLabel = imageError.value
    loadTone = 'error'
  } else if (assetState.value === 'CHECKSUM_MISMATCH') {
    loadLabel = '底图校验异常'
    loadTone = 'error'
  } else if (assetState.value === 'UNAVAILABLE') {
    loadLabel = '底图不可用'
    loadTone = 'error'
  } else if (assetState.value === 'READY' && rasterLoaded.value) {
    loadLabel = siteVisualState.value === 'VISIBLE' ? '美化底图就绪' : '底图就绪'
    loadTone = 'ok'
  }

  let shortPoseLabel = '待定位'
  let poseTone: 'live' | 'warn' | 'muted' = 'muted'
  if (props.poseState === 'LIVE') {
    shortPoseLabel = `实时位姿 ${timeOf(pose.value.received_at)}`
    poseTone = 'live'
  } else if (props.poseState === 'UNVERIFIED') {
    shortPoseLabel = `未核实 ${timeOf(pose.value.received_at)}`
    poseTone = 'warn'
  } else if (props.poseState === 'STALE') {
    shortPoseLabel = `位姿陈旧 ${timeOf(pose.value.observed_at ?? pose.value.received_at)}`
    poseTone = 'warn'
  } else if (props.poseState === 'OFFLINE') {
    shortPoseLabel = `最后位姿 ${timeOf(pose.value.received_at)}`
    poseTone = 'warn'
  }

  const coords = cursor.value
    ? { x: cursor.value.x, y: cursor.value.y }
    : effectivePoseWorld.value
      ? { x: effectivePoseWorld.value.x, y: effectivePoseWorld.value.y }
      : null

  let yawDeg: number | null = null
  const rawYaw = effectivePoseWorld.value?.yaw
  if (typeof rawYaw === 'number' && Number.isFinite(rawYaw)) {
    // 归一化到 (-180°, 180°]，与 ROS 地图坐标系航向角一致
    let deg = ((rawYaw * 180) / Math.PI) % 360
    if (deg > 180) deg -= 360
    if (deg <= -180) deg += 360
    yawDeg = deg
  }

  return {
    mapCode: scene.value.map_code || 'OUTDOOR_2D',
    resolution: scene.value.nav_map.resolution_m_per_px,
    widthPx: scene.value.nav_map.width_px,
    heightPx: scene.value.nav_map.height_px,
    loadLabel,
    loadTone,
    poseLabel: shortPoseLabel,
    poseTone,
    coords,
    yawDeg,
    follow: follow.value,
    isLive: isLive.value,
    panZoomUnlocked: panZoomUnlocked.value,
  }
})

watch(
  chromeMeta,
  (meta) => {
    emit('metaChange', meta)
  },
  { immediate: true },
)

defineExpose({
  vb,
  follow,
  layerKind,
  pcdBevDrawnCount,
  siteVisualCompatible,
  siteVisualEnabled,
  siteVisualState,
  panZoomUnlocked,
  toggleFollow,
  togglePanZoomLock,
})
</script>

<template>
  <div
    ref="frame"
    class="map-canvas operations-map scene-map"
    :class="{ 'has-site-visual': siteVisualState === 'VISIBLE', 'pan-zoom-locked': !panZoomUnlocked }"
    data-testid="scene-map"
    :data-scene-id="scene.scene_id"
    :data-layer="activeLayer?.kind || 'NONE'"
    :data-points-viewbox="`${pointsView().x} ${pointsView().y} ${pointsView().w} ${pointsView().h}`"
    :data-viewbox="`${vb.x.toFixed(1)} ${vb.y.toFixed(1)} ${vb.w.toFixed(1)} ${vb.h.toFixed(1)}`"
    :data-pose-state="poseState"
    :data-identity="identity.state"
    :data-grid-loaded="Boolean(imageUrl) && rasterLoaded"
    :data-asset-state="assetState"
    :data-asset-source="assetSource"
    :data-map-resolution="scene.nav_map.resolution_m_per_px"
    :data-map-width="scene.nav_map.width_px"
    :data-map-height="scene.nav_map.height_px"
    :data-map-origin="`${scene.nav_map.origin.x},${scene.nav_map.origin.y},${scene.nav_map.origin.yaw ?? ''}`"
    :data-pcd-bev-active="pcdDiagnosticActive ? 'true' : 'false'"
    :data-pcd-bev-drawn="pcdBevDrawnCount"
    :data-site-visual-state="siteVisualState"
    :data-site-visual-compatible="siteVisualCompatible ? 'true' : 'false'"
    :data-site-visual-reason="siteVisualCompat.reason"
    :data-follow-active="follow ? 'true' : 'false'"
    @pointerdown="pointerDown"
    @pointermove="pointerMove"
    @pointerup="pointerUp"
    @pointercancel="pointerUp"
    @pointerleave="cursor = null"
    @wheel="onWheel"
  >
    <svg
      ref="svg"
      :viewBox="`${vb.x} ${vb.y} ${vb.w} ${vb.h}`"
      preserveAspectRatio="xMidYMid meet"
      role="img"
      :aria-label="`场景地图 ${scene.map_code} ${scene.version}`"
    >
      <rect :x="vb.x" :y="vb.y" :width="vb.w" :height="vb.h" class="scene-void" />
      <image
        v-if="imageUrl"
        :href="imageUrl"
        x="0"
        y="0"
        :width="grid.w"
        :height="grid.h"
        preserveAspectRatio="none"
        class="scene-base"
        :data-sha="activeLayer?.sha256"
        @load="onRasterLoad"
        @error="imageError = 'RASTER_LOAD_FAILED'"
      />
      <image
        v-if="siteVisualState === 'VISIBLE'"
        :href="siteVisualOverlayAssetUrl || siteVisualBlobUrl"
        x="0"
        y="0"
        :width="grid.w"
        :height="grid.h"
        preserveAspectRatio="none"
        class="scene-site-visual"
        data-testid="scene-site-visual-layer"
        :data-asset-id="activeSiteVisualManifest.asset_id"
      />
      <rect :width="grid.w" :height="grid.h" class="scene-extent" />

      <g v-if="showSlots && !pcdDiagnosticActive" class="scene-slots" data-testid="scene-slots">
        <g
          v-for="item in slotUv"
          :key="item.slot.slot_id"
          class="scene-slot"
          :class="{ selected: selectedSlotId === item.slot.slot_id, disabled: !item.slot.enabled }"
          role="button"
          tabindex="0"
          :aria-label="`车位 ${item.slot.code}`"
          :data-code="item.slot.code"
          :data-testid="`scene-slot-${item.slot.code}`"
          @click.stop="onSlotClick(item.slot)"
          @keydown.enter.prevent="emit('slotClick', item.slot)"
        >
          <polygon :points="item.polygon" class="slot-area" />
          <text
            v-if="showSlotLabels"
            :x="item.center.u"
            :y="item.center.v"
            text-anchor="middle"
            dominant-baseline="central"
            class="slot-label"
          >
            {{ formatSlotLabel(item.slot.code) }}
          </text>
        </g>
      </g>

      <g v-if="showRoute && !pcdDiagnosticActive" class="scene-route">
        <template v-if="overlayRouteWaypoints && overlayRouteWaypoints.length >= 2">
          <polyline
            :points="
              overlayRouteWaypoints
                .map((wp) => {
                  const uv = grid.worldToUv(wp)
                  return `${uv.u.toFixed(1)},${uv.v.toFixed(1)}`
                })
                .join(' ')
            "
            fill="none"
            stroke="#2563eb"
            :stroke-width="Math.max(4, 3.2 * k)"
            stroke-dasharray="14 8"
            stroke-linecap="round"
            stroke-linejoin="round"
            data-testid="selected-patrol-route-line"
          />
          <g
            v-for="(wp, idx) in overlayRouteWaypoints"
            :key="`ov-${idx}-${wp.name}`"
            :transform="`translate(${grid.worldToUv(wp).u} ${grid.worldToUv(wp).v}) scale(${k})`"
          >
            <circle
              :r="idx === 0 || idx === overlayRouteWaypoints.length - 1 ? 8 : 6.5"
              :fill="idx === 0 ? '#16a34a' : idx === overlayRouteWaypoints.length - 1 ? '#dc2626' : '#2563eb'"
              stroke="#ffffff"
              stroke-width="2"
            />
            <text y="3.5" text-anchor="middle" fill="#ffffff" font-size="9" font-weight="700">
              {{ wp.name }}
            </text>
          </g>
        </template>
        <polyline
          v-else
          v-for="line in routeLines"
          :key="line.code"
          :points="line.points"
          class="reference-route"
          data-testid="reference-route"
        />
      </g>

      <g v-if="selectedOpPolygons && !pcdDiagnosticActive" class="scene-op-envelope" data-testid="scene-op-envelope">
        <polygon :points="selectedOpPolygons.body" class="op-body" />
        <polygon :points="selectedOpPolygons.band" class="op-band" />
      </g>

      <g v-if="showPoints && !pcdDiagnosticActive" class="scene-points">
        <g
          v-for="item in pointUv"
          :key="item.point.point_id"
          :transform="`translate(${item.uv.u} ${item.uv.v}) scale(${k})`"
          class="scene-point"
          :class="[item.point.kind.toLowerCase(), { selected: selectedPointId === item.point.point_id }]"
          role="button"
          tabindex="0"
          :aria-label="`${pointKindLabel[item.point.kind] || item.point.kind} ${item.point.code}`"
          :data-code="item.point.code"
          :data-u="item.uv.u.toFixed(3)"
          :data-v="item.uv.v.toFixed(3)"
          :data-heading="item.heading.toFixed(3)"
          @click.stop="onPointClick(item.point, $event)"
          @keydown.enter.prevent="emit('pointClick', item.point)"
        >
          <g :transform="`rotate(${item.heading})`">
            <line x1="0" y1="0" x2="17" y2="0" class="yaw-stem" />
            <path d="M17,-4 L24,0 L17,4 Z" class="yaw-head" />
          </g>
          <!-- WEB-R4 UI: shape + colour + text per kind (never colour alone) -->
          <g v-if="item.point.kind === 'RETURN_HOME'">
            <rect x="-9" y="-9" width="18" height="18" rx="3" class="point-dot" />
            <text y="4" text-anchor="middle" class="glyph-text">H</text>
          </g>
          <path v-else-if="item.point.kind === 'FIRE_OPERATION'" d="M0,-10 L9,7 L-9,7 Z" class="point-dot" />
          <path v-else-if="item.point.kind === 'WAITING'" d="M0,-9 L9,0 L0,9 L-9,0 Z" class="point-dot" />
          <circle v-else-if="item.point.kind === 'TRANSIT'" r="5" class="point-dot" />
          <circle v-else r="7" class="point-dot" />
          <text
            :x="labelSlot.get(item.point.point_id)?.x ?? 0"
            :y="labelSlot.get(item.point.point_id)?.y ?? -13"
            :text-anchor="labelSlot.get(item.point.point_id)?.anchor ?? 'middle'"
            class="point-label"
          >
            {{ item.point.code }}
          </text>
        </g>
      </g>

      <polyline
        v-if="trackPoints.length > 1 && !pcdDiagnosticActive"
        :points="trackPoints.join(' ')"
        class="pose-track"
        data-testid="pose-track"
      />

      <VehicleImageSprite
        v-if="!pcdDiagnosticActive && displayPoseUv && vehicleSpriteState !== 'HIDDEN'"
        :uv="displayPoseUv"
        :rotation-deg="poseSpriteRotation"
        :scale="k"
        :world-size-uv="slotSizedVehicleUv"
        :pose-state="vehicleSpriteState"
        :label="externalChrome ? '' : view.vehicle_id"
        :footprint-corners="poseModel?.corners ?? null"
        :show-footprint="showVehicleFootprint"
        :subtitle="externalChrome ? '' : isGhost ? `最后位姿 ${timeOf(pose.received_at)}` : ''"
      />
    </svg>

    <canvas
      v-if="pcdDiagnosticActive"
      ref="pcdCanvasRef"
      class="scene-pcd-bev-canvas"
      data-testid="scene-2d-pcd-canvas"
    />

    <div
      v-if="pcdDiagnosticActive"
      class="scene-pcd-bev-banner"
      data-testid="scene-2d-pcd-preview-banner"
      role="status"
    >
      <span>
        SAMPLE_PREVIEW / DETACHED — 2D+PCD 诊断预览（未验证 MappingSession 与 TF；已隔离实时车辆、车位、路线、点位并禁用业务编辑/导航）· 绘制 {{ pcdBevDrawnCount }} 点
      </span>
      <div class="scene-pcd-bev-controls" @pointerdown.stop @wheel.stop>
        <select v-model="pcdBevColorMode" data-testid="pcd-bev-color-mode" aria-label="2D点云着色">
          <option value="MONO">单色</option>
          <option value="INTENSITY">强度</option>
          <option value="HEIGHT">高程</option>
        </select>
        <label>
          透明
          <input v-model.number="pcdBevOpacity" type="range" min="0.2" max="1" step="0.05" />
        </label>
        <label>
          点径
          <input v-model.number="pcdBevPointSize" type="range" min="1" max="4" step="0.5" />
        </label>
      </div>
    </div>

    <div v-if="!externalChrome" class="scene-status" data-testid="scene-status">
      <div class="dt-follow-pill" data-testid="dt-follow-pill">
        <button
          type="button"
          class="dt-follow-btn"
          :class="{ active: follow, ready: isLive }"
          :disabled="!isLive"
          data-testid="dt-follow-pill-btn"
          @click.stop="toggleFollow"
        >
          <span class="dt-follow-dot"></span>
          {{ follow ? 'FOLLOW ON' : 'FOLLOW OFF' }}
        </button>
        <span class="dt-follow-sep"></span>
        <span class="dt-follow-loc" :title="poseProvenance">
          {{ view.vehicle_id }}
          {{ poseState === 'LIVE' ? '实时位置' : poseState === 'OFFLINE' ? '离线' : poseState === 'STALE' ? '陈旧' : '待定位' }}
        </span>
      </div>
      <span class="chip" :class="`mode-${view.mode.toLowerCase()}`" data-testid="scene-mode">
        {{ MODE_LABEL[view.mode] || view.mode }}
      </span>
      <span class="chip" :class="`identity-${identity.state.toLowerCase()}`" data-testid="scene-identity">
        {{ identityLabel }}
      </span>
      <span
        class="chip"
        :class="`pose-${poseState.toLowerCase()}`"
        data-testid="scene-pose"
        :title="poseProvenance"
      >
        {{ poseLabel }}
      </span>
      <span v-if="!fireOpsConfigured" class="chip" data-testid="fire-ops-unconfigured"
        >消防作业点：未配置</span
      >
      <span v-if="vehicleAlarms.length" class="chip fire-unlocated" data-testid="scene-fire-unlocated">
        火警 {{ vehicleAlarms.length }} 起 · 未在本地图定位（独立告警）
      </span>
    </div>

    <div class="map-tools scene-tools">
      <button
        type="button"
        class="layer-btn"
        :class="{ active: activeLayer?.kind === 'OPERATIONAL' }"
        :disabled="!layers.some((l) => l.kind === 'OPERATIONAL')"
        aria-label="运营图"
        @click.stop="layerKind = 'OPERATIONAL'"
      >
        运营
      </button>
      <button
        type="button"
        class="layer-btn"
        :class="{ active: activeLayer?.kind === 'RAW' }"
        :disabled="!layers.some((l) => l.kind === 'RAW')"
        aria-label="原始图"
        @click.stop="layerKind = 'RAW'"
      >
        原始
      </button>
      <button
        type="button"
        class="layer-btn"
        :class="{ active: panZoomUnlocked }"
        :aria-pressed="panZoomUnlocked"
        data-testid="scene-move-toggle"
        :title="panZoomUnlocked ? '点击固定视窗（禁止拖动与缩放）' : '当前视窗固定，点击后可拖动平移和缩放'"
        @click.stop="togglePanZoomLock"
      >
        {{ panZoomUnlocked ? '移动中' : '移动' }}
      </button>
      <button
        type="button"
        aria-label="放大"
        :disabled="!panZoomUnlocked"
        :title="panZoomUnlocked ? '放大地图' : '请先点击「移动」解锁拖动与缩放'"
        @click.stop="zoom(1.25)"
      >
        <ZoomInIcon />
      </button>
      <button
        type="button"
        aria-label="缩小"
        :disabled="!panZoomUnlocked"
        :title="panZoomUnlocked ? '缩小地图' : '请先点击「移动」解锁拖动与缩放'"
        @click.stop="zoom(0.8)"
      >
        <ZoomOutIcon />
      </button>
      <button type="button" class="layer-btn" aria-label="默认视窗" @click.stop="resetDefault">默认</button>
      <button type="button" aria-label="全图" @click.stop="full"><FullscreenIcon /></button>
      <button
        type="button"
        class="layer-btn"
        :class="{ active: follow }"
        :aria-pressed="follow"
        :disabled="!isLive"
        aria-label="车辆跟随"
        @click.stop="toggleFollow"
      >
        跟随
      </button>
    </div>

    <div
      v-if="overlap"
      class="overlap-picker"
      role="listbox"
      aria-label="重叠点位选择"
      data-testid="overlap-picker"
      :style="{ left: `${overlap.x}px`, top: `${overlap.y}px` }"
      @click.stop
      @pointerdown.stop
      @keydown.esc="overlap = null"
    >
      <small>此处有 {{ overlap.points.length }} 个点位，请选择：</small>
      <button
        v-for="p in overlap.points"
        :key="p.point_id"
        type="button"
        role="option"
        :data-code="p.code"
        @click="pickOverlap(p)"
      >
        <b>{{ p.code }}</b> {{ pointKindLabel[p.kind] || p.kind }}
      </button>
      <button type="button" class="cancel" @click="overlap = null">取消</button>
    </div>
    <div v-if="!externalChrome" class="map-legend scene-legend">
      <span class="glyphs" title="点位图形：巡检●  消防▲  返航■H  等待◆  过渡·"
        >巡检● 消防▲ 返航■ 等待◆ 过渡·</span
      >
      <span title="点击车位仅选择/预览关联目标，不发送任何运动"><i class="swatch slot-swatch"></i>车位</span>
      <span><i class="swatch" :style="{ background: palette.free }"></i>空闲</span>
      <span><i class="swatch" :style="{ background: palette.occupied }"></i>占用</span>
      <span><i class="swatch" :style="{ background: palette.unknown }"></i>未知</span>
      <span title="来自 waypoints.xml 顺序的参考连线，不是规划路径"
        ><i class="legend-dash"></i>参考路线（非规划路径）</span
      >
      <span class="muted" title="实际规划路径与历史轨迹没有真实数据源时不绘制">规划路径/轨迹：无数据源</span>
    </div>
    <div class="scene-scale" data-testid="scene-scale">
      <i :style="{ width: `${bar.px}px` }"></i><span>{{ bar.label }}</span>
      <small v-if="cursor && !externalChrome">x {{ cursor.x.toFixed(2) }} · y {{ cursor.y.toFixed(2) }} m</small>
    </div>
    <!-- A2 资产元数据：map 身份 / 校验和短标识 / 分辨率 / 原点 / 宽高 / 当前底图来源 -->
    <div v-if="!externalChrome" class="map-meta" data-testid="map-meta" data-asset-source="assetSource">
      <span>地图 {{ scene.map_code }}</span>
      <span data-testid="map-meta-checksum">
        校验和 {{ (scene.nav_map.map_checksum ?? '未登记').slice(0, 8)
        }}{{ scene.nav_map.map_checksum ? '…' : '' }}
      </span>
      <span>分辨率 {{ scene.nav_map.resolution_m_per_px }} m/px</span>
      <span
        >原点 {{ scene.nav_map.origin.x.toFixed(2) }},{{ scene.nav_map.origin.y.toFixed(2) }},{{
          (scene.nav_map.origin.yaw ?? 0).toFixed(3)
        }}</span
      >
      <span>{{ scene.nav_map.width_px }}×{{ scene.nav_map.height_px }} px</span>
      <span data-testid="map-meta-source">{{
        assetSource === 'display-layer'
          ? `展示层 ${activeLayer?.kind}`
          : assetSource === 'nav-map-raw'
            ? '导航图 RAW 后备'
            : '无底图资产'
      }}</span>
    </div>
    <div
      v-if="!externalChrome && assetState === 'UNAVAILABLE' && !imageUrl"
      class="map-warning"
      data-testid="map-asset-unavailable"
    >
      MAP_ASSET_UNAVAILABLE：该场景无可用地图资产（无展示层且无导航底图）
    </div>
    <div
      v-else-if="!externalChrome && assetState === 'CHECKSUM_MISMATCH'"
      class="map-warning"
      data-testid="map-asset-checksum-mismatch"
    >
      底图校验和不符：{{ imageError }}
    </div>
    <div v-else-if="!externalChrome && imageError" class="map-warning">{{ imageError }}</div>
    <div v-else-if="!externalChrome && assetState === 'LOADING'" class="map-warning">底图加载中…</div>
  </div>
</template>

<style scoped>
.scene-map {
  position: relative;
  overflow: hidden;
  background: #e9eef4;
  touch-action: none;
  cursor: grab;
}
.scene-map.pan-zoom-locked {
  cursor: default;
}
.scene-map.has-site-visual {
  background: #f4f7fa;
}
.scene-map.has-site-visual .scene-void {
  fill: #f4f7fa;
}
.scene-map.has-site-visual .scene-extent {
  stroke: transparent;
}
.pose-track {
  fill: none;
  stroke: #38bdf8;
  stroke-width: 4.5;
  stroke-opacity: 0.92;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-dasharray: 0.1 11;
  vector-effect: non-scaling-stroke;
}
.dt-follow-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 3px 10px 3px 4px;
  background: rgba(255, 255, 255, 0.96);
  border: 1px solid #dbe4ef;
  border-radius: 999px;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08);
  pointer-events: auto;
}
.dt-follow-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border: none;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.02em;
  background: #e2e8f0;
  color: #475569;
  cursor: pointer;
}
.dt-follow-btn.ready {
  background: #e0f2fe;
  color: #0369a1;
}
.dt-follow-btn.active {
  background: #16a34a;
  color: #ffffff;
}
.dt-follow-btn:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}
.dt-follow-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}
.dt-follow-sep {
  width: 1px;
  height: 14px;
  background: #cbd5e1;
}
.dt-follow-loc {
  font-size: 12px;
  font-weight: 600;
  color: #1e293b;
}
.scene-map svg {
  width: 100%;
  height: 100%;
  display: block;
}
.scene-void {
  fill: #e9eef4;
}
.scene-base {
  image-rendering: pixelated;
}
.scene-extent {
  fill: none;
  stroke: #9fb2c8;
  stroke-width: 1;
  vector-effect: non-scaling-stroke;
}
.reference-route {
  fill: none;
  stroke: #2f7cff;
  stroke-width: 2;
  stroke-dasharray: 7 6;
  vector-effect: non-scaling-stroke;
  opacity: 0.85;
}
.scene-slot {
  cursor: pointer;
}
.scene-slot .slot-area {
  fill: rgba(20, 108, 255, 0.08);
  stroke: #146cff;
  stroke-width: 1.5;
  vector-effect: non-scaling-stroke;
}
.scene-map.has-site-visual .scene-slot .slot-area {
  fill: rgba(114, 128, 145, 0.76);
  stroke: #f8fafc;
  stroke-width: 1.8;
}
.scene-slot:hover .slot-area {
  fill: rgba(20, 108, 255, 0.18);
}
.scene-map.has-site-visual .scene-slot:hover .slot-area {
  fill: rgba(94, 110, 128, 0.88);
  stroke: #ffffff;
}
.scene-slot.selected .slot-area {
  fill: rgba(14, 165, 233, 0.34);
  stroke: #38bdf8;
  stroke-width: 2.5;
}
.scene-slot.disabled .slot-area {
  fill: rgba(125, 138, 160, 0.08);
  stroke: #7d8aa0;
  stroke-dasharray: 5 4;
}
.slot-label {
  pointer-events: none;
  font: 800 32px var(--yd-mono);
  fill: #0f172a;
  paint-order: stroke;
  stroke: rgba(255, 255, 255, 0.96);
  stroke-width: 7px;
  stroke-linejoin: round;
  letter-spacing: -0.02em;
}
.scene-map.has-site-visual .slot-label {
  fill: #ffffff;
  stroke: rgba(15, 23, 42, 0.92);
  stroke-width: 7.5px;
}
.scene-slot.selected .slot-label {
  fill: #fef08a;
  stroke: #0f172a;
  stroke-width: 8px;
}
.scene-point {
  cursor: pointer;
}
.scene-point .point-dot {
  fill: #fff;
  stroke: #146cff;
  stroke-width: 2.5;
}
.scene-point.return_home .point-dot {
  fill: #146cff;
  stroke: #fff;
}
.scene-point.fire_operation .point-dot {
  fill: #fff1f0;
  stroke: #ed3f3f;
}
.scene-point.waiting .point-dot {
  fill: #fff7e6;
  stroke: #c47a00;
}
.scene-point.transit .point-dot {
  fill: #fff;
  stroke: #7d8aa0;
  stroke-dasharray: 3 2;
}
.glyph-text {
  pointer-events: none;
  font: 700 11px var(--yd-mono);
  fill: #fff;
}
.overlap-picker {
  position: absolute;
  z-index: 8;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 150px;
  padding: 6px;
  border: 1px solid var(--yd-border-strong);
  border-radius: 6px;
  background: #fff;
  box-shadow: var(--yd-shadow-md, 0 6px 18px rgba(0, 0, 0, 0.16));
  cursor: default;
}
.overlap-picker small {
  color: var(--yd-text-3);
}
.overlap-picker button {
  text-align: left;
  padding: 4px 6px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  cursor: pointer;
}
.overlap-picker button:hover,
.overlap-picker button:focus-visible {
  background: var(--yd-primary-soft);
}
.overlap-picker .cancel {
  color: var(--yd-text-3);
}
.scene-point.selected .point-dot {
  fill: #ffcf4a;
  stroke: #b77900;
}
.yaw-stem {
  stroke: #146cff;
  stroke-width: 2;
}
.yaw-head {
  fill: #146cff;
}
.point-label {
  pointer-events: none;
  font: 600 11px var(--yd-mono);
  fill: #1f3254;
  paint-order: stroke;
  stroke: rgba(255, 255, 255, 0.92);
  stroke-width: 3px;
}
.scene-op-envelope polygon {
  pointer-events: none;
}
.scene-op-envelope .op-body {
  fill: rgba(20, 108, 255, 0.1);
  stroke: #146cff;
  stroke-width: 1.5;
  stroke-dasharray: 5 3;
}
.scene-op-envelope .op-band {
  fill: rgba(237, 63, 63, 0.12);
  stroke: #ed3f3f;
  stroke-width: 1.5;
  stroke-dasharray: 3 3;
}
/* the vehicle marker never captures clicks: a point under the vehicle stays selectable */
.robot-marker {
  pointer-events: none;
}
.robot-marker.live image {
  filter: drop-shadow(0 2px 3px rgba(20, 60, 120, 0.35));
}
.ghost-ring {
  fill: rgba(138, 152, 172, 0.15);
  stroke: #8a98ac;
  stroke-width: 1.5;
  stroke-dasharray: 3 3;
}
.preview-ring {
  fill: rgba(238, 154, 44, 0.16);
  stroke: #ee9a2c;
  stroke-width: 2;
  stroke-dasharray: 4 3;
}
.preview-head {
  fill: #ee9a2c;
}
.ghost-head {
  fill: #8a98ac;
}
.ghost-label {
  font: 600 10px var(--yd-font);
  fill: #5f6f89;
  paint-order: stroke;
  stroke: #fff;
  stroke-width: 3px;
}
.scene-status {
  position: absolute;
  left: 12px;
  top: 12px;
  right: 64px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  pointer-events: none;
  z-index: 5;
}
.chip {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 16px;
  background: rgba(255, 255, 255, 0.95);
  border: 1px solid var(--yd-border);
  color: var(--yd-text-2);
  box-shadow: var(--yd-shadow-sm);
}
.mode-bound_draft_preview,
.identity-unverified,
.pose-unverified,
.pose-stale {
  color: #9a5a00;
  background: var(--yd-warning-soft);
  border-color: #f3cf96;
}
.identity-mismatch,
.fire-unlocated {
  color: #b42323;
  background: var(--yd-danger-soft);
  border-color: var(--yd-danger-border);
}
.mode-loaded,
.identity-match,
.pose-live {
  color: #0f7a4b;
  background: var(--yd-success-soft);
  border-color: #b5e6cd;
}
.pose-offline,
.pose-hidden,
.pose-unknown,
.identity-unknown {
  color: #5f6f89;
  background: #f1f4f8;
}
.scene-tools .layer-btn {
  font-size: 12px;
  font-weight: 600;
}
.scene-tools button:disabled {
  color: #b8c3d2;
  cursor: not-allowed;
}
.scene-legend {
  left: 12px;
  bottom: 12px;
  gap: 10px;
  padding: 5px 10px;
  font-size: 11px;
  flex-wrap: nowrap;
  white-space: nowrap;
  max-width: calc(100% - 150px);
  overflow: hidden;
}
.scene-legend .swatch {
  width: 14px;
  height: 14px;
  border: 1px solid #9fb2c8;
  border-radius: 3px;
}
.scene-legend .slot-swatch {
  background: rgba(20, 108, 255, 0.2);
  border-color: #146cff;
}
.scene-legend .muted {
  color: var(--yd-text-3);
}
.scene-scale {
  position: absolute;
  right: 12px;
  bottom: 12px;
  display: grid;
  justify-items: end;
  gap: 2px;
  padding: 6px 10px;
  background: rgba(255, 255, 255, 0.94);
  border: 1px solid var(--yd-border);
  border-radius: 6px;
  font: 600 11px var(--yd-mono);
  color: var(--yd-text-2);
  z-index: 6;
}
.scene-scale i {
  display: block;
  height: 6px;
  border: 2px solid #1f3254;
  border-top: 0;
}
.scene-scale small {
  font-weight: 400;
  color: var(--yd-text-3);
}
.map-meta {
  position: absolute;
  left: 12px;
  bottom: 48px;
  display: flex;
  flex-wrap: wrap;
  gap: 2px 10px;
  max-width: calc(100% - 160px);
  padding: 4px 10px;
  background: rgba(255, 255, 255, 0.94);
  border: 1px solid var(--yd-border);
  border-radius: 6px;
  font: 500 10px var(--yd-mono);
  color: var(--yd-text-2);
  z-index: 6;
  pointer-events: none;
}
.scene-pcd-bev-canvas {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  z-index: 4;
}
.scene-pcd-bev-banner {
  position: absolute;
  left: 12px;
  right: 60px;
  top: 46px;
  z-index: 12;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 10px;
  border-radius: 6px;
  background: rgba(120, 53, 15, 0.92);
  border: 1px solid #f59e0b;
  color: #fef3c7;
  font-size: 11px;
  font-weight: 600;
}
.scene-pcd-bev-controls {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.scene-pcd-bev-controls select {
  background: #1e293b;
  color: #e2e8f0;
  border: 1px solid #475569;
  border-radius: 4px;
  padding: 1px 6px;
  font-size: 11px;
}
.scene-pcd-bev-controls label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-weight: 500;
}
.scene-pcd-bev-controls input[type='range'] {
  width: 58px;
}
</style>
