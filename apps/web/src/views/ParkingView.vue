<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import PageHeader from '@/components/PageHeader.vue'
import { api, errorMessage } from '@/lib/api'
import { newUuid } from '@/lib/id'
import { fetchPatrolRoutes, type VehiclePatrolRoute } from '@/lib/patrol-routes'
import {
  R002_CORRIDOR_ANCHORS,
  R002_HOMING_WAYPOINTS,
  R002_ORIGIN_POSE,
  R002_PARKING_52_ATLAS,
  R002_SITE_GRID_SPEC,
  type R002ParkingPointEntry,
  type R002WaypointPose,
} from '@/lib/r002-vehicle-points'
import { SceneGrid, matchAspect, panBy, zoomAt, type UV, type ViewBox } from '@/lib/scene-view'
import { trackUiClick } from '@/lib/ui-audit'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'
import siteVisualOverlayAssetUrl from '@/assets/site_visual/r002-2d-v2/site_visual_2d.webp?url'
import robotTopdownUrl from '@/assets/yd/map/robot_topdown_v4.png'

const auth = useAuthStore()
const monitor = useMonitorStore()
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

const frameEl = ref<HTMLDivElement | null>(null)
const svgEl = ref<SVGSVGElement | null>(null)
const viewportSize = ref({ width: 960, height: 640 })
const cam = ref<ViewBox>({ ...defaultBounds })
const vb = computed<ViewBox>(() => matchAspect(cam.value, viewportSize.value))
const panZoomUnlocked = ref(false)
let dragStart: { clientX: number; clientY: number; startCam: ViewBox } | null = null
let resizeObserver: ResizeObserver | null = null

const layers = reactive({
  slots: true,
  stopPoses: true,
  patrolRoutes: true,
  homingAndOrigin: true,
  corridorAnchors: false,
})

const inspectorTab = ref<'slots' | 'routes' | 'homing'>('slots')
const slotQuery = ref('')
const zoneFilter = ref<'all' | 'bottom' | 'right_branch' | 'right_upper' | 'top'>('all')
const selectedSlotCode = ref<string>('01')
const selectedRouteFilterId = ref<string>('ALL')
const selectedSystemCode = ref<string>('ORIGIN')

const routes = ref<VehiclePatrolRoute[]>([])
const loadingRoutes = ref(false)
const actionBusy = ref(false)
const notice = ref('')
const noticeTone = ref<'ok' | 'error'>('ok')

function setNotice(msg: string, tone: 'ok' | 'error' = 'ok'): void {
  notice.value = msg
  noticeTone.value = tone
}

async function loadRoutes(): Promise<void> {
  loadingRoutes.value = true
  try {
    const res = await fetchPatrolRoutes()
    routes.value = res.routes
  } catch {
    routes.value = []
  } finally {
    loadingRoutes.value = false
  }
}

const liveRobot = computed(() => {
  const r =
    monitor.snapshot.robots.find((item) => item.vehicle_id === 'firebot-vehicle-02') ??
    monitor.robot ??
    monitor.snapshot.robots[0] ??
    null
  return r
})

const liveRobotPose = computed(() => {
  const r = liveRobot.value
  if (!r || typeof r.x !== 'number' || typeof r.y !== 'number') return null
  if (!Number.isFinite(r.x) || !Number.isFinite(r.y)) return null
  const uv = grid.worldToUv({ x: r.x, y: r.y })
  const theta = typeof r.theta === 'number' && Number.isFinite(r.theta) ? r.theta : 0
  // robot_topdown_v4.png 车头朝图片正上方 (-v)，因此 SVG 旋转角 = headingDeg + 90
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

const liveVehicleStarted = computed(() => {
  const rs = (liveRobot.value?.robot_status as Record<string, unknown> | null | undefined) ?? {}
  if (rs.vehicle_starting === true) return false
  if (typeof rs.vehicle_started === 'boolean') return rs.vehicle_started
  return rs.chassis_alive === true && rs.nav_alive === true
})

const liveVehicleRouteNo = computed<number | null>(() => {
  const rs = (liveRobot.value?.robot_status as Record<string, unknown> | null | undefined) ?? {}
  const rno = Number(rs.patrol_route_no)
  return Number.isFinite(rno) && rno >= 1 ? rno : null
})

const canNavigateTest = computed(() => {
  const r = liveRobot.value
  if (!r || r.online_state !== 'ONLINE') return false
  if (!auth.can('robot.control.task')) return false
  if (!liveVehicleStarted.value) return false
  if (r.operation_readiness && r.operation_readiness.control_frozen !== false) return false
  return Boolean(r.supported_commands?.includes('navigate_slot'))
})

const navigateDisabledReason = computed(() => {
  const r = liveRobot.value
  if (!auth.can('robot.control.task')) return '当前账号无任务控制权限'
  if (!r || r.online_state !== 'ONLINE') return '车辆当前离线'
  if (!liveVehicleStarted.value) return '需先启动车辆后才可定点前往测试'
  if (r.operation_readiness && r.operation_readiness.control_frozen !== false) return '下行控制门禁未放行'
  return ''
})

const filteredSlots = computed(() => {
  const q = slotQuery.value.trim().toLowerCase().replace(/^a-/, '')
  return R002_PARKING_52_ATLAS.filter((entry) => {
    if (zoneFilter.value !== 'all' && entry.zone !== zoneFilter.value) return false
    if (!q) return true
    return entry.code.toLowerCase().includes(q) || entry.zoneLabel.toLowerCase().includes(q)
  })
})

const selectedSlotEntry = computed<R002ParkingPointEntry>(
  () => R002_PARKING_52_ATLAS.find((e) => e.code === selectedSlotCode.value) ?? R002_PARKING_52_ATLAS[0],
)

const visibleRoutesOnMap = computed(() => {
  if (!layers.patrolRoutes) return []
  const enabled = routes.value.filter((r) => r.enabled)
  if (selectedRouteFilterId.value === 'ALL') return enabled
  return routes.value.filter((r) => r.id === selectedRouteFilterId.value)
})

const ROUTE_COLORS = ['#2563eb', '#0891b2', '#7c3aed', '#059669', '#db2777']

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
    const arrowTipUv = grid.worldToUv({
      x: entry.navX + Math.cos(entry.navYaw) * 1.15,
      y: entry.navY + Math.sin(entry.navYaw) * 1.15,
    })
    return {
      entry,
      polyPts,
      centerUv,
      stopUv,
      arrowTipUv,
    }
  }),
)

