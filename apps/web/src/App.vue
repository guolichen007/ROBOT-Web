<script setup lang="ts">
import { formatSmoke, smokeLabel } from '@/lib/measurements'
import { computed, onMounted, onUnmounted, ref, watch, type Component } from 'vue'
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
import DangerousActionModal from '@/components/DangerousActionModal.vue'
import { confirmDangerousAction } from '@/composables/useDangerousAction'
import { useWorkspaceMode } from '@/composables/useWorkspaceMode'
import { installGlobalButtonAudit } from '@/lib/ui-audit'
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
      { label: '企业管理', path: '/enterprises', pagePermission: 'page.enterprises', permission: 'enterprise.manage' },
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

/** 客户场地操作员单页一站式模式：当账号仅被授予综合监控工作台时，隐藏管理员侧边栏，进入单屏工业操作台 */
const isSinglePageOperator = computed(
  () =>
    Boolean(auth.user) &&
    visibleNav.value.length === 1 &&
    visibleNav.value[0]?.path === '/monitor' &&
    !visibleNav.value[0]?.children,
)

const { preferredAdminViewMode, setAdminViewMode } = useWorkspaceMode()
const isLogin = computed(() => ['/login', '/change-password'].includes(route.path))
const isMonitor = computed(() => route.path === '/monitor')
/** 无侧边栏的单屏操作员工业工作台是否激活（操作员强制激活，管理员可一键切换预览/使用） */
const isOperatorCockpitActive = computed(
  () => isMonitor.value && (isSinglePageOperator.value || preferredAdminViewMode.value === 'operator'),
)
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

const operatorBatteryMeta = computed(() => {
  const status = robot.value?.robot_status as Record<string, unknown> | null | undefined
  const voltage = status?.battery_voltage ?? status?.voltage
  const charge = status?.charge_state
  const parts = [batteryText()]
  if (typeof voltage === 'number' && Number.isFinite(voltage)) {
    parts.push(`${voltage.toFixed(1)}V`)
  }
  if (typeof charge === 'string' && charge.trim().toUpperCase() === 'CHARGING') {
    parts.push('充电中')
  }
  return parts.join(' · ')
})

const operatorTempText = computed(() => {
  const status = robot.value?.robot_status as Record<string, unknown> | null | undefined
  const val = robot.value?.thermal?.value ?? status?.thermal_max_temp
  if (typeof val === 'number' && Number.isFinite(val)) return `${val.toFixed(1)} °C`
  const fallback = robot.value?.top_ir ?? robot.value?.bottom_ir
  if (typeof fallback === 'number' && Number.isFinite(fallback)) return `${fallback.toFixed(1)} °C`
  return '--'
})

const operatorTempSev = computed(() => {
  const status = robot.value?.robot_status as Record<string, unknown> | null | undefined
  const val =
    robot.value?.thermal?.value ??
    (typeof status?.thermal_max_temp === 'number' ? status.thermal_max_temp : undefined) ??
    robot.value?.top_ir ??
    robot.value?.bottom_ir
  if (typeof val !== 'number' || !Number.isFinite(val)) return 'muted'
  if (val >= 65) return 'danger'
  if (val >= 45) return 'warn'
  return 'ok'
})

const operatorSignalInfo = computed(() => {
  const status = robot.value?.robot_status as Record<string, unknown> | null | undefined
  const pct = status?.signal_percent ?? status?.cellular_signal_percent
  const rat = typeof status?.cellular_rat === 'string' ? status.cellular_rat.toUpperCase() : '5G'
  if (typeof pct === 'number' && Number.isFinite(pct)) {
    const sev = pct >= 45 ? 'ok' : pct >= 20 ? 'warn' : 'danger'
    return { text: `${rat} ${pct.toFixed(0)}%`, sev }
  }
  const rssi = status?.signal_dbm ?? status?.signal_rssi ?? status?.rssi
  if (typeof rssi === 'number' && Number.isFinite(rssi)) {
    const sev = rssi >= -75 ? 'ok' : rssi >= -90 ? 'warn' : 'danger'
    return { text: `${rat} ${rssi} dBm`, sev }
  }
  const age = freshnessAge.value
  const stale = robot.value?.integration?.stale_seconds ?? 8
  const offline = robot.value?.integration?.offline_seconds ?? 20
  if (age == null || age >= offline) return { text: '断开', sev: 'danger' }
  if (age >= stale) return { text: `较弱 (${age.toFixed(0)}s)`, sev: 'warn' }
  return { text: monitor.connected ? '良好' : '重连中', sev: monitor.connected ? 'ok' : 'warn' }
})

