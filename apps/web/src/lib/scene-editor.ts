/**
 * Scene editor model (WEB-V2.1 / WEB-2) — pure, framework-free, unit-testable.
 *
 * Holds ONE DRAFT scene version. Every mutation is world-coordinate based
 * (frame "map", metres, yaw radians CCW from +X). Mutations on a non-DRAFT
 * scene throw SCENE_NOT_DRAFT. Saving/publishing is a server concern; this
 * model only produces a SceneManifest DRAFT payload and local validation hints.
 * Publishing a scene is NOT motion authorisation (R002_OPERATION_CONTRACT §0).
 */
import { newUuid } from '@/lib/id'
import type { NavMapGrid } from '@/lib/nav-map'

export const CONTRACT_VERSION = '2.1.0-draft.3'
export type PointKind = 'INSPECTION' | 'FIRE_OPERATION' | 'RETURN_HOME' | 'WAITING' | 'TRANSIT'
export interface Pose {
  x: number
  y: number
  yaw: number
  frame_id: 'map'
}
export interface ScenePoint {
  point_id: string
  code: string
  kind: PointKind
  pose: Pose
  parking_slot_code?: string | null
  xy_tolerance_m?: number
  yaw_tolerance_rad?: number
  taught_from?: 'MANUAL_INPUT' | 'MAP_CLICK' | 'VEHICLE_POSE'
}
export interface XY {
  x: number
  y: number
}
export interface ParkingSlot {
  slot_id: string
  code: string
  polygon: XY[]
  center: Pose
  enabled?: boolean
}
export type Arrival = 'PASS_THROUGH' | 'STOP'
export interface Route {
  route_id: string
  code: string
  point_refs: string[]
  /** WEB-R1C: per-waypoint arrival, index-aligned with point_refs (kept through every edit) */
  arrivals: Arrival[]
  closed: boolean
  corridor_refs: string[]
}
/** Default arrival when a route is created: the last waypoint stops, the others pass through. */
export function defaultArrivals(n: number): Arrival[] {
  return Array.from({ length: n }, (_, i) => (i === n - 1 ? 'STOP' : 'PASS_THROUGH'))
}
export interface Corridor {
  corridor_id: string
  code: string
  kind: 'RIGHT_LANE'
  centerline: XY[]
  width_m: number
}
export interface NavMapRef {
  map_code: string
  map_version: string
  frame_id: 'map'
  resolution_m_per_px: number
  origin: Pose
  width_px: number
  height_px: number
  image_sha256: string
  yaml_sha256: string
  map_checksum: string
  occupied_thresh: number
  free_thresh: number
  negate: 0 | 1
}
export interface SceneState {
  scene_id: string
  scene_version: number
  base_scene_version: number | null
  status: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED'
  site_code: string
  nav_map: NavMapRef
  points: ScenePoint[]
  parking_slots: ParkingSlot[]
  routes: Route[]
  corridors: Corridor[]
}
export interface Issue {
  code: string
  ref: string
  level: 'error' | 'warning'
}
/** Live vehicle pose as delivered by VehicleSnapshot.pose (quality-tagged). */
export interface ObservedPose {
  quality: 'LIVE' | 'STALE' | 'UNKNOWN' | 'NOT_CONNECTED' | 'ERROR' | 'UNSUPPORTED'
  value: Pose | null
  localization: string
  map_code: string | null
  map_version: string | null
}

export class SceneEditError extends Error {
  constructor(
    readonly code: string,
    detail = '',
  ) {
    super(detail ? `${code}: ${detail}` : code)
  }
}

export function newSceneId(): string {
  return newUuid()
}

const CODE = /^[A-Za-z0-9_.-]{1,64}$/
const COORD_LIMIT = 100_000

export function normalizeYaw(yaw: number): number {
  if (!Number.isFinite(yaw)) throw new SceneEditError('NON_FINITE_NUMBER', 'yaw')
  let a = yaw % (2 * Math.PI)
  if (a > Math.PI) a -= 2 * Math.PI
  if (a <= -Math.PI) a += 2 * Math.PI
  return a
}