const renderedRoutes = computed(() =>
  visibleRoutesOnMap.value.map((route, rIdx) => {
    const color = ROUTE_COLORS[rIdx % ROUTE_COLORS.length]
    const pts = route.waypoints.map((wp, idx) => {
      const uv = grid.worldToUv({ x: wp.x, y: wp.y })
      return { ...wp, idx, u: uv.u, v: uv.v }
    })
    const closedPts = route.closed && pts.length >= 3 ? [...pts, pts[0]] : pts
    return {
      route,
      color,
      polyline: closedPts.map((p) => `${p.u.toFixed(1)},${p.v.toFixed(1)}`).join(' '),
      pts,
    }
  }),
)

const renderedHoming = computed(() => {
  const pts = R002_HOMING_WAYPOINTS.map((hp) => {
    const uv = grid.worldToUv({ x: hp.x, y: hp.y })
    return { ...hp, u: uv.u, v: uv.v }
  })
  const originUv = grid.worldToUv({ x: R002_ORIGIN_POSE.x, y: R002_ORIGIN_POSE.y })
  return {
    polyline: pts.map((p) => `${p.u.toFixed(1)},${p.v.toFixed(1)}`).join(' '),
    pts,
    origin: { ...R002_ORIGIN_POSE, u: originUv.u, v: originUv.v },
  }
})

const renderedCorridors = computed(() =>
  R002_CORRIDOR_ANCHORS.map((c) => {
    const uv = grid.worldToUv({ x: c.x, y: c.y })
    return { ...c, u: uv.u, v: uv.v }
  }),
)

const systemPointsList = computed<Array<R002WaypointPose & { category: string }>>(() => [
  { ...R002_ORIGIN_POSE, category: '待命基准点' },
  ...R002_HOMING_WAYPOINTS.map((h) => ({ ...h, category: '一键返航节点' })),
  ...R002_CORRIDOR_ANCHORS.map((c) => ({ ...c, category: '主干道路口锚点' })),
])

function radToDeg(rad: number): string {
  return ((rad * 180) / Math.PI).toFixed(1)
}

function resetView(): void {
  cam.value = { ...defaultBounds }
}

function zoomStep(factor: number): void {
  const cur = vb.value
  cam.value = zoomAt(cur, factor, { u: cur.x + cur.w / 2, v: cur.y + cur.h / 2 }, { minW: 160, maxW: 4200 })
}

function focusWorldPoint(x: number, y: number): void {
  const uv = grid.worldToUv({ x, y })
  const cur = vb.value
  if (cur.w > 1800) return
  cam.value = {
    x: uv.u - cur.w / 2,
    y: uv.v - cur.h / 2,
    w: cur.w,
    h: cur.h,
  }
}

function selectSlot(entry: R002ParkingPointEntry): void {
  selectedSlotCode.value = entry.code
  inspectorTab.value = 'slots'
  focusWorldPoint(entry.navX, entry.navY)
  trackUiClick('PARKING_ATLAS_SELECT_SLOT', { target: entry.code })
}

function selectSystemPoint(pt: R002WaypointPose): void {
  selectedSystemCode.value = pt.code
  focusWorldPoint(pt.x, pt.y)
}

