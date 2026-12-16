<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import DataTable from '@/components/DataTable.vue'
import PageHeader from '@/components/PageHeader.vue'
import StateChip from '@/components/StateChip.vue'
import { useAsyncList } from '@/composables/useAsyncList'
import { api, errorMessage } from '@/lib/api'
import { newUuid } from '@/lib/id'
import { cleanParams, roleLabel, ROLE_LABELS } from '@/lib/records'
import { useAuthStore } from '@/stores/auth'

interface PermissionItem {
  code: string
  name: string
}

interface PermissionGroup {
  key: string
  title: string
  description: string
  permissions: PermissionItem[]
}

interface RoleTemplate {
  code: string
  name: string
  permissions: string[]
}

interface CatalogSite {
  id: string
  code: string
  name: string
}

interface CatalogRobot {
  id: string
  vehicle_id: string
  name: string
  site_id: string
  online_state: string
}

interface PermissionCatalog {
  groups: PermissionGroup[]
  roles: RoleTemplate[]
  sites: CatalogSite[]
  robots: CatalogRobot[]
  actor_scope_mode: 'GLOBAL' | 'ASSIGNED'
  actor_permissions: string[]
}

interface UserRow {
  id: string
  username: string
  display_name: string
  department_label?: string | null
  status: string
  roles: string[]
  template_permissions?: string[]
  overrides?: Array<{ code: string; effect: 'ALLOW' | 'DENY' }>
  effective_permissions?: string[]
  scope_mode?: 'GLOBAL' | 'ASSIGNED'
  site_ids?: string[]
  robot_ids?: string[]
  authz_revision?: number
  must_change_password: boolean
  last_login_at: string | null
  deactivated_at: string | null
}

const auth = useAuthStore()
const router = useRouter()
const filters = reactive({ q: '', status: '', role: '' })
const { rows, loading, error, load } = useAsyncList<UserRow>(
  async () => (await api.get('/admin/users', { params: cleanParams(filters) })).data,
)
const catalog = ref<PermissionCatalog | null>(null)
const notice = ref('')
const noticeTheme = ref<'ok' | 'error'>('ok')
const busy = ref(false)
type Mode = 'create' | 'edit' | 'roles' | 'authz' | 'reset' | 'status' | ''
const mode = ref<Mode>('')
const target = ref<UserRow | null>(null)
const form = reactive({
  username: '',
  display_name: '',
  password: '',
  role_codes: ['viewer'] as string[],
  selected_permissions: new Set<string>(),
  scope_mode: 'ASSIGNED' as 'GLOBAL' | 'ASSIGNED',
  site_ids: [] as string[],
  robot_ids: [] as string[],
  vehicle_search: '',
  reason: '',
})
let createKey = ''

const isSuper = computed(() => Boolean(auth.user?.roles.includes('super_admin')))
const isGlobalSuper = computed(() => isSuper.value && catalog.value?.actor_scope_mode === 'GLOBAL')
const canAssignRoles = computed(() => auth.can('role.manage'))
const canAssignAuthz = computed(
  () => auth.can('user.manage') && (auth.can('role.manage') || auth.can('permission.assign') || auth.can('scope.manage')),
)
const grantableRoles = computed(() =>
  Object.keys(ROLE_LABELS).filter((code) => code !== 'super_admin' || isGlobalSuper.value || isSuper.value),
)

const roleTemplatesMap = computed(() => {
  const m = new Map<string, Set<string>>()
  for (const r of catalog.value?.roles ?? []) {
    m.set(r.code, new Set(r.permissions))
  }
  return m
})

const templatePermissionsOfSelectedRoles = computed(() => {
  const out = new Set<string>()
  for (const rcode of form.role_codes) {
    const perms = roleTemplatesMap.value.get(rcode)
    if (perms) perms.forEach((p) => out.add(p))
  }
  return out
})

const filteredCatalogRobots = computed(() => {
  const q = form.vehicle_search.trim().toLowerCase()
  const list = catalog.value?.robots ?? []
  if (!q) return list
  return list.filter(
    (r) => r.vehicle_id.toLowerCase().includes(q) || (r.name || '').toLowerCase().includes(q),
  )
})

