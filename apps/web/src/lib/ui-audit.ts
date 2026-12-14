import { api } from '@/lib/api'

export interface UiClickPayload {
  page?: string
  target?: string
  robotId?: string | null
  detail?: Record<string, string | number | boolean | null | undefined>
}

/**
 * 非阻塞记录用户关键按钮/车位/控车点击行为，写入后端审计库（POST /api/v1/history/ui-events）。
 * 失败静默降级，绝不阻断操作员正常交互。
 */
export function trackUiClick(action: string, opts: UiClickPayload = {}): void {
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
      robot_id: opts.robotId || null,
      detail: cleanDetail,
    })
    .catch(() => undefined)
}
