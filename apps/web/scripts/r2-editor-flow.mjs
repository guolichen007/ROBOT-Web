/* global process, console, document */
// WEB-R2 R2-2 real-browser scene business loop on the REAL corp map (isolated loopback stack).
// corp imported through the API (scripts/r2_import_corp_scene.py) -> editor list -> open ->
// 9 imported points read back from the inspector (x/y/yaw vs XML) -> edit coordinates + yaw ->
// add a FIRE_OPERATION point -> reorder route + arrival -> save -> page reload restores ->
// concurrent-edit guard (REVISION_CONFLICT) -> teach eligibility -> publish refused without a
// registered identity -> console binding -> the console home shows the SAME edited data.
// A second, explicitly TEST-ONLY version gets the mock checksum to exercise publish -> home.
// usage: node scripts/r2-editor-flow.mjs <outDir>
import { chromium } from '@playwright/test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { login } from './r1c-login.mjs'

const base = process.env.CAPTURE_BASE_URL || ''
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(base)) {
  console.error(`REFUSED: base must be loopback, got ${base}`)
  process.exit(2)
}
const out = process.argv[2]
const resource = process.env.FIREBOT_R2_RESOURCE_DIR
mkdirSync(out, { recursive: true })
const steps = []
const ok = (name, extra = {}) => {
  steps.push({ name, ok: true, ...extra })
  console.log('PASS', name)
}
const root = resolve(process.cwd(), '..', '..')
function importCorp(version, bind) {
  const args = [join(root, 'scripts/r2_import_corp_scene.py'), resource, join(out, `import_${version}.json`)]
  args.push('--api', 'http://127.0.0.1:8000/api/v1', '--version', version)
  if (bind) args.push('--bind', bind)
  const r = spawnSync('python', args, {
    env: { ...process.env, FIREBOT_API_PASSWORD: 'Firebot-E2E-Changed-2026!' },
    encoding: 'utf8',
  })
  if (r.status !== 0) throw new Error(`import ${version} failed: ${r.stderr}`)
  return JSON.parse(readFileSync(join(out, `import_${version}.json`), 'utf8'))
}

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
const report = importCorp('corp-r2-draft', 'R002')
const sid = report.scene_id
ok('corp_imported_via_api', { scene_id: sid, points: report.points.length })

const shot = (name) => page.screenshot({ path: join(out, `editor_${name}.png`) })
const persisted = () => page.getByTestId('se-persist').textContent()
async function waitSaved() {
  await page.waitForFunction(
    () => !document.querySelector('[data-testid="se-save"]')?.textContent?.includes('保存中'),
  )
  await page.waitForTimeout(400)
}
async function inspect(code) {
  await page.locator('.se-tree .se-item', { hasText: code }).first().click()
  return {
    x: Number(await page.getByTestId('se-x').inputValue()),
    y: Number(await page.getByTestId('se-y').inputValue()),
    yawDeg: Number(await page.getByTestId('se-yaw').inputValue()),
    code: await page.getByTestId('se-code').inputValue(),
  }
}
async function routeCodes() {
  return page
    .locator('[data-testid="se-route-CORP-REF"] li')
    .evaluateAll((lis) => lis.map((li) => li.firstChild.textContent.trim()))
}
async function arrivals() {
  return (await page.locator('[data-testid^="se-arrival-CORP-REF-"]').allTextContents()).map((t) => t.trim())
}

// ---- list + open
await page.goto('/maps/editor')
await page.getByTestId('se-scene-list').waitFor()
await page.getByTestId('se-open-corp-r2-draft').click()
await page.getByTestId('se-canvas').waitFor()
await page.waitForFunction(() =>
  document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('rev'),
)
await page.waitForSelector('[data-testid="se-layer-OPERATIONAL"].active')
await page.waitForTimeout(800)
for (const [w, h] of [
  [1366, 768],
  [1680, 900],
  [1920, 1080],
]) {
  await page.setViewportSize({ width: w, height: h })
  await page.waitForTimeout(600)
  await shot(`open_${w}x${h}`)
}
ok('editor_opens_corp_with_operational_layer', { persist: await persisted() })

