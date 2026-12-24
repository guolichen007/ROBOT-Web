<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ChevronDownIcon, LayersIcon } from 'tdesign-icons-vue-next'
import MapCanvas from '@/components/MapCanvas.vue'
import SceneMapCanvas from '@/components/SceneMapCanvas.vue'
import SceneViewport3D, { type ViewportRenderStats } from '@/components/scene3d/SceneViewport3D.vue'
import { MAP_TO_GLTF_R, ROUND5_ORIGIN_XYZ } from '@/lib/scene3d/math'
import {
  REAL_OUTDOOR_3D_LOC_SHA256,
  computeSha256Hex,
  parsePcdBinaryToLod,
  type ParsedPcdLod,
} from '@/lib/scene3d/pcd-loader'
import type { PcdWorkerResponse } from '@/lib/scene3d/pcd-worker'
import ScenePointBar from '@/components/monitor/ScenePointBar.vue'
import SceneSlotBar from '@/components/monitor/SceneSlotBar.vue'
import SceneMissionStrip from '@/components/monitor/SceneMissionStrip.vue'
import ScenePatrolDialog from '@/components/monitor/ScenePatrolDialog.vue'
import {
  cancelSceneMission,
  createSceneMission,
  disposeSceneMission,
  operationPrecheck,
  type MissionKind,
  type OperationAdvisory,
  type SceneAction,
} from '@/lib/scene-api'
import { intentKey, keyFor, settle } from '@/lib/mission-intent'
import { useConsoleScene } from '@/composables/useConsoleScene'
import SituationBanner, { type LiveVehicleWarning } from '@/components/monitor/SituationBanner.vue'
import VoiceStatusChip from '@/components/monitor/VoiceStatusChip.vue'
import MapSelectionBar from '@/components/monitor/MapSelectionBar.vue'
import VideoSurveillancePanel from '@/components/monitor/VideoSurveillancePanel.vue'
import VideoFloatingPanel from '@/components/monitor/VideoFloatingPanel.vue'
import VehicleAgentControls from '@/components/monitor/VehicleAgentControls.vue'
import VehicleDiagnosticsPanel from '@/components/monitor/VehicleDiagnosticsPanel.vue'
import VehicleTelemetryPanel from '@/components/monitor/VehicleTelemetryPanel.vue'
import TaskTimelinePanel from '@/components/monitor/TaskTimelinePanel.vue'
import DeviceControlPanel from '@/components/monitor/DeviceControlPanel.vue'
import VehicleAgentKpis from '@/components/monitor/VehicleAgentKpis.vue'
import PrimaryAlarmPanel from '@/components/monitor/PrimaryAlarmPanel.vue'
import OperationsCommandDock from '@/components/monitor/OperationsCommandDock.vue'
import ConsoleStatusBar from '@/components/monitor/ConsoleStatusBar.vue'
import OperatorWorkstation from '@/components/monitor/OperatorWorkstation.vue'
import { useWorkspaceMode } from '@/composables/useWorkspaceMode'
import { confirmDangerousAction } from '@/composables/useDangerousAction'
import { useOperationReadiness } from '@/composables/useOperationReadiness'
import { useAgentCommands } from '@/composables/useAgentCommands'
import ManualControl from '@/components/ManualControl.vue'
import DeviceSnapshot from '@/components/monitor/DeviceSnapshot.vue'
import ProgressRingGate4 from '@/components/monitor/ProgressRingGate4.vue'
import { usePrimaryAlarm } from '@/composables/usePrimaryAlarm'
import { useVehicleOperationState } from '@/composables/useVehicleOperationState'
import { useVoiceAnnouncer } from '@/composables/useVoiceAnnouncer'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'
import { api, errorMessage } from '@/lib/api'
import { newUuid } from '@/lib/id'
import { trackUiClick } from '@/lib/ui-audit'
import { pollBackoff } from '@/lib/vehicle-diagnostics'
import { operationalSituation } from '@/lib/operations'
import { alarmStateLabel, alarmTypeLabel, reasonCodeLabel } from '@/lib/ui-labels'
import robotIdleArt from '@/assets/yd/gate4/status/robot_state_idle_art.png'
import robotOnlineArt from '@/assets/yd/gate4/status/robot_state_online_art.png'
import robotAlarmArt from '@/assets/yd/gate4/status/robot_state_alarm_art.png'
import type { AlarmTimelineItem, CommandReceipt, DetectionCoverage, StopOperation } from '@/types'

const auth = useAuthStore()
const monitor = useMonitorStore()
const { preferredAdminViewMode } = useWorkspaceMode()
const isOperatorSingleAccount = computed(() => {
  const perms = auth.user?.permissions ?? []
  const pagePerms = perms.filter((p) => p.startsWith('page.'))
  return pagePerms.length === 1 && pagePerms[0] === 'page.monitor'
})
const showOperatorWorkstation = computed(
  () => isOperatorSingleAccount.value || preferredAdminViewMode.value === 'operator',
)
const operatorSlotCode = ref('01')
const selectedSlotId = ref<string | null>(null)
// WEB-R1C 左侧车辆控制面板页签（设备 / 手动 / 监测）
const controlTab = ref<'device' | 'manual' | 'monitor'>('device')
const CONTROL_TABS = computed(() =>
  (
    [
      { id: 'device', label: '设备', perm: 'robot.control.device' },
      { id: 'manual', label: '手动', perm: 'robot.control.manual' },
      { id: 'monitor', label: '监测', perm: 'robot.telemetry.read' },
    ] as const
  ).filter((tab) => {
    const perms = auth.user?.permissions ?? []
    // 向后兼容未下发 robot.control.device 的旧角色夹具
    if (tab.id === 'device' && !perms.includes('robot.control.device')) {
      return auth.can('robot.read')
    }
    return auth.can(tab.perm)
  }),
)
const mapMode = ref('live')
// R002 RC1-FIX Q11 & MAP-REAL-DATA-01: 正式工业首页 2D / 3D 视口切换（默认保持真实 2D 导航底图，支持切换 3D 并在异常时回退 2D）
const isDevSamplePreviewEnabled = import.meta.env.DEV
const sceneViewportMode = ref<'2D' | '3D'>('2D')
const viewport3dFallbackNotice = ref('')
const pcdSampleState = ref<'IDLE' | 'LOADING' | 'READY' | 'CHECKSUM_MISMATCH' | 'ERROR'>('IDLE')
const pcdSampleVoxelM = ref<number>(0.3)
const pcdSampleLod = ref<ParsedPcdLod | null>(null)
const pcdSampleFileName = ref<string>('')
const pcdRenderStats = ref<ViewportRenderStats | null>(null)
const show2dPcdOverlay = ref<boolean>(false)
let devPcdRawBuffer: ArrayBuffer | null = null
let pcdLoadSeq = 0
let pcdWorker: Worker | null = null

function terminatePcdWorker(): void {
  if (pcdWorker) {
    pcdWorker.terminate()
    pcdWorker = null
  }
}

function clearDevPcdSample(): void {
  pcdLoadSeq++
  terminatePcdWorker()
  devPcdRawBuffer = null
  pcdSampleLod.value = null
  pcdSampleFileName.value = ''
  pcdSampleState.value = 'IDLE'
  pcdRenderStats.value = null
  show2dPcdOverlay.value = false
}

function runPcdParseTask(
  rawBuffer: ArrayBuffer,
  voxelSizeM: number,
  seq: number,
): Promise<{ sha256: string; lod: ParsedPcdLod }> {
  return new Promise((resolve, reject) => {
    const copy = rawBuffer.slice(0)
    if (typeof Worker !== 'undefined') {
      try {
        terminatePcdWorker()
        const worker = new Worker(new URL('@/lib/scene3d/pcd-worker.ts', import.meta.url), {
          type: 'module',
        })
        pcdWorker = worker
        worker.onmessage = (event: MessageEvent<PcdWorkerResponse>) => {
          if (seq !== pcdLoadSeq) {
            worker.terminate()
            return
          }
          const data = event.data
          if (data.ok) {
            resolve({ sha256: data.sha256, lod: data.lod })
          } else {
            reject(new Error(data.error))
          }
        }
        worker.onerror = (err) => {
          if (seq !== pcdLoadSeq) return
          reject(new Error(err.message || 'PCD_WORKER_ERROR'))
        }
        worker.postMessage(
          {
            requestId: seq,
            buffer: copy,
            options: {
              voxelSizeM,
              originXyz: ROUND5_ORIGIN_XYZ,
              rotation: MAP_TO_GLTF_R,
            },
            expectedSha256: REAL_OUTDOOR_3D_LOC_SHA256,
          },
          [copy],
        )
        return
      } catch {
        // Fallback to synchronous parse when Worker construction is unavailable (e.g. jsdom)
      }
    }
    void computeSha256Hex(copy)
      .then((sha256) => {
        if (sha256.toLowerCase() !== REAL_OUTDOOR_3D_LOC_SHA256.toLowerCase()) {
          throw new Error(`CHECKSUM_MISMATCH:${sha256}`)
        }
        const lod = parsePcdBinaryToLod(copy, {
          voxelSizeM,
          originXyz: ROUND5_ORIGIN_XYZ,
          rotation: MAP_TO_GLTF_R,
          sourceSha256: sha256,
        })
        resolve({ sha256, lod })
      })
      .catch(reject)
  })
}

async function parseLoadedPcdSample(targetVoxelM: number, progressiveFromHalfM = false): Promise<void> {
  if (!devPcdRawBuffer) return
  const seq = ++pcdLoadSeq
  pcdSampleState.value = 'LOADING'
  viewport3dFallbackNotice.value = ''
  try {
    if (progressiveFromHalfM && targetVoxelM < 0.5) {
      const fast = await runPcdParseTask(devPcdRawBuffer, 0.5, seq)
      if (seq !== pcdLoadSeq) return
      pcdSampleLod.value = fast.lod
      pcdSampleState.value = 'READY'
      sceneViewportMode.value = '3D'
    }
    const finalRes = await runPcdParseTask(devPcdRawBuffer, targetVoxelM, seq)
    if (seq !== pcdLoadSeq) return
    pcdSampleLod.value = finalRes.lod
    pcdSampleState.value = 'READY'
    sceneViewportMode.value = '3D'
  } catch (err) {
    if (seq !== pcdLoadSeq) return
    const msg = err instanceof Error ? err.message : 'PCD_LOAD_FAILED'
    pcdSampleLod.value = null
    show2dPcdOverlay.value = false
    if (msg.startsWith('CHECKSUM_MISMATCH')) {
      pcdSampleState.value = 'CHECKSUM_MISMATCH'
      viewport3dFallbackNotice.value = `PCD 样本校验失败：CHECKSUM_MISMATCH（已安全回退至 2D 导航底图）`
    } else {
      pcdSampleState.value = 'ERROR'
      viewport3dFallbackNotice.value = `PCD 样本解析失败：${msg}（已安全回退至 2D 导航底图）`
    }
    sceneViewportMode.value = '2D'
  }
}

async function onDevPcdFileSelected(event: Event): Promise<void> {
  if (!isDevSamplePreviewEnabled) return
  const input = event.target as HTMLInputElement | null
  const file = input?.files?.[0]
  if (input) input.value = ''
  if (!file) return
  pcdSampleFileName.value = file.name
  try {
    devPcdRawBuffer = await file.arrayBuffer()
  } catch {
    pcdSampleState.value = 'ERROR'
    viewport3dFallbackNotice.value = 'PCD 样本读取失败（已安全回退至 2D 导航底图）'
    sceneViewportMode.value = '2D'
    return
  }
  await parseLoadedPcdSample(pcdSampleVoxelM.value, pcdSampleVoxelM.value === 0.3)
}

async function onDevPcdVoxelChange(): Promise<void> {
  if (!isDevSamplePreviewEnabled || !devPcdRawBuffer) return
  await parseLoadedPcdSample(pcdSampleVoxelM.value, false)
}

function onViewport3dRenderStats(stats: ViewportRenderStats): void {
  pcdRenderStats.value = stats
}

