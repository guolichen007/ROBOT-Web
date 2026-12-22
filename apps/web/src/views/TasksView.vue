<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import DataTable from '@/components/DataTable.vue'
import PageHeader from '@/components/PageHeader.vue'
import StateChip from '@/components/StateChip.vue'
import { useAsyncList } from '@/composables/useAsyncList'
import { api, errorMessage } from '@/lib/api'
import { newUuid } from '@/lib/id'
import {
  dispatchPatrolRoute,
  fetchPatrolRoutes,
  fetchPatrolSchedules,
  type VehiclePatrolRoute,
  type VehiclePatrolSchedule,
} from '@/lib/patrol-routes'
import { canExport, cleanParams, exportCsv } from '@/lib/records'
import { stateChipLabel, taskTypeLabel } from '@/lib/ui-labels'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'

const auth = useAuthStore()
const monitor = useMonitorStore()
const filters = reactive({ robot_id: '', status: '', type: '', start: '', end: '' })
const { rows, loading, error, load } = useAsyncList<Record<string, any>>(
  async () => (await api.get('/tasks', { params: cleanParams(filters) })).data,
)
const notice = ref('')
const noticeTheme = ref<'ok' | 'error'>('error')
const detail = ref<Record<string, any> | null>(null)
const patrolRoutes = ref<VehiclePatrolRoute[]>([])
const patrolSchedules = ref<VehiclePatrolSchedule[]>([])
const dispatchBusyId = ref('')
const robots = computed(() => monitor.snapshot.robots)
const exportAllowed = computed(() => canExport(auth.user?.permissions, 'tasks'))
const canDispatchTask = computed(() => auth.can('robot.control.task'))
const liveVehicleRouteNo = computed<number | null>(() => {
  const rs = (monitor.robot?.robot_status as Record<string, unknown> | null | undefined) ?? {}
  const rno = Number(rs.patrol_route_no)
  return Number.isFinite(rno) && rno >= 1 ? rno : null
})

async function loadPatrolCatalog(): Promise<void> {
  try {
    const [rRes, sRes] = await Promise.all([fetchPatrolRoutes(), fetchPatrolSchedules()])
    patrolRoutes.value = rRes.routes.filter((r) => r.enabled)
    patrolSchedules.value = sRes.schedules
  } catch {
    patrolRoutes.value = []
    patrolSchedules.value = []
  }
}

async function dispatchByRoute(route: VehiclePatrolRoute): Promise<void> {
  if (dispatchBusyId.value) return
  dispatchBusyId.value = route.id
  notice.value = ''
  try {
    const linkedPlan = patrolSchedules.value.find((s) => s.route_id === route.id)
    const res = await dispatchPatrolRoute(route.id, {
      schedule_id: linkedPlan?.id ?? null,
      source: 'TASKS_DISPATCH_VIEW',
    })
    noticeTheme.value = 'ok'
    notice.value = `已派发「${route.name}」巡检任务（编号 ${res.task?.task_code || res.command_id}）`
    await Promise.all([load(), loadPatrolCatalog()])
  } catch (reason) {
    noticeTheme.value = 'error'
    notice.value = errorMessage(reason)
  } finally {
    dispatchBusyId.value = ''
  }
}

// WEB-R1-MIN：删除“默认取第一个车位和第一条轨迹”直接创建巡检任务的入口。
// 巡检需在「巡检计划」中由用户明确选择车辆与路线；本页只查看任务记录。

async function openDetail(row: Record<string, any>): Promise<void> {
  try {
    detail.value = (await api.get(`/tasks/${row.id}`)).data
  } catch (reason) {
    notice.value = errorMessage(reason)
  }
}

async function cancel(row: Record<string, any>): Promise<void> {
  try {
    await api.post(`/tasks/${row.id}/cancel`, {}, { headers: { 'Idempotency-Key': newUuid() } })
    await load()
  } catch (reason) {
    notice.value = errorMessage(reason)
  }
}

async function doExport(): Promise<void> {
  try {
    await exportCsv('tasks', filters)
  } catch (reason) {
    notice.value = errorMessage(reason)
  }
}

const fmt = (value?: string | null): string => (value ? new Date(value).toLocaleString('zh-CN') : '—')

onMounted(async () => {
  await Promise.all([
    load(),
    loadPatrolCatalog(),
    monitor.snapshot.map_version ? Promise.resolve() : monitor.loadSnapshot(),
  ])
})
</script>

