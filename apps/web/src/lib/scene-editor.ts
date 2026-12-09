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

/**
 * W1 §5.2: shows a degenerate ring's vertex mean only as a fallback; the primary
 * result is the shoelace centroid. Importing/renumbering MUST use this same algorithm
 * (§7.2.5：不要用简单顶点平均冒充凹多边形质心)。
 */
/**
 * 严格内部点测试：边界上的点不算“内部”（相邻车位共边不产生重叠警告）。
 */
export function pointInPolygonStrict(p: XY, poly: readonly XY[]): boolean {
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const a = poly[i]
    const b = poly[j]
    const cross = (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x)
    // 点在边界线上 → 非严格内部
    if (
      Math.abs(cross) <= EPS &&
      p.x >= Math.min(a.x, b.x) &&
      p.x <= Math.max(a.x, b.x) &&
      p.y >= Math.min(a.y, b.y) &&
      p.y <= Math.max(a.y, b.y)
    ) {
      return false
    }
    if (a.y > p.y !== b.y > p.y && p.x < ((b.x - a.x) * (p.y - a.y)) / (b.y - a.y) + a.x) {
      inside = !inside
    }
  }
  return inside
}

/** proper 相交（不含共线接触）：相邻车位共边不算重叠 */
function properCross(a: XY, b: XY, c: XY, d: XY): boolean {
  const o1 = cross(b.x - a.x, b.y - a.y, c.x - a.x, c.y - a.y)
  const o2 = cross(b.x - a.x, b.y - a.y, d.x - a.x, d.y - a.y)
  const o3 = cross(d.x - c.x, d.y - c.y, a.x - c.x, a.y - c.y)
  const o4 = cross(d.x - c.x, d.y - c.y, b.x - c.x, b.y - c.y)
  return o1 * o2 < -EPS && o3 * o4 < -EPS
}

/** B2 §7.2.7：严格内部重叠（proper 相交或顶点严格在对方内部）；共边相邻 → false。 */
export function polygonsOverlap(a: readonly XY[], b: readonly XY[]): boolean {
  const n = a.length
  const m = b.length
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < m; j++) {
      if (properCross(a[i], a[(i + 1) % n], b[j], b[(j + 1) % m])) return true
    }
  }
  if (a.some((v) => pointInPolygonStrict(v, b))) return true
  if (b.some((v) => pointInPolygonStrict(v, a))) return true
  return false
}

export interface RenumberChange {
  slot_id: string
  from: string
  to: string
}

export interface RenumberProposal {
  zone: string
  directionDeg: number
  changes: RenumberChange[]
  conflicts: Array<{ slot_id: string; to: string; reason: string }>
}

/**
 * B2 §7.3 编号提案（纯预览，不写入）：Zone 人工指定；行聚类按垂直方向间隙
 * （>1 m 分新行）——辅助候选而非事实；行内按指定方向投影排序；提案可重复、稳定。
 * `extraCodes` 为未参与重排的现有车位（冲突检测用，绝不静默改写）。
 */
