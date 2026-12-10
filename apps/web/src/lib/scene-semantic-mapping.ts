/**
 * Firebot R002 MAP-HOME-DIGITAL-TWIN PHASE 3 (POC-04) — Dedicated semantic mapping preview & atomic apply.
 *
 * Pure, read-only preview generator + single-pass atomic applier for:
 *  - HOME promotion of existing W04 (preserving point_id, coordinates, and route references)
 *  - Parking slot renumbering anchored at real P30 -> P01 along W04 -> W01 direction
 *
 * Never mutates persistent backend data directly; outputs auditable JSON/CSV preview for OWNER sign-off.
 */

import type { XY } from '@/lib/scene-view'

export interface SemanticSlot {
  slot_id: string
  code: string
  polygon: XY[]
  center_x: number
  center_y: number
  center_yaw?: number | null
  enabled: boolean
  [key: string]: unknown
}

export interface SemanticPoint {
  point_id: string
  code: string
  kind: string
  x: number
  y: number
  yaw: number
  slot_id?: string | null
  parking_slot_code?: string | null
  [key: string]: unknown
}

export interface SemanticRoute {
  route_id: string
  code: string
  points: Array<string | { point_id: string; [key: string]: unknown }>
  [key: string]: unknown
}

export interface SemanticSceneSnapshot {
  scene_id: string
  parking_slots: SemanticSlot[]
  points: SemanticPoint[]
  routes: SemanticRoute[]
  [key: string]: unknown
}

export interface HomeMappingEvaluation {
  targetCode: string
  found: boolean
  pointId: string | null
  x: number | null
  y: number | null
  currentKind: string | null
  existingReturnHomeIds: string[]
  referencingRouteIds: string[]
  compatibleToPromoteInPlace: boolean
  notes: string[]
}

export interface SlotMappingRow {
  old_code: string
  new_code: string
  slot_id: string
  center_x: number
  center_y: number
  polygon: XY[]
}

export interface SemanticMappingPreview {
  scene_id: string
  homeEvaluation: HomeMappingEvaluation
  slotMappings: SlotMappingRow[]
  csvText: string
  warnings: string[]
  errors: string[]
}

export function previewSemanticMapping(
  scene: SemanticSceneSnapshot,
  options?: {
    homeSourceCode?: string
    directionTargetCode?: string
    anchorOldSlotCode?: string
    newPrefix?: string
    explicitOrderSlotIds?: string[]
  },
): SemanticMappingPreview {
  const homeCode = options?.homeSourceCode ?? 'W04'
  const dirCode = options?.directionTargetCode ?? 'W01'
  const anchorCode = options?.anchorOldSlotCode ?? 'P30'
  const prefix = options?.newPrefix ?? 'P'
  const warnings: string[] = []
  const errors: string[] = []

  // 1. Evaluate W04 -> RETURN_HOME in-place compatibility (never create duplicate HOME)
  const w04 = scene.points.find((p) => p.code === homeCode)
  const w01 = scene.points.find((p) => p.code === dirCode)
  const existingHomes = scene.points.filter((p) => p.kind === 'RETURN_HOME').map((p) => p.point_id)
  const referencingRouteIds = w04
    ? scene.routes
        .filter((r) =>
          (r.points ?? []).some((ref) => (typeof ref === 'string' ? ref : ref.point_id) === w04.point_id),
        )
        .map((r) => r.route_id)
    : []

  const homeNotes: string[] = []
  if (!w04) {
    errors.push(`HOME_SOURCE_POINT_NOT_FOUND:${homeCode}`)
    homeNotes.push(`未找到点位 ${homeCode}`)
  } else {
    if (existingHomes.some((id) => id !== w04.point_id)) {
      warnings.push(`EXISTING_OTHER_RETURN_HOME:${existingHomes.join(',')}`)
      homeNotes.push('场景中已存在其他 RETURN_HOME 点，原地切换前需确认唯一返航点规则')
    }
    if (referencingRouteIds.length > 0) {
      homeNotes.push(`保留原 point_id=${w04.point_id}，${referencingRouteIds.length} 条路线引用不受破坏`)
    }
  }

  const homeEvaluation: HomeMappingEvaluation = {
    targetCode: homeCode,
    found: Boolean(w04),
    pointId: w04?.point_id ?? null,
    x: w04?.x ?? null,
    y: w04?.y ?? null,
    currentKind: w04?.kind ?? null,
    existingReturnHomeIds: existingHomes,
    referencingRouteIds,
    compatibleToPromoteInPlace:
      Boolean(w04) && !existingHomes.some((id) => id !== w04?.point_id),
    notes: homeNotes,
  }

  // 2. Anchor P30 -> P01 and order along W04 -> W01 vector (or explicit OWNER-reviewed order)
  const anchorSlot = scene.parking_slots.find((s) => s.code === anchorCode)
  if (!anchorSlot && !options?.explicitOrderSlotIds?.length) {
    errors.push(`ANCHOR_SLOT_NOT_FOUND:${anchorCode}`)
  }

  let orderedSlots: SemanticSlot[] = []
  if (options?.explicitOrderSlotIds?.length) {
    const byId = new Map(scene.parking_slots.map((s) => [s.slot_id, s]))
    for (const sid of options.explicitOrderSlotIds) {
      const slot = byId.get(sid)
      if (!slot) errors.push(`EXPLICIT_SLOT_ID_MISSING:${sid}`)
      else orderedSlots.push(slot)
    }
    // Append any unmentioned slots deterministically at the end
    const seen = new Set(orderedSlots.map((s) => s.slot_id))
    for (const s of scene.parking_slots) {
      if (!seen.has(s.slot_id)) orderedSlots.push(s)
    }
  } else if (anchorSlot) {
    // Primary axis from W04 -> W01 if available, otherwise +X
    let ux = 1
    let uy = 0
    if (w04 && w01) {
      const dx = w01.x - w04.x
      const dy = w01.y - w04.y
      const len = Math.hypot(dx, dy)
      if (len > 1e-6) {
        ux = dx / len
        uy = dy / len
      }
    } else {
      warnings.push('DIRECTION_FALLBACK_DEFAULT_X_AXIS')
    }
    // Perpendicular axis for secondary rows
    const px = -uy
    const py = ux
    const ax = anchorSlot.center_x
    const ay = anchorSlot.center_y

    const others = scene.parking_slots
      .filter((s) => s.slot_id !== anchorSlot.slot_id)
      .sort((a, b) => {
        const aPerp = Math.round(((a.center_x - ax) * px + (a.center_y - ay) * py) / 4.0)
        const bPerp = Math.round(((b.center_x - ax) * px + (b.center_y - ay) * py) / 4.0)
        if (Math.abs(aPerp) !== Math.abs(bPerp)) return Math.abs(aPerp) - Math.abs(bPerp)
        if (aPerp !== bPerp) return aPerp - bPerp
        const aProj = (a.center_x - ax) * ux + (a.center_y - ay) * uy
        const bProj = (b.center_x - ax) * ux + (b.center_y - ay) * uy
        return aProj - bProj
      })
    orderedSlots = [anchorSlot, ...others]
  }

  const padWidth = Math.max(2, String(orderedSlots.length).length)
  const slotMappings: SlotMappingRow[] = orderedSlots.map((slot, idx) => ({
    old_code: slot.code,
    new_code: `${prefix}${String(idx + 1).padStart(padWidth, '0')}`,
    slot_id: slot.slot_id,
    center_x: slot.center_x,
    center_y: slot.center_y,
    polygon: slot.polygon.map((p) => ({ x: p.x, y: p.y })),
  }))

  const csvHeader = 'old_code,new_code,slot_id,center_x,center_y,polygon_vertices'
  const csvRows = slotMappings.map(
    (m) =>
      `${m.old_code},${m.new_code},${m.slot_id},${m.center_x.toFixed(4)},${m.center_y.toFixed(4)},${m.polygon.length}`,
  )

  return {
    scene_id: scene.scene_id,
    homeEvaluation,
    slotMappings,
    csvText: [csvHeader, ...csvRows].join('\n'),
    warnings,
    errors,
  }
}

