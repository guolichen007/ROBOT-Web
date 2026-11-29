import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import MonitorView from '@/views/MonitorView.vue'
import ConsoleStatusBar from '@/components/monitor/ConsoleStatusBar.vue'
import { useMonitorStore } from '@/stores/monitor'
import type { ConsoleView, MissionAdmission, ServerScene } from '@/lib/scene-api'
import type { OperationReadiness, RobotState } from '@/types'

// WEB-R3 R3-0 A/B/C + R3-2: in scene mode the console's 开始巡检 / 目标导航 / 返航 are decided by
// the SERVER scene admission and create scene missions; legacy plan / return-dock endpoints are
// never touched for a scene vehicle.
const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }))
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: getMock, post: postMock },
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ can: () => true, user: { id: 'u1' } }) }))

const Shell = defineComponent({
  components: { MonitorView },
  template: `<aside><div id="sidebar-console-slot"></div></aside>
    <main><div id="workspace-alert"></div><MonitorView /></main>`,
})
const stubs = {
  MapCanvas: true,
  MapSelectionBar: true,
  SceneMapCanvas: {
    props: ['view'],
    emits: ['pointClick'],
    template: `<div data-testid="scene-map-stub"><button v-for="p in view.scene.points" :key="p.point_id"
      :data-point="p.code" @click="$emit('pointClick', p)">{{ p.code }}</button></div>`,
  },
  VideoSurveillancePanel: true,
  PrimaryAlarmPanel: true,
  ProgressRingGate4: true,
  VehicleDiagnosticsPanel: true,
  't-button': {
    props: ['disabled', 'loading'],
    template: '<button :disabled="disabled || loading" v-bind="$attrs"><slot /></button>',
  },
}
const SIM = 'firebot-sim-r002-01'
const BOOT = '11111111-1111-4111-8111-111111111111'
const P = (code: string, kind = 'INSPECTION') => ({
  point_id: `00000000-0000-4000-8000-0000000000${code.slice(-2).replace(/\D/g, '0').padStart(2, '0')}`,
  code,
  kind: kind as ServerScene['points'][number]['kind'],
  x: 1,
  y: 2,
  yaw: 0,
  taught_from: 'MANUAL_INPUT' as const,
})
const POINTS = [
  P('WP01'),
  P('WP02'),
  { ...P('HOME', 'RETURN_HOME'), point_id: '00000000-0000-4000-8000-0000000000aa' },
]
const ROUTE_ID = '00000000-0000-4000-8000-0000000000ff'
const scene = (status: ServerScene['status']): ServerScene =>
  ({
    scene_id: '00000000-0000-4000-8000-00000000c0de',
    map_code: 'corp',
    version: 'corp-r3',
    status,
    storage_version: 2,
    revision: 4,
    traversability: 'PENDING_VERIFICATION',
    nav_map: { resolution_m_per_px: 0.05, origin: { x: 0, y: 0, yaw: 0 }, width_px: 10, height_px: 10 },
    points: POINTS,
    routes: [
      {
        route_id: ROUTE_ID,
        code: 'CORP-REF',
        closed: false,
        points: [
          { point_id: POINTS[0].point_id, arrival: 'PASS_THROUGH' },
          { point_id: POINTS[1].point_id, arrival: 'STOP' },
        ],
      },
    ],
    display_layers: [],
  }) as unknown as ServerScene