export function makePose(x: number, y: number, yaw: number): Pose {
  for (const [name, v] of [
    ['x', x],
    ['y', y],
  ] as const) {
    if (!Number.isFinite(v)) throw new SceneEditError('NON_FINITE_NUMBER', name)
    if (Math.abs(v) > COORD_LIMIT) throw new SceneEditError('COORDINATE_OUT_OF_RANGE', name)
  }
  return { x, y, yaw: normalizeYaw(yaw), frame_id: 'map' }
}

// ---------------------------------------------------------------- polygon geometry (W1 §5.2)
const EPS = 1e-9

/** Signed shoelace area (positive = CCW in world frame; screen y-flip is a rendering concern). */
export function polygonArea(poly: readonly XY[]): number {
  let sum = 0
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i]
    const b = poly[(i + 1) % poly.length]
    sum += a.x * b.y - b.x * a.y
  }
  return sum / 2
}

function cross(ax: number, ay: number, bx: number, by: number): number {
  return ax * by - ay * bx
}

/** Proper segment crossing OR collinear overlap (>0 length) — used for ring validation. */
function segmentsCross(a: XY, b: XY, c: XY, d: XY): boolean {
  const o1 = cross(b.x - a.x, b.y - a.y, c.x - a.x, c.y - a.y)
  const o2 = cross(b.x - a.x, b.y - a.y, d.x - a.x, d.y - a.y)
  const o3 = cross(d.x - c.x, d.y - c.y, a.x - c.x, a.y - c.y)
  const o4 = cross(d.x - c.x, d.y - c.y, b.x - c.x, b.y - c.y)
  if (o1 * o2 < -EPS && o3 * o4 < -EPS) return true
  // collinear touching overlap
  if (Math.abs(o1) <= EPS && Math.abs(o2) <= EPS) {
    const abx = b.x - a.x
    const aby = b.y - a.y
    const len2 = abx * abx + aby * aby
    const tc = len2 > 0 ? ((c.x - a.x) * abx + (c.y - a.y) * aby) / len2 : 0
    const td = len2 > 0 ? ((d.x - a.x) * abx + (d.y - a.y) * aby) / len2 : 0
    if (Math.max(0, Math.min(tc, td)) < Math.min(1, Math.max(tc, td)) - EPS) return true
  }
  return false
}

/**
 * W1 §5.2: strict ring validation — non-finite / out-of-range coordinates, ≥3 vertices,
 * no duplicate vertices, no self-intersection (proper crossing or collinear overlap between
 * non-adjacent edges), non-zero area. Throws SceneEditError; never silently repairs data.
 */
export function validatePolygonRing(poly: readonly XY[], ref = 'polygon'): void {
  if (poly.length < 3) throw new SceneEditError('POLYGON_TOO_FEW_VERTICES', `${ref}:${poly.length}`)
  for (const v of poly) makePose(v.x, v.y, 0)
  for (let i = 0; i < poly.length; i++) {
    for (let j = i + 1; j < poly.length; j++) {
      const a = poly[i]
      const b = poly[j]
      if (Math.abs(a.x - b.x) <= EPS && Math.abs(a.y - b.y) <= EPS) {
        throw new SceneEditError('POLYGON_DUPLICATE_VERTEX', `${ref}:${i},${j}`)
      }
    }
  }
  const n = poly.length
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      if (j === i + 1 || (i === 0 && j === n - 1)) continue // adjacent edges share an endpoint
      if (segmentsCross(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n])) {
        throw new SceneEditError('POLYGON_SELF_INTERSECTION', ref)
      }
    }
  }
  if (Math.abs(polygonArea(poly)) <= EPS) throw new SceneEditError('POLYGON_ZERO_AREA', ref)
}

/**
 * W1 §5.2: rectangle corners from center + yaw + length + width.
 * Local x runs along the slot heading (length), local y is lateral (width).
 * Positive finite inputs required; degenerate input throws instead of drawing a line.
 */
