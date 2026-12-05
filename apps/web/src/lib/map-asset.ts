/**
 * A2 地图资产纯函数：导航图 RAW 后备的字节级处理。
 * - PGM P2/P5 解码（含 maxval 缩放、# 注释、负例 fail-closed）；
 * - PNG/JPEG 直通分类；
 * - SHA-256 对拍（客户端校验，crypto.subtle 不可用时 fail-closed）。
 * 输入原文件字节只读，绝不覆盖。
 */

export type NavAssetKind = 'PGM_P5' | 'PGM_P2' | 'PNG' | 'JPEG' | 'UNKNOWN'

export interface PgmRaster {
  kind: 'PGM_P5' | 'PGM_P2'
  width: number
  height: number
  /** 0..255 灰度，行优先（row 0 = 图像顶行） */
  pixels: Uint8ClampedArray
}

const PNG_MAGIC = [0x89, 0x50, 0x4e, 0x47]
const JPEG_MAGIC = [0xff, 0xd8]

export function classifyNavAsset(bytes: Uint8Array): NavAssetKind {
  if (!bytes || bytes.length < 2) return 'UNKNOWN'
  const s = String.fromCharCode(bytes[0], bytes[1])
  if (s === 'P5') return 'PGM_P5'
  if (s === 'P2') return 'PGM_P2'
  if (PNG_MAGIC.every((v, i) => bytes[i] === v)) return 'PNG'
  if (JPEG_MAGIC.every((v, i) => bytes[i] === v)) return 'JPEG'
  return 'UNKNOWN'
}

/** 解析 PGM 头部 token（跳过 # 注释；P5 二进制体之后的字节不再经过此函数） */
function parseHeaderTokens(bytes: Uint8Array): { tokens: string[]; bodyOffset: number } {
  const text = new TextDecoder('latin1').decode(bytes)
  const tokens: string[] = []
  let i = 0
  const n = text.length
  while (tokens.length < 4 && i < n) {
    // 跳过空白
    while (i < n && /\s/.test(text[i])) i += 1
    if (i >= n) break
    if (text[i] === '#') {
      while (i < n && text[i] !== '\n') i += 1
      continue
    }
    let j = i
    while (j < n && !/\s/.test(text[j])) j += 1
    tokens.push(text.slice(i, j))
    i = j
  }
  return { tokens, bodyOffset: i }
}

export function decodePgm(bytes: Uint8Array): PgmRaster {
  const kind = classifyNavAsset(bytes)
  if (kind !== 'PGM_P5' && kind !== 'PGM_P2') throw new Error('NOT_PGM')
  const { tokens, bodyOffset } = parseHeaderTokens(bytes)
  if (tokens.length < 4) throw new Error('PGM_HEADER_INCOMPLETE')
  const [, wStr, hStr, maxStr] = tokens
  const width = Number(wStr)
  const height = Number(hStr)
  const maxVal = Number(maxStr)
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1) {
    throw new Error('PGM_DIMENSIONS_INVALID')
  }
  if (!Number.isFinite(maxVal) || maxVal < 1 || maxVal > 65535) throw new Error('PGM_MAXVAL_INVALID')
  const count = width * height
  const pixels = new Uint8ClampedArray(count)
  if (kind === 'PGM_P5') {
    // 二进制体：紧接头部 token 后的一个空白分隔符
    if (bodyOffset >= bytes.length || !/\s/.test(String.fromCharCode(bytes[bodyOffset]))) {
      throw new Error('PGM_P5_BODY_OFFSET_INVALID')
    }
    const start = bodyOffset + 1
    if (bytes.length - start < count) throw new Error('PGM_P5_TRUNCATED')
    const scale = maxVal === 255 ? 1 : 255 / maxVal
    for (let i = 0; i < count; i += 1) {
      pixels[i] = maxVal === 255 ? bytes[start + i] : Math.round(bytes[start + i] * scale)
    }
    return { kind, width, height, pixels }
  }
  // P2：ASCII 数值，token 5 起
  const text = new TextDecoder('latin1').decode(bytes)
  const values: number[] = []
  let i = bodyOffset
  const n = text.length
  while (values.length < count && i < n) {
    while (i < n && /\s/.test(text[i])) i += 1
    if (i >= n) break
    if (text[i] === '#') {
      while (i < n && text[i] !== '\n') i += 1
      continue
    }
    let j = i
    while (j < n && !/\s/.test(text[j])) j += 1
    const v = Number(text.slice(i, j))
    if (!Number.isFinite(v) || v < 0 || v > maxVal) throw new Error('PGM_P2_VALUE_INVALID')
    values.push(v)
    i = j
  }
  if (values.length < count) throw new Error('PGM_P2_TRUNCATED')
  const scale = maxVal === 255 ? 1 : 255 / maxVal
  for (let k = 0; k < count; k += 1) pixels[k] = maxVal === 255 ? values[k] : Math.round(values[k] * scale)
  return { kind, width, height, pixels }
}

/** SHA-256 hex（crypto.subtle 不可用或失败 → null，调用方 fail-closed） */
export async function sha256Hex(bytes: Uint8Array): Promise<string | null> {
  try {
    if (!globalThis.crypto?.subtle) return null
    const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes as BufferSource)
    return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('')
  } catch {
    return null
  }
}

export type AssetVerifyResult =
  | { status: 'OK'; kind: 'PGM_P5' | 'PGM_P2' | 'PNG' | 'JPEG' }
  | { status: 'CHECKSUM_MISMATCH' | 'UNSUPPORTED' }

/** 导航资产校验：sha 对拍 + 格式分类（原始字节只读） */
export async function verifyNavAsset(
  bytes: Uint8Array,
  declaredSha: string,
): Promise<AssetVerifyResult> {
  const digest = await sha256Hex(bytes)
  if (!digest || digest !== declaredSha) return { status: 'CHECKSUM_MISMATCH' }
  const kind = classifyNavAsset(bytes)
  if (kind === 'UNKNOWN') return { status: 'UNSUPPORTED' }
  return { status: 'OK', kind }
}

/** PGM 栅格 → PNG Blob（浏览器 canvas；失败返回 null，调用方 fail-closed） */
export function rasterizePgm(raster: PgmRaster): Promise<Blob | null> {
  try {
    const canvas = document.createElement('canvas')
    canvas.width = raster.width
    canvas.height = raster.height
    const ctx = canvas.getContext('2d')
    if (!ctx) return Promise.resolve(null)
    const img = ctx.createImageData(raster.width, raster.height)
    const data = img.data
    const px = raster.pixels
    for (let i = 0; i < px.length; i += 1) {
      const v = px[i]
      data[i * 4] = v
      data[i * 4 + 1] = v
      data[i * 4 + 2] = v
      data[i * 4 + 3] = 255
    }
    ctx.putImageData(img, 0, 0)
    return new Promise((resolve) => canvas.toBlob((b) => resolve(b), 'image/png'))
  } catch {
    return Promise.resolve(null)
  }
}
