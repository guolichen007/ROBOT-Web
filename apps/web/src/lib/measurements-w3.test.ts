import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import DeviceSnapshot from '@/components/monitor/DeviceSnapshot.vue'
import {
  PREVIEW_ALARM_TEXT,
  previewAlarmLabel,
  previewAlarmValueText,
  smokeOverThreshold,
} from './measurements'
import type { RobotState } from '@/types'

function robotWithSmoke(unit: 'ppm' | '%' | null, verified: boolean, threshold: number | null): RobotState {
  return {
    vehicle_id: 'r1',
    measurement_semantics: { smoke: { unit, unit_verified: verified, threshold } },
  } as unknown as RobotState
}

describe('W3 strict threshold semantics (frontend mirrors server authority)', () => {
  it('smoke: 300.1 triggers and exactly 300 does NOT (strict >)', () => {
    const robot = robotWithSmoke('ppm', true, 300)
    expect(smokeOverThreshold(300.0, robot)).toBe(false)
    expect(smokeOverThreshold(299.9, robot)).toBe(false)
    expect(smokeOverThreshold(300.1, robot)).toBe(true)
  })

  it('smoke: unverified unit, % unit, or no threshold never triggers', () => {
    expect(smokeOverThreshold(400, robotWithSmoke(null, false, null))).toBe(false)
    expect(smokeOverThreshold(400, robotWithSmoke('%', true, 300))).toBe(false)
    expect(smokeOverThreshold(400, robotWithSmoke('ppm', true, null))).toBe(false)
    expect(smokeOverThreshold(null, robotWithSmoke('ppm', true, 300))).toBe(false)
  })

  it('preview alarm labels use the OWNER wording', () => {
    expect(PREVIEW_ALARM_TEXT.BATTERY_LOW).toBe('电量过低，请及时充电')
    expect(PREVIEW_ALARM_TEXT.TEMPERATURE_HIGH).toBe('发现可疑火情')
    expect(PREVIEW_ALARM_TEXT.SMOKE_HIGH).toBe('发现可疑火情')
    expect(previewAlarmLabel({ code: null, basis: 'STALE' })).toBeNull()
    expect(previewAlarmLabel({ code: 'BATTERY_LOW', basis: 'LIVE' })).toBe('电量过低，请及时充电')
  })

  it('preview value text never invents a number', () => {
    expect(previewAlarmValueText(undefined)).toBe('--')
    expect(previewAlarmValueText({ code: null, basis: 'NO_VERIFIED_SOURCE', value: null })).toBe('--')
    expect(previewAlarmValueText({ code: null, basis: 'LIVE', value: 49.9, unit: '%' })).toBe('49.90 %')
  })
})

describe('DeviceSnapshot W3 hint rows', () => {
  const robot = (preview: RobotState['preview_alarms']): RobotState =>
    ({ vehicle_id: 'r1', online_state: 'ONLINE', preview_alarms: preview }) as RobotState

  it('renders a server BATTERY_LOW hint and its value', () => {
    const w = mount(DeviceSnapshot, {
      props: {
        robot: robot({ battery: { code: 'BATTERY_LOW', basis: 'LIVE', value: 49.9, unit: '%' } }),
        freshness: '实时',
      },
    })
    const row = w.find('[data-testid="ds-电量"]')
    expect(row.text()).toContain('49.90 %')
    expect(row.find('[data-testid="ds-hint"]').text()).toBe('电量过低，请及时充电')
  })

  it('shows basis text instead of a hint when nothing triggered (no fake alarm)', () => {
    const w = mount(DeviceSnapshot, {
      props: {
        robot: robot({
          battery: { code: null, basis: 'STALE', value: 30, unit: '%' },
          temperature: { code: null, basis: 'NO_VERIFIED_SOURCE', value: null, unit: null },
        }),
        freshness: '实时',
      },
    })
    expect(w.find('[data-testid="ds-电量"] [data-testid="ds-basis"]').text()).toBe('陈旧')
    expect(w.find('[data-testid="ds-温度"]').text()).toContain('无已验证来源')
  })
})
