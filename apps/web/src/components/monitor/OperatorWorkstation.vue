<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import ManualControl from '@/components/ManualControl.vue'
import SceneMapCanvas, { type SceneMapChromeMeta } from '@/components/SceneMapCanvas.vue'
import StateChip from '@/components/StateChip.vue'
import VideoCard from '@/components/VideoCard.vue'
import { confirmDangerousAction } from '@/composables/useDangerousAction'
import { api } from '@/lib/api'
import { encodePcmToWav16k } from '@/lib/audioWav'
import {
  fetchPatrolRoutes,
  fetchPatrolSchedules,
  type VehiclePatrolRoute,
  type VehiclePatrolSchedule,
} from '@/lib/patrol-routes'
import { R002_REGISTERED_52_SLOTS } from '@/lib/site-visual-slots'
import { trackUiClick } from '@/lib/ui-audit'
import { localizationLabel, taskTypeLabel } from '@/lib/ui-labels'
import siteVisualOverlayUrl from '@/assets/site_visual/r002-2d-v2/site_visual_2d.webp?url'
import robotTopdownImg from '@/assets/yd/map/robot_topdown_v4.png'
import type { ConsoleView, PoseState, ServerSlot } from '@/lib/scene-api'
import type { ActionState } from '@/composables/useOperationReadiness'
import type { Alarm, CommandReceipt, RobotState, StreamInfo, Task } from '@/types'

type VideoSourceType = 'roof_rgb' | 'depth_lidar' | 'depth_lidar_rear' | 'roof_thermal'
type VideoSlotKey = 'primary' | 'topRight' | 'bottomRight'
type LeftPanelTab = 'logs' | 'schedules' | 'alarms' | 'manual' | 'mechanisms'
type ChassisMode = 'ROS_AUTO' | 'MANUAL'

interface SpeechRecognitionResultItem {
  transcript: string
}

interface SpeechRecognitionResultListLike {
  length: number
  [index: number]: { isFinal: boolean; [index: number]: SpeechRecognitionResultItem }
}

interface SpeechRecognitionEventLike {
  resultIndex?: number
  results: SpeechRecognitionResultListLike
}

