<script setup lang="ts">
/**
 * 巡逻路线可视化工作台（R002 实车巡检直通）
 * 融合三种行业成熟标点模式（无需改动车端 /home/tl/firerobot_ws 代码）：
 * 1. 点选车位自动落车道点（读取 parking.xml 安全停靠坐标，杜绝点进车位内部撞车）
 * 2. 点击地图通道打点 + 拖拽航点实时微调（自动按 patrol_resume.py build_goals() 计算切线航向，途经点不停车平顺过弯）
 * 3. 远程双路视频（RGB + 前/后雷达深度/红外）+ 全向遥控实车到位一键采点
 * 同时内置：智能补齐园区拐角引导点、精简直线冗余密集点、多选批量删除、一键反向、操作员权限分配、保存即下发执行。
 */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import EditorRemoteTeachDrawer from '@/components/editor/EditorRemoteTeachDrawer.vue'
import { errorMessage } from '@/lib/api'
import {
  createPatrolRoute,
  deletePatrolRoute,
  dispatchPatrolRoute,
  fetchPatrolRoutes,
  updatePatrolRoute,
  type AssignableUser,
  type RouteWaypoint,
  type VehiclePatrolRoute,
} from '@/lib/patrol-routes'
import {
  R002_CORRIDOR_ANCHORS,
  R002_HOMING_WAYPOINTS,
  R002_ORIGIN_POSE,
  R002_PARKING_52_ATLAS,
  R002_SITE_GRID_SPEC,
  detectSharpCornerSpans,
  recomputePatrolTangentYaws,
  smartInsertCornerGuides,
  smartThinStraightWaypoints,
  type R002ParkingPointEntry,
  type R002WaypointPose,
} from '@/lib/r002-vehicle-points'
import type { PointKind } from '@/lib/scene-editor'
import { SceneGrid, matchAspect, panBy, zoomAt, type UV, type ViewBox } from '@/lib/scene-view'
import { trackUiClick } from '@/lib/ui-audit'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'
import siteVisualOverlayAssetUrl from '@/assets/site_visual/r002-2d-v2/site_visual_2d.webp?url'
import robotTopdownUrl from '@/assets/yd/map/robot_topdown_v4.png'

const auth = useAuthStore()
const monitor = useMonitorStore()
const route = useRoute()
const router = useRouter()

const grid = new SceneGrid(R002_SITE_GRID_SPEC)
const allSlotGeometryPoints = R002_PARKING_52_ATLAS.flatMap((entry) => [
  ...entry.slot.polygon,
  { x: entry.navX, y: entry.navY },
])
const defaultBounds = grid.boundsView(
  [...allSlotGeometryPoints, R002_ORIGIN_POSE, ...R002_HOMING_WAYPOINTS],
  6,
)

type StudioTool = 'slot_snap' | 'freehand'

const tool = ref<StudioTool>('slot_snap')
const panZoomUnlocked = ref(false)
const showHomingRef = ref(false)
const showCorridorAnchors = ref(true)
const remoteTeachOpen = ref(false)
const linkedVehicleId = ref('firebot-vehicle-02')

const frameEl = ref<HTMLDivElement | null>(null)
const svgEl = ref<SVGSVGElement | null>(null)
const viewportSize = ref({ width: 920, height: 640 })
const cam = ref<ViewBox>({ ...defaultBounds })
const vb = computed<ViewBox>(() => matchAspect(cam.value, viewportSize.value))

let panDrag: { clientX: number; clientY: number; startCam: ViewBox } | null = null
const draggingWpIdx = ref<number | null>(null)
let resizeObserver: ResizeObserver | null = null

const loading = ref(false)
const saving = ref(false)
const dispatching = ref(false)
const canManage = ref(false)
const routes = ref<VehiclePatrolRoute[]>([])
const assignableUsers = ref<AssignableUser[]>([])

const activeRouteId = ref<string | null>(null) // null 表示正在新建尚未落库的草稿路线
const dirty = ref(false)
const notice = ref('')
const noticeTone = ref<'ok' | 'warn' | 'error'>('ok')

const form = reactive({
  robot_vehicle_id: 'firebot-vehicle-02',
  name: '',
  description: '',
  enabled: true,
  closed: false,
  waypoints: [] as RouteWaypoint[],
  assigned_user_ids: [] as string[],
})

const selectedWpIdx = ref<number | null>(null)
const checkedWpIndices = ref<number[]>([])

const activeServerRoute = computed<VehiclePatrolRoute | null>(
  () => routes.value.find((r) => r.id === activeRouteId.value) ?? null,
)

const canDispatch = computed(() => auth.can('robot.control.task'))

const liveRobot = computed(
  () =>
    monitor.snapshot.robots.find((r) => r.vehicle_id === linkedVehicleId.value) ??
    monitor.robot ??
    monitor.snapshot.robots[0] ??
    null,
)

const liveVehicleRouteNo = computed<number | null>(() => {
  const rs = (liveRobot.value?.robot_status as Record<string, unknown> | null | undefined) ?? {}
  const rno = Number(rs.patrol_route_no)
  return Number.isFinite(rno) && rno >= 1 ? rno : null
})

const liveRobotPose = computed(() => {
  const r = liveRobot.value
  if (!r || typeof r.x !== 'number' || typeof r.y !== 'number') return null
  if (!Number.isFinite(r.x) || !Number.isFinite(r.y)) return null
  const uv = grid.worldToUv({ x: r.x, y: r.y })
  const theta = typeof r.theta === 'number' && Number.isFinite(r.theta) ? r.theta : 0
  const rotDeg = grid.headingDeg({ x: r.x, y: r.y }, theta) + 90
  return {
    x: r.x,
    y: r.y,
    yaw: theta,
    u: uv.u,
    v: uv.v,
    rotDeg,
    online: r.online_state === 'ONLINE',
    vehicleId: r.vehicle_id,
  }
})

function say(msg: string, tone: 'ok' | 'warn' | 'error' = 'ok'): void {
  notice.value = msg
  noticeTone.value = tone
}

function loadRouteIntoForm(routeObj: VehiclePatrolRoute): void {
  activeRouteId.value = routeObj.id
  form.robot_vehicle_id = routeObj.robot_vehicle_id || 'firebot-vehicle-02'
  form.name = routeObj.name
  form.description = routeObj.description || ''
  form.enabled = routeObj.enabled
  form.closed = routeObj.closed
  form.waypoints = routeObj.waypoints.map((w, idx) => ({
    name: String(w.name || idx + 1),
    x: Number(w.x) || 0,
    y: Number(w.y) || 0,
    yaw: Number(w.yaw) || 0,
    dwell_s: Math.max(0, Math.round(Number(w.dwell_s) || 0)),
  }))
  form.assigned_user_ids = [...(routeObj.assigned_user_ids ?? [])]
  selectedWpIdx.value = form.waypoints.length ? form.waypoints.length - 1 : null
  checkedWpIndices.value = []
  dirty.value = false
}

function startNewBlankRoute(): void {
  activeRouteId.value = null
  const nextNo = routes.value.reduce((mx, r) => Math.max(mx, r.route_no), 2) + 1
  form.robot_vehicle_id = routes.value[0]?.robot_vehicle_id || 'firebot-vehicle-02'
  form.name = `自定义巡检路线 ${nextNo}`
  form.description = '在地图上点击车位或通道即可依次串联航点'
  form.enabled = true
  form.closed = false
  form.waypoints = []
  form.assigned_user_ids = assignableUsers.value.map((u) => u.id)
  selectedWpIdx.value = null
  checkedWpIndices.value = []
  dirty.value = true
  tool.value = 'slot_snap'
  say(`已切换至新建路线草稿，请在中央地图点选车位或通道添加巡逻点`)
}

function duplicateCurrentRoute(): void {
  const baseName = form.name.trim() || '巡检路线'
  activeRouteId.value = null
  form.name = `${baseName}（副本）`
  form.waypoints = form.waypoints.map((w) => ({ ...w }))
  checkedWpIndices.value = []
  dirty.value = true
  say(`已基于当前路线复制新草稿，修改后点击「保存路线并下发权限」即可生成新路线`)
}

