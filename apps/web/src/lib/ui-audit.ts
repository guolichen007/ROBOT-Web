import { api } from '@/lib/api'

export type AuditRiskLevel = 'INFO' | 'WARNING' | 'DANGEROUS' | 'CRITICAL'
export type AuditConfirmationState = 'NONE' | 'PROMPTED' | 'CONFIRMED' | 'CANCELLED' | 'BLOCKED'
export type AuditResultState = 'SUCCESS' | 'CANCELLED' | 'BLOCKED' | 'DENIED' | 'FAILED'

export interface UiClickPayload {
  page?: string
  target?: string
  label?: string
  category?: string
  riskLevel?: AuditRiskLevel
  confirmationState?: AuditConfirmationState
  reason?: string
  result?: AuditResultState
  robotId?: string | null
  detail?: Record<string, string | number | boolean | null | undefined>
}

let lastExplicitTrackMs = 0

/**
 * 非阻塞记录用户关键按钮/车位/控车点击及危险操作确认/取消行为，写入后端审计库（POST /api/v1/history/ui-events）。
 * 失败静默降级，绝不阻断操作员正常交互。
 */
export function trackUiClick(action: string, opts: UiClickPayload = {}): void {
  lastExplicitTrackMs = Date.now()
  const cleanDetail: Record<string, string | number | boolean | null> = {}
  if (opts.detail) {
    for (const [key, value] of Object.entries(opts.detail)) {
      if (value !== undefined) cleanDetail[key] = value
    }
  }
  void api
    .post('/history/ui-events', {
      action,
      page: opts.page || (typeof window !== 'undefined' ? window.location.pathname : '/monitor'),
      target: opts.target || '',
      label: opts.label || opts.target || '',
      category: opts.category || '',
      risk_level: opts.riskLevel || 'INFO',
      confirmation_state: opts.confirmationState || 'NONE',
      reason: opts.reason || '',
      result: opts.result || 'SUCCESS',
      robot_id: opts.robotId || null,
      detail: cleanDetail,
    })
    .catch(() => undefined)
}

/**
 * 全局按钮点击兜底采集：自动捕获带有按钮语义的用户交互（忽略紧随显式 trackUiClick 后的 120ms 重复点击），
 * 确保操作员与管理员的任何关键按钮点击都有迹可循，供故障排查核实是否人为操作。
 */
export function installGlobalButtonAudit(getContext: () => { authenticated: boolean; robotId?: string | null }): () => void {
  if (typeof document === 'undefined') return () => undefined

  const handler = (event: MouseEvent): void => {
    const ctx = getContext()
    if (!ctx.authenticated) return
    const target = event.target instanceof Element ? event.target.closest('button, [role="tab"], [data-audit-action]') : null
    if (!target) return
    if (target.hasAttribute('data-audit-ignore')) return
    if ((target as HTMLButtonElement).disabled) return

    const explicitAction = target.getAttribute('data-audit-action')
    const explicitLabel = target.getAttribute('data-audit-label')
    const explicitRisk = (target.getAttribute('data-audit-risk') || 'INFO').toUpperCase() as AuditRiskLevel
    const testId = target.getAttribute('data-testid') || ''
    const textLabel = (explicitLabel || target.textContent || target.getAttribute('aria-label') || '')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, 64)

    // 如果组件刚调用了更精细的 trackUiClick，避免同一点击写入两条重复日志
    window.setTimeout(() => {
      if (Date.now() - lastExplicitTrackMs < 150) return
      const slug = explicitAction
        ? explicitAction.replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 48)
        : testId
          ? `BTN_${testId.replace(/[^A-Za-z0-9_.-]/g, '_').toUpperCase().slice(0, 44)}`
          : 'BTN_GENERIC'
      if (!explicitAction && !testId && !textLabel) return
      trackUiClick(slug, {
        target: testId || textLabel || slug,
        label: textLabel || testId || slug,
        riskLevel: explicitRisk,
        robotId: ctx.robotId || null,
        detail: {
          auto_captured: true,
          tag: target.tagName.toLowerCase(),
        },
      })
    }, 30)
  }

  document.addEventListener('click', handler, true)
  return () => document.removeEventListener('click', handler, true)
}
