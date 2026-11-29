import type { OperationReadiness } from '@/types'

/** A fresh, contract-shaped server OperationReadiness for unit tests (valid for 60 s). */
export function serverReadiness(
  vehicleId: string,
  allowed: Record<string, boolean>,
  opts: { bootId?: string | null; frozen?: string[]; validMs?: number; evaluatedAt?: number } = {},
): OperationReadiness {
  const at = opts.evaluatedAt ?? Date.now()
  const frozen = opts.frozen ?? []
  return {
    vehicle_id: vehicleId,
    environment: vehicleId.startsWith('firebot-sim-') ? 'SIM' : 'REAL',
    evaluated_at: new Date(at).toISOString(),
    valid_until: new Date(at + (opts.validMs ?? 60_000)).toISOString(),
    boot_id: opts.bootId === undefined ? null : opts.bootId,
    source: 'SERVER_OPERATION_READINESS',
    control_frozen: frozen.length > 0,
    freeze_scope: frozen.length ? 'ALL' : null,
    freeze_reasons: frozen,
    actions: Object.fromEntries(
      Object.entries(allowed).map(([k, v]) => [
        k,
        {
          allowed: v,
          reasons: v ? [] : frozen.length ? ['CONTROL_FROZEN'] : ['NOT_READY'],
          required_permission: 'robot.read',
          permitted_for_user: v,
        },
      ]),
    ),
  }
}

/** api.get mock implementation answering /operation-readiness from a per-vehicle table. */
export function readinessGet(table: Record<string, OperationReadiness | (() => OperationReadiness)>) {
  return (url: string) => {
    const m = /\/robots\/([^/]+)\/operation-readiness$/.exec(url)
    if (!m) return Promise.resolve({ data: null })
    const entry = table[m[1]]
    if (!entry) return Promise.reject(new Error('no readiness'))
    return Promise.resolve({ data: typeof entry === 'function' ? entry() : entry })
  }
}

/**
 * WEB-R3: server console view of a vehicle that is on the legacy site map (R001-style, no V2
 * scene). The console fails closed until this answer exists, so component tests that exercise
 * legacy task buttons must answer GET /scenes/console/{vehicle} like the server does.
 */
export function legacyConsoleView(url: string): { data: unknown } | null {
  const m = /\/scenes\/console\/([^/]+)$/.exec(url)
  if (!m) return null
  const vid = decodeURIComponent(m[1])
  return {
    data: {
      vehicle_id: vid,
      environment: vid.startsWith('firebot-sim-') ? 'SIM' : 'REAL',
      server_now: new Date().toISOString(),
      mode: 'NONE',
      draft_preview: false,
      binding: null,
      scene: null,
      map_identity: { state: 'UNKNOWN', reason: 'NO_SCENE', vehicle: {}, scene: null },
      pose: { state: 'UNKNOWN', reasons: ['POSE_UNKNOWN'], x: null, y: null, theta: null },
      legacy_map_allowed: true,
      mission_admission: null,
      authority: { is_load: false, admits_tasks: false, authorises_motion: false },
    },
  }
}