function onViewport3dFallback(reason: string): void {
  viewport3dFallbackNotice.value = `3D 视口已安全回退至 2D 导航底图（${reason}）`
  sceneViewportMode.value = '2D'
}
// WEB-HMI-UI-01：车端诊断独立折叠详情区（默认折叠）
const diagnosticsOpen = ref(false)
const videoFloatOpen = ref(false)
// R1-VIDEO-01 互斥 owner：浮窗打开时 rgb/depth_lidar/thermal 由浮窗独占，docked 面板不挂载相同 stream
const floatingStreamTypes = computed(() =>
  videoFloatOpen.value
    ? monitor.activeRobotStreams
        .filter(
          (s) =>
            s.camera_type === 'roof_rgb' ||
            s.camera_type === 'depth_lidar' ||
            s.camera_type === 'depth_lidar_rear' ||
            s.camera_type === 'roof_thermal',
        )
        .map((s) => s.camera_type)
    : [],
)
const busyMode = ref('')
const busyCommand = ref('')
const timeline = ref<AlarmTimelineItem[]>([])
const coverage = ref<DetectionCoverage | null>(null)
const stopOperation = ref<StopOperation | null>(null)
const notice = ref('')
const layerMenuOpen = ref(false)
// Legacy MapCanvas layer state (kept untouched to avoid legacy regressions)
const layers = reactive({ route: true, coverage: true, semantic: false, points: true, slots: true })
// MAP-HOME-DIGITAL-TWIN PHASE 6: 2D-First V2.1 scene defaults
// Default: NAV_BASE + unlabelled real parking slots + valid PNG vehicle sprite.
// W points, HOME, routes, slot labels, and SITE_VISUAL default OFF (toggleable in compact layer menu).
const sceneLayers = reactive({
  slots: true,
  slotLabels: true,
  points: false,
  route: false,
  siteVisual: true,
  vehicleFootprint: false,
})
const otherEventsOpen = ref(false)
const { activeAlarms, primaryAlarm, primaryAlarmId } = usePrimaryAlarm(
  computed(() => monitor.activeRobotAlarms),
)
const operationContext = computed(() => monitor.operationContext)
const resumeTaskId = computed(() => {
  const context = operationContext.value
  return context && context.kind === 'PATROL' && context.can_continue ? context.task_id : null
})
const interruptedKind = computed<'patrol' | 'return' | null>(() => {
  const context = operationContext.value
  if (!context || !['PAUSED', 'ESTOPPED'].includes(context.state)) return null
  return context.kind === 'RETURN' ? 'return' : context.kind === 'PATROL' ? 'patrol' : null
})
const resumeNextSlot = computed(() => operationContext.value?.next_slot_code || undefined)
let coverageTimer = 0
let stopTimer = 0

const robot = computed(() => monitor.robot)
// WEB-R2: the console map comes from the server's per-vehicle scene view. A vehicle bound to a
// V2 scene shows that scene (draft = marked preview); the legacy site map is shown only when the
// server says this vehicle is on it; otherwise an explicit empty state — never the demo map.
// WEB-R4 P1-05: the admission is void on any boot / user / permission change (same scope key
// rule as useOperationReadiness)
const consoleScope = computed(() => ({
  bootId: robot.value?.boot_id ?? null,
  scopeKey: `${robot.value?.boot_id ?? ''}|${auth.user?.id ?? ''}|${[...(auth.user?.permissions ?? [])].sort().join(',')}`,
}))
const consoleScene = useConsoleScene(
  computed(() => robot.value?.vehicle_id),
  1000,
  Date.now,
  3000,
  consoleScope,
  computed(() => monitor.poseEventTick),
)
const sceneView = computed(() => {
  const view = consoleScene.view.value
  return view && view.scene && view.mode !== 'NONE' ? view : null
})
const mapKind = computed<'scene' | 'legacy' | 'none' | 'loading'>(() => {
  if (!robot.value) return 'legacy'
  if (sceneView.value) return 'scene'
  const view = consoleScene.view.value
  if (!view) return consoleScene.error.value ? 'none' : 'loading'
  return view.legacy_map_allowed ? 'legacy' : 'none'
})
const selectedScenePointId = ref<string | null>(null)
const selectedScenePoint = computed(() =>
  sceneView.value?.scene?.points.find((p) => p.point_id === selectedScenePointId.value),
)
// A1：选中 FIRE_OPERATION 点 → 拉取服务端权威预检（advisory）；只显示，不发运动
const opAdvisory = ref<OperationAdvisory | null>(null)
let opRequestSeq = 0
watch(selectedScenePoint, async (point) => {
  const seq = ++opRequestSeq
  opAdvisory.value = null
  const scene = sceneView.value?.scene
  if (!point || point.kind !== 'FIRE_OPERATION' || !scene) return
  try {
    const advisory = await operationPrecheck(scene.scene_id, {
      x: point.x,
      y: point.y,
      yaw: point.yaw,
      slot_id: point.slot_id ?? null,
    })
    if (seq === opRequestSeq && selectedScenePointId.value === point.point_id) {
      opAdvisory.value = advisory
    }
  } catch {
    if (seq === opRequestSeq) opAdvisory.value = null // 预检失败保持 null，不伪造数值
  }
})
// W1 §5.3: V2 slot selection is preview-only (no motion); its associated targets are offered
// through the slot bar, and the single confirmation path stays the point bar.
const selectedSceneSlotId = ref<string | null>(null)
const sceneSlotCount = computed(() => sceneView.value?.scene?.parking_slots?.length ?? 0)
const selectedSceneSlot = computed(() =>
  sceneView.value?.scene?.parking_slots?.find((s) => s.slot_id === selectedSceneSlotId.value),
)
const selectedSceneSlotPoints = computed(
  () =>
    (sceneView.value?.scene?.points ?? []).filter(
      (p) => p.slot_id && p.slot_id === selectedSceneSlotId.value,
    ) ?? [],
)
// WEB-R3: in scene mode EVERY task button is decided by the server scene admission (the same
// rule mission creation enforces); legacy plans / return-dock / parking presets are R001-only.
// WEB-R4 P1-05: an admission is used only while valid (window, vehicle, boot, generation) —
// a failed / stale poll disables the buttons instead of keeping the last answer.
const admission = computed(() => sceneView.value?.mission_admission ?? null)
function sceneAllowed(action: SceneAction): boolean {
  return consoleScene.sceneAllowed(action)
}
function sceneReason(action: SceneAction): string {
  const codes = consoleScene.sceneReasons(action)
  if (!codes.length) return ''
  return [...new Set(codes.map((c) => reasonCodeLabel(c.split(':').pop()) || c))].join('、')
}
const scenePointReason = computed(() =>
  selectedScenePoint.value?.kind === 'RETURN_HOME'
    ? sceneReason('return_home')
    : sceneReason('navigate_to_point'),
)
const scenePointAllowed = computed(() =>
  selectedScenePoint.value?.kind === 'RETURN_HOME'
    ? sceneAllowed('return_home')
    : sceneAllowed('navigate_to_point'),
)
const sceneTask = computed(() =>
  activeTask.value?.type === 'SIM_V21_MISSION' ? activeTask.value : undefined,
)
const patrolDialogOpen = ref(false)
const KIND_ACTION: Record<MissionKind, SceneAction> = {
  PATROL: 'patrol_start',
  NAVIGATE_TO_POINT: 'navigate_to_point',
  RETURN_HOME: 'return_home',
}
async function startSceneMission(kind: MissionKind, ids: { route_id?: string; point_id?: string }) {
  const view = sceneView.value
  const vehicle = robot.value?.vehicle_id
  if (!view?.scene || !vehicle) return
  // WEB-R4 P1-05: re-check at the moment of sending — same vehicle, same scene, admission still
  // valid on the current clock (the server re-admits anyway)
  if (!consoleScene.sceneAllowedNow(KIND_ACTION[kind])) {
    toast(`任务未提交：${sceneReason(KIND_ACTION[kind]) || '场景任务资格已失效'}`)
    return
  }
  const sceneId = view.scene.scene_id
  const intent = intentKey([sceneId, vehicle, kind, ids.route_id, ids.point_id])
  busyCommand.value = kind
  try {
    const created = await createSceneMission(
      sceneId,
      { vehicle_id: vehicle, mission_kind: kind, ...ids },
      keyFor(intent),
    )
    settle(intent, 201)
    await monitor.loadSnapshot()
    await consoleScene.refresh()
    toast(
      `${created.idempotent_replay ? '同一请求已提交过，沿用原任务' : '任务已提交'}（${created.mission_request.mission_kind}，场景 rev ${created.mission_request.scene_version}），等待执行器反馈`,
    )
  } catch (reason) {
    // keep the key only while the outcome is unknown (no answer / 5xx): a retry is the same intent
    settle(intent, (reason as { response?: { status?: number } })?.response?.status)
    toast(friendlyError(reason))
  } finally {
    busyCommand.value = ''
  }
}
const canCancelScene = computed(() => auth.can('robot.control.stop'))
const canDisposeScene = computed(() => auth.can('robot.control.task'))
async function disposeSceneTask(note: string) {
  const mid = sceneTask.value?.parameters_json?.mission_id as string | undefined
  if (!mid) return
  busyCommand.value = 'dispose'
  try {
    await disposeSceneMission(mid, note)
    await monitor.loadSnapshot()
    await consoleScene.refresh()
    toast('任务已按人工核实结果关闭（记为失败，不视为成功）')
  } catch (reason) {
    toast(friendlyError(reason))
  } finally {
    busyCommand.value = ''
  }
}
async function cancelSceneTask() {
  const mid = sceneTask.value?.parameters_json?.mission_id as string | undefined
  if (!mid) return
  busyCommand.value = 'cancel'
  try {
    await cancelSceneMission(mid)
    await monitor.loadSnapshot()
    toast('已请求取消，等待执行器回执；未收到回执前任务不视为已取消')
  } catch (reason) {
    toast(friendlyError(reason))
  } finally {
    busyCommand.value = ''
  }
}
function onPatrolConfirm(routeId: string) {
  patrolDialogOpen.value = false
  void startSceneMission('PATROL', { route_id: routeId })
}
function selectScenePoint(id: string) {
  selectedSlotId.value = null
  selectedSceneSlotId.value = null
  selectedScenePointId.value = id
}
function selectSceneSlot(id: string) {
  // W1: preview only — selecting a slot NEVER sends motion or a mission request
  selectedScenePointId.value = null
  selectedSceneSlotId.value = id
}
const router = useRouter()
function openSceneEditorForSlot(slotId?: string | null): void {
  if (!auth.can('map.edit')) {
    toast('无地图编辑权限（map.edit），请联系管理员')
    return
  }
  const sceneId = sceneView.value?.scene?.scene_id
  if (!sceneId) return
  const targetSlotId = slotId ?? selectedSceneSlotId.value ?? undefined
  void router.push({
    path: '/maps/editor',
    query: targetSlotId ? { scene: sceneId, slot_id: targetSlotId } : { scene: sceneId },
  })
}
function openSceneEditorForParking(): void {
  if (!auth.can('map.edit')) {
    toast('无地图编辑权限（map.edit），请联系管理员')
    return
  }
  const sceneId = sceneView.value?.scene?.scene_id
  if (!sceneId) return
  void router.push({
    path: '/maps/editor',
    query: { scene: sceneId, mode: 'parking' },
  })
}
watch(
  () => sceneLayers.slots,
  (visible) => {
    if (!visible) selectedSceneSlotId.value = null
  },
)
watch([() => robot.value?.boot_id ?? null, () => sceneView.value?.scene?.scene_id ?? null], () => {
  selectedSceneSlotId.value = null
})
watch(selectedSlotId, (id) => {
  if (id) selectedScenePointId.value = null
})
const selectedSlot = computed(() =>
  monitor.snapshot.parking_slots.find((item) => item.id === selectedSlotId.value),
)
const selectedPreset = computed(() =>
  monitor.snapshot.navigation_presets?.find(
    (item) => item.category === 'INSPECTION' && item.parking_slot_id === selectedSlotId.value,
  ),
)
const activeTask = computed(() => monitor.activeTask)
// W2-V: 语音投影输入只来自任务反馈（车端实播待合同；浏览器试听带非执行标记）。
// 必须放在 activeTask 定义之后：announcer 的 immediate watch 会在 setup 中立即求值。
const voiceInput = computed(() => {
  const t = sceneTask.value
  if (!t || !sceneView.value) return null
  const p = (t.parameters_json ?? {}) as {
    mission_id?: string
    mission_kind?: MissionKind
    v21?: { waypoint_index?: number | null; goal_id?: string | null }
  }
  return {
    vehicleId: sceneView.value.vehicle_id,
    bootId: robot.value?.boot_id ?? null,
    missionId: p.mission_id ?? null,
    missionKind: p.mission_kind ?? null,
    phase: (t as { phase?: string }).phase ?? null,
    goalEpoch: p.v21?.waypoint_index != null ? String(p.v21.waypoint_index) : (p.v21?.goal_id ?? null),
    safetyEvent: null, // 现场安全/急停播报仅在真实车载合同存在后启用
  }
})
const announcer = useVoiceAnnouncer(() => voiceInput.value)
const {
  state: vehicleState,
  atWaitingArea,
  resumeOptions,
} = useVehicleOperationState({
  robot,
  activeTask,
  stopOperation,
  requestBusy: busyCommand,
  resumeTaskId,
  interruptedKind,
})
const trajectory = computed(() => {
  const trajectories = monitor.snapshot.trajectories
  return (
    trajectories.find((item) => item.code === 'RIGHT_SIDE_S_CRUISE')?.path_json ||
    trajectories[0]?.path_json ||
    []
  )
})
const readOnly = computed(
  () => robot.value?.integration?.source_kind === 'ROS_COMPAT' || robot.value?.enabled === false,
)
// WEB-R1C: server OperationReadiness is the ONLY control authority of the console — no legacy
// robot_readiness fallback; unknown / expired / failed / other vehicle / other boot / permission
// change → nothing allowed (useOperationReadiness).
const ops = useOperationReadiness(robot)
const opsReadiness = ops.readiness
const opsAuthority = ops.authority
const patrolReady = computed(() =>
  mapKind.value === 'scene'
    ? sceneAllowed('patrol_start')
    : mapKind.value === 'legacy' && ops.allowed('patrol_start'),
)
const returnReady = computed(() =>
  mapKind.value === 'scene'
    ? sceneAllowed('return_home')
    : mapKind.value === 'legacy' && ops.allowed('return_home'),
)
const stopReady = computed(() => ops.allowed('stop_motion'))
const estopReady = computed(() => ops.allowed('emergency_stop'))
const resetEstopReady = computed(() => ops.allowed('reset_estop'))
const manualReady = computed(() => ops.allowed('manual_control'))
// WEB-R1C: ONE vehicle_agent v1 command tracker shared by the device tab and the task bar; every
// v1 button additionally requires the server decision for its contract action.
const parkingSlots = computed(() => monitor.snapshot.parking_slots)
const V1_CONTRACT_ACTION: Record<string, string> = {
  start: 'start_vehicle',
  close: 'shutdown_vehicle',
  patrol: 'patrol_start',
  stop_patrol: 'patrol_pause',
  resume_patrol: 'patrol_resume',
  navigate: 'navigate_to_point',
  stop_navigate: 'cancel_mission',
  homing: 'return_home',
}
const agent = useAgentCommands(selectedSlotId, parkingSlots, (action) =>
  ops.allowed(V1_CONTRACT_ACTION[action] ?? `__unknown_${action}`),
)
const agentBound = computed(() => robot.value?.agent_protocol === 'VEHICLE_AGENT_V1')
// task bar: pause (canonical has no server pause yet → server reason shown) / continue / goal
const pauseState = computed(() => ops.state('patrol_pause'))
const pauseReady = computed(() => pauseState.value.allowed)
const resumeReady = computed(() => ops.allowed('patrol_resume') && Boolean(resumeTaskId.value))
const navigateReady = computed(() => !navigationReason.value)
const navigateTarget = computed(() =>
  mapKind.value === 'scene' ? selectedScenePoint.value?.code || '' : selectedSlot.value?.code || '',
)
// visible (not tooltip-only) reasons for the task buttons that are unavailable right now
const taskHint = computed(() => {
  if (agentBound.value) return ''
  const items: string[] = []
  if (!pauseReady.value && vehicleState.value === 'PATROLLING')
    items.push(`暂停：${pauseState.value.labels.join('、')}`)
  if (navigationReason.value) items.push(`目标导航：${navigationReason.value}`)
  return items.join('；')
})
// WEB-1：保护停车只呈现服务端资格（OperationReadiness.actions.protective_stop）。
// 当前服务端尚未提供该动作 → 恒为不可用并显示原因，绝不在前端推导或伪造。
const protectiveStop = computed(() => {
  const entry = ops.readiness.value?.actions?.protective_stop
  if (!entry) return { allowed: false, reason: '服务端尚未提供保护停车能力（未实现）' }
  return {
    allowed: false,
    reason: entry.allowed
      ? '保护停车下发链路尚未接入（待合同冻结）'
      : entry.reasons.map((code) => reasonCodeLabel(code) || code).join('、') || '不可用',
  }
})
/** readable server reasons for one action (display only; the decision is ops.allowed) */
const reasonText = (action: string) => [...new Set(ops.state(action).labels)].join('、')
const dockReason = computed(() => {
  if (readOnly.value) return '当前为只读接入，控制未开放'
  const failure = ops.failure.value
  if (failure) return `${reasonCodeLabel(failure) || failure}，全部操作暂不可用`
  const r = ops.readiness.value
  if (r?.control_frozen) {
    return `控制已冻结：${r.freeze_reasons.map((code) => reasonCodeLabel(code) || code).join('、')}`
  }
  if (mapKind.value === 'scene' && !patrolReady.value)
    return `场景任务：${sceneReason('patrol_start')}（停止/急停资格独立判定）`
  if (mapKind.value === 'none' || mapKind.value === 'loading')
    return '车辆没有可用地图：巡检/导航/返航不可用（停止/急停资格独立判定）'
  if (!patrolReady.value && !stopReady.value) return reasonText('stop_motion')
  return ''
})
const freshness = computed(() => {
  if (!robot.value?.server_received_at) return '数据离线'
  const age = Math.max(0, (Date.now() - Date.parse(robot.value.server_received_at)) / 1000)
  const stale = robot.value?.integration?.stale_seconds ?? 3
  const offline = robot.value?.integration?.offline_seconds ?? 10
  if (age >= offline) return '数据离线'
  if (age >= stale) return `数据陈旧 ${age.toFixed(1)}s`
  return '数据实时'
})
const situation = computed(() =>
  operationalSituation({
    criticalFire: primaryAlarm.value?.severity === 'CRITICAL',
    websocketConnected: monitor.connected,
    onlineState: robot.value?.online_state,
    localizationStatus: robot.value?.localization_status,
    estopActive: robot.value?.estop_active,
    estopSupport: robot.value?.data_channels?.estop?.support_state || 'NOT_CONNECTED',
  }),
)
const adminLiveWarning = computed<LiveVehicleWarning | null>(() => {
  const r = robot.value
  if (!r) return null
  const rs = (r.robot_status as Record<string, unknown> | null | undefined) ?? {}
  const smog = (r.smog_status as Record<string, unknown> | null | undefined) ?? {}
  const thermal = (r.thermal as Record<string, unknown> | null | undefined) ?? {}
  const distRaw = rs.path_obstacle_distance ?? rs.obstacle_distance_m
  const dist = typeof distRaw === 'number' && Number.isFinite(distRaw) ? distRaw : null
  const rearDistRaw = rs.rear_obstacle_distance ?? rs.rear_obstacle_distance_m
  const rearDist = typeof rearDistRaw === 'number' && Number.isFinite(rearDistRaw) ? rearDistRaw : null
  const pathStop = rs.path_stop_state === true
  const takeover = rs.obstacle_takeover === true
  const tempCandidates = [thermal.max_temp, thermal.value, rs.thermal_max_temp, r.top_ir_max, r.top_ir]
  const temp = tempCandidates.find((v): v is number => typeof v === 'number' && Number.isFinite(v)) ?? null
  if (smog.alarm === true || (temp != null && temp >= 65)) {
    const isCritical = smog.alarm === true || (temp != null && temp >= 90)
    return {
      severity: isCritical ? 'critical' : 'danger',
      badge: smog.alarm === true ? '烟雾火警' : '高温预警',
      title: smog.alarm === true ? '车端烟雾传感器触发火警' : `热成像最高温 ${temp?.toFixed(1)} °C`,
      detail: '请立即核查实时视频并研判现场火情',
    }
  }
  if (takeover) {
    const distTxt = dist != null ? `${dist.toFixed(2)} m` : '近距'
    const rearTxt = rearDist != null ? ` · 后方 ${rearDist.toFixed(2)} m` : ''
    return {
      severity: 'critical',
      badge: '长时间阻挡',
      title: '长时间阻挡，请求接管',
      detail: `前方障碍 ${distTxt}${rearTxt} · 策略：遇障停车`,
    }
  }
  if (pathStop || dist != null) {
    const distTxt = dist != null ? `${dist.toFixed(2)} m` : '近距'
    const rearTxt = rearDist != null ? ` / 后方 ${rearDist.toFixed(2)} m` : ''
    const stopped = pathStop || (dist != null && dist <= 2.0)
    return {
      severity: stopped ? 'danger' : 'warning',
      badge: rearDist != null ? '前后障碍' : '前方障碍',
      title:
        rearDist != null
          ? `前后方均有障碍阻挡（前 ${distTxt}${rearTxt}）`
          : dist != null
            ? `前方有障碍阻挡（距离 ${distTxt}）`
            : '前方有障碍阻挡，车辆已遇障停车',
      detail: `最近障碍距离 ${distTxt}${rearTxt} · 策略：遇障停车`,
    }
  }
  if (rearDist != null) {
    return {
      severity: rearDist <= 2.0 ? 'danger' : 'warning',
      badge: '后方障碍',
      title: `后方检测到障碍物（距离 ${rearDist.toFixed(2)} m）`,
      detail: '尾部雷达监测（车后 6.0 m / ±0.75 m）· 倒车或横移前请确认后方安全',
    }
  }
  const faults = Array.isArray(rs.wheel_faults) ? rs.wheel_faults.filter((c) => Number(c) !== 0) : []
  if (faults.length > 0) {
    return {
      severity: 'danger',
      badge: '舵轮故障',
      title: `检测到 ${faults.length} 路舵轮故障码`,
      detail: '请检查底盘 Modbus 4x324~4x331 状态',
    }
  }
  return null
})
// 保持 Teleport host 稳定，避免动态 Teleport 生命周期触发 renderer 异常路径。
const showSituationBanner = computed(
  () => Boolean(primaryAlarm.value) || Boolean(adminLiveWarning.value) || situation.value !== 'NORMAL',
)
// WEB-R1C: goal navigation = server navigate_to_point + local target-selection facts only
const navigationReason = computed(() => {
  if (mapKind.value === 'scene') {
    if (!selectedScenePoint.value) return '请先在地图选择业务点位'
    return scenePointAllowed.value ? '' : scenePointReason.value
  }
  if (mapKind.value !== 'legacy') return '车辆没有可用地图，任务不可用'
  if (!selectedSlot.value) return '请先在地图选择目标车位'
  if (!selectedSlot.value.enabled) return '该车位已禁用'
  if (!ops.allowed('navigate_to_point')) return reasonText('navigate_to_point') || '控制资格未就绪'
  if (robot.value?.agent_protocol === 'VEHICLE_AGENT_V1') return ''
  if (!selectedPreset.value) return '车位未显式关联 INSPECTION preset'
  if (activeTask.value) return `存在执行中任务：${activeTask.value.type}`
  return ''
})
// WEB-R1C: extinguishing has no contract action / server readiness in this release (ACTION_MATRIX:
// 暂缓) → never enabled from the console, whatever legacy robot fields say.
const extinguishReason = computed(() => {
  if (readOnly.value) return '当前为只读接入，控制未开放'
  if (ops.failure.value) return reasonCodeLabel(ops.failure.value) || ops.failure.value
  if (!ops.allowed('extinguish')) return reasonCodeLabel('EXTINGUISH_DEFERRED')
  if (activeTask.value) return '当前已有执行中任务'
  return ''
})
const targetSlotId = computed(() => activeTask.value?.target_parking_slot_id)
const primaryAlarmLocation = computed(() => {
  const id = primaryAlarm.value?.parking_slot_id
  if (!id) return undefined
  return monitor.snapshot.parking_slots.find((slot) => slot.id === id)?.code
})

