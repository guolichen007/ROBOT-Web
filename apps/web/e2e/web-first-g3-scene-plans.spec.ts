// WEB-FIRST G3：V2 场景巡检计划浏览器闭环（隔离测试栈；有效 PUBLISHED fixture 由本用例经 API 建立）。
// 场景 B：读取 PUBLISHED 场景 → 选车辆 → 选路线 → 配置航点动作 → 每日/每周周期 → 时间预演 →
// 保存草稿 → 重新打开 → 修改 → 保存 → 复制 → 暂停 → 恢复 → 归档；enable 恒 409；
// 全程不产生 Task / Command（API 计数前后一致）。
import { expect, test, type APIRequestContext } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { getAccessToken, loginPage } from './helpers/auth'

const YAML =
  'image: g3_plan.pgm\nresolution: 0.05\norigin: [-10.0, -5.0, 0.0]\nnegate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n'
const PGM = Buffer.concat([Buffer.from('P5\n40 30\n255\n'), Buffer.alloc(40 * 30, 254)])

async function publishedFixture(request: APIRequestContext, token: string) {
  const h = { Authorization: `Bearer ${token}` }
  const robots = (await (await request.get('/api/v1/robots', { headers: h })).json()) as {
    vehicle_id: string
    site_id: string
  }[]
  const r001 = robots.find((r) => r.vehicle_id === 'R001')!
  const imp = await request.post('/api/v1/scenes/import', {
    headers: h,
    multipart: {
      site_id: r001.site_id,
      map_code: 'G3_PLAN',
      version: `g3-${Date.now().toString(36)}`,
      yaml_file: { name: 'g3_plan.yaml', mimeType: 'text/yaml', buffer: Buffer.from(YAML) },
      image_file: { name: 'g3_plan.pgm', mimeType: 'application/octet-stream', buffer: PGM },
    },
  })
  expect(imp.status(), await imp.text()).toBe(201)
  let s = await imp.json()
  s = await (
    await request.put(`/api/v1/scenes/${s.scene_id}/nav-map-checksum`, {
      headers: h,
      data: { expected_revision: s.revision, map_checksum: 'g3-plan-checksum-v1' },
    })
  ).json()
  const pt = (code: string, kind: string, x: number) => ({
    point_id: randomUUID(),
    code,
    kind,
    x,
    y: 0.5,
    yaw: 0,
  })
  const home = pt('HOME', 'RETURN_HOME', 0.2)
  const p = [pt('WP1', 'INSPECTION', 1), pt('WP2', 'INSPECTION', 2), pt('WP3', 'INSPECTION', 3)]
  const route = {
    route_id: randomUUID(),
    code: 'G3-R1',
    closed: false,
    points: [
      { point_id: p[0].point_id, arrival: 'PASS_THROUGH' },
      { point_id: p[1].point_id, arrival: 'STOP' },
      { point_id: p[2].point_id, arrival: 'STOP' },
    ],
    corridor_ids: [],
  }
  const saved = await request.put(`/api/v1/scenes/${s.scene_id}`, {
    headers: h,
    data: {
      expected_revision: s.revision,
      points: [home, ...p],
      routes: [route],
      parking_slots: [],
      corridors: [],
    },
  })
  expect(saved.status(), await saved.text()).toBe(200)
  s = await saved.json()
  const pub = await request.post(`/api/v1/scenes/${s.scene_id}/publish`, {
    headers: h,
    data: { expected_revision: s.revision },
  })
  expect(pub.status(), await pub.text()).toBe(200)
  return (await pub.json()) as { scene_id: string; version: string; scene_digest: string }
}

async function counts(request: APIRequestContext, token: string) {
  const h = { Authorization: `Bearer ${token}` }
  const tasks = (await (await request.get('/api/v1/tasks?limit=1000', { headers: h })).json()) as unknown[]
  return { tasks: tasks.length }
}

