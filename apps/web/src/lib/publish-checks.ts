/**
 * WEB-FIRST G1：发布前分级检查（纯函数）。
 *
 * 七个等级逐级独立给出状态，绝不把低等级 PASS 合并成「可导航」：
 *   1 GEOMETRY           车位多边形 / 走廊中心线几何合法（本地严格校验）
 *   2 POINT_COORDINATES  点位坐标有限、在导航地图范围内
 *   3 GRID_CENTER        点位中心栅格分类（服务器 point-checks；仅中心一个栅格）
 *   4 ROUTE_TOPOLOGY     路线引用 / 长度 / 末点 STOP / 相邻重复 / 唯一 HOME / 走廊引用
 *   5 VEHICLE_SWEEP      车体尺寸与扫掠空间——未接入整车包络规划：NOT_VERIFIED
 *   6 PLANNER_REACHABILITY 真实规划器可达性——未接入车端规划器：NOT_VERIFIED
 *   7 FIELD_VALIDATION   现场验证——无现场证据：NOT_RUN
 *
 * 1–4 是 Web 可判定的静态合法性；5–7 只有车端/现场证据才能改变状态，Web 侧恒为
 * NOT_VERIFIED / NOT_RUN（不提供任何可把它们置为 PASS 的入口）。
 */
import type { Issue, SceneState } from '@/lib/scene-editor'
import type { PointCheck } from '@/lib/scene-api'
import { NOMINAL_OPERATION_GAP_M } from '@/lib/operation-geometry'

export type CheckLevel =
  | 'GEOMETRY'
  | 'POINT_COORDINATES'
  | 'GRID_CENTER'
  | 'ROUTE_TOPOLOGY'
  | 'VEHICLE_SWEEP'
  | 'PLANNER_REACHABILITY'
  | 'FIELD_VALIDATION'
export type CheckStatus = 'PASS' | 'WARN' | 'FAIL' | 'NOT_VERIFIED' | 'NOT_RUN'
export interface LevelResult {
  level: CheckLevel
  order: number
  label: string
  status: CheckStatus
  findings: { code: string; ref: string; detail?: string }[]
  note: string
}
export interface PublishCheckReport {
  levels: LevelResult[]
  /** 1–4 级（Web 可判定）全部无 FAIL —— 不代表可导航 */
  static_ok: boolean
  /** 恒 false：Web 不能宣称整车可达 / 可导航 */
  navigation_verified: false
  operation_envelope: {
    nominal_gap_m: number
    measured_gap_m: null
    minimum_verified_gap_m: null
    fire_operation_points: number
    status: 'PENDING_FIELD_VERIFICATION' | 'NO_FIRE_OPERATION_POINT'
  }
}

const GEOMETRY_CODES = new Set([
  'POLYGON_TOO_FEW_VERTICES',
  'POLYGON_DUPLICATE_VERTEX',
  'POLYGON_SELF_INTERSECTION',
  'POLYGON_ZERO_AREA',
  'NON_FINITE_NUMBER',
  'COORDINATE_OUT_OF_RANGE',
  'CORRIDOR_TOO_SHORT',
  'CORRIDOR_DUPLICATE_VERTEX',
  'CORRIDOR_WIDTH_OUT_OF_RANGE',
])
const COORD_CODES = new Set(['POINT_OUTSIDE_NAV_MAP', 'POINT_SLOT_REF_MISSING'])
const TOPOLOGY_CODES = new Set([
  'ROUTE_TOO_SHORT',
  'ROUTE_ARRIVALS_MISALIGNED',
  'ROUTE_FINAL_WAYPOINT_NOT_STOP',
  'ROUTE_POINT_REF_MISSING',
  'ROUTE_REPEATED_ADJACENT_POINT',
  'ROUTE_CORRIDOR_REF_MISSING',
  'RETURN_HOME_POINT_MISSING',
  'RETURN_HOME_POINT_AMBIGUOUS',
])

function corridorFindings(scene: SceneState): { code: string; ref: string }[] {
  const out: { code: string; ref: string }[] = []
  for (const c of scene.corridors) {
    if (c.centerline.length < 2) out.push({ code: 'CORRIDOR_TOO_SHORT', ref: c.code })
    if (!(c.width_m >= 0.5 && c.width_m <= 10)) out.push({ code: 'CORRIDOR_WIDTH_OUT_OF_RANGE', ref: c.code })
    for (let i = 1; i < c.centerline.length; i++) {
      const a = c.centerline[i - 1]
      const b = c.centerline[i]
      if (Math.hypot(b.x - a.x, b.y - a.y) <= 1e-6) {
        out.push({ code: 'CORRIDOR_DUPLICATE_VERTEX', ref: c.code })
        break
      }
    }
  }
  return out
}

