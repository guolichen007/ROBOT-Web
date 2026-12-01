/**
 * WEB-R3: one smoke formatting rule for every page, driven by the SERVER measurement semantics
 * (RobotState.measurement_semantics). A unit is shown only when the server says it is verified;
 * otherwise the number is shown without unit and labelled "单位待验证". No page applies the
 * 300 ppm threshold to an unverified or non-ppm reading.
 */
import type { RobotState } from '@/types'

export interface SmokeSemantics {
  unit: string | null
  unit_verified: boolean
  threshold: number | null
}

export function smokeSemantics(robot: RobotState | undefined): SmokeSemantics {
  const s = (robot as { measurement_semantics?: { smoke?: SmokeSemantics } } | undefined)
    ?.measurement_semantics?.smoke
  return s ?? { unit: null, unit_verified: false, threshold: null }
}

export function smokeLabel(robot: RobotState | undefined): string {
  return smokeSemantics(robot).unit_verified ? '烟雾' : '烟雾（单位待验证）'
}

export function formatSmoke(value: number | null | undefined, robot: RobotState | undefined): string {
  if (value == null || !Number.isFinite(value)) return '--'
  const s = smokeSemantics(robot)
  return s.unit_verified && s.unit ? `${value.toFixed(2)} ${s.unit}` : value.toFixed(2)
}

/**
 * true only when the server verified ppm AND configured a threshold that is STRICTLY exceeded.
 * W3 §6.1: this round's product target is strict ">" (300.0 exactly does NOT trigger); the
 * boundary difference vs the historical >= is recorded in the contract change log and the real
 * detector configuration stays frozen. Display hints are server-authoritative
 * (RobotState.preview_alarms); this helper only mirrors the same strict semantics.
 */
export function smokeOverThreshold(value: number | null | undefined, robot: RobotState | undefined): boolean {
  const s = smokeSemantics(robot)
  return Boolean(
    s.unit_verified && s.unit === 'ppm' && s.threshold != null && value != null && value > s.threshold,
  )
}

// ---------------------------------------------------------------- W3 §6.1 server preview hints
export type PreviewAlarmCode = 'BATTERY_LOW' | 'TEMPERATURE_HIGH' | 'SMOKE_HIGH'
export interface PreviewAlarmEntry {
  code: PreviewAlarmCode | null
  basis: string
  value?: number | null
  unit?: string | null
}
/** OWNER 原文提示文案（仅展示；不触发任何自动动作） */
export const PREVIEW_ALARM_TEXT: Record<PreviewAlarmCode, string> = {
  BATTERY_LOW: '电量过低，请及时充电',
  TEMPERATURE_HIGH: '发现可疑火情',
  SMOKE_HIGH: '发现可疑火情',
}
export function previewAlarmLabel(entry: PreviewAlarmEntry | undefined): string | null {
  return entry?.code ? PREVIEW_ALARM_TEXT[entry.code] : null
}
export function previewAlarmValueText(entry: PreviewAlarmEntry | undefined): string {
  if (entry?.value == null || !Number.isFinite(entry.value)) return '--'
  return entry.unit ? `${entry.value.toFixed(2)} ${entry.unit}` : entry.value.toFixed(2)
}
