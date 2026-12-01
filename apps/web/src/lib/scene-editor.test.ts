import { describe, expect, it } from 'vitest'
import {
  SceneEditor,
  detectRectangle,
  makePose,
  nextFreeCode,
  polygonArea,
  rectangleCorners,
  validatePolygonRing,
  type SceneState,
} from './scene-editor'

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

const RECT = [
  { x: 0, y: 0 },
  { x: 5, y: 0 },
  { x: 5, y: 2.4 },
  { x: 0, y: 2.4 },
]

describe('polygon geometry (W1 §5.2)', () => {
  it('rectangleCorners: yaw=0 keeps local axes aligned with world axes', () => {
    const corners = rectangleCorners(10, 20, 0, 4, 2)
    expect(corners).toEqual([
      { x: 8, y: 19 },
      { x: 12, y: 19 },
      { x: 12, y: 21 },
      { x: 8, y: 21 },
    ])
  })

  it('rectangleCorners: yaw=90° rotates the long axis onto +Y (world)', () => {
    const corners = rectangleCorners(0, 0, Math.PI / 2, 4, 2)
    expect(corners[0].x).toBeCloseTo(1, 10)
    expect(corners[0].y).toBeCloseTo(-2, 10)
    expect(corners[1].x).toBeCloseTo(1, 10)
    expect(corners[1].y).toBeCloseTo(2, 10)
    expect(corners[2].x).toBeCloseTo(-1, 10)
    expect(corners[2].y).toBeCloseTo(2, 10)
  })

  it('rectangleCorners: yaw=0 center matches polygon center and independent area math agrees', () => {
    const corners = rectangleCorners(3, 4, 0.7, 5, 2.4)
    expect(polygonArea(corners)).toBeCloseTo(12, 10)
    const cx = corners.reduce((s, p) => s + p.x, 0) / 4
    const cy = corners.reduce((s, p) => s + p.y, 0) / 4
    expect(cx).toBeCloseTo(3, 10)
    expect(cy).toBeCloseTo(4, 10)
  })

  it('rectangleCorners rejects zero/negative/non-finite sizes', () => {
    expect(() => rectangleCorners(0, 0, 0, 0, 2)).toThrow(/RECTANGLE_SIZE_INVALID/)
    expect(() => rectangleCorners(0, 0, 0, -1, 2)).toThrow(/RECTANGLE_SIZE_INVALID/)
    expect(() => rectangleCorners(0, 0, 0, Number.NaN, 2)).toThrow(/RECTANGLE_SIZE_INVALID/)
    expect(() => rectangleCorners(0, 0, 0, 4, Number.POSITIVE_INFINITY)).toThrow(/RECTANGLE_SIZE_INVALID/)
  })

  it('validatePolygonRing accepts a simple rectangle', () => {
    expect(() => validatePolygonRing(RECT)).not.toThrow()
  })

  it('validatePolygonRing rejects fewer than 3 vertices', () => {
    expect(() => validatePolygonRing(RECT.slice(0, 2))).toThrow(/POLYGON_TOO_FEW_VERTICES/)
  })

  it('validatePolygonRing rejects duplicate vertices', () => {
    expect(() => validatePolygonRing([RECT[0], RECT[1], RECT[2], { x: RECT[0].x, y: RECT[0].y }])).toThrow(
      /POLYGON_DUPLICATE_VERTEX/,
    )
  })

  it('validatePolygonRing rejects a bowtie (self-intersection)', () => {
    expect(() =>
      validatePolygonRing([
        { x: 0, y: 0 },
        { x: 4, y: 4 },
        { x: 0, y: 4 },
        { x: 4, y: 0 },
      ]),
    ).toThrow(/POLYGON_SELF_INTERSECTION/)
  })

  it('validatePolygonRing rejects zero area (collinear ring)', () => {
    expect(() =>
      validatePolygonRing([
        { x: 0, y: 0 },
        { x: 2, y: 0 },
        { x: 4, y: 0 },
      ]),
    ).toThrow(/POLYGON_ZERO_AREA/)
  })

  it('validatePolygonRing rejects non-finite coordinates', () => {
    expect(() =>
      validatePolygonRing([
        { x: 0, y: 0 },
        { x: 1, y: 0 },
        { x: Number.NaN, y: 1 },
      ]),
    ).toThrow(/NON_FINITE_NUMBER/)
  })
})

