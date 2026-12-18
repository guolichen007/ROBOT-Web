export type OnlineState = 'ONLINE' | 'STALE' | 'OFFLINE'

export interface UserProfile {
  id: string
  username: string
  email?: string | null
  display_name: string
  must_change_password: boolean
  roles: string[]
  permissions: string[]
  scope_mode?: 'GLOBAL' | 'ASSIGNED'
  site_ids?: string[]
  robot_ids?: string[]
  enterprise_id?: string | null
  enterprise_code?: string | null
  enterprise_name?: string | null
  enterprise_email_domains?: string[]
  authz_revision?: number
}

export interface TelemetryView {
  value?: number | null
  source?: 'typed' | 'legacy' | null
  detail?: Record<string, unknown> | null
  sample_received_at?: string | null
  view_received_at?: string | null
}

export interface RobotState {
  agent_protocol?: 'CANONICAL_MQTT' | 'VEHICLE_AGENT_V1' | 'ROS_COMPAT'
  vehicle_agent_ready?: Record<string, boolean>
  vehicle_agent_execution?: VehicleAgentExecution
  // G3：服务端登记的模拟来源（SIMULATED_VEHICLE_IDS）；真实车辆为 null
  simulation?: { simulated: true; label: 'SIMULATED'; source: string } | null
  /** Contract 2.1 OperationReadiness (server-only source of truth); absent until the API provides it. */
  operation_readiness?: OperationReadiness | null
  /** current vehicle boot session (DB authority); readiness for another boot is void */
  boot_id?: string | null
  deployment_environment?: 'REAL' | 'SIM' | string
  agent_state?: AgentState
  id?: string
  vehicle_id: string
  name?: string
  model?: string
  enabled?: boolean
  online_state?: OnlineState
  last_seen_at?: string | null
  current_map_id?: string | null
  current_map_version?: string | null
  x?: number
  y?: number
  theta?: number
  linear?: number
  angular?: number
  linear_x?: number
  linear_y?: number
  angular_z?: number
  planar_speed?: number
  battery?: number | null
  mode?: string
  current_mode?: string
  estop_active?: boolean | null
  map_version?: string
  smoke?: number
  bottom_ir?: number
  top_ir?: number
  top_ir_max?: number
  /** G2-F typed telemetry（WS vehicle.sensor 事件投影；无 Provider 时键缺失，绝不填 0/false） */
  thermal?: {
    value?: number | null
    max_temp?: number | null
    source_stamp?: string | null
    received_at?: string | null
  } | null
  battery_info?: Record<string, unknown> | null
  smog_status?: Record<string, unknown> | null
  robot_status?: Record<string, unknown> | null
  /**
   * R1-TEL-01 归一化数据源视图（Ingress 单一权威投影）：
   * 主值与详情来自同一条样本；typed 新鲜时优先，typed 过期后 legacy 接管（detail 一并清除）。
   */
  battery_view?: TelemetryView | null
  smoke_view?: TelemetryView | null
  server_received_at?: string
  localization_status?: string
  supported_commands?: string[]
  sensors?: string[]
  media?: string[]
  control_enabled?: boolean
  monitor_ready?: boolean
  safety_command_ready?: Record<string, boolean>
  manual_control_ready?: boolean
  autonomous_task_ready?: Record<string, boolean>
  readiness_reasons?: string[]
  motion_profile?: MotionProfile | null
  control_disabled_reason?: string | null
  integration?: IntegrationProfile | null
  data_channels?: Record<string, DataChannel>
  sensor_profiles?: SensorProfile[]
  /** W3 §6.1: server-authoritative threshold hints (strict >; per-channel freshness) */
  preview_alarms?: {
    battery?: { code: string | null; basis: string; value?: number | null; unit?: string | null }
    smoke?: { code: string | null; basis: string; value?: number | null; unit?: string | null }
    temperature?: { code: string | null; basis: string; value?: number | null; unit?: string | null }
  }
}

export type DataSupportState = 'CONNECTED' | 'STALE' | 'NOT_CONNECTED' | 'ERROR' | 'UNSUPPORTED'

export interface DataChannel {
  channel: string
  support_state: DataSupportState
  quality: string
  source_kind: string
  last_received_at?: string | null
}

