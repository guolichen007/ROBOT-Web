<script setup lang="ts">
import { formatSmoke, smokeLabel } from '@/lib/measurements'
import { computed, onUnmounted, ref, watch, type Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Dropdown as TDropdown } from 'tdesign-vue-next'
import {
  AlarmIcon,
  BatteryIcon,
  ChevronDownIcon,
  DashboardIcon,
  HistoryIcon,
  LinkIcon,
  LocationIcon,
  NotificationIcon,
  RobotIcon,
  SettingIcon,
  TaskIcon,
  VehicleIcon,
} from 'tdesign-icons-vue-next'
import AlarmCenter from '@/components/AlarmCenter.vue'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'
import { useSystemClock } from '@/composables/useSystemClock'
import { localizationLabel, taskTypeLabel } from '@/lib/ui-labels'
import {
  batterySeverity,
  channelSeverity,
  effectiveChannelSupportState,
  freshnessSeverity,
  linkSeverity,
  localizationSeverity,
  robotSeverity,
  taskSeverity,
  telemetryValueLabel,
} from '@/lib/telemetry-health'
import { selectTelemetryGroup } from '@/lib/telemetry-view'
import brandLogo from '@/assets/yd/brand/youdao_brand_logo.png'
import techWave from '@/assets/yd/decorative/tech_wave.svg'

interface NavItem {
  label: string
  path?: string
  icon: Component
  pagePermission?: string
  permission?: string
  children?: Array<{ label: string; path: string; pagePermission: string; permission: string }>
}

const auth = useAuthStore()
const monitor = useMonitorStore()
const route = useRoute()
const router = useRouter()
const { now } = useSystemClock()

const nav: NavItem[] = [
  {
    label: '总览监控',
    path: '/monitor',
    icon: DashboardIcon,
    pagePermission: 'page.monitor',
    permission: 'robot.read',
  },
  {
    label: '任务管理',
    icon: TaskIcon,
    children: [
      { label: '任务调度', path: '/tasks', pagePermission: 'page.tasks', permission: 'robot.read' },
      { label: '巡检计划', path: '/patrol', pagePermission: 'page.patrol', permission: 'map.read' },
    ],
  },
  {
    label: '数据分析',
    path: '/history',
    icon: HistoryIcon,
    pagePermission: 'page.history',
    permission: 'robot.read',
  },
  {
    label: '设备管理',
    icon: VehicleIcon,
    children: [
      { label: '车队与设备', path: '/robots', pagePermission: 'page.robots', permission: 'robot.read' },
      { label: '地图版本', path: '/maps', pagePermission: 'page.maps', permission: 'map.read' },
      { label: '地图与点位', path: '/parking', pagePermission: 'page.parking', permission: 'map.read' },
      { label: '场景编辑器', path: '/maps/editor', pagePermission: 'page.scene_editor', permission: 'map.edit' },
    ],
  },
  {
    label: '告警中心',
    path: '/alarms',
    icon: AlarmIcon,
    pagePermission: 'page.alarms',
    permission: 'alarm.read',
  },
  {
    label: '操作日志',
    path: '/audit',
    icon: NotificationIcon,
    pagePermission: 'page.audit',
    permission: 'audit.read',
  },
  {
    label: '系统设置',
    icon: SettingIcon,
    children: [
      { label: '人员与权限', path: '/users', pagePermission: 'page.users', permission: 'user.manage' },
      { label: '系统状态', path: '/settings', pagePermission: 'page.settings', permission: 'settings.manage' },
    ],
  },
]

const visibleNav = computed<NavItem[]>(() => {
  const result: NavItem[] = []
  for (const item of nav) {
    if (item.children) {
      const children = item.children.filter((child) => auth.canPage(child.pagePermission, child.permission))
      if (!children.length) continue
      result.push({ ...item, children })
      continue
    }
    const visible = item.pagePermission
      ? auth.canPage(item.pagePermission, item.permission)
      : auth.can(item.permission)
    if (!visible) continue
    result.push({ ...item })
  }
  return result
})

/** 客户场地操作员单页一站式模式：当账号仅被授予综合监控工作台时，隐藏后台多页菜单，释放全部空间给操作与监控 */
const isSinglePageOperator = computed(
  () =>
    visibleNav.value.length === 1 &&
    visibleNav.value[0]?.path === '/monitor' &&
    !visibleNav.value[0]?.children,
)

