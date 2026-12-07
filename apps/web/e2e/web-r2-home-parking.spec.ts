/**
 * Firebot R002 Phase 2｜首页车位图层、选择预览与编辑器深链路完整 E2E 回归（14 项断言）：
 * 1. 车位图层默认显示与计数；
 * 2. 关闭车位图层仅隐藏 polygon，不影响底图与业务点位；
 * 3. 重新打开图层恢复 polygon；
 * 4. 点击车位显示 code、中心、顶点数、enabled/停用状态；
 * 5. 点击车位绝不发送 mission / task / command 写请求（网络拦截断言）；
 * 6. 有关联目标的车位仍显示“编辑车位”；
 * 7. 无关联目标的车位显示说明 + “编辑车位”；
 * 8. 无 map.edit 权限时隐藏首页“新增车位”与栏内“编辑车位”；
 * 9. 编辑入口跳转 query 精确包含 scene + slot_id；
 * 10. 编辑器打开后自动选中对应 slot、属性面板一致、视口聚焦且世界坐标不变；
 * 11. mode=parking 仅激活矩形车位工具，不自动创建车位；
 * 12. PUBLISHED 场景不可直接编辑，mode=parking 提示并需先复制为 DRAFT；
 * 13. DRAFT 编辑保存后 revision 递增，刷新后几何与 slot_id 选中一致；
 * 14. 未保存修改离开提示有效。
 */
import { expect, test, type APIRequestContext } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { getAccessToken, loginPage } from './helpers/auth'

const YAML =
  'image: home_parking.pgm\nresolution: 0.05\norigin: [-10.0, -5.0, 0.0]\nnegate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n'
const PGM = Buffer.concat([Buffer.from('P5\n400 300\n255\n'), Buffer.alloc(400 * 300, 254)])

interface FixtureScene {
  scene_id: string
  revision: number
  slotWithTargetId: string
  slotWithoutTargetId: string
  vehicleId: string
  siteId: string
}

async function createDraftSceneWithSlots(request: APIRequestContext, token: string): Promise<FixtureScene> {
  const h = { Authorization: `Bearer ${token}` }
  const robots = (await (await request.get('/api/v1/robots', { headers: h })).json()) as {
    vehicle_id: string
    site_id: string
  }[]
  const targetRobot = robots.find((r) => r.vehicle_id === 'R001') ?? robots[0]!
  const imp = await request.post('/api/v1/scenes/import', {
    headers: h,
    multipart: {
      site_id: targetRobot.site_id,
      map_code: 'HOME_PARK_E2E',
      version: `hp-${Date.now().toString(36)}`,
      yaml_file: { name: 'home_parking.yaml', mimeType: 'text/yaml', buffer: Buffer.from(YAML) },
      image_file: { name: 'home_parking.pgm', mimeType: 'application/octet-stream', buffer: PGM },
    },
  })
  expect(imp.status(), await imp.text()).toBe(201)
  let scene = await imp.json()
  scene = await (
    await request.put(`/api/v1/scenes/${scene.scene_id}/nav-map-checksum`, {
      headers: h,
      data: { expected_revision: scene.revision, map_checksum: 'home-park-checksum-v1' },
    })
  ).json()

  const slot1Id = randomUUID()
  const slot2Id = randomUUID()
  const homeId = randomUUID()
  const inspId = randomUUID()
  const wp2Id = randomUUID()
  const routeId = randomUUID()

  const saved = await request.put(`/api/v1/scenes/${scene.scene_id}`, {
    headers: h,
    data: {
      expected_revision: scene.revision,
      points: [
        { point_id: homeId, code: 'HOME', kind: 'RETURN_HOME', x: -6.0, y: 0.0, yaw: 0 },
        {
          point_id: inspId,
          code: 'INSP-S01',
          kind: 'INSPECTION',
          x: -2.0,
          y: -1.5,
          yaw: 0,
          slot_id: slot1Id,
        },
        { point_id: wp2Id, code: 'WP-2', kind: 'INSPECTION', x: 2.0, y: 1.0, yaw: 0 },
      ],
      parking_slots: [
        {
          slot_id: slot1Id,
          code: 'S-01',
          polygon: [
            { x: -3.5, y: 0.0 },
            { x: -0.5, y: 0.0 },
            { x: -0.5, y: 2.4 },
            { x: -3.5, y: 2.4 },
          ],
          center_x: -2.0,
          center_y: 1.2,
          center_yaw: 0,
          enabled: true,
        },
        {
          slot_id: slot2Id,
          code: 'S-02',
          polygon: [
            { x: 1.5, y: 0.0 },
            { x: 4.5, y: 0.0 },
            { x: 4.5, y: 2.4 },
            { x: 1.5, y: 2.4 },
          ],
          center_x: 3.0,
          center_y: 1.2,
          center_yaw: 0,
          enabled: false,
        },
      ],
      routes: [
        {
          route_id: routeId,
          code: 'R-HOME',
          closed: false,
          points: [
            { point_id: inspId, arrival: 'STOP' },
            { point_id: wp2Id, arrival: 'STOP' },
          ],
          corridor_ids: [],
        },
      ],
      corridors: [],
    },
  })
  expect(saved.status(), await saved.text()).toBe(200)
  const updated = await saved.json()
  return {
    scene_id: updated.scene_id,
    revision: updated.revision,
    slotWithTargetId: slot1Id,
    slotWithoutTargetId: slot2Id,
    vehicleId: targetRobot.vehicle_id,
    siteId: targetRobot.site_id,
  }
}

