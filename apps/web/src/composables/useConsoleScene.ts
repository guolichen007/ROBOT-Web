import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import { decisionWindowFailure } from '@/lib/readiness-validity'
import { emptyPoseTrack, pushPoseTrack, type PoseTrackState } from '@/lib/pose-track'
import { loadConsoleView, type ConsoleView, type PoseState, type SceneAction } from '@/lib/scene-api'

/** Why the console currently holds no usable scene mission admission (null = usable). */
export type SceneAdmissionFailure =
  | 'SCENE_ADMISSION_UNKNOWN'
  | 'SCENE_ADMISSION_UNAVAILABLE'
  | 'SCENE_ADMISSION_EXPIRED'
  | 'SCENE_ADMISSION_CLOCK_INVALID'
  | 'SCENE_ADMISSION_VEHICLE_MISMATCH'
  | 'SCENE_ADMISSION_BOOT_MISMATCH'

/**
 * WEB-R2: the console map's server view for ONE vehicle (scene binding, map identity, pose).
 *
 * - Every request carries a generation; a late answer for another vehicle (A→B→A) or an older
 *   overlapping poll is discarded, so a previous vehicle's map or pose is never drawn.
 * - The server decides LIVE/STALE/...; locally a LIVE pose additionally decays to STALE when no
 *   fresh answer arrived within `maxAgeMs` (failed polls never keep a pose "live").
 * - On a vehicle switch the view is cleared first: nothing (and never the demo map) is shown
 *   until this vehicle's own answer arrives.
 *
 * WEB-R4 P1-05: the scene mission admission inside the view follows the SAME validity rule as
 * OperationReadiness (lib/readiness-validity): its own evaluated_at/valid_until window measured
 * from the request time, the selected vehicle and its current boot, and a fresh generation on any
 * scope change (vehicle, boot, user, permissions). A failed poll voids it immediately.
 */