async function refreshCatalog(keepSelectionId?: string | null): Promise<void> {
  loading.value = true
  try {
    const res = await fetchPatrolRoutes()
    canManage.value = res.can_manage
    routes.value = res.routes
    assignableUsers.value = res.assignable_users

    const queryRouteId = typeof route.query.route_id === 'string' ? route.query.route_id : null
    const targetId = keepSelectionId ?? queryRouteId ?? activeRouteId.value
    const matched =
      (targetId ? res.routes.find((r) => r.id === targetId) : null) ??
      (liveVehicleRouteNo.value ? res.routes.find((r) => r.route_no === liveVehicleRouteNo.value) : null) ??
      res.routes[0] ??
      null

    if (matched) {
      loadRouteIntoForm(matched)
    } else {
      startNewBlankRoute()
    }

    const appendSlot = typeof route.query.append_slot === 'string' ? route.query.append_slot.trim() : ''
    if (appendSlot) {
      const entry = R002_PARKING_52_ATLAS.find((e) => e.code === appendSlot.replace(/^A-/i, ''))
      if (entry) {
        appendSlotWaypoint(entry)
        void router.replace({ path: route.path, query: { ...route.query, append_slot: undefined } })
      }
    }
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    loading.value = false
  }
}

function syncTangentYaws(keepFinalYaw = true): void {
  form.waypoints = recomputePatrolTangentYaws(form.waypoints, keepFinalYaw)
}

function appendWaypointPose(name: string, x: number, y: number, yaw = 0): void {
  const cleanX = Number(x.toFixed(3))
  const cleanY = Number(y.toFixed(3))
  const prev = form.waypoints[form.waypoints.length - 1]
  if (prev && Math.hypot(prev.x - cleanX, prev.y - cleanY) < 0.35) {
    say(`新点与上一个航点距离小于 0.35 m，已自动跳过重复落点`, 'warn')
    return
  }
  form.waypoints.push({
    name,
    x: cleanX,
    y: cleanY,
    yaw: Number(yaw.toFixed(4)),
    dwell_s: 0,
  })
  syncTangentYaws(false)
  selectedWpIdx.value = form.waypoints.length - 1
  dirty.value = true
}

function appendSlotWaypoint(entry: R002ParkingPointEntry): void {
  appendWaypointPose(`车位${entry.code}`, entry.navX, entry.navY, entry.navYaw)
  trackUiClick('STUDIO_ADD_SLOT_WAYPOINT', { target: entry.code })
}

function appendCorridorWaypoint(anchor: R002WaypointPose): void {
  appendWaypointPose(anchor.name, anchor.x, anchor.y, anchor.yaw)
  trackUiClick('STUDIO_ADD_CORRIDOR_ANCHOR', { target: anchor.code })
}

function appendZonePreset(zone: 'bottom' | 'right_branch' | 'top'): void {
  if (zone === 'bottom') {
    const picks = ['01', '09', '18', '27']
    for (const code of picks) {
      const e = R002_PARKING_52_ATLAS.find((item) => item.code === code)
      if (e) appendWaypointPose(`车位${e.code}`, e.navX, e.navY, e.navYaw)
    }
    say('已追加底排主道 4 个关键巡检点（覆盖 01~27 号车位）')
  } else if (zone === 'right_branch') {
    const picks = ['28', '33', '37', '38', '43']
    appendWaypointPose('支路南交汇口', 66.383, 39.2514, 0)
    for (const code of picks) {
      const e = R002_PARKING_52_ATLAS.find((item) => item.code === code)
      if (e) appendWaypointPose(`车位${e.code}`, e.navX, e.navY, e.navYaw)
    }
    appendWaypointPose('支路北过渡口', 65.2175, 47.2413, 1.57)
    say('已追加右侧凸字支路环线航点（覆盖 28~43 号车位）')
  } else {
    const picks = ['47', '50', '52']
    for (const code of picks) {
      const e = R002_PARKING_52_ATLAS.find((item) => item.code === code)
      if (e) appendWaypointPose(`车位${e.code}`, e.navX, e.navY, e.navYaw)
    }
    say('已追加顶部横排巡检航点（覆盖 47~52 号车位）')
  }
}

function captureLiveVehiclePose(): void {
  const pose = liveRobotPose.value
  if (!pose) {
    say('当前未收到车辆实时坐标，可通过地图点击或打开右侧视频抽屉检查连接', 'warn')
    return
  }
  appendWaypointPose(`实车采点${form.waypoints.length + 1}`, pose.x, pose.y, pose.yaw)
  say(`已采集 ${pose.vehicleId} 当前实时位姿 (${pose.x.toFixed(2)}, ${pose.y.toFixed(2)}) 入路线`)
}

function onDrawerRecordPosePoint(payload: {
  kind: PointKind
  x: number
  y: number
  yaw: number
  vehicleId: string
}): void {
  const prefix =
    payload.kind === 'TRANSIT'
      ? '过渡点'
      : payload.kind === 'RETURN_HOME'
        ? '返航末点'
        : payload.kind === 'WAITING'
          ? '待命点'
          : '实车点'
  appendWaypointPose(`${prefix}${form.waypoints.length + 1}`, payload.x, payload.y, payload.yaw)
  say(`已从远程视频遥控面板采集 ${prefix} (${payload.x.toFixed(2)}, ${payload.y.toFixed(2)})`)
}

function onDrawerFocusRobot(pose: { x: number; y: number }): void {
  const uv = grid.worldToUv(pose)
  const cur = vb.value
  cam.value = { x: uv.u - cur.w / 2, y: uv.v - cur.h / 2, w: cur.w, h: cur.h }
}

const cornerIssues = computed(() => detectSharpCornerSpans(form.waypoints))

function runSmartCornerFix(): void {
  const { waypoints, insertedCount } = smartInsertCornerGuides(form.waypoints, (p) => ({
    name: p.name,
    x: Number(p.x.toFixed(3)),
    y: Number(p.y.toFixed(3)),
    yaw: Number(p.yaw.toFixed(4)),
    dwell_s: 0,
  }))
  if (insertedCount === 0) {
    say('当前路线拐角衔接良好，无需额外插入路口引导点')
    return
  }
  form.waypoints = waypoints
  checkedWpIndices.value = []
  dirty.value = true
  say(`已自动插入 ${insertedCount} 个主干道路口转向引导点，并重算平顺切线航向`)
}

function runSmartThinStraight(): void {
  const { waypoints, removedCount } = smartThinStraightWaypoints(form.waypoints)
  if (removedCount === 0) {
    say('当前路线无共线密集冗余点，无需精简')
    return
  }
  form.waypoints = waypoints
  checkedWpIndices.value = []
  selectedWpIdx.value = form.waypoints.length ? form.waypoints.length - 1 : null
  dirty.value = true
  say(`已精简 ${removedCount} 个同一直线通道上的密集冗余点，保留全部拐角与关键里程点`)
}

function reverseWaypoints(): void {
  if (form.waypoints.length < 2) return
  form.waypoints = recomputePatrolTangentYaws([...form.waypoints].reverse(), false)
  checkedWpIndices.value = []
  dirty.value = true
  say('已反转整条巡检路线的行驶方向并重算航向角')
}

function moveWaypoint(idx: number, delta: -1 | 1): void {
  const next = idx + delta
  if (next < 0 || next >= form.waypoints.length) return
  const copy = [...form.waypoints]
  const [item] = copy.splice(idx, 1)
  copy.splice(next, 0, item)
  form.waypoints = recomputePatrolTangentYaws(copy, true)
  selectedWpIdx.value = next
  checkedWpIndices.value = []
  dirty.value = true
}

