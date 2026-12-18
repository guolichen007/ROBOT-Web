<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import DataTable from '@/components/DataTable.vue'
import PageHeader from '@/components/PageHeader.vue'
import StateChip from '@/components/StateChip.vue'
import { useAsyncList } from '@/composables/useAsyncList'
import { confirmDangerousAction } from '@/composables/useDangerousAction'
import { api, errorMessage } from '@/lib/api'
import { canExport, cleanParams, exportCsv } from '@/lib/records'
import {
  alarmStateLabel,
  detailFieldLabel,
  formatAuditActionParts,
  resourceTypeLabel,
  stateChipLabel,
  taskStateLabel,
  taskTypeLabel,
} from '@/lib/ui-labels'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'

type Kind = 'operations' | 'audit' | 'archives' | 'tasks' | 'plan-previews' | 'alarms'

interface OperationsSummary {
  window_hours: number
  total_24h: number
  ui_clicks_24h: number
  control_actions_24h: number
  auth_events_24h: number
  denied_24h: number
  dangerous_24h?: number
  critical_24h?: number
  cancelled_dangerous_24h?: number
  active_users_24h: number
  top_actions: Array<{ action: string; count: number }>
}

interface ArchivePolicy {
  hot_days: number
  archive_retention_days: number
  auto_compress_enabled: boolean
  compress_level: number
}

interface ArchiveStats {
  hot_db_count: number
  total_archives: number
  total_records_archived: number
  total_dangerous_archived: number
  total_raw_bytes: number
  total_compressed_bytes: number
  saved_percent: number
}

interface ArchiveItem {
  archive_id: string
  filename: string
  created_at: string
  created_by: string
  note?: string
  period_start: string | null
  period_end: string | null
  record_count: number
  dangerous_count: number
  raw_bytes: number
  compressed_bytes: number
  saved_percent: number
  sha256: string
  retention_days: number
  expires_at: string
  purged_hot_count?: number
  file_exists?: boolean
  is_expired?: boolean
}

interface ArchivePreviewResponse {
  archive: ArchiveItem
  integrity_ok: boolean
  actual_sha256: string
  total_scanned: number
  returned_count: number
  records: Array<Record<string, any>>
}

const auth = useAuthStore()
const monitor = useMonitorStore()
const route = useRoute()
const tabs = computed(() =>
  (
    [
      { id: 'operations', label: '用户点击与危险操作日志', permission: 'audit.read' },
      { id: 'archives', label: '压缩归档与留存管理', permission: 'audit.read' },
      { id: 'audit', label: '完整系统审计', permission: 'audit.read' },
      { id: 'tasks', label: '任务记录', permission: 'robot.read' },
      { id: 'plan-previews', label: '计划预演', permission: 'robot.read' },
      { id: 'alarms', label: '告警记录', permission: 'alarm.read' },
    ] as Array<{ id: Kind; label: string; permission: string }>
  ).filter((tab) => auth.can(tab.permission)),
)

const kind = ref<Kind>(auth.can('audit.read') ? 'operations' : 'tasks')
const filters = reactive({
  robot_id: '',
  user_id: '',
  action: '',
  risk_level: '',
  dangerous_only: false,
  state: '',
  status: '',
  start: '',
  end: '',
})
const users = ref<Array<{ id: string; display_name: string; username: string }>>([])
const summary = ref<OperationsSummary | null>(null)
const detail = ref<Record<string, any> | null>(null)
const notice = ref('')
const noticeTheme = ref<'ok' | 'error'>('ok')
const exportAllowed = computed(() => kind.value !== 'archives' && canExport(auth.user?.permissions, kind.value))
const canManageArchives = computed(() => auth.can('settings.manage') || auth.can('user.manage'))

// Compressed Archives state
const archiveLoading = ref(false)
const archiveBusy = ref(false)
const archivePolicy = reactive<ArchivePolicy>({
  hot_days: 30,
  archive_retention_days: 180,
  auto_compress_enabled: true,
  compress_level: 6,
})
const archiveStats = ref<ArchiveStats | null>(null)
const archives = ref<ArchiveItem[]>([])
const compressForm = reactive({
  older_than_days: 0,
  note: '',
  purge_hot: false,
})
const archivePreview = ref<ArchivePreviewResponse | null>(null)
const archivePreviewFilter = reactive({ q: '', dangerous_only: false })

