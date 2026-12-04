/**
 * G2-F 传感器/任务显示规则（纯函数）：UNKNOWN/UNAVAILABLE 绝不显示 0/false/正常；
 * 任务百分比只显示服务端真实 EXECUTING 进度，不本地伪造。
 */
import type { DataChannel } from '@/types'

export type ChannelLiveState = 'LIVE' | 'STALE' | 'UNKNOWN' | 'UNAVAILABLE'

/** 通道级新鲜度窗口（ms）：与后端默认 stale_seconds 同量级；只作显示降级，不作业务判定 */
export const CHANNEL_STALE_MS = 10_000

export function channelLiveState(channel: DataChannel | undefined, now: number): ChannelLiveState {
  if (!channel) return 'UNKNOWN'
  if (channel.support_state === 'UNSUPPORTED') return 'UNAVAILABLE'
  if (channel.support_state !== 'CONNECTED') return 'UNKNOWN'
  const at = channel.last_received_at ? Date.parse(channel.last_received_at) : null
  if (at === null || Number.isNaN(at)) return 'STALE'
  return now - at > CHANNEL_STALE_MS ? 'STALE' : 'LIVE'
}

export const CHANNEL_STATE_LABEL: Record<ChannelLiveState, string> = {
  LIVE: '实时',
  STALE: '陈旧',
  UNKNOWN: '未知',
  UNAVAILABLE: '不适用',
}

export function channelValueText(value: number | string | null | undefined): string {
  if (value === null || value === undefined) return '未知'
  return String(value)
}

export function taskProgressText(task: {
  status: string
  progress: number | null | undefined
}): string {
  // 不伪造百分比：非 EXECUTING / progress 缺失 / 非有限数一律显示 —
  if (task.status !== 'EXECUTING' || task.progress === null || task.progress === undefined) {
    return '—'
  }
  const p = Number(task.progress)
  return Number.isFinite(p) ? `${Math.round(p)}%` : '—'
}

export const TASK_STATUS_LABEL: Record<string, string> = {
  CREATED: '已创建',
  ACCEPTED: '已受理',
  EXECUTING: '执行中',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
  NEEDS_REVIEW: '待人工核实',
}

export const TASK_TYPE_LABEL: Record<string, string> = {
  PATROL: '巡检',
  RETURN_DOCK: '返航',
  EXTINGUISH: '灭火',
  NAVIGATE_TO_PRESET: '定点导航',
  SIM_V21_MISSION: '模拟任务',
}

/** NEEDS_REVIEW 不等于成功：终端成功只有 SUCCEEDED */
export function taskIsSuccess(status: string): boolean {
  return status === 'SUCCEEDED'
}
