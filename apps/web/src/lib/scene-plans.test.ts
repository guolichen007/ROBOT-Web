import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  nextActionId,
  normalizeSchedule,
  scheduleBlocker,
  scheduleText,
  type V2Schedule,
} from './scene-plans'

const apiGet = vi.fn()
const apiPost = vi.fn()
const apiPut = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    get: (...args: unknown[]) => apiGet(...args),
    post: (...args: unknown[]) => apiPost(...args),
    put: (...args: unknown[]) => apiPut(...args),
  },
  errorMessage: (e: { message?: string }) => e?.message || String(e),
}))

const base: V2Schedule = { frequency: 'DAILY', times: ['08:30'], timezone: 'Asia/Shanghai' }

describe('scene-plans schedule helpers', () => {
  it('blocks invalid schedules before submit (server re-validates)', () => {
    expect(scheduleBlocker(base)).toBe('')
    expect(scheduleBlocker({ ...base, timezone: ' ' })).toBe('请选择时区')
    expect(scheduleBlocker({ ...base, times: [] })).toBe('至少一个执行时刻')
    expect(scheduleBlocker({ ...base, times: ['25:00'] })).toContain('HH:MM')
    expect(scheduleBlocker({ ...base, times: ['08:00', '08:00'] })).toBe('执行时刻重复')
    expect(scheduleBlocker({ ...base, frequency: 'WEEKLY', weekdays: [] })).toBe('每周计划至少选择一天')
    expect(scheduleBlocker({ ...base, frequency: 'ONCE', date: null })).toBe('单次计划必须选择日期')
    expect(scheduleBlocker({ ...base, valid_from: '2027-02-01', valid_until: '2027-01-01' })).toContain(
      '开始晚于结束',
    )
  })

  it('normalizes fields that do not belong to the frequency (server would reject them)', () => {
    const n = normalizeSchedule({
      frequency: 'DAILY',
      times: ['21:00', '09:00'],
      weekdays: ['MON'],
      date: '2027-01-01',
      timezone: ' Europe/Berlin ',
    })
    expect(n).toEqual({
      frequency: 'DAILY',
      times: ['09:00', '21:00'],
      weekdays: [],
      date: null,
      timezone: 'Europe/Berlin',
      valid_from: null,
      valid_until: null,
    })
    expect(normalizeSchedule({ ...base, frequency: 'WEEKLY', weekdays: ['FRI'] }).weekdays).toEqual(['FRI'])
  })

  it('renders schedule text with the IANA timezone (never the browser timezone)', () => {
    expect(scheduleText(base)).toBe('每天 08:30（Asia/Shanghai）')
    expect(scheduleText({ ...base, frequency: 'WEEKLY', weekdays: ['MON', 'FRI'], times: ['09:00'] })).toBe(
      '每周 周一周五 09:00（Asia/Shanghai）',
    )
    expect(scheduleText({ ...base, frequency: 'ONCE', date: '2027-01-02' })).toContain('单次 2027-01-02')
  })

  it('action ids are allocated from the smallest free number', () => {
    const mk = (id: string) =>
      ({
        action_id: id,
        action_type: 'WAIT',
        point_id: 'p',
        order: 0,
        timeout_s: 1,
        required: true,
        failure_policy: 'STOP',
      }) as const
    expect(nextActionId([])).toBe('A001')
    expect(nextActionId([mk('A001'), mk('A003')])).toBe('A002')
  })
})

const options = {
  vehicles: [{ vehicle_id: 'R001', name: '一号', site_id: 's1' }],
  scenes: [
    {
      scene_id: 'sc1',
      map_code: 'CORP',
      version: 'v1',
      revision: 3,
      site_id: 's1',
      scene_digest: 'a'.repeat(64),
      nav_map_checksum: 'ck',
      published_at: null,
    },
  ],
  action_types: ['CAPTURE_RGB', 'CAPTURE_THERMAL', 'READ_SENSOR', 'WAIT', 'OPERATOR_CONFIRM', 'MARK_POINT'],
  failure_policies: ['STOP', 'CONTINUE', 'REQUIRE_OPERATOR'],
  execution_mode: 'PREVIEW_ONLY',
}
const plan = {
  id: 'p1',
  plan_code: 'SPP-20261203-001',
  name: '夜间巡检',
  description: null,
  site_id: 's1',
  vehicle_id: 'R001',
  robot_name: '一号',
  scene_id: 'sc1',
  scene_version: 3,
  scene_digest: 'a'.repeat(64),
  nav_map_code: 'CORP',
  nav_map_checksum: 'ck',
  route_id: 'r1',
  route_code_snapshot: 'R1',
  route_snapshot: {
    route_id: 'r1',
    code: 'R1',
    closed: false,
    corridor_refs: [],
    start_point_id: 'w1',
    home_point_id: null,
    waypoints: [
      {
        index: 0,
        point_id: 'w1',
        code: 'WP1',
        kind: 'INSPECTION',
        pose: { x: 1, y: 2, yaw: 0 },
        arrival: 'STOP',
      },
    ],
  },
  waypoint_actions: [
    {
      action_id: 'A001',
      action_type: 'CAPTURE_THERMAL',
      point_id: 'w1',
      order: 0,
      timeout_s: 30,
      required: true,
      failure_policy: 'REQUIRE_OPERATOR',
      capability_state: 'CAPABILITY_UNKNOWN',
    },
  ],
  schedule: base,
  status: 'DRAFT',
  execution_mode: 'PREVIEW_ONLY',
  real_execution: false,
  revision: 2,
  scene_current_status: 'PUBLISHED',
  scene_identity_state: 'FROZEN_MATCH',
  created_by_name: 'admin',
  updated_by_name: 'admin',
  created_at: '2026-12-03T00:00:00Z',
  updated_at: '2026-12-03T00:00:00Z',
}

