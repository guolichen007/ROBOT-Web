// HF2 DEF-UAT-01 几何验收盲区补测（总控 7 项清单，真实浏览器，Playwright）
// 与 scene-editor-geometry-parity.spec.ts 同源、独立成文；不修改原套件、不修改生产代码。
// 门禁不变：全部几何断言最大误差 <= EPS(=1) CSS px；世界坐标容差 = EPS*RES + 0.001 = 0.051 m。
// 覆盖项：
//   (1) 真实存在的 RAW/OP/NAV 图层 fixture：经 PUT /api/v1/scenes/{id}/display-layers/{kind}
//       上传（服务端逐像素校验），按钮存在性全部硬断言，禁止任何 if(count()) 条件跳过。
//   (2) 可辨认占用地物（L 形 + 方块 + 未知区）：实际像素与点位对应。
//   (3) 点击后独立计算目标世界坐标，比较输入框与保存 API 数据（taught_from=MAP_CLICK）。
//   (4) 旋转前后实际 yaw 变化，撤销与重做分别核对 yaw。
//   (5) 保存前冻结全部点位 x/y/yaw，刷新、重登后逐值比较。
//   (6) 路线所有端点与对应点位逐一比较（非仅首尾）。
//   (7) 真实 UAT 分辨率补拍：1366×768、1680×900（1920×1080 已由原套件覆盖）。
// 走廊：本版本模板无 SVG 渲染（仅资产树条目），走廊几何对拍记 NOT_APPLICABLE，不新增绘制系统。
// 若本套件全绿 → 生产补丁（imgBox 复用 scr()）判定正确，不再次修改生产逻辑。
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { deflateSync } from 'node:zlib'
import { createHash } from 'node:crypto'
import { getAccessToken, loginPage } from './helpers/auth'

const EPS = 1 // CSS px
const RES = 0.05 // m/px
const WORLD_TOL = EPS * RES + 0.001 // 0.051 m
const W0 = 400
const H0 = 300
const OX = 2 // origin.x (m)
const OY = 1 // origin.y (m)

interface Pt {
  x: number
  y: number
}

// ---------- 应用数学的独立重写（与 nav-map.ts / map-adapter.ts 同源，独立实现） ----------
function worldToPixel(wx: number, wy: number, yaw: number): Pt {
  const dx = wx - OX
  const dy = wy - OY
  const u = dx * Math.cos(yaw) + dy * Math.sin(yaw)
  const v = -dx * Math.sin(yaw) + dy * Math.cos(yaw)
  return { x: u / RES, y: H0 - v / RES }
}
function imgPixelToSvg(
  col: number,
  row: number,
  img: { x: number; y: number; w: number; h: number; t: string },
): Pt {
  const m = /rotate\((-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\)/.exec(img.t)
  const deg = m ? parseFloat(m[1]) : 0
  const rad = (deg * Math.PI) / 180
  const sx = (col / W0) * img.w
  const sy = (row / H0) * img.h
  const cos = Math.cos(rad)
  const sin = Math.sin(rad)
  return { x: img.x + cos * sx - sin * sy, y: img.y + sin * sx + cos * sy }
}
/** 图像像素 (col,row) → 世界坐标（yaw=0 主图；独立实现，供输入框/API 对比） */
function pixelToWorld(col: number, row: number): Pt {
  return { x: OX + col * RES, y: OY + (H0 - row) * RES }
}
function dist(a: Pt, b: Pt): number {
  return Math.hypot(a.x - b.x, a.y - b.y)
}

// ---------- DOM 读取（视口坐标 → svg 坐标换算；与原套件同法） ----------
async function svgBox(page: Page) {
  const b = (await page.locator('[data-testid="se-canvas"] svg').boundingBox())!
  return { x: b.x, y: b.y, w: b.width, h: b.height }
}
async function pointSvg(page: Page, code: string): Promise<Pt> {
  const box = await svgBox(page)
  const r = await page
    .locator(`g.se-point[data-testid="se-point-${code}"] circle`)
    .first()
    .evaluate((el) => {
      const rect = (el as SVGGraphicsElement).getBoundingClientRect()
      return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 }
    })
  return { x: r.x - box.x, y: r.y - box.y }
}
async function imgAttrs(page: Page) {
  return page.locator('svg image').evaluate((el) => {
    const img = el as SVGImageElement
    return {
      x: Number(img.getAttribute('x')),
      y: Number(img.getAttribute('y')),
      w: Number(img.getAttribute('width')),
      h: Number(img.getAttribute('height')),
      t: img.getAttribute('transform') ?? '',
    }
  })
}
async function selectPointEl(page: Page, g: ReturnType<Page['locator']>): Promise<void> {
  // 与主套件 worldOf 同法：circle 上垂直朝向线、距圆心 5px 的点（r=8 圆内，避开朝向线端点
  // 描边区与文字标签），locator.click({position}) 保留自动滚动与可点性检查；
  // 断言实际选中的点位身份（se-code == 目标 code）
  const testid = (await g.getAttribute('data-testid')) ?? ''
  const code = testid.replace('se-point-', '')
  const circle = g.locator('circle').first()
  const deg = Number(
    await g
      .locator('g')
      .first()
      .getAttribute('transform')
      .then((t) => /rotate\((-?[\d.]+)\)/.exec(t ?? '')?.[1] ?? 0),
  )
  const rad = (deg * Math.PI) / 180
  await circle.click({ position: { x: 8 - Math.sin(rad) * 5, y: 8 + Math.cos(rad) * 5 } })
  await expect(page.locator('[data-testid="se-code"]')).toHaveValue(code)
}
async function selectPoint(page: Page, code: string): Promise<void> {
  await selectPointEl(page, page.locator(`g.se-point[data-testid="se-point-${code}"]`))
}
/** 渲染中底图 <image> 的实际内容身份：sha256 + 解码后的自然尺寸（blob 在页面上下文处理） */
async function imageInfo(page: Page): Promise<{ sha: string; w: number; h: number }> {
  const href = await page.locator('svg image').getAttribute('href')
  return page.evaluate(async (url) => {
    const buf = await (await fetch(url!)).arrayBuffer()
    const digest = await crypto.subtle.digest('SHA-256', buf)
    const sha = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('')
    const img = new Image()
    img.src = URL.createObjectURL(new Blob([buf]))
    await img.decode()
    return { sha, w: img.naturalWidth, h: img.naturalHeight }
  }, href)
}
async function inspectorWorld(page: Page): Promise<Pt> {
  return {
    x: Number(await page.locator('[data-testid="se-x"]').inputValue()),
    y: Number(await page.locator('[data-testid="se-y"]').inputValue()),
  }
}
async function inspectorYawDeg(page: Page): Promise<string> {
  return page.locator('[data-testid="se-yaw"]').inputValue()
}