test('WEB-FIRST G3 V2 场景巡检计划闭环（仅预演）', async ({ page, request }) => {
  test.setTimeout(150_000)
  await page.setViewportSize({ width: 1675, height: 1243 })
  const token = await getAccessToken(request)
  const scene = await publishedFixture(request, token)
  const before = await counts(request, token)
  await loginPage(page, request)
  await page.goto('/patrol')
  await expect(page.getByTestId('v2-plan-panel')).toBeVisible()

  // 新建：车辆 → 已发布场景 → 路线 → 动作 → 每日两个时刻 → 预演 → 保存
  const name = `G3-E2E-${Date.now().toString(36)}`
  await page.getByTestId('v2-plan-new').click()
  const editor = page.getByTestId('v2-plan-editor')
  await editor.getByTestId('v2-name').fill(name)
  await editor.getByTestId('v2-vehicle-select').selectOption('R001')
  await editor.getByTestId('v2-scene-select').selectOption(scene.scene_id)
  await expect(editor.getByTestId('v2-scene-identity')).toContainText(scene.scene_digest.slice(0, 16))
  await expect(editor.getByTestId('v2-scene-identity')).toContainText('一致')
  await editor.getByTestId('v2-route-select').selectOption({ label: 'G3-R1 · 3 航点' })
  await expect(editor.getByTestId('v2-waypoints').locator('li')).toHaveCount(3)
  await editor.getByTestId('v2-add-action-WP2').click()
  await editor.getByTestId('v2-add-action-WP2').click()
  await editor.getByTestId('v2-action-type-A002').selectOption('WAIT')
  await editor.getByTestId('v2-action-wait-A002').fill('5')
  await editor.getByTestId('v2-new-time').fill('20:15')
  await editor.getByTestId('v2-add-time').click()
  await expect(editor.getByTestId('v2-time-20:15')).toBeVisible()
  await editor.getByTestId('v2-draft-preview').click()
  await expect(editor.getByTestId('v2-draft-preview-result').locator('.occ')).toHaveCount(5)
  await expect(editor.getByTestId('v2-draft-preview-result')).toContainText('+08:00')
  await page.screenshot({ path: 'artifacts/g3-v2-plan-editor-1675x1243.png', fullPage: true })
  await editor.getByTestId('v2-save').click()
  await expect(page.getByTestId('v2-plan-notice')).toContainText('已保存')
  const detail = page.getByTestId('v2-plan-detail')
  await expect(detail).toBeVisible()
  await expect(detail.getByTestId('v2-detail-identity')).toContainText(scene.scene_digest.slice(0, 16))
  await expect(detail.getByTestId('v2-detail-route')).toContainText('G3-R1')
  await expect(detail.getByTestId('v2-detail-actions')).toContainText('拍摄可见光')
  await expect(detail.getByTestId('v2-detail-actions')).toContainText('等待')
  const enable = detail.getByTestId('v2-enable')
  await expect(enable).toBeDisabled()

  // 预演（已保存计划）
  await detail.getByTestId('v2-detail-preview').click()
  await expect(detail.getByTestId('v2-detail-preview-result').locator('.occ')).toHaveCount(5)
  await expect(detail.getByTestId('v2-detail-preview-result')).toContainText('SCENE_LOADED_ON_VEHICLE')
  await page.screenshot({ path: 'artifacts/g3-v2-plan-detail-1675x1243.png', fullPage: true })

  // 重新打开（编辑）→ 改为每周一/五 → 保存（rev 2）
  await detail.getByTestId('v2-detail-edit').click()
  await expect(editor).toBeVisible()
  await expect(editor.getByTestId('v2-name')).toHaveValue(name)
  await expect(editor.getByTestId('v2-action-A001')).toBeVisible()
  await editor.getByTestId('v2-frequency').selectOption('WEEKLY')
  await editor.getByTestId('v2-weekdays').getByLabel('周一').check()
  await editor.getByTestId('v2-weekdays').getByLabel('周五').check()
  await editor.getByTestId('v2-save').click()
  await expect(page.getByTestId('v2-plan-notice')).toContainText('rev 2')
  await expect(detail).toContainText('每周 周一周五')

  // 复制 → 新计划（rev 1）
  await detail.getByTestId('v2-copy-name').fill(`${name}-copy`)
  await detail.getByTestId('v2-copy').click()
  await expect(page.getByTestId('v2-plan-notice')).toContainText('已复制为')
  await expect(detail).toContainText(`${name}-copy`)
  await page.keyboard.press('Escape')
  await page.locator('.drawer-shade').click({ position: { x: 5, y: 5 } })

  // 原计划：暂停 → 恢复 → 归档（每步 rev+1；归档二次确认）
  const row = page.locator('[data-testid^="v2-plan-row-"]', { hasText: name }).filter({ hasNotText: '-copy' })
  await row.getByRole('button', { name: '详情' }).click()
  await detail.getByTestId('v2-pause').click()
  await expect(detail.getByTestId('v2-detail-status')).toContainText('已暂停')
  await detail.getByTestId('v2-resume').click()
  await expect(detail.getByTestId('v2-detail-status')).toContainText('草稿')
  page.once('dialog', (d) => d.accept())
  await detail.getByTestId('v2-archive').click()
  await expect(detail.getByTestId('v2-detail-status')).toContainText('已归档')
  await expect(detail.getByTestId('v2-pause')).toHaveCount(0)

  // enable 反例：服务端恒 409，且无任何任务
  const id = (
    (await (
      await request.get(`/api/v1/scene-patrol-plans?q=${encodeURIComponent(name)}`, {
        headers: { Authorization: `Bearer ${token}` },
      })
    ).json()) as { id: string; name: string }[]
  ).find((p) => p.name === name)!.id
  const en = await request.post(`/api/v1/scene-patrol-plans/${id}/enable`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(en.status()).toBe(409)
  expect((await en.json()).error.code).toBe('PLAN_EXECUTION_FORBIDDEN')
  expect(await counts(request, token)).toEqual(before)
})