interface SpeechRecognitionLike {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: ((event: SpeechRecognitionEventLike) => void) | null
  onerror: ((event: { error?: string }) => void) | null
  onend: (() => void) | null
  start: () => void
  stop: () => void
  abort?: () => void
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike

interface LocalScheduleItem {
  id: string
  name: string
  routeName: string
  startTime: string
  endTime: string
  dailyCount: number
  lastRunAt: string
  statusText: string
  doneCount: number
}

interface R002MechanismAction {
  key: string
  label: string
  runningLabel?: string
  reg: string
  regs: Array<[number, number]>
  kind?: 'run' | 'stop'
  limitBitIndex?: number
  limitBlockedLabel?: string
  timedAutoClearMs?: number
}

interface R002MechanismSpec {
  id: 'lift' | 'winch' | 'doors' | 'frame' | 'water_valve'
  serverGroupKey: 'lift' | 'winch' | 'door' | 'frame' | 'valve'
  label: string
  modbusRange: string
  note: string
  limits: Array<{ key: string; label: string; bitIndex: number }>
  actions: R002MechanismAction[]
}

const props = withDefaults(
  defineProps<{
    robot: RobotState | null
    siteName: string
    sceneView: ConsoleView | null
    poseState: PoseState
    streams: StreamInfo[]
    alarms: Alarm[]
    tasks: Task[]
    activeTask: Task | null
    selectedSlotCode: string
    actionState: (action: string) => ActionState
    manualAllowed?: boolean
    motionFrozen: boolean
    cloudPaused?: boolean
    commandReceipt?: CommandReceipt | null
    notice: string
  }>(),
  {
    manualAllowed: false,
    cloudPaused: false,
    commandReceipt: null,
  },
)

const emit = defineEmits<{
  'update:selectedSlotCode': [code: string]
  patrolStart: [payload?: { route_id?: string; route_no?: number; route_name?: string }]
  patrolStop: []
  patrolResume: []
  returnHome: []
  navigateSlot: [slotCode: string]
  stopTarget: []
  spotReturn: []
  estop: []
  resetEstop: []
  startVehicle: []
  shutdownVehicle: []
  fireBlanketDeploy: []
  fireBlanketRetract: []
  fireBlanketStop: []
  fireBlanketResume: []
  voiceSpeak: [payload: { text: string; loop: boolean }]
  voiceStop: []
  chassisModeChange: [mode: ChassisMode]
  mechanismRegs: [payload: { label: string; regs: Array<[number, number]> }]
  toast: [message: string]
}>()

// ==================== 1+2 四路独立传感器视频墙（默认仅开启 RGB，前/后雷达深度图与红外独立按需开启省 5G 流量） ====================
const VIDEO_SENSOR_OPTIONS: Array<{
  id: VideoSourceType
  label: string
  shortLabel: string
  bandwidthHint: string
}> = [
  { id: 'roof_rgb', label: '监控相机 (RGB)', shortLabel: 'RGB', bandwidthHint: '~0.8 Mbps' },
  { id: 'depth_lidar', label: '前雷达深度图', shortLabel: '前深', bandwidthHint: '~0.4 Mbps' },
  { id: 'depth_lidar_rear', label: '后雷达深度图', shortLabel: '后深', bandwidthHint: '~0.4 Mbps' },
  { id: 'roof_thermal', label: '红外热成像', shortLabel: '红外', bandwidthHint: '~0.5 Mbps' },
]

const ON_DEMAND_VIDEO_SOURCES = new Set<VideoSourceType>([
  'depth_lidar',
  'depth_lidar_rear',
  'roof_thermal',
])
const ON_DEMAND_TTL_S = 300
const ON_DEMAND_KEEPALIVE_MS = 90_000
let onDemandKeepaliveTimer = 0

const videoSlots = reactive<Record<VideoSlotKey, VideoSourceType>>({
  primary: 'roof_rgb',
  topRight: 'depth_lidar',
  bottomRight: 'depth_lidar_rear',
})

// 按需开启状态：四路独立控制（RGB 默认开；前雷达深度、后雷达深度、红外热成像各自独立按需开启与 300s 自动停流）
const sensorEnabled = reactive<Record<VideoSourceType, boolean>>({
  roof_rgb: true,
  depth_lidar: false,
  depth_lidar_rear: false,
  roof_thermal: false,
})

const streamsByType = computed(() =>
  Object.fromEntries(props.streams.map((item) => [item.camera_type, item])),
)

const activeVideoCount = computed(
  () => Object.values(sensorEnabled).filter(Boolean).length,
)

function sensorOption(id: VideoSourceType) {
  return VIDEO_SENSOR_OPTIONS.find((s) => s.id === id) ?? VIDEO_SENSOR_OPTIONS[0]
}

function sensorLabel(id: VideoSourceType): string {
  return sensorOption(id).label
}

function isDepthSource(id: VideoSourceType): boolean {
  return id === 'depth_lidar' || id === 'depth_lidar_rear'
}

async function sendStreamDemand(
  source: VideoSourceType,
  enabled: boolean,
  keepalive = false,
): Promise<void> {
  if (!ON_DEMAND_VIDEO_SOURCES.has(source)) return
  const streamId = streamsByType.value[source]?.stream_id
  if (!streamId) return
  const reqBody: Record<string, unknown> = {
    enabled,
    ttl_s: ON_DEMAND_TTL_S,
    keepalive,
  }
  if (source === 'depth_lidar') {
    reqBody.view = 'front'
  } else if (source === 'depth_lidar_rear') {
    reqBody.view = 'rear'
  }
  try {
    await api.post(`/media/streams/${encodeURIComponent(streamId)}/demand`, reqBody)
  } catch {
    /* 离线或无权限时静默忽略，交由 VideoCard 显示实际流状态 */
  }
}

function stopActiveOnDemandStreams(): void {
  for (const source of ON_DEMAND_VIDEO_SOURCES) {
    if (!sensorEnabled[source]) continue
    const streamId = streamsByType.value[source]?.stream_id
    if (!streamId) continue
    void sendStreamDemand(source, false, false)
  }
}

const ON_DEMAND_REWAKE_COOLDOWN_MS = 3500
const lastDemandWakeAt: Record<VideoSourceType, number> = {
  roof_rgb: 0,
  depth_lidar: 0,
  depth_lidar_rear: 0,
  roof_thermal: 0,
}

function toggleSensorStream(source: VideoSourceType, enabled: boolean, slot: VideoSlotKey): void {
  sensorEnabled[source] = enabled
  if (ON_DEMAND_VIDEO_SOURCES.has(source)) {
    if (enabled) lastDemandWakeAt[source] = Date.now()
    void sendStreamDemand(source, enabled, false)
  }
  trackUiClick(enabled ? 'ENABLE_VIDEO_STREAM' : 'DISABLE_VIDEO_STREAM', {
    target: `${slot}:${source}`,
    label: `${enabled ? '按需开启' : '手动关闭'} ${sensorLabel(source)}`,
    category: 'VIDEO',
    robotId: props.robot?.vehicle_id,
    detail: { slot, source, enabled, ttl_s: ON_DEMAND_VIDEO_SOURCES.has(source) ? ON_DEMAND_TTL_S : 0 },
  })
  emit(
    'toast',
    enabled
      ? ON_DEMAND_VIDEO_SOURCES.has(source)
        ? `已请求开启 ${sensorLabel(source)}（${ON_DEMAND_TTL_S}s 无观看自动停流）`
        : `已开启 ${sensorLabel(source)} 实时画面`
      : `已关闭 ${sensorLabel(source)}（已释放 5G 带宽）`,
  )
}

function onVideoCardManualDisconnect(source: VideoSourceType, slot: VideoSlotKey): void {
  if (ON_DEMAND_VIDEO_SOURCES.has(source) && sensorEnabled[source]) {
    toggleSensorStream(source, false, slot)
  }
}

function onVideoCardConnectRequest(source: VideoSourceType): void {
  if (!ON_DEMAND_VIDEO_SOURCES.has(source) || !sensorEnabled[source] || props.cloudPaused) return
  const nowMs = Date.now()
  if (nowMs - (lastDemandWakeAt[source] || 0) < ON_DEMAND_REWAKE_COOLDOWN_MS) return
  lastDemandWakeAt[source] = nowMs
  void sendStreamDemand(source, true, false)
}

function assignVideoSlot(slot: VideoSlotKey, targetSource: VideoSourceType): void {
  const prev = videoSlots[slot]
  if (prev === targetSource) return
  const otherKeys: VideoSlotKey[] = ['primary', 'topRight', 'bottomRight'].filter(
    (k): k is VideoSlotKey => k !== slot,
  )
  const holder = otherKeys.find((k) => videoSlots[k] === targetSource)
  videoSlots[slot] = targetSource
  if (holder) {
    videoSlots[holder] = prev
  }
  trackUiClick('SWITCH_VIDEO_SLOT', {
    target: `${slot}:${targetSource}`,
    label: `切换视频画面（${slot} → ${sensorLabel(targetSource)}）`,
    category: 'VIDEO',
    robotId: props.robot?.vehicle_id,
    detail: { slot, source: targetSource, swapped_with: holder || null },
  })
}

function ensureManualVideoStreams(): void {
  // 进入手动遥控时，自动布局为 RGB + 前雷达深度 + 后雷达深度，并自动拉起三路画面保障遥控视野
  videoSlots.primary = 'roof_rgb'
  videoSlots.topRight = 'depth_lidar'
  videoSlots.bottomRight = 'depth_lidar_rear'
  sensorEnabled.roof_rgb = true
  const needFront = !sensorEnabled.depth_lidar
  const needRear = !sensorEnabled.depth_lidar_rear
  sensorEnabled.depth_lidar = true
  sensorEnabled.depth_lidar_rear = true
  if (!props.cloudPaused) {
    if (needFront) void sendStreamDemand('depth_lidar', true, false)
    if (needRear) void sendStreamDemand('depth_lidar_rear', true, false)
  }
}

// ==================== 车端实时状态派生（底盘模式 / 障碍距离 / 8路舵轮故障 / 8路限位） ====================
const robotStatusRaw = computed(
  () => (props.robot?.robot_status as Record<string, unknown> | null | undefined) ?? {},
)
const rosGatewayConnected = computed<boolean | null>(() => {
  const raw = robotStatusRaw.value.rosbridge_connected
  return typeof raw === 'boolean' ? raw : null
})

const chassisMode = ref<ChassisMode | 'UNKNOWN'>('UNKNOWN')
const chassisRcOverride = computed<boolean>(() => robotStatusRaw.value.chassis_mode_rc_override === true)
watch(
  [() => robotStatusRaw.value.chassis_mode, () => props.robot?.online_state],
  ([val, online]) => {
    if (val === 0 || val === 'MANUAL' || val === '手动模式') {
      chassisMode.value = 'MANUAL'
    } else if (val === 3 || val === 'ROS_AUTO' || val === 'ROS模式') {
      chassisMode.value = 'ROS_AUTO'
    } else if (online !== 'ONLINE') {
      chassisMode.value = 'UNKNOWN'
    }
  },
  { immediate: true },
)

const chassisModeDisplay = computed(() => {
  if (chassisMode.value === 'MANUAL') {
    return chassisRcOverride.value
      ? { text: '手动 (遥控接管)', tone: 'rc' as const }
      : { text: '手动模式', tone: 'manual' as const }
  }
  if (chassisMode.value === 'ROS_AUTO') {
    return { text: 'ROS自动', tone: 'auto' as const }
  }
  return { text: '待读取', tone: 'muted' as const }
})

const mapChromeMeta = ref<SceneMapChromeMeta | null>(null)
function onMapChromeMeta(meta: SceneMapChromeMeta): void {
  mapChromeMeta.value = meta
}

function normalizeYawDeg(rad: number): number {
  let deg = ((rad * 180) / Math.PI) % 360
  if (deg > 180) deg -= 360
  if (deg <= -180) deg += 360
  return deg
}

const mapCoordsDisplay = computed<{ x: number; y: number; yawDeg: number | null } | null>(() => {
  const metaCoords = mapChromeMeta.value?.coords
  const rx = metaCoords?.x ?? props.robot?.x
  const ry = metaCoords?.y ?? props.robot?.y
  if (typeof rx !== 'number' || typeof ry !== 'number' || !Number.isFinite(rx) || !Number.isFinite(ry)) {
    return null
  }
  let yawDeg: number | null = mapChromeMeta.value?.yawDeg ?? null
  if (yawDeg === null) {
    const theta = props.robot?.theta
    if (typeof theta === 'number' && Number.isFinite(theta)) {
      yawDeg = normalizeYawDeg(theta)
    }
  }
  return { x: rx, y: ry, yawDeg }
})

function setChassisMode(mode: ChassisMode): void {
  chassisMode.value = mode
  trackUiClick('SWITCH_CHASSIS_MODE', {
    target: mode,
    label: mode === 'ROS_AUTO' ? '底盘切为 ROS 自动模式 (0x0190=3)' : '底盘切为手动模式 (0x0190=0)',
    category: 'SAFETY',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
    detail: { modbus_reg: '0x0190', value: mode === 'ROS_AUTO' ? 3 : 0 },
  })
  emit('chassisModeChange', mode)
  emit(
    'toast',
    mode === 'ROS_AUTO'
      ? '底盘模式已请求切换为：ROS 自动模式 (0x0190=3)'
      : '底盘模式已请求切换为：手动模式 (0x0190=0)',
  )
}

const startVehicleBusy = ref(false)
let startVehicleBusyTimer: number | null = null

const isVehicleStarting = computed<boolean>(
  () => robotStatusRaw.value.vehicle_starting === true || startVehicleBusy.value,
)

const isVehicleStarted = computed<boolean>(() => {
  if (props.robot?.online_state !== 'ONLINE') return false
  // 启动过渡期（底盘/导航未全部就绪）严格保持未启动，防止控制机构与手动遥控按钮闪亮后熄灭
  if (robotStatusRaw.value.vehicle_starting === true) return false
  if (typeof robotStatusRaw.value.vehicle_started === 'boolean') {
    return robotStatusRaw.value.vehicle_started
  }
  if (props.robot?.agent_state?.status?.programs?.chassis === true) {
    return true
  }
  return chassisMode.value === 'ROS_AUTO' || chassisMode.value === 'MANUAL'
})

const optimisticEstopLatched = ref(false)
const isEstopActive = computed<boolean>(() => {
  if (props.robot?.estop_active === true || robotStatusRaw.value.current_task_state === 'ESTOP') {
    return true
  }
  return optimisticEstopLatched.value
})
watch(
  () => [props.robot?.estop_active, robotStatusRaw.value.current_task_state],
  ([estop, state]) => {
    if (estop === true || state === 'ESTOP') {
      optimisticEstopLatched.value = true
    } else if (estop === false && state !== 'ESTOP') {
      optimisticEstopLatched.value = false
    }
  },
)
const obstacleDistanceM = computed<number | null>(() => {
  const val = robotStatusRaw.value.path_obstacle_distance ?? robotStatusRaw.value.obstacle_distance_m
  return typeof val === 'number' && Number.isFinite(val) ? val : null
})

const rearObstacleDistanceM = computed<number | null>(() => {
  const val = robotStatusRaw.value.rear_obstacle_distance ?? robotStatusRaw.value.rear_obstacle_distance_m
  return typeof val === 'number' && Number.isFinite(val) ? val : null
})

const rearObstacleBlockedNow = computed<boolean>(() => rearObstacleDistanceM.value != null)

const pathStopState = computed<boolean>(() => robotStatusRaw.value.path_stop_state === true)

const obstacleTakeover = computed<boolean>(() => robotStatusRaw.value.obstacle_takeover === true)

const liveSmogAlarm = computed<boolean>(() => {
  const smog = props.robot?.smog_status as Record<string, unknown> | null | undefined
  return smog?.alarm === true
})

const liveThermalTemp = computed<number | null>(() => {
  const thermal = props.robot?.thermal as Record<string, unknown> | null | undefined
  const candidates = [
    thermal?.max_temp,
    thermal?.value,
    robotStatusRaw.value.thermal_max_temp,
    props.robot?.top_ir_max,
    props.robot?.top_ir,
  ]
  for (const val of candidates) {
    if (typeof val === 'number' && Number.isFinite(val)) return val
  }
  return null
})

const WHEEL_NAMES = ['左前行走', '左前转向', '右前行走', '右前转向', '左后行走', '左后转向', '右后行走', '右后转向']

const activeWheelFaults = computed<Array<{ channel: string; code: number }>>(() => {
  const raw = robotStatusRaw.value.wheel_faults
  if (!Array.isArray(raw)) return []
  return raw
    .map((code, idx) => ({
      channel: WHEEL_NAMES[idx] ?? `舵轮#${idx + 1}`,
      code: Number(code) || 0,
    }))
    .filter((item) => item.code !== 0)
})

const ioInputBits = computed<number>(() => {
  const raw = robotStatusRaw.value.io_inputs_4x404 ?? robotStatusRaw.value.limit_bits
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : 0
})

interface BlanketSeqStep {
  idx: number
  name: string
  status: 'PENDING' | 'RUNNING' | 'DONE' | 'PAUSED'
}

interface BlanketSequenceState {
  state: 'IDLE' | 'RUNNING' | 'PAUSED' | 'COMPLETED' | 'ABORTED'
  mode: string
  label: string
  step_index: number
  step_total: number
  step_name: string
  fault_code: string
  fault_message: string
  can_resume: boolean
  steps: BlanketSeqStep[]
  updated_at: string
}

const blanketSequence = computed<BlanketSequenceState | null>(() => {
  const raw = robotStatusRaw.value.blanket_sequence
  if (!raw || typeof raw !== 'object') return null
  const rec = raw as Record<string, unknown>
  const st = String(rec.state || 'IDLE').toUpperCase()
  if (!['IDLE', 'RUNNING', 'PAUSED', 'COMPLETED', 'ABORTED'].includes(st)) return null
  const stepsRaw = Array.isArray(rec.steps) ? rec.steps : []
  return {
    state: st as BlanketSequenceState['state'],
    mode: String(rec.mode || ''),
    label: String(rec.label || '一键展开防火布'),
    step_index: Number(rec.step_index || 0),
    step_total: Number(rec.step_total || stepsRaw.length || 0),
    step_name: String(rec.step_name || ''),
    fault_code: String(rec.fault_code || ''),
    fault_message: String(rec.fault_message || ''),
    can_resume: rec.can_resume === true,
    steps: stepsRaw.map((item, i) => {
      const s = (item || {}) as Record<string, unknown>
      return {
        idx: Number(s.idx || i + 1),
        name: String(s.name || `步骤 ${i + 1}`),
        status: (String(s.status || 'PENDING').toUpperCase() as BlanketSeqStep['status']),
      }
    }),
    updated_at: String(rec.updated_at || ''),
  }
})

const blanketPauseMinimized = ref(false)
const lastBlanketPauseStamp = ref('')

watch(
  () => [blanketSequence.value?.state, blanketSequence.value?.updated_at, blanketSequence.value?.fault_code],
  ([st, ts, code]) => {
    if (st === 'PAUSED') {
      const stamp = `${ts || ''}|${code || ''}`
      if (stamp !== lastBlanketPauseStamp.value) {
        lastBlanketPauseStamp.value = stamp
        blanketPauseMinimized.value = false
      }
    } else {
      blanketPauseMinimized.value = false
    }
  },
  { immediate: true },
)

const showBlanketPauseModal = computed(
  () => blanketSequence.value?.state === 'PAUSED' && !blanketPauseMinimized.value,
)

const PRE_EXTEND_LIMIT_INDICATORS = [
  { label: '升降下限 In1', bitIndex: 1, expectOn: true },
  { label: '钢丝绳放限 In8', bitIndex: 8, expectOn: true },
  { label: '门开 In6', bitIndex: 6, expectOn: true },
  { label: '门闭 In5 (应断开)', bitIndex: 5, expectOn: false },
  { label: '伸缩前限 In16', bitIndex: 16, expectOn: true },
] as const

const actuatorStatusText = computed<string>(() => {
  const raw = robotStatusRaw.value.actuator_status
  return typeof raw === 'string' ? raw.trim() : ''
})

type LiveTaskTone = 'running' | 'warning' | 'danger' | 'manual' | 'paused' | 'idle' | 'muted'
const liveRunningTask = computed<{
  state: string
  label: string
  detail: string
  tone: LiveTaskTone
}>(() => {
  if (props.robot?.online_state !== 'ONLINE') {
    return {
      state: 'OFFLINE',
      label: '车辆离线待连',
      detail: '等待车辆上线并回传状态',
      tone: 'muted',
    }
  }
  const rs = robotStatusRaw.value
  const rawState = typeof rs.current_task_state === 'string' ? rs.current_task_state.trim() : ''
  const rawLabel = typeof rs.current_task_label === 'string' ? rs.current_task_label.trim() : ''
  const rawDetail = typeof rs.current_task_detail === 'string' ? rs.current_task_detail.trim() : ''
  if (rawState && rawLabel) {
    let tone: LiveTaskTone = 'idle'
    if (rawState === 'ESTOP' || rawState === 'OBSTACLE_TAKEOVER' || rawState === 'ACTUATOR_PAUSED') tone = 'danger'
    else if (rawState === 'OBSTACLE_WAIT') tone = 'warning'
    else if (rawState === 'RC_MANUAL' || rawState === 'CLOUD_MANUAL') tone = 'manual'
    else if (
      rawState === 'PATROL' ||
      rawState === 'HOMING' ||
      rawState === 'SPOT_RETURN' ||
      rawState === 'NAV_SLOT' ||
      rawState === 'ACTUATOR'
    ) {
      tone = 'running'
    } else if (rawState === 'PAUSED') tone = 'paused'
    else if (rawState === 'OFFLINE_STANDBY') tone = 'muted'
    return {
      state: rawState,
      label: rawLabel,
      detail: rawDetail || rawLabel,
      tone,
    }
  }
  if (!isVehicleStarted.value) {
    return {
      state: 'OFFLINE_STANDBY',
      label: '车辆未启动',
      detail: '底盘与导航未启动，点击「启动车辆」后可执行任务',
      tone: 'muted',
    }
  }
  if (chassisMode.value === 'MANUAL') {
    return {
      state: 'RC_MANUAL',
      label: chassisRcOverride.value ? '手柄手动接管' : '底盘手动模式',
      detail: '当前为物理遥控器/手动模式，自动任务暂停',
      tone: 'manual',
    }
  }
  if (actuatorStatusText.value && !['空闲', '已停止'].includes(actuatorStatusText.value)) {
    return {
      state: 'ACTUATOR',
      label: '防火机构动作中',
      detail: actuatorStatusText.value,
      tone: 'running',
    }
  }
  if (props.activeTask) {
    const tLabel = taskTypeLabel(props.activeTask.type)
    return {
      state: 'ACTIVE_TASK',
      label: `${tLabel}执行中`,
      detail: `${tLabel}${props.activeTask.task_code ? ` · ${props.activeTask.task_code}` : ''}`,
      tone: 'running',
    }
  }
  return {
    state: 'IDLE',
    label: '待命空闲',
    detail: '车辆已启动，等待下发巡检或定点指令',
    tone: 'idle',
  }
})

function isLimitTriggered(bitIndex: number): boolean {
  return Boolean(ioInputBits.value & (1 << (bitIndex - 1)))
}

// ==================== 顶部预留告警横幅（火情 / 烟雾高温 / 遇障接管 / 障碍距离 / 8路舵轮故障，永不遮挡画面或按钮） ====================
const dismissedBannerKeys = ref<Set<string>>(new Set())

const obstacleBlockedSinceMs = ref<number | null>(null)
const obstacleBlockedSec = ref(0)
let obstacleDurationTimer = 0
const SUSTAINED_OBSTACLE_TAKEOVER_S = 15

const obstacleBlockedNow = computed(() => pathStopState.value || obstacleDistanceM.value != null)
watch(
  obstacleBlockedNow,
  (blocked) => {
    window.clearInterval(obstacleDurationTimer)
    obstacleDurationTimer = 0
    if (blocked) {
      const started = obstacleBlockedSinceMs.value ?? Date.now()
      obstacleBlockedSinceMs.value = started
      obstacleBlockedSec.value = Math.max(0, Math.floor((Date.now() - started) / 1000))
      obstacleDurationTimer = window.setInterval(() => {
        if (obstacleBlockedSinceMs.value != null) {
          obstacleBlockedSec.value = Math.max(0, Math.floor((Date.now() - obstacleBlockedSinceMs.value) / 1000))
        }
      }, 1000)
    } else {
      obstacleBlockedSinceMs.value = null
      obstacleBlockedSec.value = 0
    }
  },
  { immediate: true },
)

const sustainedObstacleTakeover = computed(
  () => obstacleTakeover.value || (obstacleBlockedNow.value && obstacleBlockedSec.value >= SUSTAINED_OBSTACLE_TAKEOVER_S),
)

// 告警条件清除后自动复位收起记录，确保下一次出现障碍物或告警时必然再次弹出
watch(
  [
    sustainedObstacleTakeover,
    obstacleBlockedNow,
    rearObstacleBlockedNow,
    () => liveSmogAlarm.value || (liveThermalTemp.value != null && liveThermalTemp.value >= 65),
    () => activeWheelFaults.value.length > 0,
    chassisRcOverride,
  ],
  ([takeover, obsActive, rearObsActive, liveFire, hasWheelFault, rcOverride]) => {
    const next = new Set(dismissedBannerKeys.value)
    let changed = false
    if (!takeover && next.delete('obstacle:takeover')) changed = true
    if (!obsActive) {
      if (next.delete('obstacle:stop')) changed = true
      if (next.delete('obstacle:near')) changed = true
    }
    if (!rearObsActive && next.delete('obstacle:rear')) changed = true
    if (!liveFire && next.delete('live:fire')) changed = true
    if (!hasWheelFault && next.delete('wheel:fault')) changed = true
    if (!rcOverride && next.delete('chassis:rc')) changed = true
    if (changed) dismissedBannerKeys.value = next
  },
)

const activeAlertAlarm = computed(
  () =>
    props.alarms.find(
      (a) =>
        !['RESOLVED', 'CLOSED', 'DISMISSED'].includes(String(a.state || '').toUpperCase()) &&
        !dismissedBannerKeys.value.has(`alarm:${a.id}`),
    ) ?? null,
)

const activeWarningBanner = computed(() => {
  if (activeAlertAlarm.value) {
    const a = activeAlertAlarm.value
    const slotText = a.reported_slot_code
      ? `${a.reported_slot_code.replace(/^A-/i, '')} 号车位`
      : a.location_state || '待核实'
    return {
      key: `alarm:${a.id}`,
      severity: 'critical' as const,
      badge: '⚠ 现场火警',
      title: a.fire_type || '消防预警',
      meta: `编号 ${a.event_code} · 位置：${slotText} · ${(a.last_seen_at || '').slice(11, 19)}`,
      actionLabel: '定位与查看',
      kind: 'alarm' as const,
      alarm: a,
    }
  }
  if (
    (liveSmogAlarm.value || (liveThermalTemp.value != null && liveThermalTemp.value >= 65)) &&
    !dismissedBannerKeys.value.has('live:fire')
  ) {
    const isCritical = liveSmogAlarm.value || (liveThermalTemp.value != null && liveThermalTemp.value >= 90)
    return {
      key: 'live:fire',
      severity: (isCritical ? 'critical' : 'danger') as 'critical' | 'danger',
      badge: liveSmogAlarm.value ? '⚠ 烟雾火警' : '⚠ 高温预警',
      title: liveSmogAlarm.value
        ? '烟雾传感器触发火情报警'
        : `热成像检测到高温 ${liveThermalTemp.value?.toFixed(1)} °C`,
      meta: '请立即核查右侧红外/RGB 画面并确认是否需要展开防火布',
      actionLabel: '查看告警',
      kind: 'alarm' as const,
      alarm: null,
    }
  }
  if (sustainedObstacleTakeover.value && !dismissedBannerKeys.value.has('obstacle:takeover')) {
    const dist = obstacleDistanceM.value != null ? `${obstacleDistanceM.value.toFixed(2)} m` : '近距'
    const rearPart = rearObstacleDistanceM.value != null ? ` · 后方障碍 ${rearObstacleDistanceM.value.toFixed(2)} m` : ''
    const durText = obstacleBlockedSec.value > 0 ? `已持续阻挡 ${obstacleBlockedSec.value}s · ` : ''
    return {
      key: 'obstacle:takeover',
      severity: 'critical' as const,
      badge: '⚠ 长时间阻挡',
      title: '长时间阻挡，请求接管',
      meta: `${durText}前方最近障碍 ${dist}${rearPart} · 请人工接管或在 ROS 模式下遥控避让`,
      actionLabel: isVehicleStarted.value ? '打开手动遥控' : '查看告警',
      kind: (isVehicleStarted.value ? 'obstacle' : 'alarm') as 'obstacle' | 'alarm',
      alarm: null,
    }
  }
  if (obstacleBlockedNow.value) {
    const isStopped = pathStopState.value || (obstacleDistanceM.value != null && obstacleDistanceM.value <= 2.0)
    const key = isStopped ? 'obstacle:stop' : 'obstacle:near'
    if (!dismissedBannerKeys.value.has(key)) {
      const dist = obstacleDistanceM.value != null ? `${obstacleDistanceM.value.toFixed(2)} m` : '近距'
      const rearPart = rearObstacleDistanceM.value != null ? ` / 后方 ${rearObstacleDistanceM.value.toFixed(2)} m` : ''
      const durText = obstacleBlockedSec.value > 0 ? `已阻挡 ${obstacleBlockedSec.value}s · ` : ''
      return {
        key,
        severity: (isStopped ? 'danger' : 'warning') as 'danger' | 'warning',
        badge: rearObstacleDistanceM.value != null ? '⚠ 前后障碍' : '⚠ 前方障碍',
        title:
          rearObstacleDistanceM.value != null
            ? `前后方均有障碍阻挡（前方 ${dist}${rearPart}）`
            : obstacleDistanceM.value != null
              ? `前方有障碍阻挡（距离 ${dist}）`
              : '前方有障碍阻挡，车辆已遇障停车',
        meta: `${durText}当前策略：遇障停车 · 持续阻挡超过 ${SUSTAINED_OBSTACLE_TAKEOVER_S}s 将自动升级为请求接管`,
        actionLabel: isVehicleStarted.value ? '打开手动遥控' : '查看告警',
        kind: (isVehicleStarted.value ? 'obstacle' : 'alarm') as 'obstacle' | 'alarm',
        alarm: null,
      }
    }
  }
  if (rearObstacleBlockedNow.value && !dismissedBannerKeys.value.has('obstacle:rear')) {
    const rearDist = `${rearObstacleDistanceM.value!.toFixed(2)} m`
    const isClose = rearObstacleDistanceM.value! <= 2.0
    return {
      key: 'obstacle:rear',
      severity: (isClose ? 'danger' : 'warning') as 'danger' | 'warning',
      badge: '⚠ 后方障碍',
      title: `后方检测到障碍物（距离 ${rearDist}）`,
      meta: '尾部雷达监测（车后 6.0 m / ±0.75 m）· 倒车或横移前请确认后方安全',
      actionLabel: isVehicleStarted.value ? '打开手动遥控' : '查看告警',
      kind: (isVehicleStarted.value ? 'obstacle' : 'alarm') as 'obstacle' | 'alarm',
      alarm: null,
    }
  }
  if (activeWheelFaults.value.length > 0 && !dismissedBannerKeys.value.has('wheel:fault')) {
    const summary = activeWheelFaults.value
      .slice(0, 3)
      .map((f) => `${f.channel}(0x${f.code.toString(16).toUpperCase()})`)
      .join('、')
    return {
      key: 'wheel:fault',
      severity: 'danger' as const,
      badge: '⚠ 舵轮故障',
      title: `检测到 ${activeWheelFaults.value.length} 路舵轮故障码`,
      meta: `${summary} · 寄存器 4x324~4x331`,
      actionLabel: '查看机构状态',
      kind: 'wheel' as const,
      alarm: null,
    }
  }
  if (chassisRcOverride.value && !dismissedBannerKeys.value.has('chassis:rc')) {
    return {
      key: 'chassis:rc',
      severity: 'warning' as const,
      badge: '⚠ 遥控接管',
      title: '检测到现场遥控器强制切换，底盘当前处于手动模式',
      meta: '自动导航与云端速度指令已暂停；如需云端接管请先将遥控器归位并切回 ROS 自动 (0x0190=3)',
      actionLabel: '查看底盘模式',
      kind: 'obstacle' as const,
      alarm: null,
    }
  }
  return null
})

function handleBannerPrimaryAction(): void {
  const b = activeWarningBanner.value
  if (!b) return
  if (b.kind === 'alarm') {
    if (b.alarm) {
      const clean = String(b.alarm.reported_slot_code || '').replace(/^A-/i, '')
      if (clean && slotOptions.value.some((s) => s.code === clean)) {
        emit('update:selectedSlotCode', clean)
        emit('toast', `已定位告警车位 ${clean} 号`)
      }
    }
    void switchLeftTab('alarms')
  } else if (b.kind === 'obstacle') {
    void switchLeftTab('manual')
  } else {
    void switchLeftTab('mechanisms')
  }
}

function dismissWarningBanner(key: string): void {
  const next = new Set(dismissedBannerKeys.value)
  next.add(key)
  if (key === 'obstacle:takeover') {
    next.add('obstacle:stop')
    next.add('obstacle:near')
  }
  dismissedBannerKeys.value = next
}

// ==================== 左下任务与拓展控制区（刷新保持当前页签与已确认授权，不跳转首页、不重复弹窗） ====================
const OP_TAB_STORAGE_KEY = 'firebot:op-left-tab'
const OP_CONFIRMED_TABS_KEY = 'firebot:op-confirmed-tabs'
const VALID_LEFT_TABS: LeftPanelTab[] = ['logs', 'schedules', 'alarms', 'manual', 'mechanisms']

function readStoredLeftTab(): LeftPanelTab {
  if (typeof window === 'undefined') return 'logs'
  try {
    const raw = window.sessionStorage.getItem(OP_TAB_STORAGE_KEY)
    return VALID_LEFT_TABS.includes(raw as LeftPanelTab) ? (raw as LeftPanelTab) : 'logs'
  } catch {
    return 'logs'
  }
}

function writeStoredLeftTab(tab: LeftPanelTab): void {
  if (typeof window === 'undefined') return
  try {
    window.sessionStorage.setItem(OP_TAB_STORAGE_KEY, tab)
  } catch {
    /* ignore */
  }
}

function readConfirmedControlTabs(): Set<'manual' | 'mechanisms'> {
  if (typeof window === 'undefined') return new Set()
  try {
    const raw = window.sessionStorage.getItem(OP_CONFIRMED_TABS_KEY)
    if (!raw) return new Set()
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return new Set()
    return new Set(parsed.filter((v): v is 'manual' | 'mechanisms' => v === 'manual' || v === 'mechanisms'))
  } catch {
    return new Set()
  }
}

function writeConfirmedControlTabs(tabs: Set<'manual' | 'mechanisms'>): void {
  if (typeof window === 'undefined') return
  try {
    window.sessionStorage.setItem(OP_CONFIRMED_TABS_KEY, JSON.stringify([...tabs]))
  } catch {
    /* ignore */
  }
}

const leftPanelTab = ref<LeftPanelTab>(readStoredLeftTab())
const confirmedControlTabs = ref<Set<'manual' | 'mechanisms'>>(readConfirmedControlTabs())
const topbarAlertHostReady = ref(false)

watch(leftPanelTab, (tab) => {
  writeStoredLeftTab(tab)
})

// 仅在车辆真正熄火/离线（或已加载明确未启动遥测）时退出控制页；刷新首帧数据未到达前绝不强制回首页
watch(
  [isVehicleStarted, () => props.robot?.online_state, () => robotStatusRaw.value.vehicle_started, isVehicleStarting],
  ([started, onlineState, rawStarted, starting], [prevStarted]) => {
    if (started) return
    if (leftPanelTab.value !== 'manual' && leftPanelTab.value !== 'mechanisms') return
    if (prevStarted === true) {
      leftPanelTab.value = 'logs'
      return
    }
    if (onlineState === 'ONLINE' && rawStarted === false && !starting) {
      leftPanelTab.value = 'logs'
    }
  },
)

function markControlTabConfirmed(tab: 'manual' | 'mechanisms'): void {
  if (confirmedControlTabs.value.has(tab)) return
  const next = new Set(confirmedControlTabs.value)
  next.add(tab)
  confirmedControlTabs.value = next
  writeConfirmedControlTabs(next)
}

function clearConfirmedControlTabs(): void {
  confirmedControlTabs.value = new Set()
  writeConfirmedControlTabs(confirmedControlTabs.value)
}

async function switchLeftTab(next: LeftPanelTab): Promise<void> {
  if (next === leftPanelTab.value) return
  if (next === 'manual' && hasActiveMechanismMotion.value) {
    emit('toast', '执行机构正在动作中，安全联锁禁止切换手动遥控，请先停止机构')
    return
  }
  if (next === 'manual' || next === 'mechanisms') {
    if (!isVehicleStarted.value) {
      emit('toast', `请先启动车辆后再进入${next === 'manual' ? '手动遥控' : '机构详情'}`)
      return
    }
    if (!confirmedControlTabs.value.has(next)) {
      const outcome = await confirmDangerousAction(
        next === 'mechanisms'
          ? {
              action: 'ENTER_MECHANISM_CONTROL',
              title: '进入机构控制详情确认',
              riskLevel: 'DANGEROUS',
              label: '进入机构控制详情',
              targetName: props.robot?.vehicle_id || '当前消防车',
              robotId: props.robot?.vehicle_id,
              category: 'DEVICE',
              consequences: [
                '进入后可直接控制防火罩联动、前后升降、钢丝绳、左右门、伸缩架与水阀。',
                '机构操作期间系统将自动启用移动安全联锁，禁止车辆行驶；本次会话内刷新页面不会重复弹窗。',
              ],
              confirmText: '确认进入机构控制',
            }
          : {
              action: 'ENTER_MANUAL_CONTROL',
              title: '进入全向手动遥控确认',
              riskLevel: 'DANGEROUS',
              label: '进入全向手动遥控',
              targetName: props.robot?.vehicle_id || '当前消防车',
              robotId: props.robot?.vehicle_id,
              category: 'SAFETY',
              consequences: [
                '进入后可通过方向按键直接遥控车辆前进、后退、左右横移与原地旋转。',
                '操作前请结合右侧视频与前后障碍提示确认车周安全，进入后自动切换底盘至 ROS 模式(3)。',
              ],
              confirmText: '确认进入手动遥控',
            },
      )
      if (!outcome.confirmed) return
      if (!isVehicleStarted.value) {
        emit('toast', '车辆已关闭，已取消进入控制界面')
        return
      }
      markControlTabConfirmed(next)
    }
  }
  leftPanelTab.value = next
  if (next === 'manual') {
    ensureManualVideoStreams()
    // 点击打开手动遥控后，自动切换底盘至云端可遥控模式（ROS 模式 3）
    if (chassisMode.value !== 'ROS_AUTO') {
      setChassisMode('ROS_AUTO')
    }
  }
  trackUiClick(next === 'manual' ? 'OPEN_MANUAL_CONTROL' : 'SWITCH_LEFT_PANEL_TAB', {
    target: next,
    label:
      next === 'manual'
        ? '打开左侧全向手动遥控器'
        : next === 'mechanisms'
          ? '打开车端执行机构与限位详情'
          : `切换任务区：${next}`,
    category: next === 'manual' ? 'SAFETY' : 'SYSTEM',
    riskLevel: next === 'manual' ? 'WARNING' : 'INFO',
    robotId: props.robot?.vehicle_id,
  })
}

const R002_MECHANISMS: R002MechanismSpec[] = [
  {
    id: 'lift',
    serverGroupKey: 'lift',
    label: '前后升降',
    modbusRange: '0x019B / 0x019C',
    note: '到达上限 In2 / 下限 In1 自动停机并锁定同向按钮',
    limits: [
      { key: 'in2', label: '上限 In2', bitIndex: 2 },
      { key: 'in1', label: '下限 In1', bitIndex: 1 },
    ],
    actions: [
      { key: 'lift_up', label: '上升', runningLabel: '上升中', reg: '0x019B=1', regs: [[0x019b, 1]], kind: 'run', limitBitIndex: 2, limitBlockedLabel: '已到上限' },
      { key: 'lift_stop', label: '停止', reg: '0x019B/C=2', regs: [[0x019b, 2], [0x019c, 2]], kind: 'stop' },
      { key: 'lift_down', label: '下降', runningLabel: '下降中', reg: '0x019C=1', regs: [[0x019c, 1]], kind: 'run', limitBitIndex: 1, limitBlockedLabel: '已到下限' },
    ],
  },
  {
    id: 'winch',
    serverGroupKey: 'winch',
    label: '钢丝绳',
    modbusRange: '0x0198 / 0x0199',
    note: '到达放限 In8 / 收限 In7 自动停机并锁定同向按钮',
    limits: [
      { key: 'in8', label: '放限 In8', bitIndex: 8 },
      { key: 'in7', label: '收限 In7', bitIndex: 7 },
    ],
    actions: [
      { key: 'winch_release', label: '放绳 (In8)', runningLabel: '放绳中', reg: '0x0198=1', regs: [[0x0198, 1]], kind: 'run', limitBitIndex: 8, limitBlockedLabel: '已到放限' },
      { key: 'winch_stop', label: '停止', reg: '0x0198/9=2', regs: [[0x0198, 2], [0x0199, 2]], kind: 'stop' },
      { key: 'winch_pull', label: '收绳 (In7)', runningLabel: '收绳中', reg: '0x0199=1', regs: [[0x0199, 1]], kind: 'run', limitBitIndex: 7, limitBlockedLabel: '已到收限' },
    ],
  },
  {
    id: 'doors',
    serverGroupKey: 'door',
    label: '左右门',
    modbusRange: '0x019D / 0x019E',
    note: '6s 定时自动停机；触发限位时自动锁定同向按钮',
    limits: [
      { key: 'in6', label: '门开 In6', bitIndex: 6 },
      { key: 'in5', label: '门闭 In5', bitIndex: 5 },
    ],
    actions: [
      { key: 'doors_open', label: '开门 (6s)', runningLabel: '开门中', reg: '0x019D=1', regs: [[0x019d, 1]], kind: 'run', limitBitIndex: 6, limitBlockedLabel: '已门开', timedAutoClearMs: 6500 },
      { key: 'doors_stop', label: '停止', reg: '0x019D/E=2', regs: [[0x019d, 2], [0x019e, 2]], kind: 'stop' },
      { key: 'doors_close', label: '关门 (6s)', runningLabel: '关门中', reg: '0x019E=1', regs: [[0x019e, 1]], kind: 'run', limitBitIndex: 5, limitBlockedLabel: '已门闭', timedAutoClearMs: 6500 },
    ],
  },
  {
    id: 'frame',
    serverGroupKey: 'frame',
    label: '伸缩架',
    modbusRange: '0x0196 / 0x0197',
    note: '到达前限 In16 / 后限 In15 自动停机并锁定同向按钮',
    limits: [
      { key: 'in16', label: '前限 In16', bitIndex: 16 },
      { key: 'in15', label: '后限 In15', bitIndex: 15 },
    ],
    actions: [
      { key: 'frame_extend', label: '伸出', runningLabel: '伸出中', reg: '0x0196=1', regs: [[0x0196, 1]], kind: 'run', limitBitIndex: 16, limitBlockedLabel: '已到前限' },
      { key: 'frame_stop', label: '停止', reg: '0x0196/7=2', regs: [[0x0196, 2], [0x0197, 2]], kind: 'stop' },
      { key: 'frame_retract', label: '收回', runningLabel: '收回中', reg: '0x0197=1', regs: [[0x0197, 1]], kind: 'run', limitBitIndex: 15, limitBlockedLabel: '已到后限' },
    ],
  },
  {
    id: 'water_valve',
    serverGroupKey: 'valve',
    label: '水阀',
    modbusRange: '0x019A',
    note: '喷淋开关（1=水阀开 / 2=水阀关）',
    limits: [],
    actions: [
      { key: 'valve_open', label: '打开水阀', runningLabel: '水阀开', reg: '0x019A=1', regs: [[0x019a, 1]], kind: 'run' },
      { key: 'valve_close', label: '关闭水阀', runningLabel: '水阀关', reg: '0x019A=2', regs: [[0x019a, 2]], kind: 'stop' },
    ],
  },
]

const shieldActions = computed(() =>
  [
    { action: 'fire_shield_open', label: '一键展开' },
    { action: 'fire_shield_stop', label: '停止' },
  ].map((item) => ({ ...item, state: props.actionState(item.action) })),
)

const mechanismControlsAllowed = computed(
  () =>
    isVehicleStarted.value &&
    !props.motionFrozen &&
    (Boolean(shieldActions.value[0]?.state.allowed) ||
      Boolean(props.robot?.supported_commands?.includes('mechanism_regs'))),
)

// ==================== 机构防连点 + 混合点击串行节拍队列 + 限位自动灰锁 ====================
const MECH_SAME_CLICK_COOLDOWN_MS = 1200
const MECH_REVERSE_COOLDOWN_MS = 950
const MECH_BUS_PACE_MS = 450

interface QueuedMechCommand {
  mechId: R002MechanismSpec['id']
  actionKey: string
  label: string
  reg: string
  regs: Array<[number, number]>
}

const mechLastDispatchedAt = new Map<string, number>()
const mechGroupLastRun = reactive<Record<string, { key: string; at: number }>>({})
const mechActiveRunKeys = reactive<Record<string, string>>({})
const mechLocalAutoClearTimers = new Map<string, number>()
const mechPendingQueue = ref<QueuedMechCommand[]>([])
const localWaterValveOpen = ref<boolean | null>(null)
let mechQueueTimer = 0
let mechLastBusDispatchAt = 0

const serverActiveMechGroups = computed<Record<string, string>>(() => {
  const raw = robotStatusRaw.value.active_mechanism_groups
  if (!raw || typeof raw !== 'object') return {}
  return raw as Record<string, string>
})

const waterValveOpen = computed<boolean>(() => {
  const raw = robotStatusRaw.value.water_valve_open
  if (typeof raw === 'boolean') return raw
  return localWaterValveOpen.value === true
})

watch(
  () => robotStatusRaw.value.water_valve_open,
  (val) => {
    if (typeof val === 'boolean') {
      localWaterValveOpen.value = val
    }
  },
)

function getServerGroupActiveText(mech: R002MechanismSpec): string {
  const raw = serverActiveMechGroups.value[mech.serverGroupKey] ?? serverActiveMechGroups.value[mech.id]
  if (typeof raw !== 'string') return ''
  return raw.trim()
}

function normalizeServerActionText(mech: R002MechanismSpec, raw: string): string {
  if (!raw) return ''
  if (mech.id === 'lift') {
    if (raw.includes('上升') || raw.includes('上限') || raw.includes('In2')) return '上升中'
    if (raw.includes('下降') || raw.includes('下限') || raw.includes('In1')) return '下降中'
  }
  if (mech.id === 'winch') {
    if (raw.includes('放绳') || raw.includes('放限') || raw.includes('In8')) return '放绳中'
    if (raw.includes('收绳') || raw.includes('收限') || raw.includes('In7')) return '收绳中'
  }
  if (mech.id === 'doors') {
    if (raw.includes('开门') || raw.includes('门开') || raw.includes('In6')) return '开门中'
    if (raw.includes('关门') || raw.includes('门闭') || raw.includes('In5')) return '关门中'
  }
  if (mech.id === 'frame') {
    if (raw.includes('伸出') || raw.includes('前限') || raw.includes('In16')) return '伸出中'
    if (raw.includes('收回') || raw.includes('后限') || raw.includes('In15')) return '收回中'
  }
  return raw
}

interface MechanismLiveBadge {
  text: string
  tone: 'moving' | 'valve-open' | 'valve-closed' | 'limit' | 'queued' | 'idle'
  active: boolean
}

function getMechanismLiveBadge(mech: R002MechanismSpec): MechanismLiveBadge {
  // 水阀专用：直接清晰显示「水阀开」或「水阀关」，绝不显示“水阀状态”
  if (mech.id === 'water_valve') {
    return waterValveOpen.value
      ? { text: '水阀开', tone: 'valve-open', active: true }
      : { text: '水阀关', tone: 'valve-closed', active: false }
  }
  const serverRaw = getServerGroupActiveText(mech)
  if (serverRaw) {
    return {
      text: normalizeServerActionText(mech, serverRaw),
      tone: 'moving',
      active: true,
    }
  }
  const localKey = mechActiveRunKeys[mech.id]
  if (localKey) {
    const act = mech.actions.find((a) => a.key === localKey)
    if (act && !isMechanismActionAtLimit(act)) {
      return {
        text: act.runningLabel || `${act.label}中`,
        tone: 'moving',
        active: true,
      }
    }
  }
  if (mechPendingQueue.value.some((q) => q.mechId === mech.id)) {
    return { text: '排队等待', tone: 'queued', active: false }
  }
  for (const act of mech.actions) {
    if (act.kind === 'run' && act.limitBitIndex != null && isLimitTriggered(act.limitBitIndex)) {
      return {
        text: act.limitBlockedLabel || '已到限位',
        tone: 'limit',
        active: false,
      }
    }
  }
  return { text: '已停止', tone: 'idle', active: false }
}

// 执行机构运行态检测 + 移动安全联锁（在控制机构操作中或机构动作中，严禁执行车辆移动）
const hasActiveMechanismMotion = computed<boolean>(
  () =>
    blanketSequence.value?.state === 'RUNNING' ||
    Object.keys(serverActiveMechGroups.value).length > 0 ||
    Object.keys(mechActiveRunKeys).some((k) => k !== 'water_valve'),
)

const isVehicleMotionLockedByMechanism = computed<boolean>(
  () => leftPanelTab.value === 'mechanisms' || hasActiveMechanismMotion.value,
)

function blockMotionIfMechanismActive(actionName: string): boolean {
  if (!isVehicleMotionLockedByMechanism.value) return false
  emit('toast', `控制机构操作中，安全联锁禁止执行「${actionName}」；请先停止机构并退出机构控制`)
  return true
}

function scheduleLocalMechAutoClear(mechId: string, ms?: number): void {
  const prev = mechLocalAutoClearTimers.get(mechId)
  if (prev) {
    window.clearTimeout(prev)
    mechLocalAutoClearTimers.delete(mechId)
  }
  if (!ms || ms <= 0) return
  const tid = window.setTimeout(() => {
    delete mechActiveRunKeys[mechId]
    mechLocalAutoClearTimers.delete(mechId)
  }, ms)
  mechLocalAutoClearTimers.set(mechId, tid)
}

watch(
  () => [ioInputBits.value, serverActiveMechGroups.value],
  () => {
    for (const mech of R002_MECHANISMS) {
      const activeKey = mechActiveRunKeys[mech.id]
      if (!activeKey) continue
      const act = mech.actions.find((a) => a.key === activeKey)
      if (act?.limitBitIndex != null && isLimitTriggered(act.limitBitIndex)) {
        delete mechActiveRunKeys[mech.id]
        scheduleLocalMechAutoClear(mech.id)
      }
    }
  },
)

function isMechanismActionAtLimit(act: R002MechanismAction): boolean {
  if (act.kind === 'stop' || act.limitBitIndex == null) return false
  return isLimitTriggered(act.limitBitIndex)
}

function isMechanismActionDisabled(_mech: R002MechanismSpec, act: R002MechanismAction): boolean {
  if (!isVehicleStarted.value || props.motionFrozen) return true
  if (act.kind === 'stop') return false
  if (!mechanismControlsAllowed.value) return true
  return isMechanismActionAtLimit(act)
}

function isMechanismActionRunning(mech: R002MechanismSpec, act: R002MechanismAction): boolean {
  if (mech.id === 'water_valve') {
    return act.key === 'valve_open' ? waterValveOpen.value : !waterValveOpen.value
  }
  if (act.kind === 'stop') return false
  const serverText = normalizeServerActionText(mech, getServerGroupActiveText(mech))
  if (serverText && act.runningLabel && serverText === act.runningLabel) return true
  return mechActiveRunKeys[mech.id] === act.key && !isMechanismActionAtLimit(act)
}

function isMechanismActionQueued(act: R002MechanismAction): boolean {
  return mechPendingQueue.value.some((item) => item.actionKey === act.key)
}

function clearMechQueueForGroup(mechId?: string): void {
  if (!mechId) {
    mechPendingQueue.value = []
    window.clearTimeout(mechQueueTimer)
    mechQueueTimer = 0
    for (const tid of mechLocalAutoClearTimers.values()) window.clearTimeout(tid)
    mechLocalAutoClearTimers.clear()
    for (const key of Object.keys(mechActiveRunKeys)) delete mechActiveRunKeys[key]
    return
  }
  mechPendingQueue.value = mechPendingQueue.value.filter((item) => item.mechId !== mechId)
  scheduleLocalMechAutoClear(mechId)
  delete mechActiveRunKeys[mechId]
}

function dispatchMechanismNow(item: QueuedMechCommand): void {
  mechLastBusDispatchAt = Date.now()
  mechLastDispatchedAt.set(item.actionKey, mechLastBusDispatchAt)
  if (item.actionKey === 'valve_open') localWaterValveOpen.value = true
  else if (item.actionKey === 'valve_close') localWaterValveOpen.value = false
  const mech = R002_MECHANISMS.find((m) => m.id === item.mechId)
  const act = mech?.actions.find((a) => a.key === item.actionKey)
  if (act?.timedAutoClearMs) {
    scheduleLocalMechAutoClear(item.mechId, act.timedAutoClearMs)
  }
  trackUiClick(`MECH_${item.actionKey.toUpperCase()}`, {
    target: `${props.robot?.vehicle_id || 'R002'} (${item.reg})`,
    label: item.label,
    category: 'DEVICE',
    riskLevel: 'DANGEROUS',
    robotId: props.robot?.vehicle_id,
    detail: { modbus_reg: item.reg, regs: JSON.stringify(item.regs) },
  })
  emit('mechanismRegs', { label: item.label, regs: item.regs })
}

function drainMechQueue(): void {
  if (mechPendingQueue.value.length === 0) return
  const elapsed = Date.now() - mechLastBusDispatchAt
  if (elapsed < MECH_BUS_PACE_MS) {
    window.clearTimeout(mechQueueTimer)
    mechQueueTimer = window.setTimeout(drainMechQueue, MECH_BUS_PACE_MS - elapsed)
    return
  }
  const next = mechPendingQueue.value.shift()
  if (!next) return
  if (next.mechId !== 'water_valve') {
    mechActiveRunKeys[next.mechId] = next.actionKey
  }
  dispatchMechanismNow(next)
  if (mechPendingQueue.value.length > 0) {
    window.clearTimeout(mechQueueTimer)
    mechQueueTimer = window.setTimeout(drainMechQueue, MECH_BUS_PACE_MS)
  }
}

function onMechanismAction(mech: R002MechanismSpec, action: R002MechanismAction): void {
  if (!isVehicleStarted.value) {
    emit('toast', '请先启动车辆后再操作执行机构')
    return
  }
  const now = Date.now()
  const label = `${mech.label} · ${action.label}`

  // 1) 停止类指令拥有最高抢占权：立即清空该组待发队列并零延迟发送停机
  if (action.kind === 'stop') {
    clearMechQueueForGroup(mech.id)
    delete mechGroupLastRun[mech.id]
    dispatchMechanismNow({
      mechId: mech.id,
      actionKey: action.key,
      label,
      reg: action.reg,
      regs: action.regs,
    })
    return
  }

  // 2) 限位已到达：硬拦截防重复冲顶/反卷
  if (isMechanismActionAtLimit(action)) {
    emit('toast', `${mech.label}已到达${action.limitBlockedLabel || '限位'}，自动锁定防误触`)
    return
  }

  // 3) 同动作防连点去重（1.2s 内重复点击拦截）
  const lastSameAt = mechLastDispatchedAt.get(action.key) || 0
  if (now - lastSameAt < MECH_SAME_CLICK_COOLDOWN_MS || isMechanismActionQueued(action)) {
    emit('toast', `${label} 已在下发/排队中，防重复点击已自动拦截`)
    return
  }

  // 4) 同组正反转混点保护（如正在上升突点下降）：清除同组旧排队并保护换向冷却
  const prevRun = mechGroupLastRun[mech.id]
  const isReverseSwitch = Boolean(prevRun && prevRun.key !== action.key && now - prevRun.at < MECH_REVERSE_COOLDOWN_MS)
  if (isReverseSwitch) {
    emit('toast', `${mech.label} 正在换向保护中，请稍候 1 秒后再切换反向动作`)
    return
  }

  mechPendingQueue.value = mechPendingQueue.value.filter((q) => q.mechId !== mech.id)
  mechGroupLastRun[mech.id] = { key: action.key, at: now }

  const cmdItem: QueuedMechCommand = {
    mechId: mech.id,
    actionKey: action.key,
    label,
    reg: action.reg,
    regs: action.regs,
  }

  // 5) 跨组混点串行节拍队列：若 450ms 内刚发过其他机构指令，自动排队平滑送达 485 总线
  if (now - mechLastBusDispatchAt < MECH_BUS_PACE_MS || mechPendingQueue.value.length > 0) {
    mechPendingQueue.value.push(cmdItem)
    emit('toast', `${label} 已加入 485 串行防冲突队列（排队第 ${mechPendingQueue.value.length} 项）`)
    drainMechQueue()
    return
  }

  if (mech.id !== 'water_valve') {
    mechActiveRunKeys[mech.id] = action.key
  }
  dispatchMechanismNow(cmdItem)
}

function onMechFireBlanketDeploy(): void {
  if (!isVehicleStarted.value) {
    emit('toast', '请先启动车辆后再操作防火布')
    return
  }
  clearMechQueueForGroup()
  trackUiClick('FIRE_BLANKET_DEPLOY', {
    target: props.robot?.vehicle_id || '当前消防车',
    label: '一键展开防火布（机构详情）',
    category: 'DEVICE',
    riskLevel: 'CRITICAL',
    robotId: props.robot?.vehicle_id,
  })
  emit('fireBlanketDeploy')
}

function onMechFireBlanketStop(): void {
  if (!isVehicleStarted.value) {
    emit('toast', '请先启动车辆后再停止机构')
    return
  }
  clearMechQueueForGroup()
  localWaterValveOpen.value = false
  trackUiClick('FIRE_BLANKET_STOP', {
    target: props.robot?.vehicle_id || '当前消防车',
    label: '机构全部急停',
    category: 'SAFETY',
    riskLevel: 'DANGEROUS',
    robotId: props.robot?.vehicle_id,
  })
  emit('fireBlanketStop')
}

function onFireBlanketResume(): void {
  clearMechQueueForGroup()
  trackUiClick('FIRE_BLANKET_RESUME', {
    target: props.robot?.vehicle_id || '当前消防车',
    label: '故障已排查·恢复继续展开防火布',
    category: 'DEVICE',
    riskLevel: 'CRITICAL',
    robotId: props.robot?.vehicle_id,
    detail: {
      paused_step: blanketSequence.value?.step_index ?? null,
      fault_code: blanketSequence.value?.fault_code ?? '',
    },
  })
  blanketPauseMinimized.value = true
  emit('fireBlanketResume')
}

function openMechanismsForBlanketFix(): void {
  blanketPauseMinimized.value = true
  void switchLeftTab('mechanisms')
}

// ==================== 左侧美化地图（紧贴比例适配，无多余两侧留白） ====================
const showFixedRoute = ref(false)
const showSlotLabels = ref(true)

const slotOptions = computed<Array<{ id: string; code: string; polygon: Array<{ x: number; y: number }> }>>(() => {
  const sceneSlots = props.sceneView?.scene?.parking_slots
  if (sceneSlots && sceneSlots.length > 0) {
    return sceneSlots.map((s) => ({
      id: s.slot_id,
      code: s.code.replace(/^A-/i, ''),
      polygon: s.polygon,
    }))
  }
  return R002_REGISTERED_52_SLOTS.map((s) => ({
    id: `fallback-${s.code}`,
    code: s.code.replace(/^A-/i, ''),
    polygon: s.polygon,
  }))
})

const selectedSlotId = computed(() => {
  const match = slotOptions.value.find((s) => s.code === props.selectedSlotCode)
  return match?.id ?? null
})

const PREVIEW_W = 3228
const PREVIEW_H = 2912
const PREVIEW_RES = 0.05
const PREVIEW_ORIGIN_X = -46.440819
const PREVIEW_ORIGIN_Y = -43.806923
const PREVIEW_VIEWBOX = '665 445 2306 1975'

function worldToPreviewUv(pt: { x: number; y: number }): { u: number; v: number } {
  const u = (pt.x - PREVIEW_ORIGIN_X) / PREVIEW_RES
  const v = PREVIEW_H - (pt.y - PREVIEW_ORIGIN_Y) / PREVIEW_RES
  return { u, v }
}

const previewSlotPolygons = computed(() =>
  slotOptions.value.map((s) => {
    const uvs = s.polygon.map(worldToPreviewUv)
    const cx = uvs.reduce((acc, p) => acc + p.u, 0) / (uvs.length || 1)
    const cy = uvs.reduce((acc, p) => acc + p.v, 0) / (uvs.length || 1)
    return {
      id: s.id,
      code: s.code,
      points: uvs.map((p) => `${p.u.toFixed(1)},${p.v.toFixed(1)}`).join(' '),
      cx,
      cy,
    }
  }),
)

const previewRobotSprite = computed(() => {
  const rx = props.robot?.x
  const ry = props.robot?.y
  if (typeof rx !== 'number' || typeof ry !== 'number' || !Number.isFinite(rx) || !Number.isFinite(ry)) {
    return null
  }
  const uv = worldToPreviewUv({ x: rx, y: ry })
  const theta = typeof props.robot?.theta === 'number' && Number.isFinite(props.robot.theta) ? props.robot.theta : 0
  // Map UV: +u = +x (right), +v = -y (down). Heading yaw CCW from +x -> SVG clockwise from +u is -yaw; PNG nose faces UP (-v) so +90deg
  const rotDeg = 90 - (theta * 180) / Math.PI
  const w = 1.9 / PREVIEW_RES
  const h = 2.85 / PREVIEW_RES
  return { u: uv.u, v: uv.v, rotDeg, w, h }
})

// ==================== 管理员下发的已授权巡检路径（操作员严格只读选择，跨刷新持久化 + 同步车端运行路线） ====================
const authorizedRoutes = ref<VehiclePatrolRoute[]>([])
const cloudSchedules = ref<VehiclePatrolSchedule[]>([])
const selectedPatrolRouteId = ref('')
const userManuallyPickedRoute = ref(false)

function patrolRouteStorageKey(vid?: string): string {
  return `firebot:op-patrol-route:${vid || props.robot?.vehicle_id || 'default'}`
}

function readStoredPatrolRouteId(vid?: string): string {
  try {
    return window.localStorage.getItem(patrolRouteStorageKey(vid)) || ''
  } catch {
    return ''
  }
}

function writeStoredPatrolRouteId(routeId: string, vid?: string): void {
  try {
    if (routeId) window.localStorage.setItem(patrolRouteStorageKey(vid), routeId)
  } catch {
    /* ignore storage quota/privacy mode */
  }
}

const vehicleActivePatrolRouteNo = computed<number | null>(() => {
  const raw = robotStatusRaw.value.patrol_route_no
  return typeof raw === 'number' && Number.isFinite(raw) && raw > 0 ? Math.trunc(raw) : null
})

const vehiclePatrolRunningOrPaused = computed<boolean>(
  () => robotStatusRaw.value.patrol_running === true || robotStatusRaw.value.patrol_paused === true,
)

function resolvePreferredPatrolRouteId(enabledRoutes: VehiclePatrolRoute[], vid?: string): string {
  if (!enabledRoutes.length) return ''
  // 1) 若车端正在巡逻或暂停于某条路线，优先对齐车端真实路线
  if (vehiclePatrolRunningOrPaused.value && vehicleActivePatrolRouteNo.value != null) {
    const liveMatch = enabledRoutes.find((r) => r.route_no === vehicleActivePatrolRouteNo.value)
    if (liveMatch) return liveMatch.id
  }
  // 2) 若当前页面已有合法选中路线，保留当前选择
  if (selectedPatrolRouteId.value && enabledRoutes.some((r) => r.id === selectedPatrolRouteId.value)) {
    return selectedPatrolRouteId.value
  }
  // 3) 恢复浏览器持久化记录（刷新页面不再回退为路线 1）
  const storedId = readStoredPatrolRouteId(vid)
  if (storedId) {
    const storedMatch = enabledRoutes.find((r) => r.id === storedId)
    if (storedMatch) return storedMatch.id
  }
  // 4) 对齐车端 patrol_route.json 记录的最近使用路线
  if (vehicleActivePatrolRouteNo.value != null) {
    const vehicleMatch = enabledRoutes.find((r) => r.route_no === vehicleActivePatrolRouteNo.value)
    if (vehicleMatch) return vehicleMatch.id
  }
  // 5) 兜底使用第一条已授权路线
  return enabledRoutes[0].id
}

const selectedPatrolRoute = computed<VehiclePatrolRoute | null>(() => {
  if (!authorizedRoutes.value.length) return null
  return (
    authorizedRoutes.value.find((r) => r.id === selectedPatrolRouteId.value) ??
    authorizedRoutes.value[0]
  )
})

async function loadAuthorizedPatrolCatalog(): Promise<void> {
  const vid = props.robot?.vehicle_id || undefined
  try {
    const [rRes, sRes] = await Promise.all([fetchPatrolRoutes(vid), fetchPatrolSchedules(vid)])
    const enabledRoutes = (rRes?.routes ?? []).filter((r) => r.enabled)
    authorizedRoutes.value = enabledRoutes
    cloudSchedules.value = sRes?.schedules ?? []
    const resolved = resolvePreferredPatrolRouteId(enabledRoutes, vid)
    selectedPatrolRouteId.value = resolved
    if (resolved) writeStoredPatrolRouteId(resolved, vid)
  } catch {
    /* keep existing state on transient error */
  }
}

watch(
  [vehicleActivePatrolRouteNo, vehiclePatrolRunningOrPaused],
  ([rno, active]) => {
    if (!authorizedRoutes.value.length || rno == null) return
    // 当车端正在执行或暂停巡逻，或尚未手动选择时，同步选中车端真实路线
    if (active || !userManuallyPickedRoute.value) {
      const match = authorizedRoutes.value.find((r) => r.route_no === rno)
      if (match && selectedPatrolRouteId.value !== match.id) {
        selectedPatrolRouteId.value = match.id
        writeStoredPatrolRouteId(match.id)
      }
    }
  },
)

function selectPatrolRoute(routeId: string): void {
  userManuallyPickedRoute.value = true
  selectedPatrolRouteId.value = routeId
  writeStoredPatrolRouteId(routeId)
  const route = authorizedRoutes.value.find((r) => r.id === routeId)
  if (!route) return
  trackUiClick('SELECT_PATROL_ROUTE', {
    target: route.id,
    label: `选择巡检路径：${route.name}`,
    category: 'NAVIGATION',
    robotId: props.robot?.vehicle_id,
    detail: { route_id: route.id, route_no: route.route_no, waypoint_count: route.waypoint_count },
  })
  emit('toast', `已选择「${route.name}」（${route.waypoint_count} 个航点，约 ${route.total_length_m} m）`)
}

watch(
  () => props.robot?.vehicle_id,
  () => {
    void loadAuthorizedPatrolCatalog()
  },
)

const fixedRoutePreviewPoints = computed(() => {
  if (selectedPatrolRoute.value && selectedPatrolRoute.value.waypoints.length >= 2) {
    return selectedPatrolRoute.value.waypoints
      .map((p) => {
        const uv = worldToPreviewUv(p)
        return `${uv.u.toFixed(1)},${uv.v.toFixed(1)}`
      })
      .join(' ')
  }
  const scene = props.sceneView?.scene
  const firstRoute = scene?.routes?.[0]
  if (scene && firstRoute && firstRoute.points.length >= 2) {
    const pointById = new Map(scene.points.map((pt) => [pt.point_id, pt]))
    const coords = firstRoute.points
      .map((rp) => pointById.get(rp.point_id))
      .filter((pt): pt is NonNullable<typeof pt> => Boolean(pt))
    if (coords.length >= 2) {
      return coords
        .map((p) => {
          const uv = worldToPreviewUv(p)
          return `${uv.u.toFixed(1)},${uv.v.toFixed(1)}`
        })
        .join(' ')
    }
  }
  const fallbackWorld = [
    { x: -13.0, y: -15.5 },
    { x: 46.0, y: -18.0 },
    { x: 47.0, y: 12.0 },
    { x: 64.0, y: 12.0 },
    { x: 64.0, y: 31.0 },
    { x: 46.0, y: 31.0 },
    { x: 46.0, y: 50.0 },
    { x: 22.0, y: 50.0 },
  ]
  return fallbackWorld
    .map((p) => {
      const uv = worldToPreviewUv(p)
      return `${uv.u.toFixed(1)},${uv.v.toFixed(1)}`
    })
    .join(' ')
})

const fixedRouteName = computed(() => {
  if (selectedPatrolRoute.value) {
    return `${selectedPatrolRoute.value.name}（${selectedPatrolRoute.value.waypoint_count} 点）`
  }
  const firstRoute = props.sceneView?.scene?.routes?.[0]
  if (firstRoute && firstRoute.points.length > 0) {
    return `${firstRoute.code}（${firstRoute.points.length} 节点）`
  }
  return '园区全车位固定巡检主线'
})

function onSceneSlotClick(slot: ServerSlot): void {
  const cleanCode = slot.code.replace(/^A-/i, '')
  emit('update:selectedSlotCode', cleanCode)
  trackUiClick('SELECT_PARKING_SLOT', {
    target: cleanCode,
    label: `选中 ${cleanCode} 号车位`,
    category: 'NAVIGATION',
    robotId: props.robot?.vehicle_id,
    detail: { slot_id: slot.slot_id, code: cleanCode },
  })
}

function onPreviewSlotClick(code: string): void {
  emit('update:selectedSlotCode', code)
  trackUiClick('SELECT_PARKING_SLOT', {
    target: code,
    label: `选中 ${code} 号车位`,
    category: 'NAVIGATION',
    robotId: props.robot?.vehicle_id,
    detail: { code, source: 'site_beautified' },
  })
}

// ==================== 方案 A：USB 麦克风真实录音 (16kHz WAV) + 云端离线中文转写 + 车端 /voice/speak ====================
const MIC_STORAGE_KEY = 'firebot_selected_mic_id'
const voiceText = ref('')
const voiceLoop = ref(false)
const voicePlaying = ref(false)
const pttActive = ref(false)
const pttSeconds = ref(0)
const sttStatusText = ref('')
const micLevel = ref(0)
const micDevices = ref<Array<{ deviceId: string; label: string }>>([])
const selectedMicId = ref(
  typeof window !== 'undefined' ? window.localStorage.getItem(MIC_STORAGE_KEY) || '' : '',
)
let pttTimer = 0
let recognition: SpeechRecognitionLike | null = null
let micStream: MediaStream | null = null
let micAudioCtx: AudioContext | null = null
let micProcessorNode: ScriptProcessorNode | null = null
let micZeroGainNode: GainNode | null = null
let micSourceNode: MediaStreamAudioSourceNode | null = null
let micRafId = 0
let recordedPcmChunks: Float32Array[] = []
let recordedSampleRate = 16_000
let maxMicLevelDuringPtt = 0
let sttFinalText = ''
let sttInterimText = ''
let sttHadError = ''
let sttFinishTimer = 0
let pttSessionId = 0

watch(selectedMicId, (val) => {
  if (typeof window === 'undefined') return
  try {
    if (val) window.localStorage.setItem(MIC_STORAGE_KEY, val)
    else window.localStorage.removeItem(MIC_STORAGE_KEY)
  } catch {
    /* ignore storage unavailable */
  }
})

const QUICK_BROADCASTS = [
  { code: 'obstacle', label: '前方有障碍物', text: '前方检测到障碍物，请注意避让' },
  { code: 'patrol', label: '巡检请避让', text: '智能灭火车巡检中，请注意避让' },
  { code: 'firefighting', label: '正在灭火作业', text: '正在执行灭火任务，请周边人员迅速撤离' },
  { code: 'homing', label: '正在返航', text: '智能灭火车正在返航，请注意通道安全' },
] as const

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  const win = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor
    webkitSpeechRecognition?: SpeechRecognitionCtor
  }
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null
}

