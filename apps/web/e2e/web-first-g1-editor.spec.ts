// WEB-FIRST G1：地图编辑器补齐功能的真实浏览器闭环（隔离测试栈，不涉及 C01 / 生产）。
// 覆盖：显式站点导入 → 点位新增/坐标/朝向/容差 → 选点新建路线/插入航点/排序/复制 →
// 删除路线二次确认 → 车位绘制 + 顶点增删 → 走廊绘制/宽度/关联 → 图层透明度/显隐 →
// 撤销/重做 → 保存 → 刷新恢复 → DRAFT 复制入口 → 版本比较（稳定 UID）→ 发布前分级检查 →
// 保存失败不丢修改（本地备份恢复）。
import { expect, test, type Page } from '@playwright/test'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { mkdirSync, writeFileSync } from 'node:fs'
import { loginPage } from './helpers/auth'

const RES = 0.05
const W0 = 400
const H0 = 300

function files(): string[] {
  const dir = join(tmpdir(), `g1-e2e-${Date.now()}`)
  mkdirSync(dir, { recursive: true })
  const header = `P5\n# g1 e2e\n${W0} ${H0}\n255\n`
  const pgm = Buffer.alloc(header.length + W0 * H0, 254)
  pgm.write(header)
  const yaml = Buffer.from(
    `image: g1_map.pgm\nresolution: ${RES}\norigin: [-10.0, -5.0, 0.0]\n` +
      'negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n',
  )
  writeFileSync(join(dir, 'g1_map.yaml'), yaml)
  writeFileSync(join(dir, 'g1_map.pgm'), pgm)
  return [join(dir, 'g1_map.yaml'), join(dir, 'g1_map.pgm')]
}

async function canvas(page: Page) {
  const box = await page.locator('[data-testid="se-canvas"]').boundingBox()
  if (!box) throw new Error('canvas not visible')
  return box
}
async function place(page: Page, kind: string, at: { x: number; y: number }) {
  await page.locator(`[data-testid="se-add-${kind}"]`).click()
  const box = await canvas(page)
  await page.mouse.click(box.x + at.x, box.y + at.y)
}
// 数值输入提交：fill + change 事件（与 W1 spec 一致；不依赖 number 输入框回车语义）
async function commit(page: Page, selector: string, value: string) {
  const el = page.locator(selector)
  await el.fill(value)
  await el.dispatchEvent('change')
}
// SVG <g> 不报告 stable：与既有几何 spec 一致，点击点位内的 circle
async function clickPoint(page: Page, code: string) {
  await page.locator(`g.se-point[data-testid="se-point-${code}"] circle`).first().click()
}
async function save(page: Page) {
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-save"]')).toHaveText('保存草稿', { timeout: 15_000 })
  await expect(page.locator('[data-testid="se-status"]')).not.toContainText('有未保存修改')
}

