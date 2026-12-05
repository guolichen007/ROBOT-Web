import { describe, expect, it } from 'vitest'
import { SceneGrid, centerOn, fitViewBox, matchAspect, panBy, scaleBar, zoomAt } from '@/lib/scene-view'
// Copied verbatim from the OWNER resource generated/coordinate_vectors.json (16 vectors, corp).
import vectors from './fixtures/corp_coordinate_vectors.json'

const corp = new SceneGrid({
  width_px: vectors.width,
  height_px: vectors.height,
  resolution_m_per_px: vectors.resolution,
  origin: { x: vectors.origin[0], y: vectors.origin[1], yaw: vectors.origin[2] },
})
const EPS = 1e-6

describe('WEB-R2 corp coordinate vectors (continuous pixel edges)', () => {
  it('has the 16 resource vectors', () => expect(vectors.vectors).toHaveLength(16))
  for (const vec of vectors.vectors) {
    it(`${vec.name}: uv ↔ world both ways`, () => {
      const [u, v] = vec.image_edge_uv
      const [x, y] = vec.world_xy
      const w = corp.uvToWorld({ u, v })
      expect(Math.abs(w.x - x)).toBeLessThan(EPS)
      expect(Math.abs(w.y - y)).toBeLessThan(EPS)
      const back = corp.worldToUv({ x, y })
      expect(Math.abs(back.u - u)).toBeLessThan(1e-4)
      expect(Math.abs(back.v - v)).toBeLessThan(1e-4)
    })
  }
  it('cell centres are +0.5 inside the cell, row 0 is the TOP row', () => {
    const first = corp.cellCenterToWorld(0, 0)
    expect(first.x).toBeCloseTo(-6.2769, 9)
    expect(first.y).toBeCloseTo(85.47036, 9)
  })
  it('default camera = 9 points bounding box + 6 m = [31,605,1617,1237]; full = [0,0,2122,1909]', () => {
    const pts = vectors.vectors
      .filter((v) => 'yaw_rad' in v)
      .map((v) => ({ x: v.world_xy[0], y: v.world_xy[1] }))
    expect(pts).toHaveLength(9)
    expect(corp.boundsView(pts)).toEqual({ x: 31, y: 605, w: 1617, h: 1237 })
    expect(corp.full()).toEqual({ x: 0, y: 0, w: 2122, h: 1909 })
  })
  it('point headings: yaw (rad, CCW) → clockwise-positive SVG degrees on a Y-down canvas', () => {
    const p = { x: 10, y: 10 }
    expect(corp.headingDeg(p, 0)).toBeCloseTo(0, 9) // east = +u
    expect(corp.headingDeg(p, Math.PI / 2)).toBeCloseTo(-90, 9) // north = up the screen
    expect(corp.headingDeg(p, -Math.PI / 2)).toBeCloseTo(90, 9)
    const p3 = vectors.vectors.find((v) => v.name === 'P3')!
    expect(corp.headingDeg({ x: p3.world_xy[0], y: p3.world_xy[1] }, p3.yaw_rad!)).toBeCloseTo(
      (-p3.yaw_rad! * 180) / Math.PI,
      9,
    )
  })
})