function isPseudoMicId(deviceId: string): boolean {
  return !deviceId || deviceId === 'default' || deviceId === 'communications'
}

function isPreferredUsbMic(label: string): boolean {
  return /usb|usbaudio/i.test(label) && !/virtual|todesk|loopback/i.test(label)
}

function isVirtualMic(label: string): boolean {
  return /virtual|todesk|loopback|vb-audio/i.test(label)
}

let activeMicLabel = ''

async function refreshMicDevices(): Promise<Array<{ deviceId: string; label: string }>> {
  if (!navigator.mediaDevices?.enumerateDevices) return []
  try {
    const all = await navigator.mediaDevices.enumerateDevices()
    const rawInputs = all
      .filter((d) => d.kind === 'audioinput')
      .map((d, idx) => ({
        deviceId: d.deviceId,
        label: d.label || `麦克风 ${idx + 1}`,
        hasRealLabel: Boolean(d.label),
      }))
    // 有真实设备名时，过滤掉 Chrome 的 default / communications 虚拟别名，避免被 Chrome 内部 ToDesk 偏好劫持
    const concrete = rawInputs.filter((d) => !isPseudoMicId(d.deviceId))
    const inputs = (concrete.length > 0 && rawInputs.some((d) => d.hasRealLabel) ? concrete : rawInputs).map(
      ({ deviceId, label }) => ({ deviceId, label }),
    )
    micDevices.value = inputs
    if (inputs.length === 0) return []

    // 仅在拿到真实设备名后才自动优选并持久化，绝不把 'default' 写进 selectedMicId
    if (rawInputs.some((d) => d.hasRealLabel)) {
      const usb = inputs.find((d) => !isPseudoMicId(d.deviceId) && isPreferredUsbMic(d.label))
      const current = inputs.find((d) => d.deviceId === selectedMicId.value)
      if (!current || isPseudoMicId(current.deviceId) || (usb && isVirtualMic(current.label))) {
        const physical =
          usb ??
          inputs.find((d) => !isPseudoMicId(d.deviceId) && !isVirtualMic(d.label)) ??
          inputs[0]
        selectedMicId.value = physical.deviceId
      }
    }
    return inputs
  } catch {
    return []
  }
}

function handleMicDeviceChange(): void {
  void refreshMicDevices()
}

function stopMicVolumeCapture(): void {
  if (micRafId) {
    window.cancelAnimationFrame(micRafId)
    micRafId = 0
  }
  if (micProcessorNode) {
    try {
      micProcessorNode.onaudioprocess = null
      micProcessorNode.disconnect()
    } catch {
      /* ignore */
    }
    micProcessorNode = null
  }
  if (micZeroGainNode) {
    try {
      micZeroGainNode.disconnect()
    } catch {
      /* ignore */
    }
    micZeroGainNode = null
  }
  if (micSourceNode) {
    try {
      micSourceNode.disconnect()
    } catch {
      /* ignore */
    }
    micSourceNode = null
  }
  if (micStream) {
    for (const track of micStream.getTracks()) {
      track.stop()
    }
    micStream = null
  }
  if (micAudioCtx) {
    try {
      void micAudioCtx.close()
    } catch {
      /* ignore */
    }
    micAudioCtx = null
  }
  micLevel.value = 0
}

async function startMicVolumeCapture(): Promise<{ ok: boolean; error?: string }> {
  if (!navigator.mediaDevices?.getUserMedia) {
    const secureHint =
      typeof window !== 'undefined' && window.isSecureContext === false
        ? '当前为非 HTTPS 页面，浏览器禁止访问麦克风（请通过 HTTPS 或 localhost 访问）'
        : '当前浏览器不支持麦克风音频采集'
    return { ok: false, error: secureHint }
  }
  try {
    recordedPcmChunks = []
    recordedSampleRate = 16_000
    maxMicLevelDuringPtt = 0
    activeMicLabel = ''
    if (isPseudoMicId(selectedMicId.value)) {
      await refreshMicDevices()
    }
    const buildAudioConstraint = (deviceId: string, exact: boolean): MediaTrackConstraints => {
      const base: MediaTrackConstraints = {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      }
      if (!isPseudoMicId(deviceId)) {
        base.deviceId = exact ? { exact: deviceId } : { ideal: deviceId }
      }
      return base
    }
    const openMicStream = async (deviceId: string): Promise<MediaStream> => {
      if (!isPseudoMicId(deviceId)) {
        try {
          return await navigator.mediaDevices.getUserMedia({ audio: buildAudioConstraint(deviceId, true) })
        } catch (err) {
          const name = err instanceof Error ? err.name : ''
          if (name !== 'OverconstrainedError' && name !== 'NotFoundError') throw err
        }
      }
      return navigator.mediaDevices.getUserMedia({ audio: buildAudioConstraint(deviceId, false) })
    }

    let stream = await openMicStream(selectedMicId.value)
    if (!pttActive.value) {
      for (const track of stream.getTracks()) track.stop()
      return { ok: false }
    }

    // 拿到权限后立即刷新真实设备列表；若浏览器默认打开了 ToDesk 等虚拟麦克风，立即自动切回实体 USB 麦克风
    const openedLabel = stream.getAudioTracks?.()[0]?.label || ''
    const refreshed = await refreshMicDevices()
    if (!pttActive.value) {
      for (const track of stream.getTracks()) track.stop()
      return { ok: false }
    }
    const realUsb = refreshed.find((d) => !isPseudoMicId(d.deviceId) && isPreferredUsbMic(d.label))
    if (realUsb && isVirtualMic(openedLabel)) {
      for (const track of stream.getTracks()) track.stop()
      selectedMicId.value = realUsb.deviceId
      stream = await openMicStream(realUsb.deviceId)
      if (!pttActive.value) {
        for (const track of stream.getTracks()) track.stop()
        return { ok: false }
      }
    }

    activeMicLabel = stream.getAudioTracks?.()[0]?.label || ''
    micStream = stream
    const AudioCtx =
      window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (AudioCtx) {
      const ctx = new AudioCtx()
      if (ctx.state === 'suspended') {
        try {
          await ctx.resume()
        } catch {
          /* ignore */
        }
      }
      micAudioCtx = ctx
      recordedSampleRate = ctx.sampleRate || 48_000
      const analyser = ctx.createAnalyser()
      analyser.fftSize = 256
      const src = ctx.createMediaStreamSource(stream)
      micSourceNode = src
      src.connect(analyser)

      // 同步录制原始 mono Float32 PCM，松开后打包 16kHz WAV 发给云端离线中文识别（国内免 VPN 全浏览器通用）
      if (typeof ctx.createScriptProcessor === 'function') {
        const processor = ctx.createScriptProcessor(4096, 1, 1)
        const zeroGain = ctx.createGain()
        zeroGain.gain.value = 0
        processor.onaudioprocess = (event: AudioProcessingEvent) => {
          if (!pttActive.value) return
          const input = event.inputBuffer.getChannelData(0)
          if (input && input.length > 0) {
            recordedPcmChunks.push(new Float32Array(input))
          }
        }
        src.connect(processor)
        processor.connect(zeroGain)
        zeroGain.connect(ctx.destination)
        micProcessorNode = processor
        micZeroGainNode = zeroGain
      }

      const buf = new Uint8Array(analyser.frequencyBinCount)
      const tick = () => {
        if (!pttActive.value || !micAudioCtx) return
        analyser.getByteFrequencyData(buf)
        let sum = 0
        for (let i = 0; i < buf.length; i += 1) sum += buf[i]
        const avg = sum / (buf.length || 1)
        const level = Math.min(100, Math.round(avg * 2.4))
        micLevel.value = level
        if (level > maxMicLevelDuringPtt) maxMicLevelDuringPtt = level
        micRafId = window.requestAnimationFrame(tick)
      }
      tick()
    }
    return { ok: true }
  } catch (err) {
    const name = err instanceof Error ? err.name : ''
    if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
      return { ok: false, error: '浏览器拒绝了麦克风权限，请在地址栏左侧开启麦克风后重试' }
    }
    if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
      return { ok: false, error: '未检测到可用麦克风设备，请插入 USB 麦克风或直接输入文字播报' }
    }
    return { ok: false, error: '麦克风初始化失败，请检查系统录音权限或直接输入文字' }
  }
}

