// HF2-1 DEF-UAT-01 几何对拍（真实浏览器，Playwright）
// 缺陷：SceneEditorView.vue imgBox computed 只读 vp.width 与 grid.value，不读 editor.value；
//       zoomBy/pan 改非响应式 adapter 后 triggerRef(editor)，scr() 有 editor.value 依赖会更新，
//       imgBox 没有 → 底图 <image> 与覆盖层（点位/路线）几何分离。
// 判定：只有 DOM 存在 / 截图 / HTTP200 不算通过。全部几何断言要求最大误差 <= EPS(=1) CSS px。
// 本套件自建场景：生成 YAML+PGM 经 UI 导入（服务端复检），点击放置 >=3 个不共线控制点，
// 读取检查器内世界坐标；底图像素<->屏幕映射由测试端独立重写（不 import 应用代码）。
// 坐标系：所有比较统一在 SVG 用户坐标（=CSS px，本图无 viewBox）内进行。
// 走廊：本版本模板无 SVG 渲染（仅资产树条目），走廊几何对拍记 NOT_APPLICABLE。
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { loginPage } from './helpers/auth'

const EPS = 1 // CSS px
const RES = 0.05 // m/px
const W0 = 400
const H0 = 300
const YAW = 0.3 // 非零 origin yaw（rad）；主矩阵用 yaw=0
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
// image-local pixel -> svg 坐标，仅凭 <image> DOM 属性（x,y,w,h,transform=rotate(a cx cy)）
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
function dist(a: Pt, b: Pt): number {
  return Math.hypot(a.x - b.x, a.y - b.y)
}

