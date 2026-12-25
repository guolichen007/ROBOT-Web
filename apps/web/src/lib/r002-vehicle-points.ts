import { R002_REGISTERED_52_SLOTS, type RegisteredSiteSlot } from '@/lib/site-visual-slots'
import type { SceneGridSpec } from '@/lib/scene-view'

/** R002 园区 outdoor_2d.yaml + site_visual_2d.webp 1:1 严格配准栅格规格 */
export const R002_SITE_GRID_SPEC: SceneGridSpec = {
  width_px: 3228,
  height_px: 2912,
  resolution_m_per_px: 0.05,
  origin: { x: -46.440819, y: -43.806923, yaw: 0 },
}

export interface R002WaypointPose {
  code: string
  name: string
  x: number
  y: number
  yaw: number
}

export interface R002ParkingPointEntry {
  slot: RegisteredSiteSlot
  code: string
  zone: 'bottom' | 'right_branch' | 'right_upper' | 'top'
  zoneLabel: string
  /** 车端 parking.xml 中登记的真实车道前方停靠位姿（安全通道内，非车位内部） */
  navX: number
  navY: number
  navYaw: number
}

/** 车端 origin.xml 真实待命原点 */
export const R002_ORIGIN_POSE: R002WaypointPose = {
  code: 'ORIGIN',
  name: '待命原点 (origin.xml)',
  x: -2.8486,
  y: 1.4218,
  yaw: -0.0571,
}

/** 车端 homing.xml 真实 6 节点返航路径（同步自 R002 2026-12-25 14:08 校准版） */
export const R002_HOMING_WAYPOINTS: R002WaypointPose[] = [
  { code: 'H1', name: '返航点 1（顶部起点）', x: 63.0165, y: 61.437, yaw: 0.0079 },
  { code: 'H2', name: '返航点 2（右侧北段）', x: 67.1895, y: 41.1842, yaw: -1.6025 },
  { code: 'H3', name: '返航点 3（右下拐角前）', x: 65.2019, y: -2.6048, yaw: 3.1236 },
  { code: 'H4', name: '返航点 4（底排东段对尾）', x: 58.3237, y: -2.52, yaw: 2.9135 },
  { code: 'H5', name: '返航点 5（底排中段）', x: 33.202, y: -0.9642, yaw: 3.1087 },
  { code: 'H6', name: '返航点 6（回到原点）', x: -2.8486, y: 1.4218, yaw: -0.0571 },
]

/** 园区主干道关键路口转向引导点（来自实车已验证 waypoints.xml / waypoints2.xml 拐角） */
export const R002_CORRIDOR_ANCHORS: R002WaypointPose[] = [
  { code: 'C1', name: '底排西段主道', x: 18.5825, y: 0.0515, yaw: -0.0614 },
  { code: 'C2', name: '底排中段主道', x: 35.0922, y: -0.7794, yaw: -0.0699 },
  { code: 'C3', name: '右下 L 型拐角入弯', x: 64.9137, y: -2.0043, yaw: 1.6722 },
  { code: 'C4', name: '右侧主道南口', x: 64.4712, y: 3.4192, yaw: 1.5545 },
  { code: 'C5', name: '右侧支路交汇口', x: 66.383, y: 39.2514, yaw: 1.5463 },
  { code: 'C6', name: '右侧北段过渡点', x: 65.2175, y: 47.2413, yaw: 1.7794 },
  { code: 'C7', name: '右上顶排入弯口', x: 59.9141, y: 61.731, yaw: -3.0718 },
  { code: 'C8', name: '顶排末端巡检点', x: 45.9199, y: 63.3852, yaw: 3.1241 },
]