function insertMidpointAfter(idx: number): void {
  const curr = form.waypoints[idx]
  if (!curr) return
  const nxt = form.waypoints[idx + 1]
  const midX = nxt ? (curr.x + nxt.x) / 2 : curr.x + 3.0
  const midY = nxt ? (curr.y + nxt.y) / 2 : curr.y
  const copy = [...form.waypoints]
  copy.splice(idx + 1, 0, {
    name: `插点${idx + 2}`,
    x: Number(midX.toFixed(3)),
    y: Number(midY.toFixed(3)),
    yaw: curr.yaw,
    dwell_s: 0,
  })
  form.waypoints = recomputePatrolTangentYaws(copy, true)
  selectedWpIdx.value = idx + 1
  checkedWpIndices.value = []
  dirty.value = true
}

function removeSingleWaypoint(idx: number): void {
  form.waypoints.splice(idx, 1)
  syncTangentYaws(true)
  checkedWpIndices.value = []
  if (selectedWpIdx.value != null && selectedWpIdx.value >= form.waypoints.length) {
    selectedWpIdx.value = form.waypoints.length ? form.waypoints.length - 1 : null
  }
  dirty.value = true
}

const allWaypointsChecked = computed(
  () => form.waypoints.length > 0 && checkedWpIndices.value.length === form.waypoints.length,
)

function toggleCheckAllWaypoints(): void {
  if (allWaypointsChecked.value) {
    checkedWpIndices.value = []
  } else {
    checkedWpIndices.value = form.waypoints.map((_, i) => i)
  }
}

function toggleCheckWaypoint(idx: number): void {
  if (checkedWpIndices.value.includes(idx)) {
    checkedWpIndices.value = checkedWpIndices.value.filter((i) => i !== idx)
  } else {
    checkedWpIndices.value = [...checkedWpIndices.value, idx]
  }
}

function deleteCheckedWaypoints(): void {
  if (!checkedWpIndices.value.length) return
  const drop = new Set(checkedWpIndices.value)
  const count = drop.size
  form.waypoints = recomputePatrolTangentYaws(
    form.waypoints.filter((_, idx) => !drop.has(idx)),
    true,
  )
  checkedWpIndices.value = []
  selectedWpIdx.value = form.waypoints.length ? form.waypoints.length - 1 : null
  dirty.value = true
  say(`已批量删除 ${count} 个选中航点`)
}

function clearAllWaypoints(): void {
  if (!form.waypoints.length) return
  form.waypoints = []
  checkedWpIndices.value = []
  selectedWpIdx.value = null
  dirty.value = true
  say('已清空当前路线的全部航点，可重新点击地图标点')
}

function toggleAssignedUser(userId: string): void {
  if (form.assigned_user_ids.includes(userId)) {
    form.assigned_user_ids = form.assigned_user_ids.filter((id) => id !== userId)
  } else {
    form.assigned_user_ids = [...form.assigned_user_ids, userId]
  }
  dirty.value = true
}

const totalLengthM = computed(() => {
  const wps = form.waypoints
  if (wps.length < 2) return 0
  let sum = 0
  for (let i = 0; i < wps.length - 1; i += 1) {
    sum += Math.hypot(wps[i + 1].x - wps[i].x, wps[i + 1].y - wps[i].y)
  }
  if (form.closed && wps.length >= 3) {
    sum += Math.hypot(wps[0].x - wps[wps.length - 1].x, wps[0].y - wps[wps.length - 1].y)
  }
  return Math.round(sum * 10) / 10
})

const estimatedMinutes = computed(() => {
  if (form.waypoints.length < 2) return 0
  const travelSec = totalLengthM.value / 0.85
  const dwellSec = form.waypoints.reduce((acc, w) => acc + (Number(w.dwell_s) || 0), 0)
  return Math.max(1, Math.round((travelSec + dwellSec) / 60))
})

const selectedWaypoint = computed(() =>
  selectedWpIdx.value != null ? form.waypoints[selectedWpIdx.value] ?? null : null,
)

const isSelectedFinalWaypoint = computed(
  () => selectedWpIdx.value != null && selectedWpIdx.value === form.waypoints.length - 1,
)

function setFinalYawDeg(degValue: number): void {
  if (!form.waypoints.length || !Number.isFinite(degValue)) return
  const last = form.waypoints[form.waypoints.length - 1]
  last.yaw = Number(((degValue * Math.PI) / 180).toFixed(4))
  dirty.value = true
}

function alignFinalYawToTangent(): void {
  syncTangentYaws(false)
  dirty.value = true
}

async function saveCurrentRoute(): Promise<string | null> {
  if (saving.value) return null
  if (!form.name.trim()) {
    say('请填写巡检路线名称', 'error')
    return null
  }
  if (form.waypoints.length < 2) {
    say('巡检路线至少需要 2 个航点，请在地图上点击车位或通道添加', 'error')
    return null
  }
  saving.value = true
  try {
    const cleanWps = form.waypoints.map((w, idx) => ({
      name: String(w.name || idx + 1).trim() || String(idx + 1),
      x: Number(Number(w.x).toFixed(4)) || 0,
      y: Number(Number(w.y).toFixed(4)) || 0,
      yaw: Number(Number(w.yaw).toFixed(4)) || 0,
      dwell_s: Math.max(0, Math.round(Number(w.dwell_s) || 0)),
    }))
    let savedId = activeRouteId.value
    if (activeRouteId.value) {
      const res = await updatePatrolRoute(activeRouteId.value, {
        name: form.name.trim(),
        description: form.description.trim(),
        enabled: form.enabled,
        closed: form.closed,
        waypoints: cleanWps,
        assigned_user_ids: form.assigned_user_ids,
      })
      savedId = res.id
      say(
        `已保存「${res.name}」（${cleanWps.length} 个航点 · ${res.total_length_m} m · 已授权 ${form.assigned_user_ids.length} 名操作员），下发巡检时将自动同步至 R002 车端`,
      )
    } else {
      const res = await createPatrolRoute({
        robot_vehicle_id: form.robot_vehicle_id,
        name: form.name.trim(),
        description: form.description.trim(),
        enabled: form.enabled,
        closed: form.closed,
        waypoints: cleanWps,
        assigned_user_ids: form.assigned_user_ids,
      })
      savedId = res.id
      say(`已新建并保存「${res.name}」（路线 ${res.route_no}），操作员界面已同步生效`)
    }
    dirty.value = false
    await refreshCatalog(savedId)
    return savedId
  } catch (err) {
    say(errorMessage(err), 'error')
    return null
  } finally {
    saving.value = false
  }
}

async function saveAndDispatchNow(): Promise<void> {
  if (dispatching.value || saving.value) return
  let targetId = activeRouteId.value
  if (dirty.value || !targetId) {
    targetId = await saveCurrentRoute()
    if (!targetId) return
  }
  dispatching.value = true
  try {
    const res = await dispatchPatrolRoute(targetId, { source: 'VISUAL_PATROL_STUDIO' })
    say(`已向车端同步航点并启动「${form.name}」（任务编号 ${res.task?.task_code || res.command_id}）`)
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    dispatching.value = false
  }
}

async function removeActiveRoute(): Promise<void> {
  const cur = activeServerRoute.value
  if (!cur || cur.preset || saving.value) return
  if (!window.confirm(`确认删除自定义巡检路线「${cur.name}」？`)) return
  saving.value = true
  try {
    await deletePatrolRoute(cur.id)
    activeRouteId.value = null
    say(`已删除巡检路线「${cur.name}」`)
    await refreshCatalog(null)
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    saving.value = false
  }
}

// ==================== SVG 地图渲染与指针交互 ====================
const renderedSlots = computed(() =>
  R002_PARKING_52_ATLAS.map((entry) => {
    const polyPts = entry.slot.polygon
      .map((p) => {
        const uv = grid.worldToUv(p)
        return `${uv.u.toFixed(1)},${uv.v.toFixed(1)}`
      })
      .join(' ')
    const centerUv = grid.worldToUv({ x: entry.slot.center_x, y: entry.slot.center_y })
    const stopUv = grid.worldToUv({ x: entry.navX, y: entry.navY })
    return { entry, polyPts, centerUv, stopUv }
  }),
)

