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

/** true only when the server verified ppm AND configured a threshold that is exceeded */
export function smokeOverThreshold(value: number | null | undefined, robot: RobotState | undefined): boolean {
  const s = smokeSemantics(robot)
  return Boolean(
    s.unit_verified && s.unit === 'ppm' && s.threshold != null && value != null && value >= s.threshold,
  )
}