test('WEB-FIRST G1 地图编辑器补齐功能闭环', async ({ page, request }) => {
  test.setTimeout(180_000)
  await page.setViewportSize({ width: 1675, height: 1243 })
  await loginPage(page, request)
  await page.goto('/maps/editor')

  // 1) 站点显式选择（单站点预选；仍为显式下拉，不再隐式 sites[0]）
  const site = page.locator('[data-testid="se-import-site"]')
  await expect(site).toBeVisible()
  await expect.poll(async () => site.inputValue()).not.toBe('')
  await page.locator('[data-testid="se-import"]').setInputFiles(files())
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForURL(/\?scene=/, { timeout: 20_000 })
  await page.waitForTimeout(500)
  const sceneId = new URL(page.url()).searchParams.get('scene')!

  // 2) 点位：HOME + 3 个巡检点，修改坐标/朝向/容差
  // R002-R11 B1 越界拒绝合同：固定偏移可能落在地图外，改为画布中心区域相对坐标
  const box0 = await canvas(page)
  await place(page, 'RETURN_HOME', { x: box0.width * 0.25, y: box0.height * 0.55 })
  await place(page, 'INSPECTION', { x: box0.width * 0.35, y: box0.height * 0.55 })
  await place(page, 'INSPECTION', { x: box0.width * 0.5, y: box0.height * 0.55 })
  await place(page, 'INSPECTION', { x: box0.width * 0.65, y: box0.height * 0.55 })
  await clickPoint(page, 'INSP-01')
  await commit(page, '[data-testid="se-x"]', '1.5')
  await commit(page, '[data-testid="se-yaw"]', '90')
  await commit(page, '[data-testid="se-xy-tol"]', '0.3')
  await expect(page.locator('[data-testid="se-x"]')).toHaveValue('1.5')
  await expect(page.locator('[data-testid="se-yaw"]')).toHaveValue('90.0')
  await expect(page.locator('[data-testid="se-xy-tol"]')).toHaveValue('0.3')
  // 超出服务端上限的容差被拒绝、输入框回滚
  await commit(page, '[data-testid="se-xy-tol"]', '5')
  await expect(page.locator('[data-testid="se-error"]')).toContainText('TOLERANCE_INVALID')
  await expect(page.locator('[data-testid="se-xy-tol"]')).toHaveValue('0.3')

  // 3) 选点新建路线：INSP-01 → INSP-03，然后插入 INSP-02，排序，复制
  await page.locator('[data-testid="se-route-build"]').click()
  await clickPoint(page, 'INSP-01')
  await clickPoint(page, 'INSP-03')
  await expect(page.locator('[data-testid="se-route-build-list"]')).toHaveText('INSP-01 → INSP-03')
  await page.locator('[data-testid="se-route-build-done"]').click()
  await expect(page.locator('[data-testid="se-route-R-01"] li')).toHaveCount(2)
  await clickPoint(page, 'INSP-02')
  await page.locator('[data-testid="se-insert-R-01-1"]').click()
  await expect(page.locator('[data-testid="se-route-R-01"] li')).toHaveCount(3)
  await expect(page.locator('[data-testid="se-route-R-01"] li').nth(1)).toContainText('INSP-02')
  await page.locator('[data-testid="se-down-R-01-0"]').click()
  await expect(page.locator('[data-testid="se-route-R-01"] li').nth(0)).toContainText('INSP-02')
  await page.locator('[data-testid="se-route-copy-R-01"]').click()
  await expect(page.locator('[data-testid="se-route-item-R-01-C-01"]')).toBeVisible()
  await page.locator('[data-testid="se-route-preview-R-01"]').click()
  await expect(page.locator('[data-testid="se-route-line-R-01"]')).toHaveClass(/se-route-selected/)

  // 4) 删除路线二次确认：取消 → 仍在；确认 → 删除；撤销 → 恢复；重做 → 再删除
  await page.locator('[data-testid="se-route-delete-R-01-C-01"]').click()
  await expect(page.locator('[data-testid="se-route-delete-confirm-R-01-C-01"]')).toBeVisible()
  await page.locator('[data-testid="se-route-delete-no"]').click()
  await expect(page.locator('[data-testid="se-route-item-R-01-C-01"]')).toBeVisible()
  await page.locator('[data-testid="se-route-delete-R-01-C-01"]').click()
  await page.locator('[data-testid="se-route-delete-yes"]').click()
  await expect(page.locator('[data-testid="se-route-item-R-01-C-01"]')).toHaveCount(0)
  await page.locator('[data-testid="se-undo"]').click()
  await expect(page.locator('[data-testid="se-route-item-R-01-C-01"]')).toBeVisible()
  await page.locator('[data-testid="se-redo"]').click()
  await expect(page.locator('[data-testid="se-route-item-R-01-C-01"]')).toHaveCount(0)

  // 5) 车位：矩形绘制 + 顶点插入/删除 + 修改顶点坐标
  await page.locator('[data-testid="se-slot-tool-rect"]').click()
  const box = await canvas(page)
  await page.mouse.move(box.x + 420, box.y + 450)
  await page.mouse.down()
  await page.mouse.move(box.x + 560, box.y + 520, { steps: 6 })
  await page.mouse.up()
  await expect(page.locator('[data-testid="se-slot-code"]')).toHaveValue('S-01')
  await page.locator('[data-testid="se-slot-v0-insert"]').click()
  await expect(page.locator('[data-testid="se-slot-vertices"] .se-slot-vertex-row')).toHaveCount(5)
  await page.locator('[data-testid="se-slot-v1-remove"]').click()
  await expect(page.locator('[data-testid="se-slot-vertices"] .se-slot-vertex-row')).toHaveCount(4)
  const vx = page.locator('[data-testid="se-slot-v0-x"]')
  const vxBefore = Number(await vx.inputValue())
  await commit(page, '[data-testid="se-slot-v0-x"]', String((vxBefore - 0.2).toFixed(3)))
  await expect.poll(async () => Number(await vx.inputValue())).toBeCloseTo(vxBefore - 0.2, 3)

  // 6) 走廊：绘制中心线（单击加点、回车完成）→ 宽度 → 关联路线
  await page.locator('[data-testid="se-corridor-tool"]').click()
  const cbox = await canvas(page)
  await page.mouse.click(cbox.x + 150, cbox.y + 620)
  await page.waitForTimeout(450)
  await page.mouse.click(cbox.x + cbox.width - 150, cbox.y + 620)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-testid="se-corridor-code"]')).toHaveValue('LANE-01')
  await commit(page, '[data-testid="se-corridor-width"]', '2.5')
  await expect(page.locator('[data-testid="se-corridor-item-LANE-01"]')).toContainText('2.5 m')
  await commit(page, '[data-testid="se-corridor-width"]', '0.1')
  await expect(page.locator('[data-testid="se-error"]')).toContainText('CORRIDOR_WIDTH_OUT_OF_RANGE')
  await page.locator('[data-testid="se-corridor-link-route"]').selectOption({ label: 'R-01' })
  await page.locator('[data-testid="se-corridor-link"]').click()
  await expect(page.locator('[data-testid="se-corridor-routes"]')).toContainText('R-01')
  await expect(page.locator('[data-testid="se-corridor-LANE-01"]')).toBeVisible()

  // 7) 图层：透明度 / 底图显隐 / 覆盖层显隐 / 身份 SHA
  await page.locator('[data-testid="se-layer-panel-toggle"]').click()
  await expect(page.locator('[data-testid="se-layer-identity"]')).toContainText('NAV 导航图')
  await page.locator('[data-testid="se-base-opacity"]').fill('0.5')
  await expect(page.locator('[data-testid="se-base-image"]')).toHaveAttribute('opacity', '0.5')
  await page.locator('[data-testid="se-overlay-corridors"]').uncheck()
  await expect(page.locator('[data-testid="se-corridor-LANE-01"]')).toHaveCount(0)
  await page.locator('[data-testid="se-overlay-corridors"]').check()
  await page.locator('[data-testid="se-base-visible"]').uncheck()
  await expect(page.locator('[data-testid="se-base-image"]')).toHaveCount(0)
  await page.locator('[data-testid="se-base-visible"]').check()
  await page.locator('[data-testid="se-layer-panel-toggle"]').click()

  // 8) 保存 → 刷新 → 数据恢复
  await save(page)
  await page.reload()
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await expect(page.locator('[data-testid="se-route-R-01"] li')).toHaveCount(3)
  await expect(page.locator('[data-testid="se-route-item-R-01-C-01"]')).toHaveCount(0)
  await expect(page.locator('[data-testid="se-corridor-item-LANE-01"]')).toContainText('2.5 m')
  await expect(page.locator('[data-testid="se-slot-item-S-01"]')).toContainText('4 顶点')
  await clickPoint(page, 'INSP-01')
  await expect(page.locator('[data-testid="se-xy-tol"]')).toHaveValue('0.3')

  // 9) 发布前分级检查：5–7 级恒 NOT_VERIFIED / NOT_RUN
  await page.locator('[data-testid="se-validate"]').click()
  await expect(page.locator('[data-testid="se-check-GEOMETRY"]')).toHaveAttribute('data-status', 'PASS')
  await expect(page.locator('[data-testid="se-check-ROUTE_TOPOLOGY"]')).toHaveAttribute('data-status', 'PASS')
  await expect(page.locator('[data-testid="se-check-VEHICLE_SWEEP"]')).toHaveAttribute(
    'data-status',
    'NOT_VERIFIED',
  )
  await expect(page.locator('[data-testid="se-check-PLANNER_REACHABILITY"]')).toHaveAttribute(
    'data-status',
    'NOT_VERIFIED',
  )
  await expect(page.locator('[data-testid="se-check-FIELD_VALIDATION"]')).toHaveAttribute(
    'data-status',
    'NOT_RUN',
  )
  await expect(page.locator('[data-testid="se-check-envelope"]')).toContainText('名义净距 1.0 m')

  // 10) DRAFT 复制入口（源为 DRAFT）→ 新草稿 → 修改 → 保存 → 版本比较
  await page.locator('[data-testid="se-new-draft"]').click()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('源草稿保持不变')
  await expect.poll(() => new URL(page.url()).searchParams.get('scene')).not.toBe(sceneId)
  const copyId = new URL(page.url()).searchParams.get('scene')!
  await clickPoint(page, 'INSP-02')
  await commit(page, '[data-testid="se-y"]', '3.25')
  // R002-R11 B1 越界拒绝合同：点击点必须在地图有效区域内（画布中心=地图中心 (0,0)）
  {
    const box = await canvas(page)
    await place(page, 'WAITING', { x: box.width / 2, y: box.height / 2 })
  }
  await save(page)
  await page.locator('[data-testid="se-compare-toggle"]').click()
  await page.locator('[data-testid="se-compare-base"]').selectOption(sceneId)
  await page.locator('[data-testid="se-compare-run"]').click()
  await expect(page.locator('[data-testid="se-compare-identity"]')).toContainText('一致')
  await expect(page.locator('[data-testid="se-diff-points-WAIT-01"]')).toHaveAttribute('data-kind', 'ADDED')
  await expect(page.locator('[data-testid="se-diff-points-INSP-02"]')).toHaveAttribute(
    'data-kind',
    'MODIFIED',
  )
  await expect(page.locator('[data-testid="se-diff-points-INSP-02"]')).toContainText('position')
  await expect(page.locator('[data-testid="se-diff-points-INSP-01"]')).toHaveCount(0)
  await page.screenshot({ path: 'artifacts/g1-editor-compare-1675x1243.png' })

  // 源草稿零修改（以服务器为准）
  await page.goto(`/maps/editor?scene=${sceneId}`)
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await clickPoint(page, 'INSP-02')
  await expect(page.locator('[data-testid="se-y"]')).not.toHaveValue('3.25')
  await expect(page.locator('[data-testid="se-fold-WAITING"]')).toContainText('（0）')

  // 11) 保存失败不丢修改：拦截 PUT 返回 500 → 修改仍在 → 刷新 → 本地备份可恢复
  await page.goto(`/maps/editor?scene=${copyId}`)
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.route(`**/api/v1/scenes/${copyId}`, (route) =>
    route.request().method() === 'PUT'
      ? route.fulfill({ status: 500, body: '{"error":{"code":"FAULT_INJECTED","message":"x"}}' })
      : route.continue(),
  )
  {
    const box1 = await canvas(page)
    await place(page, 'TRANSIT', { x: box1.width * 0.5, y: box1.height * 0.35 })
  }
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-error"]')).toContainText('本地修改仍保留')
  await expect(page.locator('[data-testid="se-fold-TRANSIT"]')).toContainText('（1）')
  await page.unroute(`**/api/v1/scenes/${copyId}`)
  page.once('dialog', (d) => d.accept())
  await page.reload()
  await expect(page.locator('[data-testid="se-backup-offer"]')).toBeVisible({ timeout: 20_000 })
  await expect(page.locator('[data-testid="se-fold-TRANSIT"]')).toContainText('（0）')
  await page.locator('[data-testid="se-backup-restore"]').click()
  await expect(page.locator('[data-testid="se-fold-TRANSIT"]')).toContainText('（1）')
  await save(page)
})
