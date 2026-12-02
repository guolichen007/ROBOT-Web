/**
 * R002 DAY06-A6 §A1 纯几何测试（G01–G06 前端侧）。
 * 所有输入为明确 SIM fixture：矩形车位由 rectangleCorners 生成，栅格为内存 PGM，
 * 不引用任何真实地图/车辆数据。名义 1 m 为 OWNER 规划值，非现场验证值。
 */
import { describe, expect, it } from 'vitest'
import { NavMapGrid, parseMapYaml, parsePgm, type RasterInfo } from '@/lib/nav-map'
import {
  BOUNDARY_PARALLEL_TOLERANCE_RAD,
  DOOR_DEPTH_M,
  NOMINAL_OPERATION_GAP_M,
  VEHICLE_WIDTH_M,
  boundaryRelation,
  blockingChecks,
  checkOperationEnvelope,
  doorBandCorners,
  forwardVector,
  lateralEnvelopeExtraM,
  operationGapBudget,
  operationGapDisplay,
  rightVector,
  suggestRightSideOperationPoint,
  vehicleCorners,
} from '@/lib/operation-geometry'
import { rectangleCorners, type ParkingSlot, type XY } from '@/lib/scene-editor'

/** SIM fixture: CCW rectangle slot（长 4 m 沿朝向、宽 2.5 m）。 */
function slotAt(cx: number, cy: number, yaw: number, length = 4, width = 2.5): ParkingSlot {
  return {
    slot_id: `slot-${yaw.toFixed(2)}`,
    code: 'S-01',
    polygon: rectangleCorners(cx, cy, yaw, length, width),
    center: { x: cx, y: cy, yaw, frame_id: 'map' },
    enabled: true,
  }
}

const dist = (a: XY, b: XY) => Math.hypot(a.x - b.x, a.y - b.y)

/** 点到（过 q、法向 n 的）直线的垂直距离。 */
function lineDist(p: XY, q: XY, n: XY): number {
  return Math.abs(n.x * (p.x - q.x) + n.y * (p.y - q.y))
}

// ---------------------------------------------------------------- G01: 平行 yaw=0/π/2/π/−π/2 与非轴对齐
describe('G01 建议姿态：各朝向正确且 1 m 从车体外缘起算（G03）', () => {
  const yaws = [0, Math.PI / 2, Math.PI, -Math.PI / 2, 0.4]
  for (const yaw of yaws) {
    it(`yaw=${yaw.toFixed(2)} 时 p=q−(0.75+1.0)·r，右外缘距边界 1.0 m`, () => {
      const slot = slotAt(5, 5, yaw)
      const s = suggestRightSideOperationPoint(slot, 0)
      expect(s.ok).toBe(true)
      if (!s.ok) return
      const q = s.q
      const n = rightVector(s.pose.yaw) // 建议的右向量即边界内法线
      // p 在 q 的 −n 方向直线上（共线），且距 q 恰为 半宽+1.0
      const pv = { x: s.pose.x - q.x, y: s.pose.y - q.y }
      expect(pv.x * n.y - pv.y * n.x).toBeCloseTo(0, 9)
      expect(dist(s.pose, q)).toBeCloseTo(VEHICLE_WIDTH_M / 2 + NOMINAL_OPERATION_GAP_M, 6)
      // 车辆中心到边界 = 半宽 + 1.0；右外缘到边界 = 1.0（不是中心）
      const centerGap = Math.abs(n.x * (s.pose.x - q.x) + n.y * (s.pose.y - q.y))
      expect(centerGap).toBeCloseTo(VEHICLE_WIDTH_M / 2 + NOMINAL_OPERATION_GAP_M, 6)
      const [, fr, rr] = vehicleCorners(s.pose)
      expect(lineDist(fr, q, n)).toBeCloseTo(NOMINAL_OPERATION_GAP_M, 6)
      expect(lineDist(rr, q, n)).toBeCloseTo(NOMINAL_OPERATION_GAP_M, 6)
      // 门帘带外缘距边界 = 1.0 − 0.5
      const band = doorBandCorners(s.pose)
      const bandMin = Math.min(...band.map((p) => lineDist(p, q, n)))
      expect(bandMin).toBeCloseTo(NOMINAL_OPERATION_GAP_M - DOOR_DEPTH_M, 6)
      // 建议朝向与边界边平行
      const d = {
        x: s.boundaryEdge.to.x - s.boundaryEdge.from.x,
        y: s.boundaryEdge.to.y - s.boundaryEdge.from.y,
      }
      const len = Math.hypot(d.x, d.y)
      const f = forwardVector(s.pose.yaw)
      expect(Math.abs(f.x * (d.x / len) + f.y * (d.y / len))).toBeCloseTo(1, 6)
    })
  }
})

