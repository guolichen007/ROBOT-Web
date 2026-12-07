import { describe, expect, it } from 'vitest'
import {
  SceneEditError,
  SceneEditor,
  makePose,
  proposeRenumber,
  type ParkingSlot,
  type SceneState,
} from '@/lib/scene-editor'

function blank(status: SceneState['status'] = 'DRAFT'): SceneState {
  return {
    scene_id: 'a1000000-0000-4000-8000-000000000001',
    scene_version: 2,
    base_scene_version: 1,
    status,
    site_code: 'SIM_GAZEBO',
    nav_map: {
      map_code: 'SIM_GAZEBO_R002',
      map_version: 'sim-1',
      frame_id: 'map',
      resolution_m_per_px: 0.05,
      origin: makePose(-10, -10, 0),
      width_px: 400,
      height_px: 400,
      image_sha256: '1'.repeat(64),
      yaml_sha256: '2'.repeat(64),
      map_checksum: 'sim-gazebo-r002-v1',
      occupied_thresh: 0.65,
      free_thresh: 0.196,
      negate: 0,
    },
    points: [],
    parking_slots: [],
    routes: [],
    corridors: [],
  }
}

function code(fn: () => unknown): string {
  try {
    fn()
  } catch (e) {
    return (e as SceneEditError).code
  }
  return 'NO_ERROR'
}

const live = (x: number, y: number, yaw: number, over: Record<string, unknown> = {}) => ({
  quality: 'LIVE' as const,
  value: makePose(x, y, yaw),
  localization: 'OK',
  map_code: 'SIM_GAZEBO_R002',
  map_version: 'sim-1',
  ...over,
})

describe('SceneEditor CRUD + undo/redo', () => {
  it('adds, drags, rotates, precise-edits and undoes step by step', () => {
    const ed = new SceneEditor(blank())
    const id = ed.addPoint({ kind: 'INSPECTION', code: 'INSP-01', pose: makePose(1, 2, 0) })
    ed.updatePoint(id, { x: 1.5, y: 2.5 }) // drag
    ed.updatePoint(id, { yaw: 4 }) // rotate, normalised into (-pi, pi]
    expect(ed.scene.points[0].pose.yaw).toBeCloseTo(4 - 2 * Math.PI, 9)
    ed.updatePoint(id, { x: 3.25 }) // precise input
    expect(ed.scene.points[0].pose.x).toBe(3.25)
    ed.undo()
    expect(ed.scene.points[0].pose.x).toBe(1.5)
    ed.undo()
    ed.undo()
    expect(ed.scene.points[0].pose).toMatchObject({ x: 1, y: 2, yaw: 0 })
    ed.redo()
    expect(ed.scene.points[0].pose.x).toBe(1.5)
    ed.undo()
    ed.undo()
    expect(ed.scene.points).toHaveLength(0)
    expect(ed.canUndo).toBe(false)
  })

  it('a failed mutation leaves state and history untouched', () => {
    const ed = new SceneEditor(blank())
    ed.addPoint({ kind: 'INSPECTION', code: 'A', pose: makePose(0, 0, 0) })
    expect(code(() => ed.addPoint({ kind: 'INSPECTION', code: 'A', pose: makePose(1, 1, 0) }))).toBe(
      'DUPLICATE_POINT_CODE',
    )
    expect(ed.scene.points).toHaveLength(1)
    ed.undo()
    expect(ed.scene.points).toHaveLength(0)
  })

  it('new edit after undo clears redo; dirty tracks saved revision', () => {
    const ed = new SceneEditor(blank())
    ed.addPoint({ kind: 'INSPECTION', code: 'A', pose: makePose(0, 0, 0) })
    ed.markSaved()
    expect(ed.dirty).toBe(false)
    ed.addPoint({ kind: 'INSPECTION', code: 'B', pose: makePose(1, 0, 0) })
    expect(ed.dirty).toBe(true)
    ed.undo()
    expect(ed.dirty).toBe(false)
    ed.addPoint({ kind: 'INSPECTION', code: 'C', pose: makePose(2, 0, 0) })
    expect(ed.canRedo).toBe(false)
  })

  it.each([
    ['NaN', Number.NaN, 'NON_FINITE_NUMBER'],
    ['Infinity', Number.POSITIVE_INFINITY, 'NON_FINITE_NUMBER'],
    ['absurd', 1e9, 'COORDINATE_OUT_OF_RANGE'],
  ])('rejects %s coordinates', (_, x, expected) => {
    const ed = new SceneEditor(blank())
    expect(
      code(() => ed.addPoint({ kind: 'INSPECTION', code: 'A', pose: { x, y: 0, yaw: 0, frame_id: 'map' } })),
    ).toBe(expected)
  })

  it('PUBLISHED scene is read-only', () => {
    const ed = new SceneEditor(blank('PUBLISHED'))
    expect(code(() => ed.addPoint({ kind: 'INSPECTION', code: 'A', pose: makePose(0, 0, 0) }))).toBe(
      'SCENE_NOT_DRAFT',
    )
  })
})