export interface IntegrationProfile {
  source_kind: 'CANONICAL_MQTT' | 'ROS_COMPAT' | 'MOCK' | 'VEHICLE_AGENT_V1'
  upstream_protocol?: string | null
  control_contract_verified: boolean
  ack_contract_verified: boolean
  map_contract_verified: boolean
  bidirectional_bridge_verified: boolean
  command_path_verified: boolean
  cmd_vel_arbitration_verified: boolean
  ros_control_mode?: number | null
  read_only_reason?: string | null
  forward_only: boolean
  reverse_precision_navigation: boolean
  stale_seconds?: number | null
  offline_seconds?: number | null
  reported_site_code?: string | null
  reported_map_code?: string | null
  reported_map_version?: string | null
  reported_map_checksum?: string | null
}

export interface MotionProfile {
  max_manual_forward_mps: number | null
  max_manual_reverse_mps: number | null
  max_manual_angular_radps: number | null
  manual_watchdog_verified: boolean
  reverse_allowed: boolean
  reverse_precision_verified: boolean
}

export interface SensorProfile {
  channel: string
  support_state: DataSupportState
  nominal_side: string
  sensor_mount_x_m: number
  sensor_mount_y_m: number
  sensor_mount_yaw_rad: number
  coverage_range_m: number
  coverage_fov_rad: number
}

export interface ParkingSlot {
  id: string
  code: string
  polygon_json: { points: Array<{ x: number; y: number }> } | Array<{ x: number; y: number }>
  center_pose_json: { x: number; y: number; theta: number }
  enabled: boolean
}

export interface MapPoint {
  id: string
  parking_slot_id?: string
  pose_json: { x: number; y: number; theta?: number }
}

export interface MapVersion {
  id: string
  version: string
  status: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED'
  semantic_revision: number
  width_m: number
  height_m: number
  origin_x: number
  origin_y: number
  rotation_rad: number
  resolution_m_per_pixel: number
  frame_id: string
}

export interface Alarm {
  id: string
  robot_id: string | null
  event_code: string
  parking_slot_id?: string | null
  state: string
  severity: string
  fire_type: string
  occurrence_count: number
  detection_method: string
  last_seen_at: string
  first_seen_at?: string
  confidence?: number | null
  ack_at?: string | null
  confirmed_at?: string | null
  assigned_task_id?: string | null
  resolved_at?: string | null
  closed_at?: string | null
  source_position_json?: Record<string, unknown>
  sensor_snapshot_json?: Record<string, unknown>
  media_snapshot_json?: Record<string, unknown>
  note?: string | null
  // WEB-R1-MIN：未匹配车位的火警同样保留（UNMATCHED，parking_slot_id 为空）
  location_state?: 'MATCHED' | 'UNMATCHED'
  reported_slot_code?: string | null
  location_label?: string
  parking_slot_code?: string | null
  robot_vehicle_id?: string | null
  ack_by_name?: string | null
}

export interface Task {
  id: string
  robot_id: string
  task_code: string
  type: string
  status: string
  phase: string
  progress: number
  target_parking_slot_id?: string
  created_at: string
  started_at?: string | null
  completed_at?: string | null
  failure_code?: string | null
  failure_message?: string | null
  parameters_json?: Record<string, any>
}

export interface StreamInfo {
  stream_id: string
  id: string
  robot_id: string
  camera_type: string
  state: 'DISABLED' | 'OFFLINE' | 'CONNECTING' | 'LIVE' | 'ERROR'
  playback_url?: string
  codec?: string
}

export interface DetectionCoverage {
  state: DataSupportState
  polygon: Array<{ x: number; y: number }>
  covered_parking_slot_ids: string[]
  sensor_origin?: { x: number; y: number; yaw: number }
  reason?: string
  configuration?: SensorProfile
}

export interface NavigationPreset {
  id: string
  code: string
  name: string
  category: 'INSPECTION' | 'EXTINGUISH' | 'WAITING_AREA' | 'DOCK'
  pose_json: { x: number; y: number; theta: number }
  requires_reverse: boolean
  enabled: boolean
  parking_slot_id?: string | null
}

export interface AlarmTimelineItem {
  occurred_at: string
  source_type: 'ALARM' | 'TASK' | 'COMMAND' | 'OPERATION'
  state: string
  label: string
  task_id?: string
  command_id?: string
  correlation_id?: string
}

export interface StopOperation {
  id: string
  state: string
  stationary_frames: number
  failure_reason?: string | null
  motion_stop_state: string
  mission_cancel_state: string
}

export interface OperationContext {
  state: 'IDLE' | 'RUNNING' | 'PAUSED' | 'ESTOPPED'
  kind: 'PATROL' | 'RETURN' | null
  task_id: string | null
  patrol_plan_id: string | null
  last_completed_waypoint_index: number | null
  target_waypoint_index: number | null
  waypoint_total: number | null
  checkpoint_index: number | null
  checkpoint_total: number | null
  current_slot_code: string | null
  next_slot_code: string | null
  interrupted_reason: string | null
  can_continue: boolean
  can_return: boolean
}

