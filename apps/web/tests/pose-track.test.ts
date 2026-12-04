import { describe, expect, it } from 'vitest'
import { emptyPoseTrack, pushPoseTrack, POSE_TRACK_MAX_POINTS } from '@/lib/pose-track'

const live = (over: Partial<Parameters<typeof pushPoseTrack>[1]> = {}) => ({
  x: 1,
  y: 2,
  received_at: '2026-12-03T12:00:00+00:00',
  boot_id: 'boot-a',
  map_code: 'corp',
  map_checksum: 'checksum-1',
  frame_id: 'map',
  state: 'LIVE',
  ...over,
})

describe('pose-track（G2-C：仅 LIVE 入轨，不跨 boot/map/frame）', () => {
  it('非 LIVE 样本不入轨（UNVERIFIED/STALE/OFFLINE/HIDDEN）', () => {
    const track = emptyPoseTrack()
    for (const state of ['UNVERIFIED', 'STALE', 'OFFLINE', 'HIDDEN', 'UNKNOWN']) {
      const next = pushPoseTrack(track, live({ state }))
      expect(next.points).toEqual([])
    }
  })

  it('LIVE 连续样本累积；上限裁剪', () => {
    let track = emptyPoseTrack()
    for (let i = 0; i < 5; i++) track = pushPoseTrack(track, live({ x: i, y: i }))
    expect(track.points).toHaveLength(5)
    expect(track.points[4]).toEqual({ x: 4, y: 4, received_at: '2026-12-03T12:00:00+00:00' })
    for (let i = 0; i < POSE_TRACK_MAX_POINTS + 50; i++) {
      track = pushPoseTrack(track, live({ x: i }))
    }
    expect(track.points.length).toBe(POSE_TRACK_MAX_POINTS)
    expect(track.points[track.points.length - 1].x).toBe(POSE_TRACK_MAX_POINTS + 49)
  })

  it('boot 变化 → 轨迹重置（不跨 boot 绘制）', () => {
    const track = pushPoseTrack(emptyPoseTrack(), live())
    expect(track.points).toHaveLength(1)
    const reset = pushPoseTrack(track, live({ boot_id: 'boot-b', x: 5 }))
    expect(reset.points).toHaveLength(1)
    expect(reset.points[0]).toEqual({ x: 5, y: 2, received_at: '2026-12-03T12:00:00+00:00' })
  })

  it('map 身份变化 → 轨迹重置（不跨 map 绘制）', () => {
    let track = pushPoseTrack(emptyPoseTrack(), live())
    track = pushPoseTrack(track, live({ x: 3 }))
    const reset = pushPoseTrack(track, live({ map_checksum: 'checksum-2', x: 5 }))
    expect(reset.points).toHaveLength(1)
    expect(reset.map_checksum).toBe('checksum-2')
    const reset2 = pushPoseTrack(track, live({ map_code: 'corp-2', x: 6 }))
    expect(reset2.points).toHaveLength(1)
  })

  it('frame 变化 → 轨迹重置（不跨 frame 绘制）', () => {
    const track = pushPoseTrack(emptyPoseTrack(), live())
    const reset = pushPoseTrack(track, live({ frame_id: 'odom', x: 7 }))
    expect(reset.points).toHaveLength(1)
    expect(reset.frame_id).toBe('odom')
  })

  it('空轨迹首个 LIVE 样本建立身份', () => {
    const track = pushPoseTrack(emptyPoseTrack(), live())
    expect(track.boot_id).toBe('boot-a')
    expect(track.map_checksum).toBe('checksum-1')
    expect(track.frame_id).toBe('map')
  })
})