export function rectangleCorners(cx: number, cy: number, yaw: number, length: number, width: number): XY[] {
  for (const [name, v] of [
    ['length', length],
    ['width', width],
  ] as const) {
    if (!Number.isFinite(v) || v <= 0) throw new SceneEditError('RECTANGLE_SIZE_INVALID', name)
  }
  makePose(cx, cy, yaw)
  const c = Math.cos(yaw)
  const s = Math.sin(yaw)
  return [
    [-length / 2, -width / 2],
    [length / 2, -width / 2],
    [length / 2, width / 2],
    [-length / 2, width / 2],
  ].map(([u, v]) => ({ x: cx + c * u - s * v, y: cy + s * u + c * v }))
}

/** W1: smallest unused numbered code (`S-01`, `S-02`, …); never length+1 (deletion reuse-safe). */
export function nextFreeCode(existing: readonly string[], prefix: string, pad = 2): string {
  const used = new Set(existing)
  for (let i = 1; ; i++) {
    const candidate = `${prefix}-${String(i).padStart(pad, '0')}`
    if (!used.has(candidate)) return candidate
  }
}

/**
 * W1 §5.2: recognises a 4-vertex rectangle (right angles, equal opposite sides, within eps)
 * and returns its length (along the first edge) / width (perpendicular) / heading (first-edge
 * direction, normalised). Returns null for arbitrary polygons — the editor then shows vertex
 * editing only, and never coerces the shape into a rectangle.
 */
export function detectRectangle(
  poly: readonly XY[],
  eps = 1e-6,
): { length: number; width: number; yaw: number } | null {
  if (poly.length !== 4) return null
  const d = (a: XY, b: XY) => Math.hypot(b.x - a.x, b.y - a.y)
  const lens = [d(poly[0], poly[1]), d(poly[1], poly[2]), d(poly[2], poly[3]), d(poly[3], poly[0])]
  if (
    Math.abs(lens[0] - lens[2]) > eps * Math.max(1, lens[0]) ||
    Math.abs(lens[1] - lens[3]) > eps * Math.max(1, lens[1])
  ) {
    return null
  }
  const dot = (a: XY, b: XY, c: XY) => (b.x - a.x) * (c.x - b.x) + (b.y - a.y) * (c.y - b.y)
  if (Math.abs(dot(poly[0], poly[1], poly[2])) > eps * Math.max(1, lens[0] * lens[1])) return null
  const len = Math.max(lens[0], lens[1])
  const wid = Math.min(lens[0], lens[1])
  const yaw =
    lens[0] >= lens[1]
      ? Math.atan2(poly[1].y - poly[0].y, poly[1].x - poly[0].x)
      : Math.atan2(poly[2].y - poly[1].y, poly[2].x - poly[1].x)
  return { length: len, width: wid, yaw: normalizeYaw(yaw) }
}

function checkCode(code: string): void {
  if (!CODE.test(code)) throw new SceneEditError('CODE_INVALID', code)
}

const MAX_HISTORY = 200

export class SceneEditor {
  private state: SceneState
  private past: SceneState[] = []
  private future: SceneState[] = []
  private savedRevision = 0
  private revision = 0

  constructor(
    initial: SceneState,
    private grid?: NavMapGrid,
  ) {
    this.state = structuredClone(initial)
  }

  get scene(): Readonly<SceneState> {
    return this.state
  }
  get canUndo(): boolean {
    return this.past.length > 0
  }
  get canRedo(): boolean {
    return this.future.length > 0
  }
  get dirty(): boolean {
    return this.revision !== this.savedRevision
  }
  markSaved(): void {
    this.savedRevision = this.revision
  }

  setGrid(grid: NavMapGrid | undefined): void {
    this.grid = grid
  }

  private mutate(fn: (draft: SceneState) => void): void {
    if (this.state.status !== 'DRAFT') throw new SceneEditError('SCENE_NOT_DRAFT', this.state.status)
    const next = structuredClone(this.state)
    fn(next) // throws leave state untouched
    this.past.push(this.state)
    if (this.past.length > MAX_HISTORY) this.past.shift()
    this.future = []
    this.state = next
    this.revision++
  }

  undo(): void {
    const prev = this.past.pop()
    if (!prev) return
    this.future.push(this.state)
    this.state = prev
    this.revision--
  }