<template>
  <PageHeader
    eyebrow="任务调度"
    title="任务调度与执行记录"
    description="可按已授权的实车巡检路径一键派发任务，并全程追溯任务状态、阶段与车端命令回执。"
    ><button v-if="exportAllowed" class="secondary-button compact" type="button" @click="doExport">
      导出
    </button></PageHeader
  >
  <p v-if="notice" class="inline-notice" :data-theme="noticeTheme">{{ notice }}</p>

  <!-- 实车已同步巡检路线与对应计划快捷调度区 -->
  <section v-if="patrolRoutes.length" class="panel task-dispatch-strip" data-testid="tasks-route-dispatch">
    <div class="task-dispatch-head">
      <div>
        <strong>可用巡检路径与计划（R002 车端同步）</strong>
        <span class="task-dispatch-hint">共 {{ patrolRoutes.length }} 条已授权路径 · {{ patrolSchedules.length }} 条关联计划</span>
      </div>
      <div class="task-dispatch-actions">
        <RouterLink v-if="auth.can('map.edit')" to="/maps/editor" class="primary-button compact">
          可视化编辑巡逻线
        </RouterLink>
        <RouterLink to="/patrol" class="secondary-button compact">管理路径与计划</RouterLink>
      </div>
    </div>
    <div class="task-dispatch-cards">
      <div
        v-for="route in patrolRoutes"
        :key="route.id"
        class="task-route-item"
        :class="{ 'is-active-route': liveVehicleRouteNo === route.route_no }"
      >
        <div class="task-route-info">
          <div class="task-route-title">
            <span class="task-route-no">路线 {{ route.route_no }}</span>
            <strong>{{ route.name }}</strong>
            <span v-if="liveVehicleRouteNo === route.route_no" class="task-route-live">车端当前路线</span>
          </div>
          <small>
            {{ route.robot_vehicle_id }} · {{ route.waypoint_count }} 航点 · 约 {{ route.total_length_m }} m
            <template v-if="patrolSchedules.find((s) => s.route_id === route.id)">
              · 计划：{{ patrolSchedules.find((s) => s.route_id === route.id)?.name }}（{{
                patrolSchedules.find((s) => s.route_id === route.id)?.start_time
              }}~{{ patrolSchedules.find((s) => s.route_id === route.id)?.end_time }}）
            </template>
          </small>
        </div>
        <button
          v-if="canDispatchTask"
          type="button"
          class="primary-button compact"
          :disabled="dispatchBusyId === route.id"
          :data-testid="`tasks-dispatch-route-${route.route_no}`"
          @click="dispatchByRoute(route)"
        >
          {{ dispatchBusyId === route.id ? '派发中…' : '立即巡检' }}
        </button>
      </div>
    </div>
  </section>
  <form class="filter-bar" @submit.prevent="load">
    <label
      >车辆<select v-model="filters.robot_id">
        <option value="">全部</option>
        <option v-for="robot in robots" :key="robot.vehicle_id" :value="robot.vehicle_id">
          {{ robot.vehicle_id }}
        </option>
      </select></label
    >
    <label
      >状态<select v-model="filters.status">
        <option value="">全部</option>
        <option
          v-for="s in [
            'CREATED',
            'QUEUED',
            'ACCEPTED',
            'EXECUTING',
            'NEEDS_REVIEW',
            'SUCCEEDED',
            'FAILED',
            'CANCELLED',
          ]"
          :key="s"
          :value="s"
        >
          {{ stateChipLabel(s) }}
        </option>
      </select></label
    >
    <label
      >类型<select v-model="filters.type">
        <option value="">全部</option>
        <option
          v-for="t in ['SIM_V21_MISSION', 'PATROL', 'EXTINGUISH', 'RETURN_DOCK', 'NAVIGATE_TO_PRESET']"
          :key="t"
          :value="t"
        >
          {{ taskTypeLabel(t) }}
        </option>
      </select></label
    >
    <label>开始日期<input v-model="filters.start" type="date" /></label>
    <label>结束日期<input v-model="filters.end" type="date" /></label>
    <div class="filter-actions"><button class="secondary-button compact" type="submit">查询</button></div>
  </form>
  <section class="panel data-panel">
    <DataTable
      :rows="rows"
      :loading="loading"
      :error="error"
      empty="暂无任务记录（预演计划不会生成任务）"
      :columns="[
        { key: 'task_code', label: '任务编号' },
        { key: 'robot_vehicle_id', label: '车辆' },
        { key: 'type', label: '类型' },
        { key: 'route_name', label: '巡检路径' },
        { key: 'status', label: '状态' },
        { key: 'phase', label: '阶段' },
        { key: 'source', label: '来源' },
        { key: 'created_at', label: '创建时间' },
        { key: 'actions', label: '操作' },
      ]"
      @retry="load"
    >
      <template #status="{ value }"><StateChip :value="String(value)" /></template>
      <template #type="{ value }">{{ taskTypeLabel(String(value)) }}</template>
      <template #route_name="{ row, value }">{{
        value ? `${row.route_no ? `路线${row.route_no} · ` : ''}${value}` : '—'
      }}</template>
      <template #actions="{ row }"
        ><div class="table-actions">
          <button type="button" @click="openDetail(row)">查看详情</button>
          <button
            v-if="
              row.type !== 'SIM_V21_MISSION' &&
              !['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(row.status) &&
              auth.can('robot.control.task')
            "
            type="button"
            @click="cancel(row)"
          >
            取消
          </button>
        </div></template
      >
    </DataTable>
  </section>
  <div v-if="detail" class="drawer-shade" @click.self="detail = null">
    <div class="drawer-card" data-testid="task-detail">
      <button type="button" class="modal-close" aria-label="关闭" @click="detail = null">×</button>
      <span class="eyebrow">{{ detail.task_code }}</span>
      <h2>{{ taskTypeLabel(detail.type) }} · <StateChip :value="String(detail.status)" /></h2>
      <dl class="detail-grid">
        <dt>车辆</dt>
        <dd>{{ detail.robot_vehicle_id }}</dd>
        <dt>计划来源</dt>
        <dd>{{ detail.plan ? `${detail.plan.code} · ${detail.plan.name}` : detail.source || '—' }}</dd>
        <dt>巡检路径</dt>
        <dd>
          {{
            detail.route_name
              ? `${detail.route_no ? `路线 ${detail.route_no} · ` : ''}${detail.route_name}${detail.waypoint_count ? `（${detail.waypoint_count} 航点）` : ''}`
              : '—'
          }}
        </dd>
        <dt>地图版本</dt>
        <dd>{{ detail.map_version_snapshot }}</dd>
        <dt>失败原因</dt>
        <dd>{{ detail.failure_code ? `${detail.failure_code} ${detail.failure_message || ''}` : '—' }}</dd>
        <dt>创建时间</dt>
        <dd>{{ fmt(detail.created_at) }}</dd>
        <dt>完成时间</dt>
        <dd>{{ fmt(detail.completed_at) }}</dd>
      </dl>
      <!-- WEB-FIRST G5：进度只来自车端反馈；状态语义与异常分类（只读投影） -->
      <dl v-if="detail.progress_view" class="detail-grid" data-testid="task-progress-view">
        <dt>任务进度</dt>
        <dd data-testid="task-progress">
          <template v-if="detail.progress_view.progress_source === 'VEHICLE_FEEDBACK'">
            {{
              detail.progress_view.waypoint_total
                ? `航点 ${detail.progress_view.completed_waypoints}/${detail.progress_view.waypoint_total}`
                : ''
            }}
            {{ detail.progress_view.percent != null ? `· ${detail.progress_view.percent}%` : '' }}
            <small class="form-hint">（车端反馈）</small>
          </template>
          <template v-else-if="detail.progress_view.progress_source === 'TERMINAL'"
            >已终态（无航点反馈明细）</template
          >
          <template v-else>无车端反馈（不显示伪造进度）</template>
        </dd>
        <template v-if="detail.exception_view">
          <dt>状态语义</dt>
          <dd data-testid="task-status-semantics">
            <StateChip :value="String(detail.exception_view.effective_status)" />
            <small v-if="detail.exception_view.status_semantics" class="form-hint">
              {{ detail.exception_view.status_semantics }}</small
            >
          </dd>
          <dt>异常分类</dt>
          <dd data-testid="task-exceptions">
            <span v-for="label in detail.exception_view.exception_labels" :key="label" class="exc-tag">{{
              label
            }}</span>
            <span v-if="!detail.exception_view.exception_labels.length">无</span>
            <small v-if="detail.exception_view.raw_codes.length" class="form-hint">
              原始代码：{{ detail.exception_view.raw_codes.join('、') }}</small
            >
          </dd>
          <dt>人工处理</dt>
          <dd data-testid="task-operator">
            {{
              detail.exception_view.operator_review
                ? `${detail.exception_view.operator_review.phase || ''} ${detail.exception_view.operator_review.note || ''}`
                : detail.exception_view.requires_operator
                  ? '等待人工核实'
                  : '—'
            }}
          </dd>
        </template>
        <template v-if="detail.route_snapshot">
          <dt>路线快照</dt>
          <dd data-testid="task-route-snapshot">
            {{ detail.route_snapshot.waypoints.length }} 航点{{
              detail.route_snapshot.closed ? ' · 闭合' : ''
            }}
            · {{ detail.route_snapshot.waypoints.filter((w: any) => w.arrival === 'STOP').length }} 停靠
          </dd>
        </template>
      </dl>
      <template v-if="detail.scene_mission">
        <h3>场景任务追溯</h3>
        <dl class="detail-grid" data-testid="scene-mission-trace">
          <dt>任务编号 / 类型</dt>
          <dd>{{ detail.scene_mission.mission_id }} · {{ detail.scene_mission.mission_kind }}</dd>
          <dt>执行器</dt>
          <dd>
            {{ detail.scene_mission.executor === 'SIM_EXECUTOR' ? 'SIM 模拟执行器（非 Gazebo）' : '—' }}
          </dd>
          <dt>导航地图</dt>
          <dd>
            {{ detail.scene_mission.nav_map?.map_code || '未冻结' }} ·
            {{ detail.scene_mission.nav_map?.map_checksum || '—' }}
          </dd>
          <dt>场景版本</dt>
          <dd>
            rev {{ detail.scene_mission.scene_version }} ·
            {{ String(detail.scene_mission.scene_digest || '').slice(0, 12) }}
          </dd>
          <dt>任务对象</dt>
          <dd>
            <template v-if="detail.scene_mission.route"
              >路线 {{ detail.scene_mission.route.waypoints.length }} 航点{{
                detail.scene_mission.route.closed ? '（闭合·单圈）' : ''
              }}</template
            >
            <template v-else>目标点 {{ detail.scene_mission.target?.point_id }}</template>
          </dd>
          <dt>终态证据</dt>
          <dd>
            <template v-if="detail.scene_mission.terminal_evidence"
              >平台确认 · 连续静止
              {{ detail.scene_mission.terminal_evidence.stationary_samples?.length }} 帧</template
            >
            <template v-else-if="detail.scene_mission.review"
              >人工核实：{{ detail.scene_mission.review.phase }}
              {{ detail.scene_mission.review.note || '' }}</template
            >
            <template v-else>{{ detail.scene_mission.confirm_code || '—' }}</template>
          </dd>
          <dt>取消</dt>
          <dd>
            {{
              detail.scene_mission.cancel_requested_at
                ? `请求 ${fmt(detail.scene_mission.cancel_requested_at)}`
                : '—'
            }}
            {{
              detail.scene_mission.cancel_confirmed_at
                ? ` · 确认 ${fmt(detail.scene_mission.cancel_confirmed_at)}`
                : ''
            }}
          </dd>
        </dl>
      </template>
      <h3>状态变化</h3>
      <ul class="timeline-list">
        <li v-for="event in detail.events" :key="event.id">
          <time>{{ fmt(event.created_at) }}</time
          ><span>{{ event.status }} · {{ event.phase }}</span>
        </li>
      </ul>
      <h3>执行记录（命令）</h3>
      <ul v-if="detail.commands?.length" class="timeline-list">
        <li v-for="cmd in detail.commands" :key="cmd.command_id">
          <time>{{ fmt(cmd.issued_at) }}</time
          ><span>{{ cmd.cmd }} · {{ cmd.lifecycle_status }} {{ cmd.ack_reason || '' }}</span>
        </li>
      </ul>
      <p v-else class="form-hint">无命令记录</p>
    </div>
  </div>
</template>

<style scoped>
.exc-tag {
  display: inline-block;
  margin: 0 6px 2px 0;
  padding: 0 8px;
  border-radius: 4px;
  color: #b54708;
  background: #fff4e5;
}
.task-dispatch-strip {
  margin-bottom: 14px;
  padding: 14px 16px;
}
.task-dispatch-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.task-dispatch-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.task-route-item.is-active-route {
  border-color: #3b82f6;
  background: #eff6ff;
}
.task-route-live {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  color: #047857;
  background: #d1fae5;
  border: 1px solid #6ee7b7;
}
.task-dispatch-hint {
  margin-left: 10px;
  font-size: 12px;
  color: #64748b;
}
.task-dispatch-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
  gap: 10px;
}
.task-route-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}
.task-route-info {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.task-route-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.task-route-no {
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 700;
  color: #1d4ed8;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  white-space: nowrap;
}
.task-route-info small {
  font-size: 11.5px;
  color: #64748b;
}
</style>
