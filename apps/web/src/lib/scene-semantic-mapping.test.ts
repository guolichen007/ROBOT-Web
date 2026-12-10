import { describe, expect, it } from 'vitest'
import {
  applySemanticMappingAtomically,
  previewSemanticMapping,
  type SemanticSceneSnapshot,
} from '@/lib/scene-semantic-mapping'

function makeSampleScene(): SemanticSceneSnapshot {
  return {
    scene_id: 'scene-test-poc04',
    parking_slots: [
      {
        slot_id: 'slot-a',
        code: 'P01',
        center_x: 10,
        center_y: 0,
        center_yaw: 0,
        enabled: true,
        polygon: [
          { x: 9, y: -1 },
          { x: 11, y: -1 },
          { x: 11, y: 1 },
          { x: 9, y: 1 },
        ],
      },
      {
        slot_id: 'slot-b',
        code: 'P30',
        center_x: 0,
        center_y: 0,
        center_yaw: 0,
        enabled: true,
        polygon: [
          { x: -1, y: -1 },
          { x: 1, y: -1 },
          { x: 1, y: 1 },
          { x: -1, y: 1 },
        ],
      },
      {
        slot_id: 'slot-c',
        code: 'P02',
        center_x: 5,
        center_y: 0,
        center_yaw: 0,
        enabled: false,
        polygon: [
          { x: 4, y: -1 },
          { x: 6, y: -1 },
          { x: 6, y: 1 },
          { x: 4, y: 1 },
        ],
      },
    ],
    points: [
      { point_id: 'pt-w04', code: 'W04', kind: 'WAYPOINT', x: 0, y: -3, yaw: 0, slot_id: null },
      { point_id: 'pt-w01', code: 'W01', kind: 'WAYPOINT', x: 12, y: -3, yaw: 0, slot_id: null },
      {
        point_id: 'pt-op1',
        code: 'OP-P30',
        kind: 'FIRE_OPERATION',
        x: 0,
        y: -2,
        yaw: 1.57,
        slot_id: 'slot-b',
        parking_slot_code: 'P30',
      },
    ],
    routes: [
      { route_id: 'rt-1', code: 'R1', points: [{ point_id: 'pt-w04' }, { point_id: 'pt-w01' }] },
    ],
  }
}

describe('MAP-HOME-DIGITAL-TWIN PHASE 3 (POC-04): semantic mapping preview & atomic apply', () => {
  it('anchors P30 -> P01 along W04 -> W01, evaluates W04 HOME in-place, and applies atomically without breaking references', () => {
    const scene = makeSampleScene()
    const preview = previewSemanticMapping(scene)
    expect(preview.errors).toEqual([])
    expect(preview.homeEvaluation.found).toBe(true)
    expect(preview.homeEvaluation.pointId).toBe('pt-w04')
    expect(preview.homeEvaluation.compatibleToPromoteInPlace).toBe(true)
    expect(preview.homeEvaluation.referencingRouteIds).toEqual(['rt-1'])

    // P30 (x=0) -> P01, P02 (x=5) -> P02, P01 (x=10) -> P03
    expect(preview.slotMappings.map((m) => [m.old_code, m.new_code, m.slot_id])).toEqual([
      ['P30', 'P01', 'slot-b'],
      ['P02', 'P02', 'slot-c'],
      ['P01', 'P03', 'slot-a'],
    ])
    expect(preview.csvText).toContain('P30,P01,slot-b')

    // Atomic apply handles P30<->P01 swap without intermediate collision
    const applied = applySemanticMappingAtomically(scene, preview.slotMappings, {
      promoteHomePointId: preview.homeEvaluation.pointId,
    })
    expect(applied.parking_slots.find((s) => s.slot_id === 'slot-b')?.code).toBe('P01')
    expect(applied.parking_slots.find((s) => s.slot_id === 'slot-a')?.code).toBe('P03')
    // Geometry & enabled preserved
    expect(applied.parking_slots.find((s) => s.slot_id === 'slot-c')?.enabled).toBe(false)
    expect(applied.parking_slots.find((s) => s.slot_id === 'slot-b')?.polygon).toEqual(
      scene.parking_slots[1].polygon,
    )
    // Synced parking_slot_code on referencing point
    expect(applied.points.find((p) => p.point_id === 'pt-op1')?.parking_slot_code).toBe('P01')
    // W04 promoted in-place with same point_id & route intact
    expect(applied.points.find((p) => p.point_id === 'pt-w04')?.kind).toBe('RETURN_HOME')
    expect(applied.routes[0].points).toEqual([{ point_id: 'pt-w04' }, { point_id: 'pt-w01' }])
  })

  it('rejects duplicate final codes and unknown slot_ids', () => {
    const scene = makeSampleScene()
    expect(() =>
      applySemanticMappingAtomically(scene, [
        { slot_id: 'slot-b', new_code: 'P01' }, // collides with unmapped slot-a (P01)
      ]),
    ).toThrow(/SEMANTIC_MAPPING_DUPLICATE_CODE:P01/)

    expect(() =>
      applySemanticMappingAtomically(scene, [{ slot_id: 'slot-missing', new_code: 'P99' }]),
    ).toThrow(/SEMANTIC_MAPPING_SLOT_NOT_FOUND:slot-missing/)
  })
})
