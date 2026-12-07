/**
 * G2-D 视频浮窗几何（纯函数）：拖动、缩放、吸附、最小化/最大化，全部有界。
 */
export interface FloatingBounds {
  x: number
  y: number
  w: number
  h: number
}

export interface ContainerBounds {
  w: number
  h: number
}

export const FLOATING_MIN_W = 320
export const FLOATING_MIN_H = 240
export const TITLE_BAR_H = 36
export const SNAP_THRESHOLD_PX = 24
export const EDGE_MARGIN_PX = 8

export function clampBounds(bounds: FloatingBounds, container: ContainerBounds): FloatingBounds {
  const w = Math.max(FLOATING_MIN_W, Math.min(bounds.w, Math.max(FLOATING_MIN_W, container.w - 16)))
  const h = Math.max(FLOATING_MIN_H, Math.min(bounds.h, Math.max(FLOATING_MIN_H, container.h - 16)))
  const x = Math.min(
    Math.max(EDGE_MARGIN_PX, bounds.x),
    Math.max(EDGE_MARGIN_PX, container.w - w - EDGE_MARGIN_PX),
  )
  const y = Math.min(
    Math.max(EDGE_MARGIN_PX, bounds.y),
    Math.max(EDGE_MARGIN_PX, container.h - h - EDGE_MARGIN_PX),
  )
  return { x, y, w, h }
}

export function snapBounds(bounds: FloatingBounds, container: ContainerBounds): FloatingBounds {
  const snapped = { ...bounds }
  if (bounds.x - EDGE_MARGIN_PX <= SNAP_THRESHOLD_PX) snapped.x = EDGE_MARGIN_PX
  if (container.w - (bounds.x + bounds.w) - EDGE_MARGIN_PX <= SNAP_THRESHOLD_PX) {
    snapped.x = container.w - bounds.w - EDGE_MARGIN_PX
  }
  if (bounds.y - EDGE_MARGIN_PX <= SNAP_THRESHOLD_PX) snapped.y = EDGE_MARGIN_PX
  if (container.h - (bounds.y + bounds.h) - EDGE_MARGIN_PX <= SNAP_THRESHOLD_PX) {
    snapped.y = container.h - bounds.h - EDGE_MARGIN_PX
  }
  return snapped
}

export function dragBounds(
  bounds: FloatingBounds,
  dx: number,
  dy: number,
  container: ContainerBounds,
): FloatingBounds {
  return snapBounds(clampBounds({ ...bounds, x: bounds.x + dx, y: bounds.y + dy }, container), container)
}

export function resizeBounds(
  bounds: FloatingBounds,
  dx: number,
  dy: number,
  container: ContainerBounds,
): FloatingBounds {
  return snapBounds(clampBounds({ ...bounds, w: bounds.w + dx, h: bounds.h + dy }, container), container)
}

export function maximizeBounds(container: ContainerBounds): FloatingBounds {
  return {
    x: EDGE_MARGIN_PX,
    y: EDGE_MARGIN_PX,
    w: container.w - EDGE_MARGIN_PX * 2,
    h: container.h - EDGE_MARGIN_PX * 2,
  }
}
