import { describe, expect, it } from 'vitest'
import {
  PoseBuffer,
  dampFollowViewBox,
  lerpAngleShortest,
  type PoseBufferIdentity,
} from '@/lib/pose-buffer'

const ID_A: PoseBufferIdentity = {
  vehicle_id: 'SIM-R002',
  boot_id: 'boot-1',
  map_version: 'v1',
  mapping_session_id: 'ms-1',
  frame_id: 'map',
}

describe('MAP-HOME-DIGITAL-TWIN PHASE 5 (POC-06): PoseBuffer & damped FOLLOW', () => {
  it('interpolates x/y linearly, yaw via shortest angle, rejects time regression, and never extrapolates past latest sample', () => {
    const buf = new PoseBuffer()
    expect(buf.push(ID_A, { x: 0, y: 0, yaw: (175 * Math.PI) / 180, tsMs: 1000 })).toBe(true)
    // Time regression rejected
    expect(buf.push(ID_A, { x: 99, y: 99, yaw: 0, tsMs: 900 })).toBe(false)
    expect(buf.length).toBe(1)

    expect(buf.push(ID_A, { x: 10, y: 20, yaw: (-175 * Math.PI) / 180, tsMs: 2000 })).toBe(true)

    // Midpoint at t=1500 (renderTs=1620 with 120ms lag)
    const mid = buf.sampleAt(1620, 120)!
    expect(mid.x).toBeCloseTo(5, 6)
    expect(mid.y).toBeCloseTo(10, 6)
    // Shortest angle between +175 deg and -175 deg is +-180 deg (PI), NOT 0!
    expect(Math.abs(mid.yaw)).toBeCloseTo(Math.PI, 4)

    // No long extrapolation: far future renderTs clamps strictly at latest sample (10, 20)
    const future = buf.sampleAt(10_000, 120)!
    expect(future.x).toBeCloseTo(10, 6)
    expect(future.y).toBeCloseTo(20, 6)
  })

  it('resets buffer immediately when vehicle, boot, map_version, mapping_session, or frame changes', () => {
    const buf = new PoseBuffer()
    buf.push(ID_A, { x: 1, y: 2, yaw: 0, tsMs: 1000 })
    buf.push(ID_A, { x: 3, y: 4, yaw: 0, tsMs: 2000 })
    expect(buf.length).toBe(2)

    buf.push({ ...ID_A, boot_id: 'boot-2' }, { x: 50, y: 60, yaw: 0.5, tsMs: 2100 })
    expect(buf.length).toBe(1)
    expect(buf.sampleAt(2200, 100)?.x).toBeCloseTo(50, 6)

    buf.push({ ...ID_A, boot_id: 'boot-2', frame_id: 'odom' }, { x: 80, y: 90, yaw: 1.0, tsMs: 2200 })
    expect(buf.length).toBe(1)
    expect(buf.sampleAt(2300, 100)?.x).toBeCloseTo(80, 6)
  })

  it('shortest-angle helper and damped north-up FOLLOW camera converge smoothly with downward bias', () => {
    expect(Math.abs(lerpAngleShortest(Math.PI - 0.1, -Math.PI + 0.1, 0.5))).toBeCloseTo(Math.PI, 6)

    let vb = { x: 0, y: 0, w: 400, h: 200 }
    const target = { u: 600, v: 500 }
    for (let i = 0; i < 120; i++) {
      vb = dampFollowViewBox(vb, target, 1 / 60, 0.22, 0.08)
    }
    // Converged horizontally centered (targetX = 600 - 200 = 400)
    expect(vb.x).toBeCloseTo(400, 0)
    // Converged vertically slightly below center (targetY = 500 - 200 * 0.58 = 384)
    expect(vb.y).toBeCloseTo(384, 0)
    // Dimensions preserved (north-up, no zoom distortion)
    expect(vb.w).toBe(400)
    expect(vb.h).toBe(200)
  })
})
