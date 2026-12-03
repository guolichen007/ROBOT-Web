/**
 * WEB-FIRST G3：V2.1 场景巡检计划客户端（/api/v1/scene-patrol-plans）。
 * 服务端是唯一权威：PUBLISHED 场景校验、身份冻结、站点隔离、乐观锁、PREVIEW_ONLY 强制。
 * 本模块只做类型、请求与纯展示辅助；不推导任何执行许可。
 */
import { api } from '@/lib/api'
import { newUuid } from '@/lib/id'

export type Frequency = 'ONCE' | 'DAILY' | 'WEEKLY'
export type Weekday = 'MON' | 'TUE' | 'WED' | 'THU' | 'FRI' | 'SAT' | 'SUN'
export type FailurePolicy = 'STOP' | 'CONTINUE' | 'REQUIRE_OPERATOR'
export type ActionType =
  | 'CAPTURE_RGB'
  | 'CAPTURE_THERMAL'
  | 'READ_SENSOR'
  | 'WAIT'
  | 'OPERATOR_CONFIRM'
  | 'MARK_POINT'
export type PlanStatus = 'DRAFT' | 'PAUSED' | 'ARCHIVED'

export interface V2Schedule {
  frequency: Frequency
  times: string[]
  weekdays?: Weekday[]
  date?: string | null
  timezone: string
  valid_from?: string | null
  valid_until?: string | null
}
export interface WaypointAction {
  action_id: string
  action_type: ActionType
  point_id: string
  order: number
  timeout_s: number
  required: boolean
  failure_policy: FailurePolicy
  params?: Record<string, unknown>
  capability_requirement?: string | null
  capability_level?: string
  capability_state?: string
}
export interface SnapshotWaypoint {
  index: number
  point_id: string
  code: string
  kind: string
  pose: { x: number; y: number; yaw: number }
  arrival: 'STOP' | 'PASS_THROUGH'
  xy_tolerance_m?: number
  yaw_tolerance_rad?: number
}
export interface RouteSnapshot {
  route_id: string
  code: string
  closed: boolean
  corridor_refs: string[]
  start_point_id: string
  home_point_id: string | null
  waypoints: SnapshotWaypoint[]
}
export interface ScenePatrolPlan {
  id: string
  plan_code: string
  name: string
  description: string | null
  site_id: string
  vehicle_id: string | null
  robot_name: string | null
  scene_id: string
  scene_version: number
  scene_digest: string
  nav_map_code: string
  nav_map_checksum: string
  route_id: string
  route_code_snapshot: string
  route_snapshot: RouteSnapshot
  waypoint_actions: WaypointAction[]
  schedule: V2Schedule
  status: PlanStatus
  execution_mode: 'PREVIEW_ONLY'
  real_execution: false
  revision: number
  scene_current_status: string
  scene_identity_state: 'FROZEN_MATCH' | 'FROZEN_SCENE_NOT_PUBLISHED'
  created_by_name: string | null
  updated_by_name: string | null
  created_at: string | null
  updated_at: string | null
}
export interface PlanOptions {
  vehicles: { vehicle_id: string; name: string; site_id: string }[]
  scenes: {
    scene_id: string
    map_code: string
    version: string
    revision: number
    site_id: string
    scene_digest: string
    nav_map_checksum: string
    published_at: string | null
  }[]
  action_types: ActionType[]
  failure_policies: FailurePolicy[]
  execution_mode: 'PREVIEW_ONLY'
}
export interface SceneRoutes {
  scene_id: string
  scene_version: number
  scene_digest: string
  nav_map_code: string
  nav_map_checksum: string
  routes: RouteSnapshot[]
}
export interface Occurrence {
  local: string
  utc: string
  weekday: Weekday
}
export interface PreviewResult {
  timezone: string
  occurrences: Occurrence[]
  notes: string[]
  conflicts: { plan_id: string; plan_code: string; at: string; delta_s: number }[]
  planning_reasons?: string[]
  capability_unknown_actions?: string[]
  runtime_gates?: string[]
  real_execution: false
  persisted: false
}
export interface PlanBody {
  name: string
  description: string
  vehicle_id: string
  scene_id: string
  route_id: string
  expected_scene_digest: string
  schedule: V2Schedule
  waypoint_actions: WaypointAction[]
}

const BASE = '/scene-patrol-plans'

export const WEEKDAYS: { value: Weekday; label: string }[] = [
  { value: 'MON', label: '周一' },
  { value: 'TUE', label: '周二' },
  { value: 'WED', label: '周三' },
  { value: 'THU', label: '周四' },
  { value: 'FRI', label: '周五' },
  { value: 'SAT', label: '周六' },
  { value: 'SUN', label: '周日' },
]
export const ACTION_LABEL: Record<ActionType, string> = {
  CAPTURE_RGB: '拍摄可见光',
  CAPTURE_THERMAL: '拍摄热成像',
  READ_SENSOR: '读取传感器',
  WAIT: '等待',
  OPERATOR_CONFIRM: '人工确认',
  MARK_POINT: '标记点位',
}
export const POLICY_LABEL: Record<FailurePolicy, string> = {
  STOP: '失败即停止',
  CONTINUE: '失败继续',
  REQUIRE_OPERATOR: '转人工处理',
}
export const STATUS_LABEL: Record<PlanStatus, string> = {
  DRAFT: '草稿',
  PAUSED: '已暂停',
  ARCHIVED: '已归档',
}
export const CAPABILITY_LABEL: Record<string, string> = {
  NOT_REQUIRED: '无需车载能力',
  CAPABILITY_UNKNOWN: '能力未知',
  UNKNOWN: '能力未知',
  DECLARED: '车端声明（未验证）',
  CONTRACT_VERIFIED: '合同已验证',
  FIELD_VERIFIED: '现场已验证',
}
/** 常用 IANA 时区（服务端校验任意 IANA 名称；此列表只是快捷选项，不代表浏览器时区） */
export const TIMEZONES = ['Asia/Shanghai', 'UTC', 'Asia/Tokyo', 'Europe/Berlin', 'America/New_York']

