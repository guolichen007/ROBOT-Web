<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { errorMessage } from '@/lib/api'
import {
  createPatrolRoute,
  createPatrolSchedule,
  deletePatrolRoute,
  deletePatrolSchedule,
  dispatchPatrolRoute,
  fetchPatrolRoutes,
  fetchPatrolSchedules,
  grantPatrolRoutePermissions,
  updatePatrolRoute,
  updatePatrolSchedule,
  type AssignableUser,
  type RouteWaypoint,
  type VehiclePatrolRoute,
  type VehiclePatrolSchedule,
} from '@/lib/patrol-routes'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'

const emit = defineEmits<{
  dispatched: [payload: { task_code?: string; route_name: string }]
}>()

const auth = useAuthStore()
const monitor = useMonitorStore()
const canDispatch = computed(() => auth.can('robot.control.task'))
const liveVehicleRouteNo = computed<number | null>(() => {
  const rs = (monitor.robot?.robot_status as Record<string, unknown> | null | undefined) ?? {}
  const rno = Number(rs.patrol_route_no)
  return Number.isFinite(rno) && rno >= 1 ? rno : null
})

const loading = ref(false)
const loadError = ref('')
const notice = ref('')
const noticeTheme = ref<'ok' | 'error'>('ok')
const busy = ref(false)

const canManage = ref(false)
const routes = ref<VehiclePatrolRoute[]>([])
const assignableUsers = ref<AssignableUser[]>([])
const schedules = ref<VehiclePatrolSchedule[]>([])

// ==================== 路线编辑抽屉（仅管理员） ====================
const routeDrawerOpen = ref(false)
const editingRoute = ref<VehiclePatrolRoute | null>(null)
const routeForm = reactive({
  robot_vehicle_id: 'firebot-vehicle-02',
  name: '',
  description: '',
  enabled: true,
  closed: false,
  waypoints: [] as RouteWaypoint[],
  assigned_user_ids: [] as string[],
})

// ==================== 权限下发抽屉（仅管理员） ====================
const grantDrawerRoute = ref<VehiclePatrolRoute | null>(null)
const grantSelectedUserIds = ref<string[]>([])

// ==================== 巡检计划编辑抽屉（仅管理员） ====================
const scheduleDrawerOpen = ref(false)
const editingSchedule = ref<VehiclePatrolSchedule | null>(null)
const scheduleForm = reactive({
  robot_vehicle_id: 'firebot-vehicle-02',
  route_id: '',
  name: '',
  description: '',
  start_time: '09:00',
  end_time: '23:00',
  daily_count: 2,
  enabled: true,
})

function say(msg: string, theme: 'ok' | 'error' = 'ok'): void {
  notice.value = msg
  noticeTheme.value = theme
}

async function refreshAll(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [rRes, sRes] = await Promise.all([fetchPatrolRoutes(), fetchPatrolSchedules()])
    canManage.value = rRes.can_manage
    routes.value = rRes.routes
    assignableUsers.value = rRes.assignable_users
    schedules.value = sRes.schedules
  } catch (err) {
    loadError.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

function svgPreviewData(waypoints: RouteWaypoint[]): {
  polyline: string
  pts: Array<{ x: number; y: number; name: string }>
} {
  if (!waypoints.length) return { polyline: '', pts: [] }
  const xs = waypoints.map((w) => Number(w.x) || 0)
  const ys = waypoints.map((w) => Number(w.y) || 0)
  const minX = Math.min(...xs)
  const maxX = Math.max(...xs)
  const minY = Math.min(...ys)
  const maxY = Math.max(...ys)
  const spanX = Math.max(4, maxX - minX)
  const spanY = Math.max(4, maxY - minY)
  const w = 180
  const h = 88
  const pad = 14
  const scale = Math.min((w - pad * 2) / spanX, (h - pad * 2) / spanY)
  const offX = (w - spanX * scale) / 2
  const offY = (h - spanY * scale) / 2
  const pts = waypoints.map((wp) => ({
    x: offX + (Number(wp.x) - minX) * scale,
    y: h - (offY + (Number(wp.y) - minY) * scale),
    name: wp.name,
  }))
  return {
    polyline: pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' '),
    pts,
  }
}

