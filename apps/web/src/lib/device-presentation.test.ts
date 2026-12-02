import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import DeviceControlPanel from '@/components/monitor/DeviceControlPanel.vue'
import type { AgentCommands } from '@/composables/useAgentCommands'
import { defaultFirebotDevices, type DevicePresentation } from './device-presentation'

describe('default frozen firefighting device projection (W4 §7.2)', () => {
  const devices = defaultFirebotDevices()

  it('covers mast / water valve / front lift / rear lift / curtain (fire shield lives in the contract panel)', () => {
    expect(devices.map((d) => d.deviceId)).toEqual([
      'mast',
      'water_valve',
      'front_lift',
      'rear_lift',
      'curtain',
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

  it('never duplicates the contract fire shield action identifiers (WEB-HMI-UI-01)', () => {
    const projected = new Set(devices.flatMap((d) => d.availableActions.map((a) => a.key)))
    for (const contract of ['fire_shield_open', 'fire_shield_stop', 'fire_shield_close']) {
      expect(projected.has(contract)).toBe(false)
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
    for (const id of ['mast', 'water_valve', 'front_lift', 'rear_lift', 'curtain']) {
      const card = w.find(`[data-testid="device-${id}"]`)
      expect(card.exists()).toBe(true)
      const buttons = card.findAll('.device-actions button')
      expect(buttons.length).toBeGreaterThan(0)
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

describe('DeviceControlPanel WEB-HMI-UI-01 detail collapse', () => {
  const props = {
    protocolBound: false,
    commands: {} as AgentCommands,
    selectedSlotId: null,
    slots: [],
    actionState: () => ({ allowed: false, labels: ['未就绪'], reasons: ['未就绪'] }),
  }

  it('every device header shows a small 详情 toggle on the same row, collapsed by default', () => {
    const w = mount(DeviceControlPanel, { props })
    for (const id of ['power', 'fire-shield', 'mast', 'water_valve', 'front_lift', 'rear_lift', 'curtain']) {
      const toggle = w.find(`[data-testid="device-detail-toggle-${id}"]`)
      expect(toggle.exists()).toBe(true)
      expect(toggle.text()).toBe('详情')
      expect(toggle.attributes('aria-expanded')).toBe('false')
    }
    // 默认折叠：反馈数据全部隐藏（v-show → inline display:none）；关键原因常驻行不隐藏
    expect((w.find('[data-testid="device-fire-shield-detail"]').element as HTMLElement).style.display).toBe(
      'none',
    )
    expect((w.find('[data-testid="device-shield-reason"]').element as HTMLElement).style.display).not.toBe(
      'none',
    )
    expect((w.find('[data-testid="device-mast-detail"]').element as HTMLElement).style.display).toBe('none')
    expect((w.find('[data-testid="device-mast-reason"]').element as HTMLElement).style.display).not.toBe(
      'none',
    )
  })

  it('clicking 详情 expands the full feedback and collapses again', async () => {
    const w = mount(DeviceControlPanel, { props })
    const toggle = w.find('[data-testid="device-detail-toggle-mast"]')
    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    expect((w.find('[data-testid="device-mast-detail"]').element as HTMLElement).style.display).not.toBe(
      'none',
    )
    // 展开后仍能看到完整反馈来源与状态（SIM/未接入说明在 dl 内）
    expect(w.find('[data-testid="device-mast-detail"]').text()).toContain('来源')
    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect((w.find('[data-testid="device-mast-detail"]').element as HTMLElement).style.display).toBe('none')
  })

  it('detail toggles are independent per device', async () => {
    const w = mount(DeviceControlPanel, { props })
    await w.find('[data-testid="device-detail-toggle-mast"]').trigger('click')
    expect(w.find('[data-testid="device-detail-toggle-mast"]').attributes('aria-expanded')).toBe('true')
    expect(w.find('[data-testid="device-detail-toggle-curtain"]').attributes('aria-expanded')).toBe('false')
    expect((w.find('[data-testid="device-curtain-detail"]').element as HTMLElement).style.display).toBe(
      'none',
    )
  })

  it('every button group is one single-row container (never splits 3 buttons into 2 rows)', () => {
    const w = mount(DeviceControlPanel, { props })
    for (const id of ['fire-shield', 'mast', 'water_valve', 'front_lift', 'rear_lift', 'curtain']) {
      const row = w.find(`[data-testid="device-${id}"] .device-actions--single-row`)
      expect(row.exists()).toBe(true)
      expect(row.attributes('data-device-action-count')).toBe(String(row.findAll('button').length))
    }
    // 合同防火罩段保持 展开/停止/回收 三个动作
    const shieldButtons = w
      .find('[data-testid="device-fire-shield"] .device-actions--single-row')
      .findAll('button')
      .map((b) => b.text())
    expect(shieldButtons).toEqual(['展开', '停止', '回收'])
  })

  it('the persistent reason badge stays visible while details are collapsed', () => {
    const w = mount(DeviceControlPanel, { props })
    expect(w.find('[data-testid="device-shield-reason"]').text()).toContain('未就绪')
    expect(w.find('[data-testid="device-curtain-reason"]').isVisible()).toBe(true)
  })
})
