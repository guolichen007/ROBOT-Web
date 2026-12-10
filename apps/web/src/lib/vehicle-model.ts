/**
 * R002 车模几何（G2-B）：复用 vehicleCorners 的世界坐标刚体变换。
 *
 * 尺寸 3.0×1.5 m 为 `mecanum_car_real_dual_lidar.urdf` base_link box 的源码名义值，
 * 不是现场测量/认证值。旧 `web_nav/config.js` 注释 2.21×1.45 与该 URDF 冲突：
 * 以 URDF 为准；车辆仓库侧注释修正不在本仓库，已登记（见 docs/agent-state）。
 */
import type { XY } from '@/lib/scene-editor'
import { VEHICLE_LENGTH_M, VEHICLE_WIDTH_M, vehicleCorners } from '@/lib/operation-geometry'
import type { Pose } from '@/lib/scene-editor'
import type { SceneGrid } from '@/lib/scene-view'

/** POC-05 PNG sprite intrinsic size (256x384 RGBA, nose facing UP) & initial screen size (28x42 CSS px). */
export const VEHICLE_SPRITE_INTRINSIC_PX = { width: 256, height: 384 } as const
export const VEHICLE_SPRITE_SCREEN_PX = { width: 28, height: 42 } as const

/**
 * POC-05: Compute SVG clockwise rotation degrees for top-down nose-up PNG sprite.
 * `grid.headingDeg(pose, yaw)` returns degrees clockwise from +u (right);
 * since the PNG nose points UP (-v = -90 deg), adding +90 deg aligns nose with world yaw,
 * automatically accounting for non-zero `origin.yaw`.
 */
export function vehicleSpriteRotationDeg(grid: SceneGrid, pose: XY, yaw: number): number {
  const raw = grid.headingDeg(pose, yaw) + 90
  // Normalize into (-180, 180] for clean deterministic angles
  let deg = ((raw + 180) % 360 + 360) % 360 - 180
  if (deg <= -180) deg += 360
  return deg
}

/** 车头箭头伸出车身前缘的距离（世界米）。 */
export const HEAD_ARROW_REACH_M = 0.6

export interface VehicleModelGeometry {
  /** 世界坐标四角：[前左, 前右, 后右, 后左] */
  corners: XY[]
  center: XY
  /** 车头中点 / 车尾中点（世界坐标） */
  front: XY
  rear: XY
  /** 车头箭头端点（世界坐标） */
  heading: XY
  lengthM: number
  widthM: number
}

/** 投影到画布 UV 后的车模几何（VehicleModelSprite 消费）。 */
export interface ProjectedModel {
  corners: { u: number; v: number }[]
  center: { u: number; v: number }
  front: { u: number; v: number }
  rear: { u: number; v: number }
  heading: { u: number; v: number }
}

export function vehicleModelGeometry(pose: Pose): VehicleModelGeometry {
  const corners = vehicleCorners(pose)
  const [fl, fr, rr, rl] = corners
  return {
    corners,
    center: { x: pose.x, y: pose.y },
    front: { x: (fl.x + fr.x) / 2, y: (fl.y + fr.y) / 2 },
    rear: { x: (rr.x + rl.x) / 2, y: (rr.y + rl.y) / 2 },
    heading: {
      x: pose.x + Math.cos(pose.yaw) * (VEHICLE_LENGTH_M / 2 + HEAD_ARROW_REACH_M),
      y: pose.y + Math.sin(pose.yaw) * (VEHICLE_LENGTH_M / 2 + HEAD_ARROW_REACH_M),
    },
    lengthM: VEHICLE_LENGTH_M,
    widthM: VEHICLE_WIDTH_M,
  }
}
