/**
 * W4 §7.2 消防机械设备的展示投影（不是命令 payload，不是可下发接口）。
 *
 * 所有动作名是 UI 产品文案与合同候选，不是现有 ROS topic / 寄存器 / 设备指令或已批准接口。
 * 当前没有任何车端真实反馈合同：
 *  - 每个动作 allowed=false，原因恒为「未接入真实设备合同」；
 *  - 反馈状态恒 UNKNOWN，绝不通过点击后直接更新目标状态、绝不用 CSS 动画表示物理移动；
 *  - 水阀开闭/升降状态不依赖 Web 保持连接作为唯一控制保障（该保障属于车端合同）。
 * SIM 反馈 fixture（测试专用，明确「模拟设备反馈」）可注入本投影验证状态机渲染，不代表实体动作通过。
 */

export type DeviceQuality = 'LIVE' | 'STALE' | 'UNKNOWN' | 'UNSUPPORTED'
export interface DeviceActionPresentation {
  key: string
  label: string
  allowed: boolean
  reasons: string[]
}
export interface DevicePresentation {
  deviceId: string
  label: string
  quality: DeviceQuality
  feedbackState: string | null
  observedAt: string | null
  pendingOperationId: string | null
  availableActions: DeviceActionPresentation[]
  /** SIM 反馈明确标记；真实来源缺失时恒 UNKNOWN */
  simulated: boolean
  /** 设备说明（限位/互锁/拓扑等合同备注），仅在详情区展示，不进标题 */
  note?: string
}

const NO_CONTRACT = '未接入真实设备合同（接口/限位/互锁/反馈待车端交付）'

export function deviceActions(keys: string[], labels: string[]): DeviceActionPresentation[] {
  return keys.map((key, i) => ({ key, label: labels[i] ?? key, allowed: false, reasons: [NO_CONTRACT] }))
}

/**
 * 默认冻结投影：五个待合同设备（伸缩杆/水阀/前升降/后升降/门帘）。
 *
 * WEB-HMI-UI-01：防火罩不再出现在本投影中。追踪结论——R002_OPERATION_CONTRACT §4
 * DeviceOperation 把 `fire_shield_*`（开/关/停）定义为合同动作，由 DeviceControlPanel 的
 * 专用防火罩段（OperationReadiness 驱动）承担唯一展示；本投影曾以 `fire_shield_mech`
 * 重复同一设备身份与 `fire_shield_open/close` 动作标识，造成页面上两个防火罩展示组、
 * 动作标识重复。移除的是重复的投影条目：展开/回收动作仍存在于合同防火罩段，
 * 设备身份（防火罩）不变、不丢失任何动作。
 */
export function defaultFirebotDevices(): DevicePresentation[] {
  const mk = (
    deviceId: string,
    label: string,
    actions: DeviceActionPresentation[],
    note = '',
  ): DevicePresentation => ({
    deviceId,
    label,
    quality: 'UNKNOWN',
    feedbackState: null,
    observedAt: null,
    pendingOperationId: null,
    availableActions: actions,
    simulated: false,
    // WEB-HMI-UI-01：说明进详情区，不进标题——标题与「详情」恒同一行，首屏只留按钮与简短状态
    note: note || undefined,
  })
  return [
    mk(
      'mast',
      '伸缩杆',
      deviceActions(['mast_extend', 'mast_retract', 'mast_stop'], ['伸出', '缩回', '停止']),
      '限位/位置/互锁未确认',
    ),
    mk(
      'water_valve',
      '水阀',
      deviceActions(['water_valve_open', 'water_valve_close'], ['打开', '关闭']),
      '不提供自动喷淋/流量压力调节',
    ),
    mk(
      'front_lift',
      '前升降',
      deviceActions(['front_lift_up', 'front_lift_down', 'front_lift_stop'], ['上升', '下降', '停止']),
      '前后独立身份',
    ),
    mk(
      'rear_lift',
      '后升降',
      deviceActions(['rear_lift_up', 'rear_lift_down', 'rear_lift_stop'], ['上升', '下降', '停止']),
      '不添加未确认的一键同步',
    ),
    mk(
      'curtain',
      '门帘',
      deviceActions(['curtain_expand', 'curtain_retract', 'curtain_stop'], ['展开', '收回', '停止']),
      '左右/整体拓扑待确认',
    ),
  ]
}

export const DEVICE_QUALITY_LABEL: Record<DeviceQuality, string> = {
  LIVE: '实时',
  STALE: '陈旧',
  UNKNOWN: '未知',
  UNSUPPORTED: '不支持',
}
