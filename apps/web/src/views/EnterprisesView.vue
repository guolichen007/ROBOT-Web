<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import DataTable from '@/components/DataTable.vue'
import PageHeader from '@/components/PageHeader.vue'
import StateChip from '@/components/StateChip.vue'
import { confirmDangerousAction } from '@/composables/useDangerousAction'
import { useAsyncList } from '@/composables/useAsyncList'
import { api, errorMessage } from '@/lib/api'
import { cleanParams, roleLabel } from '@/lib/records'

interface EnterpriseRobotItem {
  id: string
  vehicle_id: string
  name: string
  model?: string
  site_id: string
  site_name?: string
  online_state: string
  battery: number | null
  assigned_at?: string | null
}

interface EnterpriseMemberItem {
  id: string
  username: string
  email?: string | null
  display_name: string
  roles: string[]
  status: string
  robot_ids: string[]
  last_login_at?: string | null
}

interface EnterpriseRow {
  id: string
  code: string
  name: string
  status: 'ACTIVE' | 'SUSPENDED'
  email_domains: string[]
  contact_name?: string | null
  contact_email?: string | null
  contact_phone?: string | null
  max_robots: number
  max_users: number
  notes: string
  robot_count: number
  user_count: number
  active_user_count: number
  admin_count: number
  robots: EnterpriseRobotItem[]
  members?: EnterpriseMemberItem[]
  created_at?: string | null
}

interface FleetPoolItem {
  id: string
  vehicle_id: string
  name: string
  model?: string
  site_id: string
  site_name: string
  online_state: string
  battery: number | null
  enterprise_id: string | null
  enterprise_code: string | null
  enterprise_name: string | null
}

const router = useRouter()
const filters = reactive({ q: '', status: '' })
const { rows, loading, error, load } = useAsyncList<EnterpriseRow>(
  async () => (await api.get('/enterprises', { params: cleanParams(filters) })).data,
)

const fleetPool = ref<FleetPoolItem[]>([])
const notice = ref('')
const noticeTheme = ref<'ok' | 'error'>('ok')
const busy = ref(false)

type Mode = '' | 'create' | 'edit' | 'robots' | 'admin' | 'detail'
const mode = ref<Mode>('')
const target = ref<EnterpriseRow | null>(null)
const detailData = ref<EnterpriseRow | null>(null)
const robotSearch = ref('')

const form = reactive({
  code: '',
  name: '',
  email_domains_text: '',
  contact_name: '',
  contact_email: '',
  contact_phone: '',
  max_robots: 10,
  max_users: 50,
  notes: '',
  // robots allocation
  robot_ids: [] as string[],
  transfer_existing: false,
  reason: '',
  // create enterprise admin
  admin_email: '',
  admin_username: '',
  admin_display_name: '',
  admin_password: '',
  admin_department: '',
  admin_contact: '',
})

function say(msg: string, theme: 'ok' | 'error' = 'ok'): void {
  notice.value = msg
  noticeTheme.value = theme
}

async function loadFleetPool(): Promise<void> {
  try {
    fleetPool.value = (await api.get('/enterprises/fleet-pool')).data
  } catch {
    fleetPool.value = []
  }
}

const stats = computed(() => {
  const list = rows.value
  const total = list.length
  const active = list.filter((e) => e.status === 'ACTIVE').length
  const totalUsers = list.reduce((sum, e) => sum + e.user_count, 0)
  const assignedRobots = fleetPool.value.filter((r) => Boolean(r.enterprise_id)).length
  const freeRobots = fleetPool.value.filter((r) => !r.enterprise_id).length
  return { total, active, totalUsers, assignedRobots, freeRobots }
})

const filteredPool = computed(() => {
  const q = robotSearch.value.trim().toLowerCase()
  if (!q) return fleetPool.value
  return fleetPool.value.filter(
    (r) =>
      r.vehicle_id.toLowerCase().includes(q) ||
      (r.name || '').toLowerCase().includes(q) ||
      (r.enterprise_name || '').toLowerCase().includes(q),
  )
})