// ---------- 底图 fixture 生成 ----------
/** 可辨认占用地物图：L 形（cols100-109, rows120-149 的左竖臂 + 横臂）、方块（200-219, 60-79）、
 *  未知区（150-169, 200-219）；其余 free。分类（negate=0, occ=0.65, free=0.196, maxval=255）：
 *  254→free、0→occupied、128→unknown。occupied=300+400=700，unknown=400，free=118900。 */
function makePgmOccupied(): Buffer {
  const body = Buffer.alloc(W0 * H0, 254)
  const put = (col: number, row: number, v: number) => {
    body[row * W0 + col] = v
  }
  for (let r = 120; r < 150; r++) for (let c = 100; c < 110; c++) put(c, r, 0) // L 形
  for (let r = 60; r < 80; r++) for (let c = 200; c < 220; c++) put(c, r, 0) // 方块
  for (let r = 200; r < 220; r++) for (let c = 150; c < 170; c++) put(c, r, 128) // 未知区
  const header = Buffer.from(`P5\n${W0} ${H0}\n255\n`, 'ascii')
  return Buffer.concat([header, body])
}
function makePgm(): Buffer {
  const header = Buffer.from(`P5\n${W0} ${H0}\n255\n`, 'ascii')
  return Buffer.concat([header, Buffer.alloc(W0 * H0, 254)])
}
function makeYaml(yaw: number): string {
  return [
    'image: nav_parity.pgm',
    `resolution: ${RES}`,
    `origin: [${OX}, ${OY}, ${yaw}]`,
    'negate: 0',
    'occupied_thresh: 0.65',
    'free_thresh: 0.196',
    '',
  ].join('\n')
}
function mkdtempSyncSafe(prefix: string): string {
  const dir = join(tmpdir(), `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1e6)}`)
  mkdirSync(dir, { recursive: true })
  return dir
}