export function scheduleText(s: V2Schedule | null | undefined): string {
  if (!s) return '—'
  const times = s.times.join('、')
  const range = s.valid_from || s.valid_until ? ` · 有效 ${s.valid_from ?? '…'}~${s.valid_until ?? '…'}` : ''
  if (s.frequency === 'ONCE') return `单次 ${s.date ?? '?'} ${times}（${s.timezone}）`
  if (s.frequency === 'DAILY') return `每天 ${times}（${s.timezone}）${range}`
  const days = (s.weekdays ?? []).map((d) => WEEKDAYS.find((w) => w.value === d)?.label ?? d).join('')
  return `每周 ${days} ${times}（${s.timezone}）${range}`
}

/** 本地表单校验（服务端仍会复检）：返回第一条阻断原因，'' 表示可提交。 */
export function scheduleBlocker(s: V2Schedule): string {
  if (!s.timezone.trim()) return '请选择时区'
  if (!s.times.length) return '至少一个执行时刻'
  for (const t of s.times) if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(t)) return `时刻格式应为 HH:MM：${t}`
  if (new Set(s.times).size !== s.times.length) return '执行时刻重复'
  if (s.frequency === 'WEEKLY' && !(s.weekdays ?? []).length) return '每周计划至少选择一天'
  if (s.frequency === 'ONCE' && !s.date) return '单次计划必须选择日期'
  if (s.valid_from && s.valid_until && s.valid_from > s.valid_until) return '有效日期区间开始晚于结束'
  return ''
}

/** 只保留与频率相符的字段，避免把无关字段提交给服务端（服务端会拒绝）。 */
export function normalizeSchedule(s: V2Schedule): V2Schedule {
  return {
    frequency: s.frequency,
    times: [...s.times].sort(),
    weekdays: s.frequency === 'WEEKLY' ? s.weekdays : [],
    date: s.frequency === 'ONCE' ? s.date || null : null,
    timezone: s.timezone.trim(),
    valid_from: s.valid_from || null,
    valid_until: s.valid_until || null,
  }
}

export function nextActionId(existing: WaypointAction[]): string {
  const used = new Set(existing.map((a) => a.action_id))
  for (let i = 1; ; i++) {
    const id = `A${String(i).padStart(3, '0')}`
    if (!used.has(id)) return id
  }
}

export async function listPlans(params: Record<string, string> = {}): Promise<ScenePatrolPlan[]> {
  return (await api.get(BASE, { params })).data
}
export async function planOptions(): Promise<PlanOptions> {
  return (await api.get(`${BASE}/options`)).data
}
export async function sceneRoutes(sceneId: string): Promise<SceneRoutes> {
  return (await api.get(`${BASE}/scenes/${sceneId}/routes`)).data
}
export async function getPlan(id: string): Promise<ScenePatrolPlan> {
  return (await api.get(`${BASE}/${id}`)).data
}
export async function createPlan(body: PlanBody, key: string): Promise<ScenePatrolPlan> {
  return (await api.post(BASE, body, { headers: { 'Idempotency-Key': key } })).data
}
export async function updatePlan(
  id: string,
  body: PlanBody,
  expectedRevision: number,
): Promise<ScenePatrolPlan> {
  return (await api.put(`${BASE}/${id}`, { ...body, expected_revision: expectedRevision })).data
}
export async function transitionPlan(
  id: string,
  action: 'pause' | 'resume' | 'archive',
  expectedRevision: number,
): Promise<ScenePatrolPlan> {
  return (await api.post(`${BASE}/${id}/${action}`, { expected_revision: expectedRevision })).data
}
export async function copyPlan(id: string, name: string): Promise<ScenePatrolPlan> {
  return (await api.post(`${BASE}/${id}/copy`, { name }, { headers: { 'Idempotency-Key': newUuid() } })).data
}
export async function previewPlan(id: string, count = 5): Promise<PreviewResult> {
  return (await api.post(`${BASE}/${id}/preview`, { count })).data
}
export async function previewSchedule(
  schedule: V2Schedule,
  vehicleId: string | null,
  excludePlanId: string | null,
  count = 5,
): Promise<PreviewResult> {
  return (
    await api.post(`${BASE}/schedule-preview`, {
      schedule: normalizeSchedule(schedule),
      count,
      vehicle_id: vehicleId || null,
      exclude_plan_id: excludePlanId,
    })
  ).data
}
/** 服务端恒 409 PLAN_EXECUTION_FORBIDDEN；前端只用于展示拒绝原因，不提供可用入口。 */
export async function enablePlan(id: string): Promise<void> {
  await api.post(`${BASE}/${id}/enable`)
}
