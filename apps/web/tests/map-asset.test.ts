import { describe, expect, it } from 'vitest'
import { classifyNavAsset, decodePgm, sha256Hex, verifyNavAsset, type PgmRaster } from '@/lib/map-asset'

function p5(width: number, height: number, maxVal: number, pixels: number[]): Uint8Array {
  const header = new TextEncoder().encode(`P5\n${width} ${height}\n${maxVal}\n`)
  const body = maxVal === 255 ? pixels : pixels.map((v) => Math.round((v * 255) / maxVal))
  return new Uint8Array([...header, ...body])
}

function p2(width: number, height: number, maxVal: number, pixels: number[]): Uint8Array {
  return new TextEncoder().encode(`P2\n# comment\n${width} ${height}\n${maxVal}\n${pixels.join(' ')}\n`)
}

describe('classifyNavAsset', () => {
  it('magic 分类：P5/P2/PNG/JPEG/未知', () => {
    expect(classifyNavAsset(new Uint8Array([0x50, 0x35, 1, 2]))).toBe('PGM_P5')
    expect(classifyNavAsset(new Uint8Array([0x50, 0x32, 1, 2]))).toBe('PGM_P2')
    expect(classifyNavAsset(new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a]))).toBe('PNG')
    expect(classifyNavAsset(new Uint8Array([0xff, 0xd8, 0xff, 0xe0]))).toBe('JPEG')
    expect(classifyNavAsset(new Uint8Array([0x00, 0x01]))).toBe('UNKNOWN')
    expect(classifyNavAsset(new Uint8Array(0))).toBe('UNKNOWN')
  })
})

describe('decodePgm P5', () => {
  it('解码 2x3 灰度，row 0 = 顶行', () => {
    const r = decodePgm(p5(2, 3, 255, [0, 255, 128, 64, 200, 1])) as PgmRaster
    expect(r.width).toBe(2)
    expect(r.height).toBe(3)
    expect([...r.pixels]).toEqual([0, 255, 128, 64, 200, 1])
  })

  it('maxval 缩放：maxval=100 的 100 → 255', () => {
    const r = decodePgm(p5(1, 1, 100, [100])) as PgmRaster
    expect(r.pixels[0]).toBe(255)
  })

  it('负例：头部不完整 / 尺寸非法 / maxval 非法 / 体截断', () => {
    expect(() => decodePgm(new TextEncoder().encode('P5\n10\n'))).toThrow('PGM_HEADER_INCOMPLETE')
    expect(() => decodePgm(p5(0, 3, 255, []))).toThrow('PGM_DIMENSIONS_INVALID')
    expect(() => decodePgm(p5(2, 3, 0, []))).toThrow('PGM_MAXVAL_INVALID')
    expect(() => decodePgm(p5(2, 3, 255, [1, 2]))).toThrow('PGM_P5_TRUNCATED')
    expect(() =>
      decodePgm(new Uint8Array([0x50, 0x33, 0x20, 0x31, 0x20, 0x32, 0x20, 0x32, 0x35, 0x35])),
    ).toThrow('NOT_PGM')
  })
})

describe('decodePgm P2', () => {
  it('解码 ASCII 数值（含 # 注释）', () => {
    const r = decodePgm(p2(2, 2, 255, [0, 255, 7, 9])) as PgmRaster
    expect([...r.pixels]).toEqual([0, 255, 7, 9])
  })

  it('负例：数值越界 / 数量不足', () => {
    expect(() => decodePgm(p2(2, 2, 255, [0, 300, 7, 9]))).toThrow('PGM_P2_VALUE_INVALID')
    expect(() => decodePgm(p2(2, 2, 255, [0, 255]))).toThrow('PGM_P2_TRUNCATED')
  })
})

describe('sha256Hex', () => {
  it('已知向量：空串 SHA-256', async () => {
    expect(await sha256Hex(new Uint8Array(0))).toBe(
      'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    )
  })
  it('小数据 hex 长度与格式', async () => {
    const h = await sha256Hex(new TextEncoder().encode('abc'))
    expect(h).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
  })
})

describe('verifyNavAsset（A2 sha 对拍）', () => {
  it('sha 一致 → OK + 格式分类', async () => {
    const bytes = p5(2, 2, 255, [0, 255, 128, 64])
    const digest = (await sha256Hex(bytes))!
    const result = await verifyNavAsset(bytes, digest)
    expect(result).toEqual({ status: 'OK', kind: 'PGM_P5' })
  })
  it('sha 不一致 → CHECKSUM_MISMATCH（fail-closed，绝不渲染）', async () => {
    const bytes = p5(2, 2, 255, [0, 255, 128, 64])
    const result = await verifyNavAsset(bytes, 'deadbeef'.repeat(8))
    expect(result).toEqual({ status: 'CHECKSUM_MISMATCH' })
  })
  it('sha 一致但格式不支持 → UNSUPPORTED', async () => {
    const bytes = new Uint8Array([0x00, 0x01, 0x02, 0x03])
    const digest = (await sha256Hex(bytes))!
    const result = await verifyNavAsset(bytes, digest)
    expect(result).toEqual({ status: 'UNSUPPORTED' })
  })
})
