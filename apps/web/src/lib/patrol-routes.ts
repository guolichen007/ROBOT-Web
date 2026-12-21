import { api } from '@/lib/api'
import { newUuid } from '@/lib/id'

export interface RouteWaypoint {
  name: string
  x: number
  y: number
  yaw: number
  dwell_s: number
}

export interface AssignedUserBrief {
  id: string
  username: string
  display_name: string
}

export interface AssignableUser {
  id: string
  username: string
  display_name: string
  email?: string | null
}

export interface VehiclePatrolRoute {
  id: string
  code: string
  route_no: number
  robot_vehicle_id: string
  name: string
  description: string
  source_file: string
  preset: boolean
  enabled: boolean
  closed: boolean
  waypoints: RouteWaypoint[]
  waypoint_count: number
  total_length_m: number
  assigned_user_ids?: string[]
  assigned_users?: AssignedUserBrief[]
  revision: number
  updated_at?: string | null
  updated_by_name?: string | null
}

export interface PatrolRoutesResponse {
  can_manage: boolean
  routes: VehiclePatrolRoute[]
  assignable_users: AssignableUser[]
}

export interface VehiclePatrolSchedule {
  id: string
  code: string
  robot_vehicle_id: string
  route_id: string
  route_no?: number
  route_code?: string
  route_name?: string
  waypoint_count?: number
  total_length_m?: number
  route_enabled?: boolean
  name: string
  description: string
  start_time: string
  end_time: string
  daily_count: number
  weekdays: string[]
  enabled: boolean
  last_run_at?: string | null
  last_task_code?: string | null
  updated_at?: string | null
  updated_by_name?: string | null
}

export interface PatrolSchedulesResponse {
  can_manage: boolean
  schedules: VehiclePatrolSchedule[]
}

export async function fetchPatrolRoutes(robotId?: string): Promise<PatrolRoutesResponse> {
  const { data } = await api.get<PatrolRoutesResponse>('/patrol-routes', {
    params: robotId ? { robot_id: robotId } : undefined,
  })
  return data
}

export async function createPatrolRoute(payload: {
  robot_vehicle_id: string
  name: string
  description: string
  route_no?: number | null
  enabled: boolean
  closed: boolean
  waypoints: RouteWaypoint[]
  assigned_user_ids: string[]
}): Promise<VehiclePatrolRoute> {
  const { data } = await api.post<VehiclePatrolRoute>('/patrol-routes', payload)
  return data
}

export async function updatePatrolRoute(
  routeId: string,
  payload: {
    name: string
    description: string
    enabled: boolean
    closed: boolean
    waypoints: RouteWaypoint[]
    assigned_user_ids?: string[]
  },
): Promise<VehiclePatrolRoute> {
  const { data } = await api.put<VehiclePatrolRoute>(`/patrol-routes/${encodeURIComponent(routeId)}`, payload)
  return data
}

export async function grantPatrolRoutePermissions(
  routeId: string,
  assignedUserIds: string[],
): Promise<VehiclePatrolRoute> {
  const { data } = await api.put<VehiclePatrolRoute>(
    `/patrol-routes/${encodeURIComponent(routeId)}/permissions`,
    { assigned_user_ids: assignedUserIds },
  )
  return data
}

export async function deletePatrolRoute(routeId: string): Promise<void> {
  await api.delete(`/patrol-routes/${encodeURIComponent(routeId)}`)
}

export async function fetchPatrolSchedules(robotId?: string): Promise<PatrolSchedulesResponse> {
  const { data } = await api.get<PatrolSchedulesResponse>('/patrol-routes/schedules', {
    params: robotId ? { robot_id: robotId } : undefined,
  })
  return data
}

export async function createPatrolSchedule(payload: {
  robot_vehicle_id: string
  route_id: string
  name: string
  description: string
  start_time: string
  end_time: string
  daily_count: number
  weekdays: string[]
  enabled: boolean
}): Promise<VehiclePatrolSchedule> {
  const { data } = await api.post<VehiclePatrolSchedule>('/patrol-routes/schedules', payload)
  return data
}

export async function updatePatrolSchedule(
  scheduleId: string,
  payload: {
    route_id: string
    name: string
    description: string
    start_time: string
    end_time: string
    daily_count: number
    weekdays: string[]
    enabled: boolean
  },
): Promise<VehiclePatrolSchedule> {
  const { data } = await api.put<VehiclePatrolSchedule>(
    `/patrol-routes/schedules/${encodeURIComponent(scheduleId)}`,
    payload,
  )
  return data
}

export async function deletePatrolSchedule(scheduleId: string): Promise<void> {
  await api.delete(`/patrol-routes/schedules/${encodeURIComponent(scheduleId)}`)
}

export async function dispatchPatrolRoute(
  routeId: string,
  payload: { schedule_id?: string | null; sync_waypoints?: boolean; source?: string } = {},
): Promise<{ task: Record<string, any>; command_id: string; route_id: string; route_no: number; route_name: string }> {
  const { data } = await api.post(`/patrol-routes/${encodeURIComponent(routeId)}/dispatch`, payload, {
    headers: { 'Idempotency-Key': newUuid() },
  })
  return data
}
