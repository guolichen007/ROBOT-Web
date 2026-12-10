import fs from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'

const OUTPUT_DIR = process.env.R002_DT_E2E_OUTPUT_DIR || ''
const E2E_USERNAME = process.env.E2E_USERNAME || 'admin'
const E2E_PASSWORD = process.env.E2E_PASSWORD || 'FixCE2E#2026!'
const E2E_VEHICLE_ID = process.env.E2E_VEHICLE_ID || 'SIM-R002'

test.describe('MAP-HOME-DIGITAL-TWIN PHASE 7: 1920x1080 2D-First Acceptance', () => {
  test('default 2D home, SITE_VISUAL on/off, real slot polygons, PNG vehicle sprite, smooth FOLLOW + manual drag takeover, and lost-lock/identity-change', async ({
    page,
  }) => {
    test.setTimeout(60_000)

    const pageErrors: string[] = []
    const downlinkCalls: Array<{ method: string; url: string }> = []

    page.on('pageerror', (err) => pageErrors.push(err.message))
    page.on('request', (req) => {
      const m = req.method().toUpperCase()
      const u = req.url()
      if (
        m !== 'GET' &&
        m !== 'HEAD' &&
        m !== 'OPTIONS' &&
        /\/(commands|missions|tasks|dispatch)\b/i.test(u)
      ) {
        downlinkCalls.push({ method: m, url: u })
      }
    })

    // Deterministic SIM pose playback state injected into GET /api/v1/scenes/console/SIM-R002
    // (purely read-only UI test playback; never mutates DB or dispatches vehicle commands)
    let poseMode: 'NONE' | 'LIVE' | 'OFFLINE' | 'MISMATCH' = 'NONE'
    let poseStep = 0
    const simWaypoints = [
      { x: 18.0, y: 12.0, theta: 0.0 },
      { x: 24.0, y: 12.0, theta: 0.2 },
      { x: 30.0, y: 15.0, theta: Math.PI / 2 },
      { x: 30.0, y: 22.0, theta: Math.PI / 2 },
    ]

    await page.route(`**/api/v1/scenes/console/${E2E_VEHICLE_ID}**`, async (route) => {
      const resp = await route.fetch()
      const json = await resp.json()
      if (json && json.scene) {
        // Inject deterministic sample parking slots & W/HOME points into the real outdoor_2d.pgm scene
        // if the isolated DB scene has none yet (never mutating DB).
        if (!json.scene.parking_slots || json.scene.parking_slots.length === 0) {
          json.scene.parking_slots = [
            {
              slot_id: 'sim-slot-p01',
              code: 'P01',
              center_x: 18,
              center_y: 6,
              center_yaw: 0,
              enabled: true,
              polygon: [
                { x: 16.5, y: 3.5 },
                { x: 19.5, y: 3.5 },
                { x: 19.5, y: 8.5 },
                { x: 16.5, y: 8.5 },
              ],
            },
            {
              slot_id: 'sim-slot-p02',
              code: 'P02',
              center_x: 22,
              center_y: 6,
              center_yaw: 0,
              enabled: true,
              polygon: [
                { x: 20.5, y: 3.5 },
                { x: 23.5, y: 3.5 },
                { x: 23.5, y: 8.5 },
                { x: 20.5, y: 8.5 },
              ],
            },
            {
              slot_id: 'sim-slot-p03',
              code: 'P03',
              center_x: 26,
              center_y: 6,
              center_yaw: 0,
              enabled: true,
              polygon: [
                { x: 24.5, y: 3.5 },
                { x: 27.5, y: 3.5 },
                { x: 27.5, y: 8.5 },
                { x: 24.5, y: 8.5 },
              ],
            },
          ]
        }
        if (!json.scene.points || json.scene.points.length === 0) {
          json.scene.points = [
            { point_id: 'sim-pt-w04', code: 'W04', kind: 'RETURN_HOME', x: 14, y: 12, yaw: 0, slot_id: null },
            { point_id: 'sim-pt-w01', code: 'W01', kind: 'WAYPOINT', x: 32, y: 12, yaw: 0, slot_id: null },
          ]
          json.scene.routes = [
            { route_id: 'sim-rt-1', code: 'R1', points: [{ point_id: 'sim-pt-w04' }, { point_id: 'sim-pt-w01' }] },
          ]
        }

        const nowIso = new Date().toISOString()
        const wp = simWaypoints[Math.min(poseStep, simWaypoints.length - 1)]
        if (poseMode === 'LIVE') {
          json.map_identity = {
            ...json.map_identity,
            state: 'MATCH',
            reason: 'MATCH',
          }
          json.pose = {
            ...json.pose,
            state: 'LIVE',
            x: wp.x,
            y: wp.y,
            theta: wp.theta,
            frame_id: 'map',
            boot_id: 'boot-sim-r002-map-real-01',
            source: 'SIM_PLAYBACK',
            observed_at: nowIso,
            received_at: nowIso,
            age_s: 0.1,
            observed_age_s: 0.1,
            reasons: [],
          }
        } else if (poseMode === 'OFFLINE') {
          json.pose = {
            ...json.pose,
            state: 'OFFLINE',
            x: wp.x,
            y: wp.y,
            theta: wp.theta,
            frame_id: 'map',
            boot_id: 'boot-sim-r002-map-real-01',
            received_at: nowIso,
            reasons: ['VEHICLE_OFFLINE'],
          }
        } else if (poseMode === 'MISMATCH') {
          json.map_identity = {
            ...json.map_identity,
            state: 'MISMATCH',
            reason: 'MAP_CODE_MISMATCH',
          }
          json.pose = {
            ...json.pose,
            state: 'HIDDEN',
            x: wp.x,
            y: wp.y,
            theta: wp.theta,
            frame_id: 'map',
            boot_id: 'boot-sim-r002-other-boot',
            reasons: ['MAP_MISMATCH'],
          }
        }
      }
      await route.fulfill({ response: resp, json })
    })

    await page.setViewportSize({ width: 1920, height: 1080 })
    if (OUTPUT_DIR) fs.mkdirSync(OUTPUT_DIR, { recursive: true })

    // Login
    await page.goto('/login')
    await page.locator('input[type="text"], input[name="username"]').first().fill(E2E_USERNAME)
    await page.locator('input[type="password"]').first().fill(E2E_PASSWORD)
    await page.locator('button[type="submit"]').first().click()
    await page.waitForURL((url) => !url.pathname.includes('/login'), { timeout: 15_000 })
    await page.goto('/')

    await expect(page.locator('.operations-map-panel')).toBeVisible({ timeout: 15_000 })
    const vehSelect = page.getByRole('combobox', { name: '车辆' }).first()
    await expect(vehSelect).toBeVisible({ timeout: 10_000 })
    await vehSelect.selectOption(E2E_VEHICLE_ID)

    const map2d = page.getByTestId('scene-map').first()
    await expect(map2d).toBeVisible({ timeout: 15_000 })
    await expect(map2d).toHaveAttribute('data-asset-state', 'READY', { timeout: 15_000 })
    await expect(map2d).toHaveAttribute('data-grid-loaded', 'true', { timeout: 15_000 })
    await expect(map2d).toHaveAttribute('data-site-visual-compatible', 'true', { timeout: 15_000 })
    await expect(map2d).toHaveAttribute('data-site-visual-state', 'OFF')

    // 1. Default 2D Home assertions: slots visible WITHOUT labels, points/routes/SITE_VISUAL hidden
    await expect(map2d.locator('[data-testid="scene-slots"] polygon')).toHaveCount(3)
    await expect(map2d.locator('.slot-label')).toHaveCount(0)
    await expect(map2d.locator('.scene-points')).toHaveCount(0)
    await expect(map2d.locator('.scene-route')).toHaveCount(0)
    await expect(map2d.locator('[data-testid="scene-site-visual-layer"]')).toHaveCount(0)

    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '01_home_default_2d.png') })
    }

    // 2. Toggle SITE_VISUAL ON via compact layer menu -> VISIBLE
    await page.getByTestId('layer-menu-trigger').click()
    await page.getByTestId('layer-checkbox-site-visual').check()
    await expect(map2d).toHaveAttribute('data-site-visual-state', 'VISIBLE', { timeout: 10_000 })
    await expect(map2d.locator('[data-testid="scene-site-visual-layer"]')).toHaveCount(1)
    await page.getByTestId('layer-menu-trigger').click() // close menu for clean screenshot

    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '02_site_visual_on.png') })
    }

    // 3. Real parking slot coverage screenshot (reset default view to show tight slot bounds)
    const defaultBtn = map2d.locator('button', { hasText: '默认' }).first()
    if (await defaultBtn.isVisible().catch(() => false)) {
      await defaultBtn.click()
    }
    const defaultVb = await map2d.getAttribute('data-viewbox')
    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '03_real_parking_slots_fit.png') })
    }

    // 4. LIVE PNG Vehicle Sprite position & heading
    poseMode = 'LIVE'
    poseStep = 0
    const liveRobot = map2d.getByTestId('scene-robot')
    await expect(liveRobot).toBeVisible({ timeout: 10_000 })
    await expect(liveRobot).toHaveAttribute('data-sprite-kind', 'png-topdown')
    await expect(liveRobot).toHaveAttribute('data-pose-state', 'LIVE')
    const spriteImg = liveRobot.getByTestId('vehicle-sprite-image')
    await expect(spriteImg).toHaveAttribute('width', '28')
    await expect(spriteImg).toHaveAttribute('height', '42')

    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '04_live_vehicle_sprite_heading.png') })
    }

    // 5. FOLLOW smooth motion + manual drag takeover + manual re-enable
    const followBtn = map2d.locator('button', { hasText: '跟随' }).first()
    await followBtn.click()
    await expect(map2d).toHaveAttribute('data-follow-active', 'true')
    const vbFollowStart = await map2d.getAttribute('data-viewbox')

    poseStep = 2
    await page.waitForTimeout(1600)
    const vbFollowMoved = await map2d.getAttribute('data-viewbox')
    expect(vbFollowMoved).not.toBe(vbFollowStart)

    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '05_follow_motion_and_manual_takeover.png') })
    }

    // Manual drag on map automatically exits FOLLOW
    const mapBox = await map2d.boundingBox()
    expect(mapBox).not.toBeNull()
    await page.mouse.move(mapBox!.x + mapBox!.width * 0.5, mapBox!.y + mapBox!.height * 0.5)
    await page.mouse.down()
    await page.mouse.move(mapBox!.x + mapBox!.width * 0.5 + 80, mapBox!.y + mapBox!.height * 0.5 + 40, {
      steps: 5,
    })
    await page.mouse.up()
    await expect(map2d).toHaveAttribute('data-follow-active', 'false')

    // Re-enable FOLLOW manually
    await followBtn.click()
    await expect(map2d).toHaveAttribute('data-follow-active', 'true')

    // 6. Lost lock (OFFLINE) & identity change (MISMATCH/HIDDEN) immediately exit FOLLOW
    poseMode = 'OFFLINE'
    await expect(map2d).toHaveAttribute('data-follow-active', 'false', { timeout: 10_000 })
    await expect(map2d.getByTestId('scene-robot')).toHaveCount(0)
    await expect(map2d.getByTestId('scene-robot-ghost')).toBeVisible({ timeout: 10_000 })

    poseMode = 'MISMATCH'
    await expect(map2d.getByTestId('scene-robot-ghost')).toHaveCount(0, { timeout: 10_000 })
    await expect(map2d.getByTestId('scene-robot')).toHaveCount(0)

    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '06_lost_lock_and_identity_change.png') })
    }

    expect(downlinkCalls).toEqual([])
    expect(pageErrors).toEqual([])

    const report = {
      viewport: '1920x1080',
      default_2d_ok: true,
      site_visual_compatible: true,
      site_visual_toggled_visible: true,
      default_viewbox: defaultVb,
      follow_viewbox_start: vbFollowStart,
      follow_viewbox_moved: vbFollowMoved,
      manual_drag_exited_follow: true,
      manual_re_enable_follow: true,
      lost_lock_and_identity_change_exited_follow: true,
      downlink_calls: downlinkCalls,
      page_errors: pageErrors,
    }
    console.info('R002_DIGITAL_TWIN_E2E_JSON=' + JSON.stringify(report))
    if (OUTPUT_DIR) {
      fs.writeFileSync(path.join(OUTPUT_DIR, 'r002_digital_twin_e2e.json'), JSON.stringify(report, null, 2))
    }
  })
})