export function applySemanticMappingAtomically<T extends SemanticSceneSnapshot>(
  scene: T,
  mappings: Array<{ slot_id: string; new_code: string }>,
  options?: { promoteHomePointId?: string | null },
): T {
  const existingIds = new Set(scene.parking_slots.map((s) => s.slot_id))
  const bySlotId = new Map<string, string>()

  for (const m of mappings) {
    if (!existingIds.has(m.slot_id)) {
      throw new Error(`SEMANTIC_MAPPING_SLOT_NOT_FOUND:${m.slot_id}`)
    }
    const trimmed = m.new_code.trim()
    if (!trimmed) {
      throw new Error(`SEMANTIC_MAPPING_EMPTY_CODE:${m.slot_id}`)
    }
    bySlotId.set(m.slot_id, trimmed)
  }

  // Verify global code uniqueness across ALL slots AFTER the atomic rename
  const finalCodes = new Set<string>()
  for (const slot of scene.parking_slots) {
    const nextCode = bySlotId.get(slot.slot_id) ?? slot.code
    if (finalCodes.has(nextCode)) {
      throw new Error(`SEMANTIC_MAPPING_DUPLICATE_CODE:${nextCode}`)
    }
    finalCodes.add(nextCode)
  }

  // Single atomic pass: preserve slot_id, polygon, center_x/y/yaw, enabled
  const nextSlots = scene.parking_slots.map((slot) => ({
    ...slot,
    code: bySlotId.get(slot.slot_id) ?? slot.code,
  }))

  // Sync parking_slot_code on referencing points & optionally promote HOME in place
  const nextPoints = scene.points.map((pt) => {
    const nextPt = { ...pt }
    if (pt.slot_id && bySlotId.has(pt.slot_id)) {
      nextPt.parking_slot_code = bySlotId.get(pt.slot_id)!
    }
    if (options?.promoteHomePointId && pt.point_id === options.promoteHomePointId) {
      nextPt.kind = 'RETURN_HOME'
    }
    return nextPt
  })

  return {
    ...scene,
    parking_slots: nextSlots,
    points: nextPoints,
    routes: scene.routes.map((r) => ({ ...r })),
  }
}
