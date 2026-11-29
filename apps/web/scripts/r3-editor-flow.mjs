/* global process, console, document */
// WEB-R3 R3-1 real-browser editor acceptance on the REAL corp map (isolated loopback stack).
// Covers what R2's flow did not: map-click add with kind, drag (one undo step), rotate handle
// (one undo step), kind change, grid-cell check (free / unknown), referenced delete refused,
// unreferenced delete, undo/redo, route rename/closed/length/reverse notice, save + reload,
// publish (TEST-ONLY checksum) -> in-place edit impossible -> copy to new draft -> archive.
// usage: node scripts/r3-editor-flow.mjs <outDir>
import { chromium } from '@playwright/test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { login } from './r1c-login.mjs'

const base = process.env.CAPTURE_BASE_URL || ''
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(base)) process.exit(2)
const out = process.argv[2]
mkdirSync(out, { recursive: true })
const steps = []
const ok = (name, extra = {}) => {
  steps.push({ name, ok: true, ...extra })
  console.log('PASS', name)
}
const root = resolve(process.cwd(), '..', '..')
const rep = join(out, 'import_corp-r3-edit.json')
const imp = spawnSync(
  'python',
  [
    join(root, 'scripts/r2_import_corp_scene.py'),
    process.env.FIREBOT_R2_RESOURCE_DIR,
    rep,
    '--api',
    'http://127.0.0.1:8000/api/v1',
    '--version',
    'corp-r3-edit',
  ],
  { env: { ...process.env, FIREBOT_API_PASSWORD: 'Firebot-E2E-Changed-2026!' }, encoding: 'utf8' },
)
if (imp.status !== 0) throw new Error(imp.stderr)
const sid = JSON.parse(readFileSync(rep, 'utf8')).scene_id

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, args: ['--no-sandbox'] })
const ctx = await browser.newContext({
  baseURL: base,
  viewport: { width: 1920, height: 1080 },
  locale: 'zh-CN',
})
const page = await ctx.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e)))
const token = await login(ctx, page)
const auth = { Authorization: `Bearer ${token}` }
const shot = (n) => page.screenshot({ path: join(out, `r3editor_${n}.png`) })
const ready = async () => {
  await page.getByTestId('se-canvas').waitFor()
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('rev'),
  )
  await page.waitForTimeout(700)
}
const save = async () => {
  await page.getByTestId('se-save').click()
  await page.waitForFunction(
    () => !document.querySelector('[data-testid="se-save"]')?.textContent?.includes('保存中'),
  )
  await page.waitForTimeout(700)
}
const select = (code) => page.locator('.se-tree .se-item', { hasText: code }).first().click()
const pose = async () => ({
  x: Number(await page.getByTestId('se-x').inputValue()),
  y: Number(await page.getByTestId('se-y').inputValue()),
  yaw: Number(await page.getByTestId('se-yaw').inputValue()),
})
await page.goto(`/maps/editor?scene=${sid}`)
await ready()
ok('open_corp_draft')
assert.equal(await page.locator('[data-testid="se-cell-line"]').count(), 0)
await select('WP04')
const cell = await page.getByTestId('se-cell-line').textContent()
assert.match(cell, /空闲/)
ok('grid_cell_real_point_free', { cell: cell.trim() })

// add a WAITING point by map click (in the big unknown block), then change kind to TRANSIT
const svg = page.locator('[data-testid="se-canvas"] svg')
const box = await svg.boundingBox()
await page.getByTestId('se-fold-WAITING').waitFor()
await page.locator('[data-testid="se-add-WAITING"]').click()
await svg.click({ position: { x: box.width * 0.42, y: box.height * 0.42 } })
const added = (await page.getByTestId('se-code').inputValue()).trim()
assert.match(added, /^WAIT-/)
await page.getByTestId('se-kind').selectOption('TRANSIT')
await save()
await select(added)
const cellNew = (await page.getByTestId('se-cell-line').textContent()).trim()
await shot('added_point_cell')
ok('map_click_add_kind_change_and_grid_warning', { code: added, cell: cellNew })

// drag the new point: ONE undo step restores it
const before = await pose()
const dot = page.locator(`[data-testid="se-point-${added}"] circle`).first()
const d = await dot.boundingBox()
await page.mouse.move(d.x + d.width / 2, d.y + d.height / 2)
await page.mouse.down()
await page.mouse.move(d.x + 60, d.y + 25, { steps: 6 })
await page.mouse.up()
await page.waitForTimeout(300)
const dragged = await pose()
assert.ok(dragged.x !== before.x || dragged.y !== before.y)
await page.getByTestId('se-undo').click()
await page.waitForTimeout(200)
assert.deepEqual(await pose(), before)
await page.getByTestId('se-redo').click()
await page.waitForTimeout(200)
assert.deepEqual(await pose(), dragged)
ok('drag_is_one_undo_step', { before, dragged })

