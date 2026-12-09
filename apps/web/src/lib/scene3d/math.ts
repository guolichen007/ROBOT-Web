/**
 * Firebot R002 B5 (01 §5, 08 §6.1) — World-to-glTF coordinate math & display-scene manifest contract.
 *
 * Coordinate transform (Round5 verified):
 *   R = [[1, 0, 0], [0, 0, 1], [0, -1, 0]]  (det = +1, right-handed Z-up -> glTF Y-up)
 *   q = R * (p - O)
 *   p = R^T * q + O
 *   heading_gltf = R * (cos(yaw), sin(yaw), 0)
 */

export type Vec3 = readonly [number, number, number]
export type Mat3 = readonly [Vec3, Vec3, Vec3]

export const MAP_TO_GLTF_R: Mat3 = [
  [1, 0, 0],
  [0, 0, 1],
  [0, -1, 0],
]

export const ROUND5_ORIGIN_XYZ: Vec3 = [-46.440818786621094, -43.806922912597656, 0.0]

export function mapToGltf(p: Vec3, origin: Vec3 = ROUND5_ORIGIN_XYZ, R: Mat3 = MAP_TO_GLTF_R): Vec3 {
  const dx = p[0] - origin[0]
  const dy = p[1] - origin[1]
  const dz = p[2] - origin[2]
  return [
    R[0][0] * dx + R[0][1] * dy + R[0][2] * dz,
    R[1][0] * dx + R[1][1] * dy + R[1][2] * dz,
    R[2][0] * dx + R[2][1] * dy + R[2][2] * dz,
  ]
}

export function gltfToMap(q: Vec3, origin: Vec3 = ROUND5_ORIGIN_XYZ, R: Mat3 = MAP_TO_GLTF_R): Vec3 {
  // Inverse of orthogonal rotation matrix is R^T
  const px = R[0][0] * q[0] + R[1][0] * q[1] + R[2][0] * q[2] + origin[0]
  const py = R[0][1] * q[0] + R[1][1] * q[1] + R[2][1] * q[2] + origin[1]
  const pz = R[0][2] * q[0] + R[1][2] * q[1] + R[2][2] * q[2] + origin[2]
  return [px, py, pz]
}

export function vehicleHeadingGltf(yawRad: number, R: Mat3 = MAP_TO_GLTF_R): Vec3 {
  const c = Math.cos(yawRad)
  const s = Math.sin(yawRad)
  return [
    R[0][0] * c + R[0][1] * s,
    R[1][0] * c + R[1][1] * s,
    R[2][0] * c + R[2][1] * s,
  ]
}

export function mat3Determinant(R: Mat3): number {
  return (
    R[0][0] * (R[1][1] * R[2][2] - R[1][2] * R[2][1]) -
    R[0][1] * (R[1][0] * R[2][2] - R[1][2] * R[2][0]) +
    R[0][2] * (R[1][0] * R[2][1] - R[1][1] * R[2][0])
  )
}

export interface DisplaySceneManifest {
  schema: 'firebot.display-scene/1'
  vehicle_context: {
    robot_id: string
    vehicle_id: string
    site_id: string
    mapping_session_id: string | null
    frame_instance_id: string | null
    context_revision: number
  }
  source_assets: Array<{ asset_id: string; role: string; sha256: string }>
  display_asset_id: string
  display_sha256: string
  build_version: string
  units: 'm'
  frame: 'map'
  map_to_gltf: {
    origin_xyz: [number, number, number]
    rotation: [[number, number, number], [number, number, number], [number, number, number]]
  }
  review_status: 'SAMPLE_PREVIEW' | 'CANDIDATE_UNREVIEWED' | 'CONFIRMED_DISPLAY'
  navigation_use: false
}

export interface ManifestValidationResult {
  ok: boolean
  errors: string[]
}

const SHA256_RE = /^[0-9a-f]{64}$/i

export function validateDisplaySceneManifest(input: unknown): ManifestValidationResult {
  const errors: string[] = []
  if (!input || typeof input !== 'object') {
    return { ok: false, errors: ['MANIFEST_NOT_OBJECT'] }
  }
  const m = input as Partial<DisplaySceneManifest>
  if (m.schema !== 'firebot.display-scene/1') errors.push('INVALID_SCHEMA')
  if (m.units !== 'm') errors.push('INVALID_UNITS')
  if (m.frame !== 'map') errors.push('INVALID_FRAME')
  if (m.navigation_use !== false) errors.push('DISPLAY_CANNOT_CLAIM_NAVIGATION')
  if (!m.display_asset_id || !m.display_sha256 || !SHA256_RE.test(m.display_sha256)) {
    errors.push('INVALID_DISPLAY_SHA256')
  }
  if (!Array.isArray(m.source_assets) || m.source_assets.length === 0) {
    errors.push('MISSING_SOURCE_ASSETS')
  } else {
    for (const sa of m.source_assets) {
      if (!sa.asset_id || !sa.role || !SHA256_RE.test(sa.sha256 ?? '')) {
        errors.push('INVALID_SOURCE_ASSET_ENTRY')
        break
      }
    }
  }
  if (!m.vehicle_context || !m.vehicle_context.vehicle_id || !m.vehicle_context.site_id) {
    errors.push('MISSING_VEHICLE_CONTEXT')
  }
  const m2g = m.map_to_gltf
  if (!m2g || !Array.isArray(m2g.origin_xyz) || m2g.origin_xyz.length !== 3) {
    errors.push('MISSING_ORIGIN_XYZ')
  } else if (!m2g.origin_xyz.every((v) => typeof v === 'number' && Number.isFinite(v))) {
    errors.push('NON_FINITE_ORIGIN')
  }
  if (!m2g || !Array.isArray(m2g.rotation) || m2g.rotation.length !== 3) {
    errors.push('MISSING_ROTATION')
  } else {
    const det = mat3Determinant(m2g.rotation as unknown as Mat3)
    if (!Number.isFinite(det) || Math.abs(det - 1.0) > 1e-4) {
      errors.push('ROTATION_DET_NOT_PLUS_ONE')
    }
  }
  if (
    m.review_status !== 'SAMPLE_PREVIEW' &&
    m.review_status !== 'CANDIDATE_UNREVIEWED' &&
    m.review_status !== 'CONFIRMED_DISPLAY'
  ) {
    errors.push('INVALID_REVIEW_STATUS')
  }
  return { ok: errors.length === 0, errors }
}
