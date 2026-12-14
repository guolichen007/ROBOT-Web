<script setup lang="ts">
/**
 * WEB-1 compact console status bar (DESIGN.md §3.1 / §4), WEB-R1B semantics:
 * - 平台 (browser↔platform WebSocket) and 车辆链路 (vehicle↔platform data age) are separate.
 * - 在线 ≠ 就绪: "停止通道 / 运动准入" come only from the server OperationReadiness (WEB-R4: the
 *   stop path being available never reads as permission to move).
 * - 无活动任务记录 ≠ 空闲: "空闲" only when the vehicle itself reports IDLE on live data.
 * - 部署环境 (server deployment) and 车辆来源 (vehicle namespace / simulation) are separate badges.
 * - future-dated data is an anomaly, never "live".
 * Anything not positively known from the server is shown as 未知 (never 0, never inferred).
 */
import { computed } from 'vue'
import { useMonitorStore } from '@/stores/monitor'
import { useSystemClock } from '@/composables/useSystemClock'
import type { OperationReadiness } from '@/types'
import type { ConsoleView, PoseState } from '@/lib/scene-api'

const props = withDefaults(
  defineProps<{
    readiness?: OperationReadiness | null
    readinessAuthority?: string
    /**
     * WEB-R3: the server pose-quality view (same rule as the map and teach). When given, the
     * status bar shows coordinates only for LIVE / UNVERIFIED / STALE / OFFLINE and labels them;
     * a mismatched-map, wrong-frame or unknown pose is never shown as coordinates.
     */
    serverPose?: ConsoleView['pose'] | null
    serverPoseState?: PoseState
  }>(),
  { readiness: null, readinessAuthority: 'UNKNOWN', serverPose: null, serverPoseState: undefined },
)
const monitor = useMonitorStore()
const { now } = useSystemClock()
const robot = computed(() => monitor.robot)

type Level = 'ok' | 'warn' | 'bad' | 'unknown'
interface Dim {
  key: 'platform' | 'link' | 'ready' | 'task' | 'safety'
  label: string
  value: string
  level: Level
  /** full explanation (tooltip / accessible name) when the short value is abbreviated */
  title?: string
}

const SIM_NAMESPACE = /^firebot-sim-[a-z0-9]+(?:-[a-z0-9]+)*$/
// 放宽浏览器与云端 NTP 常见 2~10s 时钟偏差，避免「时间异常（超前）↔ 实时」每秒闪烁；
// 超过 30s 的明显异常未来时间戳（如时钟错乱/重放）仍严格标记为时间异常。
const FUTURE_SKEW_S = 30
const vehicleSource = computed<'SIM' | 'REAL' | null>(() => {
  const r = robot.value
  if (!r) return null
  return r.simulation?.simulated === true || SIM_NAMESPACE.test(r.vehicle_id) ? 'SIM' : 'REAL'
})
const deployment = computed(() => {
  const d = robot.value?.deployment_environment
  return d === 'REAL' || d === 'SIM' ? d : null
})
const fixture = computed(() => robot.value?.integration?.source_kind === 'MOCK')

const ageSeconds = computed(() => {
  const at = robot.value?.server_received_at
  if (!at) return null
  return ((now.value?.getTime() ?? Date.now()) - Date.parse(at)) / 1000
})
const dataQuality = computed<'LIVE' | 'STALE' | 'OFFLINE' | 'UNKNOWN' | 'FUTURE'>(() => {
  const age = ageSeconds.value
  if (age === null || Number.isNaN(age)) return 'UNKNOWN'
  if (age < -FUTURE_SKEW_S) return 'FUTURE'
  const stale = Math.max(robot.value?.integration?.stale_seconds ?? 8, 8)
  const offline = Math.max(robot.value?.integration?.offline_seconds ?? 20, 20)
  if (age >= offline) return 'OFFLINE'
  if (age >= stale) return 'STALE'
  return 'LIVE'
})

