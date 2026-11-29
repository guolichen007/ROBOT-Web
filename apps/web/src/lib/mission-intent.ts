import { newUuid } from '@/lib/id'

/**
 * WEB-R4 P1-04: one Idempotency-Key per operator intent (scene + vehicle + kind + target).
 *
 * - first attempt: a new key; the key is kept while the outcome is UNKNOWN (network error,
 *   timeout, 5xx: the server may have created the mission) so a retry re-sends the SAME key and
 *   gets the same mission back instead of a second one;
 * - a definitive answer (2xx or 4xx) ends the intent: the next click is a new intent.
 */
const pending = new Map<string, string>()

export function intentKey(parts: (string | undefined | null)[]): string {
  return parts.map((p) => p ?? '').join('|')
}

export function keyFor(intent: string): string {
  let key = pending.get(intent)
  if (!key) {
    key = newUuid()
    pending.set(intent, key)
  }
  return key
}

/** status: HTTP status of the answer, undefined when no answer arrived */
export function settle(intent: string, status: number | undefined): void {
  if (status !== undefined && status < 500) pending.delete(intent)
}

export function _pendingForTest(): Map<string, string> {
  return pending
}
