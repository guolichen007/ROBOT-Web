import { describe, expect, it } from 'vitest'
import {
  encodePcmToWav16k,
  encodePcmToWav16kBuffer,
  resampleMonoLinear,
  TARGET_SAMPLE_RATE,
} from '@/lib/audioWav'

describe('audioWav 16kHz PCM encoder', () => {
  it('resamples 48kHz mono PCM to 16kHz and emits a valid RIFF/WAVE header', () => {
    const sampleRate = 48_000
    const seconds = 0.5
    const samples = new Float32Array(sampleRate * seconds)
    for (let i = 0; i < samples.length; i += 1) {
      samples[i] = Math.sin((2 * Math.PI * 440 * i) / sampleRate) * 0.5
    }

    const chunks = [samples.subarray(0, 12_000), samples.subarray(12_000)]
    const blob = encodePcmToWav16k(chunks, sampleRate)
    expect(blob.type).toBe('audio/wav')

    const buf = encodePcmToWav16kBuffer(chunks, sampleRate)
    const view = new DataView(buf)
    const magic = String.fromCharCode(view.getUint8(0), view.getUint8(1), view.getUint8(2), view.getUint8(3))
    const wave = String.fromCharCode(view.getUint8(8), view.getUint8(9), view.getUint8(10), view.getUint8(11))
    expect(magic).toBe('RIFF')
    expect(wave).toBe('WAVE')
    expect(view.getUint16(20, true)).toBe(1) // PCM
    expect(view.getUint16(22, true)).toBe(1) // Mono
    expect(view.getUint32(24, true)).toBe(TARGET_SAMPLE_RATE)
    expect(view.getUint16(34, true)).toBe(16) // 16-bit
    expect(view.getUint32(40, true)).toBe(TARGET_SAMPLE_RATE * seconds * 2)
    expect(buf.byteLength).toBe(44 + TARGET_SAMPLE_RATE * seconds * 2)
  })

  it('handles empty input gracefully', () => {
    expect(resampleMonoLinear(new Float32Array(0), 48_000).length).toBe(0)
  })
})
