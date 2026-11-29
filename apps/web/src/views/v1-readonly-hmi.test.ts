// G1-R1：只读 V1 设备（无硬件、控制禁用）与 R002 既有正常设备的 HMI 状态语义回归。
// 关键语义：Agent 在线 ≠ 控制就绪；急停未验证 ≠ 未触发；无底盘不显示"待命"；
// enabled=false 只读可监测、不可控制；R002 既有显示行为不变。
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MonitorView from './MonitorView.vue'
import RobotsView from './RobotsView.vue'
import { useMonitorStore } from '@/stores/monitor'
import type { RobotState } from '@/types'
import { serverReadiness } from '../../tests/fixtures/readiness'
import { legacyConsoleView } from '../../tests/fixtures/readiness'

// WEB-R1C: readiness comes ONLY from the endpoint — answer it from the robot fixture's own
// server answer (the snapshot copy is never trusted on its own).
const { getMock } = vi.hoisted(() => ({ getMock: vi.fn() }))
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: getMock, post: vi.fn() },
}))
beforeEach(() => {
  getMock.mockImplementation(async (url: string) => {
    const consoleView = legacyConsoleView(url)
    if (consoleView) return consoleView
    const m = /\/robots\/([^/]+)\/operation-readiness$/.exec(url)
    if (!m) return { data: null }
    const { useMonitorStore: store } = await import('@/stores/monitor')
    const r = store().snapshot.robots.find((x) => x.vehicle_id === m[1])
    if (!r?.operation_readiness) throw new Error('no readiness')
    return { data: r.operation_readiness }
  })
})

const ShellHarness = defineComponent({
  components: { MonitorView },
  template: `
    <aside class="sidebar"><div id="sidebar-console-slot"></div></aside>
    <main class="workspace">
      <div id="workspace-alert" class="workspace-alert"></div>
      <section class="page"><MonitorView /></section>
    </main>
  `,
})

const emptySnapshot = () => ({
  snapshot_watermark: '0-0',
  site: null,
  map: null,
  map_version: null,
  parking_slots: [],
  inspection_points: [],
  extinguish_points: [],
  trajectories: [],
  robots: [],
  alarms: [],
  tasks: [],
  streams: [],
  navigation_presets: [],
  operation_contexts: {},
})

