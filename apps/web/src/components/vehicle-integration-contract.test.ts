import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

const apiGet = vi.fn()
vi.mock('@/lib/api', () => ({
  api: { get: (...a: unknown[]) => apiGet(...a) },
  errorMessage: (e: { message?: string }) => e?.message || String(e),
}))

const caps = {
  items: [
    { key: 'sensor.imu', group: 'sensor', label: 'IMU', level: 'DECLARED', evidence: [] },
    { key: 'sensor.rear_lidar', group: 'sensor', label: '后雷达', level: 'UNKNOWN', evidence: [] },
  ],
  mechanisms: [
    {
      key: 'fire_shield',
      label: '防火罩',
      actions: ['open'],
      declared: false,
      level: 'UNKNOWN',
      control_state: 'DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED',
      controllable: false,
      contract: { command: 'NOT_VERIFIED' },
    },
  ],
  protocol_version: null,
  reported_at: null,
  rule: '车端自报最多 DECLARED',
}
const adapter = {
  adapter_name: 'REAL_VEHICLE_PLACEHOLDER',
  protocol_version: null,
  real_control: 'NO-GO',
  status: {
    boot_id: null,
    received_at: '2026-12-03T00:00:00Z',
    detail: {
      online_state: 'ONLINE',
      freshness: 'STALE',
      last_seen: null,
      estop: 'UNKNOWN',
      map_identity: {},
    },
  },
  operation_readiness: { control_frozen: true, freeze_reasons: ['REAL_CONTROL_NOT_AUTHORIZED'], actions: {} },
  stop_semantics: {},
}

describe('VehicleIntegrationContract', () => {
  it('shows NO-GO, stale freshness, unknown estop and capability levels without any control entry', async () => {
    apiGet.mockImplementation((url: string) =>
      Promise.resolve({ data: url.endsWith('vehicle-capabilities') ? caps : adapter }),
    )
    const { default: Panel } = await import('@/components/VehicleIntegrationContract.vue')
    const w = mount(Panel, { props: { vehicleId: 'R002' } })
    await flushPromises()
    expect(apiGet).toHaveBeenCalledWith('/robots/R002/vehicle-capabilities')
    expect(w.get('[data-testid="vic-real-control"]').text()).toBe('NO-GO')
    expect(w.get('[data-testid="vic-freshness"]').text()).toBe('过期')
    expect(w.get('[data-testid="vic-estop"]').text()).toBe('未知')
    expect(w.get('[data-testid="vic-cap-sensor.imu"]').text()).toContain('已声明（未验证）')
    expect(w.get('[data-testid="vic-cap-sensor.rear_lidar"]').text()).toContain('未知')
    expect(w.get('[data-testid="vic-mech-fire_shield"]').text()).toContain(
      'DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED',
    )
    expect(w.text()).toContain('REAL_CONTROL_NOT_AUTHORIZED')
    // 只读：除刷新外没有任何按钮
    expect(w.findAll('button').map((b) => b.text())).toEqual(['刷新'])
  })
})