describe('SceneEditor slots (W1 §5.2)', () => {
  it('addSlot stores an axis-aligned rectangle with exact corners', () => {
    const ed = new SceneEditor(baseState())
    const id = ed.addSlot('S-01', RECT, makePose(2.5, 1.2, 0))
    const slot = ed.scene.parking_slots.find((s) => s.slot_id === id)!
    expect(slot.code).toBe('S-01')
    expect(slot.enabled).toBe(true)
    expect(slot.center.x).toBeCloseTo(2.5, 10)
    expect(slot.polygon).toEqual(RECT)
  })

  it('addSlot rejects invalid geometry and leaves the model untouched', () => {
    const ed = new SceneEditor(baseState())
    expect(() =>
      ed.addSlot(
        'S-01',
        [
          { x: 0, y: 0 },
          { x: 4, y: 4 },
          { x: 0, y: 4 },
          { x: 4, y: 0 },
        ],
        makePose(0, 0, 0),
      ),
    ).toThrow(/POLYGON_SELF_INTERSECTION/)
    expect(ed.scene.parking_slots).toHaveLength(0)
    expect(ed.canUndo).toBe(false)
  })

  it('updateSlot: geometry + center + yaw in one atomic step, invalid patch rejected without mutation', () => {
    const ed = new SceneEditor(baseState())
    const id = ed.addSlot('S-01', RECT, makePose(2.5, 1.2, 0))
    expect(() =>
      ed.updateSlot(id, {
        polygon: [
          { x: 0, y: 0 },
          { x: 1, y: 0 },
          { x: 0, y: 0 },
        ],
      }),
    ).toThrow(/POLYGON_DUPLICATE_VERTEX/)
    expect(ed.scene.parking_slots[0].polygon).toEqual(RECT)

    ed.updateSlot(id, { x: 1, y: 2, yaw: Math.PI / 2 })
    const slot = ed.scene.parking_slots[0]
    expect(slot.center.x).toBe(1)
    expect(slot.center.y).toBe(2)
    expect(slot.center.yaw).toBeCloseTo(Math.PI / 2, 10)
    expect(slot.polygon).toEqual(RECT) // geometry untouched by this patch
    expect(ed.canUndo).toBe(true)
  })

  it('updateSlot rename propagates to every associated point (K02) — slot_id stays stable', () => {
    const ed = new SceneEditor(baseState())
    const slotId = ed.addSlot('S-01', RECT, makePose(2.5, 1.2, 0))
    const p1 = ed.addPoint({
      kind: 'INSPECTION',
      code: 'INSP-01',
      pose: makePose(1, 1, 0),
      parking_slot_code: 'S-01',
    })
    const p2 = ed.addPoint({
      kind: 'FIRE_OPERATION',
      code: 'FIRE-01',
      pose: makePose(2, 1, 0),
      parking_slot_code: 'S-01',
    })
    ed.updateSlot(slotId, { code: 'S-02' })
    const slot = ed.scene.parking_slots[0]
    expect(slot.slot_id).toBe(slotId)
    expect(slot.code).toBe('S-02')
    expect(ed.scene.points.find((p) => p.point_id === p1)!.parking_slot_code).toBe('S-02')
    expect(ed.scene.points.find((p) => p.point_id === p2)!.parking_slot_code).toBe('S-02')
    expect(ed.pointsOfSlot(slotId)).toHaveLength(2)
    // one undo step brings the rename AND the references back
    ed.undo()
    expect(ed.scene.parking_slots[0].code).toBe('S-01')
    expect(ed.scene.points.find((p) => p.point_id === p1)!.parking_slot_code).toBe('S-01')
  })

  it('updateSlot rename to a duplicate code is rejected', () => {
    const ed = new SceneEditor(baseState())
    const a = ed.addSlot('S-01', RECT, makePose(0, 0, 0))
    ed.addSlot(
      'S-02',
      RECT.map((v) => ({ x: v.x + 20, y: v.y })),
      makePose(22.5, 1.2, 0),
    )
    expect(() => ed.updateSlot(a, { code: 'S-02' })).toThrow(/DUPLICATE_SLOT_CODE/)
  })

  it('moveSlot translates polygon and center together, one undo step', () => {
    const ed = new SceneEditor(baseState())
    const id = ed.addSlot('S-01', RECT, makePose(2.5, 1.2, 0))
    ed.moveSlot(id, 3, -1)
    const slot = ed.scene.parking_slots[0]
    expect(slot.center.x).toBeCloseTo(5.5, 10)
    expect(slot.center.y).toBeCloseTo(0.2, 10)
    expect(slot.polygon[0].x).toBeCloseTo(3, 10)
    expect(slot.polygon[2].y).toBeCloseTo(1.4, 10)
    ed.undo()
    expect(ed.scene.parking_slots[0].polygon).toEqual(RECT)
  })

  it('rotateSlot rotates polygon AND center yaw about the centre', () => {
    const ed = new SceneEditor(baseState())
    const id = ed.addSlot('S-01', RECT, makePose(2.5, 1.2, 0))
    ed.rotateSlot(id, Math.PI / 2)
    const slot = ed.scene.parking_slots[0]
    expect(slot.center.yaw).toBeCloseTo(Math.PI / 2, 10)
    // long edge now vertical in world: |y| span 5, |x| span 2.4 around centre
    const ys = slot.polygon.map((p) => p.y)
    expect(Math.max(...ys) - Math.min(...ys)).toBeCloseTo(5, 10)
    const xs = slot.polygon.map((p) => p.x)
    expect(Math.max(...xs) - Math.min(...xs)).toBeCloseTo(2.4, 10)
  })

  it('deleteSlot refuses when a point still references the slot (SLOT_IN_USE)', () => {
    const ed = new SceneEditor(baseState())
    const id = ed.addSlot('S-01', RECT, makePose(2.5, 1.2, 0))
    ed.addPoint({ kind: 'INSPECTION', code: 'INSP-01', pose: makePose(1, 1, 0), parking_slot_code: 'S-01' })
    expect(() => ed.deleteSlot(id)).toThrow(/SLOT_IN_USE/)
    expect(ed.scene.parking_slots).toHaveLength(1)
  })

  it('nextSlotCode reuses the smallest free number after a deletion (never length+1)', () => {
    const ed = new SceneEditor(baseState())
    ed.addSlot('S-01', RECT, makePose(0, 0, 0))
    ed.addSlot(
      'S-02',
      RECT.map((v) => ({ x: v.x + 20, y: v.y })),
      makePose(22.5, 1.2, 0),
    )
    const deleted = ed.addSlot(
      'S-03',
      RECT.map((v) => ({ x: v.x + 40, y: v.y })),
      makePose(42.5, 1.2, 0),
    )
    ed.deleteSlot(deleted)
    expect(ed.nextSlotCode()).toBe('S-03')
  })

  it('nextFreeCode helper: first free with a custom prefix', () => {
    expect(nextFreeCode(['S-01', 'S-03'], 'S')).toBe('S-02')
    expect(nextFreeCode([], 'X')).toBe('X-01')
  })
})

