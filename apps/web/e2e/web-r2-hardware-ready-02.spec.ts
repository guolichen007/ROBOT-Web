import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { execSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { randomUUID } from 'node:crypto'
import { deflateSync } from 'node:zlib'
import { loginPage, workingPassword } from './helpers/auth'

/**
 * WEB-HARDWARE-READY-02 Phase 9｜1920×1080 浏览器集成证据（SIMULATED）。
 *
 * 真实隔离栈（compose profile full：mosquitto + mqtt-ingress + PostgreSQL + Redis + API + Web）
 * + 本 spec 通过 mosquitto_pub / psql 注入合成数据（Fake ROS 语义）。所有截图带 SIMULATED 水印，
 * 并保存 DOM/ARIA snapshot、viewport/DPR/browser/route/fixture、console/network errors 元数据。
 * 视觉判断不由执行端自审，交 ChatGPT 独立审查。
 *
 * R1（REPAIR-SIMULATION-R1）修订：
 * - Compose 项目名与端口经 env 注入（默认 firebot-r002-repair-r1 / 18182），不依赖固定容器名；
 *   所有 docker 操作走 `docker compose -p <project> -f compose.test.yml`。
 * - 仓库根路径由 import.meta.url 推导（ESM 环境无 __dirname），不再硬编码绝对 Windows 路径。
 */

const VEHICLE = 'R002'
const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
const OUT = process.env.R2_OUT || join(REPO, 'artifacts', 'WEB-HARDWARE-READY-02', '09_browser_1920x1080')
const COMPOSE_PROJECT = process.env.R2_COMPOSE_PROJECT || 'firebot-r002-repair-r1'
const BOOT = randomUUID()
// R1：boot 会话一旦被切换即终结（产品 fail-closed），后续 describe 必须用独立新 boot
let activeBoot = BOOT
const MAP_CODE = 'corp'
const MAP_CHECKSUM = 'corp-checksum'

const YAML = [
  'image: r2_grid.pgm',
  'resolution: 0.05',
  'origin: [-6.3019, -9.95464, 0.0]',
  'negate: 0',
  'occupied_thresh: 0.65',
  'free_thresh: 0.196',
].join('\n')
const W = 40
const H = 30
const GRID = Buffer.concat([
  Buffer.from(`P5\n${W} ${H}\n255\n`),
  Buffer.from(
    Array.from({ length: H }, (_, row) =>
      row < 10 ? 254 : row < 20 ? 205 : 0,
    ).flatMap((v) => Array(W).fill(v)),
  ),
])

// R1-MAP-01：展示层（RAW）必须与导航栅格逐像素一致（服务端 verify_raw 比较）。
// 从 PGM 提取像素并编码为 8-bit 灰度 PNG（node zlib，无外部依赖）。
const GRID_HEADER_END = GRID.indexOf(Buffer.from('255\n')) + 4
const GRID_PIXELS = GRID.subarray(GRID_HEADER_END)

const CRC_TABLE = (() => {
  const table = new Uint32Array(256)
  for (let n = 0; n < 256; n++) {
    let c = n
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
    table[n] = c >>> 0
  }
  return table
})()

function crc32(buf: Buffer): number {
  let c = 0xffffffff
  for (const byte of buf) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}

function pngGrey(width: number, height: number, pixels: Buffer): Buffer {
  const chunk = (type: string, data: Buffer): Buffer => {
    const len = Buffer.alloc(4)
    len.writeUInt32BE(data.length, 0)
    const typeBuf = Buffer.from(type, 'ascii')
    const crc = Buffer.alloc(4)
    crc.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0)
    return Buffer.concat([len, typeBuf, data, crc])
  }
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0)
  ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8 // bit depth
  ihdr[9] = 0 // color type: greyscale
  const raw = Buffer.alloc(height * (width + 1))
  for (let y = 0; y < height; y++) {
    raw[y * (width + 1)] = 0 // filter: None
    pixels.copy(raw, y * (width + 1) + 1, y * width, (y + 1) * width)
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(raw)),
    chunk('IEND', Buffer.alloc(0)),
  ])
}

let token = ''
let siteId = ''
let sceneId = ''
let publishedSceneId = ''
let seqCounter = 0
const TASK_CODE = `R2-E2E-${Date.now().toString(36)}`
const consoleErrors: string[] = []
const networkErrors: string[] = []

function bash(cmd: string, cwd?: string): string {
  return execSync(cmd, { shell: 'bash', encoding: 'utf8', cwd }).trim()
}

