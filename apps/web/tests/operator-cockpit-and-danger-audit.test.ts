import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, nextTick } from 'vue'
import DangerousActionModal from '@/components/DangerousActionModal.vue'
import OperatorWorkstation from '@/components/monitor/OperatorWorkstation.vue'
import { confirmDangerousAction } from '@/composables/useDangerousAction'

const { postMock } = vi.hoisted(() => ({ postMock: vi.fn().mockResolvedValue({ data: { id: 'a1' } }) }))

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: {
    get: vi.fn().mockResolvedValue({ data: [] }),
    post: postMock,
  },
}))

const mountedWrappers: Array<{ unmount: () => void }> = []

beforeEach(() => {
  setActivePinia(createPinia())
  postMock.mockClear()
  window.sessionStorage.clear()
})

afterEach(() => {
  while (mountedWrappers.length) {
    mountedWrappers.pop()?.unmount()
  }
  document.body.innerHTML = ''
})

describe('DangerousActionModal & OperatorWorkstation', () => {
  it('requires safety check for critical ops and logs CANCELLED vs CONFIRMED to ui-events', async () => {
    mountedWrappers.push(mount(DangerousActionModal, { attachTo: document.body }))

    // 1) Critical action cancelled
    const p1 = confirmDangerousAction({
      action: 'FIRE_BLANKET_DEPLOY',
      title: '高危确认：展开防火布',
      riskLevel: 'CRITICAL',
      label: '展开防火布',
      robotId: 'firebot-vehicle-02',
      consequences: ['机械展开风险'],
      requireSafetyCheck: true,
    })
    await nextTick()

    const confirmBtn1 = document.body.querySelector('[data-testid="danger-confirm-btn"]') as HTMLButtonElement
    expect(confirmBtn1).toBeTruthy()
    expect(confirmBtn1.disabled).toBe(true)

    const cancelBtn = document.body.querySelector('[data-testid="danger-cancel-btn"]') as HTMLButtonElement
    cancelBtn.click()
    const out1 = await p1
    expect(out1.confirmed).toBe(false)
    expect(postMock).toHaveBeenCalledWith(
      '/history/ui-events',
      expect.objectContaining({
        action: 'FIRE_BLANKET_DEPLOY',
        risk_level: 'CRITICAL',
        confirmation_state: 'CANCELLED',
        result: 'CANCELLED',
      }),
    )

    // 2) Critical action confirmed after safety checkbox
    postMock.mockClear()
    const p2 = confirmDangerousAction({
      action: 'SHUTDOWN_VEHICLE',
      title: '高危确认：关闭智能车',
      riskLevel: 'CRITICAL',
      label: '关闭智能车',
      robotId: 'firebot-vehicle-02',
      consequences: ['中断在线服务'],
      requireSafetyCheck: true,
    })
    await nextTick()

    const checkbox = document.body.querySelector('[data-testid="danger-safety-check"] input') as HTMLInputElement
    checkbox.checked = true
    checkbox.dispatchEvent(new Event('change'))
    await nextTick()

    const confirmBtn2 = document.body.querySelector('[data-testid="danger-confirm-btn"]') as HTMLButtonElement
    expect(confirmBtn2.disabled).toBe(false)
    confirmBtn2.click()
    const out2 = await p2
    expect(out2.confirmed).toBe(true)
    expect(postMock).toHaveBeenCalledWith(
      '/history/ui-events',
      expect.objectContaining({
        action: 'SHUTDOWN_VEHICLE',
        risk_level: 'CRITICAL',
        confirmation_state: 'CONFIRMED',
        result: 'SUCCESS',
      }),
    )
  })

  it('renders single-screen operator cockpit, locks manual/mechanisms until started, and confirms once on entry', async () => {
    const startedRobot = {
      id: 'r2',
      vehicle_id: 'firebot-vehicle-02',
      name: '灭火车 R002',
      online_state: 'ONLINE',
      supported_commands: ['patrol_start', 'emergency_stop', 'manual_control', 'mechanism_regs', 'fire_shield_open'],
      robot_status: { vehicle_started: true, chassis_mode: 3, rear_obstacle_distance: 2.8 },
    }
    const Host = defineComponent({
      components: { OperatorWorkstation, DangerousActionModal },
      data() {
        return {
          slotCode: '01',
          deployedCount: 0,
          mechCalls: [] as Array<{ label: string; regs: Array<[number, number]> }>,
          robotObj: null as Record<string, unknown> | null,
        }
      },
      methods: {
        actionState() {
          return { allowed: true, reasons: [], labels: [] }
        },
        onMechRegs(payload: { label: string; regs: Array<[number, number]> }) {
          this.mechCalls.push(payload)
        },
      },
      template: `
        <div>
          <OperatorWorkstation
            v-model:selected-slot-code="slotCode"
            :robot="robotObj"
            site-name="园区停车场"
            :scene-view="null"
            pose-state="UNKNOWN"
            :streams="[]"
            :alarms="[]"
            :tasks="[]"
            :active-task="null"
            :action-state="actionState"
            :motion-frozen="false"
            notice=""
            @fire-blanket-deploy="deployedCount++"
            @mechanism-regs="onMechRegs"
          />
          <DangerousActionModal />
        </div>
      `,
    })

    const wrapper = mount(Host, {
      attachTo: document.body,
      global: { stubs: { 't-button': true } },
    })
    mountedWrappers.push(wrapper)
    await flushPromises()

    expect(wrapper.find('[data-testid="operator-cockpit"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-ptt-btn"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-testid="op-slot-select"] option').length).toBe(52)
    expect(wrapper.text()).not.toContain('避障方式')
    expect(wrapper.text()).not.toContain('实际场景')
    expect(wrapper.text()).not.toContain('全操作审计留存中')
    // Internal map code & resolution / beautified status badges are hidden in user UI
    expect(wrapper.find('[data-testid="op-map-code-res"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('OUTDOOR_2D')
    expect(wrapper.text()).not.toContain('美化底图就绪')

    // Before vehicle is started: manual control, mechanism details, and shield controls are disabled
    expect((wrapper.find('[data-testid="op-left-tab-manual"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-left-tab-mechanisms"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-open-manual-btn"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-device-details-btn"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-blanket-deploy"]').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-testid="op-blanket-retract"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="operator-task-card"] [data-testid="op-live-task-badge"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-video-preset-rgb-dual-depth"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-video-reset-layout"]').exists()).toBe(false)

    // Online but NOT started -> still disabled
    ;(wrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: { vehicle_started: false },
    }
    await nextTick()
    expect(wrapper.find('[data-testid="op-vehicle-started-badge"]').text()).toContain('未启动')
    expect((wrapper.find('[data-testid="op-left-tab-manual"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-left-tab-mechanisms"]').element as HTMLButtonElement).disabled).toBe(true)

    // Online but STARTING -> still locked (no button flashing mid-startup)
    ;(wrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: { vehicle_started: false, vehicle_starting: true },
    }
    await nextTick()
    expect(wrapper.find('[data-testid="op-vehicle-started-badge"]').text()).toContain('启动中')
    expect(wrapper.find('[data-testid="op-start-vehicle"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-shutdown-vehicle"]').exists()).toBe(false)
    expect((wrapper.find('[data-testid="op-left-tab-manual"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-left-tab-mechanisms"]').element as HTMLButtonElement).disabled).toBe(true)

    // Start vehicle completed -> controls unlock, merged power button becomes 关闭车辆, live task renders
    ;(wrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: {
        ...(startedRobot.robot_status as Record<string, unknown>),
        current_task_state: 'PATROL',
        current_task_label: '巡检中 · 路线 2（第 3/8 点）',
        current_task_detail: '正在沿路线 2自主巡检（第 3/8 点）',
      },
    }
    await nextTick()
    expect(wrapper.find('[data-testid="op-vehicle-started-badge"]').text()).toContain('已启动')
    expect(wrapper.find('[data-testid="op-shutdown-vehicle"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-start-vehicle"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-stop-all-tasks"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-deck-mode-auto"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-deck-mode-manual"]').exists()).toBe(false)
    expect((wrapper.find('[data-testid="op-open-manual-btn"]').element as HTMLButtonElement).disabled).toBe(false)
    expect((wrapper.find('[data-testid="op-device-details-btn"]').element as HTMLButtonElement).disabled).toBe(false)
    expect(wrapper.find('[data-testid="op-live-task-badge"]').text()).toContain('巡检中 · 路线 2（第 3/8 点）')
    expect((wrapper.find('[data-testid="op-left-tab-manual"]').element as HTMLButtonElement).disabled).toBe(false)
    expect((wrapper.find('[data-testid="op-left-tab-mechanisms"]').element as HTMLButtonElement).disabled).toBe(false)

    // ISO 13850: 1-click E-Stop triggers immediately with NO modal and switches to 解除急停
    expect(wrapper.find('[data-testid="op-estop-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-reset-estop-btn"]').exists()).toBe(false)
    await wrapper.find('[data-testid="op-estop-btn"]').trigger('click')
    await nextTick()
    expect(document.body.querySelector('[data-testid="dangerous-action-modal"]')).toBeNull()
    expect(wrapper.find('[data-testid="op-reset-estop-btn"]').exists()).toBe(true)
    // Clicking 解除急停 opens safety check modal (cancelled here to restore state cleanly)
    await wrapper.find('[data-testid="op-reset-estop-btn"]').trigger('click')
    await nextTick()
    expect(document.body.querySelector('[data-testid="dangerous-action-modal"]')).toBeTruthy()
    ;(document.body.querySelector('[data-testid="danger-cancel-btn"]') as HTMLButtonElement).click()
    await flushPromises()

    // Clicking quick fire blanket opens modal with new unfold order (door + winch In8 -> lift In1 -> frame In16)
    await wrapper.find('[data-testid="op-blanket-deploy"]').trigger('click')
    await nextTick()
    const deployModal = document.body.querySelector('[data-testid="dangerous-action-modal"]')
    expect(deployModal).toBeTruthy()
    expect(deployModal?.textContent).toContain('左右门开(6s)+钢丝绳放(In8)')
    ;(document.body.querySelector('[data-testid="danger-cancel-btn"]') as HTMLButtonElement).click()
    await flushPromises()
    expect((wrapper.vm as unknown as { deployedCount: number }).deployedCount).toBe(0)

    // Video wall defaults to 1+2 layout: RGB + Front Depth + Rear Depth (ONLY RGB auto-streaming on boot)
    expect(wrapper.find('[data-testid="op-video-active-count"]').text()).toContain('1/4')
    expect(wrapper.find('[data-testid="op-video-standby-primary"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-video-standby-topRight"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-video-standby-bottomRight"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-slot-primary-roof_rgb"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="op-slot-topRight-depth_front"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="op-slot-bottomRight-depth_rear"]').classes()).toContain('active')

    // Switching depth view to rear swaps topRight & bottomRight cleanly
    await wrapper.find('[data-testid="op-slot-topRight-depth_rear"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="op-slot-topRight-depth_rear"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="op-video-slot-topRight"]').text()).toContain('后雷达深度图')

    // On-demand enable and disable of depth stream updates active count & logs audit
    await wrapper.find('[data-testid="op-video-enable-topRight"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="op-video-active-count"]').text()).toContain('2/4')
    expect(wrapper.find('[data-testid="op-video-standby-topRight"]').exists()).toBe(false)
    await wrapper.find('[data-testid="op-video-disable-topRight"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="op-video-active-count"]').text()).toContain('1/4')

    // Swapping sensors across slots works cleanly
    await wrapper.find('[data-testid="op-slot-primary-roof_thermal"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="op-slot-primary-roof_thermal"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="op-slot-topRight-depth_rear"]').classes()).toContain('active')

    // Scheme A Voice-to-Text TTS input + speak + stop
    const voiceInput = wrapper.find('[data-testid="op-voice-input"]')
    await voiceInput.setValue('前方消防通道请立即让行')
    await wrapper.find('[data-testid="op-voice-send-btn"]').trigger('click')
    await nextTick()
    expect(postMock).toHaveBeenCalledWith(
      '/history/ui-events',
      expect.objectContaining({ action: 'VOICE_SPEAK' }),
    )
    await wrapper.find('[data-testid="op-voice-stop-btn"]').trigger('click')
    await nextTick()
    expect(postMock).toHaveBeenCalledWith(
      '/history/ui-events',
      expect.objectContaining({ action: 'VOICE_STOP' }),
    )

    // Clicking manual button requires ONE confirmation modal before entering manual pad
    await wrapper.find('[data-testid="op-open-manual-btn"]').trigger('click')
    await nextTick()
    expect(document.body.querySelector('[data-testid="dangerous-action-modal"]')).toBeTruthy()
    expect(wrapper.find('[data-testid="op-manual-live-pad"]').exists()).toBe(false)
    ;(document.body.querySelector('[data-testid="danger-confirm-btn"]') as HTMLButtonElement).click()
    await flushPromises()
    expect(wrapper.find('[data-testid="operator-task-card"] [data-testid="op-manual-live-pad"]').exists()).toBe(true)
    // Entering manual control automatically switches layout to RGB + Front Depth + Rear Depth and opens all 3 streams
    expect(wrapper.find('[data-testid="op-video-active-count"]').text()).toContain('3/4')
    expect(wrapper.find('[data-testid="op-slot-primary-roof_rgb"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="op-slot-topRight-depth_front"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="op-slot-bottomRight-depth_rear"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="manual-dir-strafe-left"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="manual-dir-strafe-right"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="manual-dir-rotate-left"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="manual-dir-rotate-right"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-manual-current-mode"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-deck-mode-auto"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-deck-mode-manual"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="operator-console-card"] [data-testid="op-open-manual-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="operator-console-card"] [data-testid="op-device-details-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="operator-console-card"] [data-testid="op-start-patrol"]').exists()).toBe(true)
    expect(postMock).toHaveBeenCalledWith(
      '/history/ui-events',
      expect.objectContaining({
        action: 'OPEN_MANUAL_CONTROL',
      }),
    )
    await wrapper.find('[data-testid="op-manual-back-btn"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="op-manual-live-pad"]').exists()).toBe(false)

    // Opening mechanism details requires ONE confirmation modal; inside it, mechanism actions run directly without re-prompting
    await wrapper.find('[data-testid="op-left-tab-mechanisms"]').trigger('click')
    await nextTick()
    expect(document.body.querySelector('[data-testid="dangerous-action-modal"]')).toBeTruthy()
    expect(wrapper.find('[data-testid="op-device-details-panel"]').exists()).toBe(false)
    ;(document.body.querySelector('[data-testid="danger-confirm-btn"]') as HTMLButtonElement).click()
    await flushPromises()

    expect(wrapper.find('[data-testid="operator-task-card"] [data-testid="op-device-details-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-device-details-panel"]').text()).toContain('左右门开(6s)+钢丝绳放(In8)')
    expect(wrapper.find('[data-testid="op-mech-motion-interlock-badge"]').exists()).toBe(true)
    // Mechanism interlock disables all vehicle movement buttons while operating mechanisms
    expect((wrapper.find('[data-testid="op-start-patrol"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-resume-patrol"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-return-home"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-goto-slot"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="op-spot-return"]').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-fire-shield"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-shield-retract"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="op-mech-lift"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-winch"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-doors"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-frame"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-water_valve"]').exists()).toBe(true)

    // Water valve displays 水阀关 / 水阀开 (never 水阀状态), and moving mechanism displays real action (伸出中 / 上升中)
    expect(wrapper.find('[data-testid="op-mech-state-water_valve"]').text()).toContain('水阀关')
    expect(wrapper.find('[data-testid="op-mech-water_valve"]').text()).not.toContain('水阀状态')
    ;(wrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      x: 12.34,
      y: -5.67,
      theta: Math.PI / 2,
      robot_status: {
        vehicle_started: true,
        io_inputs_4x404: 0x0000,
        water_valve_open: true,
        active_mechanism_groups: { frame: '伸出中', door: '开门中' },
      },
    }
    await nextTick()
    expect(wrapper.find('[data-testid="op-map-coords"]').text()).toContain('偏航 90.0°')
    expect(wrapper.find('[data-testid="op-mech-state-water_valve"]').text()).toContain('水阀开')
    expect(wrapper.find('[data-testid="op-mech-state-frame"]').text()).toContain('伸出中')
    expect(wrapper.find('[data-testid="op-mech-state-doors"]').text()).toContain('开门中')
    expect(wrapper.find('[data-testid="op-mech-frame"]').classes()).toContain('is-group-active')
    expect(wrapper.find('[data-testid="op-mech-water_valve"]').classes()).toContain('is-valve-open')

    // Limit-switch locking: In1 (0x0001) disables lift_down & greys it out; In2 (0x0002) disables lift_up
    ;(wrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: { vehicle_started: true, io_inputs_4x404: 0x0001 },
    }
    await nextTick()
    expect((wrapper.find('[data-testid="op-mech-btn-lift_down"]').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-btn-lift_down"]').classes()).toContain('is-limit-locked')
    expect((wrapper.find('[data-testid="op-mech-btn-lift_up"]').element as HTMLButtonElement).disabled).toBe(false)
    expect((wrapper.find('[data-testid="op-mech-btn-lift_stop"]').element as HTMLButtonElement).disabled).toBe(false)

    ;(wrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: { vehicle_started: true, io_inputs_4x404: 0x0002 },
    }
    await nextTick()
    expect((wrapper.find('[data-testid="op-mech-btn-lift_up"]').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-testid="op-mech-btn-lift_up"]').classes()).toContain('is-limit-locked')
    expect((wrapper.find('[data-testid="op-mech-btn-lift_down"]').element as HTMLButtonElement).disabled).toBe(false)

    // Clear limits and verify multi-click / mixed-click protection + stop preemption
    ;(wrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: { vehicle_started: true, io_inputs_4x404: 0x0000 },
    }
    await nextTick()
    await wrapper.find('[data-testid="op-mech-btn-lift_up"]').trigger('click')
    expect(wrapper.find('[data-testid="op-mech-state-lift"]').text()).toContain('上升中')
    // Immediate reverse click on same group is blocked by direction-reversal guard
    await wrapper.find('[data-testid="op-mech-btn-lift_down"]').trigger('click')
    // Stop button always preempts immediately with zero delay
    await wrapper.find('[data-testid="op-mech-btn-winch_stop"]').trigger('click')
    await wrapper.find('[data-testid="op-mech-shield-deploy"]').trigger('click')
    await nextTick()
    expect(document.body.querySelector('[data-testid="dangerous-action-modal"]')).toBeNull()
    const calls = (wrapper.vm as unknown as { mechCalls: Array<{ label: string; regs: Array<[number, number]> }> }).mechCalls
    expect(calls.length).toBe(2)
    expect(calls[0].regs).toEqual([[0x019b, 1]])
    expect(calls[1].regs).toEqual([[0x0198, 2], [0x0199, 2]])
    expect((wrapper.vm as unknown as { deployedCount: number }).deployedCount).toBe(1)

    // Simulate page refresh while on 机构详情: stays on 机构详情 even during initial null-robot hydration & requires NO second confirmation
    wrapper.unmount()
    const reloadedWrapper = mount(Host, { attachTo: document.body })
    mountedWrappers.push(reloadedWrapper)
    await nextTick()
    // Initially robotObj is offline/null before telemetry hydrates -> must NOT jump back to logs
    expect(reloadedWrapper.find('[data-testid="op-device-details-panel"]').exists()).toBe(true)
    ;(reloadedWrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: { vehicle_started: true },
    }
    await nextTick()
    expect(reloadedWrapper.find('[data-testid="op-device-details-panel"]').exists()).toBe(true)
    // Switching away and back to mechanisms requires NO repeat confirmation within the session
    await reloadedWrapper.find('[data-testid="op-left-tab-logs"]').trigger('click')
    await nextTick()
    await reloadedWrapper.find('[data-testid="op-left-tab-mechanisms"]').trigger('click')
    await nextTick()
    expect(document.body.querySelector('[data-testid="dangerous-action-modal"]')).toBeNull()
    expect(reloadedWrapper.find('[data-testid="op-device-details-panel"]').exists()).toBe(true)

    // Shutting down vehicle auto-exits mechanism tab back to logs
    ;(reloadedWrapper.vm as unknown as { robotObj: Record<string, unknown> }).robotObj = {
      ...startedRobot,
      robot_status: { vehicle_started: false },
    }
    await nextTick()
    expect(reloadedWrapper.find('[data-testid="op-device-details-panel"]').exists()).toBe(false)
  })

  it('captures microphone audio via getUserMedia on click-to-toggle and sends recognized voice text', async () => {
    const stopTrack = vi.fn()
    const getUserMediaMock = vi.fn().mockResolvedValue({
      getTracks: () => [{ stop: stopTrack }],
    })
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: getUserMediaMock,
        enumerateDevices: vi.fn().mockResolvedValue([
          { kind: 'audioinput', deviceId: 'usb-mic', label: 'USB PnP Audio' },
        ]),
      },
    })

    let activeRec: {
      onresult: ((e: unknown) => void) | null
      onend: (() => void) | null
      start: () => void
      stop: () => void
    } | null = null
    class FakeSpeechRecognition {
      lang = ''
      continuous = false
      interimResults = false
      onresult: ((e: unknown) => void) | null = null
      onerror: ((e: unknown) => void) | null = null
      onend: (() => void) | null = null
      start = vi.fn(() => {
        // eslint-disable-next-line @typescript-eslint/no-this-alias
        activeRec = this
      })
      stop = vi.fn(() => {
        this.onend?.()
      })
    }
    ;(window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition = FakeSpeechRecognition

    const spoken: Array<{ text: string; loop: boolean }> = []
    const Host = defineComponent({
      components: { OperatorWorkstation },
      data() {
        return { slotCode: '01' }
      },
      methods: {
        actionState() {
          return { allowed: true, reasons: [], labels: [] }
        },
        onSpeak(p: { text: string; loop: boolean }) {
          spoken.push(p)
        },
      },
      template: `
        <OperatorWorkstation
          v-model:selected-slot-code="slotCode"
          :robot="null"
          site-name="园区停车场"
          :scene-view="null"
          pose-state="UNKNOWN"
          :streams="[]"
          :alarms="[]"
          :tasks="[]"
          :active-task="null"
          :action-state="actionState"
          :motion-frozen="false"
          notice=""
          @voice-speak="onSpeak"
        />
      `,
    })

    const wrapper = mount(Host, {
      attachTo: document.body,
      global: { stubs: { 't-button': true } },
    })
    mountedWrappers.push(wrapper)
    await flushPromises()

    expect(wrapper.find('[data-testid="op-mic-meter"]').exists()).toBe(true)
    await wrapper.find('[data-testid="op-ptt-btn"]').trigger('pointerdown', { pointerId: 1 })
    await flushPromises()

    expect(getUserMediaMock).toHaveBeenCalledTimes(1)
    expect(activeRec).toBeTruthy()
    activeRec!.onresult?.({
      resultIndex: 0,
      results: {
        length: 1,
        0: { isFinal: true, 0: { transcript: '测试车载喇叭播报' } },
      },
    })
    await nextTick()
    expect((wrapper.find('[data-testid="op-voice-input"]').element as HTMLInputElement).value).toBe(
      '测试车载喇叭播报',
    )

    // Release pointer to stop recording -> stops audio track & emits voiceSpeak
    await wrapper.find('[data-testid="op-ptt-btn"]').trigger('pointerup', { pointerId: 1 })
    await flushPromises()
    expect(stopTrack).toHaveBeenCalled()
    expect(spoken).toEqual([{ text: '测试车载喇叭播报', loop: false }])
    delete (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition
  })
})
