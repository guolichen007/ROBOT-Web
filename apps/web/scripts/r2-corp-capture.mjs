/* global process, console, document, innerHeight */
// WEB-R2 real-browser capture of the corp console map (isolated loopback stack only).
// usage: node scripts/r2-corp-capture.mjs <outDir> <scenario>
//   scenario: first | mismatch | offline | fire
// env: CAPTURE_BASE_URL (loopback), CHROME_PATH, FIREBOT_R2_RESOURCE_DIR (unpacked OWNER resource),
//      R2_VERSION (scene version imported, default corp-r2-draft)
// The corp map is imported through the server API by scripts/r2_import_corp_scene.py (never
// committed). Everything asserted here is read back from the rendered DOM.
import { chromium } from '@playwright/test'
import { spawnSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { login } from './r1c-login.mjs'

const base = process.env.CAPTURE_BASE_URL || 'http://127.0.0.1:18080'
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(base)) {
  console.error(`REFUSED: capture base must be loopback, got ${base}`)
  process.exit(2)
}
const out = process.argv[2]
const scenario = process.argv[3] || 'first'
const resource = process.env.FIREBOT_R2_RESOURCE_DIR
const version = process.env.R2_VERSION || 'corp-r2-draft'
mkdirSync(out, { recursive: true })
const facts = { scenario, shots: [], checks: {}, errors: [] }
const check = (name, ok, detail) => {
  facts.checks[name] = { ok: Boolean(ok), detail }
  if (!ok) console.error(`CHECK FAIL ${name}`, JSON.stringify(detail))
}

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, args: ['--no-sandbox'] })
const ctx = await browser.newContext({
  baseURL: base,
  locale: 'zh-CN',
  viewport: { width: 1680, height: 900 },
})
const page = await ctx.newPage()
page.on('pageerror', (e) => facts.errors.push(String(e)))
const token = await login(ctx, page)
const auth = { Authorization: `Bearer ${token}` }

// ---- import corp through the real API (draft, bound to R002 as a marked preview)
const root = resolve(process.cwd(), '..', '..')
const imp = spawnSync(
  'python',
  [
    join(root, 'scripts/r2_import_corp_scene.py'),
    resource,
    join(out, `import_${scenario}.json`),
    '--api',
    'http://127.0.0.1:8000/api/v1',
    '--version',
    version,
    '--bind',
    'R002',
  ],
  { env: { ...process.env, FIREBOT_API_PASSWORD: 'Firebot-E2E-Changed-2026!' }, encoding: 'utf8' },
)
facts.import = { status: imp.status, stdout: imp.stdout.trim(), stderr: imp.stderr.slice(-400) }
if (imp.status !== 0) throw new Error(`import failed ${imp.stderr}`)
const sceneId = JSON.parse(imp.stdout.trim().split('\n').pop()).scene_id
if (process.env.R2_TEST_CHECKSUM) {
  // TEST-ONLY identity: the mock vehicle's checksum, to exercise the MATCH display path
  const s = await (await page.request.get(`/api/v1/scenes/${sceneId}`, { headers: auth })).json()
  const r = await page.request.put(`/api/v1/scenes/${sceneId}/nav-map-checksum`, {
    headers: auth,
    data: { expected_revision: s.revision, map_checksum: process.env.R2_TEST_CHECKSUM },
  })
  facts.test_only_checksum = { status: r.status(), value: process.env.R2_TEST_CHECKSUM }
}