function svgPointFromEvent(e: WheelEvent | PointerEvent): UV | null {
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

function onWheel(e: WheelEvent): void {
  if (!panZoomUnlocked.value) return
  e.preventDefault()
  const at = svgPointFromEvent(e)
  if (!at) return
  const factor = e.deltaY < 0 ? 1.18 : 1 / 1.18
  cam.value = zoomAt(vb.value, factor, at, { minW: 160, maxW: 4200 })
}

function onPointerDown(e: PointerEvent): void {
  if (!panZoomUnlocked.value || e.button !== 0) return
  dragStart = { clientX: e.clientX, clientY: e.clientY, startCam: { ...vb.value } }
}

function onPointerMove(e: PointerEvent): void {
  if (!dragStart || !panZoomUnlocked.value) return
  const dx = e.clientX - dragStart.clientX
  const dy = e.clientY - dragStart.clientY
  const scale = Math.min(
    viewportSize.value.width / dragStart.startCam.w,
    viewportSize.value.height / dragStart.startCam.h,
  )
  if (scale > 0) {
    cam.value = panBy(dragStart.startCam, dx, dy, scale)
  }
}

function onPointerUp(): void {
  dragStart = null
}

async function testNavigateToSlot(entry: R002ParkingPointEntry): Promise<void> {
  const r = liveRobot.value
  if (!r || !canNavigateTest.value || actionBusy.value) return
  actionBusy.value = true
  notice.value = ''
  try {
    const { data } = await api.post(
      `/robots/${r.vehicle_id}/commands/action`,
      { action: 'navigate_slot', params: { slot_code: entry.code } },
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    setNotice(`已向 ${r.vehicle_id} 下发前往 ${entry.code} 号车位指令（命令 ${data?.command_id || '已入队'}）`, 'ok')
  } catch (err) {
    setNotice(errorMessage(err), 'error')
  } finally {
    actionBusy.value = false
  }
}

function openStudioWithSlot(slotCode?: string): void {
  void router.push({
    path: '/maps/editor',
    query: slotCode ? { append_slot: slotCode } : {},
  })
}

onMounted(() => {
  if (!monitor.snapshot.robots.length) {
    void monitor.loadSnapshot().catch(() => {})
  }
  void loadRoutes()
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
  <PageHeader
    eyebrow="地图与点位"
    title="园区地图与车端导航点位总览"
    description="统一查看与核验 R002 车端 52 个车位前方停靠点（parking.xml）、已配置巡逻路线（waypoints*.xml）、一键返航节点（homing.xml）及待命原点（origin.xml）。"
  >
    <div class="pa-header-actions">
      <button class="secondary-button compact" type="button" :disabled="loadingRoutes" @click="loadRoutes">
        刷新点位与路线
      </button>
      <RouterLink
        v-if="auth.can('map.edit')"
        to="/maps/editor"
        class="primary-button compact"
        data-testid="parking-open-route-studio"
      >
        去巡逻路线编辑器 →
      </RouterLink>
    </div>
  </PageHeader>

  <p v-if="notice" class="inline-notice" :data-theme="noticeTone" role="status">{{ notice }}</p>

  <!-- 顶部关键指标条 -->
  <section class="pa-kpi-strip" data-testid="parking-kpi-strip">
    <div class="pa-kpi-card">
      <span class="pa-kpi-label">配准园区底图</span>
      <strong>outdoor_2d · 0.05 m/px</strong>
      <small>3228 × 2912 px（161.4 × 145.6 m）</small>
    </div>
    <div class="pa-kpi-card">
      <span class="pa-kpi-label">车位与停靠位姿</span>
      <strong>52 个实车车位 (01~52)</strong>
      <small>底排 27 · 右侧支路 16 · 右上 3 · 顶排 6</small>
    </div>
    <div class="pa-kpi-card">
      <span class="pa-kpi-label">已配置巡检路线</span>
      <strong>{{ routes.length }} 条路线</strong>
      <small>{{
        liveVehicleRouteNo ? `车端当前选定：路线 ${liveVehicleRouteNo}` : '支持多路线切换与权限下发'
      }}</small>
    </div>
    <div class="pa-kpi-card">
      <span class="pa-kpi-label">返航与车辆实时位置</span>
      <strong>{{
        liveRobotPose
          ? `${liveRobotPose.online ? '在线' : '离线快照'} (${liveRobotPose.x.toFixed(1)}, ${liveRobotPose.y.toFixed(1)})`
          : '原点 + 6 级返航节点'
      }}</strong>
      <small>原点 ({{ R002_ORIGIN_POSE.x.toFixed(2) }}, {{ R002_ORIGIN_POSE.y.toFixed(2) }}) · 6 节点返航</small>
    </div>
  </section>

  <div class="pa-workspace" data-testid="parking-atlas-workspace">
    <!-- 左栏：交互式园区点位总览地图 -->
    <section class="panel pa-map-panel">
      <header class="pa-map-toolbar">
        <div class="pa-layer-checks" role="group" aria-label="点位图层开关">
          <label><input v-model="layers.slots" type="checkbox" /> 车位与编号(52)</label>
          <label><input v-model="layers.stopPoses" type="checkbox" /> 车道停靠点(parking.xml)</label>
          <label><input v-model="layers.patrolRoutes" type="checkbox" /> 巡检路线</label>
          <select
            v-if="layers.patrolRoutes && routes.length"
            v-model="selectedRouteFilterId"
            class="pa-route-filter"
            aria-label="预览巡检路线筛选"
          >
            <option value="ALL">全部启用路线 ({{ routes.filter((r) => r.enabled).length }})</option>
            <option v-for="r in routes" :key="r.id" :value="r.id">
              路线 {{ r.route_no }} · {{ r.name }} ({{ r.waypoint_count }}点)
            </option>
          </select>
          <label><input v-model="layers.homingAndOrigin" type="checkbox" /> 返航与原点</label>
          <label><input v-model="layers.corridorAnchors" type="checkbox" /> 路口引导锚点</label>
        </div>

        <div class="pa-view-btns">
          <button
            type="button"
            class="pa-tool-btn"
            :class="{ active: panZoomUnlocked }"
            data-testid="parking-toggle-pan-lock"
            @click="panZoomUnlocked = !panZoomUnlocked"
          >
            {{ panZoomUnlocked ? '已解锁拖动/缩放' : '画面已固定（点击移动）' }}
          </button>
          <button type="button" class="pa-tool-btn" :disabled="!panZoomUnlocked" @click="zoomStep(1.25)">＋</button>
          <button type="button" class="pa-tool-btn" :disabled="!panZoomUnlocked" @click="zoomStep(0.8)">－</button>
          <button type="button" class="pa-tool-btn" @click="resetView">适配全图</button>
        </div>
      </header>

      <div
        ref="frameEl"
        class="pa-canvas-frame"
        :class="{ unlocked: panZoomUnlocked }"
        data-testid="parking-atlas-map"
        @wheel="onWheel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="onPointerUp"
      >
        <svg
          ref="svgEl"
          class="pa-svg"
          :viewBox="`${vb.x} ${vb.y} ${vb.w} ${vb.h}`"
          preserveAspectRatio="xMidYMid meet"
        >
          <defs>
            <marker id="pa-stop-arrow" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="4.5" markerHeight="4.5" orient="auto">
              <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#0284c7" />
            </marker>
          </defs>

          <!-- 1:1 严格配准园区底图 -->
          <image
            :href="siteVisualOverlayAssetUrl"
            x="0"
            y="0"
            :width="grid.w"
            :height="grid.h"
            preserveAspectRatio="none"
          />

          <!-- 52 车位多边形与大号清晰车位号 -->
          <g v-if="layers.slots" class="pa-layer-slots">
            <g
              v-for="item in renderedSlots"
              :key="item.entry.code"
              class="pa-slot-group"
              :class="{ selected: item.entry.code === selectedSlotCode }"
              :data-testid="`parking-slot-${item.entry.code}`"
              @click.stop="selectSlot(item.entry)"
            >
              <polygon :points="item.polyPts" class="pa-slot-poly" />
              <text
                :x="item.centerUv.u"
                :y="item.centerUv.v"
                text-anchor="middle"
                dominant-baseline="central"
                class="pa-slot-code"
              >
                {{ item.entry.code }}
              </text>
            </g>
          </g>

          <!-- 车端 parking.xml 真实车道前方停靠位姿 + 朝向箭头 -->
          <g v-if="layers.stopPoses" class="pa-layer-stops">
            <g
              v-for="item in renderedSlots"
              :key="`stop-${item.entry.code}`"
              class="pa-stop-pose"
              :class="{ selected: item.entry.code === selectedSlotCode }"
              @click.stop="selectSlot(item.entry)"
            >
              <line
                :x1="item.stopUv.u"
                :y1="item.stopUv.v"
                :x2="item.arrowTipUv.u"
                :y2="item.arrowTipUv.v"
                class="pa-stop-heading"
                marker-end="url(#pa-stop-arrow)"
              />
              <circle
                :cx="item.stopUv.u"
                :cy="item.stopUv.v"
                :r="item.entry.code === selectedSlotCode ? 10 : 6.2"
                class="pa-stop-dot"
              />
            </g>
          </g>

          <!-- 一键返航路径 (homing.xml) 与待命原点 (origin.xml) -->
          <g v-if="layers.homingAndOrigin" class="pa-layer-homing">
            <polyline
              :points="renderedHoming.polyline"
              fill="none"
              stroke="#d97706"
              stroke-width="6"
              stroke-dasharray="16 10"
              stroke-linecap="round"
              stroke-linejoin="round"
              opacity="0.85"
            />
            <g
              v-for="hp in renderedHoming.pts"
              :key="hp.code"
              class="pa-homing-node"
              @click.stop="inspectorTab = 'homing'; selectSystemPoint(hp)"
            >
              <circle :cx="hp.u" :cy="hp.v" r="10.5" fill="#f59e0b" stroke="#ffffff" stroke-width="2.5" />
              <text :x="hp.u" :y="hp.v" text-anchor="middle" dominant-baseline="central" class="pa-node-txt">
                {{ hp.code }}
              </text>
            </g>
            <!-- 待命原点 ORIGIN -->
            <g
              class="pa-origin-node"
              @click.stop="inspectorTab = 'homing'; selectSystemPoint(renderedHoming.origin)"
            >
              <circle
                :cx="renderedHoming.origin.u"
                :cy="renderedHoming.origin.v"
                r="16"
                fill="#059669"
                stroke="#ffffff"
                stroke-width="3.5"
              />
              <text
                :x="renderedHoming.origin.u"
                :y="renderedHoming.origin.v"
                text-anchor="middle"
                dominant-baseline="central"
                class="pa-origin-txt"
              >
                原
              </text>
            </g>
          </g>

          <!-- 主干道路口引导锚点 -->
          <g v-if="layers.corridorAnchors" class="pa-layer-corridors">
            <g
              v-for="c in renderedCorridors"
              :key="c.code"
              class="pa-corridor-node"
              @click.stop="inspectorTab = 'homing'; selectSystemPoint(c)"
            >
              <rect
                :x="c.u - 8"
                :y="c.v - 8"
                width="16"
                height="16"
                fill="#0284c7"
                stroke="#ffffff"
                stroke-width="2.2"
                :transform="`rotate(45 ${c.u} ${c.v})`"
              />
            </g>
          </g>

          <!-- 已配置巡检路线轨迹与航点 -->
          <g v-if="layers.patrolRoutes" class="pa-layer-routes">
            <g v-for="rr in renderedRoutes" :key="rr.route.id">
              <polyline
                :points="rr.polyline"
                fill="none"
                stroke="#ffffff"
                stroke-width="10"
                stroke-linecap="round"
                stroke-linejoin="round"
                opacity="0.78"
              />
              <polyline
                :points="rr.polyline"
                fill="none"
                :stroke="rr.color"
                stroke-width="6"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
              <g v-for="pt in rr.pts" :key="`${rr.route.id}-${pt.idx}`">
                <circle
                  :cx="pt.u"
                  :cy="pt.v"
                  :r="pt.idx === 0 || pt.idx === rr.pts.length - 1 ? 11.5 : 8.5"
                  :fill="pt.idx === 0 ? '#16a34a' : pt.idx === rr.pts.length - 1 ? '#dc2626' : rr.color"
                  stroke="#ffffff"
                  stroke-width="2.4"
                />
                <text :x="pt.u" :y="pt.v" text-anchor="middle" dominant-baseline="central" class="pa-node-txt">
                  {{ pt.idx + 1 }}
                </text>
              </g>
            </g>
          </g>

          <!-- 车辆实时位姿模型（2.0m × 3.0m = 40px × 60px，与车位宽度一致） -->
          <g
            v-if="liveRobotPose"
            :transform="`translate(${liveRobotPose.u} ${liveRobotPose.v}) rotate(${liveRobotPose.rotDeg})`"
            :opacity="liveRobotPose.online ? 1 : 0.65"
          >
            <circle cx="0" cy="0" r="34" fill="rgba(14, 165, 233, 0.18)" stroke="#0284c7" stroke-width="2.5" />
            <image :href="robotTopdownUrl" x="-20" y="-30" width="40" height="60" />
          </g>
        </svg>
      </div>

      <footer class="pa-map-legend">
        <span><i class="lg-dot slot" /> 车位框与车位号 (01~52)</span>
        <span><i class="lg-dot stop" /> 车道停靠点与车头朝向 (parking.xml)</span>
        <span><i class="lg-dot route" /> 巡检路线 (绿起 → 蓝途经 → 红终)</span>
        <span><i class="lg-dot home" /> 待命原点与返航线 (homing.xml)</span>
      </footer>
    </section>

    <!-- 右栏：点位坐标检视与快捷测试/编辑 -->
    <aside class="panel pa-inspector" data-testid="parking-point-inspector">
      <div class="pa-tabs" role="group" aria-label="点位类别切换">
        <button
          type="button"
          :class="{ active: inspectorTab === 'slots' }"
          @click="inspectorTab = 'slots'"
        >
          车位停靠点 (52)
        </button>
        <button
          type="button"
          :class="{ active: inspectorTab === 'routes' }"
          @click="inspectorTab = 'routes'"
        >
          巡检路线 ({{ routes.length }})
        </button>
        <button
          type="button"
          :class="{ active: inspectorTab === 'homing' }"
          @click="inspectorTab = 'homing'"
        >
          返航与路口 ({{ systemPointsList.length }})
        </button>
      </div>

      <!-- Tab 1: 52 个车位停靠点 -->
      <template v-if="inspectorTab === 'slots'">
        <div class="pa-selected-card" data-testid="parking-selected-slot-card">
          <div class="pa-sel-head">
            <div>
              <span class="pa-code-pill">车位 {{ selectedSlotEntry.code }}</span>
              <strong>{{ selectedSlotEntry.zoneLabel }}</strong>
            </div>
            <span class="pa-status-tag">已启用</span>
          </div>
          <dl class="pa-coord-grid">
            <div>
              <dt>车道停靠 X (parking.xml)</dt>
              <dd>{{ selectedSlotEntry.navX.toFixed(3) }} m</dd>
            </div>
            <div>
              <dt>车道停靠 Y (parking.xml)</dt>
              <dd>{{ selectedSlotEntry.navY.toFixed(3) }} m</dd>
            </div>
            <div>
              <dt>停靠车头朝向 Yaw</dt>
              <dd>{{ radToDeg(selectedSlotEntry.navYaw) }}° ({{ selectedSlotEntry.navYaw.toFixed(3) }} rad)</dd>
            </div>
            <div>
              <dt>车位几何中心</dt>
              <dd>{{ selectedSlotEntry.slot.center_x.toFixed(2) }}, {{ selectedSlotEntry.slot.center_y.toFixed(2) }} m</dd>
            </div>
          </dl>
          <div class="pa-sel-actions">
            <button
              type="button"
              class="primary-button compact"
              :disabled="!canNavigateTest || actionBusy"
              :title="navigateDisabledReason || `控制实车导航至 ${selectedSlotEntry.code} 号车位前方停靠点`"
              data-testid="parking-test-navigate-btn"
              @click="testNavigateToSlot(selectedSlotEntry)"
            >
              {{ actionBusy ? '下发中…' : `前往 ${selectedSlotEntry.code} 号车位测试` }}
            </button>
            <button
              v-if="auth.can('map.edit')"
              type="button"
              class="secondary-button compact"
              data-testid="parking-send-to-studio-btn"
              @click="openStudioWithSlot(selectedSlotEntry.code)"
            >
              带入路线编辑器 →
            </button>
          </div>
          <small v-if="navigateDisabledReason" class="pa-disabled-hint">{{ navigateDisabledReason }}</small>
        </div>

        <div class="pa-filter-box">
          <input
            v-model="slotQuery"
            type="search"
            class="pa-search-input"
            placeholder="搜索车位编号（如 01、28、49）…"
            data-testid="parking-slot-search"
          />
          <div class="pa-zone-pills">
            <button type="button" :class="{ active: zoneFilter === 'all' }" @click="zoneFilter = 'all'">
              全部(52)
            </button>
            <button type="button" :class="{ active: zoneFilter === 'bottom' }" @click="zoneFilter = 'bottom'">
              底排(01-27)
            </button>
            <button
              type="button"
              :class="{ active: zoneFilter === 'right_branch' }"
              @click="zoneFilter = 'right_branch'"
            >
              支路(28-43)
            </button>
            <button
              type="button"
              :class="{ active: zoneFilter === 'right_upper' }"
              @click="zoneFilter = 'right_upper'"
            >
              右上(44-46)
            </button>
            <button type="button" :class="{ active: zoneFilter === 'top' }" @click="zoneFilter = 'top'">
              顶排(47-52)
            </button>
          </div>
        </div>

        <div class="pa-point-list" data-testid="parking-slot-list">
          <button
            v-for="entry in filteredSlots"
            :key="entry.code"
            type="button"
            class="pa-point-row"
            :class="{ selected: entry.code === selectedSlotCode }"
            @click="selectSlot(entry)"
          >
            <span class="pa-row-code">{{ entry.code }}</span>
            <span class="pa-row-zone">{{ entry.zoneLabel.split(' ')[0] }}</span>
            <span class="pa-row-xyz mono">
              ({{ entry.navX.toFixed(2) }}, {{ entry.navY.toFixed(2) }}) · {{ radToDeg(entry.navYaw) }}°
            </span>
          </button>
        </div>
      </template>

      <!-- Tab 2: 巡检路线航点明细 -->
      <template v-else-if="inspectorTab === 'routes'">
        <div class="pa-route-inspector-list">
          <article
            v-for="r in routes"
            :key="r.id"
            class="pa-route-card"
            :class="{ active: selectedRouteFilterId === r.id }"
          >
            <div class="pa-rc-top">
              <div>
                <span class="pa-code-pill">路线 {{ r.route_no }}</span>
                <strong>{{ r.name }}</strong>
              </div>
              <span v-if="liveVehicleRouteNo === r.route_no" class="pa-status-tag">车端当前</span>
            </div>
            <p class="pa-rc-meta">
              {{ r.waypoint_count }} 个航点 · 里程 {{ r.total_length_m }} m · 来源 <code>{{ r.source_file }}</code>
            </p>
            <div class="pa-rc-wps">
              <span
                v-for="(wp, idx) in r.waypoints"
                :key="idx"
                class="pa-wp-chip"
                @click="selectedRouteFilterId = r.id; focusWorldPoint(wp.x, wp.y)"
              >
                #{{ idx + 1 }} {{ wp.name }} ({{ wp.x.toFixed(1) }}, {{ wp.y.toFixed(1) }})
              </span>
            </div>
            <div class="pa-rc-actions">
              <button
                type="button"
                class="secondary-button compact"
                @click="selectedRouteFilterId = selectedRouteFilterId === r.id ? 'ALL' : r.id"
              >
                {{ selectedRouteFilterId === r.id ? '显示全部路线' : '仅在地图高亮此路线' }}
              </button>
              <RouterLink
                v-if="auth.can('map.edit')"
                :to="{ path: '/maps/editor', query: { route_id: r.id } }"
                class="primary-button compact"
              >
                编辑该路线 →
              </RouterLink>
            </div>
          </article>
          <p v-if="!routes.length && !loadingRoutes" class="form-hint">暂无已授权的巡检路线。</p>
        </div>
      </template>

      <!-- Tab 3: 返航与待命/路口基准点 -->
      <template v-else>
        <p class="pa-tab-note">
          以下为车端实车导航配置文件（<code>origin.xml</code> / <code>homing.xml</code>）中的固定基准点，点击可在地图定位查看。
        </p>
        <div class="pa-point-list">
          <button
            v-for="pt in systemPointsList"
            :key="pt.code"
            type="button"
            class="pa-point-row"
            :class="{ selected: selectedSystemCode === pt.code }"
            @click="selectSystemPoint(pt)"
          >
            <span class="pa-row-code sys">{{ pt.code }}</span>
            <span class="pa-row-zone">{{ pt.name }}</span>
            <span class="pa-row-xyz mono">
              ({{ pt.x.toFixed(2) }}, {{ pt.y.toFixed(2) }}) · {{ radToDeg(pt.yaw) }}°
            </span>
          </button>
        </div>
      </template>
    </aside>
  </div>
</template>

<style scoped>
.pa-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.pa-kpi-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}

.pa-kpi-card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 14px;
  background: #ffffff;
  border: 1px solid #dbe4f0;
  border-radius: 10px;
}

.pa-kpi-label {
  font-size: 11.5px;
  font-weight: 600;
  color: #64748b;
}

.pa-kpi-card strong {
  font-size: 14px;
  color: #0f172a;
}

.pa-kpi-card small {
  font-size: 11.5px;
  color: #64748b;
}

.pa-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(340px, 1fr);
  gap: 12px;
  align-items: stretch;
  min-height: 640px;
}

.pa-map-panel {
  display: flex;
  flex-direction: column;
  padding: 10px 12px;
  min-height: 640px;
}

.pa-map-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid #e2e8f0;
}

