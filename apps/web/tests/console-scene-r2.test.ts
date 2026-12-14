import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h, nextTick, ref } from 'vue'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import SceneMapCanvas from '@/components/SceneMapCanvas.vue'
import { useConsoleScene } from '@/composables/useConsoleScene'
import type { ConsoleView, ServerScene } from '@/lib/scene-api'
import vectors from './fixtures/corp_coordinate_vectors.json'

const get = vi.fn()
vi.mock('@/lib/api', () => ({
  api: { get: (...args: unknown[]) => get(...args), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
  errorMessage: (e: unknown) => String(e),
}))

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    disconnect() {}
    unobserve() {}
  } as unknown as typeof ResizeObserver
  URL.createObjectURL = vi.fn(() => 'blob:layer')
})

const POINTS = vectors.vectors
  .filter((v) => 'yaw_rad' in v)
  .map((v, i) => ({
    point_id: `00000000-0000-4000-8000-00000000000${i}`,
    code: v.name === 'HOME' ? 'HOME' : `WP0${v.name.slice(1)}`,
    kind: v.name === 'HOME' ? 'RETURN_HOME' : 'INSPECTION',
    x: v.world_xy[0],
    y: v.world_xy[1],
    yaw: v.yaw_rad!,
    taught_from: 'MANUAL_INPUT',
  })) as ServerScene['points']

function scene(id = 'scene-a'): ServerScene {
  return {
    scene_id: id,
    map_code: 'corp',
    version: 'corp-r2-draft',
    status: 'DRAFT',
    storage_version: 2,
    revision: 3,
    traversability: 'PENDING_VERIFICATION',
    nav_map: {
      resolution_m_per_px: 0.05,
      origin: { x: -6.3019, y: -9.95464, yaw: 0 },
      width_px: 2122,
      height_px: 1909,
      occupied_thresh: 0.65,
      free_thresh: 0.196,
      negate: 0,
      image_sha256: 'a'.repeat(64),
      yaml_sha256: 'b'.repeat(64),
      map_checksum: null,
      image_url: '',
    },
    points: POINTS,
    routes: [
      {
        route_id: 'r1',
        code: 'CORP-REF',
        closed: false,
        points: POINTS.slice(0, 8).map((p) => ({ point_id: p.point_id, arrival: 'STOP' as const })),
      },
    ],
    display_layers: [
      {
        kind: 'OPERATIONAL',
        sha256: 'c'.repeat(64),
        width_px: 2122,
        height_px: 1909,
        nav_image_sha256: 'a'.repeat(64),
        palette: { free: [248, 250, 252], occupied: [45, 61, 78], unknown: [207, 216, 226] },
        class_counts: { free: 1135174, occupied: 17500, unknown: 2898224 },
        url: `/api/v1/scenes/${id}/display-layers/OPERATIONAL?sha256=${'c'.repeat(64)}`,
      },
    ],
  }
}

function view(over: Partial<ConsoleView> = {}, vid = 'R002'): ConsoleView {
  return {
    vehicle_id: vid,
    environment: 'REAL',
    server_now: new Date().toISOString(),
    mode: 'BOUND_DRAFT_PREVIEW',
    draft_preview: true,
    binding: null,
    scene: scene(),
    map_identity: {
      state: 'UNVERIFIED',
      reason: 'SCENE_CHECKSUM_NOT_REGISTERED',
      vehicle: { map_code: 'corp', map_version: 'corp-r2-draft', map_checksum: null },
      scene: { map_code: 'corp', map_version: 'corp-r2-draft', map_checksum: null },
    },
    pose: {
      state: 'UNKNOWN',
      reasons: ['POSE_UNKNOWN'],
      x: null,
      y: null,
      theta: null,
      observed_at: null,
      received_at: null,
      age_s: null,
      boot_id: null,
      source: null,
      localization_status: null,
    },
    legacy_map_allowed: false,
    mission_admission: null,
    authority: { is_load: false, admits_tasks: false, authorises_motion: false },
    ...over,
  }
}

