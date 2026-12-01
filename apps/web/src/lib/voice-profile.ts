/**
 * W2-V 语音播报投影（纯函数，无副作用）。
 *
 * 播报最终由车端本地状态驱动，不依赖 Web 在线、浏览器 TTS 或网络 RTT。本模块只做
 * 事件投影与去重：真正车载播报的验证属于车端合同；浏览器“试听”必须带明确非执行标记。
 *
 * 文案（OWNER 原文）：
 *   V1 「车辆巡检中，请注意避让」（PATROL / RETURN_HOME 运行）
 *   V2 「前方检测到障碍物，已停止巡检」（PATROL / RETURN_HOME 遇障停）
 *   V3 「正在执行灭火任务，请注意避让」（NAVIGATE_TO_POINT 运行）
 *   导航遇障后的专用语音未定义：不误播“停止巡检”，先显示等待/重规划状态。
 *
 * 规则（计划 §4.4）：
 *  - 进入有效 RUNNING 播一次对应提示；同次障碍 WAITING 确认停车后切 V2；
 *    障碍解除且车端实际恢复 RUNNING 后再切 V1（Web 只消费反馈，不自行触发）。
 *  - 稳态可按配置策略间隔重复（默认 10 s，纯模拟参数；现场音量/间隔待确认）。
 *  - 优先级：现场安全/急停（有真实合同才播）> 障碍提示 > 运行提示。
 *  - 事件键 (vehicle,boot,mission,goal,phase_epoch,prompt_code) 去重；重连仅用当前有效状态，不回放。
 *  - 完成/取消/暂停/boot 更新/状态失效停止上一循环。
 */

export type VoiceCode = 'V1' | 'V2' | 'V3'
export type MissionKind = 'PATROL' | 'NAVIGATE_TO_POINT' | 'RETURN_HOME'

export interface VoiceInput {
  vehicleId: string
  bootId: string | null
  missionId: string | null
  missionKind: MissionKind | null
  /** EXECUTING / WAITING_OBSTACLE / PAUSED / SUCCEEDED / …（来自任务反馈，非 UI 猜测） */
  phase: string | null
  /** 阶段纪元：航点索引或目标 ID；变化意味着新播报事件（同状态不重播） */
  goalEpoch: string | null
  /** 安全事件（急停/保护停车）仅在存在真实车载合同后才可播报；当前恒为 null */
  safetyEvent: string | null
  now: number
  lastAnnounce: {
    key: string
    at: number
    code: VoiceCode
  } | null
}

export interface VoiceDecision {
  code: VoiceCode | null
  key: string | null
  repeat: boolean
  announce: boolean
  /** 预览文案（试听用；不等于车载扬声器已验证） */
  text: string | null
}

export const VOICE_TEXT: Record<VoiceCode, string> = {
  V1: '车辆巡检中，请注意避让',
  V2: '前方检测到障碍物，已停止巡检',
  V3: '正在执行灭火任务，请注意避让',
}

/** 稳态重复间隔（秒）。纯模拟参数：现场音量/间隔待确认，不视为实车配置。 */
export const VOICE_REPEAT_INTERVAL_S = 10

export const RUNNING_PHASES = new Set(['EXECUTING', 'REPLANNING'])
export const OBSTACLE_PHASES = new Set(['WAITING_OBSTACLE'])
/** 停止上一循环并不得恢复播报的状态 */
export const VOICE_STOP_PHASES = new Set([
  'SUCCEEDED',
  'FAILED',
  'CANCELLED',
  'PAUSED',
  'NEEDS_REVIEW',
  'DISPATCHED',
  'ACCEPTED',
])

/** 任务类型 -> 运行提示；巡检与返航共用 V1，目标导航用 V3。 */
export function runningVoice(kind: MissionKind | null): VoiceCode | null {
  if (kind === 'PATROL' || kind === 'RETURN_HOME') return 'V1'
  if (kind === 'NAVIGATE_TO_POINT') return 'V3'
  return null
}

/** 障碍提示：仅巡检/返航定义（V2）。导航遇障专用语音未定义 -> null（不得误播“停止巡检”）。 */
export function obstacleVoice(kind: MissionKind | null): VoiceCode | null {
  if (kind === 'PATROL' || kind === 'RETURN_HOME') return 'V2'
  return null
}

export function voiceKey(
  vehicleId: string,
  bootId: string | null,
  missionId: string | null,
  goalEpoch: string | null,
  code: VoiceCode,
): string {
  return [vehicleId, bootId ?? '-', missionId ?? '-', goalEpoch ?? '-', code].join('|')
}

export function decideVoice(input: VoiceInput, repeatIntervalS = VOICE_REPEAT_INTERVAL_S): VoiceDecision {
  const { vehicleId, bootId, missionId, missionKind, phase, goalEpoch, safetyEvent, now, lastAnnounce } =
    input
  // 1) 现场安全/急停提示优先 —— 只在存在真实车载合同后才有文案；当前合同缺失 -> 无。
  if (safetyEvent) return { code: null, key: null, repeat: false, announce: false, text: null }
  // 2) 没有有效任务/阶段：停止循环，不播。
  if (!missionId || !phase || VOICE_STOP_PHASES.has(phase)) {
    return { code: null, key: null, repeat: false, announce: false, text: null }
  }
  let code: VoiceCode | null = null
  if (OBSTACLE_PHASES.has(phase)) code = obstacleVoice(missionKind)
  else if (RUNNING_PHASES.has(phase)) code = runningVoice(missionKind)
  if (!code) return { code: null, key: null, repeat: false, announce: false, text: null }
  const key = voiceKey(vehicleId, bootId, missionId, goalEpoch, code)
  // 3) 同事件键去重：同 (车,boot,任务,目标,阶段纪元,文案) 只播一次，稳态按间隔重复。
  const fresh = lastAnnounce && lastAnnounce.key === key && now - lastAnnounce.at < repeatIntervalS * 1000
  return {
    code,
    key,
    repeat: true,
    announce: !fresh,
    text: VOICE_TEXT[code],
  }
}