  redo(): void {
    const next = this.future.pop()
    if (!next) return
    this.past.push(this.state)
    this.state = next
    this.revision++
  }

  // ------------------------------------------------------------------ points
  addPoint(input: {
    kind: PointKind
    code: string
    pose: Pose
    parking_slot_code?: string | null
    taught_from?: ScenePoint['taught_from']
  }): string {
    checkCode(input.code)
    const pose = makePose(input.pose.x, input.pose.y, input.pose.yaw)
    const id = newUuid()
    this.mutate((s) => {
      if (s.points.some((p) => p.code === input.code))
        throw new SceneEditError('DUPLICATE_POINT_CODE', input.code)
      if (input.parking_slot_code && !s.parking_slots.some((x) => x.code === input.parking_slot_code)) {
        throw new SceneEditError('POINT_SLOT_REF_MISSING', input.parking_slot_code)
      }
      s.points.push({
        point_id: id,
        code: input.code,
        kind: input.kind,
        pose,
        parking_slot_code: input.parking_slot_code ?? null,
        taught_from: input.taught_from ?? 'MANUAL_INPUT',
      })
    })
    return id
  }

  /** Drag (x/y), rotate (yaw) or precise input — one undo step each call. */
  updatePoint(
    id: string,
    patch: Partial<
      Pick<ScenePoint, 'code' | 'kind' | 'parking_slot_code' | 'xy_tolerance_m' | 'yaw_tolerance_rad'>
    > & { x?: number; y?: number; yaw?: number },
  ): void {
    if (patch.code !== undefined) checkCode(patch.code)
    this.mutate((s) => {
      const p = s.points.find((q) => q.point_id === id)
      if (!p) throw new SceneEditError('POINT_NOT_FOUND', id)
      if (patch.code && patch.code !== p.code && s.points.some((q) => q.code === patch.code)) {
        throw new SceneEditError('DUPLICATE_POINT_CODE', patch.code)
      }
      p.pose = makePose(patch.x ?? p.pose.x, patch.y ?? p.pose.y, patch.yaw ?? p.pose.yaw)
      if (patch.code !== undefined) p.code = patch.code
      if (patch.kind !== undefined) p.kind = patch.kind
      if (patch.parking_slot_code !== undefined) {
        if (patch.parking_slot_code && !s.parking_slots.some((x) => x.code === patch.parking_slot_code)) {
          throw new SceneEditError('POINT_SLOT_REF_MISSING', patch.parking_slot_code)
        }
        p.parking_slot_code = patch.parking_slot_code
      }
      for (const key of ['xy_tolerance_m', 'yaw_tolerance_rad'] as const) {
        const v = patch[key]
        if (v === undefined) continue
        if (!Number.isFinite(v) || v <= 0) throw new SceneEditError('TOLERANCE_INVALID', key)
        p[key] = v
      }
    })
  }

  deletePoint(id: string): void {
    this.mutate((s) => {
      const used = s.routes.find((r) => r.point_refs.includes(id))
      if (used) throw new SceneEditError('POINT_REFERENCED_BY_ROUTE', used.code)
      const before = s.points.length
      s.points = s.points.filter((p) => p.point_id !== id)
      if (s.points.length === before) throw new SceneEditError('POINT_NOT_FOUND', id)
    })
  }

  /**
   * 当前位置示教: only from a LIVE, localised pose on the SAME nav map.
   * Never from a click converted from pixels.
   */
  teachPoint(kind: PointKind, code: string, observed: ObservedPose): string {
    if (observed.quality !== 'LIVE' || !observed.value)
      throw new SceneEditError('POSE_NOT_LIVE', observed.quality)
    if (observed.localization !== 'OK') throw new SceneEditError('LOCALIZATION_NOT_OK', observed.localization)
    const nav = this.state.nav_map
    if (observed.map_code !== nav.map_code || observed.map_version !== nav.map_version) {
      throw new SceneEditError('POSE_MAP_MISMATCH', `${observed.map_code}/${observed.map_version}`)
    }
    if (observed.value.frame_id !== 'map')
      throw new SceneEditError('POSE_FRAME_INVALID', observed.value.frame_id)
    return this.addPoint({ kind, code, pose: observed.value, taught_from: 'VEHICLE_POSE' })
  }

