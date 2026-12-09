/**
 * Firebot R002 RC1 R3 (01 §3) — Real binary little-endian PCD parser & Voxel-Grid LOD downsampler.
 *
 * Parses real LiDAR point clouds (e.g. `outdoor_3d_loc.pcd`, 17,737,744 bytes, 1,108,597 points,
 * fields `x y z intensity`, `DATA binary`), verifies header/byte-length integrity, filters
 * non-finite points, applies voxel-grid LOD (default 0.3m), and transforms once into glTF space
 * via `mapToGltf(p, origin, R)`. Never modifies raw navigation coordinates or invents geometry.
 */

import { MAP_TO_GLTF_R, ROUND5_ORIGIN_XYZ, mapToGltf, type Mat3, type Vec3 } from '@/lib/scene3d/math'

export interface ParsedPcdLod {
  rawPointCount: number
  validFiniteCount: number
  lodPointCount: number
  voxelSizeM: number
  /** Interleaved glTF-space XYZ float32 positions (length = lodPointCount * 3). */
  positions: Float32Array
  /** Normalized intensity [0..1] per LOD point (length = lodPointCount). */
  intensities: Float32Array
  boundsGltf: {
    min: [number, number, number]
    max: [number, number, number]
  }
}

export interface PcdHeader {
  fields: string[]
  sizes: number[]
  types: string[]
  counts: number[]
  points: number
  dataFormat: string
  headerByteLength: number
  pointStrideBytes: number
}

export function parsePcdHeader(buffer: ArrayBuffer): PcdHeader {
  const bytes = new Uint8Array(buffer)
  // Find end of ASCII header ("DATA binary\n" or "DATA binary\r\n")
  const maxScan = Math.min(bytes.length, 8192)
  let headerEnd = -1
  let lineStart = 0
  const lines: string[] = []
  const decoder = new TextDecoder('ascii')

  for (let i = 0; i < maxScan; i++) {
    if (bytes[i] === 0x0a) {
      const line = decoder.decode(bytes.subarray(lineStart, i)).replace(/\r$/, '').trim()
      lines.push(line)
      lineStart = i + 1
      if (line.toUpperCase().startsWith('DATA ')) {
        headerEnd = lineStart
        break
      }
    }
  }
  if (headerEnd < 0) {
    throw new Error('PCD_HEADER_INCOMPLETE')
  }

  let fields: string[] = []
  let sizes: number[] = []
  let types: string[] = []
  let counts: number[] = []
  let points = -1
  let dataFormat = ''

  for (const line of lines) {
    if (!line || line.startsWith('#')) continue
    const parts = line.split(/\s+/)
    const key = parts[0].toUpperCase()
    const rest = parts.slice(1)
    if (key === 'FIELDS') fields = rest.map((f) => f.toLowerCase())
    else if (key === 'SIZE') sizes = rest.map((s) => Number(s))
    else if (key === 'TYPE') types = rest.map((t) => t.toUpperCase())
    else if (key === 'COUNT') counts = rest.map((c) => Number(c))
    else if (key === 'POINTS') points = Number(rest[0])
    else if (key === 'DATA') dataFormat = (rest[0] || '').toLowerCase()
  }

  if (counts.length === 0) counts = fields.map(() => 1)
  if (
    fields.length < 3 ||
    fields.length !== sizes.length ||
    fields.length !== types.length ||
    !Number.isInteger(points) ||
    points <= 0
  ) {
    throw new Error('PCD_HEADER_INVALID')
  }
  if (dataFormat !== 'binary') {
    throw new Error(`PCD_UNSUPPORTED_DATA_FORMAT:${dataFormat}`)
  }

  let stride = 0
  for (let i = 0; i < fields.length; i++) {
    stride += sizes[i] * counts[i]
  }
  const expectedBytes = headerEnd + points * stride
  if (buffer.byteLength < expectedBytes) {
    throw new Error('PCD_TRUNCATED_BINARY_BODY')
  }

  return {
    fields,
    sizes,
    types,
    counts,
    points,
    dataFormat,
    headerByteLength: headerEnd,
    pointStrideBytes: stride,
  }
}