describe('non-zero map rotation (origin.yaw) regression', () => {
  const yaw = 0.6
  const g = new SceneGrid({
    width_px: 200,
    height_px: 100,
    resolution_m_per_px: 0.1,
    origin: { x: 3, y: -2, yaw },
  })
  it('lower-left corner is the origin, lower-right lies along the rotated x axis', () => {
    const ll = g.uvToWorld({ u: 0, v: 100 })
    expect(ll.x).toBeCloseTo(3, 12)
    expect(ll.y).toBeCloseTo(-2, 12)
    const lr = g.uvToWorld({ u: 200, v: 100 })
    expect(lr.x).toBeCloseTo(3 + 20 * Math.cos(yaw), 12)
    expect(lr.y).toBeCloseTo(-2 + 20 * Math.sin(yaw), 12)
    const ul = g.uvToWorld({ u: 0, v: 0 })
    expect(ul.x).toBeCloseTo(3 - 10 * Math.sin(yaw), 12)
    expect(ul.y).toBeCloseTo(-2 + 10 * Math.cos(yaw), 12)
  })
  it('round trip and heading of a world-east vector on a rotated grid', () => {
    for (const p of [
      { x: 0, y: 0 },
      { x: 7.3, y: 4.1 },
      { x: -1, y: 9 },
    ]) {
      const back = g.uvToWorld(g.worldToUv(p))
      expect(back.x).toBeCloseTo(p.x, 10)
      expect(back.y).toBeCloseTo(p.y, 10)
    }
    // world east is rotated by -yaw relative to the image u axis → screen angle +yaw (clockwise)
    expect(g.headingDeg({ x: 5, y: 5 }, 0)).toBeCloseTo((yaw * 180) / Math.PI, 9)
    expect(g.headingDeg({ x: 5, y: 5 }, yaw)).toBeCloseTo(0, 9)
  })
  it('a yaw-0 formula would be wrong here (negative control)', () => {
    const naive = { x: 3 + 200 * 0.1, y: -2 }
    const real = g.uvToWorld({ u: 200, v: 100 })
    expect(Math.hypot(real.x - naive.x, real.y - naive.y)).toBeGreaterThan(5)
  })
})

describe('camera: letterbox, zoom about pointer, pan, aspect, scale bar', () => {
  const vb = { x: 31, y: 605, w: 1617, h: 1237 }
  it('letterbox: a wide viewport centres the content horizontally', () => {
    const f = fitViewBox(vb, { width: 1200, height: 600 })
    expect(f.scale).toBeCloseTo(600 / 1237, 12)
    expect(f.offsetY).toBeCloseTo(0, 12)
    expect(f.offsetX).toBeCloseTo((1200 - 1617 * f.scale) / 2, 9)
    expect(f.offsetX).toBeGreaterThan(0)
  })
  it('zoom keeps the point under the cursor fixed; clamps', () => {
    const at = { u: 703.118, v: 1713.85686 }
    const z = zoomAt(vb, 2, at)
    expect(z.w).toBeCloseTo(vb.w / 2, 9)
    expect((at.u - z.x) / z.w).toBeCloseTo((at.u - vb.x) / vb.w, 12)
    expect((at.v - z.y) / z.h).toBeCloseTo((at.v - vb.y) / vb.h, 12)
    expect(zoomAt(vb, 1e6, at).w).toBe(40)
  })
  it('pan moves opposite to the drag in user units', () => {
    expect(panBy(vb, 50, -20, 0.5)).toEqual({ ...vb, x: vb.x - 100, y: vb.y + 40 })
  })
  it('center and aspect match', () => {
    const c = centerOn(vb, { u: 100, v: 200 })
    expect(c.x + c.w / 2).toBeCloseTo(100, 9)
    const m = matchAspect(vb, { width: 1000, height: 1000 })
    expect(m.w / m.h).toBeCloseTo(1, 12)
    expect(m.x + m.w / 2).toBeCloseTo(vb.x + vb.w / 2, 9)
  })
  it('scale bar is computed from the current zoom', () => {
    const a = scaleBar(0.05, 0.5) // 0.1 m per screen px → ~11 m → 10 m
    expect(a.metres).toBe(10)
    expect(a.px).toBeCloseTo(100, 9)
    const b = scaleBar(0.05, 4) // zoomed in 8x
    expect(b.metres).toBe(1)
    expect(b.label).toBe('1 m')
    expect(scaleBar(0.05, 40).label).toBe('10 cm')
  })
})