async function selectVehicle(vid) {
  await page.goto('/robots')
  await page
    .locator('.vehicle-row')
    .filter({ hasText: vid })
    .getByRole('button', { name: '切换监控' })
    .click()
  await page.waitForURL(/\/monitor/)
}
async function mapFacts() {
  return page.evaluate(() => {
    const m = document.querySelector('[data-testid="scene-map"]')
    if (!m) {
      const empty = document.querySelector('[data-testid="scene-map-empty"]')
      const legacy = document.querySelector('.map-canvas svg[aria-label="停车场二维态势地图"]')
      return {
        kind: empty ? 'empty' : legacy ? 'legacy' : 'unknown',
        text: (empty || legacy)
          ?.closest('section')
          ?.querySelector('header')
          ?.textContent?.replace(/\s+/g, ' '),
      }
    }
    const pts = [...m.querySelectorAll('.scene-point')].map((p) => ({
      code: p.getAttribute('data-code'),
      u: Number(p.getAttribute('data-u')),
      v: Number(p.getAttribute('data-v')),
      heading: Number(p.getAttribute('data-heading')),
    }))
    const r = m.getBoundingClientRect()
    return {
      kind: 'scene',
      scene_id: m.getAttribute('data-scene-id'),
      layer: m.getAttribute('data-layer'),
      viewbox: m.getAttribute('data-viewbox'),
      pose_state: m.getAttribute('data-pose-state'),
      identity: m.getAttribute('data-identity'),
      status: m.querySelector('[data-testid="scene-status"]')?.textContent?.replace(/\s+/g, ' ').trim(),
      scale: m.querySelector('[data-testid="scene-scale"]')?.textContent?.trim(),
      image_sha: m.querySelector('image.scene-base')?.getAttribute('data-sha'),
      image_loaded: Boolean(m.querySelector('image.scene-base')?.getAttribute('href')),
      robot: Boolean(m.querySelector('[data-testid="scene-robot"]')),
      ghost: Boolean(m.querySelector('[data-testid="scene-robot-ghost"]')),
      points: pts,
      rect: { w: r.width, h: r.height },
    }
  })
}
async function safetyVisible() {
  return page.evaluate(() => {
    const bar = document.querySelector('[data-testid="console-action-bar"]')
    if (!bar) return { ok: false }
    const r = bar.getBoundingClientRect()
    const buttons = [...bar.querySelectorAll('button')].filter((b) => /急停|停止/.test(b.textContent || ''))
    const covered = buttons.filter((b) => {
      const br = b.getBoundingClientRect()
      const el = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2)
      return !(el && (el === b || b.contains(el)))
    })
    return {
      ok: r.bottom <= innerHeight + 1 && buttons.length > 0 && covered.length === 0,
      buttons: buttons.length,
      covered: covered.length,
    }
  })
}
async function shot(name, extra = {}) {
  const path = join(out, `${scenario}_${name}.png`)
  await page.screenshot({ path })
  const f = await mapFacts()
  facts.shots.push({
    name,
    path,
    viewport: page.viewportSize(),
    map: f,
    safety: await safetyVisible(),
    ...extra,
  })
  return f
}
const settle = (ms = 1800) => page.waitForTimeout(ms)

await selectVehicle('R002')
await page.waitForSelector('[data-testid="scene-map"] image.scene-base[href]', { timeout: 15000 })
await settle(2500)

