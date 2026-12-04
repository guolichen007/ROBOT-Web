/**
 * WEB-R1B scene persistence client (storage_version=2, /api/v1/scenes).
 * The server is the authority: it re-validates the import and guards every write with
 * expected_revision (409 REVISION_CONFLICT on a stale editor — never a silent overwrite).
 */
import { api } from '@/lib/api'
import { makePose, type SceneState } from '@/lib/scene-editor'

export interface ServerPoint {
  point_id: string
  code: string
  kind: SceneState['points'][number]['kind']
  x: number
  y: number
  yaw: number
  xy_tolerance_m?: number | null
  yaw_tolerance_rad?: number | null
  taught_from: 'MANUAL_INPUT' | 'MAP_CLICK' | 'VEHICLE_POSE'
  slot_id?: string | null
}
export interface ServerSlot {
  slot_id: string
  code: string
  polygon: { x: number; y: number }[]
  center_x: number
  center_y: number
  center_yaw: number
  enabled: boolean
}
export interface ServerCorridor {
  corridor_id: string
  code: string
  kind: 'RIGHT_LANE'
  centerline: { x: number; y: number }[]
  width_m: number
}
export interface SceneListItem {
  scene_id: string
  map_code: string
  site_id?: string
  version: string
  status: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED'
  revision: number
  scene_digest: string | null
  traversability: string
  nav_image_sha256?: string | null
  nav_yaml_sha256?: string | null
  nav_map_checksum?: string | null
  has_nav_image?: boolean
  has_nav_yaml?: boolean
  display_layers?: number
  created_at: string | null
  published_at: string | null
  points: number
  routes: number
}
export interface ServerScene {
  scene_id: string
  map_code: string | null
  version: string
  status: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED'
  storage_version: 2
  revision: number
  traversability: string
  scene_digest?: string | null
  published_at?: string | null
  manifest_url?: string | null
  parking_slots?: ServerSlot[]
  corridors?: ServerCorridor[]
  nav_map: {
    resolution_m_per_px: number
    origin: { x: number; y: number; yaw: number | null }
    width_px: number
    height_px: number
    occupied_thresh: number
    free_thresh: number
    negate: 0 | 1
    image_sha256: string
    yaml_sha256: string
    map_checksum: string | null
    image_url: string
  }
  points: ServerPoint[]
  /** WEB-R2: server-verified presentation layers (never navigation assets) */
  display_layers?: DisplayLayer[]
  routes: {
    route_id: string
    code: string
    closed: boolean
    points: { point_id: string; arrival: 'PASS_THROUGH' | 'STOP' }[]
    corridor_ids?: string[]
  }[]
}

export async function importScene(
  siteId: string,
  mapCode: string,
  version: string,
  yaml: File,
  image: File,
): Promise<ServerScene> {
  const form = new FormData()
  form.append('site_id', siteId)
  form.append('map_code', mapCode)
  form.append('version', version)
  form.append('yaml_file', yaml)
  form.append('image_file', image)
  return (await api.post('/scenes/import', form)).data
}

export async function loadScene(sceneId: string): Promise<ServerScene> {
  return (await api.get(`/scenes/${sceneId}`)).data
}

export async function loadNavImage(scene: ServerScene): Promise<Uint8Array> {
  const res = await api.get(scene.nav_map.image_url.replace(/^\/api\/v1/, ''), {
    responseType: 'arraybuffer',
  })
  return new Uint8Array(res.data as ArrayBuffer)
}

/** Server scene -> editor state. Every waypoint keeps its stored arrival (WEB-R1C). */
export function toEditorState(s: ServerScene): SceneState {
  const n = s.nav_map
  return {
    scene_id: s.scene_id,
    scene_version: s.revision,
    base_scene_version: s.revision,
    status: s.status,
    site_code: 'SERVER',
    nav_map: {
      map_code: s.map_code ?? 'UNKNOWN',
      map_version: s.version,
      frame_id: 'map',
      resolution_m_per_px: n.resolution_m_per_px,
      origin: makePose(n.origin.x, n.origin.y, n.origin.yaw ?? 0),
      width_px: n.width_px,
      height_px: n.height_px,
      image_sha256: n.image_sha256,
      yaml_sha256: n.yaml_sha256,
      map_checksum: n.map_checksum ?? '',
      occupied_thresh: n.occupied_thresh,
      free_thresh: n.free_thresh,
      negate: n.negate,
    },
    points: s.points.map((p) => ({
      point_id: p.point_id,
      code: p.code,
      kind: p.kind,
      pose: makePose(p.x, p.y, p.yaw),
      ...(p.xy_tolerance_m ? { xy_tolerance_m: p.xy_tolerance_m } : {}),
      ...(p.yaw_tolerance_rad ? { yaw_tolerance_rad: p.yaw_tolerance_rad } : {}),
      taught_from: p.taught_from,
      parking_slot_code: (s.parking_slots ?? []).find((x) => x.slot_id === p.slot_id)?.code ?? null,
    })),
    parking_slots: (s.parking_slots ?? []).map((x) => ({
      slot_id: x.slot_id,
      code: x.code,
      polygon: x.polygon,
      center: makePose(x.center_x, x.center_y, x.center_yaw),
      enabled: x.enabled,
    })),
    routes: s.routes.map((r) => ({
      route_id: r.route_id,
      code: r.code,
      closed: r.closed,
      point_refs: r.points.map((x) => x.point_id),
      arrivals: r.points.map((x) => x.arrival),
      corridor_refs: r.corridor_ids ?? [],
    })),
    corridors: (s.corridors ?? []).map((c) => ({ ...c })),
  }
}

