/* global process, console, document, crypto */
// WEB-R3 business flows 6/7/8/9 on the isolated loopback stack (R001 legacy map + mock robots).
//  6 fire alarm: mock-robot fire alarm -> console banner -> acknowledge -> confirm -> resolve ->
//    timeline + actions (who / when) -> leaves the active list.
//  7 manual lease mutual exclusion + safety freeze: task buttons frozen, stop/estop entry present.
//  8 scheduled plan: create (PREVIEW_ONLY) -> time preview -> preview-run history -> enable refused.
//  9 R001 legacy regression: legacy map + slot selection still work on the console.
// usage: node scripts/r3-business-flows.mjs <outDir>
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
  console.log('PASS', name, JSON.stringify(extra).slice(0, 220))
}
const browser = await browserLaunch()
async function browserLaunch() {
  return chromium.launch({ executablePath: process.env.CHROME_PATH, args: ['--no-sandbox'] })
}
const ctx = await browser.newContext({
  baseURL: base,
  viewport: { width: 1680, height: 900 },
  locale: 'zh-CN',
})
const page = await ctx.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e)))
const token = await login(ctx, page)
const H = { Authorization: `Bearer ${token}` }
const api = {
  get: async (p) => (await page.request.get(`/api/v1${p}`, { headers: H })).json(),
  post: (p, data, extra = {}) => page.request.post(`/api/v1${p}`, { headers: { ...H, ...extra }, data }),
}
const shot = (n) => page.screenshot({ path: join(out, `biz_${n}.png`) })

// ---------------- 9 R001 legacy regression
await page.goto('/monitor')
await page.getByTestId('console-vehicle').selectOption('R001')
await page.waitForTimeout(2500)
await page.waitForSelector('svg[aria-label="停车场二维态势地图"]')
const slot = page.locator('.slot-group').first()
await slot.click()
await page.waitForTimeout(500)
const bar = await page.locator('.map-selection-bar').innerText()
assert.match(bar, /已选择/)
await shot('f9_r001_legacy_slot_selected')
ok('f9_r001_legacy_map_and_slot_selection', { bar: bar.replace(/\s+/g, ' ').slice(0, 80) })
await page.locator('.map-selection-bar .text-button', { hasText: '取消' }).click()

// ---------------- 6 fire alarm lifecycle (mock-robot reports a fire after MOCK_FIRE_AFTER_SECONDS)
let alarm
for (let i = 0; i < 40 && !alarm; i++) {
  const list = await api.get('/alarms?active=true')
  alarm = list.find((a) => a.robot_vehicle_id === 'R001' || a.detection_method !== 'MANUAL')
  if (!alarm) await page.waitForTimeout(500)
}
assert.ok(alarm, 'mock fire alarm not received')
await page.reload()
await page.waitForTimeout(2000)
const banner = await page.locator('#workspace-alert').innerText()
await shot('f6_alarm_banner')
ok('f6_alarm_received_and_banner', {
  event: alarm.event_code,
  state: alarm.state,
  banner: banner.slice(0, 60),
})
for (const action of ['acknowledge', 'confirm', 'resolve']) {
  const r = await api.post(`/alarms/${alarm.id}/${action}`, { note: `R3 验收：${action}` })
  assert.ok(r.ok(), `${action} ${r.status()}`)
}
const timeline = await api.get(`/alarms/${alarm.id}/timeline`)
const actions = await api.get(`/alarms/${alarm.id}/actions`)
const active = await api.get('/alarms?active=true')
assert.ok(!active.some((a) => a.id === alarm.id))
assert.deepEqual(
  actions.map((a) => a.action),
  ['ALARM_ACKNOWLEDGED', 'ALARM_CONFIRMED', 'ALARM_RESOLVED'],
)
assert.ok(actions.every((a) => a.actor && a.created_at))
await page.goto('/alarms')
await page.waitForTimeout(1500)
await shot('f6_alarms_page_after_resolve')
ok('f6_ack_confirm_resolve_archived_with_actor', {
  timeline: timeline.map((t) => t.state),
  actions: actions.map((a) => `${a.action}:${a.actor}`),
})
const dup = await api.post(`/alarms/${alarm.id}/acknowledge`, {})
assert.equal(dup.status(), 409)
ok('f6_terminal_alarm_refuses_transition', { status: dup.status() })