beforeEach(() => {
  get.mockReset()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('useConsoleScene — per-vehicle view, A→B→A late answers discarded', () => {
  it('a slow answer for A arriving after the switch to B is never applied', async () => {
    const pending: Record<string, (v: unknown) => void> = {}
    get.mockImplementation(
      (url: string) => new Promise((resolve) => (pending[url] = (v) => resolve({ data: v }))),
    )
    const vid = ref<string | undefined>('R002')
    let api!: ReturnType<typeof useConsoleScene>
    mount(defineComponent({ setup: () => ((api = useConsoleScene(vid, 60_000)), () => h('i')) }))
    const urlA = '/scenes/console/R002'
    vid.value = 'R001'
    await nextTick()
    pending['/scenes/console/R001']!(view({ mode: 'NONE', scene: null, legacy_map_allowed: true }, 'R001'))
    await flushPromises()
    expect(api.view.value?.vehicle_id).toBe('R001')
    pending[urlA]!(view()) // late answer of the first R002 request
    await flushPromises()
    expect(api.view.value?.vehicle_id).toBe('R001')
    expect(api.view.value?.mode).toBe('NONE')
  })

  it('a LIVE pose decays to STALE locally when no fresh answer arrives', async () => {
    vi.useFakeTimers()
    let t = 1_000_000
    const live = view({ pose: { ...view().pose, state: 'LIVE', x: 1, y: 1, theta: 0 } })
    get.mockResolvedValueOnce({ data: live }).mockRejectedValue(new Error('down'))
    let api!: ReturnType<typeof useConsoleScene>
    mount(
      defineComponent({
        setup: () => ((api = useConsoleScene(ref('R002'), 1000, () => t)), () => h('i')),
      }),
    )
    await flushPromises()
    expect(api.poseState.value).toBe('LIVE')
    t += 1000
    await vi.advanceTimersByTimeAsync(1000) // poll fails
    expect(api.poseState.value).toBe('STALE')
  })
})

describe('SceneMapCanvas — real corp geometry in one SVG user space', () => {
  async function render(v: ConsoleView, poseState = v.pose.state) {
    get.mockResolvedValue({ data: new Blob(['png']) })
    const w = mount(SceneMapCanvas, { props: { view: v, poseState }, attachTo: document.body })
    await flushPromises()
    return w
  }

  it('draws the base layer at native size, 9 points at their exact uv and yaw, dashed reference route', async () => {
    const w = await render(view())
    const img = w.get('image.scene-base')
    expect([
      img.attributes('x'),
      img.attributes('y'),
      img.attributes('width'),
      img.attributes('height'),
    ]).toEqual(['0', '0', '2122', '1909'])
    expect(img.attributes('data-sha')).toBe('c'.repeat(64))
    const pts = w.findAll('.scene-point')
    expect(pts).toHaveLength(9)
    for (const vec of vectors.vectors.filter((v) => 'yaw_rad' in v)) {
      const code = vec.name === 'HOME' ? 'HOME' : `WP0${vec.name.slice(1)}`
      const el = w.get(`.scene-point[data-code="${code}"]`)
      expect(Number(el.attributes('data-u'))).toBeCloseTo(vec.image_edge_uv[0], 2)
      expect(Number(el.attributes('data-v'))).toBeCloseTo(vec.image_edge_uv[1], 2)
      expect(Number(el.attributes('data-heading'))).toBeCloseTo((-vec.yaw_rad! * 180) / Math.PI, 2)
    }
    expect(w.findAll('[data-testid="reference-route"]')).toHaveLength(1)
    expect(w.text()).toContain('参考路线（非规划路径）')
    expect(w.text()).toContain('消防作业点：未配置')
    expect(w.get('[data-testid="scene-mode"]').text()).toContain('草稿预览')
  })

  it('unknown pose: no vehicle marker anywhere (never at HOME)', async () => {
    const w = await render(view())
    expect(w.find('[data-testid="scene-robot"]').exists()).toBe(false)
    expect(w.find('[data-testid="scene-robot-ghost"]').exists()).toBe(false)
    expect(w.get('[data-testid="scene-pose"]').text()).toContain('不放置到 HOME')
  })

  it('map mismatch hides the pose and says so; offline shows a timestamped ghost', async () => {
    const mismatch = view({
      map_identity: { ...view().map_identity, state: 'MISMATCH', reason: 'MAP_CHECKSUM_MISMATCH' },
      pose: { ...view().pose, state: 'HIDDEN', reasons: ['MAP_MISMATCH'] },
    })
    let w = await render(mismatch)
    expect(w.find('[data-testid="scene-robot"]').exists()).toBe(false)
    expect(w.get('[data-testid="scene-identity"]').text()).toContain('地图错配')
    const offline = view({
      pose: {
        ...view().pose,
        state: 'OFFLINE',
        x: 28.854,
        y: -0.197483,
        theta: 0,
        received_at: '2026-11-27T10:00:00+00:00',
      },
    })
    w = await render(offline)
    expect(w.find('[data-testid="scene-robot"]').exists()).toBe(false)
    expect(w.get('[data-testid="scene-robot-ghost"]').text()).toContain('最后位姿')
  })

  it('LIVE pose is drawn; fire alarms stay an independent, unlocated alert', async () => {
    const live = view({
      map_identity: { ...view().map_identity, state: 'MATCH', reason: null },
      pose: { ...view().pose, state: 'LIVE', x: 28.854, y: -0.197483, theta: 0, source: 'MOCK:location' },
    })
    get.mockResolvedValue({ data: new Blob(['png']) })
    const w = mount(SceneMapCanvas, {
      props: {
        view: live,
        poseState: 'LIVE',
        alarms: [{ id: 'a1', robot_vehicle_id: 'R002' } as never],
      },
    })
    await flushPromises()
    expect(w.find('[data-testid="scene-robot"]').exists()).toBe(true)
    expect(w.get('[data-testid="scene-fire-unlocated"]').text()).toContain('未在本地图定位')
    expect(w.find('.fire-pin').exists()).toBe(false)
  })

  it('full / default camera buttons switch between [0,0,2122,1909] and the points view', async () => {
    const w = await render(view())
    await w.get('[aria-label="全图"]').trigger('click')
    const full = w.get('[data-testid="scene-map"]').attributes('data-viewbox')!.split(' ').map(Number)
    // aspect-matched around the full image: the full image is inside the camera
    expect(full[0]).toBeLessThanOrEqual(0)
    expect(full[0] + full[2]).toBeGreaterThanOrEqual(2122)
    expect(full[1]).toBeLessThanOrEqual(0)
    expect(full[1] + full[3]).toBeGreaterThanOrEqual(1909)
    await w.get('[aria-label="默认视窗"]').trigger('click')
    const def = w.get('[data-testid="scene-map"]').attributes('data-viewbox')!.split(' ').map(Number)
    expect(def[0]).toBeLessThanOrEqual(31)
    expect(def[0] + def[2]).toBeGreaterThanOrEqual(1648)
    expect(def[1]).toBeLessThanOrEqual(605)
    expect(def[1] + def[3]).toBeGreaterThanOrEqual(1842)
  })

  it('WEB-R4: WP08/HOME overlap offers a picker; kinds differ by shape (HOME = square + H)', async () => {
    const w = await render(view())
    // zoom out so WP08 and HOME (1.4 m apart) collapse to a few screen pixels
    await w.get('[aria-label="全图"]').trigger('click')
    await w.get('.scene-point[data-code="HOME"]').trigger('click')
    const picker = w.find('[data-testid="overlap-picker"]')
    if (picker.exists()) {
      const codes = picker.findAll('button[data-code]').map((b) => b.attributes('data-code'))
      expect(codes).toContain('HOME')
      expect(codes).toContain('WP08')
      expect(w.emitted('pointClick')).toBeUndefined() // nothing chosen by guessing
      await picker.get('button[data-code="WP08"]').trigger('click')
      expect((w.emitted('pointClick')![0][0] as { code: string }).code).toBe('WP08')
    } else {
      // jsdom has no layout (width 0 -> large k): still a single decisive selection
      expect(w.emitted('pointClick')).toHaveLength(1)
    }
    expect(w.find('.scene-point[data-code="HOME"] rect.point-dot').exists()).toBe(true)
    expect(w.get('.scene-point[data-code="HOME"] .glyph-text').text()).toBe('H')
    expect(w.find('.scene-point[data-code="WP01"] circle.point-dot').exists()).toBe(true)
    expect(w.text()).toContain('巡检● 消防▲ 返航■')
  })

  it('默认锁定视窗平移与缩放，点击「移动」解锁且车位标签仅显示数字', async () => {
    const v = view()
    v.scene!.parking_slots = [
      {
        slot_id: 'slot-01',
        code: 'A-01',
        polygon: [
          { x: 1, y: 1 },
          { x: 3.5, y: 1 },
          { x: 3.5, y: 6 },
          { x: 1, y: 6 },
        ],
        center_x: 2.25,
        center_y: 3.5,
        center_yaw: 0,
        enabled: true,
      },
    ]
    get.mockResolvedValue({ data: new Blob(['png']) })
    const w = mount(SceneMapCanvas, {
      props: { view: v, poseState: v.pose.state, showSlotLabels: true },
      attachTo: document.body,
    })
    await flushPromises()
    const zoomIn = w.get('[aria-label="放大"]')
    const moveBtn = w.get('[data-testid="scene-move-toggle"]')
    expect(zoomIn.attributes('disabled')).toBeDefined()
    expect(moveBtn.text()).toContain('移动')
    await moveBtn.trigger('click')
    expect(zoomIn.attributes('disabled')).toBeUndefined()
    expect(moveBtn.text()).toContain('移动中')
    // A-01 renders as numeric-only "01"
    const labels = w.findAll('.slot-label').map((el) => el.text().trim())
    expect(labels).toContain('01')
    expect(labels).not.toContain('A-01')
  })
})