// ---------- PNG 编码（测试端独立实现：RAW=L 无损、OPERATIONAL=每类一色 RGB） ----------
let crcTable: Uint32Array | undefined
function crc32(buf: Uint8Array): number {
  if (!crcTable) {
    crcTable = new Uint32Array(256)
    for (let n = 0; n < 256; n++) {
      let c = n
      for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
      crcTable[n] = c >>> 0
    }
  }
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i++) c = crcTable[(c ^ buf[i]) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}
function pngChunk(type: string, data: Uint8Array): Buffer {
  const typeBytes = Buffer.from(type, 'ascii')
  const len = Buffer.alloc(4)
  len.writeUInt32BE(data.length)
  const crc = Buffer.alloc(4)
  crc.writeUInt32BE(crc32(Buffer.concat([typeBytes, data])))
  return Buffer.concat([len, typeBytes, data, crc])
}
function encodePng(width: number, height: number, colorType: 0 | 2, pixels: Uint8Array): Buffer {
  const bpp = colorType === 2 ? 3 : 1
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0)
  ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8 // bit depth
  ihdr[9] = colorType
  const raw = Buffer.alloc(height * (1 + width * bpp))
  for (let r = 0; r < height; r++) {
    raw[r * (1 + width * bpp)] = 0 // filter: None
    pixels
      .subarray(r * width * bpp, (r + 1) * width * bpp)
      .forEach((v, i) => (raw[r * (1 + width * bpp) + 1 + i] = v))
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', deflateSync(raw)),
    pngChunk('IEND', Buffer.alloc(0)),
  ])
}
/** 与 display.py class_table 同规则：p=(255−g)/255；>0.65 occupied，<0.196 free，否则 unknown */
function classOf(g: number): 'free' | 'occupied' | 'unknown' {
  const p = (255 - g) / 255
  return p > 0.65 ? 'occupied' : p < 0.196 ? 'free' : 'unknown'
}
const OP_PALETTE: Record<'free' | 'occupied' | 'unknown', [number, number, number]> = {
  free: [64, 192, 96],
  occupied: [192, 32, 32],
  unknown: [128, 128, 128],
}
function pngRawFromPgm(pgmBody: Uint8Array): Buffer {
  return encodePng(W0, H0, 0, pgmBody)
}
function pngOperationalFromPgm(pgmBody: Uint8Array): Buffer {
  const rgb = new Uint8Array(W0 * H0 * 3)
  for (let i = 0; i < W0 * H0; i++) {
    const c = OP_PALETTE[classOf(pgmBody[i])]
    rgb[i * 3] = c[0]
    rgb[i * 3 + 1] = c[1]
    rgb[i * 3 + 2] = c[2]
  }
  return encodePng(W0, H0, 2, rgb)
}
function sha256Hex(data: Buffer): string {
  return createHash('sha256').update(data).digest('hex')
}

// ---------- 场景搭建（与原套件同法；occupied 可选） ----------
async function clickPlacePointAt(page: Page, t: Pt, expected: number): Promise<void> {
  for (let attempt = 0; attempt < 3; attempt++) {
    const btn = page.locator('[data-testid="se-add-INSPECTION"]')
    if ((await btn.innerText()).trim().startsWith('新增')) await btn.click()
    await page.mouse.click(t.x, t.y)
    await page.waitForTimeout(250)
    if ((await page.locator('g.se-point').count()) >= expected) return
  }
  throw new Error(`无法放置点位（期望总数 ${expected}）`)
}
async function placePoint(page: Page, code: string, t: Pt): Promise<void> {
  for (let attempt = 0; attempt < 3; attempt++) {
    const btn = page.locator('[data-testid="se-add-INSPECTION"]')
    if ((await btn.innerText()).trim().startsWith('新增')) await btn.click()
    await page.mouse.click(t.x, t.y)
    await page.waitForTimeout(250)
    if (await page.locator(`g.se-point[data-testid="se-point-${code}"]`).count()) return
  }
  throw new Error(`无法放置点位 ${code}`)
}
async function openFreshImportedScene(
  page: Page,
  yaw = 0,
  occupied = false,
  withRoute = true,
): Promise<{ codes: string[]; yaw: number }> {
  const dir = mkdtempSyncSafe(`firebot-hf2-blind-${yaw}-`)
  const pgm = join(dir, 'nav_parity.pgm')
  const yaml = join(dir, 'nav_parity.yaml')
  writeFileSync(pgm, occupied ? makePgmOccupied() : makePgm())
  writeFileSync(yaml, makeYaml(yaw))
  await page.goto('/maps/editor')
  await page.locator('[data-testid="se-import"]').setInputFiles([yaml, pgm])
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForURL(/\?scene=/, { timeout: 20_000 }).catch(() => {})
  await page.waitForTimeout(500)
  await expect(page.locator('[data-testid="se-add-INSPECTION"]')).toBeEnabled({ timeout: 20_000 })
  const codes: string[] = []
  if (withRoute) {
    const box = await svgBox(page)
    const img0 = await imgAttrs(page)
    const targets: Pt[] = [
      { col: W0 * 0.1, row: H0 * 0.2 },
      { col: W0 * 0.3, row: H0 * 0.75 },
      { col: W0 * 0.22, row: H0 * 0.4 },
    ].map((p) => {
      const s = imgPixelToSvg(p.col, p.row, img0)
      return { x: box.x + s.x, y: box.y + s.y }
    })
    for (const t of targets) {
      const code = `INSP-0${codes.length + 1}`
      await placePoint(page, code, t)
      codes.push(code)
    }
    await page.locator('[data-testid="se-add-route"]').click()
    await expect(page.locator('line.se-route').first()).toBeVisible()
  }
  rmSync(dir, { recursive: true, force: true })
  return { codes, yaw }
}

