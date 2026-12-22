import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import OperationsCommandDock from '@/components/monitor/OperationsCommandDock.vue'
import OperatorWorkstation from '@/components/monitor/OperatorWorkstation.vue'
import VideoSurveillancePanel from '@/components/monitor/VideoSurveillancePanel.vue'
import PatrolRouteStudio from '@/components/editor/PatrolRouteStudio.vue'
import ParkingView from '@/views/ParkingView.vue'
import {
  R002_PARKING_52_ATLAS,
  detectSharpCornerSpans,
  recomputePatrolTangentYaws,
  smartInsertCornerGuides,
  smartThinStraightWaypoints,
} from '@/lib/r002-vehicle-points'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'

const { getMock, postMock, putMock, pushMock, replaceMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  putMock: vi.fn(),
  pushMock: vi.fn(),
  replaceMock: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/maps/editor', query: {} }),
  useRouter: () => ({ push: pushMock, replace: replaceMock }),
  RouterLink: {
    props: ['to'],
    template: '<a class="stub-router-link"><slot /></a>',
  },
}))

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: {
    get: getMock,
    post: postMock,
    put: putMock,
    delete: vi.fn(),
  },
}))

const sampleRoutesPayload = {
  can_manage: true,
  assignable_users: [
    { id: 'u-op1', username: 'user', display_name: '现场操作员', email: null },
  ],
  routes: [
    {
      id: 'rt-1',
      code: 'R002_ROUTE_1',
      route_no: 1,
      robot_vehicle_id: 'firebot-vehicle-02',
      name: '全园区巡检路线 1',
      description: '底排 -> 右侧支路 -> 顶排',
      source_file: 'waypoints.xml',
      preset: true,
      enabled: true,
      closed: false,
      waypoint_count: 3,
      total_length_m: 128.4,
      waypoints: [
        { name: '1', x: 18.58, y: 0.05, yaw: -0.04, dwell_s: 0 },
        { name: '2', x: 64.91, y: -2.0, yaw: 1.55, dwell_s: 0 },
        { name: '3', x: 63.28, y: 61.96, yaw: 3.13, dwell_s: 0 },
      ],
      assigned_user_ids: ['u-op1'],
      assigned_users: [{ id: 'u-op1', username: 'user', display_name: '现场操作员' }],
      revision: 1,
    },
  ],
}

beforeEach(() => {
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.user = {
    id: 'admin-1',
    username: 'admin',
    display_name: '管理员',
    roles: ['ADMIN'],
    must_change_password: false,
    permissions: ['map.read', 'map.edit', 'robot.read', 'robot.control.task', 'settings.manage'],
  }
  const monitor = useMonitorStore()
  monitor.snapshot.robots = [
    {
      id: 'rob-2',
      vehicle_id: 'firebot-vehicle-02',
      name: 'R002 灭火巡检车',
      online_state: 'ONLINE',
      x: 12.4,
      y: -0.8,
      theta: 0.02,
      supported_commands: ['start_vehicle', 'navigate_slot', 'patrol_start'],
      robot_status: {
        vehicle_started: false,
        patrol_route_no: 1,
      },
    } as any,
  ]
  monitor.activeRobotId = 'rob-2'

  getMock.mockReset()
  postMock.mockReset()
  postMock.mockResolvedValue({ data: { ok: true } })
  putMock.mockReset()
  pushMock.mockReset()
  replaceMock.mockReset()

  getMock.mockImplementation((url: string) => {
    if (url.startsWith('/patrol-routes')) {
      return Promise.resolve({ data: sampleRoutesPayload })
    }
    return Promise.resolve({ data: {} })
  })
})

