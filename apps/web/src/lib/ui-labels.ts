// Centralized Chinese labels for operator-facing raw enum values.
// API enums are NOT changed; only display text is localized here.

const map =
  <T extends string>(table: Record<string, string>, fallback: string) =>
  (v?: T | null): string =>
    table[String(v ?? '').toUpperCase()] || fallback

export const alarmTypeLabel = (v?: string): string =>
  ({
    smoke: '烟雾',
    flame: '明火',
    thermal: '热异常',
    unknown: '未知火情',
  })[String(v || '').toLowerCase()] || '其它类型'

export const severityLabel = map({ CRITICAL: '严重', HIGH: '高', MEDIUM: '中', LOW: '低' }, '未知')

export const alarmStateLabel = map(
  {
    NEW: '新告警',
    ACKNOWLEDGED: '已收到',
    CONFIRMED: '已确认',
    DISPATCHED: '已派发',
    IN_PROGRESS: '处置中',
    RESOLVED: '已解决',
    DISMISSED: '已关闭',
    CLOSED: '已关闭',
  },
  '未知状态',
)

export const supportStateLabel = map(
  {
    CONNECTED: '正常',
    STALE: '数据陈旧',
    NOT_CONNECTED: '未接入',
    ERROR: '异常',
    UNSUPPORTED: '当前车型不支持',
  },
  '未知',
)

export const streamStateLabel = map(
  {
    LIVE: '实时',
    CONNECTING: '连接中',
    OFFLINE: '离线',
    ERROR: '异常',
    DISABLED: '已停用',
  },
  '未知',
)

export const detectionMethodLabel = map({ AUTO: '自动检测', MANUAL: '人工上报' }, '未知方式')

export const taskStateLabel = map(
  {
    CREATED: '已创建',
    QUEUED: '等待执行',
    ACCEPTED: '已接受',
    EXECUTING: '执行中',
    SUCCEEDED: '已完成',
    FAILED: '失败',
    CANCELLED: '已取消',
  },
  '未知',
)

export const localizationLabel = map(
  { OK: '正常', GOOD: '良好', VALID: '有效', VALID_SOURCE: '有效', DEGRADED: '降级' },
  '未知',
)

export const taskTypeLabel = map(
  {
    PATROL: '巡检任务',
    V1_PATROL: '巡逻任务',
    V1_HOMING: '返航',
    V1_NAVIGATE: '前往目标',
    EXTINGUISH: '灭火任务',
    NAVIGATE: '导航任务',
    NAVIGATE_TO_PRESET: '前往预设点',
    RETURN_DOCK: '返回待命区',
    SIM_V21_MISSION: '场景任务（V2.1）',
  },
  '其它任务',
)

export const sourceTypeLabel = map(
  { ALARM: '告警', TASK: '任务', COMMAND: '命令', OPERATION: '操作' },
  '其它',
)

export const robotModeLabel = map(
  {
    IDLE: '待命',
    STANDBY: '待命',
    PATROLLING: '巡检中',
    EXTINGUISHING: '灭火中',
    RETURNING: '返航中',
    ESTOP: '急停',
  },
  '未知',
)

export const sourceKindLabel = map(
  {
    MOCK: '模拟车辆',
    CANONICAL_MQTT: '真实 MQTT',
    ROS_COMPAT: 'ROS 兼容',
  },
  '未配置',
)

export const situationLabel = map(
  {
    FIRE_CRITICAL: '严重火情',
    ESTOP_ACTIVE: '软件急停已生效',
    DEGRADED: '系统降级',
    // 只表示车辆链路 / 定位 / 急停数据有效，不代表火情监测正常。
    NORMAL: '车辆状态有效',
    OFFLINE_UNKNOWN: '现场态势未知',
  },
  '系统异常',
)