describe('references', () => {
  it('refuses deleting a point referenced by a route, and a slot used by a point', () => {
    const ed = new SceneEditor(blank())
    const slot = ed.addSlot(
      'S-01',
      [
        { x: 0, y: 0 },
        { x: 2, y: 0 },
        { x: 2, y: 2 },
      ],
      makePose(1, 1, 0),
    )
    const a = ed.addPoint({ kind: 'RETURN_HOME', code: 'HOME', pose: makePose(0, 0, 0) })
    const b = ed.addPoint({
      kind: 'INSPECTION',
      code: 'I1',
      pose: makePose(1, 0, 0),
      parking_slot_code: 'S-01',
    })
    ed.addRoute('R1', [a, b])
    expect(code(() => ed.deletePoint(b))).toBe('POINT_REFERENCED_BY_ROUTE')
    expect(code(() => ed.deleteSlot(slot))).toBe('SLOT_IN_USE')
    expect(code(() => ed.addRoute('R2', [a, 'missing']))).toBe('ROUTE_POINT_REF_MISSING')
    expect(
      code(() =>
        ed.addPoint({ kind: 'INSPECTION', code: 'I2', pose: makePose(0, 1, 0), parking_slot_code: 'NOPE' }),
      ),
    ).toBe('POINT_SLOT_REF_MISSING')
  })

  it('route ordering, reverse and direction preview', () => {
    const ed = new SceneEditor(blank())
    const p = [0, 1, 2].map((i) =>
      ed.addPoint({ kind: 'INSPECTION', code: `P${i}`, pose: makePose(i * 2, 0, 0) }),
    )
    const r = ed.addRoute('R1', [p[0], p[1]])
    ed.appendToRoute(r, p[2])
    expect(code(() => ed.appendToRoute(r, p[2]))).toBe('ROUTE_REPEATED_ADJACENT_POINT')
    ed.moveRouteRef(r, 2, 0)
    expect(ed.scene.routes[0].point_refs).toEqual([p[2], p[0], p[1]])
    ed.reverseRoute(r)
    const segs = ed.routeSegments(r)
    expect(segs).toHaveLength(2)
    expect(segs[0].heading).toBeCloseTo(Math.PI, 9) // P1 -> P0 points to -X
  })

  it('right-lane corridor lies on the right of travel direction', () => {
    const ed = new SceneEditor(blank())
    const c = ed.addCorridor(
      'LANE-1',
      [
        { x: 0, y: 0 },
        { x: 10, y: 0 },
      ],
      1.5,
    )
    const poly = ed.corridorPolygon(c)
    expect(Math.min(...poly.map((v) => v.y))).toBeCloseTo(-1.5, 9) // travelling +X, right = -Y
    expect(Math.max(...poly.map((v) => v.y))).toBeCloseTo(0, 9)
    expect(
      code(() =>
        ed.addCorridor(
          'L2',
          [
            { x: 0, y: 0 },
            { x: 1, y: 0 },
          ],
          0.1,
        ),
      ),
    ).toBe('CORRIDOR_WIDTH_OUT_OF_RANGE')
  })
})