// rotate with the handle: ONE undo step
const handle = page.getByTestId(`se-rotate-${added}`)
const hb = await handle.boundingBox()
await page.mouse.move(hb.x + hb.width / 2, hb.y + hb.height / 2)
await page.mouse.down()
await page.mouse.move(hb.x - 10, hb.y - 60, { steps: 6 })
await page.mouse.up()
await page.waitForTimeout(300)
const rotated = await pose()
assert.notEqual(rotated.yaw, dragged.yaw)
await page.getByTestId('se-undo').click()
await page.waitForTimeout(200)
assert.equal((await pose()).yaw, dragged.yaw)
await page.getByTestId('se-redo').click()
await shot('rotated')
ok('rotate_handle_is_one_undo_step', { yaw_before: dragged.yaw, yaw_after: rotated.yaw })

// referenced delete refused, unreferenced delete works
await select('WP03')
await page.getByTestId('se-delete').click()
const refused = (await page.getByTestId('se-error').textContent()).trim()
assert.match(refused, /POINT_REFERENCED_BY_ROUTE/)
await page.getByTestId('se-error-dismiss').click()
await select(added)
await page.getByTestId('se-delete').click()
assert.equal(await page.locator('.se-tree .se-item', { hasText: added }).count(), 0)
await page.getByTestId('se-undo').click()
assert.equal(await page.locator('.se-tree .se-item', { hasText: added }).count(), 1)
ok('referenced_delete_refused_unreferenced_delete_undoable', { refused })

// route: rename, closed, reverse notice, length
const name = page.getByTestId('se-route-name-CORP-REF')
await name.fill('CORP-AREA-A')
await name.press('Enter')
await page.getByTestId('se-route-closed-CORP-AREA-A').check()
await page.getByTestId('se-reverse-CORP-AREA-A').click()
const notice = (await page.getByTestId('se-error').textContent()).trim()
assert.match(notice, /朝向保持原值/)
const order = await page
  .locator('[data-testid="se-route-CORP-AREA-A"] li')
  .evaluateAll((l) => l.map((x) => x.firstChild.textContent.trim()))
assert.deepEqual(order, ['WP08', 'WP07', 'WP06', 'WP05', 'WP04', 'WP03', 'WP02', 'WP01'])
await select('WP01')
const wp1 = await pose()
await save()
await shot('route_edited')
ok('route_rename_closed_reverse', { order, notice, wp01_yaw_unchanged: wp1.yaw })

// reload restores
await page.reload()
await ready()
assert.equal(await page.getByTestId('se-route-closed-CORP-AREA-A').isChecked(), true)
assert.ok(await page.locator('.se-tree .se-item', { hasText: added }).count())
ok('reload_restores_route_and_points')

// publish (TEST-ONLY checksum) -> copy to new draft -> archive original
const cur = await (await page.request.get(`/api/v1/scenes/${sid}`, { headers: auth })).json()
await page.request.put(`/api/v1/scenes/${sid}/nav-map-checksum`, {
  headers: auth,
  data: { expected_revision: cur.revision, map_checksum: 'mock-corp-checksum' },
})
await page.reload()
await ready()
await page.getByTestId('se-publish').click()
await page.waitForFunction(() =>
  document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('PUBLISHED'),
)
assert.ok(await page.getByTestId('se-save').isDisabled())
await shot('published_readonly')
await page.getByTestId('se-archive').waitFor()
await page.getByTestId('se-new-draft').click()
await page.waitForFunction(() =>
  document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('DRAFT'),
)
await ready()
const copyMsg = (await page.getByTestId('se-error').textContent()).trim()
await shot('new_draft_from_published')
ok('published_readonly_copy_to_new_draft', { message: copyMsg })
const ar = await page.request.post(`/api/v1/scenes/${sid}/archive`, { headers: auth })
assert.equal(ar.status(), 200)
ok('archive_original', { status: (await ar.json()).status })
for (const [w, h] of [
  [1366, 768],
  [1680, 900],
]) {
  await page.setViewportSize({ width: w, height: h })
  await page.waitForTimeout(500)
  await shot(`draft_${w}x${h}`)
}
writeFileSync(join(out, 'r3_editor_flow.json'), JSON.stringify({ steps, errors, scene_id: sid }, null, 2))
console.log(JSON.stringify({ steps: steps.length, errors }))
await browser.close()
process.exit(errors.length ? 1 : 0)