  // ------------------------------------------------------------------ slots
  addSlot(code: string, polygon: XY[], center: Pose): string {
    checkCode(code)
    const poly = polygon.map((v) => {
      const p = makePose(v.x, v.y, 0)
      return { x: p.x, y: p.y }
    })
    // W1: strict geometry, never silently repaired (self-intersection / dup vertex / zero area)
    validatePolygonRing(poly, code)
    const id = newUuid()
    this.mutate((s) => {
      if (s.parking_slots.some((x) => x.code === code)) throw new SceneEditError('DUPLICATE_SLOT_CODE', code)
      s.parking_slots.push({
        slot_id: id,
        code,
        polygon: poly,
        center: makePose(center.x, center.y, center.yaw),
        enabled: true,
      })
    })
    return id
  }

  /**
   * W1 §5.2: one atomic mutate + validate + update of polygon / center / yaw / enabled / code.
   * A rename synchronises every point's local `parking_slot_code` in the same undo step, so an
   * associated point can never be silently orphaned (K02). The stable slot_id never changes.
   */
  updateSlot(
    id: string,
    patch: {
      code?: string
      polygon?: XY[]
      x?: number
      y?: number
      yaw?: number
      enabled?: boolean
    },
  ): void {
    if (patch.code !== undefined) checkCode(patch.code)
    if (patch.polygon !== undefined) validatePolygonRing(patch.polygon, patch.code ?? 'slot')
    this.mutate((s) => {
      const slot = s.parking_slots.find((x) => x.slot_id === id)
      if (!slot) throw new SceneEditError('SLOT_NOT_FOUND', id)
      if (patch.code !== undefined && patch.code !== slot.code) {
        if (s.parking_slots.some((x) => x.code === patch.code)) {
          throw new SceneEditError('DUPLICATE_SLOT_CODE', patch.code)
        }
        const oldCode = slot.code
        slot.code = patch.code
        // atomic rename: every local code reference moves with it (K02)
        for (const p of s.points) {
          if (p.parking_slot_code === oldCode) p.parking_slot_code = patch.code
        }
      }
      if (patch.polygon !== undefined) {
        slot.polygon = patch.polygon.map((v) => {
          const p = makePose(v.x, v.y, 0)
          return { x: p.x, y: p.y }
        })
      }
      slot.center = makePose(patch.x ?? slot.center.x, patch.y ?? slot.center.y, patch.yaw ?? slot.center.yaw)
      if (patch.enabled !== undefined) slot.enabled = patch.enabled
    })
  }

  /** Whole-slot drag (translate polygon AND center) — one undo step, geometry re-validated. */
  moveSlot(id: string, dx: number, dy: number): void {
    const slot = this.state.parking_slots.find((x) => x.slot_id === id)
    if (!slot) throw new SceneEditError('SLOT_NOT_FOUND', id)
    this.updateSlot(id, {
      polygon: slot.polygon.map((v) => ({ x: v.x + dx, y: v.y + dy })),
      x: slot.center.x + dx,
      y: slot.center.y + dy,
    })
  }

  /** Whole-slot rotation about its centre (polygon AND center yaw together, §5.2). */
  rotateSlot(id: string, yaw: number): void {
    const slot = this.state.parking_slots.find((x) => x.slot_id === id)
    if (!slot) throw new SceneEditError('SLOT_NOT_FOUND', id)
    const a = normalizeYaw(yaw - slot.center.yaw)
    const c = Math.cos(a)
    const s = Math.sin(a)
    const rot = (p: XY): XY => ({
      x: slot.center.x + c * (p.x - slot.center.x) - s * (p.y - slot.center.y),
      y: slot.center.y + s * (p.x - slot.center.x) + c * (p.y - slot.center.y),
    })
    this.updateSlot(id, { polygon: slot.polygon.map(rot), yaw: normalizeYaw(yaw) })
  }