describe('teach from current vehicle pose (当前位置示教)', () => {
  it('accepts only LIVE, localised pose on the same nav map', () => {
    const ed = new SceneEditor(blank())
    const id = ed.teachPoint('INSPECTION', 'T1', live(3.2, -1.5, 1.5708))
    expect(ed.scene.points.find((p) => p.point_id === id)).toMatchObject({
      taught_from: 'VEHICLE_POSE',
      pose: { x: 3.2, y: -1.5 },
    })
    expect(code(() => ed.teachPoint('INSPECTION', 'T2', { ...live(0, 0, 0), quality: 'STALE' }))).toBe(
      'POSE_NOT_LIVE',
    )
    expect(
      code(() => ed.teachPoint('INSPECTION', 'T3', { ...live(0, 0, 0), value: null, quality: 'UNKNOWN' })),
    ).toBe('POSE_NOT_LIVE')
    expect(code(() => ed.teachPoint('INSPECTION', 'T4', live(0, 0, 0, { localization: 'LOST' })))).toBe(
      'LOCALIZATION_NOT_OK',
    )
    expect(
      code(() =>
        ed.teachPoint('INSPECTION', 'T5', live(0, 0, 0, { map_code: 'DEMO_PARKING', map_version: '1' })),
      ),
    ).toBe('POSE_MAP_MISMATCH')
  })
})

describe('manifest export', () => {
  it('never claims traversability and flags missing return-home', () => {
    const ed = new SceneEditor(blank())
    ed.addPoint({ kind: 'INSPECTION', code: 'I1', pose: makePose(1, 0, 0) })
    const m = ed.toManifest('2026-11-27T09:00:00+08:00') as {
      validation: { traversability: string; references_ok: boolean; issues: { code: string }[] }
      digest: null
      contract_version: string
    }
    expect(m.contract_version).toBe('2.1.0-draft.3')
    expect(m.validation.traversability).toBe('PENDING_VERIFICATION')
    expect(m.validation.references_ok).toBe(false)
    expect(m.validation.issues.map((i) => i.code)).toContain('RETURN_HOME_POINT_MISSING')
    expect(m.digest).toBeNull()
  })
})

describe('WEB-R3 route business attributes', () => {
  function withRoute() {
    const ed = new SceneEditor(blank())
    const ids = [
      ed.addPoint({ kind: 'INSPECTION', code: 'WP01', pose: makePose(0, 0, 0.5) }),
      ed.addPoint({ kind: 'INSPECTION', code: 'WP02', pose: makePose(3, 0, 1.0) }),
      ed.addPoint({ kind: 'INSPECTION', code: 'WP03', pose: makePose(3, 4, -1.0) }),
    ]
    const r = ed.addRoute('CORP-REF', ids)
    return { ed, ids, r }
  }
  it('rename (unique), closed flag and reference length (closing segment only when closed)', () => {
    const { ed, ids, r } = withRoute()
    ed.renameRoute(r, 'AREA-A')
    expect(ed.scene.routes[0].code).toBe('AREA-A')
    ed.addRoute('OTHER', ids.slice(0, 2))
    expect(code(() => ed.renameRoute(r, 'OTHER'))).toBe('DUPLICATE_ROUTE_CODE')
    expect(ed.routeLength(r)).toBeCloseTo(3 + 4, 9)
    ed.setRouteClosed(r, true)
    expect(ed.scene.routes[0].closed).toBe(true)
    expect(ed.routeLength(r)).toBeCloseTo(3 + 4 + 5, 9)
    ed.undo()
    expect(ed.scene.routes[0].closed).toBe(false)
  })
  it('reverse flips the order, arrivals travel with their waypoint, point yaws are unchanged', () => {
    const { ed, ids, r } = withRoute()
    ed.setArrival(r, 0, 'PASS_THROUGH')
    const before = ed.scene.points.map((p) => p.pose.yaw)
    const arrivals = [...ed.scene.routes[0].arrivals]
    ed.reverseRoute(r)
    expect(ed.scene.routes[0].point_refs).toEqual([...ids].reverse())
    expect(ed.scene.routes[0].arrivals).toEqual([...arrivals].reverse())
    expect(ed.scene.points.map((p) => p.pose.yaw)).toEqual(before)
  })
  it('all five point kinds can be created and a kind can be changed without touching the pose', () => {
    const ed = new SceneEditor(blank())
    for (const kind of ['INSPECTION', 'FIRE_OPERATION', 'RETURN_HOME', 'WAITING', 'TRANSIT'] as const)
      ed.addPoint({ kind, code: kind, pose: makePose(1, 1, 0.25) })
    const id = ed.scene.points.find((p) => p.code === 'WAITING')!.point_id
    ed.updatePoint(id, { kind: 'TRANSIT' })
    const p = ed.scene.points.find((q) => q.point_id === id)!
    expect(p.kind).toBe('TRANSIT')
    expect(p.pose).toMatchObject({ x: 1, y: 1, yaw: 0.25 })
  })
})

