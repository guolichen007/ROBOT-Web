/**
 * Firebot R002 MAP-REAL-DATA-01 — Real binary little-endian PCD v0.7 parser & Voxel-Grid LOD downsampler.
 *
 * Strictly validates the real LiDAR prior contract (`outdoor_3d_loc.pcd`, 17,737,744 bytes,
 * 1,108,597 points, `FIELDS x y z intensity`, `SIZE 4 4 4 4`, `TYPE F F F F`, `COUNT 1 1 1 1`,
 * `WIDTH * HEIGHT == POINTS`, `DATA binary`, exact payload byte length).
 *
 * Filters non-finite points with explicit accounting, downsamples via deterministic 3D voxel grid,
 * preserves BOTH map-frame XYZ (`mapPositions` / `boundsMap`) for 2D BEV overlay and glTF-space XYZ
 * (`positions` / `boundsGltf`) for 3D WebGL2 rendering, and normalizes intensity by actual P1..P99
 * percentiles (never filtering by fixed `intensity >= 180`).
 */

import { MAP_TO_GLTF_R, ROUND5_ORIGIN_XYZ, mapToGltf, type Mat3, type Vec3 } from '@/lib/scene3d/math'

export const REAL_OUTDOOR_3D_LOC_SHA256 =
  'a0bdd4efec1d44a0331972002996cec09ad96bb588f239c2f4d43bb7c41b26e9'

export const DEFAULT_MAX_PCD_FILE_BYTES = 128 * 1024 * 1024
export const DEFAULT_MAX_PCD_POINTS = 5_000_000

export interface ParsedPcdLod {
  rawPointCount: number
  validFiniteCount: number
  nonFiniteCount: number
  lodPointCount: number
  voxelSizeM: number
  parseDurationMs: number
  sourceSha256?: string
  /** Interleaved glTF-space XYZ float32 positions (length = lodPointCount * 3). */
  positions: Float32Array
  /** Interleaved map-frame XYZ float32 positions (length = lodPointCount * 3) for 2D BEV projection. */
  mapPositions: Float32Array
  /** Percentile-normalized intensity [0..1] per LOD point (length = lodPointCount). */
  intensities: Float32Array
  boundsGltf: {
    min: [number, number, number]
    max: [number, number, number]
  }
  boundsMap: {
    min: [number, number, number]
    max: [number, number, number]
  }
}

export interface PcdHeader {
  version: string
  fields: string[]
  sizes: number[]
  types: string[]
  counts: number[]
  width: number
  height: number
  points: number
  dataFormat: string
  headerByteLength: number
  pointStrideBytes: number
}

export interface PcdParseOptions {
  voxelSizeM?: number
  originXyz?: Vec3
  rotation?: Mat3
  maxLodPoints?: number
  maxFileBytes?: number
  maxPoints?: number
  sourceSha256?: string
}

export async function computeSha256Hex(buffer: ArrayBuffer): Promise<string> {
  const digest = await globalThis.crypto.subtle.digest('SHA-256', buffer)
  const bytes = new Uint8Array(digest)
  let hex = ''
  for (let i = 0; i < bytes.length; i++) {
    hex += bytes[i].toString(16).padStart(2, '0')
  }
  return hex
}

