/**
 * Firebot R002 MAP-REAL-DATA-01 — Off-main-thread Web Worker for binary PCD SHA256 + Voxel LOD.
 *
 * Returns Transferable `Float32Array` buffers (`positions`, `mapPositions`, `intensities`) so
 * the browser UI thread never blocks while parsing 17.7 MB / 1.1M+ point clouds.
 */

import {
  computeSha256Hex,
  parsePcdBinaryToLod,
  type ParsedPcdLod,
  type PcdParseOptions,
} from '@/lib/scene3d/pcd-loader'

export interface PcdWorkerRequest {
  requestId: number
  buffer: ArrayBuffer
  options?: Omit<PcdParseOptions, 'sourceSha256'>
  expectedSha256?: string | null
}

export interface PcdWorkerSuccess {
  requestId: number
  ok: true
  sha256: string
  checksumMismatch: boolean
  lod: ParsedPcdLod
}

export interface PcdWorkerFailure {
  requestId: number
  ok: false
  sha256?: string
  error: string
}

export type PcdWorkerResponse = PcdWorkerSuccess | PcdWorkerFailure

self.onmessage = async (event: MessageEvent<PcdWorkerRequest>) => {
  const { requestId, buffer, options, expectedSha256 } = event.data
  try {
    const sha256 = await computeSha256Hex(buffer)
    const checksumMismatch = Boolean(expectedSha256 && sha256.toLowerCase() !== expectedSha256.toLowerCase())
    if (checksumMismatch) {
      const resp: PcdWorkerFailure = {
        requestId,
        ok: false,
        sha256,
        error: `CHECKSUM_MISMATCH:${sha256}`,
      }
      self.postMessage(resp)
      return
    }
    const lod = parsePcdBinaryToLod(buffer, { ...options, sourceSha256: sha256 })
    const resp: PcdWorkerSuccess = {
      requestId,
      ok: true,
      sha256,
      checksumMismatch: false,
      lod,
    }
    self.postMessage(resp, {
      transfer: [lod.positions.buffer, lod.mapPositions.buffer, lod.intensities.buffer],
    })
  } catch (err) {
    const resp: PcdWorkerFailure = {
      requestId,
      ok: false,
      error: err instanceof Error ? err.message : 'PCD_PARSE_FAILED',
    }
    self.postMessage(resp)
  }
}
