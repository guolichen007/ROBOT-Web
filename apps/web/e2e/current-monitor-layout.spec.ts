import { expect, test, type Page } from '@playwright/test'
import { mkdirSync, writeFileSync } from 'node:fs'
import { loginPage } from './helpers/auth'
import { ensureRobotIdle } from './helpers/robot-state'
import { assertControlDockVisible } from './helpers/control-dock'
import { CONSOLE_VIEWPORTS, assertConsoleLayout, assertPanelOnlyOnConsole } from './helpers/console-layout'

// 当前监控布局（current monitor layout）：只校验当前稳定合同，不复刻历史 ui-gate2 几何常量。
// 真实 emergency_stop / reset_estop 未实现，软件急停这里只校验可见性，不做锁存/复位流程。
// 不再包含 alarm smoke browser case：/alarms/manual 创建的是 site-level FireEvent（robot_id=null），
// Monitor 的 activeRobotAlarms 按 selected robot.id 过滤，且 severity=HIGH 不会触发 production
// critical banner（只 primaryAlarm.severity===CRITICAL）。该 case 是 domain contract 本身错误，不是 selector 过时。

test('current monitor layout is stable across common resolutions', async ({ page, request }) => {
  await ensureRobotIdle(request, 'R001')
  await loginPage(page, request)
  for (const viewport of [
    { width: 2048, height: 997 },
    { width: 1920, height: 1080 },
    { width: 1680, height: 900 },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height })

    // 当前稳定合同：主地图 + 车顶实时相机 + dock（state-dependent 动态标签）
    await expect(page.getByRole('heading', { name: '停车场二维地图' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '监控相机', exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: '红外热成像', exact: true })).toBeVisible()
    await assertControlDockVisible(page)

    // 关键区域不溢出、无横向滚动、控制区不被裁切
    const meta = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }))
    expect(meta.scrollWidth).toBeLessThanOrEqual(meta.innerWidth + 2)
    const dock = await page.locator('.operations-command-dock').boundingBox()
    expect(dock).not.toBeNull()
    expect(dock!.y + dock!.height).toBeLessThanOrEqual(viewport.height + 1)
  }
})

// G3-R2：取消独立温度卡片后首页四项指标（状态 / 电池 / 烟雾 / 通信）在桌面单行、移动端 2×2，
// 双路视频（RGB + 热成像）仍同时挂载；KPI 区与视频区不横向溢出视口。
test('four KPI cards without temperature keep desktop and mobile layout', async ({ page, request }) => {
  await ensureRobotIdle(request, 'R001')
  await loginPage(page, request)
  for (const viewport of [
    { width: 1920, height: 1080, columns: 4 },
    { width: 1366, height: 768, columns: 4 },
    { width: 1024, height: 768, columns: 2 },
    { width: 390, height: 844, columns: 2 },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height })
    const kpis = page.locator('.hmi-kpi')
    await expect(kpis).toHaveCount(4)
    await expect(page.locator('[data-kpi="temperature"]')).toHaveCount(0)
    await expect(page.locator('.hmi-kpis')).not.toContainText('温度')
    await expect(page.locator('.hmi-kpis')).not.toContainText('℃')
    await expect(page.locator('.hmi-camera')).toHaveCount(2)
    // 视口切换后头部布局需数帧收敛（状态栏 flex-wrap 级联重排）：
    // 先轮询到 KPI 行数稳定为期望值，再测量几何，避免捕捉中间态
    await expect
      .poll(
        async () => {
          const ys = []
          for (const card of await kpis.all()) ys.push(Math.round((await card.boundingBox())!.y))
          return new Set(ys).size
        },
        { timeout: 5_000 },
      )
      .toBe(4 / viewport.columns)
    const boxes = []
    for (const card of await kpis.all()) boxes.push((await card.boundingBox())!)
    for (const b of boxes) {
      expect(b.width).toBeGreaterThan(60)
      expect(b.x).toBeGreaterThanOrEqual(0)
      expect(b.x + b.width).toBeLessThanOrEqual(viewport.width + 1)
    }
    const video = (await page.locator('.video-surveillance').boundingBox())!
    expect(video.width).toBeGreaterThan(150)
    expect(video.x + video.width).toBeLessThanOrEqual(viewport.width + 1)
  }
})