const patrolOnline = computed(() => robot.value?.online_state === 'ONLINE')
// G1-R1：Agent 在线 ≠ 机器人控制就绪。V1 只读设备（未接入底盘）不得显示"待命"。
const v1ReadonlyMonitoring = computed(
  () =>
    robot.value?.agent_protocol === 'VEHICLE_AGENT_V1' &&
    robot.value?.agent_state?.status?.programs?.chassis !== true,
)
const patrolStatus = computed(() => {
  if (activeTask.value) return '巡检执行中'
  if (!patrolOnline.value) return '未接入'
  return v1ReadonlyMonitoring.value ? '只读监测' : '待命'
})
const patrolProgress = computed(() => activeTask.value?.progress ?? 0)
const patrolCode = computed(() => activeTask.value?.task_code || '—')
const roofStream = computed(() => monitor.activeRobotStreams.find((item) => item.camera_type === 'roof_rgb'))
const liveCheckpoint = computed(() => {
  const value = activeTask.value?.parameters_json?.live_checkpoint as
    | { index?: number; total?: number; current_slot_code?: string; next_slot_code?: string }
    | undefined
  return value
})
const patrolArt = computed(() => {
  if (robot.value?.estop_active) return robotAlarmArt
  if (activeTask.value) return robotOnlineArt
  return robotIdleArt
})
const patrolCardClass = computed(() => {
  if (robot.value?.estop_active) return 'is-estop'
  if (vehicleState.value === 'STOPPING' || vehicleState.value === 'PAUSED_SAFE') return 'is-stopping'
  if (vehicleState.value === 'RETURNING' || vehicleState.value === 'RETURN_STARTING') return 'is-returning'
  if (vehicleState.value === 'PATROLLING' || vehicleState.value === 'PATROL_STARTING') return 'is-patrolling'
  return 'is-idle'
})

