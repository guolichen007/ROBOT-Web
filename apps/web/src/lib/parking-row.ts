/**
 * Firebot R002 B4 (17 §4A) — Deterministic world-coordinate parking row generator.
 *
 * Pure, framework-free geometry module matching the backend `parking_rows.py` contract:
 *   u = normalize(end - start)
 *   v = side * (-u.y, u.x)
 *   a_i = start + i * pitch * u
 *   polygon = [a_i, a_i + w*u, a_i + w*u + d*v, a_i + d*v]  (wound CCW if side < 0)
 *   center = a_i + 0.5*w*u + 0.5*d*v
 *   yaw = normalizeYaw(atan2(v.y, v.x))  // display depth orientation; NEVER a nav goal
 *
 * Half-open map boundary check matches NavMapGrid.contains (left/bottom inclusive,
 * right/top exclusive; never clamps). Shared boundary edges (co-edge) are allowed;
 * strictly positive interior overlap with existing slots is rejected.
 */

import { newSceneId, normalizeYaw, polygonArea, type ParkingSlot, type XY } from '@/lib/scene-editor'

export const MAX_ROW_SLOTS = 200
const DIR_EPS = 1e-6
const OVERLAP_EPS = 1e-6

export interface MapBounds {
  origin_x: number
  origin_y: number
  origin_yaw?: number
  width_m: number
  height_m: number
}

export interface ParkingRowSpec {
  start: XY
  end: XY
  width_m: number
  depth_m: number
  pitch_m: number
  count: number
  side: 1 | -1
  prefix: string
  start_number: number
  pad_width?: number
  operation_id?: string
}

export interface ParkingRowError {
  code: string
  message: string
  slot_code?: string
  index?: number
}

export interface ParkingRowPreview {
  ok: boolean
  slots: ParkingSlot[]
  errors: ParkingRowError[]
  code_conflicts: string[]
}

function isFiniteXY(p: XY): boolean {
  return Number.isFinite(p.x) && Number.isFinite(p.y)
}

/** Half-open map bounds check matching NavMapGrid.contains (supports rotated map origin). */
export function pointInMapHalfOpen(p: XY, bounds: MapBounds): boolean {
  const dx = p.x - bounds.origin_x
  const dy = p.y - bounds.origin_y
  const yaw = bounds.origin_yaw ?? 0
  const c = Math.cos(-yaw)
  const s = Math.sin(-yaw)
  const lx = c * dx - s * dy
  const ly = s * dx + c * dy
  return lx >= -1e-9 && ly >= -1e-9 && lx < bounds.width_m - 1e-9 && ly < bounds.height_m - 1e-9
}

/** Separating Axis Theorem for two convex polygons.
 * Returns true ONLY for strictly positive interior overlap (shared edge / co-edge returns false). */
export function convexPolygonsInteriorOverlap(polyA: readonly XY[], polyB: readonly XY[]): boolean {
  const polys = [polyA, polyB]
  for (const poly of polys) {
    for (let i = 0; i < poly.length; i++) {
      const p1 = poly[i]
      const p2 = poly[(i + 1) % poly.length]
      const ax = -(p2.y - p1.y)
      const ay = p2.x - p1.x
      const len = Math.hypot(ax, ay)
      if (len < 1e-12) continue
      const nx = ax / len
      const ny = ay / len

      let minA = Infinity
      let maxA = -Infinity
      for (const p of polyA) {
        const proj = p.x * nx + p.y * ny
        if (proj < minA) minA = proj
        if (proj > maxA) maxA = proj
      }
      let minB = Infinity
      let maxB = -Infinity
      for (const p of polyB) {
        const proj = p.x * nx + p.y * ny
        if (proj < minB) minB = proj
        if (proj > maxB) maxB = proj
      }
      // Co-edge (maxA == minB within EPS) is NOT interior overlap
      if (maxA <= minB + OVERLAP_EPS || maxB <= minA + OVERLAP_EPS) {
        return false
      }
    }
  }
  return true
}

export function formatSlotCode(prefix: string, num: number, padWidth = 2): string {
  const width = Math.max(1, Math.floor(padWidth))
  return `${prefix}${String(num).padStart(width, '0')}`
}