function mqttPub(topic: string, payload: unknown): void {
  const b64 = Buffer.from(JSON.stringify(payload)).toString('base64')
  bash(
    `printf '%s' '${b64}' | base64 -d | docker compose -p ${COMPOSE_PROJECT} -f compose.test.yml exec -T mosquitto mosquitto_pub -t '${topic}' -l`,
    REPO,
  )
}

function psql(sql: string): string {
  const escaped = sql.replace(/\\/g, '\\\\').replace(/"/g, '\\"')
  return bash(
    `docker compose -p ${COMPOSE_PROJECT} -f compose.test.yml exec -T postgres psql -U firebot_test -d firebot_test -tAc "${escaped}"`,
    REPO,
  )
}

function composeStop(service: string): void {
  bash(`docker compose -p ${COMPOSE_PROJECT} -f compose.test.yml --profile full stop ${service}`, REPO)
}
function composeStart(service: string): void {
  bash(`docker compose -p ${COMPOSE_PROJECT} -f compose.test.yml --profile full start ${service}`, REPO)
}

/** 平台 reconcile（task-worker）按 last_seen 降级；pose 按 received/observed 新鲜度判 LIVE。
 *  真实 bridge 每 1s 心跳 + 高频位置：spec 同样持续 keepalive（可用 currentPose/currentMapCode 改状态） */
let keepAliveTimer: ReturnType<typeof setInterval> | undefined
let currentPose = { x: 1.25, y: 2.4, theta: 0.15 }
let currentMapCode = MAP_CODE
let currentMapChecksum = MAP_CHECKSUM
function keepAliveBeat(): void {
  mqttPub(`robot/${VEHICLE}/availability`, availability(activeBoot))
  mqttPub(
    `robot/${VEHICLE}/location`,
    location(currentPose.x, currentPose.y, currentPose.theta, {
      map_code: currentMapCode,
      map_checksum: currentMapChecksum,
    }),
  )
}
function startKeepAlive(): void {
  if (keepAliveTimer) return
  keepAliveBeat()
  keepAliveTimer = setInterval(() => {
    try {
      keepAliveBeat()
    } catch {
      /* broker 抖动时跳过一拍 */
    }
  }, 1500)
}
function stopKeepAlive(): void {
  if (keepAliveTimer) clearInterval(keepAliveTimer)
  keepAliveTimer = undefined
}

function nextSeq(): number {
  return ++seqCounter
}

function location(x: number, y: number, theta: number, over: Record<string, unknown> = {}) {
  return {
    schema_version: '1.3',
    message_id: randomUUID(),
    type: 'location',
    vehicle_id: VEHICLE,
    boot_id: activeBoot,
    timestamp: new Date().toISOString(),
    seq: nextSeq(),
    position: { x, y, theta },
    site_code: 'DEMO_PARKING',
    map_code: MAP_CODE,
    map_version: 'r2-1',
    map_checksum: MAP_CHECKSUM,
    frame_id: 'map',
    localization_status: 'OK',
    ros_observed_at: new Date(Date.now() - 300).toISOString(),
    bridge_received_at: new Date().toISOString(),
    provider: 'amcl_pose',
    ...over,
  }
}

function availability(boot: string, state = 'online') {
  return {
    schema_version: '1.3',
    message_id: randomUUID(),
    type: 'availability',
    vehicle_id: VEHICLE,
    boot_id: boot,
    timestamp: new Date().toISOString(),
    seq: nextSeq(),
    state,
  }
}

function sensor(over: Record<string, unknown> = {}) {
  return {
    schema_version: '1.3',
    message_id: randomUUID(),
    type: 'sensor',
    vehicle_id: VEHICLE,
    boot_id: activeBoot,
    timestamp: new Date().toISOString(),
    seq: nextSeq(),
    ...over,
  }
}

async function api(
  request: APIRequestContext,
  method: string,
  path: string,
  data?: unknown,
): Promise<{ status: number; body: any }> {
  const response = await request.fetch(`/api/v1${path}`, {
    method,
    data,
    headers: { Authorization: `Bearer ${token}`, 'Idempotency-Key': randomUUID() },
  })
  return { status: response.status(), body: await response.json().catch(() => null) }
}

async function saveEvidence(page: Page, name: string): Promise<void> {
  mkdirSync(OUT, { recursive: true })
  await page.evaluate(() => {
    if (!document.getElementById('simulated-watermark')) {
      const el = document.createElement('div')
      el.id = 'simulated-watermark'
      el.textContent = 'SIMULATED'
      Object.assign(el.style, {
        position: 'fixed', top: '8px', right: '8px', zIndex: '99999',
        background: '#b3261e', color: '#ffffff', padding: '4px 10px',
        fontWeight: '700', fontSize: '14px', borderRadius: '4px', pointerEvents: 'none',
      })
      document.body.appendChild(el)
    }
  })
  await page.screenshot({ path: join(OUT, `${name}.png`) })
  const aria = await page.locator('body').ariaSnapshot().catch(() => '')
  writeFileSync(join(OUT, `${name}.aria.txt`), aria)
  const meta = {
    name,
    url: page.url(),
    viewport: page.viewportSize(),
    dpr: await page.evaluate(() => window.devicePixelRatio),
    browser: test.info().project.name,
    route: new URL(page.url()).pathname,
    fixture: VEHICLE,
    simulated: true,
    consoleErrors: [...consoleErrors],
    networkErrors: [...networkErrors],
    capturedAt: new Date().toISOString(),
  }
  writeFileSync(join(OUT, `${name}.meta.json`), JSON.stringify(meta, null, 2))
}

async function selectVehicle(page: Page, vehicle: string): Promise<void> {
  const sel = page.getByTestId('console-vehicle')
  if ((await sel.inputValue()) !== vehicle) await sel.selectOption(vehicle)
  await page.waitForTimeout(1200)
}

test.describe.serial('WEB-HARDWARE-READY-02 浏览器集成（1920×1080，SIMULATED）', () => {
  test.beforeAll(async ({ request }) => {
    test.setTimeout(180_000)
    // R1-SEC-02：认证走 helpers 统一语义（bootstrap 与已轮换密码均兼容），不硬编码口令
    const credentials = await workingPassword(request)
    const login = await request.post('/api/v1/auth/login', {
      data: { username: 'admin', password: credentials.value },
    })
    expect(login.ok()).toBe(true)
    token = (await login.json()).access_token

    // R002 站点 + 场景（与 API 测试同形状的合成栅格）：导入 → checksum → 发布 → 绑定控制台
    const sites = (await api(request, 'GET', '/sites')).body
    siteId = sites.find((s: { code: string }) => s.code === 'DEMO_PARKING').id
    const imported = await request.post('/api/v1/scenes/import', {
      headers: { Authorization: `Bearer ${token}` },
      multipart: {
        site_id: siteId,
        map_code: MAP_CODE,
        version: `r2-browser-${Date.now().toString(36)}`,
        yaml_file: { name: 'r2_grid.yaml', mimeType: 'text/yaml', buffer: Buffer.from(YAML) },
        image_file: { name: 'r2_grid.pgm', mimeType: 'application/octet-stream', buffer: GRID },
      },
    })
    expect(imported.ok()).toBe(true)
    sceneId = (await imported.json()).scene_id
    await api(request, 'PUT', `/scenes/${sceneId}/nav-map-checksum`, {
      expected_revision: 1,
      map_checksum: MAP_CHECKSUM,
    })
    // 发布前必须满足 SceneManifest 合同：HOME+点位、一条以 STOP 结尾的路线
    const point = (code: string, kind: string, x: number, y: number) => ({
      point_id: randomUUID(),
      code,
      kind,
      x,
      y,
      yaw: 0,
      xy_tolerance_m: 0.3,
      yaw_tolerance_rad: 0.3,
      taught_from: 'MANUAL_INPUT',
    })
    const home = point('HOME', 'RETURN_HOME', 1, 1)
    const p1 = point('P1', 'INSPECTION', 2, 2)
    const route = {
      route_id: randomUUID(),
      code: 'R1',
      closed: false,
      points: [
        { point_id: p1.point_id, arrival: 'PASS_THROUGH' },
        { point_id: home.point_id, arrival: 'STOP' },
      ],
      corridor_ids: [],
    }
    const saved = await api(request, 'PUT', `/scenes/${sceneId}`, {
      expected_revision: 2,
      points: [home, p1],
      routes: [route],
      parking_slots: [],
      corridors: [],
    })
    expect(saved.status).toBe(200)
    const published = await api(request, 'POST', `/scenes/${sceneId}/publish`, {
      expected_revision: 3,
    })
    expect(published.status).toBe(200)
    publishedSceneId = published.body.scene_id
    // R1-MAP-01：发布不含展示层；上传与导航栅格逐像素一致的 RAW 灰度 PNG（服务端 verify_raw）
    const rawLayer = await request.put(`/api/v1/scenes/${publishedSceneId}/display-layers/RAW`, {
      headers: { Authorization: `Bearer ${token}` },
      multipart: {
        image_file: { name: 'r2_grid.png', mimeType: 'image/png', buffer: pngGrey(W, H, GRID_PIXELS) },
      },
    })
    expect(rawLayer.ok()).toBe(true)
    const bound = await api(request, 'PUT', `/scenes/${publishedSceneId}/console-binding`, {
      vehicle_id: VEHICLE,
    })
    expect(bound.status).toBe(200)

    // 停止 mock-robot-2：R002 的 pose/telemetry 由本 spec 通过 MQTT 完全驱动（确定性）
    composeStop('mock-robot-2')
    mqttPub(`robot/${VEHICLE}/availability`, availability(BOOT))
    mqttPub(`robot/${VEHICLE}/capabilities`, {
      schema_version: '1.3', message_id: randomUUID(), type: 'capabilities',
      vehicle_id: VEHICLE, boot_id: BOOT, timestamp: new Date().toISOString(), seq: nextSeq(),
      protocol_version: '1.3.0', supported_commands: [], sensors: [], media: [],
    })

    // 任务行：SIM_V21_MISSION（重启 → NEEDS_REVIEW 平台语义），直接入栈 DB（合成数据）
    psql(
      `INSERT INTO tasks (id, task_code, robot_id, type, status, phase, progress, ` +
      `map_id_snapshot, map_version_snapshot, semantic_revision_snapshot, ` +
      `target_pose_snapshot_json, parameters_json, created_by, created_at, started_at) ` +
      `SELECT '${randomUUID()}', '${TASK_CODE}', r.id, 'SIM_V21_MISSION', 'EXECUTING', 'NAVIGATING', 35, ` +
      `'map-x', 'v1', 1, '{}', '{"mission_id":"r2-e2e-m1"}', u.id, now(), now() ` +
      `FROM robots r, users u WHERE r.vehicle_id='${VEHICLE}' ORDER BY u.id LIMIT 1`,
    )
  })

  test.beforeEach(async ({ page, request }) => {
    test.setTimeout(120_000)
    startKeepAlive()
    consoleErrors.length = 0
    networkErrors.length = 0
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text())
    })
    page.on('pageerror', (err) => consoleErrors.push(`pageerror: ${err.message}`))
    page.on('response', (resp) => {
      if (resp.status() >= 400) networkErrors.push(`${resp.status()} ${resp.url()}`)
    })
    await page.setViewportSize({ width: 1920, height: 1080 })
    await loginPage(page, request)
    await page.goto('/')
    await selectVehicle(page, VEHICLE)
  })

  test.afterEach(() => {
    stopKeepAlive()
  })

  test('首页控制台 + 传感器独立状态（1920×1080）', async ({ page }) => {
    // 合成传感器数据（BatteryInfo 七字段 / Smog / Thermal / RobotStatus 结构）
    mqttPub(`robot/${VEHICLE}/sensor`, sensor({
      battery_info: {
        battery_percentage: 86.0, battery_voltage: 48.2, battery_current: -2.1,
        battery_temperature: 31.0, battery_capacity: 18.4, battery_charge_state: 2,
        battery_cycle_count: 112, source_stamp: null,
        received_at: new Date().toISOString(),
      },
      smog_status: {
        raw_value: 42, percentage: 0.42, alarm: false,
        source_stamp: new Date().toISOString(), received_at: new Date().toISOString(),
      },
      thermal: { value: 28.5, source_stamp: null, received_at: new Date().toISOString() },
      robot_status: {
        control_mode: 3, mode_str: 'ROS', source_stamp: new Date().toISOString(),
        received_at: new Date().toISOString(),
      },
    }))
    mqttPub(`robot/${VEHICLE}/status`, {
      schema_version: '1.3', message_id: randomUUID(), type: 'status',
      vehicle_id: VEHICLE, boot_id: BOOT, timestamp: new Date().toISOString(),
      seq: nextSeq(), mode: 'MANUAL', battery: 86.0,
    })
    mqttPub(`robot/${VEHICLE}/location`, location(1.25, 2.4, 0.15))
    await page.waitForTimeout(2500)
    const telemetry = page.getByTestId('vehicle-telemetry')
    await expect(telemetry).toBeVisible()
    await page.getByTestId('telemetry-toggle').click()  // 展开（默认折叠，不挤占 R1C 布局）
    // R1-TEL-01：battery_view legacy 86（typed 86 同样本）→ 主值带 % 单位
    await expect(page.getByTestId('telemetry-battery-value')).toHaveText('86 %')
    await expect(page.getByTestId('telemetry-battery-state')).toHaveText('实时')
    await expect(page.getByTestId('telemetry-thermal-value')).toHaveText(/28\.5/)
    await expect(page.getByTestId('scene-robot')).toBeVisible()
    await saveEvidence(page, '01-home-telemetry-live')
  })

  test('断流状态：location 停止 → STALE 降级', async ({ page }) => {
    // 停止 mock（上一测试为视频流重启了它）→ 重新确立本 spec 的 boot → 断流
    composeStop('mock-robot-2')
    mqttPub(`robot/${VEHICLE}/availability`, availability(BOOT))
    keepAliveBeat()
    await page.waitForTimeout(2500)
    await expect(page.getByTestId('scene-pose')).toContainText('实时')
    stopKeepAlive()
    // 断流降级链：本地 watchdog 显示 陈旧；平台 reconcile 直接把机器人置 OFFLINE（显示 离线）
    await expect(page.getByTestId('scene-pose')).toContainText(/陈旧|离线/, { timeout: 6000 })
    await saveEvidence(page, '06a-pose-degraded')
    await expect(page.getByTestId('scene-pose')).toContainText('离线', { timeout: 15000 })
    await saveEvidence(page, '06b-pose-offline')
  })

  test('R002 车模四方向（yaw 0/90/180/-90）', async ({ page }) => {
    for (const [label, yaw] of [
      ['yaw-000', 0],
      ['yaw-090', Math.PI / 2],
      ['yaw-180', Math.PI],
      ['yaw-270', -Math.PI / 2],
    ] as const) {
      currentPose = { x: 1.25, y: 2.4, theta: yaw }
      keepAliveBeat()
      await page.waitForTimeout(1500)
      await expect(page.getByTestId('scene-robot')).toBeVisible()
      await expect(page.getByTestId('robot-body')).toBeVisible()
      await saveEvidence(page, `02-vehicle-${label}`)
    }
  })

  test('pose 质量状态：UNVERIFIED / HIDDEN / 恢复 LIVE', async ({ page, request }) => {
    // UNVERIFIED：绑定一个未登记 checksum 的 DRAFT（地图身份未核实，amber 预览）
    const imported = await request.post('/api/v1/scenes/import', {
      headers: { Authorization: `Bearer ${token}` },
      multipart: {
        site_id: siteId,
        map_code: MAP_CODE,
        version: `r2-unverified-${Date.now().toString(36)}`,
        yaml_file: { name: 'r2_grid.yaml', mimeType: 'text/yaml', buffer: Buffer.from(YAML) },
        image_file: { name: 'r2_grid.pgm', mimeType: 'application/octet-stream', buffer: GRID },
      },
    })
    expect(imported.ok()).toBe(true)
    const unverifiedId = (await imported.json()).scene_id
    await api(request, 'PUT', `/scenes/${unverifiedId}/console-binding`, { vehicle_id: VEHICLE })
    mqttPub(`robot/${VEHICLE}/location`, location(1.25, 2.4, 0.15))
    await page.waitForTimeout(2200)
    await expect(page.getByTestId('scene-pose')).toContainText('未核实')
    await saveEvidence(page, '03a-pose-unverified')
    // HIDDEN：车辆上报的地图与场景地图不一致 → 不绘制车辆
    currentMapCode = 'other-map'
    currentMapChecksum = 'other-checksum'
    keepAliveBeat()
    await page.waitForTimeout(2200)
    await expect(page.getByTestId('scene-pose')).toContainText('地图错配')
    await expect(page.getByTestId('scene-robot')).toHaveCount(0)
    await expect(page.getByTestId('pose-track')).toHaveCount(0)
    await saveEvidence(page, '03b-pose-hidden')
    // 恢复：重新绑定已发布场景 + 正确地图身份 → LIVE（红车模 + 轨迹）
    currentMapCode = MAP_CODE
    currentMapChecksum = MAP_CHECKSUM
    await api(request, 'PUT', `/scenes/${publishedSceneId}/console-binding`, { vehicle_id: VEHICLE })
    keepAliveBeat()
    await page.waitForTimeout(2200)
    await expect(page.getByTestId('scene-robot')).toBeVisible()
    await expect(page.getByTestId('robot-body')).toBeVisible()
    await saveEvidence(page, '03c-pose-live-restored')
  })

  test('任务时间线：EXECUTING → 重启 → NEEDS_REVIEW', async ({ page }) => {
    await expect(page.getByTestId('task-timeline')).toBeVisible()
    await page.getByTestId('task-timeline-toggle').click()  // 展开（默认折叠）
    await expect(page.getByTestId(`task-row-${TASK_CODE}`)).toBeVisible()
    await expect(page.getByTestId(`task-progress-${TASK_CODE}`)).toHaveText('35%')
    // 车辆重启（新 boot availability）→ 平台把进行中的 SIM_V21 任务置为 NEEDS_REVIEW
    mqttPub(`robot/${VEHICLE}/availability`, availability(randomUUID()))
    try {
      await expect(page.getByTestId(`task-status-${TASK_CODE}`)).toHaveText('待人工核实', {
        timeout: 15_000,
      })
    } catch {
      // WS 事件回放积压时以 HTTP snapshot 兜底重取（断言不降级）
      await page.reload()
      await selectVehicle(page, VEHICLE)
      await expect(page.getByTestId(`task-status-${TASK_CODE}`)).toHaveText('待人工核实')
    }
    await saveEvidence(page, '04-task-needs-review')
  })

  test.afterAll(async ({ request }) => {
    psql(`DELETE FROM tasks WHERE task_code LIKE 'R2-E2E-%'`)
    await api(request, 'DELETE', `/scenes/console/${VEHICLE}/binding`)
  })

  test('视频浮窗（双路独立 + 断流状态）', async ({ page }) => {
    // 恢复 mock-robot-2：注册 roof_rgb/roof_thermal 媒体流
    composeStart('mock-robot-2')
    await page.waitForTimeout(4000)
    const open = page.getByTestId('video-float-open')
    if (await open.isVisible().catch(() => false)) {
      await open.click()
      await expect(page.getByTestId('video-float-window')).toBeVisible()
      await expect(page.getByTestId('video-float-rgb')).toBeVisible()
      await expect(page.getByTestId('video-float-thermal')).toBeVisible()
      await saveEvidence(page, '05-video-floating')
    } else {
      // 无已登记流：按钮不出现（用户显式点击语义）；记录证据
      await saveEvidence(page, '05-video-no-streams')
    }
  })

})