function calcLengthM(waypoints: RouteWaypoint[], closed: boolean): number {
  if (waypoints.length < 2) return 0
  let sum = 0
  for (let i = 0; i < waypoints.length - 1; i += 1) {
    sum += Math.hypot(waypoints[i + 1].x - waypoints[i].x, waypoints[i + 1].y - waypoints[i].y)
  }
  if (closed && waypoints.length >= 3) {
    sum += Math.hypot(waypoints[0].x - waypoints[waypoints.length - 1].x, waypoints[0].y - waypoints[waypoints.length - 1].y)
  }
  return Math.round(sum * 10) / 10
}

function openCreateRoute(): void {
  editingRoute.value = null
  const seed = routes.value[0]?.waypoints.slice(0, 4) ?? [
    { name: '1', x: 18.58, y: 0.05, yaw: 0, dwell_s: 0 },
    { name: '2', x: 35.09, y: -0.78, yaw: 0, dwell_s: 0 },
  ]
  Object.assign(routeForm, {
    robot_vehicle_id: routes.value[0]?.robot_vehicle_id || 'firebot-vehicle-02',
    name: '',
    description: '',
    enabled: true,
    closed: false,
    waypoints: seed.map((w) => ({ ...w })),
    assigned_user_ids: [],
  })
  routeDrawerOpen.value = true
}

function openEditRoute(route: VehiclePatrolRoute): void {
  editingRoute.value = route
  Object.assign(routeForm, {
    robot_vehicle_id: route.robot_vehicle_id,
    name: route.name,
    description: route.description || '',
    enabled: route.enabled,
    closed: route.closed,
    waypoints: route.waypoints.map((w) => ({ ...w })),
    assigned_user_ids: [...(route.assigned_user_ids ?? [])],
  })
  routeDrawerOpen.value = true
}

function addWaypointRow(): void {
  const last = routeForm.waypoints[routeForm.waypoints.length - 1]
  const nextName = String(routeForm.waypoints.length + 1)
  routeForm.waypoints.push({
    name: nextName,
    x: last ? Math.round((last.x + 2) * 100) / 100 : 18.5,
    y: last ? last.y : 0,
    yaw: last ? last.yaw : 0,
    dwell_s: 0,
  })
}

function moveWaypoint(idx: number, delta: -1 | 1): void {
  const next = idx + delta
  if (next < 0 || next >= routeForm.waypoints.length) return
  const list = [...routeForm.waypoints]
  const [item] = list.splice(idx, 1)
  list.splice(next, 0, item)
  routeForm.waypoints = list
}

function removeWaypoint(idx: number): void {
  if (routeForm.waypoints.length <= 2) {
    say('巡检路径至少需要保留 2 个航点', 'error')
    return
  }
  routeForm.waypoints.splice(idx, 1)
}

async function saveRoute(): Promise<void> {
  if (busy.value) return
  if (!routeForm.name.trim()) {
    say('请填写巡检路径名称', 'error')
    return
  }
  if (routeForm.waypoints.length < 2) {
    say('巡检路径至少需要 2 个航点', 'error')
    return
  }
  busy.value = true
  try {
    const cleanWps = routeForm.waypoints.map((w, i) => ({
      name: String(w.name || i + 1).trim() || String(i + 1),
      x: Number(w.x) || 0,
      y: Number(w.y) || 0,
      yaw: Number(w.yaw) || 0,
      dwell_s: Math.max(0, Math.round(Number(w.dwell_s) || 0)),
    }))
    if (editingRoute.value) {
      await updatePatrolRoute(editingRoute.value.id, {
        name: routeForm.name.trim(),
        description: routeForm.description.trim(),
        enabled: routeForm.enabled,
        closed: routeForm.closed,
        waypoints: cleanWps,
        assigned_user_ids: routeForm.assigned_user_ids,
      })
      say(`已保存路径「${routeForm.name.trim()}」（含 ${cleanWps.length} 个航点）`)
    } else {
      await createPatrolRoute({
        robot_vehicle_id: routeForm.robot_vehicle_id,
        name: routeForm.name.trim(),
        description: routeForm.description.trim(),
        enabled: routeForm.enabled,
        closed: routeForm.closed,
        waypoints: cleanWps,
        assigned_user_ids: routeForm.assigned_user_ids,
      })
      say(`已新建巡检路径「${routeForm.name.trim()}」`)
    }
    routeDrawerOpen.value = false
    await refreshAll()
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    busy.value = false
  }
}

function openGrantDrawer(route: VehiclePatrolRoute): void {
  grantDrawerRoute.value = route
  grantSelectedUserIds.value = [...(route.assigned_user_ids ?? [])]
}