const QUICK_ACTION_FILTERS: Array<{
  label: string
  action?: string
  dangerousOnly?: boolean
  riskLevel?: string
}> = [
  { label: '全部操作', action: '', dangerousOnly: false, riskLevel: '' },
  { label: '仅高危与危险操作', action: '', dangerousOnly: true, riskLevel: '' },
  { label: '仅最高危', action: '', dangerousOnly: false, riskLevel: 'CRITICAL' },
  { label: '前端按钮点击', action: 'UI_CLICK_', dangerousOnly: false, riskLevel: '' },
  { label: '控车 / 急停 / 机构', action: 'STOP', dangerousOnly: false, riskLevel: '' },
  { label: '权限与账号变更', action: 'USER_', dangerousOnly: false, riskLevel: '' },
  { label: '登录 / 登出', action: 'AUTH_', dangerousOnly: false, riskLevel: '' },
]

const { rows, loading, error, load } = useAsyncList<Record<string, any>>(async () => {
  if (kind.value === 'archives') return []
  const params = cleanParams({
    ...filters,
    dangerous_only: filters.dangerous_only ? 'true' : '',
    limit: 1000,
  })
  return (await api.get(`/history/${kind.value}`, { params })).data
})

const columns = computed(() => {
  switch (kind.value) {
    case 'tasks':
      return [
        { key: 'created_at', label: '时间' },
        { key: 'task_code', label: '任务编号' },
        { key: 'robot_vehicle_id', label: '车辆' },
        { key: 'type', label: '类型' },
        { key: 'status', label: '状态' },
        { key: 'created_by_name', label: '创建人' },
        { key: 'actions', label: '操作' },
      ]
    case 'plan-previews':
      return [
        { key: 'scheduled_for', label: '预演时间' },
        { key: 'plan_name', label: '计划' },
        { key: 'robot_vehicle_id', label: '车辆' },
        { key: 'state', label: '状态' },
        { key: 'reason_code', label: '说明' },
        { key: 'created_at', label: '记录时间' },
      ]
    case 'alarms':
      return [
        { key: 'last_seen_at', label: '最后出现' },
        { key: 'event_code', label: '事件编号' },
        { key: 'robot_vehicle_id', label: '车辆' },
        { key: 'location_state', label: '位置' },
        { key: 'severity', label: '严重度' },
        { key: 'state', label: '状态' },
        { key: 'ack_by_name', label: '确认人' },
        { key: 'actions', label: '操作' },
      ]
    default:
      return [
        { key: 'created_at', label: '时间' },
        { key: 'user_name', label: '操作人员' },
        { key: 'risk_level', label: '风险等级' },
        { key: 'action', label: '动作 / 点击按钮' },
        { key: 'confirmation_state', label: '二次确认' },
        { key: 'robot_vehicle_id', label: '目标车辆' },
        { key: 'ip', label: '来源 IP' },
        { key: 'result', label: '结果' },
        { key: 'actions', label: '操作' },
      ]
  }
})

