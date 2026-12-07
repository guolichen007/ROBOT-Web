import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useConsoleScene } from '@/composables/useConsoleScene'
import type { ConsoleView } from '@/lib/scene-api'

const { loadMock } = vi.hoisted(() => ({ loadMock: vi.fn() }))
vi.mock('@/lib/scene-api', async (importOriginal) => {
  const original = await importOriginal<typeof import('@/lib/scene-api')>()
  return { ...original, loadConsoleView: loadMock }
})

let NOW = 1_000_000

function view(vehicleId: string, pose: Partial<ConsoleView['pose']> = {}): ConsoleView {
  return {
    vehicle_id: vehicleId,
    environment: 'SIM',
    server_now: new Date(NOW).toISOString(),
    business_mode: 'SCENE_V2',
    scene_status: 'SCENE',
    mode: 'NONE',
    draft_preview: false,
    binding: null,
    scene: null,
    map_identity: {
      vehicle: { map_code: 'corp', map_version: 'v1', map_checksum: 'ck-1' },
      scene: null,
      state: 'MATCH',
      reason: null,
    },
    pose: {
      state: 'LIVE',
      reasons: [],
      x: 1,
      y: 2,
      theta: 0.1,
      frame_id: 'map',
      observed_at: new Date(NOW).toISOString(),
      received_at: new Date(NOW).toISOString(),
      age_s: 0.1,
      observed_age_s: 0.1,
      boot_id: 'boot-a',
      source: 'CANONICAL_MQTT:amcl_pose',
      provider: 'amcl_pose',
      localization_status: 'OK',
      ...pose,
    },
    legacy_map_allowed: false,
    mission_admission: null,
    authority: { is_load: false, admits_tasks: false, authorises_motion: false },
  }
}

function harness() {
  const vehicle = ref<string | undefined>('R002')
  const tick = ref<{ vehicle_id: string; at: number } | null>(null)
  let api!: ReturnType<typeof useConsoleScene>
  const Comp = defineComponent({
    setup() {
      api = useConsoleScene(vehicle, 60_000, () => NOW, 3000, undefined, tick)
      return {}
    },
    template: '<div />',
  })
  const wrapper = mount(Comp)
  return {
    wrapper,
    vehicle,
    tick,
    get api() {
      return api
    },
  }
}

describe('useConsoleScene（G2-C：WS 增量 + 切车清理 + 轨迹边界）', () => {
  beforeEach(() => {
    loadMock.mockReset()
    loadMock.mockResolvedValue(view('R002'))
  })

  it('初始加载 + LIVE 入轨；boot 变化重置轨迹', async () => {
    const h = harness()
    await flushPromises()
    expect(loadMock).toHaveBeenCalledTimes(1)
    expect(h.api.view.value?.pose.state).toBe('LIVE')
    expect(h.api.track.value.points).toHaveLength(1)
    loadMock.mockResolvedValue(view('R002', { boot_id: 'boot-b', x: 5 }))
    h.api.refresh()
    await flushPromises()
    expect(h.api.track.value.points).toHaveLength(1)
    expect(h.api.track.value.points[0].x).toBe(5)
    expect(h.api.track.value.boot_id).toBe('boot-b')
  })

  it('WS vehicle.location 事件（本车）触发增量刷新；≤500ms 节流', async () => {
    const h = harness()
    await flushPromises()
    expect(loadMock).toHaveBeenCalledTimes(1)
    h.tick.value = { vehicle_id: 'R002', at: NOW }
    await flushPromises()
    expect(loadMock).toHaveBeenCalledTimes(2)
    // 500ms 内重复 tick 不再刷新
    h.tick.value = { vehicle_id: 'R002', at: NOW + 100 }
    await flushPromises()
    expect(loadMock).toHaveBeenCalledTimes(2)
    NOW += 1000
    h.tick.value = { vehicle_id: 'R002', at: NOW }
    await flushPromises()
    expect(loadMock).toHaveBeenCalledTimes(3)
  })

  it('WS 事件属于其它车辆 → 不刷新本车控制台', async () => {
    const h = harness()
    await flushPromises()
    expect(loadMock).toHaveBeenCalledTimes(1)
    h.tick.value = { vehicle_id: 'R001', at: NOW }
    await flushPromises()
    expect(loadMock).toHaveBeenCalledTimes(1)
  })

  it('切车：旧视图先清空、轨迹重置，新车辆答案到达前不显示旧数据', async () => {
    const h = harness()
    await flushPromises()
    expect(h.api.view.value?.vehicle_id).toBe('R002')
    expect(h.api.track.value.points).toHaveLength(1)
    // 新车辆答案用受控 deferred：切车后、答案未到前，视图必须为空（不残留旧车数据）
    let resolveNext!: (v: ConsoleView) => void
    loadMock.mockImplementation(() => new Promise<ConsoleView>((resolve) => (resolveNext = resolve)))
    h.vehicle.value = 'R001'
    await flushPromises()
    expect(h.api.view.value).toBe(null)
    expect(h.api.track.value.points).toHaveLength(0)
    resolveNext(view('R001'))
    await flushPromises()
    expect(h.api.view.value?.vehicle_id).toBe('R001')
    expect(h.api.track.value.points).toHaveLength(1)
    expect(h.api.track.value.points[0].x).toBe(1) // 只有新车辆样本（默认 x=1）
  })

  it('非 LIVE（UNVERIFIED/STALE）响应不入轨', async () => {
    loadMock.mockResolvedValue(view('R002', { state: 'UNVERIFIED' }))
    const h = harness()
    await flushPromises()
    expect(h.api.track.value.points).toHaveLength(0)
    h.wrapper.unmount()
  })

  it('HIDDEN（地图错配）或地图身份变化 → 清空旧轨迹', async () => {
    const h = harness()
    await flushPromises()
    expect(h.api.track.value.points).toHaveLength(1) // LIVE 入轨
    // 地图错配：vehicle 上报 map_code 变化 → 清轨且不绘制
    loadMock.mockResolvedValue({
      ...view('R002', { state: 'HIDDEN', reasons: ['MAP_MISMATCH'] }),
      map_identity: {
        vehicle: { map_code: 'other-map', map_version: 'v1', map_checksum: 'ck-9' },
        scene: null,
        state: 'MISMATCH',
        reason: 'MAP_CODE_MISMATCH',
      },
    })
    h.api.refresh()
    await flushPromises()
    expect(h.api.track.value.points).toHaveLength(0)
    h.wrapper.unmount()
  })
})