// ---------- DOM 读取（视口坐标 → svg 坐标换算） ----------
async function svgBox(page: Page) {
  const b = (await page.locator('[data-testid="se-canvas"] svg').boundingBox())!
  return { x: b.x, y: b.y, w: b.width, h: b.height }
}
async function pointSvg(page: Page, code: string): Promise<Pt> {
  // 测主圆（r=8）的中心 = 点位真实屏幕位置；g 的包围盒中心会被文字标签/朝向线偏移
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
async function worldOf(page: Page, code: string): Promise<Pt> {
  // 点击 circle 上避开朝向线的位置：朝向线沿点位 heading 从圆心伸出 16px，圆心点击可能命中
  // 线的端点描边区（CI 上 INSP-03 因此 45s 超时）。取与朝向线垂直、距圆心 5px 的点（r=8 圆内）。
  // 必须用 locator.click({position})：保留 Playwright 自动滚动（高度变化后点位可能在视口外）
  // 与可点性检查（命中目标必须是被点击元素本身，否则重试失败——不会被遮挡物静默吞掉）。
  const g = page.locator(`g.se-point[data-testid="se-point-${code}"]`)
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
  // 断言确实选中目标点位（点击被任何遮挡物吞掉时立即失败，而不是读到错误坐标）
  await expect(page.locator('[data-testid="se-code"]')).toHaveValue(code)
  return {
    x: Number(await page.locator('[data-testid="se-x"]').inputValue()),
    y: Number(await page.locator('[data-testid="se-y"]').inputValue()),
  }
}

// ---------- PGM + YAML 生成（本测试专用，隔离测试栈） ----------
function makePgm(): Buffer {
  const header = Buffer.from(`P5\n${W0} ${H0}\n255\n`, 'ascii')
  return Buffer.concat([header, Buffer.alloc(W0 * H0, 254)]) // 全 free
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
/** 点击放置点位（带重试：首击可能被 suppressClick 吞掉或赶上组件重建；
 * 仅当按钮显示「新增」时才点击，避免 addKind 已置位时的 toggle 关闭） */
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

/** 点击放置一个点位并等待总数达到 expected（不依赖 app 生成的编码） */
async function placePointAt(page: Page, t: Pt, expected: number): Promise<void> {
  for (let attempt = 0; attempt < 3; attempt++) {
    const btn = page.locator('[data-testid="se-add-INSPECTION"]')
    if ((await btn.innerText()).trim().startsWith('新增')) await btn.click()
    await page.mouse.click(t.x, t.y)
    await page.waitForTimeout(250)
    if ((await page.locator('g.se-point').count()) >= expected) return
  }
  throw new Error(`无法放置点位（期望总数 ${expected}）`)
}

function mkdtempSyncSafe(prefix: string): string {
  const dir = join(tmpdir(), `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1e6)}`)
  mkdirSync(dir, { recursive: true })
  return dir
}

// ---------- 场景搭建 ----------
async function openFreshImportedScene(page: Page, yaw = 0): Promise<{ codes: string[]; yaw: number }> {
  const dir = mkdtempSyncSafe(`firebot-hf2-${yaw}-`)
  const pgm = join(dir, 'nav_parity.pgm')
  const yaml = join(dir, 'nav_parity.yaml')
  writeFileSync(pgm, makePgm())
  writeFileSync(yaml, makeYaml(yaw))
  await page.goto('/maps/editor')
  await page.locator('[data-testid="se-import"]').setInputFiles([yaml, pgm])
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  // 等待导入链的 router.replace 落定（否则组件重建会吞掉随后的点击）
  await page.waitForURL(/\?scene=/, { timeout: 20_000 }).catch(() => {})
  await page.waitForTimeout(500)
  await expect(page.locator('[data-testid="se-add-INSPECTION"]')).toBeEnabled({ timeout: 20_000 })
  // 放置目标从底图包围盒推导，并收敛在图像左侧安全区（col<=0.3）：
  // 800x600 窄视口下检查器 aside 覆盖画布右侧，svg 被宿主裁剪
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
  const codes: string[] = []
  for (const t of targets) {
    const code = `INSP-0${codes.length + 1}`
    await placePoint(page, code, t)
    codes.push(code)
  }
  await page.locator('[data-testid="se-add-route"]').click()
  await expect(page.locator('line.se-route').first()).toBeVisible()
  const worlds: Pt[] = []
  for (const c of codes) worlds.push(await worldOf(page, c))
  const cross =
    (worlds[1].x - worlds[0].x) * (worlds[2].y - worlds[0].y) -
    (worlds[1].y - worlds[0].y) * (worlds[2].x - worlds[0].x)
  expect(Math.abs(cross), '控制点必须不共线').toBeGreaterThan(0.05)
  rmSync(dir, { recursive: true, force: true })
  return { codes, yaw }
}

// ---------- 核心断言：覆盖层与底图一致（RED 关键断言） ----------
async function expectOverlayOnImage(page: Page, codes: string[], yaw: number): Promise<void> {
  const img = await imgAttrs(page)
  for (const code of codes) {
    const w = await worldOf(page, code)
    const px = worldToPixel(w.x, w.y, yaw)
    const expected = imgPixelToSvg(px.x, px.y, img)
    const screen = await pointSvg(page, code)
    expect(dist(screen, expected), `底图与覆盖层错位 ${code}`).toBeLessThanOrEqual(EPS)
  }
  // 路线端点与点位中心一致（路线与点位同为 scr() 覆盖层，内部一致性；svg 坐标）
  const lines = await page.locator('line.se-route').evaluateAll((els) =>
    els.map((e) => ({
      x1: Number(e.getAttribute('x1')),
      y1: Number(e.getAttribute('y1')),
      x2: Number(e.getAttribute('x2')),
      y2: Number(e.getAttribute('y2')),
    })),
  )
  expect(lines.length).toBeGreaterThanOrEqual(2)
  const first = await pointSvg(page, codes[0])
  const last = await pointSvg(page, codes[codes.length - 1])
  expect(dist({ x: lines[0].x1, y: lines[0].y1 }, first), '路线起点偏离点位').toBeLessThanOrEqual(EPS)
  expect(
    dist({ x: lines[lines.length - 1].x2, y: lines[lines.length - 1].y2 }, last),
    '路线终点（方向箭头锚点）偏离点位',
  ).toBeLessThanOrEqual(EPS)
}

// 线性缩放断言：锚点 A 不动，其余点 P' = A + k·(P−A)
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

// 注意：必须使用测试的 request fixture（独立 cookie 罐），与既有 spec 一致；
// page.request 与浏览器共享 cookie 罐，登录探针会污染浏览器会话导致 /login 被重定向。
async function loginOnce(page: Page, request: APIRequestContext): Promise<void> {
  await loginPage(page, request)
}

// ---------- 测试矩阵 ----------
const RESOLUTIONS: [number, number][] = [
  [1280, 720],
  [1920, 1080],
  [800, 600],
]

for (const [w, h] of RESOLUTIONS) {
  test(`几何对拍 ${w}x${h}：按钮/滚轮/拖拽/重置 + 底图一致性`, async ({ page, request }) => {
    await page.setViewportSize({ width: w, height: h })
    await loginOnce(page, request)
    const { codes, yaw } = await openFreshImportedScene(page, 0)
    await page.locator('[data-testid="se-zoom-reset"]').click()
    await expectOverlayOnImage(page, codes, yaw)
    const t0 = await Promise.all(codes.map((c) => pointSvg(page, c)))
    let before = t0

    // 按钮放大（锚=画布中心）
    const canvasCenter = await svgBox(page).then((b) => ({ x: b.w / 2, y: b.h / 2 }))
    await page.locator('[data-testid="se-zoom-in"]').click()
    before = await assertLinearScale(page, codes, before, canvasCenter, 1.25)
    await expectOverlayOnImage(page, codes, yaw)

    // 按钮缩小
    await page.locator('[data-testid="se-zoom-out"]').click()
    before = await assertLinearScale(page, codes, before, canvasCenter, 0.8)
    await expectOverlayOnImage(page, codes, yaw)

    // 滚轮（鼠标锚点 = 控制点 0 当前屏幕位置）
    const anchor = await pointSvg(page, codes[0])
    const box0 = await svgBox(page)
    await page.mouse.move(box0.x + anchor.x, box0.y + anchor.y)
    await page.mouse.wheel(0, -120)
    before = await assertLinearScale(page, codes, before, anchor, 1.2)
    await expectOverlayOnImage(page, codes, yaw)

    // 拖拽平移（所有控制点位移同一向量；svg 单位=CSS px）
    // 起点取宿主（se-canvas）右下角：图外 padding、无 .se-cursor、无工具按钮覆盖
    // （800x600 窄宿主时顶部被工具按钮溢出覆盖、左下角被 .se-cursor 覆盖）
    // 平移起点/路径必须全程落在 svg 背景上：800x600 下顶部被工具按钮溢出覆盖、
    // 左下被 .se-cursor 覆盖（它是 svg 兄弟节点，事件不冒泡，拖动会中断）。
    // 取图下方、光标上方的水平自由条带：y = host.y + host.height - 60。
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

    // 重置回 t0
    await page.locator('[data-testid="se-zoom-reset"]').click()
    const final = await Promise.all(codes.map((c) => pointSvg(page, c)))
    final.forEach((p, i) => expect(dist(p, t0[i]), `reset 未回到 t0 ${codes[i]}`).toBeLessThanOrEqual(EPS))
    await expectOverlayOnImage(page, codes, yaw)
  })
}

test('几何对拍：图层按钮重选后一致性保持', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes, yaw } = await openFreshImportedScene(page, 0)
  await page.locator('[data-testid="se-zoom-in"]').click()
  // 导入草稿无 display_layers → 仅 NAV 图层按钮；点击重选不得破坏几何
  for (const kind of ['NAV', 'OPERATIONAL', 'RAW']) {
    const btn = page.locator(`[data-testid="se-layer-${kind}"]`)
    if (await btn.count()) {
      await btn.first().click()
      await expectOverlayOnImage(page, codes, yaw)
    }
  }
})