const renderedCorridors = computed(() =>
  R002_CORRIDOR_ANCHORS.map((c) => {
    const uv = grid.worldToUv({ x: c.x, y: c.y })
    return { ...c, u: uv.u, v: uv.v }
  }),
)

const renderedHoming = computed(() => {
  const pts = R002_HOMING_WAYPOINTS.map((h) => ({ ...h, ...grid.worldToUv(h) }))
  const origin = { ...R002_ORIGIN_POSE, ...grid.worldToUv(R002_ORIGIN_POSE) }
  return {
    polyline: pts.map((p) => `${p.u.toFixed(1)},${p.v.toFixed(1)}`).join(' '),
    pts,
    origin,
  }
})

const renderedWaypoints = computed(() =>
  form.waypoints.map((wp, idx) => {
    const uv = grid.worldToUv({ x: wp.x, y: wp.y })
    const tip = grid.worldToUv({
      x: wp.x + Math.cos(wp.yaw || 0) * 1.6,
      y: wp.y + Math.sin(wp.yaw || 0) * 1.6,
    })
    return { wp, idx, u: uv.u, v: uv.v, tipU: tip.u, tipV: tip.v }
  }),
)

const routePolyline = computed(() => {
  const pts = renderedWaypoints.value
  if (pts.length < 2) return ''
  const seq = form.closed && pts.length >= 3 ? [...pts, pts[0]] : pts
  return seq.map((p) => `${p.u.toFixed(1)},${p.v.toFixed(1)}`).join(' ')
})

const segmentArrows = computed(() => {
  const pts = renderedWaypoints.value
  const arrows: Array<{ u: number; v: number; deg: number; warn: boolean }> = []
  const warnSet = new Set(cornerIssues.value.map((c) => c.segmentIndex))
  const count = form.closed && pts.length >= 3 ? pts.length : pts.length - 1
  for (let i = 0; i < count; i += 1) {
    const a = pts[i]
    const b = pts[(i + 1) % pts.length]
    const du = b.u - a.u
    const dv = b.v - a.v
    if (Math.hypot(du, dv) < 28) continue
    arrows.push({
      u: (a.u + b.u) / 2,
      v: (a.v + b.v) / 2,
      deg: (Math.atan2(dv, du) * 180) / Math.PI,
      warn: warnSet.has(i),
    })
  }
  return arrows
})

const warningSegments = computed(() => {
  const pts = renderedWaypoints.value
  return cornerIssues.value
    .map((issue) => {
      const a = pts[issue.segmentIndex]
      const b = pts[issue.segmentIndex + 1]
      if (!a || !b) return null
      return { key: issue.segmentIndex, x1: a.u, y1: a.v, x2: b.u, y2: b.v, reason: issue.reason }
    })
    .filter((x): x is NonNullable<typeof x> => x !== null)
})

function svgPointFromEvent(e: WheelEvent | PointerEvent | MouseEvent): UV | null {
  const svg = svgEl.value
  if (!svg) return null
  const ctm = svg.getScreenCTM()
  if (!ctm) return null
  const pt = svg.createSVGPoint()
  pt.x = e.clientX
  pt.y = e.clientY
  const loc = pt.matrixTransform(ctm.inverse())
  return { u: loc.x, v: loc.y }
}

function resetView(): void {
  cam.value = { ...defaultBounds }
}

function zoomStep(factor: number): void {
  const cur = vb.value
  cam.value = zoomAt(cur, factor, { u: cur.x + cur.w / 2, v: cur.y + cur.h / 2 }, { minW: 160, maxW: 4200 })
}

function onWheel(e: WheelEvent): void {
  if (!panZoomUnlocked.value) return
  e.preventDefault()
  const at = svgPointFromEvent(e)
  if (!at) return
  cam.value = zoomAt(vb.value, e.deltaY < 0 ? 1.18 : 1 / 1.18, at, { minW: 160, maxW: 4200 })
}

function onWaypointPointerDown(idx: number, e: PointerEvent): void {
  if (!canManage.value || e.button !== 0) return
  e.stopPropagation()
  selectedWpIdx.value = idx
  draggingWpIdx.value = idx
}

let pointerDownAt: { x: number; y: number } | null = null

function onCanvasPointerDown(e: PointerEvent): void {
  if (e.button !== 0) return
  pointerDownAt = { x: e.clientX, y: e.clientY }
  if (panZoomUnlocked.value && draggingWpIdx.value === null) {
    panDrag = { clientX: e.clientX, clientY: e.clientY, startCam: { ...vb.value } }
  }
}

function onCanvasPointerMove(e: PointerEvent): void {
  if (draggingWpIdx.value !== null) {
    const uv = svgPointFromEvent(e)
    if (!uv) return
    const world = grid.uvToWorld(uv)
    if (!grid.inBounds(world)) return
    const wp = form.waypoints[draggingWpIdx.value]
    if (wp) {
      wp.x = Number(world.x.toFixed(3))
      wp.y = Number(world.y.toFixed(3))
      syncTangentYaws(true)
      dirty.value = true
    }
    return
  }
  if (panDrag && panZoomUnlocked.value) {
    const dx = e.clientX - panDrag.clientX
    const dy = e.clientY - panDrag.clientY
    const scale = Math.min(
      viewportSize.value.width / panDrag.startCam.w,
      viewportSize.value.height / panDrag.startCam.h,
    )
    if (scale > 0) {
      cam.value = panBy(panDrag.startCam, dx, dy, scale)
    }
  }
}

function onCanvasPointerUp(e: PointerEvent): void {
  if (draggingWpIdx.value !== null) {
    draggingWpIdx.value = null
    pointerDownAt = null
    return
  }
  const moved =
    pointerDownAt != null ? Math.hypot(e.clientX - pointerDownAt.x, e.clientY - pointerDownAt.y) : 999
  panDrag = null
  pointerDownAt = null

  if (moved <= 5 && tool.value === 'freehand' && canManage.value) {
    const uv = svgPointFromEvent(e)
    if (!uv) return
    const world = grid.uvToWorld(uv)
    if (!grid.inBounds(world)) return
    appendWaypointPose(`航点${form.waypoints.length + 1}`, world.x, world.y, 0)
  }
}

function onSlotClickOnMap(entry: R002ParkingPointEntry): void {
  if (!canManage.value) return
  if (tool.value === 'slot_snap') {
    appendSlotWaypoint(entry)
  } else {
    // 自由打点模式下点击车位同样安全吸附到车道前方停靠点，防止误点进车位内部
    appendSlotWaypoint(entry)
  }
}

watch(
  () => form.waypoints.map((w) => `${w.x},${w.y}`).join(';'),
  () => {
    // 手工修改表格坐标时自动保持途经点切线航向一致
    if (draggingWpIdx.value === null && form.waypoints.length >= 2) {
      const recomputed = recomputePatrolTangentYaws(form.waypoints, true)
      for (let i = 0; i < recomputed.length; i += 1) {
        if (Math.abs((form.waypoints[i].yaw || 0) - recomputed[i].yaw) > 1e-4) {
          form.waypoints[i].yaw = recomputed[i].yaw
        }
      }
    }
  },
)

onMounted(() => {
  if (!monitor.snapshot.robots.length) {
    void monitor.loadSnapshot().catch(() => {})
  }
  void refreshCatalog()
  if (frameEl.value && typeof ResizeObserver !== 'undefined') {
    const rect = frameEl.value.getBoundingClientRect()
    if (rect.width > 40 && rect.height > 40) {
      viewportSize.value = { width: rect.width, height: rect.height }
    }
    resizeObserver = new ResizeObserver((entries) => {
      const box = entries[0]?.contentRect
      if (box && box.width > 40 && box.height > 40) {
        viewportSize.value = { width: box.width, height: box.height }
      }
    })
    resizeObserver.observe(frameEl.value)
  }
})

onUnmounted(() => {
  resizeObserver?.disconnect()
})
</script>

