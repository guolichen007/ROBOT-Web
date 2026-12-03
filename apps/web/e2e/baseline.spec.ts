import { expect, test, type APIRequestContext } from '@playwright/test'
import { getAccessToken as token, loginPage as login } from './helpers/auth'
import { collectRuntimeErrors } from './helpers/runtime-errors'
import { assertControlDockVisible } from './helpers/control-dock'
import {
  cleanupRobot,
  ensureRobotIdle,
  forceReleaseManualLease,
  getActiveTasksForRobot,
  returnRobotToWaiting,
} from './helpers/robot-state'

// 服务器 readiness 合同断言：在点击按钮前分层暴露「服务器 readiness 红」vs「Web 投影/UI 问题」，
// 不再把两层混成一个 button timeout。失败信息只打印 readiness_reasons，绝不打印 token/password。
async function assertPatrolReady(request: APIRequestContext): Promise<void> {
  const accessToken = await token(request)
  const response = await request.get('/api/v1/monitor/snapshot', {
    headers: { Authorization: `Bearer ${accessToken}` },
  })
  expect(response.ok()).toBeTruthy()
  const snapshot = await response.json()
  const robot = snapshot.robots.find((item: { vehicle_id: string }) => item.vehicle_id === 'R001')
  const reasons = (robot?.readiness_reasons ?? []).join(', ')
  expect(robot, 'R001 not found in /monitor/snapshot').toBeTruthy()
  expect(robot.enabled, `R001.enabled expected true, readiness_reasons=[${reasons}]`).toBe(true)
  expect(robot.online_state, `R001.online_state expected ONLINE, readiness_reasons=[${reasons}]`).toBe(
    'ONLINE',
  )
  expect(robot.autonomous_task_ready?.patrol, `patrol not ready, readiness_reasons=[${reasons}]`).toBe(true)
  expect(
    robot.safety_command_ready?.stop_motion,
    `stop_motion not ready, readiness_reasons=[${reasons}]`,
  ).toBe(true)
  expect(robot.readiness_reasons ?? [], `readiness_reasons=[${reasons}]`).toEqual([])
}

