import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import OperatorWorkstation from '@/components/monitor/OperatorWorkstation.vue'
import SituationBanner from '@/components/monitor/SituationBanner.vue'
import { reasonCodeLabel } from '@/lib/ui-labels'
import type { RobotState } from '@/types'

vi.mock('@/lib/ui-audit', () => ({
  trackUiClick: vi.fn(),
}))

function baseRobot(overrides: Partial<RobotState> = {}): RobotState {
  return {
    id: 'r2',
    vehicle_id: 'firebot-vehicle-02',
    name: '灭火车 R002',
    online_state: 'ONLINE',
    supported_commands: ['patrol_start', 'emergency_stop', 'manual_control'],
    robot_status: {},
    ...overrides,
  }
}

function mountOperator(robot: RobotState) {
  return mount(OperatorWorkstation, {
    props: {
      robot,
      siteName: '园区停车场',
      sceneView: null,
      poseState: 'UNKNOWN',
      streams: [],
      alarms: [],
      tasks: [],
      activeTask: null,
      selectedSlotCode: '01',
      actionState: () => ({ allowed: true, reasons: [], labels: [] }),
      manualAllowed: true,
      motionFrozen: false,
      notice: '',
    },
    global: {
      stubs: {
        SceneMapCanvas: true,
        VideoCard: true,
        ManualControl: true,
        StateChip: true,
      },
    },
  })
}