export function useConsoleScene(
  vehicleId: Ref<string | undefined>,
  intervalMs = 1000,
  clock: () => number = Date.now,
  maxAgeMs = 3000,
  scope?: Ref<{ bootId?: string | null; scopeKey?: string }>,
  wsPoseTick?: Ref<{ vehicle_id: string; at: number } | null>,
) {
  const view = ref<ConsoleView | null>(null)
  const error = ref('')
  const fetchedAt = ref(0)
  const now = ref(clock())
  /** G2-C 有界轨迹：仅 LIVE 入轨；boot/map/frame/车辆 任一变化即重置（pose-track.ts） */
  const track = ref<PoseTrackState>(emptyPoseTrack())
  let generation = 0
  let seq = 0
  let applied = 0
  let lastWsRefreshAt = 0

  async function refresh(): Promise<void> {
    now.value = clock()
    const vid = vehicleId.value
    if (!vid) return
    const mine = generation
    const mySeq = ++seq
    const sentAt = clock()
    try {
      const data = await loadConsoleView(vid)
      if (mine !== generation || vehicleId.value !== vid || data?.vehicle_id !== vid) return
      if (mySeq < applied) return
      applied = mySeq
      view.value = data
      // age is measured from the REQUEST time: a slow answer is never treated as fresher
      fetchedAt.value = sentAt
      error.value = ''
      // 轨迹入轨：仅服务器 LIVE 且本地 watchdog 未降级时追加
      const pose = data?.pose
      const mapId = data?.map_identity?.vehicle
      // G2-C：HIDDEN（地图错配/帧错误）或地图身份变化 → 清空旧轨迹（不跨身份残留）
      const trackMapKey = `${mapId?.map_code ?? ''}|${mapId?.map_checksum ?? ''}`
      const currentMapKey = `${track.value.map_code ?? ''}|${track.value.map_checksum ?? ''}`
      if (pose?.state === 'HIDDEN' || (track.value.points.length > 0 && trackMapKey !== currentMapKey)) {
        track.value = emptyPoseTrack()
      }
      if (pose && pose.x != null && pose.y != null && pose.state === 'LIVE') {
        track.value = pushPoseTrack(track.value, {
          x: pose.x,
          y: pose.y,
          received_at: pose.received_at ?? '',
          boot_id: pose.boot_id ?? null,
          map_code: mapId?.map_code ?? null,
          map_checksum: mapId?.map_checksum ?? null,
          frame_id: pose.frame_id ?? null,
          state: pose.state,
        })
      }
    } catch {
      if (mine !== generation || mySeq < applied) return
      applied = mySeq
      error.value = 'CONSOLE_VIEW_UNAVAILABLE'
    }
  }

  watch(
    vehicleId,
    () => {
      generation += 1
      view.value = null
      error.value = ''
      fetchedAt.value = 0
      track.value = emptyPoseTrack() // 切车清空旧轨迹（不跨车绘制）
      void refresh()
    },
    { immediate: true },
  )
  // G2-C WS 增量：vehicle.location 事件到达即触发本车控制台视图刷新（≤2 Hz 节流）
  if (wsPoseTick) {
    watch(wsPoseTick, (tick) => {
      if (!tick || tick.vehicle_id !== vehicleId.value) return
      const at = clock()
      if (at - lastWsRefreshAt < 500) return
      lastWsRefreshAt = at
      void refresh()
    })
  }
  // R002 B5 (AUTH-32 / WEB-06 / WEB-07): boot / session / user / permission change MUST clear
  // the cached view & spatial track immediately so revoked/old maps NEVER remain visible as STALE.
  watch(
    () => scope?.value.scopeKey ?? '',
    (key, before) => {
      if (key === before) return
      generation += 1
      view.value = null
      error.value = ''
      fetchedAt.value = 0
      track.value = emptyPoseTrack()
      void refresh()
    },
  )
  const timer = window.setInterval(() => void refresh(), intervalMs)
  const ticker = window.setInterval(() => (now.value = clock()), 250)
  onUnmounted(() => {
    generation += 1
    window.clearInterval(timer)
    window.clearInterval(ticker)
  })

  const poseState = computed<PoseState>(() => {
    const state = view.value?.pose.state ?? 'UNKNOWN'
    if (state === 'LIVE' && (error.value || now.value - fetchedAt.value > maxAgeMs)) return 'STALE'
    return state
  })

  const admissionFailure = computed<SceneAdmissionFailure | null>(() => {
    if (error.value) return 'SCENE_ADMISSION_UNAVAILABLE'
    const adm = view.value?.mission_admission
    if (!adm || !fetchedAt.value) return 'SCENE_ADMISSION_UNKNOWN'
    if (view.value?.vehicle_id !== vehicleId.value) return 'SCENE_ADMISSION_VEHICLE_MISMATCH'
    if (adm.vehicle_id && adm.vehicle_id !== vehicleId.value) return 'SCENE_ADMISSION_VEHICLE_MISMATCH'
    const boot = scope?.value.bootId
    if (boot !== undefined && (adm.boot_id ?? null) !== (boot ?? null)) return 'SCENE_ADMISSION_BOOT_MISMATCH'
    const window = decisionWindowFailure({
      evaluatedAt: adm.evaluated_at,
      validUntil: adm.valid_until,
      requestedAt: fetchedAt.value,
      now: now.value,
    })
    if (window === 'CLOCK_INVALID') return 'SCENE_ADMISSION_CLOCK_INVALID'
    if (window === 'EXPIRED') return 'SCENE_ADMISSION_EXPIRED'
    return null
  })

  function sceneAllowed(action: SceneAction): boolean {
    return admissionFailure.value === null && view.value?.mission_admission?.actions[action]?.allowed === true
  }
  /** evaluate on the CURRENT clock — use at the moment of a click */
  function sceneAllowedNow(action: SceneAction): boolean {
    now.value = clock()
    return sceneAllowed(action)
  }
  function sceneReasons(action: SceneAction): string[] {
    if (admissionFailure.value) return [admissionFailure.value]
    const entry = view.value?.mission_admission?.actions[action]
    if (!entry) return ['SCENE_ADMISSION_UNKNOWN']
    return entry.allowed ? [] : entry.reasons
  }
  return {
    view,
    error,
    poseState,
    track,
    refresh,
    fetchedAt,
    admissionFailure,
    sceneAllowed,
    sceneAllowedNow,
    sceneReasons,
  }
}