<template>
  <section class="prs-studio" data-testid="patrol-route-studio">
    <p v-if="notice" class="prs-notice" :data-tone="noticeTone" role="status">
      <span>{{ notice }}</span>
      <button type="button" class="prs-notice-close" aria-label="关闭" @click="notice = ''">×</button>
    </p>

    <div class="prs-grid" :class="{ 'has-drawer': remoteTeachOpen }">
      <!-- 左栏：路线库与人员权限 -->
      <aside class="panel prs-left" aria-label="巡检路线列表与权限">
        <div class="prs-sec-head">
          <strong>实车巡检路线库 ({{ routes.length }})</strong>
          <div class="prs-mini-btns" v-if="canManage">
            <button
              type="button"
              class="prs-btn-sm primary"
              data-testid="prs-new-blank-btn"
              @click="startNewBlankRoute"
            >
              + 新建路线
            </button>
            <button
              type="button"
              class="prs-btn-sm"
              :disabled="!form.waypoints.length"
              data-testid="prs-duplicate-btn"
              @click="duplicateCurrentRoute"
            >
              复制
            </button>
          </div>
        </div>

        <div class="prs-route-list" data-testid="prs-route-list">
          <button
            v-for="r in routes"
            :key="r.id"
            type="button"
            class="prs-route-item"
            :class="{ active: activeRouteId === r.id }"
            :data-testid="`prs-select-route-${r.route_no}`"
            @click="loadRouteIntoForm(r)"
          >
            <div class="prs-ri-top">
              <span class="prs-rno">路线 {{ r.route_no }}</span>
              <strong>{{ r.name }}</strong>
            </div>
            <div class="prs-ri-meta">
              <span>{{ r.waypoint_count }} 点 · {{ r.total_length_m }} m</span>
              <span v-if="liveVehicleRouteNo === r.route_no" class="prs-live-pill">车端当前</span>
              <span v-else-if="r.preset" class="prs-preset-pill">车端预置</span>
            </div>
          </button>
          <div v-if="activeRouteId === null" class="prs-route-item active draft">
            <div class="prs-ri-top">
              <span class="prs-rno draft">新草稿</span>
              <strong>{{ form.name || '未命名新路线' }}</strong>
            </div>
            <div class="prs-ri-meta">
              <span>{{ form.waypoints.length }} 点 · {{ totalLengthM }} m（待保存）</span>
            </div>
          </div>
        </div>

        <!-- 当前路线属性与人员授权 -->
        <div class="prs-meta-form">
          <label>
            路线名称
            <input
              v-model="form.name"
              :disabled="!canManage"
              maxlength="128"
              placeholder="输入巡检路线名称"
              data-testid="prs-route-name-input"
              @input="dirty = true"
            />
          </label>
          <label>
            路线说明
            <input
              v-model="form.description"
              :disabled="!canManage"
              maxlength="300"
              placeholder="说明途经区域与巡检用途"
              @input="dirty = true"
            />
          </label>
          <div class="prs-switches">
            <label>
              <input v-model="form.enabled" type="checkbox" :disabled="!canManage" @change="dirty = true" />
              启用该路线
            </label>
            <label>
              <input v-model="form.closed" type="checkbox" :disabled="!canManage" @change="dirty = true" />
              首尾闭合环线
            </label>
          </div>

          <div v-if="canManage" class="prs-perm-box" data-testid="prs-permission-box">
            <div class="prs-sec-head">
              <span>下发操作员权限 ({{ form.assigned_user_ids.length }})</span>
              <button
                type="button"
                class="prs-link-btn"
                @click="
                  form.assigned_user_ids =
                    form.assigned_user_ids.length === assignableUsers.length
                      ? []
                      : assignableUsers.map((u) => u.id);
                  dirty = true
                "
              >
                {{ form.assigned_user_ids.length === assignableUsers.length ? '清空' : '全选' }}
              </button>
            </div>
            <div class="prs-user-checks">
              <label v-for="u in assignableUsers" :key="u.id" class="prs-user-row">
                <input
                  type="checkbox"
                  :checked="form.assigned_user_ids.includes(u.id)"
                  @change="toggleAssignedUser(u.id)"
                />
                <span>{{ u.display_name }} <small>({{ u.username }})</small></span>
              </label>
              <small v-if="!assignableUsers.length" class="prs-hint">暂无可分配操作员账号</small>
            </div>
          </div>
        </div>
      </aside>

      <!-- 中栏：可视化打点地图工作区 -->
      <section class="panel prs-center">
        <header class="prs-toolbar">
          <div class="prs-mode-group" role="group" aria-label="标点方式">
            <button
              type="button"
              class="prs-mode-btn"
              :class="{ active: tool === 'slot_snap' }"
              data-testid="prs-tool-slot-snap"
              @click="tool = 'slot_snap'"
            >
              ① 点选车位串线
            </button>
            <button
              type="button"
              class="prs-mode-btn"
              :class="{ active: tool === 'freehand' }"
              data-testid="prs-tool-freehand"
              @click="tool = 'freehand'"
            >
              ② 点击通道自由打点
            </button>
            <button
              type="button"
              class="prs-mode-btn"
              :disabled="!liveRobotPose || !canManage"
              title="将当前在线实车所在坐标直接加入路线末尾"
              data-testid="prs-capture-live-pose"
              @click="captureLiveVehiclePose"
            >
              ③ 采当前实车位置
            </button>
            <button
              type="button"
              class="prs-mode-btn"
              :class="{ active: remoteTeachOpen }"
              data-testid="prs-toggle-teach-drawer"
              @click="remoteTeachOpen = !remoteTeachOpen"
            >
              {{ remoteTeachOpen ? '收起视频/遥控' : '视频与遥控示教' }}
            </button>
          </div>

          <div class="prs-assist-group">
            <button
              type="button"
              class="prs-assist-btn"
              :class="{ warn: cornerIssues.length > 0 }"
              :disabled="!canManage || form.waypoints.length < 2"
              data-testid="prs-smart-corner-btn"
              title="跨区域点选车位后，自动插入主干道路口转向锚点，避免斜穿建筑或急弯卡顿"
              @click="runSmartCornerFix"
            >
              智能补齐拐角{{ cornerIssues.length ? ` (${cornerIssues.length})` : '' }}
            </button>
            <button
              type="button"
              class="prs-assist-btn"
              :disabled="!canManage || form.waypoints.length < 3"
              data-testid="prs-smart-thin-btn"
              title="自动精简同一直线通道上的密集冗余点，保留起点、终点、驻留点与拐弯点"
              @click="runSmartThinStraight"
            >
              精简直线密集点
            </button>
            <button
              type="button"
              class="prs-assist-btn"
              :class="{ active: panZoomUnlocked }"
              data-testid="prs-toggle-pan-lock"
              @click="panZoomUnlocked = !panZoomUnlocked"
            >
              {{ panZoomUnlocked ? '解锁平移缩放中' : '画面已锁定（点击移动）' }}
            </button>
            <button type="button" class="prs-assist-btn" :disabled="!panZoomUnlocked" @click="zoomStep(1.25)">＋</button>
            <button type="button" class="prs-assist-btn" :disabled="!panZoomUnlocked" @click="zoomStep(0.8)">－</button>
            <button type="button" class="prs-assist-btn" @click="resetView">全图</button>
          </div>
        </header>

        <!-- 快捷区段模板条 -->
        <div v-if="canManage" class="prs-quick-bar">
          <span class="prs-quick-label">快捷区段串联：</span>
          <button type="button" class="prs-chip-btn" data-testid="prs-preset-bottom" @click="appendZonePreset('bottom')">
            + 底排主道 (01→27)
          </button>
          <button type="button" class="prs-chip-btn" data-testid="prs-preset-branch" @click="appendZonePreset('right_branch')">
            + 右侧支路 (28→43)
          </button>
          <button type="button" class="prs-chip-btn" data-testid="prs-preset-top" @click="appendZonePreset('top')">
            + 顶排横区 (47→52)
          </button>
          <span class="prs-quick-sep">|</span>
          <label class="prs-inline-chk"><input v-model="showCorridorAnchors" type="checkbox" /> 路口锚点</label>
          <label class="prs-inline-chk"><input v-model="showHomingRef" type="checkbox" /> 返航线参考</label>
          <span class="prs-mode-tip">
            {{
              tool === 'slot_snap'
                ? '提示：点击车位号自动落点在车道安全停靠位；按住已生成航点圆圈可拖拽微调'
                : '提示：单击通道任意位置新增航点；按住航点圆圈可拖拽微调位置'
            }}
          </span>
        </div>

        <div
          ref="frameEl"
          class="prs-canvas-frame"
          :class="{ 'is-freehand': tool === 'freehand', 'is-unlocked': panZoomUnlocked }"
          data-testid="prs-map-canvas"
          @wheel="onWheel"
          @pointerdown="onCanvasPointerDown"
          @pointermove="onCanvasPointerMove"
          @pointerup="onCanvasPointerUp"
          @pointercancel="onCanvasPointerUp"
        >
          <svg
            ref="svgEl"
            class="prs-svg"
            :viewBox="`${vb.x} ${vb.y} ${vb.w} ${vb.h}`"
            preserveAspectRatio="xMidYMid meet"
          >
            <defs>
              <marker id="prs-wp-heading" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="4.5" markerHeight="4.5" orient="auto">
                <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#dc2626" />
              </marker>
            </defs>

            <image
              :href="siteVisualOverlayAssetUrl"
              x="0"
              y="0"
              :width="grid.w"
              :height="grid.h"
              preserveAspectRatio="none"
            />

            <!-- 52 车位点击热区与大字号编号 -->
            <g class="prs-slots-layer">
              <g
                v-for="item in renderedSlots"
                :key="item.entry.code"
                class="prs-slot"
                :data-testid="`prs-slot-${item.entry.code}`"
                @click.stop="onSlotClickOnMap(item.entry)"
              >
                <polygon :points="item.polyPts" class="prs-slot-poly" />
                <text
                  :x="item.centerUv.u"
                  :y="item.centerUv.v"
                  text-anchor="middle"
                  dominant-baseline="central"
                  class="prs-slot-code"
                >
                  {{ item.entry.code }}
                </text>
                <!-- 车道前方安全落点提示小圆点 -->
                <circle :cx="item.stopUv.u" :cy="item.stopUv.v" r="4.8" class="prs-slot-stop-hint" />
              </g>
            </g>

            <!-- 可选返航参考线 -->
            <g v-if="showHomingRef" opacity="0.68">
              <polyline
                :points="renderedHoming.polyline"
                fill="none"
                stroke="#d97706"
                stroke-width="5"
                stroke-dasharray="14 10"
              />
              <circle
                :cx="renderedHoming.origin.u"
                :cy="renderedHoming.origin.v"
                r="14"
                fill="#059669"
                stroke="#ffffff"
                stroke-width="3"
              />
            </g>

            <!-- 主干道路口转向锚点（点击可直接串入路线） -->
            <g v-if="showCorridorAnchors">
              <g
                v-for="c in renderedCorridors"
                :key="c.code"
                class="prs-corridor-anchor"
                :data-testid="`prs-corridor-${c.code}`"
                @click.stop="appendCorridorWaypoint(c)"
              >
                <title>{{ c.name }}（点击加入路线作为转向过渡点）</title>
                <rect
                  :x="c.u - 8"
                  :y="c.v - 8"
                  width="16"
                  height="16"
                  fill="#0ea5e9"
                  stroke="#ffffff"
                  stroke-width="2.4"
                  :transform="`rotate(45 ${c.u} ${c.v})`"
                />
              </g>
            </g>

            <!-- 巡检路线主轨迹线 + 方向箭头 -->
            <g v-if="routePolyline">
              <polyline
                :points="routePolyline"
                fill="none"
                stroke="#ffffff"
                stroke-width="12"
                stroke-linecap="round"
                stroke-linejoin="round"
                opacity="0.86"
              />
              <polyline
                :points="routePolyline"
                fill="none"
                stroke="#2563eb"
                stroke-width="7"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
              <!-- 跨建筑/急弯告警高亮线段 -->
              <line
                v-for="seg in warningSegments"
                :key="`warn-${seg.key}`"
                :x1="seg.x1"
                :y1="seg.y1"
                :x2="seg.x2"
                :y2="seg.y2"
                stroke="#ef4444"
                stroke-width="8"
                stroke-dasharray="14 8"
                stroke-linecap="round"
              />
              <!-- 行进方向箭头 -->
              <g
                v-for="(ar, aIdx) in segmentArrows"
                :key="`ar-${aIdx}`"
                :transform="`translate(${ar.u} ${ar.v}) rotate(${ar.deg})`"
              >
                <polygon
                  points="-7,-6 8,0 -7,6 -3,0"
                  :fill="ar.warn ? '#dc2626' : '#1e40af'"
                  stroke="#ffffff"
                  stroke-width="1.6"
                />
              </g>
            </g>

            <!-- 有序航点节点（支持按住直接拖拽微调） -->
            <g
              v-for="node in renderedWaypoints"
              :key="`wp-${node.idx}`"
              class="prs-wp-node"
              :class="{ selected: selectedWpIdx === node.idx }"
              :data-testid="`prs-map-wp-${node.idx + 1}`"
              @pointerdown="onWaypointPointerDown(node.idx, $event)"
              @click.stop="selectedWpIdx = node.idx"
            >
              <!-- 末点精确停车朝向箭头 -->
              <line
                v-if="node.idx === renderedWaypoints.length - 1"
                :x1="node.u"
                :y1="node.v"
                :x2="node.tipU"
                :y2="node.tipV"
                stroke="#dc2626"
                stroke-width="4"
                marker-end="url(#prs-wp-heading)"
              />
              <circle
                :cx="node.u"
                :cy="node.v"
                :r="selectedWpIdx === node.idx ? 16 : 13"
                :fill="
                  node.idx === 0
                    ? '#16a34a'
                    : node.idx === renderedWaypoints.length - 1
                      ? '#dc2626'
                      : '#2563eb'
                "
                :stroke="selectedWpIdx === node.idx ? '#fef08a' : '#ffffff'"
                :stroke-width="selectedWpIdx === node.idx ? 4 : 2.8"
              />
              <text :x="node.u" :y="node.v" text-anchor="middle" dominant-baseline="central" class="prs-wp-num">
                {{ node.idx + 1 }}
              </text>
            </g>

            <!-- 实车实时位姿 -->
            <g
              v-if="liveRobotPose"
              :transform="`translate(${liveRobotPose.u} ${liveRobotPose.v}) rotate(${liveRobotPose.rotDeg})`"
              :opacity="liveRobotPose.online ? 1 : 0.65"
            >
              <circle cx="0" cy="0" r="34" fill="rgba(14, 165, 233, 0.2)" stroke="#0284c7" stroke-width="2.5" />
              <image :href="robotTopdownUrl" x="-20" y="-30" width="40" height="60" />
            </g>
          </svg>
        </div>
      </section>

      <!-- 右栏：航点序列编排、诊断与保存/派发 -->
      <aside class="panel prs-right" aria-label="航点编排与保存">
        <div class="prs-metrics">
          <div>
            <span>航点数量</span>
            <strong>{{ form.waypoints.length }} 个</strong>
          </div>
          <div>
            <span>总里程</span>
            <strong>{{ totalLengthM }} m</strong>
          </div>
          <div>
            <span>预计巡检耗时</span>
            <strong>~{{ estimatedMinutes }} 分钟</strong>
          </div>
        </div>

        <!-- 跨建筑/急弯自动诊断提示 -->
        <div v-if="cornerIssues.length" class="prs-corner-alert" data-testid="prs-corner-alert">
          <div>
            <strong>检测到 {{ cornerIssues.length }} 段跨区折线缺少路口引导点</strong>
            <small>{{ cornerIssues[0].reason }}</small>
          </div>
          <button v-if="canManage" type="button" class="prs-btn-sm warn" @click="runSmartCornerFix">
            一键补齐
          </button>
        </div>

        <!-- 批量操作栏 -->
        <div v-if="canManage && form.waypoints.length" class="prs-batch-bar">
          <label class="prs-chk-all">
            <input type="checkbox" :checked="allWaypointsChecked" @change="toggleCheckAllWaypoints" />
            全选
          </label>
          <button
            type="button"
            class="prs-btn-sm danger"
            :disabled="!checkedWpIndices.length"
            data-testid="prs-delete-checked-btn"
            @click="deleteCheckedWaypoints"
          >
            删除选中({{ checkedWpIndices.length }})
          </button>
          <button
            type="button"
            class="prs-btn-sm"
            :disabled="form.waypoints.length < 2"
            data-testid="prs-reverse-btn"
            @click="reverseWaypoints"
          >
            反向
          </button>
          <button
            type="button"
            class="prs-btn-sm danger"
            data-testid="prs-clear-all-btn"
            @click="clearAllWaypoints"
          >
            清空
          </button>
        </div>

        <!-- 航点有序列表 -->
        <div v-if="form.waypoints.length" class="prs-wp-list" data-testid="prs-waypoint-list">
          <div
            v-for="(wp, idx) in form.waypoints"
            :key="idx"
            class="prs-wp-row"
            :class="{ selected: selectedWpIdx === idx }"
            @click="selectedWpIdx = idx"
          >
            <input
              v-if="canManage"
              type="checkbox"
              :checked="checkedWpIndices.includes(idx)"
              @click.stop
              @change="toggleCheckWaypoint(idx)"
            />
            <span
              class="prs-idx-badge"
              :class="idx === 0 ? 'start' : idx === form.waypoints.length - 1 ? 'end' : 'mid'"
            >
              {{ idx + 1 }}
            </span>
            <input
              v-model="wp.name"
              class="prs-wp-name"
              :disabled="!canManage"
              @input="dirty = true"
            />
            <div class="prs-wp-xy">
              <input
                v-model.number="wp.x"
                type="number"
                step="0.05"
                class="prs-num-in"
                :disabled="!canManage"
                aria-label="航点 X"
                @change="syncTangentYaws(true); dirty = true"
              />
              <input
                v-model.number="wp.y"
                type="number"
                step="0.05"
                class="prs-num-in"
                :disabled="!canManage"
                aria-label="航点 Y"
                @change="syncTangentYaws(true); dirty = true"
              />
            </div>
            <div v-if="canManage" class="prs-row-ops" @click.stop>
              <button type="button" title="上移" :disabled="idx === 0" @click="moveWaypoint(idx, -1)">↑</button>
              <button
                type="button"
                title="下移"
                :disabled="idx === form.waypoints.length - 1"
                @click="moveWaypoint(idx, 1)"
              >
                ↓
              </button>
              <button type="button" title="在此点后插入中点" @click="insertMidpointAfter(idx)">＋</button>
              <button type="button" title="移除" @click="removeSingleWaypoint(idx)">✕</button>
            </div>
          </div>
        </div>
        <div v-else class="prs-empty-wps">
          <strong>当前路线尚无航点</strong>
          <p>直接点击左侧地图上的 <b>01~52 车位</b>、<b>蓝色路口菱形</b> 或切换为「点击通道自由打点」即可生成路线。</p>
        </div>

        <!-- 选中航点精细参数（与 patrol_resume.py 执行机制严格对齐） -->
        <div v-if="selectedWaypoint && selectedWpIdx !== null" class="prs-wp-detail">
          <div class="prs-sec-head">
            <strong>#{{ selectedWpIdx + 1 }} {{ selectedWaypoint.name }} 参数</strong>
            <span class="prs-pass-tag">
              {{
                isSelectedFinalWaypoint
                  ? '终点：精确对准朝向停靠'
                  : '途经点：切线平顺通过（不停车旋转）'
              }}
            </span>
          </div>
          <div class="prs-detail-row">
            <label>
              驻留时间 (秒)
              <input
                v-model.number="selectedWaypoint.dwell_s"
                type="number"
                min="0"
                max="600"
                :disabled="!canManage"
                @input="dirty = true"
              />
            </label>
            <label v-if="isSelectedFinalWaypoint">
              终点朝向 (°)
              <div class="prs-yaw-box">
                <input
                  type="number"
                  step="5"
                  :disabled="!canManage"
                  :value="Math.round((selectedWaypoint.yaw * 180) / Math.PI)"
                  @change="setFinalYawDeg(Number(($event.target as HTMLInputElement).value))"
                />
                <button v-if="canManage" type="button" class="prs-btn-sm" @click="alignFinalYawToTangent">
                  沿切线
                </button>
              </div>
            </label>
            <div v-else class="prs-auto-yaw-note">
              <span>切线航向</span>
              <b>{{ ((selectedWaypoint.yaw * 180) / Math.PI).toFixed(1) }}°（自动）</b>
            </div>
          </div>
        </div>

        <!-- 底部保存与下发操作区 -->
        <footer class="prs-footer">
          <button
            v-if="canManage"
            type="button"
            class="primary-button prs-save-btn"
            :disabled="saving || dispatching"
            data-testid="prs-save-route-btn"
            @click="saveCurrentRoute"
          >
            {{ saving ? '保存中…' : dirty ? '保存路线并下发权限 *' : '保存路线并下发权限' }}
          </button>
          <div class="prs-footer-sub">
            <button
              v-if="canDispatch"
              type="button"
              class="secondary-button compact"
              :disabled="saving || dispatching || form.waypoints.length < 2"
              data-testid="prs-save-and-dispatch-btn"
              @click="saveAndDispatchNow"
            >
              {{ dispatching ? '派发中…' : '保存并立即巡检' }}
            </button>
            <button
              v-if="canManage && activeServerRoute && !activeServerRoute.preset"
              type="button"
              class="prs-del-route-btn"
              :disabled="saving"
              @click="removeActiveRoute"
            >
              删除该路线
            </button>
          </div>
        </footer>
      </aside>

      <!-- 可展开的远程双路视频（RGB + 前/后雷达深度/红外）+ 全向遥控实车采点抽屉 -->
      <EditorRemoteTeachDrawer
        v-if="remoteTeachOpen"
        v-model:vehicle-id="linkedVehicleId"
        :is-draft="canManage"
        :scene-id="null"
        :teach-eligible="Boolean(liveRobotPose?.online)"
        @focus-robot="onDrawerFocusRobot"
        @record-pose-point="onDrawerRecordPosePoint"
        @close="remoteTeachOpen = false"
      />
    </div>
  </section>