.pa-layer-checks {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 12px;
  font-weight: 600;
  color: #334155;
}

.pa-layer-checks label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  cursor: pointer;
}

.pa-route-filter {
  height: 26px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 0 6px;
  font-size: 11.5px;
  background: #f8fafc;
}

.pa-view-btns {
  display: flex;
  align-items: center;
  gap: 5px;
}

.pa-tool-btn {
  height: 27px;
  padding: 0 9px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.pa-tool-btn.active {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
}

.pa-tool-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.pa-canvas-frame {
  flex: 1 1 auto;
  min-height: 540px;
  margin-top: 8px;
  border-radius: 8px;
  overflow: hidden;
  background: #eef2f7;
  border: 1px solid #dbe4f0;
  position: relative;
}

.pa-canvas-frame.unlocked {
  cursor: grab;
}

.pa-canvas-frame.unlocked:active {
  cursor: grabbing;
}

.pa-svg {
  width: 100%;
  height: 100%;
  display: block;
  user-select: none;
}

.pa-slot-group {
  cursor: pointer;
}

.pa-slot-poly {
  fill: rgba(37, 99, 235, 0.12);
  stroke: rgba(29, 78, 216, 0.72);
  stroke-width: 2.2;
  transition: fill 0.12s ease;
}

.pa-slot-group:hover .pa-slot-poly {
  fill: rgba(14, 165, 233, 0.26);
}

.pa-slot-group.selected .pa-slot-poly {
  fill: rgba(6, 182, 212, 0.36);
  stroke: #0284c7;
  stroke-width: 4.5;
}

.pa-slot-code {
  font-size: 32px;
  font-weight: 800;
  fill: #0f172a;
  stroke: rgba(255, 255, 255, 0.94);
  stroke-width: 6px;
  paint-order: stroke fill;
  pointer-events: none;
}

.pa-slot-group.selected .pa-slot-code {
  fill: #0369a1;
}

.pa-stop-pose {
  cursor: pointer;
}

.pa-stop-heading {
  stroke: #0284c7;
  stroke-width: 3.5;
  stroke-linecap: round;
}

.pa-stop-dot {
  fill: #0ea5e9;
  stroke: #ffffff;
  stroke-width: 2.4;
}

.pa-stop-pose.selected .pa-stop-dot {
  fill: #0284c7;
  stroke: #fef08a;
  stroke-width: 3.5;
}

.pa-node-txt {
  font-size: 12px;
  font-weight: 800;
  fill: #ffffff;
  pointer-events: none;
}

.pa-origin-txt {
  font-size: 15px;
  font-weight: 800;
  fill: #ffffff;
  pointer-events: none;
}

.pa-homing-node,
.pa-origin-node,
.pa-corridor-node {
  cursor: pointer;
}

.pa-map-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  padding-top: 8px;
  font-size: 11.5px;
  color: #475569;
}

