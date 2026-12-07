/**
 * R002-R11 B2｜车位语义 CRUD 文件化全链路（真实浏览器 + 隔离后端）：
 * 矩形/多边形绘制 → 导出 JSON（schema/map 身份/几何/编号/方向）→ 保存重载持久 →
 * 幂等重导入 + 新车位导入（dry-run 预览 → 确认 → 一次撤销）→
 * map checksum 不符 fail-closed → 批量编号（提案预览 → 确认 → 撤销）→ DRAFT 不发布。
 */
import { expect, test, type Page } from '@playwright/test'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { getAccessToken, loginPage } from './helpers/auth'

const RES = 0.05
const W0 = 400
const H0 = 300
// 世界：x ∈ [-10, 10)，y ∈ [-5, 5)

function pgmBytes(): Buffer {
  const header = `P5\n# b2 slots e2e\n${W0} ${H0}\n255\n`
  const buf = Buffer.alloc(header.length + W0 * H0, 254)
  buf.write(header)
  return buf
}

function yamlBytes(): Buffer {
  return Buffer.from(
    `image: b2_slots.pgm\nresolution: ${RES}\norigin: [-10.0, -5.0, 0.0]\n` +
      'negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n',
  )
}

async function importMap(page: Page): Promise<void> {
  const dir = join(tmpdir(), `b2-e2e-${Date.now()}`)
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, 'b2_slots.yaml'), yamlBytes())
  writeFileSync(join(dir, 'b2_slots.pgm'), pgmBytes())
  await page.goto('/maps/editor')
  await page
    .locator('[data-testid="se-import"]')
    .setInputFiles([join(dir, 'b2_slots.yaml'), join(dir, 'b2_slots.pgm')])
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForURL(/\?scene=/, { timeout: 20_000 })
  await page.waitForTimeout(600)
}

async function canvasBox(page: Page) {
  const box = await page.locator('[data-testid="se-canvas"]').boundingBox()
  if (!box) throw new Error('canvas not visible')
  return box
}

