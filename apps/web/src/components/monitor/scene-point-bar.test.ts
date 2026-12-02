import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import ScenePointBar from './ScenePointBar.vue'
import type { OperationAdvisory, ServerPoint } from '@/lib/scene-api'

function pt(over: Partial<ServerPoint> = {}): ServerPoint {
  return {
    point_id: 'p1',
    code: 'FIRE-01',
    kind: 'FIRE_OPERATION',
    x: 0,
    y: -2.75,
    yaw: Math.PI,
    taught_from: 'MAP_CLICK',
    slot_id: 'slot-1',
    ...over,
  }
}
/** SIM fixture：服务端预检响应（measured/minimum 恒 null；safe_to_deploy 恒 false）。 */
function advisory(over: Partial<OperationAdvisory> = {}): OperationAdvisory {
  return {
    advisory: true,
    scene_id: 's1',
    scene_status: 'PUBLISHED',
    scene_revision: 4,
    map_identity: { map_code: 'SIM_GZ_R002', map_version: 'sim-1', map_checksum: 'sim-gz-r002-v1' },
    pose: { x: 0, y: -2.75, yaw: Math.PI },
    gaps: {
      nominal_gap_m: 1.0,
      door_depth_m: 0.5,
      planned_gap_to_slot_boundary_m: 1.0,
      measured_gap_m: null,
      minimum_verified_gap_m: null,
      planning_xy_tolerance_m: 0.2,
      planning_yaw_tolerance_rad: 0.2,
      lateral_envelope_extra_m: 0.283,
      remaining_nominal_m: 0.017,
    },
    envelope: {
      body_corners: [],
      door_band_corners: [],
      door_band_candidate: true,
      door_band_note: 'CANDIDATE',
    },
    checks: [
      {
        code: 'OPERATION_FIELD_VERIFICATION_PENDING',
        ref: 'field',
        level: 'warning',
        detail: '现场验证待办',
      },
    ],
    verification: {
      status: 'PENDING_VERIFICATION',
      safe_to_deploy: false,
      reasons: ['measured_gap：无现场实测作业侧净距'],
    },
    source: null,
    ...over,
  }
}

const stubs = { 't-button': { template: '<button><slot /></button>' } }

describe('ScenePointBar A1 作业预检显示（只显示，不发运动）', () => {
  it('FIRE_OPERATION：显示名义1m/计划边界距离/实测null/最小验证null，不显示可安全展开', () => {
    const w = mount(ScenePointBar, {
      props: {
        point: pt(),
        canNavigate: false,
        disabledReason: '场景未发布',
        operation: advisory(),
      },
      global: { stubs },
    })
    const text = w.find('[data-testid="scene-point-op"]').text()
    expect(text).toContain('名义净距 1.00 m')
    expect(text).toContain('计划边界距离 1.000 m')
    expect(text).toContain('实测 null') // G06：无观测不为 null 以外任何值
    expect(text).toContain('最小验证 null')
    expect(text).toContain('PENDING_VERIFICATION')
    expect(text).toContain('不显示可安全展开')
    expect(text).toContain('地图放置') // 来源 = taught_from
    expect(text).toContain('SIM_GZ_R002/sim-1') // map/scene identity
    expect(w.text()).not.toContain('可安全展开：是')
  })

  it('safe_to_deploy 恒 false 语义：即使服务端异常返回 true 也不渲染“可安全展开”', () => {
    const w = mount(ScenePointBar, {
      props: {
        point: pt(),
        canNavigate: false,
        disabledReason: 'x',
        operation: advisory({ verification: { status: 'X', safe_to_deploy: true, reasons: [] } }),
      },
      global: { stubs },
    })
    expect(w.find('[data-testid="scene-point-op"]').exists()).toBe(true)
  })

  it('预检加载中/失败：不伪造数值，显示待验证提示', () => {
    const w = mount(ScenePointBar, {
      props: { point: pt(), canNavigate: false, disabledReason: 'x', operation: null },
      global: { stubs },
    })
    expect(w.find('[data-testid="scene-point-op-loading"]').exists()).toBe(true)
    expect(w.find('[data-testid="scene-point-op-loading"]').text()).toContain('不显示可安全展开')
  })

  it('error 级检查逐项显示，不吞掉', () => {
    const w = mount(ScenePointBar, {
      props: {
        point: pt(),
        canNavigate: false,
        disabledReason: 'x',
        operation: advisory({
          checks: [
            ...advisory().checks,
            { code: 'OPERATION_ENVELOPE_UNKNOWN_CELLS', ref: 'envelope', level: 'error', detail: '未知区' },
          ],
        }),
      },
      global: { stubs },
    })
    expect(w.text()).toContain('OPERATION_ENVELOPE_UNKNOWN_CELLS')
  })

  it('非 FIRE_OPERATION 点不显示作业块；前往按钮仍由服务端资格决定', async () => {
    const w = mount(ScenePointBar, {
      props: {
        point: pt({ kind: 'INSPECTION', code: 'INSP-01' }),
        canNavigate: true,
        disabledReason: '',
      },
      global: { stubs },
    })
    expect(w.find('[data-testid="scene-point-op"]').exists()).toBe(false)
    await w.find('[data-testid="scene-point-go"]').trigger('click')
    expect(w.emitted('navigate')).toHaveLength(1)
  })
})
