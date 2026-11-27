import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import { loadConsoleView, type ConsoleView, type PoseState } from '@/lib/scene-api'

/**
 * WEB-R2: the console map's server view for ONE vehicle (scene binding, map identity, pose).
 *
 * - Every request carries a generation; a late answer for another vehicle (A→B→A) or an older
 *   overlapping poll is discarded, so a previous vehicle's map or pose is never drawn.
 * - The server decides LIVE/STALE/...; locally a LIVE pose additionally decays to STALE when no
 *   fresh answer arrived within `maxAgeMs` (failed polls never keep a pose "live").
 * - On a vehicle switch the view is cleared first: nothing (and never the demo map) is shown
 *   until this vehicle's own answer arrives.
 */
export function useConsoleScene(
  vehicleId: Ref<string | undefined>,
  intervalMs = 1000,
  clock: () => number = Date.now,
  maxAgeMs = 3000,
) {
  const view = ref<ConsoleView | null>(null)
  const error = ref('')
  const fetchedAt = ref(0)
  const now = ref(clock())
  let generation = 0
  let seq = 0
  let applied = 0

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
      void refresh()
    },
    { immediate: true },
  )
  const timer = window.setInterval(() => void refresh(), intervalMs)
  const ticker = window.setInterval(() => (now.value = clock()), 500)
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
  return { view, error, poseState, refresh, fetchedAt }
}