// ---------------------------------------------------------------- R002-R11 B1
import { NavMapGrid } from '@/lib/nav-map'

function boundsGrid(): NavMapGrid {
  return new NavMapGrid(
    {
      image: 'sim.pgm',
      resolution: 0.05,
      origin: { x: -10, y: -10, yaw: 0 },
      negate: 0,
      occupied_thresh: 0.65,
      free_thresh: 0.196,
      mode: 'trinary',
    },
    400,
    400,
  )
}

describe('B1 点位边界合同（§6.3：新增点必须落在地图边界内，越界拒绝，不 clamp）', () => {
  it('addPoint：地图内/左边界/下边界合法；地图外/右边界/上边界拒绝且状态不变', () => {
    const ed = new SceneEditor(blank(), boundsGrid())
    expect(code(() => ed.addPoint({ kind: 'INSPECTION', code: 'INSP-01', pose: makePose(5, 5, 0) }))).toBe(
      'NO_ERROR',
    )
    // 左边界 x=-10（col=0）与下边界 y=-10（row=0）合法
    expect(code(() => ed.addPoint({ kind: 'WAITING', code: 'WAIT-01', pose: makePose(-10, -10, 0) }))).toBe(
      'NO_ERROR',
    )
    expect(ed.scene.points).toHaveLength(2)
    // 地图外
    expect(code(() => ed.addPoint({ kind: 'INSPECTION', code: 'INSP-02', pose: makePose(20, 5, 0) }))).toBe(
      'POINT_OUTSIDE_NAV_MAP',
    )
    // 右边界 x=10（col=400）越界
    expect(code(() => ed.addPoint({ kind: 'INSPECTION', code: 'INSP-03', pose: makePose(10, 5, 0) }))).toBe(
      'POINT_OUTSIDE_NAV_MAP',
    )
    // 上边界 y=10（row=400）越界
    expect(code(() => ed.addPoint({ kind: 'INSPECTION', code: 'INSP-04', pose: makePose(5, 10, 0) }))).toBe(
      'POINT_OUTSIDE_NAV_MAP',
    )
    expect(ed.scene.points).toHaveLength(2)
    expect(ed.canUndo).toBe(true)
  })

  it('updatePoint：位置改动越界拒绝，模型与撤销栈不变；yaw/编号等非位置改动不受边界影响', () => {
    const ed = new SceneEditor(blank(), boundsGrid())
    const id = ed.addPoint({ kind: 'INSPECTION', code: 'INSP-01', pose: makePose(1, 1, 0) })
    const undoBefore = ed.canUndo
    expect(code(() => ed.updatePoint(id, { x: 15 }))).toBe('POINT_OUTSIDE_NAV_MAP')
    expect(code(() => ed.updatePoint(id, { y: -11 }))).toBe('POINT_OUTSIDE_NAV_MAP')
    expect(ed.scene.points[0].pose).toEqual(makePose(1, 1, 0))
    expect(ed.canUndo).toBe(undoBefore)
    // 仅 yaw / 编号改动不受影响（越界 legacy 点可改名、转朝向）
    expect(code(() => ed.updatePoint(id, { yaw: 0.5 }))).toBe('NO_ERROR')
    expect(code(() => ed.updatePoint(id, { code: 'INSP-01B' }))).toBe('NO_ERROR')
  })

  it('无 grid 的编辑器不做边界检查（兼容既有构造）', () => {
    const loose = new SceneEditor(blank())
    const id = loose.addPoint({ kind: 'WAITING', code: 'WAIT-01', pose: makePose(99, 99, 0) })
    expect(code(() => loose.updatePoint(id, { x: 120 }))).toBe('NO_ERROR')
  })
})

// ---------------------------------------------------------------- R002-R11 B2
const rectAt = (x0: number, y0: number, x1: number, y1: number) => [
  { x: x0, y: y0 },
  { x: x1, y: y0 },
  { x: x1, y: y1 },
  { x: x0, y: y1 },
]
function seededB2(): SceneEditor {
  const ed = new SceneEditor(blank(), boundsGrid())
  ed.addSlot('S-01', rectAt(1, 1, 3, 5), makePose(2, 3, 0))
  return ed
}

