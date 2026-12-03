/**
 * WEB-FIRST G1：两个场景版本的差异比较（纯函数，可单测）。
 *
 * - 以稳定 UID（point_id / route_id / slot_id / corridor_id）配对，绝不按数组下标比较：
 *   重命名、重排、插入都不会把「修改」误判为「删除 + 新增」。
 * - 地图身份单独比较（导航图 / YAML SHA256、地图校验和、RAW / OPERATIONAL 展示层 SHA256、
 *   分辨率 / 原点 / 尺寸）——身份变化意味着两版不能直接视为同一张导航地图。
 * - 数值比较带容差（坐标 1 mm、角度 0.001 rad），避免浮点往返噪声造成虚假「修改」。
 */
import type { ServerScene } from '@/lib/scene-api'

export type DiffKind = 'ADDED' | 'REMOVED' | 'MODIFIED'
export interface FieldChange {
  field: string
  before: unknown
  after: unknown
}
export interface EntityDiff {
  kind: DiffKind
  uid: string
  code: string
  changes: FieldChange[]
}
export interface IdentityChange {
  field: string
  before: string | number | null
  after: string | number | null
}
export interface SceneDiff {
  base: { scene_id: string; version: string; status: string; revision: number }
  target: { scene_id: string; version: string; status: string; revision: number }
  /** 地图身份是否一致（导航图 / YAML / 校验和 / 展示层 / 几何参数全部一致） */
  same_map_identity: boolean
  identity: IdentityChange[]
  points: EntityDiff[]
  routes: EntityDiff[]
  parking_slots: EntityDiff[]
  corridors: EntityDiff[]
  summary: Record<'points' | 'routes' | 'parking_slots' | 'corridors', Record<DiffKind, number>>
}

const XY_EPS = 1e-3
const YAW_EPS = 1e-3

function numEq(a: number | null | undefined, b: number | null | undefined, eps: number): boolean {
  if (a == null || b == null) return a == b
  return Math.abs(a - b) <= eps
}
function yawEq(a: number, b: number): boolean {
  let d = (a - b) % (2 * Math.PI)
  if (d > Math.PI) d -= 2 * Math.PI
  if (d < -Math.PI) d += 2 * Math.PI
  return Math.abs(d) <= YAW_EPS
}
function polyEq(a: { x: number; y: number }[], b: { x: number; y: number }[]): boolean {
  return a.length === b.length && a.every((v, i) => numEq(v.x, b[i].x, XY_EPS) && numEq(v.y, b[i].y, XY_EPS))
}

function diffById<T>(
  before: readonly T[],
  after: readonly T[],
  uid: (x: T) => string,
  code: (x: T) => string,
  compare: (a: T, b: T) => FieldChange[],
): EntityDiff[] {
  const a = new Map(before.map((x) => [uid(x), x]))
  const b = new Map(after.map((x) => [uid(x), x]))
  const out: EntityDiff[] = []
  for (const [id, x] of b) {
    const old = a.get(id)
    if (!old) {
      out.push({ kind: 'ADDED', uid: id, code: code(x), changes: [] })
      continue
    }
    const changes = compare(old, x)
    if (changes.length) out.push({ kind: 'MODIFIED', uid: id, code: code(x), changes })
  }
  for (const [id, x] of a) if (!b.has(id)) out.push({ kind: 'REMOVED', uid: id, code: code(x), changes: [] })
  const order: Record<DiffKind, number> = { ADDED: 0, MODIFIED: 1, REMOVED: 2 }
  return out.sort((p, q) => order[p.kind] - order[q.kind] || p.code.localeCompare(q.code))
}

type Pt = ServerScene['points'][number]
type Rt = ServerScene['routes'][number]
type Sl = NonNullable<ServerScene['parking_slots']>[number]
type Co = NonNullable<ServerScene['corridors']>[number]

