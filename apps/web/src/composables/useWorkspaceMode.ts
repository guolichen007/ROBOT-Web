import { ref } from 'vue'
import { trackUiClick } from '@/lib/ui-audit'

export type WorkspaceViewMode = 'admin' | 'operator'

const STORAGE_KEY = 'firebot.workspaceViewMode'

function readInitialMode(): WorkspaceViewMode {
  if (typeof window === 'undefined') return 'admin'
  try {
    const saved = window.sessionStorage.getItem(STORAGE_KEY)
    return saved === 'operator' ? 'operator' : 'admin'
  } catch {
    return 'admin'
  }
}

/**
 * 管理员视图偏好：管理员默认进入完整后台（带侧边栏），但可一键切换至「客户操作员单屏视图」预览与操作；
 * 仅被授予 page.monitor 的客户操作员账号始终强制使用单屏工业视图，不受此开关影响。
 */
const preferredAdminViewMode = ref<WorkspaceViewMode>(readInitialMode())

export function useWorkspaceMode() {
  function setAdminViewMode(mode: WorkspaceViewMode): void {
    preferredAdminViewMode.value = mode
    if (typeof window !== 'undefined') {
      try {
        window.sessionStorage.setItem(STORAGE_KEY, mode)
      } catch {
        /* ignore storage error */
      }
    }
    trackUiClick('SWITCH_WORKSPACE_VIEW', {
      target: mode === 'operator' ? '操作员单屏视图' : '管理员后台视图',
      label: mode === 'operator' ? '切换至操作员界面' : '返回管理后台',
      category: 'SYSTEM',
      detail: { mode },
    })
  }

  return {
    preferredAdminViewMode,
    setAdminViewMode,
  }
}