describe('Obstacle distance & live sensor warning banners', () => {
  it('pops up obstacle distance warning immediately when path_obstacle_distance is finite (even without obstacle_takeover)', async () => {
    const wrapper = mountOperator(
      baseRobot({
        robot_status: {
          path_obstacle_distance: 3.45,
          path_stop_state: false,
          obstacle_takeover: false,
        },
      }),
    )

    const banner = wrapper.find('[data-testid="op-reserved-alarm-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('有障碍阻挡')
    expect(banner.text()).toContain('3.45 m')
    expect(wrapper.find('[data-testid="op-obstacle-distance-pill"]').text()).toContain('3.45 m')
  })

  it('escalates from 有障碍阻挡 to 长时间阻挡，请求接管 and resets dismiss state after obstacle clears', async () => {
    const wrapper = mountOperator(
      baseRobot({
        robot_status: {
          path_obstacle_distance: 1.42,
          path_stop_state: true,
          obstacle_takeover: false,
        },
      }),
    )

    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('有障碍阻挡')
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('1.42 m')

    // Sustained obstruction -> takeover escalation
    await wrapper.setProps({
      robot: baseRobot({
        robot_status: {
          path_obstacle_distance: 1.42,
          path_stop_state: true,
          obstacle_takeover: true,
        },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('长时间阻挡，请求接管')

    // User temporarily dismisses banner
    await wrapper.find('.op-alarm-act.ghost').trigger('click')
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').exists()).toBe(false)

    // Obstacle clears -> dismiss state must auto-reset
    await wrapper.setProps({
      robot: baseRobot({
        robot_status: {
          path_obstacle_distance: null,
          path_stop_state: false,
          obstacle_takeover: false,
        },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-obstacle-distance-pill"]').exists()).toBe(false)

    // Next obstacle appears -> banner MUST pop up again
    await wrapper.setProps({
      robot: baseRobot({
        robot_status: {
          path_obstacle_distance: 1.18,
          path_stop_state: true,
          obstacle_takeover: false,
        },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('1.18 m')
  })

  it('pops up live smoke and thermal high-temp warnings in OperatorWorkstation', async () => {
    const wrapper = mountOperator(
      baseRobot({
        smog_status: { raw_value: 520, percentage: 5.2, alarm: true },
        robot_status: { thermal_max_temp: 78.4 },
      }),
    )

    const banner = wrapper.find('[data-testid="op-reserved-alarm-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('烟雾火警')

    await wrapper.setProps({
      robot: baseRobot({
        smog_status: { raw_value: 10, percentage: 0.1, alarm: false },
        robot_status: { thermal_max_temp: 78.4 },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('高温预警')
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('78.4 °C')
  })

  it('renders live obstacle distance warning in Admin SituationBanner', () => {
    const wrapper = mount(SituationBanner, {
      props: {
        state: 'NORMAL',
        liveWarning: {
          severity: 'danger',
          badge: '遇障停车',
          title: '前方 1.65 m 检测到障碍物，已自动制动停车',
          detail: '最近障碍距离 1.65 m · 走廊监测 6.0 m / ±0.75 m',
        },
      },
    })
    const el = wrapper.find('[data-testid="admin-live-warning-banner"]')
    expect(el.exists()).toBe(true)
    expect(el.text()).toContain('遇障停车')
    expect(el.text()).toContain('1.65 m')
  })

  it('shows real-time chassis mode (待读取 / ROS自动 / 手动 (遥控接管)) and alerts on physical RC takeover', async () => {
    const wrapper = mountOperator(baseRobot({ robot_status: {} }))
    expect(wrapper.find('[data-testid="op-chassis-mode-badge"]').text()).toContain('待读取')

    await wrapper.setProps({
      robot: baseRobot({
        robot_status: { chassis_mode: 3, chassis_mode_rc_override: false },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-chassis-mode-badge"]').text()).toContain('ROS自动')

    // Hardware RC controller forces manual mode
    await wrapper.setProps({
      robot: baseRobot({
        robot_status: { chassis_mode: 0, chassis_mode_rc_override: true },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-chassis-mode-badge"]').text()).toContain('手动 (遥控接管)')
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('遥控接管')

    // Footer legend is placed outside the map canvas in the bottom footer bar
    const footerLegend = wrapper.find('[data-testid="op-map-footer-legend"]')
    expect(footerLegend.exists()).toBe(true)
    expect(footerLegend.text()).toContain('巡检')
    expect(footerLegend.text()).toContain('车位')
  })

  it('displays command receipt strip and ROS gateway connection status in OperatorWorkstation', async () => {
    const wrapper = mountOperator(
      baseRobot({
        robot_status: { rosbridge_connected: true },
      }),
    )
    expect(wrapper.find('[data-testid="op-ros-gateway-chip"]').text()).toContain('已连接')
    expect(wrapper.find('[data-testid="op-command-receipt"]').exists()).toBe(false)

    await wrapper.setProps({
      commandReceipt: {
        commandId: 'C20261217040000-11223344',
        action: 'start_vehicle',
        label: '启动车辆',
        status: 'ACCEPTED',
        message: '底盘与导航已启动，已播报「车辆已启动」',
        at: '12:08:10',
      },
    })
    await nextTick()
    const receipt = wrapper.find('[data-testid="op-command-receipt"]')
    expect(receipt.exists()).toBe(true)
    expect(receipt.classes()).toContain('op-inline-receipt')
    expect(receipt.text()).toContain('启动车辆')
    expect(receipt.text()).toContain('车辆已启动')
    expect(reasonCodeLabel('BRIDGE_ADAPTER_NOT_CONNECTED')).toContain('ROS 网关未连接')

    // Press-and-hold PTT button & spot return button next to stop target
    expect(wrapper.find('[data-testid="op-ptt-btn"]').text()).toContain('按住说话')
    const returnBtn = wrapper.find('[data-testid="op-spot-return"]')
    expect(returnBtn.exists()).toBe(true)
    await returnBtn.trigger('click')
    expect(wrapper.emitted('spotReturn')).toBeTruthy()
  })

  it('shows video-wall obstacle badge even when vehicle has no active task and escalates to takeover', async () => {
    const wrapper = mountOperator(
      baseRobot({
        robot_status: {
          path_obstacle_distance: 2.35,
          path_stop_state: false,
          obstacle_takeover: false,
        },
      }),
    )
    const badge = wrapper.find('[data-testid="op-video-obstacle-warn"]')
    expect(badge.exists()).toBe(true)
    expect(badge.text()).toContain('有障碍阻挡')
    expect(badge.text()).toContain('2.35 m')

    await wrapper.setProps({
      robot: baseRobot({
        robot_status: {
          path_obstacle_distance: 1.1,
          path_stop_state: true,
          obstacle_takeover: true,
        },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-video-obstacle-warn"]').text()).toContain('长时间阻挡，请求接管')
  })

  it('displays rear obstacle warning banner, map pill, video badge, and combined front+rear warnings', async () => {
    const wrapper = mountOperator(
      baseRobot({
        robot_status: {
          rear_obstacle_distance: 3.15,
        },
      }),
    )

    const banner = wrapper.find('[data-testid="op-reserved-alarm-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('后方障碍')
    expect(banner.text()).toContain('3.15 m')
    expect(wrapper.find('[data-testid="op-rear-obstacle-distance-pill"]').text()).toContain('3.15 m')
    expect(wrapper.find('[data-testid="op-video-rear-obstacle-warn"]').text()).toContain('3.15 m')

    // Combined front + rear obstacles
    await wrapper.setProps({
      robot: baseRobot({
        robot_status: {
          path_obstacle_distance: 1.85,
          rear_obstacle_distance: 1.4,
          path_stop_state: true,
        },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('前后方均有障碍')
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('1.85 m')
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').text()).toContain('1.40 m')
    expect(wrapper.find('[data-testid="op-obstacle-distance-pill"]').text()).toContain('1.85 m')
    expect(wrapper.find('[data-testid="op-rear-obstacle-distance-pill"]').text()).toContain('1.40 m')

    // Clear both -> pills & banner vanish
    await wrapper.setProps({
      robot: baseRobot({
        robot_status: {
          path_obstacle_distance: null,
          rear_obstacle_distance: null,
          path_stop_state: false,
        },
      }),
    })
    await nextTick()
    expect(wrapper.find('[data-testid="op-rear-obstacle-distance-pill"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-video-rear-obstacle-warn"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-reserved-alarm-banner"]').exists()).toBe(false)
  })

  it('clears previous voice text on new press-and-hold PTT and never repeats stale speech', async () => {
    const mockGetUserMedia = vi.fn().mockResolvedValue({
      getTracks: () => [{ stop: vi.fn() }],
    })
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: mockGetUserMedia,
        enumerateDevices: vi.fn().mockResolvedValue([]),
      },
    })
    const recInstances: Array<{
      onresult: ((e: unknown) => void) | null
      onerror: ((e: unknown) => void) | null
      onend: (() => void) | null
      start: () => void
      stop: () => void
      abort: () => void
    }> = []
    class FakeRecognition {
      lang = 'zh-CN'
      continuous = true
      interimResults = true
      onresult: ((e: unknown) => void) | null = null
      onerror: ((e: unknown) => void) | null = null
      onend: (() => void) | null = null
      start = vi.fn()
      stop = vi.fn(() => {
        this.onend?.()
      })
      abort = vi.fn()
      constructor() {
        recInstances.push(this)
      }
    }
    ;(window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition = FakeRecognition

    const wrapper = mountOperator(baseRobot())
    const pttBtn = wrapper.find('[data-testid="op-ptt-btn"]')
    const input = wrapper.find('[data-testid="op-voice-input"]')

    // 1st hold: recognizes "前方让行"
    await pttBtn.trigger('pointerdown', { pointerId: 1 })
    await Promise.resolve()
    await nextTick()
    expect(recInstances.length).toBe(1)
    recInstances[0].onresult?.({
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: '前方让行' } }],
    })
    await nextTick()
    await pttBtn.trigger('pointerup', { pointerId: 1 })
    await nextTick()
    expect(wrapper.emitted('voiceSpeak')).toHaveLength(1)
    expect(wrapper.emitted('voiceSpeak')?.[0]).toEqual([{ text: '前方让行', loop: false }])
    expect((input.element as HTMLInputElement).value).toBe('前方让行')

    // 2nd hold: immediately clears previous text; if nothing recognized, MUST NOT repeat "前方让行"
    await pttBtn.trigger('pointerdown', { pointerId: 2 })
    await Promise.resolve()
    await nextTick()
    expect((input.element as HTMLInputElement).value).toBe('')
    await pttBtn.trigger('pointerup', { pointerId: 2 })
    await nextTick()
    expect(wrapper.emitted('voiceSpeak')).toHaveLength(1)

    delete (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition
  })
})