function say(msg: string, theme: 'ok' | 'error' = 'ok'): void {
  notice.value = msg
  noticeTheme.value = theme
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function actionParts(raw: string, row?: Record<string, any>): { title: string; code: string } {
  const btn = row?.button_label || row?.after_json?.label || ''
  return formatAuditActionParts(raw, btn ? String(btn) : '')
}

function formatDetailValue(key: string, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (key === 'risk_level') return riskLabel(String(value))
  if (key === 'confirmation_state') return confirmStateLabel(String(value))
  if (key === 'result' || key === 'status' || key === 'state') return stateChipLabel(String(value))
  if (key === 'resource_type') return resourceTypeLabel(String(value))
  if (key === 'is_dangerous') return value ? '是（高危/危险）' : '否'
  if (key === 'action') {
    const p = formatAuditActionParts(String(value), '')
    return p.title !== p.code ? `${p.title} (${p.code})` : p.code
  }
  if (typeof value === 'object') return JSON.stringify(value, null, 2)
  return String(value)
}

function riskLabel(level: string): string {
  return (
    {
      CRITICAL: '高危',
      DANGEROUS: '危险',
      WARNING: '警示',
      INFO: '常规',
    }[String(level || 'INFO').toUpperCase()] || '常规'
  )
}

function confirmStateLabel(state: string): string {
  return (
    {
      CONFIRMED: '已二次确认',
      CANCELLED: '弹窗取消',
      BLOCKED: '已拦截',
      PROMPTED: '已提示',
      NONE: '—',
    }[String(state || 'NONE').toUpperCase()] || '—'
  )
}

async function loadSummary(): Promise<void> {
  if (!auth.can('audit.read')) return
  try {
    summary.value = (await api.get('/history/operations/summary')).data
  } catch {
    summary.value = null
  }
}

async function loadArchives(): Promise<void> {
  if (!auth.can('audit.read')) return
  archiveLoading.value = true
  try {
    const { data } = await api.get('/history/audit-archives')
    archiveStats.value = data.stats
    archives.value = data.archives || []
    if (data.policy) {
      archivePolicy.hot_days = data.policy.hot_days
      archivePolicy.archive_retention_days = data.policy.archive_retention_days
      archivePolicy.auto_compress_enabled = data.policy.auto_compress_enabled
      archivePolicy.compress_level = data.policy.compress_level
    }
  } catch (reason) {
    say(errorMessage(reason), 'error')
  } finally {
    archiveLoading.value = false
  }
}

async function switchTab(next: Kind): Promise<void> {
  kind.value = next
  detail.value = null
  notice.value = ''
  if (next === 'archives') {
    await loadArchives()
  } else {
    await load()
  }
}

function isQuickActive(qf: (typeof QUICK_ACTION_FILTERS)[number]): boolean {
  return (
    filters.action === (qf.action || '') &&
    filters.dangerous_only === Boolean(qf.dangerousOnly) &&
    filters.risk_level === (qf.riskLevel || '')
  )
}

async function pickQuickFilter(qf: (typeof QUICK_ACTION_FILTERS)[number]): Promise<void> {
  filters.action = qf.action || ''
  filters.dangerous_only = Boolean(qf.dangerousOnly)
  filters.risk_level = qf.riskLevel || ''
  await load()
}

async function doExport(): Promise<void> {
  notice.value = ''
  try {
    await exportCsv(kind.value, {
      ...filters,
      dangerous_only: filters.dangerous_only ? 'true' : '',
      status: filters.status,
      state: filters.state,
    })
  } catch (reason) {
    say(errorMessage(reason), 'error')
  }
}

async function savePolicy(): Promise<void> {
  if (archiveBusy.value) return
  archiveBusy.value = true
  try {
    await api.put('/history/audit-archives/policy', {
      hot_days: Number(archivePolicy.hot_days),
      archive_retention_days: Number(archivePolicy.archive_retention_days),
      auto_compress_enabled: Boolean(archivePolicy.auto_compress_enabled),
      compress_level: Number(archivePolicy.compress_level),
    })
    say('日志热库与压缩留存策略已保存并写入审计')
    await loadArchives()
  } catch (reason) {
    say(errorMessage(reason), 'error')
  } finally {
    archiveBusy.value = false
  }
}

async function triggerCompress(): Promise<void> {
  if (archiveBusy.value) return
  if (compressForm.purge_hot) {
    const decision = await confirmDangerousAction({
      action: 'AUDIT_ARCHIVE_COMPRESS_PURGE',
      title: '确认压缩归档并清理热库旧日志',
      riskLevel: 'DANGEROUS',
      label: '压缩并释放热库空间',
      targetName: `超过 ${compressForm.older_than_days} 天的操作审计`,
      category: 'SYSTEM',
      consequences: [
        '系统将先生成 .jsonl.gz 压缩包并完成 SHA256 与行数双重校验。',
        '校验通过后，将从热数据库删除已归档的旧日志以释放空间（仍可通过本页「在线解压检索」随时排查）。',
      ],
      confirmText: '确认压缩并清理热库',
      requireSafetyCheck: true,
      safetyCheckLabel: '我已确认保留压缩归档用于后续故障追溯',
    })
    if (!decision.confirmed) return
  }

  archiveBusy.value = true
  try {
    const { data } = await api.post('/history/audit-archives/compress', {
      older_than_days: Number(compressForm.older_than_days) || null,
      note: compressForm.note.trim(),
      purge_hot: Boolean(compressForm.purge_hot && Number(compressForm.older_than_days) >= 1),
    })
    if (!data.created) {
      say('当前条件下没有可压缩的审计记录', 'error')
    } else {
      const a = data.archive as ArchiveItem
      say(
        `压缩归档完成：${a.filename}（${a.record_count} 条，含 ${a.dangerous_count} 条高危，压缩节省 ${a.saved_percent}%）`,
      )
      compressForm.note = ''
      compressForm.purge_hot = false
      await Promise.all([loadArchives(), loadSummary()])
    }
  } catch (reason) {
    say(errorMessage(reason), 'error')
  } finally {
    archiveBusy.value = false
  }
}

async function openArchivePreview(archiveId: string): Promise<void> {
  try {
    const params = cleanParams({
      q: archivePreviewFilter.q,
      dangerous_only: archivePreviewFilter.dangerous_only ? 'true' : '',
      limit: 200,
    })
    archivePreview.value = (await api.get(`/history/audit-archives/${archiveId}/preview`, { params })).data
  } catch (reason) {
    say(errorMessage(reason), 'error')
  }
}

async function downloadArchive(item: ArchiveItem): Promise<void> {
  try {
    const response = await api.get(`/history/audit-archives/${item.archive_id}/download`, {
      responseType: 'blob',
    })
    const url = URL.createObjectURL(response.data)
    const link = document.createElement('a')
    link.href = url
    link.download = item.filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
    say(`已下载取证归档包 ${item.filename}`)
  } catch (reason) {
    say(errorMessage(reason), 'error')
  }
}

async function purgeExpired(): Promise<void> {
  const decision = await confirmDangerousAction({
    action: 'AUDIT_ARCHIVE_PURGE_EXPIRED',
    title: '确认清理已过期压缩归档包',
    riskLevel: 'DANGEROUS',
    label: '清理过期压缩归档',
    targetName: '超出留存期的 .jsonl.gz 归档',
    category: 'SYSTEM',
    consequences: [
      '仅删除已超过留存截止日期的压缩归档包，未过期取证归档不受影响。',
      '删除后不可恢复，建议清理前确认无需保留超期历史。',
    ],
    confirmText: '确认清理过期归档',
  })
  if (!decision.confirmed) return
  archiveBusy.value = true
  try {
    const { data } = await api.post('/history/audit-archives/purge-expired')
    say(`已清理 ${data.removed_count} 份过期归档，释放 ${formatBytes(data.freed_bytes)}`)
    await loadArchives()
  } catch (reason) {
    say(errorMessage(reason), 'error')
  } finally {
    archiveBusy.value = false
  }
}

onMounted(async () => {
  if (typeof route.query.user_id === 'string' && route.query.user_id) {
    filters.user_id = route.query.user_id
  }
  if (!monitor.snapshot.robots.length) await monitor.loadSnapshot().catch(() => undefined)
  if (auth.can('user.manage')) {
    users.value = (await api.get('/admin/users').catch(() => ({ data: [] }))).data
  }
  await Promise.all([load(), loadSummary(), loadArchives()])
})
</script>

<template>
  <PageHeader
    eyebrow="操作日志 · 危险操作取证 · 压缩留存中心"
    title="用户操作日志与压缩归档审计"
    description="全量记录操作员与管理员的按钮点击、危险操作二次确认/拦截取消、权限变更与故障追溯日志，支持 gzip 压缩归档与 SHA256 完整性校验留存。"
    ><button
      v-if="exportAllowed"
      class="secondary-button compact"
      type="button"
      data-testid="records-export"
      @click="doExport"
    >
      导出 CSV
    </button></PageHeader
  >

  <section v-if="summary" class="audit-kpi-strip" data-testid="audit-kpi-strip">
    <div class="audit-kpi-card">
      <span>24h 操作总数</span>
      <strong>{{ summary.total_24h }}</strong>
    </div>
    <div class="audit-kpi-card is-danger-card">
      <span>24h 危险/高危操作</span>
      <strong class="danger">{{ summary.dangerous_24h ?? 0 }}</strong>
      <small>其中弹窗取消拦截 {{ summary.cancelled_dangerous_24h ?? 0 }} 次</small>
    </div>
    <div class="audit-kpi-card">
      <span>前端按钮点击日志</span>
      <strong class="accent">{{ summary.ui_clicks_24h }}</strong>
    </div>
    <div class="audit-kpi-card">
      <span>控车 / 机构动作</span>
      <strong>{{ summary.control_actions_24h }}</strong>
    </div>
    <div class="audit-kpi-card">
      <span>账号 / 权限变更</span>
      <strong>{{ summary.auth_events_24h }}</strong>
    </div>
    <div class="audit-kpi-card">
      <span>压缩归档留存</span>
      <strong class="ok">{{ archiveStats?.total_archives ?? 0 }} 份</strong>
      <small v-if="archiveStats">平均压缩节省 {{ archiveStats.saved_percent }}%</small>
    </div>
  </section>

  <nav class="tabs" role="tablist">
    <button
      v-for="tab in tabs"
      :key="tab.id"
      type="button"
      role="tab"
      :aria-selected="kind === tab.id"
      :class="{ active: kind === tab.id }"
      :data-testid="`records-tab-${tab.id}`"
      @click="switchTab(tab.id)"
    >
      {{ tab.label }}
    </button>
  </nav>

  <p v-if="notice" class="inline-notice" :data-theme="noticeTheme">{{ notice }}</p>

  <!-- 压缩归档与留存管理页签 -->
  <section v-if="kind === 'archives'" class="archive-workspace" data-testid="audit-archives-panel">
    <div class="archive-top-grid">
      <div class="archive-card">
        <header class="archive-card-head">
          <h3>压缩留存策略（热库 + GZIP 冷归档）</h3>
          <span class="archive-badge">SHA256 完整性校验</span>
        </header>
        <div class="policy-form-grid">
          <label>
            热库在线保留（天）
            <input v-model.number="archivePolicy.hot_days" type="number" min="1" max="365" />
          </label>
          <label>
            压缩归档留存周期（天）
            <input v-model.number="archivePolicy.archive_retention_days" type="number" min="7" max="3650" />
          </label>
          <label>
            GZIP 压缩级别（1–9）
            <input v-model.number="archivePolicy.compress_level" type="number" min="1" max="9" />
          </label>
          <label class="checkbox-inline">
            <input v-model="archivePolicy.auto_compress_enabled" type="checkbox" />
            启用自动压缩留存标记
          </label>
        </div>
        <div class="archive-actions-row">
          <span class="archive-meta">
            当前热库 {{ archiveStats?.hot_db_count ?? 0 }} 条 · 已压缩
            {{ archiveStats?.total_records_archived ?? 0 }} 条（原始
            {{ formatBytes(archiveStats?.total_raw_bytes ?? 0) }} → 压缩后
            {{ formatBytes(archiveStats?.total_compressed_bytes ?? 0) }}）
          </span>
          <button
            v-if="auth.can('settings.manage')"
            type="button"
            class="secondary-button compact"
            :disabled="archiveBusy"
            data-testid="archive-save-policy"
            @click="savePolicy"
          >
            保存留存策略
          </button>
        </div>
      </div>

      <div class="archive-card">
        <header class="archive-card-head">
          <h3>立即打包压缩取证归档 (.jsonl.gz)</h3>
          <button
            v-if="auth.can('settings.manage')"
            type="button"
            class="mini-danger-btn"
            :disabled="archiveBusy"
            data-testid="archive-purge-expired"
            @click="purgeExpired"
          >
            清理已过期归档
          </button>
        </header>
        <div class="policy-form-grid">
          <label>
            归档范围（0 = 全部当前日志，N = N 天前）
            <input v-model.number="compressForm.older_than_days" type="number" min="0" max="3650" />
          </label>
          <label>
            归档备注（如：R002 故障排查快照）
            <input v-model="compressForm.note" type="text" placeholder="选填，便于事后检索" />
          </label>
        </div>
        <div class="archive-actions-row">
          <label class="checkbox-inline" :title="compressForm.older_than_days < 1 ? '仅归档 >=1 天前历史时允许清理热库' : ''">
            <input
              v-model="compressForm.purge_hot"
              type="checkbox"
              :disabled="compressForm.older_than_days < 1"
            />
            压缩校验无误后释放热库旧记录（仅 N ≥ 1 天可用）
          </label>
          <button
            v-if="canManageArchives"
            type="button"
            class="primary-button compact"
            :disabled="archiveBusy"
            data-testid="archive-compress-now"
            @click="triggerCompress"
          >
            {{ archiveBusy ? '压缩打包中…' : '立即压缩归档' }}
          </button>
        </div>
      </div>
    </div>

    <section class="panel data-panel">
      <div v-if="archiveLoading" class="archive-empty">正在读取压缩归档清单…</div>
      <div v-else-if="!archives.length" class="archive-empty">
        暂无压缩归档包，点击上方「立即压缩归档」即可生成经过 SHA256 校验的 .jsonl.gz 取证压缩包。
      </div>
      <table v-else class="archive-table" data-testid="archive-list-table">
        <thead>
          <tr>
            <th>归档文件 (.jsonl.gz)</th>
            <th>覆盖时间段</th>
            <th>记录数 / 高危数</th>
            <th>压缩前 → 压缩后</th>
            <th>留存到期</th>
            <th>SHA256 摘要</th>
            <th>取证操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in archives" :key="item.archive_id">
            <td>
              <strong>{{ item.filename }}</strong>
              <div class="archive-sub">{{ item.created_by }} · {{ item.note || '常规归档' }}</div>
            </td>
            <td class="mono-cell">
              <div>{{ item.period_start?.slice(0, 19).replace('T', ' ') || '—' }}</div>
              <div class="archive-sub">至 {{ item.period_end?.slice(0, 19).replace('T', ' ') || '—' }}</div>
            </td>
            <td>
              <b>{{ item.record_count }}</b> 条
              <span v-if="item.dangerous_count > 0" class="risk-pill risk-critical"
                >高危 {{ item.dangerous_count }}</span
              >
            </td>
            <td>
              <span>{{ formatBytes(item.raw_bytes) }} → {{ formatBytes(item.compressed_bytes) }}</span>
              <div class="archive-saved">节省 {{ item.saved_percent }}%</div>
            </td>
            <td>
              <span>{{ item.expires_at?.slice(0, 10) }}</span>
              <span v-if="item.is_expired" class="risk-pill risk-dangerous">已到期</span>
            </td>
            <td class="mono-cell" :title="item.sha256">{{ item.sha256.slice(0, 14) }}…</td>
            <td>
              <div class="table-actions">
                <button
                  type="button"
                  class="action-link"
                  :data-testid="`archive-preview-${item.archive_id}`"
                  @click="openArchivePreview(item.archive_id)"
                >
                  在线解压检索
                </button>
                <button type="button" @click="downloadArchive(item)">下载 .gz</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </section>
  </section>

  <!-- 实时日志与其余记录页签 -->
  <template v-else>
    <div v-if="kind === 'operations' || kind === 'audit'" class="quick-filter-row">
      <button
        v-for="qf in QUICK_ACTION_FILTERS"
        :key="qf.label"
        type="button"
        class="quick-chip"
        :class="{
          active: isQuickActive(qf),
          'is-danger-chip': Boolean(qf.dangerousOnly || qf.riskLevel === 'CRITICAL'),
        }"
        @click="pickQuickFilter(qf)"
      >
        {{ qf.label }}
      </button>
    </div>

    <form class="filter-bar" @submit.prevent="load">
      <label>开始日期<input v-model="filters.start" type="date" /></label>
      <label>结束日期<input v-model="filters.end" type="date" /></label>
      <label
        >车辆<select v-model="filters.robot_id">
          <option value="">全部</option>
          <option v-for="robot in monitor.snapshot.robots" :key="robot.vehicle_id" :value="robot.vehicle_id">
            {{ robot.vehicle_id }}
          </option>
        </select></label
      >
      <label v-if="(kind === 'operations' || kind === 'audit') && users.length"
        >人员<select v-model="filters.user_id">
          <option value="">全部</option>
          <option v-for="user in users" :key="user.id" :value="user.id">{{ user.display_name }}</option>
        </select></label
      >
      <label v-if="kind === 'operations' || kind === 'audit'"
        >风险等级<select v-model="filters.risk_level">
          <option value="">全部</option>
          <option value="CRITICAL">高危</option>
          <option value="DANGEROUS">危险</option>
          <option value="WARNING">警示</option>
          <option value="INFO">常规</option>
        </select></label
      >
      <label v-if="kind === 'operations' || kind === 'audit'"
        >按钮 / 关键词<input v-model="filters.action" placeholder="搜中文按钮或代码，如 视频 / 急停 / 返航"
      /></label>
      <label v-if="kind === 'alarms'"
        >状态<select v-model="filters.state">
          <option value="">全部</option>
          <option
            v-for="s in ['NEW', 'ACKNOWLEDGED', 'CONFIRMED', 'RESOLVED', 'CLOSED', 'DISMISSED']"
            :key="s"
            :value="s"
          >
            {{ alarmStateLabel(s) }}
          </option>
        </select></label
      >
      <label v-if="kind === 'tasks'"
        >状态<select v-model="filters.status">
          <option value="">全部</option>
          <option v-for="s in ['QUEUED', 'EXECUTING', 'SUCCEEDED', 'FAILED', 'CANCELLED']" :key="s" :value="s">
            {{ taskStateLabel(s) }}
          </option>
        </select></label
      >
      <div class="filter-actions">
        <button class="primary-button compact" type="submit" data-testid="records-query">查询</button>
      </div>
    </form>

    <section class="panel data-panel">
      <DataTable
        :rows="rows"
        :loading="loading"
        :error="error"
        :columns="columns"
        empty="没有符合条件的记录"
        @retry="load"
      >
        <template #type="{ value }">{{ taskTypeLabel(String(value)) }}</template>
        <template #status="{ value }"><StateChip :value="String(value)" /></template>
        <template #state="{ value }"><StateChip :value="String(value)" /></template>
        <template #result="{ value }"><StateChip :value="String(value)" /></template>
        <template #risk_level="{ value }">
          <span class="risk-pill" :class="`risk-${String(value || 'INFO').toLowerCase()}`">
            {{ riskLabel(String(value || 'INFO')) }}
          </span>
        </template>
        <template #confirmation_state="{ value }">
          <span class="confirm-pill" :data-state="String(value || 'NONE')">
            {{ confirmStateLabel(String(value || 'NONE')) }}
          </span>
        </template>
        <template #location_state="{ row }">{{
          row.location_state === 'UNMATCHED' ? `未匹配（${row.reported_slot_code || '无编码'}）` : '已匹配'
        }}</template>
        <template #action="{ value, row }">
          <div class="action-cell" :title="`${actionParts(String(value), row).title} · ${String(value)}`">
            <strong class="action-primary">{{ actionParts(String(value), row).title }}</strong>
            <code
              v-if="actionParts(String(value), row).code && actionParts(String(value), row).code !== actionParts(String(value), row).title"
              class="action-code-tag"
              >{{ actionParts(String(value), row).code }}</code
            >
          </div>
        </template>
        <template #resource_type="{ value }">{{ resourceTypeLabel(String(value)) }}</template>
        <template #actions="{ row }"
          ><div class="table-actions"><button type="button" @click="detail = row">详情</button></div></template
        >
      </DataTable>
    </section>
  </template>

  <!-- 在线解压检索归档抽屉 -->
  <div v-if="archivePreview" class="drawer-shade" @click.self="archivePreview = null">
    <div class="drawer-card archive-preview-drawer" data-testid="archive-preview-drawer">
      <button type="button" class="modal-close" aria-label="关闭" @click="archivePreview = null">×</button>
      <h2>在线解压排查 · {{ archivePreview.archive.filename }}</h2>
      <p class="archive-integrity-bar" :data-ok="archivePreview.integrity_ok">
        {{
          archivePreview.integrity_ok
            ? `✓ SHA256 完整性校验通过（${archivePreview.actual_sha256.slice(0, 16)}…）· 共扫描 ${archivePreview.total_scanned} 条，命中 ${archivePreview.returned_count} 条`
            : '✗ 警告：归档文件 SHA256 校验不一致，文件可能受损'
        }}
      </p>
      <div class="archive-preview-search">
        <input
          v-model="archivePreviewFilter.q"
          type="text"
          placeholder="检索操作人 / 动作 / 按钮 / 车号 / IP…"
          @keyup.enter="openArchivePreview(archivePreview.archive.archive_id)"
        />
        <label class="checkbox-inline">
          <input v-model="archivePreviewFilter.dangerous_only" type="checkbox" />
          仅看高危操作
        </label>
        <button
          type="button"
          class="primary-button compact"
          @click="openArchivePreview(archivePreview.archive.archive_id)"
        >
          检索归档
        </button>
      </div>
      <div class="archive-preview-list">
        <div
          v-for="(rec, idx) in archivePreview.records"
          :key="rec.id || idx"
          class="archive-rec-row"
          :class="{ 'is-danger': rec.is_dangerous }"
        >
          <div class="archive-rec-head">
            <span class="risk-pill" :class="`risk-${String(rec.risk_level || 'INFO').toLowerCase()}`">
              {{ riskLabel(String(rec.risk_level || 'INFO')) }}
            </span>
            <strong>{{ actionParts(String(rec.action || ''), rec).title }}</strong>
            <code v-if="rec.action" class="action-code-tag">{{ rec.action }}</code>
            <span class="archive-rec-user">{{ rec.user_name || '系统' }}</span>
            <span class="confirm-pill" :data-state="String(rec.confirmation_state || 'NONE')">
              {{ confirmStateLabel(String(rec.confirmation_state || 'NONE')) }}
            </span>
            <time class="archive-rec-time">{{ String(rec.created_at || '').slice(0, 19).replace('T', ' ') }}</time>
          </div>
          <div class="archive-rec-meta">
            <span>车辆：{{ rec.robot_vehicle_id || rec.after_json?.vehicle_id || '—' }}</span>
            <span>结果：{{ rec.result || 'SUCCESS' }}</span>
            <span>IP：{{ rec.ip || '—' }}</span>
            <span v-if="rec.after_json?.reason">备注：{{ rec.after_json.reason }}</span>
          </div>
        </div>
        <p v-if="!archivePreview.records.length" class="archive-empty">压缩归档中没有匹配条件的记录</p>
      </div>
    </div>
  </div>

  <!-- 单条记录详情抽屉 -->
  <div v-if="detail" class="drawer-shade" @click.self="detail = null">
    <div class="drawer-card" data-testid="record-detail">
      <button type="button" class="modal-close" aria-label="关闭" @click="detail = null">×</button>
      <h2>操作记录取证详情</h2>
      <dl class="detail-grid">
        <template v-for="(value, key) in detail" :key="key">
          <dt>{{ detailFieldLabel(String(key)) }}</dt>
          <dd :class="{ 'detail-json-dd': typeof value === 'object' && value !== null }">
            {{ formatDetailValue(String(key), value) }}
          </dd>
        </template>
      </dl>
    </div>
  </div>