const computedOverrides = computed<Array<{ code: string; effect: 'ALLOW' | 'DENY' }>>(() => {
  const tpl = templatePermissionsOfSelectedRoles.value
  const sel = form.selected_permissions
  const out: Array<{ code: string; effect: 'ALLOW' | 'DENY' }> = []
  const allCodes = new Set<string>([...tpl, ...sel])
  for (const code of [...allCodes].sort()) {
    const inTpl = tpl.has(code)
    const inSel = sel.has(code)
    if (inSel && !inTpl) out.push({ code, effect: 'ALLOW' })
    else if (!inSel && inTpl) out.push({ code, effect: 'DENY' })
  }
  return out
})

function say(message: string, theme: 'ok' | 'error' = 'ok'): void {
  notice.value = message
  noticeTheme.value = theme
}

async function loadCatalog(): Promise<void> {
  try {
    catalog.value = (await api.get('/admin/permission-catalog')).data
  } catch {
    catalog.value = null
  }
}

function open(next: Mode, row?: UserRow): void {
  mode.value = next
  target.value = row || null
  form.username = ''
  form.display_name = row?.display_name || ''
  form.password = ''
  form.reason = ''
  form.vehicle_search = ''
  form.role_codes = row ? [...row.roles] : ['viewer']
  form.scope_mode = row?.scope_mode === 'GLOBAL' ? 'GLOBAL' : 'ASSIGNED'
  form.site_ids = row?.site_ids ? [...row.site_ids] : []
  form.robot_ids = row?.robot_ids ? [...row.robot_ids] : []
  form.selected_permissions = new Set(row?.effective_permissions ?? [])
  if (next === 'create') createKey = newUuid()
  if (next === 'authz' && !catalog.value) void loadCatalog()
}

function close(): void {
  mode.value = ''
  target.value = null
}

function isSelf(row: UserRow): boolean {
  return row.id === auth.user?.id
}

function toggleRole(code: string): void {
  form.role_codes = form.role_codes.includes(code)
    ? form.role_codes.filter((item) => item !== code)
    : [...form.role_codes, code]
}

function applyRolePreset(code: string): void {
  form.role_codes = [code]
  const tpl = roleTemplatesMap.value.get(code)
  form.selected_permissions = new Set(tpl ? [...tpl] : [])
}

function togglePermission(code: string): void {
  const next = new Set(form.selected_permissions)
  if (next.has(code)) next.delete(code)
  else next.add(code)
  form.selected_permissions = next
}

function setGroupPermissions(group: PermissionGroup, checked: boolean): void {
  const next = new Set(form.selected_permissions)
  for (const p of group.permissions) {
    if (checked) next.add(p.code)
    else next.delete(p.code)
  }
  form.selected_permissions = next
}

function permissionSourceTag(code: string): 'INHERITED' | 'ALLOW' | 'DENY' | 'NONE' {
  const inTpl = templatePermissionsOfSelectedRoles.value.has(code)
  const inSel = form.selected_permissions.has(code)
  if (inSel && inTpl) return 'INHERITED'
  if (inSel && !inTpl) return 'ALLOW'
  if (!inSel && inTpl) return 'DENY'
  return 'NONE'
}

function toggleSite(siteId: string): void {
  form.site_ids = form.site_ids.includes(siteId)
    ? form.site_ids.filter((id) => id !== siteId)
    : [...form.site_ids, siteId]
}

function toggleRobot(robotId: string): void {
  form.robot_ids = form.robot_ids.includes(robotId)
    ? form.robot_ids.filter((id) => id !== robotId)
    : [...form.robot_ids, robotId]
}

function pageCountOf(row: UserRow): number {
  return (row.effective_permissions ?? []).filter((c) => c.startsWith('page.')).length
}

function scopeSummary(row: UserRow): string {
  if (row.scope_mode === 'GLOBAL') return '全局（全部场地与车辆）'
  const s = row.site_ids?.length ?? 0
  const r = row.robot_ids?.length ?? 0
  if (!s && !r) return '未分配范围'
  return `${s} 个场地 / ${r} 台指定车`
}

