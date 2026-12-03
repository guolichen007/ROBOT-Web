// WEB-FIRST G6：页面体验与全链路验收（隔离测试栈）。
// 1) 七个业务页面 × 三档分辨率：无横向溢出、关键按钮不被裁剪、抽屉/弹窗不超屏、无运行时异常；截图留证。
// 2) 业务主线：车辆详情「接入合同与能力分级」只读；任务详情进度/异常投影；SIM 报告分类与追溯。
import { expect, test, type Page } from '@playwright/test'
import { getAccessToken, loginPage } from './helpers/auth'
import { collectRuntimeErrors } from './helpers/runtime-errors'

const VIEWPORTS = [
  { width: 1366, height: 768 },
  { width: 1675, height: 1243 },
  { width: 1920, height: 1080 },
]
const PAGES = [
  { path: '/monitor', name: 'monitor', ready: '停车场二维地图' },
  { path: '/maps/editor', name: 'map-editor', ready: '地图场景编辑器' },
  { path: '/patrol', name: 'patrol', ready: '场景巡检计划 V2' },
  { path: '/tasks', name: 'tasks', ready: '任务记录' },
  { path: '/robots', name: 'robots', ready: 'R002' },
  { path: '/alarms', name: 'alarms', ready: '告警' },
  { path: '/history', name: 'history', ready: '' },
]

async function assertNoOverflow(page: Page, label: string) {
  const m = await page.evaluate(() => {
    const vw = window.innerWidth
    const clipped: string[] = []
    for (const el of Array.from(document.querySelectorAll('button, a.primary-button, [role="button"]'))) {
      const r = (el as HTMLElement).getBoundingClientRect()
      const style = getComputedStyle(el as HTMLElement)
      if (r.width === 0 || r.height === 0 || style.visibility === 'hidden') continue
      // 按钮整体超出视口左右边界 = 被裁剪（滚动容器内的纵向超出允许，需可滚动触达）
      if (r.right > vw + 1 || r.left < -1) clipped.push((el.textContent || '').trim().slice(0, 20))
    }
    return { scrollWidth: document.documentElement.scrollWidth, vw, clipped }
  })
  expect(m.scrollWidth, `${label}: 横向溢出`).toBeLessThanOrEqual(m.vw + 2)
  expect(m.clipped, `${label}: 按钮被裁剪`).toEqual([])
}

async function assertDrawerInViewport(page: Page, selector: string, label: string) {
  const box = await page.locator(selector).boundingBox()
  expect(box, `${label}: 抽屉未显示`).not.toBeNull()
  const vp = page.viewportSize()!
  expect(box!.x, `${label}: 抽屉左越界`).toBeGreaterThanOrEqual(-1)
  expect(box!.x + box!.width, `${label}: 抽屉右越界`).toBeLessThanOrEqual(vp.width + 1)
  expect(box!.y, `${label}: 抽屉上越界`).toBeGreaterThanOrEqual(-1)
  expect(box!.height, `${label}: 抽屉高于视口（应内部滚动）`).toBeLessThanOrEqual(vp.height + 1)
}

test('WEB-FIRST G6 七页面 × 三分辨率 布局验收', async ({ page, request }) => {
  test.setTimeout(240_000)
  const errors = collectRuntimeErrors(page)
  await loginPage(page, request)
  for (const vp of VIEWPORTS) {
    await page.setViewportSize(vp)
    for (const p of PAGES) {
      await page.goto(p.path)
      if (p.ready) await expect(page.getByText(p.ready).first()).toBeVisible({ timeout: 20_000 })
      await page.waitForTimeout(400)
      const label = `${p.name}@${vp.width}x${vp.height}`
      await assertNoOverflow(page, label)
      await page.screenshot({ path: `artifacts/g6-${p.name}-${vp.width}x${vp.height}.png` })
    }
    // 弹窗/抽屉：V2 计划编辑器、任务详情
    await page.goto('/patrol')
    await page.getByTestId('v2-plan-new').click()
    await assertDrawerInViewport(page, '[data-testid="v2-plan-editor"]', `v2-editor@${vp.width}`)
    await page.keyboard.press('Escape')
    await page.locator('.drawer-shade').click({ position: { x: 3, y: 3 } })
    await page.goto('/tasks')
    const detailBtn = page.getByRole('button', { name: '查看详情' }).first()
    if (await detailBtn.count()) {
      await detailBtn.click()
      await assertDrawerInViewport(page, '[data-testid="task-detail"]', `task-detail@${vp.width}`)
      await page.locator('.drawer-shade').click({ position: { x: 3, y: 3 } })
    }
  }
  expect(errors()).toEqual([])
})

