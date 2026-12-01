import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import DeviceControlPanel from '@/components/monitor/DeviceControlPanel.vue'
import type { AgentCommands } from '@/composables/useAgentCommands'
import { defaultFirebotDevices, type DevicePresentation } from './device-presentation'

describe('default frozen firefighting device projection (W4 §7.2)', () => {
  const devices = defaultFirebotDevices()

  it('covers mast / water valve / front lift / rear lift / curtain / fire shield', () => {
    expect(devices.map((d) => d.deviceId)).toEqual([
      'mast',
      'water_valve',
      'front_lift',
      'rear_lift',
      'curtain',
      'fire_shield_mech',
    ])
  })

  it('every action is disabled with the no-contract reason (no fake readiness)', () => {
    for (const d of devices) {
      expect(d.quality).toBe('UNKNOWN')
      expect(d.feedbackState).toBeNull()
      expect(d.pendingOperationId).toBeNull()
      for (const a of d.availableActions) {
        expect(a.allowed).toBe(false)
        expect(a.reasons.join()).toContain('未接入真实设备合同')
      }
    }
  })
})

describe('DeviceControlPanel W4 rendering', () => {
  const props = {
    protocolBound: false,
    commands: {} as AgentCommands,
    selectedSlotId: null,
    slots: [],
    actionState: () => ({ allowed: false, labels: ['未就绪'], reasons: ['未就绪'] }),
  }

  it('renders every firefighting device card with disabled buttons and UNKNOWN feedback', () => {
    const w = mount(DeviceControlPanel, { props })
    for (const id of ['mast', 'water_valve', 'front_lift', 'rear_lift', 'curtain', 'fire_shield_mech']) {
      const card = w.find(`[data-testid="device-${id}"]`)
      expect(card.exists()).toBe(true)
      const buttons = card.findAll('button')
      for (const b of buttons) expect(b.attributes('disabled')).toBeDefined()
      expect(card.find('[data-testid="device-state"]').text()).toBe('未知')
    }
  })

  it('a SIM fixture is clearly marked and shows its feedback (never claims real actuation)', () => {
    const sim: DevicePresentation = {
      deviceId: 'mast',
      label: '伸缩杆',
      quality: 'LIVE',
      feedbackState: 'EXTENDED',
      observedAt: '2026-12-02T00:00:00Z',
      pendingOperationId: 'op-1',
      simulated: true,
      availableActions: [{ key: 'mast_retract', label: '缩回', allowed: false, reasons: ['SIM 未实现动作'] }],
    }
    const w = mount(DeviceControlPanel, { props: { ...props, devices: [sim] } })
    const card = w.find('[data-testid="device-mast"]')
    expect(card.find('[data-testid="sim-badge"]').text()).toBe('模拟设备反馈')
    expect(card.find('[data-testid="device-state"]').text()).toBe('EXTENDED')
    expect(card.text()).toContain('op-1')
    expect(card.text()).toContain('SIM 反馈（不代表实体动作通过）')
  })
})