// WEB-R1C：OWNER 批准布局在三档分辨率上的完整几何验收（与 vehicle-agent-mock 同一 helper），
// 外加“左侧控制面板仅在综合控制台显示，其他页面保持原有导航”。
// 视口切换后头部布局需数帧收敛（状态栏 flex-wrap 级联重排），先等 KPI 行 y 稳定再测量。
async function settleAfterResize(page: Page) {
  await expect
    .poll(
      async () => {
        const before = []
        for (const card of await page.locator('.hmi-kpi').all()) {
          before.push(Math.round((await card.boundingBox())!.y))
        }
        await page.waitForTimeout(100)
        const after = []
        for (const card of await page.locator('.hmi-kpi').all()) {
          after.push(Math.round((await card.boundingBox())!.y))
        }
        return JSON.stringify(before) === JSON.stringify(after)
      },
      { timeout: 5_000 },
    )
    .toBe(true)
}

test('R1C OWNER layout: left control panel, stacked videos, fixed task bar at 3 viewports', async ({
  page,
  request,
}) => {
  await ensureRobotIdle(request, 'R001')
  await loginPage(page, request)
  await expect(page.getByRole('heading', { name: '停车场二维地图' })).toBeVisible()
  for (const viewport of CONSOLE_VIEWPORTS) {
    await page.setViewportSize(viewport)
    await settleAfterResize(page)
    await assertConsoleLayout(page, viewport)
    await page.screenshot({ path: `artifacts/r1c-console-${viewport.width}x${viewport.height}.png` })
  }
  await assertPanelOnlyOnConsole(page)
})

// WEB-HMI-UI-01：设备控制区首屏验收——OWNER 尺寸 1675×1243 为第一验收基准，1366×768 与
// 1920×1080 附加适配。Playwright 真实测量：左侧面板高度、每张设备卡高度、每个按钮
// boundingBox、控制区 scrollHeight/clientHeight、页面滚动位置。所有设备控制按钮一次显示
// 完整，无需滚动；按钮组恒横向单行；不横向溢出、不遮挡左侧导航；详情展开后可正常滚动。
function buttonsOf(page: Page) {
  return page.locator(
    '[data-testid="console-control-panel"] [data-device-action], [data-testid="console-control-panel"] [data-action]',
  )
}