// ---------------- 7 manual lease exclusivity + safety freeze
const second = await browser.newContext({ baseURL: base })
const p2 = await second.newPage()
const t2 = await login(second, p2)
const l1 = await api.post('/robots/R001/manual-lease', { control_session_id: crypto.randomUUID() })
const l2 = await p2.request.post('/api/v1/robots/R001/manual-lease', {
  headers: { Authorization: `Bearer ${t2}` },
  data: { control_session_id: crypto.randomUUID() },
})
assert.equal(l1.status(), 201)
assert.equal(l2.status(), 409)
const rel = await page.request.delete('/api/v1/robots/R001/manual-lease', { headers: H })
assert.ok(rel.ok())
ok('f7_manual_lease_mutually_exclusive', { first: l1.status(), second: l2.status(), release: rel.status() })
await second.close()
await page.goto('/monitor')
await page.getByTestId('console-vehicle').selectOption('R002')
await page.waitForTimeout(2500)
const dock = await page.getByTestId('console-action-bar').innerText()
const ready = await page.evaluate(() => {
  const btn = (re) =>
    [...document.querySelectorAll('[data-testid="console-action-bar"] button')].find((b) =>
      re.test(b.textContent),
    )
  return {
    patrol: !btn(/开始巡检/)?.disabled,
    stop_present: Boolean(btn(/停止/)),
    estop_present: Boolean(btn(/软件急停/)),
    protective: btn(/保护停车/)?.disabled,
  }
})
await shot('f7_r002_frozen_safety_visible')
assert.equal(ready.patrol, false)
assert.ok(ready.stop_present && ready.estop_present)
ok('f7_real_vehicle_tasks_frozen_safety_entries_visible', {
  ready,
  dock: dock.replace(/\s+/g, ' ').slice(0, 160),
})

// ---------------- 8 scheduled plan PREVIEW_ONLY
const snap = await api.get('/monitor/snapshot')
const traj = snap.trajectories[0]
const robot = snap.robots.find((r) => r.vehicle_id === 'R001')
const prev = await api.post('/plans/preview', {
  schedule: { frequency: 'DAILY', time: '08:30' },
  count: 3,
})
const preview = await prev.json()
assert.equal(preview.real_execution, false)
const created = await api.post(
  '/plans',
  {
    name: `R3 验收计划 ${Date.now()}`,
    robot_id: robot.id,
    trajectory_id: traj.id,
    schedule: { frequency: 'WEEKLY', time: '09:00', weekdays: ['MON', 'WED'] },
  },
  { 'Idempotency-Key': crypto.randomUUID() },
)
assert.equal(created.status(), 201, await created.text())
const plan = await created.json()
const run = await api.post(
  `/plans/${plan.id}/preview-run?count=3`,
  {},
  { 'Idempotency-Key': crypto.randomUUID() },
)
assert.equal(run.status(), 201)
const enable = await api.post(`/plans/${plan.id}/enable`, {})
assert.equal(enable.status(), 409)
const detail = await api.get(`/plans/${plan.id}`)
await page.goto('/patrol')
await page.waitForTimeout(1500)
await shot('f8_patrol_plans_preview_only')
ok('f8_plan_preview_only_history_enable_refused', {
  occurrences: preview.occurrences,
  execution_mode: detail.execution_mode ?? plan.execution_mode,
  enable: (await enable.json()).error?.code,
})
writeFileSync(join(out, 'business_flows.json'), JSON.stringify({ steps, errors }, null, 2))
console.log(JSON.stringify({ steps: steps.length, errors }))
await browser.close()
process.exit(errors.length ? 1 : 0)
