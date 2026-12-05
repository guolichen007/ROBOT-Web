import { describe, expect, it } from 'vitest'
import {
  CHANNEL_STALE_MS,
  selectSensorTelemetry,
  selectTelemetryGroup,
  viewFreshness,
  type TelemetryGroupSelection,
  type TelemetrySensorSelection,
} from '@/lib/telemetry-view'
import type { DataChannel, TelemetryView } from '@/types'

/**
 * R002-R11 A1：battery/smoke 唯一数据源 selector 测试矩阵（任务书 T1–T8）。
 * 前端数据事实：Ingress battery_view/smoke_view 是唯一权威投影——
 * typed 过期后 Ingress 会在下一条 legacy 样本时把视图翻转为 legacy（后端
 * test_typed_view_expires_then_legacy_takes_over_detail_cleared 已证），
 * 因此「stale typed 视图 + fresh raw legacy」在真实数据中不存在；
 * 对已有视图 selector 一律压制 raw（fail-closed，规则6：绝不拼样本）。
 */

const NOW = Date.parse('2026-12-05T12:00:00Z')

function view(over: Partial<TelemetryView> = {}): TelemetryView {
  return { source: 'typed', value: 73, view_received_at: new Date(NOW - 1000).toISOString(), ...over }
}

function channel(name: string, msAgo = 1000): DataChannel {
  return {
    channel: name,
    support_state: 'CONNECTED',
    quality: 'GOOD',
    source_kind: 'CANONICAL_MQTT',
    last_received_at: new Date(NOW - msAgo).toISOString(),
  }
}

const staleView = (source: 'typed' | 'legacy', value: number | null): TelemetryView =>
  view({ source, value, view_received_at: new Date(NOW - 60_000).toISOString() })

function group(
  over: Parameters<typeof selectTelemetryGroup>[0],
): TelemetryGroupSelection {
  return selectTelemetryGroup(over, NOW)
}

type SensorOver = Omit<Parameters<typeof selectSensorTelemetry>[0], 'now'>

function sensor(over: SensorOver): TelemetrySensorSelection {
  return selectSensorTelemetry({ ...over, now: NOW })
}

describe('viewFreshness 边界', () => {
  it('缺 view_received_at / 不可解析 / 未来时钟异常 → UNKNOWN', () => {
    expect(viewFreshness(null, NOW)).toBe('UNKNOWN')
    expect(viewFreshness(view({ view_received_at: null }), NOW)).toBe('UNKNOWN')
    expect(viewFreshness(view({ view_received_at: 'not-a-date' }), NOW)).toBe('UNKNOWN')
    expect(
      viewFreshness(view({ view_received_at: new Date(NOW + 60_000).toISOString() }), NOW),
    ).toBe('UNKNOWN')
  })

  it('窗口内 FRESH；超出窗口 STALE；恰好等于窗口 FRESH', () => {
    expect(viewFreshness(view({ view_received_at: new Date(NOW - 1000).toISOString() }), NOW)).toBe(
      'FRESH',
    )
    expect(
      viewFreshness(view({ view_received_at: new Date(NOW - CHANNEL_STALE_MS).toISOString() }), NOW),
    ).toBe('FRESH')
    expect(
      viewFreshness(
        view({ view_received_at: new Date(NOW - CHANNEL_STALE_MS - 1).toISOString() }),
        NOW,
      ),
    ).toBe('STALE')
  })
})