/** 从 R002 车端 /home/tl/firerobot_ws/src/navigation/config/parking.xml 读取的 52 个车位前方停靠坐标 */
const RAW_PARKING_XML_52: Array<[number, number, number]> = [
  [-0.054, 0.011, -0.056],
  [2.372, -0.132, -0.064],
  [4.842, 0.145, -0.048],
  [7.727, -0.261, -0.05],
  [10.338, -0.16, 0.0042],
  [13.007, -0.657, -0.03],
  [15.358, -0.734, -0.038],
  [17.951, -0.835, -0.024],
  [20.39, -0.878, -0.036],
  [23.087, -1.082, 0.008],
  [25.342, -1.114, -0.012],
  [28.126, -1.145, -0.018],
  [30.839, -1.211, -0.012],
  [33.048, -1.357, -0.02],
  [35.497, -1.395, -0.024],
  [38.263, -1.519, -0.032],
  [40.728, -1.615, -0.042],
  [43.119, -1.741, -0.046],
  [45.683, -1.951, -0.046],
  [48.38, -2.148, -0.056],
  [50.719, -2.28, -0.036],
  [53.392, -2.389, -0.0961],
  [55.991, -2.589, -0.04],
  [58.8, -2.749, -0.054],
  [61.067, -2.883, -0.06],
  [63.544, -3.074, -0.03],
  [66.018, -3.137, -0.036],
  [71.9936, 37.5003, 0.0003],
  [73.9461, 37.5134, -0.0071],
  [76.0647, 37.399, -0.0259],
  [78.0759, 37.3889, -0.008],
  [79.9792, 37.4475, -0.0225],
  [81.9105, 37.461, -0.0055],
  [84.0124, 38.5915, 1.5516],
  [84.0188, 39.6347, 1.5369],
  [84.0529, 41.2402, 1.5538],
  [84.0328, 42.9075, 1.5308],
  [84.0839, 45.2966, -3.1073],
  [82.2996, 45.2698, 3.1391],
  [80.9572, 45.3145, -3.0953],
  [79.023, 45.3287, -3.1376],
  [76.1041, 45.3887, -3.124],
  [73.4035, 45.4083, 3.1385],
  [64.7658, 53.9762, 1.5478],
  [64.609, 56.7415, 1.4837],
  [64.7151, 58.5725, 1.5746],
  [63.2762, 61.9631, -3.1364],
  [60.9072, 62.0677, 3.1398],
  [58.5121, 62.0222, 3.1229],
  [56.1818, 62.0899, 3.0428],
  [53.7654, 62.1647, -3.1292],
  [50.9262, 62.5129, 3.0372],
]

function classifyZone(num: number): { zone: R002ParkingPointEntry['zone']; zoneLabel: string } {
  if (num <= 27) return { zone: 'bottom', zoneLabel: '底排横区 (01~27)' }
  if (num <= 43) return { zone: 'right_branch', zoneLabel: '右侧凸字支路 (28~43)' }
  if (num <= 46) return { zone: 'right_upper', zoneLabel: '右上竖列 (44~46)' }
  return { zone: 'top', zoneLabel: '顶部横排 (47~52)' }
}

export const R002_PARKING_52_ATLAS: R002ParkingPointEntry[] = R002_REGISTERED_52_SLOTS.map((slot, idx) => {
  const num = idx + 1
  const code = String(num).padStart(2, '0')
  const xml = RAW_PARKING_XML_52[idx]
  const { zone, zoneLabel } = classifyZone(num)
  return {
    slot,
    code,
    zone,
    zoneLabel,
    navX: xml ? xml[0] : slot.front_x,
    navY: xml ? xml[1] : slot.front_y,
    navYaw: xml ? xml[2] : slot.front_yaw,
  }
})

/**
 * 与车端 patrol_resume.py build_goals() 完全一致的切线航向计算：
 * - 首点朝向第 2 点；
 * - 中间点朝向「上一点 -> 本点」抵达切线方向（避免到点多做一次原地旋转停顿）；
 * - 终点若 keepFinalYaw=true 则保留用户设定的精确停车朝向，否则沿最后一段切线方向。
 */
export function recomputePatrolTangentYaws<T extends { x: number; y: number; yaw: number }>(
  waypoints: T[],
  keepFinalYaw = true,
): T[] {
  const n = waypoints.length
  if (n <= 1) return waypoints.map((w) => ({ ...w }))
  return waypoints.map((w, i) => {
    if (i === 0) {
      const nxt = waypoints[1]
      const dx = nxt.x - w.x
      const dy = nxt.y - w.y
      const yaw = Math.abs(dx) < 1e-6 && Math.abs(dy) < 1e-6 ? w.yaw : Math.atan2(dy, dx)
      return { ...w, yaw: Number(yaw.toFixed(4)) }
    }
    if (i === n - 1 && keepFinalYaw && Number.isFinite(w.yaw)) {
      return { ...w, yaw: Number(w.yaw.toFixed(4)) }
    }
    const prev = waypoints[i - 1]
    const dx = w.x - prev.x
    const dy = w.y - prev.y
    const yaw = Math.abs(dx) < 1e-6 && Math.abs(dy) < 1e-6 ? prev.yaw : Math.atan2(dy, dx)
    return { ...w, yaw: Number(yaw.toFixed(4)) }
  })
}

