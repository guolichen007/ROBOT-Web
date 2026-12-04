/**
 * R002 DAY06-A6 §A1 — 1 m 右侧作业停车姿态纯几何（前端镜像；服务端同名公式见
 * apps/api/app/modules/scenes/operation_geometry.py，两者用同一 SIM fixture 对拍）。
 *
 * 名义设计（OWNER 2026-12-02，废止旧 0.20–0.30 m 设计）：
 *   前进方向右侧闭合车身外缘到目标车辆外缘净距 NOMINAL_OPERATION_GAP_M = 1.0 m；
 *   门帘展开 DOOR_DEPTH_M = 0.50 m（OWNER 提供，实际机构扫掠待测）。
 * 车体长 3.0 m、宽 1.5 m 为 R3 候选假设；名义展开后剩余 0.5 m 不等同安全认证或
 * 实际最小保证净距。所有计算为规划/预览（planned / nominal），measured 字段一律
 * null，直到现场实测证据进入。
 *
 * 坐标系与任务书一致：f=(cos yaw, sin yaw) 车前向，r=(sin yaw, −cos yaw) 右侧向。
 * 误差预算（平行边界、航向误差绝对值 a ≤ 20°）：
 *   横向额外包络 = 1.5·sin(a) + 0.75·cos(a) − 0.75
 * 现 TEB xy=0.2 m / yaw=0.2 rad 时名义展开间隙仅 1−0.5−0.2−0.283 ≈ 0.017 m（未计地图/测量误差）。
 */
import type { NavMapGrid, RasterInfo } from '@/lib/nav-map'
import {
  detectRectangle,
  makePose,
  validatePolygonRing,
  type ParkingSlot,
  type Pose,
} from '@/lib/scene-editor'
import type { XY } from '@/lib/scene-editor'

/** R002 车体外形（G2-B）：3.0×1.5 m 为 `mecanum_car_real_dual_lidar.urdf` base_link box 的
 * 源码名义值，不是现场测量/认证值。旧 `web_nav/config.js` 注释 2.21×1.45 与该 URDF 冲突，
 * 以 URDF 为准（车辆仓库侧注释修正已登记 docs/agent-state，不在本仓库）。 */
export const VEHICLE_LENGTH_M = 3.0
export const VEHICLE_WIDTH_M = 1.5
/** OWNER 名义净距：右侧闭合车身外缘到目标车辆外缘 1.0 m。 */
export const NOMINAL_OPERATION_GAP_M = 1.0
/** OWNER 门帘展开 0.50 m；实际机构扫掠/风载/限位待测。 */
export const DOOR_DEPTH_M = 0.5
/** 现车端 TEB 参数（信息展示，不作为本模块的放宽依据）。 */
export const PLANNING_XY_TOLERANCE_M = 0.2
export const PLANNING_YAW_TOLERANCE_RAD = 0.2
/** 平行边界误差模型的适用上限（>20° 时预算模型不成立，返回 null 而非猜测）。 */
export const BOUNDARY_PARALLEL_TOLERANCE_RAD = (20 * Math.PI) / 180

export type OperationCheckLevel = 'error' | 'warning'
export interface OperationCheck {
  code: string
  ref: string
  level: OperationCheckLevel
  detail: string
}

export function forwardVector(yaw: number): XY {
  return { x: Math.cos(yaw), y: Math.sin(yaw) }
}
export function rightVector(yaw: number): XY {
  return { x: Math.sin(yaw), y: -Math.cos(yaw) }
}

/**
 * 车体四角经刚体变换到 map 系（任务书约定：局部 +x = 前向 f=(cos yaw, sin yaw)，
 * 局部 +y = 右侧 r=(sin yaw, −cos yaw)）。顺序 [前左, 前右, 后右, 后左]。
 */
export function vehicleCorners(pose: Pose, length = VEHICLE_LENGTH_M, width = VEHICLE_WIDTH_M): XY[] {
  const c = Math.cos(pose.yaw)
  const s = Math.sin(pose.yaw)
  const corners: XY[] = []
  for (const [lx, ly] of [
    [length / 2, -width / 2],
    [length / 2, width / 2],
    [-length / 2, width / 2],
    [-length / 2, -width / 2],
  ] as const) {
    corners.push({ x: pose.x + lx * c + ly * s, y: pose.y + lx * s - ly * c })
  }
  return corners
}

