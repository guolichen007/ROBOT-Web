import { describe, expect, it } from 'vitest'
import {
  CHANNEL_STALE_MS,
  channelLiveState,
  channelValueText,
  taskIsSuccess,
  taskProgressText,
  TASK_STATUS_LABEL,
  TASK_TYPE_LABEL,
} from '@/lib/telemetry-view'
import type { DataChannel } from '@/types'

const channel = (over: Partial<DataChannel> = {}): DataChannel => ({
  channel: 'battery',
  support_state: 'CONNECTED',
  quality: 'GOOD',
  source_kind: 'CANONICAL_MQTT',
  last_received_at: new Date(1_000_000).toISOString(),
  ...over,
})

const NOW = 1_000_000 + 1000

describe('telemetry-view（G2-F：独立通道状态，未知绝不显示 0/false）', () => {
  it('通道缺失 → UNKNOWN；UNSUPPORTED → UNAVAILABLE；NOT_CONNECTED → UNKNOWN', () => {
    expect(channelLiveState(undefined, NOW)).toBe('UNKNOWN')
    expect(channelLiveState(channel({ support_state: 'UNSUPPORTED' }), NOW)).toBe('UNAVAILABLE')
    expect(channelLiveState(channel({ support_state: 'NOT_CONNECTED' }), NOW)).toBe('UNKNOWN')
  })

  it('CONNECTED 且新鲜 → LIVE；超过窗口 → STALE；无接收时间 → STALE', () => {
    expect(channelLiveState(channel(), NOW)).toBe('LIVE')
    expect(
      channelLiveState(
        channel({ last_received_at: new Date(NOW - CHANNEL_STALE_MS - 5000).toISOString() }),
        NOW,
      ),
    ).toBe('STALE')
    expect(channelLiveState(channel({ last_received_at: null }), NOW)).toBe('STALE')
  })

  it('数值缺失显示 未知，绝不显示 0/false', () => {
    expect(channelValueText(null)).toBe('未知')
    expect(channelValueText(undefined)).toBe('未知')
    expect(channelValueText(0)).toBe('0') // 真实 0 值才显示 0（缺失时绝不填 0）
  })

  it('任务百分比只显示真实 EXECUTING 进度', () => {
    expect(taskProgressText({ status: 'EXECUTING', progress: 35 })).toBe('35%')
    expect(taskProgressText({ status: 'EXECUTING', progress: null })).toBe('—')
    expect(taskProgressText({ status: 'EXECUTING', progress: undefined })).toBe('—')
    expect(taskProgressText({ status: 'SUCCEEDED', progress: 100 })).toBe('—') // 完成态不显示百分比
    expect(taskProgressText({ status: 'NEEDS_REVIEW', progress: 0 })).toBe('—')
    expect(taskProgressText({ status: 'EXECUTING', progress: Number.NaN })).toBe('—')
  })

  it('NEEDS_REVIEW 不等于成功', () => {
    expect(taskIsSuccess('NEEDS_REVIEW')).toBe(false)
    expect(taskIsSuccess('SUCCEEDED')).toBe(true)
    expect(TASK_STATUS_LABEL.NEEDS_REVIEW).toBe('待人工核实')
    expect(TASK_TYPE_LABEL.PATROL).toBe('巡检')
  })
})
