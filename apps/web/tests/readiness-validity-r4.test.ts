import { describe, expect, it } from 'vitest'
import { decisionWindowFailure } from '@/lib/readiness-validity'
import { _pendingForTest, intentKey, keyFor, settle } from '@/lib/mission-intent'

const T = Date.parse('2026-11-29T10:00:00Z')
const at = (ms: number) => new Date(T + ms).toISOString()

describe('WEB-R4 shared decision window', () => {
  it('usable only inside the window measured from the request time', () => {
    const d = { evaluatedAt: at(0), validUntil: at(2000), requestedAt: T }
    expect(decisionWindowFailure({ ...d, now: T + 1000 })).toBeNull()
    expect(decisionWindowFailure({ ...d, now: T + 2001 })).toBe('EXPIRED')
  })
  it('a window longer than the local maximum age is capped', () => {
    expect(
      decisionWindowFailure({ evaluatedAt: at(0), validUntil: at(60_000), requestedAt: T, now: T + 3500 }),
    ).toBe('EXPIRED')
  })
  it('evaluated far in the future = clock invalid; malformed = expired', () => {
    expect(
      decisionWindowFailure({ evaluatedAt: at(600_000), validUntil: at(602_000), requestedAt: T, now: T }),
    ).toBe('CLOCK_INVALID')
    expect(decisionWindowFailure({ evaluatedAt: 'x', validUntil: at(1), requestedAt: T, now: T })).toBe(
      'EXPIRED',
    )
    expect(decisionWindowFailure({ evaluatedAt: at(5), validUntil: at(5), requestedAt: T, now: T })).toBe(
      'EXPIRED',
    )
  })
})

describe('WEB-R4 mission intent keys', () => {
  it('kept on unknown outcome (no answer / 5xx), dropped on a definitive answer', () => {
    _pendingForTest().clear()
    const i = intentKey(['s', 'v', 'RETURN_HOME', undefined, undefined])
    const k = keyFor(i)
    settle(i, undefined)
    expect(keyFor(i)).toBe(k)
    settle(i, 503)
    expect(keyFor(i)).toBe(k)
    settle(i, 409)
    expect(keyFor(i)).not.toBe(k)
  })
  it('different targets are different intents', () => {
    expect(keyFor(intentKey(['s', 'v', 'NAVIGATE_TO_POINT', null, 'p1']))).not.toBe(
      keyFor(intentKey(['s', 'v', 'NAVIGATE_TO_POINT', null, 'p2'])),
    )
  })
})