function toast(value: string) {
  notice.value = value
  window.setTimeout(() => {
    if (notice.value === value) notice.value = ''
  }, 4000)
}
function friendlyError(reason: unknown): string {
  const data = (reason as { response?: { data?: { error?: { code?: string }; detail?: { code?: string } } } })
    ?.response?.data
  const code = data?.error?.code || data?.detail?.code || ''
  const labeled = reasonCodeLabel(code)
  if (labeled) return labeled
  const message = errorMessage(reason)
  const messageLabel = reasonCodeLabel(message)
  if (messageLabel) return messageLabel
  return message
}
// 每个命令用自己的服务器 readiness 做二次防护；reason 只负责展示，不再作为统一真值。
function requireControl(ready: boolean, label: string): boolean {
  // WEB-R2 R2-3: re-evaluate expiry on the click itself (a stale computed never admits)
  ops.tick()
  if (ready && !ops.failure.value) return true
  toast(dockReason.value || `${label}未就绪`)
  return false
}
async function refreshCoverage(): Promise<boolean> {
  if (!robot.value) return true
  try {
    coverage.value = (await api.get(`/robots/${robot.value.vehicle_id}/detection-coverage`)).data
    return true
  } catch {
    coverage.value = null
    return false
  }
}
// 覆盖率轮询：成功 1s；失败按 2s→4s→…→30s 退避，成功即恢复（API 重建期间不每秒打 502）
let coverageFailures = 0
let coverageStopped = false
function scheduleCoverage(delay: number) {
  window.clearTimeout(coverageTimer)
  if (coverageStopped) return
  coverageTimer = window.setTimeout(async () => {
    const ok = await refreshCoverage()
    if (coverageStopped) return
    coverageFailures = ok ? 0 : coverageFailures + 1
    scheduleCoverage(ok ? 1000 : pollBackoff(coverageFailures))
  }, delay)
}
async function refreshTimeline() {
  timeline.value = primaryAlarm.value ? (await api.get(`/alarms/${primaryAlarm.value.id}/timeline`)).data : []
}
watch(
  () => primaryAlarm.value?.id,
  () => void refreshTimeline(),
  { immediate: true },
)
watch(
  () => robot.value?.vehicle_id,
  () => {
    selectedSlotId.value = null
    selectedScenePointId.value = null
    selectedSceneSlotId.value = null
    stopOperation.value = null
    coverage.value = null
    void refreshCoverage()
  },
)