.pa-map-legend span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.lg-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  display: inline-block;
}

.lg-dot.slot {
  background: rgba(37, 99, 235, 0.35);
  border: 1.5px solid #1d4ed8;
  border-radius: 2px;
}

.lg-dot.stop {
  background: #0ea5e9;
}

.lg-dot.route {
  background: #2563eb;
}

.lg-dot.home {
  background: #059669;
}

.pa-inspector {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  max-height: 700px;
  overflow: hidden;
}

.pa-tabs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  background: #f1f5f9;
  padding: 3px;
  border-radius: 8px;
}

.pa-tabs button {
  height: 30px;
  border: none;
  border-radius: 6px;
  background: transparent;
  font-size: 12px;
  font-weight: 700;
  color: #475569;
  cursor: pointer;
}

.pa-tabs button.active {
  background: #ffffff;
  color: #1d4ed8;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.pa-selected-card {
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pa-sel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.pa-sel-head > div {
  display: flex;
  align-items: center;
  gap: 8px;
}

.pa-code-pill {
  padding: 2px 8px;
  border-radius: 5px;
  background: #dbeafe;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 800;
}

.pa-status-tag {
  padding: 2px 8px;
  border-radius: 999px;
  background: #dcfce7;
  color: #166534;
  font-size: 11px;
  font-weight: 700;
}

.pa-coord-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px 10px;
  margin: 0;
}