describe('T1 冲突且 typed fresh：全页只显示 typed 73 / 0.42，legacy 91/88 绝不混入', () => {
  it('battery typed 73 + smoke typed 0.42 + legacy raw 91/88 → typed 组', () => {
    const g = group({
      batteryView: view({ value: 73, source: 'typed' }),
      smokeView: view({ value: 0.42, source: 'typed' }),
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(g.groupSource).toBe('typed')
    expect(g.battery.value).toBe(73)
    expect(g.battery.source).toBe('typed')
    expect(g.battery.freshness).toBe('FRESH')
    expect(g.smoke.value).toBe(0.42)
    expect(g.smoke.source).toBe('typed')
    expect(g.smoke.freshness).toBe('FRESH')
    expect(g.battery.groupDemoted).toBe(false)
    expect(g.smoke.groupDemoted).toBe(false)
  })
})

describe('T2 typed 过期：legacy 整组接管（Ingress 翻转后的 legacy 视图），不得混源', () => {
  it('legacy 视图 91/88 fresh → legacy 组，主值 91/88', () => {
    const g = group({
      batteryView: view({ value: 91, source: 'legacy' }),
      smokeView: view({ value: 88, source: 'legacy' }),
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(g.groupSource).toBe('legacy')
    expect(g.battery.value).toBe(91)
    expect(g.battery.source).toBe('legacy')
    expect(g.smoke.value).toBe(88)
    expect(g.smoke.source).toBe('legacy')
  })

  it('防御：stale typed 视图 + fresh raw legacy → 视图被压制，raw 绝不复活（不可能态 fail-closed）', () => {
    const g = group({
      batteryView: staleView('typed', 73),
      batteryChannel: channel('battery'),
      rawBattery: 91,
    })
    expect(g.battery.value).toBeNull()
    expect(g.battery.viewSuppressed).toBe(true)
    expect(g.battery.freshness).toBe('STALE')
  })
})

describe('T3 typed 缺 battery percentage：typed 组仍胜出，battery UNKNOWN，smoke 0.42', () => {
  it('typed battery value=null + typed smoke 0.42 + legacy 91/88 → battery null、smoke 0.42', () => {
    const g = group({
      batteryView: view({ value: null, source: 'typed' }),
      smokeView: view({ value: 0.42, source: 'typed' }),
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(g.groupSource).toBe('typed')
    expect(g.battery.source).toBe('typed')
    expect(g.battery.freshness).toBe('FRESH')
    expect(g.battery.value).toBeNull() // 显示 UNKNOWN，绝不回退 91
    expect(g.smoke.value).toBe(0.42)
  })
})

describe('T4 typed/legacy 都 stale：全部 UNKNOWN/STALE', () => {
  it('双视图陈旧 + 通道陈旧 → 无值显示', () => {
    const g = group({
      batteryView: staleView('typed', 73),
      smokeView: staleView('legacy', 88),
      batteryChannel: channel('battery', 60_000),
      smokeChannel: channel('smoke', 60_000),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(g.groupSource).toBe('none')
    expect(g.battery.value).toBeNull()
    expect(g.battery.freshness).toBe('STALE')
    expect(g.smoke.value).toBeNull()
    expect(g.smoke.freshness).toBe('STALE')
  })

  it('无视图 + 通道陈旧 + raw 有值 → legacy 组不 fresh，值为 null', () => {
    const s = sensor({
      sensor: 'battery',
      view: undefined,
      channel: channel('battery', 60_000),
      raw: 91,
    })
    expect(s.source).toBe('none')
    expect(s.value).toBeNull()
    expect(s.freshness).toBe('STALE')
  })
})

describe('T5 boot 切换：旧 boot 值绝不显示', () => {
  it('boot 切换后视图已清（后端清除）且新 boot 无样本 → UNKNOWN', () => {
    const g = group({
      batteryView: undefined,
      smokeView: undefined,
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: null,
      rawSmoke: undefined,
    })
    expect(g.battery.value).toBeNull()
    expect(g.battery.source).toBe('none')
    expect(g.smoke.value).toBeNull()
    expect(g.smoke.source).toBe('none')
  })

  it('新 boot 的 legacy 样本 fresh → 正常显示（新值，不是旧 boot 残留）', () => {
    const g = group({
      batteryView: undefined,
      batteryChannel: channel('battery'),
      rawBattery: 91,
    })
    expect(g.battery.value).toBe(91)
    expect(g.battery.source).toBe('legacy')
    expect(g.battery.freshness).toBe('FRESH')
  })

  it('旧 boot 残留视图（如后端未清除的防御态）陈旧 → 值不显示', () => {
    const g = group({
      batteryView: staleView('typed', 73),
      batteryChannel: channel('battery'),
      rawBattery: 91,
    })
    expect(g.battery.value).toBeNull()
    expect(g.battery.viewSuppressed).toBe(true)
  })
})

describe('T6 typed/legacy 样本不同：只显示选中整组', () => {
  it('battery typed fresh（样本 A）+ smoke 仅 legacy raw fresh（样本 B）→ smoke 被压制为 UNKNOWN', () => {
    const g = group({
      batteryView: view({ value: 73, source: 'typed' }),
      smokeView: undefined,
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(g.groupSource).toBe('typed')
    expect(g.battery.value).toBe(73)
    expect(g.smoke.value).toBeNull()
    expect(g.smoke.groupDemoted).toBe(true)
  })

  it('反例：smoke typed fresh + battery 仅 legacy → battery 被压制', () => {
    const g = group({
      batteryView: undefined,
      smokeView: view({ value: 0.42, source: 'typed' }),
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(g.groupSource).toBe('typed')
    expect(g.battery.value).toBeNull()
    expect(g.battery.groupDemoted).toBe(true)
    expect(g.smoke.value).toBe(0.42)
  })
})

describe('T7 合法 0 值：显示 0，不是 UNKNOWN', () => {
  it('typed battery=0 fresh + legacy 91 → 值 0', () => {
    const g = group({
      batteryView: view({ value: 0, source: 'typed' }),
      batteryChannel: channel('battery'),
      rawBattery: 91,
    })
    expect(g.groupSource).toBe('typed')
    expect(g.battery.value).toBe(0)
    expect(g.battery.freshness).toBe('FRESH')
  })

  it('legacy raw=0 fresh（无视图）→ 值 0', () => {
    const s = sensor({ sensor: 'smoke', view: undefined, channel: channel('smoke'), raw: 0 })
    expect(s.value).toBe(0)
    expect(s.source).toBe('legacy')
  })
})

describe('T8 source 恢复：typed 从 stale 恢复 fresh → 整组切回 typed，不残留旧字段', () => {
  it('legacy 组 → typed 恢复 fresh 后整组切回 typed', () => {
    const legacy = group({
      batteryView: view({ value: 91, source: 'legacy' }),
      smokeView: view({ value: 88, source: 'legacy' }),
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(legacy.groupSource).toBe('legacy')
    const recovered = group({
      batteryView: view({ value: 73, source: 'typed' }),
      smokeView: view({ value: 0.42, source: 'typed' }),
      batteryChannel: channel('battery'),
      smokeChannel: channel('smoke'),
      rawBattery: 91,
      rawSmoke: 88,
    })
    expect(recovered.groupSource).toBe('typed')
    expect(recovered.battery.value).toBe(73)
    expect(recovered.smoke.value).toBe(0.42)
    // 不残留 legacy 数值
    expect([recovered.battery.value, recovered.smoke.value]).not.toContain(91)
    expect([recovered.battery.value, recovered.smoke.value]).not.toContain(88)
  })
})
