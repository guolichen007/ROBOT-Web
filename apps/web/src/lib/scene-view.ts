/**
 * WEB-R2 scene map view math (pure, unit-tested).
 *
 * One SVG user space for everything: the navigation image's continuous pixel-edge space (u right,
 * v down, origin = top-left image corner, 1 unit = 1 image pixel). The base image is drawn once at
 * its native size (0,0,width,height); business overlays are converted world → (u,v); pan / zoom /
 * "full map" only change the SVG viewBox, so image and overlay can never drift apart.
 *
 * ROS map_server: `origin` is the pose of the LOWER-LEFT image corner in frame map, rotated by
 * origin.yaw. Continuous edges: u = col, v = row; cell (col,row) centre = (col+0.5, row+0.5).
 *   world = origin + R(yaw) · (u·r, (H − v)·r)
 * Pointer input is converted by the SVG's inverse screen CTM (never by DOM clientWidth offsets).
 */

export interface XY {
  x: number
  y: number
}
export interface UV {
  u: number
  v: number
}
export interface ViewBox {
  x: number
  y: number
  w: number
  h: number
}
export interface SceneGridSpec {
  width_px: number
  height_px: number
  resolution_m_per_px: number
  origin: { x: number; y: number; yaw: number | null }
}

export class SceneGrid {
  readonly w: number
  readonly h: number
  readonly r: number
  readonly ox: number
  readonly oy: number
  readonly yaw: number
  private readonly c: number
  private readonly s: number

  constructor(spec: SceneGridSpec) {
    const { width_px, height_px, resolution_m_per_px: r, origin } = spec
    if (!(width_px >= 1 && height_px >= 1 && r > 0) || ![origin.x, origin.y].every(Number.isFinite))
      throw new Error('SCENE_GRID_INVALID')
    this.w = width_px
    this.h = height_px
    this.r = r
    this.ox = origin.x
    this.oy = origin.y
    this.yaw = origin.yaw ?? 0
    this.c = Math.cos(this.yaw)
    this.s = Math.sin(this.yaw)
  }

  /** continuous image-edge coordinates → world metres (frame map) */
  uvToWorld(p: UV): XY {
    const a = p.u * this.r
    const b = (this.h - p.v) * this.r
    return { x: this.ox + a * this.c - b * this.s, y: this.oy + a * this.s + b * this.c }
  }

  worldToUv(p: XY): UV {
    const dx = p.x - this.ox
    const dy = p.y - this.oy
    const a = dx * this.c + dy * this.s
    const b = -dx * this.s + dy * this.c
    return { u: a / this.r, v: this.h - b / this.r }
  }

  cellCenterToWorld(col: number, row: number): XY {
    return this.uvToWorld({ u: col + 0.5, v: row + 0.5 })
  }

  contains(p: XY): boolean {
    const { u, v } = this.worldToUv(p)
    return u >= 0 && v >= 0 && u <= this.w && v <= this.h
  }

  /**
   * A2 点位边界合同（任务书 §4.4）：地图右/上边界属于越界——
   * u=w（cell 列 i=W）与 v=0（cell 行 j=H）均非法；左/下边界（u=0 / v=h，i=0 / j=0）合法。
   * 所有输入必须 finite；绝不默默 clamp 到地图边缘。
   */
  inBounds(p: XY): boolean {
    const { u, v } = this.worldToUv(p)
    return Number.isFinite(u) && Number.isFinite(v) && u >= 0 && u < this.w && v > 0 && v <= this.h
  }

  /**
   * World heading θ (rad, CCW from +x) → SVG rotate() degrees in image space (clockwise
   * positive, v down). Computed from the transformed direction end point, so a rotated map
   * (origin.yaw ≠ 0) is handled without guessing signs.
   */
  headingDeg(p: XY, theta: number): number {
    const a = this.worldToUv(p)
    const b = this.worldToUv({ x: p.x + Math.cos(theta), y: p.y + Math.sin(theta) })
    return (Math.atan2(b.v - a.v, b.u - a.u) * 180) / Math.PI
  }

  full(): ViewBox {
    return { x: 0, y: 0, w: this.w, h: this.h }
  }

  /** Default camera: bounding box of the business points + margin (metres), integer pixels. */
  boundsView(points: XY[], marginM = 6): ViewBox {
    if (!points.length) return this.full()
    const uv = points.map((p) => this.worldToUv(p))
    const m = marginM / this.r
    const x0 = Math.floor(Math.min(...uv.map((p) => p.u)) - m)
    const y0 = Math.floor(Math.min(...uv.map((p) => p.v)) - m)
    const x1 = Math.ceil(Math.max(...uv.map((p) => p.u)) + m)
    const y1 = Math.ceil(Math.max(...uv.map((p) => p.v)) + m)
    return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 }
  }
}