function sendVoiceSpeak(text: string, loop = voiceLoop.value, source = 'manual_text'): void {
  const cleaned = text.trim()
  if (!cleaned) {
    emit('toast', '请先点击说话识别文字，或输入要播报的语音内容')
    return
  }
  voiceText.value = cleaned
  voicePlaying.value = true
  trackUiClick('VOICE_SPEAK', {
    target: 'voice-tts',
    label: `TTS 语音播报（${loop ? '循环' : '单次'}）：${cleaned.slice(0, 24)}`,
    category: 'VOICE',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
    detail: { text: cleaned, loop, source, service: '/voice/speak' },
  })
  emit('voiceSpeak', { text: cleaned, loop })
  emit('toast', `已下发${loop ? '循环' : '单次'}语音播报：「${cleaned}」`)
}

function stopVoiceSpeak(): void {
  voicePlaying.value = false
  voiceLoop.value = false
  trackUiClick('VOICE_STOP', {
    target: 'voice-tts',
    label: '停止车载语音播报',
    category: 'VOICE',
    robotId: props.robot?.vehicle_id,
    detail: { service: '/voice/stop' },
  })
  emit('voiceStop')
  emit('toast', '已发送停止语音播报指令 (/voice/stop)')
}

async function startPttStt(): Promise<void> {
  if (pttActive.value) return
  window.clearTimeout(sttFinishTimer)
  const sessionId = ++pttSessionId
  if (recognition) {
    const prevRec = recognition
    recognition = null
    prevRec.onresult = null
    prevRec.onerror = null
    prevRec.onend = null
    try {
      if (typeof prevRec.abort === 'function') prevRec.abort()
      else prevRec.stop()
    } catch {
      /* ignore stale recognition cleanup */
    }
  }
  pttActive.value = true
  pttSeconds.value = 0
  // 每次重新按住说话先彻底清空上一次识别与播报残留，杜绝语音滞留重复播报
  voiceText.value = ''
  sttFinalText = ''
  sttInterimText = ''
  sttHadError = ''
  sttStatusText.value = '正在打开麦克风…'

  const startedAt = Date.now()
  window.clearInterval(pttTimer)
  pttTimer = window.setInterval(() => {
    pttSeconds.value = (Date.now() - startedAt) / 1000
  }, 100)

  // 1) 真实调用 getUserMedia 拉取麦克风音频 + 启动实时音量指示条
  const micResult = await startMicVolumeCapture()
  if (!pttActive.value || sessionId !== pttSessionId) return
  if (!micResult.ok && micResult.error) {
    pttActive.value = false
    window.clearInterval(pttTimer)
    pttSeconds.value = 0
    sttStatusText.value = micResult.error
    emit('toast', micResult.error)
    return
  }

  // 2) 优先使用云端离线中文识别（支持任意浏览器+USB麦克风+免VPN）；浏览器内置识别仅作实时预览与兜底
  sttStatusText.value = '正在收音…（松开自动识别并播报）'
  const Ctor = getSpeechRecognitionCtor()
  if (Ctor) {
    try {
      const rec = new Ctor()
      rec.lang = 'zh-CN'
      rec.continuous = true
      rec.interimResults = true
      rec.onresult = (event) => {
        if (sessionId !== pttSessionId) return
        let finalPart = ''
        let interimPart = ''
        const startIdx = typeof event.resultIndex === 'number' ? event.resultIndex : 0
        for (let i = startIdx; i < event.results.length; i += 1) {
          const res = event.results[i]
          const text = res?.[0]?.transcript ?? ''
          if (res?.isFinal) finalPart += text
          else interimPart += text
        }
        if (finalPart) sttFinalText += finalPart
        sttInterimText = interimPart
        const merged = (sttFinalText + sttInterimText).trim()
        if (merged) {
          voiceText.value = merged
        }
      }
      rec.onerror = (err) => {
        if (sessionId !== pttSessionId) return
        const code = err?.error || ''
        sttHadError = code
        // 若已有本地 PCM 录音，忽略浏览器 network 报错，松开后由云端离线模型完成转写
        if (recordedPcmChunks.length === 0) {
          if (code === 'not-allowed' || code === 'service-not-allowed') {
            sttStatusText.value = '语音识别权限被拒绝，请在浏览器地址栏允许麦克风'
          }
        }
      }
      rec.onend = () => {
        if (recognition === rec) recognition = null
      }
      recognition = rec
      rec.start()
    } catch {
      /* 云端 ASR 兜底，不阻塞录音 */
    }
  }
}

async function transcribeRecordedPcm(
  chunks: Float32Array[],
  sampleRate: number,
  duration: number,
  peakLevel: number,
  sessionId: number,
): Promise<void> {
  if (sessionId !== pttSessionId) return
  sttStatusText.value = '云端语音识别中…'
  try {
    const wavBlob = encodePcmToWav16k(chunks, sampleRate)
    const { data } = await api.post<{ text?: string; engine?: string; latency_ms?: number }>(
      '/media/voice/transcribe',
      wavBlob,
      {
        headers: { 'Content-Type': 'audio/wav' },
        timeout: 15_000,
      },
    )
    if (sessionId !== pttSessionId) return
    const cloudText = (data?.text || '').trim()
    const fallbackBrowserText = (sttFinalText + sttInterimText).trim()
    const recognized = cloudText || fallbackBrowserText
    trackUiClick('VOICE_PTT', {
      target: 'voice-stt',
      label: `语音收音转文字（${duration}s）`,
      category: 'VOICE',
      riskLevel: 'INFO',
      robotId: props.robot?.vehicle_id,
      detail: {
        duration_s: duration,
        recognized: Boolean(recognized),
        engine: cloudText ? 'cloud_asr' : fallbackBrowserText ? 'browser_stt' : 'none',
        latency_ms: data?.latency_ms ?? null,
        peak_level: peakLevel,
      },
    })
    if (recognized) {
      voiceText.value = recognized
      sttStatusText.value = '已识别完成，已填入播报框并下发'
      sendVoiceSpeak(recognized, voiceLoop.value, cloudText ? 'ptt_cloud_asr' : 'ptt_stt')
    } else if (peakLevel < 3) {
      const micHint = activeMicLabel ? `（当前设备：${activeMicLabel}）` : ''
      sttStatusText.value = `未检测到人声${micHint}，请在右上角下拉框确认已选中 USB 麦克风`
      emit('toast', `未检测到人声${micHint}，请确认已选中实体 USB 麦克风并靠近说话`)
    } else {
      sttStatusText.value = '未识别到清晰文字，请靠近麦克风重试或直接输入文字播报'
      emit('toast', '未识别到清晰文字，请靠近麦克风重试或直接输入文字播报')
    }
  } catch {
    if (sessionId !== pttSessionId) return
    const fallbackBrowserText = (sttFinalText + sttInterimText).trim()
    if (fallbackBrowserText) {
      voiceText.value = fallbackBrowserText
      sttStatusText.value = '已识别完成，已填入播报框并下发'
      sendVoiceSpeak(fallbackBrowserText, voiceLoop.value, 'ptt_stt')
    } else {
      sttStatusText.value = '云端语音识别暂不可用，可直接输入文字播报'
      emit('toast', '云端语音识别暂不可用，可直接输入文字点击「播报」')
    }
  }
}

function finalizePttResult(duration: number, sessionId: number): void {
  if (sessionId !== pttSessionId) return
  // 严格只使用本次按住期间识别到的新文本，绝不回退读取历史 voiceText 防止重复播报
  const recognized = (sttFinalText + sttInterimText).trim()
  trackUiClick('VOICE_PTT', {
    target: 'voice-stt',
    label: `语音收音转文字（${duration}s）`,
    category: 'VOICE',
    riskLevel: 'INFO',
    robotId: props.robot?.vehicle_id,
    detail: { duration_s: duration, recognized: Boolean(recognized), stt_error: sttHadError || null },
  })
  if (recognized) {
    voiceText.value = recognized
    sttStatusText.value = '已识别完成，已填入播报框并下发'
    sendVoiceSpeak(recognized, voiceLoop.value, 'ptt_stt')
  } else if (sttHadError === 'network') {
    emit('toast', '麦克风已收音，但在线转写服务不可达；请稍后重试或直接输入文字点击「播报」')
  } else {
    sttStatusText.value = '收音已结束，未识别到文字（可直接输入后点击播报）'
    emit('toast', '未识别到文字，请靠近麦克风重试或直接输入文字播报')
  }
}

function stopPttStt(): void {
  if (!pttActive.value) return
  const sessionId = pttSessionId
  pttActive.value = false
  window.clearInterval(pttTimer)
  const duration = Number(pttSeconds.value.toFixed(1))
  pttSeconds.value = 0
  const chunks = recordedPcmChunks
  const sampleRate = recordedSampleRate
  const peakLevel = maxMicLevelDuringPtt
  recordedPcmChunks = []
  stopMicVolumeCapture()

  if (chunks.length > 0 && duration >= 0.2) {
    if (recognition) {
      const activeRec = recognition
      recognition = null
      activeRec.onend = null
      try {
        activeRec.stop()
      } catch {
        /* ignore */
      }
    }
    void transcribeRecordedPcm(chunks, sampleRate, duration, peakLevel, sessionId)
    return
  }

  if (recognition) {
    const activeRec = recognition
    sttStatusText.value = '正在完成文字转写…'
    let settled = false
    const finishOnce = () => {
      if (settled) return
      settled = true
      window.clearTimeout(sttFinishTimer)
      finalizePttResult(duration, sessionId)
    }
    activeRec.onend = () => {
      if (recognition === activeRec) recognition = null
      finishOnce()
    }
    try {
      activeRec.stop()
    } catch {
      if (recognition === activeRec) recognition = null
      finishOnce()
      return
    }
    sttFinishTimer = window.setTimeout(finishOnce, 550)
  } else {
    finalizePttResult(duration, sessionId)
  }
}

let pttPointerId: number | null = null

function onPttPointerDown(event: PointerEvent): void {
  if (pttActive.value) return
  pttPointerId = event.pointerId
  try {
    ;(event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId)
  } catch {
    /* ignore capture unsupported */
  }
  void startPttStt()
}

function onPttPointerUp(event: PointerEvent): void {
  if (pttPointerId !== null && event.pointerId !== pttPointerId) return
  try {
    if (pttPointerId !== null) {
      ;(event.currentTarget as HTMLElement | null)?.releasePointerCapture?.(pttPointerId)
    }
  } catch {
    /* ignore */
  }
  pttPointerId = null
  if (pttActive.value) {
    stopPttStt()
  }
}

function triggerQuickBroadcast(item: (typeof QUICK_BROADCASTS)[number]): void {
  sendVoiceSpeak(item.text, voiceLoop.value, `preset:${item.code}`)
}

// ==================== 云端同步的巡检计划（只读展示，管理员在「巡检计划」页维护） ====================
const localSchedules = computed<LocalScheduleItem[]>(() =>
  cloudSchedules.value.map((s) => ({
    id: s.id,
    name: s.name,
    routeName: s.route_name || `巡检路线 ${s.route_no ?? ''}`,
    startTime: s.start_time,
    endTime: s.end_time,
    dailyCount: s.daily_count,
    lastRunAt: s.last_run_at ? s.last_run_at.slice(0, 19).replace('T', ' ') : '待触发',
    statusText: s.enabled ? (s.last_task_code ? `最近 ${s.last_task_code}` : '已启用') : '已停用',
    doneCount: s.last_run_at ? 1 : 0,
  })),
)

// ==================== 危险操作二次确认（静默记入审计库） ====================
async function onFireBlanketDeploy(): Promise<void> {
  const outcome = await confirmDangerousAction({
    action: 'FIRE_BLANKET_DEPLOY',
    title: '高危确认：展开防火布（4步联动）',
    riskLevel: 'CRITICAL',
    label: '展开防火布',
    targetName: props.robot?.vehicle_id || '当前消防车',
    robotId: props.robot?.vehicle_id,
    category: 'DEVICE',
    consequences: [
      '将按实车 4 步联动安全时序执行：左右门开(6s)+钢丝绳放(In8) → 前后升降下降(In1) → 全部限位复核通过后伸缩架伸出灭火罩(In16) → 水阀开启。',
      '若门/钢丝绳/升降未到位或发生异常，系统将自动暂停伸出并弹窗提醒，排查解决后可一键恢复继续展开。',
      '请先通过右侧视频确认车周 2 米内无人员站立；展开期间安全联锁将禁止车辆移动。',
    ],
    confirmText: '确认展开防火布',
    requireSafetyCheck: true,
    safetyCheckLabel: '我已通过视频监控确认车辆周边安全，确认展开防火布',
  })
  if (!outcome.confirmed) return
  clearMechQueueForGroup()
  markControlTabConfirmed('mechanisms')
  // 点击一键展开防火布后，自动切入机构详情页，实时观测 5 组执行器与 8 路限位状态
  leftPanelTab.value = 'mechanisms'
  emit('fireBlanketDeploy')
}

async function onShutdownVehicle(): Promise<void> {
  const outcome = await confirmDangerousAction({
    action: 'SHUTDOWN_VEHICLE',
    title: '高危确认：关闭智能灭火机器人',
    riskLevel: 'CRITICAL',
    label: '关闭智能车',
    targetName: props.robot?.vehicle_id || '当前消防车',
    robotId: props.robot?.vehicle_id,
    category: 'DEVICE',
    consequences: [
      '关闭车辆将立即中断当前巡检与定位服务，车辆进入离线待机状态。',
      '请确认车辆已停稳在安全待命区或指定车位内，未阻塞消防通道。',
    ],
    confirmText: '确认关闭车辆',
    requireSafetyCheck: true,
    safetyCheckLabel: '我已确认车辆已停稳于安全位置，确认关闭',
  })
  if (!outcome.confirmed) return
  clearConfirmedControlTabs()
  leftPanelTab.value = 'logs'
  emit('shutdownVehicle')
}

async function onStopPatrol(): Promise<void> {
  const outcome = await confirmDangerousAction({
    action: 'STOP_PATROL',
    title: '危险操作确认：停止当前巡逻并制动',
    riskLevel: 'DANGEROUS',
    label: '停止巡逻',
    targetName: props.robot?.vehicle_id || '当前消防车',
    robotId: props.robot?.vehicle_id,
    category: 'SAFETY',
    consequences: [
      '将立即下发停止任务指令并要求车辆在当前通道制动停稳。',
      '任务中断记录将留存以便事后核查。',
    ],
    confirmText: '确认停止巡逻',
  })
  if (!outcome.confirmed) return
  emit('patrolStop')
}

function onEmergencyStop(): void {
  // ISO 13850 工业急停原则：急停触发零确认、零阻塞，一键立即锁零
  optimisticEstopLatched.value = true
  trackUiClick('EMERGENCY_STOP', {
    target: props.robot?.vehicle_id || '当前消防车',
    label: '一键紧急停止 (E-STOP)',
    category: 'SAFETY',
    riskLevel: 'CRITICAL',
    robotId: props.robot?.vehicle_id,
  })
  emit('estop')
}

function onStopAllTasks(): void {
  // 高优先级全局任务清除：停止导航/巡逻/返航/机构/遥控，释放残留租约，保证运行态彻底归零
  blanketPauseMinimized.value = false
  clearMechQueueForGroup()
  localWaterValveOpen.value = false
  trackUiClick('STOP_ALL_TASKS', {
    target: props.robot?.vehicle_id || '当前消防车',
    label: '高优先级停止并清除全部任务（运行态归零）',
    category: 'SAFETY',
    riskLevel: 'DANGEROUS',
    robotId: props.robot?.vehicle_id,
    detail: { active_route_no: vehicleActivePatrolRouteNo.value, clear_all: true },
  })
  emit('patrolStop')
}

async function onResetEstop(): Promise<void> {
  const outcome = await confirmDangerousAction({
    action: 'RESET_ESTOP',
    title: '高危确认：解除车辆软件急停状态',
    riskLevel: 'CRITICAL',
    label: '解除急停',
    targetName: props.robot?.vehicle_id || '当前消防车',
    robotId: props.robot?.vehicle_id,
    category: 'SAFETY',
    consequences: [
      '解除急停后车辆保持零速待命，不会自动恢复急停前的旧任务。',
      '操作前请务必确认触发急停的现场隐患已彻底排除。',
    ],
    confirmText: '确认解除急停',
    requireSafetyCheck: true,
    safetyCheckLabel: '我已确认现场急停原因已排查消除，确认解除急停',
  })
  if (!outcome.confirmed) return
  optimisticEstopLatched.value = false
  emit('resetEstop')
}

watch(isVehicleStarted, (started) => {
  if (started && startVehicleBusy.value) {
    startVehicleBusy.value = false
    if (startVehicleBusyTimer !== null) {
      window.clearTimeout(startVehicleBusyTimer)
      startVehicleBusyTimer = null
    }
  }
})

function onStartVehicle(): void {
  if (startVehicleBusy.value || isVehicleStarted.value) return
  startVehicleBusy.value = true
  if (startVehicleBusyTimer !== null) window.clearTimeout(startVehicleBusyTimer)
  startVehicleBusyTimer = window.setTimeout(() => {
    startVehicleBusy.value = false
    startVehicleBusyTimer = null
  }, 15000)
  trackUiClick('START_VEHICLE', {
    target: props.robot?.vehicle_id || 'vehicle',
    label: '启动智能车',
    category: 'DEVICE',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
  })
  emit('startVehicle')
}

function onToggleVehiclePower(): void {
  if (isVehicleStarted.value) {
    void onShutdownVehicle()
  } else {
    onStartVehicle()
  }
}

function onStartPatrol(): void {
  if (blockMotionIfMechanismActive('开始巡逻')) return
  const route = selectedPatrolRoute.value
  const label = route ? `开始巡逻（${route.name}）` : '开始固定路线巡逻'
  trackUiClick('START_PATROL', {
    target: route?.id || fixedRouteName.value,
    label,
    category: 'NAVIGATION',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
    detail: {
      route_id: route?.id ?? null,
      route_no: route?.route_no ?? null,
      route_name: route?.name ?? fixedRouteName.value,
    },
  })
  emit(
    'patrolStart',
    route ? { route_id: route.id, route_no: route.route_no, route_name: route.name } : undefined,
  )
}

function onResumePatrol(): void {
  if (blockMotionIfMechanismActive('恢复巡逻')) return
  const activeRno = vehicleActivePatrolRouteNo.value
  const matched = activeRno != null ? authorizedRoutes.value.find((r) => r.route_no === activeRno) : selectedPatrolRoute.value
  const label = matched ? `恢复巡逻（${matched.name}）` : '恢复巡逻'
  trackUiClick('RESUME_PATROL', {
    target: matched?.id || fixedRouteName.value,
    label,
    category: 'NAVIGATION',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
    detail: { route_no: activeRno ?? matched?.route_no ?? null },
  })
  emit('patrolResume')
}

function onReturnHome(): void {
  if (blockMotionIfMechanismActive('一键返航')) return
  trackUiClick('RETURN_HOME', {
    target: 'HOME',
    label: '一键返航',
    category: 'NAVIGATION',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
  })
  emit('returnHome')
}

function onNavigateToSlot(): void {
  if (blockMotionIfMechanismActive('前往目标车位')) return
  const code = props.selectedSlotCode || slotOptions.value[0]?.code || '01'
  trackUiClick('NAVIGATE_SLOT', {
    target: code,
    label: `前往 ${code} 号车位`,
    category: 'NAVIGATION',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
    detail: { slot_code: code },
  })
  emit('navigateSlot', code)
}

function onStopTarget(): void {
  trackUiClick('STOP_TARGET', {
    target: props.selectedSlotCode || 'target',
    label: '停止前往目标',
    category: 'SAFETY',
    riskLevel: 'DANGEROUS',
    robotId: props.robot?.vehicle_id,
  })
  emit('stopTarget')
}

function onSpotReturn(): void {
  if (blockMotionIfMechanismActive('目标点返回')) return
  trackUiClick('SPOT_RETURN', {
    target: props.selectedSlotCode || 'HOME',
    label: '目标点返回（左移离开并回原点）',
    category: 'NAVIGATION',
    riskLevel: 'WARNING',
    robotId: props.robot?.vehicle_id,
  })
  emit('spotReturn')
}

watch(
  slotOptions,
  (list) => {
    if (list.length > 0 && !list.some((s) => s.code === props.selectedSlotCode)) {
      emit('update:selectedSlotCode', list[0].code)
    }
  },
  { immediate: true },
)

onMounted(() => {
  topbarAlertHostReady.value = Boolean(document.getElementById('operator-topbar-alert-slot'))
  void refreshMicDevices()
  navigator.mediaDevices?.addEventListener?.('devicechange', handleMicDeviceChange)
  void loadAuthorizedPatrolCatalog()
  window.addEventListener('blur', stopPttStt)
  onDemandKeepaliveTimer = window.setInterval(() => {
    if (props.cloudPaused || (typeof document !== 'undefined' && document.hidden)) return
    for (const source of ON_DEMAND_VIDEO_SOURCES) {
      if (sensorEnabled[source]) {
        void sendStreamDemand(source, true, true)
      }
    }
  }, ON_DEMAND_KEEPALIVE_MS)
})

onUnmounted(() => {
  navigator.mediaDevices?.removeEventListener?.('devicechange', handleMicDeviceChange)
  window.removeEventListener('blur', stopPttStt)
  window.clearInterval(onDemandKeepaliveTimer)
  window.clearInterval(obstacleDurationTimer)
  window.clearInterval(pttTimer)
  window.clearTimeout(sttFinishTimer)
  window.clearTimeout(mechQueueTimer)
  for (const tid of mechLocalAutoClearTimers.values()) window.clearTimeout(tid)
  mechLocalAutoClearTimers.clear()
  stopActiveOnDemandStreams()
  stopMicVolumeCapture()
  if (recognition) {
    try {
      recognition.stop()
    } catch {
      /* ignore */
    }
    recognition = null
  }
})

const combinedTaskRows = computed(() => {
  if (props.tasks.length > 0) {
    return props.tasks.slice(0, 8).map((t) => {
      const raw = t as unknown as Record<string, unknown>
      const pjson = (t.parameters_json ?? raw.parameters_json ?? {}) as Record<string, unknown>
      const rawRouteName =
        (typeof raw.route_name === 'string' && raw.route_name) ||
        (typeof pjson.route_name === 'string' && pjson.route_name) ||
        ''
      const rawRouteNo = typeof pjson.route_no === 'number' ? pjson.route_no : null
      const matchedByNo =
        rawRouteNo != null ? authorizedRoutes.value.find((r) => r.route_no === rawRouteNo)?.name : ''
      const slotCode = typeof pjson.slot_code === 'string' ? pjson.slot_code : ''
      const rName =
        rawRouteName ||
        matchedByNo ||
        (rawRouteNo != null ? `巡检路线 ${rawRouteNo}` : '') ||
        (slotCode ? `车位 ${slotCode}` : '—')
      return {
        id: t.id,
        name: taskTypeLabel(t.type),
        route: rName,
        timeWindow: t.started_at ? t.started_at.slice(11, 16) : '即时触发',
        createdAt: (t.created_at || '').slice(0, 19).replace('T', ' '),
        status: t.status,
      }
    })
  }
  return localSchedules.value.map((s) => ({
    id: s.id,
    name: s.name,
    route: s.routeName,
    timeWindow: `${s.startTime} ~ ${s.endTime}`,
    createdAt: s.lastRunAt,
    status: s.doneCount > 0 ? 'SUCCEEDED' : 'QUEUED',
  }))
})
</script>