export function parsePcdBinaryToLod(
  buffer: ArrayBuffer,
  options?: {
    voxelSizeM?: number
    originXyz?: Vec3
    rotation?: Mat3
    maxLodPoints?: number
  },
): ParsedPcdLod {
  const header = parsePcdHeader(buffer)
  const voxelSize = options?.voxelSizeM ?? 0.3
  if (!Number.isFinite(voxelSize) || voxelSize <= 0) {
    throw new Error('PCD_INVALID_VOXEL_SIZE')
  }
  const origin = options?.originXyz ?? ROUND5_ORIGIN_XYZ
  const R = options?.rotation ?? MAP_TO_GLTF_R
  const maxLodPoints = options?.maxLodPoints ?? 250_000

  // Compute byte offsets for x, y, z, intensity
  const offsets: Record<string, { offset: number; size: number; type: string }> = {}
  let cur = 0
  for (let i = 0; i < header.fields.length; i++) {
    offsets[header.fields[i]] = { offset: cur, size: header.sizes[i], type: header.types[i] }
    cur += header.sizes[i] * header.counts[i]
  }
  const ox = offsets['x']
  const oy = offsets['y']
  const oz = offsets['z']
  if (!ox || !oy || !oz || ox.type !== 'F' || oy.type !== 'F' || oz.type !== 'F') {
    throw new Error('PCD_MISSING_FLOAT_XYZ')
  }
  const oi = offsets['intensity']

  const view = new DataView(buffer)
  const invVoxel = 1.0 / voxelSize
  // Spatial voxel hash (deduplicate to 1 representative point per voxel cube for deterministic LOD)
  const occupied = new Set<string>()
  const outPos: number[] = []
  const outInt: number[] = []
  const minB: [number, number, number] = [Infinity, Infinity, Infinity]
  const maxB: [number, number, number] = [-Infinity, -Infinity, -Infinity]
  let validFiniteCount = 0

  for (let i = 0; i < header.points; i++) {
    const base = header.headerByteLength + i * header.pointStrideBytes
    const x = ox.size === 8 ? view.getFloat64(base + ox.offset, true) : view.getFloat32(base + ox.offset, true)
    const y = oy.size === 8 ? view.getFloat64(base + oy.offset, true) : view.getFloat32(base + oy.offset, true)
    const z = oz.size === 8 ? view.getFloat64(base + oz.offset, true) : view.getFloat32(base + oz.offset, true)
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) continue
    validFiniteCount++

    const vx = Math.floor(x * invVoxel)
    const vy = Math.floor(y * invVoxel)
    const vz = Math.floor(z * invVoxel)
    const key = `${vx},${vy},${vz}`
    if (occupied.has(key)) continue
    if (occupied.size >= maxLodPoints) continue
    occupied.add(key)

    const q = mapToGltf([x, y, z], origin, R)
    outPos.push(q[0], q[1], q[2])

    let intensity = 0.6
    if (oi) {
      const rawI =
        oi.type === 'F'
          ? oi.size === 8
            ? view.getFloat64(base + oi.offset, true)
            : view.getFloat32(base + oi.offset, true)
          : oi.size === 1
            ? view.getUint8(base + oi.offset)
            : view.getUint16(base + oi.offset, true)
      if (Number.isFinite(rawI)) {
        intensity = Math.max(0, Math.min(1, rawI > 1 ? rawI / 255.0 : rawI))
      }
    }
    outInt.push(intensity)

    if (q[0] < minB[0]) minB[0] = q[0]
    if (q[1] < minB[1]) minB[1] = q[1]
    if (q[2] < minB[2]) minB[2] = q[2]
    if (q[0] > maxB[0]) maxB[0] = q[0]
    if (q[1] > maxB[1]) maxB[1] = q[1]
    if (q[2] > maxB[2]) maxB[2] = q[2]
  }

  return {
    rawPointCount: header.points,
    validFiniteCount,
    lodPointCount: outInt.length,
    voxelSizeM: voxelSize,
    positions: new Float32Array(outPos),
    intensities: new Float32Array(outInt),
    boundsGltf: {
      min: Number.isFinite(minB[0]) ? minB : [0, 0, 0],
      max: Number.isFinite(maxB[0]) ? maxB : [0, 0, 0],
    },
  }
}