test('几何对拍：高度单独变化（ResizeObserver）后一致性保持', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes, yaw } = await openFreshImportedScene(page, 0)
  await page.setViewportSize({ width: 1280, height: 500 })
  await page.waitForTimeout(200)
  await expectOverlayOnImage(page, codes, yaw)
})

test('几何对拍：非零 origin yaw 地图全套（旋转不变量）', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes, yaw } = await openFreshImportedScene(page, YAW)
  expect(yaw).toBeGreaterThan(0)
  await page.locator('[data-testid="se-zoom-reset"]').click()
  await expectOverlayOnImage(page, codes, yaw)
  const before = await Promise.all(codes.map((c) => pointSvg(page, c)))
  await page.locator('[data-testid="se-zoom-in"]').click()
  const after = await Promise.all(codes.map((c) => pointSvg(page, c)))
  // 旋转不变量：缩放前后任意两点屏幕距离之比 = 缩放比（同比例）
  const ratioBefore = dist(before[0], before[2]) / dist(before[0], before[1])
  const ratioAfter = dist(after[0], after[2]) / dist(after[0], after[1])
  expect(Math.abs(ratioAfter - ratioBefore)).toBeLessThanOrEqual(1e-6)
  const zoom = dist(after[0], after[1]) / dist(before[0], before[1])
  expect(Math.abs(zoom - 1.25)).toBeLessThanOrEqual(0.01)
  await expectOverlayOnImage(page, codes, yaw)
})

