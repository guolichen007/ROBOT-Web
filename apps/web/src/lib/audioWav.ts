/**
 * Encode raw mono Float32 PCM chunks into a compact 16 kHz, 16-bit signed PCM WAV Blob.
 * Used by OperatorWorkstation PTT voice recording so any USB microphone works across
 * Chrome / Edge / Firefox in Mainland China without browser-vendor cloud STT dependencies.
 */

export const TARGET_SAMPLE_RATE = 16_000

export function mergeFloat32Chunks(chunks: Float32Array[]): Float32Array {
  let total = 0
  for (const chunk of chunks) total += chunk.length
  const out = new Float32Array(total)
  let offset = 0
  for (const chunk of chunks) {
    out.set(chunk, offset)
    offset += chunk.length
  }
  return out
}

export function resampleMonoLinear(
  samples: Float32Array,
  inputSampleRate: number,
  targetSampleRate = TARGET_SAMPLE_RATE,
): Float32Array {
  if (samples.length === 0 || !Number.isFinite(inputSampleRate) || inputSampleRate <= 0) {
    return new Float32Array(0)
  }
  if (Math.round(inputSampleRate) === targetSampleRate) {
    return samples
  }
  const ratio = inputSampleRate / targetSampleRate
  const outLength = Math.max(1, Math.round(samples.length / ratio))
  const out = new Float32Array(outLength)
  for (let i = 0; i < outLength; i += 1) {
    const srcIdx = i * ratio
    const lo = Math.floor(srcIdx)
    const hi = Math.min(lo + 1, samples.length - 1)
    const frac = srcIdx - lo
    out[i] = samples[lo] * (1 - frac) + samples[hi] * frac
  }
  return out
}

export function encodePcmToWav16kBuffer(chunks: Float32Array[], inputSampleRate: number): ArrayBuffer {
  const merged = mergeFloat32Chunks(chunks)
  const resampled = resampleMonoLinear(merged, inputSampleRate, TARGET_SAMPLE_RATE)
  const numSamples = resampled.length
  const dataBytes = numSamples * 2
  const buffer = new ArrayBuffer(44 + dataBytes)
  const view = new DataView(buffer)

  const writeAscii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i += 1) {
      view.setUint8(offset + i, text.charCodeAt(i))
    }
  }

  writeAscii(0, 'RIFF')
  view.setUint32(4, 36 + dataBytes, true)
  writeAscii(8, 'WAVE')
  writeAscii(12, 'fmt ')
  view.setUint32(16, 16, true) // PCM fmt chunk size
  view.setUint16(20, 1, true) // AudioFormat = PCM
  view.setUint16(22, 1, true) // NumChannels = 1 (mono)
  view.setUint32(24, TARGET_SAMPLE_RATE, true) // SampleRate
  view.setUint32(28, TARGET_SAMPLE_RATE * 2, true) // ByteRate
  view.setUint16(32, 2, true) // BlockAlign
  view.setUint16(34, 16, true) // BitsPerSample
  writeAscii(36, 'data')
  view.setUint32(40, dataBytes, true)

  let offset = 44
  for (let i = 0; i < numSamples; i += 1) {
    const clamped = Math.max(-1, Math.min(1, resampled[i]))
    const int16 = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff)
    view.setInt16(offset, int16, true)
    offset += 2
  }

  return buffer
}

export function encodePcmToWav16k(chunks: Float32Array[], inputSampleRate: number): Blob {
  return new Blob([encodePcmToWav16kBuffer(chunks, inputSampleRate)], { type: 'audio/wav' })
}