/**
 * 门帘展开候选带：右侧长边整条外移 DOOR_DEPTH_M（门实际沿车长范围未提供 →
 * 用整个右侧长边 0.5 m 带作为保守预览，标注 CANDIDATE，不用于真实放行）。
 */
export function doorBandCorners(
  pose: Pose,
  depth = DOOR_DEPTH_M,
  length = VEHICLE_LENGTH_M,
  width = VEHICLE_WIDTH_M,
): XY[] {
  const r = rightVector(pose.yaw)
  const [, fr, rr] = vehicleCorners(pose, length, width) // [前左, 前右, 后右, 后左]
  return [
    fr,
    { x: fr.x + depth * r.x, y: fr.y + depth * r.y },
    { x: rr.x + depth * r.x, y: rr.y + depth * r.y },
    rr,
  ]
}

/**
 * 平行边界横向额外包络（任务书误差公式）：a 为航向误差绝对值（rad），仅 a ≤ 20° 有效；
 * 超出返回 null（模型不成立，不伪造数值）。
 */
export function lateralEnvelopeExtraM(yawErrorAbsRad: number): number | null {
  if (!Number.isFinite(yawErrorAbsRad) || yawErrorAbsRad < 0) return null
  if (yawErrorAbsRad > BOUNDARY_PARALLEL_TOLERANCE_RAD) return null
  const a = yawErrorAbsRad
  return (VEHICLE_LENGTH_M / 2) * Math.sin(a) + (VEHICLE_WIDTH_M / 2) * Math.cos(a) - VEHICLE_WIDTH_M / 2
}

export interface GapBudget {
  nominal_gap_m: number
  door_depth_m: number
  planning_xy_tolerance_m: number
  planning_yaw_tolerance_rad: number
  lateral_envelope_extra_m: number | null
  /** 名义展开间隙（1 − 门 0.5 − xy 0.2 − 横向包络）；模型不适用时 null。 */
  remaining_nominal_m: number | null
}

export function operationGapBudget(yawErrorAbsRad = PLANNING_YAW_TOLERANCE_RAD): GapBudget {
  const extra = lateralEnvelopeExtraM(yawErrorAbsRad)
  return {
    nominal_gap_m: NOMINAL_OPERATION_GAP_M,
    door_depth_m: DOOR_DEPTH_M,
    planning_xy_tolerance_m: PLANNING_XY_TOLERANCE_M,
    planning_yaw_tolerance_rad: PLANNING_YAW_TOLERANCE_RAD,
    lateral_envelope_extra_m: extra,
    remaining_nominal_m:
      extra == null ? null : NOMINAL_OPERATION_GAP_M - DOOR_DEPTH_M - PLANNING_XY_TOLERANCE_M - extra,
  }
}

export interface BoundaryEdge {
  index: number
  from: XY
  to: XY
}

export type RightSideSuggestion =
  | { ok: true; pose: Pose; q: XY; boundaryEdge: BoundaryEdge }
  | { ok: false; code: string; detail: string }

/**
 * “生成右侧作业点建议”（编辑页）：仅支持矩形车位 + 用户明确选定靠车道一侧边界边。
 * q = 边界边中点（边界点，不是车位中心），yaw 使 r 指向车位内侧，车辆中心
 * p = q − (0.75 + 1.0)·r —— 车体右外缘距目标边界 1.0 m。
 * 不规则多边形、目标左侧（side='left'）、退化边一律拒绝，不自动选边。
 */
