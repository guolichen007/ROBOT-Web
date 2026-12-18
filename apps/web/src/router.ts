import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const routes: RouteRecordRaw[] = [
  { path: '/login', component: () => import('@/views/LoginView.vue'), meta: { public: true } },
  { path: '/change-password', component: () => import('@/views/ChangePasswordView.vue') },
  { path: '/', redirect: '/monitor' },
  {
    path: '/monitor',
    component: () => import('@/views/MonitorView.vue'),
    meta: { pagePermission: 'page.monitor', permission: 'robot.read' },
  },
  {
    path: '/robots',
    component: () => import('@/views/RobotsView.vue'),
    meta: { pagePermission: 'page.robots', permission: 'robot.read' },
  },
  {
    path: '/maps',
    component: () => import('@/views/MapsView.vue'),
    meta: { pagePermission: 'page.maps', permission: 'map.read' },
  },
  {
    path: '/maps/editor',
    component: () => import('@/views/SceneEditorView.vue'),
    meta: { pagePermission: 'page.scene_editor', permission: 'map.edit' },
  },
  {
    path: '/parking',
    component: () => import('@/views/ParkingView.vue'),
    meta: { pagePermission: 'page.parking', permission: 'map.read' },
  },
  {
    path: '/tasks',
    component: () => import('@/views/TasksView.vue'),
    meta: { pagePermission: 'page.tasks', permission: 'robot.read' },
  },
  {
    path: '/patrol',
    component: () => import('@/views/PatrolView.vue'),
    meta: { pagePermission: 'page.patrol', permission: 'map.read' },
  },
  {
    path: '/alarms',
    component: () => import('@/views/AlarmsView.vue'),
    meta: { pagePermission: 'page.alarms', permission: 'alarm.read' },
  },
  {
    path: '/history',
    component: () => import('@/views/HistoryView.vue'),
    meta: { pagePermission: 'page.history', permission: 'robot.read' },
  },
  {
    path: '/users',
    component: () => import('@/views/UsersView.vue'),
    meta: { pagePermission: 'page.users', permission: 'user.manage' },
  },
  {
    path: '/enterprises',
    component: () => import('@/views/EnterprisesView.vue'),
    meta: { pagePermission: 'page.enterprises', permission: 'enterprise.manage' },
  },
  {
    path: '/audit',
    component: () => import('@/views/AuditView.vue'),
    meta: { pagePermission: 'page.audit', permission: 'audit.read' },
  },
  {
    path: '/settings',
    component: () => import('@/views/SettingsView.vue'),
    meta: { pagePermission: 'page.settings', permission: 'settings.manage' },
  },
  { path: '/:pathMatch(.*)*', redirect: '/monitor' },
]

export const router = createRouter({ history: createWebHistory(), routes })

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  await auth.restore()
  if (to.meta.public) return auth.authenticated ? '/monitor' : true
  if (!auth.authenticated) return { path: '/login', query: { next: to.fullPath } }
  if (auth.user?.must_change_password && to.path !== '/change-password') return '/change-password'
  if (!auth.user?.must_change_password && to.path === '/change-password') return '/monitor'
  const pagePermission = to.meta.pagePermission as string | undefined
  const permission = to.meta.permission as string | undefined
  const allowed = pagePermission ? auth.canPage(pagePermission, permission) : auth.can(permission)
  if (!allowed) return to.path === '/monitor' ? true : '/monitor'
  return true
})