export async function saveScene(
  sceneId: string,
  expectedRevision: number,
  s: SceneState,
): Promise<ServerScene> {
  return (
    await api.put(`/scenes/${sceneId}`, {
      expected_revision: expectedRevision,
      points: s.points.map((p) => ({
        point_id: p.point_id,
        code: p.code,
        kind: p.kind,
        x: p.pose.x,
        y: p.pose.y,
        yaw: p.pose.yaw,
        xy_tolerance_m: p.xy_tolerance_m ?? null,
        yaw_tolerance_rad: p.yaw_tolerance_rad ?? null,
        taught_from: p.taught_from ?? 'MANUAL_INPUT',
        slot_id: s.parking_slots.find((x) => x.code === p.parking_slot_code)?.slot_id ?? null,
      })),
      parking_slots: s.parking_slots.map((x) => ({
        slot_id: x.slot_id,
        code: x.code,
        polygon: x.polygon,
        center_x: x.center.x,
        center_y: x.center.y,
        center_yaw: x.center.yaw,
        enabled: x.enabled ?? true,
      })),
      corridors: s.corridors.map((c) => ({ ...c })),
      routes: s.routes.map((r) => ({
        route_id: r.route_id,
        code: r.code,
        closed: r.closed,
        points: r.point_refs.map((id, i) => ({
          point_id: id,
          // never re-derived from position: an intermediate STOP stays STOP (WEB-R1C)
          arrival: r.arrivals[i],
        })),
        corridor_ids: r.corridor_refs,
      })),
    })
  ).data
}

export interface SceneListParams {
  page?: number
  page_size?: number
  q?: string
  status?: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED'
  site_id?: string
}

export interface SceneListResult {
  items: SceneListItem[]
  total: number
  page: number
  page_size: number
}

export async function listScenes(params: SceneListParams = {}): Promise<SceneListResult> {
  const query: Record<string, string | number> = {}
  if (params.page !== undefined && params.page > 0) query.page = params.page
  if (params.page_size !== undefined && params.page_size > 0) query.page_size = params.page_size
  if (params.q) query.q = params.q
  if (params.status) query.status = params.status
  if (params.site_id) query.site_id = params.site_id
  return (await api.get('/scenes', { params: query })).data
}
export async function setNavMapChecksum(id: string, rev: number, checksum: string): Promise<ServerScene> {
  return (await api.put(`/scenes/${id}/nav-map-checksum`, { expected_revision: rev, map_checksum: checksum }))
    .data
}
export async function publishScene(id: string, rev: number): Promise<ServerScene> {
  return (await api.post(`/scenes/${id}/publish`, { expected_revision: rev })).data
}
/** 当前位置示教: the server reads the vehicle's live pose itself. */
export async function teachPoint(
  id: string,
  rev: number,
  body: { vehicle_id: string; point_id: string; code: string; kind: string },
): Promise<ServerScene> {
  return (await api.post(`/scenes/${id}/teach`, { expected_revision: rev, ...body })).data
}

/** WEB-R2: read-only pre-check of 当前位置示教 (same server rules as teachPoint, writes nothing). */
export interface TeachEligibility {
  eligible: boolean
  code: string | null
  detail: string
  pose: { x: number; y: number; yaw: number; observed_at: string; received_at: string } | null
}
export async function teachEligibility(id: string, vehicleId: string): Promise<TeachEligibility> {
  return (await api.get(`/scenes/${id}/teach-eligibility`, { params: { vehicle_id: vehicleId } })).data
}

