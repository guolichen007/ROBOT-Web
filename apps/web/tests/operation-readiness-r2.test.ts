import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h, nextTick, ref, type Ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useOperationReadiness } from '@/composables/useOperationReadiness'
import { useAuthStore } from '@/stores/auth'
import type { OperationReadiness, RobotState } from '@/types'
import { serverReadiness } from './fixtures/readiness'

// WEB-R2 R2-3 #4: clock / validity-window boundaries of the console authority. Each case is a
// way a stale or abnormal answer could still have admitted an action in R1C.
const { getMock, authState } = vi.hoisted(() => ({
  getMock: vi.fn(),
  authState: { user: { id: 'u1', permissions: ['robot.read', 'patrol.create'] as string[] } },
}))
vi.mock('@/lib/api', () => ({ api: { get: getMock }, errorMessage: String }))
vi.mock('@/stores/auth', async () => {
  const { reactive } = await import('vue')
  const state = reactive(authState)
  return { useAuthStore: () => state }
})

const BOOT_A = '11111111-1111-4111-8111-111111111111'
let now = 0
const clock = () => now
function harness(robot: Ref<RobotState | undefined>) {
  let api!: ReturnType<typeof useOperationReadiness>
  mount(
    defineComponent({
      setup() {
        api = useOperationReadiness(robot, 60_000, clock)
        return () => h('div')
      },
    }),
  )
  return () => api
}
const robotA = () =>
  ref({ id: 'R001', vehicle_id: 'R001', boot_id: BOOT_A, online_state: 'ONLINE' } as RobotState)

beforeEach(() => {
  setActivePinia(createPinia())
  now = Date.parse('2026-11-27T08:00:00Z')
  ;(useAuthStore() as unknown as typeof authState).user = {
    id: 'u1',
    permissions: ['robot.read', 'patrol.create'],
  }
  getMock.mockReset()
})
afterEach(() => vi.useRealTimers())

describe('useOperationReadiness — R2 clock and window boundaries', () => {
  it('a reply delivered late is aged from the REQUEST time (R1C aged it from receipt)', async () => {
    let resolve!: (v: { data: OperationReadiness }) => void
    getMock.mockReturnValue(new Promise((r) => (resolve = r)))
    const ops = harness(robotA())
    const sentAt = now
    now += 2500 // the network held the answer for 2.5 s
    resolve({
      data: serverReadiness(
        'R001',
        { patrol_start: true },
        { bootId: BOOT_A, evaluatedAt: sentAt, validMs: 2000 },
      ),
    })
    await flushPromises()
    expect(ops().allowed('patrol_start')).toBe(false)
    expect(ops().failure.value).toBe('READINESS_EXPIRED')
  })

  it('a reply evaluated far in the future (broken clock / replay) is never usable', async () => {
    getMock.mockResolvedValue({
      data: serverReadiness(
        'R001',
        { patrol_start: true },
        { bootId: BOOT_A, evaluatedAt: now + 3_600_000, validMs: 2000 },
      ),
    })
    const ops = harness(robotA())
    await flushPromises()
    expect(ops().allowed('patrol_start')).toBe(false)
    expect(ops().failure.value).toBe('READINESS_CLOCK_INVALID')
  })

  it('small, legitimate skew inside the window is accepted (no false lock-out)', async () => {
    getMock.mockResolvedValue({
      data: serverReadiness(
        'R001',
        { patrol_start: true },
        { bootId: BOOT_A, evaluatedAt: now + 1500, validMs: 2000 },
      ),
    })
    const ops = harness(robotA())
    await flushPromises()
    expect(ops().allowed('patrol_start')).toBe(true)
  })

  it('the window expires between polls without any explicit tick (a stalled poll never extends it)', async () => {
    vi.useFakeTimers()
    getMock.mockResolvedValueOnce({
      data: serverReadiness(
        'R001',
        { patrol_start: true },
        { bootId: BOOT_A, evaluatedAt: now, validMs: 2000 },
      ),
    })
    const ops = harness(robotA())
    await flushPromises()
    expect(ops().allowed('patrol_start')).toBe(true)
    getMock.mockReturnValue(new Promise(() => {})) // next polls hang
    now += 2100
    await vi.advanceTimersByTimeAsync(300) // only the internal ticker runs
    expect(ops().allowed('patrol_start')).toBe(false)
  })

  it('allowedNow re-reads the clock at click time', async () => {
    getMock.mockResolvedValue({
      data: serverReadiness(
        'R001',
        { patrol_start: true },
        { bootId: BOOT_A, evaluatedAt: now, validMs: 2000 },
      ),
    })
    const ops = harness(robotA())
    await flushPromises()
    now += 2500 // no ticker/poll ran yet
    expect(ops().allowedNow('patrol_start')).toBe(false)
  })

  it('permission revoked while a request is in flight: its late answer is discarded', async () => {
    let resolve!: (v: { data: OperationReadiness }) => void
    getMock.mockReturnValueOnce(new Promise((r) => (resolve = r))).mockReturnValue(new Promise(() => {}))
    const ops = harness(robotA())
    ;(useAuthStore() as unknown as typeof authState).user = { id: 'u1', permissions: ['robot.read'] }
    await nextTick()
    resolve({ data: serverReadiness('R001', { patrol_start: true }, { bootId: BOOT_A, evaluatedAt: now }) })
    await flushPromises()
    expect(ops().allowed('patrol_start')).toBe(false)
    expect(ops().authority.value).toBe('UNKNOWN')
  })

  it('an answer for the previous boot after a reboot is refused even if fresh', async () => {
    const robot = robotA()
    getMock.mockResolvedValue({
      data: serverReadiness('R001', { patrol_start: true }, { bootId: BOOT_A, evaluatedAt: now }),
    })
    const ops = harness(robot)
    await flushPromises()
    robot.value = { ...robot.value!, boot_id: '33333333-3333-4333-8333-333333333333' }
    await flushPromises()
    expect(ops().allowed('patrol_start')).toBe(false)
  })
})