export const reasonCodeLabel = (v?: string): string =>
  ({
    ROBOT_ESTOP_ACTIVE: '机器人处于急停状态',
    ROBOT_OFFLINE: '机器人离线',
    CONTROL_NOT_READY: '控制链路尚未就绪',
    ACTIVE_TASK_EXISTS: '当前已有执行中任务',
    ACTIVE_TASK_CONFLICT: '当前已有执行中任务',
    READ_ONLY_INTEGRATION: '当前为只读接入，控制未开放',
    INTEGRATION_PROFILE_MISSING: '缺少控制集成配置',
    CAPABILITY_DECLARATION_MISSING: '车辆能力声明缺失',
    EXTINGUISH_MODE_REQUIRED: '灭火任务必须明确选择处理方式',
    REAL_CONTROL_NOT_AUTHORIZED: '真实车辆控制未获授权',
    DOWNLINK_FROZEN: '下行全局冻结',
    NOT_ALLOWLISTED: '车辆不在下行白名单',
    DEPLOYMENT_ENV_MISMATCH: '部署环境与车辆来源不符',
    V1_DOWNLINK_DISABLED: 'V1 下行未开启',
    CONTROL_FROZEN: '控制已冻结',
    PROTECTIVE_STOP_NOT_IMPLEMENTED: '保护停车尚未实现',
    PERMISSION_DENIED: '当前账号无此权限',
    READINESS_STALE: '控制资格未及时更新',
    ROBOT_BOOT_SESSION_UNKNOWN: '车辆启动会话未知',
    ROBOT_STALE: '机器人数据陈旧',
    ROBOT_UNKNOWN: '机器人状态未知',
    NOT_READY: '控制链路尚未就绪',
    ACTION_NOT_PROVIDED: '服务端未提供该动作资格',
    ACTION_NOT_SUPPORTED_BY_PROTOCOL: '当前接入协议不支持该动作',
    DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED: '防火罩驱动与限位反馈合同未验证',
    READINESS_UNKNOWN: '控制资格未知（尚未取得服务端答复）',
    READINESS_EXPIRED: '控制资格已过期',
    READINESS_UNAVAILABLE: '控制资格查询失败',
    READINESS_VEHICLE_MISMATCH: '控制资格不属于当前车辆',
    READINESS_BOOT_MISMATCH: '车辆已重启，控制资格作废',
    READINESS_NOT_AUTHORITATIVE: '控制资格来源不是服务端权威',
    READINESS_CLOCK_INVALID: '控制资格时间异常（来自未来），不可用',
    SCENE_DRAFT: '场景为草稿，不能创建任务',
    SCENE_ARCHIVED: '场景已归档',
    SCENE_ASSET_MISSING: '场景资产缺失',
    SCENE_DIGEST_V1_REPUBLISH_REQUIRED: '历史场景摘要未绑定停靠属性，需发布新版本',
    SCENE_NOT_LOADED_ON_VEHICLE: '场景未被车端加载确认',
    NAV_MAP_MISMATCH: '导航地图错配',
    NAV_MAP_UNVERIFIED: '导航地图身份未核实',
    NAV_MAP_UNKNOWN: '车辆导航地图未知',
    POSE_STALE: '位姿陈旧',
    POSE_UNVERIFIED: '位姿地图未核实',
    POSE_OFFLINE: '车辆离线',
    POSE_UNKNOWN: '位姿未知',
    POSE_HIDDEN: '位姿不在本地图',
    TASK_CONFLICT: '车辆已有执行中任务',
    SIM_ONLY: '场景任务仅在隔离 SIM 环境演练',
    ROUTE_MISSING: '场景没有巡检路线',
    HOME_NOT_CONFIGURED: '场景未配置 HOME',
    HOME_AMBIGUOUS: '场景存在多个 HOME',
    POINT_MISSING: '场景没有点位',
    READINESS_NOT_EVALUATED: '控制资格未评估',
    PATROL_NOT_PAUSED: '巡检未处于暂停状态',
    NO_RESUMABLE_PATROL: '没有可继续的巡检',
    NO_TARGET_SELECTED: '请先在地图或下拉框选择目标车位',
    EXTINGUISH_DEFERRED: '灭火任务本期暂缓（无服务端资格）',
    GATE_REJECTED: '已被最终发布门禁拒绝，未下发车辆',
    FG_NOT_ALLOWLISTED: '车辆不在下行白名单，未下发',
    FG_DOWNLINK_FROZEN: '下行已冻结，未下发',
    FG_ENV_MISMATCH: '环境与车辆身份不符，未下发',
    FG_BOOT_MISMATCH: '车辆已重启，命令作废',
    FG_UNAUTHORIZED: '命令未经授权，未下发',
    FG_REPLAY: '重复命令，未下发',
    FG_CLOUD_LINK_DISABLED: '云端总开关已关闭，未下发',
    CLOUD_LINK_DISABLED: '云端接收与控制总开关已关闭',
    BRIDGE_ADAPTER_NOT_CONNECTED: '车端 ROS 网关未连接 (rosbridge:9090)',
    START_BRINGUP_FAILED: '车端底盘启动失败',
    START_TEB_FAILED: '车端导航算法启动失败',
    VOICE_SPEAK_FAILED: '车载语音播报失败',
    VOICE_STOP_FAILED: '停止车载语音失败',
    COMMAND_EXPIRED: '指令已超时作废',
    ROS_TASK_FAILED: '车端 ROS 任务执行失败',
    SLOT_NOT_FOUND: '目标车位未在车端配置中登记',
    EXECUTION_ERROR: '车端执行发生异常',
    // WEB-R4
    SCENE_ADMISSION_UNKNOWN: '场景任务资格未知（尚未取得服务端答复）',
    SCENE_ADMISSION_UNAVAILABLE: '场景任务资格查询失败',
    SCENE_ADMISSION_EXPIRED: '场景任务资格已过期',
    SCENE_ADMISSION_CLOCK_INVALID: '场景任务资格时间异常，不可用',
    SCENE_ADMISSION_VEHICLE_MISMATCH: '场景任务资格不属于当前车辆',
    SCENE_ADMISSION_BOOT_MISMATCH: '车辆已重启，场景任务资格作废',
    SCENE_SITE_MISMATCH: '场景与车辆不属于同一站点',
    NO_EXECUTABLE_ROUTE: '没有当前执行器可执行的路线',
    EXECUTOR_CORRIDOR_UNSUPPORTED: '执行器不支持右车道走廊约束',
    EXECUTOR_CLOSED_ROUTE_UNSUPPORTED: '执行器不支持闭合路线',
    TARGET_NOT_ON_FREE_GRID: '目标或航点不在已知空闲栅格',
    VEHICLE_REQUIRES_SCENE_V2: '该车只能使用 V2.1 场景任务',
    NAV_MAP_IDENTITY_INCOMPLETE: '任务未冻结导航地图编码，无法确认终态',
    STATIONARY_EVIDENCE_INSUFFICIENT: '连续静止证据不足（需 3 帧）',
    STATIONARY_EVIDENCE_NOT_INDEPENDENT: '静止证据不是独立新帧',
    STATIONARY_EVIDENCE_INVALID: '静止证据缺少有效速度',
    STATIONARY_EVIDENCE_BOOT_MISMATCH: '静止证据不属于当前启动会话',
    STATIONARY_EVIDENCE_MAP_MISMATCH: '静止证据不在任务导航地图',
    STATIONARY_EVIDENCE_REQUIRED: '缺少平台侧连续静止证据',
    NOT_STATIONARY: '车辆未静止',
    MOTION_STALE: '运动观测陈旧',
    MOTION_PREDATES_CLAIM: '运动观测早于车端完成报告',
    POSITION_OUT_OF_TOLERANCE: '位置超出到达容差',
    YAW_OUT_OF_TOLERANCE: '朝向超出到达容差',
    POSE_NOT_LIVE: '位姿不是实时有效',
    LINK_NOT_ONLINE: '车辆链路不在线',
    BOOT_NOT_CURRENT: '反馈来自车辆旧启动会话',
    MISSION_EXPIRED: '任务已过有效期',
    MISSION_NOT_IN_REVIEW: '任务不处于待核实状态',
  })[String(v || '').toUpperCase()] || ''