/** Pure preview function — never mutates editor state or DB, never triggers downlink. */
export function previewParkingRow(
  spec: ParkingRowSpec,
  existingSlots: readonly ParkingSlot[],
  bounds?: MapBounds | null,
): ParkingRowPreview {
  const errors: ParkingRowError[] = []
  const codeConflicts: string[] = []

  if (!isFiniteXY(spec.start) || !isFiniteXY(spec.end)) {
    errors.push({ code: 'NON_FINITE_COORDINATE', message: '起点或方向点包含非有限数值' })
  }
  if (!Number.isFinite(spec.width_m) || spec.width_m <= 0) {
    errors.push({ code: 'INVALID_WIDTH', message: '车位宽度必须为正有限值' })
  }
  if (!Number.isFinite(spec.depth_m) || spec.depth_m <= 0) {
    errors.push({ code: 'INVALID_DEPTH', message: '车位深度必须为正有限值' })
  }
  if (!Number.isFinite(spec.pitch_m) || spec.pitch_m < spec.width_m - 1e-9) {
    errors.push({ code: 'INVALID_PITCH', message: '车位节距必须大于等于车位宽度' })
  }
  if (!Number.isInteger(spec.count) || spec.count < 1 || spec.count > MAX_ROW_SLOTS) {
    errors.push({
      code: 'INVALID_COUNT',
      message: `车位数量必须为 1..${MAX_ROW_SLOTS} 的正整数`,
    })
  }
  if (spec.side !== 1 && spec.side !== -1) {
    errors.push({ code: 'INVALID_SIDE', message: '朝向 side 必须为 +1 或 -1' })
  }
  if (!Number.isInteger(spec.start_number) || spec.start_number < 0) {
    errors.push({ code: 'INVALID_START_NUMBER', message: '起始编号必须为非负整数' })
  }
  const dx = spec.end.x - spec.start.x
  const dy = spec.end.y - spec.start.y
  const len = Math.hypot(dx, dy)
  if (!Number.isFinite(len) || len < DIR_EPS) {
    errors.push({ code: 'ZERO_DIRECTION_VECTOR', message: '起点与方向点重合，无法确定排列方向' })
  }
  if (errors.length > 0) {
    return { ok: false, slots: [], errors, code_conflicts: [] }
  }

  const ux = dx / len
  const uy = dy / len
  const vx = spec.side * -uy
  const vy = spec.side * ux
  const yaw = normalizeYaw(Math.atan2(vy, vx))
  const pad = spec.pad_width ?? 2

  const existingCodes = new Set(existingSlots.map((s) => s.code))
  const generated: ParkingSlot[] = []

  for (let i = 0; i < spec.count; i++) {
    const ax = spec.start.x + i * spec.pitch_m * ux
    const ay = spec.start.y + i * spec.pitch_m * uy
    const p0: XY = { x: ax, y: ay }
    const p1: XY = { x: ax + spec.width_m * ux, y: ay + spec.width_m * uy }
    const p2: XY = {
      x: ax + spec.width_m * ux + spec.depth_m * vx,
      y: ay + spec.width_m * uy + spec.depth_m * vy,
    }
    const p3: XY = { x: ax + spec.depth_m * vx, y: ay + spec.depth_m * vy }

    let polygon: XY[] = [p0, p1, p2, p3]
    if (polygonArea(polygon) < 0) {
      polygon = [p0, p3, p2, p1]
    }
    const cx = ax + 0.5 * spec.width_m * ux + 0.5 * spec.depth_m * vx
    const cy = ay + 0.5 * spec.width_m * uy + 0.5 * spec.depth_m * vy
    const code = formatSlotCode(spec.prefix, spec.start_number + i, pad)

    if (bounds) {
      for (const pt of polygon) {
        if (!pointInMapHalfOpen(pt, bounds)) {
          errors.push({
            code: 'OUT_OF_MAP_BOUNDS',
            message: `车位 ${code} 超出地图半开边界`,
            slot_code: code,
            index: i,
          })
          break
        }
      }
    }

    if (existingCodes.has(code)) {
      codeConflicts.push(code)
      errors.push({
        code: 'SLOT_CODE_CONFLICT',
        message: `车位编号 ${code} 与已有车位冲突`,
        slot_code: code,
        index: i,
      })
    }

    for (const ex of existingSlots) {
      if (ex.polygon.length >= 3 && convexPolygonsInteriorOverlap(polygon, ex.polygon)) {
        errors.push({
          code: 'SLOT_OVERLAP',
          message: `车位 ${code} 与已有车位 ${ex.code} 存在实质重叠`,
          slot_code: code,
          index: i,
        })
        break
      }
    }

    generated.push({
      slot_id: newSceneId(),
      code,
      polygon,
      center: { x: cx, y: cy, yaw, frame_id: 'map' },
      enabled: true,
    })
  }

  return {
    ok: errors.length === 0,
    slots: generated,
    errors,
    code_conflicts: codeConflicts,
  }
}
