/**
 * G2-C 有界位姿轨迹：只有可信 LIVE 样本入轨；boot / map / frame 任一变化即重置（不跨段绘制）。
 */
export interface PoseTrackSample {
  x: number
  y: number
  received_at: string
  boot_id: string | null
  map_code: string | null
  map_checksum: string | null
  frame_id: string | null
  /** 服务器 pose_quality 状态；仅 LIVE 入轨 */
  state: string
}

export interface PoseTrackPoint {
  x: number
  y: number
  received_at: string
}

export interface PoseTrackState {
  points: PoseTrackPoint[]
  boot_id: string | null
  map_code: string | null
  map_checksum: string | null
  frame_id: string | null
}

export const POSE_TRACK_MAX_POINTS = 300

export function emptyPoseTrack(): PoseTrackState {
  return { points: [], boot_id: null, map_code: null, map_checksum: null, frame_id: null }
}

export function pushPoseTrack(
  track: PoseTrackState,
  sample: PoseTrackSample,
  max: number = POSE_TRACK_MAX_POINTS,
): PoseTrackState {
  if (sample.state !== 'LIVE') return track
  const identityKey = [sample.boot_id, sample.map_code, sample.map_checksum, sample.frame_id].join(
    '|',
  )
  const currentKey = [track.boot_id, track.map_code, track.map_checksum, track.frame_id].join('|')
  if (track.points.length === 0 || identityKey !== currentKey) {
    // 首点或身份边界：轨迹重置（不跨 boot/map/frame）
    return {
      points: [{ x: sample.x, y: sample.y, received_at: sample.received_at }],
      boot_id: sample.boot_id,
      map_code: sample.map_code,
      map_checksum: sample.map_checksum,
      frame_id: sample.frame_id,
    }
  }
  const points = [...track.points, { x: sample.x, y: sample.y, received_at: sample.received_at }]
  if (points.length > max) points.splice(0, points.length - max)
  return { ...track, points }
}