const isLogin = computed(() => ['/login', '/change-password'].includes(route.path))
const isMonitor = computed(() => route.path === '/monitor')
const robot = computed(() => monitor.robot)
const activeTask = computed(() => monitor.activeTask)
const openGroup = ref<string>('')

const groupActive = (item: NavItem): boolean =>
  Boolean(item.children?.some((child) => child.path === route.path))

function toggleGroup(item: NavItem): void {
  openGroup.value = openGroup.value === item.label ? '' : item.label
}

const clock = computed(() =>
  new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', hour12: false }).format(
    now.value,
  ),
)
const staleThreshold = computed(() => robot.value?.integration?.stale_seconds ?? null)
const offlineThreshold = computed(() => robot.value?.integration?.offline_seconds ?? null)
const nowMs = computed(() => now.value?.getTime() ?? Date.now())

// 字段级 effective state：随 now 每秒重派生，与 server channel_freshness.py 一致
function effectiveChannelState(channelName: string): string | undefined {
  return effectiveChannelSupportState(
    robot.value?.data_channels?.[channelName],
    staleThreshold.value,
    offlineThreshold.value,
    nowMs.value,
  )
}

// R002-R11 A1：顶栏 battery/smoke 一律消费唯一 selector（Ingress 权威视图）；
// 视图存在时绝不回退 raw（压制时显示 --），仅无视图时保留 channel 状态语义标签。
const telemetryGroup = computed(() =>
  selectTelemetryGroup(
    {
      batteryView: robot.value?.battery_view,
      smokeView: robot.value?.smoke_view,
      batteryChannel: robot.value?.data_channels?.battery,
      smokeChannel: robot.value?.data_channels?.smoke,
      rawBattery: robot.value?.battery ?? null,
      rawSmoke: robot.value?.smoke,
    },
    nowMs.value,
  ),
)
const batterySelection = computed(() => telemetryGroup.value.battery)
const smokeSelection = computed(() => telemetryGroup.value.smoke)

const batteryLevel = computed(() => {
  const sel = batterySelection.value
  if (sel.freshness !== 'FRESH' || sel.value == null) return 0
  return Math.max(0, Math.min(100, sel.value))
})
// CONNECTED 才显示实时电量条；STALE / ERROR / NOT_CONNECTED / UNSUPPORTED 弱化（清空条）
const batteryBars = computed(() => {
  const level = batteryLevel.value
  return Array.from({ length: 4 }, (_, index) => index + 1 <= Math.ceil(level / 25))
})

const freshnessAge = computed(() => {
  if (!robot.value?.server_received_at) return null
  return Math.max(0, (nowMs.value - Date.parse(robot.value.server_received_at)) / 1000)
})
const freshness = computed(() => {
  const age = freshnessAge.value
  if (age == null) return '数据离线'
  const stale = robot.value?.integration?.stale_seconds ?? 3
  const offline = robot.value?.integration?.offline_seconds ?? 10
  if (age >= offline) return '数据离线'
  if (age >= stale) return `数据陈旧 ${age.toFixed(1)}s`
  return '数据实时'
})
// 电量 severity：selector FRESH 按权威值；否则按 channel 状态（STALE→warning、NOT_CONNECTED/UNSUPPORTED→unknown、ERROR→danger）
const batterySeverityClass = computed(() => {
  const sel = batterySelection.value
  if (sel.freshness === 'FRESH' && sel.value != null) return batterySeverity(sel.value)
  return channelSeverity(effectiveChannelState('battery'))
})
const sevClass = computed(() => ({
  link: linkSeverity(monitor.connected),
  robot: robotSeverity(robot.value?.online_state),
  battery: batterySeverityClass.value,
  task: taskSeverity(activeTask.value?.type),
  localization: localizationSeverity(robot.value?.localization_status),
  smoke: channelSeverity(effectiveChannelState('smoke')),
  freshness:
    freshnessAge.value == null
      ? 'danger'
      : freshnessSeverity(
          freshnessAge.value,
          robot.value?.integration?.stale_seconds ?? 3,
          robot.value?.integration?.offline_seconds ?? 10,
        ),
}))
function sevLabel(severity: string): string {
  return (
    { normal: 'ok', active: 'active', warning: 'warn', danger: 'danger', unknown: 'muted' }[severity] || ''
  )
}
function batteryText(): string {
  const sel = batterySelection.value
  if (sel.freshness === 'FRESH' && sel.value != null) return `${sel.value.toFixed(0)}%`
  // 视图存在但被压制（陈旧/时钟异常/组降级）：绝不显示 raw（rawValue 为 null）
  return telemetryValueLabel(sel.rawValue, effectiveChannelState('battery'), (v) => `${v.toFixed(0)}%`)
}
const shellSmokeText = computed(() => {
  const sel = smokeSelection.value
  if (sel.freshness === 'FRESH' && sel.value != null) return formatSmoke(sel.value, robot.value)
  return telemetryValueLabel(sel.rawValue, effectiveChannelState('smoke'), (v) => formatSmoke(v, robot.value))
})

