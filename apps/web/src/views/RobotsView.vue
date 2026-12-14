<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import PageHeader from '@/components/PageHeader.vue'
import VehicleIntegrationContract from '@/components/VehicleIntegrationContract.vue'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'
import { api, errorMessage } from '@/lib/api'
import { localizationLabel, sourceKindLabel, supportStateLabel } from '@/lib/ui-labels'
import { effectiveChannelSupportState, telemetryValueLabel } from '@/lib/telemetry-health'
import { selectSensorTelemetry } from '@/lib/telemetry-view'
import { useSystemClock } from '@/composables/useSystemClock'
import type { RobotState } from '@/types'

interface FleetVehicleSummary {
  id: string
  vehicle_id: string
  name: string
  site_id: string
  site_code: string
  site_name: string
  online_state: string
  chassis_mode: string
  avoidance_mode: string | null
  battery_pct: number | null
  battery_voltage: number | null
  battery_current: number | null
  battery_temp: number | null
  thermal_max_temp: number | null
  smog_pct: number | null
  smog_raw: number | null
  smog_alarm: boolean
  wheel_faults: Record<string, number>
  active_wheel_fault_count: number
  wheel_speeds: Record<string, number>
  limit_io_mask: number | null
  host_cpu_load: number | null
  host_mem_used_pct: number | null
  host_disk_free_pct: number | null
  active_alarm_count: number
  has_fault: boolean
  heartbeat_age_s: number | null
}

interface FleetSummaryResponse {
  summary: {
    total: number
    online: number
    working: number
    idle: number
    stale: number
    offline: number
    alarm_active: number
    fault_active: number
    low_battery: number
  }
  sites: Array<{ id: string; code: string; name: string }>
  vehicles: FleetVehicleSummary[]
}

const auth = useAuthStore()
const monitor = useMonitorStore()
const router = useRouter()

const expandedId = ref<string | null>(null)
const confirmDisable = ref<string | null>(null)
const busyVehicleId = ref('')
const notice = ref('')
const fleetData = ref<FleetSummaryResponse | null>(null)
const fleetFilters = reactive({
  q: '',
  site_id: '',
  online_state: '',
  only_fault: false,
})

const LIMIT_SWITCH_DEFS: Array<[number, string]> = [
  [0x0001, '升降下限位'],
  [0x0002, '升降上限位'],
  [0x0010, '门闭限位'],
  [0x0020, '门开限位'],
  [0x0040, '钢丝绳收限位'],
  [0x0080, '钢丝绳放限位'],
  [0x4000, '伸缩架后限位'],
  [0x8000, '伸缩架前限位'],
]

const WHEEL_FAULT_LABELS: Record<string, string> = {
  FL_drive: '左前行走',
  FR_drive: '右前行走',
  RL_drive: '左后行走',
  RR_drive: '右后行走',
  FL_steer: '左前转向',
  FR_steer: '右前转向',
  RL_steer: '左后转向',
  RR_steer: '右后转向',
}

async function loadFleetSummary(): Promise<void> {
  try {
    fleetData.value = (await api.get('/robots/fleet-summary')).data
  } catch {
    fleetData.value = null
  }
}

const fleetByVehicleId = computed(() => {
  const m = new Map<string, FleetVehicleSummary>()
  for (const item of fleetData.value?.vehicles ?? []) {
    m.set(item.vehicle_id, item)
  }
  return m
})

const sortedRobots = computed(() => {
  const q = fleetFilters.q.trim().toLowerCase()
  return [...monitor.snapshot.robots]
    .sort((left, right) => left.vehicle_id.localeCompare(right.vehicle_id))
    .filter((robot) => {
      const fv = fleetByVehicleId.value.get(robot.vehicle_id)
      if (
        q &&
        !robot.vehicle_id.toLowerCase().includes(q) &&
        !(robot.name || '').toLowerCase().includes(q) &&
        !(fv?.site_name || '').toLowerCase().includes(q)
      ) {
        return false
      }
      if (fleetFilters.site_id && fv?.site_id !== fleetFilters.site_id) return false
      if (fleetFilters.online_state && String(robot.online_state || 'OFFLINE').toUpperCase() !== fleetFilters.online_state) {
        return false
      }
      if (fleetFilters.only_fault) {
        const lowBat = fv?.battery_pct != null && fv.battery_pct < 20
        if (!fv?.has_fault && !(fv && fv.active_alarm_count > 0) && !lowBat) return false
      }
      return true
    })
})