export function suggestRightSideOperationPoint(
  slot: ParkingSlot,
  edgeIndex: number,
  side: 'right' | 'left' = 'right',
): RightSideSuggestion {
  if (side === 'left')
    return {
      ok: false,
      code: 'OPERATION_LEFT_SIDE_NOT_SUPPORTED',
      detail: '目标位于车辆左侧时本建议不可用，请手动编辑作业点姿态',
    }
  try {
    validatePolygonRing(slot.polygon, slot.code)
  } catch (err) {
    return { ok: false, code: (err as Error).message.split(':')[0], detail: '车位多边形无效，拒绝生成建议' }
  }
  const rect = detectRectangle(slot.polygon)
  if (!rect)
    return {
      ok: false,
      code: 'OPERATION_SLOT_NOT_RECTANGULAR',
      detail: '非矩形/转角车位不自动选边，请手动编辑作业点姿态',
    }
  if (!Number.isInteger(edgeIndex) || edgeIndex < 0 || edgeIndex > 3)
    return { ok: false, code: 'OPERATION_BOUNDARY_EDGE_INVALID', detail: '边界边序号无效' }
  const a = slot.polygon[edgeIndex]
  const b = slot.polygon[(edgeIndex + 1) % slot.polygon.length]
  const dx = b.x - a.x
  const dy = b.y - a.y
  const len = Math.hypot(dx, dy)
  if (len < 1e-6) return { ok: false, code: 'OPERATION_BOUNDARY_EDGE_DEGENERATE', detail: '边界边长度为零' }
  // 单位内法线（先按 CCW 约定取 (dy,−dx)，再用形心方向校正，与绕向无关）
  let nx = dy / len
  let ny = -dx / len
  const centroid = slot.polygon.reduce(
    (acc, v) => ({ x: acc.x + v.x / slot.polygon.length, y: acc.y + v.y / slot.polygon.length }),
    { x: 0, y: 0 },
  )
  const q = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
  if (nx * (centroid.x - q.x) + ny * (centroid.y - q.y) < 0) {
    nx = -nx
    ny = -ny
  }
  // 要求右向量 r = 内法线 n：r=(sin yaw, −cos yaw) ⇒ yaw = atan2(nx, −ny)
  const yaw = Math.atan2(nx, -ny)
  const offset = VEHICLE_WIDTH_M / 2 + NOMINAL_OPERATION_GAP_M
  const p = { x: q.x - offset * nx, y: q.y - offset * ny }
  return {
    ok: true,
    pose: makePose(p.x, p.y, yaw),
    q,
    boundaryEdge: { index: edgeIndex, from: { ...a }, to: { ...b } },
  }
}

// ---------------------------------------------------------------- 包络相交检查（纯几何）

const EPS = 1e-9

function cross(ax: number, ay: number, bx: number, by: number): number {
  return ax * by - ay * bx
}

/** 线段相交（含共线重叠），与 scene-editor 车位环校验同一判定口径。 */
export function segmentsIntersect(p1: XY, p2: XY, p3: XY, p4: XY): boolean {
  const o1 = cross(p2.x - p1.x, p2.y - p1.y, p3.x - p1.x, p3.y - p1.y)
  const o2 = cross(p2.x - p1.x, p2.y - p1.y, p4.x - p1.x, p4.y - p1.y)
  const o3 = cross(p4.x - p3.x, p4.y - p3.y, p1.x - p3.x, p1.y - p3.y)
  const o4 = cross(p4.x - p3.x, p4.y - p3.y, p2.x - p3.x, p2.y - p3.y)
  if (o1 * o2 < -EPS && o3 * o4 < -EPS) return true
  if (Math.abs(o1) <= EPS && Math.abs(o2) <= EPS) {
    const abx = p2.x - p1.x
    const aby = p2.y - p1.y
    const len2 = abx * abx + aby * aby
    const tc = len2 > 0 ? ((p3.x - p1.x) * abx + (p3.y - p1.y) * aby) / len2 : 0
    const td = len2 > 0 ? ((p4.x - p1.x) * abx + (p4.y - p1.y) * aby) / len2 : 0
    if (Math.max(0, Math.min(tc, td)) < Math.min(1, Math.max(tc, td)) - EPS) return true
  }
  return false
}

export function pointInPolygon(p: XY, poly: readonly XY[]): boolean {
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const a = poly[i]
    const b = poly[j]
    const intersect = a.y > p.y !== b.y > p.y && p.x < ((b.x - a.x) * (p.y - a.y)) / (b.y - a.y) + a.x
    if (intersect) inside = !inside
  }
  return inside
}