export function proposeRenumber(
  slots: ParkingSlot[],
  zone: string,
  directionDeg: number,
  extraCodes: ParkingSlot[] = [],
): RenumberProposal {
  if (!/^[A-Za-z0-9]{1,8}$/.test(zone)) throw new SceneEditError('ZONE_INVALID', zone)
  const rad = normalizeYaw((directionDeg * Math.PI) / 180)
  const dir = { x: Math.cos(rad), y: Math.sin(rad) }
  const perp = { x: -Math.sin(rad), y: Math.cos(rad) }
  const proj = slots.map((s) => ({
    s,
    along: s.center.x * dir.x + s.center.y * dir.y,
    across: s.center.x * perp.x + s.center.y * perp.y,
  }))
  proj.sort((a, b) => a.across - b.across)
  const ROW_GAP_M = 1.0
  const rows: (typeof proj)[] = []
  let cur: typeof proj = []
  for (const p of proj) {
    if (cur.length && Math.abs(p.across - cur[cur.length - 1].across) > ROW_GAP_M) {
      rows.push(cur)
      cur = []
    }
    cur.push(p)
  }
  if (cur.length) rows.push(cur)
  const changes: RenumberChange[] = []
  let rowNo = 0
  for (const row of rows) {
    rowNo += 1
    row.sort((a, b) => a.along - b.along)
    let idx = 0
    for (const p of row) {
      idx += 1
      changes.push({
        slot_id: p.s.slot_id,
        from: p.s.code,
        to: `${zone}-${String(rowNo).padStart(2, '0')}-${String(idx).padStart(3, '0')}`,
      })
    }
  }
  const inScope = new Set(slots.map((s) => s.slot_id))
  const conflicts = extraCodes
    .filter((s) => !inScope.has(s.slot_id))
    .filter((s) => changes.some((c) => c.to === s.code))
    .map((s) => ({ slot_id: s.slot_id, to: s.code, reason: 'CODE_IN_USE_BY_OTHER_SLOT' }))
  return { zone, directionDeg, changes, conflicts }
}

export function polygonCentroid(poly: readonly XY[]): XY {
  let area = 0
  let cx = 0
  let cy = 0
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i]
    const b = poly[(i + 1) % poly.length]
    const w = a.x * b.y - b.x * a.y
    area += w
    cx += (a.x + b.x) * w
    cy += (a.y + b.y) * w
  }
  if (Math.abs(area) < 1e-9) {
    const n = poly.length || 1
    return {
      x: poly.reduce((s, p) => s + p.x, 0) / n,
      y: poly.reduce((s, p) => s + p.y, 0) / n,
    }
  }
  return { x: cx / (3 * area), y: cy / (3 * area) }
}

function checkCode(code: string): void {
  if (!CODE.test(code)) throw new SceneEditError('CODE_INVALID', code)
}