async function submit(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    if (mode.value === 'create') {
      if (!form.role_codes.length) throw new Error('至少选择一个角色')
      await api.post(
        '/admin/users',
        {
          username: form.username,
          display_name: form.display_name,
          password: form.password,
          role_codes: form.role_codes,
        },
        { headers: { 'Idempotency-Key': createKey } },
      )
      say(`账号 ${form.username} 已创建；首次登录必须修改初始密码`)
    } else if (mode.value === 'edit' && target.value) {
      await api.patch(`/admin/users/${target.value.id}`, { display_name: form.display_name })
      say('资料已保存')
    } else if (mode.value === 'roles' && target.value) {
      if (!form.role_codes.length) throw new Error('至少选择一个角色')
      const { data } = await api.put(`/admin/users/${target.value.id}/roles`, {
        role_codes: form.role_codes,
      })
      say(data.sessions_revoked ? '角色已更新，该账号的已登录会话已失效，需重新登录' : '角色未变化')
    } else if (mode.value === 'authz' && target.value) {
      if (!form.role_codes.length) throw new Error('至少选择一个基础角色模板')
      const { data } = await api.put(`/admin/users/${target.value.id}/authorization`, {
        expected_authz_revision: target.value.authz_revision ?? 0,
        role_codes: form.role_codes,
        overrides: computedOverrides.value,
        scope_mode: form.scope_mode,
        site_ids: form.scope_mode === 'GLOBAL' ? [] : form.site_ids,
        robot_ids: form.scope_mode === 'GLOBAL' ? [] : form.robot_ids,
        reason: form.reason || '管理员后台更新页面权限、操作权限与车辆范围',
      })
      say(
        data.sessions_revoked
          ? `已保存 ${target.value.username} 的页面权限与数据范围（共 ${data.effective_permissions?.length ?? 0} 项生效）；旧会话已立即失效`
          : '权限与范围未发生变化',
      )
    } else if (mode.value === 'reset' && target.value) {
      await api.post(`/admin/users/${target.value.id}/reset-password`, {
        new_password: form.password,
      })
      say('密码已重置；该账号下次登录必须修改密码，旧会话已失效')
    } else if (mode.value === 'status' && target.value) {
      const next = target.value.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE'
      await api.put(`/admin/users/${target.value.id}/status`, { status: next, reason: form.reason })
      say(next === 'DISABLED' ? '账号已停用，所有会话立即失效（历史记录保留）' : '账号已启用')
    }
    close()
    await load()
  } catch (reason) {
    say(errorMessage(reason), 'error')
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await Promise.all([load(), loadCatalog()])
})
</script>

