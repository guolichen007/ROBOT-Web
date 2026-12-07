import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import VehicleTelemetryPanel from '@/components/monitor/VehicleTelemetryPanel.vue'
import TaskTimelinePanel from '@/components/monitor/TaskTimelinePanel.vue'
import type { DataChannel, RobotState, Task } from '@/types'

const NOW = Date.parse('2026-12-03T12:00:00+00:00')

function robot(over: Partial<RobotState> = {}): RobotState {
  return {
    vehicle_id: 'R002',
    online_state: 'ONLINE',
    server_received_at: new Date(NOW - 2000).toISOString(),
    data_channels: {},
    ...over,
  }
}

describe('VehicleTelemetryPanel（G2-F 面板渲染）', () => {
  it('无 Provider：全部显示 未知，绝不显示 0/false', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: { robot: robot(), poseState: 'UNKNOWN', now: NOW },
    })
    for (const key of ['battery', 'smoke', 'thermal']) {
      expect(wrapper.get(`[data-testid="telemetry-${key}-value"]`).text()).toBe('未知')
      expect(wrapper.get(`[data-testid="telemetry-${key}-state"]`).text()).toBe('未知')
    }
    expect(wrapper.get('[data-testid="telemetry-localization-value"]').text()).toBe('未知')
  })

  it('battery 通道 CONNECTED 新鲜 → 实时 + 真实值；定位 LIVE → 实时', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: {
        robot: robot({
          battery: 86.0,
          data_channels: {
            battery: {
              channel: 'battery',
              support_state: 'CONNECTED',
              quality: 'GOOD',
              source_kind: 'CANONICAL_MQTT',
              last_received_at: new Date(NOW - 1000).toISOString(),
            },
          },
        }),
        poseState: 'LIVE',
        now: NOW,
      },
    })
    expect(wrapper.get('[data-testid="telemetry-battery-state"]').text()).toBe('实时')
    expect(wrapper.get('[data-testid="telemetry-battery-value"]').text()).toBe('86')
    expect(wrapper.get('[data-testid="telemetry-localization-state"]').text()).toBe('实时')
    // smoke 无 Provider 仍未知（不因 battery 在线而填 0）
    expect(wrapper.get('[data-testid="telemetry-smoke-value"]').text()).toBe('未知')
  })

  it('battery 通道陈旧 → 陈旧 + 数值隐藏', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: {
        robot: robot({
          battery: 86.0,
          data_channels: {
            battery: {
              channel: 'battery',
              support_state: 'CONNECTED',
              quality: 'GOOD',
              source_kind: 'CANONICAL_MQTT',
              last_received_at: new Date(NOW - 60000).toISOString(),
            },
          },
        }),
        poseState: 'UNKNOWN',
        now: NOW,
      },
    })
    expect(wrapper.get('[data-testid="telemetry-battery-state"]').text()).toBe('陈旧')
    expect(wrapper.get('[data-testid="telemetry-battery-value"]').text()).toBe('未知')
  })
})