/** Machine code of an API error, e.g. REVISION_CONFLICT; '' when absent. */
export function apiErrorCode(error: unknown): string {
  const e = error as { response?: { data?: { error?: { code?: string } } } }
  return e?.response?.data?.error?.code ?? ''
}

/**
 * W1/W2 UX: the server MESSAGE carries the specific refusal reason even when the outer code is
 * generic (e.g. publish -> SCENE_INVALID with "RETURN_HOME_POINT_MISSING:points" inside the
 * message). Never hide the outer code: diagnostics keep the machine code, the operator sees why.
 */
export function apiErrorText(error: unknown): string {
  const e = error as { response?: { data?: { error?: { code?: string; message?: string } } } }
  const err = e?.response?.data?.error
  if (!err?.message) return apiErrorCode(error) || (error as Error)?.message || '请求失败'
  return err.code ? `${err.code} × ${err.message}` : err.message
}

// ---------------------------------------------------------------- WEB-R2 console map
export interface DisplayLayer {
  kind: 'OPERATIONAL' | 'RAW'
  sha256: string
  width_px: number
  height_px: number
  nav_image_sha256: string
  palette: Record<string, unknown>
  class_counts: { free: number; occupied: number; unknown: number }
  source_note?: string | null
  url: string
}
export type ConsoleMode = 'LOADED' | 'BOUND_PUBLISHED' | 'BOUND_DRAFT_PREVIEW' | 'BOUND_ARCHIVED' | 'NONE'
export type IdentityState = 'MATCH' | 'UNVERIFIED' | 'MISMATCH' | 'UNKNOWN'
export type PoseState = 'LIVE' | 'UNVERIFIED' | 'STALE' | 'OFFLINE' | 'UNKNOWN' | 'HIDDEN'
export interface ConsoleView {
  vehicle_id: string
  environment: 'SIM' | 'REAL'
  server_now: string
  mode: ConsoleMode
  draft_preview: boolean
  binding: { map_version_id: string; bound_at: string | null } | null
  scene: ServerScene | null
  map_identity: {
    state: IdentityState
    reason: string | null
    vehicle: { map_code: string | null; map_version: string | null; map_checksum: string | null }
    scene: { map_code: string | null; map_version: string; map_checksum: string | null } | null
  }
  pose: {
    state: PoseState
    reasons: string[]
    frame_id?: string | null
    observed_age_s?: number | null
    x: number | null
    y: number | null
    theta: number | null
    observed_at: string | null
    received_at: string | null
    age_s: number | null
    boot_id: string | null
    source: string | null
    provider?: string | null
    localization_status: string | null
  }
  legacy_map_allowed: boolean
  /** WEB-R4 P0-01: decided by configuration, never by the map the vehicle reports */
  business_mode?: 'SCENE_V2' | 'LEGACY_V1' | 'LEGACY_TEST'
  scene_status?: 'SCENE' | 'SCENE_V2_NOT_CONFIGURED' | 'SCENE_V2_MAP_MISMATCH' | 'LEGACY_MAP' | 'NO_MAP'
  /** WEB-R3: server admission of scene missions (null when no V2 scene) */
  mission_admission: MissionAdmission | null
  authority: { is_load: boolean; admits_tasks: boolean; authorises_motion: false }
}
export type SceneAction = 'patrol_start' | 'navigate_to_point' | 'return_home'
export interface MissionAdmission {
  /** WEB-R4 P1-05: the vehicle / boot session this answer was evaluated for */
  vehicle_id?: string
  boot_id?: string | null
  scene_id: string
  scene_version: number
  scene_status: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED'
  evaluated_at: string
  valid_until: string
  common_reasons: string[]
  actions: Record<SceneAction, { allowed: boolean; reasons: string[] }>
  home_point_id: string | null
  active_task_id: string | null
  active_task_status?: string | null
  executor: 'SIM_EXECUTOR' | null
  executor_capabilities?: Record<string, unknown> | null
  /** WEB-R4 P1-03: per published route, what the executor cannot honour (empty = executable) */
  routes?: { route_id: string; code: string; closed: boolean; reasons: string[] }[]
}
export type MissionKind = 'PATROL' | 'NAVIGATE_TO_POINT' | 'RETURN_HOME'
export interface SceneMissionCreated {
  task_id: string
  idempotent_replay: boolean
  mission_request: { mission_id: string; mission_kind: MissionKind; scene_version: number }
}
/**
 * WEB-R4 P1-04: the Idempotency-Key identifies ONE operator intent. The caller keeps the same key
 * when it retries after a lost response (see lib/mission-intent.ts); the server answers the same
 * mission for the same key + body and 409 for the same key with another body.
 */