const userInitial = computed(() => (auth.user?.display_name || auth.user?.username || '?').slice(0, 1))

watch(
  route,
  (value) => {
    const group = visibleNav.value.find((item) => item.children?.some((child) => child.path === value.path))
    if (group) openGroup.value = group.label
  },
  { immediate: true },
)

// App.vue 是唯一 monitor lifecycle owner。monitorAllowed 需同时满足：
// auth.ready（restore 完成）、authenticated、已离开 login/change-password、非 must_change_password。
const monitorAllowed = computed(
  () => auth.ready && auth.authenticated && !isLogin.value && auth.user?.must_change_password !== true,
)

// WEB-R1-MIN：账号被停用 / 权限变更 / 密码被重置后，服务端关闭 WS（session_revoked）。
// 此时不再无限重连，而是清理本地会话并回到登录页。
watch(
  () => monitor.sessionRevoked,
  async (revoked) => {
    if (!revoked) return
    monitor.disconnect()
    auth.invalidate()
    await router.push({ path: '/login', query: { reason: 'session_revoked' } })
  },
)

watch(
  monitorAllowed,
  (allowed) => {
    if (allowed) void monitor.start()
    else monitor.disconnect()
  },
  { immediate: true, flush: 'post' },
)
onUnmounted(() => monitor.disconnect())

async function logout(): Promise<void> {
  monitor.disconnect()
  await auth.logout()
  await router.push('/login')
}

function onUserMenuClick(data: { value?: unknown }): void {
  if (data.value === 'logout') void logout()
}
</script>