function parseDomains(raw: string): string[] {
  return raw
    .split(/[,，;\s]+/)
    .map((s) => s.trim().toLowerCase().replace(/^@+/, ''))
    .filter(Boolean)
}

async function openModal(next: Mode, row?: EnterpriseRow): Promise<void> {
  mode.value = next
  target.value = row || null
  detailData.value = null
  robotSearch.value = ''
  if (next === 'create') {
    form.code = ''
    form.name = ''
    form.email_domains_text = ''
    form.contact_name = ''
    form.contact_email = ''
    form.contact_phone = ''
    form.max_robots = 10
    form.max_users = 50
    form.notes = ''
  } else if (next === 'edit' && row) {
    form.code = row.code
    form.name = row.name
    form.email_domains_text = row.email_domains.join(', ')
    form.contact_name = row.contact_name || ''
    form.contact_email = row.contact_email || ''
    form.contact_phone = row.contact_phone || ''
    form.max_robots = row.max_robots
    form.max_users = row.max_users
    form.notes = row.notes || ''
  } else if (next === 'robots' && row) {
    await loadFleetPool()
    form.robot_ids = row.robots.map((r) => r.id)
    form.transfer_existing = false
    form.reason = ''
  } else if (next === 'admin' && row) {
    form.admin_email = row.email_domains.length ? `admin@${row.email_domains[0]}` : ''
    form.admin_username = ''
    form.admin_display_name = `${row.name}管理员`
    form.admin_password = ''
    form.admin_department = '运维管理'
    form.admin_contact = row.contact_phone || ''
  } else if (next === 'detail' && row) {
    try {
      detailData.value = (await api.get(`/enterprises/${row.id}`)).data
    } catch (reason) {
      say(errorMessage(reason), 'error')
      mode.value = ''
    }
  }
}

function closeModal(): void {
  mode.value = ''
  target.value = null
  detailData.value = null
}

function toggleRobot(robotId: string): void {
  form.robot_ids = form.robot_ids.includes(robotId)
    ? form.robot_ids.filter((id) => id !== robotId)
    : [...form.robot_ids, robotId]
}

async function toggleStatus(row: EnterpriseRow): Promise<void> {
  const nextStatus = row.status === 'ACTIVE' ? 'SUSPENDED' : 'ACTIVE'
  if (nextStatus === 'SUSPENDED') {
    const decision = await confirmDangerousAction({
      action: 'ENTERPRISE_SUSPEND',
      title: `确认停用企业「${row.name}」`,
      riskLevel: 'CRITICAL',
      label: `停用企业 ${row.name}`,
      targetName: `${row.name}（${row.code}）`,
      category: 'SYSTEM',
      consequences: [
        `该企业下全部 ${row.user_count} 个账号将立即无法登录，已登录会话、实时监控连接与视频流即时失效。`,
        '企业已分配车辆关系与历史审计数据保留，重新启用后可恢复访问。',
      ],
      confirmText: '确认停用企业',
      requireSafetyCheck: true,
      safetyCheckLabel: '我已确认需停用该企业并中断其下属全部会话',
    })
    if (!decision.confirmed) return
  }
  busy.value = true
  try {
    await api.post(`/enterprises/${row.id}/status`, {
      status: nextStatus,
      reason: nextStatus === 'SUSPENDED' ? '平台管理员停用企业' : '平台管理员启用企业',
    })
    say(nextStatus === 'SUSPENDED' ? `企业「${row.name}」已停用，下属会话已失效` : `企业「${row.name}」已启用`)
    await load()
  } catch (reason) {
    say(errorMessage(reason), 'error')
  } finally {
    busy.value = false
  }
}