// ---------------------------------------------------------------- G02: 目标左侧 / 无边界 / 退化拒绝
describe('G02 拒绝：目标左侧、无边界、自交/退化多边形', () => {
  it('目标在左侧 → 建议函数明确拒绝（不自动镜像）', () => {
    const s = suggestRightSideOperationPoint(slotAt(0, 0, 0), 0, 'left')
    expect(s.ok).toBe(false)
    if (!s.ok) expect(s.code).toBe('OPERATION_LEFT_SIDE_NOT_SUPPORTED')
  })
  it('未关联车位 → 边界关系为 OPERATION_NO_BOUNDARY', () => {
    const rel = boundaryRelation({ x: 0, y: 0, yaw: 0, frame_id: 'map' }, null)
    expect(rel.gap).toBeNull()
    expect(rel.code).toBe('OPERATION_NO_BOUNDARY')
  })
  it('自交多边形 → 拒绝（POLYGON_SELF_INTERSECTION）', () => {
    const bowtie: ParkingSlot = {
      slot_id: 'x',
      code: 'S-02',
      polygon: [
        { x: 0, y: 0 },
        { x: 4, y: 4 },
        { x: 4, y: 0 },
        { x: 0, y: 4 },
      ],
      center: { x: 2, y: 2, yaw: 0, frame_id: 'map' },
      enabled: true,
    }
    const s = suggestRightSideOperationPoint(bowtie, 0)
    expect(s.ok).toBe(false)
    if (!s.ok) expect(s.code).toBe('POLYGON_SELF_INTERSECTION')
  })
  it('非矩形/转角车位 → 不自动选边', () => {
    const pent: ParkingSlot = {
      slot_id: 'p',
      code: 'S-03',
      polygon: [
        { x: 0, y: 0 },
        { x: 4, y: 0 },
        { x: 4, y: 2 },
        { x: 2, y: 3 },
        { x: 0, y: 2 },
      ],
      center: { x: 2, y: 1, yaw: 0, frame_id: 'map' },
      enabled: true,
    }
    const s = suggestRightSideOperationPoint(pent, 0)
    expect(s.ok).toBe(false)
    if (!s.ok) expect(s.code).toBe('OPERATION_SLOT_NOT_RECTANGULAR')
  })
})