function baseRobot(overrides: Partial<RobotState> = {}): RobotState {
  return {
    id: 'fb01',
    vehicle_id: 'firebot-vehicle-01',
    name: 'firebot-001',
    enabled: true,
    online_state: 'ONLINE',
    estop_active: null, // 未验证：无急停数据源
    battery: null, // 未接入：无真实电池数据
    localization_status: 'UNKNOWN',
    autonomous_task_ready: { patrol: false },
    safety_command_ready: { stop_motion: false, emergency_stop: false, reset_estop: false },
    readiness_reasons: ['CONTROL_DISABLED'],
    control_disabled_reason: 'DOWNLINK_DISABLED',
    integration: {
      source_kind: 'VEHICLE_AGENT_V1',
      control_contract_verified: false,
      ack_contract_verified: false,
      map_contract_verified: false,
      bidirectional_bridge_verified: false,
      command_path_verified: false,
      cmd_vel_arbitration_verified: false,
      forward_only: false,
      reverse_precision_navigation: false,
      stale_seconds: 8,
      offline_seconds: 15,
    },
    agent_protocol: 'VEHICLE_AGENT_V1',
    agent_state: {
      availability: 'online',
      status: {
        online: true,
        programs: { agent: true, chassis: false, navigation: false },
        task: { state: 'idle', patrol_paused: false },
      },
      telemetry: { battery: { percentage: null } },
    },
    data_channels: {},
    sensor_profiles: [],
    // WEB-R1C: the server answer for a v1 read-only device (V1 downlink disabled → frozen ALL)
    operation_readiness: serverReadiness(
      String(overrides.vehicle_id ?? 'firebot-vehicle-01'),
      { stop_motion: false, emergency_stop: false, patrol_start: false },
      { frozen: ['REAL_CONTROL_NOT_AUTHORIZED', 'V1_DOWNLINK_DISABLED'] },
    ),
    ...overrides,
  }
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('V1 只读设备 HMI 语义（G1-R1）', () => {
  it('Agent 在线但不显示"待命"（无底盘只读监测）；estop null 显示"未验证"', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    store.snapshot = { ...emptySnapshot(), robots: [baseRobot()] }
    store.activeRobotId = 'fb01'
    store.connected = true

    const wrapper = mount(ShellHarness, {
      attachTo: document.body,
      global: {
        stubs: {
          MapCanvas: true,
          MapSelectionBar: true,
          VideoSurveillancePanel: true,
          PrimaryAlarmPanel: true,
          ProgressRingGate4: true,
          't-button': {
            props: ['disabled', 'loading'],
            template: '<button :disabled="disabled || loading"><slot /></button>',
          },
        },
      },
    })
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()

    const text = wrapper.text()
    expect(text).toContain('只读监测') // 在线但无底盘 → 只读监测，不宣称待命
    expect(text).not.toContain('待命')
    // 控制未开放：控制链路未就绪提示存在（readiness 门），巡检按钮不可用
    // WEB-R1C：控制不可用的原因来自服务端 OperationReadiness（V1 下行未开启 → 冻结），不再读旧字段
    expect(text).toContain('V1 下行未开启')
    // WEB-R1C：V1 车辆的底部任务栏渲染 vehicle_agent 按钮（共享同一命令实例），巡逻不可用
    const patrolButton = wrapper.find('[data-testid="console-task-group"] [data-action="patrol"]')
    expect(patrolButton.exists()).toBe(true)
    expect(patrolButton.attributes('disabled')).toBeDefined()
    expect(wrapper.findAll('[data-action="patrol"]')).toHaveLength(1) // no duplicate copy elsewhere
    wrapper.unmount()
  })

  it('enabled=false：只读监测保留，控制不可用（后端 ROBOT_DISABLED + 前端只读门）', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    store.snapshot = { ...emptySnapshot(), robots: [baseRobot({ enabled: false })] }
    store.activeRobotId = 'fb01'
    store.connected = true

    const wrapper = mount(ShellHarness, {
      attachTo: document.body,
      global: {
        stubs: {
          MapCanvas: true,
          MapSelectionBar: true,
          VideoSurveillancePanel: true,
          PrimaryAlarmPanel: true,
          ProgressRingGate4: true,
          't-button': {
            props: ['disabled', 'loading'],
            template: '<button :disabled="disabled || loading"><slot /></button>',
          },
        },
      },
    })
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()

    expect(wrapper.text()).toContain('只读监测')
    expect(wrapper.text()).toContain('只读接入') // enabled=false → 控制路径关闭
    wrapper.unmount()
  })

  it('R002 既有模式回归：真实急停 false 显示"未触发"，在线显示"待命"', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    const r002 = {
      ...baseRobot({
        id: 'r002',
        vehicle_id: 'R002',
        name: 'R002',
        estop_active: false,
        agent_protocol: 'CANONICAL_MQTT',
        agent_state: undefined,
        autonomous_task_ready: { patrol: true },
        safety_command_ready: { stop_motion: true },
        readiness_reasons: [],
        control_disabled_reason: null,
        // WEB-R1C: the server authority is what enables the buttons (no legacy-field fallback)
        operation_readiness: serverReadiness('R002', { patrol_start: true, stop_motion: true }),
        integration: {
          source_kind: 'MOCK',
          control_contract_verified: true,
          ack_contract_verified: true,
          map_contract_verified: true,
          bidirectional_bridge_verified: true,
          command_path_verified: true,
          cmd_vel_arbitration_verified: true,
          forward_only: false,
          reverse_precision_navigation: false,
          stale_seconds: 3,
          offline_seconds: 10,
        },
        data_channels: {
          estop: {
            channel: 'estop',
            support_state: 'CONNECTED',
            quality: 'GOOD',
            source_kind: 'MOCK',
          },
        },
      }),
    }
    store.snapshot = { ...emptySnapshot(), robots: [r002] }
    store.activeRobotId = 'r002'
    store.connected = true

    const wrapper = mount(ShellHarness, {
      attachTo: document.body,
      global: {
        stubs: {
          MapCanvas: true,
          MapSelectionBar: true,
          VideoSurveillancePanel: true,
          PrimaryAlarmPanel: true,
          ProgressRingGate4: true,
          't-button': {
            props: ['disabled', 'loading'],
            template: '<button :disabled="disabled || loading"><slot /></button>',
          },
        },
      },
    })
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()

    const text = wrapper.text()
    expect(text).toContain('待命') // 既有正常设备行为不变
    const patrolButton = wrapper.findAll('button').find((b) => b.text().includes('开始巡检'))
    expect(patrolButton?.attributes('disabled')).toBeUndefined() // 控制可用
    wrapper.unmount()
  })
})

