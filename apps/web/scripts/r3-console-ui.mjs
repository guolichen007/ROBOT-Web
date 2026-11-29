/* global process, console, document, localStorage */
// WEB-R3 real-browser console actions for the SIM mission flows (loopback isolated stack only).
// usage: node scripts/r3-console-ui.mjs <outDir> <vehicle> <action> [arg] [WxH]
//   action: shot <name> | patrol <name> | point <name> <CODE> | home <name> | cancel <name>
//   WEB-R4: dispose <name> <note> (controlled review close) | plain <name> (vehicle without scene)
// Prints one JSON line with what the page actually shows (scene mode, admission, mission strip).
import { chromium } from '@playwright/test'
import { join } from 'node:path'
import { login } from './r1c-login.mjs'

const base = process.env.CAPTURE_BASE_URL || ''
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(base)) {
  console.error(`REFUSED: base must be loopback, got ${base}`)
  process.exit(2)
}
const [out, vehicle, action, name, arg, size] = process.argv.slice(2)
const [w, h] = (size || process.env.SIZE || '1680x900').split('x').map(Number)
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, args: ['--no-sandbox'] })
const ctx = await browser.newContext({ baseURL: base, viewport: { width: w, height: h }, locale: 'zh-CN' })
await ctx.addInitScript((vid) => localStorage.setItem('firebot.activeVehicleId', vid), vehicle)
const page = await ctx.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e)))
await login(ctx, page)
await page.goto('/monitor')
if (action === 'plain') await page.waitForSelector('[data-testid="scene-map-empty"]', { timeout: 20000 })
else await page.waitForSelector('[data-testid="scene-map"] image.scene-base[href]', { timeout: 20000 })
await page.waitForTimeout(2200)
const facts = () =>
  page.evaluate(() => {
    const t = (sel) => document.querySelector(sel)?.textContent?.replace(/\s+/g, ' ').trim() ?? null
    const bar = document.querySelector('[data-testid="console-action-bar"]')
    const btn = (re) => [...(bar?.querySelectorAll('button') ?? [])].find((b) => re.test(b.textContent || ''))
    return {
      mode: t('[data-testid="scene-mode"]'),
      identity: t('[data-testid="scene-identity"]'),
      pose: t('[data-testid="scene-pose"]'),
      pose_state: document.querySelector('[data-testid="scene-map"]')?.getAttribute('data-pose-state'),
      status_bar_pose: t('[data-testid="console-pose"]'),
      patrol_enabled: btn(/开始巡检/) ? !btn(/开始巡检/).disabled : null,
      home_enabled: btn(/返航/) ? !btn(/返航/).disabled : null,
      dock_status: t('.dock-status') ?? t('[data-testid="console-action-bar"] .dock-reason'),
      mission: t('[data-testid="scene-mission-strip"]'),
      mission_status:
        document.querySelector('[data-testid="scene-mission-strip"]')?.getAttribute('data-status') ?? null,
      point_bar: t('[data-testid="scene-point-bar"]'),
      map_empty: t('[data-testid="scene-map-empty"]'),
      toast: t('.toast'),
    }
  })
const shot = async (suffix = '') => page.screenshot({ path: join(out, `${name}${suffix}.png`) })
const result = { action, name, vehicle, viewport: `${w}x${h}` }
if (action === 'shot') {
  await shot()
} else if (action === 'patrol') {
  await page.locator('[data-testid="console-action-bar"] button', { hasText: '开始巡检' }).click()
  await page.waitForSelector('[data-testid="patrol-dialog"]')
  result.dialog = await page.locator('[data-testid="patrol-dialog"]').innerText()
  await shot('_dialog')
  const confirm = page.getByTestId('patrol-confirm')
  result.confirm_enabled = await confirm.isEnabled()
  if (result.confirm_enabled) {
    await confirm.click()
    await page.waitForTimeout(1500)
  }
  await shot()
} else if (action === 'point') {
  await page.locator(`.scene-point[data-code="${arg}"] .point-dot`).click()
  // WEB-R4: points closer than 18 px on screen open a picker instead of a guessed selection
  const picker = page.getByTestId('overlap-picker')
  if (await picker.isVisible().catch(() => false)) {
    result.overlap = await picker
      .locator('button[data-code]')
      .evaluateAll((b) => b.map((x) => x.dataset.code))
    await shot('_overlap')
    await picker.locator(`button[data-code="${arg}"]`).click()
  }
  await page.waitForSelector('[data-testid="scene-point-bar"]')
  await shot('_selected')
  const go = page.getByTestId('scene-point-go')
  result.go_enabled = await go.isEnabled()
  if (result.go_enabled) {
    await go.click()
    await page.waitForTimeout(1500)
  }
  await shot()
} else if (action === 'home') {
  const home = page.locator('[data-testid="console-action-bar"] button', { hasText: '返航' }).first()
  result.home_enabled = await home.isEnabled()
  if (result.home_enabled) {
    await home.click()
    await page.waitForTimeout(1500)
  }
  await shot()
} else if (action === 'plain') {
  await shot()
} else if (action === 'dispose') {
  await page.getByTestId('scene-mission-dispose-open').click()
  await page.getByTestId('dispose-note').fill(arg || '现场确认车辆已停止')
  await page.getByTestId('dispose-inspected').check()
  await shot('_form')
  result.submit_enabled = await page.getByTestId('dispose-submit').isEnabled()
  if (result.submit_enabled) {
    await page.getByTestId('dispose-submit').click()
    await page.waitForTimeout(1800)
  }
  await shot()
} else if (action === 'cancel') {
  await page.getByTestId('scene-mission-cancel').click()
  await page.waitForTimeout(1500)
  await shot()
}
result.facts = await facts()
result.errors = errors
console.log(JSON.stringify(result))
await browser.close()