test('几何对拍：点击逆变换闭环（±1px）', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  await openFreshImportedScene(page, 0)
  await page.locator('[data-testid="se-zoom-in"]').click()
  const box = await svgBox(page)
  const px = box.x + 10
  const py = box.y + 10
  await page.mouse.move(px, py)
  await page.mouse.down()
  await page.mouse.move(px + 37, py + 21, { steps: 3 })
  await page.mouse.up()
  // 点击目标取旧底图（缩放/平移后底图不更新=陈旧位置）左下区：
  // 远离已移动的点位（点位 click.stop 会阻止 svg 的 onCanvasClick 冒泡）
  const img1 = await imgAttrs(page)
  const tLocal = imgPixelToSvg(W0 * 0.35, H0 * 0.9, img1)
  const t = { x: box.x + tLocal.x, y: box.y + tLocal.y }
  // 注意：路由创建也消耗 seq（R-04），故新点位编码不可预测——按数量索引取最新点
  const countBefore = await page.locator('g.se-point').count()
  await placePointAt(page, t, countBefore + 1)
  const newest = await page
    .locator('g.se-point')
    .nth(countBefore)
    .locator('circle')
    .first()
    .evaluate((el) => {
      const rect = (el as SVGGraphicsElement).getBoundingClientRect()
      const b = document.querySelector('[data-testid="se-canvas"] svg')!.getBoundingClientRect()
      return { x: rect.x + rect.width / 2 - b.x, y: rect.y + rect.height / 2 - b.y }
    })
  expect(dist(newest, tLocal), '点击逆变换闭环').toBeLessThanOrEqual(EPS)
})

test('几何对拍：拖动/旋转/撤销/重做后一致性保持', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes, yaw } = await openFreshImportedScene(page, 0)
  await page.locator('[data-testid="se-zoom-in"]').click()
  await expectOverlayOnImage(page, codes, yaw)
  const p0 = await pointSvg(page, codes[0])
  const box = await svgBox(page)
  // 拖动点位
  await page.mouse.move(box.x + p0.x, box.y + p0.y)
  await page.mouse.down()
  await page.mouse.move(box.x + p0.x + 28, box.y + p0.y + 15, { steps: 3 })
  await page.mouse.up()
  const afterDrag = await pointSvg(page, codes[0])
  expect(dist(afterDrag, { x: p0.x + 28, y: p0.y + 15 }), '拖动落点').toBeLessThanOrEqual(2)
  await expectOverlayOnImage(page, codes, yaw)
  // 旋转手柄：yaw 变化、点位中心不动
  await page.locator(`g.se-point[data-testid="se-point-${codes[1]}"] circle`).first().click()
  const handle = page.locator(`circle.se-rotate[data-testid="se-rotate-${codes[1]}"]`)
  const hb = (await handle.boundingBox())!
  const hx = hb.x + hb.width / 2
  const hy = hb.y + hb.height / 2
  const p1before = await pointSvg(page, codes[1])
  await page.mouse.move(hx, hy)
  await page.mouse.down()
  await page.mouse.move(hx - 24, hy + 18, { steps: 3 })
  await page.mouse.up()
  const p1after = await pointSvg(page, codes[1])
  expect(dist(p1before, p1after), '旋转不得移动点位中心').toBeLessThanOrEqual(EPS)
  // 撤销 #1 → 撤销旋转（最后一笔）；点位中心本就不动，验证撤销栈前进
  await page.locator('[data-testid="se-undo"]').click()
  const p1undo = await pointSvg(page, codes[1])
  expect(dist(p1undo, p1before), '撤销旋转后点位中心不动').toBeLessThanOrEqual(EPS)
  // 撤销 #2 → 撤销拖动 → 点位回到拖动前
  await page.locator('[data-testid="se-undo"]').click()
  const undone = await pointSvg(page, codes[0])
  expect(dist(undone, p0), '撤销后回到拖动前位置').toBeLessThanOrEqual(EPS)
  // 重做 #1 → 重做拖动 → 回到拖动后
  await page.locator('[data-testid="se-redo"]').click()
  const redone = await pointSvg(page, codes[0])
  expect(dist(redone, afterDrag), '重做后回到拖动后位置').toBeLessThanOrEqual(EPS)
  await expectOverlayOnImage(page, codes, yaw)
})

test('几何对拍：保存/刷新/重登往返后一致性保持', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await loginOnce(page, request)
  const { codes, yaw } = await openFreshImportedScene(page, 0)
  const sceneId = new URL(page.url()).searchParams.get('scene')
  expect(sceneId).toBeTruthy()
  // 保存草稿（无错误横幅；按钮回到非保存中状态）
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-save"]')).toHaveText('保存草稿', { timeout: 15_000 })
  await expect(page.locator('[data-testid="se-error"]')).toHaveCount(0)
  // 刷新
  await page.reload()
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(500) // 等 ResizeObserver 视口落定
  await expectOverlayOnImage(page, codes, yaw)
  // 重登
  await page.context().clearCookies()
  await loginOnce(page, request)
  await page.goto(`/maps/editor?scene=${sceneId}`)
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(500) // 等 ResizeObserver 视口落定
  await expectOverlayOnImage(page, codes, yaw)
})