// ---------------------------------------------------------------- G04: 旋转一致 / 边界贴合 / 未知区
describe('G04 包络检查：旋转一致性、边界贴合、占用/未知区不可伪通过', () => {
  it('车体四角与门带随 yaw 刚体旋转（θ 与 θ+π 角点集一致）', () => {
    const a = vehicleCorners({ x: 1, y: 2, yaw: 0.7, frame_id: 'map' })
    const b = vehicleCorners({ x: 1, y: 2, yaw: 0.7 + Math.PI, frame_id: 'map' })
    const radii = (cs: XY[]) => cs.map((p) => Math.round(dist(p, { x: 1, y: 2 }) * 1e6))
    expect(radii(a).sort()).toEqual(radii(b).sort())
    // 门带始终在右侧半平面
    const pose = { x: 1, y: 2, yaw: 0.7, frame_id: 'map' } as const
    const r = rightVector(pose.yaw)
    for (const p of doorBandCorners(pose)) {
      expect(r.x * (p.x - pose.x) + r.y * (p.y - pose.y)).toBeGreaterThan(0)
    }
  })

  it('平移车体改变计划边界净距；夹角 >20° 时预算模型返回 null 且边界关系拒绝', () => {
    const slot = slotAt(0, 0, 0)
    const s = suggestRightSideOperationPoint(slot, 0)
    expect(s.ok).toBe(true)
    if (!s.ok) return
    const n = rightVector(s.pose.yaw)
    const closer = { ...s.pose, x: s.pose.x + 0.3 * n.x, y: s.pose.y + 0.3 * n.y } // 向边界靠 0.3 m
    const rel = boundaryRelation(closer, slot)
    expect(rel.gap).toBeCloseTo(NOMINAL_OPERATION_GAP_M - 0.3, 6)
    expect(rel.edge?.index).toBe(0)
    expect(lateralEnvelopeExtraM(0.2)).toBeCloseTo(1.5 * Math.sin(0.2) + 0.75 * Math.cos(0.2) - 0.75, 9)
    expect(lateralEnvelopeExtraM(BOUNDARY_PARALLEL_TOLERANCE_RAD + 0.01)).toBeNull()
    const tilted = { ...s.pose, yaw: s.pose.yaw + Math.PI / 6 }
    expect(boundaryRelation(tilted, slot).gap).toBeNull()
  })

  function fixtureRaster(width: number, height: number, fill: number): RasterInfo {
    const header = new TextEncoder().encode(`P5\n${width} ${height}\n255\n`)
    const bytes = new Uint8Array(header.length + width * height)
    bytes.set(header, 0)
    bytes.fill(fill, header.length)
    return parsePgm(bytes)
  }
  const meta = parseMapYaml(
    [
      'image: map.pgm',
      'resolution: 0.1',
      'origin: [0.0, 0.0, 0.0]',
      'negate: 0',
      'occupied_thresh: 0.65',
      'free_thresh: 0.196',
    ].join('\n'),
  )
  const grid = new NavMapGrid(meta, 40, 40) // 4 m × 4 m（车长 3 m 需全角落在图内）
  const pose = { x: 1.5, y: 1.5, yaw: 0, frame_id: 'map' } as const
  const noSlots = { slots: [], ownSlotId: null, corridors: [], grid, raster: null as RasterInfo | null }

  it('空闲栅格 → 无占用/未知错误', () => {
    const env = checkOperationEnvelope(pose, { ...noSlots, raster: fixtureRaster(40, 40, 255) })
    expect(env.checks.some((c) => c.code === 'OPERATION_ENVELOPE_OCCUPIED_CELLS')).toBe(false)
    expect(env.checks.some((c) => c.code === 'OPERATION_ENVELOPE_UNKNOWN_CELLS')).toBe(false)
  })
  it('未知栅格（p=0.5）→ OPERATION_ENVELOPE_UNKNOWN_CELLS error，不可伪通过', () => {
    const env = checkOperationEnvelope(pose, { ...noSlots, raster: fixtureRaster(40, 40, 127) })
    const c = env.checks.find((x) => x.code === 'OPERATION_ENVELOPE_UNKNOWN_CELLS')
    expect(c?.level).toBe('error')
    expect(blockingChecks(env.checks).length).toBeGreaterThan(0)
  })
  it('占用栅格（v=0）→ OPERATION_ENVELOPE_OCCUPIED_CELLS error', () => {
    const env = checkOperationEnvelope(pose, { ...noSlots, raster: fixtureRaster(40, 40, 0) })
    expect(env.checks.find((x) => x.code === 'OPERATION_ENVELOPE_OCCUPIED_CELLS')?.level).toBe('error')
  })
  it('包络超出导航地图 → OPERATION_ENVELOPE_OUTSIDE_NAV_MAP', () => {
    const env = checkOperationEnvelope(
      { x: 5, y: 5, yaw: 0, frame_id: 'map' },
      { ...noSlots, raster: fixtureRaster(40, 40, 255) },
    )
    expect(env.checks.find((x) => x.code === 'OPERATION_ENVELOPE_OUTSIDE_NAV_MAP')?.level).toBe('error')
  })
  it('车体进入目标车位 → error；与其它车位/走廊重叠 → 独立 error 条目', () => {
    const slot = slotAt(0, 0, 0)
    const other = slotAt(10, 0, 0, 4, 2.5)
    const ctx = {
      slots: [slot, other],
      ownSlotId: slot.slot_id,
      corridors: [{ corridor_id: 'c1', code: 'C-01', polygon: rectangleCorners(0, 0, 0, 6, 1) }],
      grid,
      raster: fixtureRaster(30, 30, 255),
    }
    const insideOwn = { x: 0, y: 0, yaw: 0, frame_id: 'map' } as const // 车身进入目标车位内部
    const env = checkOperationEnvelope(insideOwn, ctx)
    const codes = env.checks.map((c) => c.code)
    expect(codes).toContain('OPERATION_BODY_ENTERS_OWN_SLOT')
    expect(codes).toContain('OPERATION_ENVELOPE_BLOCKS_CORRIDOR')
  })
})

