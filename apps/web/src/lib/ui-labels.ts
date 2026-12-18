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
    AUTH_LOGIN_FAILED: '登录失败',
    CLOUD_LINK_ENABLED: '开启云端总开关',
    CLOUD_LINK_DISABLED: '关闭云端总开关',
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
    MANUAL_LEASE_ACQUIRE: '获取手动控制权',
    MANUAL_LEASE_RELEASE: '释放手动控制权',
    MAP_PUBLISH: '发布地图版本',
    MAP_ARCHIVE: '归档地图版本',
    USER_CREATE: '创建用户',
    USER_PROFILE_UPDATE: '修改用户资料',
    USER_ROLES_UPDATE: '分配角色',
    USER_AUTHORIZATION_UPDATE: '更新人员权限配置',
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
    AUDIT_ARCHIVE_COMPRESS: '压缩归档审计日志',
    AUDIT_ARCHIVE_COMPRESS_PURGE: '压缩归档并释放热库',
    AUDIT_RETENTION_POLICY_UPDATE: '更新日志留存策略',
    AUDIT_ARCHIVE_DOWNLOAD: '下载取证归档包',
    AUDIT_ARCHIVE_PURGE_EXPIRED: '清理过期审计归档',
    // 前端按钮操作语义映射
    UI_CLICK_BTN_GENERIC: '界面按钮操作',
    UI_CLICK_ENABLE_VIDEO_STREAM: '按需开启视频流',
    UI_CLICK_DISABLE_VIDEO_STREAM: '手动关闭视频流',
    UI_CLICK_SWITCH_WORKSPACE_VIEW: '切换工作台视图',
    UI_CLICK_CLOUD_LINK_ENABLE: '打开云端全部连接',
    UI_CLICK_CLOUD_LINK_DISABLE: '关闭云端全部连接',
    UI_CLICK_SELECT_PARKING_SLOT: '选定目标车位',
    UI_CLICK_SELECT_POINT: '选定地图航点',
    UI_CLICK_STOP_MOTION: '停止车辆运动',
    UI_CLICK_RETURN_HOME: '一键返航',
    UI_CLICK_SPOT_RETURN: '原地返回（左移回位）',
    UI_CLICK_EMERGENCY_STOP: '紧急停止 (急停)',
    UI_CLICK_RESET_ESTOP: '解除急停',
    UI_CLICK_SHUTDOWN_VEHICLE: '关闭智能车',
    UI_CLICK_START_VEHICLE: '启动智能车',
    UI_CLICK_FIRE_BLANKET_DEPLOY: '展开防火布',
    UI_CLICK_FIRE_BLANKET_RETRACT: '收起防火布',
    UI_CLICK_START_PATROL: '开始巡逻',
    UI_CLICK_STOP_PATROL: '停止巡逻',
    UI_CLICK_RESUME_PATROL: '恢复巡逻',
    UI_CLICK_NAVIGATE_SLOT: '前往目标车位',
    UI_CLICK_VOICE_PTT: '按住语音对讲',
    UI_CLICK_VOICE_BROADCAST: '固定语音广播',
    UI_CLICK_OBSTACLE_MODE: '切换避障模式',
    UI_CLICK_MAP_UNLOCK: '解锁地图拖动',
    UI_CLICK_MAP_LOCK: '锁定地图视图',
    UI_CLICK_MANUAL_TOGGLE: '打开/关闭手动遥控',
  })[String(v || '').toUpperCase()] || String(v || '')

export const commandNameLabel = (v?: string): string =>
  ({
    START_VEHICLE: '启动车辆',
    V1_START_VEHICLE: '启动车辆',
    SHUTDOWN_VEHICLE: '关闭车辆',
    V1_SHUTDOWN_VEHICLE: '关闭车辆',
    START_PATROL: '开始巡逻',
    PATROL_START: '开始巡逻',
    V1_PATROL: '开始巡逻',
    PATROL: '巡检任务',
    STOP_PATROL: '停止巡逻',
    V1_STOP_PATROL: '停止巡逻',
    RESUME_PATROL: '恢复巡逻',
    V1_RESUME_PATROL: '恢复巡逻',
    RETURN_HOME: '一键返航',
    V1_HOMING: '一键返航',
    RETURN_DOCK: '返回待命区',
    SPOT_RETURN: '车位返回（左移退位）',
    V1_SPOT_RETURN: '车位返回（左移退位）',
    NAVIGATE: '前往目标点',
    NAVIGATE_SLOT: '前往目标车位',
    V1_NAVIGATE: '前往目标车位',
    NAVIGATE_TO_PRESET: '前往预设点',
    STOP: '停止运动',
    STOP_MOTION: '停止运动',
    EMERGENCY_STOP: '紧急停止',
    ESTOP: '紧急停止',
    RESET_ESTOP: '解除急停',
    CHASSIS_MODE: '切换底盘模式',
    MANUAL_DRIVE: '手动遥控',
    V1_MANUAL_DRIVE: '手动遥控',
    VOICE_SPEAK: '语音播报',
    V1_VOICE_SPEAK: '语音播报',
    VOICE_STOP: '停止语音',
    V1_VOICE_STOP: '停止语音',
    PING: '链路心跳检测',
    START: '启动服务',
    CLOSE: '关闭连接',
    GET_STATUS: '查询车辆状态',
    GET_TELEMETRY: '查询遥测数据',
    FIRE_BLANKET_DEPLOY: '展开防火布',
    FIRE_BLANKET_RETRACT: '收起防火布',
    FIRE_SHIELD_OPEN: '展开防火罩',
    FIRE_SHIELD_CLOSE: '收起防火罩',
    EXTINGUISH: '执行灭火任务',
    SCENE_LOAD: '加载场景地图',
    CANCEL_TASK: '取消当前任务',
  })[String(v || '').toUpperCase()] || String(v || '未知指令')