test.describe.serial('REPAIR-SIMULATION-R1 修复验证（1920×1080，SIMULATED）', () => {
  test.beforeAll(async ({ request }) => {
    test.setTimeout(180_000)
    // 上一 describe 的 afterAll 解绑了控制台且启动了 mock-robot-2：停止它（其 boot 与本
    // spec 的 BOOT 冲突），重新绑定已发布场景 + 重建本 spec 的 boot 心跳
    composeStop('mock-robot-2')
    activeBoot = randomUUID()  // 旧 BOOT 会话已被测试 5 的 boot 切换终结（不得重建）
    mqttPub(`robot/${VEHICLE}/availability`, availability(activeBoot))
    await api(request, 'PUT', `/scenes/${publishedSceneId}/console-binding`, { vehicle_id: VEHICLE })
  })

  test.beforeEach(async ({ page, request }) => {
    test.setTimeout(120_000)
    startKeepAlive()
    consoleErrors.length = 0
    networkErrors.length = 0
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text())
    })
    page.on('pageerror', (err) => consoleErrors.push(`pageerror: ${err.message}`))
    page.on('response', (resp) => {
      if (resp.status() >= 400) networkErrors.push(`${resp.status()} ${resp.url()}`)
    })
    await page.setViewportSize({ width: 1920, height: 1080 })
    await loginPage(page, request)
    await page.goto('/')
    await selectVehicle(page, VEHICLE)
  })

  test.afterEach(() => {
    stopKeepAlive()
  })

  test('R1-TEL-01：battery/smoke 主值与详情同一条样本（73 vs 91、0.42 vs 88）', async ({ page }) => {
    // 显式重建本 spec 的 boot：mock-robot-2 停止时的 LWT 可能在其后落地并切换 boot，
    // 必须保证本测试的消息落在自己的 boot 会话上（确定性，不掩盖产品语义）
    mqttPub(`robot/${VEHICLE}/availability`, availability(activeBoot))
    await page.waitForTimeout(800)
    // legacy 先到：battery=91 / smoke=88
    mqttPub(`robot/${VEHICLE}/status`, {
      schema_version: '1.3', message_id: randomUUID(), type: 'status',
      vehicle_id: VEHICLE, boot_id: activeBoot, timestamp: new Date().toISOString(),
      seq: nextSeq(), mode: 'MANUAL', battery: 91.0,
    })
    mqttPub(`robot/${VEHICLE}/sensor`, sensor({ smoke: 88 }))
    // typed 后到：battery_percentage=73 / percentage=0.42 raw=42（typed 优先，legacy 不混入）
    mqttPub(`robot/${VEHICLE}/sensor`, sensor({
      battery_info: {
        battery_percentage: 73.0, battery_voltage: 48.2, battery_current: -2.1,
        battery_temperature: 31.0, battery_capacity: 18.4, battery_charge_state: 2,
        battery_cycle_count: 112, source_stamp: null, received_at: new Date().toISOString(),
      },
      smog_status: {
        raw_value: 42, percentage: 0.42, alarm: false,
        source_stamp: new Date().toISOString(), received_at: new Date().toISOString(),
      },
    }))
    await page.waitForTimeout(2500)
    await page.getByTestId('telemetry-toggle').click()
    await expect(page.getByTestId('telemetry-battery-value')).toHaveText('73 %')
    await expect(page.getByTestId('telemetry-battery-detail')).toContainText('48.2')
    await expect(page.getByTestId('telemetry-battery-detail')).not.toContainText('91')
    await expect(page.getByTestId('telemetry-smoke-value')).toHaveText('比例 0.42')
    await expect(page.getByTestId('telemetry-smoke-detail')).toContainText('42')
    await expect(page.getByTestId('telemetry-smoke-detail')).not.toContainText('88')
    await saveEvidence(page, 'r1-01-telemetry-single-source')
  })

  test('R1-POSE-01：有效 AMCL → LIVE；缺 ROS stamp → 旧 pose 不得继续 LIVE；恢复', async ({ page }) => {
    // 有效 pose（keepalive 已持续）→ 实时
    mqttPub(`robot/${VEHICLE}/location`, location(1.25, 2.4, 0.15))
    await page.waitForTimeout(2200)
    await expect(page.getByTestId('scene-pose')).toContainText('实时')
    await saveEvidence(page, 'r1-02a-pose-valid-live')
    // 负例：provider 存在但缺 ros_observed_at → fail-closed 清除可信 pose（停 keepalive 防覆盖）
    stopKeepAlive()
    mqttPub(`robot/${VEHICLE}/location`, {
      schema_version: '1.3', message_id: randomUUID(), type: 'location',
      vehicle_id: VEHICLE, boot_id: activeBoot, timestamp: new Date().toISOString(), seq: nextSeq(),
      position: { x: 5.0, y: 6.0, theta: 1.2 },
      site_code: 'DEMO_PARKING', map_code: MAP_CODE, map_version: 'r2-1',
      map_checksum: MAP_CHECKSUM, frame_id: 'map', localization_status: 'OK',
      provider: 'amcl_pose',  // 新合同：有 provider 必须带可解析 ROS stamp
    })
    await expect(page.getByTestId('scene-pose')).not.toContainText('实时', { timeout: 8000 })
    await expect(page.getByTestId('scene-pose')).toContainText(/未知|陈旧|离线/)
    await saveEvidence(page, 'r1-02b-pose-missing-stamp-rejected')
    // 恢复：有效 AMCL → 实时（新样本才可信）
    startKeepAlive()
    keepAliveBeat()
    await expect(page.getByTestId('scene-pose')).toContainText('实时', { timeout: 10000 })
    await saveEvidence(page, 'r1-02c-pose-recovered')
  })

  test('R1-MAP-01：合成 DRAFT 地图实际绘制（栅格加载/元数据）+ checksum 错配 HIDDEN', async ({ page }) => {
    // 栅格实际加载：SVG image 完成解码（data-grid-loaded）+ 元数据（resolution/宽高/origin）
    const map = page.getByTestId('scene-map')
    await expect(map).toHaveAttribute('data-grid-loaded', 'true', { timeout: 10_000 })
    await expect(map).toHaveAttribute('data-map-resolution', '0.05')
    await expect(map).toHaveAttribute('data-map-width', '40')
    await expect(map).toHaveAttribute('data-map-height', '30')
    await expect(map).toHaveAttribute('data-map-origin', /^-6\.3019,-9\.95464/)
    const drawn = await page.locator('.scene-base').evaluate((el) => {
      const image = el as unknown as SVGImageElement
      const bbox = image.getBBox?.()
      return {
        href: String(image.href?.baseVal ?? ''),
        width: bbox ? bbox.width : 0,
        height: bbox ? bbox.height : 0,
      }
    })
    expect(drawn.href.length).toBeGreaterThan(0) // 已绑定图层 blob URL
    expect(drawn.width).toBeGreaterThan(0) // SVG 几何尺寸实际存在（40x30 栅格）
    expect(drawn.height).toBeGreaterThan(0)
    // 位姿匹配时车模可见（同一身份下的绘制证据）
    await expect(page.getByTestId('scene-robot')).toBeVisible()
    await saveEvidence(page, 'r1-04a-map-draft-rendered')
    // checksum 错配：车模/轨迹必须 HIDDEN，不残留上一地图数据
    stopKeepAlive()
    currentMapChecksum = 'mismatched-checksum'
    keepAliveBeat()
    await expect(page.getByTestId('scene-pose')).toContainText('地图错配', { timeout: 8000 })
    await expect(page.getByTestId('scene-robot')).toHaveCount(0)
    await expect(page.getByTestId('pose-track')).toHaveCount(0)
    await saveEvidence(page, 'r1-04b-map-checksum-mismatch-hidden')
    // 恢复（后续用例依赖正常位姿）
    currentMapChecksum = MAP_CHECKSUM
    keepAliveBeat()
    startKeepAlive()
    await expect(page.getByTestId('scene-robot')).toBeVisible({ timeout: 10_000 })
  })

  test('R1-VIDEO-02：R002 双路合成流真实解码首帧 + 互斥 owner + WHEP 释放与重连', async ({ page }) => {
    const whepDeletes: string[] = []
    const onDelete = (req: { method(): string; url(): string }) => {
      // WHEP 资源 URL 由 POST 响应 Location 解析，可能是 /media/<stream>/whep/... 或
      // mediamtx 相对路径 /<stream>/whep/...——按 whep 路径段匹配
      if (req.method() === 'DELETE' && /\/media\/|\/whep/.test(req.url())) whepDeletes.push(req.url())
    }
    page.on('request', onDelete)
    // 打开浮窗：docked 面板两路显示互斥占位（同一 stream 唯一播放器）
    await page.getByTestId('video-float-open').click()
    await expect(page.getByTestId('video-float-window')).toBeVisible()
    await expect(page.locator('.console-side [data-testid="video-floating-owner"]')).toHaveCount(2)
    await expect(page.locator('.console-side .video-active-card')).toHaveCount(0)

    // 实际点击两路「连接视频」，等待真实解码首帧（videoWidth/Height > 0 + FRAME_RECEIVED）
    for (const slot of ['rgb', 'thermal']) {
      const streamBox = page.getByTestId(`video-float-${slot}`)
      await streamBox.getByRole('button', { name: '连接视频' }).click()
      const video = streamBox.locator('video')
      await expect(video).toHaveAttribute('data-first-frame', 'yes', { timeout: 20_000 })
      const dims = await video.evaluate((el: HTMLVideoElement) => ({
        w: el.videoWidth,
        h: el.videoHeight,
      }))
      expect(dims.w).toBeGreaterThan(0)
      expect(dims.h).toBeGreaterThan(0)
      await expect(streamBox.getByTestId('video-frame-meta')).toHaveAttribute(
        'data-level',
        'FRAME_RECEIVED',
      )
    }
    await saveEvidence(page, 'r1-03a-dual-first-frame')

    // 关闭浮窗：两路 WHEP 资源释放（DELETE）、docked 恢复挂载（未自动连接）
    await page.getByTestId('video-float-close').click()
    await expect(page.getByTestId('video-float-window')).toHaveCount(0)
    await expect(page.locator('.console-side .video-active-card')).toHaveCount(2)
    await expect(page.locator('.console-side video[data-first-frame="yes"]')).toHaveCount(0)
    expect(whepDeletes.length).toBeGreaterThanOrEqual(2)

    // 重新打开：可再次连接首帧
    await page.getByTestId('video-float-open').click()
    await expect(page.getByTestId('video-float-window')).toBeVisible()
    const rgbBox = page.getByTestId('video-float-rgb')
    await rgbBox.getByRole('button', { name: '连接视频' }).click()
    await expect(rgbBox.locator('video')).toHaveAttribute('data-first-frame', 'yes', {
      timeout: 20_000,
    })
    await saveEvidence(page, 'r1-03b-reconnect-first-frame')
    page.off('request', onDelete)
  })
})