test('Phase 2 首页车位图层、预览安全、权限控制与编辑器 slot_id/mode=parking 深链路', async ({
  page,
  request,
}) => {
  test.setTimeout(180_000)
  await page.setViewportSize({ width: 1440, height: 960 })
  const token = await getAccessToken(request)
  const h = { Authorization: `Bearer ${token}` }
  const fx = await createDraftSceneWithSlots(request, token)

  // 记录旧绑定以便结束时恢复
  const prevViewResp = await request.get(`/api/v1/scenes/console/${encodeURIComponent(fx.vehicleId)}`, {
    headers: h,
  })
  const prevSceneId: string | null = prevViewResp.ok()
    ? ((await prevViewResp.json()).scene?.scene_id ?? null)
    : null

  const bindResp = await request.put(`/api/v1/scenes/${fx.scene_id}/console-binding`, {
    headers: h,
    data: { vehicle_id: fx.vehicleId },
  })
  expect(bindResp.status(), await bindResp.text()).toBe(200)

  try {
    await loginPage(page, request)
    await page.goto('/monitor')
    await expect(page.getByTestId('scene-map')).toBeVisible({ timeout: 20_000 })

    // 1) 车位图层默认显示 + 计数正确
    await expect(page.getByTestId('scene-slots')).toBeVisible()
    await expect(page.getByTestId('scene-slot-count')).toContainText('车位 2')
    await expect(page.getByTestId('scene-add-slot-entry')).toBeVisible()

    // 2) 关闭车位图层仅隐藏 polygon，不影响底图与业务点位
    await page.getByTestId('layer-menu-trigger').click()
    await expect(page.getByTestId('layer-checkbox-slots')).toBeChecked()
    await page.getByTestId('layer-checkbox-slots').uncheck()
    await expect(page.getByTestId('scene-slots')).toHaveCount(0)
    await expect(page.getByTestId('scene-map')).toBeVisible()

    // 3) 重新打开图层恢复 polygon
    await page.getByTestId('layer-checkbox-slots').check()
    await expect(page.getByTestId('scene-slots')).toBeVisible()
    await page.getByTestId('layer-menu-trigger').click()

    // 4 & 5 & 6) 点击有关联目标的 S-01：预览信息正确、不发写请求、仍显示“编辑车位”
    const forbiddenWrites: string[] = []
    const onReq = (req: { method: () => string; url: () => string }) => {
      if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(req.method())) {
        if (/\/(tasks|missions|commands|scenes)/.test(req.url())) {
          forbiddenWrites.push(`${req.method()} ${req.url()}`)
        }
      }
    }
    page.on('request', onReq)

    await page.getByTestId('scene-slot-S-01').click({ force: true })
    await expect(page.getByTestId('scene-slot-bar')).toBeVisible()
    await expect(page.getByTestId('scene-slot-bar')).toContainText('车位 S-01')
    await expect(page.getByTestId('scene-slot-bar')).toContainText('4 顶点')
    await expect(page.getByTestId('scene-slot-bar')).toContainText('(-2.00, 1.20)')
    await expect(page.getByTestId('scene-slot-targets')).toBeVisible()
    await expect(page.getByTestId('scene-slot-edit')).toBeVisible()
    await expect(page.getByTestId('scene-slot-count')).toContainText('已选 S-01')

    // 7) 点击无关联目标且停用的 S-02：显示停用标记、无目标说明 + “编辑车位”
    await page.getByTestId('scene-slot-S-02').click({ force: true })
    await expect(page.getByTestId('scene-slot-bar')).toContainText('车位 S-02')
    await expect(page.getByTestId('scene-slot-disabled')).toBeVisible()
    await expect(page.getByTestId('scene-slot-no-targets')).toBeVisible()
    await expect(page.getByTestId('scene-slot-edit')).toBeVisible()

    page.off('request', onReq)
    expect(forbiddenWrites, '点击车位绝不能产生任何写请求或运动命令').toEqual([])

    // 9 & 10) 点击 S-01 编辑车位 → 携带精确 scene + slot_id 跳转，编辑器自动选中并聚焦
    await page.getByTestId('scene-slot-S-01').click({ force: true })
    await page.getByTestId('scene-slot-edit').click()
    await page.waitForURL(
      (url) =>
        url.pathname === '/maps/editor' &&
        url.searchParams.get('scene') === fx.scene_id &&
        url.searchParams.get('slot_id') === fx.slotWithTargetId,
      { timeout: 15_000 },
    )
    await expect(page.getByTestId('se-slot-code')).toHaveValue('S-01', { timeout: 15_000 })
    // 校验聚焦后 S-01 的 SVG 元素位于画布可见区域内
    const canvasRect = await page.getByTestId('se-canvas').boundingBox()
    const slotRect = await page.getByTestId('se-slot-S-01').boundingBox()
    expect(canvasRect).toBeTruthy()
    expect(slotRect).toBeTruthy()
    if (canvasRect && slotRect) {
      const slotCenterX = slotRect.x + slotRect.width / 2
      const slotCenterY = slotRect.y + slotRect.height / 2
      expect(slotCenterX).toBeGreaterThan(canvasRect.x)
      expect(slotCenterX).toBeLessThan(canvasRect.x + canvasRect.width)
      expect(slotCenterY).toBeGreaterThan(canvasRect.y)
      expect(slotCenterY).toBeLessThan(canvasRect.y + canvasRect.height)
    }

    // 13) DRAFT 编辑保存后 revision 增加；刷新后几何一致且 slot_id 恢复选中
    await page.getByTestId('se-slot-code').fill('S-01A')
    await page.getByTestId('se-slot-code').blur()
    await page.getByTestId('se-save').click()
    await expect(page.getByTestId('se-save')).toHaveText('保存草稿', { timeout: 15_000 })
    const afterSave = await (await request.get(`/api/v1/scenes/${fx.scene_id}`, { headers: h })).json()
    expect(afterSave.revision).toBeGreaterThan(fx.revision)
    const savedSlot = afterSave.parking_slots.find(
      (s: { slot_id: string }) => s.slot_id === fx.slotWithTargetId,
    )
    expect(savedSlot.code).toBe('S-01A')
    expect(savedSlot.center_x).toBeCloseTo(-2.0, 2)

    await page.reload()
    await expect(page.getByTestId('se-slot-code')).toHaveValue('S-01A', { timeout: 15_000 })

    // 14) 未保存修改离开提示有效
    await page.getByTestId('se-slot-code').fill('S-01B')
    await page.getByTestId('se-slot-code').blur()
    let confirmMsg = ''
    page.once('dialog', async (d) => {
      confirmMsg = d.message()
      await d.dismiss()
    })
    await page.getByRole('link', { name: '总览监控' }).click()
    expect(confirmMsg).toContain('未保存')
    expect(new URL(page.url()).pathname).toBe('/maps/editor')
    // 撤销本地未保存修改以便后续导航
    await page.getByTestId('se-undo').click()

    // 11) 首页“新增车位”入口 → mode=parking 仅激活矩形绘制工具，不自动创建车位
    await page.goto('/monitor')
    await expect(page.getByTestId('scene-add-slot-entry')).toBeVisible({ timeout: 15_000 })
    await page.getByTestId('scene-add-slot-entry').click()
    await page.waitForURL(
      (url) =>
        url.pathname === '/maps/editor' &&
        url.searchParams.get('scene') === fx.scene_id &&
        url.searchParams.get('mode') === 'parking',
      { timeout: 15_000 },
    )
    await expect(page.getByTestId('se-slot-tool-hint')).toBeVisible({ timeout: 15_000 })
    const afterModeParking = await (await request.get(`/api/v1/scenes/${fx.scene_id}`, { headers: h })).json()
    expect(afterModeParking.parking_slots).toHaveLength(2)

    // 12) PUBLISHED 场景不允许直接修改：mode=parking 提示并需先复制为 DRAFT
    const pubResp = await request.post(`/api/v1/scenes/${fx.scene_id}/publish`, {
      headers: h,
      data: { expected_revision: afterModeParking.revision },
    })
    expect(pubResp.status(), await pubResp.text()).toBe(200)
    await page.goto(`/maps/editor?scene=${fx.scene_id}&mode=parking`)
    await expect(page.getByTestId('se-slot-tool-hint')).toHaveCount(0)
    await expect(page.locator('.se-error')).toContainText('复制为新草稿', { timeout: 15_000 })

    // 8) 无 map.edit 权限时，首页隐藏“新增车位”与 SceneSlotBar“编辑车位”
    await page.route('**/api/v1/auth/me', async (route) => {
      const resp = await route.fetch()
      const data = await resp.json()
      data.permissions = (data.permissions ?? []).filter((p: string) => p !== 'map.edit')
      await route.fulfill({ response: resp, json: data })
    })
    await page.goto('/monitor')
    await expect(page.getByTestId('scene-slots')).toBeVisible({ timeout: 15_000 })
    await expect(page.getByTestId('scene-add-slot-entry')).toHaveCount(0)
    await page.getByTestId('scene-slot-S-01A').click({ force: true })
    await expect(page.getByTestId('scene-slot-bar')).toBeVisible()
    await expect(page.getByTestId('scene-slot-edit')).toHaveCount(0)
  } finally {
    if (prevSceneId) {
      await request
        .put(`/api/v1/scenes/${prevSceneId}/console-binding`, {
          headers: h,
          data: { vehicle_id: fx.vehicleId },
        })
        .catch(() => {})
    } else {
      await request
        .delete(`/api/v1/scenes/console/${encodeURIComponent(fx.vehicleId)}/binding`, {
          headers: h,
        })
        .catch(() => {})
    }
  }
})