// ---- 9 points read back exactly (x/y metres, yaw degrees rounded to 0.1)
const readBack = []
for (const p of report.points) {
  const got = await inspect(p.code)
  assert.equal(got.x, p.x, `${p.code} x`)
  assert.equal(got.y, p.y, `${p.code} y`)
  assert.ok(Math.abs(got.yawDeg - (p.yaw * 180) / Math.PI) <= 0.051, `${p.code} yaw ${got.yawDeg}`)
  readBack.push({ code: p.code, ...got, source: `${p.source_file}#${p.source_index}` })
}
ok('nine_points_xy_yaw_match_xml', { points: readBack })
assert.deepEqual(await routeCodes(), ['WP01', 'WP02', 'WP03', 'WP04', 'WP05', 'WP06', 'WP07', 'WP08'])
assert.deepEqual(await arrivals(), Array(8).fill('停靠'))
ok('route_order_and_arrivals_imported')

// ---- edit: WP08 coordinates + yaw, add a FIRE_OPERATION point, reorder, arrival
await inspect('WP08')
await page.getByTestId('se-x').fill('1.3')
await page.getByTestId('se-x').press('Enter')
await page.getByTestId('se-y').fill('0.85')
await page.getByTestId('se-y').press('Enter')
await page.getByTestId('se-yaw').fill('175')
await page.getByTestId('se-yaw').press('Enter')
await page.getByTestId('se-add-FIRE_OPERATION').click()
const canvas = page.locator('[data-testid="se-canvas"] svg')
const box = await canvas.boundingBox()
await canvas.click({ position: { x: box.width * 0.55, y: box.height * 0.6 } })
const fire = await page.locator('.se-tree .se-item', { hasText: 'FIRE-' }).first().textContent()
await page.getByTestId('se-up-CORP-REF-7').click() // WP08 one step earlier
await page.getByTestId('se-arrival-CORP-REF-2').click() // WP03 -> PASS_THROUGH
const order = await routeCodes()
assert.deepEqual(order, ['WP01', 'WP02', 'WP03', 'WP04', 'WP05', 'WP06', 'WP08', 'WP07'])
const arr = await arrivals()
assert.equal(arr[2], '经过')
await shot('edited_unsaved')
await page.getByTestId('se-save').click()
await waitSaved()
assert.ok(!(await page.locator('[data-testid="se-error"]').count()), 'save error')
ok('edit_and_save', { fire: fire.trim(), order, arrivals: arr, persist: await persisted() })

// ---- refresh restores everything from the server
await page.reload()
await page.getByTestId('se-canvas').waitFor()
await page.waitForFunction(() =>
  document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('rev'),
)
const wp8 = await inspect('WP08')
assert.deepEqual([wp8.x, wp8.y, wp8.yawDeg], [1.3, 0.85, 175])
assert.deepEqual(await routeCodes(), order)
assert.deepEqual(await arrivals(), arr)
assert.ok(await page.locator('.se-tree .se-item', { hasText: 'FIRE-' }).count())
await shot('after_reload')
ok('reload_restores_points_route_arrivals', { wp08: wp8 })

// ---- concurrent edit: another session saves first -> this editor's save is refused, not merged
const cur = await (await page.request.get(`/api/v1/scenes/${sid}`, { headers: auth })).json()
const other = await page.request.put(`/api/v1/scenes/${sid}`, {
  headers: auth,
  data: {
    expected_revision: cur.revision,
    points: cur.points.map((p) => ({ ...p, slot_id: p.slot_id ?? null })),
    routes: cur.routes,
    parking_slots: cur.parking_slots,
    corridors: cur.corridors,
  },
})
assert.equal(other.status(), 200, await other.text())
await inspect('WP01')
await page.getByTestId('se-yaw').fill('1')
await page.getByTestId('se-yaw').press('Enter')
await page.getByTestId('se-save').click()
await page.getByTestId('se-error').waitFor()
const conflict = await page.getByTestId('se-error').textContent()
assert.match(conflict, /REVISION_CONFLICT/)
await shot('revision_conflict')
ok('draft_concurrency_guard', { message: conflict.trim() })
await page.reload()
await page.getByTestId('se-canvas').waitFor()
await page.waitForFunction(() =>
  document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('rev'),
)

