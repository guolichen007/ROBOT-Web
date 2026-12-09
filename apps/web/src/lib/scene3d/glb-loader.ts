/**
 * Firebot R002 B5 (01 §5, R6-11) — Zero-dependency glTF 2.0 binary (.glb) parser.
 *
 * Parses real binary GLB fixtures (such as `observed_scene_candidate.glb`, 278,228 bytes,
 * 10,432 triangles) into typed Float32/Uint32 mesh buffers for WebGL2 or Canvas2D 3D
 * projection. Candidate observed surface patches are explicitly flagged `doubleSided: true`
 * because glTF 2.0 defaults to single-sided rendering (which would drop back-facing walls).
 */

export interface ParsedGlbMesh {
  name: string
  positions: Float32Array
  indices: Uint32Array
  triangleCount: number
  doubleSided: boolean
  bounds: {
    min: [number, number, number]
    max: [number, number, number]
  }
}

export interface ParsedGlbScene {
  byteLength: number
  meshes: ParsedGlbMesh[]
  totalTriangles: number
  bounds: {
    min: [number, number, number]
    max: [number, number, number]
  }
}

const GLB_MAGIC = 0x46546c67 // 'glTF'
const CHUNK_JSON = 0x4e4f534a // 'JSON'
const CHUNK_BIN = 0x004e4942 // 'BIN\0'
const MAX_GLB_BYTES = 50 * 1024 * 1024
const MAX_GLB_VERTICES = 2_000_000
const MAX_GLB_TRIANGLES = 2_000_000

interface GltfJson {
  extensionsRequired?: string[]
  buffers?: Array<{ uri?: string; byteLength: number }>
  images?: Array<{ uri?: string }>
  meshes?: Array<{
    name?: string
    primitives?: Array<{
      attributes?: { POSITION?: number }
      indices?: number
      material?: number
    }>
  }>
  materials?: Array<{ doubleSided?: boolean }>
  accessors?: Array<{
    bufferView?: number
    byteOffset?: number
    componentType: number
    count: number
    type: string
  }>
  bufferViews?: Array<{
    buffer: number
    byteOffset?: number
    byteLength: number
    byteStride?: number
  }>
}