</template>

<style scoped>
.audit-kpi-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.audit-kpi-card {
  background: #fff;
  border: 1px solid #dee6f2;
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.audit-kpi-card.is-danger-card {
  border-color: #fecaca;
  background: linear-gradient(180deg, #fffafa, #fff);
}
.audit-kpi-card span {
  font-size: 12px;
  color: #5f6f89;
}
.audit-kpi-card small {
  font-size: 11px;
  color: #64748b;
}
.audit-kpi-card strong {
  font-size: 22px;
  font-weight: 700;
  color: #1f3254;
  font-variant-numeric: tabular-nums;
}
.audit-kpi-card strong.accent {
  color: #146cff;
}
.audit-kpi-card strong.danger {
  color: #dc2626;
}
.audit-kpi-card strong.ok {
  color: #059669;
}
.quick-filter-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}
.quick-chip {
  border: 1px solid #cad6e7;
  background: #fff;
  color: #475569;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 999px;
  cursor: pointer;
}
.quick-chip.is-danger-chip {
  border-color: #fca5a5;
  color: #b91c1c;
  background: #fef2f2;
}
.quick-chip.active {
  background: #146cff;
  border-color: #146cff;
  color: #fff;
}
.quick-chip.is-danger-chip.active {
  background: #dc2626;
  border-color: #dc2626;
  color: #fff;
}
.risk-pill {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
}
.risk-critical {
  background: #fee2e2;
  color: #b91c1c;
  border: 1px solid #fca5a5;
}
.risk-dangerous {
  background: #fef3c7;
  color: #b45309;
  border: 1px solid #fcd34d;
}
.risk-warning {
  background: #e0f2fe;
  color: #0369a1;
  border: 1px solid #bae6fd;
}
.risk-info {
  background: #f1f5f9;
  color: #475569;
}
.confirm-pill {
  font-size: 11px;
  font-weight: 600;
  color: #64748b;
}
.confirm-pill[data-state='CONFIRMED'] {
  color: #059669;
}
.confirm-pill[data-state='CANCELLED'] {
  color: #d97706;
}
.confirm-pill[data-state='BLOCKED'] {
  color: #dc2626;
}

.archive-workspace {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.archive-top-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
  gap: 12px;
}
.archive-card {
  background: #fff;
  border: 1px solid #dbe4f0;
  border-radius: 12px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.archive-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.archive-card-head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: #1e293b;
}
.archive-badge {
  font-size: 11px;
  font-weight: 700;
  color: #059669;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  border-radius: 999px;
  padding: 2px 9px;
}
.policy-form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
  gap: 10px;
}
.policy-form-grid label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #475569;
  font-weight: 600;
}
.policy-form-grid input[type='number'],
.policy-form-grid input[type='text'] {
  height: 34px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 0 10px;
  font-size: 13px;
}
.checkbox-inline {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #334155;
  cursor: pointer;
}
.archive-actions-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.archive-meta {
  font-size: 12px;
  color: #64748b;
}
.mini-danger-btn {
  border: 1px solid #fca5a5;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 7px;
  cursor: pointer;
}
.archive-empty {
  padding: 28px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
}
.archive-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.archive-table th,
.archive-table td {
  padding: 10px 12px;
  text-align: left;
  border-bottom: 1px solid #edf2f7;
  vertical-align: middle;
}
.archive-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 700;
}
.archive-sub {
  font-size: 11px;
  color: #64748b;
  margin-top: 2px;
}
.archive-saved {
  font-size: 11px;
  font-weight: 700;
  color: #059669;
}
.mono-cell {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
}
.action-link {
  background: #eff6ff !important;
  color: #146cff !important;
  border-color: #bfdbfe !important;
}
.archive-preview-drawer {
  width: min(860px, 94vw) !important;
  max-height: 88vh;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.archive-integrity-bar {
  margin: 0;
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 600;
  background: #ecfdf5;
  color: #065f46;
  border: 1px solid #a7f3d0;
}
.archive-integrity-bar[data-ok='false'] {
  background: #fef2f2;
  color: #991b1b;
  border-color: #fecaca;
}
.archive-preview-search {
  display: flex;
  align-items: center;
  gap: 10px;
}
.archive-preview-search input[type='text'] {
  flex: 1;
  height: 34px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 0 10px;
  font-size: 13px;
}
.archive-preview-list {
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 55vh;
}
.archive-rec-row {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 9px 12px;
  background: #fff;
}
.archive-rec-row.is-danger {
  border-color: #fecaca;
  background: #fff8f8;
}
.archive-rec-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
}
.archive-rec-user {
  font-weight: 600;
  color: #1e293b;
}
.archive-rec-time {
  margin-left: auto;
  font-size: 11px;
  color: #64748b;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.archive-rec-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  margin-top: 5px;
  font-size: 11.5px;
  color: #475569;
}
.action-cell {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 420px;
}
.action-primary {
  font-weight: 700;
  color: #1e293b;
  font-size: 13px;
}
.action-code-tag {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 10.5px;
  color: #64748b;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  padding: 1px 5px;
  max-width: 210px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.detail-json-dd {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
  white-space: pre-wrap;
  word-break: break-all;
  background: #f8fafc;
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
}
</style>