function toggleGrantUser(userId: string): void {
  if (grantSelectedUserIds.value.includes(userId)) {
    grantSelectedUserIds.value = grantSelectedUserIds.value.filter((id) => id !== userId)
  } else {
    grantSelectedUserIds.value = [...grantSelectedUserIds.value, userId]
  }
}

async function saveRouteGrants(): Promise<void> {
  if (!grantDrawerRoute.value || busy.value) return
  busy.value = true
  try {
    await grantPatrolRoutePermissions(grantDrawerRoute.value.id, grantSelectedUserIds.value)
    say(`已更新「${grantDrawerRoute.value.name}」用户使用权限（共授权 ${grantSelectedUserIds.value.length} 人）`)
    grantDrawerRoute.value = null
    await refreshAll()
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    busy.value = false
  }
}

async function removeRoute(route: VehiclePatrolRoute): Promise<void> {
  if (route.preset || busy.value) return
  if (!window.confirm(`确认删除自定义巡检路径「${route.name}」？`)) return
  busy.value = true
  try {
    await deletePatrolRoute(route.id)
    say(`已删除巡检路径「${route.name}」`)
    await refreshAll()
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    busy.value = false
  }
}

function openCreateSchedule(): void {
  editingSchedule.value = null
  Object.assign(scheduleForm, {
    robot_vehicle_id: routes.value[0]?.robot_vehicle_id || 'firebot-vehicle-02',
    route_id: routes.value[0]?.id || '',
    name: '',
    description: '',
    start_time: '09:00',
    end_time: '23:00',
    daily_count: 2,
    enabled: true,
  })
  scheduleDrawerOpen.value = true
}

function openEditSchedule(sch: VehiclePatrolSchedule): void {
  editingSchedule.value = sch
  Object.assign(scheduleForm, {
    robot_vehicle_id: sch.robot_vehicle_id,
    route_id: sch.route_id,
    name: sch.name,
    description: sch.description || '',
    start_time: sch.start_time,
    end_time: sch.end_time,
    daily_count: sch.daily_count,
    enabled: sch.enabled,
  })
  scheduleDrawerOpen.value = true
}

async function saveSchedule(): Promise<void> {
  if (busy.value) return
  if (!scheduleForm.name.trim() || !scheduleForm.route_id) {
    say('请填写计划名称并选择巡检路线', 'error')
    return
  }
  busy.value = true
  try {
    const payload = {
      route_id: scheduleForm.route_id,
      name: scheduleForm.name.trim(),
      description: scheduleForm.description.trim(),
      start_time: scheduleForm.start_time,
      end_time: scheduleForm.end_time,
      daily_count: Math.max(1, Math.min(24, Number(scheduleForm.daily_count) || 1)),
      weekdays: ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'],
      enabled: scheduleForm.enabled,
    }
    if (editingSchedule.value) {
      await updatePatrolSchedule(editingSchedule.value.id, payload)
      say(`已更新巡检计划「${payload.name}」`)
    } else {
      await createPatrolSchedule({
        robot_vehicle_id: scheduleForm.robot_vehicle_id,
        ...payload,
      })
      say(`已创建巡检计划「${payload.name}」`)
    }
    scheduleDrawerOpen.value = false
    await refreshAll()
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    busy.value = false
  }
}

async function toggleScheduleEnabled(sch: VehiclePatrolSchedule): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    await updatePatrolSchedule(sch.id, {
      route_id: sch.route_id,
      name: sch.name,
      description: sch.description || '',
      start_time: sch.start_time,
      end_time: sch.end_time,
      daily_count: sch.daily_count,
      weekdays: sch.weekdays?.length ? sch.weekdays : ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'],
      enabled: !sch.enabled,
    })
    say(`已${sch.enabled ? '停用' : '启用'}巡检计划「${sch.name}」`)
    await refreshAll()
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    busy.value = false
  }
}

async function removeSchedule(sch: VehiclePatrolSchedule): Promise<void> {
  if (busy.value) return
  if (!window.confirm(`确认删除巡检计划「${sch.name}」？`)) return
  busy.value = true
  try {
    await deletePatrolSchedule(sch.id)
    say(`已删除巡检计划「${sch.name}」`)
    await refreshAll()
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    busy.value = false
  }
}