<template>
  <PageHeader
    eyebrow="人员与权限配置中心"
    title="人员与权限配置"
    description="支持按角色模板快速套用，并逐页、逐功能、逐场地/车辆精细分配权限；变更后目标账号旧会话即时失效并写入审计。"
    ><button class="primary-button compact" type="button" data-testid="user-create" @click="open('create')">
      新增账号
    </button></PageHeader
  >
  <p v-if="notice" class="inline-notice" :data-theme="noticeTheme" role="status">{{ notice }}</p>
  <form class="filter-bar" @submit.prevent="load">
    <label>关键字<input v-model="filters.q" placeholder="账号 / 显示名称" /></label>
    <label
      >状态<select v-model="filters.status">
        <option value="">全部</option>
        <option value="ACTIVE">启用</option>
        <option value="DISABLED">已停用</option>
      </select></label
    >
    <label
      >角色<select v-model="filters.role">
        <option value="">全部</option>
        <option v-for="(label, code) in ROLE_LABELS" :key="code" :value="code">{{ label }}</option>
      </select></label
    >
    <div class="filter-actions"><button class="secondary-button compact" type="submit">查询</button></div>
  </form>
  <section class="panel data-panel">
    <DataTable
      :rows="rows"
      :loading="loading"
      :error="error"
      empty="没有符合条件的账号"
      :columns="[
        { key: 'username', label: '账号' },
        { key: 'display_name', label: '显示名称' },
        { key: 'roles', label: '角色模板' },
        { key: 'perm_summary', label: '页面 / 权限数' },
        { key: 'scope_summary', label: '数据范围（场地/车辆）' },
        { key: 'status', label: '状态' },
        { key: 'last_login_at', label: '最后登录' },
        { key: 'actions', label: '操作' },
      ]"
      @retry="load"
    >
      <template #roles="{ row }">{{ (row.roles as string[]).map(roleLabel).join('、') || '—' }}</template>
      <template #perm_summary="{ row }">
        <span class="perm-pill"
          >{{ pageCountOf(row as UserRow) }} 页 / {{ (row as UserRow).effective_permissions?.length ?? 0 }} 项</span
        >
        <span v-if="((row as UserRow).overrides?.length ?? 0) > 0" class="override-badge">
          含 {{ (row as UserRow).overrides?.length }} 项微调
        </span>
      </template>
      <template #scope_summary="{ row }">{{ scopeSummary(row as UserRow) }}</template>
      <template #status="{ value }"><StateChip :value="String(value)" /></template>
      <template #actions="{ row }"
        ><div class="table-actions">
          <button
            v-if="canAssignAuthz && !isSelf(row as UserRow)"
            type="button"
            class="action-primary"
            :data-testid="`user-authz-${row.username}`"
            @click="open('authz', row as UserRow)"
          >
            配置权限与范围
          </button>
          <button
            v-if="auth.can('audit.read')"
            type="button"
            :data-testid="`user-audit-${row.username}`"
            @click="router.push({ path: '/audit', query: { user_id: String(row.id) } })"
          >
            操作日志
          </button>
          <button type="button" @click="open('edit', row as UserRow)">编辑</button>
          <button
            v-if="canAssignRoles && !isSelf(row as UserRow)"
            type="button"
            @click="open('roles', row as UserRow)"
          >
            分配角色
          </button>
          <button v-if="!isSelf(row as UserRow)" type="button" @click="open('reset', row as UserRow)">
            重置密码
          </button>
          <button
            v-if="!isSelf(row as UserRow)"
            type="button"
            :data-testid="`user-status-${row.username}`"
            @click="open('status', row as UserRow)"
          >
            {{ row.status === 'ACTIVE' ? '停用' : '启用' }}
          </button>
          <span v-if="isSelf(row as UserRow)">当前账号</span>
        </div></template
      >
    </DataTable>
  </section>

  <div v-if="mode" class="drawer-shade" @click.self="close">
    <form
      class="drawer-card user-form"
      :class="{ 'authz-drawer-wide': mode === 'authz' }"
      data-testid="user-drawer"
      @submit.prevent="submit"
    >
      <button type="button" class="modal-close" aria-label="关闭" @click="close">×</button>

      <template v-if="mode === 'authz' && target">
        <h2>精细权限与范围配置 · {{ target.display_name }}（{{ target.username }}）</h2>
        <p class="form-hint">
          先选择角色模板，再按页面与功能逐项勾选（系统自动计算 ALLOW / DENY 覆盖差异），最后配置可见场地与车辆范围。
        </p>

        <section class="authz-section">
          <div class="authz-section-head">
            <strong>1. 快速套用角色模板</strong>
            <span class="authz-meta"
              >当前已选 {{ form.selected_permissions.size }} 项权限，差异覆盖 {{ computedOverrides.length }} 项</span
            >
          </div>
          <div class="preset-row">
            <button
              v-for="code in grantableRoles"
              :key="code"
              type="button"
              class="preset-chip"
              :class="{ active: form.role_codes.includes(code) }"
              :data-testid="`preset-role-${code}`"
              @click="applyRolePreset(code)"
            >
              {{ roleLabel(code) }}
            </button>
          </div>
        </section>

        <section class="authz-section">
          <div class="authz-section-head">
            <strong>2. 逐页面 / 逐功能权限矩阵</strong>
          </div>
          <div class="perm-groups-grid" data-testid="permission-matrix">
            <div v-for="group in catalog?.groups ?? []" :key="group.key" class="perm-group-card">
              <div class="perm-group-head">
                <div>
                  <h4>{{ group.title }}</h4>
                  <small>{{ group.description }}</small>
                </div>
                <div class="perm-group-ops">
                  <button type="button" class="mini-link" @click="setGroupPermissions(group, true)">全选</button>
                  <button type="button" class="mini-link" @click="setGroupPermissions(group, false)">清空</button>
                </div>
              </div>
              <div class="perm-check-grid">
                <label
                  v-for="perm in group.permissions"
                  :key="perm.code"
                  class="perm-check-item"
                  :data-source="permissionSourceTag(perm.code)"
                >
                  <input
                    type="checkbox"
                    :checked="form.selected_permissions.has(perm.code)"
                    :data-testid="`perm-toggle-${perm.code}`"
                    @change="togglePermission(perm.code)"
                  />
                  <span class="perm-text">
                    <b>{{ perm.name }}</b>
                    <small class="mono">{{ perm.code }}</small>
                  </span>
                  <em v-if="permissionSourceTag(perm.code) === 'ALLOW'" class="tag-allow">+特授</em>
                  <em v-else-if="permissionSourceTag(perm.code) === 'DENY'" class="tag-deny">-禁用</em>
                </label>
              </div>
            </div>
          </div>
        </section>

        <section class="authz-section">
          <div class="authz-section-head">
            <strong>3. 多场地 / 多车辆数据访问范围（支持 50+ 台车分片管理）</strong>
          </div>
          <div class="scope-mode-row">
            <label>
              <input v-model="form.scope_mode" type="radio" value="ASSIGNED" />
              指定场地 / 指定车辆（客户场地操作员推荐）
            </label>
            <label v-if="isGlobalSuper">
              <input v-model="form.scope_mode" type="radio" value="GLOBAL" />
              全局范围 GLOBAL（总部管理员）
            </label>
          </div>
          <div v-if="form.scope_mode === 'ASSIGNED'" class="scope-pickers">
            <div class="scope-box">
              <h5>授权场地（勾选后自动包含该场地全部车辆）</h5>
              <div class="scope-list">
                <label v-for="s in catalog?.sites ?? []" :key="s.id" class="scope-check">
                  <input type="checkbox" :checked="form.site_ids.includes(s.id)" @change="toggleSite(s.id)" />
                  <span>{{ s.name }} <small class="mono">({{ s.code }})</small></span>
                </label>
              </div>
            </div>
            <div class="scope-box">
              <div class="scope-box-head">
                <h5>额外指定车辆（跨车精准授权）</h5>
                <input v-model="form.vehicle_search" placeholder="筛选车号…" class="scope-search" />
              </div>
              <div class="scope-list">
                <label v-for="r in filteredCatalogRobots" :key="r.id" class="scope-check">
                  <input type="checkbox" :checked="form.robot_ids.includes(r.id)" @change="toggleRobot(r.id)" />
                  <span>{{ r.vehicle_id }} · {{ r.name }}</span>
                </label>
              </div>
            </div>
          </div>
        </section>

        <label class="authz-reason">
          变更原因（写入操作审计）
          <input v-model="form.reason" maxlength="500" placeholder="例如：为客户现场操作员开放告警中心查看权限" />
        </label>
      </template>

      <template v-else-if="mode === 'create'">
        <h2>新增账号</h2>
        <label
          >账号<input
            v-model="form.username"
            name="username"
            required
            pattern="[A-Za-z0-9_.\-]{3,64}"
            autocomplete="off"
          /><span class="form-hint">3–64 位字母、数字、下划线、点或短横线</span></label
        >
        <label
          >显示名称<input v-model="form.display_name" name="display_name" required maxlength="128"
        /></label>
        <label
          >初始密码<input
            v-model="form.password"
            name="password"
            type="password"
            minlength="12"
            required
            autocomplete="new-password"
          /><span class="form-hint"
            >至少 12 位，含大写、小写、数字、符号中的三类；首次登录强制修改</span
          ></label
        >
      </template>
      <template v-else-if="mode === 'edit'">
        <h2>编辑资料 · {{ target?.username }}</h2>
        <label
          >显示名称<input v-model="form.display_name" name="display_name" required maxlength="128"
        /></label>
      </template>
      <template v-else-if="mode === 'reset'">
        <h2>重置密码 · {{ target?.username }}</h2>
        <label
          >新临时密码<input
            v-model="form.password"
            name="password"
            type="password"
            minlength="12"
            required
            autocomplete="new-password"
        /></label>
        <p class="safety-note">重置后该账号所有会话立即失效，下次登录必须修改密码。</p>
      </template>
      <template v-else-if="mode === 'status' && target">
        <h2>{{ target.status === 'ACTIVE' ? '停用账号' : '启用账号' }} · {{ target.username }}</h2>
        <p class="safety-note">
          {{
            target.status === 'ACTIVE'
              ? '停用后该账号无法登录，已登录的页面、实时连接和视频票据立即失效；任务、告警和审计记录保留。'
              : '启用后该账号可重新登录。'
          }}
        </p>
        <label
          >原因<input v-model="form.reason" name="reason" maxlength="500" placeholder="选填，写入审计"
        /></label>
      </template>
      <fieldset v-if="mode === 'create' || mode === 'roles'" class="weekday-picker" data-testid="role-picker">
        <legend>{{ mode === 'roles' ? `分配角色 · ${target?.username}` : '角色' }}</legend>
        <label v-for="code in grantableRoles" :key="code"
          ><input
            type="checkbox"
            :value="code"
            :checked="form.role_codes.includes(code)"
            :disabled="mode === 'create' && !canAssignRoles && code !== 'viewer'"
            @change="toggleRole(code)"
          />{{ roleLabel(code) }}</label
        >
      </fieldset>
      <p v-if="mode === 'roles'" class="form-hint">角色变更后，该账号已登录的会话会立即失效。</p>
      <div class="drawer-actions">
        <button type="button" class="secondary-button compact" @click="close">取消</button>
        <button class="primary-button compact" type="submit" :disabled="busy" data-testid="user-submit">
          {{
            busy
              ? '提交中…'
              : mode === 'status'
                ? target?.status === 'ACTIVE'
                  ? '确认停用'
                  : '确认启用'
                : mode === 'authz'
                  ? '保存并立即生效'
                  : '保存'
          }}
        </button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.perm-pill {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  background: #edf4ff;
  color: #146cff;
  font-size: 12px;
  font-weight: 600;
}
.override-badge {
  display: inline-block;
  margin-left: 6px;
  padding: 2px 6px;
  border-radius: 6px;
  background: #fff6e8;
  color: #c26d0a;
  font-size: 11px;
  font-weight: 600;
}
.action-primary {
  background: #146cff !important;
  color: #fff !important;
  border-color: #146cff !important;
}
.authz-drawer-wide {
  width: min(980px, 94vw) !important;
  max-height: 90vh;
  overflow-y: auto;
}
.authz-section {
  margin: 14px 0;
  padding: 12px 14px;
  border: 1px solid #dbe4f0;
  border-radius: 10px;
  background: #f8fafc;
}
.authz-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}
.authz-meta {
  font-size: 12px;
  color: #5f6f89;
}
.preset-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.preset-chip {
  padding: 6px 12px;
  border-radius: 8px;
  border: 1px solid #cad6e7;
  background: #fff;
  color: #334155;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.preset-chip.active {
  background: #146cff;
  border-color: #146cff;
  color: #fff;
}
.perm-groups-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
  gap: 12px;
}
.perm-group-card {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
}
.perm-group-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid #edf2f7;
}
.perm-group-head h4 {
  margin: 0;
  font-size: 13px;
  color: #1e293b;
}
.perm-group-head small {
  font-size: 11px;
  color: #64748b;
}
.perm-group-ops {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}
.mini-link {
  border: 0;
  background: #eff6ff;
  color: #146cff;
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 5px;
  cursor: pointer;
}
.perm-check-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
  gap: 6px;
}
.perm-check-item {
  display: flex !important;
  flex-direction: row !important;
  align-items: center;
  gap: 6px;
  padding: 5px 7px;
  border-radius: 6px;
  border: 1px solid #edf2f7;
  cursor: pointer;
  font-size: 12px;
}
.perm-check-item[data-source='ALLOW'] {
  background: #ecfdf5;
  border-color: #a7f3d0;
}
.perm-check-item[data-source='DENY'] {
  background: #fef2f2;
  border-color: #fecaca;
}
.perm-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}
.perm-text b {
  font-size: 12px;
  font-weight: 600;
  color: #1e293b;
}
.perm-text small {
  font-size: 10px;
  color: #64748b;
  overflow: hidden;
  text-overflow: ellipsis;
}
.tag-allow {
  font-style: normal;
  font-size: 10px;
  font-weight: 700;
  color: #059669;
}
.tag-deny {
  font-style: normal;
  font-size: 10px;
  font-weight: 700;
  color: #dc2626;
}
.scope-mode-row {
  display: flex;
  gap: 20px;
  margin-bottom: 10px;
  font-size: 13px;
}
.scope-mode-row label {
  display: inline-flex;
  flex-direction: row;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}
.scope-pickers {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.scope-box {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
}
.scope-box h5 {
  margin: 0 0 8px;
  font-size: 12px;
  color: #334155;
}
.scope-box-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}
.scope-search {
  width: 120px;
  padding: 3px 7px !important;
  font-size: 12px !important;
}
.scope-list {
  max-height: 150px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.scope-check {
  display: flex !important;
  flex-direction: row !important;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}
.authz-reason {
  margin-top: 8px;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
</style>