const operatorVehicleStatus = computed(() => {
  const online = robot.value?.online_state
  if (online === 'OFFLINE' || !robot.value) {
    return { label: '离线', detail: '车辆当前离线', sev: 'danger' as const }
  }
  if (online === 'STALE') {
    return { label: '信号陈旧', detail: '车辆遥测更新延迟', sev: 'warn' as const }
  }
  const status = robot.value?.robot_status as Record<string, unknown> | null | undefined
  const rawState = typeof status?.current_task_state === 'string' ? status.current_task_state.trim() : ''
  const rawLabel = typeof status?.current_task_label === 'string' ? status.current_task_label.trim() : ''
  const rawDetail = typeof status?.current_task_detail === 'string' ? status.current_task_detail.trim() : ''
  if (rawState && rawLabel) {
    let sev: 'ok' | 'active' | 'warn' | 'danger' | 'muted' = 'ok'
    let shortLabel = rawLabel
    if (rawState === 'ESTOP' || rawState === 'OBSTACLE_TAKEOVER') sev = 'danger'
    else if (
      rawState === 'OBSTACLE_WAIT' ||
      rawState === 'PAUSED' ||
      rawState === 'RC_MANUAL' ||
      rawState === 'CLOUD_MANUAL' ||
      rawState === 'STARTING'
    ) {
      sev = 'warn'
    } else if (
      rawState === 'PATROL' ||
      rawState === 'HOMING' ||
      rawState === 'SPOT_RETURN' ||
      rawState === 'NAV_SLOT' ||
      rawState === 'ACTUATOR'
    ) {
      sev = 'active'
    } else if (rawState === 'OFFLINE_STANDBY') {
      sev = 'muted'
      shortLabel = '在线·未启动'
    } else if (rawState === 'IDLE') {
      sev = 'ok'
      shortLabel = '在线·待命'
    }
    return { label: shortLabel, detail: rawDetail || rawLabel, sev }
  }
  if (activeTask.value) {
    const label = taskTypeLabel(activeTask.value.type)
    return { label: `工作中·${label}`, detail: label, sev: 'active' as const }
  }
  return { label: '在线', detail: '车辆在线', sev: 'ok' as const }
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
let stopGlobalAudit: (() => void) | null = null
onMounted(() => {
  stopGlobalAudit = installGlobalButtonAudit(() => ({
    authenticated: auth.authenticated,
    robotId: monitor.robot?.vehicle_id ?? null,
  }))
})
onUnmounted(() => {
  stopGlobalAudit?.()
  monitor.disconnect()
})

async function logout(): Promise<void> {
  monitor.disconnect()
  await auth.logout()
  await router.push('/login')
}

const canManageCloudLink = computed(() => auth.can('settings.manage'))
const cloudLinkEnabled = computed(() => monitor.cloudLink.enabled !== false)

async function onToggleCloudLink(): Promise<void> {
  if (!canManageCloudLink.value || monitor.cloudLinkBusy) return
  const nextEnabled = !cloudLinkEnabled.value
  const outcome = await confirmDangerousAction({
    action: nextEnabled ? 'CLOUD_LINK_ENABLE' : 'CLOUD_LINK_DISABLE',
    title: nextEnabled ? '确认开启云端全部连接并重新连接' : '高危确认：关闭云端全部接收与控制',
    riskLevel: nextEnabled ? 'DANGEROUS' : 'CRITICAL',
    label: nextEnabled ? '打开云端全部连接' : '关闭云端全部连接',
    targetName: '全站云端链路 (MQTT / 下行控制 / 视频)',
    robotId: monitor.robot?.vehicle_id,
    category: 'SAFETY',
    consequences: nextEnabled
      ? [
          '将立即恢复云端 MQTT 遥测/状态接收，并重新建立车辆在线同步与视频拉流。',
          '车辆下行控制仍严格受各车安全门禁与能力声明保护。',
        ]
      : [
          '将立即停止云端所有车辆的 MQTT 数据接收，并阻断全部下行控制指令。',
          '将立即撤销所有活跃的手动遥控租约并暂停视频流拉取，便于车端进行离线/现场调试。',
        ],
    confirmText: nextEnabled ? '确认打开并重连' : '确认关闭云端全部连接',
    requireSafetyCheck: !nextEnabled,
    safetyCheckLabel: '我已确认需要全局关闭云端接收与控制以进行车端调整',
  })
  if (!outcome.confirmed) return
  await monitor.toggleCloudLink(
    nextEnabled,
    nextEnabled ? '管理员从顶栏打开云端连接并重连' : '管理员从顶栏一键关闭云端全部接收与控制',
  )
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
  <div v-else class="app-shell" :class="{ 'app-shell--operator': isOperatorCockpitActive }">
    <aside
      v-if="!isOperatorCockpitActive"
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
      <header class="topbar" :class="{ 'topbar--operator': isOperatorCockpitActive }">
        <div v-if="isMonitor" class="hmi-title">
          <img v-if="isOperatorCockpitActive" class="operator-brand-mini" :src="brandLogo" alt="友道智造" />
          <div v-if="isOperatorCockpitActive" class="operator-top-pills" data-testid="operator-telemetry-pills">
            <span
              class="op-top-pill"
              :class="operatorVehicleStatus.sev"
              :title="operatorVehicleStatus.detail"
              data-testid="op-pill-vehicle"
            >
              车辆：<b>{{ robot?.vehicle_id || '待连' }}</b>（{{ operatorVehicleStatus.label }}）
            </span>
            <span class="op-top-pill" :class="sevLabel(sevClass.battery)" data-testid="op-pill-battery">
              电量：<b>{{ operatorBatteryMeta }}</b>
            </span>
            <span class="op-top-pill" :class="sevLabel(sevClass.smoke)" data-testid="op-pill-smoke">
              烟雾：<b>{{ shellSmokeText }}</b>
            </span>
            <span class="op-top-pill" :class="operatorTempSev" data-testid="op-pill-temp">
              热成像：<b>{{ operatorTempText }}</b>
            </span>
            <span class="op-top-pill" :class="operatorSignalInfo.sev" data-testid="op-pill-signal">
              信号：<b>{{ operatorSignalInfo.text }}</b>
            </span>
          </div>
          <!-- 操作员顶栏常驻告警插槽：障碍物/火警/异常横幅直接嵌入顶栏，绝不挤压下方地图与监控画面 -->
          <div
            v-if="isOperatorCockpitActive"
            id="operator-topbar-alert-slot"
            class="op-topbar-alert-slot"
            data-testid="operator-topbar-alert-slot"
          />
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
            <span class="status-cell" :title="operatorVehicleStatus.detail"
              ><TaskIcon class="status-icon" /><span>当前任务</span
              ><b :class="operatorVehicleStatus.sev">{{ operatorVehicleStatus.label }}</b></span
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
          <button
            v-if="canManageCloudLink && !isOperatorCockpitActive"
            type="button"
            class="cloud-master-btn"
            :class="{ 'is-off': !cloudLinkEnabled }"
            :disabled="monitor.cloudLinkBusy"
            :data-enabled="cloudLinkEnabled ? 'true' : 'false'"
            data-testid="cloud-link-master-toggle"
            data-audit-ignore
            @click="onToggleCloudLink"
          >
            <i class="cloud-master-dot" />
            <span>{{
              monitor.cloudLinkBusy
                ? '切换中…'
                : cloudLinkEnabled
                  ? '云端运行中 · 一键关闭'
                  : '云端已全部关闭 · 点击重连'
            }}</span>
          </button>
          <button
            v-if="isMonitor && !isSinglePageOperator && !isOperatorCockpitActive"
            type="button"
            class="view-mode-switch-btn"
            data-testid="switch-to-operator-view"
            data-audit-ignore
            @click="setAdminViewMode('operator')"
          >
            切换操作员单屏界面
          </button>
          <button
            v-else-if="isMonitor && !isSinglePageOperator && isOperatorCockpitActive"
            type="button"
            class="view-mode-switch-btn is-back"
            data-testid="switch-to-admin-view"
            data-audit-ignore
            @click="setAdminViewMode('admin')"
          >
            返回管理员后台
          </button>
          <span v-if="isMonitor && !isOperatorCockpitActive" class="hmi-link-state" :data-connected="monitor.connected"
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
              <span v-if="auth.user?.enterprise_name" class="user-role-tag">{{
                auth.user.enterprise_name
              }}</span>
              <span v-if="isOperatorCockpitActive" class="user-role-tag">{{
                isSinglePageOperator ? '操作员' : '管理员预览'
              }}</span>
              <ChevronDownIcon class="user-chevron" />
            </button>
          </t-dropdown>
        </div>
      </header>
      <div
        v-if="!cloudLinkEnabled"
        class="cloud-paused-ribbon"
        role="alert"
        data-testid="cloud-link-paused-banner"
      >
        <div class="cloud-paused-copy">
          <strong>云端全部接收与控制已关闭（车端调试/维护模式）</strong>
          <span>
            已停止所有车辆 MQTT 上行接收、冻结全部下行控制并暂停视频拉流
            <template v-if="monitor.cloudLink.updated_by"> · 操作人：{{ monitor.cloudLink.updated_by }}</template>
          </span>
        </div>
        <button
          v-if="canManageCloudLink && !isMonitor"
          type="button"
          class="cloud-paused-reconnect-btn"
          :disabled="monitor.cloudLinkBusy"
          data-testid="cloud-link-banner-reconnect"
          data-audit-ignore
          @click="onToggleCloudLink"
        >
          {{ monitor.cloudLinkBusy ? '正在重连…' : '打开并重新连接' }}
        </button>
      </div>
      <section
        class="page"
        :class="{ 'page--monitor': isMonitor, 'page--operator': isOperatorCockpitActive }"
      >
        <RouterView :key="route.path" />
      </section>
    </main>
  </div>
  <DangerousActionModal />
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
  gap: 10px;
  min-width: 0;
  flex: 1 1 auto;
}
.op-topbar-alert-slot {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: flex-start;
  margin-left: 4px;
  overflow: hidden;
}
.operator-brand-mini {
  height: 28px;
  width: auto;
  object-fit: contain;
}
.operator-top-pills {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: 8px;
}
.op-top-pill {
  font-size: 12px;
  color: #334155;
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  padding: 2px 10px;
  white-space: nowrap;
}
.op-top-pill.ok {
  background: #ecfdf5;
  border-color: #a7f3d0;
  color: #065f46;
}
.op-top-pill.warn {
  background: #fffbeb;
  border-color: #fde68a;
  color: #92400e;
}
.op-top-pill.danger {
  background: #fef2f2;
  border-color: #fecaca;
  color: #991b1b;
}
.view-mode-switch-btn {
  height: 30px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid #146cff;
  background: #edf4ff;
  color: #146cff;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}
.view-mode-switch-btn:hover {
  background: #146cff;
  color: #ffffff;
}
.view-mode-switch-btn.is-back {
  border-color: #0f172a;
  background: #0f172a;
  color: #ffffff;
}
.cloud-master-btn {
  height: 30px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid #10b981;
  background: #ecfdf5;
  color: #065f46;
  font-size: 12px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background 0.15s ease,
    border-color 0.15s ease,
    color 0.15s ease;
}
.cloud-master-btn:hover:not(:disabled) {
  background: #d1fae5;
  border-color: #059669;
}
.cloud-master-btn.is-off {
  border-color: #ef4444;
  background: linear-gradient(135deg, #dc2626, #b91c1c);
  color: #ffffff;
  box-shadow: 0 1px 6px rgba(220, 38, 38, 0.28);
}
.cloud-master-btn.is-off:hover:not(:disabled) {
  background: linear-gradient(135deg, #b91c1c, #991b1b);
}
.cloud-master-btn:disabled {
  opacity: 0.65;
  cursor: wait;
}
.cloud-master-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #10b981;
  display: inline-block;
}
.cloud-master-btn.is-off .cloud-master-dot {
  background: #fde047;
}
.cloud-paused-ribbon {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 16px;
  background: linear-gradient(90deg, #fff7ed, #fef2f2);
  border-bottom: 1px solid #fca5a5;
  color: #991b1b;
}
.cloud-paused-copy {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12.5px;
}
.cloud-paused-copy span {
  color: #7f1d1d;
  font-size: 12px;
}
.cloud-paused-reconnect-btn {
  height: 28px;
  padding: 0 14px;
  border-radius: 6px;
  border: 1px solid #059669;
  background: #059669;
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}
.cloud-paused-reconnect-btn:hover:not(:disabled) {
  background: #047857;
}
.user-role-tag {
  font-size: 11px;
  font-weight: 700;
  color: #146cff;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 4px;
  padding: 0 5px;
}
</style>