<template>
  <!-- WEB-FIRST G1：页面经无插槽 RouterView 渲染。App 模板读取高频监控状态（时钟/遥测），
       若用 <RouterView v-slot> 包裹，App 每次重渲染都会连带重渲染当前页面，页面中未提交的
       :value 输入（坐标/容差等）会被模型值覆盖——用户输入在提交前被抹掉。无插槽 RouterView
       不随 App 重渲染（props 不变即跳过），页面只随自身依赖更新。key 语义不变（按 path 重建）。 -->
  <RouterView v-if="isLogin" :key="route.path" />
  <div v-else class="app-shell">
    <aside
      class="sidebar"
      :class="{ 'sidebar--console': isMonitor, 'sidebar--operator-single': isSinglePageOperator }"
      :data-operator-mode="isSinglePageOperator ? 'single-page' : 'multi-page'"
    >
      <div class="brand">
        <img class="brand-logo" :src="brandLogo" alt="友道智造" />
      </div>
      <nav v-if="!isSinglePageOperator" aria-label="主导航">
        <template v-for="item in visibleNav" :key="item.label">
          <RouterLink
            v-if="!item.children"
            :to="item.path || '#'"
            class="nav-item"
            :class="{ active: route.path === item.path }"
            :title="item.label"
          >
            <component :is="item.icon" class="nav-icon" />
            <span>{{ item.label }}</span>
          </RouterLink>
          <div v-else class="nav-group">
            <button
              class="nav-item"
              :class="{ active: groupActive(item), open: openGroup === item.label || groupActive(item) }"
              type="button"
              @click="toggleGroup(item)"
            >
              <component :is="item.icon" class="nav-icon" />
              <span>{{ item.label }}</span>
              <i class="nav-arrow" />
            </button>
            <div v-show="openGroup === item.label || groupActive(item)" class="nav-sub">
              <RouterLink
                v-for="child in item.children"
                :key="child.path"
                :to="child.path"
                class="nav-sub-item"
                :class="{ active: route.path === child.path }"
              >
                <span>{{ child.label }}</span>
              </RouterLink>
            </div>
          </div>
        </template>
      </nav>
      <!-- WEB-R1C：系统设置下方的车辆控制面板插槽。宿主常驻（v-show），只有综合控制台
             （MonitorView）通过 Teleport 填充；其他页面为空且隐藏，导航保持原样。 -->
      <div v-show="isMonitor" id="sidebar-console-slot" class="sidebar-console-slot"></div>
      <img class="sidebar-wave" :src="techWave" alt="" aria-hidden="true" />
      <div class="sidebar-foot">科技赋能&nbsp;&nbsp;领航未来</div>
    </aside>
    <main class="workspace">
      <div id="workspace-alert" class="workspace-alert"></div>
      <header class="topbar">
        <div v-if="isMonitor" class="hmi-title">
          <h1>智能灭火机器人监控系统</h1>
          <span v-if="isSinglePageOperator" class="operator-mode-badge" data-testid="operator-workstation-badge"
            >客户现场操作工作台</span
          >
        </div>
        <div v-else class="status-area">
          <div class="status-primary">
            <span class="status-cell"
              ><LinkIcon class="status-icon" :class="sevLabel(sevClass.link)" /><span>链路状态</span
              ><b :class="sevLabel(sevClass.link)">{{ monitor.connected ? '正常' : '正在重连' }}</b></span
            >
            <span class="status-cell"
              ><RobotIcon class="status-icon" :class="sevLabel(sevClass.robot)" /><span>机器人</span
              ><b :class="sevLabel(sevClass.robot)">{{
                robot?.online_state === 'ONLINE' ? '在线' : robot?.online_state === 'STALE' ? '陈旧' : '离线'
              }}</b></span
            >
            <span class="status-cell"
              ><BatteryIcon class="status-icon" /><span>电量</span
              ><b :class="sevLabel(sevClass.battery)">{{ batteryText() }}</b>
              <span class="battery-bars"
                ><i v-for="(on, index) in batteryBars" :key="index" :class="{ full: on }"></i
              ></span>
            </span>
            <span class="status-cell"
              ><TaskIcon class="status-icon" /><span>当前任务</span
              ><b :class="sevLabel(sevClass.task)">{{
                activeTask ? taskTypeLabel(activeTask.type) : '空闲'
              }}</b></span
            >
            <span class="status-cell"
              ><LocationIcon class="status-icon" /><span>定位状态</span
              ><b :class="sevLabel(sevClass.localization)">{{
                localizationLabel(robot?.localization_status)
              }}</b></span
            >
          </div>
          <div class="status-telemetry-row">
            <!-- G3-R2：不配置独立红外测温传感器，顶栏不展示顶部/底部红外温度数值（API 字段保留兼容） -->
            <span class="status-cell status-telemetry"
              ><span>{{ smokeLabel(robot) }}</span
              ><b :class="sevLabel(sevClass.smoke)" data-testid="shell-smoke">{{ shellSmokeText }}</b></span
            >
            <span class="status-cell status-telemetry"
              ><span>数据更新</span><b :class="sevLabel(sevClass.freshness)">{{ freshness }}</b></span
            >
          </div>
        </div>
        <div class="user-side">
          <span v-if="isMonitor" class="hmi-link-state" :data-connected="monitor.connected"
            >● {{ monitor.connected ? '已连接' : '未连接' }}</span
          >
          <AlarmCenter />
          <time>{{ clock }}</time>
          <t-dropdown
            :options="[{ content: '退出登录', value: 'logout' }]"
            trigger="click"
            @click="onUserMenuClick"
          >
            <button class="user-trigger" type="button">
              <span class="avatar">{{ userInitial }}</span>
              <b>{{ auth.user?.display_name || auth.user?.username }}</b>
              <ChevronDownIcon class="user-chevron" />
            </button>
          </t-dropdown>
        </div>
      </header>
      <section class="page" :class="{ 'page--monitor': isMonitor }">
        <RouterView :key="route.path" />
      </section>
    </main>
  </div>
</template>

<style scoped>
.operator-mode-badge {
  display: inline-block;
  margin-left: 10px;
  padding: 2px 10px;
  border-radius: 999px;
  background: #edf4ff;
  border: 1px solid #bfdbfe;
  color: #146cff;
  font-size: 12px;
  font-weight: 600;
  vertical-align: middle;
}
.hmi-title {
  display: flex;
  align-items: center;
}
</style>