export const auditActionLabel = (v?: string): string =>
  ({
    AUTH_LOGIN: '用户登录',
    AUTH_LOGOUT: '用户退出',
    EMERGENCY_STOP: '触发急停',
    RESET_ESTOP: '急停复位',
    PATROL_STOP_REQUEST: '请求停止巡检',
    TASK_PATROL_CREATE: '创建巡检任务',
    SIM_MISSION_ADMIT: '创建场景任务',
    SIM_MISSION_CANCEL_REQUEST: '请求取消场景任务',
    SIM_MISSION_DISPOSITION: '人工核实关闭场景任务',
    SCENE_LOAD_REQUEST: '请求加载场景',
    SCENE_ARCHIVE: '归档场景',
    TASK_EXTINGUISH_CREATE: '创建灭火任务',
    NAVIGATE_PRESET_CREATE: '创建导航任务',
    ALARM_MANUAL_CREATE: '人工创建火情',
    ALARM_ACKNOWLEDGE: '确认收到火情',
    ALARM_ACKNOWLEDGED: '已确认收到',
    ALARM_CONFIRM: '确认火情',
    ALARM_CONFIRMED: '已确认火情',
    ALARM_RESOLVE: '解除火情',
    ALARM_RESOLVED: '火情已解除',
    RETURN_DOCK: '返回待命区',
    MANUAL_LEASE_ACQUIRE: '获取手动控制租约',
    MANUAL_LEASE_RELEASE: '释放手动控制租约',
    MAP_PUBLISH: '发布地图版本',
    MAP_ARCHIVE: '归档地图版本',
    USER_CREATE: '创建用户',
    USER_PROFILE_UPDATE: '修改用户资料',
    USER_ROLES_UPDATE: '分配角色',
    USER_DISABLE: '停用账号',
    USER_ENABLE: '启用账号',
    USER_PASSWORD_RESET: '管理员重置密码',
    AUTH_CHANGE_PASSWORD: '修改密码',
    PATROL_PLAN_DRAFT_CREATE: '新建巡检计划草稿',
    PATROL_PLAN_UPDATE: '编辑巡检计划',
    PATROL_PLAN_PAUSE: '暂停巡检计划',
    PATROL_PLAN_RESUME_DRAFT: '恢复巡检计划草稿',
    PATROL_PLAN_PREVIEW: '巡检计划时间预演',
    PATROL_PLAN_ENABLE_REJECTED: '拒绝启用预演计划',
    SCENE_PATROL_PLAN_CREATE: '新建 V2 场景巡检计划',
    SCENE_PATROL_PLAN_UPDATE: '编辑 V2 场景巡检计划',
    SCENE_PATROL_PLAN_COPY: '复制 V2 场景巡检计划',
    SCENE_PATROL_PLAN_PAUSE: '暂停 V2 场景巡检计划',
    SCENE_PATROL_PLAN_RESUME_DRAFT: '恢复 V2 场景巡检计划草稿',
    SCENE_PATROL_PLAN_ARCHIVE: '归档 V2 场景巡检计划',
    SCENE_PATROL_PLAN_ENABLE_REJECTED: '拒绝启用 V2 场景巡检计划',
    ALARM_DISMISSED: '排除报警',
    ALARM_CLOSED: '关闭火情',
    EXPORT_RECORDS: '导出记录',
    EXPORT_DENIED: '导出被拒绝',
  })[String(v || '').toUpperCase()] || String(v || '')

