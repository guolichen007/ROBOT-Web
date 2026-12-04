import { describe, expect, it } from 'vitest'
import { HEAD_ARROW_REACH_M, vehicleModelGeometry } from '@/lib/vehicle-model'
import { VEHICLE_LENGTH_M, VEHICLE_WIDTH_M } from '@/lib/operation-geometry'

const pose = (yaw: number) => ({ x: 10, y: 20, yaw, frame_id: 'map' as const })

function approx(a: number, b: number, eps = 1e-9): boolean {
  return Math.abs(a - b) < eps
}

describe('vehicleModelGeometry（G2-B R002 车模，3.0×1.5 m 源码名义值）', () => {
  it('尺寸为 URDF 源码名义值 3.0×1.5（非现场测量）', () => {
    const model = vehicleModelGeometry(pose(0))
    expect(model.lengthM).toBe(VEHICLE_LENGTH_M)
    expect(model.widthM).toBe(VEHICLE_WIDTH_M)
  })

  it('yaw=0：车头朝 +x，四角顺序 [前左,前右,后右,后左]，中心=pose 位置', () => {
    const model = vehicleModelGeometry(pose(0))
    const [fl, fr, rr, rl] = model.corners
    // 局部 +y = 右侧 = (sin yaw, −cos yaw)：yaw=0 时右方是 −y_world
    expect(fl.x).toBeCloseTo(10 + 1.5)
    expect(fl.y).toBeCloseTo(20 + 0.75)
    expect(fr.x).toBeCloseTo(10 + 1.5)
    expect(fr.y).toBeCloseTo(20 - 0.75)
    expect(rr.x).toBeCloseTo(10 - 1.5)
    expect(rr.y).toBeCloseTo(20 - 0.75)
    expect(rl.x).toBeCloseTo(10 - 1.5)
    expect(rl.y).toBeCloseTo(20 + 0.75)
    expect(model.center).toEqual({ x: 10, y: 20 })
    expect(model.front).toEqual({ x: 11.5, y: 20 })
    expect(model.rear).toEqual({ x: 8.5, y: 20 })
    expect(model.heading.x).toBeCloseTo(10 + 1.5 + HEAD_ARROW_REACH_M)
    expect(model.heading.y).toBeCloseTo(20)
  })

  it('yaw=90°：车头朝 +y', () => {
    const model = vehicleModelGeometry(pose(Math.PI / 2))
    expect(model.front.x).toBeCloseTo(10)
    expect(model.front.y).toBeCloseTo(20 + 1.5)
    expect(model.heading.x).toBeCloseTo(10)
    expect(model.heading.y).toBeCloseTo(20 + 1.5 + HEAD_ARROW_REACH_M)
  })

  it('yaw=180°：车头朝 -x', () => {
    const model = vehicleModelGeometry(pose(Math.PI))
    expect(model.front.x).toBeCloseTo(10 - 1.5)
    expect(model.front.y).toBeCloseTo(20)
    expect(model.heading.x).toBeCloseTo(10 - 1.5 - HEAD_ARROW_REACH_M)
  })

  it('yaw=-90°：车头朝 -y', () => {
    const model = vehicleModelGeometry(pose(-Math.PI / 2))
    expect(model.front.x).toBeCloseTo(10)
    expect(model.front.y).toBeCloseTo(20 - 1.5)
    expect(model.heading.y).toBeCloseTo(20 - 1.5 - HEAD_ARROW_REACH_M)
  })

  it('四方向下车身为刚体旋转（边长/对角不变）', () => {
    for (const yaw of [0, Math.PI / 2, Math.PI, -Math.PI / 2]) {
      const model = vehicleModelGeometry(pose(yaw))
      const [fl, fr, , rl] = model.corners
      const widthEdge = Math.hypot(fr.x - fl.x, fr.y - fl.y)
      const lengthEdge = Math.hypot(fl.x - rl.x, fl.y - rl.y)
      expect(approx(widthEdge, VEHICLE_WIDTH_M)).toBe(true)
      expect(approx(lengthEdge, VEHICLE_LENGTH_M)).toBe(true)
      const [head, tail] = [model.front, model.rear]
      expect(approx(Math.hypot(head.x - tail.x, head.y - tail.y), VEHICLE_LENGTH_M)).toBe(true)
    }
  })
})