function admission(allowed: boolean, reasons: string[] = []): MissionAdmission {
  const entry = { allowed, reasons: allowed ? [] : reasons }
  return {
    // WEB-R4 P1-05: the server states which vehicle / boot the answer is about
    vehicle_id: SIM,
    boot_id: BOOT,
    scene_id: '00000000-0000-4000-8000-00000000c0de',
    scene_version: 4,
    scene_status: 'PUBLISHED',
    evaluated_at: new Date().toISOString(),
    valid_until: new Date(Date.now() + 2000).toISOString(),
    common_reasons: entry.reasons,
    actions: { patrol_start: entry, navigate_to_point: entry, return_home: entry },
    home_point_id: POINTS[2].point_id,
    active_task_id: null,
    executor: 'SIM_EXECUTOR',
  }
}
function view(status: ServerScene['status'], adm: MissionAdmission): ConsoleView {
  return {
    vehicle_id: SIM,
    environment: 'SIM',
    server_now: new Date().toISOString(),
    mode: status === 'DRAFT' ? 'BOUND_DRAFT_PREVIEW' : 'LOADED',
    draft_preview: status === 'DRAFT',
    binding: null,
    scene: scene(status),
    map_identity: { state: 'MATCH', reason: null, vehicle: {}, scene: null } as never,
    pose: {
      state: 'LIVE',
      reasons: [],
      x: 1,
      y: 2,
      theta: 0,
      observed_at: new Date().toISOString(),
      received_at: new Date().toISOString(),
      age_s: 0,
      boot_id: BOOT,
      source: 'MOCK:location',
      localization_status: 'OK',
    },
    legacy_map_allowed: false,
    mission_admission: adm,
    authority: { is_load: true, admits_tasks: adm.actions.patrol_start.allowed, authorises_motion: false },
  }
}
// the OperationReadiness of this vehicle says EVERYTHING allowed: scene admission must still win
const readiness = (): OperationReadiness =>
  ({
    vehicle_id: SIM,
    environment: 'SIM',
    evaluated_at: new Date().toISOString(),
    valid_until: new Date(Date.now() + 60_000).toISOString(),
    boot_id: BOOT,
    source: 'SERVER_OPERATION_READINESS',
    control_frozen: false,
    freeze_scope: null,
    freeze_reasons: [],
    actions: Object.fromEntries(
      ['patrol_start', 'return_home', 'navigate_to_point', 'stop_motion', 'emergency_stop'].map((k) => [
        k,
        { allowed: true, reasons: [], required_permission: 'x', permitted_for_user: true },
      ]),
    ),
  }) as OperationReadiness

async function mountWith(v: ConsoleView) {
  setActivePinia(createPinia())
  const store = useMonitorStore()
  const r = {
    id: 'rs',
    vehicle_id: SIM,
    enabled: true,
    online_state: 'ONLINE',
    boot_id: BOOT,
    agent_protocol: 'CANONICAL_MQTT',
    server_received_at: new Date().toISOString(),
    integration: { source_kind: 'MOCK', stale_seconds: 3, offline_seconds: 10 },
  } as unknown as RobotState
  store.snapshot = {
    snapshot_watermark: '0-0',
    robots: [r],
    tasks: [],
    alarms: [],
    streams: [],
    parking_slots: [],
    inspection_points: [],
    extinguish_points: [],
    trajectories: [],
    navigation_presets: [],
    operation_contexts: {},
  } as never
  store.activeRobotId = 'rs'
  store.connected = true
  getMock.mockImplementation((url: string) => {
    if (url.startsWith('/scenes/console/')) return Promise.resolve({ data: v })
    if (url.endsWith('/operation-readiness')) return Promise.resolve({ data: readiness() })
    if (url.startsWith('/monitor/snapshot')) return Promise.resolve({ data: store.snapshot })
    return Promise.resolve({ data: null })
  })
  postMock.mockResolvedValue({
    data: {
      task_id: 't',
      idempotent_replay: false,
      mission_request: { mission_id: 'm', mission_kind: 'PATROL', scene_version: 4 },
    },
  })
  const w = mount(Shell, { attachTo: document.body, global: { stubs } })
  await flushPromises()
  await nextTick()
  return w
}
const button = (text: string) =>
  [...document.querySelectorAll('[data-testid="console-action-bar"] button')].find((b) =>
    b.textContent?.includes(text),
  ) as HTMLButtonElement

afterEach(() => {
  document.body.innerHTML = ''
  getMock.mockReset()
  postMock.mockReset()
})