async function transition(action: 'acknowledge' | 'confirm' | 'resolve') {
  if (!primaryAlarm.value) return
  try {
    await api.post(`/alarms/${primaryAlarm.value.id}/${action}`)
    await monitor.loadSnapshot()
    await refreshTimeline()
  } catch (reason) {
    toast(errorMessage(reason))
  }
}
async function dispatch(mode: string) {
  if (!primaryAlarm.value) return
  if (!robot.value) {
    toast('当前无机器人，无法执行灭火动作')
    return
  }
  if (extinguishReason.value) {
    toast(extinguishReason.value)
    return
  }
  busyMode.value = mode
  try {
    await api.post(
      `/alarms/${primaryAlarm.value.id}/create-task`,
      {
        robot_id: robot.value.vehicle_id,
        trajectory_id: monitor.snapshot.trajectories[0]?.id,
        parameters: { source: 'OPERATIONS_HMI', extinguish_mode: mode },
      },
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    await monitor.loadSnapshot()
    await refreshTimeline()
    const label =
      (
        {
          DEPLOY_BLANKET: '灭火帐',
          SPRAY_AGENT: '灭火剂喷射',
          DEPLOY_THEN_SPRAY: '灭火帐+喷射',
        } as Record<string, string>
      )[mode] || '灭火'
    toast(`${label}任务已下发`)
  } catch (reason) {
    toast(friendlyError(reason))
  } finally {
    busyMode.value = ''
  }
}
async function createManualAlarm() {
  if (!selectedSlot.value || !monitor.snapshot.map_version) return
  try {
    const { data } = await api.post(
      '/alarms/manual',
      {
        parking_slot_id: selectedSlot.value.id,
        fire_type: 'unknown',
        note: `地图人工上报：${selectedSlot.value.code}`,
        map_version: monitor.snapshot.map_version.version,
        severity: 'HIGH',
        media: {},
      },
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    await monitor.loadSnapshot()
    primaryAlarmId.value = data.id
    toast(`${selectedSlot.value.code} 人工火情已创建`)
  } catch (reason) {
    toast(errorMessage(reason))
  }
}
async function navigate() {
  if (mapKind.value === 'scene') {
    const point = selectedScenePoint.value
    if (!point || !scenePointAllowed.value) {
      toast(scenePointReason.value || '请先选择业务点位')
      return
    }
    if (point.kind === 'RETURN_HOME') await startSceneMission('RETURN_HOME', { point_id: point.point_id })
    else await startSceneMission('NAVIGATE_TO_POINT', { point_id: point.point_id })
    return
  }
  if (mapKind.value !== 'legacy') return
  if (robot.value?.agent_protocol === 'VEHICLE_AGENT_V1') {
    await agent.send('navigate')
    return
  }
  if (!robot.value || !selectedPreset.value || navigationReason.value) return
  busyCommand.value = 'navigate'
  try {
    await api.post(
      `/robots/${robot.value.vehicle_id}/navigate-preset`,
      { navigation_preset_id: selectedPreset.value.id },
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    await monitor.loadSnapshot()
    toast(`已创建前往 ${selectedSlot.value?.code} 检测点的任务`)
  } catch (reason) {
    toast(errorMessage(reason))
  } finally {
    busyCommand.value = ''
  }
}
function pause() {
  // canonical patrol has no server pause action yet; the button stays disabled with the server
  // reason, and this handler refuses rather than improvising a pause through another command.
  if (!pauseReady.value) toast(pauseState.value.labels.join('、') || '暂停不可用')
}
async function patrol() {
  if (!robot.value) {
    toast('当前无机器人，无法开始巡检')
    return
  }
  if (mapKind.value === 'scene') {
    // the operator chooses the route of the current scene version; never a legacy plan name
    patrolDialogOpen.value = true
    return
  }
  if (mapKind.value !== 'legacy') {
    toast('车辆没有可用地图，不能开始巡检')
    return
  }
  if (!requireControl(patrolReady.value, '巡检')) return
  busyCommand.value = 'patrol'
  try {
    const plans = (await api.get('/patrol-plans')).data as Array<{
      id: string
      robot_id: string
      code: string
      enabled: boolean
    }>
    const enabled = plans.filter((item) => item.robot_id === robot.value?.id && item.enabled)
    const plan =
      enabled.find((item) => item.code === 'RIGHT_SIDE_S_CRUISE_PLAN') ||
      (enabled.length === 1 ? enabled[0] : undefined)
    if (!plan) throw new Error('存在多个可用巡检计划，请前往任务管理选择')
    await api.post(
      '/tasks/patrol-plan',
      {
        robot_id: robot.value.vehicle_id,
        patrol_plan_id: plan.id,
        resume_task_id: resumeTaskId.value || undefined,
        parameters: { source: 'OPERATIONS_HMI' },
      },
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    await monitor.loadSnapshot()
    toast(resumeTaskId.value ? '已从上次巡检位置继续' : '巡检任务已创建')
  } catch (reason) {
    toast(friendlyError(reason))
  } finally {
    busyCommand.value = ''
  }
}
async function pollStop(id: string) {
  window.clearInterval(stopTimer)
  stopTimer = window.setInterval(async () => {
    stopOperation.value = (await api.get(`/stop-operations/${id}`)).data
    if (
      ['VEHICLE_STATIONARY_CONFIRMED', 'PARTIAL_UNCONFIRMED', 'UNCONFIRMED', 'FAILED'].includes(
        stopOperation.value?.state || '',
      )
    ) {
      window.clearInterval(stopTimer)
      await monitor.loadSnapshot()
      const state = stopOperation.value?.state
      if (state === 'VEHICLE_STATIONARY_CONFIRMED') {
        window.setTimeout(() => {
          stopOperation.value = null
        }, 2000)
      } else if (state === 'PARTIAL_UNCONFIRMED') {
        window.setTimeout(() => {
          stopOperation.value = null
        }, 3000)
      }
      // UNCONFIRMED / FAILED keeps the bar visible and locks vehicle motion.
    }
  }, 500)
}
async function stop() {
  trackUiClick('STOP_MOTION', { target: 'stop-btn', robotId: robot.value?.vehicle_id })
  if (!robot.value) {
    toast('当前无机器人，无法停止')
    return
  }
  if (!requireControl(stopReady.value, '停止')) return
  busyCommand.value = 'stop'
  try {
    const res = (
      await api.post(
        `/robots/${robot.value.vehicle_id}/stop-operation`,
        {},
        { headers: { 'Idempotency-Key': newUuid() } },
      )
    ).data
    stopOperation.value = res
    if (stopOperation.value) void pollStop(stopOperation.value.id)
    void monitor.loadSnapshot()
    const cleared = res?.cleared as
      | { cleared_tasks?: number; released_leases?: number; cancelled_commands?: number }
      | undefined
    const detailParts: string[] = []
    if (cleared?.cleared_tasks) detailParts.push(`清除 ${cleared.cleared_tasks} 条任务`)
    if (cleared?.released_leases) detailParts.push('已释放遥控租约')
    toast(
      detailParts.length
        ? `已高优先级停止并归零运行状态（${detailParts.join('、')}），可直接执行下一任务`
        : '已高优先级下发全部任务清除与零速锁止，运行态已归零',
    )
  } catch (reason) {
    toast(friendlyError(reason))
  } finally {
    busyCommand.value = ''
  }
}
async function home() {
  trackUiClick('RETURN_HOME', { target: 'home-btn', robotId: robot.value?.vehicle_id })
  if (!robot.value) {
    toast('当前无机器人，无法返回待命区')
    return
  }
  if (mapKind.value === 'scene') {
    // the HOME of the current scene version (server picks the single RETURN_HOME point)
    if (!sceneAllowed('return_home')) {
      toast(sceneReason('return_home'))
      return
    }
    await startSceneMission('RETURN_HOME', {})
    return
  }
  if (mapKind.value !== 'legacy') {
    toast('车辆没有可用地图，不能返航')
    return
  }
  if (!requireControl(returnReady.value, '返航')) return
  busyCommand.value = 'home'
  try {
    await api.post(
      '/tasks/return-dock',
      { robot_id: robot.value.vehicle_id, parameters: { source: 'OPERATIONS_HMI' } },
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    await monitor.loadSnapshot()
    toast('返回待命区任务已创建')
  } catch (reason) {
    toast(friendlyError(reason))
  } finally {
    busyCommand.value = ''
  }
}
async function estop() {
  trackUiClick('EMERGENCY_STOP', { target: 'estop-btn', robotId: robot.value?.vehicle_id })
  if (!robot.value) {
    toast('当前无机器人，无法执行软件急停')
    return
  }
  if (!requireControl(estopReady.value, '软件急停')) return
  busyCommand.value = 'estop'
  try {
    const { data } = await api.post(
      `/robots/${robot.value.vehicle_id}/commands/emergency-stop`,
      {},
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    const cmdId = String(data?.command_id || data?.id || '')
    lastCommandReceipt.value = {
      commandId: cmdId || `estop-${Date.now()}`,
      action: 'emergency_stop',
      label: '紧急停止',
      status: 'PENDING',
      message: '软件急停命令已发送，等待车辆确认…',
      at: receiptTimeLabel(),
    }
    await monitor.loadSnapshot()
    toast('软件急停命令已发送，等待车辆确认')
    if (cmdId) {
      void pollCommandReceipt(cmdId, 'emergency_stop', '紧急停止')
    }
  } catch (reason) {
    const msg = friendlyError(reason)
    lastCommandReceipt.value = {
      commandId: `estop-err-${Date.now()}`,
      action: 'emergency_stop',
      label: '紧急停止',
      status: 'REJECTED',
      message: msg,
      at: receiptTimeLabel(),
    }
    toast(msg)
  } finally {
    busyCommand.value = ''
  }
}
async function waitForEstopCleared(commandId?: string): Promise<'cleared' | 'pending' | 'rejected'> {
  const started = Date.now()
  while (Date.now() - started < 10000) {
    try {
      await monitor.loadSnapshot()
    } catch {
      /* keep polling */
    }
    if (robot.value?.estop_active === false) return 'cleared'
    if (commandId) {
      try {
        const command = (await api.get(`/commands/${commandId}`)).data
        if (command?.ack_status === 'rejected') return 'rejected'
      } catch {
        /* command may not exist yet */
      }
    }
    await new Promise((resolve) => window.setTimeout(resolve, 500))
  }
  return robot.value?.estop_active === false ? 'cleared' : 'pending'
}
async function resetEstop() {
  if (!robot.value) {
    toast('当前无机器人，无法解除软件急停')
    return
  }
  if (!requireControl(resetEstopReady.value, '急停复位')) return
  busyCommand.value = 'reset-estop'
  try {
    const { data } = await api.post(
      `/robots/${robot.value.vehicle_id}/commands/reset-estop`,
      {},
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    toast('正在解除软件急停，等待车辆确认')
    const result = await waitForEstopCleared(data?.command_id)
    if (result === 'cleared') toast('软件急停已解除，车辆当前处于待命状态')
    else if (result === 'rejected') toast('复位命令被车辆拒绝')
    else toast('复位命令已下发，但尚未收到车辆状态确认')
  } catch (reason) {
    toast(friendlyError(reason))
  } finally {
    busyCommand.value = ''
  }
}

const lastCommandReceipt = ref<CommandReceipt | null>(null)
let receiptDisposed = false

function receiptTimeLabel(): string {
  return new Date().toTimeString().slice(0, 8)
}

function formatAckMessage(cmdRow: Record<string, any> | null | undefined, fallback: string): string {
  const payloadReason =
    cmdRow?.ack_payload_json && typeof cmdRow.ack_payload_json.reason === 'string'
      ? cmdRow.ack_payload_json.reason.trim()
      : ''
  if (payloadReason) return payloadReason
  const rawReason = typeof cmdRow?.ack_reason === 'string' ? cmdRow.ack_reason.trim() : ''
  if (!rawReason) return fallback
  const translated = reasonCodeLabel(rawReason)
  return translated && translated !== rawReason ? translated : rawReason
}

async function pollCommandReceipt(commandId: string, actionKey: string, label: string): Promise<void> {
  const timeoutMs = actionKey === 'start_vehicle' || actionKey === 'shutdown_vehicle' ? 18000 : 8000
  const started = Date.now()
  while (!receiptDisposed && Date.now() - started < timeoutMs) {
    await new Promise((resolve) => window.setTimeout(resolve, 350))
    if (receiptDisposed) return
    try {
      const cmdRow = (await api.get(`/commands/${commandId}`)).data as Record<string, any>
      const status = String(cmdRow?.lifecycle_status || '').toUpperCase()
      if (status === 'ACK_ACCEPTED' || status === 'SUCCEEDED') {
        const msg = formatAckMessage(cmdRow, `${label}已由车端接收执行`)
        if (lastCommandReceipt.value?.commandId === commandId) {
          lastCommandReceipt.value = {
            commandId,
            action: actionKey,
            label,
            status: 'ACCEPTED',
            message: msg,
            at: receiptTimeLabel(),
          }
        }
        toast(`✓ ${label}：${msg}`)
        void monitor.loadSnapshot()
        return
      }
      if (
        status === 'ACK_REJECTED' ||
        status === 'ACK_UNSUPPORTED' ||
        status === 'FAILED' ||
        status === 'CANCELLED' ||
        status === 'EXPIRED'
      ) {
        const msg = formatAckMessage(cmdRow, status === 'EXPIRED' ? '指令超时未获车端响应' : '车端拒绝执行')
        if (lastCommandReceipt.value?.commandId === commandId) {
          lastCommandReceipt.value = {
            commandId,
            action: actionKey,
            label,
            status: 'REJECTED',
            message: msg,
            at: receiptTimeLabel(),
          }
        }
        toast(`✕ ${label}失败：${msg}`)
        void monitor.loadSnapshot()
        return
      }
    } catch {
      /* transient poll error; keep polling until timeout */
    }
  }
  if (!receiptDisposed && lastCommandReceipt.value?.commandId === commandId && lastCommandReceipt.value.status === 'PENDING') {
    const msg = '未在限定时间内收到车端回执，请检查车端网络或代理日志'
    lastCommandReceipt.value = {
      commandId,
      action: actionKey,
      label,
      status: 'TIMEOUT',
      message: msg,
      at: receiptTimeLabel(),
    }
    toast(`⚠ ${label}：${msg}`)
  }
}

async function dispatchOperatorAction(
  actionKey: string,
  label: string,
  params: Record<string, unknown> = {},
): Promise<boolean> {
  if (!robot.value) {
    toast(`当前无在线车辆，无法执行${label}`)
    return false
  }
  const supported = robot.value.supported_commands ?? []
  const frozen = opsReadiness.value?.control_frozen !== false
  if (frozen) {
    const msg = `${label}当前未放行：云端实车下行门禁处于冻结状态`
    lastCommandReceipt.value = {
      commandId: `local-${Date.now()}`,
      action: actionKey,
      label,
      status: 'REJECTED',
      message: msg,
      at: receiptTimeLabel(),
    }
    toast(msg)
    return false
  }
  if (!supported.includes(actionKey)) {
    const state = ops.state(actionKey)
    const msg = state.labels.join('、') || `车辆能力未声明 ${actionKey}`
    lastCommandReceipt.value = {
      commandId: `local-${Date.now()}`,
      action: actionKey,
      label,
      status: 'REJECTED',
      message: msg,
      at: receiptTimeLabel(),
    }
    toast(`${label}当前未放行：${msg}`)
    return false
  }
  busyCommand.value = actionKey
  try {
    const { data } = await api.post(
      `/robots/${robot.value.vehicle_id}/commands/action`,
      { action: actionKey, params },
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    const cmdId = String(data.command_id || data.id || '')
    lastCommandReceipt.value = {
      commandId: cmdId || `cmd-${Date.now()}`,
      action: actionKey,
      label,
      status: 'PENDING',
      message: `指令已下发车端（${cmdId || '已入队'}），正在等待车端执行回执…`,
      at: receiptTimeLabel(),
    }
    toast(`${label}指令已下发车端，等待回执…`)
    void monitor.loadSnapshot()
    if (cmdId) {
      void pollCommandReceipt(cmdId, actionKey, label)
    }
    return true
  } catch (reason) {
    const msg = friendlyError(reason)
    lastCommandReceipt.value = {
      commandId: `err-${Date.now()}`,
      action: actionKey,
      label,
      status: 'REJECTED',
      message: msg,
      at: receiptTimeLabel(),
    }
    toast(msg)
    return false
  } finally {
    busyCommand.value = ''
  }
}

async function operatorPatrolAction(
  actionKey: 'patrol_start' | 'patrol_resume',
  label: string,
  params: Record<string, unknown> = {},
): Promise<void> {
  if (robot.value?.supported_commands?.includes(actionKey)) {
    await dispatchOperatorAction(actionKey, label, params)
    return
  }
  await patrol()
}

async function operatorReturnHome(): Promise<void> {
  if (robot.value?.supported_commands?.includes('return_home')) {
    await dispatchOperatorAction('return_home', '一键返航')
    return
  }
  await home()
}

async function operatorSpotReturn(): Promise<void> {
  if (robot.value?.supported_commands?.includes('spot_return')) {
    await dispatchOperatorAction('spot_return', '目标点返回')
    return
  }
  if (robot.value?.supported_commands?.includes('return_home')) {
    await dispatchOperatorAction('return_home', '目标点返回（返航）')
    return
  }
  await home()
}

async function operatorNavigateToSlot(slotCode: string): Promise<void> {
  if (!robot.value) {
    toast('当前无在线车辆，无法前往车位')
    return
  }
  const cleanCode = slotCode.replace(/^A-/i, '')
  if (robot.value.supported_commands?.includes('navigate_slot')) {
    await dispatchOperatorAction('navigate_slot', `前往 ${cleanCode} 号车位`, { slot_code: cleanCode })
    return
  }
  const scene = sceneView.value?.scene
  const matchedSceneSlot = (scene?.parking_slots ?? []).find(
    (s) => s.code.replace(/^A-/i, '') === cleanCode,
  )
  if (matchedSceneSlot && scene) {
    selectedSceneSlotId.value = matchedSceneSlot.slot_id
    const linkedPoint = scene.points.find((p) => p.slot_id === matchedSceneSlot.slot_id)
    if (linkedPoint) {
      if (!sceneAllowed('navigate_to_point')) {
        toast(sceneReason('navigate_to_point') || `车位 ${cleanCode} 前往指令当前不可用（已记录审计）`)
        return
      }
      await startSceneMission('NAVIGATE_TO_POINT', { point_id: linkedPoint.point_id })
      return
    }
    toast(`已选中 ${cleanCode} 号车位；该车位尚未绑定对应停靠航点或下行门禁已冻结（已记录操作日志）`)
    return
  }
  toast(`当前实车下行门禁处于冻结或未绑定场景，已拦截前往 ${cleanCode} 号车位（已记录操作日志）`)
}

function operatorDeviceAction(actionKey: string, label: string): void {
  void dispatchOperatorAction(actionKey, label)
}

onMounted(() => {
  scheduleCoverage(0)
})
watch(
  [() => robot.value?.vehicle_id ?? null, () => consoleScope.value.scopeKey, () => sceneView.value?.scene?.scene_id ?? null],
  () => {
    clearDevPcdSample()
    if (sceneViewportMode.value === '3D') {
      sceneViewportMode.value = '2D'
    }
  },
)
const canManageCloudLink = computed(() => auth.can('settings.manage'))
const cloudLinkEnabled = computed(() => monitor.cloudLink.enabled !== false)
const onlineRobotCount = computed(
  () => monitor.snapshot.robots.filter((r) => r.online_state === 'ONLINE').length,
)

// 管理员控制台与操作员工作台同步的实车状态、单键启停、停止任务与主动底盘模式切换
const adminRs = computed<Record<string, unknown>>(
  () => ((robot.value?.robot_status as Record<string, unknown> | null | undefined) ?? {}),
)
const adminSupportsR002Control = computed(() =>
  Boolean(robot.value?.supported_commands?.includes('start_vehicle')),
)
const adminVehicleStarting = computed(
  () => adminRs.value.vehicle_starting === true || busyCommand.value === 'start_vehicle',
)
const adminVehicleShuttingDown = computed(() => busyCommand.value === 'shutdown_vehicle')
const adminVehicleStarted = computed(() => {
  if (adminVehicleStarting.value) return false
  if (typeof adminRs.value.vehicle_started === 'boolean') return adminRs.value.vehicle_started
  return adminRs.value.chassis_alive === true && adminRs.value.nav_alive === true
})
const adminCurrentTaskLabel = computed(() => {
  const lbl = typeof adminRs.value.current_task_label === 'string' ? adminRs.value.current_task_label.trim() : ''
  if (lbl) return lbl
  if (robot.value?.online_state !== 'ONLINE') return '离线'
  if (adminVehicleStarting.value) return '正在启动底盘与导航…'
  return adminVehicleStarted.value ? '待命就绪' : '车辆未启动'
})
const adminChassisModeNum = computed<number | null>(() => {
  const raw = adminRs.value.chassis_control_mode
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null
})
const adminChassisModeLabel = computed(() => {
  const m = adminChassisModeNum.value
  if (m === 3) return 'ROS自动'
  if (m === 0) return '手动模式'
  return adminVehicleStarted.value ? '待同步' : '未启动'
})
const adminWheelFaultCount = computed(() => {
  const faults = adminRs.value.wheel_faults
  return Array.isArray(faults) ? faults.filter((c) => Number(c) !== 0).length : 0
})
const adminPatrolRouteLabel = computed(() => {
  const taskRoute = (activeTask.value as Record<string, any> | undefined)?.route_name
  if (typeof taskRoute === 'string' && taskRoute.trim()) return taskRoute.trim()
  const rno = Number(adminRs.value.patrol_route_no)
  if (Number.isFinite(rno) && rno >= 1) return `实车路线 ${rno}`
  return adminSupportsR002Control.value ? '按车端当前选定路线' : '右侧全覆盖 S 型'
})
const adminPatrolWaypointProgress = computed(() => {
  const nextIdx = Number(adminRs.value.patrol_next_index)
  const total = Number(adminRs.value.patrol_count)
  if (Number.isFinite(nextIdx) && Number.isFinite(total) && total > 0) {
    return `${Math.min(total, Math.max(0, nextIdx))} / ${total}`
  }
  return ''
})

async function onAdminMergedVehiclePower(): Promise<void> {
  if (!robot.value || adminVehicleStarting.value || adminVehicleShuttingDown.value) return
  if (!adminVehicleStarted.value) {
    await dispatchOperatorAction('start_vehicle', '启动车辆')
    return
  }
  const outcome = await confirmDangerousAction({
    action: 'ADMIN_SHUTDOWN_VEHICLE',
    title: '确认关闭车辆系统',
    riskLevel: 'DANGEROUS',
    label: '关闭车辆',
    targetName: robot.value.vehicle_id,
    robotId: robot.value.vehicle_id,
    category: 'DEVICE',
    consequences: [
      '将停止当前巡逻或导航任务并下发零速指令。',
      '将关闭车端底盘与导航进程，关闭后需重新启动才可执行运动控制。',
    ],
    confirmText: '确认关闭车辆',
  })
  if (!outcome.confirmed) return
  await dispatchOperatorAction('shutdown_vehicle', '关闭车辆')
}

async function onAdminSwitchChassisMode(targetMode: 'ROS_AUTO' | 'MANUAL'): Promise<void> {
  if (!robot.value || !adminVehicleStarted.value) return
  const modeVal = targetMode === 'ROS_AUTO' ? 3 : 0
  if (adminChassisModeNum.value === modeVal) return
  await dispatchOperatorAction(
    'chassis_mode',
    targetMode === 'ROS_AUTO' ? '切换底盘为 ROS自动' : '切换底盘为 手动模式',
    { mode: modeVal },
  )
}

async function onAdminToggleCloudLink(): Promise<void> {
  if (!canManageCloudLink.value || monitor.cloudLinkBusy) return
  const nextEnabled = !cloudLinkEnabled.value
  const outcome = await confirmDangerousAction({
    action: nextEnabled ? 'CLOUD_LINK_ENABLE' : 'CLOUD_LINK_DISABLE',
    title: nextEnabled ? '确认开启云端全部连接并重新连接' : '高危确认：关闭云端全部接收与控制',
    riskLevel: nextEnabled ? 'DANGEROUS' : 'CRITICAL',
    label: nextEnabled ? '打开云端全部连接' : '关闭云端全部连接',
    targetName: '全站云端链路 (MQTT / 下行控制 / 视频)',
    robotId: robot.value?.vehicle_id,
    category: 'SAFETY',
    consequences: nextEnabled
      ? [
          '将立即恢复云端 MQTT 遥测/状态接收，并重新建立车辆在线同步与视频拉流。',
          '车辆下行控制仍严格受各车安全门禁与能力声明保护。',
        ]
      : [
          '将立即停止云端所有车辆的 MQTT 数据接收，并阻断全部下行控制指令。',
          '将立即撤销所有活跃手动遥控租约并暂停视频流拉取，便于车端现场调试。',
        ],
    confirmText: nextEnabled ? '确认打开并重连' : '确认关闭云端全部连接',
    requireSafetyCheck: !nextEnabled,
    safetyCheckLabel: '我已确认需要全局关闭云端接收与控制以进行车端调整',
  })
  if (!outcome.confirmed) return
  try {
    await monitor.toggleCloudLink(
      nextEnabled,
      nextEnabled ? '管理员在控制台恢复云端连接' : '管理员在控制台一键关闭云端全部接收与控制',
    )
    await Promise.allSettled([ops.refresh(), consoleScene.refresh()])
    toast(nextEnabled ? '云端接收与控制已重新开启并放行，正在自动重连车辆与视频' : '已关闭云端全部接收与控制，车端可安全调整')
  } catch (reason) {
    toast(friendlyError(reason))
  }
}

onUnmounted(() => {
  receiptDisposed = true
  clearDevPcdSample()
  coverageStopped = true
  window.clearTimeout(coverageTimer)
  window.clearInterval(stopTimer)
})
</script>

<template>
  <OperatorWorkstation
    v-if="showOperatorWorkstation"
    v-model:selected-slot-code="operatorSlotCode"
    :robot="robot ?? null"
    :site-name="monitor.snapshot.site?.name || '园区停车场'"
    :scene-view="sceneView"
    :pose-state="consoleScene.poseState.value"
    :streams="monitor.activeRobotStreams"
    :alarms="monitor.activeRobotAlarms"
    :tasks="monitor.snapshot.tasks"
    :active-task="monitor.activeTask ?? null"
    :action-state="ops.state"
    :manual-allowed="ops.allowed('manual_control')"
    :motion-frozen="opsReadiness?.control_frozen !== false"
    :cloud-paused="!cloudLinkEnabled"
    :command-receipt="lastCommandReceipt"
    :notice="notice"
    @patrol-start="
      (routePayload) =>
        operatorPatrolAction(
          'patrol_start',
          routePayload?.route_name ? `开始巡逻（${routePayload.route_name}）` : '开始巡逻',
          routePayload ?? {},
        )
    "
    @patrol-stop="stop"
    @patrol-resume="operatorPatrolAction('patrol_resume', '恢复巡逻')"
    @return-home="operatorReturnHome"
    @navigate-slot="operatorNavigateToSlot"
    @stop-target="stop"
    @spot-return="operatorSpotReturn"
    @estop="estop"
    @reset-estop="resetEstop"
    @start-vehicle="operatorDeviceAction('start_vehicle', '启动车辆')"
    @shutdown-vehicle="operatorDeviceAction('shutdown_vehicle', '关闭车辆')"
    @fire-blanket-deploy="operatorDeviceAction('fire_shield_open', '展开防火布')"
    @fire-blanket-retract="operatorDeviceAction('fire_shield_close', '收起防火布')"
    @fire-blanket-stop="operatorDeviceAction('fire_shield_stop', '机构全部急停')"
    @fire-blanket-resume="operatorDeviceAction('fire_shield_resume', '恢复展开防火布')"
    @voice-speak="(p) => dispatchOperatorAction('voice_speak', '语音播报', p)"
    @voice-stop="dispatchOperatorAction('voice_stop', '停止语音播报')"
    @chassis-mode-change="(mode) => dispatchOperatorAction('chassis_mode', '底盘模式切换', { mode: mode === 'ROS_AUTO' ? 3 : 0 })"
    @mechanism-regs="(p) => dispatchOperatorAction('mechanism_regs', p.label, { regs: p.regs })"
    @toast="toast"
  />
  <main v-else class="yd-monitor-view console-v21" :class="{ 'is-alarm': Boolean(primaryAlarm) }">
    <header class="console-head">
      <div class="admin-command-strip" data-testid="admin-control-bar">
        <div class="admin-strip-left">
          <span class="admin-strip-badge" :class="{ off: !cloudLinkEnabled }">
            <i />
            {{ cloudLinkEnabled ? '云端接收：运行中' : '云端接收：已全部关闭' }}
          </span>
          <span class="admin-strip-meta">
            在线车辆 <b>{{ onlineRobotCount }}</b> / {{ monitor.snapshot.robots.length }} 台
          </span>
          <span
            class="admin-strip-meta"
            :title="(opsReadiness?.freeze_reasons ?? []).join(', ') || '下行控制门禁正常放行'"
          >
            下行门禁：<b :class="{ warn: !cloudLinkEnabled || opsReadiness?.control_frozen !== false }">{{
              !cloudLinkEnabled
                ? '总开关已关断'
                : opsReadiness?.control_frozen === false
                  ? '已放行'
                  : '已冻结'
            }}</b>
          </span>
          <template v-if="adminSupportsR002Control">
            <span class="admin-strip-meta" data-testid="admin-current-task-pill">
              运行状态：<b>{{ adminCurrentTaskLabel }}</b>
            </span>
            <span class="admin-strip-meta" data-testid="admin-chassis-wheel-pill">
              底盘：<b>{{ adminChassisModeLabel }}</b> · 舵轮：<b :class="{ warn: adminWheelFaultCount > 0 }">{{
                adminWheelFaultCount > 0 ? `${adminWheelFaultCount}路故障` : adminVehicleStarted ? '4轮正常' : '--'
              }}</b>
            </span>
          </template>
        </div>
        <div class="admin-strip-actions">
          <template v-if="adminSupportsR002Control">
            <button
              type="button"
              class="admin-veh-btn"
              :class="adminVehicleStarted ? 'is-shutdown' : 'is-start'"
              :disabled="
                !cloudLinkEnabled ||
                opsReadiness?.control_frozen !== false ||
                robot?.online_state !== 'ONLINE' ||
                adminVehicleStarting ||
                adminVehicleShuttingDown
              "
              data-testid="admin-merged-power-btn"
              @click="onAdminMergedVehiclePower"
            >
              {{
                adminVehicleStarting
                  ? '启动中…'
                  : adminVehicleShuttingDown
                    ? '关闭中…'
                    : adminVehicleStarted
                      ? '关闭车辆'
                      : '启动车辆'
              }}
            </button>
            <button
              type="button"
              class="admin-veh-btn is-stop-task"
              :disabled="!stopReady || Boolean(busyCommand)"
              data-testid="admin-stop-task-btn"
              title="高优先级一键停止并清除全部任务、遥控租约、机构与残余速度，保证运行态归零"
              @click="stop"
            >
              停止/清除任务
            </button>
            <div class="admin-mode-seg" role="group" aria-label="底盘控制模式切换" data-testid="admin-chassis-mode-switch">
              <button
                type="button"
                :class="{ active: adminChassisModeNum === 3 }"
                :disabled="!adminVehicleStarted || Boolean(busyCommand)"
                @click="onAdminSwitchChassisMode('ROS_AUTO')"
              >
                ROS自动
              </button>
              <button
                type="button"
                :class="{ active: adminChassisModeNum === 0 }"
                :disabled="!adminVehicleStarted || Boolean(busyCommand)"
                @click="onAdminSwitchChassisMode('MANUAL')"
              >
                手动
              </button>
            </div>
          </template>
          <RouterLink v-if="auth.can('map.read')" to="/parking" class="admin-quick-link">
            地图与点位
          </RouterLink>
          <RouterLink v-if="auth.can('map.edit')" to="/maps/editor" class="admin-quick-link">
            巡逻路线编辑
          </RouterLink>
          <RouterLink v-if="auth.can('robot.read')" to="/robots" class="admin-quick-link">
            车队设备
          </RouterLink>
          <RouterLink v-if="auth.can('user.manage')" to="/users" class="admin-quick-link">
            人员权限
          </RouterLink>
          <RouterLink v-if="auth.can('audit.read')" to="/audit" class="admin-quick-link">
            操作审计
          </RouterLink>
          <button
            v-if="canManageCloudLink"
            type="button"
            class="admin-cloud-toggle-btn"
            :class="{ 'is-off': !cloudLinkEnabled }"
            :disabled="monitor.cloudLinkBusy"
            data-testid="admin-cloud-link-toggle"
            data-audit-ignore
            @click="onAdminToggleCloudLink"
          >
            {{
              monitor.cloudLinkBusy
                ? '正在切换…'
                : cloudLinkEnabled
                  ? '关闭云端全部连接'
                  : '打开云端并重新连接'
            }}
          </button>
        </div>
      </div>
      <ConsoleStatusBar
        :readiness="opsReadiness"
        :readiness-authority="opsAuthority"
        :server-pose="consoleScene.view.value?.pose ?? null"
        :server-pose-state="consoleScene.view.value ? consoleScene.poseState.value : undefined"
      />
      <VehicleAgentKpis />
    </header>
    <div v-if="notice" class="toast">{{ notice }}</div>
    <!-- workspace-alert 与 MonitorView 在同一 App shell mount tick 创建；
         用 Teleport defer 确保 target 在 shell 插入 document 后再解析，避免 target 尚未入 document。 -->
    <Teleport defer to="#workspace-alert">
      <div class="monitor-situation-host">
        <SituationBanner
          v-if="showSituationBanner"
          :state="situation"
          :alarm="primaryAlarm"
          :live-warning="adminLiveWarning"
          @select="primaryAlarmId = primaryAlarm?.id || null"
        />
      </div>
    </Teleport>
    <section class="yd-monitor-core">
      <section class="panel operations-map-panel" :data-pcd-sample-state="pcdSampleState">
        <header>
          <div v-if="mapKind === 'scene' && sceneView?.scene">
            <h2>运营地图</h2>
            <span data-testid="scene-map-title"
              >场地地图 {{ sceneView.scene.map_code }} · 场景 {{ sceneView.scene.version }} · rev
              {{ sceneView.scene.revision }}
              <b v-if="sceneView.draft_preview" class="draft-flag">草稿预览</b></span
            >
          </div>
          <div v-else-if="consoleScene.view.value?.business_mode === 'SCENE_V2'">
            <h2>运营地图</h2>
            <span>V2.1 场景车辆 · 不使用旧停车场地图</span>
          </div>
          <div v-else>
            <h2>停车场二维地图</h2>
            <span
              >{{ monitor.snapshot.site?.name || '未配置场站' }} · 地图
              {{ mapKind === 'legacy' ? monitor.snapshot.map_version?.version || '--' : '--' }}</span
            >
          </div>
          <nav v-if="mapKind === 'legacy'" class="hmi-map-tabs" aria-label="地图显示">
            <button type="button" :aria-pressed="mapMode === 'live'" @click="mapMode = 'live'">
              实时地图
            </button>
            <button type="button" :aria-pressed="mapMode === 'parking'" @click="mapMode = 'parking'">
              车位地图
            </button>
          </nav>
          <div v-if="mapKind === 'scene' && sceneView?.scene" class="scene-slot-toolbar">
            <div v-if="isDevSamplePreviewEnabled" class="hmi-map-tabs" role="group" aria-label="视图维度">
              <button
                type="button"
                data-testid="monitor-view-2d"
                :aria-pressed="sceneViewportMode === '2D'"
                @click="sceneViewportMode = '2D'"
              >
                2D 地图
              </button>
              <button
                type="button"
                data-testid="monitor-view-3d"
                :aria-pressed="sceneViewportMode === '3D'"
                @click="viewport3dFallbackNotice = ''; sceneViewportMode = '3D'"
              >
                3D 预览
              </button>
            </div>
            <div v-if="isDevSamplePreviewEnabled" class="dev-pcd-toolbar" data-testid="dev-pcd-toolbar">
              <label class="dev-pcd-picker" data-testid="dev-pcd-picker-label">
                <span>加载 PCD 样本</span>
                <input
                  type="file"
                  accept=".pcd"
                  class="dev-pcd-file-input"
                  data-testid="dev-pcd-file-input"
                  @change="onDevPcdFileSelected"
                />
              </label>
              <select
                v-if="pcdSampleLod"
                v-model.number="pcdSampleVoxelM"
                class="dev-pcd-select"
                data-testid="dev-pcd-voxel-select"
                aria-label="PCD LOD 体素尺寸"
                @change="onDevPcdVoxelChange"
              >
                <option :value="0.5">0.5m LOD</option>
                <option :value="0.3">0.3m LOD</option>
                <option :value="0.2">0.2m LOD</option>
              </select>
              <button
                v-if="pcdSampleLod && sceneViewportMode === '2D'"
                type="button"
                class="text-button"
                data-testid="dev-pcd-2d-toggle"
                :aria-pressed="show2dPcdOverlay"
                @click="show2dPcdOverlay = !show2dPcdOverlay"
              >
                {{ show2dPcdOverlay ? '关闭2D点云叠加' : '2D点云叠加(预览)' }}
              </button>
              <button
                v-if="pcdSampleLod"
                type="button"
                class="text-button"
                data-testid="dev-pcd-clear"
                @click="clearDevPcdSample(); sceneViewportMode = '2D'"
              >
                清除样本
              </button>
            </div>
            <span class="scene-slot-summary" data-testid="scene-slot-count">
              车位 {{ sceneSlotCount
              }}<template v-if="selectedSceneSlot"> · 已选 {{ selectedSceneSlot.code }}</template>
            </span>
            <button
              v-if="auth.can('map.edit')"
              type="button"
              class="text-button"
              data-testid="scene-add-slot-entry"
              @click="openSceneEditorForParking"
            >
              新增车位
            </button>
          </div>
          <div v-if="mapKind !== 'none' && mapKind !== 'loading'" class="map-layer-control">
            <button
              class="layer-trigger"
              type="button"
              aria-label="图层"
              data-testid="layer-menu-trigger"
              @click="layerMenuOpen = !layerMenuOpen"
            >
              <LayersIcon /><span>图层</span><ChevronDownIcon class="layer-chevron" />
            </button>
            <div v-if="layerMenuOpen" class="layer-menu" data-testid="layer-menu">
              <template v-if="mapKind === 'scene'">
                <label data-testid="layer-toggle-site-visual"
                  ><input
                    v-model="sceneLayers.siteVisual"
                    type="checkbox"
                    data-testid="layer-checkbox-site-visual"
                  /><span>SITE_VISUAL 外观层</span></label
                >
                <label data-testid="layer-toggle-slots"
                  ><input
                    v-model="sceneLayers.slots"
                    type="checkbox"
                    data-testid="layer-checkbox-slots"
                  /><span>车位轮廓（{{ sceneSlotCount }}）</span></label
                >
                <label data-testid="layer-toggle-slot-labels"
                  ><input
                    v-model="sceneLayers.slotLabels"
                    type="checkbox"
                    data-testid="layer-checkbox-slot-labels"
                  /><span>车位编号</span></label
                >
                <label data-testid="layer-toggle-points"
                  ><input
                    v-model="sceneLayers.points"
                    type="checkbox"
                    data-testid="layer-checkbox-points"
                  /><span>业务点位（W / HOME）</span></label
                >
                <label data-testid="layer-toggle-route"
                  ><input
                    v-model="sceneLayers.route"
                    type="checkbox"
                    data-testid="layer-checkbox-route"
                  /><span>参考路线</span></label
                >
                <label data-testid="layer-toggle-footprint"
                  ><input
                    v-model="sceneLayers.vehicleFootprint"
                    type="checkbox"
                    data-testid="layer-checkbox-footprint"
                  /><span>车体物理轮廓（3.0×1.5m）</span></label
                >
              </template>
              <template v-else>
                <label><input v-model="layers.route" type="checkbox" /><span>巡检路线</span></label>
                <label v-if="mapKind === 'legacy'"
                  ><input v-model="layers.coverage" type="checkbox" /><span>检测范围</span></label
                >
                <label><input v-model="layers.semantic" type="checkbox" /><span>语义点</span></label>
              </template>
            </div>
          </div>
        </header>
        <p
          v-if="viewport3dFallbackNotice"
          class="scene-fallback-banner"
          data-testid="monitor-3d-fallback-banner"
          role="status"
        >
          {{ viewport3dFallbackNotice }}
        </p>
        <SceneViewport3D
          v-if="mapKind === 'scene' && sceneView && sceneViewportMode === '3D'"
          data-testid="monitor-scene-viewport-3d"
          :vehicle-id="robot?.vehicle_id ?? null"
          :scope-key="`${consoleScope.scopeKey}|${sceneView.scene?.scene_id ?? ''}`"
          :pcd-lod="pcdSampleLod"
          :origin-xyz="ROUND5_ORIGIN_XYZ"
          :rotation="MAP_TO_GLTF_R"
          :parking-slots="[]"
          :routes="[]"
          :alarms="[]"
          :vehicle-pose="null"
          :selected-slot-id="null"
          review-status="SAMPLE_PREVIEW"
          initial-mode="3D"
          :strict-webgl2="true"
          @mode-change="($event === '2D') && (sceneViewportMode = '2D')"
          @fallback="onViewport3dFallback"
          @render-stats="onViewport3dRenderStats"
        />
        <SceneMapCanvas
          v-else-if="mapKind === 'scene' && sceneView"
          :view="sceneView"
          :pose-state="consoleScene.poseState.value"
          :track="consoleScene.track.value.points"
          :alarms="activeAlarms"
          :selected-point-id="selectedScenePointId"
          :selected-slot-id="selectedSceneSlotId"
          :show-route="sceneLayers.route"
          :show-points="sceneLayers.points"
          :show-slots="sceneLayers.slots"
          :show-slot-labels="sceneLayers.slotLabels"
          :show-site-visual="sceneLayers.siteVisual"
          :show-vehicle-footprint="sceneLayers.vehicleFootprint"
          :pcd-overlay-lod="pcdSampleLod"
          :show-pcd-overlay="show2dPcdOverlay"
          @point-click="
            (pt) => {
              trackUiClick('SELECT_POINT', { target: pt.code || pt.point_id, robotId: robot?.vehicle_id })
              selectScenePoint(pt.point_id)
            }
          "
          @slot-click="
            (sl) => {
              trackUiClick('SELECT_PARKING_SLOT', { target: sl.code || sl.slot_id, robotId: robot?.vehicle_id })
              selectSceneSlot(sl.slot_id)
            }
          "
        />
        <div
          v-else-if="mapKind === 'none' || mapKind === 'loading'"
          class="map-canvas operations-map"
          data-testid="scene-map-empty"
        >
          <div class="map-empty">
            <template v-if="mapKind === 'loading'"><strong>正在读取车辆地图…</strong></template>
            <template v-else-if="consoleScene.error.value"
              ><strong>地图服务暂不可用</strong><span>不回退到示例停车场</span></template
            >
            <template v-else-if="consoleScene.view.value?.scene_status === 'SCENE_V2_NOT_CONFIGURED'">
              <strong data-testid="scene-v2-not-configured">{{ robot?.vehicle_id }} 未配置业务场景</strong>
              <span
                >该车只使用 V2.1 场景（地图场景 → 发布 → 绑定/加载）；不显示旧停车场，不提供旧任务入口</span
              >
            </template>
            <template v-else-if="consoleScene.view.value?.scene_status === 'SCENE_V2_MAP_MISMATCH'">
              <strong data-testid="scene-v2-map-mismatch">{{ robot?.vehicle_id }} 地图错配</strong>
              <span
                >车辆上报导航地图 {{ consoleScene.view.value?.map_identity.vehicle.map_code || '未知' }}，
                未绑定对应 V2.1 场景；不回退旧停车场，不推断位置</span
              >
            </template>
            <template v-else>
              <strong>{{ robot?.vehicle_id }} 暂无匹配地图</strong>
              <span>未绑定场景且车辆不在站点运营地图上；不显示示例停车场，不推断车辆位置</span>
            </template>
          </div>
        </div>
        <MapCanvas
          v-else
          :map-version="monitor.snapshot.map_version"
          :slots="monitor.snapshot.parking_slots"
          :inspection-points="monitor.snapshot.inspection_points"
          :extinguish-points="monitor.snapshot.extinguish_points"
          :trajectory="trajectory"
          :robot="robot"
          :alarms="activeAlarms"
          :coverage="coverage"
          :selected-slot-id="selectedSlotId || undefined"
          :target-slot-id="targetSlotId"
          :show-semantic-points="layers.semantic"
          :show-route="mapMode === 'live' && layers.route"
          :show-coverage="mapMode === 'live' && layers.coverage"
          @slot-click="selectedSlotId = $event.id"
        />
        <!-- G2-F/G2-E/G2-D：传感器状态 + 任务时间线 + 视频浮窗入口（默认折叠，不挤占 R1C 视频列） -->
        <div class="console-telemetry-strip" data-testid="console-telemetry-strip">
          <VehicleTelemetryPanel v-if="robot" :robot="robot" :pose-state="consoleScene.poseState.value" />
          <TaskTimelinePanel :tasks="monitor.activeRobotTasks" />
          <button
            v-if="monitor.activeRobotStreams.length"
            type="button"
            class="video-float-open"
            data-testid="video-float-open"
            @click="videoFloatOpen = !videoFloatOpen"
          >
            {{ videoFloatOpen ? '收起视频浮窗' : '打开视频浮窗' }}
          </button>
        </div>
        <SceneSlotBar
          v-if="mapKind === 'scene' && selectedSceneSlot && !selectedScenePoint"
          :parking-slot="selectedSceneSlot"
          :points="selectedSceneSlotPoints"
          :busy="Boolean(busyCommand)"
          :can-edit="auth.can('map.edit')"
          @cancel="selectedSceneSlotId = null"
          @pick="selectScenePoint($event)"
          @edit="openSceneEditorForSlot(selectedSceneSlot.slot_id)"
        />
        <ScenePointBar
          v-if="mapKind === 'scene' && selectedScenePoint"
          :point="selectedScenePoint"
          :can-navigate="scenePointAllowed"
          :disabled-reason="scenePointReason"
          :busy="Boolean(busyCommand)"
          :operation="selectedScenePoint.kind === 'FIRE_OPERATION' ? opAdvisory : null"
          @cancel="selectedScenePointId = null"
          @navigate="navigate"
        />
        <SceneMissionStrip
          v-if="mapKind === 'scene' && sceneTask"
          :task="sceneTask"
          :busy="Boolean(busyCommand)"
          :can-cancel="canCancelScene"
          :can-dispose="canDisposeScene"
          :link-lost="robot?.online_state !== 'ONLINE'"
          @cancel="cancelSceneTask"
          @dispose="disposeSceneTask"
        />
        <VoiceStatusChip
          v-if="mapKind === 'scene'"
          :code="announcer.decision.value?.code ?? null"
          :phase="sceneTask?.phase ?? null"
          @audition="announcer.audition"
        />
        <ScenePatrolDialog
          v-if="patrolDialogOpen && sceneView?.scene && robot"
          :scene="sceneView.scene"
          :vehicle-id="robot.vehicle_id"
          :admission="admission"
          :busy="Boolean(busyCommand)"
          @close="patrolDialogOpen = false"
          @confirm="onPatrolConfirm"
        />
        <MapSelectionBar
          v-if="mapKind === 'legacy' && selectedSlot"
          :parking-slot="selectedSlot"
          :preset="selectedPreset"
          :robot="robot"
          :coverage="coverage"
          :disabled-reason="navigationReason"
          @cancel="selectedSlotId = null"
          @navigate="navigate"
          @alarm="createManualAlarm"
        />
      </section>
      <div class="console-side">
        <!-- WEB-R1C：右侧仅保留双视频（上 前方监控相机 / 下 红外热成像），纵向、原始比例；
             R1-VIDEO-01：浮窗打开时相同 stream 由浮窗独占，docked 不挂载第二播放器 -->
        <VideoSurveillancePanel
          :streams="monitor.activeRobotStreams"
          :floating-types="floatingStreamTypes"
          :cloud-paused="!cloudLinkEnabled"
        />
      </div>
    </section>
    <VideoFloatingPanel
      v-if="videoFloatOpen && robot && cloudLinkEnabled"
      :key="robot.vehicle_id"
      :streams="monitor.activeRobotStreams"
      :vehicle-id="robot.vehicle_id"
      @close="videoFloatOpen = false"
    />
    <!-- WEB-R1C：车辆控制面板位于左侧系统设置下方（应用 Shell 插槽，仅综合控制台存在）。
         与 #workspace-alert 相同，用 Teleport defer 等 Shell 插入 document 后再解析 target。 -->
    <Teleport defer to="#sidebar-console-slot">
      <aside class="console-control-panel" aria-label="车辆控制面板" data-testid="console-control-panel">
        <nav class="console-panel-tabs" aria-label="车辆控制页签">
          <button
            v-for="tab in CONTROL_TABS"
            :key="tab.id"
            type="button"
            :aria-selected="controlTab === tab.id"
            :data-tab="tab.id"
            @click="controlTab = tab.id"
          >
            {{ tab.label }}
          </button>
        </nav>
        <div class="console-panel-scroll">
          <section v-show="controlTab === 'device'" class="console-panel-section">
            <DeviceControlPanel
              v-model:selected-slot-id="selectedSlotId"
              :protocol-bound="agentBound"
              :commands="agent"
              :slots="monitor.snapshot.parking_slots"
              :action-state="ops.state"
            />
            <!-- WEB-HMI-UI-01：车端诊断放入独立折叠详情区，不把主要控制按钮挤出首屏 -->
            <section
              v-if="agentBound"
              class="device-block device-diagnostics-block"
              data-testid="device-diagnostics-section"
            >
              <div class="device-block-head">
                <h3>车端诊断</h3>
                <button
                  type="button"
                  class="device-detail-toggle"
                  data-testid="device-diagnostics-toggle"
                  :aria-expanded="diagnosticsOpen"
                  aria-controls="device-diagnostics-detail"
                  @click="diagnosticsOpen = !diagnosticsOpen"
                >
                  详情
                </button>
              </div>
              <div
                id="device-diagnostics-detail"
                data-testid="device-diagnostics-detail"
                v-show="diagnosticsOpen"
                class="device-detail"
              >
                <VehicleDiagnosticsPanel />
              </div>
            </section>
          </section>
          <section v-show="controlTab === 'monitor'" class="console-panel-section hmi-monitor-details">
            <template v-if="primaryAlarm">
              <PrimaryAlarmPanel
                :alarm="primaryAlarm"
                :timeline="timeline"
                :disabled-reason="extinguishReason"
                :busy-mode="busyMode"
                :location-label="primaryAlarmLocation"
                :permissions="{
                  ack: auth.can('alarm.ack'),
                  confirm: auth.can('alarm.confirm'),
                  resolve: auth.can('alarm.resolve'),
                }"
                @transition="transition"
                @execute="dispatch"
              />
              <section class="panel secondary-alarms" :class="{ open: otherEventsOpen }">
                <header>
                  <button
                    class="other-events-toggle"
                    type="button"
                    @click="otherEventsOpen = !otherEventsOpen"
                  >
                    <strong>其他事件 ({{ Math.max(0, activeAlarms.length - 1) }})</strong>
                    <span v-if="!otherEventsOpen && activeAlarms.length > 1" class="other-events-summary">
                      {{ activeAlarms[1]?.event_code }} · {{ alarmTypeLabel(activeAlarms[1]?.fire_type) }}
                    </span>
                    <ChevronDownIcon class="other-events-chevron" :class="{ open: otherEventsOpen }" />
                  </button>
                </header>
                <div v-if="otherEventsOpen" class="other-events-list">
                  <button
                    v-for="alarm in activeAlarms.filter((item) => item.id !== primaryAlarmId)"
                    :key="alarm.id"
                    :class="{ active: primaryAlarmId === alarm.id }"
                    @click="primaryAlarmId = alarm.id"
                  >
                    <i :data-level="alarm.severity"></i
                    ><span
                      >{{ alarm.event_code
                      }}<small
                        >{{ alarmTypeLabel(alarm.fire_type) }} · {{ alarmStateLabel(alarm.state) }}</small
                      ></span
                    ><time>{{
                      new Date(alarm.last_seen_at).toLocaleTimeString('zh-CN', { hour12: false })
                    }}</time>
                  </button>
                  <div v-if="activeAlarms.length <= 1" class="quiet-state">暂无其他活动事件</div>
                </div>
              </section>
            </template>
            <template v-else>
              <DeviceSnapshot :robot="robot" :task="activeTask" :stream="roofStream" :freshness="freshness" />
              <section class="panel yd-patrol-card" :class="patrolCardClass">
                <img class="patrol-art" :src="patrolArt" alt="" aria-hidden="true" />
                <div class="patrol-state">
                  <span class="ptitle">巡检状态</span>
                  <strong>{{ patrolStatus }}</strong>
                  <span>{{
                    vehicleState === 'PAUSED_SAFE'
                      ? resumeNextSlot
                        ? `已停止，可从 ${resumeNextSlot} 继续`
                        : '已停止'
                      : activeTask
                        ? `任务进行中 · ${patrolCode}`
                        : '等待下发任务'
                  }}</span>
                </div>
                <div class="yd-patrol-meta">
                  <div><span>巡检路线</span><b>{{ adminPatrolRouteLabel }}</b></div>
                  <div v-if="adminPatrolWaypointProgress">
                    <span>航点进度</span><b>{{ adminPatrolWaypointProgress }}</b>
                  </div>
                  <div v-if="liveCheckpoint">
                    <span>当前巡检</span><b>{{ liveCheckpoint.current_slot_code || '--' }}</b>
                  </div>
                  <div v-if="liveCheckpoint">
                    <span>下一巡检</span><b>{{ liveCheckpoint.next_slot_code || '--' }}</b>
                  </div>
                  <div v-if="liveCheckpoint">
                    <span>已巡检</span><b>{{ liveCheckpoint.index }} / {{ liveCheckpoint.total }}</b>
                  </div>
                  <div v-else>
                    <span>任务进度</span><b>{{ patrolProgress }}%</b>
                  </div>
                </div>
                <ProgressRingGate4 :value="patrolProgress" label="任务进度" />
              </section>
            </template>
          </section>
          <section v-show="controlTab === 'manual'" class="console-panel-section hmi-manual-controls">
            <p class="hmi-hint">
              人工控制须服务端判定就绪且持有独占控制权；不满足时按钮不可用，不会申请租约或发送控制帧。
            </p>
            <ManualControl
              :robot="robot"
              :show-safety="false"
              :server-allowed="manualReady"
              @notice="(message: string) => toast(message)"
            />
          </section>
        </div>
      </aside>
    </Teleport>
    <footer class="console-action-bar" aria-label="固定任务操作栏" data-testid="console-action-bar">
      <OperationsCommandDock
        :busy="busyCommand"
        :vehicle-state="vehicleState"
        :reason="dockReason"
        :estop-active="Boolean(robot?.estop_active)"
        :at-waiting-area="mapKind === 'scene' ? false : atWaitingArea"
        :home-target="mapKind === 'scene' ? 'HOME' : ''"
        :resume-options="resumeOptions"
        :patrol-ready="patrolReady"
        :return-ready="returnReady"
        :stop-ready="stopReady"
        :estop-ready="estopReady"
        :reset-estop-ready="resetEstopReady"
        :pause-ready="pauseReady"
        :pause-reason="pauseState.labels.join('、')"
        :resume-ready="resumeReady"
        :navigate-ready="navigateReady"
        :navigate-target="navigateTarget"
        :navigate-reason="navigationReason"
        :hint="taskHint"
        @patrol="patrol"
        @pause="pause"
        @resume="patrol"
        @navigate="navigate"
        @stop="stop"
        @home="home"
        @estop="estop"
        @reset-estop="resetEstop"
      >
        <template v-if="agentBound" #task>
          <VehicleAgentControls
            v-model:selected-slot-id="selectedSlotId"
            variant="bar"
            :commands="agent"
            :actions="['patrol', 'stop_patrol', 'resume_patrol', 'navigate', 'stop_navigate', 'homing']"
            :slots="monitor.snapshot.parking_slots"
          />
        </template>
        <template #safety-extra>
          <div class="console-protective" data-testid="protective-stop">
            <button
              type="button"
              class="protective-stop"
              :disabled="!protectiveStop.allowed"
              :aria-describedby="'protective-reason'"
            >
              保护停车
            </button>
            <small id="protective-reason">{{ protectiveStop.reason }}</small>
          </div>
        </template>
      </OperationsCommandDock>
    </footer>
    <section
      v-if="stopOperation"
      class="stop-operation-state"
      :class="{
        'stop-success': stopOperation.state === 'VEHICLE_STATIONARY_CONFIRMED',
        'stop-warning': stopOperation.state === 'PARTIAL_UNCONFIRMED',
        'stop-danger': ['UNCONFIRMED', 'FAILED'].includes(stopOperation.state),
      }"
      aria-live="polite"
    >
      <template v-if="stopOperation.state === 'VEHICLE_STATIONARY_CONFIRMED'">
        <strong>车辆已停止</strong>
        <span>任务已取消，车辆静止已确认</span>
      </template>
      <template v-else-if="stopOperation.state === 'PARTIAL_UNCONFIRMED'">
        <strong>车辆已静止，但部分回执未确认</strong>
        <span>连续静止帧 {{ stopOperation.stationary_frames }}/5</span>
      </template>
      <template v-else-if="['UNCONFIRMED', 'FAILED'].includes(stopOperation.state)">
        <strong>无法确认车辆已经停止</strong>
        <span>禁止继续巡检与返航</span>
      </template>
      <template v-else>
        <strong>正在停止车辆任务</strong>
        <span>连续静止帧 {{ stopOperation.stationary_frames }}/5</span>
      </template>
    </section>
  </main>
</template>

<style scoped>
.scene-fallback-banner {
  position: absolute;
  top: 58px;
  left: 16px;
  right: 16px;
  z-index: 25;
  margin: 0;
  padding: 6px 12px;
  border-radius: 6px;
  background: rgba(120, 53, 15, 0.94);
  border: 1px solid #f59e0b;
  color: #fef3c7;
  font-size: 12px;
  font-weight: 600;
  pointer-events: none;
}
.scene-slot-toolbar {
  display: inline-flex !important;
  flex-direction: row;
  align-items: center;
  gap: 8px;
  flex-wrap: nowrap;
}
.scene-slot-toolbar .hmi-map-tabs {
  display: inline-flex !important;
  flex-direction: row;
  align-items: center;
  gap: 4px;
}
.dev-pcd-toolbar {
  display: inline-flex !important;
  flex-direction: row;
  align-items: center;
  gap: 6px;
}
.dev-pcd-picker {
  position: relative;
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px dashed #38bdf8;
  border-radius: 4px;
  font-size: 12px;
  color: #38bdf8;
  cursor: pointer;
}
.dev-pcd-file-input {
  position: absolute;
  inset: 0;
  opacity: 0;
  width: 100%;
  height: 100%;
  cursor: pointer;
}
.dev-pcd-select {
  background: #1e293b;
  color: #e2e8f0;
  border: 1px solid #334155;
  border-radius: 4px;
  padding: 2px 6px;
  font-size: 12px;
}
.admin-command-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 12px;
  background: #ffffff;
  border: 1px solid #dbe4f0;
  border-radius: 8px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}
.admin-strip-left,
.admin-strip-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.admin-strip-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
}
.admin-strip-badge i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #10b981;
  display: inline-block;
}
.admin-strip-badge.off {
  background: #fef2f2;
  border-color: #fecaca;
  color: #b91c1c;
}
.admin-strip-badge.off i {
  background: #ef4444;
}
.admin-strip-meta {
  font-size: 12px;
  color: #475569;
  padding: 2px 8px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}
.admin-strip-meta b {
  color: #0f172a;
}
.admin-strip-meta b.warn {
  color: #b45309;
}
.admin-quick-link {
  height: 28px;
  padding: 0 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 12px;
  font-weight: 600;
  text-decoration: none;
  display: inline-flex;
  align-items: center;
  transition: all 0.14s ease;
}
.admin-quick-link:hover {
  border-color: #146cff;
  background: #eff6ff;
  color: #146cff;
}
.admin-veh-btn {
  height: 28px;
  padding: 0 10px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.14s ease;
}
.admin-veh-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.admin-veh-btn.is-start {
  border: 1px solid #059669;
  background: #ecfdf5;
  color: #047857;
}
.admin-veh-btn.is-start:hover:not(:disabled) {
  background: #059669;
  color: #ffffff;
}
.admin-veh-btn.is-shutdown {
  border: 1px solid #d97706;
  background: #fffbeb;
  color: #b45309;
}
.admin-veh-btn.is-shutdown:hover:not(:disabled) {
  background: #d97706;
  color: #ffffff;
}
.admin-veh-btn.is-stop-task {
  border: 1px solid #dc2626;
  background: #fff1f2;
  color: #be123c;
}
.admin-veh-btn.is-stop-task:hover:not(:disabled) {
  background: #e11d48;
  color: #ffffff;
}
.admin-mode-seg {
  display: inline-flex;
  align-items: center;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  overflow: hidden;
  background: #f8fafc;
}
.admin-mode-seg button {
  height: 26px;
  padding: 0 8px;
  border: none;
  background: transparent;
  color: #475569;
  font-size: 11.5px;
  font-weight: 700;
  cursor: pointer;
}
.admin-mode-seg button.active {
  background: #1d4ed8;
  color: #ffffff;
}
.admin-mode-seg button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.admin-cloud-toggle-btn {
  height: 30px;
  padding: 0 14px;
  border-radius: 7px;
  border: 1px solid #dc2626;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12.5px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.15s ease;
}
.admin-cloud-toggle-btn:hover:not(:disabled) {
  background: #dc2626;
  color: #ffffff;
}
.admin-cloud-toggle-btn.is-off {
  border-color: #059669;
  background: linear-gradient(135deg, #10b981, #059669);
  color: #ffffff;
  box-shadow: 0 2px 8px rgba(5, 150, 105, 0.25);
}
.admin-cloud-toggle-btn.is-off:hover:not(:disabled) {
  background: linear-gradient(135deg, #059669, #047857);
}
.admin-cloud-toggle-btn:disabled {
  opacity: 0.65;
  cursor: wait;
}
</style>
