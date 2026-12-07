/**
 * R002-R11 B1｜定位点 CRUD 全链路（真实浏览器 + 隔离后端，1920×1080）：
 * 点击添加 → 拖动（一次撤销事务）→ 属性精确编辑 → NaN/Infinity 拒绝 →
 * 越界拒绝（不 clamp）→ 引用删除负例 → 列表搜索/选中平移 → 保存 → 重载一致 →
 * 缩放/平移不改变世界坐标 → DRAFT 保持（未触发发布）。禁止 force 点击。
 */
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { mkdirSync, writeFileSync } from 'node:fs'
import { getAccessToken, loginPage } from './helpers/auth'

const RES = 0.05
const W0 = 400
const H0 = 300
// 世界范围：x ∈ [-10, 10)，y ∈ [-5, 5)

function pgmBytes(): Buffer {
  const header = `P5\n# b1 editor e2e\n${W0} ${H0}\n255\n`
  const buf = Buffer.alloc(header.length + W0 * H0, 254)
  buf.write(header)
  return buf
}

function yamlBytes(): Buffer {
  return Buffer.from(
    `image: b1_editor.pgm\nresolution: ${RES}\norigin: [-10.0, -5.0, 0.0]\n` +
      'negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n',
  )
}

async function importMap(page: Page): Promise<void> {
  const dir = join(tmpdir(), `b1-e2e-${Date.now()}`)
  mkdirSync(dir, { recursive: true })
  const yaml = join(dir, 'b1_editor.yaml')
  const pgm = join(dir, 'b1_editor.pgm')
  writeFileSync(yaml, yamlBytes())
  writeFileSync(pgm, pgmBytes())
  await page.goto('/maps/editor')
  await page.locator('[data-testid="se-import"]').setInputFiles([yaml, pgm])
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForURL(/\?scene=/, { timeout: 20_000 })
  await page.waitForTimeout(600)
}

async function canvasBox(page: Page) {
  const box = await page.locator('[data-testid="se-canvas"]').boundingBox()
  if (!box) throw new Error('canvas not visible')
  return box
}

/** 画布上的点位元素（列表项同 testid，画布内以父级限定） */
function canvasPoint(page: Page, code: string) {
  return page.locator(`[data-testid="se-canvas"] [data-testid="se-point-${code}"]`)
}

/** 点位组的 bbox 顶角是透明文本区：一律点主圆点（r=8）中心 */
async function pointCenter(page: Page, code: string): Promise<{ x: number; y: number }> {
  const dot = canvasPoint(page, code).locator('circle').first()
  const b = await dot.boundingBox()
  if (!b) throw new Error(`point dot ${code} not visible`)
  return { x: b.x + b.width / 2, y: b.y + b.height / 2 }
}

async function clickCanvasPoint(page: Page, code: string): Promise<void> {
  const c = await pointCenter(page, code)
  await page.mouse.click(c.x, c.y)
}

async function apiGet(
  request: APIRequestContext,
  path: string,
  token: string,
): Promise<{ status: number; body: any }> {
  const r = await request.get(`/api/v1${path}`, { headers: { Authorization: `Bearer ${token}` } })
  return { status: r.status(), body: await r.json().catch(() => null) }
}

