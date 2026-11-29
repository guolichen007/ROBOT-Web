import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import MonitorView from '@/views/MonitorView.vue'
import { useMonitorStore } from '@/stores/monitor'
import type { ConsoleView, MissionAdmission, ServerScene } from '@/lib/scene-api'
import type { OperationReadiness, RobotState } from '@/types'

// WEB-R4 P1-05 / P1-04 / P1-02 / P0-01 console behaviour (same harness as the R3 suite).
// RED on b114b4f for P1-05: MonitorView.sceneAllowed read mission_admission.actions.allowed
// without its validity window, so an expired / failed / other-boot admission kept buttons enabled.
const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }))
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: getMock, post: postMock },
}))
const perms = vi.hoisted(() => ({ deny: new Set<string>() }))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ can: (p: string) => !perms.deny.has(p), user: { id: 'u1', permissions: [] } }),
}))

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
  perms.deny.clear()
  document.body.innerHTML = ''
  getMock.mockReset()
  postMock.mockReset()
})

const expired = (): MissionAdmission => ({
  ...admission(true),
  evaluated_at: new Date(Date.now() - 20_000).toISOString(),
  valid_until: new Date(Date.now() - 18_000).toISOString(),
})

describe('R4 P1-05 scene admission validity', () => {
  it('an expired admission disables 开始巡检/返航 and names the reason', async () => {
    await mountWith(view('PUBLISHED', expired()))
    expect(button('开始巡检').disabled).toBe(true)
    expect(document.body.textContent).toContain('场景任务资格已过期')
  })
  it('an admission of a previous boot session is void', async () => {
    await mountWith(
      view('PUBLISHED', { ...admission(true), boot_id: '22222222-2222-4222-8222-222222222222' }),
    )
    expect(button('开始巡检').disabled).toBe(true)
    expect(document.body.textContent).toContain('车辆已重启，场景任务资格作废')
  })
  it('an admission of another vehicle is void', async () => {
    await mountWith(view('PUBLISHED', { ...admission(true), vehicle_id: 'firebot-sim-other' }))
    expect(button('开始巡检').disabled).toBe(true)
  })
  it('a failed poll voids the last answer immediately', async () => {
    const w = await mountWith(view('PUBLISHED', admission(true)))
    expect(button('开始巡检').disabled).toBe(false)
    getMock.mockImplementation((url: string) =>
      url.startsWith('/scenes/console/')
        ? Promise.reject(new Error('down'))
        : Promise.resolve({ data: readiness() }),
    )
    await new Promise((r) => setTimeout(r, 1100))
    await flushPromises()
    expect(button('开始巡检').disabled).toBe(true)
    w.unmount()
  })
})

describe('R4 P1-04 one Idempotency-Key per intent', () => {
  it('a retry after a lost response re-sends the SAME key; a definitive answer ends the intent', async () => {
    await mountWith(view('PUBLISHED', admission(true)))
    const home = () =>
      [...document.querySelectorAll('[data-testid="console-action-bar"] button')].find((b) =>
        /返航|待命区/.test(b.textContent || ''),
      ) as HTMLButtonElement
    postMock.mockRejectedValueOnce(new Error('Network Error'))
    home().click()
    await flushPromises()
    home().click()
    await flushPromises()
    const k1 = postMock.mock.calls[0][2].headers['Idempotency-Key']
    const k2 = postMock.mock.calls[1][2].headers['Idempotency-Key']
    expect(k1).toBe(k2)
    home().click() // previous attempt answered 201 -> a new click is a new intent
    await flushPromises()
    expect(postMock.mock.calls[2][2].headers['Idempotency-Key']).not.toBe(k1)
  })
})

describe('R4 P1-02 mission review state and permissions', () => {
  const task = (status: string, phase: string, extra: Record<string, unknown> = {}) => ({
    id: 't1',
    task_code: 'S-1',
    robot_id: 'rs',
    type: 'SIM_V21_MISSION',
    status,
    phase,
    progress: 0,
    parameters_json: { mission_id: 'm1', mission_kind: 'RETURN_HOME', executor: 'SIM_EXECUTOR', ...extra },
  })
  async function withTask(t: ReturnType<typeof task>) {
    await mountWith(view('PUBLISHED', admission(false, ['TASK_CONFLICT'])))
    const store = useMonitorStore()
    store.snapshot = { ...store.snapshot, tasks: [t] } as never
    await flushPromises()
  }
  it('NEEDS_REVIEW is shown with its reason and the disposition entry, never as executing', async () => {
    await withTask(
      task('NEEDS_REVIEW', 'CONFIRM_TIMEOUT', { review: { last_confirm_code: 'POSITION_OUT_OF_TOLERANCE' } }),
    )
    const strip = document.querySelector('[data-testid="scene-mission-strip"]')!
    expect(strip.textContent).toContain('待人工核实')
    expect(strip.textContent).toContain('平台未能在时限内确认终态')
    expect(strip.textContent).toContain('位置超出到达容差')
    expect(document.querySelector('[data-testid="scene-mission-cancel"]')).toBeNull()
    const open = document.querySelector('[data-testid="scene-mission-dispose-open"]') as HTMLButtonElement
    open.click()
    await flushPromises()
    const submit = document.querySelector('[data-testid="dispose-submit"]') as HTMLButtonElement
    expect(submit.disabled).toBe(true) // note + on-site confirmation required
  })
  it('without the task permission the disposition entry is disabled', async () => {
    perms.deny.add('robot.control.task')
    await withTask(task('NEEDS_REVIEW', 'INTERRUPTED_REBOOT'))
    expect(
      (document.querySelector('[data-testid="scene-mission-dispose-open"]') as HTMLButtonElement).disabled,
    ).toBe(true)
  })
  it('cancel follows the stop permission (no longer hard-coded true)', async () => {
    perms.deny.add('robot.control.stop')
    await withTask(task('EXECUTING', 'EXECUTING'))
    expect(
      (document.querySelector('[data-testid="scene-mission-cancel"]') as HTMLButtonElement).disabled,
    ).toBe(true)
  })
})

describe('R4 P0-01 SCENE_V2 vehicle without a scene', () => {
  it('shows 未配置业务场景, never the legacy demo map', async () => {
    const v = { ...view('PUBLISHED', admission(true)), scene: null, mode: 'NONE', mission_admission: null }
    await mountWith({ ...v, business_mode: 'SCENE_V2', scene_status: 'SCENE_V2_NOT_CONFIGURED' } as never)
    expect(document.querySelector('[data-testid="scene-v2-not-configured"]')).not.toBeNull()
    expect(button('开始巡检').disabled).toBe(true)
  })
})