// ---- teach eligibility (scene has no registered identity -> refused, manual editing stays)
await page.getByTestId('se-teach-vehicle').fill('R002')
await page.getByTestId('se-teach-check').click()
await page.getByTestId('se-teach-result').waitFor()
const teach = await page.getByTestId('se-teach-result').textContent()
assert.match(teach, /NAV_MAP_IDENTITY_NOT_REGISTERED/)
assert.ok(await page.getByTestId('se-teach-go').isDisabled())
ok('teach_eligibility_refused_without_identity', { result: teach.trim() })

// ---- publish refused without identity; console binding shows the state
await page.getByTestId('se-publish').click()
await page.getByTestId('se-error').waitFor()
const pubErr = await page.getByTestId('se-error').textContent()
assert.match(pubErr, /NAV_MAP_CHECKSUM_MISSING/)
await page.getByTestId('se-error-dismiss').click()
await page.getByTestId('se-console-vehicle').fill('R002')
await page.getByTestId('se-console-bind').click()
await page.getByTestId('se-console-state').waitFor()
const consoleState = await page.getByTestId('se-console-state').textContent()
await shot('publish_refused_console_bound')
ok('publish_refused_without_identity', { error: pubErr.trim(), console: consoleState.trim() })

// ---- console home shows the SAME edited data (shared source)
await page.goto('/robots')
await page
  .locator('.vehicle-row')
  .filter({ hasText: 'R002' })
  .getByRole('button', { name: '切换监控' })
  .click()
await page.waitForURL(/\/monitor/)
await page.waitForSelector('[data-testid="scene-map"] image.scene-base[href]')
await page.waitForTimeout(1500)
const home = await page.evaluate(() =>
  [...document.querySelectorAll('[data-testid="scene-map"] .scene-point')].map((p) =>
    p.getAttribute('data-code'),
  ),
)
assert.ok(home.includes('WP08') && home.some((c) => c.startsWith('FIRE-')), JSON.stringify(home))
assert.equal(await page.locator('[data-testid="fire-ops-unconfigured"]').count(), 0)
await page.screenshot({ path: join(out, 'home_after_edit_1920x1080.png') })
ok('home_shares_scene_data', { home_points: home })

// ---- TEST-ONLY publish demonstration on a second import
const test = importCorp('corp-r2-pubtest', null)
const s2 = await (await page.request.get(`/api/v1/scenes/${test.scene_id}`, { headers: auth })).json()
const reg = await page.request.put(`/api/v1/scenes/${test.scene_id}/nav-map-checksum`, {
  headers: auth,
  data: {
    expected_revision: s2.revision,
    map_checksum: process.env.R2_TEST_CHECKSUM || 'mock-corp-checksum',
  },
})
assert.equal(reg.status(), 200)
await page.goto(`/maps/editor?scene=${test.scene_id}`)
await page.getByTestId('se-canvas').waitFor()
await page.waitForFunction(() =>
  document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('rev'),
)
await page.getByTestId('se-publish').click()
await page.waitForFunction(() =>
  document.querySelector('[data-testid="se-persist"]')?.textContent?.includes('PUBLISHED'),
)
const pub = await persisted()
await shot('test_only_published')
ok('test_only_publish', { persist: pub.trim(), note: 'TEST-ONLY checksum = mock vehicle checksum' })
const manifest = await (
  await page.request.get(`/api/v1/scenes/${test.scene_id}/manifest`, { headers: auth })
).json()
assert.equal(manifest.manifest.digest_alg, 'scene-digest/2')
await page.getByTestId('se-console-vehicle').fill('R002')
await page.getByTestId('se-console-bind').click()
await page.getByTestId('se-console-state').waitFor()
await page.goto('/monitor')
await page.waitForSelector('[data-testid="scene-map"] image.scene-base[href]')
await page.waitForTimeout(2000)
const mode = await page.getByTestId('scene-mode').textContent()
assert.match(mode, /已发布场景 · 未加载/)
await page.screenshot({ path: join(out, 'home_published_not_loaded_1920x1080.png') })
ok('home_shows_published_not_loaded', {
  mode: mode.trim(),
  identity: (await page.getByTestId('scene-identity').textContent()).trim(),
  digest_alg: manifest.manifest.digest_alg,
})

writeFileSync(join(out, 'editor_flow.json'), JSON.stringify({ steps, errors, scene_id: sid }, null, 2))
console.log(JSON.stringify({ steps: steps.length, errors }))
await browser.close()
process.exit(errors.length ? 1 : 0)