</template>

<style scoped>
.prs-studio {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.prs-notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 0;
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 600;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
}

.prs-notice[data-tone='warn'] {
  background: #fffbeb;
  border-color: #fcd34d;
  color: #92400e;
}

.prs-notice[data-tone='error'] {
  background: #fef2f2;
  border-color: #fecaca;
  color: #b91c1c;
}

.prs-notice-close {
  border: none;
  background: transparent;
  font-size: 16px;
  cursor: pointer;
  color: inherit;
}

.prs-grid {
  display: grid;
  grid-template-columns: 268px minmax(0, 1fr) 336px;
  gap: 10px;
  align-items: stretch;
  min-height: 670px;
}

.prs-grid.has-drawer {
  grid-template-columns: 250px minmax(0, 1fr) 316px 356px;
}

.prs-left,
.prs-right {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  max-height: 730px;
  overflow-y: auto;
}

.prs-center {
  display: flex;
  flex-direction: column;
  padding: 10px 12px;
  min-height: 670px;
}

.prs-sec-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 12.5px;
}

.prs-mini-btns {
  display: flex;
  gap: 4px;
}

.prs-btn-sm {
  height: 25px;
  padding: 0 8px;
  border-radius: 5px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.prs-btn-sm.primary {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.prs-btn-sm.warn {
  border-color: #d97706;
  background: #f59e0b;
  color: #ffffff;
}

.prs-btn-sm.danger {
  border-color: #fecaca;
  background: #fef2f2;
  color: #b91c1c;
}

.prs-btn-sm:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.prs-route-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 220px;
  overflow-y: auto;
}

.prs-route-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
  text-align: left;
  cursor: pointer;
}