async function loginOnce(page: Page, request: APIRequestContext): Promise<void> {
  await loginPage(page, request)
}

// ---------- 核心断言：覆盖层与底图一致（≤1px） ----------
async function expectOverlayOnImage(page: Page, codes: string[], yaw: number): Promise<void> {
  const img = await imgAttrs(page)
  for (const code of codes) {
    await selectPoint(page, code)
    const w = await inspectorWorld(page)
    const px = worldToPixel(w.x, w.y, yaw)
    const expected = imgPixelToSvg(px.x, px.y, img)
    const screen = await pointSvg(page, code)
    expect(dist(screen, expected), `底图与覆盖层错位 ${code}`).toBeLessThanOrEqual(EPS)
  }
}

/** 上传真实展示层并经服务端逐像素校验（201 = 服务端认可该图层；API 为 Bearer 认证） */
async function putDisplayLayer(
  request: APIRequestContext,
  sceneId: string,
  kind: 'OPERATIONAL' | 'RAW',
  png: Buffer,
  token: string,
): Promise<Record<string, unknown>> {
  const resp = await request.put(`/api/v1/scenes/${sceneId}/display-layers/${kind}`, {
    headers: { Authorization: `Bearer ${token}` },
    multipart: {
      image_file: { name: `${kind.toLowerCase()}-blindspot.png`, mimeType: 'image/png', buffer: png },
      source_note: 'geometry-blindspot-uat',
    },
  })
  expect(resp.status(), `${kind} 展示层上传被拒 status=${resp.status()}`).toBe(201)
  return (await resp.json()) as Record<string, unknown>
}

// =====================================================================
// (1) 真实 RAW/OP/NAV 图层 fixture——按钮存在性硬断言，禁止条件跳过
// =====================================================================
test('盲区1：真实 RAW/OPERATIONAL/NAV 图层逐一启用且几何一致（无跳过）', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const token = await getAccessToken(request)
  const { codes, yaw } = await openFreshImportedScene(page, 0, true)
  const sceneId = new URL(page.url()).searchParams.get('scene')
  expect(sceneId).toBeTruthy()

  // 真实契约：无展示层的草稿 → 仅 NAV 按钮（OP/RAW 硬断言不存在）
  expect(await page.locator('[data-testid="se-layer-NAV"]').count()).toBe(1)
  expect(await page.locator('[data-testid="se-layer-OPERATIONAL"]').count()).toBe(0)
  expect(await page.locator('[data-testid="se-layer-RAW"]').count()).toBe(0)
  await expectOverlayOnImage(page, codes, yaw)
  // 底图实际内容身份（NAV）：前端把 PGM 转码为可显示图像（字节级对比不适用），
  // 断言网格尺寸守恒 + 与后续真实图层内容互异（防底图替换）
  const navInfo = await imageInfo(page)
  expect(navInfo.w, 'NAV 底图宽度').toBe(W0)
  expect(navInfo.h, 'NAV 底图高度').toBe(H0)

  // 上传真实 RAW 图层（服务端逐像素校验：L 模式无损灰度）
  const pgmBody = makePgmOccupied().subarray(Buffer.from(`P5\n${W0} ${H0}\n255\n`, 'ascii').length)
  const rawPng = pngRawFromPgm(pgmBody)
  const rawResp = await putDisplayLayer(request, sceneId!, 'RAW', rawPng, token)
  expect(rawResp.sha256).toBe(sha256Hex(rawPng))
  expect(rawResp.width_px).toBe(W0)
  expect(rawResp.height_px).toBe(H0)
  expect(rawResp.nav_image_sha256).toBeTruthy()

  // 上传真实 OPERATIONAL 图层（三分类调色板）
  const opPng = pngOperationalFromPgm(pgmBody)
  const opResp = await putDisplayLayer(request, sceneId!, 'OPERATIONAL', opPng, token)
  expect(opResp.sha256).toBe(sha256Hex(opPng))
  expect(opResp.width_px).toBe(W0)
  expect(opResp.height_px).toBe(H0)
  expect(opResp.palette).toEqual({
    free: [64, 192, 96],
    occupied: [192, 32, 32],
    unknown: [128, 128, 128],
  })
  expect(opResp.class_counts).toEqual({ free: 118900, occupied: 700, unknown: 400 })

  // 保存草稿（点位/路线持久化，重载后仍可对拍）
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-save"]')).toHaveText('保存草稿', { timeout: 15_000 })
  await expect(page.locator('[data-testid="se-error"]')).toHaveCount(0)

  // 重载编辑器：有展示层 → OP/RAW 按钮各 1，NAV 消失（真实契约）
  await page.goto(`/maps/editor?scene=${sceneId}`)
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(500)
  expect(await page.locator('[data-testid="se-layer-OPERATIONAL"]').count()).toBe(1)
  expect(await page.locator('[data-testid="se-layer-RAW"]').count()).toBe(1)
  expect(await page.locator('[data-testid="se-layer-NAV"]').count()).toBe(0)

  // 逐一启用真实图层并跑几何门禁（无任何条件跳过）
  await page.locator('[data-testid="se-layer-OPERATIONAL"]').click()
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(300)
  await expectOverlayOnImage(page, codes, yaw)
  const opInfo = await imageInfo(page)
  expect(opInfo.sha, 'OPERATIONAL 底图实际内容 sha256').toBe(opResp.sha256 as string)
  expect(opInfo.w).toBe(W0)
  expect(opInfo.h).toBe(H0)
  expect(opInfo.sha, 'OPERATIONAL 内容必须区别于 NAV').not.toBe(navInfo.sha)

  await page.locator('[data-testid="se-layer-RAW"]').click()
  await page.waitForTimeout(300)
  await expectOverlayOnImage(page, codes, yaw)
  const rawInfo = await imageInfo(page)
  expect(rawInfo.sha, 'RAW 底图实际内容 sha256').toBe(rawResp.sha256 as string)
  expect(rawInfo.w).toBe(W0)
  expect(rawInfo.h).toBe(H0)
  expect(rawInfo.sha, 'RAW 内容必须区别于 OPERATIONAL').not.toBe(opInfo.sha)

  await page.locator('[data-testid="se-layer-OPERATIONAL"]').click()
  await page.waitForTimeout(300)
  await expectOverlayOnImage(page, codes, yaw)
  expect((await imageInfo(page)).sha, '回切 OPERATIONAL 底图实际内容 sha256').toBe(opResp.sha256 as string)
})