export interface CornerSpanDiagnostic {
  segmentIndex: number
  fromName: string
  toName: string
  reason: string
}

/**
 * 检测相邻航点之间是否跨越了园区建筑或直角拐弯但缺少路口过渡点
 * （例如从底排 01~25 直接连到右侧支路 28~43 或顶排 47~52，直线会穿过中央建筑区）。
 */
export function detectSharpCornerSpans<T extends { name?: string; x: number; y: number }>(
  waypoints: T[],
): CornerSpanDiagnostic[] {
  const issues: CornerSpanDiagnostic[] = []
  for (let i = 0; i < waypoints.length - 1; i += 1) {
    const a = waypoints[i]
    const b = waypoints[i + 1]
    const fromName = a.name || `#${i + 1}`
    const toName = b.name || `#${i + 2}`
    const crossesCourtyard =
      (a.y < 8 && a.x < 61 && b.y > 14) ||
      (b.y < 8 && b.x < 61 && a.y > 14)
    if (crossesCourtyard) {
      issues.push({
        segmentIndex: i,
        fromName,
        toName,
        reason: `${fromName} → ${toName} 斜穿中央建筑区，建议插入右下路口引导点`,
      })
      continue
    }
    const crossesBranchWall =
      (a.x < 68 && a.y < 33 && b.x > 70 && b.y > 35) ||
      (b.x < 68 && b.y < 33 && a.x > 70 && a.y > 35) ||
      (a.x > 70 && a.y < 48 && b.x < 68 && b.y > 51) ||
      (b.x > 70 && b.y < 48 && a.x < 68 && a.y > 51)
    if (crossesBranchWall) {
      issues.push({
        segmentIndex: i,
        fromName,
        toName,
        reason: `${fromName} → ${toName} 跨越右侧支路拐角，建议插入支路交汇引导点`,
      })
      continue
    }
    const crossesTopCorner =
      (a.y < 54 && b.x < 59 && b.y > 60) ||
      (b.y < 54 && a.x < 59 && a.y > 60)
    if (crossesTopCorner) {
      issues.push({
        segmentIndex: i,
        fromName,
        toName,
        reason: `${fromName} → ${toName} 跨越右上顶排拐角，建议插入右上入弯点`,
      })
    }
  }
  return issues
}

/**
 * 智能补齐园区路口转向引导点：
 * 当用户在地图上跨区域点选车位（如底排车位 -> 右侧支路车位 -> 顶排车位）时，
 * 自动插入实车已验证的主干道路口锚点，消除斜穿建筑与急弯卡死，并重算切线航向。
 */
export function smartInsertCornerGuides<
  T extends { name: string; x: number; y: number; yaw: number; dwell_s: number },
