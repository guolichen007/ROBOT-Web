/**
 * Firebot R002 MAP-HOME-DIGITAL-TWIN PHASE 5 (POC-06) — Identity-safe PoseBuffer & damped FOLLOW.
 *
 * Pure display-only interpolation:
 *  - Rejects time regression (tsMs < last tsMs)
 *  - Resets immediately on any identity change (vehicle_id, boot_id, map_version, mapping_session_id, frame_id)
 *  - Linear x/y interpolation + shortest-angle yaw interpolation
 *  - Never mutates server Pose; clamps cleanly at latest sample (no long extrapolation)
 *  - North-up FOLLOW damping: alpha = 1 - exp(-dt / tau), vehicle slightly below viewport center
 */

import type { UV, ViewBox } from '@/lib/scene-view'

export interface PoseBufferIdentity {
  vehicle_id: string | null
  boot_id: string | null
  map_version: string | null
  mapping_session_id: string | null
  frame_id: string | null
}

export interface PoseBufferSample {
  x: number
  y: number
  yaw: number
  tsMs: number
}

export interface InterpolatedPose {
  x: number
  y: number
  yaw: number
  tsMs: number
}

export function poseIdentityKey(id: PoseBufferIdentity): string {
  return [
    id.vehicle_id ?? '',
    id.boot_id ?? '',
    id.map_version ?? '',
    id.mapping_session_id ?? '',
    id.frame_id ?? '',
  ].join('|')
}

export function normalizeAngleRad(rad: number): number {
  let a = ((rad + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI
  if (a <= -Math.PI) a += 2 * Math.PI
  return a
}

export function lerpAngleShortest(fromRad: number, toRad: number, t: number): number {
  const clamped = Math.max(0, Math.min(1, t))
  const diff = normalizeAngleRad(toRad - fromRad)
  return normalizeAngleRad(fromRad + diff * clamped)
}

export class PoseBuffer {
  private identityKey = ''
  private samples: PoseBufferSample[] = []
  private readonly maxSamples: number

  constructor(maxSamples = 32) {
    this.maxSamples = Math.max(2, maxSamples)
  }

  get length(): number {
    return this.samples.length
  }

  get currentIdentityKey(): string {
    return this.identityKey
  }

  reset(): void {
    this.identityKey = ''
    this.samples = []
  }

  /**
   * Push a verified sample. Returns true if accepted, false if rejected (non-finite or time regression).
   * Identity mismatch resets the buffer cleanly before storing the new sample.
   */
  push(identity: PoseBufferIdentity, sample: PoseBufferSample): boolean {
    if (
      !Number.isFinite(sample.x) ||
      !Number.isFinite(sample.y) ||
      !Number.isFinite(sample.yaw) ||
      !Number.isFinite(sample.tsMs)
    ) {
      return false
    }
    const key = poseIdentityKey(identity)
    if (this.identityKey !== key) {
      this.identityKey = key
      this.samples = [{ ...sample, yaw: normalizeAngleRad(sample.yaw) }]
      return true
    }
    const last = this.samples[this.samples.length - 1]
    if (last) {
      if (sample.tsMs < last.tsMs) {
        // Reject time regression strictly
        return false
      }
      if (sample.tsMs === last.tsMs) {
        // Update same-timestamp sample in place
        this.samples[this.samples.length - 1] = { ...sample, yaw: normalizeAngleRad(sample.yaw) }
        return true
      }
    }
    this.samples.push({ ...sample, yaw: normalizeAngleRad(sample.yaw) })
    if (this.samples.length > this.maxSamples) {
      this.samples.splice(0, this.samples.length - this.maxSamples)
    }
    return true
  }

  /**
   * Sample display pose at `renderTsMs` (with optional small interpolation lag `delayMs`).
   * Never extrapolates beyond the newest received sample.
   */
  sampleAt(renderTsMs: number, delayMs = 120): InterpolatedPose | null {
    if (this.samples.length === 0) return null
    if (this.samples.length === 1) return { ...this.samples[0] }

    const targetTs = renderTsMs - Math.max(0, delayMs)
    const first = this.samples[0]
    const last = this.samples[this.samples.length - 1]

    if (targetTs <= first.tsMs) return { ...first }
    if (targetTs >= last.tsMs) return { ...last }

    for (let i = 0; i < this.samples.length - 1; i++) {
      const a = this.samples[i]
      const b = this.samples[i + 1]
      if (targetTs >= a.tsMs && targetTs <= b.tsMs) {
        const span = b.tsMs - a.tsMs
        const t = span > 0 ? (targetTs - a.tsMs) / span : 1
        return {
          x: a.x + (b.x - a.x) * t,
          y: a.y + (b.y - a.y) * t,
          yaw: lerpAngleShortest(a.yaw, b.yaw, t),
          tsMs: targetTs,
        }
      }
    }
    return { ...last }
  }
}

/**
 * North-up FOLLOW camera damping: `alpha = 1 - exp(-dt / tau)`.
 * Places vehicle horizontally centered and slightly below vertical center (`0.5 + verticalBias`,
 * default 58% from top so forward space is open).
 */
export function dampFollowViewBox(
  currentVb: ViewBox,
  targetUv: UV,
  dtSec: number,
  tauSec = 0.22,
  verticalBias = 0.08,
): ViewBox {
  const safeDt = Math.max(0, Math.min(0.25, dtSec))
  const safeTau = Math.max(0.02, tauSec)
  const alpha = 1 - Math.exp(-safeDt / safeTau)
  const targetX = targetUv.u - currentVb.w * 0.5
  const targetY = targetUv.v - currentVb.h * (0.5 + verticalBias)
  return {
    x: currentVb.x + (targetX - currentVb.x) * alpha,
    y: currentVb.y + (targetY - currentVb.y) * alpha,
    w: currentVb.w,
    h: currentVb.h,
  }
}