const activeTask = computed(() =>
  monitor.activeRobotTasks.find((t) => !['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(t.status)),
)
const taskLabel: Record<string, string> = {
  PATROL: '巡检',
  RETURN_DOCK: '返航',
  NAVIGATE_TO_PRESET: '目标导航',
  EXTINGUISH: '灭火',
  V1_PATROL: '巡检',
  V1_HOMING: '返航',
  V1_NAVIGATE: '目标导航',
}

const dims = computed<Dim[]>(() => {
  const r = robot.value
  const platform: Dim = monitor.connected
    ? { key: 'platform', label: '平台', value: '已连接', level: 'ok' }
    : { key: 'platform', label: '平台', value: '连接中断', level: 'bad' }
  const q = dataQuality.value
  const link: Dim =
    q === 'FUTURE'
      ? { key: 'link', label: '车辆链路', value: '时间异常（超前）', level: 'bad' }
      : q === 'LIVE'
        ? { key: 'link', label: '车辆链路', value: '实时', level: 'ok' }
        : q === 'STALE'
          ? { key: 'link', label: '车辆链路', value: `陈旧 ${ageSeconds.value?.toFixed(0)}s`, level: 'warn' }
          : q === 'OFFLINE'
            ? { key: 'link', label: '车辆链路', value: '离线', level: 'bad' }
            : { key: 'link', label: '车辆链路', value: '未知', level: 'unknown' }
  const ops = props.readiness
  // WEB-R4 UI: "停止通道" (independent stop/e-stop admission) is NOT "运动准入" (any motion task
  // admitted). R3 showed 控制就绪·就绪 whenever stop was allowed, which read as "may move".
  const estopVerified =
    r?.data_channels?.estop?.support_state === 'CONNECTED' && typeof r?.estop_active === 'boolean'
  const motionAllowed = ['patrol_start', 'navigate_to_point', 'return_home'].some(
    (a) => ops?.actions[a]?.allowed,
  )
  const ready: Dim =
    props.readinessAuthority !== 'SERVER' || !ops
      ? { key: 'ready', label: '停止通道', value: '未知', level: 'unknown' }
      : ops.control_frozen
        ? { key: 'ready', label: '运动准入', value: '已冻结', level: 'warn' }
        : ops.actions.stop_motion?.allowed
          ? {
              key: 'ready',
              label: '停止通道',
              // WEB-R4-HF1: motion admitted while the e-stop state is NOT verified is never shown
              // as a plain green "ready": it says so and is marked as a warning
              // short value keeps the R1C/R4 one-line status bar (map height unchanged)
              value: motionAllowed
                ? estopVerified
                  ? '可用 · 运动可准入'
                  : '可用 · 准入·急停未核实'
                : '可用 · 运动未准入',
              level: motionAllowed && !estopVerified ? 'warn' : 'ok',
              title:
                motionAllowed && !estopVerified
                  ? '服务端允许运动任务，但急停通道状态未核实：须现场确认急停可用'
                  : undefined,
            }
          : { key: 'ready', label: '停止通道', value: '不可用', level: 'warn' }
  const t = activeTask.value
  const mode = (r?.current_mode ?? r?.mode) as string | undefined
  const sceneKind: Record<string, string> = {
    PATROL: '场景巡检',
    NAVIGATE_TO_POINT: '目标导航',
    RETURN_HOME: '返航',
  }
  // WEB-R3: a scene mission shows the platform's own state; a vehicle SUCCEEDED claim is never
  // shown as a finished 100 % before the platform confirmed it
  const sceneTaskValue = (task: NonNullable<typeof t>) => {
    const kind = sceneKind[String(task.parameters_json?.mission_kind)] ?? '场景任务'
    if (task.phase === 'SUCCEEDED_UNCONFIRMED') return `${kind} · 待终态确认`
    if (task.phase === 'WAITING_OBSTACLE') return `${kind} · 等待障碍`
    if (task.phase === 'PAUSED') return `${kind} · 车端暂停`
    if (task.status === 'NEEDS_REVIEW') return `${kind} · 待人工核实`
    return `${kind} · ${task.status === 'QUEUED' ? '已提交' : '执行中'}`
  }
  const task: Dim = t
    ? {
        key: 'task',
        label: '任务',
        value:
          t.type === 'SIM_V21_MISSION'
            ? sceneTaskValue(t)
            : `${taskLabel[t.type] ?? t.type} · ${Math.round(Number(t.progress) || 0)}%`,
        level: t.phase === 'SUCCEEDED_UNCONFIRMED' ? 'warn' : 'ok',
      }
    : q === 'LIVE' && mode === 'IDLE'
      ? { key: 'task', label: '任务', value: '空闲（车端上报）', level: 'ok' }
      : { key: 'task', label: '任务', value: '无任务记录 · 车端状态未知', level: 'unknown' }
  const estopSupport = r?.data_channels?.estop?.support_state
  const safety: Dim =
    r?.estop_active === true
      ? { key: 'safety', label: '安全', value: '软件急停锁存', level: 'bad' }
      : estopSupport === 'CONNECTED' && r?.estop_active === false
        ? { key: 'safety', label: '安全', value: '未急停', level: 'ok' }
        : { key: 'safety', label: '安全', value: '急停状态未知', level: 'unknown' }
  return [platform, link, ready, task, safety]
})

const POSE_LABEL: Record<string, string> = {
  LIVE: '实时',
  UNVERIFIED: '地图未核实',
  STALE: '陈旧',
  OFFLINE: '离线 · 最后位姿',
}
const HIDDEN_LABEL = (p: ConsoleView['pose']): string =>
  p.reasons.includes('MAP_MISMATCH')
    ? '地图错配 · 不显示'
    : p.reasons.includes('POSE_FRAME_NOT_MAP')
      ? '坐标系非 map · 不显示'
      : p.reasons.includes('POSE_YAW_MISSING')
        ? '朝向缺失'
        : '未知'
const serverPoseView = computed(() => {
  const p = props.serverPose
  const state = props.serverPoseState
  if (state === undefined) return undefined
  if (!p || !(state in POSE_LABEL) || p.x == null || p.y == null || p.theta == null)
    return { hidden: true as const, label: p ? HIDDEN_LABEL(p) : '未知', state }
  const at = p.observed_at ?? p.received_at
  return {
    hidden: false as const,
    state,
    x: p.x.toFixed(2),
    y: p.y.toFixed(2),
    yaw: ((p.theta * 180) / Math.PI).toFixed(1),
    localization: p.localization_status || '未知',
    quality: POSE_LABEL[state],
    at: at ? new Date(at).toLocaleTimeString('zh-CN', { hour12: false }) : '',
    stale: state !== 'LIVE',
  }
})
const pose = computed(() => {
  const r = robot.value
  const known =
    dataQuality.value === 'LIVE' || dataQuality.value === 'STALE'
      ? typeof r?.x === 'number' && typeof r?.y === 'number' && typeof r?.theta === 'number'
      : false
  if (!known || !r) return null
  return {
    x: r.x!.toFixed(2),
    y: r.y!.toFixed(2),
    yaw: ((r.theta! * 180) / Math.PI).toFixed(1),
    localization: r.localization_status || '未知',
    at: r.server_received_at
      ? new Date(r.server_received_at).toLocaleTimeString('zh-CN', { hour12: false })
      : '',
    stale: dataQuality.value === 'STALE',
  }
})

function select(event: Event): void {
  monitor.selectRobot((event.target as HTMLSelectElement).value)
}
</script>

<template>
  <section class="console-status" aria-label="车辆与系统状态" data-testid="console-status">
    <label class="console-vehicle">
      <span>车辆</span>
      <select
        :value="robot?.vehicle_id ?? ''"
        data-testid="console-vehicle"
        :disabled="monitor.enabledRobots.length < 2"
        @change="select"
      >
        <option v-if="!robot" value="">未选择</option>
        <option v-for="item in monitor.enabledRobots" :key="item.id" :value="item.vehicle_id">
          {{ item.vehicle_id }}
        </option>
      </select>
    </label>
    <span
      class="console-env"
      :data-env="deployment ?? 'UNKNOWN'"
      data-testid="console-deploy"
      title="平台部署环境（服务端 FIREBOT_DEPLOYMENT_ENV）"
      >部署 {{ deployment ?? '未知' }}</span
    >
    <span
      class="console-env"
      :data-env="vehicleSource ?? 'UNKNOWN'"
      data-testid="console-env"
      :title="
        vehicleSource === 'SIM'
          ? '模拟车辆：数据与控制均与真实车辆隔离'
          : vehicleSource === 'REAL'
            ? '真实车辆身份'
            : '车辆来源未知'
      "
      >{{ vehicleSource ? `车辆 ${vehicleSource}` : '车辆来源未知' }}{{ fixture ? ' · 演示数据' : '' }}</span
    >
    <ul class="console-dims">
      <li v-for="dim in dims" :key="dim.key" :data-dim="dim.key" :data-level="dim.level" :title="dim.title">
        <span>{{ dim.label }}</span
        ><b>{{ dim.value }}</b>
      </li>
    </ul>
    <p
      v-if="serverPoseView"
      class="console-pose"
      data-testid="console-pose"
      :data-pose-state="serverPoseView.state"
      :data-stale="serverPoseView.hidden || serverPoseView.stale ? 'true' : 'false'"
    >
      <template v-if="!serverPoseView.hidden">
        <span
          >X <b>{{ serverPoseView.x }}</b></span
        ><span
          >Y <b>{{ serverPoseView.y }}</b></span
        ><span
          >yaw <b>{{ serverPoseView.yaw }}°</b></span
        ><span
          >定位 <b>{{ serverPoseView.localization }}</b></span
        ><time :title="`位姿质量：${serverPoseView.quality}`"
          >{{ serverPoseView.state === 'LIVE' ? '实时 ' : `${serverPoseView.quality} · 旧数据 `
          }}{{ serverPoseView.at }}</time
        >
      </template>
      <template v-else
        ><span
          >位姿 <b>{{ serverPoseView.label }}</b></span
        ></template
      >
    </p>
    <p v-else class="console-pose" data-testid="console-pose" :data-stale="pose?.stale ? 'true' : 'false'">
      <template v-if="pose">
        <span
          >X <b>{{ pose.x }}</b></span
        ><span
          >Y <b>{{ pose.y }}</b></span
        ><span
          >yaw <b>{{ pose.yaw }}°</b></span
        ><span
          >定位 <b>{{ pose.localization }}</b></span
        ><time>{{ pose.stale ? '旧数据 ' : '' }}{{ pose.at }}</time>
      </template>
      <template v-else
        ><span>位姿 <b>未知</b></span></template
      >
    </p>
  </section>
</template>