export interface CloudLinkState {
  enabled: boolean
  updated_at?: string | null
  updated_by?: string | null
  reason?: string
  downlink_frozen_env?: boolean
  mqtt_ingress_paused?: boolean
  dispatcher_ok?: boolean
  online_robots?: number
  total_robots?: number
}

export interface CommandReceipt {
  commandId: string
  action: string
  label: string
  status: 'PENDING' | 'ACCEPTED' | 'REJECTED' | 'TIMEOUT'
  message: string
  at: string
}

export interface MonitorSnapshot {
  commands?: AgentCommand[]
  snapshot_watermark: string
  site: Record<string, any> | null
  map: Record<string, any> | null
  map_version: MapVersion | null
  parking_slots: ParkingSlot[]
  inspection_points: MapPoint[]
  extinguish_points: MapPoint[]
  trajectories: Array<{ id: string; code: string; path_json: Array<{ x: number; y: number }> }>
  robots: RobotState[]
  alarms: Alarm[]
  tasks: Task[]
  streams: StreamInfo[]
  navigation_presets?: NavigationPreset[]
  operation_context?: OperationContext | null
  operation_contexts?: Record<string, OperationContext>
  cloud_link?: CloudLinkState
}

export interface AgentState {
  telemetry_online?: boolean
  availability?: 'online' | 'offline'
  status_received_at?: string | null
  telemetry_received_at?: string | null
  receive_latency_ms?: number | null
  status?: {
    online: boolean
    programs: Record<string, boolean | string | null>
    task: {
      state: 'idle' | 'patrol' | 'homing' | 'spot'
      patrol_paused: boolean
      patrol_next?: string | number | null
      patrol_count?: number | null
    }
    // G2：ROS 软件测试状态（SOFTWARE_TEST / NO_HARDWARE），与真实任务状态分离
    software?: { state?: string; patrol?: boolean; hardware?: string; mode?: string } | null
  }
  telemetry?: {
    battery?: { percentage?: number | null } | null
    thermal?: { max_temp?: number | null } | null
    smog?: { percentage?: number | null; alarm?: boolean | null } | null
  }
}

export interface VehicleAgentExecution {
  profile: string | null
  commands: Record<
    string,
    { mode: 'DIAGNOSTIC' | 'SOFTWARE_TEST' | 'REAL'; ready: boolean; reason?: string | null }
  >
  hardware: 'NO_HARDWARE' | 'HARDWARE' | null
}

export interface SoftwareFeedback {
  state: 'ACCEPTED' | 'EXECUTING' | 'COMPLETED' | 'REJECTED' | 'FAILED' | 'STOPPED' | string
  ros_status?: string | null
  stopped_cloud_command_id?: string | null
  reason_code?: string | null
  message?: string | null
  phase?: string | null
  duration_ms?: number | null
  received_at?: string
}

export interface AgentCommand {
  id: string
  command_id: string
  robot_id: string
  cmd: string
  lifecycle_status: string
  issued_at: string
  published_at?: string | null
  ack_at?: string | null
  terminal_at?: string | null
  ack_reason?: string | null
  payload_json?: { execution_mode?: 'DIAGNOSTIC' | 'SOFTWARE_TEST' | 'REAL'; message_id?: string }
  ack_payload_json?: {
    code: string
    message: string
    success: boolean
    duration_ms?: number
    ack_source?: 'vehicle' | 'transport_timeout'
    data?: Record<string, any>
    software_feedback?: SoftwareFeedback[]
  } | null
}

export interface RealtimeEvent {
  stream_id: string
  event_type: string
  data: Record<string, any>
}

/** Contract 2.1.0-draft.3 OperationReadiness — the console's single control authority. */
export interface OperationReadiness {
  vehicle_id: string
  environment: 'REAL' | 'SIM'
  evaluated_at: string
  valid_until: string
  boot_id: string | null
  source: 'SERVER_OPERATION_READINESS' | 'LEGACY_ROBOT_READINESS'
  control_frozen: boolean
  freeze_scope: 'ALL' | 'ALL_EXCEPT_STOP_MOTION' | null
  freeze_reasons: string[]
  actions: Record<
    string,
    { allowed: boolean; reasons: string[]; required_permission?: string; permitted_for_user?: boolean }
  >
}