describe('RobotsView 急停文案语义（G1-R1）', () => {
  it('estop null → 未验证；estop false → 未触发', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    store.snapshot = {
      ...emptySnapshot(),
      robots: [
        baseRobot({ estop_active: null }),
        baseRobot({
          id: 'r002',
          vehicle_id: 'R002',
          name: 'R002',
          estop_active: false,
          agent_protocol: 'CANONICAL_MQTT',
          agent_state: undefined,
        }),
      ],
    }

    const wrapper = mount(RobotsView, {
      attachTo: document.body,
      global: {
        stubs: {
          PageHeader: { template: '<header><slot /></header>' },
          RouterLink: true,
        },
        mocks: { $router: { push: vi.fn() } },
      },
    })
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()

    // 展开两行的详情（estop 文案位于折叠详情区）
    for (const button of wrapper.findAll('button').filter((b) => b.text().includes('详情'))) {
      await button.trigger('click')
    }
    await nextTick()

    const text = wrapper.text()
    expect(text).toContain('未验证') // firebot-vehicle-01：无急停数据源
    expect(text).toContain('未触发') // R002：真实急停 false
    // G3-R2：设备详情不再列出独立红外测温通道；热成像视频通道保留
    expect(text).not.toContain('上红外')
    expect(text).not.toContain('下红外')
    expect(text).toContain('顶部热成像视频')
    wrapper.unmount()
  })
})

describe('RobotsView 只读设备可监控（G1-P2）', () => {
  it('enabled=false 的 V1 只读设备显示"切换监控"按钮', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    store.snapshot = {
      ...emptySnapshot(),
      robots: [baseRobot({ enabled: false })],
    }

    const wrapper = mount(RobotsView, {
      attachTo: document.body,
      global: {
        stubs: {
          PageHeader: { template: '<header><slot /></header>' },
          RouterLink: true,
        },
        mocks: { $router: { push: vi.fn() } },
      },
    })
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()

    const switchButtons = wrapper.findAll('button').filter((b) => b.text().includes('切换监控'))
    expect(switchButtons.length).toBeGreaterThan(0)
    expect(wrapper.text()).toContain('平台已停用') // 停用徽标保留，如实展示
    wrapper.unmount()
  })

  it('enabled=false 的 CANONICAL_MQTT 设备不显示"切换监控"按钮', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    store.snapshot = {
      ...emptySnapshot(),
      robots: [
        baseRobot({
          id: 'r002',
          vehicle_id: 'R002',
          name: 'R002',
          enabled: false,
          agent_protocol: 'CANONICAL_MQTT',
          agent_state: undefined,
        }),
      ],
    }

    const wrapper = mount(RobotsView, {
      attachTo: document.body,
      global: {
        stubs: {
          PageHeader: { template: '<header><slot /></header>' },
          RouterLink: true,
        },
        mocks: { $router: { push: vi.fn() } },
      },
    })
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()

    const switchButtons = wrapper.findAll('button').filter((b) => b.text().includes('切换监控'))
    expect(switchButtons.length).toBe(0)
    wrapper.unmount()
  })
})

describe('V1 链路与硬件新鲜度分离（G1-P2）', () => {
  const mountWith = (robot: RobotState) => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    store.snapshot = { ...emptySnapshot(), robots: [robot] }
    store.activeRobotId = robot.id ?? null
    store.connected = true
    const wrapper = mount(ShellHarness, {
      attachTo: document.body,
      global: {
        stubs: {
          MapCanvas: true,
          MapSelectionBar: true,
          VideoSurveillancePanel: true,
          PrimaryAlarmPanel: true,
          ProgressRingGate4: true,
          't-button': {
            props: ['disabled', 'loading'],
            template: '<button :disabled="disabled || loading"><slot /></button>',
          },
        },
      },
    })
    return wrapper
  }

  it('链路新鲜（服务端确认时间）+ 遥测陈旧（30s）→ 显示"数据实时"，不误报数据离线', async () => {
    const now = Date.now()
    const robot = baseRobot({
      server_received_at: new Date(now - 1000).toISOString(), // 通信确认 1s 前
      agent_state: {
        availability: 'online',
        status: {
          online: true,
          programs: { agent: true, chassis: false, navigation: false },
          task: { state: 'idle', patrol_paused: false },
        },
        telemetry_received_at: new Date(now - 30_000).toISOString(), // 遥测 30s 前
        telemetry: { battery: { percentage: null } },
      },
    })
    const wrapper = mountWith(robot)
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()
    const text = wrapper.text()
    expect(text).toContain('数据实时') // 链路 freshness 用服务端确认时间
    expect(text).not.toContain('数据离线')
    wrapper.unmount()
  })

  it('链路停止确认（server_received_at 超过 offline 门限）→ 数据离线', async () => {
    const now = Date.now()
    const robot = baseRobot({
      server_received_at: new Date(now - 20_000).toISOString(), // 超过 offline_seconds=15
      online_state: 'ONLINE',
    })
    const wrapper = mountWith(robot)
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()
    expect(wrapper.text()).toContain('数据离线')
    wrapper.unmount()
  })
})