async function runRouteNow(routeId: string, routeName: string, scheduleId?: string): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    const res = await dispatchPatrolRoute(routeId, {
      schedule_id: scheduleId ?? null,
      source: scheduleId ? 'PATROL_PLAN_EXEC' : 'PATROL_ROUTE_EXEC',
    })
    say(`已下发「${routeName}」巡检任务（任务号 ${res.task?.task_code || res.command_id}），可在「任务调度」查看进度`)
    emit('dispatched', { task_code: res.task?.task_code, route_name: routeName })
    await refreshAll()
  } catch (err) {
    say(errorMessage(err), 'error')
  } finally {
    busy.value = false
  }
}

const fmtTime = (val?: string | null): string =>
  val ? new Date(val).toLocaleString('zh-CN', { hour12: false }) : '尚未触发'

onMounted(() => {
  void refreshAll()
})
</script>

<template>
  <section class="panel vpr-section" data-testid="vehicle-patrol-routes-panel">
    <div class="vpr-header">
      <div>
        <span class="vpr-eyebrow">车端同步 · R002 实车巡检路线与计划</span>
        <h2>巡检路径管理与权限下发</h2>
        <p class="vpr-sub">
          已同步车端局域网两条真实巡检路径（<code>waypoints.xml</code> / <code>waypoints2.xml</code>）。管理员可调整路径并向指定操作员下发使用权限；操作员仅可从已授权路径中选择执行。
        </p>
      </div>
      <div class="vpr-header-actions">
        <button class="secondary-button compact" type="button" :disabled="loading" @click="refreshAll">
          刷新
        </button>
        <RouterLink
          v-if="auth.can('map.edit')"
          to="/maps/editor"
          class="secondary-button compact"
          data-testid="vpr-open-visual-studio"
        >
          地图可视化编辑路线 →
        </RouterLink>
        <button
          v-if="canManage"
          class="primary-button compact"
          type="button"
          data-testid="vpr-create-route-btn"
          @click="openCreateRoute"
        >
          表单新增路径
        </button>
      </div>
    </div>

    <p v-if="notice" class="inline-notice" :data-theme="noticeTheme" role="status">{{ notice }}</p>
    <p v-if="loadError" class="inline-notice" data-theme="error">{{ loadError }}</p>

    <!-- 路线卡片网格 -->
    <div v-if="routes.length" class="vpr-route-grid" data-testid="vpr-route-grid">
      <article
        v-for="route in routes"
        :key="route.id"
        class="vpr-route-card"
        :class="{ disabled: !route.enabled }"
        :data-testid="`vpr-route-card-${route.route_no}`"
      >
        <div class="vpr-route-top">
          <div class="vpr-route-title-row">
            <span class="vpr-no-badge">路线 {{ route.route_no }}</span>
            <h3>{{ route.name }}</h3>
          </div>
          <div class="vpr-route-badges">
            <span v-if="liveVehicleRouteNo === route.route_no" class="vpr-tag ok" data-testid="vpr-live-active-badge">
              车端当前路线
            </span>
            <span v-if="route.preset" class="vpr-tag preset">车端预置</span>
            <span class="vpr-tag" :class="route.enabled ? 'ok' : 'muted'">
              {{ route.enabled ? '已启用' : '已停用' }}
            </span>
          </div>
        </div>

        <p class="vpr-route-desc">{{ route.description || '—' }}</p>

        <!-- 实时 SVG 轨迹缩略预览 -->
        <div class="vpr-svg-box">
          <svg viewBox="0 0 180 88" class="vpr-mini-svg" aria-label="巡检路线预览">
            <polyline
              :points="svgPreviewData(route.waypoints).polyline"
              fill="none"
              stroke="#2563eb"
              stroke-width="2.2"
              stroke-linejoin="round"
              stroke-linecap="round"
            />
            <g v-for="(pt, idx) in svgPreviewData(route.waypoints).pts" :key="idx">
              <circle
                :cx="pt.x"
                :cy="pt.y"
                :r="idx === 0 || idx === route.waypoints.length - 1 ? 4.2 : 2.8"
                :fill="idx === 0 ? '#16a34a' : idx === route.waypoints.length - 1 ? '#dc2626' : '#1d4ed8'"
                stroke="#ffffff"
                stroke-width="1"
              />
            </g>
          </svg>
          <div class="vpr-svg-meta">
            <span><b>{{ route.waypoint_count }}</b> 个航点</span>
            <span>里程约 <b>{{ route.total_length_m }} m</b></span>
            <span>车辆 <code>{{ route.robot_vehicle_id }}</code></span>
            <span>来源 <code>{{ route.source_file }}</code></span>
          </div>
        </div>

        <!-- 管理员可见：已下发授权的操作员列表 -->
        <div v-if="canManage" class="vpr-grants-row">
          <span class="vpr-grants-label">已授权操作员：</span>
          <span
            v-for="u in route.assigned_users || []"
            :key="u.id"
            class="vpr-user-chip"
          >
            {{ u.display_name }} ({{ u.username }})
          </span>
          <span v-if="!(route.assigned_users || []).length" class="vpr-grants-empty">
            暂未授权操作员（仅管理员可见）
          </span>
        </div>

        <div class="vpr-route-actions">
          <button
            v-if="canDispatch && route.enabled"
            type="button"
            class="primary-button compact"
            :disabled="busy"
            :data-testid="`vpr-dispatch-route-${route.route_no}`"
            @click="runRouteNow(route.id, route.name)"
          >
            立即按此路线巡检
          </button>
          <RouterLink
            v-if="auth.can('map.edit')"
            :to="{ path: '/maps/editor', query: { route_id: route.id } }"
            class="secondary-button compact"
            :data-testid="`vpr-visual-edit-${route.route_no}`"
          >
            地图可视化调整
          </RouterLink>
          <button
            v-if="canManage"
            type="button"
            class="secondary-button compact"
            :data-testid="`vpr-edit-route-${route.route_no}`"
            @click="openEditRoute(route)"
          >
            坐标表微调
          </button>
          <button
            v-if="canManage"
            type="button"
            class="secondary-button compact"
            :data-testid="`vpr-grant-route-${route.route_no}`"
            @click="openGrantDrawer(route)"
          >
            下发权限 ({{ (route.assigned_user_ids || []).length }})
          </button>
          <button
            v-if="canManage && !route.preset"
            type="button"
            class="vpr-danger-btn"
            @click="removeRoute(route)"
          >
            删除
          </button>
        </div>
      </article>
    </div>
    <p v-else-if="!loading" class="form-hint">当前账号暂无已授权的巡检路径，请联系管理员下发路径权限。</p>

    <!-- 车端巡检计划列表 -->
    <div class="vpr-schedules-wrap" data-testid="vpr-schedules-section">
      <div class="vpr-subhead">
        <div>
          <h3>巡检计划（绑定实车路线）</h3>
          <p class="vpr-sub">展示当前已配置的实车定时巡检计划，点击「立即执行」可直接下发并在任务调度记录中追溯。</p>
        </div>
        <button
          v-if="canManage"
          class="secondary-button compact"
          type="button"
          data-testid="vpr-create-schedule-btn"
          @click="openCreateSchedule"
        >
          新增巡检计划
        </button>
      </div>

      <div class="vpr-table-scroll">
        <table class="vpr-table">
          <thead>
            <tr>
              <th>计划编号 / 名称</th>
              <th>执行车辆</th>
              <th>绑定巡检路径</th>
              <th>每日时段与频次</th>
              <th>状态</th>
              <th>最近触发</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="sch in schedules" :key="sch.id" :data-testid="`vpr-schedule-row-${sch.code}`">
              <td>
                <strong>{{ sch.name }}</strong>
                <div class="vpr-cell-sub">{{ sch.code }} · {{ sch.description || '—' }}</div>
              </td>
              <td><code>{{ sch.robot_vehicle_id }}</code></td>
              <td>
                <span class="vpr-route-pill">路线 {{ sch.route_no }}</span>
                {{ sch.route_name }}
                <div class="vpr-cell-sub">{{ sch.waypoint_count }} 航点 · 约 {{ sch.total_length_m }} m</div>
              </td>
              <td class="mono">
                {{ sch.start_time }} ~ {{ sch.end_time }}
                <div class="vpr-cell-sub">每天 {{ sch.daily_count }} 次</div>
              </td>
              <td>
                <span class="vpr-tag" :class="sch.enabled ? 'ok' : 'muted'">
                  {{ sch.enabled ? '运行中' : '已停用' }}
                </span>
              </td>
              <td class="mono">
                {{ fmtTime(sch.last_run_at) }}
                <div v-if="sch.last_task_code" class="vpr-cell-sub">任务 {{ sch.last_task_code }}</div>
              </td>
              <td>
                <div class="table-actions">
                  <button
                    v-if="canDispatch && sch.enabled && sch.route_enabled !== false"
                    type="button"
                    :disabled="busy"
                    @click="runRouteNow(sch.route_id, sch.route_name || sch.name, sch.id)"
                  >
                    立即执行
                  </button>
                  <button v-if="canManage" type="button" @click="openEditSchedule(sch)">编辑</button>
                  <button v-if="canManage" type="button" @click="toggleScheduleEnabled(sch)">
                    {{ sch.enabled ? '停用' : '启用' }}
                  </button>
                  <button v-if="canManage" type="button" @click="removeSchedule(sch)">删除</button>
                </div>
              </td>
            </tr>
            <tr v-if="!schedules.length">
              <td colspan="7" class="vpr-empty">暂无巡检计划</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 抽屉 1：管理员调整 / 新增巡检路径 -->
    <div v-if="routeDrawerOpen" class="drawer-shade" @click.self="routeDrawerOpen = false">
      <div class="drawer-card vpr-drawer-wide" data-testid="vpr-route-drawer">
        <button type="button" class="modal-close" aria-label="关闭" @click="routeDrawerOpen = false">×</button>
        <span class="eyebrow">{{ editingRoute ? editingRoute.code : '新增车端巡检路径' }}</span>
        <h2>{{ editingRoute ? `调整巡检路径（路线 ${editingRoute.route_no}）` : '新增巡检路径' }}</h2>

        <form class="form-stack" @submit.prevent="saveRoute">
          <div class="vpr-form-row">
            <label>
              路径名称
              <input v-model="routeForm.name" required maxlength="128" placeholder="例如：巡检路线 1（全园区完整巡检）" />
            </label>
            <label>
              执行车辆
              <input v-model="routeForm.robot_vehicle_id" :disabled="Boolean(editingRoute)" required />
            </label>
          </div>
          <label>
            覆盖说明
            <input v-model="routeForm.description" maxlength="500" placeholder="说明路径经过的车位与通道区域" />
          </label>
          <div class="vpr-form-checks">
            <label><input v-model="routeForm.enabled" type="checkbox" /> 启用该路径</label>
            <label><input v-model="routeForm.closed" type="checkbox" /> 首尾闭合循环</label>
            <span class="vpr-len-hint">
              共 <b>{{ routeForm.waypoints.length }}</b> 个航点 · 预计里程 <b>{{ calcLengthM(routeForm.waypoints, routeForm.closed) }} m</b>
            </span>
          </div>

          <!-- 实时轨迹预览 -->
          <div class="vpr-svg-box compact">
            <svg viewBox="0 0 180 88" class="vpr-mini-svg">
              <polyline
                :points="svgPreviewData(routeForm.waypoints).polyline"
                fill="none"
                stroke="#2563eb"
                stroke-width="2.2"
              />
              <circle
                v-for="(pt, idx) in svgPreviewData(routeForm.waypoints).pts"
                :key="idx"
                :cx="pt.x"
                :cy="pt.y"
                r="3"
                :fill="idx === 0 ? '#16a34a' : idx === routeForm.waypoints.length - 1 ? '#dc2626' : '#1d4ed8'"
              />
            </svg>
            <div class="vpr-svg-meta">
              <span>绿色起点 → 蓝色途经点 → 红色终点</span>
              <span>保存后自动记录审计日志，下发巡检时同步给 R002 车端执行</span>
            </div>
          </div>

          <!-- 航点编辑表 -->
          <div class="vpr-wp-head">
            <strong>航点序列（坐标系：map / 米）</strong>
            <button type="button" class="secondary-button compact" @click="addWaypointRow">+ 添加航点</button>
          </div>
          <div class="vpr-wp-table-wrap">
            <table class="vpr-wp-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>名称</th>
                  <th>X (m)</th>
                  <th>Y (m)</th>
                  <th>航向 (rad)</th>
                  <th>停留 (s)</th>
                  <th>调整</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(wp, idx) in routeForm.waypoints" :key="idx">
                  <td>{{ idx + 1 }}</td>
                  <td><input v-model="wp.name" class="wp-in sm" /></td>
                  <td><input v-model.number="wp.x" type="number" step="0.01" class="wp-in" /></td>
                  <td><input v-model.number="wp.y" type="number" step="0.01" class="wp-in" /></td>
                  <td><input v-model.number="wp.yaw" type="number" step="0.01" class="wp-in" /></td>
                  <td><input v-model.number="wp.dwell_s" type="number" min="0" max="600" class="wp-in sm" /></td>
                  <td>
                    <div class="wp-ops">
                      <button type="button" :disabled="idx === 0" @click="moveWaypoint(idx, -1)">↑</button>
                      <button type="button" :disabled="idx === routeForm.waypoints.length - 1" @click="moveWaypoint(idx, 1)">↓</button>
                      <button type="button" @click="removeWaypoint(idx)">删</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="form-actions">
            <button type="submit" class="primary-button" :disabled="busy">保存路径</button>
            <button type="button" class="secondary-button" @click="routeDrawerOpen = false">取消</button>
          </div>
        </form>
      </div>
    </div>

    <!-- 抽屉 2：管理员向操作员下发路径权限 -->
    <div v-if="grantDrawerRoute" class="drawer-shade" @click.self="grantDrawerRoute = null">
      <div class="drawer-card" data-testid="vpr-grant-drawer">
        <button type="button" class="modal-close" aria-label="关闭" @click="grantDrawerRoute = null">×</button>
        <span class="eyebrow">路径使用权限下发</span>
        <h2>{{ grantDrawerRoute.name }}</h2>
        <p class="vpr-sub">
          勾选允许选择并执行该巡检路径的用户账号。未勾选的操作员在首页将无法看到或执行该路径，且无法增删改路径。
        </p>

        <div class="vpr-grant-list">
          <label v-for="u in assignableUsers" :key="u.id" class="vpr-grant-item">
            <input
              type="checkbox"
              :checked="grantSelectedUserIds.includes(u.id)"
              @change="toggleGrantUser(u.id)"
            />
            <div>
              <strong>{{ u.display_name }}</strong>
              <span class="vpr-cell-sub">{{ u.username }}{{ u.email ? ` · ${u.email}` : '' }}</span>
            </div>
          </label>
        </div>

        <div class="form-actions">
          <button type="button" class="primary-button" :disabled="busy" data-testid="vpr-grant-save-btn" @click="saveRouteGrants">
            保存并下发权限
          </button>
          <button type="button" class="secondary-button" @click="grantDrawerRoute = null">取消</button>
        </div>
      </div>
    </div>

    <!-- 抽屉 3：管理员新增 / 编辑巡检计划 -->
    <div v-if="scheduleDrawerOpen" class="drawer-shade" @click.self="scheduleDrawerOpen = false">
      <div class="drawer-card" data-testid="vpr-schedule-drawer">
        <button type="button" class="modal-close" aria-label="关闭" @click="scheduleDrawerOpen = false">×</button>
        <span class="eyebrow">{{ editingSchedule ? editingSchedule.code : '新增巡检计划' }}</span>
        <h2>{{ editingSchedule ? '编辑巡检计划' : '新增巡检计划' }}</h2>
        <form class="form-stack" @submit.prevent="saveSchedule">
          <label>
            计划名称
            <input v-model="scheduleForm.name" required maxlength="128" placeholder="例如：夜间全园区定时巡检" />
          </label>
          <label>
            绑定巡检路径
            <select v-model="scheduleForm.route_id" required>
              <option value="">请选择巡检路径</option>
              <option v-for="r in routes" :key="r.id" :value="r.id">
                路线 {{ r.route_no }} · {{ r.name }}（{{ r.waypoint_count }} 航点）
              </option>
            </select>
          </label>
          <div class="vpr-form-row">
            <label>开始时间<input v-model="scheduleForm.start_time" type="time" required /></label>
            <label>结束时间<input v-model="scheduleForm.end_time" type="time" required /></label>
            <label>每日次数<input v-model.number="scheduleForm.daily_count" type="number" min="1" max="24" required /></label>
          </div>
          <label>
            计划说明
            <input v-model="scheduleForm.description" maxlength="500" placeholder="说明巡检目标或频次安排" />
          </label>
          <label class="vpr-inline-check">
            <input v-model="scheduleForm.enabled" type="checkbox" /> 启用该巡检计划
          </label>
          <div class="form-actions">
            <button type="submit" class="primary-button" :disabled="busy">保存计划</button>
            <button type="button" class="secondary-button" @click="scheduleDrawerOpen = false">取消</button>
          </div>
        </form>
      </div>
    </div>
  </section>