function statusOf(findings: readonly unknown[], hasErrorLevel: boolean): CheckStatus {
  if (hasErrorLevel) return 'FAIL'
  return findings.length ? 'WARN' : 'PASS'
}

/**
 * @param issues  SceneEditor.validate() 的本地结果
 * @param grid    服务器 point-checks（point_id → cell）；未保存/未检查时传 null → GRID_CENTER=NOT_RUN
 */
export function buildPublishChecks(
  scene: SceneState,
  issues: Issue[],
  grid: Record<string, PointCheck['cell']> | null,
): PublishCheckReport {
  const geo = [
    ...issues.filter((i) => GEOMETRY_CODES.has(i.code)).map((i) => ({ code: i.code, ref: i.ref })),
    ...corridorFindings(scene),
  ]
  const coord = issues.filter((i) => COORD_CODES.has(i.code)).map((i) => ({ code: i.code, ref: i.ref }))
  const topo = issues.filter((i) => TOPOLOGY_CODES.has(i.code)).map((i) => ({ code: i.code, ref: i.ref }))

  let gridLevel: LevelResult
  if (!grid) {
    gridLevel = {
      level: 'GRID_CENTER',
      order: 3,
      label: '栅格中心分类',
      status: 'NOT_RUN',
      findings: [],
      note: '保存到服务器后由服务器按导航栅格检查（仅点位中心一个栅格）',
    }
  } else {
    const findings: { code: string; ref: string; detail?: string }[] = []
    let fail = false
    for (const p of scene.points) {
      const cell = grid[p.point_id]
      if (!cell) {
        findings.push({ code: 'GRID_CHECK_MISSING', ref: p.code, detail: '未保存或服务器未返回' })
      } else if (cell === 'occupied' || cell === 'outside') {
        fail = true
        findings.push({ code: `GRID_CENTER_${cell.toUpperCase()}`, ref: p.code })
      } else if (cell === 'unknown') {
        findings.push({ code: 'GRID_CENTER_UNKNOWN', ref: p.code })
      }
    }
    gridLevel = {
      level: 'GRID_CENTER',
      order: 3,
      label: '栅格中心分类',
      status: statusOf(findings, fail),
      findings,
      note: '仅点位中心栅格；空闲 ≠ 整车可到达 ≠ 可原地旋转',
    }
  }

  const levels: LevelResult[] = [
    {
      level: 'GEOMETRY',
      order: 1,
      label: '几何合法性',
      status: statusOf(geo, geo.length > 0),
      findings: geo,
      note: '车位多边形不自交/无重复顶点/面积非零；走廊中心线 ≥2 点、宽度 0.5–10 m',
    },
    {
      level: 'POINT_COORDINATES',
      order: 2,
      label: '点位坐标合法性',
      status: statusOf(coord, coord.length > 0),
      findings: coord,
      note: '坐标有限且在导航地图范围内；车位引用存在',
    },
    gridLevel,
    {
      level: 'ROUTE_TOPOLOGY',
      order: 4,
      label: '路线拓扑合法性',
      status: statusOf(topo, topo.length > 0),
      findings: topo,
      note: '航点引用存在、≥2 点、末点停靠、无相邻重复、恰好一个返航点',
    },
    {
      level: 'VEHICLE_SWEEP',
      order: 5,
      label: '车体尺寸与扫掠空间',
      status: 'NOT_VERIFIED',
      findings: [],
      note: '未接入整车 footprint / 扫掠空间规划：VEHICLE_SWEEP=NOT_VERIFIED',
    },
    {
      level: 'PLANNER_REACHABILITY',
      order: 6,
      label: '实际规划器可达性',
      status: 'NOT_VERIFIED',
      findings: [],
      note: '未接入车端真实规划器：PLANNER_REACHABILITY=NOT_VERIFIED',
    },
    {
      level: 'FIELD_VALIDATION',
      order: 7,
      label: '现场验证',
      status: 'NOT_RUN',
      findings: [],
      note: '无现场验证证据：FIELD_VALIDATION=NOT_RUN',
    },
  ]
  const fireOps = scene.points.filter((p) => p.kind === 'FIRE_OPERATION').length
  return {
    levels,
    static_ok: levels.slice(0, 4).every((l) => l.status !== 'FAIL'),
    navigation_verified: false,
    operation_envelope: {
      nominal_gap_m: NOMINAL_OPERATION_GAP_M,
      measured_gap_m: null,
      minimum_verified_gap_m: null,
      fire_operation_points: fireOps,
      status: fireOps ? 'PENDING_FIELD_VERIFICATION' : 'NO_FIRE_OPERATION_POINT',
    },
  }
}