export function parseGlbBinary(buffer: ArrayBuffer, forceDoubleSidedCandidates = true): ParsedGlbScene {
  if (buffer.byteLength < 20 || buffer.byteLength > MAX_GLB_BYTES) {
    throw new Error('GLB_INVALID_SIZE')
  }
  const view = new DataView(buffer)
  const magic = view.getUint32(0, true)
  const version = view.getUint32(4, true)
  const totalLen = view.getUint32(8, true)
  if (magic !== GLB_MAGIC || version !== 2 || totalLen > buffer.byteLength) {
    throw new Error('GLB_INVALID_HEADER')
  }

  let offset = 12
  let jsonChunk: GltfJson | null = null
  let binOffset = -1
  let binLength = 0

  while (offset + 8 <= totalLen) {
    const chunkLen = view.getUint32(offset, true)
    const chunkType = view.getUint32(offset + 4, true)
    const dataStart = offset + 8
    if (dataStart + chunkLen > totalLen) {
      throw new Error('GLB_TRUNCATED_CHUNK')
    }
    if (chunkType === CHUNK_JSON) {
      const text = new TextDecoder('utf-8').decode(new Uint8Array(buffer, dataStart, chunkLen))
      jsonChunk = JSON.parse(text) as GltfJson
    } else if (chunkType === CHUNK_BIN) {
      binOffset = dataStart
      binLength = chunkLen
    }
    offset = dataStart + chunkLen
  }

  if (!jsonChunk || binOffset < 0) {
    throw new Error('GLB_MISSING_CHUNKS')
  }
  // R3 hardening (01 §3): reject unsupported required extensions (e.g. Draco/meshopt)
  // and external URIs so untrusted/unsupported GLB fails closed to 2D rather than rendering fake geometry.
  if (Array.isArray(jsonChunk.extensionsRequired) && jsonChunk.extensionsRequired.length > 0) {
    throw new Error(`GLB_UNSUPPORTED_EXTENSION:${jsonChunk.extensionsRequired[0]}`)
  }
  if ((jsonChunk.buffers ?? []).some((b) => typeof b.uri === 'string' && b.uri.length > 0)) {
    throw new Error('GLB_EXTERNAL_URI_FORBIDDEN')
  }
  if ((jsonChunk.images ?? []).some((img) => typeof img.uri === 'string' && img.uri.length > 0)) {
    throw new Error('GLB_EXTERNAL_URI_FORBIDDEN')
  }

  const accessors = jsonChunk.accessors ?? []
  const bufferViews = jsonChunk.bufferViews ?? []
  const materials = jsonChunk.materials ?? []
  const parsedMeshes: ParsedGlbMesh[] = []

  const globalMin: [number, number, number] = [Infinity, Infinity, Infinity]
  const globalMax: [number, number, number] = [-Infinity, -Infinity, -Infinity]
  let totalTriangles = 0

  for (let mIdx = 0; mIdx < (jsonChunk.meshes ?? []).length; mIdx++) {
    const mesh = jsonChunk.meshes![mIdx]
    for (const prim of mesh.primitives ?? []) {
      const posAccIdx = prim.attributes?.POSITION
      if (posAccIdx === undefined) continue
      const posAcc = accessors[posAccIdx]
      if (!posAcc || posAcc.type !== 'VEC3' || posAcc.componentType !== 5126) {
        throw new Error('GLB_UNSUPPORTED_POSITION_FORMAT')
      }
      const posBv = bufferViews[posAcc.bufferView ?? -1]
      if (!posBv) throw new Error('GLB_MISSING_BUFFER_VIEW')

      const posBase = binOffset + (posBv.byteOffset ?? 0) + (posAcc.byteOffset ?? 0)
      const stride = posBv.byteStride ?? 12
      if (posAcc.count > MAX_GLB_VERTICES) throw new Error('GLB_VERTEX_LIMIT_EXCEEDED')
      const positions = new Float32Array(posAcc.count * 3)
      const minB: [number, number, number] = [Infinity, Infinity, Infinity]
      const maxB: [number, number, number] = [-Infinity, -Infinity, -Infinity]

      for (let i = 0; i < posAcc.count; i++) {
        const pOff = posBase + i * stride
        if (pOff + 12 > binOffset + binLength) throw new Error('GLB_POSITION_OUT_OF_BOUNDS')
        const x = view.getFloat32(pOff, true)
        const y = view.getFloat32(pOff + 4, true)
        const z = view.getFloat32(pOff + 8, true)
        if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
          throw new Error('GLB_NON_FINITE_VERTEX')
        }
        positions[i * 3] = x
        positions[i * 3 + 1] = y
        positions[i * 3 + 2] = z
        if (x < minB[0]) minB[0] = x
        if (y < minB[1]) minB[1] = y
        if (z < minB[2]) minB[2] = z
        if (x > maxB[0]) maxB[0] = x
        if (y > maxB[1]) maxB[1] = y
        if (z > maxB[2]) maxB[2] = z
      }

      let indices: Uint32Array
      if (prim.indices !== undefined) {
        const idxAcc = accessors[prim.indices]
        const idxBv = bufferViews[idxAcc?.bufferView ?? -1]
        if (!idxAcc || !idxBv) throw new Error('GLB_INVALID_INDICES')
        const idxBase = binOffset + (idxBv.byteOffset ?? 0) + (idxAcc.byteOffset ?? 0)
        indices = new Uint32Array(idxAcc.count)
        if (idxAcc.componentType === 5123) {
          for (let i = 0; i < idxAcc.count; i++) {
            indices[i] = view.getUint16(idxBase + i * 2, true)
          }
        } else if (idxAcc.componentType === 5125) {
          for (let i = 0; i < idxAcc.count; i++) {
            indices[i] = view.getUint32(idxBase + i * 4, true)
          }
        } else if (idxAcc.componentType === 5121) {
          for (let i = 0; i < idxAcc.count; i++) {
            indices[i] = view.getUint8(idxBase + i)
          }
        } else {
          throw new Error('GLB_UNSUPPORTED_INDEX_TYPE')
        }
        for (let i = 0; i < idxAcc.count; i++) {
          if (indices[i] >= posAcc.count) throw new Error('GLB_INDEX_OUT_OF_BOUNDS')
        }
      } else {
        indices = new Uint32Array(posAcc.count)
        for (let i = 0; i < posAcc.count; i++) indices[i] = i
      }

      const triCount = Math.floor(indices.length / 3)
      totalTriangles += triCount
      if (totalTriangles > MAX_GLB_TRIANGLES) throw new Error('GLB_TRIANGLE_LIMIT_EXCEEDED')
      for (let k = 0; k < 3; k++) {
        if (minB[k] < globalMin[k]) globalMin[k] = minB[k]
        if (maxB[k] > globalMax[k]) globalMax[k] = maxB[k]
      }

      const mat = prim.material !== undefined ? materials[prim.material] : undefined
      parsedMeshes.push({
        name: mesh.name ?? `mesh_${mIdx}`,
        positions,
        indices,
        triangleCount: triCount,
        doubleSided: forceDoubleSidedCandidates ? true : Boolean(mat?.doubleSided),
        bounds: { min: minB, max: maxB },
      })
    }
  }

  return {
    byteLength: buffer.byteLength,
    meshes: parsedMeshes,
    totalTriangles,
    bounds: {
      min: Number.isFinite(globalMin[0]) ? globalMin : [0, 0, 0],
      max: Number.isFinite(globalMax[0]) ? globalMax : [0, 0, 0],
    },
  }
}
