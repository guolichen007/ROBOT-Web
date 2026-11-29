import { describe, expect, it } from 'vitest'
import { formatSmoke, smokeLabel, smokeOverThreshold } from '@/lib/measurements'
import type { RobotState } from '@/types'

const robot = (smoke?: unknown) =>
  ({ vehicle_id: 'R002', measurement_semantics: smoke ? { smoke } : undefined }) as unknown as RobotState

describe('WEB-R3 unified smoke semantics', () => {
  it('unverified unit: no unit, labelled, never over a threshold', () => {
    const r = robot({ unit: null, unit_verified: false, threshold: null })
    expect(formatSmoke(4.08, r)).toBe('4.08')
    expect(smokeLabel(r)).toBe('烟雾（单位待验证）')
    expect(smokeOverThreshold(9999, r)).toBe(false)
    // no server semantics at all -> same conservative rule (never "%")
    expect(formatSmoke(4.08, robot())).toBe('4.08')
  })
  it('verified % shows the unit; 300 ppm threshold applies only to verified ppm', () => {
    expect(formatSmoke(4.08, robot({ unit: '%', unit_verified: true, threshold: null }))).toBe('4.08 %')
    expect(smokeOverThreshold(400, robot({ unit: '%', unit_verified: true, threshold: 300 }))).toBe(false)
    expect(smokeOverThreshold(400, robot({ unit: 'ppm', unit_verified: true, threshold: 300 }))).toBe(true)
    expect(smokeOverThreshold(200, robot({ unit: 'ppm', unit_verified: true, threshold: 300 }))).toBe(false)
  })
})