async function submit(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    if (mode.value === 'create') {
      await api.post('/enterprises', {
        code: form.code.trim(),
        name: form.name.trim(),
        email_domains: parseDomains(form.email_domains_text),
        contact_name: form.contact_name.trim() || null,
        contact_email: form.contact_email.trim() || null,
        contact_phone: form.contact_phone.trim() || null,
        max_robots: Number(form.max_robots),
        max_users: Number(form.max_users),
        notes: form.notes.trim(),
      })
      say(`企业「${form.name.trim()}」已创建`)
    } else if (mode.value === 'edit' && target.value) {
      await api.patch(`/enterprises/${target.value.id}`, {
        name: form.name.trim(),
        email_domains: parseDomains(form.email_domains_text),
        contact_name: form.contact_name.trim() || null,
        contact_email: form.contact_email.trim() || null,
        contact_phone: form.contact_phone.trim() || null,
        max_robots: Number(form.max_robots),
        max_users: Number(form.max_users),
        notes: form.notes.trim(),
      })
      say(`企业「${form.name.trim()}」配置已更新`)
    } else if (mode.value === 'robots' && target.value) {
      await api.put(`/enterprises/${target.value.id}/robots`, {
        robot_ids: form.robot_ids,
        transfer_existing: form.transfer_existing,
        reason: form.reason.trim() || '平台管理员调整企业车辆分配',
      })
      say(`已更新「${target.value.name}」的车辆分配（共 ${form.robot_ids.length} 台）`)
    } else if (mode.value === 'admin' && target.value) {
      const { data } = await api.post(`/enterprises/${target.value.id}/admins`, {
        email: form.admin_email.trim(),
        username: form.admin_username.trim() || null,
        display_name: form.admin_display_name.trim(),
        password: form.admin_password,
        department_label: form.admin_department.trim() || null,
        contact: form.admin_contact.trim() || null,
      })
      say(`已为「${target.value.name}」开通企业管理员：${data.email}（首次登录需改密）`)
    }
    closeModal()
    await Promise.all([load(), loadFleetPool()])
  } catch (reason) {
    say(errorMessage(reason), 'error')
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await Promise.all([load(), loadFleetPool()])
})
</script>