  deleteSlot(id: string): void {
    this.mutate((s) => {
      const slot = s.parking_slots.find((x) => x.slot_id === id)
      if (!slot) throw new SceneEditError('SLOT_NOT_FOUND', id)
      const user = s.points.find((p) => p.parking_slot_code === slot.code)
      if (user) throw new SceneEditError('SLOT_IN_USE', user.code)
      s.parking_slots = s.parking_slots.filter((x) => x.slot_id !== id)
    })
  }

  /** W1: auto-numbering from the smallest free code — deletion never causes a code collision. */
  nextSlotCode(prefix = 'S'): string {
    return nextFreeCode(
      this.state.parking_slots.map((x) => x.code),
      prefix,
    )
  }

  /** W1 §5.3: the same-version points associated with a slot (INSPECTION / FIRE_OPERATION …). */
  pointsOfSlot(slotId: string): ScenePoint[] {
    const slot = this.state.parking_slots.find((x) => x.slot_id === slotId)
    if (!slot) return []
    return this.state.points.filter((p) => p.parking_slot_code === slot.code)
  }

  // ------------------------------------------------------------------ routes
  addRoute(code: string, pointRefs: string[], closed = false): string {
    checkCode(code)
    const id = newUuid()
    this.mutate((s) => {
      if (s.routes.some((r) => r.code === code)) throw new SceneEditError('DUPLICATE_ROUTE_CODE', code)
      for (const ref of pointRefs) {
        if (!s.points.some((p) => p.point_id === ref))
          throw new SceneEditError('ROUTE_POINT_REF_MISSING', ref)
      }
      s.routes.push({
        route_id: id,
        code,
        point_refs: [...pointRefs],
        arrivals: defaultArrivals(pointRefs.length),
        closed,
        corridor_refs: [],
      })
    })
    return id
  }

