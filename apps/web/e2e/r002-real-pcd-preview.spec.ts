import fs from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'

const REAL_PCD_SHA256 = 'a0bdd4efec1d44a0331972002996cec09ad96bb588f239c2f4d43bb7c41b26e9'
const FIXTURE_PCD = process.env.R002_PCD_FIXTURE || ''
const REQUIRE_REAL_PCD = process.env.R002_REQUIRE_REAL_PCD === '1'
const OUTPUT_DIR = process.env.R002_E2E_OUTPUT_DIR || ''
const E2E_USERNAME = process.env.E2E_USERNAME || 'fixc_e2e_admin'
const E2E_PASSWORD = process.env.E2E_PASSWORD || 'FixCE2E#2026!'
const E2E_VEHICLE_ID = process.env.E2E_VEHICLE_ID || ''

test.use({
  launchOptions: {
    args: ['--enable-webgl', '--ignore-gpu-blocklist'],
  },
})

test.describe('MAP-REAL-DATA-01: Real outdoor_3d_loc.pcd MonitorView WebGL2 E2E', () => {
  test('real 2D PGM baseline, dev PCD loader, WebGL2 non-empty pixels, GPU perf, isolation, fallback, 10x switch, zero downlink', async ({
    page,
  }) => {
    if (REQUIRE_REAL_PCD && (!FIXTURE_PCD || !fs.existsSync(FIXTURE_PCD))) {
      throw new Error('R002_REAL_PCD_FIXTURE_REQUIRED')
    }
    test.skip(!FIXTURE_PCD || !fs.existsSync(FIXTURE_PCD), 'R002_PCD_FIXTURE not provided')
    test.setTimeout(40_000)

    const pageErrors: string[] = []
    const consoleErrors: string[] = []
    const downlinkCalls: Array<{ method: string; url: string }> = []

    page.on('pageerror', (err) => pageErrors.push(err.message))
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text())
    })
    page.on('request', (req) => {
      const m = req.method().toUpperCase()
      const u = req.url()
      if (
        m !== 'GET' &&
        m !== 'HEAD' &&
        m !== 'OPTIONS' &&
        /\/(commands|missions|tasks|dispatch|points|parking-slots|publish)\b/i.test(u)
      ) {
        downlinkCalls.push({ method: m, url: u })
      }
    })

    await page.setViewportSize({ width: 1920, height: 1080 })
    if (E2E_VEHICLE_ID) {
      await page.addInitScript((vid) => {
        window.localStorage.setItem('firebot.active_vehicle_id', vid)
      }, E2E_VEHICLE_ID)
    }

    // 1. Login via real UI
    await page.goto('/login')
    await page.locator('input[type="text"], input[name="username"]').first().fill(E2E_USERNAME)
    await page.locator('input[type="password"]').first().fill(E2E_PASSWORD)
    await page.locator('button[type="submit"]').first().click()
    await page.waitForURL((url) => !url.pathname.includes('/login'), { timeout: 15_000 })
    await page.goto('/')

    // 2. WP0: Select target vehicle (SIM-R002) and verify real 2D SceneMapCanvas baseline
    const mapPanel = page.locator('.operations-map-panel')
    await expect(mapPanel).toBeVisible({ timeout: 15_000 })
    if (E2E_VEHICLE_ID) {
      const vehSelect = page.getByRole('combobox', { name: '车辆' }).first()
      if (await vehSelect.isVisible({ timeout: 5_000 }).catch(() => false)) {
        await vehSelect.selectOption(E2E_VEHICLE_ID)
      }
    }
    const map2d = page.getByTestId('scene-map').first()
    await expect(map2d).toBeVisible({ timeout: 15_000 })
    await expect(map2d).toHaveAttribute('data-asset-state', 'READY', { timeout: 15_000 })
    const baseline2d = await map2d.evaluate((el) => ({
      assetState: el.getAttribute('data-asset-state'),
      assetSource: el.getAttribute('data-asset-source'),
      gridLoaded: el.getAttribute('data-grid-loaded') ?? el.querySelector('image')?.getAttribute('href') ? 'true' : 'false',
    }))
    if (OUTPUT_DIR) {
      fs.mkdirSync(OUTPUT_DIR, { recursive: true })
      await page.screenshot({ path: path.join(OUTPUT_DIR, '01_monitor_2d_real_pgm.png') })
    }

    // 3. WP2 #8/#9: Clicking 3D with NO base geometry must immediately fall back to 2D (even if slots exist)
    await page.getByTestId('monitor-view-3d').click()
    await expect(page.getByTestId('monitor-3d-fallback-banner')).toBeVisible({ timeout: 5_000 })
    await expect(page.getByTestId('monitor-3d-fallback-banner')).toContainText('NO_BASE_GEOMETRY')
    await expect(map2d).toBeVisible()

    // 4. WP1 + WP2: Upload real outdoor_3d_loc.pcd via dev file picker
    const tUploadStart = Date.now()
    await page.getByTestId('dev-pcd-file-input').setInputFiles(FIXTURE_PCD)

    const vp3d = page.getByTestId('monitor-scene-viewport-3d')
    await expect(vp3d).toBeVisible({ timeout: 20_000 })
    // Wait until final 0.3m LOD is ready
    await expect(vp3d).toHaveAttribute('data-pcd-voxel-m', '0.3', { timeout: 20_000 })
    const tFirst03mMs = Date.now() - tUploadStart

    // Assert real PCD identity, counts, WebGL2 renderer, and SAMPLE_PREVIEW isolation
    await expect(vp3d).toHaveAttribute('data-mode', '3D')
    await expect(vp3d).toHaveAttribute('data-renderer', 'WEBGL2')
    await expect(vp3d).toHaveAttribute('data-pcd-sha256', REAL_PCD_SHA256)
    await expect(vp3d).toHaveAttribute('data-pcd-raw-points', '1108597')
    await expect(vp3d).toHaveAttribute('data-sample-isolated', 'true')
    await expect(page.getByTestId('detached-identity-banner')).toContainText(
      'SAMPLE_PREVIEW / DETACHED / NAVIGATION_USE=false',
    )
    // WP3: Zero slot buttons in SAMPLE_PREVIEW
    await expect(vp3d.locator('[data-testid^="slot-"]')).toHaveCount(0)

    const attrs03 = await vp3d.evaluate((el) => ({
      sha256: el.getAttribute('data-pcd-sha256'),
      rawPoints: Number(el.getAttribute('data-pcd-raw-points') || 0),
      lodPoints: Number(el.getAttribute('data-pcd-lod-points') || 0),
      gpuPoints: Number(el.getAttribute('data-gpu-pcd-points') || 0),
      voxelM: Number(el.getAttribute('data-pcd-voxel-m') || 0),
      renderer: el.getAttribute('data-renderer'),
      gpuRenderer: el.getAttribute('data-gpu-renderer'),
      fallback: el.getAttribute('data-fallback'),
    }))
    expect(attrs03.lodPoints).toBeGreaterThan(50_000)
    expect(attrs03.gpuPoints).toBe(attrs03.lodPoints)

    // 5. Real WebGL2 readPixels proof (non-empty drawn pixels)
    const pixelCheck03 = await vp3d.locator('canvas.vp-canvas').evaluate((canvas: HTMLCanvasElement) => {
      const gl = canvas.getContext('webgl2')
      if (!gl) return { ok: false, nonBgPixels: 0, totalPixels: 0 }
      const w = canvas.width
      const h = canvas.height
      const buf = new Uint8Array(w * h * 4)
      gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf)
      let nonBg = 0
      for (let i = 0; i < buf.length; i += 4) {
        if (Math.abs(buf[i] - 20) > 6 || Math.abs(buf[i + 1] - 25) > 6 || Math.abs(buf[i + 2] - 35) > 6) {
          nonBg++
        }
      }
      return { ok: true, nonBgPixels: nonBg, totalPixels: w * h }
    })
    expect(pixelCheck03.ok).toBe(true)
    expect(pixelCheck03.nonBgPixels).toBeGreaterThan(5_000)

    // Click on point cloud canvas -> MUST NOT trigger any downlink request
    const box = await vp3d.locator('canvas.vp-canvas').boundingBox()
    if (box) {
      await page.mouse.click(box.x + box.width * 0.5, box.y + box.height * 0.5)
    }

    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '02_monitor_3d_real_pcd_03m_sw.png') })
    }

    // Measure 0.3m LOD real GPU frame timing (60 interactive drag/RAF frames)
    const perf03 = await page.evaluate(async () => {
      const intervals: number[] = []
      let last = performance.now()
      const canvas = document.querySelector('[data-testid="monitor-scene-viewport-3d"] canvas') as HTMLCanvasElement | null
      await new Promise<void>((resolve) => {
        let frames = 0
        function step(now: number) {
          intervals.push(now - last)
          last = now
          if (canvas) {
            canvas.dispatchEvent(new WheelEvent('wheel', { deltaY: frames % 2 === 0 ? -10 : 10, bubbles: true }))
          }
          frames++
          if (frames >= 60) resolve()
          else requestAnimationFrame(step)
        }
        requestAnimationFrame(step)
      })
      const sorted = [...intervals].sort((a, b) => a - b)
      const medianMs = sorted[Math.floor(sorted.length / 2)] || 16.67
      const p95Ms = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))] || 16.67
      return {
        frames: intervals.length,
        medianIntervalMs: Math.round(medianMs * 100) / 100,
        p95IntervalMs: Math.round(p95Ms * 100) / 100,
        fpsMedian: Math.round((1000 / Math.max(0.1, medianMs)) * 10) / 10,
      }
    })
    expect(perf03.fpsMedian).toBeGreaterThanOrEqual(30)
    expect(perf03.p95IntervalMs).toBeLessThanOrEqual(50)

    // TOP view screenshot
    await page.getByTestId('corner-TOP').click()
    await page.waitForTimeout(150)
    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '03_monitor_3d_real_pcd_03m_top.png') })
    }

    // Switch to 0.5m LOD and measure
    await page.getByTestId('dev-pcd-voxel-select').selectOption('0.5')
    await expect(vp3d).toHaveAttribute('data-pcd-voxel-m', '0.5', { timeout: 10_000 })
    await page.getByTestId('corner-SW').click()
    await page.waitForTimeout(150)
    const lod05Points = Number((await vp3d.getAttribute('data-pcd-lod-points')) || 0)
    expect(lod05Points).toBeGreaterThan(10_000)
    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '04_monitor_3d_real_pcd_05m.png') })
    }

    const perf05 = await page.evaluate(async () => {
      const intervals: number[] = []
      let last = performance.now()
      const canvas = document.querySelector('[data-testid="monitor-scene-viewport-3d"] canvas') as HTMLCanvasElement | null
      await new Promise<void>((resolve) => {
        let frames = 0
        function step(now: number) {
          intervals.push(now - last)
          last = now
          if (canvas) {
            canvas.dispatchEvent(new WheelEvent('wheel', { deltaY: frames % 2 === 0 ? -10 : 10, bubbles: true }))
          }
          frames++
          if (frames >= 60) resolve()
          else requestAnimationFrame(step)
        }
        requestAnimationFrame(step)
      })
      const sorted = [...intervals].sort((a, b) => a - b)
      const medianMs = sorted[Math.floor(sorted.length / 2)] || 16.67
      const p95Ms = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))] || 16.67
      return {
        frames: intervals.length,
        medianIntervalMs: Math.round(medianMs * 100) / 100,
        p95IntervalMs: Math.round(p95Ms * 100) / 100,
        fpsMedian: Math.round((1000 / Math.max(0.1, medianMs)) * 10) / 10,
      }
    })

    // 5b. WP5: 2D + PCD BEV diagnostic overlay (same SVG viewBox & SceneGrid.worldToUv)
    await page.getByTestId('monitor-view-2d').click()
    await expect(map2d).toBeVisible()
    await page.getByTestId('dev-pcd-2d-toggle').click()
    await expect(map2d).toHaveAttribute('data-pcd-bev-active', 'true', { timeout: 5_000 })
    await expect(page.getByTestId('scene-2d-pcd-preview-banner')).toContainText('SAMPLE_PREVIEW / DETACHED')
    const bevDrawn = Number((await map2d.getAttribute('data-pcd-bev-drawn')) || 0)
    expect(bevDrawn).toBeGreaterThan(10_000)
    if (OUTPUT_DIR) {
      await page.screenshot({ path: path.join(OUTPUT_DIR, '05_monitor_2d_pcd_bev_overlay.png') })
    }
    await page.getByTestId('dev-pcd-2d-toggle').click()
    await expect(map2d).toHaveAttribute('data-pcd-bev-active', 'false')
    await expect(map2d).toHaveAttribute('data-asset-state', 'READY')

    // 6. Negative test: Wrong SHA / corrupt PCD -> CHECKSUM_MISMATCH fallback to real 2D
    await page.getByTestId('dev-pcd-file-input').setInputFiles({
      name: 'wrong_sha_sample.pcd',
      mimeType: 'application/octet-stream',
      buffer: Buffer.from('VERSION 0.7\nFIELDS x y z intensity\nDATA binary\n1234', 'utf-8'),
    })
    await expect(mapPanel).toHaveAttribute('data-pcd-sample-state', 'CHECKSUM_MISMATCH', { timeout: 10_000 })
    await expect(page.getByTestId('monitor-3d-fallback-banner')).toContainText('CHECKSUM_MISMATCH')
    await expect(map2d).toBeVisible()
    await expect(map2d).toHaveAttribute('data-asset-state', 'READY')

    // 7. 10x view / corner / reload / clear stress test (zero stale GPU residue)
    await page.getByTestId('dev-pcd-file-input').setInputFiles(FIXTURE_PCD)
    await expect(vp3d).toBeVisible({ timeout: 20_000 })
    for (let i = 0; i < 10; i++) {
      await page.getByTestId('monitor-view-2d').click()
      await expect(map2d).toBeVisible()
      await page.getByTestId('monitor-view-3d').click()
      await expect(vp3d).toBeVisible()
      const corners = ['NW', 'NE', 'SE', 'SW', 'TOP'] as const
      await page.getByTestId(`corner-${corners[i % corners.length]}`).click()
    }
    await page.getByTestId('dev-pcd-clear').click()
    await expect(mapPanel).toHaveAttribute('data-pcd-sample-state', 'IDLE')
    await expect(map2d).toBeVisible()

    // Zero downlink calls & zero page errors
    expect(downlinkCalls).toEqual([])
    expect(pageErrors).toEqual([])

    const report = {
      baseline_2d: baseline2d,
      real_pcd: attrs03,
      lod_0_5m_points: lod05Points,
      first_0_3m_visible_ms: tFirst03mMs,
      webgl2_readpixels_0_3m: pixelCheck03,
      perf_0_3m: perf03,
      perf_0_5m: perf05,
      bev_2d_pcd_drawn_points: bevDrawn,
      fallback_empty_ok: true,
      fallback_checksum_mismatch_ok: true,
      ten_cycle_switch_ok: true,
      downlink_calls: downlinkCalls,
      page_errors: pageErrors,
      console_errors: consoleErrors,
    }
    console.info('R002_REAL_PCD_E2E_JSON=' + JSON.stringify(report))
    if (OUTPUT_DIR) {
      fs.writeFileSync(path.join(OUTPUT_DIR, 'r002_real_pcd_e2e.json'), JSON.stringify(report, null, 2))
    }
  })
})