<template>
  <PageHeader
    title="企业管理"
    description="配置客户企业、企业邮箱登录域名、车辆配额归属，并开通企业管理员账号。"
  >
    <button class="primary-button compact" type="button" data-testid="enterprise-create" @click="openModal('create')">
      新建企业
    </button>
  </PageHeader>

  <p v-if="notice" class="inline-notice" :data-theme="noticeTheme" role="status">{{ notice }}</p>

  <section class="ent-kpi-strip" data-testid="enterprise-kpi-strip">
    <div class="ent-kpi">
      <span>企业总数</span>
      <strong>{{ stats.total }}</strong>
    </div>
    <div class="ent-kpi">
      <span>启用中</span>
      <strong class="ok">{{ stats.active }}</strong>
    </div>
    <div class="ent-kpi">
      <span>已分配车辆</span>
      <strong class="accent">{{ stats.assignedRobots }} 台</strong>
    </div>
    <div class="ent-kpi">
      <span>空闲待分配车辆</span>
      <strong>{{ stats.freeRobots }} 台</strong>
    </div>
    <div class="ent-kpi">
      <span>企业账号总数</span>
      <strong>{{ stats.totalUsers }} 人</strong>
    </div>
  </section>

  <form class="filter-bar" @submit.prevent="load">
    <label>关键字<input v-model="filters.q" placeholder="企业名称 / 编码" /></label>
    <label>
      状态
      <select v-model="filters.status">
        <option value="">全部</option>
        <option value="ACTIVE">启用</option>
        <option value="SUSPENDED">已停用</option>
      </select>
    </label>
    <div class="filter-actions">
      <button class="secondary-button compact" type="submit">查询</button>
    </div>
  </form>

  <section class="panel data-panel">
    <DataTable
      :rows="rows"
      :loading="loading"
      :error="error"
      empty="暂无企业记录，点击右上角「新建企业」开始配置"
      :columns="[
        { key: 'name', label: '企业名称 / 编码' },
        { key: 'email_domains', label: '企业邮箱域名' },
        { key: 'robots_col', label: '车辆分配 / 配额' },
        { key: 'users_col', label: '账号 / 管理员' },
        { key: 'contact', label: '联系人' },
        { key: 'status', label: '状态' },
        { key: 'actions', label: '操作' },
      ]"
      @retry="load"
    >
      <template #name="{ row }">
        <div class="ent-name-cell">
          <strong>{{ (row as EnterpriseRow).name }}</strong>
          <code class="mini-code">{{ (row as EnterpriseRow).code }}</code>
        </div>
      </template>
      <template #email_domains="{ row }">
        <div v-if="(row as EnterpriseRow).email_domains.length" class="tag-wrap">
          <span v-for="dom in (row as EnterpriseRow).email_domains" :key="dom" class="domain-tag">@{{ dom }}</span>
        </div>
        <span v-else class="muted-text">不限域名</span>
      </template>
      <template #robots_col="{ row }">
        <div class="quota-cell">
          <strong>{{ (row as EnterpriseRow).robot_count }} / {{ (row as EnterpriseRow).max_robots }} 台</strong>
          <div v-if="(row as EnterpriseRow).robots.length" class="tag-wrap">
            <span v-for="r in (row as EnterpriseRow).robots.slice(0, 4)" :key="r.id" class="robot-chip">
              {{ r.vehicle_id }}
            </span>
            <span v-if="(row as EnterpriseRow).robots.length > 4" class="muted-text">
              +{{ (row as EnterpriseRow).robots.length - 4 }}
            </span>
          </div>
          <span v-else class="muted-text">未分配车辆</span>
        </div>
      </template>
      <template #users_col="{ row }">
        <div class="quota-cell">
          <strong>{{ (row as EnterpriseRow).user_count }} / {{ (row as EnterpriseRow).max_users }} 人</strong>
          <span class="muted-text">企业管理员 {{ (row as EnterpriseRow).admin_count }} 人</span>
        </div>
      </template>
      <template #contact="{ row }">
        <div class="quota-cell">
          <span>{{ (row as EnterpriseRow).contact_name || '—' }}</span>
          <small v-if="(row as EnterpriseRow).contact_phone" class="muted-text">
            {{ (row as EnterpriseRow).contact_phone }}
          </small>
        </div>
      </template>
      <template #status="{ value }"><StateChip :value="String(value)" /></template>
      <template #actions="{ row }">
        <div class="table-actions">
          <button
            type="button"
            class="action-primary"
            :data-testid="`ent-robots-${(row as EnterpriseRow).code}`"
            @click="openModal('robots', row as EnterpriseRow)"
          >
            分配车辆
          </button>
          <button
            type="button"
            :data-testid="`ent-admin-${(row as EnterpriseRow).code}`"
            @click="openModal('admin', row as EnterpriseRow)"
          >
            开通管理员
          </button>
          <button type="button" @click="openModal('detail', row as EnterpriseRow)">详情</button>
          <button type="button" @click="openModal('edit', row as EnterpriseRow)">编辑</button>
          <button type="button" @click="toggleStatus(row as EnterpriseRow)">
            {{ (row as EnterpriseRow).status === 'ACTIVE' ? '停用' : '启用' }}
          </button>
        </div>
      </template>
    </DataTable>
  </section>

  <!-- 抽屉弹窗 -->
  <div v-if="mode" class="drawer-shade" @click.self="closeModal">
    <form
      v-if="mode !== 'detail'"
      class="drawer-card user-form"
      :class="{ 'ent-drawer-wide': mode === 'robots' }"
      data-testid="enterprise-drawer"
      @submit.prevent="submit"
    >
      <button type="button" class="modal-close" aria-label="关闭" @click="closeModal">×</button>

      <!-- 新建 / 编辑企业 -->
      <template v-if="mode === 'create' || mode === 'edit'">
        <h2>{{ mode === 'create' ? '新建企业' : `编辑企业 · ${target?.name}` }}</h2>
        <label v-if="mode === 'create'">
          企业编码
          <input
            v-model="form.code"
            required
            pattern="[A-Za-z0-9_\-]{2,64}"
            placeholder="例如 CUST_SH_01"
            autocomplete="off"
          />
          <span class="form-hint">2–64 位字母、数字、下划线或短横线，创建后不可修改</span>
        </label>
        <label>
          企业名称
          <input v-model="form.name" required maxlength="128" placeholder="例如 上海某某能源园区" />
        </label>
        <label>
          允许登录的企业邮箱域名（选填）
          <input v-model="form.email_domains_text" placeholder="例如 company.com, sub.company.com" />
          <span class="form-hint">多个域名用逗号分隔；填写后仅允许该域名后缀的企业邮箱注册与登录</span>
        </label>
        <div class="two-col-fields">
          <label>
            车辆配额（台）
            <input v-model.number="form.max_robots" type="number" min="0" max="5000" required />
          </label>
          <label>
            账号配额（人）
            <input v-model.number="form.max_users" type="number" min="0" max="10000" required />
          </label>
        </div>
        <div class="two-col-fields">
          <label>
            联系人
            <input v-model="form.contact_name" maxlength="64" placeholder="姓名" />
          </label>
          <label>
            联系电话
            <input v-model="form.contact_phone" maxlength="64" placeholder="手机号/座机" />
          </label>
        </div>
        <label>
          联系邮箱
          <input v-model="form.contact_email" type="email" maxlength="128" placeholder="contact@company.com" />
        </label>
        <label>
          备注
          <input v-model="form.notes" maxlength="500" placeholder="选填" />
        </label>
      </template>

      <!-- 分配车辆 -->
      <template v-else-if="mode === 'robots' && target">
        <h2>分配车辆 · {{ target.name }}</h2>
        <p class="form-hint">
          已选 <b>{{ form.robot_ids.length }}</b> / 配额 <b>{{ target.max_robots }}</b> 台。
          一台车同一时刻仅归属一家企业；收回车辆时，原企业下属账号对该车的权限与活跃会话会立即失效。
        </p>
        <div class="pool-toolbar">
          <input v-model="robotSearch" placeholder="按车号、名称或当前归属企业筛选…" class="pool-search" />
          <label class="transfer-toggle">
            <input v-model="form.transfer_existing" type="checkbox" />
            允许从原企业移交已占用车辆
          </label>
        </div>
        <div class="fleet-pool-list" data-testid="enterprise-robot-pool">
          <label
            v-for="r in filteredPool"
            :key="r.id"
            class="pool-item"
            :class="{
              selected: form.robot_ids.includes(r.id),
              occupied: Boolean(r.enterprise_id && r.enterprise_id !== target.id),
            }"
          >
            <input
              type="checkbox"
              :checked="form.robot_ids.includes(r.id)"
              :disabled="Boolean(r.enterprise_id && r.enterprise_id !== target.id && !form.transfer_existing)"
              @change="toggleRobot(r.id)"
            />
            <div class="pool-info">
              <strong>{{ r.vehicle_id }}</strong>
              <span>{{ r.name }}</span>
              <small v-if="r.site_name" class="muted-text">{{ r.site_name }}</small>
            </div>
            <div class="pool-right">
              <StateChip :value="r.online_state" />
              <span v-if="r.enterprise_id === target.id" class="owner-pill is-self">本企业</span>
              <span v-else-if="r.enterprise_id" class="owner-pill is-other">已属：{{ r.enterprise_name }}</span>
              <span v-else class="owner-pill is-free">空闲</span>
            </div>
          </label>
          <div v-if="!filteredPool.length" class="empty-tip">暂无可分配车辆</div>
        </div>
        <label>
          变更说明（写入审计）
          <input v-model="form.reason" maxlength="500" placeholder="例如：交付 2 台消防机器人给客户园区" />
        </label>
      </template>

      <!-- 开通企业管理员 -->
      <template v-else-if="mode === 'admin' && target">
        <h2>开通企业管理员 · {{ target.name }}</h2>
        <p class="form-hint">
          该账号使用企业邮箱登录，仅可查看与操作「{{ target.name }}」名下已分配的 {{ target.robot_count }} 台车辆，并可在「人员与权限」中下发本企业下属用户。
        </p>
        <label>
          企业邮箱（用于登录）
          <input
            v-model="form.admin_email"
            type="email"
            required
            maxlength="128"
            placeholder="admin@company.com"
            autocomplete="off"
          />
          <span v-if="target.email_domains.length" class="form-hint">
            允许域名：{{ target.email_domains.map((d) => `@${d}`).join('、') }}
          </span>
        </label>
        <label>
          姓名 / 显示名称
          <input v-model="form.admin_display_name" required maxlength="128" />
        </label>
        <label>
          登录短账号（选填，留空默认使用企业邮箱）
          <input v-model="form.admin_username" maxlength="64" placeholder="选填，如 cust_admin" autocomplete="off" />
        </label>
        <label>
          初始密码
          <input
            v-model="form.admin_password"
            type="password"
            minlength="8"
            required
            autocomplete="new-password"
          />
          <span class="form-hint">至少 8 位，含大写、小写、数字、符号中的三类；首次登录强制改密</span>
        </label>
        <div class="two-col-fields">
          <label>
            部门
            <input v-model="form.admin_department" maxlength="128" />
          </label>
          <label>
            联系方式
            <input v-model="form.admin_contact" maxlength="128" />
          </label>
        </div>
      </template>

      <div class="drawer-actions">
        <button type="button" class="secondary-button compact" @click="closeModal">取消</button>
        <button class="primary-button compact" type="submit" :disabled="busy" data-testid="enterprise-submit">
          {{ busy ? '提交中…' : '保存' }}
        </button>
      </div>
    </form>

    <!-- 企业详情抽屉 -->
    <div v-else-if="detailData" class="drawer-card ent-drawer-wide" data-testid="enterprise-detail-drawer">
      <button type="button" class="modal-close" aria-label="关闭" @click="closeModal">×</button>
      <div class="detail-head">
        <h2>{{ detailData.name }}</h2>
        <code class="mini-code">{{ detailData.code }}</code>
        <StateChip :value="detailData.status" />
      </div>
      <dl class="detail-grid">
        <dt>企业邮箱域名</dt>
        <dd>{{ detailData.email_domains.length ? detailData.email_domains.map((d) => `@${d}`).join('、') : '不限' }}</dd>
        <dt>车辆配额</dt>
        <dd>{{ detailData.robot_count }} / {{ detailData.max_robots }} 台</dd>
        <dt>账号配额</dt>
        <dd>{{ detailData.user_count }} / {{ detailData.max_users }} 人（企业管理员 {{ detailData.admin_count }} 人）</dd>
        <dt>联系人</dt>
        <dd>{{ [detailData.contact_name, detailData.contact_phone, detailData.contact_email].filter(Boolean).join(' · ') || '—' }}</dd>
        <dt v-if="detailData.notes">备注</dt>
        <dd v-if="detailData.notes">{{ detailData.notes }}</dd>
      </dl>

      <h3 class="sub-sec-title">已分配车辆（{{ detailData.robots.length }} 台）</h3>
      <div v-if="!detailData.robots.length" class="empty-tip">暂未分配车辆</div>
      <table v-else class="mini-table">
        <thead>
          <tr>
            <th>车号</th>
            <th>名称</th>
            <th>场地</th>
            <th>状态</th>
            <th>电量</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in detailData.robots" :key="r.id">
            <td><strong>{{ r.vehicle_id }}</strong></td>
            <td>{{ r.name }}</td>
            <td>{{ r.site_name || '—' }}</td>
            <td><StateChip :value="r.online_state" /></td>
            <td>{{ r.battery !== null ? `${r.battery}%` : '—' }}</td>
          </tr>
        </tbody>
      </table>

      <div class="sub-sec-head">
        <h3 class="sub-sec-title">企业成员（{{ detailData.members?.length ?? 0 }} 人）</h3>
        <button
          type="button"
          class="secondary-button compact"
          @click="router.push({ path: '/users', query: { enterprise_id: detailData.id } })"
        >
          去人员管理
        </button>
      </div>
      <div v-if="!detailData.members?.length" class="empty-tip">暂未开通账号</div>
      <table v-else class="mini-table">
        <thead>
          <tr>
            <th>姓名</th>
            <th>企业邮箱 / 账号</th>
            <th>角色</th>
            <th>可见车辆</th>
            <th>状态</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in detailData.members" :key="m.id">
            <td><strong>{{ m.display_name }}</strong></td>
            <td>{{ m.email || m.username }}</td>
            <td>{{ m.roles.map(roleLabel).join('、') }}</td>
            <td>{{ m.robot_ids.length }} 台</td>
            <td><StateChip :value="m.status" /></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.ent-kpi-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.ent-kpi {
  background: #fff;
  border: 1px solid #dee6f2;
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.ent-kpi span {
  font-size: 12px;
  color: #5f6f89;
}
.ent-kpi strong {
  font-size: 20px;
  font-weight: 700;
  color: #1f3254;
}
.ent-kpi strong.ok {
  color: #059669;
}
.ent-kpi strong.accent {
  color: #146cff;
}
.ent-name-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.quota-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.tag-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.domain-tag {
  font-size: 11.5px;
  color: #1d4ed8;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 5px;
  padding: 1px 6px;
}
.robot-chip {
  font-size: 11px;
  font-weight: 600;
  color: #0f172a;
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  padding: 0 6px;
}
.mini-code {
  width: fit-content;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
  color: #64748b;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  padding: 0 5px;
}
.muted-text {
  color: #64748b;
  font-size: 12px;
}
.action-primary {
  background: #146cff !important;
  color: #fff !important;
  border-color: #146cff !important;
}
.ent-drawer-wide {
  width: min(760px, 94vw) !important;
  max-height: 90vh;
  overflow-y: auto;
}
.two-col-fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.pool-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 10px;
}
.pool-search {
  flex: 1 1 220px;
  height: 32px;
  border: 1px solid #cbd5e1;
  border-radius: 7px;
  padding: 0 10px;
  font-size: 13px;
}
.transfer-toggle {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: #b45309;
  cursor: pointer;
}
.fleet-pool-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 360px;
  overflow-y: auto;
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  padding: 8px;
  background: #f8fafc;
  margin-bottom: 10px;
}
.pool-item {
  display: flex !important;
  flex-direction: row !important;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 7px;
  border: 1px solid #e2e8f0;
  background: #fff;
  cursor: pointer;
}
.pool-item.selected {
  border-color: #146cff;
  background: #eff6ff;
}
.pool-item.occupied:not(.selected) {
  opacity: 0.78;
}
.pool-info {
  flex: 1 1 auto;
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
}
.pool-right {
  display: flex;
  align-items: center;
  gap: 6px;
}
.owner-pill {
  font-size: 11px;
  font-weight: 600;
  border-radius: 999px;
  padding: 1px 8px;
}
.owner-pill.is-self {
  background: #dbeafe;
  color: #1d4ed8;
}
.owner-pill.is-other {
  background: #fef3c7;
  color: #92400e;
}
.owner-pill.is-free {
  background: #ecfdf5;
  color: #065f46;
}
.detail-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.detail-head h2 {
  margin: 0;
}
.sub-sec-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 16px;
}
.sub-sec-title {
  margin: 14px 0 8px;
  font-size: 14px;
  color: #1e293b;
}
.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.mini-table th,
.mini-table td {
  padding: 7px 9px;
  text-align: left;
  border-bottom: 1px solid #edf2f7;
}
.mini-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 700;
}
.empty-tip {
  padding: 18px;
  text-align: center;
  color: #64748b;
  font-size: 12.5px;
}
</style>