test('WEB-HMI-UI-01 device control buttons all fit the first screen', async ({ page, request }) => {
  test.setTimeout(180_000)
  await ensureRobotIdle(request, 'R001')
  await loginPage(page, request)
  await expect(page.getByRole('heading', { name: '停车场二维地图' })).toBeVisible()

  const viewports = [
    { width: 1675, height: 1243, strict: true },
    { width: 1920, height: 1080, strict: true },
    { width: 1366, height: 768, strict: false },
  ]
  const report: Record<string, unknown> = {}

  for (const viewport of viewports) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height })
    await settleAfterResize(page)
    const panel = page.locator('[data-testid="console-control-panel"]')
    await expect(panel).toBeVisible()
    const nav = page.locator('.sidebar nav[aria-label="主导航"]')
    const scrollBox = (await page.locator('.console-panel-scroll').boundingBox())!
    const panelBox = (await panel.boundingBox())!
    const navBox = (await nav.boundingBox())!

    // 控制区（设备页签）滚动度量：1675×1243（OWNER 基准）与 1920×1080 必须零滚动；
    // 1366×768 为低高度适配（侧栏导航占高），验收项为可滚动触达全部按钮（见下）
    const scrollMetrics = await page.locator('.console-panel-scroll').evaluate((el) => ({
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      scrollTop: el.scrollTop,
    }))
    if (viewport.strict) {
      expect(
        scrollMetrics.scrollHeight,
        `${viewport.width}x${viewport.height}: 设备页签内容应无需滚动（scrollHeight ${scrollMetrics.scrollHeight} vs clientHeight ${scrollMetrics.clientHeight}）`,
      ).toBeLessThanOrEqual(scrollMetrics.clientHeight + 1)
    } else {
      // 适配模式：面板自身可滚动，滚动到底能触达全部按钮（按钮不被裁掉）
      await page.locator('.console-panel-scroll').evaluate((el) => {
        el.scrollTop = el.scrollHeight
      })
      const lastButton = await buttonsOf(page).last().boundingBox()
      expect(lastButton!.y + lastButton!.height).toBeLessThanOrEqual(panelBox.y + panelBox.height + 1)
      await page.locator('.console-panel-scroll').evaluate((el) => {
        el.scrollTop = 0
      })
    }

    // 所有设备控制按钮完整可见（在面板可视范围内，不被裁切）。
    // 严格尺寸（OWNER 基准）要求全部按钮一次可见；低高度适配尺寸先验证滚动触达（上方已测）。
    const buttons = buttonsOf(page)
    const buttonCount = await buttons.count()
    expect(buttonCount).toBeGreaterThanOrEqual(16)
    const buttonBoxes: Array<Record<string, number>> = []
    for (let i = 0; i < buttonCount; i += 1) {
      const box = (await buttons.nth(i).boundingBox())!
      expect(box.width, `button ${i} width`).toBeGreaterThan(30)
      if (viewport.strict) {
        expect(box.y, `button ${i} top inside panel`).toBeGreaterThanOrEqual(panelBox.y - 1)
        expect(box.y + box.height, `button ${i} bottom inside panel`).toBeLessThanOrEqual(
          panelBox.y + panelBox.height + 1,
        )
      }
      buttonBoxes.push({
        x: +box.x.toFixed(1),
        y: +box.y.toFixed(1),
        width: +box.width.toFixed(1),
        height: +box.height.toFixed(1),
      })
    }

    // 每个按钮组横向单行：组内所有按钮 y 一致，高度 28~34px
    const rows = page.locator('[data-testid="console-control-panel"] .device-actions--single-row')
    const rowCount = await rows.count()
    expect(rowCount).toBeGreaterThanOrEqual(7)
    for (let i = 0; i < rowCount; i += 1) {
      const rowButtons = rows.nth(i).locator('button')
      const count = await rowButtons.count()
      const boxes = []
      for (let j = 0; j < count; j += 1) boxes.push((await rowButtons.nth(j).boundingBox())!)
      const ys = new Set(boxes.map((b) => Math.round(b.y)))
      expect(ys.size, `row ${i} buttons share one line`).toBe(1)
      for (const b of boxes) {
        expect(b.height).toBeGreaterThanOrEqual(28)
        expect(b.height).toBeLessThanOrEqual(34)
      }
    }

    // 每张设备卡标题与「详情」同行：详情按钮右侧对齐
    const toggles = page.locator(
      '[data-testid="console-control-panel"] [data-testid^="device-detail-toggle-"]',
    )
    const toggleCount = await toggles.count()
    expect(toggleCount).toBeGreaterThanOrEqual(7)
    for (let i = 0; i < toggleCount; i += 1) {
      const t = await toggles.nth(i).boundingBox()
      const head = await toggles.nth(i).locator('xpath=..').boundingBox()
      expect(t!.y + t!.height).toBeLessThanOrEqual(head!.y + head!.height + 1)
      expect(t!.x + t!.width).toBeGreaterThanOrEqual(head!.x + head!.width - 1)
    }

    // 不横向溢出、不遮挡左侧导航、页面本身未滚动
    const meta = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      scrollY: window.scrollY,
    }))
    expect(meta.scrollWidth).toBeLessThanOrEqual(meta.innerWidth + 2)
    expect(meta.scrollY).toBe(0)
    expect(panelBox.y).toBeGreaterThanOrEqual(navBox.y + navBox.height - 1)

    // 默认折叠：详情区不可见；展开后可正常滚动
    await expect(page.locator('[data-testid="device-fire-shield-detail"]')).toBeHidden()
    await page.locator('[data-testid="device-detail-toggle-fire-shield"]').click()
    await expect(page.locator('[data-testid="device-fire-shield-detail"]')).toBeVisible()
    const expanded = await page.locator('.console-panel-scroll').evaluate((el) => ({
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
    }))
    if (expanded.scrollHeight > expanded.clientHeight) {
      await page.locator('.console-panel-scroll').evaluate((el) => {
        el.scrollTop = el.scrollHeight
      })
      const after = await page.locator('.console-panel-scroll').evaluate((el) => el.scrollTop)
      expect(after).toBeGreaterThan(0)
      await page.locator('.console-panel-scroll').evaluate((el) => {
        el.scrollTop = 0
      })
    }
    await page.locator('[data-testid="device-detail-toggle-fire-shield"]').click()
    await expect(page.locator('[data-testid="device-fire-shield-detail"]')).toBeHidden()
    // 关键原因常驻：折叠后简短状态标识仍可见
    await expect(page.locator('[data-testid="device-shield-reason"]')).toBeVisible()

    await page.screenshot({
      path: `artifacts/hmi-ui-01-device-tab-${viewport.width}x${viewport.height}.png`,
      fullPage: true,
    })
    report[`${viewport.width}x${viewport.height}`] = {
      panel: {
        x: +panelBox.x.toFixed(1),
        y: +panelBox.y.toFixed(1),
        width: +panelBox.width.toFixed(1),
        height: +panelBox.height.toFixed(1),
      },
      scroll: { ...scrollMetrics, scrollBox },
      buttons: buttonBoxes,
      buttonCount,
      rowCount,
    }
  }

  mkdirSync('artifacts', { recursive: true })
  writeFileSync('artifacts/hmi-ui-01-measurements.json', `${JSON.stringify(report, null, 2)}\n`)
})