describe('detectRectangle (W1 inspector)', () => {
  it('recognises an axis-aligned rectangle: length along first edge, width perpendicular', () => {
    const r = detectRectangle(rectangleCorners(5, 5, 0, 5, 2.4))
    expect(r).not.toBeNull()
    expect(r!.length).toBeCloseTo(5, 10)
    expect(r!.width).toBeCloseTo(2.4, 10)
    expect(r!.yaw).toBeCloseTo(0, 10)
  })

  it('recognises a rotated rectangle with the heading of its long edge', () => {
    const yaw = Math.PI / 6
    const r = detectRectangle(rectangleCorners(1, 2, yaw, 4, 2))
    expect(r!.yaw).toBeCloseTo(yaw, 10)
    expect(r!.length).toBeCloseTo(4, 10)
  })

  it('returns null for a non-rectangular polygon', () => {
    expect(
      detectRectangle([
        { x: 0, y: 0 },
        { x: 4, y: 0 },
        { x: 5, y: 3 },
        { x: 0, y: 3 },
      ]),
    ).toBeNull()
    expect(detectRectangle(RECT.slice(0, 3))).toBeNull()
  })
})

describe('HOME uniqueness hint (W1 §5.2)', () => {
  it('0 HOME points -> MISSING error hint', () => {
    const ed = new SceneEditor(baseState())
    const issues = ed.validate()
    expect(issues.some((i) => i.code === 'RETURN_HOME_POINT_MISSING')).toBe(true)
  })

  it('1 HOME point -> no HOME hint', () => {
    const ed = new SceneEditor(baseState())
    ed.addPoint({ kind: 'RETURN_HOME', code: 'HOME', pose: makePose(0, 0, 0) })
    const issues = ed.validate()
    expect(issues.some((i) => i.code.startsWith('RETURN_HOME'))).toBe(false)
  })

  it('2 HOME points -> AMBIGUOUS error hint (server refuses at publish)', () => {
    const ed = new SceneEditor(baseState())
    ed.addPoint({ kind: 'RETURN_HOME', code: 'HOME', pose: makePose(0, 0, 0) })
    ed.addPoint({ kind: 'RETURN_HOME', code: 'HOME-2', pose: makePose(1, 1, 0) })
    const issues = ed.validate()
    expect(issues.some((i) => i.code === 'RETURN_HOME_POINT_AMBIGUOUS')).toBe(true)
  })

  it('a self-intersecting slot shows up in validate() hints', () => {
    const state = baseState()
    state.parking_slots.push({
      slot_id: 's1',
      code: 'S-01',
      polygon: [
        { x: 0, y: 0 },
        { x: 4, y: 4 },
        { x: 0, y: 4 },
        { x: 4, y: 0 },
      ],
      center: makePose(2, 2, 0),
      enabled: true,
    })
    const ed = new SceneEditor(state)
    expect(ed.validate().some((i) => i.code === 'POLYGON_SELF_INTERSECTION')).toBe(true)
  })
})

describe('mutations on non-DRAFT refuse (unchanged contract)', () => {
  it('updateSlot on a PUBLISHED scene throws SCENE_NOT_DRAFT', () => {
    const state = baseState()
    state.status = 'PUBLISHED'
    state.parking_slots.push({
      slot_id: 's1',
      code: 'S-01',
      polygon: RECT,
      center: makePose(2.5, 1.2, 0),
      enabled: true,
    })
    const ed = new SceneEditor(state)
    expect(() => ed.updateSlot('s1', { x: 9 })).toThrow(/SCENE_NOT_DRAFT/)
  })
})