describe('B2 车位语义校验（§7.2：顶点越界/中心一致/重叠警告）', () => {
  it('顶点越界（含非 finite）→ SLOT_VERTEX_OUTSIDE_NAV_MAP error 提示', () => {
    const ed = seededB2()
    ed.addSlot('S-02', rectAt(5, 1, 8, 5), makePose(6.5, 3, 0)) // 世界 x=5..8（地图 x∈[-10,10)）→ 合法
    expect(ed.validate().filter((i) => i.code === 'SLOT_VERTEX_OUTSIDE_NAV_MAP')).toHaveLength(0)
    ed.addSlot('S-03', rectAt(15, 1, 18, 5), makePose(16.5, 3, 0)) // 世界 x=15 → 越界
    const out = ed.validate().filter((i) => i.code === 'SLOT_VERTEX_OUTSIDE_NAV_MAP')
    expect(out).toHaveLength(1)
    expect(out[0].ref).toBe('S-03')
  })
  it('中心与质心不一致 → SLOT_CENTER_INCONSISTENT error 提示；一致则无', () => {
    const ed = seededB2()
    expect(ed.validate().filter((i) => i.code === 'SLOT_CENTER_INCONSISTENT')).toHaveLength(0)
    ed.updateSlot(ed.scene.parking_slots[0].slot_id, { x: 20, y: 20 })
    const issues = ed.validate().filter((i) => i.code === 'SLOT_CENTER_INCONSISTENT')
    expect(issues).toHaveLength(1)
    expect(issues[0].ref).toBe('S-01')
  })
  it('重叠警告：内部相交/包含 → SLOT_OVERLAP warning；仅共边相邻不警告', () => {
    const ed = seededB2()
    ed.addSlot('S-02', rectAt(3, 1, 5, 5), makePose(4, 3, 0)) // 与 S-01 共边（x=3）→ 不警告
    expect(ed.validate().filter((i) => i.code === 'SLOT_OVERLAP')).toHaveLength(0)
    ed.addSlot('S-03', rectAt(2, 2, 4, 4), makePose(3, 3, 0)) // 与 S-01 内部相交
    const overlap = ed.validate().filter((i) => i.code === 'SLOT_OVERLAP')
    expect(overlap.length).toBeGreaterThanOrEqual(1)
    expect(overlap.every((i) => i.level === 'warning')).toBe(true)
  })
})

describe('B2 编号提案（§7.3：可重复、稳定、人工确认才写入）', () => {
  const slot = (id: string, code: string, x: number, y: number) =>
    ({
      slot_id: id,
      code,
      polygon: [
        { x: x, y: y },
        { x: x + 2, y: y },
        { x: x + 2, y: y + 4 },
        { x: x, y: y + 4 },
      ],
      center: makePose(x + 1, y + 2, 0),
      enabled: true,
    }) as ParkingSlot

  it('同一输入产生相同提案（可重复、稳定）；方向决定行列排序', () => {
    const slots = [slot('a', 'OLD-1', 0, 0), slot('b', 'OLD-2', 3, 0), slot('c', 'OLD-3', 0, 6)]
    const p1 = proposeRenumber(slots, 'A', 0)
    const p2 = proposeRenumber(slots, 'A', 0)
    expect(p1).toEqual(p2)
    const rows = new Set(p1.changes.map((c) => c.to.split('-')[1]))
    expect(rows.size).toBe(2)
    expect(p1.changes.find((c) => c.slot_id === 'a')!.to).toBe('A-01-001')
    expect(p1.changes.find((c) => c.slot_id === 'b')!.to).toBe('A-01-002')
  })

  it('提案冲突检测：目标编号与未参与重排的现有编号冲突时登记冲突，不静默改写', () => {
    const existing = slot('x', 'A-01-002', 20, 20) // 已存在的编号（不在提案输入中）
    const slots = [slot('a', 'OLD-1', 0, 0), slot('b', 'OLD-2', 3, 0)]
    const p = proposeRenumber(slots, 'A', 0, [existing])
    expect(p.conflicts.length).toBeGreaterThanOrEqual(1)
    expect(p.conflicts.some((c) => c.to === 'A-01-002')).toBe(true)
  })

  it('提案只是预览：不调用 apply 前模型编号不变', () => {
    const ed = seededB2()
    ed.addSlot('S-02', rectAt(3, 1, 5, 5), makePose(4, 3, 0))
    const before = ed.scene.parking_slots.map((s) => s.code)
    void proposeRenumber(ed.scene.parking_slots, 'A', 0)
    expect(ed.scene.parking_slots.map((s) => s.code)).toEqual(before)
  })
})