<template>
  <div class="op-cockpit" data-testid="operator-cockpit">
    <div v-if="notice" class="op-toast" role="status">{{ notice }}</div>

    <!-- 顶栏常驻告警条：直接嵌入最上方任务栏，绝不挤压地图与视频监控画面 -->
    <Teleport to="#operator-topbar-alert-slot" :disabled="!topbarAlertHostReady">
      <div
        v-if="blanketSequence && blanketSequence.state === 'PAUSED' && blanketPauseMinimized"
        class="op-alarm-ribbon sev-critical"
        :class="{ 'is-topbar-inline': topbarAlertHostReady, 'is-floating-fallback': !topbarAlertHostReady }"
        role="alert"
        data-testid="op-blanket-pause-ribbon"
      >
        <div class="op-alarm-ribbon-left">
          <span class="op-alarm-badge">防火布暂停</span>
          <strong>步骤 {{ blanketSequence.step_index }}/{{ blanketSequence.step_total }} 异常</strong>
          <span class="op-alarm-meta">{{ blanketSequence.fault_message }}</span>
        </div>
        <div class="op-alarm-ribbon-actions">
          <button
            v-if="blanketSequence.can_resume"
            type="button"
            class="op-alarm-act primary"
            data-testid="op-blanket-ribbon-resume-btn"
            data-audit-ignore
            @click="onFireBlanketResume"
          >
            恢复展开
          </button>
          <button
            type="button"
            class="op-alarm-act ghost"
            data-testid="op-blanket-ribbon-expand-btn"
            @click="blanketPauseMinimized = false"
          >
            详情
          </button>
        </div>
      </div>

      <div
        v-else-if="activeWarningBanner"
        class="op-alarm-ribbon"
        :class="[
          `sev-${activeWarningBanner.severity}`,
          { 'is-topbar-inline': topbarAlertHostReady, 'is-floating-fallback': !topbarAlertHostReady },
        ]"
        role="alert"
        data-testid="op-reserved-alarm-banner"
      >
        <div class="op-alarm-ribbon-left">
          <span class="op-alarm-badge">{{ activeWarningBanner.badge }}</span>
          <strong>{{ activeWarningBanner.title }}</strong>
          <span class="op-alarm-meta">{{ activeWarningBanner.meta }}</span>
        </div>
        <div class="op-alarm-ribbon-actions">
          <button
            type="button"
            class="op-alarm-act primary"
            data-testid="op-alarm-locate-btn"
            @click="handleBannerPrimaryAction"
          >
            {{ activeWarningBanner.actionLabel }}
          </button>
          <button
            type="button"
            class="op-alarm-act ghost"
            aria-label="暂时收起警告横幅"
            @click="dismissWarningBanner(activeWarningBanner.key)"
          >
            收起
          </button>
        </div>
      </div>
    </Teleport>

    <!-- 防火布展开异常暂停强提醒弹窗（前置限位未到位/485异常/超时时自动弹出，暂停伸出灭火罩） -->
    <div
      v-if="showBlanketPauseModal && blanketSequence"
      class="op-blanket-modal-mask"
      role="dialog"
      aria-modal="true"
      aria-label="防火布展开异常暂停提醒"
      data-testid="op-blanket-pause-modal"
    >
      <div class="op-blanket-modal">
        <header class="op-blanket-modal-head">
          <div class="op-blanket-modal-title">
            <span class="op-blanket-modal-badge">⚠ 安全联锁暂停</span>
            <h3>{{ blanketSequence.label }}已暂停伸出（步骤 {{ blanketSequence.step_index }}/{{ blanketSequence.step_total }}）</h3>
          </div>
          <button
            type="button"
            class="op-blanket-modal-close"
            title="最小化以便查看视频或点动机构排查"
            @click="blanketPauseMinimized = true"
          >
            最小化
          </button>
        </header>

        <div class="op-blanket-modal-body">
          <div class="op-blanket-fault-box" data-testid="op-blanket-fault-message">
            <strong>异常原因：</strong>{{ blanketSequence.fault_message }}
          </div>

          <div v-if="blanketSequence.steps.length" class="op-blanket-steps">
            <div
              v-for="st in blanketSequence.steps"
              :key="st.idx"
              class="op-blanket-step-chip"
              :class="`st-${st.status.toLowerCase()}`"
            >
              <span class="op-blanket-step-num">{{ st.idx }}</span>
              <span>{{ st.name }}</span>
              <em>{{
                st.status === 'DONE'
                  ? '已完成'
                  : st.status === 'PAUSED'
                    ? '已暂停'
                    : st.status === 'RUNNING'
                      ? '执行中'
                      : '待执行'
              }}</em>
            </div>
          </div>

          <div class="op-blanket-limits-box">
            <div class="op-blanket-limits-title">实时限位校验（4x404 = 0x{{ ioInputBits.toString(16).toUpperCase().padStart(4, '0') }}）：</div>
            <div class="op-blanket-limits-row">
              <span
                v-for="lim in PRE_EXTEND_LIMIT_INDICATORS"
                :key="lim.bitIndex"
                class="op-blanket-limit-pill"
                :class="{
                  ok: isLimitTriggered(lim.bitIndex) === lim.expectOn,
                  warn: isLimitTriggered(lim.bitIndex) !== lim.expectOn,
                }"
              >
                <i />{{ lim.label }}：{{ isLimitTriggered(lim.bitIndex) ? '到位(1)' : '未到位(0)' }}
              </span>
            </div>
          </div>
        </div>

        <footer class="op-blanket-modal-foot">
          <button
            type="button"
            class="op-ind-btn slate"
            data-testid="op-blanket-goto-mech-btn"
            @click="openMechanismsForBlanketFix"
          >
            去机构详情点动排查
          </button>
          <button
            type="button"
            class="op-ind-btn amber"
            data-testid="op-blanket-abort-clear-btn"
            data-audit-ignore
            @click="onStopAllTasks"
          >
            中止并清除任务
          </button>
          <button
            v-if="blanketSequence.can_resume"
            type="button"
            class="op-ind-btn green"
            data-testid="op-blanket-resume-btn"
            data-audit-ignore
            @click="onFireBlanketResume"
          >
            ✓ 故障已解决 · 恢复继续展开
          </button>
        </footer>
      </div>
    </div>

    <div class="op-grid">
      <!-- ==================== 左侧列 (41%)：紧贴美化地图 + 任务 / 全向手动遥控 / 5组实车机构详情 ==================== -->
      <div class="op-col-left">
        <!-- 卡片 L1：园区二维地图（画布内零浮层遮挡；加载/位姿/分辨率/坐标统一归入顶栏，图例归入底栏） -->
        <section class="op-card op-map-card" data-testid="operator-map-card">
          <header class="op-card-head op-map-head">
            <div class="op-head-title op-map-head-left">
              <span class="op-dot" />
              <h2>园区二维地图</h2>
              <span
                v-if="mapChromeMeta && mapChromeMeta.loadTone === 'error'"
                class="op-map-status-chip tone-error"
                data-testid="op-map-load-status"
              >
                {{ mapChromeMeta.loadLabel }}
              </span>
              <span
                v-if="mapChromeMeta"
                class="op-map-status-chip"
                :class="`tone-${mapChromeMeta.poseTone}`"
                data-testid="op-map-pose-status"
              >
                {{ mapChromeMeta.poseLabel }}
              </span>
              <span v-if="mapCoordsDisplay" class="op-map-coords-chip" data-testid="op-map-coords">
                X {{ mapCoordsDisplay.x.toFixed(2) }} · Y {{ mapCoordsDisplay.y.toFixed(2) }} m<template
                  v-if="mapCoordsDisplay.yawDeg !== null"
                >
                  · 偏航 {{ mapCoordsDisplay.yawDeg.toFixed(1) }}°</template
                >
              </span>
            </div>
            <div class="op-map-toolbar">
              <span
                v-if="obstacleDistanceM != null || pathStopState || obstacleTakeover"
                class="op-obstacle-pill"
                :class="{ danger: obstacleTakeover || pathStopState || (obstacleDistanceM != null && obstacleDistanceM <= 2.0) }"
                data-testid="op-obstacle-distance-pill"
              >
                ⚠ 前方障碍 {{ obstacleDistanceM != null ? `${obstacleDistanceM.toFixed(2)} m` : '近距' }}
              </span>
              <span
                v-if="rearObstacleDistanceM != null"
                class="op-obstacle-pill rear"
                :class="{ danger: rearObstacleDistanceM <= 2.0 }"
                data-testid="op-rear-obstacle-distance-pill"
              >
                ⚠ 后方障碍 {{ rearObstacleDistanceM.toFixed(2) }} m
              </span>
              <button
                type="button"
                class="op-mini-btn"
                :class="{ active: showFixedRoute }"
                data-audit-ignore
                @click="showFixedRoute = !showFixedRoute"
              >
                {{ showFixedRoute ? '隐藏固定路线' : '显示固定路线' }}
              </button>
              <span class="op-lock-pill">
                {{ mapChromeMeta?.panZoomUnlocked ? '地图可移动' : '地图已锁定' }}
              </span>
            </div>
          </header>

          <div class="op-map-stage">
            <SceneMapCanvas
              v-if="sceneView?.scene"
              :view="sceneView"
              :pose-state="poseState"
              :alarms="alarms"
              :selected-slot-id="selectedSlotId"
              :show-slots="true"
              :show-slot-labels="showSlotLabels"
              :overlay-route-waypoints="selectedPatrolRoute?.waypoints ?? null"
              :show-points="false"
              :show-route="showFixedRoute"
              :show-site-visual="true"
              :external-chrome="true"
              @slot-click="onSceneSlotClick"
              @meta-change="onMapChromeMeta"
            />
            <div v-else class="op-fallback-map" data-testid="operator-beautified-map">
              <svg
                class="op-fallback-svg"
                :viewBox="PREVIEW_VIEWBOX"
                preserveAspectRatio="xMidYMid meet"
                role="img"
                aria-label="园区二维地图"
              >
                <image
                  :href="siteVisualOverlayUrl"
                  x="0"
                  y="0"
                  :width="PREVIEW_W"
                  :height="PREVIEW_H"
                  preserveAspectRatio="none"
                />
                <polyline
                  v-if="showFixedRoute"
                  :points="fixedRoutePreviewPoints"
                  fill="none"
                  stroke="#146cff"
                  stroke-width="10"
                  stroke-dasharray="22 14"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  opacity="0.82"
                />
                <g v-for="slot in previewSlotPolygons" :key="slot.id">
                  <polygon
                    :points="slot.points"
                    class="op-fallback-slot"
                    :class="{ selected: slot.code === selectedSlotCode }"
                    @click="onPreviewSlotClick(slot.code)"
                  />
                  <text
                    v-if="showSlotLabels"
                    :x="slot.cx"
                    :y="slot.cy"
                    text-anchor="middle"
                    dominant-baseline="central"
                    class="op-fallback-slot-label"
                    :class="{ selected: slot.code === selectedSlotCode }"
                  >
                    {{ slot.code }}
                  </text>
                </g>
                <g
                  v-if="previewRobotSprite"
                  :transform="`translate(${previewRobotSprite.u} ${previewRobotSprite.v})`"
                  data-testid="fallback-robot-sprite"
                >
                  <circle
                    :r="previewRobotSprite.h * 0.54"
                    fill="rgba(56, 189, 248, 0.2)"
                    stroke="#38bdf8"
                    stroke-width="3"
                  />
                  <g :transform="`rotate(${previewRobotSprite.rotDeg})`">
                    <image
                      :href="robotTopdownImg"
                      :x="-previewRobotSprite.w / 2"
                      :y="-previewRobotSprite.h / 2"
                      :width="previewRobotSprite.w"
                      :height="previewRobotSprite.h"
                      preserveAspectRatio="xMidYMid meet"
                    />
                  </g>
                </g>
              </svg>
            </div>
          </div>

          <footer class="op-map-foot" data-testid="op-map-footer">
            <span class="op-map-foot-left">
              车辆：<b>{{ robot?.vehicle_id || '未连接' }}</b> · 定位：<b>{{
                localizationLabel(robot?.localization_status)
              }}</b>
            </span>
            <span class="op-map-foot-legend" data-testid="op-map-footer-legend">
              <span>巡检●</span>
              <span>消防▲</span>
              <span>返航■</span>
              <span><i class="op-slot-swatch" />车位</span>
              <span><i class="op-route-dash" />路线</span>
            </span>
            <span class="op-map-foot-right">
              车位 <b>01~{{ slotOptions.length }}</b> · 已选：<b class="accent">{{ selectedSlotCode || '01' }} 号</b>
            </span>
          </footer>
        </section>

        <!-- 卡片 L2：任务日志 / 定时 / 告警 / 7键全向手动遥控 / R002实车机构与限位详情 -->
        <section class="op-card op-left-bottom-card" data-testid="operator-task-card">
          <header class="op-card-head compact">
            <div class="op-left-tabs" role="tablist" aria-label="任务与拓展控制切换">
              <button
                type="button"
                role="tab"
                class="op-left-tab"
                :class="{ active: leftPanelTab === 'logs' }"
                :aria-selected="leftPanelTab === 'logs'"
                data-testid="op-left-tab-logs"
                data-audit-ignore
                @click="switchLeftTab('logs')"
              >
                任务与日志
              </button>
              <button
                type="button"
                role="tab"
                class="op-left-tab"
                :class="{ active: leftPanelTab === 'schedules' }"
                :aria-selected="leftPanelTab === 'schedules'"
                data-testid="op-left-tab-schedules"
                data-audit-ignore
                @click="switchLeftTab('schedules')"
              >
                定时 ({{ localSchedules.length }})
              </button>
              <button
                type="button"
                role="tab"
                class="op-left-tab"
                :class="{ active: leftPanelTab === 'alarms' }"
                :aria-selected="leftPanelTab === 'alarms'"
                data-testid="op-left-tab-alarms"
                data-audit-ignore
                @click="switchLeftTab('alarms')"
              >
                告警 ({{ alarms.length }})
              </button>
              <button
                type="button"
                role="tab"
                class="op-left-tab"
                :class="{ active: leftPanelTab === 'manual' }"
                :aria-selected="leftPanelTab === 'manual'"
                :disabled="!isVehicleStarted || hasActiveMechanismMotion"
                :title="
                  !isVehicleStarted
                    ? '请先启动车辆'
                    : hasActiveMechanismMotion
                      ? '执行机构正在动作中，安全联锁禁止切换手动遥控'
                      : '进入全向手动遥控'
                "
                data-testid="op-left-tab-manual"
                data-audit-ignore
                @click="switchLeftTab('manual')"
              >
                手动遥控
              </button>
              <button
                type="button"
                role="tab"
                class="op-left-tab"
                :class="{ active: leftPanelTab === 'mechanisms' }"
                :aria-selected="leftPanelTab === 'mechanisms'"
                :disabled="!isVehicleStarted"
                :title="isVehicleStarted ? '进入机构控制详情' : '请先启动车辆'"
                data-testid="op-left-tab-mechanisms"
                data-audit-ignore
                @click="switchLeftTab('mechanisms')"
              >
                机构详情 (6)
              </button>
            </div>
            <!-- 左侧任务栏右侧空白位：独立运行状态胶囊（充分利用页签右侧空间，直观展示当前任务/运行状态） -->
            <div
              class="op-task-runtime-pill"
              :class="`tone-${liveRunningTask.tone}`"
              :title="`${liveRunningTask.label}：${liveRunningTask.detail}`"
              data-testid="op-live-task-badge"
            >
              <span class="op-runtime-pulse" :class="`tone-${liveRunningTask.tone}`" />
              <span class="op-task-runtime-tag">运行状态</span>
              <strong class="op-task-runtime-label">{{ liveRunningTask.label }}</strong>
              <span class="op-task-runtime-sep" aria-hidden="true">·</span>
              <span class="op-task-runtime-detail">{{ liveRunningTask.detail }}</span>
            </div>
          </header>

          <!-- 页签 L2-1：已授权巡检路径选择（只读）与执行日志 -->
          <template v-if="leftPanelTab === 'logs'">
            <div class="op-route-bar" data-testid="op-authorized-route-bar">
              <span class="op-route-bar-label">巡检路径</span>
              <div v-if="authorizedRoutes.length" class="op-route-pills" role="radiogroup" aria-label="选择已授权巡检路径">
                <button
                  v-for="r in authorizedRoutes"
                  :key="r.id"
                  type="button"
                  role="radio"
                  class="op-route-pill-btn"
                  :class="{ active: selectedPatrolRoute?.id === r.id, running: vehiclePatrolRunningOrPaused && vehicleActivePatrolRouteNo === r.route_no }"
                  :aria-checked="selectedPatrolRoute?.id === r.id"
                  :data-testid="`op-route-pick-${r.route_no}`"
                  data-audit-ignore
                  @click="selectPatrolRoute(r.id)"
                >
                  路线 {{ r.route_no }} · {{ r.name.replace(/^巡检路线\s*\d+\s*/, '') }}
                  <em v-if="vehiclePatrolRunningOrPaused && vehicleActivePatrolRouteNo === r.route_no" class="op-route-live-tag">运行中</em>
                  <small>{{ r.waypoint_count }}点/{{ r.total_length_m }}m</small>
                </button>
              </div>
              <span v-else class="op-route-empty">暂无已授权巡检路径（由管理员下发）</span>
            </div>
            <div class="op-log-table-wrap">
              <table class="op-log-table">
                <thead>
                  <tr>
                    <th>任务</th>
                    <th>巡检路径</th>
                    <th>时段</th>
                    <th>触发时间</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in combinedTaskRows" :key="row.id">
                    <td><strong>{{ row.name }}</strong></td>
                    <td>{{ row.route }}</td>
                    <td class="mono">{{ row.timeWindow }}</td>
                    <td class="mono">{{ row.createdAt }}</td>
                    <td><StateChip :value="row.status" /></td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>

          <!-- 页签 L2-2：定时计划列表 -->
          <div v-else-if="leftPanelTab === 'schedules'" class="op-log-table-wrap">
            <table class="op-log-table">
              <thead>
                <tr>
                  <th>定时任务</th>
                  <th>固定路线</th>
                  <th>每日时段</th>
                  <th>频次</th>
                  <th>最近记录</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="item in localSchedules" :key="item.id">
                  <td><strong>{{ item.name }}</strong></td>
                  <td>{{ item.routeName }}</td>
                  <td class="mono">{{ item.startTime }} - {{ item.endTime }}</td>
                  <td>{{ item.dailyCount }} 次/天</td>
                  <td class="op-ok-text">{{ item.statusText }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- 页签 L2-3：现场告警 -->
          <div v-else-if="leftPanelTab === 'alarms'" class="op-log-table-wrap">
            <table class="op-log-table">
              <thead>
                <tr>
                  <th>告警编号</th>
                  <th>类型</th>
                  <th>位置</th>
                  <th>状态</th>
                  <th>最后出现</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="!alarms.length">
                  <td colspan="5" class="op-empty-cell">当前场地无活动消防告警</td>
                </tr>
                <tr v-for="al in alarms.slice(0, 8)" :key="al.id">
                  <td class="mono">{{ al.event_code }}</td>
                  <td>{{ al.fire_type }}</td>
                  <td>{{ al.reported_slot_code || al.location_state }}</td>
                  <td><StateChip :value="al.state" /></td>
                  <td class="mono">{{ (al.last_seen_at || '').slice(0, 19).replace('T', ' ') }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- 页签 L2-4：全向 7 键手动遥控（极简布局：全向遥控 + 当前模式显示 + 关闭遥控自动返回任务与日志） -->
          <div v-else-if="leftPanelTab === 'manual'" class="op-left-pane" data-testid="op-manual-panel">
            <div class="op-manual-live" data-testid="op-manual-live-pad">
              <div class="op-manual-live-left">
                <ManualControl
                  :robot="robot ?? undefined"
                  :show-safety="false"
                  :server-allowed="manualAllowed && !hasActiveMechanismMotion"
                  :chassis-mode="chassisMode"
                  compact
                  @notice="(msg) => emit('toast', msg)"
                />
              </div>
              <div class="op-manual-live-right">
                <div class="op-manual-mode-card op-manual-mode-display">
                  <div class="op-manual-mode-head">
                    <h4>当前运行模式</h4>
                    <span class="op-reg-tag">0x0190</span>
                  </div>
                  <div
                    class="op-manual-mode-status"
                    :class="`chassis-${chassisModeDisplay.tone}`"
                    data-testid="op-manual-current-mode"
                  >
                    <i class="op-manual-mode-dot" />
                    <div class="op-manual-mode-copy">
                      <strong>{{
                        chassisMode === 'ROS_AUTO'
                          ? 'ROS 自动模式 (3)'
                          : chassisMode === 'MANUAL'
                            ? chassisRcOverride
                              ? '硬件手柄接管 (0)'
                              : '硬件手动模式 (0)'
                            : '正在同步可遥控模式…'
                      }}</strong>
                      <span>{{
                        chassisMode === 'ROS_AUTO'
                          ? '已就绪 · 支持云端全向遥控'
                          : '请切换为 ROS(3) 恢复云端遥控'
                      }}</span>
                    </div>
                  </div>
                  <button
                    v-if="chassisMode !== 'ROS_AUTO'"
                    type="button"
                    class="op-ind-btn primary full-width"
                    data-testid="op-chassis-mode-auto"
                    data-audit-ignore
                    @click="setChassisMode('ROS_AUTO')"
                  >
                    切换为可遥控模式 (ROS 3)
                  </button>
                </div>

                <button
                  type="button"
                  class="op-ind-btn neutral full-width op-manual-close-btn"
                  data-testid="op-manual-back-btn"
                  data-audit-ignore
                  @click="switchLeftTab('logs')"
                >
                  关闭遥控
                </button>
              </div>
            </div>
          </div>

          <!-- 页签 L2-5：R002 实车 5 组执行器 + 防火罩 4 步联动 + 8 路限位状态 (4x404) -->
          <div v-else class="op-left-pane" data-testid="op-device-details-panel">
            <div class="op-mech-summary-strip">
              <span v-if="actuatorStatusText" class="op-actuator-live-status" data-testid="op-actuator-status">
                <b>正在执行：</b>{{ actuatorStatusText }}
              </span>
              <span v-else><b>展开顺序：</b>①左右门开(6s)+钢丝绳放(In8) → ②升降降(In1) → 限位校验后 ③伸缩出(In16) → ④水阀开</span>
              <div class="op-mech-summary-right">
                <span class="op-interlock-pill" data-testid="op-mech-motion-interlock-badge">
                  机构联锁 · 禁止车辆移动
                </span>
                <span class="op-wheel-pill" :class="{ fault: activeWheelFaults.length > 0 }">
                  舵轮：{{ activeWheelFaults.length ? `${activeWheelFaults.length}路故障` : '8路正常' }}
                </span>
              </div>
            </div>
            <div class="op-mech-grid">
              <section
                class="op-mech-card op-mech-card--master"
                :class="{
                  'is-group-active': blanketSequence?.state === 'RUNNING',
                  'is-paused-fault': blanketSequence?.state === 'PAUSED',
                }"
                data-testid="op-mech-fire-shield"
              >
                <div class="op-mech-head">
                  <h4>防火罩一键联动</h4>
                  <span
                    class="op-mech-state-badge"
                    :class="
                      blanketSequence?.state === 'RUNNING'
                        ? 'tone-moving'
                        : blanketSequence?.state === 'PAUSED'
                          ? 'tone-paused'
                          : 'tone-idle'
                    "
                    data-testid="op-mech-state-fire_shield"
                  >
                    <i v-if="blanketSequence?.state === 'RUNNING'" class="op-mech-pulse-dot" />
                    {{
                      blanketSequence?.state === 'RUNNING'
                        ? `展开中 ${blanketSequence.step_index}/${blanketSequence.step_total}`
                        : blanketSequence?.state === 'PAUSED'
                          ? '异常暂停·可恢复'
                          : '待命就绪'
                    }}
                  </span>
                </div>
                <div class="op-mech-actions">
                  <button
                    v-if="blanketSequence?.state === 'PAUSED' && blanketSequence.can_resume"
                    type="button"
                    class="op-mech-btn is-primary"
                    data-testid="op-mech-shield-resume"
                    data-audit-ignore
                    @click="onFireBlanketResume"
                  >
                    恢复展开
                  </button>
                  <button
                    v-else
                    type="button"
                    class="op-mech-btn is-primary"
                    :disabled="!isVehicleStarted"
                    data-testid="op-mech-shield-deploy"
                    data-audit-ignore
                    @click="onMechFireBlanketDeploy"
                  >
                    一键展开
                  </button>
                  <button
                    type="button"
                    class="op-mech-btn is-stop"
                    :disabled="!isVehicleStarted"
                    data-testid="op-mech-shield-stop"
                    data-audit-ignore
                    @click="onMechFireBlanketStop"
                  >
                    全部停止
                  </button>
                </div>
                <small class="op-mech-reason">先开门(6s)+放钢丝绳(In8)，再升降下降(In1)，全到限位后伸出灭火罩</small>
              </section>

              <section
                v-for="mech in R002_MECHANISMS"
                :key="mech.id"
                class="op-mech-card"
                :class="{
                  'is-group-active': getMechanismLiveBadge(mech).tone === 'moving',
                  'is-valve-open': getMechanismLiveBadge(mech).tone === 'valve-open',
                  'has-limit-reached': mech.limits.some((l) => isLimitTriggered(l.bitIndex)),
                }"
                :data-testid="`op-mech-${mech.id}`"
              >
                <div class="op-mech-head">
                  <h4>{{ mech.label }}</h4>
                  <span
                    class="op-mech-state-badge"
                    :class="`tone-${getMechanismLiveBadge(mech).tone}`"
                    :data-testid="`op-mech-state-${mech.id}`"
                  >
                    <i v-if="getMechanismLiveBadge(mech).active" class="op-mech-pulse-dot" />
                    {{ getMechanismLiveBadge(mech).text }}
                  </span>
                </div>
                <div class="op-mech-actions">
                  <button
                    v-for="act in mech.actions"
                    :key="act.key"
                    type="button"
                    class="op-mech-btn"
                    :class="{
                      'is-stop': act.kind === 'stop' && mech.id !== 'water_valve',
                      'is-limit-locked': isMechanismActionAtLimit(act),
                      'is-running': isMechanismActionRunning(mech, act),
                      'is-queued': isMechanismActionQueued(act),
                    }"
                    :disabled="isMechanismActionDisabled(mech, act)"
                    :title="
                      isMechanismActionAtLimit(act)
                        ? `${mech.label}${act.limitBlockedLabel || '已到限位'}，自动锁定防误触`
                        : isMechanismActionQueued(act)
                          ? '已进入 485 防冲突串行队列，等待顺序执行'
                          : `${mech.label} · ${act.label} (${act.reg})`
                    "
                    :data-testid="`op-mech-btn-${act.key}`"
                    data-audit-ignore
                    @click="onMechanismAction(mech, act)"
                  >
                    {{
                      isMechanismActionAtLimit(act)
                        ? act.limitBlockedLabel || act.label
                        : isMechanismActionQueued(act)
                          ? '排队中'
                          : act.label
                    }}
                  </button>
                </div>
                <div v-if="mech.limits.length" class="op-limit-row">
                  <span
                    v-for="lim in mech.limits"
                    :key="lim.key"
                    class="op-limit-dot"
                    :class="{ on: isLimitTriggered(lim.bitIndex) }"
                  >
                    <i />{{ lim.label }}
                  </span>
                </div>
                <small v-else class="op-mech-reason">{{ mech.note }}</small>
              </section>
            </div>
          </div>
        </section>
      </div>

      <!-- ==================== 右侧列 (59%)：1+2 按需省流视频墙 + 紧凑高效综合操作台 ==================== -->
      <div class="op-col-right">
        <!-- 卡片 R1：1+2 多传感器视频墙（默认仅开启 RGB，深度图和红外按需开启节省 5G 流量） -->
        <section class="op-card op-video-wall-card" data-testid="operator-video-card">
          <header class="op-card-head compact">
            <div class="op-head-title">
              <span class="op-dot" />
              <h2>多传感器实时视频监控</h2>
              <span class="op-fixed-pill" data-testid="op-video-active-count">
                5G 省流 · 已开 {{ activeVideoCount }}/4 路
              </span>
              <span
                v-if="sustainedObstacleTakeover || obstacleBlockedNow"
                class="op-video-obstacle-badge"
                :class="{ critical: sustainedObstacleTakeover }"
                role="alert"
                data-testid="op-video-obstacle-warn"
              >
                ⚠
                {{
                  sustainedObstacleTakeover
                    ? '长时间阻挡，请求接管'
                    : obstacleDistanceM != null
                      ? `前方有障碍阻挡 · ${obstacleDistanceM.toFixed(2)} m`
                      : '前方有障碍阻挡'
                }}
              </span>
              <span
                v-if="rearObstacleDistanceM != null"
                class="op-video-obstacle-badge rear"
                :class="{ critical: rearObstacleDistanceM <= 2.0 }"
                role="alert"
                data-testid="op-video-rear-obstacle-warn"
              >
                ⚠ 后方障碍 · {{ rearObstacleDistanceM.toFixed(2) }} m
              </span>
            </div>
          </header>

          <div class="op-video-wall-grid">
            <!-- 左侧主画面位（默认 RGB 且默认开启） -->
            <div class="op-vslot op-vslot-primary" data-testid="op-video-slot-primary">
              <div class="op-vslot-bar">
                <span class="op-vslot-title">{{ sensorLabel(videoSlots.primary) }}</span>
                <div v-if="isDepthSource(videoSlots.primary)" class="op-depth-legend">
                  <span>0.5m</span><span class="op-depth-bar" /><span>12m+</span>
                </div>
                <div class="op-vslot-controls">
                  <button
                    v-if="sensorEnabled[videoSlots.primary]"
                    type="button"
                    class="op-vpower-btn off"
                    data-testid="op-video-disable-primary"
                    data-audit-ignore
                    @click="toggleSensorStream(videoSlots.primary, false, 'primary')"
                  >
                    关闭
                  </button>
                  <div class="op-vslot-chips" role="group" aria-label="主画面切换传感器">
                    <button
                      type="button"
                      class="op-vchip"
                      :class="{ active: videoSlots.primary === 'roof_rgb' }"
                      data-testid="op-slot-primary-roof_rgb"
                      data-audit-ignore
                      @click="assignVideoSlot('primary', 'roof_rgb')"
                    >
                      RGB
                    </button>
                    <button
                      type="button"
                      class="op-vchip"
                      :class="{ active: videoSlots.primary === 'depth_lidar' }"
                      data-testid="op-slot-primary-depth_front"
                      data-audit-ignore
                      @click="assignVideoSlot('primary', 'depth_lidar')"
                    >
                      前深
                    </button>
                    <button
                      type="button"
                      class="op-vchip"
                      :class="{ active: videoSlots.primary === 'depth_lidar_rear' }"
                      data-testid="op-slot-primary-depth_rear"
                      data-audit-ignore
                      @click="assignVideoSlot('primary', 'depth_lidar_rear')"
                    >
                      后深
                    </button>
                    <button
                      type="button"
                      class="op-vchip"
                      :class="{ active: videoSlots.primary === 'roof_thermal' }"
                      data-testid="op-slot-primary-roof_thermal"
                      data-audit-ignore
                      @click="assignVideoSlot('primary', 'roof_thermal')"
                    >
                      红外
                    </button>
                  </div>
                </div>
              </div>
              <div class="op-vslot-player">
                <VideoCard
                  v-if="sensorEnabled[videoSlots.primary] && !cloudPaused"
                  :key="`primary-${videoSlots.primary}`"
                  :stream="streamsByType[videoSlots.primary]"
                  :title="sensorLabel(videoSlots.primary)"
                  :active="true"
                  :auto-connect="true"
                  :demand-stream="videoSlots.primary !== 'roof_rgb'"
                  prominent
                  @connect-request="onVideoCardConnectRequest(videoSlots.primary)"
                  @manual-disconnect="onVideoCardManualDisconnect(videoSlots.primary, 'primary')"
                />
                <div v-else-if="cloudPaused" class="op-video-standby" data-testid="op-video-paused-primary">
                  <strong>云端接收已关闭 · 视频已暂停</strong>
                  <small>管理员恢复云端连接后将自动重新拉流</small>
                </div>
                <div v-else class="op-video-standby" data-testid="op-video-standby-primary">
                  <strong>{{ sensorLabel(videoSlots.primary) }} · 待机未拉流</strong>
                  <small>按需开启省 5G 流量 ({{ sensorOption(videoSlots.primary).bandwidthHint }}) · 300s 无观看自动停流</small>
                  <button
                    type="button"
                    class="op-standby-open-btn"
                    data-testid="op-video-enable-primary"
                    data-audit-ignore
                    @click="toggleSensorStream(videoSlots.primary, true, 'primary')"
                  >
                    开启 {{ sensorOption(videoSlots.primary).shortLabel }} 画面
                  </button>
                </div>
              </div>
            </div>

            <!-- 右侧上下两路按需位（默认：上=雷达深度待机，下=红外热成像待机，支持一键开启/关闭及任意切换） -->
            <div class="op-vslot-stack">
              <div class="op-vslot op-vslot-sub" data-testid="op-video-slot-topRight">
                <div class="op-vslot-bar">
                  <span class="op-vslot-title">{{ sensorLabel(videoSlots.topRight) }}</span>
                  <div v-if="isDepthSource(videoSlots.topRight)" class="op-depth-legend compact">
                    <span>0.5m</span><span class="op-depth-bar" /><span>12m+</span>
                  </div>
                  <div class="op-vslot-controls">
                    <button
                      v-if="sensorEnabled[videoSlots.topRight]"
                      type="button"
                      class="op-vpower-btn off"
                      data-testid="op-video-disable-topRight"
                      data-audit-ignore
                      @click="toggleSensorStream(videoSlots.topRight, false, 'topRight')"
                    >
                      关闭
                    </button>
                    <div class="op-vslot-chips" role="group" aria-label="右上画面切换传感器">
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.topRight === 'roof_rgb' }"
                        data-testid="op-slot-topRight-roof_rgb"
                        data-audit-ignore
                        @click="assignVideoSlot('topRight', 'roof_rgb')"
                      >
                        RGB
                      </button>
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.topRight === 'depth_lidar' }"
                        data-testid="op-slot-topRight-depth_front"
                        data-audit-ignore
                        @click="assignVideoSlot('topRight', 'depth_lidar')"
                      >
                        前深
                      </button>
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.topRight === 'depth_lidar_rear' }"
                        data-testid="op-slot-topRight-depth_rear"
                        data-audit-ignore
                        @click="assignVideoSlot('topRight', 'depth_lidar_rear')"
                      >
                        后深
                      </button>
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.topRight === 'roof_thermal' }"
                        data-testid="op-slot-topRight-roof_thermal"
                        data-audit-ignore
                        @click="assignVideoSlot('topRight', 'roof_thermal')"
                      >
                        红外
                      </button>
                    </div>
                  </div>
                </div>
                <div class="op-vslot-player">
                  <VideoCard
                    v-if="sensorEnabled[videoSlots.topRight] && !cloudPaused"
                    :key="`topRight-${videoSlots.topRight}`"
                    :stream="streamsByType[videoSlots.topRight]"
                    :title="sensorLabel(videoSlots.topRight)"
                    :active="true"
                    :auto-connect="true"
                    :demand-stream="videoSlots.topRight !== 'roof_rgb'"
                    prominent
                    @connect-request="onVideoCardConnectRequest(videoSlots.topRight)"
                    @manual-disconnect="onVideoCardManualDisconnect(videoSlots.topRight, 'topRight')"
                  />
                  <div v-else-if="cloudPaused" class="op-video-standby compact">
                    <strong>云端接收已关闭</strong>
                    <small>已暂停视频拉流</small>
                  </div>
                  <div v-else class="op-video-standby compact" data-testid="op-video-standby-topRight">
                    <strong>{{ sensorLabel(videoSlots.topRight) }} · 按需开启</strong>
                    <small>默认关闭省流量 ({{ sensorOption(videoSlots.topRight).bandwidthHint }}) · 300s 自动停流</small>
                    <button
                      type="button"
                      class="op-standby-open-btn"
                      data-testid="op-video-enable-topRight"
                      data-audit-ignore
                      @click="toggleSensorStream(videoSlots.topRight, true, 'topRight')"
                    >
                      开启 {{ sensorOption(videoSlots.topRight).shortLabel }} 画面
                    </button>
                  </div>
                </div>
              </div>

              <div class="op-vslot op-vslot-sub" data-testid="op-video-slot-bottomRight">
                <div class="op-vslot-bar">
                  <span class="op-vslot-title">{{ sensorLabel(videoSlots.bottomRight) }}</span>
                  <div v-if="isDepthSource(videoSlots.bottomRight)" class="op-depth-legend compact">
                    <span>0.5m</span><span class="op-depth-bar" /><span>12m+</span>
                  </div>
                  <div class="op-vslot-controls">
                    <button
                      v-if="sensorEnabled[videoSlots.bottomRight]"
                      type="button"
                      class="op-vpower-btn off"
                      data-testid="op-video-disable-bottomRight"
                      data-audit-ignore
                      @click="toggleSensorStream(videoSlots.bottomRight, false, 'bottomRight')"
                    >
                      关闭
                    </button>
                    <div class="op-vslot-chips" role="group" aria-label="右下画面切换传感器">
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.bottomRight === 'roof_rgb' }"
                        data-testid="op-slot-bottomRight-roof_rgb"
                        data-audit-ignore
                        @click="assignVideoSlot('bottomRight', 'roof_rgb')"
                      >
                        RGB
                      </button>
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.bottomRight === 'depth_lidar' }"
                        data-testid="op-slot-bottomRight-depth_front"
                        data-audit-ignore
                        @click="assignVideoSlot('bottomRight', 'depth_lidar')"
                      >
                        前深
                      </button>
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.bottomRight === 'depth_lidar_rear' }"
                        data-testid="op-slot-bottomRight-depth_rear"
                        data-audit-ignore
                        @click="assignVideoSlot('bottomRight', 'depth_lidar_rear')"
                      >
                        后深
                      </button>
                      <button
                        type="button"
                        class="op-vchip"
                        :class="{ active: videoSlots.bottomRight === 'roof_thermal' }"
                        data-testid="op-slot-bottomRight-roof_thermal"
                        data-audit-ignore
                        @click="assignVideoSlot('bottomRight', 'roof_thermal')"
                      >
                        红外
                      </button>
                    </div>
                  </div>
                </div>
                <div class="op-vslot-player">
                  <VideoCard
                    v-if="sensorEnabled[videoSlots.bottomRight] && !cloudPaused"
                    :key="`bottomRight-${videoSlots.bottomRight}`"
                    :stream="streamsByType[videoSlots.bottomRight]"
                    :title="sensorLabel(videoSlots.bottomRight)"
                    :active="true"
                    :auto-connect="true"
                    :demand-stream="videoSlots.bottomRight !== 'roof_rgb'"
                    prominent
                    @connect-request="onVideoCardConnectRequest(videoSlots.bottomRight)"
                    @manual-disconnect="onVideoCardManualDisconnect(videoSlots.bottomRight, 'bottomRight')"
                  />
                  <div v-else-if="cloudPaused" class="op-video-standby compact">
                    <strong>云端接收已关闭</strong>
                    <small>已暂停视频拉流</small>
                  </div>
                  <div v-else class="op-video-standby compact" data-testid="op-video-standby-bottomRight">
                    <strong>{{ sensorLabel(videoSlots.bottomRight) }} · 按需开启</strong>
                    <small>默认关闭省流量 ({{ sensorOption(videoSlots.bottomRight).bandwidthHint }}) · 300s 自动停流</small>
                    <button
                      type="button"
                      class="op-standby-open-btn"
                      data-testid="op-video-enable-bottomRight"
                      data-audit-ignore
                      @click="toggleSensorStream(videoSlots.bottomRight, true, 'bottomRight')"
                    >
                      开启 {{ sensorOption(videoSlots.bottomRight).shortLabel }} 画面
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        <!-- 卡片 R2：Apple HIG 克制美学综合操作台（顶栏整合：标题 + 指令下发回执胶囊 + ROS网关与控制状态 + 快捷切换） -->
        <section class="op-card op-console-card" data-testid="operator-console-card">
          <header class="op-card-head op-console-head">
            <div class="op-head-title">
              <span class="op-dot" />
              <h2>综合操作台</h2>
            </div>

            <!-- 中间焦点区：精心设计的 Apple 风格指令下发回执栏（固定占位防布局抖动） -->
            <div
              class="op-cmd-dispatch-bar"
              :class="commandReceipt ? `state-${commandReceipt.status.toLowerCase()}` : 'state-idle'"
              role="status"
              :title="
                commandReceipt
                  ? `${commandReceipt.label}：${commandReceipt.message} (${commandReceipt.at})`
                  : '指令通道就绪，下发操作后在此实时显示车端执行回执'
              "
              data-testid="op-command-receipt"
            >
              <span class="op-cmd-dispatch-badge">
                <i class="op-cmd-dispatch-dot" />
                {{
                  !commandReceipt
                    ? '指令就绪'
                    : commandReceipt.status === 'ACCEPTED'
                      ? '已执行'
                      : commandReceipt.status === 'REJECTED'
                        ? '已拒绝'
                        : commandReceipt.status === 'TIMEOUT'
                          ? '回执超时'
                          : '下发中'
                }}
              </span>
              <span v-if="commandReceipt" class="op-cmd-dispatch-text">
                <b>{{ commandReceipt.label }}</b>
                <span class="op-cmd-dispatch-msg">{{ commandReceipt.message }}</span>
              </span>
              <span v-else class="op-cmd-dispatch-placeholder">等待操作指令 · 车端回执实时同步</span>
              <span v-if="commandReceipt?.at" class="op-cmd-dispatch-time">{{ commandReceipt.at }}</span>
            </div>

            <!-- 右侧：ROS网关 + 控制准入状态胶囊 -->
            <div class="op-console-head-right">
              <div class="op-console-sys-group">
                <span
                  v-if="rosGatewayConnected !== null"
                  class="op-sys-pill"
                  :class="rosGatewayConnected ? 'ok' : 'bad'"
                  data-testid="op-ros-gateway-chip"
                >
                  <i />ROS网关 {{ rosGatewayConnected ? '已连' : '断开' }}
                </span>
                <span
                  class="op-sys-pill"
                  :class="motionFrozen ? 'warn' : 'ok'"
                  data-testid="op-control-gate-chip"
                >
                  <i />{{ motionFrozen ? '控制冻结' : '控制就绪' }}
                </span>
              </div>
            </div>
          </header>

          <div class="op-console-body">
            <!-- 上排：方案 A 语音转文字播报（/voice/speak） + 防火布快捷控制 -->
            <div class="op-quick-row">
              <div class="op-subpanel op-voice-subpanel" data-testid="operator-voice-card">
                <div class="op-subpanel-head">
                  <div class="op-voice-head-left">
                    <h3>语音转文字播报 (TTS)</h3>
                    <div
                      class="op-mic-meter"
                      :class="{ active: pttActive }"
                      title="实时麦克风收音电平"
                      data-testid="op-mic-meter"
                    >
                      <span class="op-mic-meter-fill" :style="{ width: `${micLevel}%` }" />
                    </div>
                  </div>
                  <div class="op-voice-head-right">
                    <select
                      v-if="micDevices.length >= 1"
                      v-model="selectedMicId"
                      class="op-mic-select"
                      aria-label="选择麦克风"
                      title="当前收音麦克风（插拔 USB 麦克风自动优先选中）"
                      data-testid="op-mic-select"
                    >
                      <option v-for="m in micDevices" :key="m.deviceId" :value="m.deviceId">
                        {{ m.label }}
                      </option>
                    </select>
                    <span class="op-mini-tag">
                      {{ pttActive ? `收音中 ${pttSeconds.toFixed(1)}s` : sttStatusText || '车载喇叭 /voice/speak' }}
                    </span>
                  </div>
                </div>

                <!-- 第一行：长按说话松开结束收音转文字 + 可编辑播报输入框 + 单次/循环/停止 -->
                <div class="op-voice-compose-row">
                  <button
                    type="button"
                    class="op-ptt-pill"
                    :class="{ recording: pttActive }"
                    data-testid="op-ptt-btn"
                    data-audit-ignore
                    @pointerdown.prevent="onPttPointerDown"
                    @pointerup.prevent="onPttPointerUp"
                    @pointercancel="onPttPointerUp"
                    @contextmenu.prevent
                  >
                    <span class="op-ptt-dot" />
                    <strong>{{ pttActive ? `松开发送 ${pttSeconds.toFixed(1)}s` : '按住说话' }}</strong>
                  </button>
                  <input
                    v-model="voiceText"
                    type="text"
                    class="op-voice-input"
                    maxlength="120"
                    placeholder="按住左侧说话松开自动播报，或直接输入文字…"
                    data-testid="op-voice-input"
                    @keyup.enter="sendVoiceSpeak(voiceText, voiceLoop, 'enter_key')"
                  />
                  <button
                    type="button"
                    class="op-voice-act primary"
                    data-testid="op-voice-send-btn"
                    data-audit-ignore
                    @click="sendVoiceSpeak(voiceText, false, 'single_btn')"
                  >
                    播报
                  </button>
                  <button
                    type="button"
                    class="op-voice-act"
                    :class="{ active: voiceLoop }"
                    data-testid="op-voice-loop-btn"
                    data-audit-ignore
                    @click="voiceLoop = !voiceLoop; if (voiceLoop && voiceText.trim()) sendVoiceSpeak(voiceText, true, 'loop_btn')"
                  >
                    {{ voiceLoop ? '循环中' : '循环' }}
                  </button>
                  <button
                    type="button"
                    class="op-voice-act danger"
                    data-testid="op-voice-stop-btn"
                    data-audit-ignore
                    @click="stopVoiceSpeak"
                  >
                    停止
                  </button>
                </div>

                <!-- 第二行：4 条 R002 实车快捷播报短语 -->
                <div class="op-broadcast-row">
                  <button
                    v-for="item in QUICK_BROADCASTS"
                    :key="item.code"
                    type="button"
                    class="op-broadcast-chip"
                    data-audit-ignore
                    @click="triggerQuickBroadcast(item)"
                  >
                    {{ item.label }}
                  </button>
                </div>
              </div>

              <div class="op-subpanel op-shield-subpanel" data-testid="operator-device-card">
                <div class="op-subpanel-head">
                  <h3>防火布一键展开</h3>
                  <span class="op-mini-muted-tag">
                    {{ blanketSequence?.state === 'PAUSED' ? '异常暂停' : '限位联锁' }}
                  </span>
                </div>
                <div class="op-shield-btns op-shield-tall">
                  <button
                    v-if="blanketSequence?.state === 'PAUSED' && blanketSequence.can_resume"
                    type="button"
                    class="op-btn-shield deploy"
                    data-testid="op-blanket-resume-quick"
                    data-audit-ignore
                    @click="onFireBlanketResume"
                  >
                    ✓ 恢复继续展开
                  </button>
                  <button
                    v-else
                    type="button"
                    class="op-btn-shield deploy"
                    :disabled="!isVehicleStarted"
                    :title="isVehicleStarted ? '一键展开防火布（升降→放绳+开门→限位复核→伸出→开水阀）' : '请先启动车辆'"
                    data-testid="op-blanket-deploy"
                    data-audit-ignore
                    @click="onFireBlanketDeploy"
                  >
                    一键展开防火布
                  </button>
                  <button
                    type="button"
                    class="op-btn-shield stop-soft"
                    :disabled="!isVehicleStarted"
                    :title="isVehicleStarted ? '立即停止全部执行机构' : '请先启动车辆'"
                    data-testid="op-blanket-stop-quick"
                    data-audit-ignore
                    @click="onMechFireBlanketStop"
                  >
                    机构全部停止
                  </button>
                </div>
              </div>
            </div>

            <!-- 下排：三列紧凑均衡控制矩阵（所有按钮 38px 高度对齐，消除空旷感） -->
            <div class="op-deck-grid op-deck-3col">
              <div class="op-deck-group op-deck-vehicle">
                <div class="op-deck-head op-vehicle-head-compact">
                  <h3>智能车状态</h3>
                  <div class="op-vehicle-mini-pills">
                    <span
                      class="op-head-mini-pill"
                      :class="`chassis-${chassisModeDisplay.tone}`"
                      data-testid="op-chassis-mode-badge"
                    >
                      底盘:{{ chassisModeDisplay.text }}
                    </span>
                    <span
                      class="op-head-mini-pill"
                      :class="{ fault: activeWheelFaults.length > 0 }"
                      data-testid="op-wheel-fault-badge"
                    >
                      舵轮:{{ activeWheelFaults.length ? `${activeWheelFaults.length}故障` : '8路正常' }}
                    </span>
                    <span
                      class="op-deck-mini-status"
                      :class="{ on: isVehicleStarted, starting: isVehicleStarting }"
                      data-testid="op-vehicle-started-badge"
                    >
                      {{
                        robot?.online_state !== 'ONLINE'
                          ? '待连'
                          : isVehicleStarting
                            ? '启动中'
                            : isVehicleStarted
                              ? '已启动'
                              : '未启动'
                      }}
                    </span>
                  </div>
                </div>
                <div class="op-btn-row-2">
                  <button
                    type="button"
                    class="op-ind-btn"
                    :class="isVehicleStarted ? 'neutral' : 'primary'"
                    :disabled="isVehicleStarting && !isVehicleStarted"
                    :data-testid="isVehicleStarted ? 'op-shutdown-vehicle' : 'op-start-vehicle'"
                    data-audit-ignore
                    @click="onToggleVehiclePower"
                  >
                    {{
                      isVehicleStarted
                        ? '关闭车辆'
                        : isVehicleStarting
                          ? '启动中...'
                          : '启动车辆'
                    }}
                  </button>
                  <button
                    type="button"
                    class="op-ind-btn warn-tint"
                    :disabled="props.robot?.online_state !== 'ONLINE'"
                    title="高优先级一键清除全部巡逻/导航/遥控/机构运行状态，保证运行态归零、下一任务立即可执行"
                    data-testid="op-stop-all-tasks"
                    data-audit-ignore
                    @click="onStopAllTasks"
                  >
                    停止/清除任务
                  </button>
                </div>
                <div class="op-btn-row-2">
                  <button
                    type="button"
                    class="op-ind-btn"
                    :class="leftPanelTab === 'manual' ? 'primary' : 'neutral'"
                    :disabled="(!isVehicleStarted && leftPanelTab !== 'manual') || hasActiveMechanismMotion"
                    :title="
                      !isVehicleStarted
                        ? '请先启动车辆'
                        : hasActiveMechanismMotion
                          ? '执行机构正在动作中，安全联锁禁止切换手动遥控'
                          : '进入全向手动遥控（自动切为可遥控模式并开启 RGB + 前后雷达深度图）'
                    "
                    data-testid="op-open-manual-btn"
                    data-audit-ignore
                    @click="switchLeftTab(leftPanelTab === 'manual' ? 'logs' : 'manual')"
                  >
                    {{ leftPanelTab === 'manual' ? '关闭遥控' : '手动遥控' }}
                  </button>
                  <button
                    type="button"
                    class="op-ind-btn"
                    :class="leftPanelTab === 'mechanisms' ? 'primary' : 'neutral'"
                    :disabled="!isVehicleStarted && leftPanelTab !== 'mechanisms'"
                    :title="isVehicleStarted ? '打开 5 组执行机构与 8 路限位控制面板' : '请先启动车辆'"
                    data-testid="op-device-details-btn"
                    data-audit-ignore
                    @click="switchLeftTab(leftPanelTab === 'mechanisms' ? 'logs' : 'mechanisms')"
                  >
                    {{ leftPanelTab === 'mechanisms' ? '关闭机构' : '控制机构' }}
                  </button>
                </div>
              </div>

              <div class="op-deck-group">
                <div class="op-deck-head">
                  <h3>固定路线导航巡检</h3>
                  <select
                    v-if="authorizedRoutes.length"
                    :value="selectedPatrolRoute?.id || ''"
                    class="op-deck-route-select"
                    aria-label="选择巡检路径"
                    data-testid="op-patrol-route-select"
                    @change="selectPatrolRoute(($event.target as HTMLSelectElement).value)"
                  >
                    <option v-for="r in authorizedRoutes" :key="r.id" :value="r.id">
                      路线{{ r.route_no }} · {{ r.waypoint_count }}点
                    </option>
                  </select>
                  <span v-else class="op-deck-mini-status">遇障停车</span>
                </div>
                <div class="op-btn-grid-2x2">
                  <button
                    type="button"
                    class="op-ind-btn primary"
                    :disabled="isVehicleMotionLockedByMechanism"
                    :title="isVehicleMotionLockedByMechanism ? '控制机构操作中，安全联锁禁止车辆移动' : '按所选巡检路径开始巡逻'"
                    data-testid="op-start-patrol"
                    data-audit-ignore
                    @click="onStartPatrol"
                  >
                    开始巡逻
                  </button>
                  <button
                    type="button"
                    class="op-ind-btn neutral"
                    data-testid="op-stop-patrol"
                    data-audit-ignore
                    @click="onStopPatrol"
                  >
                    停止巡逻
                  </button>
                  <button
                    type="button"
                    class="op-ind-btn neutral"
                    :disabled="isVehicleMotionLockedByMechanism"
                    :title="isVehicleMotionLockedByMechanism ? '控制机构操作中，安全联锁禁止车辆移动' : '从断点继续巡逻'"
                    data-testid="op-resume-patrol"
                    data-audit-ignore
                    @click="onResumePatrol"
                  >
                    恢复巡逻
                  </button>
                  <button
                    type="button"
                    class="op-ind-btn neutral"
                    :disabled="isVehicleMotionLockedByMechanism"
                    :title="isVehicleMotionLockedByMechanism ? '控制机构操作中，安全联锁禁止车辆移动' : '沿返航路径回原点'"
                    data-testid="op-return-home"
                    data-audit-ignore
                    @click="onReturnHome"
                  >
                    一键返航
                  </button>
                </div>
              </div>

              <div class="op-deck-group">
                <div class="op-deck-head">
                  <h3>车位定点前往</h3>
                  <span class="op-deck-mini-status">01~{{ slotOptions.length }}</span>
                </div>
                <div class="op-slot-nav-row">
                  <select
                    class="op-slot-select"
                    :value="selectedSlotCode"
                    aria-label="选择目标车位"
                    data-testid="op-slot-select"
                    @change="emit('update:selectedSlotCode', ($event.target as HTMLSelectElement).value)"
                  >
                    <option v-for="s in slotOptions" :key="s.id" :value="s.code">{{ s.code }} 号车位</option>
                  </select>
                  <button
                    type="button"
                    class="op-ind-btn primary"
                    :disabled="isVehicleMotionLockedByMechanism"
                    :title="isVehicleMotionLockedByMechanism ? '控制机构操作中，安全联锁禁止车辆移动' : '前往所选目标车位'"
                    data-testid="op-goto-slot"
                    data-audit-ignore
                    @click="onNavigateToSlot"
                  >
                    前往目标
                  </button>
                </div>
                <div class="op-btn-row-2">
                  <button
                    type="button"
                    class="op-ind-btn neutral"
                    data-testid="op-stop-target"
                    data-audit-ignore
                    @click="onStopTarget"
                  >
                    停止前往目标
                  </button>
                  <button
                    type="button"
                    class="op-ind-btn neutral"
                    :disabled="isVehicleMotionLockedByMechanism"
                    :title="isVehicleMotionLockedByMechanism ? '控制机构操作中，安全联锁禁止车辆移动' : '目标点左移退出并回原点'"
                    data-testid="op-spot-return"
                    data-audit-ignore
                    @click="onSpotReturn"
                  >
                    返回
                  </button>
                </div>
              </div>
            </div>
          </div>

          <footer class="op-safety-bar" :class="{ latched: isEstopActive }">
            <button
              v-if="!isEstopActive"
              type="button"
              class="op-estop-btn"
              data-testid="op-estop-btn"
              data-audit-ignore
              @click="onEmergencyStop"
            >
              ■ 紧急停止 (E-STOP) · 一键立即锁零
            </button>
            <button
              v-else
              type="button"
              class="op-reset-estop-btn is-latched"
              data-testid="op-reset-estop-btn"
              data-audit-ignore
              @click="onResetEstop"
            >
              ⚠ 急停已锁存 · 点击解除急停
            </button>
          </footer>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.op-cockpit {
  width: 100%;
  height: calc(100vh - 58px);
  min-height: 760px;
  padding: 10px 14px 12px;
  background: #f5f5f7;
  font-family: -apple-system, BlinkMacSystemFont, 'SF Pro Text', 'PingFang SC', 'Segoe UI', sans-serif;
  color: #1d1d1f;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  position: relative;
  overflow: hidden;
  -webkit-font-smoothing: antialiased;
}