describe('VehicleTelemetryPanel（R1-TEL-01 单一数据源视图）', () => {
  const liveChannel = (name: string, at = NOW - 1000): DataChannel => ({
    channel: name,
    support_state: 'CONNECTED',
    quality: 'GOOD',
    source_kind: 'CANONICAL_MQTT',
    last_received_at: new Date(at).toISOString(),
  })

  it('typed 73 优先于 legacy 91：主值与详情同一条 typed 样本', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: {
        robot: robot({
          battery: 91.0,
          battery_info: { battery_percentage: 73, battery_voltage: 48.2 },
          battery_view: {
            value: 73,
            source: 'typed',
            detail: {
              battery_voltage: 48.2,
              battery_temperature: 31.0,
              battery_capacity: 18.4,
              battery_cycle_count: 112,
            },
            view_received_at: new Date(NOW - 1000).toISOString(),
          },
          data_channels: { battery: liveChannel('battery') },
        }),
        poseState: 'UNKNOWN',
        now: NOW,
      },
    })
    expect(wrapper.get('[data-testid="telemetry-battery-value"]').text()).toBe('73 %')
    const detail = wrapper.get('[data-testid="telemetry-battery-detail"]').text()
    expect(detail).toContain('48.2')
    expect(detail).toContain('112')
    expect(detail).not.toContain('91') // legacy 主值绝不混入
  })

  it('smoke：typed 比例 0.42/原始值 42/报警否 同一条样本；legacy 88 不得混入', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: {
        robot: robot({
          smoke: 88,
          smog_status: { raw_value: 42, percentage: 0.42, alarm: false },
          smoke_view: {
            value: 0.42,
            source: 'typed',
            detail: { raw_value: 42, alarm: false },
            view_received_at: new Date(NOW - 1000).toISOString(),
          },
          data_channels: { smoke: liveChannel('smoke') },
        }),
        poseState: 'UNKNOWN',
        now: NOW,
      },
    })
    expect(wrapper.get('[data-testid="telemetry-smoke-value"]').text()).toBe('比例 0.42')
    const detail = wrapper.get('[data-testid="telemetry-smoke-detail"]').text()
    expect(detail).toContain('42')
    expect(detail).toContain('否')
    expect(detail).not.toContain('88')
  })

  it('typed 样本缺 percentage → 未知，不回退 legacy 91', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: {
        robot: robot({
          battery: 91.0,
          battery_view: {
            value: null,
            source: 'typed',
            detail: { battery_voltage: 48.2 },
            view_received_at: new Date(NOW - 1000).toISOString(),
          },
          data_channels: { battery: liveChannel('battery') },
        }),
        poseState: 'UNKNOWN',
        now: NOW,
      },
    })
    expect(wrapper.get('[data-testid="telemetry-battery-value"]').text()).toBe('未知')
  })

  it('typed 视图陈旧 → 主值与详情都不显示旧样本', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: {
        robot: robot({
          battery: 91.0,
          battery_view: {
            value: 73,
            source: 'typed',
            detail: { battery_voltage: 48.2 },
            view_received_at: new Date(NOW - 60000).toISOString(),
          },
          smoke_view: {
            value: 0.42,
            source: 'typed',
            detail: { raw_value: 42, alarm: false },
            view_received_at: new Date(NOW - 60000).toISOString(),
          },
          data_channels: {
            battery: liveChannel('battery'),
            smoke: liveChannel('smoke'),
          },
        }),
        poseState: 'UNKNOWN',
        now: NOW,
      },
    })
    expect(wrapper.get('[data-testid="telemetry-battery-value"]').text()).toBe('未知')
    expect(wrapper.get('[data-testid="telemetry-battery-detail"]').text()).toBe('样本已陈旧')
    expect(wrapper.get('[data-testid="telemetry-smoke-value"]').text()).toBe('未知')
    expect(wrapper.get('[data-testid="telemetry-smoke-detail"]').text()).toBe('样本已陈旧')
  })

  it('legacy 视图：91 % / 88 正常显示，无结构化详情（source 切换清理旧 detail）', () => {
    const wrapper = mount(VehicleTelemetryPanel, {
      props: {
        robot: robot({
          battery: 91.0,
          battery_view: {
            value: 91,
            source: 'legacy',
            detail: null,
            view_received_at: new Date(NOW - 1000).toISOString(),
          },
          smoke: 88,
          smoke_view: {
            value: 88,
            source: 'legacy',
            detail: null,
            view_received_at: new Date(NOW - 1000).toISOString(),
          },
          data_channels: {
            battery: liveChannel('battery'),
            smoke: liveChannel('smoke'),
          },
        }),
        poseState: 'UNKNOWN',
        now: NOW,
      },
    })
    expect(wrapper.get('[data-testid="telemetry-battery-value"]').text()).toBe('91 %')
    expect(wrapper.get('[data-testid="telemetry-battery-detail"]').text()).toBe(
      '数值来源 legacy（无结构化详情）',
    )
    expect(wrapper.get('[data-testid="telemetry-smoke-value"]').text()).toBe('88')
    expect(wrapper.get('[data-testid="telemetry-smoke-detail"]').text()).toBe(
      '数值来源 legacy（无结构化详情）',
    )
  })
})

const TASK_BASE: Task = {
  id: '00000000-0000-4000-8000-000000000001',
  robot_id: 'r1',
  task_code: 'T-001',
  type: 'PATROL',
  status: 'EXECUTING',
  phase: 'NAVIGATING',
  progress: 35,
  created_at: new Date(NOW - 100000).toISOString(),
  started_at: new Date(NOW - 60000).toISOString(),
}

describe('TaskTimelinePanel（G2-E 面板渲染）', () => {
  it('EXECUTING 显示服务端真实进度', () => {
    const wrapper = mount(TaskTimelinePanel, { props: { tasks: [TASK_BASE] } })
    expect(wrapper.get('[data-testid="task-progress-T-001"]').text()).toBe('35%')
    expect(wrapper.get('[data-testid="task-status-T-001"]').text()).toBe('执行中')
  })

  it('NEEDS_REVIEW 高亮且不等于成功，进度显示 —（不伪造）', () => {
    const wrapper = mount(TaskTimelinePanel, {
      props: {
        tasks: [{ ...TASK_BASE, status: 'NEEDS_REVIEW', phase: 'WAITING_FOR_REVIEW', progress: 100 }],
      },
    })
    const status = wrapper.get('[data-testid="task-status-T-001"]')
    expect(status.text()).toBe('待人工核实')
    expect(status.classes()).toContain('status-review')
    expect(status.classes()).not.toContain('status-success')
    expect(wrapper.get('[data-testid="task-progress-T-001"]').text()).toBe('—')
  })

  it('SUCCEEDED 进度不显示百分比；FAILED 显示失败原因', () => {
    const wrapper = mount(TaskTimelinePanel, {
      props: {
        tasks: [
          { ...TASK_BASE, status: 'SUCCEEDED', progress: 100 },
          {
            ...TASK_BASE,
            id: '00000000-0000-4000-8000-000000000002',
            task_code: 'T-002',
            status: 'FAILED',
            phase: 'LOCALIZATION_LOST',
            progress: 0,
            failure_code: 'LOCALIZATION_LOST',
          },
        ],
      },
    })
    expect(wrapper.get('[data-testid="task-progress-T-001"]').text()).toBe('—')
    expect(wrapper.get('[data-testid="task-row-T-002"]').text()).toContain('LOCALIZATION_LOST')
  })

  it('空任务列表显示占位文案', () => {
    const wrapper = mount(TaskTimelinePanel, { props: { tasks: [] } })
    expect(wrapper.get('[data-testid="task-empty"]').text()).toBe('暂无任务记录。')
  })
})