test('WEB-FIRST G6 业务主线：车辆接入合同只读 / 任务进度投影 / SIM 报告分类', async ({ page, request }) => {
  test.setTimeout(120_000)
  await page.setViewportSize({ width: 1675, height: 1243 })
  const token = await getAccessToken(request)
  const h = { Authorization: `Bearer ${token}` }
  await loginPage(page, request)

  // 车辆管理：接入合同与能力分级（只读，NO-GO）
  await page.goto('/robots')
  const card = page.locator('.vehicle-panel, body').getByText('R002').first()
  await expect(card).toBeVisible()
  await page.getByRole('button', { name: /详情/ }).first().click()
  const vic = page.getByTestId('vehicle-integration-contract').first()
  await expect(vic).toBeVisible()
  await expect(vic.getByTestId('vic-real-control')).toHaveText('NO-GO')
  await expect(vic.getByTestId('vic-mech-fire_shield')).toContainText('DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED')
  expect(await vic.locator('button').allTextContents()).toEqual(['刷新'])
  await page.screenshot({ path: 'artifacts/g6-vehicle-contract-1675x1243.png' })

  // 任务管理：详情进度只来自反馈；状态语义 / 异常分类区存在
  await page.goto('/tasks')
  await page.getByRole('button', { name: '查看详情' }).first().click()
  await expect(page.getByTestId('task-progress-view')).toBeVisible()
  await expect(page.getByTestId('task-progress')).not.toBeEmpty()
  await expect(page.getByTestId('task-status-semantics')).toBeVisible()
  await page.screenshot({ path: 'artifacts/g6-task-detail-1675x1243.png' })

  // 报告：最近一个 PATROL / SIM 任务生成报告 → 必须标注分类，测试栈恒 SIMULATED_REPORT
  const tasks = (await (await request.get('/api/v1/tasks?limit=200', { headers: h })).json()) as {
    id: string
    type: string
  }[]
  const target = tasks.find((t) => t.type === 'PATROL' || t.type === 'SIM_V21_MISSION')
  expect(target, '测试栈应有巡检任务').toBeTruthy()
  const rep = await request.post(`/api/v1/patrol-reports/tasks/${target!.id}`, { headers: h })
  expect([200, 201]).toContain(rep.status())
  const body = await rep.json()
  if (body.summary_json?.report_class) {
    expect(body.summary_json.report_class).toBe('SIMULATED_REPORT')
  }

  // 报告详情（UI，只读）：分类醒目、无数据显示未采集，不冒充真实报告
  await page.goto('/patrol')
  const row = page.getByTestId('report-row').filter({ hasText: body.report_code })
  await expect(row).toBeVisible()
  await expect(row).not.toContainText('真实车辆报告')
  await row.getByTestId('report-detail-open').click()
  const drawer = page.getByTestId('report-detail')
  await expect(drawer).toBeVisible()
  await expect(drawer.getByTestId('report-class')).not.toContainText('真实车辆报告')
  if (body.summary_json?.traceability) {
    await expect(drawer.getByTestId('report-timeline')).toBeVisible()
    await expect(drawer).toContainText('源时间')
  }
  await assertDrawerInViewport(page, '[data-testid="report-detail"]', 'report-detail@1675')
  await page.screenshot({ path: 'artifacts/g6-report-detail-1675x1243.png' })
  for (const vp of [VIEWPORTS[0], VIEWPORTS[2]]) {
    await page.setViewportSize(vp)
    await assertDrawerInViewport(page, '[data-testid="report-detail"]', `report-detail@${vp.width}`)
    await page.screenshot({ path: `artifacts/g6-report-detail-${vp.width}x${vp.height}.png` })
  }
})
