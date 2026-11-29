/* global process, console, document, fetch */
// WEB-R3 real media stack acceptance (loopback: MediaMTX 1.18.2 + API authorize hook + 4
// synthetic H.264 sources published with per-vehicle derived credentials).
// RGB + thermal on R001; switch to R002 (no stream of the previous vehicle shown); unauthorised
// WHEP refused; expired ticket refused; one stream disconnected while the other keeps playing.
// usage: node scripts/r3-media-flow.mjs <outDir>
import { chromium } from '@playwright/test'
import assert from 'node:assert/strict'
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { login } from './r1c-login.mjs'

const base = process.env.CAPTURE_BASE_URL || ''
if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(base)) process.exit(2)
const out = process.argv[2]
const steps = []
const ok = (name, extra = {}) => {
  steps.push({ name, ok: true, ...extra })
  console.log('PASS', name, JSON.stringify(extra).slice(0, 200))
}
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  args: ['--no-sandbox', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required'],
})
const ctx = await browser.newContext({
  baseURL: base,
  viewport: { width: 1680, height: 900 },
  locale: 'zh-CN',
})
const page = await ctx.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e)))
const token = await login(ctx, page)
const auth = { Authorization: `Bearer ${token}` }

// ---- server-side refusals
const t = await page.request.post('/api/v1/media/tickets', {
  headers: auth,
  data: { stream_id: 'R001-roof_rgb' },
})
assert.ok(t.ok())
const ticket = await t.json()
assert.ok(!ticket.playback_url.includes('token='))
const anon = await page.request.post(ticket.playback_url, {
  headers: { 'content-type': 'application/sdp' },
  data: 'v=0',
})
assert.equal(anon.status(), 401)
ok('whep_anonymous_401', { status: anon.status(), url: ticket.playback_url })
const forged = await page.request.post(ticket.playback_url, {
  headers: { 'content-type': 'application/sdp', Authorization: 'Bearer forged-ticket' },
  data: 'v=0',
})
assert.equal(forged.status(), 401)
ok('whep_forged_ticket_401', { status: forged.status() })
await page.waitForTimeout(2600) // MEDIA_TICKET_SECONDS=2 on the test stack
const expired = await page.request.post(ticket.playback_url, {
  headers: { 'content-type': 'application/sdp', Authorization: `Bearer ${ticket.ticket ?? ticket.token}` },
  data: 'v=0',
})
assert.equal(expired.status(), 401)
ok('whep_expired_ticket_401', { status: expired.status() })
const other = await page.request.post('/api/v1/media/tickets', {
  headers: auth,
  data: { stream_id: 'NOPE-roof_rgb' },
})
assert.ok(other.status() >= 400)
ok('ticket_for_unregistered_stream_refused', { status: other.status() })

// ---- browser playback
async function cards() {
  return page.evaluate(() =>
    [...document.querySelectorAll('.video-card')].map((c) => ({
      text: c.textContent.replace(/\s+/g, ' ').trim().slice(0, 60),
      live: Boolean(c.querySelector('.video-live-tag')),
      frame: c.querySelector('video')?.getAttribute('data-first-frame'),
      w: c.querySelector('video')?.videoWidth ?? 0,
    })),
  )
}
async function connectAll() {
  for (let i = 0; i < 4; i++) {
    const btn = page.locator('.video-card button', { hasText: '连接视频' }).first()
    if (!(await btn.count())) break
    await btn.click()
    await page.waitForTimeout(800)
  }
  await page.waitForFunction(
    () => document.querySelectorAll('.video-card .video-live-tag').length >= 2,
    null,
    {
      timeout: 25000,
    },
  )
  await page.waitForTimeout(1200)
}
await page.goto('/monitor')
await page.getByTestId('console-vehicle').selectOption('R001')
await page.waitForTimeout(1500)
await connectAll()
let c = await cards()
assert.ok(
  c.every((x) => x.live && x.frame === 'yes' && x.w > 0),
  JSON.stringify(c),
)
await page.screenshot({ path: join(out, 'media_r001_two_live.png') })
ok('r001_rgb_and_thermal_live_first_frame', { cards: c })

// switch vehicle: R001 players are torn down; R002 starts disconnected (no stale R001 frames)
const sessionsBefore = await (await page.request.get('/api/v1/media/sessions', { headers: auth })).status()
await page.goto('/monitor')
await page.getByTestId('console-vehicle').selectOption('R002')
await page.waitForTimeout(1500)
c = await cards()
assert.ok(
  c.every((x) => !x.live),
  JSON.stringify(c),
)
ok('switch_to_r002_shows_no_r001_video', { cards: c, sessions_api: sessionsBefore })
await connectAll()
c = await cards()
assert.ok(c.every((x) => x.live && x.w > 0))
await page.screenshot({ path: join(out, 'media_r002_two_live.png') })
ok('r002_both_live', { cards: c })
// single-stream disconnect: kick the R002 thermal publisher at MediaMTX (the synthetic source is
// not restarted on this stack) -> the thermal card leaves LIVE, the RGB card keeps playing
const path = await (await fetch('http://127.0.0.1:9997/v3/paths/get/R002-roof_thermal')).json()
const kick = await fetch(`http://127.0.0.1:9997/v3/rtspsessions/kick/${path.source.id}`, { method: 'POST' })
assert.ok(kick.ok, `kick ${kick.status}`)
await page.waitForFunction(() => document.querySelectorAll('.video-card .video-live-tag').length < 2, null, {
  timeout: 30000,
})
await page.waitForTimeout(1500)
c = await cards()
const rgbStillLive = c[0].live
const thermal = c[1]
await page.screenshot({ path: join(out, 'media_r002_thermal_disconnected.png') })
assert.ok(rgbStillLive && !thermal.live, JSON.stringify(c))
ok('single_stream_disconnect_isolated', { cards: c })

// WEB-R4: real recovery — the publisher comes back (MEDIA_RESTART_CMD restarts the synthetic
// R002 thermal source on this stack) and the card returns to LIVE by its bounded auto-reconnect,
// without any operator click; then leaving the console releases every WHEP session.
if (process.env.MEDIA_RESTART_CMD) {
  const { spawn } = await import('node:child_process')
  const child = spawn('sh', ['-c', process.env.MEDIA_RESTART_CMD], { stdio: 'ignore', detached: true })
  child.unref()
  const recovered = await page
    .waitForFunction(() => document.querySelectorAll('.video-card .video-live-tag').length === 2, null, {
      timeout: 20000,
    })
    .then(() => true)
    .catch(() => false)
  c = await cards()
  await page.screenshot({ path: join(out, 'media_r002_thermal_recovered.png') })
  assert.ok(recovered && c.every((x) => x.live), JSON.stringify(c))
  ok('thermal_auto_reconnect_after_publisher_returns', { cards: c })
  const before = await (await fetch('http://127.0.0.1:9997/v3/webrtcsessions/list')).json()
  await page.goto('/tasks')
  await page.waitForTimeout(2500)
  const after = await (await fetch('http://127.0.0.1:9997/v3/webrtcsessions/list')).json()
  assert.ok(after.itemCount === 0, `webrtc sessions left: ${after.itemCount}`)
  ok('players_released_on_leave', { sessions_before: before.itemCount, sessions_after: after.itemCount })
}
writeFileSync(join(out, 'media_flow.json'), JSON.stringify({ steps, errors }, null, 2))
console.log(JSON.stringify({ steps: steps.length, errors }))
await browser.close()
process.exit(errors.length ? 1 : 0)
