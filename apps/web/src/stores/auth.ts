import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, clearAccessToken, refreshAccessToken, setAccessToken } from '@/lib/api'
import type { UserProfile } from '@/types'

export const useAuthStore = defineStore('auth', () => {
  const user = ref<UserProfile | null>(null)
  const ready = ref(false)
  const loading = ref(false)
  const authenticated = computed(() => Boolean(user.value))

  async function login(username: string, password: string): Promise<void> {
    loading.value = true
    try {
      const { data } = await api.post('/auth/login', { username, password })
      setAccessToken(data.access_token)
      user.value = data.user
    } finally {
      loading.value = false
      ready.value = true
    }
  }

  async function restore(): Promise<void> {
    if (ready.value) return
    try {
      await refreshAccessToken()
      user.value = (await api.get('/auth/me')).data
    } catch {
      clearAccessToken()
      user.value = null
    } finally {
      ready.value = true
    }
  }

  function clearOperatorSessionState(): void {
    if (typeof window === 'undefined') return
    try {
      window.sessionStorage.removeItem('firebot:op-left-tab')
      window.sessionStorage.removeItem('firebot:op-confirmed-tabs')
    } catch {
      /* ignore */
    }
  }

  async function logout(): Promise<void> {
    try {
      await api.post('/auth/logout')
    } finally {
      clearOperatorSessionState()
      clearAccessToken()
      user.value = null
    }
  }

  /** 会话被服务端撤销（停用 / 权限变更）：只清理本地状态，不再调用 logout 接口。 */
  function invalidate(): void {
    clearOperatorSessionState()
    clearAccessToken()
    user.value = null
    ready.value = true
  }

  function can(permission?: string): boolean {
    return !permission || Boolean(user.value?.permissions.includes(permission))
  }

  /**
   * 页面级权限检查：当账号携带任意 page.* 权限码时，严格按 pagePermission 判断（管理员逐页配置生效）；
   * 仅在旧会话/测试夹具未下发任何 page.* 时平滑回退到功能权限 fallbackPermission。
   */
  function canPage(pagePermission: string, fallbackPermission?: string): boolean {
    const perms = user.value?.permissions ?? []
    const hasExplicitPageGrants = perms.some((code) => code.startsWith('page.'))
    if (hasExplicitPageGrants) {
      return perms.includes(pagePermission) && (!fallbackPermission || perms.includes(fallbackPermission))
    }
    return can(fallbackPermission)
  }

  return { user, ready, loading, authenticated, login, restore, logout, invalidate, can, canPage }
})