test('industrial operations home shows map, roof camera and current control dock', async ({
  page,
  request,
}) => {
  const getRuntimeErrors = collectRuntimeErrors(page)
  await login(page, request)

  // 等待真实 R001 projection 后再断言，避免 snapshot reactive update 前提前 PASS
  await expect(page.locator('.device-snapshot')).toContainText('R001')
  await expect(page.getByRole('heading', { name: '监控相机', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '监测', exact: true }).click()
  // A02：estop 通道新鲜度修复后，MOCK 每秒上报 estop_active=false 的真实事实
  // → 可信 NORMAL（不再因通道 stale 恒 DEGRADED）。DEGRADED/ESTOP_ACTIVE 语义由
  // operations.test.ts 单测 + 断流时效单测 + 真实急停用例（本文件末尾）覆盖。
  await expect(page.getByText('系统降级，数据需核实')).toHaveCount(0)
  await expect(page.getByText('未急停').first()).toBeVisible()
  await expect(page.getByText('数据实时').first()).toBeVisible()
  // 控制 dock 用 state-dependent 动态标签合同，不锁死瞬时标签
  await assertControlDockVisible(page)
  // WEB-R1C：左侧车辆控制面板页签为 设备 / 手动 / 监测
  await expect(page.getByRole('button', { name: '手动', exact: true })).toHaveCount(1)
  await expect(page.locator('.hmi-kpis')).toContainText('烟雾')
  expect(getRuntimeErrors()).toEqual([])
})

test('media ticket is absent from URL and WHEP uses Authorization bearer', async ({ page, request }) => {
  await login(page, request)
  const accessToken = await token(request)
  const ticketResponse = await request.post('/api/v1/media/tickets', {
    headers: { Authorization: `Bearer ${accessToken}` },
    data: { stream_id: 'R001-roof_rgb' },
  })
  expect(ticketResponse.ok()).toBeTruthy()
  const issued = await ticketResponse.json()
  expect(issued.playback_url).not.toContain('token=')
  const anonymous = await request.post(issued.playback_url, {
    headers: { 'content-type': 'application/sdp' },
    data: 'invalid-sdp',
  })
  expect(anonymous.status()).toBe(401)
})

test('manual leases remain mutually exclusive via API', async ({ browser, request }) => {
  // Manual-control UI 收纳在抽屉；底层 lease 合同由 API 级互斥保护。
  await forceReleaseManualLease(request, 'R001')
  const first = await browser.newContext(),
    second = await browser.newContext()
  const firstToken = await token(first.request),
    secondToken = await token(second.request)
  const firstResponse = await first.request.post('/api/v1/robots/R001/manual-lease', {
    headers: { Authorization: `Bearer ${firstToken}` },
    data: { control_session_id: crypto.randomUUID() },
  })
  expect(firstResponse.status()).toBe(201)
  const secondResponse = await second.request.post('/api/v1/robots/R001/manual-lease', {
    headers: { Authorization: `Bearer ${secondToken}` },
    data: { control_session_id: crypto.randomUUID() },
  })
  expect(secondResponse.status()).toBe(409)
  const releaseResponse = await first.request.delete('/api/v1/robots/R001/manual-lease', {
    headers: { Authorization: `Bearer ${firstToken}` },
  })
  expect(releaseResponse.ok()).toBeTruthy()
  await first.close()
  await second.close()
})

test('stop patrol waits for task cancellation, stop ACK and five fresh stationary frames', async ({
  page,
  request,
}) => {
  await forceReleaseManualLease(request, 'R001')
  await ensureRobotIdle(request, 'R001')
  // 前置条件在 setup 建立（不只在 finally）：上一轮全量 E2E 可能把 SIM 机器人留在巡检路线终点
  // （patrol report 用例会跑完整巡检），服务端 PATROL_START_REQUIRES_WAITING_AREA 门禁不放宽，
  // 由真实 return-dock 任务送回等待区——与 patrol report 用例同一 DAY06-A2 fixture。
  await returnRobotToWaiting(request, 'R001')
  await assertPatrolReady(request)
  const getRuntimeErrors = collectRuntimeErrors(page)
  await login(page, request)

  // renderer 先稳定投影 R001（defer 后 host 就绪 + DeviceSnapshot R001 + 待命），
  // 再检查 runtime errors 与按钮，避免把 renderer 崩溃伪装成 button disabled。
  await expect(page.locator('#workspace-alert .monitor-situation-host')).toHaveCount(1)
  await page.getByRole('button', { name: '监测', exact: true }).click()
  await expect(page.locator('.device-snapshot')).toContainText('R001')
  await expect(page.getByText('待命').first()).toBeVisible()
  expect(getRuntimeErrors()).toEqual([])

  try {
    // 巡检启动三重验证：API 权威优先（active PATROL task）+ toast + UI 巡检执行中。
    // 两种启动路径都要覆盖：legacy（无场景→直接下单）与 scene（先弹确认对话框：
    // 选第一条可执行路线 → 确认开始巡检）。轮询内带重试点击与对话框处理，
    // 以 API 状态为唯一终判；慢环境下 SIM 命令链可超 10s，全程给足 30s 预算。
    await expect
      .poll(
        async () => {
          const active = await getActiveTasksForRobot(request, 'R001')
          if (!active.some((task) => task.type === 'PATROL')) {
            const dialog = page.getByTestId('patrol-dialog')
            if (await dialog.isVisible().catch(() => false)) {
              const routeSelect = page.getByTestId('patrol-route')
              const confirm = page.getByTestId('patrol-confirm')
              if (!(await confirm.isEnabled().catch(() => false))) {
                const options = routeSelect.locator('option:not([disabled])')
                if ((await options.count()) > 0) {
                  const firstValue = await options.first().getAttribute('value')
                  if (firstValue) await routeSelect.selectOption(firstValue).catch(() => {})
                }
              } else {
                await confirm.click().catch(() => {})
              }
            } else {
              const startButton = page.getByRole('button', { name: '开始巡检' })
              if (await startButton.isEnabled().catch(() => false)) {
                await startButton.click().catch(() => {})
              }
            }
          }
          return active.some((task) => task.type === 'PATROL')
        },
        { timeout: 30_000 },
      )
      .toBe(true)
    // API 已确认创建，toast 此刻仍在展示窗口内（创建成功瞬间弹出，持续数秒）
    await expect(page.getByText(/巡检任务已创建/)).toBeVisible({ timeout: 5_000 })
    await page.getByRole('button', { name: '监测', exact: true }).click()
    await expect(page.getByText('巡检执行中').first()).toBeVisible({ timeout: 10_000 })

    // 点击停止前监听 stop-operation POST（权威合同：202 + operation.id）
    const stopResponsePromise = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname.endsWith('/api/v1/robots/R001/stop-operation'),
    )
    await page.getByRole('button', { name: '停止', exact: true }).click()

    const stopResponse = await stopResponsePromise
    expect(stopResponse.status()).toBe(202)
    const operation = await stopResponse.json()
    expect(operation.id).toBeTruthy()

    // 停止过程 strict-mode 断言（只匹配 stop-operation-state strong，不匹配 toast）
    await expect(
      page.locator('.stop-operation-state strong').getByText('正在停止车辆任务', { exact: true }),
    ).toBeVisible()

    // API authoritative：poll stop operation 到 terminal（不依赖瞬态 UI 5/5）
    const accessToken = await token(request)
    const headers = { Authorization: `Bearer ${accessToken}` }
    await expect
      .poll(
        async () => {
          const resp = await request.get(`/api/v1/stop-operations/${operation.id}`, { headers })
          expect(resp.ok()).toBeTruthy()
          return (await resp.json()).state
        },
        { timeout: 20_000 },
      )
      .toBe('VEHICLE_STATIONARY_CONFIRMED')

    const finalResp = await request.get(`/api/v1/stop-operations/${operation.id}`, { headers })
    const finalOp = await finalResp.json()
    expect(finalOp.stationary_frames).toBeGreaterThanOrEqual(5)

    // UI terminal 断言
    await expect(
      page.locator('.stop-operation-state strong').getByText('车辆已停止', { exact: true }),
    ).toBeVisible()
    await expect(
      page.locator('.stop-operation-state span').getByText('任务已取消，车辆静止已确认', { exact: true }),
    ).toBeVisible()

    // 最终确认：R001 active task 归零
    await expect
      .poll(async () => (await getActiveTasksForRobot(request, 'R001')).length, { timeout: 15_000 })
      .toBe(0)
    expect(getRuntimeErrors()).toEqual([])
  } finally {
    await cleanupRobot(request, 'R001')
    // DAY06-A2：停止把 SIM 机器人留在路线途中；送回等待区，避免污染后续巡检起点资格
    await returnRobotToWaiting(request, 'R001')
  }
})