/**
 * 统一解析操作日志的主显示标题（中文优先）与弱化编码（缩小放旁边）。
 * 优先展示操作员真实点击的中文按钮文案，避免出现“UI_CLICK_BTN_GENERIC（连接视频）”这类英文喧宾夺主的问题。
 */
export function formatAuditActionParts(
  rawAction?: string | null,
  buttonLabel?: string | null,
): { title: string; code: string } {
  const code = String(rawAction || '').trim()
  const btn = String(buttonLabel || '').trim()
  const translated = auditActionLabel(code)
  const isGenericOrRaw =
    !translated ||
    translated === code ||
    code.toUpperCase() === 'UI_CLICK_BTN_GENERIC' ||
    code.toUpperCase().startsWith('UI_CLICK_BTN_')

  if (btn) {
    // 按钮文案本身已是明确中文（如“连接视频”、“按需开启 监控相机 (RGB)”）时直接作为主标题
    if (isGenericOrRaw || btn.includes(translated) || btn.length >= translated.length) {
      return { title: btn, code }
    }
    return { title: `${translated} · ${btn}`, code }
  }
  return { title: translated || code || '未知操作', code }
}

export const detailFieldLabel = (key: string): string =>
  ({
    id: '记录编号',
    created_at: '发生时间',
    occurred_at: '发生时间',
    server_received_at: '服务端接收时间',
    source_timestamp: '车端采集时间',
    actor_type: '触发来源',
    user_id: '操作人 ID',
    user_name: '操作人员',
    robot_id: '车辆内部 ID',
    robot_vehicle_id: '目标车辆',
    action: '动作编码',
    button_label: '点击按钮名称',
    risk_level: '风险等级',
    is_dangerous: '是否危险操作',
    confirmation_state: '二次确认状态',
    category: '业务分类',
    resource_type: '资源类型',
    resource_id: '资源标识',
    request_id: '请求追踪号',
    ip: '来源 IP',
    user_agent: '客户端信息',
    result: '执行结果',
    before_json: '变更前快照',
    after_json: '详细上下文数据',
    command_id: '指令编号',
    cmd: '控制指令',
    lifecycle_status: '指令状态',
    ack_status: '车端回执',
    ack_reason: '回执说明',
    issued_at: '下发时间',
    ack_at: '回执时间',
    issued_by_name: '下发人',
    task_code: '任务编号',
    type: '任务类型',
    status: '状态',
    phase: '当前阶段',
    progress: '执行进度',
    created_by_name: '创建人',
    started_at: '开始时间',
    completed_at: '结束时间',
    failure_code: '失败代码',
    failure_message: '失败说明',
    event_code: '告警编号',
    fire_type: '火情类型',
    severity: '严重等级',
    state: '处置状态',
    location_state: '车位匹配状态',
    reported_slot_code: '上报车位号',
    first_seen_at: '首次出现',
    last_seen_at: '最后出现',
    ack_by_name: '确认人员',
    note: '备注',
    source: '数据来源',
    payload: '指令参数',
    after: '上下文详情',
    correlation_id: '关联追踪号',
    session_id: '运行段编号',
    boot_id: '开机批次',
  })[key] || key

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
  EXPIRED: '已超时',
  TIMED_OUT: '已超时',
  COMPLETED: '已完成',
  BLOCKED: '已拦截',
  ACK_ACCEPTED: '已接收',
  ACK_REJECTED: '已拒绝',
  HEALTHY: '正常',
  EMPTY: '暂无记录',
}

export function stateChipLabel(value: string): string {
  return CHIP_LABELS[String(value || '').toUpperCase()] || value
}