function pointChanges(a: Pt, b: Pt): FieldChange[] {
  const c: FieldChange[] = []
  if (a.code !== b.code) c.push({ field: 'code', before: a.code, after: b.code })
  if (a.kind !== b.kind) c.push({ field: 'kind', before: a.kind, after: b.kind })
  if (!numEq(a.x, b.x, XY_EPS) || !numEq(a.y, b.y, XY_EPS))
    c.push({ field: 'position', before: { x: a.x, y: a.y }, after: { x: b.x, y: b.y } })
  if (!yawEq(a.yaw, b.yaw)) c.push({ field: 'yaw', before: a.yaw, after: b.yaw })
  if (!numEq(a.xy_tolerance_m ?? null, b.xy_tolerance_m ?? null, 1e-6))
    c.push({ field: 'xy_tolerance_m', before: a.xy_tolerance_m ?? null, after: b.xy_tolerance_m ?? null })
  if (!numEq(a.yaw_tolerance_rad ?? null, b.yaw_tolerance_rad ?? null, 1e-6))
    c.push({
      field: 'yaw_tolerance_rad',
      before: a.yaw_tolerance_rad ?? null,
      after: b.yaw_tolerance_rad ?? null,
    })
  if ((a.slot_id ?? null) !== (b.slot_id ?? null))
    c.push({ field: 'slot_id', before: a.slot_id ?? null, after: b.slot_id ?? null })
  return c
}
function routeChanges(a: Rt, b: Rt): FieldChange[] {
  const c: FieldChange[] = []
  if (a.code !== b.code) c.push({ field: 'code', before: a.code, after: b.code })
  if (a.closed !== b.closed) c.push({ field: 'closed', before: a.closed, after: b.closed })
  const seq = (r: Rt) => r.points.map((p) => p.point_id).join(',')
  if (seq(a) !== seq(b))
    c.push({
      field: 'waypoints',
      before: a.points.map((p) => p.point_id),
      after: b.points.map((p) => p.point_id),
    })
  const arr = (r: Rt) => r.points.map((p) => p.arrival).join(',')
  if (seq(a) === seq(b) && arr(a) !== arr(b))
    c.push({
      field: 'arrivals',
      before: a.points.map((p) => p.arrival),
      after: b.points.map((p) => p.arrival),
    })
  const cor = (r: Rt) => [...(r.corridor_ids ?? [])].sort().join(',')
  if (cor(a) !== cor(b))
    c.push({ field: 'corridor_ids', before: a.corridor_ids ?? [], after: b.corridor_ids ?? [] })
  return c
}
function slotChanges(a: Sl, b: Sl): FieldChange[] {
  const c: FieldChange[] = []
  if (a.code !== b.code) c.push({ field: 'code', before: a.code, after: b.code })
  if (a.enabled !== b.enabled) c.push({ field: 'enabled', before: a.enabled, after: b.enabled })
  if (!polyEq(a.polygon, b.polygon)) c.push({ field: 'polygon', before: a.polygon, after: b.polygon })
  if (!numEq(a.center_x, b.center_x, XY_EPS) || !numEq(a.center_y, b.center_y, XY_EPS))
    c.push({
      field: 'center',
      before: { x: a.center_x, y: a.center_y },
      after: { x: b.center_x, y: b.center_y },
    })
  if (!yawEq(a.center_yaw, b.center_yaw))
    c.push({ field: 'center_yaw', before: a.center_yaw, after: b.center_yaw })
  return c
}
function corridorChanges(a: Co, b: Co): FieldChange[] {
  const c: FieldChange[] = []
  if (a.code !== b.code) c.push({ field: 'code', before: a.code, after: b.code })
  if (!numEq(a.width_m, b.width_m, 1e-6)) c.push({ field: 'width_m', before: a.width_m, after: b.width_m })
  if (!polyEq(a.centerline, b.centerline))
    c.push({ field: 'centerline', before: a.centerline, after: b.centerline })
  return c
}

function identityChanges(a: ServerScene, b: ServerScene): IdentityChange[] {
  const out: IdentityChange[] = []
  const push = (
    field: string,
    x: string | number | null | undefined,
    y: string | number | null | undefined,
  ) => {
    if ((x ?? null) !== (y ?? null)) out.push({ field, before: x ?? null, after: y ?? null })
  }
  push('map_code', a.map_code, b.map_code)
  push('nav_map.image_sha256', a.nav_map.image_sha256, b.nav_map.image_sha256)
  push('nav_map.yaml_sha256', a.nav_map.yaml_sha256, b.nav_map.yaml_sha256)
  push('nav_map.map_checksum', a.nav_map.map_checksum, b.nav_map.map_checksum)
  push('nav_map.resolution_m_per_px', a.nav_map.resolution_m_per_px, b.nav_map.resolution_m_per_px)
  push('nav_map.origin.x', a.nav_map.origin.x, b.nav_map.origin.x)
  push('nav_map.origin.y', a.nav_map.origin.y, b.nav_map.origin.y)
  push('nav_map.origin.yaw', a.nav_map.origin.yaw, b.nav_map.origin.yaw)
  push('nav_map.width_px', a.nav_map.width_px, b.nav_map.width_px)
  push('nav_map.height_px', a.nav_map.height_px, b.nav_map.height_px)
  for (const kind of ['OPERATIONAL', 'RAW'] as const) {
    const la = a.display_layers?.find((l) => l.kind === kind)
    const lb = b.display_layers?.find((l) => l.kind === kind)
    push(`display_layers.${kind}.sha256`, la?.sha256, lb?.sha256)
  }
  return out
}

function count(list: EntityDiff[]): Record<DiffKind, number> {
  return {
    ADDED: list.filter((d) => d.kind === 'ADDED').length,
    MODIFIED: list.filter((d) => d.kind === 'MODIFIED').length,
    REMOVED: list.filter((d) => d.kind === 'REMOVED').length,
  }
}

export function compareScenes(base: ServerScene, target: ServerScene): SceneDiff {
  const identity = identityChanges(base, target)
  const points = diffById(
    base.points,
    target.points,
    (p) => p.point_id,
    (p) => p.code,
    pointChanges,
  )
  const routes = diffById(
    base.routes,
    target.routes,
    (r) => r.route_id,
    (r) => r.code,
    routeChanges,
  )
  const parking_slots = diffById(
    base.parking_slots ?? [],
    target.parking_slots ?? [],
    (s) => s.slot_id,
    (s) => s.code,
    slotChanges,
  )
  const corridors = diffById(
    base.corridors ?? [],
    target.corridors ?? [],
    (c) => c.corridor_id,
    (c) => c.code,
    corridorChanges,
  )
  const head = (s: ServerScene) => ({
    scene_id: s.scene_id,
    version: s.version,
    status: s.status,
    revision: s.revision,
  })
  return {
    base: head(base),
    target: head(target),
    same_map_identity: identity.length === 0,
    identity,
    points,
    routes,
    parking_slots,
    corridors,
    summary: {
      points: count(points),
      routes: count(routes),
      parking_slots: count(parking_slots),
      corridors: count(corridors),
    },
  }
}

export function isEmptyDiff(d: SceneDiff): boolean {
  return (
    d.same_map_identity &&
    !d.points.length &&
    !d.routes.length &&
    !d.parking_slots.length &&
    !d.corridors.length
  )
}