.prs-route-item.active {
  border-color: #2563eb;
  background: #eff6ff;
}

.prs-ri-top {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}

.prs-ri-top strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.prs-rno {
  padding: 1px 6px;
  border-radius: 4px;
  background: #dbeafe;
  color: #1d4ed8;
  font-size: 11px;
  font-weight: 800;
  white-space: nowrap;
}

.prs-rno.draft {
  background: #fef3c7;
  color: #92400e;
}

.prs-ri-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: #64748b;
}

.prs-live-pill {
  padding: 0 6px;
  border-radius: 999px;
  background: #dcfce7;
  color: #166534;
  font-weight: 700;
}

.prs-preset-pill {
  padding: 0 6px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #475569;
  font-weight: 600;
}

.prs-meta-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid #e2e8f0;
  font-size: 12px;
}

.prs-meta-form label {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-weight: 600;
  color: #334155;
}

.prs-meta-form input[type='text'],
.prs-meta-form input:not([type]) {
  height: 30px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 0 8px;
  font-size: 12px;
}

.prs-switches {
  display: flex;
  gap: 12px;
}

.prs-switches label {
  flex-direction: row;
  align-items: center;
  gap: 5px;
  cursor: pointer;
}

.prs-perm-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.prs-link-btn {
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 11.5px;
  font-weight: 700;
  cursor: pointer;
}