  appendToRoute(routeId: string, pointId: string): void {
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (!s.points.some((p) => p.point_id === pointId))
        throw new SceneEditError('ROUTE_POINT_REF_MISSING', pointId)
      if (r.point_refs[r.point_refs.length - 1] === pointId)
        throw new SceneEditError('ROUTE_REPEATED_ADJACENT_POINT', pointId)
      r.point_refs.push(pointId)
      r.arrivals.push('STOP') // a new final waypoint stops; the previous one keeps its own value
    })
  }

  /** Reorder (排序): move the ref at `from` to index `to`. */
  moveRouteRef(routeId: string, from: number, to: number): void {
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (from < 0 || from >= r.point_refs.length || to < 0 || to >= r.point_refs.length) {
        throw new SceneEditError('ROUTE_INDEX_OUT_OF_RANGE', `${from}->${to}`)
      }
      const [ref] = r.point_refs.splice(from, 1)
      r.point_refs.splice(to, 0, ref)
      const [arrival] = r.arrivals.splice(from, 1) // the attribute travels with its waypoint
      r.arrivals.splice(to, 0, arrival)
    })
  }

  removeRouteRef(routeId: string, index: number): void {
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (index < 0 || index >= r.point_refs.length)
        throw new SceneEditError('ROUTE_INDEX_OUT_OF_RANGE', String(index))
      r.point_refs.splice(index, 1)
      r.arrivals.splice(index, 1)
    })
  }

  /** Waypoint attribute: PASS_THROUGH (reach without stopping) or STOP (must stop, success anchor). */
  setArrival(routeId: string, index: number, arrival: Arrival): void {
    if (arrival !== 'STOP' && arrival !== 'PASS_THROUGH') throw new SceneEditError('ARRIVAL_INVALID', arrival)
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (index < 0 || index >= r.point_refs.length)
        throw new SceneEditError('ROUTE_INDEX_OUT_OF_RANGE', String(index))
      r.arrivals[index] = arrival
    })
  }

  /** WEB-R3: route name (code) — unique inside the scene. */
  renameRoute(routeId: string, code: string): void {
    checkCode(code)
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (s.routes.some((x) => x.code === code && x.route_id !== routeId))
        throw new SceneEditError('DUPLICATE_ROUTE_CODE', code)
      r.code = code
    })
  }

  /** WEB-R3: closed = the route returns to its first waypoint after the last. */
  setRouteClosed(routeId: string, closed: boolean): void {
    this.mutate((s) => {
      this.route(s, routeId).closed = closed
    })
  }

  /** Reference polyline length in metres (straight segments; NOT a planned path length). */
  routeLength(routeId: string): number {
    const r = this.route(this.state, routeId)
    const pos = r.point_refs
      .map((id) => this.state.points.find((p) => p.point_id === id)?.pose)
      .filter((p): p is Pose => Boolean(p))
    if (r.closed && pos.length > 2) pos.push(pos[0])
    let total = 0
    for (let i = 1; i < pos.length; i++) total += Math.hypot(pos[i].x - pos[i - 1].x, pos[i].y - pos[i - 1].y)
    return total
  }

  /**
   * Reverse the waypoint ORDER (each waypoint keeps its own arrival). Point headings are NOT
   * changed: a reversed route keeps the original yaw of every point, and the editor tells the
   * operator to confirm each arrival heading (no silent change of heading semantics).
   */
  reverseRoute(routeId: string): void {
    this.mutate((s) => {
      const r = this.route(s, routeId)
      r.point_refs.reverse()
      r.arrivals.reverse()
    })
  }

  linkCorridor(routeId: string, corridorId: string): void {
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (!s.corridors.some((c) => c.corridor_id === corridorId))
        throw new SceneEditError('ROUTE_CORRIDOR_REF_MISSING', corridorId)
      if (!r.corridor_refs.includes(corridorId)) r.corridor_refs.push(corridorId)
    })
  }

  private route(s: SceneState, id: string): Route {
    const r = s.routes.find((x) => x.route_id === id)
    if (!r) throw new SceneEditError('ROUTE_NOT_FOUND', id)
    return r
  }

  // ------------------------------------------------------------------ corridors (右车道)
  addCorridor(code: string, centerline: XY[], widthM: number): string {
    checkCode(code)
    if (centerline.length < 2) throw new SceneEditError('CORRIDOR_TOO_SHORT')
    if (!(widthM >= 0.5 && widthM <= 10))
      throw new SceneEditError('CORRIDOR_WIDTH_OUT_OF_RANGE', String(widthM))
    const line = centerline.map((v) => {
      const p = makePose(v.x, v.y, 0)
      return { x: p.x, y: p.y }
    })
    const id = newUuid()
    this.mutate((s) => {
      if (s.corridors.some((c) => c.code === code)) throw new SceneEditError('DUPLICATE_CORRIDOR_CODE', code)
      s.corridors.push({ corridor_id: id, code, kind: 'RIGHT_LANE', centerline: line, width_m: widthM })
    })
    return id
  }

  // ------------------------------------------------------------------ preview & validation
  /** Direction preview: ordered segments with heading (rad) for arrow rendering. */
  routeSegments(routeId: string): { from: XY; to: XY; heading: number }[] {
    const r = this.route(this.state, routeId)
    const pts = r.point_refs
      .map((ref) => this.state.points.find((p) => p.point_id === ref)?.pose)
      .filter((p): p is Pose => !!p)
    const seq = r.closed && pts.length > 2 ? [...pts, pts[0]] : pts
    return seq.slice(1).map((to, i) => ({
      from: { x: seq[i].x, y: seq[i].y },
      to: { x: to.x, y: to.y },
      heading: Math.atan2(to.y - seq[i].y, to.x - seq[i].x),
    }))
  }

  /** Right-lane polygon (lane sits on the right of travel direction). */
  corridorPolygon(corridorId: string): XY[] {
    const c = this.state.corridors.find((x) => x.corridor_id === corridorId)
    if (!c) throw new SceneEditError('CORRIDOR_NOT_FOUND', corridorId)
    const left: XY[] = []
    const right: XY[] = []
    c.centerline.forEach((p, i) => {
      const a = c.centerline[Math.max(0, i - 1)]
      const b = c.centerline[Math.min(c.centerline.length - 1, i + 1)]
      const len = Math.hypot(b.x - a.x, b.y - a.y) || 1
      // right normal of travel direction = (dy, -dx)
      const nx = (b.y - a.y) / len
      const ny = -(b.x - a.x) / len
      left.push({ x: p.x, y: p.y })
      right.push({ x: p.x + nx * c.width_m, y: p.y + ny * c.width_m })
    })
    return [...left, ...right.reverse()]
  }

  /**
   * Local pre-publish hints (server is authoritative). Traversability is never
   * claimed here: it stays PENDING_VERIFICATION until a real planner check.
   */
  validate(): Issue[] {
    const s = this.state
    const issues: Issue[] = []
    const ids = new Set(s.points.map((p) => p.point_id))
    const slotCodes = new Set(s.parking_slots.map((x) => x.code))
    const corridorIds = new Set(s.corridors.map((c) => c.corridor_id))
    for (const p of s.points) {
      if (p.parking_slot_code && !slotCodes.has(p.parking_slot_code))
        issues.push({ code: 'POINT_SLOT_REF_MISSING', ref: p.code, level: 'error' })
      if (this.grid && !this.grid.contains(p.pose))
        issues.push({ code: 'POINT_OUTSIDE_NAV_MAP', ref: p.code, level: 'error' })
    }
    for (const r of s.routes) {
      if (r.point_refs.length < 2) issues.push({ code: 'ROUTE_TOO_SHORT', ref: r.code, level: 'error' })
      if (r.arrivals.length !== r.point_refs.length)
        issues.push({ code: 'ROUTE_ARRIVALS_MISALIGNED', ref: r.code, level: 'error' })
      if (r.arrivals[r.arrivals.length - 1] !== 'STOP')
        issues.push({ code: 'ROUTE_FINAL_WAYPOINT_NOT_STOP', ref: r.code, level: 'error' })
      for (const ref of r.point_refs)
        if (!ids.has(ref)) issues.push({ code: 'ROUTE_POINT_REF_MISSING', ref: r.code, level: 'error' })
      r.point_refs.forEach((ref, i) => {
        if (i > 0 && r.point_refs[i - 1] === ref)
          issues.push({ code: 'ROUTE_REPEATED_ADJACENT_POINT', ref: r.code, level: 'error' })
      })
      for (const ref of r.corridor_refs)
        if (!corridorIds.has(ref))
          issues.push({ code: 'ROUTE_CORRIDOR_REF_MISSING', ref: r.code, level: 'error' })
    }
    const homePoints = s.points.filter((p) => p.kind === 'RETURN_HOME')
    if (homePoints.length === 0)
      issues.push({ code: 'RETURN_HOME_POINT_MISSING', ref: 'points', level: 'error' })
    // W1 §5.2: drafts may hold 0/many HOME for repair, but the hint must be explicit —
    // the SERVER refuses a publish with 0 (MISSING) or >1 (AMBIGUOUS) HOME points.
    if (homePoints.length > 1)
      issues.push({ code: 'RETURN_HOME_POINT_AMBIGUOUS', ref: 'points', level: 'error' })
    for (const slot of s.parking_slots) {
      try {
        validatePolygonRing(slot.polygon, slot.code)
      } catch (err) {
        if (err instanceof SceneEditError) issues.push({ code: err.code, ref: slot.code, level: 'error' })
      }
    }
    if (!s.nav_map.map_checksum)
      issues.push({ code: 'NAV_MAP_IDENTITY_INCOMPLETE', ref: 'nav_map', level: 'error' })
    issues.push({ code: 'TRAVERSABILITY_PENDING_VERIFICATION', ref: 'validation', level: 'warning' })
    return issues
  }

  /** SceneManifest DRAFT payload (contract 2.1.0-draft.3); digest stays null until server publish. */
  toManifest(createdAt = new Date().toISOString()): Record<string, unknown> {
    const issues = this.validate()
    const errors = issues.filter((i) => i.level === 'error')
    return {
      contract_version: CONTRACT_VERSION,
      kind: 'SceneManifest',
      ...structuredClone(this.state),
      validation: {
        schema_ok: true,
        references_ok: errors.length === 0,
        traversability: 'PENDING_VERIFICATION',
        traversability_evidence: null,
        checked_at: createdAt,
        issues: errors.map(({ code, ref }) => ({ code, ref })),
      },
      digest: null,
      created_at: createdAt,
      published_at: null,
      published_by: null,
    }
  }
}
