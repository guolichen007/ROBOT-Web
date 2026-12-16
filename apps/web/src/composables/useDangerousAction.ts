import { ref } from 'vue'
import { trackUiClick, type AuditRiskLevel } from '@/lib/ui-audit'

export interface DangerousActionRequest {
  /** 审计动作代码（如 EMERGENCY_STOP / FIRE_BLANKET_DEPLOY / SHUTDOWN_VEHICLE） */
  action: string
  /** 弹窗标题 */
  title: string
  /** 风险等级：CRITICAL（高危红）或 DANGEROUS（警示橙） */
  riskLevel: Extract<AuditRiskLevel, 'CRITICAL' | 'DANGEROUS'>
  /** 按钮或操作中文名 */
  label: string
  /** 目标车辆或资源说明 */
  targetName?: string
  robotId?: string | null
  category?: string
  /** 操作后果与安全提示清单 */
  consequences: string[]
  /** 确认按钮文案 */
  confirmText?: string
  /** 是否需要勾选「我已确认现场周边安全」（注意：急停 E-STOP 永不设勾选延迟，必须一键即刻确认） */
  requireSafetyCheck?: boolean
  /** 勾选文案 */
  safetyCheckLabel?: string
  /** 是否允许填写原因备注（写入审计日志） */
  allowReason?: boolean
  reasonPlaceholder?: string
  detail?: Record<string, string | number | boolean | null | undefined>
}

export interface DangerousActionOutcome {
  confirmed: boolean
  reason: string
}

interface PendingState {
  request: DangerousActionRequest
  resolve: (outcome: DangerousActionOutcome) => void
}

const activePending = ref<PendingState | null>(null)

export function useDangerousActionState() {
  function cancel(reason = ''): void {
    const current = activePending.value
    if (!current) return
    activePending.value = null
    trackUiClick(current.request.action, {
      target: current.request.targetName || current.request.label,
      label: current.request.label,
      category: current.request.category || 'SAFETY',
      riskLevel: current.request.riskLevel,
      confirmationState: 'CANCELLED',
      result: 'CANCELLED',
      reason: reason || '操作员在危险操作提示弹窗中取消执行',
      robotId: current.request.robotId || null,
      detail: {
        ...(current.request.detail || {}),
        prompt_title: current.request.title,
      },
    })
    current.resolve({ confirmed: false, reason })
  }

  function confirm(reason = ''): void {
    const current = activePending.value
    if (!current) return
    activePending.value = null
    trackUiClick(current.request.action, {
      target: current.request.targetName || current.request.label,
      label: current.request.label,
      category: current.request.category || 'SAFETY',
      riskLevel: current.request.riskLevel,
      confirmationState: 'CONFIRMED',
      result: 'SUCCESS',
      reason: reason || '操作员已阅读风险提示并二次确认执行',
      robotId: current.request.robotId || null,
      detail: {
        ...(current.request.detail || {}),
        prompt_title: current.request.title,
      },
    })
    current.resolve({ confirmed: true, reason })
  }

  return {
    pending: activePending,
    cancel,
    confirm,
  }
}

/**
 * 触发危险操作二次确认提示框，并自动将「确认执行」或「拦截取消」完整写入操作审计日志。
 */
export function confirmDangerousAction(request: DangerousActionRequest): Promise<DangerousActionOutcome> {
  return new Promise((resolve) => {
    if (activePending.value) {
      activePending.value.resolve({ confirmed: false, reason: 'replaced_by_new_prompt' })
    }
    activePending.value = { request, resolve }
  })
}