describe('R001 只读设备选择全链路（G1-P2-RC1 P0-1）', () => {
  const ACTIVE_KEY = 'firebot.activeVehicleId'

  beforeEach(() => {
    localStorage.clear()
  })

  it('真实点击：activeRobotId 变化 + 跳转 /monitor + localStorage 持久化', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    store.snapshot = { ...emptySnapshot(), robots: [baseRobot({ enabled: false })] }
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/monitor', component: { template: '<div>monitor</div>' } }],
    })
    await router.push('/')
    const push = vi.spyOn(router, 'push')
    const wrapper = mount(RobotsView, {
      attachTo: document.body,
      global: {
        plugins: [router],
        stubs: {
          PageHeader: { template: '<header><slot /></header>' },
          RouterLink: true,
        },
      },
    })
    await nextTick()
    await nextTick()
    await flushPromises()
    await nextTick()

    const button = wrapper.findAll('button').find((b) => b.text().includes('切换监控'))
    expect(button).toBeDefined()
    await button!.trigger('click')
    await nextTick()

    expect(store.activeRobotId).toBe('firebot-vehicle-01') // 1) activeRobotId 变化
    expect(push).toHaveBeenCalledWith('/monitor') // 2) 跳转 /monitor
    expect(localStorage.getItem(ACTIVE_KEY)).toBe('firebot-vehicle-01') // 刷新可恢复基础
    wrapper.unmount()
  })

  it('刷新恢复 + WebSocket 快照更新不丢失选中（enabled=false 的 V1 设备）', async () => {
    const { api } = await import('@/lib/api')
    const getMock = api.get as unknown as ReturnType<typeof vi.fn>
    const robot = baseRobot({ enabled: false })
    getMock.mockResolvedValue({
      data: { ...emptySnapshot(), robots: [robot], snapshot_watermark: 'w-1' },
    })

    // 刷新前：localStorage 已有选中
    localStorage.setItem(ACTIVE_KEY, 'firebot-vehicle-01')
    setActivePinia(createPinia())
    const store = useMonitorStore()
    await store.loadSnapshot()
    expect(store.activeRobotId).toBe('firebot-vehicle-01') // 刷新可恢复

    // WebSocket 驱动的快照更新（新 watermark、同车辆列表）
    getMock.mockResolvedValue({
      data: { ...emptySnapshot(), robots: [robot], snapshot_watermark: 'w-2' },
    })
    await store.loadSnapshot()
    expect(store.activeRobotId).toBe('firebot-vehicle-01') // 更新不丢选中

    // 对比：CANONICAL 停用设备不可选中
    const r002 = baseRobot({
      id: 'r002',
      vehicle_id: 'R002',
      name: 'R002',
      enabled: false,
      agent_protocol: 'CANONICAL_MQTT',
      agent_state: undefined,
    })
    getMock.mockResolvedValue({
      data: { ...emptySnapshot(), robots: [r002], snapshot_watermark: 'w-3' },
    })
    localStorage.setItem(ACTIVE_KEY, 'R002')
    const store2 = useMonitorStore()
    await store2.loadSnapshot()
    expect(store2.activeRobotId).not.toBe('R002') // 普通停用设备拒绝
  })
})

describe('robot.updated 停用事件下只读设备选中保持（G1-P2-L0 C）', () => {
  it('当前为 V1 只读设备时，enabled=false 事件不丢选中', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    const robot = baseRobot({ enabled: false })
    store.snapshot = { ...emptySnapshot(), robots: [robot] }
    store.activeRobotId = 'firebot-vehicle-01'
    store.applyEvent({
      stream_id: 's-1',
      event_type: 'robot.updated',
      data: { ...robot, enabled: false },
    })
    expect(store.activeRobotId).toBe('firebot-vehicle-01') // 保持选中
  })

  it('当前为 CANONICAL 停用设备时，回退到首个可用车辆', async () => {
    setActivePinia(createPinia())
    const store = useMonitorStore()
    const r001 = baseRobot({ enabled: false })
    const r002 = baseRobot({
      id: 'r002',
      vehicle_id: 'R002',
      name: 'R002',
      enabled: true,
      agent_protocol: 'CANONICAL_MQTT',
      agent_state: undefined,
    })
    const r003 = baseRobot({
      id: 'r003',
      vehicle_id: 'R003',
      name: 'R003',
      enabled: true,
    })
    store.snapshot = { ...emptySnapshot(), robots: [r002, r001, r003] }
    store.activeRobotId = 'R002'
    store.applyEvent({
      stream_id: 's-2',
      event_type: 'robot.updated',
      data: { ...r002, enabled: false },
    })
    expect(store.activeRobotId).not.toBe('R002') // 普通停用设备回退
    expect(store.activeRobotId).toBe('R003') // 回退到首个启用车辆（原有行为）
  })
})