test('B1 定位点 CRUD 全链路（添加/拖动/属性/负例/搜索/保存重载/DRAFT 不发布）', async ({ page, request }) => {
  test.setTimeout(180_000)
  await loginPage(page, request)
  await importMap(page)
  const token = await getAccessToken(request)
  const sceneId = new URL(page.url()).searchParams.get('scene')!
  expect(sceneId).toBeTruthy()
  const before = await apiGet(request, `/scenes/${sceneId}`, token)
  expect(before.body.status).toBe('DRAFT')

  // 1) 点击添加：新增 INSPECTION → 画布中心单击 → 自动编号 INSP-01
  await page.locator('[data-testid="se-add-INSPECTION"]').click()
  const box = await canvasBox(page)
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
  await expect(page.locator('[data-testid="se-code"]')).toHaveValue('INSP-01')
  const x1 = Number(await page.locator('[data-testid="se-x"]').inputValue())
  const y1 = Number(await page.locator('[data-testid="se-y"]').inputValue())
  expect(Number.isFinite(x1) && Number.isFinite(y1)).toBe(true)

  // 2) 拖动：pointerdown 起点 → 多次移动 → pointerup 一次事务
  const c = await pointCenter(page, 'INSP-01')
  await page.mouse.move(c.x, c.y)
  await page.mouse.down()
  await page.mouse.move(c.x + 90, c.y + 40, { steps: 8 })
  await page.mouse.move(c.x + 120, c.y + 55, { steps: 5 })
  await page.mouse.up()
  const x2 = Number(await page.locator('[data-testid="se-x"]').inputValue())
  const y2 = Number(await page.locator('[data-testid="se-y"]').inputValue())
  expect(x2).not.toBe(x1)
  expect(y2).not.toBe(y1)
  // 一次撤销回到拖动前（多次 pointermove 不产生多条撤销记录）
  await page.locator('[data-testid="se-undo"]').click()
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBe(x1)
  await page.locator('[data-testid="se-redo"]').click()
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBe(x2)

  // 3) 属性精确编辑：合法值生效；空值/Infinity 拒绝并恢复（number 输入框无法键入非数字文本）
  const target = (x2 + 0.4).toFixed(2)
  await page.locator('[data-testid="se-x"]').fill(target)
  await page.locator('[data-testid="se-x"]').blur()
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBeCloseTo(Number(target), 2)
  await page.locator('[data-testid="se-x"]').fill('')
  await page.locator('[data-testid="se-x"]').blur()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('EMPTY_INPUT')
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBeCloseTo(Number(target), 2)
  // 浏览器 number 输入框会把 1e999 归一化为空 → UI 层同样拒绝（EMPTY_INPUT）；
  // 模型层 Infinity 拒绝（NON_FINITE_NUMBER）由 makePose 单测覆盖
  await page.locator('[data-testid="se-x"]').fill('1e999')
  await page.locator('[data-testid="se-x"]').blur()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('EMPTY_INPUT')
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBeCloseTo(Number(target), 2)

  // 4) 越界拒绝（不 clamp）：x=999 超出地图 → POINT_OUTSIDE_NAV_MAP，值恢复
  await page.locator('[data-testid="se-x"]').fill('999')
  await page.locator('[data-testid="se-x"]').blur()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('POINT_OUTSIDE_NAV_MAP')
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBeCloseTo(Number(target), 2)

  // 5) 引用删除负例：路线引用该点 → 删除被拒；无引用点位可删除
  await page.locator('[data-testid="se-add-INSPECTION"]').click()
  await page.mouse.click(box.x + box.width * 0.25, box.y + box.height * 0.7)
  await expect(page.locator('[data-testid="se-code"]')).toHaveValue('INSP-02')
  await page.locator('[data-testid="se-add-INSPECTION"]').click()
  await page.mouse.click(box.x + box.width * 0.7, box.y + box.height * 0.3)
  await expect(page.locator('[data-testid="se-code"]')).toHaveValue('INSP-03')
  await page.locator('[data-testid="se-route-build"]').click()
  await clickCanvasPoint(page, 'INSP-01')
  await clickCanvasPoint(page, 'INSP-02')
  await page.locator('[data-testid="se-route-build-done"]').click()
  // 被路线引用的 INSP-01 删除被拒
  await page.locator('[data-testid="se-list-point-INSP-01"]').click()
  await page.locator('[data-testid="se-delete"]').click()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('POINT_REFERENCED_BY_ROUTE')
  await page.locator('[data-testid="se-error-dismiss"]').click()
  // 未被引用的 INSP-03 删除成功（不静默级联，仅移除此点位）
  await page.locator('[data-testid="se-list-point-INSP-03"]').click()
  await page.locator('[data-testid="se-delete"]').click()
  await expect(page.locator('[data-testid="se-list-point-INSP-03"]')).toHaveCount(0)

  // 6) 列表搜索 + 选中：过滤出 INSP-01，选中生效
  await page.locator('[data-testid="se-point-search"]').fill('INSP-01')
  await expect(page.locator('[data-testid="se-list-point-INSP-01"]')).toBeVisible()
  await page.locator('[data-testid="se-list-point-INSP-01"]').click()
  await expect(page.locator('[data-testid="se-code"]')).toHaveValue('INSP-01')
  await page.locator('[data-testid="se-point-search"]').fill('')

  // 7) 缩放/平移不改变世界坐标
  const beforeZoom = Number(await page.locator('[data-testid="se-x"]').inputValue())
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.wheel(0, -400)
  await page.waitForTimeout(300)
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBeCloseTo(beforeZoom, 2)

  // 8) 保存草稿 → 重载 → 世界坐标一致；revision +1；仍为 DRAFT（未发布）
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-error"]')).toHaveCount(0, { timeout: 10_000 })
  await page.waitForTimeout(800)
  const afterSave = await apiGet(request, `/scenes/${sceneId}`, token)
  expect(afterSave.body.status).toBe('DRAFT')
  expect(afterSave.body.published_at).toBeNull()
  expect(afterSave.body.revision).toBe(before.body.revision + 1)
  await page.reload()
  await page.waitForURL(/\?scene=/, { timeout: 20_000 })
  await page.waitForTimeout(800)
  await page.locator('[data-testid="se-point-search"]').fill('INSP-01')
  await page.locator('[data-testid="se-list-point-INSP-01"]').click()
  expect(Number(await page.locator('[data-testid="se-x"]').inputValue())).toBeCloseTo(beforeZoom, 2)
  await expect(page.locator('[data-testid="se-status"]')).toHaveAttribute('data-status', 'DRAFT')

  // 视觉证据
  await page.screenshot({
    path: join(
      process.cwd(),
      '..',
      '..',
      'artifacts',
      'R002-R11-20261205',
      'phase-b1',
      'browser',
      'b1-editor-crud.png',
    ),
    fullPage: true,
  })
})