describe('R002 Patrol Route Geometry & Smart Assist', () => {
  it('registers all 52 geo-aligned parking slots with safe lane stop poses', () => {
    expect(R002_PARKING_52_ATLAS).toHaveLength(52)
    expect(R002_PARKING_52_ATLAS[0].code).toBe('01')
    expect(R002_PARKING_52_ATLAS[51].code).toBe('52')
    // Slot 01 lane stop y is around 0.0m while slot center y is around -6.6m (safe in aisle, not inside parked car)
    expect(Math.abs(R002_PARKING_52_ATLAS[0].navY - R002_PARKING_52_ATLAS[0].slot.center_y)).toBeGreaterThan(4.5)
  })

  it('detects cross-courtyard sharp corner spans and inserts corridor turn anchors automatically', () => {
    const s05 = R002_PARKING_52_ATLAS[4] // bottom row
    const s30 = R002_PARKING_52_ATLAS[29] // right convex branch
    const s50 = R002_PARKING_52_ATLAS[49] // top row
    const raw = [
      { name: '车位05', x: s05.navX, y: s05.navY, yaw: 0, dwell_s: 0 },
      { name: '车位30', x: s30.navX, y: s30.navY, yaw: 0, dwell_s: 0 },
      { name: '车位50', x: s50.navX, y: s50.navY, yaw: 3.12, dwell_s: 0 },
    ]
    const issues = detectSharpCornerSpans(raw)
    expect(issues.length).toBeGreaterThanOrEqual(2)

    const fixed = smartInsertCornerGuides(raw)
    expect(fixed.insertedCount).toBeGreaterThanOrEqual(3)
    expect(detectSharpCornerSpans(fixed.waypoints)).toHaveLength(0)
  })

  it('thins dense collinear points along straight aisles while preserving dwell points and endpoints', () => {
    const bottomTen = R002_PARKING_52_ATLAS.slice(0, 10).map((e, i) => ({
      name: `车位${e.code}`,
      x: e.navX,
      y: e.navY,
      yaw: e.navYaw,
      dwell_s: i === 4 ? 10 : 0, // slot 05 has explicit dwell -> must never be removed
    }))
    const thinned = smartThinStraightWaypoints(bottomTen)
    expect(thinned.removedCount).toBeGreaterThan(0)
    expect(thinned.waypoints[0].name).toBe('车位01')
    expect(thinned.waypoints[thinned.waypoints.length - 1].name).toBe('车位10')
    expect(thinned.waypoints.some((w) => w.name === '车位05')).toBe(true)
  })

  it('computes arrival tangent yaws matching patrol_resume.py build_goals()', () => {
    const res = recomputePatrolTangentYaws(
      [
        { x: 0, y: 0, yaw: 0 },
        { x: 10, y: 0, yaw: 0 },
        { x: 10, y: 10, yaw: -1.57 },
      ],
      true,
    )
    expect(res[0].yaw).toBeCloseTo(0, 3)
    expect(res[1].yaw).toBeCloseTo(0, 3) // arrival tangent from (0,0)->(10,0)
    expect(res[2].yaw).toBeCloseTo(-1.57, 3) // keeps final stop yaw
  })
})