export interface SceneGeometryForBounds {
  parking_slots?: Array<{
    polygon?: XY[]
    center_x?: number
    center_y?: number
  }>
  points?: Array<{ point_id?: string; x: number; y: number }>
  routes?: Array<{ points?: Array<string | { point_id: string }> }>
}

/**
 * POC-03: Collect all static business geometry vertices (parking slot polygons, valid points,
 * and route-referenced points) for default fitBounds. Live vehicle pose is NEVER included.
 */
export function collectSceneBusinessGeometry(scene: SceneGeometryForBounds): XY[] {
  const out: XY[] = []
  const byId = new Map<string, XY>()

  for (const pt of scene.points ?? []) {
    if (Number.isFinite(pt.x) && Number.isFinite(pt.y)) {
      const xy = { x: pt.x, y: pt.y }
      out.push(xy)
      if (pt.point_id) byId.set(pt.point_id, xy)
    }
  }

  for (const slot of scene.parking_slots ?? []) {
    const poly = slot.polygon ?? []
    let pushed = false
    for (const v of poly) {
      if (Number.isFinite(v.x) && Number.isFinite(v.y)) {
        out.push({ x: v.x, y: v.y })
        pushed = true
      }
    }
    if (!pushed && Number.isFinite(slot.center_x) && Number.isFinite(slot.center_y)) {
      out.push({ x: slot.center_x!, y: slot.center_y! })
    }
  }

  for (const route of scene.routes ?? []) {
    for (const ref of route.points ?? []) {
      const pid = typeof ref === 'string' ? ref : ref.point_id
      const pt = byId.get(pid)
      if (pt) out.push(pt)
    }
  }

  return out
}

/** preserveAspectRatio="xMidYMid meet": screen px per user unit and the letterbox offsets. */
export function fitViewBox(vb: ViewBox, viewport: { width: number; height: number }) {
  const scale = Math.min(viewport.width / vb.w, viewport.height / vb.h)
  return {
    scale,
    offsetX: (viewport.width - vb.w * scale) / 2,
    offsetY: (viewport.height - vb.h * scale) / 2,
  }
}

/** Zoom the viewBox by `factor` (>1 = zoom in) keeping user point `at` fixed on screen. */
export function zoomAt(vb: ViewBox, factor: number, at: UV, limits = { minW: 40, maxW: 20000 }): ViewBox {
  const w = Math.min(limits.maxW, Math.max(limits.minW, vb.w / factor))
  const k = w / vb.w
  const h = vb.h * k
  return { x: at.u - (at.u - vb.x) * k, y: at.v - (at.v - vb.y) * k, w, h }
}

/** Pan by a screen-pixel delta (dx,dy) given the current screen scale (px per user unit). */
export function panBy(vb: ViewBox, dx: number, dy: number, scale: number): ViewBox {
  return { ...vb, x: vb.x - dx / scale, y: vb.y - dy / scale }
}

export function centerOn(vb: ViewBox, at: UV): ViewBox {
  return { ...vb, x: at.u - vb.w / 2, y: at.v - vb.h / 2 }
}

/** Keep the camera's aspect ratio equal to the viewport's (no distortion, letterbox removed). */
export function matchAspect(vb: ViewBox, viewport: { width: number; height: number }): ViewBox {
  if (!(viewport.width > 0 && viewport.height > 0)) return vb
  const target = viewport.width / viewport.height
  const cx = vb.x + vb.w / 2
  const cy = vb.y + vb.h / 2
  let { w, h } = vb
  if (w / h < target) w = h * target
  else h = w / target
  return { x: cx - w / 2, y: cy - h / 2, w, h }
}

const NICE = [1, 2, 5]
/** Scale bar: a "nice" length in metres that is about `targetPx` wide on screen. */
export function scaleBar(resolution: number, screenPxPerUnit: number, targetPx = 110) {
  const metresPerPx = resolution / screenPxPerUnit
  const raw = metresPerPx * targetPx
  const exp = Math.floor(Math.log10(raw))
  let metres = NICE[0] * 10 ** exp
  for (const n of NICE) if (n * 10 ** exp <= raw) metres = n * 10 ** exp
  return { metres, px: metres / metresPerPx, label: metres >= 1 ? `${metres} m` : `${metres * 100} cm` }
}
