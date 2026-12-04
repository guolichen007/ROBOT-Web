import { describe, expect, it } from 'vitest'
import {
  clampBounds,
  dragBounds,
  EDGE_MARGIN_PX,
  FLOATING_MIN_H,
  FLOATING_MIN_W,
  maximizeBounds,
  resizeBounds,
  SNAP_THRESHOLD_PX,
  snapBounds,
  TITLE_BAR_H,
} from '@/lib/floating-window'

const CONTAINER = { w: 1920, h: 1080 }
const BOUNDS = { x: 100, y: 80, w: 720, h: 420 }

describe('floating-window（G2-D 浮窗几何，全部有界）', () => {
  it('拖动：正常位移跟随；越界被夹回容器', () => {
    const moved = dragBounds(BOUNDS, 50, 30, CONTAINER)
    expect(moved.x).toBe(150)
    expect(moved.y).toBe(110)
    const pushed = dragBounds(BOUNDS, 99999, 0, CONTAINER)
    expect(pushed.x + pushed.w).toBeLessThanOrEqual(CONTAINER.w - EDGE_MARGIN_PX)
  })

  it('吸附：接近边缘（≤24px）吸附到边缘；远离不吸附', () => {
    const nearLeft = { ...BOUNDS, x: EDGE_MARGIN_PX + SNAP_THRESHOLD_PX - 2 }
    expect(snapBounds(nearLeft, CONTAINER).x).toBe(EDGE_MARGIN_PX)
    const far = { ...BOUNDS, x: EDGE_MARGIN_PX + SNAP_THRESHOLD_PX + 40 }
    expect(snapBounds(far, CONTAINER).x).toBe(far.x)
    const nearRight = { ...BOUNDS, x: CONTAINER.w - BOUNDS.w - EDGE_MARGIN_PX - SNAP_THRESHOLD_PX + 2 }
    expect(snapBounds(nearRight, CONTAINER).x).toBe(CONTAINER.w - BOUNDS.w - EDGE_MARGIN_PX)
  })

  it('缩放：最小尺寸夹持；超出容器夹回', () => {
    const tiny = resizeBounds(BOUNDS, -9000, -9000, CONTAINER)
    expect(tiny.w).toBe(FLOATING_MIN_W)
    expect(tiny.h).toBe(FLOATING_MIN_H)
    const huge = resizeBounds(BOUNDS, 9000, 9000, CONTAINER)
    expect(huge.w).toBeLessThanOrEqual(CONTAINER.w - 16)
    expect(huge.h).toBeLessThanOrEqual(CONTAINER.h - 16)
  })

  it('最大化：铺满容器（留边距）；最小化高度=标题栏', () => {
    const max = maximizeBounds(CONTAINER)
    expect(max.x).toBe(EDGE_MARGIN_PX)
    expect(max.w).toBe(CONTAINER.w - EDGE_MARGIN_PX * 2)
    expect(TITLE_BAR_H).toBe(36)
  })

  it('clamp 不产生 NaN/负数', () => {
    const bad = clampBounds({ x: -50, y: -30, w: 0, h: 0 }, CONTAINER)
    expect(bad.w).toBeGreaterThanOrEqual(FLOATING_MIN_W)
    expect(bad.x).toBeGreaterThanOrEqual(EDGE_MARGIN_PX)
    expect(Number.isFinite(bad.x) && Number.isFinite(bad.y)).toBe(true)
  })
})