.op-toast {
  position: fixed;
  top: 64px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 60;
  background: rgba(15, 23, 42, 0.92);
  color: #ffffff;
  font-size: 12.5px;
  font-weight: 600;
  padding: 6px 16px;
  border-radius: 999px;
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.24);
  pointer-events: none;
}

.op-blanket-modal-mask {
  position: fixed;
  inset: 0;
  z-index: 90;
  background: rgba(15, 23, 42, 0.56);
  backdrop-filter: blur(3px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}

.op-blanket-modal {
  width: min(640px, 96vw);
  background: #ffffff;
  border: 2px solid #dc2626;
  border-radius: 14px;
  box-shadow: 0 20px 50px rgba(15, 23, 42, 0.35);
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.op-blanket-modal-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 16px;
  background: #fef2f2;
  border-bottom: 1px solid #fecaca;
}

.op-blanket-modal-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.op-blanket-modal-title h3 {
  margin: 0;
  font-size: 15px;
  color: #991b1b;
}

.op-blanket-modal-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: #dc2626;
  color: #ffffff;
  font-size: 11px;
  font-weight: 700;
}

.op-blanket-modal-close {
  border: 1px solid #fca5a5;
  background: #ffffff;
  color: #991b1b;
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 12px;
  cursor: pointer;
}