const MAX_HISTORY = 200
/** 与服务端 PointIn 上限一致（xy ≤ 2 m，yaw ≤ π） */
const TOLERANCE_LIMIT = { xy_tolerance_m: 2, yaw_tolerance_rad: Math.PI } as const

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

  /**
   * B1 §6.3：新增/移动点位必须落在地图边界内——越界拒绝，绝不 clamp 到地图边缘。
   * NavMapGrid.contains 为严格 cell 边界（col/row ∈ [0,w)×[0,h)）：右/上边界越界，左/下边界合法。
   * 无 grid 的编辑器（历史构造）不做边界检查。
   */
  private assertInBounds(p: Pose): void {
    if (this.grid && !this.grid.contains({ x: p.x, y: p.y })) {
      throw new SceneEditError('POINT_OUTSIDE_NAV_MAP', `${p.x.toFixed(3)},${p.y.toFixed(3)}`)
    }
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
    this.assertInBounds(pose)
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
    patch: Partial<Pick<ScenePoint, 'code' | 'kind' | 'parking_slot_code'>> & {
      x?: number
      y?: number
      yaw?: number
      /** null 清除容差（回到服务器默认）；数值须 >0 且不超过服务端上限 */
      xy_tolerance_m?: number | null
      yaw_tolerance_rad?: number | null
    },
  ): void {
    if (patch.code !== undefined) checkCode(patch.code)
    // B1：位置改动（x/y）必须在地图边界内；仅 yaw/编号/容差改动不触发边界检查
    if (patch.x !== undefined || patch.y !== undefined) {
      const p = this.state.points.find((q) => q.point_id === id)
      if (p) this.assertInBounds(makePose(patch.x ?? p.pose.x, patch.y ?? p.pose.y, patch.yaw ?? p.pose.yaw))
    }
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
        if (v === null) {
          delete p[key]
          continue
        }
        if (!Number.isFinite(v) || v <= 0 || v > TOLERANCE_LIMIT[key])
          throw new SceneEditError('TOLERANCE_INVALID', key)
        p[key] = v
      }
    })
  }

  /**
   * WEB-FIRST G1：恢复本地未保存备份（刷新/保存失败后不丢修改）。只替换点位/车位/路线/走廊，
   * 场景身份与导航地图身份必须与当前服务器版本一致，否则拒绝（不把旧地图上的编辑套到新地图）。
   * 一次撤销可回到恢复前。
   */
  replaceContent(
    next: Pick<SceneState, 'scene_id' | 'nav_map' | 'points' | 'parking_slots' | 'routes' | 'corridors'>,
  ): void {
    if (next.scene_id !== this.state.scene_id) throw new SceneEditError('SCENE_ID_MISMATCH', next.scene_id)
    if (next.nav_map.image_sha256 !== this.state.nav_map.image_sha256)
      throw new SceneEditError('NAV_MAP_IDENTITY_MISMATCH', next.nav_map.image_sha256)
    this.mutate((s) => {
      s.points = structuredClone(next.points)
      s.parking_slots = structuredClone(next.parking_slots)
      s.routes = structuredClone(next.routes)
      s.corridors = structuredClone(next.corridors)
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
  private appliedRowOps = new Set<string>()

  /**
   * R002 B4 (PARK-06): Apply a pre-validated parking row batch in ONE atomic undo/redo step.
   * Idempotent on operationId so retries never duplicate slots.
   */
  applyParkingRowBatch(slots: readonly ParkingSlot[], operationId?: string): string[] {
    if (operationId && this.appliedRowOps.has(operationId)) {
      return []
    }
    if (slots.length === 0) return []
    const addedIds: string[] = []
    this.mutate((s) => {
      const existingCodes = new Set(s.parking_slots.map((x) => x.code))
      for (const slot of slots) {
        checkCode(slot.code)
        if (existingCodes.has(slot.code)) {
          throw new SceneEditError('DUPLICATE_SLOT_CODE', slot.code)
        }
        existingCodes.add(slot.code)
        const clone = structuredClone(slot)
        s.parking_slots.push(clone)
        addedIds.push(clone.slot_id)
      }
    })
    if (operationId) this.appliedRowOps.add(operationId)
    return addedIds
  }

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

  /** WEB-FIRST G1：解除路线与走廊的关联（走廊本身保留）。 */
  unlinkCorridor(routeId: string, corridorId: string): void {
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (!r.corridor_refs.includes(corridorId))
        throw new SceneEditError('ROUTE_CORRIDOR_NOT_LINKED', corridorId)
      r.corridor_refs = r.corridor_refs.filter((id) => id !== corridorId)
    })
  }

  /**
   * WEB-FIRST G1：删除整条路线（一次撤销可恢复）。路线点位保留（点位可能被其他路线引用）；
   * 服务器写入以整份草稿 PUT 为准（DELETE /routes/{id} 同语义，均受 expected_revision 保护）。
   */
  deleteRoute(routeId: string): void {
    this.mutate((s) => {
      const before = s.routes.length
      s.routes = s.routes.filter((r) => r.route_id !== routeId)
      if (s.routes.length === before) throw new SceneEditError('ROUTE_NOT_FOUND', routeId)
    })
  }

  /**
   * WEB-FIRST G1：复制路线——新 route_id（稳定 UID 不复用）、指定新编号，
   * 航点顺序 / 停靠属性 / 闭合 / 走廊关联原样复制。
   */
  copyRoute(routeId: string, code: string): string {
    checkCode(code)
    const id = newUuid()
    this.mutate((s) => {
      const src = this.route(s, routeId)
      if (s.routes.some((r) => r.code === code)) throw new SceneEditError('DUPLICATE_ROUTE_CODE', code)
      s.routes.push({
        route_id: id,
        code,
        point_refs: [...src.point_refs],
        arrivals: [...src.arrivals],
        closed: src.closed,
        corridor_refs: [...src.corridor_refs],
      })
    })
    return id
  }

  /** WEB-FIRST G1：在路线指定位置插入航点（默认 PASS_THROUGH；末尾插入为 STOP）。 */
  insertRouteRef(routeId: string, index: number, pointId: string): void {
    this.mutate((s) => {
      const r = this.route(s, routeId)
      if (!s.points.some((p) => p.point_id === pointId))
        throw new SceneEditError('ROUTE_POINT_REF_MISSING', pointId)
      if (index < 0 || index > r.point_refs.length)
        throw new SceneEditError('ROUTE_INDEX_OUT_OF_RANGE', String(index))
      if (r.point_refs[index - 1] === pointId || r.point_refs[index] === pointId)
        throw new SceneEditError('ROUTE_REPEATED_ADJACENT_POINT', pointId)
      const atEnd = index === r.point_refs.length
      r.point_refs.splice(index, 0, pointId)
      r.arrivals.splice(index, 0, atEnd ? 'STOP' : 'PASS_THROUGH')
    })
  }

  /** B2 §7.3：显式批量重编号（一次撤销）；冲突项跳过（不静默改写已有编号）；同步点位关联（K02）。 */
  applyRenumber(proposal: RenumberProposal): void {
    const skip = new Set(proposal.conflicts.map((c) => c.slot_id))
    const patch = proposal.changes.filter((c) => !skip.has(c.slot_id))
    if (!patch.length) return
    this.mutate((s) => {
      for (const c of patch) {
        const slot = s.parking_slots.find((x) => x.slot_id === c.slot_id)
        if (!slot) throw new SceneEditError('SLOT_NOT_FOUND', c.slot_id)
        if (s.parking_slots.some((x) => x.code === c.to && x.slot_id !== c.slot_id)) {
          throw new SceneEditError('DUPLICATE_SLOT_CODE', c.to)
        }
        slot.code = c.to
        for (const p of s.points) {
          if (p.parking_slot_code === c.from) p.parking_slot_code = c.to
        }
      }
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

  /**
   * WEB-FIRST G1：走廊编辑——编号 / 宽度 / 中心线（整体替换）一次撤销一步。
   * 宽度范围与服务端一致（0.5–10 m）；中心线 ≥2 点、相邻点不重合、坐标合法。
   * 中心线顺序即通行方向（右车道在行进方向右侧），反向需显式 reverseCorridor。
   */
  updateCorridor(id: string, patch: { code?: string; width_m?: number; centerline?: XY[] }): void {
    if (patch.code !== undefined) checkCode(patch.code)
    if (patch.width_m !== undefined && !(patch.width_m >= 0.5 && patch.width_m <= 10))
      throw new SceneEditError('CORRIDOR_WIDTH_OUT_OF_RANGE', String(patch.width_m))
    const line = patch.centerline?.map((v) => {
      const p = makePose(v.x, v.y, 0)
      return { x: p.x, y: p.y }
    })
    if (line) {
      if (line.length < 2) throw new SceneEditError('CORRIDOR_TOO_SHORT')
      for (let i = 1; i < line.length; i++) {
        if (Math.hypot(line[i].x - line[i - 1].x, line[i].y - line[i - 1].y) <= 1e-6)
          throw new SceneEditError('CORRIDOR_DUPLICATE_VERTEX', String(i))
      }
    }
    this.mutate((s) => {
      const c = s.corridors.find((x) => x.corridor_id === id)
      if (!c) throw new SceneEditError('CORRIDOR_NOT_FOUND', id)
      if (patch.code !== undefined && patch.code !== c.code && s.corridors.some((x) => x.code === patch.code))
        throw new SceneEditError('DUPLICATE_CORRIDOR_CODE', patch.code)
      if (patch.code !== undefined) c.code = patch.code
      if (patch.width_m !== undefined) c.width_m = patch.width_m
      if (line) c.centerline = line
    })
  }

  /** WEB-FIRST G1：反转走廊通行方向（中心线顺序反转 → 右车道换到另一侧）。 */
  reverseCorridor(id: string): void {
    const c = this.state.corridors.find((x) => x.corridor_id === id)
    if (!c) throw new SceneEditError('CORRIDOR_NOT_FOUND', id)
    this.updateCorridor(id, { centerline: [...c.centerline].reverse() })
  }

  /** WEB-FIRST G1：删除走廊；仍被路线引用时拒绝（先解除关联，不静默断引用）。 */
  deleteCorridor(id: string): void {
    this.mutate((s) => {
      const user = s.routes.find((r) => r.corridor_refs.includes(id))
      if (user) throw new SceneEditError('CORRIDOR_REFERENCED_BY_ROUTE', user.code)
      const before = s.corridors.length
      s.corridors = s.corridors.filter((c) => c.corridor_id !== id)
      if (s.corridors.length === before) throw new SceneEditError('CORRIDOR_NOT_FOUND', id)
    })
  }

  // ------------------------------------------------------------------ slot vertices
  /** WEB-FIRST G1：在 index 后插入顶点（边中点），几何重新严格校验。 */
  insertSlotVertex(id: string, afterIndex: number): void {
    const slot = this.state.parking_slots.find((x) => x.slot_id === id)
    if (!slot) throw new SceneEditError('SLOT_NOT_FOUND', id)
    if (afterIndex < 0 || afterIndex >= slot.polygon.length)
      throw new SceneEditError('SLOT_VERTEX_INDEX_OUT_OF_RANGE', String(afterIndex))
    const a = slot.polygon[afterIndex]
    const b = slot.polygon[(afterIndex + 1) % slot.polygon.length]
    const poly = slot.polygon.map((v) => ({ ...v }))
    poly.splice(afterIndex + 1, 0, { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 })
    this.updateSlot(id, { polygon: poly })
  }

  /** WEB-FIRST G1：删除顶点；少于 3 个顶点 / 产生自交时拒绝（不保存无效多边形）。 */
  removeSlotVertex(id: string, index: number): void {
    const slot = this.state.parking_slots.find((x) => x.slot_id === id)
    if (!slot) throw new SceneEditError('SLOT_NOT_FOUND', id)
    if (index < 0 || index >= slot.polygon.length)
      throw new SceneEditError('SLOT_VERTEX_INDEX_OUT_OF_RANGE', String(index))
    if (slot.polygon.length <= 3) throw new SceneEditError('POLYGON_TOO_FEW_VERTICES', `${slot.code}:3`)
    this.updateSlot(id, { polygon: slot.polygon.filter((_, i) => i !== index) })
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
      // B2 §7.2.4：顶点必须 finite 且在地图有效范围内（fail-closed 提示）
      if (this.grid) {
        const outside = slot.polygon.filter((v) => !this.grid!.contains({ x: v.x, y: v.y }))
        if (outside.length > 0) {
          issues.push({ code: 'SLOT_VERTEX_OUTSIDE_NAV_MAP', ref: slot.code, level: 'error' })
        }
      }
      // B2 §7.2.5：中心必须与 polygon 质心一致（同一算法校验，不简单顶点平均）
      const c = polygonCentroid(slot.polygon)
      if (Math.hypot(c.x - slot.center.x, c.y - slot.center.y) > 0.01) {
        issues.push({ code: 'SLOT_CENTER_INCONSISTENT', ref: slot.code, level: 'error' })
      }
    }
    // B2 §7.2.7：重叠先警告（不擅自禁止——可能存在临时/特殊车位）
    for (let i = 0; i < s.parking_slots.length; i++) {
      for (let j = i + 1; j < s.parking_slots.length; j++) {
        if (polygonsOverlap(s.parking_slots[i].polygon, s.parking_slots[j].polygon)) {
          issues.push({
            code: 'SLOT_OVERLAP',
            ref: `${s.parking_slots[i].code}/${s.parking_slots[j].code}`,
            level: 'warning',
          })
        }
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