if (scenario === 'first') {
  for (const [w, h] of [
    [1366, 768],
    [1680, 900],
    [1920, 1080],
  ]) {
    await page.setViewportSize({ width: w, height: h })
    await settle(1500)
    const f = await shot(`corp_default_${w}x${h}`)
    check(`scene_shown_${w}`, f.kind === 'scene' && f.layer === 'OPERATIONAL' && f.image_loaded, f.layer)
    check(`nine_points_${w}`, f.points?.length === 9, f.points?.length)
  }
  await page.setViewportSize({ width: 1680, height: 900 })
  await settle(800)
  await page.getByRole('button', { name: '原始图' }).click()
  await page.waitForSelector('[data-testid="scene-map"][data-layer="RAW"] image.scene-base[href]')
  await settle(800)
  const raw = await shot('raw_layer')
  check('raw_layer', raw.layer === 'RAW' && raw.image_sha !== facts.shots[0].map.image_sha, raw.image_sha)
  await page.getByRole('button', { name: '运营图' }).click()
  await settle(600)
  // zoom with the wheel at WP04 then pan by dragging
  const wp = page.locator('.scene-point[data-code="WP04"]')
  const box = await wp.boundingBox()
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  for (let i = 0; i < 4; i++) await page.mouse.wheel(0, -200)
  await settle(500)
  const zoomed = await shot('zoom_wp04')
  const after = await wp.boundingBox()
  check('zoom_keeps_cursor_point', Math.abs(after.x + after.width / 2 - (box.x + box.width / 2)) < 6, {
    box,
    after,
  })
  await page.mouse.move(800, 450)
  await page.mouse.down()
  await page.mouse.move(600, 380, { steps: 8 })
  await page.mouse.up()
  await settle(400)
  const panned = await shot('pan')
  check('pan_moved_viewbox', panned.viewbox !== zoomed.viewbox, [zoomed.viewbox, panned.viewbox])
  await page.getByRole('button', { name: '全图' }).click()
  await settle(400)
  const full = await shot('full_map')
  const fv = full.viewbox.split(' ').map(Number)
  check('full_contains_image', fv[0] <= 0 && fv[1] <= 0 && fv[0] + fv[2] >= 2122 && fv[1] + fv[3] >= 1909, fv)
  await page.getByRole('button', { name: '默认视窗' }).click()
  await settle(400)
  const follow = page.getByRole('button', { name: '车辆跟随' })
  if (await follow.isEnabled()) {
    await follow.click()
    await settle(2500)
    const f = await shot('follow')
    check('follow_pressed', (await follow.getAttribute('aria-pressed')) === 'true', f.pose_state)
  } else {
    facts.follow_disabled_reason = (await mapFacts()).status
  }
  await page.getByRole('button', { name: '默认视窗' }).click()
  await settle(400)
  await page.locator('.scene-point[data-code="WP04"]').click()
  await settle(500)
  await shot('select_wp04', { bar: await page.locator('[data-testid="scene-point-bar"]').textContent() })
  // A→B→A: R002 → R001 → R002 quickly; the last vehicle's own map must win
  await selectVehicle('R001')
  await settle(1500)
  const r001 = await shot('r001_legacy')
  check('r001_legacy_map', r001.kind === 'legacy', r001)
  await selectVehicle('R002')
  await selectVehicle('R001')
  await selectVehicle('R002')
  await settle(2500)
  const aba = await shot('aba_final_r002')
  check('aba_final_is_r002_scene', aba.kind === 'scene' && aba.scene_id === sceneId, aba.scene_id)
} else {
  const f = await shot(`${scenario}_1680x900`)
  facts.state = f
  if (scenario === 'mismatch') check('mismatch_hidden', f.identity === 'MISMATCH' && !f.robot && !f.ghost, f)
  if (scenario === 'offline')
    check('offline_no_live_robot', !f.robot && ['UNKNOWN', 'OFFLINE', 'STALE'].includes(f.pose_state), f)
  if (scenario === 'fire') {
    await page.waitForSelector('[data-testid="scene-fire-unlocated"]', { timeout: 20000 })
    await settle(800)
    const g = await shot('fire_unlocated_1680x900')
    check('fire_unlocated_chip', /未在本地图定位/.test(g.status), g.status)
    check('safety_not_covered', facts.shots.at(-1).safety.ok, facts.shots.at(-1).safety)
    await page.setViewportSize({ width: 1366, height: 768 })
    await settle(1000)
    const s = await shot('fire_unlocated_1366x768')
    check('safety_not_covered_1366', facts.shots.at(-1).safety.ok, s.status)
  }
}
facts.scene_id = sceneId
writeFileSync(join(out, `facts_${scenario}.json`), JSON.stringify(facts, null, 2))
const failed = Object.entries(facts.checks).filter(([, v]) => !v.ok)
console.log(
  JSON.stringify({
    scenario,
    shots: facts.shots.length,
    checks: Object.keys(facts.checks).length,
    failed: failed.map(([k]) => k),
    errors: facts.errors,
  }),
)
await browser.close()
process.exit(failed.length || facts.errors.length ? 1 : 0)