describe('A2 点位边界与像素中心合同（任务书 §4.4）', () => {
  const g = new SceneGrid({
    width_px: 200,
    height_px: 160,
    resolution_m_per_px: 0.05,
    origin: { x: -6.3019, y: -9.95464, yaw: 0 },
  })
  it('像素中心公式：cell (col,row) 中心 = (i+0.5, j+0.5)，j = H-1-v（与任务书公式逐项对拍）', () => {
    const cases: Array<[number, number]> = [
      [0, 0],
      [199, 0],
      [0, 159],
      [199, 159],
      [77, 33],
    ]
    for (const [col, row] of cases) {
      const i = col
      const j = g.h - 1 - row
      const lx = (i + 0.5) * g.r
      const ly = (j + 0.5) * g.r
      const expected = { x: g.ox + lx, y: g.oy + ly }
      const actual = g.cellCenterToWorld(col, row)
      expect(actual.x).toBeCloseTo(expected.x, 10)
      expect(actual.y).toBeCloseTo(expected.y, 10)
    }
  })
  it('yaw≠0 时像素中心公式带旋转（任务书公式与 SceneGrid 一致）', () => {
    const yaw = 0.6
    const rg = new SceneGrid({
      width_px: 200,
      height_px: 160,
      resolution_m_per_px: 0.05,
      origin: { x: 3, y: -2, yaw },
    })
    const col = 42
    const row = 7
    const i = col
    const j = rg.h - 1 - row
    const lx = (i + 0.5) * rg.r
    const ly = (j + 0.5) * rg.r
    const expected = {
      x: rg.ox + Math.cos(yaw) * lx - Math.sin(yaw) * ly,
      y: rg.oy + Math.sin(yaw) * lx + Math.cos(yaw) * ly,
    }
    const actual = rg.cellCenterToWorld(col, row)
    expect(actual.x).toBeCloseTo(expected.x, 10)
    expect(actual.y).toBeCloseTo(expected.y, 10)
  })
  it('world→pixel 量化 round-trip：误差不超过 1 个 cell（yaw≠0）', () => {
    const yaw = 0.6
    const rg = new SceneGrid({
      width_px: 200,
      height_px: 160,
      resolution_m_per_px: 0.05,
      origin: { x: 3, y: -2, yaw },
    })
    // 用 uv 构造保证在地图内的点（含 yaw 旋转），量化后再反投影
    const uvSamples = [
      { u: 37.3, v: 42.7 },
      { u: 0.4, v: 159.6 },
      { u: 199.6, v: 0.4 },
      { u: 120.5, v: 80.5 },
    ]
    for (const uv of uvSamples) {
      const p = rg.uvToWorld(uv)
      const backUv = rg.worldToUv(p)
      // 连续 round-trip 精确（同一变换可逆）
      expect(backUv.u).toBeCloseTo(uv.u, 9)
      expect(backUv.v).toBeCloseTo(uv.v, 9)
      // 量化到 cell（连续边空间：cell 列=floor(u)，cell 行=floor(v)）后误差不超过 1 个 cell
      const col = Math.floor(backUv.u)
      const row = Math.floor(backUv.v)
      const back = rg.cellCenterToWorld(col, row)
      const err = Math.hypot(back.x - p.x, back.y - p.y)
      // cell 中心到任意点距离 ≤ 对角线/2 = r·√2/2 < r
      expect(err).toBeLessThanOrEqual(rg.r)
    }
  })
  it('右/上边界属于越界；左/下边界合法（inBounds）', () => {
    // 左边界 u=0 → i=0 合法
    expect(g.inBounds(g.uvToWorld({ u: 0, v: g.h / 2 }))).toBe(true)
    // 下边界 v=h → j=0 合法
    expect(g.inBounds(g.uvToWorld({ u: g.w / 2, v: g.h }))).toBe(true)
    // 右边界 u=w → i=W 越界
    expect(g.inBounds(g.uvToWorld({ u: g.w, v: g.h / 2 }))).toBe(false)
    // 上边界 v=0 → j=H 越界
    expect(g.inBounds(g.uvToWorld({ u: g.w / 2, v: 0 }))).toBe(false)
    // 远处点越界；非 finite 输入越界
    expect(g.inBounds({ x: 999, y: 999 })).toBe(false)
    expect(g.inBounds({ x: Number.NaN, y: 1 })).toBe(false)
    expect(g.inBounds({ x: 1, y: Number.POSITIVE_INFINITY })).toBe(false)
  })
})