describe('R3 scene task entry', () => {
  it('C: a DRAFT scene keeps 开始巡检/返航 disabled even when OperationReadiness says allowed', async () => {
    await mountWith(view('DRAFT', admission(false, ['SCENE_DRAFT', 'SCENE_NOT_LOADED_ON_VEHICLE'])))
    expect(button('开始巡检').disabled).toBe(true)
    expect(document.body.textContent).toContain('场景为草稿')
    button('开始巡检').click()
    await flushPromises()
    expect(postMock).not.toHaveBeenCalled()
  })

  it('A: 开始巡检 opens a route dialog and creates a PATROL scene mission — never /patrol-plans', async () => {
    await mountWith(view('PUBLISHED', admission(true)))
    expect(button('开始巡检').disabled).toBe(false)
    button('开始巡检').click()
    await flushPromises()
    const dialog = document.querySelector('[data-testid="patrol-dialog"]')!
    expect(dialog.textContent).toContain('CORP-REF')
    expect(dialog.textContent).toContain('1 停靠 / 1 经过')
    ;(dialog.querySelector('[data-testid="patrol-confirm"]') as HTMLButtonElement).click()
    await flushPromises()
    const [url, body, config] = postMock.mock.calls[0]
    expect(url).toBe('/scenes/00000000-0000-4000-8000-00000000c0de/sim-missions')
    expect(body).toMatchObject({ vehicle_id: SIM, mission_kind: 'PATROL', route_id: ROUTE_ID })
    // WEB-R4 P1-04: the operator intent travels as the platform Idempotency-Key header
    expect(config.headers['Idempotency-Key']).toMatch(/^[0-9a-f-]{36}$/)
    expect(getMock.mock.calls.map((c) => c[0])).not.toContain('/patrol-plans')
  })

  it('A: 返航 creates RETURN_HOME of the scene — never /tasks/return-dock', async () => {
    await mountWith(view('PUBLISHED', admission(true)))
    const home = [...document.querySelectorAll('[data-testid="console-action-bar"] button')].find((b) =>
      /返航|待命区/.test(b.textContent || ''),
    ) as HTMLButtonElement
    home.click()
    await flushPromises()
    const urls = postMock.mock.calls.map((c) => c[0])
    expect(urls).not.toContain('/tasks/return-dock')
    expect(postMock.mock.calls[0][1]).toMatchObject({ mission_kind: 'RETURN_HOME' })
  })

  it('B: 前往该点 is enabled by the server admission and creates NAVIGATE_TO_POINT', async () => {
    await mountWith(view('PUBLISHED', admission(true)))
    ;(document.querySelector('[data-point="WP02"]') as HTMLButtonElement).click()
    await flushPromises()
    const go = document.querySelector('[data-testid="scene-point-go"]') as HTMLButtonElement
    expect(go.disabled).toBe(false)
    go.click()
    await flushPromises()
    expect(postMock.mock.calls[0][1]).toMatchObject({
      mission_kind: 'NAVIGATE_TO_POINT',
      point_id: POINTS[1].point_id,
    })
  })

  it('B: without admission 前往该点 stays disabled and shows the server reason', async () => {
    await mountWith(view('PUBLISHED', admission(false, ['NAV_MAP_UNVERIFIED'])))
    ;(document.querySelector('[data-point="WP01"]') as HTMLButtonElement).click()
    await flushPromises()
    expect((document.querySelector('[data-testid="scene-point-go"]') as HTMLButtonElement).disabled).toBe(
      true,
    )
    expect(document.querySelector('[data-testid="scene-point-reason"]')!.textContent).toContain(
      '导航地图身份未核实',
    )
  })
})

describe('R3 status bar uses the server pose quality', () => {
  const pose = (state: ConsoleView['pose']['state'], reasons: string[] = []) =>
    mount(ConsoleStatusBar, {
      props: {
        serverPoseState: state,
        serverPose: { ...view('PUBLISHED', admission(true)).pose, state, reasons, x: 12.3, y: 4.5, theta: 0 },
      },
      global: { plugins: [createPinia()] },
    })
  it('LIVE shows coordinates labelled 实时; UNVERIFIED is labelled, not live', () => {
    expect(pose('LIVE').get('[data-testid="console-pose"]').text()).toContain('实时')
    const u = pose('UNVERIFIED').get('[data-testid="console-pose"]')
    expect(u.text()).toContain('地图未核实')
    expect(u.attributes('data-stale')).toBe('true')
  })
  it('a mismatched-map or wrong-frame pose shows NO coordinates', () => {
    const m = pose('HIDDEN', ['MAP_MISMATCH']).get('[data-testid="console-pose"]')
    expect(m.text()).toContain('地图错配')
    expect(m.text()).not.toContain('12.30')
    expect(pose('HIDDEN', ['POSE_FRAME_NOT_MAP']).text()).toContain('坐标系非 map')
  })
})