export function parsePcdHeader(
  buffer: ArrayBuffer,
  options?: Pick<PcdParseOptions, 'maxFileBytes' | 'maxPoints'>,
): PcdHeader {
  const maxFileBytes = options?.maxFileBytes ?? DEFAULT_MAX_PCD_FILE_BYTES
  const maxPoints = options?.maxPoints ?? DEFAULT_MAX_PCD_POINTS

  if (buffer.byteLength === 0) {
    throw new Error('PCD_EMPTY_BUFFER')
  }
  if (buffer.byteLength > maxFileBytes) {
    throw new Error(`PCD_FILE_TOO_LARGE:${buffer.byteLength}>${maxFileBytes}`)
  }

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

  let version = ''
  let fields: string[] = []
  let sizes: number[] = []
  let types: string[] = []
  let counts: number[] = []
  let width = -1
  let height = -1
  let points = -1
  let dataFormat = ''

  for (const line of lines) {
    if (!line || line.startsWith('#')) continue
    const parts = line.split(/\s+/)
    const key = parts[0].toUpperCase()
    const rest = parts.slice(1)
    if (key === 'VERSION') version = rest[0] || ''
    else if (key === 'FIELDS') fields = rest.map((f) => f.toLowerCase())
    else if (key === 'SIZE') sizes = rest.map((s) => Number(s))
    else if (key === 'TYPE') types = rest.map((t) => t.toUpperCase())
    else if (key === 'COUNT') counts = rest.map((c) => Number(c))
    else if (key === 'WIDTH') width = Number(rest[0])
    else if (key === 'HEIGHT') height = Number(rest[0])
    else if (key === 'POINTS') points = Number(rest[0])
    else if (key === 'DATA') dataFormat = (rest[0] || '').toLowerCase()
  }

  if (version !== '0.7' && version !== '.7') {
    throw new Error(`PCD_INVALID_VERSION:${version || 'MISSING'}`)
  }

  // Strict sample schema contract: FIELDS x y z intensity, SIZE 4 4 4 4, TYPE F F F F, COUNT 1 1 1 1
  if (
    fields.length !== 4 ||
    fields[0] !== 'x' ||
    fields[1] !== 'y' ||
    fields[2] !== 'z' ||
    fields[3] !== 'intensity'
  ) {
    throw new Error(`PCD_UNSUPPORTED_FIELDS:${fields.join(',')}`)
  }
  if (sizes.length !== 4 || sizes.some((s) => s !== 4)) {
    throw new Error(`PCD_UNSUPPORTED_SIZE:${sizes.join(',')}`)
  }
  if (types.length !== 4 || types.some((t) => t !== 'F')) {
    throw new Error(`PCD_UNSUPPORTED_TYPE:${types.join(',')}`)
  }
  if (counts.length !== 4 || counts.some((c) => c !== 1)) {
    throw new Error(`PCD_UNSUPPORTED_COUNT:${counts.join(',')}`)
  }
  if (
    !Number.isInteger(width) ||
    !Number.isInteger(height) ||
    !Number.isInteger(points) ||
    width <= 0 ||
    height <= 0 ||
    points <= 0
  ) {
    throw new Error('PCD_HEADER_INVALID')
  }
  if (width * height !== points) {
    throw new Error(`PCD_WIDTH_HEIGHT_POINTS_MISMATCH:${width}*${height}!=${points}`)
  }
  if (points > maxPoints) {
    throw new Error(`PCD_TOO_MANY_POINTS:${points}>${maxPoints}`)
  }
  if (dataFormat !== 'binary') {
    throw new Error(`PCD_UNSUPPORTED_DATA_FORMAT:${dataFormat}`)
  }

  const stride = 16 // 4 * float32
  const expectedBytes = headerEnd + points * stride
  if (buffer.byteLength < expectedBytes) {
    throw new Error(`PCD_TRUNCATED_BINARY_BODY:${buffer.byteLength}<${expectedBytes}`)
  }
  if (buffer.byteLength > expectedBytes) {
    throw new Error(`PCD_TRAILING_BYTES:${buffer.byteLength}>${expectedBytes}`)
  }

  return {
    version,
    fields,
    sizes,
    types,
    counts,
    width,
    height,
    points,
    dataFormat,
    headerByteLength: headerEnd,
    pointStrideBytes: stride,
  }
}

