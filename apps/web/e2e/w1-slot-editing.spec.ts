// W1 车位编辑闭环（真实浏览器 + 隔离后端）。
// 覆盖：绘制矩形车位 → 检查器属性（编号/矩形尺寸）→ 重命名 → 保存重载持久 →
// 点→车位关联（以选中点建车位 + 关联展示）→ 发布门禁（缺校验和 409 → 缺 HOME 422 → 恰好 1 成功）。
// 禁止 force 点击；全部经真实 locator 命中。
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { mkdirSync, writeFileSync } from 'node:fs'
import { loginPage } from './helpers/auth'

const RES = 0.05
const W0 = 400
const H0 = 300

function pgmBytes(): Buffer {
  const header = `P5\n# w1 slot e2e\n${W0} ${H0}\n255\n`
  const buf = Buffer.alloc(header.length + W0 * H0, 254)
  buf.write(header)
  return buf
}

function yamlBytes(): Buffer {
  return Buffer.from(
    `image: sim_w1.pgm\nresolution: ${RES}\norigin: [-10.0, -5.0, 0.0]\n` +
      'negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n',
  )
}

async function importMap(page: Page): Promise<void> {
  const dir = join(tmpdir(), `w1-e2e-${Date.now()}`)
  mkdirSync(dir, { recursive: true })
  const yaml = join(dir, 'sim_w1.yaml')
  const pgm = join(dir, 'sim_w1.pgm')
  writeFileSync(yaml, yamlBytes())
  writeFileSync(pgm, pgmBytes())
  await page.goto('/maps/editor')
  await page.locator('[data-testid="se-import"]').setInputFiles([yaml, pgm])
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  // 等待导入链 router.replace 落定：组件重建会吞掉随后的点击（同几何对拍 spec 的教训）
  await page.waitForURL(/\?scene=/, { timeout: 20_000 }).catch(() => {})
  await page.waitForTimeout(500)
}

async function canvasBox(page: Page) {
  const box = await page.locator('[data-testid="se-canvas"]').boundingBox()
  if (!box) throw new Error('canvas not visible')
  return box
}

async function drawRectSlot(page: Page, from: { x: number; y: number }, to: { x: number; y: number }) {
  await page.locator('[data-testid="se-slot-tool-rect"]').click()
  const box = await canvasBox(page)
  await page.mouse.move(box.x + from.x, box.y + from.y)
  await page.mouse.down()
  await page.mouse.move(box.x + to.x, box.y + to.y, { steps: 6 })
  await page.mouse.up()
}

async function placePoint(page: Page, kind: string, at: { x: number; y: number }) {
  await page.locator(`[data-testid="se-add-${kind}"]`).click()
  const box = await canvasBox(page)
  await page.mouse.click(box.x + at.x, box.y + at.y)
}

test('W1 车位：绘制/编辑/保存/重载持久 + 点关联 + 发布门禁', async ({
  page,
  request,
}: {
  page: Page
  request: APIRequestContext
}) => {
  test.setTimeout(120_000)
  await loginPage(page, request)
  await importMap(page)

  // 1) 矩形绘制 -> S-01（自动编号，从空闲最小号）
  await drawRectSlot(page, { x: 100, y: 100 }, { x: 260, y: 160 })
  await expect(page.locator('[data-testid="se-slot-S-01"]')).toBeVisible()
  await expect(page.locator('[data-testid="se-slot-rect-size"]')).toContainText('识别为矩形')

  // 2) 重命名 S-01 -> S-02（同一次撤销步同步引用）
  await page.locator('[data-testid="se-slot-code"]').fill('S-02')
  await page.locator('[data-testid="se-slot-code"]').dispatchEvent('change')
  await expect(page.locator('[data-testid="se-slot-S-02"]')).toBeVisible()

  // 3) 保存草稿并重载：车位持久（slot_id 稳定、编号保留）
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-persist"]')).toContainText('服务器 DRAFT')
  const sceneId = new URL(page.url()).searchParams.get('scene')
  expect(sceneId).toBeTruthy()
  await page.reload()
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(500)
  await expect(page.locator('[data-testid="se-slot-S-02"]')).toBeVisible()

  // 4) 点位 -> 车位关联（以选中点建车位：yaw 矩形 + 关联展示）。
  // 自动编号复用最小空闲号：S-01→S-02 改名后 S-01 重新空闲 -> 新车位编号为 S-01。
  await placePoint(page, 'INSPECTION', { x: 300, y: 120 })
  const point = page.locator('[data-testid^="se-point-INSP-"]').first()
  await expect(point).toBeVisible()
  await point.click()
  await page.locator('[data-testid="se-add-slot"]').click()
  await expect(page.locator('[data-testid="se-slot-S-01"]')).toBeVisible()
  // 中心有旋转手柄覆盖：点击多边形角部（远离中心手柄）
  await page.locator('[data-testid="se-slot-S-01"]').click({ position: { x: 8, y: 8 } })
  await expect(page.locator('[data-testid="se-slot-assoc"]')).toContainText('INSP-01')

  // 5) 发布门禁：缺校验和 -> 409；补校验和 -> 缺 HOME 422；补 HOME -> 恰好 1 成功
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-persist"]')).toContainText('服务器 DRAFT')
  await page.locator('[data-testid="se-publish"]').click()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('NAV_MAP_CHECKSUM_MISSING')
  await page.locator('[data-testid="se-checksum-input"]').fill('sim-gz-r002-v1')
  await page.locator('[data-testid="se-checksum-save"]').click()
  await expect(page.locator('[data-testid="se-persist"]')).toContainText('服务器 DRAFT')
  await page.locator('[data-testid="se-publish"]').click()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('RETURN_HOME_POINT_MISSING')
  await placePoint(page, 'RETURN_HOME', { x: 80, y: 80 })
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-persist"]')).toContainText('服务器 DRAFT')
  await page.locator('[data-testid="se-publish"]').click()
  await expect(page.locator('[data-testid="se-persist"]')).toContainText('服务器 PUBLISHED')
  await expect(page.locator('[data-testid="se-status"]')).toHaveAttribute('data-status', 'PUBLISHED')
})