test('patrol report PDF and Excel use authenticated browser downloads', async ({ page, request }) => {
  await forceReleaseManualLease(request, 'R001')
  await ensureRobotIdle(request, 'R001')
  // 巡检起点合法要求等待区：上一测试的停止可能把 SIM 机器人留在路线途中
  await returnRobotToWaiting(request, 'R001')
  await login(page, request)
  const accessToken = await token(request)
  try {
    let tasksResponse = await request.get('/api/v1/tasks?limit=1000', {
      headers: { Authorization: `Bearer ${accessToken}` },
    })
    let tasks = (await tasksResponse.json()) as Array<{ id: string; type: string; status: string }>
    let task = tasks.find((item) => item.type === 'PATROL' && item.status === 'SUCCEEDED')
    if (!task) {
      await page.getByRole('button', { name: '开始巡检' }).click()
      await ensureRobotIdle(request, 'R001')
      tasksResponse = await request.get('/api/v1/tasks?limit=1000', {
        headers: { Authorization: `Bearer ${accessToken}` },
      })
      tasks = await tasksResponse.json()
      task = tasks.find((item) => item.type === 'PATROL' && item.status === 'SUCCEEDED')
    }
    expect(task).toBeTruthy()
    const generated = await request.post(`/api/v1/patrol-reports/tasks/${task!.id}`, {
      headers: { Authorization: `Bearer ${accessToken}` },
    })
    expect(generated.ok()).toBeTruthy()
    const report = (await generated.json()) as { report_code: string }
    await page.goto('/patrol')
    const row = page.locator('.business-list-row').filter({ hasText: report.report_code })
    await expect(row).toBeVisible()
    const pdfDownload = page.waitForEvent('download')
    await row.getByRole('button', { name: 'PDF' }).click()
    expect((await pdfDownload).suggestedFilename()).toBe(`${report.report_code}.pdf`)
    const excelDownload = page.waitForEvent('download')
    await row.getByRole('button', { name: 'Excel' }).click()
    expect((await excelDownload).suggestedFilename()).toBe(`${report.report_code}.xlsx`)
  } finally {
    await cleanupRobot(request, 'R001')
  }
})