.op-blanket-modal-body {
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.op-blanket-fault-box {
  padding: 10px 12px;
  border-radius: 8px;
  background: #fff7ed;
  border: 1px solid #fed7aa;
  color: #9a3412;
  font-size: 13px;
  line-height: 1.5;
}

.op-blanket-steps {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.op-blanket-step-chip {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  font-size: 12px;
  color: #334155;
}

.op-blanket-step-chip em {
  margin-left: auto;
  font-style: normal;
  font-weight: 700;
  font-size: 11px;
}

.op-blanket-step-chip.st-done {
  background: #ecfdf5;
  border-color: #a7f3d0;
  color: #065f46;
}

.op-blanket-step-chip.st-paused {
  background: #fef2f2;
  border-color: #f87171;
  color: #991b1b;
}

.op-blanket-step-chip.st-running {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.op-blanket-step-num {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: rgba(15, 23, 42, 0.1);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 700;
}

.op-blanket-limits-box {
  padding: 10px 12px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.op-blanket-limits-title {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  margin-bottom: 6px;
}

.op-blanket-limits-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.op-blanket-limit-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.op-blanket-limit-pill i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
}

.op-blanket-limit-pill.ok {
  background: #dcfce7;
  color: #166534;
}

.op-blanket-limit-pill.ok i {
  background: #16a34a;
}

.op-blanket-limit-pill.warn {
  background: #fee2e2;
  color: #991b1b;
}

.op-blanket-limit-pill.warn i {
  background: #dc2626;
}

.op-blanket-modal-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 16px;
  background: #f8fafc;
  border-top: 1px solid #e2e8f0;
}

/* 顶栏嵌入告警条（位于最上方任务栏内，固定高度 30px，绝不挤压地图与视频区域） */
.op-alarm-ribbon {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  max-width: 100%;
  height: 30px;
  padding: 0 8px 0 6px;
  border-radius: 999px;
  background: linear-gradient(90deg, #fef2f2 0%, #fee2e2 100%);
  border: 1.5px solid #ef4444;
  box-shadow: 0 2px 8px rgba(220, 38, 38, 0.14);
}

.op-alarm-ribbon.is-topbar-inline {
  margin: 0;
  flex: 0 1 auto;
}

.op-alarm-ribbon.is-floating-fallback {
  position: fixed;
  top: 12px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 80;
  max-width: min(760px, 92vw);
}

.op-alarm-ribbon-left {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  overflow: hidden;
  font-size: 12px;
  color: #7f1d1d;
}

.op-alarm-ribbon-left strong {
  white-space: nowrap;
  flex: 0 0 auto;
  font-weight: 700;
}

.op-alarm-badge {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 8px;
  border-radius: 999px;
  background: #dc2626;
  color: #ffffff;
  font-size: 11px;
  font-weight: 800;
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-alarm-meta {
  font-size: 11.5px;
  color: #991b1b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}

.op-alarm-ribbon-actions {
  display: flex;
  align-items: center;
  gap: 5px;
  flex: 0 0 auto;
}

.op-alarm-act {
  height: 22px;
  padding: 0 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}

.op-alarm-act.primary {
  border: none;
  background: #dc2626;
  color: #ffffff;
}

.op-alarm-act.ghost {
  border: 1px solid #fca5a5;
  background: #ffffff;
  color: #991b1b;
}

.op-alarm-ribbon.sev-warning {
  background: linear-gradient(90deg, #fffbeb 0%, #fef3c7 100%);
  border-color: #f59e0b;
  box-shadow: 0 2px 8px rgba(217, 119, 6, 0.14);
}

.op-alarm-ribbon.sev-warning .op-alarm-ribbon-left,
.op-alarm-ribbon.sev-warning .op-alarm-meta {
  color: #92400e;
}

.op-alarm-ribbon.sev-warning .op-alarm-badge,
.op-alarm-ribbon.sev-warning .op-alarm-act.primary {
  background: #d97706;
}

.op-alarm-ribbon.sev-warning .op-alarm-act.ghost {
  border-color: #fcd34d;
  color: #92400e;
}

.op-alarm-ribbon.sev-critical {
  animation: op-alarm-pulse 1.8s ease-in-out infinite;
}

@keyframes op-alarm-pulse {
  0%, 100% {
    box-shadow: 0 2px 8px rgba(220, 38, 38, 0.16);
  }
  50% {
    box-shadow: 0 3px 16px rgba(220, 38, 38, 0.34);
  }
}

.op-obstacle-pill {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 9px;
  border-radius: 999px;
  background: #fef3c7;
  border: 1px solid #f59e0b;
  color: #92400e;
  font-size: 11.5px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
}

.op-obstacle-pill.danger {
  background: #fee2e2;
  border-color: #ef4444;
  color: #b91c1c;
}

.op-obstacle-pill.rear {
  background: #ffedd5;
  border-color: #f97316;
  color: #9a3412;
}

.op-obstacle-pill.rear.danger {
  background: #fee2e2;
  border-color: #ef4444;
  color: #b91c1c;
}

.op-video-obstacle-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 10px;
  border-radius: 999px;
  background: #fef3c7;
  border: 1.5px solid #f59e0b;
  color: #92400e;
  font-size: 12px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.op-video-obstacle-badge.critical {
  background: #dc2626;
  border-color: #991b1b;
  color: #ffffff;
  animation: op-alarm-pulse 1.4s ease-in-out infinite;
}

/* 左侧 41% + 右侧 59%；将更多高度分配给地图与三路视频墙，使下方操作台按钮紧凑饱満不空旷 */
.op-grid {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(640px, 0.82fr) minmax(880px, 1.18fr);
  gap: 12px;
}

.op-col-left {
  min-height: 0;
  display: grid;
  grid-template-rows: minmax(430px, 1.44fr) minmax(335px, 1fr);
  gap: 10px;
}

.op-col-right {
  min-height: 0;
  display: grid;
  grid-template-rows: minmax(455px, 1.54fr) minmax(335px, 1fr);
  gap: 10px;
}

.op-card {
  background: #ffffff;
  border: 1px solid rgba(0, 0, 0, 0.075);
  border-radius: 14px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04), 0 6px 18px rgba(0, 0, 0, 0.025);
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.op-card-head {
  height: 38px;
  flex: 0 0 auto;
  padding: 0 14px;
  border-bottom: 1px solid rgba(0, 0, 0, 0.06);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  background: rgba(255, 255, 255, 0.92);
}

.op-card-head.compact {
  height: 36px;
  padding: 0 14px;
}

.op-head-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.op-head-title h2 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: #1d1d1f;
  white-space: nowrap;
}

.op-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #0071e3;
  flex: 0 0 auto;
}

/* ==================== 左侧任务栏右侧：Apple HIG 独立运行状态胶囊 ==================== */
.op-task-runtime-pill {
  flex: 1 1 auto;
  min-width: 0;
  margin-left: 8px;
  height: 28px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid rgba(0, 0, 0, 0.08);
  background: #f5f5f7;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  overflow: hidden;
  transition: background-color 0.16s ease, border-color 0.16s ease;
}

.op-task-runtime-pill.tone-idle {
  background: rgba(52, 199, 89, 0.09);
  border-color: rgba(52, 199, 89, 0.25);
}

.op-task-runtime-pill.tone-running {
  background: rgba(0, 113, 227, 0.09);
  border-color: rgba(0, 113, 227, 0.26);
}

.op-task-runtime-pill.tone-warning,
.op-task-runtime-pill.tone-paused {
  background: rgba(255, 149, 0, 0.1);
  border-color: rgba(255, 149, 0, 0.28);
}

.op-task-runtime-pill.tone-danger {
  background: rgba(255, 59, 48, 0.1);
  border-color: rgba(255, 59, 48, 0.3);
}

.op-task-runtime-pill.tone-manual {
  background: rgba(175, 82, 222, 0.1);
  border-color: rgba(175, 82, 222, 0.26);
}

.op-task-runtime-tag {
  font-size: 10px;
  font-weight: 600;
  color: #86868b;
  flex: 0 0 auto;
}

.op-task-runtime-label {
  font-size: 12px;
  font-weight: 650;
  color: #1d1d1f;
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-task-runtime-sep {
  color: #aeaeb2;
  flex: 0 0 auto;
}

.op-task-runtime-detail {
  font-size: 11px;
  color: #6e6e73;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}

.op-runtime-pulse {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: #aeaeb2;
}

.op-runtime-pulse.tone-idle {
  background: #34c759;
  box-shadow: 0 0 0 2.5px rgba(52, 199, 89, 0.2);
}

.op-runtime-pulse.tone-running {
  background: #0071e3;
  box-shadow: 0 0 0 2.5px rgba(0, 113, 227, 0.22);
}

.op-runtime-pulse.tone-warning,
.op-runtime-pulse.tone-paused {
  background: #ff9500;
  box-shadow: 0 0 0 2.5px rgba(255, 149, 0, 0.22);
}

.op-runtime-pulse.tone-danger {
  background: #ff3b30;
  box-shadow: 0 0 0 2.5px rgba(255, 59, 48, 0.24);
}

.op-runtime-pulse.tone-manual {
  background: #af52de;
  box-shadow: 0 0 0 2.5px rgba(175, 82, 222, 0.22);
}

/* ==================== 综合操作台顶栏：指令回执胶囊 + ROS网关/控制态 ==================== */
.op-console-head {
  height: 40px;
  padding: 0 12px;
  gap: 10px;
}

.op-cmd-dispatch-bar {
  flex: 1 1 auto;
  min-width: 0;
  height: 28px;
  padding: 0 10px 0 5px;
  border-radius: 999px;
  border: 1px solid rgba(0, 0, 0, 0.08);
  background: #f5f5f7;
  display: flex;
  align-items: center;
  gap: 8px;
  overflow: hidden;
  transition: all 0.16s ease;
}

.op-cmd-dispatch-bar.state-accepted {
  background: rgba(52, 199, 89, 0.08);
  border-color: rgba(52, 199, 89, 0.25);
}

.op-cmd-dispatch-bar.state-pending {
  background: rgba(0, 113, 227, 0.08);
  border-color: rgba(0, 113, 227, 0.25);
}

.op-cmd-dispatch-bar.state-rejected {
  background: rgba(255, 59, 48, 0.08);
  border-color: rgba(255, 59, 48, 0.28);
}

.op-cmd-dispatch-bar.state-timeout {
  background: rgba(255, 149, 0, 0.1);
  border-color: rgba(255, 149, 0, 0.3);
}

.op-cmd-dispatch-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 20px;
  padding: 0 8px;
  border-radius: 999px;
  background: #ffffff;
  border: 1px solid rgba(0, 0, 0, 0.07);
  font-size: 10.5px;
  font-weight: 650;
  color: #48484a;
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-cmd-dispatch-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #8e8e93;
}

.op-cmd-dispatch-bar.state-accepted .op-cmd-dispatch-badge {
  color: #1f7a38;
  border-color: rgba(52, 199, 89, 0.25);
}
.op-cmd-dispatch-bar.state-accepted .op-cmd-dispatch-dot {
  background: #34c759;
}

.op-cmd-dispatch-bar.state-pending .op-cmd-dispatch-badge {
  color: #0071e3;
  border-color: rgba(0, 113, 227, 0.25);
}
.op-cmd-dispatch-bar.state-pending .op-cmd-dispatch-dot {
  background: #0071e3;
}

.op-cmd-dispatch-bar.state-rejected .op-cmd-dispatch-badge {
  color: #c92a22;
  border-color: rgba(255, 59, 48, 0.28);
}
.op-cmd-dispatch-bar.state-rejected .op-cmd-dispatch-dot {
  background: #ff3b30;
}

.op-cmd-dispatch-bar.state-timeout .op-cmd-dispatch-badge {
  color: #a84e00;
  border-color: rgba(255, 149, 0, 0.3);
}
.op-cmd-dispatch-bar.state-timeout .op-cmd-dispatch-dot {
  background: #ff9500;
}

.op-cmd-dispatch-text {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  font-size: 11.5px;
  color: #1d1d1f;
}

.op-cmd-dispatch-text b {
  font-weight: 650;
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-cmd-dispatch-msg {
  color: #6e6e73;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}

.op-cmd-dispatch-placeholder {
  font-size: 11px;
  color: #86868b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.op-cmd-dispatch-time {
  margin-left: auto;
  font-size: 10.5px;
  color: #86868b;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-console-head-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.op-console-sys-group {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px;
  border-radius: 999px;
  background: rgba(118, 118, 128, 0.08);
}

.op-sys-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  background: #ffffff;
  font-size: 11px;
  font-weight: 600;
  color: #48484a;
  white-space: nowrap;
}

.op-sys-pill i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #aeaeb2;
}

.op-sys-pill.ok {
  color: #1f7a38;
}
.op-sys-pill.ok i {
  background: #34c759;
}

.op-sys-pill.warn {
  color: #a84e00;
}
.op-sys-pill.warn i {
  background: #ff9500;
}

.op-sys-pill.bad {
  color: #c92a22;
}
.op-sys-pill.bad i {
  background: #ff3b30;
}

.op-fixed-pill,
.op-mini-tag {
  font-size: 11px;
  font-weight: 600;
  color: #3b5998;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 999px;
  padding: 1px 8px;
  white-space: nowrap;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.op-lock-pill {
  font-size: 11px;
  font-weight: 600;
  color: #b45309;
  background: #fff7ed;
  border: 1px solid #fed7aa;
  border-radius: 999px;
  padding: 2px 9px;
}

.op-map-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
}

.op-mini-btn {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 11.5px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 6px;
  cursor: pointer;
}

.op-mini-btn.active {
  background: #eff6ff;
  border-color: #146cff;
  color: #146cff;
}

/* ==================== 左侧地图 ==================== */
.op-map-stage {
  flex: 1 1 auto;
  min-height: 0;
  position: relative;
  background: #f5f7fb;
  display: flex;
}

.op-map-stage :deep(.scene-map) {
  width: 100%;
  height: 100%;
}

.op-fallback-map {
  position: relative;
  width: 100%;
  height: 100%;
  display: flex;
  background: #f5f7fb;
}

.op-fallback-svg {
  width: 100%;
  height: 100%;
  display: block;
}

.op-fallback-slot {
  fill: rgba(37, 99, 235, 0.14);
  stroke: #2563eb;
  stroke-width: 4;
  cursor: pointer;
  transition: fill 0.15s ease;
}

.op-fallback-slot:hover {
  fill: rgba(37, 99, 235, 0.32);
}

.op-fallback-slot.selected {
  fill: rgba(6, 182, 212, 0.36);
  stroke: #0284c7;
  stroke-width: 7;
}

.op-fallback-slot-label {
  font-size: 32px;
  font-weight: 800;
  fill: #ffffff;
  pointer-events: none;
  paint-order: stroke;
  stroke: rgba(15, 23, 42, 0.92);
  stroke-width: 7px;
  stroke-linejoin: round;
}

.op-fallback-slot-label.selected {
  fill: #fef08a;
  stroke: #0f172a;
}

.op-map-head {
  min-height: 38px;
  height: auto;
  padding: 5px 12px;
  flex-wrap: wrap;
}

.op-map-head-left {
  flex-wrap: wrap;
  gap: 6px;
}

.op-map-meta-chip,
.op-map-coords-chip,
.op-map-status-chip {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.op-map-meta-chip {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1d4ed8;
}

.op-map-coords-chip {
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  color: #334155;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.op-map-status-chip.tone-ok,
.op-map-status-chip.tone-live {
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #047857;
}

.op-map-status-chip.tone-loading,
.op-map-status-chip.tone-warn {
  background: #fffbeb;
  border: 1px solid #fcd34d;
  color: #b45309;
}

.op-map-status-chip.tone-error {
  background: #fef2f2;
  border: 1px solid #fca5a5;
  color: #b91c1c;
}

.op-map-status-chip.tone-muted {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  color: #64748b;
}

.op-map-foot {
  min-height: 30px;
  height: auto;
  flex: 0 0 auto;
  padding: 4px 12px;
  border-top: 1px solid #edf2f7;
  background: #f8fafc;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: #475569;
}

.op-map-foot-legend {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: #64748b;
  font-size: 11px;
}

.op-map-foot-legend span {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.op-slot-swatch {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  background: rgba(37, 99, 235, 0.16);
  border: 1.5px solid #2563eb;
}

.op-route-dash {
  display: inline-block;
  width: 14px;
  border-top: 2px dashed #146cff;
}

.op-mini-kv.chassis-auto {
  background: #ecfdf5;
  border-color: #a7f3d0;
  color: #065f46;
}

.op-mini-kv.chassis-manual {
  background: #fffbeb;
  border-color: #fcd34d;
  color: #92400e;
}

.op-mini-kv.chassis-rc {
  background: #fef2f2;
  border-color: #f87171;
  color: #b91c1c;
}

.op-mini-kv.chassis-muted {
  background: #f8fafc;
  border-color: #e2e8f0;
  color: #64748b;
}

.op-map-foot b {
  color: #0f172a;
}

.op-map-foot b.accent {
  color: #146cff;
}

/* ==================== 左下：任务日志 / 全向手动遥控 / 5组实车机构详情 ==================== */
.op-left-tabs {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: nowrap;
  overflow-x: auto;
}

.op-left-tab {
  height: 26px;
  padding: 0 10px;
  border-radius: 7px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #475569;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}

.op-left-tab.active {
  background: #146cff;
  border-color: #146cff;
  color: #ffffff;
}

.op-left-tab:disabled {
  background: #f1f5f9;
  border-color: #e2e8f0;
  color: #94a3b8;
  cursor: not-allowed;
  opacity: 0.68;
}

.op-sched-form {
  flex: 0 0 auto;
  padding: 7px 12px;
  border-bottom: 1px solid #edf2f7;
  display: flex;
  align-items: flex-end;
  gap: 7px;
  background: #ffffff;
}

.op-field {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 11px;
  font-weight: 600;
  color: #64748b;
}

.op-field-name {
  flex: 1.3;
  min-width: 110px;
}

.op-field-num {
  width: 56px;
}

.op-field input {
  height: 30px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 0 7px;
  font-size: 12px;
  color: #0f172a;
}

.op-sched-btns {
  display: flex;
  gap: 5px;
}

.op-btn {
  height: 30px;
  padding: 0 12px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.op-btn-primary {
  border: none;
  background: #146cff;
  color: #ffffff;
}

.op-btn-ghost {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #475569;
}

.op-log-table-wrap {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
}

.op-log-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11.5px;
}

.op-log-table th,
.op-log-table td {
  padding: 6px 10px;
  text-align: left;
  border-bottom: 1px solid #f1f5f9;
}

.op-log-table th {
  position: sticky;
  top: 0;
  background: #f8fafc;
  color: #64748b;
  font-weight: 600;
}

.op-log-table .mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
  color: #475569;
}

.op-ok-text {
  color: #059669;
  font-weight: 600;
}

.op-empty-cell {
  text-align: center;
  padding: 18px !important;
  color: #94a3b8;
}

.op-left-pane {
  flex: 1 1 auto;
  min-height: 0;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 7px;
  overflow: hidden;
}

/* 左下：全向 7 键手动遥控（左右满铺，按钮大小合手、无大块空白） */
.op-manual-live {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: 1.48fr 0.78fr;
  gap: 10px;
  align-items: stretch;
}

.op-manual-live-left {
  display: flex;
  min-height: 0;
}

.op-manual-live-right {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 10px;
  min-height: 0;
}

.op-manual-mode-card {
  flex: 1 1 auto;
  background: #f5f5f7;
  border: 1px solid rgba(0, 0, 0, 0.06);
  border-radius: 12px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 10px;
}

.op-manual-mode-status {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 12px;
  border-radius: 10px;
  background: #ffffff;
  border: 1px solid rgba(0, 0, 0, 0.08);
}

.op-manual-mode-status.chassis-auto {
  border-color: rgba(52, 199, 89, 0.28);
  background: linear-gradient(135deg, rgba(52, 199, 89, 0.08), #ffffff);
}

.op-manual-mode-status.chassis-manual,
.op-manual-mode-status.chassis-rc {
  border-color: rgba(255, 149, 0, 0.3);
  background: linear-gradient(135deg, rgba(255, 149, 0, 0.1), #ffffff);
}

.op-manual-mode-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: #aeaeb2;
}

.op-manual-mode-status.chassis-auto .op-manual-mode-dot {
  background: #34c759;
  box-shadow: 0 0 0 3px rgba(52, 199, 89, 0.2);
}

.op-manual-mode-status.chassis-manual .op-manual-mode-dot,
.op-manual-mode-status.chassis-rc .op-manual-mode-dot {
  background: #ff9500;
  box-shadow: 0 0 0 3px rgba(255, 149, 0, 0.22);
}

.op-manual-mode-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.op-manual-mode-copy strong {
  font-size: 13px;
  font-weight: 650;
  color: #1d1d1f;
}

.op-manual-mode-copy span {
  font-size: 11.5px;
  color: #6e6e73;
}

.op-manual-close-btn {
  height: 38px;
  flex: 0 0 auto;
}

.op-manual-mode-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.op-manual-mode-head h4 {
  margin: 0;
  font-size: 12.5px;
  font-weight: 700;
  color: #0f172a;
}

.op-reg-tag {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 10px;
  font-weight: 600;
  color: #475569;
  background: #e2e8f0;
  padding: 1px 6px;
  border-radius: 4px;
}

.op-mode-switch-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 3px;
  padding: 3px;
  border-radius: 9px;
  background: rgba(118, 118, 128, 0.12);
}

.op-mode-btn {
  height: 30px;
  border-radius: 7px;
  border: none;
  background: transparent;
  color: #6e6e73;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.op-mode-btn.active {
  background: #ffffff;
  color: #1d1d1f;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.1), 0 0.5px 1px rgba(0, 0, 0, 0.06);
}

.op-manual-telemetry-card {
  flex: 1 1 auto;
  background: #f5f5f7;
  border: 1px solid rgba(0, 0, 0, 0.06);
  border-radius: 11px;
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 6px;
}

.op-mt-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: #475569;
}

.op-mt-row b {
  color: #0f172a;
}

.op-mt-row b.ok-txt {
  color: #059669;
}

.op-mt-row b.danger-txt {
  color: #dc2626;
}

.op-mt-tip {
  margin: 2px 0 0;
  font-size: 11px;
  color: #64748b;
  line-height: 1.4;
}

/* 左下：Apple HIG 限位驱动 5 组执行器 + 防火罩一键展开 (3×2 均铺) */
.op-mech-summary-strip {
  flex: 0 0 auto;
  padding: 6px 11px;
  border-radius: 10px;
  background: #f5f5f7;
  border: 1px solid rgba(0, 0, 0, 0.06);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  color: #48484a;
}

.op-mech-summary-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.op-interlock-pill {
  padding: 2px 9px;
  border-radius: 999px;
  background: #fff7ed;
  border: 1px solid #fdba74;
  color: #c2410c;
  font-weight: 700;
  white-space: nowrap;
}

.op-wheel-pill {
  padding: 2px 9px;
  border-radius: 999px;
  background: rgba(52, 199, 89, 0.12);
  color: #1f7a38;
  font-weight: 600;
  white-space: nowrap;
}

.op-wheel-pill.fault {
  background: rgba(255, 59, 48, 0.12);
  color: #c92a22;
}

.op-mech-grid {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  grid-template-rows: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.op-mech-card {
  border: 1px solid rgba(0, 0, 0, 0.08);
  border-radius: 11px;
  padding: 9px 10px;
  background: #fbfbfd;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 6px;
  transition: border-color 0.16s ease, background-color 0.16s ease, box-shadow 0.16s ease;
}

.op-mech-card.has-limit-reached {
  border-color: rgba(52, 199, 89, 0.34);
  background: linear-gradient(180deg, rgba(52, 199, 89, 0.06) 0%, #fbfbfd 100%);
}

.op-mech-card.is-group-active {
  border: 1.5px solid #2563eb;
  background: linear-gradient(180deg, #dbeafe 0%, #eff6ff 100%);
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.15);
}

.op-mech-card.is-valve-open {
  border: 1.5px solid #10b981;
  background: linear-gradient(180deg, #d1fae5 0%, #ecfdf5 100%);
  box-shadow: 0 0 0 2px rgba(16, 185, 129, 0.15);
}

.op-mech-card.is-paused-fault {
  border: 1.5px solid #ef4444;
  background: linear-gradient(180deg, #fee2e2 0%, #fef2f2 100%);
}

.op-mech-card--master {
  background: linear-gradient(180deg, rgba(0, 113, 227, 0.05) 0%, #ffffff 100%);
  border-color: rgba(0, 113, 227, 0.22);
}

.op-mech-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.op-mech-head h4 {
  margin: 0;
  font-size: 12.5px;
  font-weight: 700;
  color: #1d1d1f;
  letter-spacing: -0.01em;
}

.op-mech-state-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-mech-pulse-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #ffffff;
  box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.45);
  animation: op-mech-dot-pulse 1.1s ease-in-out infinite;
}

@keyframes op-mech-dot-pulse {
  0%, 100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.45;
    transform: scale(0.8);
  }
}

.op-mech-state-badge.tone-moving {
  background: linear-gradient(135deg, #2563eb, #0071e3);
  color: #ffffff;
  box-shadow: 0 2px 6px rgba(37, 99, 235, 0.32);
}

.op-mech-state-badge.tone-valve-open {
  background: linear-gradient(135deg, #10b981, #059669);
  color: #ffffff;
  box-shadow: 0 2px 6px rgba(16, 185, 129, 0.3);
}

.op-mech-state-badge.tone-valve-closed {
  background: #e2e8f0;
  color: #334155;
  border: 1px solid #cbd5e1;
}

.op-mech-state-badge.tone-limit {
  background: #dcfce7;
  color: #15803d;
  border: 1px solid #86efac;
}

.op-mech-state-badge.tone-queued {
  background: #fef3c7;
  color: #b45309;
  border: 1px solid #f59e0b;
}

.op-mech-state-badge.tone-paused {
  background: #dc2626;
  color: #ffffff;
}

.op-mech-state-badge.tone-idle {
  background: #f1f5f9;
  color: #64748b;
  border: 1px solid #e2e8f0;
}

.op-mech-actions {
  display: flex;
  gap: 5px;
}

.op-mech-btn {
  flex: 1;
  height: 31px;
  border-radius: 8px;
  border: 1px solid rgba(0, 0, 0, 0.1);
  background: #ffffff;
  color: #1d1d1f;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
  transition: all 0.14s ease;
  white-space: nowrap;
  padding: 0 4px;
}

.op-mech-btn:hover:not(:disabled) {
  background: #f5f5f7;
  border-color: rgba(0, 0, 0, 0.16);
}

.op-mech-btn:active:not(:disabled) {
  transform: scale(0.975);
}

.op-mech-btn.is-primary {
  background: #0071e3;
  border-color: #0071e3;
  color: #ffffff;
  box-shadow: 0 2px 6px rgba(0, 113, 227, 0.22);
}

.op-mech-btn.is-primary:hover:not(:disabled) {
  background: #0077ed;
}

.op-mech-btn.is-stop {
  background: #fff5f5;
  border-color: rgba(255, 59, 48, 0.26);
  color: #d70015;
}

.op-mech-btn.is-stop:hover:not(:disabled) {
  background: #ff3b30;
  border-color: #ff3b30;
  color: #ffffff;
}

.op-mech-btn.is-running {
  background: #0071e3;
  border-color: #0071e3;
  color: #ffffff;
  box-shadow: 0 0 0 2px rgba(0, 113, 227, 0.18);
}

.op-mech-btn.is-queued {
  background: rgba(255, 149, 0, 0.12);
  border-color: rgba(255, 149, 0, 0.35);
  color: #9a5700;
}

/* 到达上限位/下限位时自动变灰锁定，直观提示不可继续同向动作 */
.op-mech-btn.is-limit-locked,
.op-mech-btn.is-limit-locked:disabled {
  background: #e8e8ed;
  border-color: rgba(0, 0, 0, 0.06);
  color: #8e8e93;
  box-shadow: none;
  opacity: 1;
  cursor: not-allowed;
}

.op-mech-btn:disabled {
  background: #f2f2f7;
  border-color: rgba(0, 0, 0, 0.05);
  color: #aeaeb2;
  box-shadow: none;
  cursor: not-allowed;
}

.op-limit-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 10.5px;
  color: #6e6e73;
}

.op-limit-dot {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.04);
}

.op-limit-dot i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #c7c7cc;
  display: inline-block;
}

.op-limit-dot.on {
  background: rgba(52, 199, 89, 0.14);
  color: #1f7a38;
}

.op-limit-dot.on i {
  background: #34c759;
  box-shadow: 0 0 0 2px rgba(52, 199, 89, 0.22);
}

.op-mech-reason {
  font-size: 10.5px;
  color: #86868b;
  line-height: 1.3;
}

/* ==================== 右上：1+2 按需省流视频墙 ==================== */
.op-video-wall-card {
  min-height: 0;
}

.op-video-wall-tools {
  display: flex;
  align-items: center;
  gap: 6px;
}

.op-video-wall-grid {
  flex: 1 1 auto;
  min-height: 0;
  padding: 8px 10px 10px;
  display: grid;
  grid-template-columns: minmax(0, 1.72fr) minmax(265px, 1fr);
  gap: 10px;
  background: #f4f7fb;
}

.op-vslot-stack {
  min-height: 0;
  display: grid;
  grid-template-rows: 1fr 1fr;
  gap: 8px;
}

.op-vslot {
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #0f172a;
  border-radius: 9px;
  border: 1px solid #cbd5e1;
  overflow: hidden;
}

.op-vslot-bar {
  height: 30px;
  flex: 0 0 auto;
  padding: 0 8px;
  background: #162238;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.op-vslot-title {
  font-size: 11.5px;
  font-weight: 700;
  color: #e2e8f0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.op-vslot-controls {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: 0 0 auto;
}

.op-vpower-btn {
  height: 20px;
  padding: 0 7px;
  border-radius: 4px;
  border: 1px solid rgba(248, 113, 113, 0.55);
  background: rgba(220, 38, 38, 0.2);
  color: #fecaca;
  font-size: 10.5px;
  font-weight: 700;
  cursor: pointer;
}

.op-vpower-btn:hover {
  background: #dc2626;
  color: #ffffff;
}

.op-depth-legend {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 10px;
  color: #94a3b8;
}

.op-depth-legend.compact .op-depth-bar {
  width: 34px;
}

.op-depth-bar {
  width: 54px;
  height: 5px;
  border-radius: 999px;
  background: linear-gradient(90deg, #dc2626 0%, #f59e0b 32%, #22c55e 62%, #1d4ed8 100%);
}

.op-vslot-chips {
  display: inline-flex;
  align-items: center;
  background: rgba(15, 23, 42, 0.65);
  border: 1px solid rgba(148, 163, 184, 0.28);
  border-radius: 6px;
  padding: 1px;
  gap: 2px;
  flex: 0 0 auto;
}

.op-vchip {
  border: none;
  background: transparent;
  color: #94a3b8;
  font-size: 10.5px;
  font-weight: 700;
  padding: 2px 6px;
  border-radius: 4px;
  cursor: pointer;
  line-height: 1.2;
}

.op-vchip:hover {
  color: #ffffff;
}

.op-vchip.active {
  background: #146cff;
  color: #ffffff;
}

.op-vslot-player {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
}

.op-vslot-player :deep(.video-card) {
  width: 100%;
  height: 100%;
  background: #0f172a;
}

.op-vslot-player :deep(.video-stage) {
  width: 100%;
  height: 100%;
  min-height: 0;
  border-radius: 0;
}

.op-video-standby {
  width: 100%;
  height: 100%;
  padding: 14px;
  background: radial-gradient(circle at 50% 35%, #17253e 0%, #0f172a 100%);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  gap: 8px;
}

.op-video-standby.compact {
  padding: 10px;
  gap: 6px;
}

.op-video-standby strong {
  font-size: 13px;
  color: #e2e8f0;
}

.op-video-standby small {
  font-size: 11px;
  color: #94a3b8;
}

.op-standby-open-btn {
  margin-top: 2px;
  height: 32px;
  padding: 0 16px;
  border-radius: 7px;
  border: 1px solid #3b82f6;
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  box-shadow: 0 3px 10px rgba(37, 99, 235, 0.35);
}

.op-standby-open-btn:hover {
  filter: brightness(1.08);
}

/* ==================== 右下：Apple HIG 克制美学综合操作台 ==================== */
.op-manual-mini-btn {
  height: 26px;
  padding: 0 11px;
  border-radius: 999px;
  border: 1px solid rgba(0, 0, 0, 0.1);
  background: #ffffff;
  color: #1d1d1f;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.14s ease;
}

.op-manual-mini-btn:hover:not(:disabled) {
  background: #f5f5f7;
  border-color: rgba(0, 113, 227, 0.35);
  color: #0071e3;
}

.op-manual-mini-btn.active {
  background: #0071e3;
  border-color: #0071e3;
  color: #ffffff;
}

.op-manual-mini-btn:disabled {
  border-color: rgba(0, 0, 0, 0.05);
  background: #f2f2f7;
  color: #aeaeb2;
  cursor: not-allowed;
}

.op-mini-muted-tag {
  font-size: 10.5px;
  font-weight: 600;
  color: #86868b;
  background: rgba(0, 0, 0, 0.045);
  padding: 1px 7px;
  border-radius: 999px;
}

.op-console-badges {
  display: flex;
  align-items: center;
  gap: 6px;
}

.op-status-chip {
  font-size: 11px;
  font-weight: 600;
  color: #334155;
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  padding: 2px 8px;
}

.op-status-chip.frozen {
  background: #fffbeb;
  border-color: #fcd34d;
  color: #92400e;
}

.op-status-chip.ok {
  background: #ecfdf5;
  border-color: #6ee7b7;
  color: #065f46;
}

.op-console-head {
  gap: 8px;
}

.op-inline-receipt {
  flex: 1 1 auto;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #1e293b;
  overflow: hidden;
}

.op-inline-receipt.state-pending {
  background: #eff6ff;
  border-color: #bfdbfe;
  color: #1e40af;
}

.op-inline-receipt.state-accepted {
  background: #ecfdf5;
  border-color: #6ee7b7;
  color: #065f46;
}

.op-inline-receipt.state-rejected {
  background: #fef2f2;
  border-color: #fca5a5;
  color: #991b1b;
}

.op-inline-receipt.state-timeout {
  background: #fffbeb;
  border-color: #fcd34d;
  color: #92400e;
}

.op-inline-receipt-icon {
  flex: 0 0 auto;
  font-weight: 800;
}

.op-inline-receipt-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.op-manual-ros-warn {
  margin-bottom: 6px;
  padding: 4px 8px;
  border-radius: 6px;
  background: #fffbeb;
  border: 1px solid #fcd34d;
  color: #92400e;
  font-size: 11px;
  line-height: 1.35;
}

.op-console-body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 8px 11px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.op-quick-row {
  flex: 0 0 auto;
  display: grid;
  grid-template-columns: 1.52fr 0.48fr;
  gap: 9px;
}

.op-subpanel {
  background: #f5f5f7;
  border: 1px solid rgba(0, 0, 0, 0.06);
  border-radius: 11px;
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.op-subpanel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.op-subpanel-head h3 {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: #6e6e73;
  letter-spacing: -0.01em;
}

.op-inline-link {
  border: none;
  background: transparent;
  color: #146cff;
  font-size: 11.5px;
  font-weight: 700;
  cursor: pointer;
  padding: 0;
}

.op-inline-link:disabled {
  color: #94a3b8;
  cursor: not-allowed;
  opacity: 0.72;
}

/* 方案 A：语音转文字紧凑工具行 + 实时麦克风音量条 */
.op-voice-head-left,
.op-voice-head-right {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.op-mic-meter {
  width: 68px;
  height: 7px;
  border-radius: 999px;
  background: #e2e8f0;
  overflow: hidden;
  border: 1px solid #cbd5e1;
}

.op-mic-meter.active {
  border-color: #3b82f6;
  background: #dbeafe;
}

.op-mic-meter-fill {
  display: block;
  height: 100%;
  width: 0%;
  background: linear-gradient(90deg, #22c55e, #16a34a, #f59e0b);
  transition: width 60ms linear;
}

.op-mic-select {
  max-width: 130px;
  height: 22px;
  border: 1px solid #cbd5e1;
  border-radius: 5px;
  background: #ffffff;
  color: #334155;
  font-size: 11px;
  padding: 0 4px;
}

.op-voice-compose-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.op-ptt-pill {
  height: 36px;
  padding: 0 13px;
  border-radius: 9px;
  border: 1px solid rgba(0, 113, 227, 0.28);
  background: rgba(0, 113, 227, 0.08);
  color: #0071e3;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
  flex: 0 0 auto;
  transition: all 0.14s ease;
}

.op-ptt-pill:hover {
  background: rgba(0, 113, 227, 0.14);
}

.op-ptt-pill.recording {
  background: #0071e3;
  border-color: #0071e3;
  color: #ffffff;
  box-shadow: 0 2px 8px rgba(0, 113, 227, 0.28);
}

.op-ptt-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #0071e3;
}

.op-ptt-pill.recording .op-ptt-dot {
  background: #ff453a;
  box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.4);
}

.op-ptt-pill strong {
  font-size: 12.5px;
  font-weight: 600;
}

.op-voice-input {
  flex: 1 1 auto;
  min-width: 140px;
  height: 36px;
  border: 1px solid rgba(0, 0, 0, 0.1);
  border-radius: 9px;
  padding: 0 11px;
  font-size: 12.5px;
  color: #1d1d1f;
  background: #ffffff;
}

.op-voice-input:focus {
  outline: none;
  border-color: #0071e3;
  box-shadow: 0 0 0 3px rgba(0, 113, 227, 0.14);
}

.op-voice-act {
  height: 36px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid rgba(0, 0, 0, 0.1);
  background: #ffffff;
  color: #1d1d1f;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  flex: 0 0 auto;
  transition: all 0.14s ease;
}

.op-voice-act:hover {
  background: #f5f5f7;
}

.op-voice-act.primary {
  border-color: #0071e3;
  background: #0071e3;
  color: #ffffff;
}

.op-voice-act.primary:hover {
  background: #0077ed;
}

.op-voice-act.active {
  border-color: rgba(52, 199, 89, 0.35);
  background: rgba(52, 199, 89, 0.12);
  color: #1f7a38;
}

.op-voice-act.danger {
  border-color: rgba(255, 59, 48, 0.24);
  background: #fff5f5;
  color: #d70015;
}

.op-broadcast-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 6px;
}

.op-broadcast-chip {
  height: 32px;
  border-radius: 8px;
  border: 1px solid rgba(0, 0, 0, 0.08);
  background: #ffffff;
  color: #3a3a3c;
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  padding: 0 8px;
  transition: all 0.14s ease;
}

.op-broadcast-chip:hover {
  border-color: rgba(0, 113, 227, 0.32);
  color: #0071e3;
  background: #ffffff;
}

.op-shield-btns.op-shield-tall {
  flex: 1 1 auto;
  display: grid;
  grid-template-columns: 1fr;
  grid-template-rows: 1fr 1fr;
  gap: 6px;
}

.op-btn-shield {
  height: 34px;
  border-radius: 9px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.14s ease;
}

.op-btn-shield.deploy {
  border: 1px solid #0071e3;
  background: #0071e3;
  color: #ffffff;
  box-shadow: 0 2px 6px rgba(0, 113, 227, 0.2);
}

.op-btn-shield.deploy:hover:not(:disabled) {
  background: #0077ed;
}

.op-btn-shield.stop-soft {
  border: 1px solid rgba(255, 59, 48, 0.26);
  background: #fff5f5;
  color: #d70015;
}

.op-btn-shield.stop-soft:hover:not(:disabled) {
  background: #ff3b30;
  border-color: #ff3b30;
  color: #ffffff;
}

.op-btn-shield:disabled {
  border-color: rgba(0, 0, 0, 0.05);
  background: #e8e8ed;
  color: #aeaeb2;
  box-shadow: none;
  cursor: not-allowed;
}

/* 下排三列均分控制矩阵：Apple HIG 柔和表面 + 主次清晰克制按钮 */
.op-deck-grid.op-deck-3col {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: 0.98fr 1.12fr 0.95fr;
  gap: 9px;
}

.op-deck-group {
  background: #f5f5f7;
  border: 1px solid rgba(0, 0, 0, 0.06);
  border-radius: 11px;
  padding: 9px 10px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 7px;
}

.op-deck-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.op-deck-group h3 {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: #6e6e73;
  letter-spacing: -0.01em;
}

.op-deck-mini-status {
  font-size: 10.5px;
  font-weight: 700;
  color: #64748b;
  background: #e2e8f0;
  padding: 1px 7px;
  border-radius: 999px;
}

.op-deck-mini-status.on {
  background: #dcfce7;
  color: #15803d;
}

.op-btn-row-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 7px;
}

.op-btn-grid-2x2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 7px;
}

.op-vehicle-status-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 7px;
}

.op-mini-kv {
  height: 36px;
  border-radius: 7px;
  border: 1px solid #dbe4f0;
  background: #ffffff;
  padding: 0 8px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11.5px;
  color: #475569;
  white-space: nowrap;
}

.op-mini-kv b {
  color: #0f172a;
}

.op-mini-kv.fault {
  border-color: #fca5a5;
  background: #fef2f2;
  color: #991b1b;
}

.op-mini-kv.fault b {
  color: #dc2626;
}

.op-task-live-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 260px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.op-task-live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: #94a3b8;
}

.op-task-live-chip.tone-running,
.op-live-task-strip.tone-running {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.op-task-live-chip.tone-running .op-task-live-dot,
.op-live-task-strip.tone-running .op-task-live-dot {
  background: #2563eb;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.22);
}

.op-task-live-chip.tone-warning,
.op-live-task-strip.tone-warning {
  background: #fffbeb;
  border-color: #fcd34d;
  color: #b45309;
}

.op-task-live-chip.tone-warning .op-task-live-dot,
.op-live-task-strip.tone-warning .op-task-live-dot {
  background: #f59e0b;
}

.op-task-live-chip.tone-danger,
.op-live-task-strip.tone-danger {
  background: #fef2f2;
  border-color: #fca5a5;
  color: #b91c1c;
}

.op-task-live-chip.tone-danger .op-task-live-dot,
.op-live-task-strip.tone-danger .op-task-live-dot {
  background: #dc2626;
}

.op-task-live-chip.tone-manual,
.op-live-task-strip.tone-manual {
  background: #f5f3ff;
  border-color: #c4b5fd;
  color: #6d28d9;
}

.op-task-live-chip.tone-manual .op-task-live-dot,
.op-live-task-strip.tone-manual .op-task-live-dot {
  background: #7c3aed;
}

.op-task-live-chip.tone-paused,
.op-live-task-strip.tone-paused {
  background: #fff7ed;
  border-color: #fdba74;
  color: #c2410c;
}

.op-task-live-chip.tone-paused .op-task-live-dot,
.op-live-task-strip.tone-paused .op-task-live-dot {
  background: #ea580c;
}

.op-task-live-chip.tone-idle,
.op-live-task-strip.tone-idle {
  background: #ecfdf5;
  border-color: #a7f3d0;
  color: #047857;
}

.op-task-live-chip.tone-idle .op-task-live-dot,
.op-live-task-strip.tone-idle .op-task-live-dot {
  background: #10b981;
}

.op-task-live-chip.tone-muted,
.op-live-task-strip.tone-muted {
  background: #f1f5f9;
  border-color: #cbd5e1;
  color: #64748b;
}

.op-live-task-strip {
  height: 28px;
  border-radius: 7px;
  border: 1px solid #dbe4f0;
  padding: 0 8px;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  min-width: 0;
}

.op-live-task-label {
  font-weight: 700;
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-live-task-detail {
  color: inherit;
  opacity: 0.82;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}

.op-slot-nav-row {
  display: grid;
  grid-template-columns: 1.15fr 1fr;
  gap: 7px;
}

.op-slot-select {
  height: 36px;
  border: 1px solid rgba(0, 0, 0, 0.1);
  border-radius: 9px;
  padding: 0 9px;
  font-size: 12.5px;
  font-weight: 600;
  color: #1d1d1f;
  background: #ffffff;
}

.op-ind-btn {
  height: 36px;
  border-radius: 9px;
  border: 1px solid rgba(0, 0, 0, 0.09);
  background: #ffffff;
  color: #1d1d1f;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
  transition: transform 0.1s ease, background-color 0.14s ease, border-color 0.14s ease;
}

.op-ind-btn:hover:not(:disabled) {
  background: #fbfbfd;
  border-color: rgba(0, 0, 0, 0.16);
}

.op-ind-btn:active:not(:disabled) {
  transform: scale(0.98);
}

.op-ind-btn:disabled {
  background: #ececee;
  border-color: rgba(0, 0, 0, 0.05);
  color: #aeaeb2;
  box-shadow: none;
  cursor: not-allowed;
}

.op-ind-btn.primary {
  background: #0071e3;
  border-color: #0071e3;
  color: #ffffff;
  box-shadow: 0 2px 6px rgba(0, 113, 227, 0.22);
}

.op-ind-btn.primary:hover:not(:disabled) {
  background: #0077ed;
  border-color: #0077ed;
}

.op-ind-btn.neutral {
  background: #ffffff;
  border-color: rgba(0, 0, 0, 0.1);
  color: #1d1d1f;
}

.op-ind-btn.warn-tint {
  background: rgba(255, 149, 0, 0.1);
  border-color: rgba(255, 149, 0, 0.3);
  color: #a84e00;
}

.op-ind-btn.warn-tint:hover:not(:disabled) {
  background: rgba(255, 149, 0, 0.18);
  border-color: rgba(255, 149, 0, 0.45);
}

.op-ind-btn.green {
  background: #34c759;
  border-color: #34c759;
  color: #ffffff;
}

.op-ind-btn.amber {
  background: #ff9500;
  border-color: #ff9500;
  color: #ffffff;
}

.op-ind-btn.slate {
  background: #f2f2f7;
  border-color: rgba(0, 0, 0, 0.08);
  color: #1d1d1f;
}

.op-ind-btn.full-width {
  width: 100%;
}

/* 底部常驻急停区（Apple System Red 克制清晰安全带） */
.op-safety-bar {
  flex: 0 0 auto;
  padding: 8px 11px 10px;
  border-top: 1px solid rgba(0, 0, 0, 0.06);
  background: #fbfbfd;
  display: flex;
  align-items: center;
  gap: 10px;
}

.op-safety-bar.latched {
  border-top-color: rgba(255, 149, 0, 0.28);
  background: rgba(255, 149, 0, 0.06);
}

.op-estop-btn {
  flex: 1;
  height: 36px;
  border-radius: 10px;
  border: 1px solid #ff3b30;
  background: #ff3b30;
  color: #ffffff;
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
  cursor: pointer;
  box-shadow: 0 2px 8px rgba(255, 59, 48, 0.22);
  transition: transform 0.1s ease, background-color 0.14s ease;
}

.op-estop-btn:hover {
  background: #e62e24;
}

.op-estop-btn:active {
  transform: scale(0.99);
}

.op-reset-estop-btn {
  flex: 1;
  height: 36px;
  border-radius: 10px;
  border: 1px solid #ff9500;
  background: #ff9500;
  color: #ffffff;
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
  cursor: pointer;
  box-shadow: 0 2px 8px rgba(255, 149, 0, 0.24);
}

.op-depth-chip-group {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 0 3px;
  border-radius: 5px;
  background: rgba(15, 23, 42, 0.45);
  border: 1px solid rgba(148, 163, 184, 0.24);
}

.op-depth-chip-group.active {
  border-color: rgba(56, 189, 248, 0.65);
  background: rgba(30, 58, 138, 0.42);
}

.op-depth-chip-lbl {
  font-size: 10px;
  font-weight: 700;
  color: #cbd5e1;
  padding: 0 2px;
  white-space: nowrap;
}

.op-vchip.sub {
  min-width: 20px;
  padding: 0 5px;
}

.op-vehicle-head-compact {
  flex-wrap: nowrap;
  gap: 4px;
}

.op-vehicle-head-compact h3 {
  white-space: nowrap;
  flex: 0 0 auto;
}

.op-vehicle-mini-pills {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-wrap: nowrap;
  min-width: 0;
}

.op-head-mini-pill {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 4px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  white-space: nowrap;
}

.op-head-mini-pill.chassis-auto {
  border-color: #93c5fd;
  background: #eff6ff;
  color: #1d4ed8;
}

.op-head-mini-pill.chassis-manual,
.op-head-mini-pill.chassis-rc {
  border-color: #fcd34d;
  background: #fffbeb;
  color: #b45309;
}

.op-head-mini-pill.fault {
  border-color: #fca5a5;
  background: #fef2f2;
  color: #dc2626;
}

.op-deck-mini-status.starting {
  background: #fef3c7;
  color: #b45309;
}

/* macOS/iOS 风格 Segmented Control 底盘模式切换 */
.op-mode-switch-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 3px;
  padding: 3px;
  border-radius: 9px;
  background: rgba(118, 118, 128, 0.12);
}

.op-mode-toggle-btn {
  height: 28px;
  border-radius: 7px;
  border: none;
  background: transparent;
  color: #6e6e73;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.16s ease;
}

.op-mode-toggle-btn.active {
  background: #ffffff;
  color: #1d1d1f;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.1), 0 0.5px 1px rgba(0, 0, 0, 0.06);
}

.op-mode-toggle-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.op-route-live-tag {
  font-style: normal;
  font-size: 10px;
  font-weight: 700;
  padding: 0 5px;
  border-radius: 999px;
  background: #16a34a;
  color: #ffffff;
  margin-left: 3px;
}

/* 已授权巡检路径选择条（操作员只读选择，无增删改入口） */
.op-route-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-bottom: 1px solid #e2e8f0;
  background: #f8fafc;
  flex-wrap: wrap;
}

.op-route-bar-label {
  font-size: 11.5px;
  font-weight: 700;
  color: #334155;
  white-space: nowrap;
}

.op-route-pills {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  flex: 1;
}

.op-route-pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.op-route-pill-btn small {
  font-weight: 500;
  color: #64748b;
  font-size: 10.5px;
}

.op-route-pill-btn:hover {
  border-color: #93c5fd;
  background: #eff6ff;
}

.op-route-pill-btn.active {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.op-route-pill-btn.active small {
  color: #dbeafe;
}

.op-route-empty {
  font-size: 11.5px;
  color: #94a3b8;
}

.op-deck-route-select {
  max-width: 130px;
  height: 22px;
  padding: 0 6px;
  border-radius: 5px;
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}
</style>
