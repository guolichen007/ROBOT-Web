import { describe, expect, it } from 'vitest'
import {
  convexPolygonsInteriorOverlap,
  previewParkingRow,
  type MapBounds,
  type ParkingRowSpec,
} from '@/lib/parking-row'
import { polygonArea, SceneEditor, type SceneState } from '@/lib/scene-editor'

function makeDraftState(): SceneState {
  return {
    scene_id: '00000000-0000-4000-8000-000000000001',
    scene_version: 1,
    base_scene_version: null,
    status: 'DRAFT',
    site_code: 'SITE_A',
    nav_map: {
      map_code: 'm-test',
      map_version: '1',
      frame_id: 'map',
      resolution_m_per_px: 0.05,
      origin: { x: 0, y: 0, yaw: 0, frame_id: 'map' },
      width_px: 1000,
      height_px: 1000,
      image_sha256: 'a'.repeat(64),
      yaml_sha256: 'b'.repeat(64),
      map_checksum: 'c'.repeat(64),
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

const BOUNDS: MapBounds = { origin_x: 0, origin_y: 0, origin_yaw: 0, width_m: 50, height_m: 50 }

describe('R002 B4 PARK-01..07 deterministic parking row generator', () => {
  it('PARK-01: generates rotated row on both sides (+1 and -1) with CCW winding and exact reference vectors', () => {
    // Reference vector: 37-degree angle (cos=0.8, sin=0.6)
    const specPos: ParkingRowSpec = {
      start: { x: 10, y: 10 },
      end: { x: 18, y: 16 }, // dx=8, dy=6 -> len=10 -> u=(0.8, 0.6), v=(-0.6, 0.8)
      width_m: 2.5,
      depth_m: 5.0,
      pitch_m: 2.5,
      count: 3,
      side: 1,
      prefix: 'A-',
      start_number: 1,
      pad_width: 2,
    }
    const resPos = previewParkingRow(specPos, [], BOUNDS)
    expect(resPos.ok).toBe(true)
    expect(resPos.slots).toHaveLength(3)
    expect(resPos.slots.map((s) => s.code)).toEqual(['A-01', 'A-02', 'A-03'])

    // Exact world-coordinate reference vector for slot 0:
    // center = (10,10) + 1.25*(0.8,0.6) + 2.5*(-0.6,0.8) = (9.5, 12.75)
    expect(resPos.slots[0].center.x).toBeCloseTo(9.5, 6)
    expect(resPos.slots[0].center.y).toBeCloseTo(12.75, 6)
    expect(resPos.slots[0].center.yaw).toBeCloseTo(Math.atan2(0.8, -0.6), 6)
    expect(polygonArea(resPos.slots[0].polygon)).toBeCloseTo(12.5, 6)

    // Co-edge between adjacent slots when pitch == width MUST NOT count as overlap
    expect(convexPolygonsInteriorOverlap(resPos.slots[0].polygon, resPos.slots[1].polygon)).toBe(
      false,
    )

    // Opposite side (-1): still CCW (positive area), flipped depth vector v=(0.6, -0.8)
    const resNeg = previewParkingRow({ ...specPos, side: -1, prefix: 'B-' }, [], BOUNDS)
    expect(resNeg.ok).toBe(true)
    expect(polygonArea(resNeg.slots[0].polygon)).toBeCloseTo(12.5, 6)
    // center = (10,10) + 1.25*(0.8,0.6) + 2.5*(0.6,-0.8) = (12.5, 8.75)
    expect(resNeg.slots[0].center.x).toBeCloseTo(12.5, 6)
    expect(resNeg.slots[0].center.y).toBeCloseTo(8.75, 6)
  })

  it('PARK-02: rejects zero-length direction, non-finite inputs, pitch < width, and invalid counts', () => {
    const base: ParkingRowSpec = {
      start: { x: 5, y: 5 },
      end: { x: 5, y: 5 },
      width_m: 2.5,
      depth_m: 5.0,
      pitch_m: 2.0,
      count: 0,
      side: 1,
      prefix: 'E-',
      start_number: 1,
    }
    const res = previewParkingRow(base, [], BOUNDS)
    expect(res.ok).toBe(false)
    const codes = new Set(res.errors.map((e) => e.code))
    expect(codes.has('ZERO_DIRECTION_VECTOR')).toBe(true)
    expect(codes.has('INVALID_PITCH')).toBe(true)
    expect(codes.has('INVALID_COUNT')).toBe(true)

    const nanRes = previewParkingRow(
      { ...base, end: { x: Number.NaN, y: 10 }, pitch_m: 2.5, count: 2 },
      [],
      BOUNDS,
    )
    expect(nanRes.ok).toBe(false)
    expect(nanRes.errors.some((e) => e.code === 'NON_FINITE_COORDINATE')).toBe(true)
  })

  it('PARK-03: enforces half-open map boundary (right/top edge rejected, never clamped)', () => {
    const res = previewParkingRow(
      {
        start: { x: 46, y: 10 },
        end: { x: 50, y: 10 },
        width_m: 2.0,
        depth_m: 4.0,
        pitch_m: 2.0,
        count: 3, // slot 2 reaches x=52 > 50
        side: 1,
        prefix: 'O-',
        start_number: 1,
      },
      [],
      BOUNDS,
    )
    expect(res.ok).toBe(false)
    expect(res.errors.some((e) => e.code === 'OUT_OF_MAP_BOUNDS')).toBe(true)
  })

  it('PARK-04 & PARK-05: allows co-edge, rejects interior overlap & code collisions without mutating existing', () => {
    const first = previewParkingRow(
      {
        start: { x: 10, y: 10 },
        end: { x: 20, y: 10 },
        width_m: 2.5,
        depth_m: 5.0,
        pitch_m: 2.5,
        count: 2,
        side: 1,
        prefix: 'A-',
        start_number: 1,
      },
      [],
      BOUNDS,
    )
    expect(first.ok).toBe(true)

    // Touching co-edge at x=15 with new codes -> OK
    const coEdge = previewParkingRow(
      {
        start: { x: 15, y: 10 },
        end: { x: 25, y: 10 },
        width_m: 2.5,
        depth_m: 5.0,
        pitch_m: 2.5,
        count: 1,
        side: 1,
        prefix: 'A-',
        start_number: 3,
      },
      first.slots,
      BOUNDS,
    )
    expect(coEdge.ok).toBe(true)

    // Overlapping at x=14 with colliding code A-02 -> rejected
    const bad = previewParkingRow(
      {
        start: { x: 14, y: 10 },
        end: { x: 24, y: 10 },
        width_m: 2.5,
        depth_m: 5.0,
        pitch_m: 2.5,
        count: 1,
        side: 1,
        prefix: 'A-',
        start_number: 2,
      },
      first.slots,
      BOUNDS,
    )
    expect(bad.ok).toBe(false)
    expect(bad.code_conflicts).toContain('A-02')
    expect(bad.errors.some((e) => e.code === 'SLOT_OVERLAP')).toBe(true)
  })

  it('PARK-06 & PARK-07: single-batch atomic undo/redo + idempotent operationId retry', () => {
    const editor = new SceneEditor(makeDraftState())
    const preview = previewParkingRow(
      {
        start: { x: 5, y: 5 },
        end: { x: 15, y: 5 },
        width_m: 2.5,
        depth_m: 5.0,
        pitch_m: 2.5,
        count: 4,
        side: 1,
        prefix: 'P-',
        start_number: 1,
      },
      editor.scene.parking_slots,
      BOUNDS,
    )
    expect(preview.ok).toBe(true)

    const ids1 = editor.applyParkingRowBatch(preview.slots, 'op-row-1')
    expect(ids1).toHaveLength(4)
    expect(editor.scene.parking_slots).toHaveLength(4)

    // Idempotent retry with same operationId adds 0 slots
    const ids2 = editor.applyParkingRowBatch(preview.slots, 'op-row-1')
    expect(ids2).toHaveLength(0)
    expect(editor.scene.parking_slots).toHaveLength(4)

    // ONE undo removes all 4 slots atomically
    editor.undo()
    expect(editor.scene.parking_slots).toHaveLength(0)

    // ONE redo restores all 4 slots atomically
    editor.redo()
    expect(editor.scene.parking_slots).toHaveLength(4)
  })
})