export function polygonsIntersect(a: readonly XY[], b: readonly XY[]): boolean {
  for (let i = 0; i < a.length; i++) {
    const a1 = a[i]
    const a2 = a[(i + 1) % a.length]
    for (let j = 0; j < b.length; j++) {
      if (segmentsIntersect(a1, a2, b[j], b[(j + 1) % b.length])) return true
    }
  }
  return a.some((p) => pointInPolygon(p, b)) || b.some((p) => pointInPolygon(p, a))
}

/** 两条无向直线（单位方向 d1/d2）夹角的较小值（rad，∈ [0, π/2]）。 */
export function unsignedAngleBetween(d1: XY, d2: XY): number {
  const dot = Math.max(-1, Math.min(1, d1.x * d2.x + d1.y * d2.y))
  const a = Math.acos(Math.abs(dot))
  return a > Math.PI / 2 ? Math.PI - a : a
}

export interface BoundaryRelation {
  /** 计划边界净距（右外缘到边界线）；边界不可用/不平行时为 null。 */
  gap: number | null
  edge: BoundaryEdge | null
  code: string | null
  detail: string | null
}

/**
 * 从车位各边中确定“该姿态面对的边界”：与车头方向夹角 ≤ 20° 且在车辆右侧的边中，
 * 取右外缘中点沿线到边中点距离最小者（确定性：并列取最小序号）。
 */
export function boundaryRelation(pose: Pose, slot: ParkingSlot | null): BoundaryRelation {
  if (!slot) return { gap: null, edge: null, code: 'OPERATION_NO_BOUNDARY', detail: '未关联车位边界' }
  const f = forwardVector(pose.yaw)
  const r = rightVector(pose.yaw)
  const [, fr, rr] = vehicleCorners(pose) // 右外缘 = 前右角–后右角连线
  const rightMid = { x: (fr.x + rr.x) / 2, y: (fr.y + rr.y) / 2 }
  let best: { gap: number; edge: BoundaryEdge; parallel: boolean } | null = null
  for (let i = 0; i < slot.polygon.length; i++) {
    const a = slot.polygon[i]
    const b = slot.polygon[(i + 1) % slot.polygon.length]
    const dx = b.x - a.x
    const dy = b.y - a.y
    const len = Math.hypot(dx, dy)
    if (len < 1e-6) continue
    const d = { x: dx / len, y: dy / len }
    if (unsignedAngleBetween(f, d) > BOUNDARY_PARALLEL_TOLERANCE_RAD) continue
    const q = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
    if (r.x * (q.x - pose.x) + r.y * (q.y - pose.y) <= 0) continue // 边必须在作业右侧
    // 车体右外缘所在直线到边中点的带符号距离（沿 r 正方向为正）
    const gap = r.x * (q.x - rightMid.x) + r.y * (q.y - rightMid.y)
    if (best === null || gap < best.gap || (Math.abs(gap - best.gap) <= EPS && i < best.edge.index)) {
      best = { gap, edge: { index: i, from: { ...a }, to: { ...b } }, parallel: true }
    }
  }
  if (!best)
    return {
      gap: null,
      edge: null,
      code: 'OPERATION_BOUNDARY_EDGE_AMBIGUOUS',
      detail: '该姿态右侧无平行车位边界，计划边界距离不可计算',
    }
  return { gap: best.gap, edge: best.edge, code: null, detail: null }
}

// ---------------------------------------------------------------- 栅格采样（本地预览）

export interface GridSample {
  free: number
  occupied: number
  unknown: number
  sampled: number
}

const MAX_SAMPLES = 250_000

/**
 * 多边形区域栅格采样：按像素步进、格心判内，统计 free/occupied/unknown；
 * 未知区计为 unknown（G04：未知区不可伪通过）。栅格不可用时 sampled=0。
 */