.prs-user-checks {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 135px;
  overflow-y: auto;
}

.prs-user-row {
  flex-direction: row !important;
  align-items: center;
  gap: 6px !important;
  font-weight: 500 !important;
  cursor: pointer;
}

.prs-user-row small {
  color: #64748b;
}

.prs-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid #e2e8f0;
}

.prs-mode-group,
.prs-assist-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}

.prs-mode-btn {
  height: 29px;
  padding: 0 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}

.prs-mode-btn.active {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.prs-mode-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.prs-assist-btn {
  height: 27px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.prs-assist-btn.active {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
}

.prs-assist-btn.warn {
  border-color: #f59e0b;
  background: #fffbeb;
  color: #b45309;
  font-weight: 700;
}

.prs-assist-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.prs-quick-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 6px 0;
  font-size: 11.5px;
  color: #475569;
}

.prs-quick-label {
  font-weight: 700;
  color: #334155;
}

.prs-chip-btn {
  height: 24px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}

.prs-chip-btn:hover {
  background: #dbeafe;
}

.prs-quick-sep {
  color: #cbd5e1;
}

.prs-inline-chk {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-weight: 600;
  cursor: pointer;
}

.prs-mode-tip {
  margin-left: auto;
  color: #64748b;
  font-size: 11px;
}

.prs-canvas-frame {
  flex: 1 1 auto;
  min-height: 550px;
  border-radius: 8px;
  border: 1px solid #dbe4f0;
  background: #eef2f7;
  overflow: hidden;
  position: relative;
}

.prs-canvas-frame.is-freehand {
  cursor: crosshair;
}

.prs-canvas-frame.is-unlocked {
  cursor: grab;
}

.prs-svg {
  width: 100%;
  height: 100%;
  display: block;
  user-select: none;
}

.prs-slot {
  cursor: pointer;
}

.prs-slot-poly {
  fill: rgba(37, 99, 235, 0.11);
  stroke: rgba(29, 78, 216, 0.68);
  stroke-width: 2;
}

.prs-slot:hover .prs-slot-poly {
  fill: rgba(14, 165, 233, 0.3);
  stroke: #0284c7;
  stroke-width: 3.5;
}

.prs-slot-code {
  font-size: 32px;
  font-weight: 800;
  fill: #0f172a;
  stroke: rgba(255, 255, 255, 0.94);
  stroke-width: 6px;
  paint-order: stroke fill;
  pointer-events: none;
}

.prs-slot-stop-hint {
  fill: #0ea5e9;
  stroke: #ffffff;
  stroke-width: 1.5;
  opacity: 0.78;
}

.prs-corridor-anchor {
  cursor: pointer;
}

.prs-wp-node {
  cursor: move;
}

.prs-wp-num {
  font-size: 13px;
  font-weight: 800;
  fill: #ffffff;
  pointer-events: none;
}

.prs-metrics {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
  padding: 8px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  text-align: center;
}

.prs-metrics span {
  display: block;
  font-size: 11px;
  color: #64748b;
}

.prs-metrics strong {
  font-size: 13.5px;
  color: #0f172a;
}

.prs-corner-alert {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fffbeb;
  border: 1px solid #f59e0b;
  color: #92400e;
  font-size: 11.5px;
}

.prs-corner-alert strong {
  display: block;
}

.prs-corner-alert small {
  display: block;
  color: #b45309;
}

.prs-batch-bar {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.prs-chk-all {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  font-weight: 600;
  margin-right: auto;
  cursor: pointer;
}

.prs-wp-list {
  flex: 1 1 auto;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-height: 220px;
}

.prs-wp-row {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 5px 6px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #ffffff;
  font-size: 11.5px;
}

.prs-wp-row.selected {
  border-color: #2563eb;
  background: #eff6ff;
}

.prs-idx-badge {
  min-width: 20px;
  height: 20px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  font-size: 10.5px;
  font-weight: 800;
  flex-shrink: 0;
}

.prs-idx-badge.start {
  background: #16a34a;
}

.prs-idx-badge.mid {
  background: #2563eb;
}

.prs-idx-badge.end {
  background: #dc2626;
}

.prs-wp-name {
  width: 68px;
  height: 24px;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  padding: 0 4px;
  font-size: 11.5px;
}

.prs-wp-xy {
  display: flex;
  gap: 3px;
  flex: 1 1 auto;
}

.prs-num-in {
  width: 54px;
  height: 24px;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  padding: 0 3px;
  font-size: 11px;
  font-family: var(--yd-mono, monospace);
}

.prs-row-ops {
  display: flex;
  gap: 2px;
}

.prs-row-ops button {
  width: 20px;
  height: 22px;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  background: #f8fafc;
  font-size: 11px;
  cursor: pointer;
}

.prs-row-ops button:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.prs-empty-wps {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 18px 12px;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  background: #f8fafc;
  text-align: center;
  font-size: 12px;
  color: #475569;
}

.prs-empty-wps p {
  margin: 6px 0 0;
  line-height: 1.5;
}

.prs-wp-detail {
  padding: 8px 10px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 11.5px;
}

.prs-pass-tag {
  font-size: 10.5px;
  font-weight: 700;
  color: #1d4ed8;
}

.prs-detail-row {
  display: grid;
  grid-template-columns: 1fr 1.3fr;
  gap: 8px;
  align-items: end;
}

.prs-detail-row label {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-weight: 600;
  color: #334155;
}

.prs-detail-row input {
  height: 26px;
  border: 1px solid #cbd5e1;
  border-radius: 5px;
  padding: 0 6px;
  font-size: 12px;
}

.prs-yaw-box {
  display: flex;
  gap: 4px;
}

.prs-yaw-box input {
  width: 68px;
}

.prs-auto-yaw-note {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.prs-auto-yaw-note span {
  color: #64748b;
}

.prs-footer {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 8px;
  border-top: 1px solid #e2e8f0;
}

.prs-save-btn {
  width: 100%;
  justify-content: center;
}

.prs-footer-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.prs-del-route-btn {
  height: 28px;
  padding: 0 10px;
  border-radius: 6px;
  border: 1px solid #fecaca;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

@media (max-width: 1320px) {
  .prs-grid,
  .prs-grid.has-drawer {
    grid-template-columns: 1fr;
  }
}
</style>