onMounted(() => {
  void loadFleetSummary()
})

const CHANNEL_LABELS: Array<[string, string]> = [
  ['heartbeat', '心跳'],
  ['pose', '定位'],
  ['odom', '里程计'],
  ['battery', '电量'],
  ['smoke', '烟雾'],
  ['estop', '急停'],
  ['roof_rgb', '车顶相机'],
  ['roof_thermal', '顶部热成像视频'],
]

function isCurrent(robot: RobotState): boolean {
  return monitor.activeRobotId === robot.vehicle_id || monitor.activeRobotId === robot.id
}

function toggleExpand(robot: RobotState): void {
  expandedId.value = expandedId.value === robot.vehicle_id ? null : robot.vehicle_id
}

function onlineLabel(state?: string): string {
  if (state === 'ONLINE') return '在线'
  if (state === 'STALE') return '数据陈旧'
  if (state === 'OFFLINE') return '离线'
  return '未知'
}

function relativeTime(value?: string | null): string {
  if (!value) return '--'
  const ms = Date.parse(value)
  if (Number.isNaN(ms)) return '--'
  const seconds = Math.max(0, (Date.now() - ms) / 1000)
  if (seconds < 60) return `${seconds.toFixed(1)} 秒前`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`
  return `${Math.floor(seconds / 3600)} 小时前`
}

function lastComm(robot: RobotState): string {
  return relativeTime(robot.server_received_at || robot.last_seen_at)
}

const { now } = useSystemClock()
const nowMs = computed(() => now.value?.getTime() ?? Date.now())
// 字段级 effective state 随 now 每秒重派生（与 server channel_freshness.py 一致）
function channelState(robot: RobotState, key: string): string | undefined {
  return effectiveChannelSupportState(
    robot.data_channels?.[key],
    robot.integration?.stale_seconds ?? null,
    robot.integration?.offline_seconds ?? null,
    nowMs.value,
  )
}

function batteryLabel(robot: RobotState): string {
  // R002-R11 A1：与 Monitor 页共用唯一 selector（Ingress 权威视图优先；
  // 视图存在时绝不回退 raw，仅无视图时保留 channel 状态语义标签）
  const sel = selectSensorTelemetry({
    sensor: 'battery',
    view: robot.battery_view,
    channel: robot.data_channels?.battery,
    raw: robot.battery ?? null,
    now: nowMs.value,
  })
  if (sel.freshness === 'FRESH' && sel.value != null) return `${sel.value.toFixed(0)}%`
  // 视图存在时 rawValue 为 null（压制）；仅无视图时以显式“数据陈旧 ·”前缀展示历史值
  return telemetryValueLabel(sel.rawValue, channelState(robot, 'battery'), (v) => `${v.toFixed(0)}%`)
}

function modeLabel(robot: RobotState): string {
  return robot.mode || robot.current_mode || '--'
}

function isReadOnly(robot: RobotState): boolean {
  return robot.integration?.source_kind === 'ROS_COMPAT' && robot.control_enabled !== true
}

function capabilityRows(robot: RobotState): Array<{ label: string; ok: boolean }> {
  return [
    { label: '巡检', ok: robot.autonomous_task_ready?.patrol === true },
    { label: '返回等待区', ok: robot.autonomous_task_ready?.return_dock === true },
    { label: '停止', ok: robot.safety_command_ready?.stop_motion === true },
    { label: '软件急停', ok: robot.safety_command_ready?.emergency_stop === true },
    { label: '解除急停', ok: robot.safety_command_ready?.reset_estop === true },
    { label: '灭火', ok: robot.autonomous_task_ready?.extinguish === true },
  ]
}

function enterMonitor(robot: RobotState): void {
  if (monitor.selectRobot(robot.vehicle_id)) {
    toast(`已切换当前监控车辆：${robot.vehicle_id}`)
    void router.push('/monitor')
  }
}

function requestDisable(robot: RobotState): void {
  confirmDisable.value = robot.vehicle_id
}

async function setEnabled(robot: RobotState, enabled: boolean): Promise<void> {
  busyVehicleId.value = robot.vehicle_id
  try {
    await api.put(`/robots/${robot.vehicle_id}/enabled`, { enabled })
    confirmDisable.value = null
    await monitor.loadSnapshot()
    toast(enabled ? `${robot.vehicle_id} 平台接入已启用` : `${robot.vehicle_id} 平台接入已停用`)
  } catch (reason) {
    toast(errorMessage(reason))
  } finally {
    busyVehicleId.value = ''
  }
}

function toast(value: string): void {
  notice.value = value
  window.setTimeout(() => {
    if (notice.value === value) notice.value = ''
  }, 4000)
}
</script>

<template>
  <PageHeader
    eyebrow="车队与设备管理（支持 50+ 灭火机器人）"
    title="车队与设备状态监控"
    description="集中监控全车队在线、电量、热成像、烟雾、8 轮底盘故障码与 8 路限位开关状态；支持按场地/状态快速筛选与一键进入单车监控。"
    ><button class="secondary-button compact" type="button" @click="loadFleetSummary">刷新状态</button></PageHeader
  >
  <div v-if="notice" class="toast">{{ notice }}</div>

  <section v-if="fleetData" class="fleet-kpi-grid" data-testid="fleet-kpi-grid">
    <div class="fleet-kpi-card">
      <span>车队总数</span>
      <strong>{{ fleetData.summary.total }}</strong>
    </div>
    <div class="fleet-kpi-card">
      <span>在线运行</span>
      <strong class="ok">{{ fleetData.summary.online }}</strong>
    </div>
    <div class="fleet-kpi-card">
      <span>作业中</span>
      <strong class="accent">{{ fleetData.summary.working }}</strong>
    </div>
    <div class="fleet-kpi-card">
      <span>待命空闲</span>
      <strong>{{ fleetData.summary.idle }}</strong>
    </div>
    <div class="fleet-kpi-card">
      <span>故障 / 告警</span>
      <strong :class="{ danger: fleetData.summary.fault_active + fleetData.summary.alarm_active > 0 }">
        {{ fleetData.summary.fault_active }} / {{ fleetData.summary.alarm_active }}
      </strong>
    </div>
    <div class="fleet-kpi-card">
      <span>低电量 / 离线</span>
      <strong :class="{ warn: fleetData.summary.low_battery + fleetData.summary.offline > 0 }">
        {{ fleetData.summary.low_battery }} / {{ fleetData.summary.offline }}
      </strong>
    </div>
  </section>

  <form class="filter-bar fleet-filter-bar" @submit.prevent>
    <label>搜索车辆<input v-model="fleetFilters.q" placeholder="车号 / 名称 / 场地" /></label>
    <label v-if="fleetData?.sites.length"
      >场地<select v-model="fleetFilters.site_id">
        <option value="">全部场地</option>
        <option v-for="s in fleetData.sites" :key="s.id" :value="s.id">{{ s.name }}</option>
      </select></label
    >
    <label
      >在线状态<select v-model="fleetFilters.online_state">
        <option value="">全部</option>
        <option value="ONLINE">在线</option>
        <option value="STALE">数据陈旧</option>
        <option value="OFFLINE">离线</option>
      </select></label
    >
    <label class="fleet-fault-check">
      <input v-model="fleetFilters.only_fault" type="checkbox" />
      <span>仅看故障 / 告警 / 低电</span>
    </label>
  </form>

  <section class="panel vehicle-panel">
    <div v-if="sortedRobots.length === 0" class="empty-state">
      <div><strong>暂无已注册车辆</strong></div>
      <span>车辆接入上报后会自动出现在这里。</span>
    </div>

    <div
      v-for="robot in sortedRobots"
      :key="robot.vehicle_id"
      class="vehicle-row"
      :class="{ current: isCurrent(robot), disabled: robot.enabled === false }"
    >
      <div class="vehicle-row-main" @click="toggleExpand(robot)">
        <span class="current-pill" :class="{ visible: isCurrent(robot) }">● 当前监控</span>
        <div class="vehicle-identity">
          <strong>{{ robot.vehicle_id }}</strong>
          <small>{{ robot.name || '—' }}</small>
        </div>
        <span class="source-chip" :data-kind="robot.integration?.source_kind || 'NONE'">
          {{ sourceKindLabel(robot.integration?.source_kind) }}
        </span>
        <span class="row-metric online">
          <i class="online-dot" :class="String(robot.online_state || 'unknown').toLowerCase()"></i>
          {{ onlineLabel(robot.online_state) }}
        </span>
        <span class="row-metric"
          >电量 <b>{{ batteryLabel(robot) }}</b></span
        >
        <span class="row-metric"
          >模式 <b>{{ modeLabel(robot) }}</b></span
        >
        <span class="row-metric"
          >最后通信 <b>{{ lastComm(robot) }}</b></span
        >
        <span v-if="robot.enabled === false" class="row-metric disabled-badge">平台已停用</span>
        <div class="vehicle-actions" @click.stop>
          <button v-if="isCurrent(robot)" class="secondary-button compact" disabled>当前车辆</button>
          <button
            v-else-if="robot.enabled !== false || robot.agent_protocol === 'VEHICLE_AGENT_V1'"
            class="secondary-button compact"
            type="button"
            @click="enterMonitor(robot)"
          >
            切换监控
          </button>
          <button class="secondary-button compact" type="button" @click="toggleExpand(robot)">
            {{ expandedId === robot.vehicle_id ? '收起 ▲' : '详情 ▼' }}
          </button>
        </div>
      </div>

      <div v-if="expandedId === robot.vehicle_id" class="vehicle-detail">
        <div class="vehicle-detail-grid">
          <div class="detail-group">
            <h4>车辆状态</h4>
            <dl>
              <div>
                <dt>车辆名称</dt>
                <dd>{{ robot.name || '—' }}</dd>
              </div>
              <div>
                <dt>Vehicle ID</dt>
                <dd class="mono">{{ robot.vehicle_id }}</dd>
              </div>
              <div>
                <dt>型号</dt>
                <dd>{{ robot.model || '—' }}</dd>
              </div>
              <div>
                <dt>平台状态</dt>
                <dd>{{ robot.enabled === false ? '已停用' : '已启用' }}</dd>
              </div>
              <div>
                <dt>连接状态</dt>
                <dd>{{ onlineLabel(robot.online_state) }}</dd>
              </div>
              <div>
                <dt>当前模式</dt>
                <dd>{{ modeLabel(robot) }}</dd>
              </div>
              <div>
                <dt>电量</dt>
                <dd>{{ batteryLabel(robot) }}</dd>
              </div>
              <div>
                <dt>软件急停</dt>
                <!-- G1-R1：null=未验证（无急停数据源），不得显示"未触发" -->
                <dd>
                  {{ robot.estop_active == null ? '未验证' : robot.estop_active ? '已触发' : '未触发' }}
                </dd>
              </div>
              <div>
                <dt>当前任务</dt>
                <dd class="mono">
                  {{ monitor.activeTaskOf(robot.id || robot.vehicle_id)?.task_code || '无' }}
                </dd>
              </div>
              <div>
                <dt>最后通信</dt>
                <dd>{{ lastComm(robot) }}</dd>
              </div>
            </dl>
          </div>

          <div class="detail-group">
            <h4>数据接入</h4>
            <dl>
              <div v-for="[key, label] in CHANNEL_LABELS" :key="key">
                <dt>{{ label }}</dt>
                <dd :data-support="channelState(robot, key)">
                  {{ supportStateLabel(channelState(robot, key)) }}
                </dd>
              </div>
            </dl>
          </div>

          <div class="detail-group">
            <h4>地图与定位</h4>
            <dl>
              <div>
                <dt>当前地图</dt>
                <dd>{{ robot.integration?.reported_map_code || robot.current_map_version || '—' }}</dd>
              </div>
              <div>
                <dt>版本</dt>
                <dd>{{ robot.integration?.reported_map_version || robot.current_map_version || '—' }}</dd>
              </div>
              <div>
                <dt>定位状态</dt>
                <dd>{{ localizationLabel(robot.localization_status) }}</dd>
              </div>
              <div>
                <dt>地图合同</dt>
                <dd>{{ robot.integration?.map_contract_verified ? '已验证' : '未验证' }}</dd>
              </div>
            </dl>
          </div>

          <div class="detail-group">
            <h4>底盘硬件与健康（50车采集通道）</h4>
            <dl>
              <div>
                <dt>所属场地</dt>
                <dd>{{ fleetByVehicleId.get(robot.vehicle_id)?.site_name || '—' }}</dd>
              </div>
              <div>
                <dt>底盘模式</dt>
                <dd>{{ fleetByVehicleId.get(robot.vehicle_id)?.chassis_mode || modeLabel(robot) }}</dd>
              </div>
              <div>
                <dt>避障策略</dt>
                <dd>
                  {{
                    fleetByVehicleId.get(robot.vehicle_id)?.avoidance_mode === 'AUTO_AVOID'
                      ? '自动避障'
                      : fleetByVehicleId.get(robot.vehicle_id)?.avoidance_mode === 'OBSTACLE_STOP'
                        ? '遇障停车'
                        : '—'
                  }}
                </dd>
              </div>
              <div>
                <dt>电池电压 / 温度</dt>
                <dd>
                  {{
                    fleetByVehicleId.get(robot.vehicle_id)?.battery_voltage != null
                      ? `${fleetByVehicleId.get(robot.vehicle_id)?.battery_voltage} V / ${fleetByVehicleId.get(robot.vehicle_id)?.battery_temp ?? '--'} ℃`
                      : '—'
                  }}
                </dd>
              </div>
              <div>
                <dt>热成像最高温</dt>
                <dd>
                  {{
                    fleetByVehicleId.get(robot.vehicle_id)?.thermal_max_temp != null
                      ? `${fleetByVehicleId.get(robot.vehicle_id)?.thermal_max_temp} ℃`
                      : '—'
                  }}
                </dd>
              </div>
              <div>
                <dt>8 轮故障码</dt>
                <dd>
                  <template v-if="fleetByVehicleId.get(robot.vehicle_id)?.active_wheel_fault_count">
                    <span
                      v-for="(val, key) in fleetByVehicleId.get(robot.vehicle_id)?.wheel_faults"
                      :key="key"
                      class="wheel-fault-chip"
                      v-show="val"
                    >
                      {{ WHEEL_FAULT_LABELS[key] || key }}: 0x{{ Number(val).toString(16).toUpperCase() }}
                    </span>
                  </template>
                  <template v-else>正常（0 故障）</template>
                </dd>
              </div>
              <div>
                <dt>限位开关</dt>
                <dd>
                  <template v-if="fleetByVehicleId.get(robot.vehicle_id)?.limit_io_mask != null">
                    <span
                      v-for="[bit, lbl] in LIMIT_SWITCH_DEFS"
                      :key="bit"
                      class="limit-chip"
                      :class="{ on: Boolean((fleetByVehicleId.get(robot.vehicle_id)?.limit_io_mask ?? 0) & bit) }"
                    >
                      {{ lbl }}
                    </span>
                  </template>
                  <template v-else>未上报</template>
                </dd>
              </div>
              <div>
                <dt>工控机负载 / 内存 / 磁盘</dt>
                <dd>
                  {{
                    fleetByVehicleId.get(robot.vehicle_id)?.host_cpu_load != null
                      ? `Load ${fleetByVehicleId.get(robot.vehicle_id)?.host_cpu_load} · Mem ${fleetByVehicleId.get(robot.vehicle_id)?.host_mem_used_pct ?? '--'}% · Disk余 ${fleetByVehicleId.get(robot.vehicle_id)?.host_disk_free_pct ?? '--'}%`
                      : '—'
                  }}
                </dd>
              </div>
            </dl>
          </div>

          <div class="detail-group">
            <h4>控制能力</h4>
            <ul class="capability-list">
              <li v-for="cap in capabilityRows(robot)" :key="cap.label" :class="{ ok: cap.ok }">
                <i></i><span>{{ cap.label }}</span>
              </li>
            </ul>
            <p v-if="isReadOnly(robot)" class="readonly-note">
              只读接入{{
                robot.integration?.read_only_reason ? `：${robot.integration.read_only_reason}` : ''
              }}
            </p>
          </div>
        </div>

        <VehicleIntegrationContract :vehicle-id="robot.vehicle_id" />

        <div class="vehicle-detail-foot">
          <div class="source-line">
            <span>数据来源：{{ sourceKindLabel(robot.integration?.source_kind) }}</span>
            <span>协议版本：{{ robot.integration?.upstream_protocol || '—' }}</span>
          </div>
          <div class="detail-actions">
            <button
              v-if="robot.enabled !== false || robot.agent_protocol === 'VEHICLE_AGENT_V1'"
              class="primary-button compact"
              type="button"
              @click="enterMonitor(robot)"
            >
              进入实时监控
            </button>
            <template v-if="auth.can('settings.manage')">
              <button
                v-if="robot.enabled !== false && confirmDisable !== robot.vehicle_id"
                class="danger-outline compact"
                type="button"
                :disabled="busyVehicleId === robot.vehicle_id"
                @click="requestDisable(robot)"
              >
                停用平台操作
              </button>
              <button
                v-else-if="robot.enabled === false"
                class="secondary-button compact"
                type="button"
                :disabled="busyVehicleId === robot.vehicle_id"
                @click="setEnabled(robot, true)"
              >
                启用平台操作
              </button>
            </template>
          </div>

          <div v-if="confirmDisable === robot.vehicle_id" class="disable-confirm">
            <strong>停用 {{ robot.name || robot.vehicle_id }} 的平台接入？</strong>
            <ul>
              <li>车辆历史数据不会删除</li>
              <li>平台不会再向该车辆创建新的控制任务</li>
              <li>此操作不会使正在运动的实体车辆立即停车</li>
            </ul>
            <div class="disable-confirm-actions">
              <button class="danger-outline compact" type="button" @click="setEnabled(robot, false)">
                确认停用
              </button>
              <button class="secondary-button compact" type="button" @click="confirmDisable = null">
                取消
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.fleet-kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.fleet-kpi-card {
  background: #fff;
  border: 1px solid #dee6f2;
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.fleet-kpi-card span {
  font-size: 12px;
  color: #5f6f89;
}
.fleet-kpi-card strong {
  font-size: 22px;
  font-weight: 700;
  color: #1f3254;
  font-variant-numeric: tabular-nums;
}
.fleet-kpi-card strong.ok {
  color: #16a465;
}
.fleet-kpi-card strong.accent {
  color: #146cff;
}
.fleet-kpi-card strong.warn {
  color: #ee9a2c;
}
.fleet-kpi-card strong.danger {
  color: #ed3f3f;
}
.fleet-filter-bar {
  margin-bottom: 12px;
}
.fleet-fault-check {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  cursor: pointer;
}
.wheel-fault-chip {
  display: inline-block;
  margin: 0 4px 4px 0;
  padding: 2px 6px;
  border-radius: 5px;
  background: #fff0f0;
  color: #d93025;
  font-size: 11px;
  font-weight: 600;
}
.limit-chip {
  display: inline-block;
  margin: 0 4px 4px 0;
  padding: 2px 6px;
  border-radius: 5px;
  background: #f1f5f9;
  color: #64748b;
  font-size: 11px;
}
.limit-chip.on {
  background: #fff6e8;
  color: #c26d0a;
  font-weight: 600;
}
</style>