export function samplePolygonGrid(
  poly: readonly XY[],
  grid: NavMapGrid | null,
  raster: RasterInfo | null,
): GridSample {
  const out: GridSample = { free: 0, occupied: 0, unknown: 0, sampled: 0 }
  if (!grid || !raster || !raster.data) return out
  if (poly.length < 3) return out
  const pts = poly.map((p) => grid.worldToPixel(p))
  let minC = Infinity
  let maxC = -Infinity
  let minR = Infinity
  let maxR = -Infinity
  for (const p of pts) {
    minC = Math.min(minC, p.col)
    maxC = Math.max(maxC, p.col)
    minR = Math.min(minR, p.row)
    maxR = Math.max(maxR, p.row)
  }
  const c0 = Math.max(0, Math.floor(minC))
  const c1 = Math.min(grid.widthPx - 1, Math.ceil(maxC))
  const r0 = Math.max(0, Math.floor(minR))
  const r1 = Math.min(grid.heightPx - 1, Math.ceil(maxR))
  let step = 1
  while (((c1 - c0 + 1) * (r1 - r0 + 1)) / (step * step) > MAX_SAMPLES) step++
  const local = poly.map((p) => ({ x: p.x, y: p.y }))
  for (let col = c0; col <= c1; col += step) {
    for (let row = r0; row <= r1; row += step) {
      const w = grid.pixelCenterToWorld(col, row)
      if (!pointInPolygon(w, local)) continue
      const cell = grid.occupancy(raster, col, row)
      out.sampled++
      if (cell === 'occupied') out.occupied++
      else if (cell === 'free') out.free++
      else out.unknown++
    }
  }
  return out
}

// ---------------------------------------------------------------- 完整包络检查

export interface EnvelopeContext {
  slots: ParkingSlot[]
  /** 当前姿态关联的车位（slot_id）；其多边形也参与相交检查（车体不得进入目标车位）。 */
  ownSlotId: string | null
  corridors: { corridor_id: string; code: string; polygon: XY[] }[]
  grid: NavMapGrid | null
  raster: RasterInfo | null
}

export interface OperationEnvelope {
  body: XY[]
  band: XY[]
  gapBudget: GapBudget
  boundary: BoundaryRelation
  checks: OperationCheck[]
}

/**
 * 车身四角 + 门帘候选带 与 车位 / 地图占用 / 未知区 / 走廊 的逐项检查（A1）。
 * 每个类别独立成条；error 级发现必须由操作者处理或明确复核，不得默认通过。
 */