// ---------------------------------------------------------------- G05: 建议+人工修改为 undo 原子事务
describe('G05 建议与修改为 undo/redo 原子事务；删除保护引用', () => {
  it('建议→确认草稿→撤销→重做 各一步；删除被引用车位被拒绝', async () => {
    const { SceneEditor, makePose } = await import('@/lib/scene-editor')
    const slot = slotAt(5, 5, 0)
    const editor = new SceneEditor({
      scene_id: 's',
      scene_version: 1,
      base_scene_version: 1,
      status: 'DRAFT',
      site_code: 'T',
      nav_map: {
        map_code: 'SIM_GZ_R002',
        map_version: 'sim-1',
        frame_id: 'map',
        resolution_m_per_px: 0.1,
        origin: makePose(0, 0, 0),
        width_px: 100,
        height_px: 100,
        image_sha256: 'a',
        yaml_sha256: 'b',
        map_checksum: 'c',
        occupied_thresh: 0.65,
        free_thresh: 0.196,
        negate: 0,
      },
      points: [],
      parking_slots: [slot],
      routes: [],
      corridors: [],
    })
    const s = suggestRightSideOperationPoint(slot, 0)
    expect(s.ok).toBe(true)
    if (!s.ok) return
    const id = editor.addPoint({
      kind: 'FIRE_OPERATION',
      code: 'FIRE-01',
      pose: s.pose,
      parking_slot_code: slot.code,
      taught_from: 'MANUAL_INPUT',
    })
    expect(editor.scene.points).toHaveLength(1)
    editor.undo() // 建议与后续人工修改同属一个 undo 栈：撤回到生成前
    expect(editor.scene.points).toHaveLength(0)
    editor.redo()
    expect(editor.scene.points[0]?.point_id).toBe(id)
    // 删除保护：被作业点引用的车位不可删除
    expect(() => editor.deleteSlot(slot.slot_id)).toThrow(/SLOT_IN_USE/)
  })
})

// ---------------------------------------------------------------- G06: 实测字段一律 null
describe('G06 无实际观测时 measured/minimum_verified 均为 null', () => {
  it('即使边界与计划净距已知，实测字段也不从地图推断', () => {
    const slot = slotAt(0, 0, 0)
    const s = suggestRightSideOperationPoint(slot, 0)
    expect(s.ok).toBe(true)
    if (!s.ok) return
    const env = checkOperationEnvelope(s.pose, {
      slots: [slot],
      ownSlotId: slot.slot_id,
      corridors: [],
      grid: null,
      raster: null,
    })
    const g = operationGapDisplay(env)
    expect(g.nominal_gap_m).toBe(NOMINAL_OPERATION_GAP_M)
    expect(g.planned_gap_to_slot_boundary_m).toBeCloseTo(NOMINAL_OPERATION_GAP_M, 6)
    expect(g.measured_gap_m).toBeNull()
    expect(g.minimum_verified_gap_m).toBeNull()
    // 误差预算：0.2 rad 时剩余名义间隙 ≈ 0.017 m（任务书数值，SIM 假设）
    expect(operationGapBudget().remaining_nominal_m).toBeCloseTo(0.017, 3)
  })
})