export async function createSceneMission(
  sceneId: string,
  body: {
    vehicle_id: string
    mission_kind: MissionKind
    route_id?: string
    point_id?: string
  },
  idempotencyKey: string,
): Promise<SceneMissionCreated> {
  return (
    await api.post(`/scenes/${sceneId}/sim-missions`, body, {
      headers: { 'Idempotency-Key': idempotencyKey },
    })
  ).data
}
export async function disposeSceneMission(
  missionId: string,
  note: string,
): Promise<{ status: string; phase: string; failure_code: string }> {
  return (
    await api.post(`/scenes/sim-missions/${missionId}/disposition`, {
      note,
      confirm_vehicle_inspected: true,
    })
  ).data
}
export async function cancelSceneMission(missionId: string): Promise<{ status: string }> {
  return (await api.post(`/scenes/sim-missions/${missionId}/cancel`)).data
}

export async function loadConsoleView(vehicleId: string): Promise<ConsoleView> {
  return (await api.get(`/scenes/console/${encodeURIComponent(vehicleId)}`)).data
}

export async function bindConsoleScene(sceneId: string, vehicleId: string): Promise<ConsoleView> {
  return (await api.put(`/scenes/${sceneId}/console-binding`, { vehicle_id: vehicleId })).data
}

export async function unbindConsoleScene(vehicleId: string): Promise<ConsoleView> {
  return (await api.delete(`/scenes/console/${encodeURIComponent(vehicleId)}/binding`)).data
}

/**
 * Display layers are fetched once per content digest (sha256 pinned in the URL; the server
 * refuses a different picture) and kept as object URLs keyed by `${scene}:${kind}:${sha}` —
 * a cached image can never be shown for another scene or another version.
 */
const layerCache = new Map<string, Promise<string>>()
export function layerCacheKey(sceneId: string, layer: DisplayLayer): string {
  return `${sceneId}:${layer.kind}:${layer.sha256}`
}
export function fetchLayerUrl(sceneId: string, layer: DisplayLayer): Promise<string> {
  const key = layerCacheKey(sceneId, layer)
  let hit = layerCache.get(key)
  if (!hit) {
    hit = api
      .get(layer.url.replace(/^\/api\/v1/, ''), { responseType: 'blob' })
      .then((res) => URL.createObjectURL(res.data as Blob))
    hit.catch(() => layerCache.delete(key))
    layerCache.set(key, hit)
  }
  return hit
}

// ---------------------------------------------------------------- WEB-R3 version lifecycle
export async function newDraftFrom(sceneId: string, version: string): Promise<ServerScene> {
  return (await api.post(`/scenes/${sceneId}/drafts`, { version })).data
}
export async function archiveScene(sceneId: string): Promise<ServerScene> {
  return (await api.post(`/scenes/${sceneId}/archive`)).data
}
export interface PointCheck {
  point_id: string
  code: string
  col: number
  row: number
  cell: 'free' | 'occupied' | 'unknown' | 'outside'
}
export async function pointChecks(sceneId: string): Promise<{ points: PointCheck[]; note: string }> {
  return (await api.get(`/scenes/${sceneId}/point-checks`)).data
}

// ---------------------------------------------------------------- R002 DAY06-A6 §A1：1 m 作业预检
/** 服务端权威预检（advisory，只读）。measured/minimum 恒 null；safe_to_deploy 恒 false。 */
export interface OperationAdvisory {
  advisory: boolean
  scene_id: string
  scene_status: string
  scene_revision: number
  map_identity: { map_code: string | null; map_version: string; map_checksum: string | null }
  pose: { x: number; y: number; yaw: number }
  gaps: {
    nominal_gap_m: number
    door_depth_m: number
    planned_gap_to_slot_boundary_m: number | null
    measured_gap_m: number | null
    minimum_verified_gap_m: number | null
    planning_xy_tolerance_m: number
    planning_yaw_tolerance_rad: number
    lateral_envelope_extra_m: number | null
    remaining_nominal_m: number | null
  }
  envelope: {
    body_corners: { x: number; y: number }[]
    door_band_corners: { x: number; y: number }[]
    door_band_candidate: boolean
    door_band_note: string
  }
  checks: { code: string; ref: string; level: 'error' | 'warning'; detail: string }[]
  verification: { status: string; safe_to_deploy: boolean; reasons: string[] }
  source: string | null
}

export async function operationPrecheck(
  sceneId: string,
  body: { x: number; y: number; yaw: number; slot_id?: string | null },
): Promise<OperationAdvisory> {
  return (await api.post(`/scenes/${sceneId}/operation-precheck`, body)).data
}
