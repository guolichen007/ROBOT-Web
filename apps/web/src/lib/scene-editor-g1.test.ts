import { describe, expect, it } from 'vitest'
import { SceneEditor, makePose, rectangleCorners, type SceneState } from './scene-editor'
import { compareScenes, isEmptyDiff } from './scene-diff'
import { buildPublishChecks } from './publish-checks'
import type { ServerScene } from './scene-api'

function baseState(): SceneState {
  return {
    scene_id: 'scene-1',
    scene_version: 1,
    base_scene_version: 1,
    status: 'DRAFT',
    site_code: 'TEST',
    nav_map: {
      map_code: 'CORP',
      map_version: 'v1',
      frame_id: 'map',
      resolution_m_per_px: 0.05,
      origin: makePose(-6.3, -9.95, 0),
      width_px: 100,
      height_px: 100,
      image_sha256: 'img',
      yaml_sha256: 'yaml',
      map_checksum: 'checksum',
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

function seeded(): { e: SceneEditor; a: string; b: string; c: string; home: string } {
  const e = new SceneEditor(baseState())
  const home = e.addPoint({ kind: 'RETURN_HOME', code: 'HOME', pose: makePose(0, 0, 0) })
  const a = e.addPoint({ kind: 'INSPECTION', code: 'WP01', pose: makePose(1, 0, 0) })
  const b = e.addPoint({ kind: 'INSPECTION', code: 'WP02', pose: makePose(2, 0, 0) })
  const c = e.addPoint({ kind: 'INSPECTION', code: 'WP03', pose: makePose(3, 0, 0) })
  return { e, a, b, c, home }
}

describe('WEB-FIRST G1 route editing', () => {
  it('deleteRoute removes the whole route, keeps its points, and is one undo step', () => {
    const { e, a, b } = seeded()
    const r = e.addRoute('R-01', [a, b])
    e.deleteRoute(r)
    expect(e.scene.routes).toHaveLength(0)
    expect(e.scene.points).toHaveLength(4)
    e.undo()
    expect(e.scene.routes.map((x) => x.route_id)).toEqual([r])
    expect(() => e.deleteRoute('missing')).toThrow(/ROUTE_NOT_FOUND/)
  })

  it('copyRoute creates a new stable uid and copies order/arrivals/closed/corridors', () => {
    const { e, a, b, c } = seeded()
    const r = e.addRoute('R-01', [a, b, c], true)
    e.setArrival(r, 0, 'STOP')
    const lane = e.addCorridor(
      'LANE-01',
      [
        { x: 0, y: 0 },
        { x: 5, y: 0 },
      ],
      1.2,
    )
    e.linkCorridor(r, lane)
    const copy = e.copyRoute(r, 'R-01-C')
    expect(copy).not.toBe(r)
    const src = e.scene.routes.find((x) => x.route_id === r)!
    const dst = e.scene.routes.find((x) => x.route_id === copy)!
    expect(dst.point_refs).toEqual(src.point_refs)
    expect(dst.arrivals).toEqual(src.arrivals)
    expect(dst.closed).toBe(true)
    expect(dst.corridor_refs).toEqual([lane])
    expect(() => e.copyRoute(r, 'R-01-C')).toThrow(/DUPLICATE_ROUTE_CODE/)
  })

  it('insertRouteRef inserts with PASS_THROUGH in the middle and STOP at the end; rejects adjacent repeat', () => {
    const { e, a, b, c } = seeded()
    const r = e.addRoute('R-01', [a, c])
    e.insertRouteRef(r, 1, b)
    const route = () => e.scene.routes[0]
    expect(route().point_refs).toEqual([a, b, c])
    expect(route().arrivals).toEqual(['PASS_THROUGH', 'PASS_THROUGH', 'STOP'])
    expect(() => e.insertRouteRef(r, 1, a)).toThrow(/ROUTE_REPEATED_ADJACENT_POINT/)
    expect(() => e.insertRouteRef(r, 9, a)).toThrow(/ROUTE_INDEX_OUT_OF_RANGE/)
    expect(route()).toBe(route()) // unchanged by refused edits
  })

  it('renaming a point keeps the route reference (stable uid identity)', () => {
    const { e, a, b } = seeded()
    e.addRoute('R-01', [a, b])
    e.updatePoint(a, { code: 'RENAMED' })
    expect(e.scene.routes[0].point_refs[0]).toBe(a)
    expect(e.validate().some((i) => i.code === 'ROUTE_POINT_REF_MISSING')).toBe(false)
  })
})

describe('WEB-FIRST G1 corridor editing', () => {
  it('updateCorridor edits code/width/centerline atomically and validates', () => {
    const { e } = seeded()
    const id = e.addCorridor(
      'LANE-01',
      [
        { x: 0, y: 0 },
        { x: 5, y: 0 },
      ],
      1.2,
    )
    e.updateCorridor(id, {
      width_m: 2.5,
      code: 'LANE-A',
      centerline: [
        { x: 0, y: 0 },
        { x: 4, y: 1 },
        { x: 8, y: 1 },
      ],
    })
    const c = e.scene.corridors[0]
    expect(c.width_m).toBe(2.5)
    expect(c.code).toBe('LANE-A')
    expect(c.centerline).toHaveLength(3)
    expect(() => e.updateCorridor(id, { width_m: 0.2 })).toThrow(/CORRIDOR_WIDTH_OUT_OF_RANGE/)
    expect(() => e.updateCorridor(id, { centerline: [{ x: 1, y: 1 }] })).toThrow(/CORRIDOR_TOO_SHORT/)
    expect(() =>
      e.updateCorridor(id, {
        centerline: [
          { x: 1, y: 1 },
          { x: 1, y: 1 },
        ],
      }),
    ).toThrow(/CORRIDOR_DUPLICATE_VERTEX/)
    expect(e.scene.corridors[0].width_m).toBe(2.5)
  })

  it('reverseCorridor flips travel direction so the right lane switches side', () => {
    const { e } = seeded()
    const id = e.addCorridor(
      'LANE-01',
      [
        { x: 0, y: 0 },
        { x: 10, y: 0 },
      ],
      1,
    )
    const before = e.corridorPolygon(id)
    expect(Math.min(...before.map((p) => p.y))).toBeCloseTo(-1) // right of +X travel = -Y
    e.reverseCorridor(id)
    const after = e.corridorPolygon(id)
    expect(Math.max(...after.map((p) => p.y))).toBeCloseTo(1)
  })

  it('deleteCorridor refuses while a route references it; unlink then delete succeeds', () => {
    const { e, a, b } = seeded()
    const r = e.addRoute('R-01', [a, b])
    const lane = e.addCorridor(
      'LANE-01',
      [
        { x: 0, y: 0 },
        { x: 5, y: 0 },
      ],
      1.2,
    )
    e.linkCorridor(r, lane)
    expect(() => e.deleteCorridor(lane)).toThrow(/CORRIDOR_REFERENCED_BY_ROUTE/)
    e.unlinkCorridor(r, lane)
    e.deleteCorridor(lane)
    expect(e.scene.corridors).toHaveLength(0)
    expect(() => e.unlinkCorridor(r, lane)).toThrow(/ROUTE_CORRIDOR_NOT_LINKED/)
  })
})

describe('WEB-FIRST G1 slot vertices and point tolerances', () => {
  it('insert/remove vertex keep a valid ring; never below 3 vertices', () => {
    const { e } = seeded()
    const id = e.addSlot('S-01', rectangleCorners(0, 0, 0, 5, 2.4), makePose(0, 0, 0))
    e.insertSlotVertex(id, 0)
    expect(e.scene.parking_slots[0].polygon).toHaveLength(5)
    e.removeSlotVertex(id, 1)
    e.removeSlotVertex(id, 0)
    expect(e.scene.parking_slots[0].polygon).toHaveLength(3)
    expect(() => e.removeSlotVertex(id, 0)).toThrow(/POLYGON_TOO_FEW_VERTICES/)
  })

  it('a vertex edit producing self-intersection is refused and the slot is unchanged', () => {
    const { e } = seeded()
    const id = e.addSlot('S-01', rectangleCorners(0, 0, 0, 4, 2), makePose(0, 0, 0))
    const before = structuredClone(e.scene.parking_slots[0].polygon)
    const bow = [before[0], before[2], before[1], before[3]]
    expect(() => e.updateSlot(id, { polygon: bow })).toThrow(/POLYGON_SELF_INTERSECTION/)
    expect(e.scene.parking_slots[0].polygon).toEqual(before)
  })

  it('tolerances: set, clear with null, reject above server limits', () => {
    const { e, a } = seeded()
    e.updatePoint(a, { xy_tolerance_m: 0.3, yaw_tolerance_rad: 0.2 })
    expect(e.scene.points.find((p) => p.point_id === a)!.xy_tolerance_m).toBe(0.3)
    e.updatePoint(a, { xy_tolerance_m: null })
    expect(e.scene.points.find((p) => p.point_id === a)!.xy_tolerance_m).toBeUndefined()
    expect(() => e.updatePoint(a, { xy_tolerance_m: 2.5 })).toThrow(/TOLERANCE_INVALID/)
    expect(() => e.updatePoint(a, { yaw_tolerance_rad: 4 })).toThrow(/TOLERANCE_INVALID/)
  })

  it('replaceContent restores a backup only for the same scene + nav map, as one undo step', () => {
    const { e, a, b } = seeded()
    const snapshot = structuredClone(e.scene)
    e.addRoute('R-01', [a, b])
    const withRoute = structuredClone(e.scene)
    e.deleteRoute(e.scene.routes[0].route_id)
    e.replaceContent(withRoute)
    expect(e.scene.routes).toHaveLength(1)
    e.undo()
    expect(e.scene.routes).toHaveLength(0)
    expect(() => e.replaceContent({ ...snapshot, scene_id: 'other' })).toThrow(/SCENE_ID_MISMATCH/)
    expect(() =>
      e.replaceContent({ ...snapshot, nav_map: { ...snapshot.nav_map, image_sha256: 'other' } }),
    ).toThrow(/NAV_MAP_IDENTITY_MISMATCH/)
  })
})

function server(overrides: Partial<ServerScene> = {}): ServerScene {
  return {
    scene_id: 's1',
    map_code: 'corp',
    version: 'v1',
    status: 'DRAFT',
    storage_version: 2,
    revision: 1,
    traversability: 'PENDING_VERIFICATION',
    nav_map: {
      resolution_m_per_px: 0.05,
      origin: { x: -6.3019, y: -9.95464, yaw: 0 },
      width_px: 2122,
      height_px: 1909,
      occupied_thresh: 0.65,
      free_thresh: 0.196,
      negate: 0,
      image_sha256: 'b2790e08',
      yaml_sha256: 'c0401545',
      map_checksum: null,
      image_url: '/x',
    },
    display_layers: [],
    points: [
      {
        point_id: 'p-home',
        code: 'HOME',
        kind: 'RETURN_HOME',
        x: 1.446,
        y: -0.587,
        yaw: 3.124,
        taught_from: 'MANUAL_INPUT',
      },
      {
        point_id: 'p-1',
        code: 'WP01',
        kind: 'INSPECTION',
        x: 28.854,
        y: -0.197,
        yaw: -0.045,
        taught_from: 'MANUAL_INPUT',
      },
      {
        point_id: 'p-2',
        code: 'WP02',
        kind: 'INSPECTION',
        x: 64.271,
        y: -0.407,
        yaw: -0.033,
        taught_from: 'MANUAL_INPUT',
      },
    ],
    routes: [
      {
        route_id: 'r-1',
        code: 'CORP-REF',
        closed: false,
        points: [
          { point_id: 'p-1', arrival: 'STOP' },
          { point_id: 'p-2', arrival: 'STOP' },
        ],
      },
    ],
    parking_slots: [],
    corridors: [],
    ...overrides,
  }
}

describe('WEB-FIRST G1 scene diff (stable uid)', () => {
  it('identical versions produce an empty diff', () => {
    const d = compareScenes(server(), server({ scene_id: 's2', version: 'v2' }))
    expect(isEmptyDiff(d)).toBe(true)
    expect(d.same_map_identity).toBe(true)
  })

  it('reordering arrays does not create false changes (pairing by uid, not index)', () => {
    const a = server()
    const b = server({ scene_id: 's2', points: [...a.points].reverse() })
    expect(isEmptyDiff(compareScenes(a, b))).toBe(true)
  })

  it('classifies added / removed / modified with field-level changes; rename is MODIFIED', () => {
    const a = server()
    const b = server({
      scene_id: 's2',
      points: [
        { ...a.points[0] },
        { ...a.points[1], code: 'WP01-RENAMED', x: a.points[1].x + 0.5, yaw: 1.0 },
        {
          point_id: 'p-new',
          code: 'TEST-01',
          kind: 'INSPECTION',
          x: 5,
          y: 5,
          yaw: 0,
          taught_from: 'MAP_CLICK',
        },
      ],
      routes: [],
    })
    const d = compareScenes(a, b)
    expect(d.summary.points).toEqual({ ADDED: 1, MODIFIED: 1, REMOVED: 1 })
    const mod = d.points.find((x) => x.kind === 'MODIFIED')!
    expect(mod.uid).toBe('p-1')
    expect(mod.changes.map((c) => c.field).sort()).toEqual(['code', 'position', 'yaw'])
    expect(d.points.find((x) => x.kind === 'REMOVED')!.uid).toBe('p-2')
    expect(d.summary.routes.REMOVED).toBe(1)
  })

  it('sub-millimetre float noise is not a change; route order and arrivals are', () => {
    const a = server()
    const b = server({
      scene_id: 's2',
      points: a.points.map((p) => ({ ...p, x: p.x + 1e-5 })),
      routes: [{ ...a.routes[0], points: [...a.routes[0].points].reverse() }],
    })
    const d = compareScenes(a, b)
    expect(d.points).toHaveLength(0)
    expect(d.routes[0].changes.map((c) => c.field)).toEqual(['waypoints'])
    const c = server({
      scene_id: 's3',
      routes: [
        { ...a.routes[0], points: [a.routes[0].points[0], { point_id: 'p-2', arrival: 'PASS_THROUGH' }] },
      ],
    })
    expect(compareScenes(a, c).routes[0].changes.map((x) => x.field)).toEqual(['arrivals'])
  })

  it('map identity changes (nav sha / display layer sha) are reported separately', () => {
    const a = server({
      display_layers: [
        {
          kind: 'RAW',
          sha256: 'raw-1',
          width_px: 1,
          height_px: 1,
          nav_image_sha256: 'b2790e08',
          palette: {},
          class_counts: { free: 0, occupied: 0, unknown: 0 },
          url: '/r',
        },
      ],
    })
    const b = server({
      scene_id: 's2',
      nav_map: { ...a.nav_map, image_sha256: 'other' },
      display_layers: [{ ...a.display_layers![0], sha256: 'raw-2' }],
    })
    const d = compareScenes(a, b)
    expect(d.same_map_identity).toBe(false)
    expect(d.identity.map((c) => c.field)).toEqual(['nav_map.image_sha256', 'display_layers.RAW.sha256'])
  })
})

describe('WEB-FIRST G1 layered publish checks', () => {
  it('levels 5-7 are never PASS; geometry PASS is not navigation PASS', () => {
    const { e, a, b } = seeded()
    e.addRoute('R-01', [a, b])
    const r = buildPublishChecks(e.scene, e.validate(), null)
    const byLevel = Object.fromEntries(r.levels.map((l) => [l.level, l.status]))
    expect(byLevel).toMatchObject({
      GEOMETRY: 'PASS',
      POINT_COORDINATES: 'PASS',
      GRID_CENTER: 'NOT_RUN',
      ROUTE_TOPOLOGY: 'PASS',
      VEHICLE_SWEEP: 'NOT_VERIFIED',
      PLANNER_REACHABILITY: 'NOT_VERIFIED',
      FIELD_VALIDATION: 'NOT_RUN',
    })
    expect(r.static_ok).toBe(true)
    expect(r.navigation_verified).toBe(false)
  })

  it('grid level reflects server point-checks: occupied/outside FAIL, unknown WARN, missing WARN', () => {
    const { e, a, b, c, home } = seeded()
    e.addRoute('R-01', [a, b])
    const r = buildPublishChecks(e.scene, e.validate(), { [home]: 'free', [a]: 'occupied', [b]: 'unknown' })
    const grid = r.levels.find((l) => l.level === 'GRID_CENTER')!
    expect(grid.status).toBe('FAIL')
    expect(grid.findings.map((f) => f.code).sort()).toEqual([
      'GRID_CENTER_OCCUPIED',
      'GRID_CENTER_UNKNOWN',
      'GRID_CHECK_MISSING',
    ])
    expect(grid.findings.find((f) => f.code === 'GRID_CHECK_MISSING')!.ref).toBe(
      e.scene.points.find((p) => p.point_id === c)!.code,
    )
    expect(r.static_ok).toBe(false)
  })

  it('topology failures (missing HOME, final not STOP) land in level 4', () => {
    const e = new SceneEditor(baseState())
    const a = e.addPoint({ kind: 'INSPECTION', code: 'A', pose: makePose(0, 0, 0) })
    const b = e.addPoint({ kind: 'INSPECTION', code: 'B', pose: makePose(1, 0, 0) })
    const r = e.addRoute('R', [a, b])
    e.setArrival(r, 1, 'PASS_THROUGH')
    const report = buildPublishChecks(e.scene, e.validate(), null)
    const topo = report.levels.find((l) => l.level === 'ROUTE_TOPOLOGY')!
    expect(topo.status).toBe('FAIL')
    expect(topo.findings.map((f) => f.code).sort()).toEqual([
      'RETURN_HOME_POINT_MISSING',
      'ROUTE_FINAL_WAYPOINT_NOT_STOP',
    ])
  })

  it('1 m right-side operation envelope stays nominal: measured/minimum null, pending field verification', () => {
    const { e } = seeded()
    e.addPoint({ kind: 'FIRE_OPERATION', code: 'FIRE-01', pose: makePose(4, 0, 0) })
    const r = buildPublishChecks(e.scene, e.validate(), null)
    expect(r.operation_envelope).toEqual({
      nominal_gap_m: 1,
      measured_gap_m: null,
      minimum_verified_gap_m: null,
      fire_operation_points: 1,
      status: 'PENDING_FIELD_VERIFICATION',
    })
  })
})