.pa-coord-grid dt {
  font-size: 11px;
  color: #64748b;
}

.pa-coord-grid dd {
  margin: 1px 0 0;
  font-size: 12.5px;
  font-weight: 700;
  color: #0f172a;
  font-family: var(--yd-mono, monospace);
}

.pa-sel-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.pa-disabled-hint {
  font-size: 11px;
  color: #b45309;
}

.pa-filter-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.pa-search-input {
  height: 32px;
  border: 1px solid #cbd5e1;
  border-radius: 7px;
  padding: 0 10px;
  font-size: 12.5px;
}

.pa-zone-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.pa-zone-pills button {
  height: 24px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #475569;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.pa-zone-pills button.active {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.pa-point-list {
  flex: 1 1 auto;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-right: 2px;
}

.pa-point-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #ffffff;
  cursor: pointer;
  text-align: left;
  font-size: 12px;
}

.pa-point-row:hover {
  border-color: #93c5fd;
  background: #f8fafc;
}

.pa-point-row.selected {
  border-color: #2563eb;
  background: #eff6ff;
}

.pa-row-code {
  min-width: 34px;
  text-align: center;
  padding: 1px 6px;
  border-radius: 4px;
  background: #e2e8f0;
  color: #0f172a;
  font-weight: 800;
  font-size: 11.5px;
}

