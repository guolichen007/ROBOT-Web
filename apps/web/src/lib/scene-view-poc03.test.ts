import { describe, expect, it } from 'vitest'
import { SceneGrid, collectSceneBusinessGeometry, matchAspect } from '@/lib/scene-view'

const REAL_GRID = new SceneGrid({
  width_px: 3228,
  height_px: 2912,
  resolution_m_per_px: 0.05,
  origin: { x: -46.440819, y: -43.806923, yaw: 0.0 },
})

describe('MAP-HOME-DIGITAL-TWIN PHASE 2 (POC-03): parking slots & defaultView bounds', () => {
  it('merges slot polygon vertices, points, and routes into boundsView while falling back to full map when empty', () => {
    // Empty business geometry -> full map
    const emptyGeom = collectSceneBusinessGeometry({ parking_slots: [], points: [], routes: [] })
    expect(emptyGeom).toHaveLength(0)
    expect(REAL_GRID.boundsView(emptyGeom)).toEqual({ x: 0, y: 0, w: 3228, h: 2912 })

    // Slots-only scene (no points) -> computes tight bounds around slot polygons + 6m margin
    const slotOnly = collectSceneBusinessGeometry({
      parking_slots: [
        {
          polygon: [
            { x: 10, y: 10 },
            { x: 12.5, y: 10 },
            { x: 12.5, y: 15 },
            { x: 10, y: 15 },
          ],
          center_x: 11.25,
          center_y: 12.5,
        },
        {
          polygon: [
            { x: 20, y: 10 },
            { x: 22.5, y: 10 },
            { x: 22.5, y: 15 },
            { x: 20, y: 15 },
          ],
          center_x: 21.25,
          center_y: 12.5,
        },
      ],
      points: [],
      routes: [],
    })
    expect(slotOnly).toHaveLength(8)
    const vb = REAL_GRID.boundsView(slotOnly, 6)
    expect(vb.w).toBeGreaterThan(0)
    expect(vb.w).toBeLessThan(REAL_GRID.w)
    expect(vb.h).toBeGreaterThan(0)
    expect(vb.h).toBeLessThan(REAL_GRID.h)

    // Viewport aspect adjustment preserves center without clipping
    const fitted = matchAspect(vb, { width: 1280, height: 720 })
    expect(fitted.w / fitted.h).toBeCloseTo(1280 / 720, 4)
    expect(fitted.w).toBeGreaterThanOrEqual(vb.w)
    expect(fitted.h).toBeGreaterThanOrEqual(vb.h)
  })

  it('worldToUv maps real slot polygons inside [0, 3228] x [0, 2912] accurately', () => {
    const poly = [
      { x: -46.440819, y: -43.806923 },
      { x: 0, y: 0 },
      { x: 50, y: 50 },
    ]
    const uvs = poly.map((p) => REAL_GRID.worldToUv(p))
    expect(uvs[0].u).toBeCloseTo(0, 6)
    expect(uvs[0].v).toBeCloseTo(2912, 6)
    expect(uvs[1].u).toBeCloseTo(46.440819 / 0.05, 4)
    expect(uvs[1].v).toBeCloseTo(2912 - 43.806923 / 0.05, 4)
    for (const uv of uvs) {
      expect(uv.u).toBeGreaterThanOrEqual(0)
      expect(uv.u).toBeLessThanOrEqual(3228)
      expect(uv.v).toBeGreaterThanOrEqual(0)
      expect(uv.v).toBeLessThanOrEqual(2912)
    }
  })
})