export function parsePcdBinaryToLod(buffer: ArrayBuffer, options?: PcdParseOptions): ParsedPcdLod {
  const t0 = typeof performance !== 'undefined' ? performance.now() : Date.now()
  const header = parsePcdHeader(buffer, options)
  const voxelSize = options?.voxelSizeM ?? 0.3
  if (!Number.isFinite(voxelSize) || voxelSize <= 0) {
    throw new Error('PCD_INVALID_VOXEL_SIZE')
  }
  const origin = options?.originXyz ?? ROUND5_ORIGIN_XYZ
  const R = options?.rotation ?? MAP_TO_GLTF_R
  const maxLodPoints = options?.maxLodPoints ?? 600_000

  const view = new DataView(buffer)
  const invVoxel = 1.0 / voxelSize

  // Fast numeric voxel key for coords in [-65536, 65535] (17 bits x 3 = 51 bits < 53-bit safe integer),
  // with string fallback for extreme coordinates.
  const occupiedNum = new Set<number>()
  const occupiedStr = new Set<string>()
  const outGltfPos: number[] = []
  const outMapPos: number[] = []
  const outRawInt: number[] = []

  const minGltf: [number, number, number] = [Infinity, Infinity, Infinity]
  const maxGltf: [number, number, number] = [-Infinity, -Infinity, -Infinity]
  const minMap: [number, number, number] = [Infinity, Infinity, Infinity]
  const maxMap: [number, number, number] = [-Infinity, -Infinity, -Infinity]

  let validFiniteCount = 0
  let nonFiniteCount = 0
  let totalOccupied = 0

  for (let i = 0; i < header.points; i++) {
    const base = header.headerByteLength + i * 16
    const x = view.getFloat32(base, true)
    const y = view.getFloat32(base + 4, true)
    const z = view.getFloat32(base + 8, true)
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
      nonFiniteCount++
      continue
    }
    validFiniteCount++

    const vx = Math.floor(x * invVoxel)
    const vy = Math.floor(y * invVoxel)
    const vz = Math.floor(z * invVoxel)

    if (vx >= -65536 && vx < 65536 && vy >= -65536 && vy < 65536 && vz >= -65536 && vz < 65536) {
      const key = (vx + 65536) + (vy + 65536) * 131072 + (vz + 65536) * 17179869184
      if (occupiedNum.has(key)) continue
      if (totalOccupied >= maxLodPoints) continue
      occupiedNum.add(key)
    } else {
      const key = `${vx},${vy},${vz}`
      if (occupiedStr.has(key)) continue
      if (totalOccupied >= maxLodPoints) continue
      occupiedStr.add(key)
    }
    totalOccupied++

    const q = mapToGltf([x, y, z], origin, R)
    outGltfPos.push(q[0], q[1], q[2])
    outMapPos.push(x, y, z)

    const rawI = view.getFloat32(base + 12, true)
    outRawInt.push(Number.isFinite(rawI) ? rawI : NaN)

    if (q[0] < minGltf[0]) minGltf[0] = q[0]
    if (q[1] < minGltf[1]) minGltf[1] = q[1]
    if (q[2] < minGltf[2]) minGltf[2] = q[2]
    if (q[0] > maxGltf[0]) maxGltf[0] = q[0]
    if (q[1] > maxGltf[1]) maxGltf[1] = q[1]
    if (q[2] > maxGltf[2]) maxGltf[2] = q[2]

    if (x < minMap[0]) minMap[0] = x
    if (y < minMap[1]) minMap[1] = y
    if (z < minMap[2]) minMap[2] = z
    if (x > maxMap[0]) maxMap[0] = x
    if (y > maxMap[1]) maxMap[1] = y
    if (z > maxMap[2]) maxMap[2] = z
  }

  // Normalize intensities by actual P1..P99 quantiles (never filtering by intensity >= 180)
  const finiteIntensities: number[] = []
  for (let i = 0; i < outRawInt.length; i++) {
    if (Number.isFinite(outRawInt[i])) finiteIntensities.push(outRawInt[i])
  }
  let pLow = 0
  let pHigh = 1
  if (finiteIntensities.length > 0) {
    finiteIntensities.sort((a, b) => a - b)
    pLow = finiteIntensities[Math.floor(finiteIntensities.length * 0.01)]
    pHigh = finiteIntensities[Math.min(finiteIntensities.length - 1, Math.floor(finiteIntensities.length * 0.99))]
    if (!(pHigh > pLow)) {
      pLow = finiteIntensities[0]
      pHigh = finiteIntensities[finiteIntensities.length - 1]
    }
  }
  const span = pHigh > pLow ? pHigh - pLow : 1
  const intensities = new Float32Array(outRawInt.length)
  for (let i = 0; i < outRawInt.length; i++) {
    const raw = outRawInt[i]
    if (!Number.isFinite(raw)) {
      intensities[i] = 0.5
    } else {
      const norm = (raw - pLow) / span
      intensities[i] = norm < 0 ? 0 : norm > 1 ? 1 : norm
    }
  }

  const t1 = typeof performance !== 'undefined' ? performance.now() : Date.now()

  return {
    rawPointCount: header.points,
    validFiniteCount,
    nonFiniteCount,
    lodPointCount: outRawInt.length,
    voxelSizeM: voxelSize,
    parseDurationMs: Math.round((t1 - t0) * 100) / 100,
    sourceSha256: options?.sourceSha256,
    positions: new Float32Array(outGltfPos),
    mapPositions: new Float32Array(outMapPos),
    intensities,
    boundsGltf: {
      min: Number.isFinite(minGltf[0]) ? minGltf : [0, 0, 0],
      max: Number.isFinite(maxGltf[0]) ? maxGltf : [0, 0, 0],
    },
    boundsMap: {
      min: Number.isFinite(minMap[0]) ? minMap : [0, 0, 0],
      max: Number.isFinite(maxMap[0]) ? maxMap : [0, 0, 0],
    },
  }
}