.pa-row-code.sys {
  background: #fef3c7;
  color: #92400e;
}

.pa-row-zone {
  flex: 1 1 auto;
  color: #334155;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pa-row-xyz {
  color: #475569;
  font-size: 11px;
  white-space: nowrap;
}

.pa-route-inspector-list {
  flex: 1 1 auto;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pa-route-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.pa-route-card.active {
  border-color: #2563eb;
  background: #eff6ff;
}

.pa-rc-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.pa-rc-top > div {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.pa-rc-meta {
  margin: 0;
  font-size: 11.5px;
  color: #64748b;
}

.pa-rc-wps {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.pa-wp-chip {
  padding: 2px 6px;
  border-radius: 4px;
  background: #ffffff;
  border: 1px solid #cbd5e1;
  font-size: 11px;
  color: #334155;
  cursor: pointer;
}

.pa-wp-chip:hover {
  border-color: #2563eb;
  color: #1d4ed8;
}

.pa-rc-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 2px;
}

.pa-tab-note {
  margin: 0;
  font-size: 11.5px;
  color: #64748b;
}

@media (max-width: 1180px) {
  .pa-kpi-strip {
    grid-template-columns: repeat(2, 1fr);
  }
  .pa-workspace {
    grid-template-columns: 1fr;
  }
}
</style>