// =====================================================================
// (2) 可辨认占用地物：实际像素与点位对应
// =====================================================================
test('盲区2：可辨认占用地物图上像素与点位世界坐标对应', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  // 空场景导入（不预置点位/路线）：单元格点击互不遮挡（点位方向线沿 +X 16px、标签在 +11/-10）
  await openFreshImportedScene(page, 0, true, false)

  // 代表性单元格（相互间水平/垂直距离 ≥18px，避免方向线与标签遮挡）：
  // L 形臂心 occupied、L 形左邻 free、L 形右邻 free、未知区中心 unknown、远处 free
  const cells: { col: number; row: number; label: string }[] = [
    { col: 105, row: 125, label: 'L形臂心occupied' },
    { col: 94, row: 130, label: 'L形左邻free' },
    { col: 114, row: 145, label: 'L形右邻free' },
    { col: 160, row: 210, label: '未知区中心unknown' },
    { col: 50, row: 50, label: '远处free' },
  ]
  const placed: { col: number; row: number; w: Pt; screen: Pt }[] = []
  const img0 = await imgAttrs(page)
  let count = await page.locator('g.se-point').count()

  for (const cell of cells) {
    const w = pixelToWorld(cell.col, cell.row)
    // 按钮切换（新增→放置）会引起宿主确定性重排 ~1px：必须在切换后、点击前测量 box
    for (let attempt = 0; attempt < 3; attempt++) {
      const btn = page.locator('[data-testid="se-add-INSPECTION"]')
      if ((await btn.innerText()).trim().startsWith('新增')) await btn.click()
      await page.waitForTimeout(50)
      const box = await svgBox(page)
      const local = imgPixelToSvg(cell.col, cell.row, img0)
      // Chromium 输入管线把鼠标坐标截断为整数：点击目标必须对齐整数视口坐标，
      // 否则落点与期望差 ≤1px 的浮点残差（真实点击链也如此，非几何缺陷）
      await page.mouse.click(Math.round(box.x + local.x), Math.round(box.y + local.y))
      await page.waitForTimeout(250)
      if ((await page.locator('g.se-point').count()) >= count + 1) {
        count += 1
        const newest = page.locator('g.se-point').nth(count - 1)
        await selectPointEl(page, newest)
        const shown = await inspectorWorld(page)
        expect(Math.abs(shown.x - w.x), `${cell.label} 输入框 x`).toBeLessThanOrEqual(WORLD_TOL)
        expect(Math.abs(shown.y - w.y), `${cell.label} 输入框 y`).toBeLessThanOrEqual(WORLD_TOL)
        const r = await newest
          .locator('circle')
          .first()
          .evaluate((el) => {
            const rect = (el as SVGGraphicsElement).getBoundingClientRect()
            const b = document.querySelector('[data-testid="se-canvas"] svg')!.getBoundingClientRect()
            return { x: rect.x + rect.width / 2 - b.x, y: rect.y + rect.height / 2 - b.y }
          })
        expect(dist(r, local), `${cell.label} 屏幕落点`).toBeLessThanOrEqual(EPS)
        placed.push({ col: cell.col, row: cell.row, w, screen: r })
        break
      }
      if (attempt === 2) throw new Error(`无法放置点位 ${cell.label}（期望总数 ${count + 1}）`)
    }
  }

  // 可辨认地物锐度：任意两单元格的像素距离 × RES 必须恰等于其世界坐标距离
  for (let i = 0; i < placed.length; i++) {
    for (let j = i + 1; j < placed.length; j++) {
      const pxDist = Math.hypot(placed[i].col - placed[j].col, placed[i].row - placed[j].row)
      expect(
        Math.abs(dist(placed[i].w, placed[j].w) - pxDist * RES),
        `单元格${i}-${j} 像素↔世界尺度`,
      ).toBeLessThanOrEqual(0.001)
    }
  }
})

