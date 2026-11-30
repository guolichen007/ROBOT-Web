import { expect, test, type Locator, type Page } from '@playwright/test'
import { ensurePasswordReady, loginPage } from './helpers/auth'
import {
  cleanupRobot,
  ensureRobotIdle,
  forceReleaseManualLease,
  getActiveTasksForRobot,
  resolveRobot,
  snapshot,
} from './helpers/robot-state'

// Multi-vehicle (R001 + R002) isolation and active-vehicle switch acceptance.
// Runs against compose.test.yml --profile full where mock-robot (R001) and
// mock-robot-2 (R002) are both online.
//
// 诚实边界（不写假测试）：
// - ALARM 隔离：/alarms/manual 创建的是 site-level 火情（FireEvent.robot_id = null），
//   没有接口能确定性构造“属于 R001 的活动告警”，不伪造 ALARM_ISOLATION。
// - 断线重连：依赖真实浏览器网络模拟，已迁移到 FIELD_ONLY
//   （见 docs/开发验收/真车接入检查清单.md），不在 GitHub hosted runner 用 setOffline 伪装现场网络验收。

function deviceRow(page: Page, label: string): Locator {
  return page
    .locator('.device-snapshot .ds-grid > div')
    .filter({ has: page.getByText(label, { exact: true }) })
    .locator('dd')
}

async function switchToR002(
  page: Page,
  request: import('@playwright/test').APIRequestContext,
): Promise<void> {
  await loginPage(page, request)
  await page.goto('/robots')
  await page
    .locator('.vehicle-row')
    .filter({ hasText: 'R002' })
    .getByRole('button', { name: '切换监控' })
    .click()
  // G1-P2-RC1 P0-1：点击后直接跳转监控页（不再停留在车辆列表等 toast）
  await expect(page).toHaveURL(/\/monitor/)
}

// 1) 快照含 R001+R002，且每个 stream 有明确合法 robot owner（StreamRegistry.robot_id 是 owner，
//    不再断言 `stream_id.startsWith(robot_id + '-')` 这种实现细节前缀）。
test('snapshot lists R001 and R002 with robot-owned streams', async ({ request }) => {
  const snap = await snapshot(request)
  const ids = snap.robots.map((r) => r.vehicle_id)
  expect(ids).toContain('R001')
  expect(ids).toContain('R002')
  const robotIds = new Set(snap.robots.map((r) => r.id))
  for (const stream of snap.streams) {
    expect(stream.robot_id).toBeTruthy()
    expect(robotIds.has(stream.robot_id)).toBeTruthy()
  }
})

// 2) 真正进入 Monitor，断言 DeviceSnapshot 的“机器人编号”= R002（不是 R001）。
test('monitor device snapshot shows R002 as the active vehicle', async ({ page, request }) => {
  await switchToR002(page, request)
  await page.goto('/monitor')
  await expect(page.getByRole('heading', { name: '停车场二维地图' })).toBeVisible()
  await page.getByRole('button', { name: '监测', exact: true }).click()
  await expect(page.locator('.device-snapshot')).toBeVisible()
  await expect(deviceRow(page, '机器人编号')).toHaveText('R002')
})

// 3) TASK 隔离：确定性创建 R001 任务，切到 R002 后当前任务必须仍为“空闲/--”。
test('R001 active task does not leak into the R002 monitor view', async ({ page, request }) => {
  const accessToken = await ensurePasswordReady(request)
  await forceReleaseManualLease(request, 'R001')
  await ensureRobotIdle(request, 'R001')
  try {
    const r001 = await resolveRobot(request, 'R001')
    const base = await snapshot(request)
    const slot = base.parking_slots[0]
    const created = await request.post('/api/v1/tasks/patrol', {
      headers: { Authorization: `Bearer ${accessToken}`, 'Idempotency-Key': crypto.randomUUID() },
      data: {
        robot_id: r001.id,
        target_parking_slot_id: slot.id,
        trajectory_id: base.trajectories[0]?.id,
        parameters: {},
      },
    })
    expect(created.ok()).toBeTruthy()

    // 反证：R001 此刻确有活动任务（按 robot internal UUID 过滤）
    const active = await getActiveTasksForRobot(request, 'R001')
    expect(active.length).toBeGreaterThan(0)

    await switchToR002(page, request)
    await page.goto('/monitor')
    await page.getByRole('button', { name: '监测', exact: true }).click()
    await expect(page.locator('.device-snapshot')).toBeVisible()
    await expect(deviceRow(page, '当前任务')).toHaveText('空闲')
    await expect(deviceRow(page, '任务编号')).toHaveText('--')
  } finally {
    await cleanupRobot(request, 'R001')
  }
})

// 4) MEDIA 隔离：R001 的 roof_rgb 是 LIVE（media-test-source），R002 视图不得出现 live tag。
test('R001 live media does not leak into the R002 video panel', async ({ page, request }) => {
  await switchToR002(page, request)
  await page.goto('/monitor')
  await expect(page.locator('.video-surveillance')).toBeVisible()
  await expect(page.locator('.video-live-tag')).toHaveCount(0)
  await expect(page.locator('.video-placeholder strong')).toHaveText(['视频未连接', '视频未连接'])
})

// 5) 刷新持久化：整页 reload 后 active vehicle 仍为 R002。
test('active R002 selection persists across reload', async ({ page, request }) => {
  // G1-P2-RC1 P0-1：切换后直接进入监控页；刷新后仍在监控页且选中 R002 不丢失
  await switchToR002(page, request)
  // WEB-R4 P0-01: R002 is a SCENE_V2 vehicle — it never shows the legacy 停车场二维地图; without a
  // bound/loaded V2 scene it shows the explicit "未配置业务场景" state (or its corp scene when bound)
  const r002Map = async () => {
    await expect(page.getByRole('heading', { name: '运营地图' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '停车场二维地图' })).toHaveCount(0)
    await expect(
      page
        .getByTestId('scene-v2-not-configured')
        .or(page.getByTestId('scene-v2-map-mismatch'))
        .or(page.getByTestId('scene-map')),
    ).toBeVisible()
  }
  await r002Map()
  await page.reload()
  await expect(page).toHaveURL(/\/monitor/)
  await r002Map()
  await page.getByRole('button', { name: '监测', exact: true }).click()
  await expect(page.locator('.device-snapshot')).toBeVisible()
  await expect(deviceRow(page, '机器人编号')).toHaveText('R002')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('firebot.activeVehicleId'))).toBe('R002')
})

// 6) R001 compatibility: the legacy operating map stays available for the LEGACY_V1 vehicle.
test('R001 keeps the legacy parking map', async ({ page, request }) => {
  await loginPage(page, request)
  await page.goto('/monitor')
  await page.getByTestId('console-vehicle').selectOption('R001')
  await expect(page.getByRole('heading', { name: '停车场二维地图' })).toBeVisible()
  await expect(page.getByTestId('scene-v2-map-mismatch')).toHaveCount(0)
})