</template>

<style scoped>
.vpr-section {
  margin-bottom: 18px;
  padding: 18px 20px;
}
.vpr-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}
.vpr-eyebrow {
  display: inline-block;
  font-size: 11px;
  font-weight: 700;
  color: #1d4ed8;
  letter-spacing: 0.04em;
  margin-bottom: 2px;
}
.vpr-header h2 {
  margin: 0 0 4px;
  font-size: 18px;
}
.vpr-sub {
  margin: 0;
  font-size: 12.5px;
  color: #64748b;
}
.vpr-header-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}
.vpr-route-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
  gap: 14px;
  margin-bottom: 18px;
}
.vpr-route-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 14px 16px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.vpr-route-card.disabled {
  opacity: 0.72;
  background: #f8fafc;
}
.vpr-route-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.vpr-route-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.vpr-route-title-row h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 700;
  color: #0f172a;
}
.vpr-no-badge,
.vpr-route-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: 5px;
  font-size: 11px;
  font-weight: 700;
  color: #1d4ed8;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  white-space: nowrap;
}
.vpr-route-badges {
  display: inline-flex;
  gap: 5px;
  flex-shrink: 0;
}
.vpr-tag {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}
.vpr-tag.preset {
  color: #0369a1;
  background: #e0f2fe;
}
.vpr-tag.ok {
  color: #15803d;
  background: #dcfce7;
}
.vpr-tag.muted {
  color: #475569;
  background: #e2e8f0;
}
.vpr-route-desc {
  margin: 0;
  font-size: 12px;
  color: #475569;
  line-height: 1.45;
}
.vpr-svg-box {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 8px 12px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}
.vpr-svg-box.compact {
  margin: 4px 0;
}
.vpr-mini-svg {
  width: 180px;
  height: 88px;
  flex-shrink: 0;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.vpr-svg-meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #334155;
}
.vpr-grants-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
}
.vpr-grants-label {
  color: #64748b;
  font-weight: 600;
}
.vpr-user-chip {
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  color: #1e293b;
  font-size: 11.5px;
}
.vpr-grants-empty {
  color: #b45309;
  font-size: 11.5px;
}
.vpr-route-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: auto;
}
.vpr-danger-btn {
  border: 1px solid #fecaca;
  background: #fef2f2;
  color: #dc2626;
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 12px;
  cursor: pointer;
}
.vpr-schedules-wrap {
  border-top: 1px solid #e2e8f0;
  padding-top: 16px;
}
.vpr-subhead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.vpr-subhead h3 {
  margin: 0 0 2px;
  font-size: 15px;
}
.vpr-table-scroll {
  overflow-x: auto;
}
.vpr-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.vpr-table th,
.vpr-table td {
  padding: 9px 10px;
  border-bottom: 1px solid #e2e8f0;
  text-align: left;
  vertical-align: middle;
}
.vpr-table th {
  font-size: 11.5px;
  color: #64748b;
  background: #f8fafc;
}
.vpr-cell-sub {
  font-size: 11.5px;
  color: #64748b;
  margin-top: 2px;
}
.vpr-empty {
  text-align: center;
  color: #94a3b8;
  padding: 18px !important;
}
.vpr-drawer-wide {
  max-width: 680px;
  width: 92vw;
}
.vpr-form-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 10px;
}
.vpr-form-checks {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  font-size: 12.5px;
}
.vpr-len-hint {
  margin-left: auto;
  color: #1d4ed8;
}
.vpr-wp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 4px;
}
.vpr-wp-table-wrap {
  max-height: 250px;
  overflow-y: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.vpr-wp-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.vpr-wp-table th,
.vpr-wp-table td {
  padding: 5px 6px;
  border-bottom: 1px solid #f1f5f9;
}
.vpr-wp-table th {
  background: #f8fafc;
  position: sticky;
  top: 0;
}
.wp-in {
  width: 78px;
  padding: 3px 5px;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  font-size: 12px;
}
.wp-in.sm {
  width: 54px;
}
.wp-ops {
  display: inline-flex;
  gap: 3px;
}
.wp-ops button {
  padding: 2px 6px;
  font-size: 11px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 4px;
  cursor: pointer;
}
.vpr-grant-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 12px 0 18px;
  max-height: 360px;
  overflow-y: auto;
}
.vpr-grant-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  cursor: pointer;
}
.vpr-grant-item:hover {
  background: #f8fafc;
}
.vpr-grant-item div {
  display: flex;
  flex-direction: column;
}
.vpr-inline-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
</style>