export const resourceTypeLabel = (v?: string): string =>
  ({
    TASK: '任务',
    COMMAND: '命令',
    FIRE_EVENT: '火情事件',
    NAVIGATION_PRESET: '导航预设点',
    PATROL_PLAN: '巡检计划',
    ROBOT: '机器人',
    USER: '用户',
    MAP: '地图',
    MAP_VERSION: '地图版本',
    MEDIA: '媒体',
    EXPORT: '导出',
  })[String(v || '').toUpperCase()] || String(v || '')

// Generic chip label covering the common fleet/alarm/map/user/audit states.
const CHIP_LABELS: Record<string, string> = {
  ONLINE: '在线',
  STALE: '数据陈旧',
  OFFLINE: '离线',
  READY: '就绪',
  LIVE: '实时',
  SUCCEEDED: '已完成',
  ACCEPTED: '已接受',
  PUBLISHED: '已发布',
  RESOLVED: '已解决',
  CLOSED: '已关闭',
  DISMISSED: '已关闭',
  ACTIVE: '启用',
  ENABLED: '启用',
  DISABLED: '已停用',
  CONNECTED: '正常',
  NOT_CONNECTED: '未接入',
  UNSUPPORTED: '不支持',
  QUEUED: '等待执行',
  EXECUTING: '执行中',
  ACKNOWLEDGED: '已收到',
  CONNECTING: '连接中',
  CREATED: '已创建',
  DEGRADED: '降级',
  PARTIAL: '部分',
  IN_PROGRESS: '处置中',
  DISPATCHED: '已派发',
  PENDING: '待处理',
  DRAFT: '草稿',
  ARCHIVED: '已归档',
  MEDIUM: '中',
  FAILED: '失败',
  ERROR: '异常',
  UNCONFIRMED: '未确认',
  PUBLISHED_UNCONFIRMED: '未确认',
  NEW: '新告警',
  CONFIRMED: '已确认',
  CRITICAL: '严重',
  HIGH: '高',
  LOW: '低',
  CANCELLED: '已取消',
  OK: '正常',
  GOOD: '良好',
  VALID: '有效',
  VALID_SOURCE: '有效',
  PAUSED: '已暂停',
  PREVIEW: '预演',
  REJECTED: '已拒绝',
  SKIPPED: '已跳过',
  SUCCESS: '成功',
  DENIED: '已拒绝',
  DENIED_DISABLED: '停用拒绝',
  MATCHED: '已匹配',
  UNMATCHED: '位置未匹配',
  NEEDS_REVIEW: '待人工核实',
}

export function stateChipLabel(value: string): string {
  return CHIP_LABELS[String(value || '').toUpperCase()] || value
}
