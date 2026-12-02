// R002 DAY06-A6 §A1 编辑页闭环（真实浏览器 + 隔离后端）：
// 选中车位 → 选边界边 → 生成右侧 1 m 作业点建议 → 车体/门帘候选带预览 →
// 微调 → 确认草稿（一次 undo）→ 撤销/重做 → 保存 → 重载一致 →
// G08：编辑页不再出现旧 0.20–0.30 m 活跃文案。禁止 force 点击。
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { mkdirSync, writeFileSync } from 'node:fs'
import { loginPage } from './helpers/auth'

const RES = 0.05
const W0 = 400
const H0 = 300

function pgmBytes(): Buffer {
  const header = `P5\n# a1 op e2e\n${W0} ${H0}\n255\n`
  const buf = Buffer.alloc(header.length + W0 * H0, 254)
  buf.write(header)
  return buf
}

function yamlBytes(): Buffer {
  return Buffer.from(
    `image: sim_a1.pgm\nresolution: ${RES}\norigin: [-10.0, -5.0, 0.0]\n` +
      'negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n',
  )
}

async function importMap(page: Page): Promise<void> {
  const dir = join(tmpdir(), `a1-e2e-${Date.now()}`)
  mkdirSync(dir, { recursive: true })
  const yaml = join(dir, 'sim_a1.yaml')
  const pgm = join(dir, 'sim_a1.pgm')
  writeFileSync(yaml, yamlBytes())
  writeFileSync(pgm, pgmBytes())
  await page.goto('/maps/editor')
  await page.locator('[data-testid="se-import"]').setInputFiles([yaml, pgm])
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForURL(/\?scene=/, { timeout: 20_000 }).catch(() => {})
  await page.waitForTimeout(500)
}

async function canvasBox(page: Page) {
  const box = await page.locator('[data-testid="se-canvas"]').boundingBox()
  if (!box) throw new Error('canvas not visible')
  return box
}

async function drawRectSlot(page: Page) {
  await page.locator('[data-testid="se-slot-tool-rect"]').click()
  const box = await canvasBox(page)
  await page.mouse.move(box.x + 100, box.y + 100)
  await page.mouse.down()
  await page.mouse.move(box.x + 260, box.y + 160, { steps: 6 })
  await page.mouse.up()
}

test('A1 右侧1m作业点：建议/预览/确认/撤销重做/保存重载一致/G08 旧文案清除', async ({
  page,
  request,
}: {
  page: Page
  request: APIRequestContext
}) => {
  test.setTimeout(120_000)
  await loginPage(page, request)
  await importMap(page)
  // 编辑页不得再出现旧 20–30cm 活跃文案（G08；历史版本不在本页域内）
  expect(await page.content()).not.toContain('0.20–0.30')

  await drawRectSlot(page)
  await expect(page.locator('[data-testid="se-slot-S-01"]')).toBeVisible()
  await page.locator('[data-testid="se-slot-S-01"]').click({ position: { x: 8, y: 8 } })
  await expect(page.locator('[data-testid="se-op-suggest"]')).toBeVisible()

  // 选边界边 1 → 生成建议：q=边中点，p=q−(0.75+1.0)·r
  await page.locator('[data-testid="se-op-edge-0"]').click()
  await expect(page.locator('[data-testid="se-op-x"]')).toBeVisible()
  await expect(page.locator('[data-testid="se-op-gaps"]')).toContainText('名义 1.00')
  await expect(page.locator('[data-testid="se-op-gaps"]')).toContainText('计划边界距离 1.000')
  await expect(page.locator('[data-testid="se-op-gaps"]')).toContainText('实测 null')
  await expect(page.locator('[data-testid="se-op-gaps"]')).toContainText('最小验证 null')
  // 车体 + 门帘候选带预览出现在画布
  await expect(page.locator('[data-testid="se-op-body-preview"]')).toBeVisible()
  await expect(page.locator('[data-testid="se-op-band-preview"]')).toBeVisible()

  // 微调 yaw（+0° 无碍检查；确认按钮在无 error 时可用）
  const confirm = page.locator('[data-testid="se-op-confirm"]')
  await expect(confirm).toBeEnabled()
  await confirm.click()
  // 确认草稿 → 生成 FIRE-01 并切到点位检查器（旧文案已替换为 1 m 名义提示）
  await expect(page.locator('[data-testid="se-gap-pending"]')).toContainText('1.0 m')
  await expect(page.locator('[data-testid="se-point-FIRE-01"]')).toBeVisible()
  await expect(page.locator('[data-testid="se-op-point-gaps"]')).toContainText('名义 1.00')

  // 建议+微调为一个 undo 原子事务：撤销回到生成前，重做恢复
  await page.locator('[data-testid="se-undo"]').click()
  await expect(page.locator('[data-testid="se-point-FIRE-01"]')).toHaveCount(0)
  await page.locator('[data-testid="se-redo"]').click()
  await expect(page.locator('[data-testid="se-point-FIRE-01"]')).toBeVisible()

  // 保存草稿 → 重载 → 同一姿态重算：名义/计划边界距离一致（重登一致）
  await page.locator('[data-testid="se-save"]').click()
  await expect(page.locator('[data-testid="se-persist"]')).toContainText('服务器 DRAFT')
  await page.reload()
  await expect(page.locator('svg image')).toBeVisible({ timeout: 20_000 })
  await page.waitForTimeout(500)
  // 从资产树选中 FIRE-01（画布 g 的包围盒中心可能是空白处，点树条目最稳）
  await page.locator('.se-tree .se-item').filter({ hasText: 'FIRE-01' }).first().click()
  await expect(page.locator('[data-testid="se-gap-pending"]')).toContainText('1.0 m')
  await expect(page.locator('[data-testid="se-op-point-gaps"]')).toContainText('名义 1.00')
  await expect(page.locator('[data-testid="se-op-point-gaps"]')).toContainText('计划边界距离 1.000')
})