async function mountPanel(canEdit = true) {
  apiGet.mockImplementation((url: string) => {
    if (url === '/scene-patrol-plans') return Promise.resolve({ data: [plan] })
    if (url === '/scene-patrol-plans/options') return Promise.resolve({ data: options })
    if (url === '/scene-patrol-plans/p1') return Promise.resolve({ data: plan })
    return Promise.resolve({ data: null })
  })
  const { default: Panel } = await import('@/components/ScenePlanV2Panel.vue')
  const wrapper = mount(Panel, { props: { canEdit }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

describe('ScenePlanV2Panel safety properties', () => {
  beforeEach(() => {
    apiGet.mockReset()
    apiPost.mockReset()
    apiPut.mockReset()
  })

  it('lists plans with frozen identity and PREVIEW_ONLY, separate from legacy plans', async () => {
    const w = await mountPanel()
    expect(w.text()).toContain('场景巡检计划 V2')
    expect(w.text()).toContain('PREVIEW_ONLY')
    const row = w.get('[data-testid="v2-plan-row-SPP-20261203-001"]')
    expect(row.text()).toContain('CORP rev 3 · R1')
    expect(row.text()).toContain('仅预演')
    w.unmount()
  })

  it('detail shows capability unknown explicitly and the enable button is always disabled', async () => {
    const w = await mountPanel()
    await w.get('[data-testid="v2-plan-detail-SPP-20261203-001"]').trigger('click')
    await flushPromises()
    const actions = document.querySelector('[data-testid="v2-detail-actions"]')!
    expect(actions.textContent).toContain('能力未知')
    const enable = document.querySelector('[data-testid="v2-enable"]') as HTMLButtonElement
    expect(enable.disabled).toBe(true)
    expect(enable.title).toContain('PLAN_EXECUTION_FORBIDDEN')
    enable.click()
    expect(apiPost).not.toHaveBeenCalledWith(expect.stringContaining('/enable'))
    w.unmount()
  })

  it('pause sends the expected revision (optimistic lock)', async () => {
    apiPost.mockResolvedValue({ data: { ...plan, status: 'PAUSED', revision: 3 } })
    const w = await mountPanel()
    await w.get('[data-testid="v2-plan-detail-SPP-20261203-001"]').trigger('click')
    await flushPromises()
    ;(document.querySelector('[data-testid="v2-pause"]') as HTMLButtonElement).click()
    await flushPromises()
    expect(apiPost).toHaveBeenCalledWith('/scene-patrol-plans/p1/pause', { expected_revision: 2 })
    w.unmount()
  })

  it('editor offers no fire-device actions and blocks save until a published scene + route are chosen', async () => {
    const w = await mountPanel()
    await w.get('[data-testid="v2-plan-new"]').trigger('click')
    await flushPromises()
    const save = document.querySelector('[data-testid="v2-save"]') as HTMLButtonElement
    expect(save.disabled).toBe(true)
    expect(document.querySelector('[data-testid="v2-form-blocker"]')!.textContent).toContain('计划名称')
    const sceneSelect = document.querySelector('[data-testid="v2-scene-select"]') as HTMLSelectElement
    // 只出现已发布场景（options.scenes 来自服务端 PUBLISHED 过滤）
    expect(Array.from(sceneSelect.options).map((o) => o.value)).toEqual(['', 'sc1'])
    expect(options.action_types.some((t) => /FIRE|WATER|SHIELD|EXTINGUISH/.test(t))).toBe(false)
    w.unmount()
  })

  it('viewer without patrol.create sees no edit entry points', async () => {
    const w = await mountPanel(false)
    expect(w.find('[data-testid="v2-plan-new"]').exists()).toBe(false)
    expect(w.find('[data-testid="v2-plan-edit-SPP-20261203-001"]').exists()).toBe(false)
    w.unmount()
  })
})
