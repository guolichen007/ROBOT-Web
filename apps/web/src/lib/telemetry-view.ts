/**
 * G2-F 传感器/任务显示规则（纯函数）：UNKNOWN/UNAVAILABLE 绝不显示 0/false/正常；
 * 任务百分比只显示服务端真实 EXECUTING 进度，不本地伪造。
 */
import type { DataChannel, TelemetryView } from '@/types'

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

export function taskProgressText(task: { status: string; progress: number | null | undefined }): string {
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

// ---------------------------------------------------------------- R002-R11 A1
// battery/smoke 唯一数据源 selector：全页（KPI/详情/顶栏/列表）只允许从这里的
// selectTelemetryGroup / selectSensorTelemetry 输出取值，禁止再直读
// agent_state.telemetry.*、robot.battery、robot.smoke 等 legacy 原始字段。
//
// 语义合同（Ingress battery_view/smoke_view 是唯一权威投影）：
// 1) 视图存在 → 视图是唯一权威：新鲜才显示；陈旧/时钟异常 → UNKNOWN/STALE，
//    绝不回退 legacy raw（权威视图压制的 raw 可能属于被否样本，如 typed 73 vs raw 91）；
// 2) 视图完全缺失 → legacy 整组路径：raw 有限数且 legacy 组自身 fresh 才显示；
// 3) 页面组一致性（规则4）：任一通道新鲜 typed → 页面进入 typed 组，另一通道
//    无新鲜 typed 样本时显示 UNKNOWN，禁止 battery typed + smoke legacy 混源；
// 4) 组内字段缺失 → null（显示 UNKNOWN/UNAVAILABLE），不用 legacy 同字段补齐；
// 5) 0 是合法测量值：value=0 正常显示 0，绝不因 falsy 判缺失。

export type TelemetryViewSource = 'typed' | 'legacy' | 'none'
export type TelemetryViewFreshness = 'FRESH' | 'STALE' | 'UNKNOWN'

export interface TelemetrySensorSelection {
  sensor: 'battery' | 'smoke'
  source: TelemetryViewSource
  freshness: TelemetryViewFreshness
  /** 权威显示值；null = 无可用数据（显示 UNKNOWN，绝不显示 0/false） */
  value: number | null
  detail: Record<string, unknown> | null
  sampleReceivedAt: string | null
  viewReceivedAt: string | null
  /**
   * legacy raw 原始值，仅视图完全缺失时携带；供消费端以显式“数据陈旧 ·”前缀展示历史值，
   * 绝不作为主值使用。视图存在时恒为 null（权威视图压制，绝不回退 raw）。
   */
  rawValue: number | null
  /** 视图存在但未通过新鲜度/时钟校验（显示 未知，绝不回退 raw） */
  viewSuppressed: boolean
  /** typed 组已选中，本通道无新鲜 typed 样本（规则4：禁止混源） */
  groupDemoted: boolean
  channelState: ChannelLiveState
}

export interface TelemetryGroupSelection {
  groupSource: 'typed' | 'legacy' | 'none'
  battery: TelemetrySensorSelection
  smoke: TelemetrySensorSelection
}

/** 允许的时钟前倾（ms）：放宽常见浏览器与云端 NTP 偏差，超过 30s 视为时钟异常而非未来新鲜 */
const MAX_FUTURE_CLOCK_SKEW_MS = 30_000

export function viewFreshness(
  view: TelemetryView | null | undefined,
  now: number,
  staleMs = CHANNEL_STALE_MS,
): TelemetryViewFreshness {
  const at = view?.view_received_at
  if (!at) return 'UNKNOWN'
  const parsed = Date.parse(at)
  if (!Number.isFinite(parsed)) return 'UNKNOWN'
  const age = now - parsed
  if (age < -MAX_FUTURE_CLOCK_SKEW_MS) return 'UNKNOWN'
  return age <= staleMs ? 'FRESH' : 'STALE'
}

export interface SelectSensorTelemetryOptions {
  sensor: 'battery' | 'smoke'
  /** Ingress 归一化视图（唯一权威投影） */
  view?: TelemetryView | null
  /** 字段级 data channel（legacy 组新鲜度依据） */
  channel?: DataChannel
  /** legacy 原始值（仅视图完全缺失时可能被采用） */
  raw?: number | null
  /**
   * 无 channel 合同的 legacy 组新鲜度显式判定（如 VEHICLE_AGENT_V1 用 agent freshness）。
   * undefined = 按 channel LIVE 判定；true/false = 强制采用/拒绝 legacy。
   */
  legacyFresh?: boolean | null
  now: number
  staleMs?: number
}

export function selectSensorTelemetry(opts: SelectSensorTelemetryOptions): TelemetrySensorSelection {
  const { sensor, view, channel, raw, legacyFresh, now, staleMs } = opts
  const channelState = channelLiveState(channel, now)
  const base = {
    sensor,
    channelState,
    sampleReceivedAt: view?.sample_received_at ?? null,
    viewReceivedAt: view?.view_received_at ?? null,
  }
  if (view) {
    const freshness = viewFreshness(view, now, staleMs)
    const source: TelemetryViewSource =
      view.source === 'typed' || view.source === 'legacy'
        ? view.source
        : view.value != null
          ? 'legacy'
          : 'none'
    if (freshness === 'FRESH') {
      const value = typeof view.value === 'number' && Number.isFinite(view.value) ? view.value : null
      return {
        ...base,
        source,
        freshness,
        value,
        detail: view.detail ?? null,
        rawValue: null,
        viewSuppressed: false,
        groupDemoted: false,
      }
    }
    // 视图存在但陈旧/时钟异常：主值与详情都不显示旧样本，绝不回退 legacy raw。
    return {
      ...base,
      source,
      freshness,
      value: null,
      detail: null,
      rawValue: null,
      viewSuppressed: true,
      groupDemoted: false,
    }
  }
  // 视图完全缺失 → legacy 整组路径（规则3）：raw 有限数且 legacy 组自身 fresh。
  const legacyOk = typeof raw === 'number' && Number.isFinite(raw)
  const legacyIsFresh = legacyFresh === true || (legacyFresh !== false && channelState === 'LIVE')
  if (legacyOk && legacyIsFresh) {
    return {
      ...base,
      source: 'legacy',
      freshness: 'FRESH',
      value: raw as number,
      detail: null,
      rawValue: raw as number,
      viewSuppressed: false,
      groupDemoted: false,
    }
  }
  return {
    ...base,
    source: 'none',
    freshness: channelState === 'STALE' ? 'STALE' : 'UNKNOWN',
    value: null,
    detail: null,
    rawValue: legacyOk ? (raw as number) : null,
    viewSuppressed: false,
    groupDemoted: false,
  }
}

export interface TelemetryGroupInput {
  batteryView?: TelemetryView | null
  smokeView?: TelemetryView | null
  batteryChannel?: DataChannel
  smokeChannel?: DataChannel
  rawBattery?: number | null
  rawSmoke?: number | null
  legacyFreshBattery?: boolean | null
  legacyFreshSmoke?: boolean | null
}

const isFreshTyped = (s: TelemetrySensorSelection) => s.source === 'typed' && s.freshness === 'FRESH'

/**
 * 页面级组选择：任一通道新鲜 typed → typed 组；否则 legacy 组 / none。
 * typed 组内无新鲜 typed 样本的通道被压制为 UNKNOWN（规则4：禁止混源）。
 */
export function selectTelemetryGroup(
  input: TelemetryGroupInput,
  now: number,
  staleMs = CHANNEL_STALE_MS,
): TelemetryGroupSelection {
  const battery = selectSensorTelemetry({
    sensor: 'battery',
    view: input.batteryView,
    channel: input.batteryChannel,
    raw: input.rawBattery,
    legacyFresh: input.legacyFreshBattery,
    now,
    staleMs,
  })
  const smoke = selectSensorTelemetry({
    sensor: 'smoke',
    view: input.smokeView,
    channel: input.smokeChannel,
    raw: input.rawSmoke,
    legacyFresh: input.legacyFreshSmoke,
    now,
    staleMs,
  })
  const demote = (s: TelemetrySensorSelection): TelemetrySensorSelection =>
    isFreshTyped(s)
      ? s
      : {
          ...s,
          source: 'none',
          value: null,
          detail: null,
          rawValue: null,
          groupDemoted: true,
          freshness: s.freshness === 'STALE' ? 'STALE' : 'UNKNOWN',
        }
  if (isFreshTyped(battery) || isFreshTyped(smoke)) {
    return { groupSource: 'typed', battery: demote(battery), smoke: demote(smoke) }
  }
  // 组来源只由“实际显示的值”决定：source=legacy 但被压制（陈旧）不构成 legacy 组
  const groupSource =
    (battery.source === 'legacy' && battery.freshness === 'FRESH') ||
    (smoke.source === 'legacy' && smoke.freshness === 'FRESH')
      ? 'legacy'
      : 'none'
  return { groupSource, battery, smoke }
}

export const TELEMETRY_SOURCE_LABEL: Record<TelemetryViewSource, string> = {
  typed: 'typed 样本',
  legacy: 'legacy 样本',
  none: '无样本',
}

export const TELEMETRY_FRESHNESS_LABEL: Record<TelemetryViewFreshness, string> = {
  FRESH: '实时',
  STALE: '陈旧',
  UNKNOWN: '未知',
}