>(waypoints: T[], createPoint?: (pose: { name: string; x: number; y: number; yaw: number }) => T): {
  waypoints: T[]
  insertedCount: number
} {
  if (waypoints.length < 2) return { waypoints: waypoints.map((w) => ({ ...w })), insertedCount: 0 }
  const make = (code: string, x: number, y: number, yaw = 0): T => {
    if (createPoint) return createPoint({ name: code, x, y, yaw })
    return { name: code, x, y, yaw, dwell_s: 0 } as T
  }
  const near = (p: { x: number; y: number }, x: number, y: number, tol = 3.6) =>
    Math.hypot(p.x - x, p.y - y) <= tol

  const out: T[] = [waypoints[0]]
  let inserted = 0

  for (let i = 0; i < waypoints.length - 1; i += 1) {
    const a = out[out.length - 1]
    const b = waypoints[i + 1]
    const guides: Array<{ code: string; x: number; y: number }> = []

    const aBottom = a.y < 8 && a.x < 62
    const bBottom = b.y < 8 && b.x < 62
    const aUpper = a.y > 14
    const bUpper = b.y > 14

    if (aBottom && bUpper) {
      guides.push({ code: '路口-右下', x: 64.9137, y: -2.0043 })
      if (b.x > 70 && b.y >= 35 && b.y <= 48) {
        guides.push({ code: '路口-支路南', x: 66.383, y: 39.2514 })
      } else if (b.y > 60 && b.x < 60) {
        guides.push({ code: '路口-右上', x: 63.2762, y: 61.9631 })
      }
    } else if (aUpper && bBottom) {
      if (a.y > 60 && a.x < 60) {
        guides.push({ code: '路口-右上', x: 63.2762, y: 61.9631 })
      } else if (a.x > 70 && a.y >= 35 && a.y <= 48) {
        guides.push({ code: '路口-支路南', x: 66.383, y: 39.2514 })
      }
      guides.push({ code: '路口-右下', x: 64.9137, y: -2.0043 })
    } else if (a.x < 68 && a.y < 34 && b.x > 70 && b.y >= 35) {
      guides.push({ code: '路口-支路南', x: 66.383, y: 39.2514 })
    } else if (a.x > 70 && a.y >= 35 && b.x < 68 && b.y < 34) {
      guides.push({ code: '路口-支路南', x: 66.383, y: 39.2514 })
    } else if (a.x > 70 && a.y <= 48 && b.x < 68 && b.y > 51) {
      guides.push({ code: '路口-支路北', x: 65.2175, y: 47.2413 })
      if (b.y > 60 && b.x < 60) {
        guides.push({ code: '路口-右上', x: 63.2762, y: 61.9631 })
      }
    } else if (a.x < 68 && a.y > 51 && b.x > 70 && b.y <= 48) {
      if (a.y > 60 && a.x < 60) {
        guides.push({ code: '路口-右上', x: 63.2762, y: 61.9631 })
      }
      guides.push({ code: '路口-支路北', x: 65.2175, y: 47.2413 })
    } else if (a.y < 54 && b.y > 60 && b.x < 59) {
      guides.push({ code: '路口-右上', x: 63.2762, y: 61.9631 })
    } else if (a.y > 60 && a.x < 59 && b.y < 54) {
      guides.push({ code: '路口-右上', x: 63.2762, y: 61.9631 })
    }

    for (const g of guides) {
      const prev = out[out.length - 1]
      if (!near(prev, g.x, g.y) && !near(b, g.x, g.y)) {
        out.push(make(g.code, g.x, g.y, 0))
        inserted += 1
      }
    }
    out.push(b)
  }

  return {
    waypoints: recomputePatrolTangentYaws(out, true),
    insertedCount: inserted,
  }
}

/**
 * 精简同一直线通道上的密集冗余点：
 * 例如连续勾选底排 01..27 时无需向 move_base 连续下发 27 个间隔 2.5m 的目标点；
 * 自动保留起点、终点、所有带驻留时间 (dwell_s > 0) 的点、拐角点及每 ~14m 的里程锚点。
 */
export function smartThinStraightWaypoints<
  T extends { name: string; x: number; y: number; yaw: number; dwell_s: number },
>(waypoints: T[], maxCrossTrackM = 0.5, maxSegmentSpanM = 15): {
  waypoints: T[]
  removedCount: number
} {
  if (waypoints.length <= 2) return { waypoints: waypoints.map((w) => ({ ...w })), removedCount: 0 }
  const kept: T[] = [waypoints[0]]
  for (let i = 1; i < waypoints.length - 1; i += 1) {
    const prev = kept[kept.length - 1]
    const curr = waypoints[i]
    const next = waypoints[i + 1]
    if ((Number(curr.dwell_s) || 0) > 0) {
      kept.push(curr)
      continue
    }
    const span = Math.hypot(next.x - prev.x, next.y - prev.y)
    if (span > maxSegmentSpanM || span < 1e-3) {
      kept.push(curr)
      continue
    }
    // 计算 curr 到线段 prev->next 的垂直偏离距离与方向一致性
    const vx = next.x - prev.x
    const vy = next.y - prev.y
    const wx = curr.x - prev.x
    const wy = curr.y - prev.y
    const proj = (wx * vx + wy * vy) / (span * span)
    const crossTrack = Math.abs(vx * wy - vy * wx) / span
    if (proj <= 0.05 || proj >= 0.95 || crossTrack > maxCrossTrackM) {
      kept.push(curr)
      continue
    }
    // 共线且无驻留、间距适中 -> 精简跳过
  }
  kept.push(waypoints[waypoints.length - 1])
  return {
    waypoints: recomputePatrolTangentYaws(kept, true),
    removedCount: waypoints.length - kept.length,
  }
}