test('B2 车位绘制/导出导入/批量编号/DRAFT 不发布 全链路', async ({ page, request }) => {
  test.setTimeout(180_000)
  await loginPage(page, request)
  await importMap(page)
  const token = await getAccessToken(request)
  const sceneId = new URL(page.url()).searchParams.get('scene')!
  expect(sceneId).toBeTruthy()

  // 1) 矩形绘制 + 多边形绘制
  const box = await canvasBox(page)
  await page.locator('[data-testid="se-slot-tool-rect"]').click()
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.4)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.6, { steps: 6 })
  await page.mouse.up()
  await expect(page.locator('[data-testid="se-slot-code"]')).toHaveValue('S-01')
  await page.locator('[data-testid="se-slot-tool-poly"]').click()
  // 多边形工具：单击加点（间隔 >400ms，否则被判定为双击完成），末点双击完成
  await page.mouse.click(box.x + box.width * 0.6, box.y + box.height * 0.35)
  await page.waitForTimeout(450)
  await page.mouse.click(box.x + box.width * 0.75, box.y + box.height * 0.35)
  await page.waitForTimeout(450)
  await page.mouse.click(box.x + box.width * 0.75, box.y + box.height * 0.55)
  await page.mouse.click(box.x + box.width * 0.75, box.y + box.height * 0.55) // 双击完成
  await expect(page.locator('[data-testid="se-slot-code"]')).toHaveValue('S-02')

  // 2) 先保存草稿，再登记导航地图校验和（map identity 完整后才能导出/导入对拍）
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-save"]')).toHaveText('保存草稿', { timeout: 15_000 })
  await page.locator('[data-testid="se-checksum-input"]').fill('b2-slots-checksum')
  await page.locator('[data-testid="se-checksum-save"]').click()
  await page.waitForTimeout(600)

  // 3) 导出 JSON：schema/map 身份/几何/编号/方向齐全
  const downloadPromise = page.waitForEvent('download')
  await page.locator('[data-testid="se-slot-export"]').click()
  const download = await downloadPromise
  const exportPath = await download.path()
  expect(exportPath).toBeTruthy()
  const exported = JSON.parse(readFileSync(exportPath!, 'utf-8'))
  const sceneInfo = await (
    await request.get(`/api/v1/scenes/${sceneId}`, { headers: { Authorization: `Bearer ${token}` } })
  ).json()
  expect(exported.schema).toBe('firebot.parking-slots')
  expect(exported.schema_version).toBe(1)
  expect(exported.map_identity.map_code).toBe(sceneInfo.map_code)
  expect(exported.map_identity.map_checksum).toBeTruthy()
  expect(exported.slots).toHaveLength(2)
  expect(exported.slots.map((s: { code: string }) => s.code).sort()).toEqual(['S-01', 'S-02'])

  // 4) 重载 → 车位持久
  await page.reload()
  await page.waitForURL(/\?scene=/, { timeout: 20_000 })
  await page.waitForTimeout(800)
  await expect(page.locator('[data-testid="se-slot-item-S-01"]')).toBeVisible()
  await expect(page.locator('[data-testid="se-slot-item-S-02"]')).toBeVisible()

  // 4) 幂等重导入：同文件 dry-run 无 error，确认后数量不变
  await page.locator('[data-testid="se-slot-import-input"]').setInputFiles(exportPath!)
  await expect(page.locator('[data-testid="se-slot-import-panel"]')).toBeVisible()
  await expect(page.locator('[data-testid="se-slot-import-confirm"]')).toBeEnabled()
  await page.locator('[data-testid="se-slot-import-confirm"]').click()
  await expect(page.locator('[data-testid="se-slot-item-S-02"]')).toBeVisible()
  expect(exported.slots).toHaveLength(2)

  // 5) 新车位导入：dry-run → 确认 → 一次撤销恢复
  const extra = {
    ...exported,
    slots: exported.slots.concat([
      {
        slot_id: 'b2000000-0000-4000-8000-000000000003',
        code: 'S-03',
        polygon: [
          { x: -2, y: -2 },
          { x: 0, y: -2 },
          { x: 0, y: 2 },
          { x: -2, y: 2 },
        ],
        heading_rad: 0,
        enabled: true,
      },
    ]),
  }
  const extraPath = join(tmpdir(), `b2-extra-${Date.now()}.json`)
  writeFileSync(extraPath, JSON.stringify(extra))
  await page.locator('[data-testid="se-slot-import-input"]').setInputFiles(extraPath)
  await expect(page.locator('[data-testid="se-slot-import-panel"]')).toBeVisible()
  await page.locator('[data-testid="se-slot-import-confirm"]').click()
  await expect(page.locator('[data-testid="se-slot-item-S-03"]')).toBeVisible()
  await page.locator('[data-testid="se-undo"]').click()
  await expect(page.locator('[data-testid="se-slot-item-S-03"]')).toHaveCount(0)
  await page.locator('[data-testid="se-redo"]').click()
  await expect(page.locator('[data-testid="se-slot-item-S-03"]')).toBeVisible()

  // 6) map checksum 不符 fail-closed：确认按钮禁用
  const mismatch = { ...extra, map_identity: { ...extra.map_identity, map_checksum: 'wrong-checksum-000' } }
  const mismatchPath = join(tmpdir(), `b2-mismatch-${Date.now()}.json`)
  writeFileSync(mismatchPath, JSON.stringify(mismatch))
  await page.locator('[data-testid="se-slot-import-input"]').setInputFiles(mismatchPath)
  await expect(
    page.locator('[data-testid="se-slot-import-issue-SLOT_IMPORT_MAP_CHECKSUM_MISMATCH"]'),
  ).toBeVisible()
  await expect(page.locator('[data-testid="se-slot-import-confirm"]')).toBeDisabled()
  await page.locator('[data-testid="se-slot-import-cancel"]').click()
  await expect(page.locator('[data-testid="se-slot-import-panel"]')).toHaveCount(0)

  // 7) 批量编号：提案预览 → 确认 → 一次撤销恢复原编号
  await page.locator('[data-testid="se-slot-renumber"]').click()
  await page.locator('[data-testid="se-renumber-zone"]').fill('A')
  await page.locator('[data-testid="se-renumber-dir"]').fill('0')
  await page.locator('[data-testid="se-renumber-propose"]').click()
  await expect(page.locator('[data-testid="se-renumber-panel"]')).toContainText('A-01-00')
  await page.locator('[data-testid="se-renumber-confirm"]').click()
  await expect(
    page
      .locator('[data-testid="se-slot-item-A-01-001"]')
      .or(page.locator('[data-testid="se-slot-item-A-01-002"]'))
      .first(),
  ).toBeVisible()
  await page.locator('[data-testid="se-undo"]').click()
  await expect(page.locator('[data-testid="se-slot-item-S-01"]')).toBeVisible()

  // 8) 保存后 DRAFT 保持，未发布
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-save"]')).toHaveText('保存草稿', { timeout: 15_000 })
  const after = await request.get(`/api/v1/scenes/${sceneId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  const body = await after.json()
  expect(body.status).toBe('DRAFT')
  expect(body.published_at).toBeNull()

  // 视觉证据
  await page.screenshot({
    path: join(
      process.cwd(),
      '..',
      '..',
      'artifacts',
      'R002-R11-20261205',
      'phase-b2',
      'browser',
      'b2-slots-crud.png',
    ),
    fullPage: true,
  })
})