export function checkOperationEnvelope(pose: Pose, ctx: EnvelopeContext): OperationEnvelope {
  const body = vehicleCorners(pose)
  const band = doorBandCorners(pose)
  const checks: OperationCheck[] = []
  const own = ctx.slots.find((s) => s.slot_id === ctx.ownSlotId) ?? null
  const boundary = boundaryRelation(pose, own)
  const budget = operationGapBudget()

  if (boundary.code === 'OPERATION_NO_BOUNDARY') {
    checks.push({
      code: 'OPERATION_NO_BOUNDARY',
      ref: 'pose',
      level: 'warning',
      detail: '作业点未关联车位：名义 1 m 无边界可核对，现场验证前不显示可安全展开',
    })
  } else if (boundary.code === 'OPERATION_BOUNDARY_EDGE_AMBIGUOUS') {
    checks.push({ code: boundary.code, ref: 'pose', level: 'warning', detail: boundary.detail! })
  }
  if (boundary.gap != null && boundary.gap < 0) {
    checks.push({
      code: 'OPERATION_PLANNED_GAP_NEGATIVE',
      ref: 'pose',
      level: 'error',
      detail: `计划边界净距 ${boundary.gap.toFixed(3)} m < 0：车体右外缘越过车位边界`,
    })
  }

  if (ctx.grid) {
    const outsideBody = body.filter((p) => !ctx.grid!.contains(p)).length
    const outsideBand = band.filter((p) => !ctx.grid!.contains(p)).length
    if (outsideBody + outsideBand > 0) {
      checks.push({
        code: 'OPERATION_ENVELOPE_OUTSIDE_NAV_MAP',
        ref: 'envelope',
        level: 'error',
        detail: `车身 ${outsideBody} 角 / 门帘带 ${outsideBand} 角超出导航地图范围`,
      })
    } else {
      const bodySample = samplePolygonGrid(body, ctx.grid, ctx.raster)
      const bandSample = samplePolygonGrid(band, ctx.grid, ctx.raster)
      const occupied = bodySample.occupied + bandSample.occupied
      const unknown = bodySample.unknown + bandSample.unknown
      if (occupied > 0) {
        checks.push({
          code: 'OPERATION_ENVELOPE_OCCUPIED_CELLS',
          ref: 'envelope',
          level: 'error',
          detail: `车身/门帘带覆盖 ${occupied} 个占用栅格，禁止确认该姿态`,
        })
      }
      if (unknown > 0) {
        checks.push({
          code: 'OPERATION_ENVELOPE_UNKNOWN_CELLS',
          ref: 'envelope',
          level: 'error',
          detail: `车身/门帘带覆盖 ${unknown} 个未知栅格：未知区不得伪通过`,
        })
      }
    }
  } else {
    checks.push({
      code: 'OPERATION_GRID_UNAVAILABLE',
      ref: 'envelope',
      level: 'warning',
      detail: '本地导航栅格不可用，占用/未知区检查待服务器权威预检',
    })
  }

  for (const slot of ctx.slots) {
    if (slot.slot_id === ctx.ownSlotId) continue
    if (polygonsIntersect(body, slot.polygon)) {
      checks.push({
        code: 'OPERATION_BODY_OVERLAPS_SLOT',
        ref: slot.code,
        level: 'error',
        detail: `车体与车位 ${slot.code} 重叠`,
      })
    }
    if (polygonsIntersect(band, slot.polygon)) {
      checks.push({
        code: 'OPERATION_BAND_OVERLAPS_SLOT',
        ref: slot.code,
        level: 'error',
        detail: `门帘候选带与车位 ${slot.code} 重叠`,
      })
    }
  }
  if (own && polygonsIntersect(body, own.polygon)) {
    checks.push({
      code: 'OPERATION_BODY_ENTERS_OWN_SLOT',
      ref: own.code,
      level: 'error',
      detail: '车体进入目标车位多边形（名义姿态应保持 1 m 净距）',
    })
  }
  if (own && polygonsIntersect(band, own.polygon)) {
    checks.push({
      code: 'OPERATION_BAND_ENTERS_OWN_SLOT',
      ref: own.code,
      level: 'error',
      detail: '门帘候选带进入目标车位多边形',
    })
  }
  for (const c of ctx.corridors) {
    if (polygonsIntersect(body, c.polygon) || polygonsIntersect(band, c.polygon)) {
      checks.push({
        code: 'OPERATION_ENVELOPE_BLOCKS_CORRIDOR',
        ref: c.code,
        level: 'error',
        detail: `车身或门帘候选带进入右车道走廊 ${c.code}`,
      })
    }
  }

  checks.push({
    code: 'OPERATION_FIELD_VERIFICATION_PENDING',
    ref: 'field',
    level: 'warning',
    detail:
      '名义 1 m / 门 0.5 m 为规划值：实测作业侧净距、门帘实际包络、机械状态、任务代次与地图身份均待现场验证，不显示“安全可展开”',
  })

  return { body, band, gapBudget: budget, boundary, checks }
}

/** error 级检查过滤（确认草稿门禁）。 */
export function blockingChecks(checks: OperationCheck[]): OperationCheck[] {
  return checks.filter((c) => c.level === 'error')
}

// ---------------------------------------------------------------- 四类间隙显示（A1）

export interface OperationGapDisplay {
  nominal_gap_m: number
  planned_gap_to_slot_boundary_m: number | null
  /** 现场实测值；无观测一律 null（G06：不以地图/规划推断真实测量）。 */
  measured_gap_m: null
  minimum_verified_gap_m: null
}

export function operationGapDisplay(envelope: OperationEnvelope): OperationGapDisplay {
  return {
    nominal_gap_m: NOMINAL_OPERATION_GAP_M,
    planned_gap_to_slot_boundary_m: envelope.boundary.gap,
    measured_gap_m: null,
    minimum_verified_gap_m: null,
  }
}