describe('Admin Safety & Video Sync (1-click E-Stop & Front/Rear LiDAR Depth)', () => {
  it('triggers software E-Stop immediately on single click (ISO 13850) and switches to hold-to-reset when active', async () => {
    const dock = mount(OperationsCommandDock, {
      props: {
        busy: '',
        reason: '',
        estopActive: false,
        vehicleState: 'IDLE',
        atWaitingArea: false,
        resumeOptions: {
          canContinuePatrol: false,
          canReturnWaiting: false,
          atWaitingArea: false,
          interruptedKind: null,
        },
        patrolReady: true,
        returnReady: true,
        stopReady: true,
        estopReady: true,
        resetEstopReady: true,
      },
      global: {
        stubs: {
          't-button': {
            props: ['disabled', 'loading'],
            template: '<button :disabled="disabled || loading"><slot /></button>',
          },
        },
      },
    })
    const btn = dock.find('button.hold-estop')
    expect(btn.text()).toContain('紧急停止')
    await btn.trigger('click')
    expect(dock.emitted('estop')).toHaveLength(1)

    await dock.setProps({ estopActive: true })
    expect(btn.text()).toContain('解除急停')
    await btn.trigger('click')
    // Single click must NOT reset E-Stop (requires 0.8s hold)
    expect(dock.emitted('resetEstop')).toBeUndefined()
  })

  it('supports switching between Front LiDAR Depth, Rear LiDAR Depth, and Thermal in VideoSurveillancePanel', async () => {
    postMock.mockResolvedValue({ data: { ok: true } })
    const panel = mount(VideoSurveillancePanel, {
      props: {
        streams: [
          {
            id: 'stream-depth',
            robot_id: 'rob-2',
            camera_type: 'depth_lidar',
            stream_name: 'r002-depth',
            playback_url: '/media/whep/depth',
            status: 'ONLINE',
          } as any,
          {
            id: 'stream-thermal',
            robot_id: 'rob-2',
            camera_type: 'roof_thermal',
            stream_name: 'r002-thermal',
            playback_url: '/media/whep/thermal',
            status: 'ONLINE',
          } as any,
        ],
      },
      global: {
        stubs: {
          VideoCard: {
            props: ['title', 'stream'],
            emits: ['connectRequest'],
            template:
              '<div class="stub-vcard" @click="$emit(\'connectRequest\', stream?.id)">{{ title }}</div>',
          },
        },
      },
    })
    expect(panel.text()).toContain('前雷达深度图')
    // Simulate user connecting the depth stream, then switching to Rear depth
    await panel.findAll('.stub-vcard')[1].trigger('click')
    await panel.find('[data-testid="video-switch-depth-rear"]').trigger('click')
    expect(panel.text()).toContain('后雷达深度图')
    expect(postMock).toHaveBeenCalledWith(
      '/media/streams/stream-depth/demand',
      expect.objectContaining({ enabled: true, view: 'rear' }),
    )
  })
})

