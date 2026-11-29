/**
 * WEB-R4 P1-05: ONE validity rule for every server decision the console acts on
 * (OperationReadiness and the scene mission admission).
 *
 * A decision is usable only inside its own server window (`evaluated_at` → `valid_until`),
 * measured on the LOCAL clock from the moment it was REQUESTED (immune to client clock skew and
 * to slow responses), bounded by a local maximum age, and never when it claims to have been
 * evaluated far in the future (broken clock / replay).
 */
export const MAX_LOCAL_AGE_MS = 3000
export const MAX_FUTURE_SKEW_MS = 30_000

export type WindowFailure = 'EXPIRED' | 'CLOCK_INVALID'

export function decisionWindowFailure(input: {
  evaluatedAt: string | undefined | null
  validUntil: string | undefined | null
  /** local clock when the request that produced the answer was SENT */
  requestedAt: number
  now: number
}): WindowFailure | null {
  const validUntil = Date.parse(input.validUntil ?? '')
  const evaluated = Date.parse(input.evaluatedAt ?? '')
  if (!Number.isFinite(validUntil) || !Number.isFinite(evaluated) || validUntil <= evaluated) return 'EXPIRED'
  if (evaluated - input.requestedAt > MAX_FUTURE_SKEW_MS) return 'CLOCK_INVALID'
  const window = validUntil - evaluated
  if (input.now - input.requestedAt > Math.min(window, MAX_LOCAL_AGE_MS)) return 'EXPIRED'
  if (input.now > validUntil + MAX_LOCAL_AGE_MS) return 'EXPIRED'
  return null
}