test('real estop cycle latches motion and reset recovers', async ({ page, request }) => {
  await forceReleaseManualLease(request, 'R001')
  await ensureRobotIdle(request, 'R001')
  const getRuntimeErrors = collectRuntimeErrors(page)
  await login(page, request)
  await expect(page.locator('.device-snapshot')).toContainText('R001')
  await page.getByRole('button', { name: '监测', exact: true }).click()
  await expect(page.getByText('数据实时').first()).toBeVisible()
  await expect(page.getByText('系统降级，数据需核实')).toHaveCount(0)

  const patrol = page.getByRole('button', { name: '开始巡检' })
  const patrolWasEnabled = await patrol.isEnabled()

  // 真实急停：按住 0.8s 确认（dock 常驻安全键位）
  const hold = page.getByRole('button', { name: '软件急停' })
  const hb = (await hold.boundingBox())!
  await page.mouse.move(hb.x + hb.width / 2, hb.y + hb.height / 2)
  await page.mouse.down()
  await page.waitForTimeout(1000)
  await page.mouse.up()

  // 急停锁存：危险横幅 + 运动禁用 + 服务端 estop_active=true（车端真相）
  await expect(page.getByText('软件急停已生效，车辆保持停止。确认现场安全后可解除急停。')).toBeVisible()
  await expect(patrol).toBeDisabled()
  const accessToken = await token(request)
  const headers = { Authorization: `Bearer ${accessToken}` }
  await expect
    .poll(
      async () => {
        const r = await request.get('/api/v1/monitor/snapshot', { headers })
        const body = (await r.json()) as { robots: { vehicle_id: string; estop_active: boolean | null }[] }
        return body.robots.find((x) => x.vehicle_id === 'R001')?.estop_active ?? null
      },
      { timeout: 10_000 },
    )
    .toBe(true)

  // 解除急停（同键位切换为解除）：按住确认 → 恢复
  const reset = page.getByRole('button', { name: '解除急停' })
  const rb = (await reset.boundingBox())!
  await page.mouse.move(rb.x + rb.width / 2, rb.y + rb.height / 2)
  await page.mouse.down()
  await page.waitForTimeout(1000)
  await page.mouse.up()

  await expect(page.getByText('软件急停已生效，车辆保持停止。确认现场安全后可解除急停。')).toHaveCount(0)
  await expect
    .poll(
      async () => {
        const r = await request.get('/api/v1/monitor/snapshot', { headers })
        const body = (await r.json()) as { robots: { vehicle_id: string; estop_active: boolean | null }[] }
        return body.robots.find((x) => x.vehicle_id === 'R001')?.estop_active ?? null
      },
      { timeout: 10_000 },
    )
    .toBe(false)
  // 巡检按钮恢复到急停前状态（可续跑上下文合法保留：PATROL_RESUME_REQUIRED 设计不变）
  await expect(patrol).toBeEnabled({ enabled: patrolWasEnabled })
  expect(getRuntimeErrors()).toEqual([])
})