describe('Redesigned ParkingView & PatrolRouteStudio', () => {
  it('renders ParkingView 52-slot geo-registered atlas, filters by zone, and gates test navigation until vehicle started', async () => {
    const wrapper = mount(ParkingView, {
      global: {
        stubs: {
          RouterLink: { props: ['to'], template: '<a><slot /></a>' },
        },
      },
    })
    await flushPromises()
    expect(wrapper.find('[data-testid="parking-atlas-map"]').exists()).toBe(true)
    expect(wrapper.findAll('.pa-slot-group')).toHaveLength(52)
    // Vehicle is not started -> test navigate button is disabled with clear explanation
    const navBtn = wrapper.find('[data-testid="parking-test-navigate-btn"]')
    expect(navBtn.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('需先启动车辆后才可定点前往测试')

    // Search for slot 49
    await wrapper.find('[data-testid="parking-slot-search"]').setValue('49')
    expect(wrapper.find('[data-testid="parking-slot-list"]').text()).toContain('49')
  })

  it('allows creating a visual patrol route by clicking slots, auto-fixing corners, batch-deleting, and saving', async () => {
    putMock.mockResolvedValue({
      data: {
        ...sampleRoutesPayload.routes[0],
        waypoint_count: 4,
        total_length_m: 145.0,
      },
    })
    const studio = mount(PatrolRouteStudio, {
      global: {
        stubs: {
          EditorRemoteTeachDrawer: true,
        },
      },
    })
    await flushPromises()
    expect(studio.find('[data-testid="prs-route-list"]').text()).toContain('全园区巡检路线 1')

    // Append slot 04 and slot 31 -> triggers cross-courtyard corner warning
    await studio.find('[data-testid="prs-clear-all-btn"]').trigger('click')
    await studio.find('[data-testid="prs-slot-04"]').trigger('click')
    await studio.find('[data-testid="prs-slot-31"]').trigger('click')
    expect(studio.find('[data-testid="prs-corner-alert"]').exists()).toBe(true)

    // 1-click smart corner fix resolves the cross-courtyard warning
    await studio.find('[data-testid="prs-smart-corner-btn"]').trigger('click')
    expect(studio.find('[data-testid="prs-corner-alert"]').exists()).toBe(false)

    // Save route & permissions
    await studio.find('[data-testid="prs-save-route-btn"]').trigger('click')
    await flushPromises()
    expect(putMock).toHaveBeenCalledTimes(1)
  })

  it('supports 4 independent video sources so RGB + Front Depth + Rear Depth show simultaneously without swapping or closing Front Depth', async () => {
    const op = mount(OperatorWorkstation, {
      props: {
        robot: {
          id: 'rob-2',
          vehicle_id: 'firebot-vehicle-02',
          online_state: 'ONLINE',
          robot_status: { vehicle_started: true },
        } as any,
        siteName: '园区停车场',
        sceneView: null,
        poseState: { kind: 'UNKNOWN' } as any,
        streams: [
          {
            id: 's1',
            stream_id: 'firebot-vehicle-02-roof_rgb',
            robot_id: 'rob-2',
            camera_type: 'roof_rgb',
            playback_url: '/media/firebot-vehicle-02-roof_rgb/whep',
            status: 'LIVE',
          } as any,
          {
            id: 's2',
            stream_id: 'firebot-vehicle-02-depth_lidar',
            robot_id: 'rob-2',
            camera_type: 'depth_lidar',
            playback_url: '/media/firebot-vehicle-02-depth_lidar/whep',
            status: 'LIVE',
          } as any,
          {
            id: 's3',
            stream_id: 'firebot-vehicle-02-depth_lidar_rear',
            robot_id: 'rob-2',
            camera_type: 'depth_lidar_rear',
            playback_url: '/media/firebot-vehicle-02-depth_lidar_rear/whep',
            status: 'LIVE',
          } as any,
          {
            id: 's4',
            stream_id: 'firebot-vehicle-02-roof_thermal',
            robot_id: 'rob-2',
            camera_type: 'roof_thermal',
            playback_url: '/media/firebot-vehicle-02-roof_thermal/whep',
            status: 'LIVE',
          } as any,
        ],
        alarms: [],
        tasks: [],
        activeTask: null,
        selectedSlotCode: '01',
        actionState: () => ({ allowed: true, reasons: [], labels: [] }),
        motionFrozen: false,
        notice: '',
      },
      global: {
        stubs: {
          VideoCard: {
            props: ['title'],
            template: '<div class="stub-op-vcard">{{ title }}</div>',
          },
          SceneMapCanvas: true,
          ManualControl: true,
        },
      },
    })
    await flushPromises()

    // 1. Enable Front LiDAR depth in topRight
    await op.find('[data-testid="op-video-enable-topRight"]').trigger('click')
    expect(op.find('[data-testid="op-video-slot-topRight"]').text()).toContain('前雷达深度图')
    expect(op.find('[data-testid="op-video-active-count"]').text()).toContain('2/4')

    // 2. Click 后深 in bottomRight (previously Thermal) -> topRight MUST stay 前雷达深度图 and stay open!
    await op.find('[data-testid="op-slot-bottomRight-depth_rear"]').trigger('click')
    expect(op.find('[data-testid="op-video-slot-topRight"]').text()).toContain('前雷达深度图')
    expect(op.find('[data-testid="op-video-slot-bottomRight"]').text()).toContain('后雷达深度图')
    expect(op.find('[data-testid="op-video-disable-topRight"]').exists()).toBe(true)

    // 3. Enable Rear LiDAR depth in bottomRight -> RGB + Front Depth + Rear Depth all live simultaneously (3/4)
    await op.find('[data-testid="op-video-enable-bottomRight"]').trigger('click')
    expect(op.find('[data-testid="op-video-active-count"]').text()).toContain('3/4')
    expect(postMock).toHaveBeenCalledWith(
      '/media/streams/firebot-vehicle-02-depth_lidar_rear/demand',
      expect.objectContaining({ enabled: true, view: 'rear' }),
    )
  })
})