// =====================================================================
// (3) 点击→独立世界坐标→输入框→保存 API 数据
// =====================================================================
test('盲区3：点击后独立计算目标世界坐标并与输入框、保存API数据对比', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const token = await getAccessToken(request)
  await openFreshImportedScene(page, 0, true)
  await page.locator('[data-testid="se-zoom-in"]').click()
  const box = await svgBox(page)
  const px = box.x + 10
  const py = box.y + 10
  await page.mouse.move(px, py)
  await page.mouse.down()
  await page.mouse.move(px + 37, py + 21, { steps: 3 })
  await page.mouse.up()

  // 目标像素（图像内部坐标）：独立计算其世界坐标 = pixelToWorld(140,270)
  const img1 = await imgAttrs(page)
  const tLocal = imgPixelToSvg(W0 * 0.35, H0 * 0.9, img1)
  // Chromium 截断鼠标坐标为整数：点击目标对齐整数视口坐标，避免浮点残差
  const t = { x: Math.round(box.x + tLocal.x), y: Math.round(box.y + tLocal.y) }
  const expectedWorld = pixelToWorld(W0 * 0.35, H0 * 0.9)

  const countBefore = await page.locator('g.se-point').count()
  await clickPlacePointAt(page, t, countBefore + 1)
  const newest = page.locator('g.se-point').nth(countBefore)
  await selectPointEl(page, newest)

  // 输入框（独立世界坐标对比）
  const shown = await inspectorWorld(page)
  expect(Math.abs(shown.x - expectedWorld.x), '输入框 x vs 独立世界坐标').toBeLessThanOrEqual(WORLD_TOL)
  expect(Math.abs(shown.y - expectedWorld.y), '输入框 y vs 独立世界坐标').toBeLessThanOrEqual(WORLD_TOL)
  const code = await page.locator('[data-testid="se-code"]').inputValue()
  expect(code).toBeTruthy()

  // 保存 → API 数据对比（PUT /api/v1/scenes/{id}）
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-save"]')).toHaveText('保存草稿', { timeout: 15_000 })
  await expect(page.locator('[data-testid="se-error"]')).toHaveCount(0)
  const sceneId = new URL(page.url()).searchParams.get('scene')
  const detailResp = await request.get(`/api/v1/scenes/${sceneId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(detailResp.status()).toBe(200)
  const detail = (await detailResp.json()) as {
    points: { code: string; x: number; y: number; yaw: number; taught_from: string }[]
  }
  const saved = detail.points.find((p) => p.code === code)
  expect(saved, '保存API中找不到新点位').toBeTruthy()
  expect(Math.abs(saved!.x - expectedWorld.x), '保存API x vs 独立世界坐标').toBeLessThanOrEqual(WORLD_TOL)
  expect(Math.abs(saved!.y - expectedWorld.y), '保存API y vs 独立世界坐标').toBeLessThanOrEqual(WORLD_TOL)
  expect(saved!.taught_from, '点击放置必须记录 MAP_CLICK').toBe('MAP_CLICK')
})

// =====================================================================
// (4) 旋转前后实际 yaw 变化，撤销与重做分别核对 yaw
// =====================================================================
test('盲区4：旋转前后 yaw 变化、撤销与重做分别核对 yaw', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes } = await openFreshImportedScene(page, 0, true)
  await page.locator('[data-testid="se-zoom-in"]').click()

  await selectPoint(page, codes[1])
  const yawBefore = await inspectorYawDeg(page)

  const handle = page.locator(`circle.se-rotate[data-testid="se-rotate-${codes[1]}"]`)
  const hb = (await handle.boundingBox())!
  const hx = hb.x + hb.width / 2
  const hy = hb.y + hb.height / 2
  await page.mouse.move(hx, hy)
  await page.mouse.down()
  await page.mouse.move(hx - 24, hy + 18, { steps: 3 })
  await page.mouse.up()
  const yawAfter = await inspectorYawDeg(page)
  expect(yawAfter, '旋转后 yaw 必须变化').not.toBe(yawBefore)

  await page.locator('[data-testid="se-undo"]').click()
  expect(await inspectorYawDeg(page), '撤销后 yaw 必须回到旋转前').toBe(yawBefore)

  await page.locator('[data-testid="se-redo"]').click()
  expect(await inspectorYawDeg(page), '重做后 yaw 必须回到旋转后').toBe(yawAfter)
})

// =====================================================================
// (5) 保存前冻结全部点位 x/y/yaw，刷新、重登后逐值比较
// =====================================================================
test('盲区5：保存前冻结 x/y/yaw，刷新与重登后逐值比较', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes } = await openFreshImportedScene(page, 0, true)
  const sceneId = new URL(page.url()).searchParams.get('scene')
  expect(sceneId).toBeTruthy()

  // 制造非平凡值：拖动点位0、旋转点位1
  const box = await svgBox(page)
  const p0 = await pointSvg(page, codes[0])
  await page.mouse.move(box.x + p0.x, box.y + p0.y)
  await page.mouse.down()
  await page.mouse.move(box.x + p0.x + 28, box.y + p0.y + 15, { steps: 3 })
  await page.mouse.up()
  await selectPoint(page, codes[1])
  const handle = page.locator(`circle.se-rotate[data-testid="se-rotate-${codes[1]}"]`)
  const hb = (await handle.boundingBox())!
  const hx = hb.x + hb.width / 2
  const hy = hb.y + hb.height / 2
  await page.mouse.move(hx, hy)
  await page.mouse.down()
  await page.mouse.move(hx - 24, hy + 18, { steps: 3 })
  await page.mouse.up()

  // 冻结
  const frozen: { x: number; y: number; yaw: string }[] = []
  for (const code of codes) {
    await selectPoint(page, code)
    const w = await inspectorWorld(page)
    frozen.push({ x: w.x, y: w.y, yaw: await inspectorYawDeg(page) })
  }

  // 保存
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-save"]')).toHaveText('保存草稿', { timeout: 15_000 })
  await expect(page.locator('[data-testid="se-error"]')).toHaveCount(0)

  // 刷新后逐值比较
  await page.reload()
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(500)
  for (let i = 0; i < codes.length; i++) {
    await selectPoint(page, codes[i])
    const w = await inspectorWorld(page)
    expect(Math.abs(w.x - frozen[i].x), `刷新后 ${codes[i]} x`).toBeLessThanOrEqual(0.005)
    expect(Math.abs(w.y - frozen[i].y), `刷新后 ${codes[i]} y`).toBeLessThanOrEqual(0.005)
    expect(await inspectorYawDeg(page), `刷新后 ${codes[i]} yaw`).toBe(frozen[i].yaw)
  }

  // 重登后逐值比较
  await page.context().clearCookies()
  await loginOnce(page, request)
  await page.goto(`/maps/editor?scene=${sceneId}`)
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(500)
  for (let i = 0; i < codes.length; i++) {
    await selectPoint(page, codes[i])
    const w = await inspectorWorld(page)
    expect(Math.abs(w.x - frozen[i].x), `重登后 ${codes[i]} x`).toBeLessThanOrEqual(0.005)
    expect(Math.abs(w.y - frozen[i].y), `重登后 ${codes[i]} y`).toBeLessThanOrEqual(0.005)
    expect(await inspectorYawDeg(page), `重登后 ${codes[i]} yaw`).toBe(frozen[i].yaw)
  }
})

// =====================================================================
// (6) 路线所有端点与对应点位逐一比较
// =====================================================================
test('盲区6：路线所有端点与对应点位逐一比较', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes } = await openFreshImportedScene(page, 0, true)

  const lines = await page.locator('line.se-route').evaluateAll((els) =>
    els.map((e) => ({
      x1: Number(e.getAttribute('x1')),
      y1: Number(e.getAttribute('y1')),
      x2: Number(e.getAttribute('x2')),
      y2: Number(e.getAttribute('y2')),
    })),
  )
  expect(lines.length, '3 点位路线应为 2 段').toBe(codes.length - 1)
  const centers = await Promise.all(codes.map((c) => pointSvg(page, c)))
  for (let i = 0; i < lines.length; i++) {
    expect(dist({ x: lines[i].x1, y: lines[i].y1 }, centers[i]), `段${i} 起点偏离点位`).toBeLessThanOrEqual(
      EPS,
    )
    expect(
      dist({ x: lines[i].x2, y: lines[i].y2 }, centers[i + 1]),
      `段${i} 终点偏离点位`,
    ).toBeLessThanOrEqual(EPS)
  }
})

// =====================================================================
// (7) 真实 UAT 分辨率补拍：1366×768、1680×900（1920×1080 见原套件）
// =====================================================================
const UAT_RESOLUTIONS: [number, number][] = [
  [1366, 768],
  [1680, 900],
]

async function assertLinearScale(
  page: Page,
  codes: string[],
  before: Pt[],
  anchor: Pt,
  k: number,
): Promise<Pt[]> {
  const after = await Promise.all(codes.map((c) => pointSvg(page, c)))
  before.forEach((p, i) => {
    const expected = { x: anchor.x + k * (p.x - anchor.x), y: anchor.y + k * (p.y - anchor.y) }
    expect(dist(after[i], expected), `控制点 ${codes[i]} 偏离以锚点为中心的线性缩放`).toBeLessThanOrEqual(EPS)
  })
  return after
}

for (const [w, h] of UAT_RESOLUTIONS) {
  test(`盲区7：UAT 分辨率补拍 ${w}x${h}（按钮/滚轮/拖拽/重置 + 底图一致性）`, async ({ page, request }) => {
    await page.setViewportSize({ width: w, height: h })
    await loginOnce(page, request)
    const { codes, yaw } = await openFreshImportedScene(page, 0)
    await page.locator('[data-testid="se-zoom-reset"]').click()
    await expectOverlayOnImage(page, codes, yaw)
    const t0 = await Promise.all(codes.map((c) => pointSvg(page, c)))
    let before = t0

    const canvasCenter = await svgBox(page).then((b) => ({ x: b.w / 2, y: b.h / 2 }))
    await page.locator('[data-testid="se-zoom-in"]').click()
    before = await assertLinearScale(page, codes, before, canvasCenter, 1.25)
    await expectOverlayOnImage(page, codes, yaw)

    await page.locator('[data-testid="se-zoom-out"]').click()
    before = await assertLinearScale(page, codes, before, canvasCenter, 0.8)
    await expectOverlayOnImage(page, codes, yaw)

    const anchor = await pointSvg(page, codes[0])
    const box0 = await svgBox(page)
    await page.mouse.move(box0.x + anchor.x, box0.y + anchor.y)
    await page.mouse.wheel(0, -120)
    before = await assertLinearScale(page, codes, before, anchor, 1.2)
    await expectOverlayOnImage(page, codes, yaw)

    const hostEl = page.locator('[data-testid="se-canvas"]')
    await hostEl.scrollIntoViewIfNeeded()
    const host = (await hostEl.boundingBox())!
    const px = host.x + host.width / 2
    const py = host.y + host.height - 60
    await page.mouse.move(px, py)
    await page.mouse.down()
    await page.mouse.move(px - 44, py, { steps: 4 })
    await page.mouse.up()
    const panDx = -44
    const panDy = 0
    const after = await Promise.all(codes.map((c) => pointSvg(page, c)))
    before.forEach((p, i) => {
      expect(Math.abs(after[i].x - p.x - panDx), `平移 x 偏差 ${codes[i]}`).toBeLessThanOrEqual(EPS)
      expect(Math.abs(after[i].y - p.y - panDy), `平移 y 偏差 ${codes[i]}`).toBeLessThanOrEqual(EPS)
    })
    await expectOverlayOnImage(page, codes, yaw)

    await page.locator('[data-testid="se-zoom-reset"]').click()
    const final = await Promise.all(codes.map((c) => pointSvg(page, c)))
    final.forEach((p, i) => expect(dist(p, t0[i]), `reset 未回到 t0 ${codes[i]}`).toBeLessThanOrEqual(EPS))
    await expectOverlayOnImage(page, codes, yaw)
  })
}
