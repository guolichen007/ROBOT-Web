<script setup lang="ts">
import { BarChart, LineChart, ScatterChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { init, use, type ECharts } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import DataTable from '@/components/DataTable.vue'
import PageHeader from '@/components/PageHeader.vue'
import StateChip from '@/components/StateChip.vue'
import { api, errorMessage } from '@/lib/api'
import {
  alarmTypeLabel,
  commandNameLabel,
  detailFieldLabel,
  formatAuditActionParts,
  localizationLabel,
  reasonCodeLabel,
  stateChipLabel,
  taskTypeLabel,
} from '@/lib/ui-labels'
import { useMonitorStore } from '@/stores/monitor'

use([
  LineChart,
  BarChart,
  ScatterChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  DataZoomComponent,
  CanvasRenderer,
])

interface AnalyticsSummary {
  total_distance_m: number
  max_speed_mps: number
  avg_speed_mps: number
  localization_ok_pct: number
  latest_battery: number | null
  min_battery: number | null
  latest_voltage: number | null
  latest_signal_pct: number | null
  cellular_rat: string | null
  latest_chassis_mode: string | null
  latest_battery_temp: number | null
  obstacle_stop_events: number
  rear_obstacle_events?: number
  wheel_fault_events: number
  rosbridge_drop_events: number
  max_smoke: number | null
  max_top_ir: number | null
  telemetry_count: number
  sensor_count: number
  command_total: number
  command_succeeded: number
  command_failed: number
  command_success_pct: number
  command_avg_ack_ms: number | null
  task_total: number
  task_succeeded: number
  task_failed: number
  task_success_pct: number
  alarm_count: number
  operation_count: number
  dangerous_operation_count: number
  session_count: number
}

interface ChannelLedgerItem {
  key: string
  name: string
  source_table: string
  count: number
  latest_at: string | null
  avg_latency_ms: number | null
  completeness_pct: number
  status: 'HEALTHY' | 'DEGRADED' | 'EMPTY'
  summary: string
}

interface SessionSlice {
  session_id: string
  boot_id: string
  start_at: string | null
  end_at: string | null
  duration_sec: number
  sample_count: number
  distance_m: number
  localization_ok_pct: number
  min_battery: number | null
  max_battery: number | null
  map_version: string
  max_smoke: number | null
  max_top_ir: number | null
  command_count: number
}

interface CommandBreakdownItem {
  cmd: string
  total: number
  succeeded: number
  failed: number
  success_pct: number
  avg_ack_ms: number | null
}

interface TimelineItem {
  occurred_at: string | null
  kind: 'OPERATION' | 'COMMAND' | 'TASK' | 'ALARM'
  code: string
  button_label: string
  status: string
  risk_level: string
  actor: string
  vehicle_id: string
  latency_ms: number | null
  reason: string
  evidence: Record<string, any>
}

interface TelemetryPoint {
  ts: string
  x: number
  y: number
  theta_deg: number
  speed: number | null
  battery: number | null
  localization_status: string
  session_id: string
  boot_id: string
  map_version: string
  latency_ms: number | null
}

interface SensorPoint {
  ts: string
  smoke: number | null
  top_ir_max: number | null
  bottom_ir: number | null
  voltage: number | null
  signal_pct: number | null
  battery_temp: number | null
  session_id: string
  boot_id: string
}

interface AnalyticsOverview {
  window_days: number
  robot_vehicle_id: string | null
  generated_at: string
  summary: AnalyticsSummary
  channels: ChannelLedgerItem[]
  sessions: SessionSlice[]
  command_breakdown: CommandBreakdownItem[]
  timeline: TimelineItem[]
  series: TelemetryPoint[]
  sensor_series: SensorPoint[]
}

const monitor = useMonitorStore()
const selectedRobot = ref('')
const windowDays = ref<number>(7)
const loading = ref(false)
const loadError = ref('')
const overview = ref<AnalyticsOverview | null>(null)
const selectedSessionId = ref<string>('')
const mainTab = ref<'overview' | 'trajectory' | 'commands' | 'raw'>('overview')
const chartMetric = ref<'pose_speed' | 'power_net' | 'battery_latency' | 'sensors'>('pose_speed')
const timelineFilter = ref<'ALL' | 'OPERATION' | 'COMMAND' | 'TASK' | 'ALARM'>('ALL')
const rawTab = ref<'telemetry' | 'sensors' | 'commands' | 'tasks'>('telemetry')
const rawRows = ref<Record<string, any>[]>([])
const rawLoading = ref(false)
const detailDrawer = ref<TimelineItem | null>(null)

const trajChartEl = ref<HTMLDivElement>()
const timeChartEl = ref<HTMLDivElement>()
const cmdChartEl = ref<HTMLDivElement>()
let trajChart: ECharts | null = null
let timeChart: ECharts | null = null
let cmdChart: ECharts | null = null

const WINDOW_OPTIONS = [
  { label: '近 24 小时', days: 1 },
  { label: '近 3 天', days: 3 },
  { label: '近 7 天', days: 7 },
  { label: '近 30 天', days: 30 },
]

const KIND_LABELS: Record<TimelineItem['kind'], string> = {
  OPERATION: '操作按钮',
  COMMAND: '控制指令',
  TASK: '任务',
  ALARM: '告警',
}

function fmtDateTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

function fmtShortAxisTime(iso: string, multiDay: boolean): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  return multiDay ? `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}` : hm
}

function fmtDuration(sec: number): string {
  if (!sec || sec < 1) return '< 1 秒'
  if (sec < 60) return `${sec} 秒`
  const m = Math.floor(sec / 60)
  const s = sec % 60
  if (m < 60) return `${m} 分 ${s} 秒`
  const h = Math.floor(m / 60)
  return `${h} 时 ${m % 60} 分`
}

function fmtTimelineTitle(item: TimelineItem): { title: string; code: string } {
  if (item.kind === 'OPERATION') {
    return formatAuditActionParts(item.code, item.button_label)
  }
  if (item.kind === 'COMMAND') {
    return { title: commandNameLabel(item.code), code: item.code }
  }
  if (item.kind === 'TASK') {
    const label = taskTypeLabel(item.code)
    return { title: item.button_label ? `${label}（${item.button_label}）` : label, code: item.code }
  }
  const ftype = alarmTypeLabel(item.code)
  return { title: item.button_label ? `${ftype}告警 · ${item.button_label}` : `${ftype}告警`, code: item.code }
}

function fmtReason(raw?: string | null): string {
  if (!raw) return ''
  const zh = reasonCodeLabel(raw)
  return zh || raw
}

const filteredSeries = computed<TelemetryPoint[]>(() => {
  const list = overview.value?.series || []
  if (!selectedSessionId.value) return list
  return list.filter((p) => (p.session_id || p.boot_id) === selectedSessionId.value)
})

const filteredSensorSeries = computed<SensorPoint[]>(() => {
  const list = overview.value?.sensor_series || []
  if (!selectedSessionId.value) return list
  return list.filter((p) => (p.session_id || p.boot_id) === selectedSessionId.value)
})

const filteredTimeline = computed<TimelineItem[]>(() => {
  const list = overview.value?.timeline || []
  if (timelineFilter.value === 'ALL') return list
  return list.filter((item) => item.kind === timelineFilter.value)
})

function disposeCharts(): void {
  trajChart?.dispose()
  trajChart = null
  timeChart?.dispose()
  timeChart = null
  cmdChart?.dispose()
  cmdChart = null
}

function renderTrajectoryCharts(): void {
  const pts = filteredSeries.value
  const spts = filteredSensorSeries.value

  if (trajChartEl.value) {
    if (!trajChart) trajChart = init(trajChartEl.value)
    const coords = pts.map((p) => [p.x, p.y, p.ts, p.theta_deg, p.speed ?? 0])
    const startPt = coords.length ? [coords[0]] : []
    const endPt = coords.length > 1 ? [coords[coords.length - 1]] : []
    trajChart.setOption(
      {
        backgroundColor: 'transparent',
        tooltip: {
          trigger: 'item',
          backgroundColor: '#fff',
          borderColor: '#d8e3f0',
          textStyle: { color: '#1e293b', fontSize: 12 },
          formatter: (param: any) => {
            const v = param.value || []
            if (!Array.isArray(v) || v.length < 2) return ''
            const tStr = v[2] ? fmtDateTime(String(v[2])) : ''
            return [
              `<b>${param.seriesName}</b>`,
              tStr ? `时间：${tStr}` : '',
              `坐标：X ${Number(v[0]).toFixed(2)} m，Y ${Number(v[1]).toFixed(2)} m`,
              v[3] !== undefined ? `航向：${Number(v[3]).toFixed(1)}°` : '',
              v[4] !== undefined ? `速度：${Number(v[4]).toFixed(2)} m/s` : '',
            ]
              .filter(Boolean)
              .join('<br/>')
          },
        },
        legend: { top: 4, left: 'center', textStyle: { color: '#475569', fontSize: 12 } },
        grid: { left: 50, right: 24, top: 38, bottom: 42 },
        xAxis: {
          type: 'value',
          name: 'X (m)',
          nameLocation: 'middle',
          nameGap: 24,
          scale: true,
          axisLabel: { color: '#64748b' },
          splitLine: { lineStyle: { color: '#edf2f7' } },
        },
        yAxis: {
          type: 'value',
          name: 'Y (m)',
          scale: true,
          axisLabel: { color: '#64748b' },
          splitLine: { lineStyle: { color: '#edf2f7' } },
        },
        series: [
          {
            name: '行驶轨迹',
            type: 'line',
            showSymbol: false,
            data: coords,
            lineStyle: { color: '#146cff', width: 2.5 },
          },
          {
            name: '起点',
            type: 'scatter',
            symbolSize: 10,
            data: startPt,
            itemStyle: { color: '#10b981' },
          },
          {
            name: '终点',
            type: 'scatter',
            symbolSize: 11,
            data: endPt,
            itemStyle: { color: '#ef4444' },
          },
        ],
      },
      true,
    )
  }

  if (timeChartEl.value) {
    if (!timeChart) timeChart = init(timeChartEl.value)
    const useSensorAxis = chartMetric.value === 'sensors' || chartMetric.value === 'power_net'
    const baseList = useSensorAxis ? spts : pts
    const daysSet = new Set(baseList.map((p) => (p.ts || '').slice(0, 10)))
    const multiDay = daysSet.size > 1
    const labels = baseList.map((p) => fmtShortAxisTime(p.ts, multiDay))

    let series: any[] = []
    let yAxes: any[] = [{ type: 'value', axisLabel: { color: '#64748b' }, splitLine: { lineStyle: { color: '#edf2f7' } } }]

    if (chartMetric.value === 'pose_speed') {
      series = [
        {
          name: '速度 (m/s)',
          type: 'line',
          showSymbol: false,
          smooth: true,
          data: pts.map((p) => p.speed ?? 0),
          lineStyle: { color: '#146cff', width: 2 },
          areaStyle: { color: 'rgba(20,108,255,.10)' },
        },
        {
          name: 'X 坐标 (m)',
          type: 'line',
          yAxisIndex: 1,
          showSymbol: false,
          smooth: true,
          data: pts.map((p) => p.x),
          lineStyle: { color: '#16a34a', width: 1.5, type: 'dashed' },
        },
        {
          name: 'Y 坐标 (m)',
          type: 'line',
          yAxisIndex: 1,
          showSymbol: false,
          smooth: true,
          data: pts.map((p) => p.y),
          lineStyle: { color: '#f59e0b', width: 1.5, type: 'dashed' },
        },
      ]
      yAxes = [
        { type: 'value', name: '速度 (m/s)', axisLabel: { color: '#64748b' }, splitLine: { lineStyle: { color: '#edf2f7' } } },
        { type: 'value', name: '坐标 (m)', axisLabel: { color: '#64748b' }, splitLine: { show: false } },
      ]
    } else if (chartMetric.value === 'power_net') {
      series = [
        {
          name: '电池电压 (V)',
          type: 'line',
          showSymbol: false,
          smooth: true,
          connectNulls: true,
          data: spts.map((p) => p.voltage),
          lineStyle: { color: '#059669', width: 2 },
          areaStyle: { color: 'rgba(5,150,105,.10)' },
        },
        {
          name: '信号强度 (%)',
          type: 'line',
          yAxisIndex: 1,
          showSymbol: false,
          smooth: true,
          connectNulls: true,
          data: spts.map((p) => p.signal_pct),
          lineStyle: { color: '#146cff', width: 1.8 },
        },
        {
          name: '电池温度 (°C)',
          type: 'line',
          yAxisIndex: 1,
          showSymbol: false,
          smooth: true,
          connectNulls: true,
          data: spts.map((p) => p.battery_temp),
          lineStyle: { color: '#f59e0b', width: 1.5, type: 'dashed' },
        },
      ]
      yAxes = [
        { type: 'value', name: '电压 (V)', scale: true, axisLabel: { color: '#64748b' }, splitLine: { lineStyle: { color: '#edf2f7' } } },
        { type: 'value', name: '信号% / 温度°C', min: 0, max: 100, axisLabel: { color: '#64748b' }, splitLine: { show: false } },
      ]
    } else if (chartMetric.value === 'battery_latency') {
      series = [
        {
          name: '电量 (%)',
          type: 'line',
          showSymbol: false,
          smooth: true,
          connectNulls: true,
          data: pts.map((p) => p.battery),
          lineStyle: { color: '#059669', width: 2 },
          areaStyle: { color: 'rgba(5,150,105,.12)' },
        },
        {
          name: '回传延迟 (ms)',
          type: 'line',
          yAxisIndex: 1,
          showSymbol: false,
          smooth: true,
          connectNulls: true,
          data: pts.map((p) => p.latency_ms),
          lineStyle: { color: '#6366f1', width: 1.6 },
        },
      ]
      yAxes = [
        { type: 'value', name: '电量 (%)', min: 0, max: 100, axisLabel: { color: '#64748b' }, splitLine: { lineStyle: { color: '#edf2f7' } } },
        { type: 'value', name: '延迟 (ms)', axisLabel: { color: '#64748b' }, splitLine: { show: false } },
      ]
    } else {
      series = [
        {
          name: '烟雾读数',
          type: 'line',
          showSymbol: false,
          smooth: true,
          connectNulls: true,
          data: spts.map((p) => p.smoke),
          lineStyle: { color: '#ef4444', width: 2 },
          areaStyle: { color: 'rgba(239,68,68,.10)' },
        },
        {
          name: '顶红外最高温 (°C)',
          type: 'line',
          yAxisIndex: 1,
          showSymbol: false,
          smooth: true,
          connectNulls: true,
          data: spts.map((p) => p.top_ir_max),
          lineStyle: { color: '#f97316', width: 2 },
        },
      ]
      yAxes = [
        { type: 'value', name: '烟雾', axisLabel: { color: '#64748b' }, splitLine: { lineStyle: { color: '#edf2f7' } } },
        { type: 'value', name: '温度 (°C)', axisLabel: { color: '#64748b' }, splitLine: { show: false } },
      ]
    }

    timeChart.setOption(
      {
        backgroundColor: 'transparent',
        tooltip: {
          trigger: 'axis',
          backgroundColor: '#fff',
          borderColor: '#d8e3f0',
          textStyle: { color: '#1e293b', fontSize: 12 },
        },
        legend: { top: 4, left: 'center', textStyle: { color: '#475569', fontSize: 12 } },
        grid: { left: 52, right: 56, top: 44, bottom: 52 },
        dataZoom: [{ type: 'inside' }, { type: 'slider', height: 18, bottom: 6 }],
        xAxis: {
          type: 'category',
          data: labels,
          axisLabel: { color: '#64748b', hideOverlap: true },
          axisLine: { lineStyle: { color: '#cbd5e1' } },
        },
        yAxis: yAxes,
        series,
      },
      true,
    )
  }
}

function renderCommandChart(): void {
  if (!cmdChartEl.value) return
  if (!cmdChart) cmdChart = init(cmdChartEl.value)
  const items = overview.value?.command_breakdown || []
  const names = items.map((i) => commandNameLabel(i.cmd))
  cmdChart.setOption(
    {
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: '#fff',
        borderColor: '#d8e3f0',
        textStyle: { color: '#1e293b', fontSize: 12 },
      },
      legend: { top: 4, left: 'center', textStyle: { color: '#475569', fontSize: 12 } },
      grid: { left: 110, right: 26, top: 38, bottom: 26 },
      xAxis: { type: 'value', name: '次数', axisLabel: { color: '#64748b' }, splitLine: { lineStyle: { color: '#edf2f7' } } },
      yAxis: { type: 'category', inverse: true, data: names, axisLabel: { color: '#334155', fontSize: 12 } },
      series: [
        { name: '已接收/成功', type: 'bar', stack: 'total', data: items.map((i) => i.succeeded), itemStyle: { color: '#10b981' }, barMaxWidth: 20 },
        { name: '拒绝/失败', type: 'bar', stack: 'total', data: items.map((i) => i.failed), itemStyle: { color: '#ef4444' }, barMaxWidth: 20 },
        {
          name: '其他',
          type: 'bar',
          stack: 'total',
          data: items.map((i) => Math.max(0, i.total - i.succeeded - i.failed)),
          itemStyle: { color: '#94a3b8' },
          barMaxWidth: 20,
        },
      ],
    },
    true,
  )
}

const resizeAll = (): void => {
  trajChart?.resize()
  timeChart?.resize()
  cmdChart?.resize()
}

async function loadOverview(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const params: Record<string, any> = { days: windowDays.value }
    if (selectedRobot.value) params.robot_id = selectedRobot.value
    overview.value = (await api.get('/history/analytics/overview', { params })).data
    if (!selectedRobot.value && overview.value?.robot_vehicle_id) {
      selectedRobot.value = overview.value.robot_vehicle_id
    }
    selectedSessionId.value = ''
    await nextTick()
    if (mainTab.value === 'trajectory') renderTrajectoryCharts()
    if (mainTab.value === 'commands') renderCommandChart()
    if (mainTab.value === 'raw') await loadRawTable()
  } catch (reason) {
    loadError.value = errorMessage(reason)
  } finally {
    loading.value = false
  }
}

async function loadRawTable(nextTab?: typeof rawTab.value): Promise<void> {
  if (nextTab) rawTab.value = nextTab
  rawLoading.value = true
  try {
    const since = new Date(Date.now() - windowDays.value * 86400_000).toISOString()
    if (rawTab.value === 'telemetry') {
      rawRows.value = [...(overview.value?.series || [])].reverse()
    } else if (rawTab.value === 'sensors') {
      rawRows.value = [...(overview.value?.sensor_series || [])].reverse()
    } else if (rawTab.value === 'commands') {
      rawRows.value = (
        await api.get('/history/commands', {
          params: { robot_id: selectedRobot.value || undefined, start: since, limit: 300 },
        })
      ).data
    } else {
      rawRows.value = (
        await api.get('/history/tasks', {
          params: { robot_id: selectedRobot.value || undefined, start: since, limit: 300 },
        })
      ).data
    }
  } finally {
    rawLoading.value = false
  }
}

function toggleSessionFilter(sessionId: string): void {
  selectedSessionId.value = selectedSessionId.value === sessionId ? '' : sessionId
  if (selectedSessionId.value) {
    mainTab.value = 'trajectory'
  }
}

function exportCsvReport(): void {
  if (!overview.value) return
  const lines = [
    ['时间', '类型', '名称', '编码', '人员/来源', '车辆', '状态', '回执耗时(ms)', '说明'].join(','),
  ]
  for (const item of overview.value.timeline) {
    const p = fmtTimelineTitle(item)
    const cells = [
      fmtDateTime(item.occurred_at),
      KIND_LABELS[item.kind],
      p.title,
      p.code,
      item.actor || '—',
      item.vehicle_id || '—',
      stateChipLabel(item.status),
      item.latency_ms ?? '',
      fmtReason(item.reason),
    ].map((c) => `"${String(c).replace(/"/g, '""')}"`)
    lines.push(cells.join(','))
  }
  const blob = new Blob(['\uFEFF' + lines.join('\n')], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `firebot-analytics-${selectedRobot.value || 'all'}-${windowDays.value}d.csv`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

watch([mainTab, chartMetric, selectedSessionId], async () => {
  await nextTick()
  if (mainTab.value === 'trajectory') {
    trajChart?.dispose()
    trajChart = null
    timeChart?.dispose()
    timeChart = null
    renderTrajectoryCharts()
  } else if (mainTab.value === 'commands') {
    cmdChart?.dispose()
    cmdChart = null
    renderCommandChart()
    await loadRawTable('commands')
  } else if (mainTab.value === 'raw') {
    await loadRawTable()
  }
})

onMounted(async () => {
  if (!monitor.snapshot.robots.length) await monitor.loadSnapshot().catch(() => undefined)
  selectedRobot.value = monitor.robot?.vehicle_id || monitor.snapshot.robots[0]?.vehicle_id || ''
  await loadOverview()
  window.addEventListener('resize', resizeAll)
})

onUnmounted(() => {
  window.removeEventListener('resize', resizeAll)
  disposeCharts()
})
</script>

<template>
  <PageHeader
    title="数据分析"
    description="查看车辆行驶轨迹、电池与信号状态、控制指令回执及操作记录。"
  >
    <div class="header-toolbar">
      <select v-model="selectedRobot" class="toolbar-select" aria-label="选择车辆" @change="loadOverview">
        <option v-for="r in monitor.snapshot.robots" :key="r.vehicle_id" :value="r.vehicle_id">
          {{ r.vehicle_id }}
        </option>
      </select>
      <div class="window-pills">
        <button
          v-for="opt in WINDOW_OPTIONS"
          :key="opt.days"
          type="button"
          class="window-pill"
          :class="{ active: windowDays === opt.days }"
          @click="
            windowDays = opt.days;
            loadOverview()
          "
        >
          {{ opt.label }}
        </button>
      </div>
      <button type="button" class="secondary-button compact" :disabled="loading" @click="loadOverview">
        {{ loading ? '加载中…' : '刷新' }}
      </button>
      <button
        v-if="overview"
        type="button"
        class="secondary-button compact"
        data-testid="analytics-export-csv"
        @click="exportCsvReport"
      >
        导出 CSV
      </button>
    </div>
  </PageHeader>

  <p v-if="loadError" class="inline-notice" data-theme="error">{{ loadError }}</p>

  <!-- 核心指标卡 -->
  <section v-if="overview" class="analytics-kpi-grid" data-testid="analytics-kpi-grid">
    <div class="kpi-card">
      <span>行驶里程</span>
      <strong class="accent">{{ overview.summary.total_distance_m.toFixed(1) }} m</strong>
      <small>最高速度 {{ overview.summary.max_speed_mps.toFixed(2) }} m/s · {{ overview.summary.session_count }} 段运行</small>
    </div>
    <div class="kpi-card">
      <span>定位有效率</span>
      <strong :class="overview.summary.localization_ok_pct >= 80 ? 'ok' : 'warn'">
        {{ overview.summary.localization_ok_pct.toFixed(1) }}%
      </strong>
      <small>位姿 {{ overview.summary.telemetry_count }} 帧</small>
    </div>
    <div class="kpi-card">
      <span>指令成功率</span>
      <strong :class="overview.summary.command_success_pct >= 80 ? 'ok' : 'warn'">
        {{ overview.summary.command_total ? `${overview.summary.command_success_pct.toFixed(1)}%` : '—' }}
      </strong>
      <small>
        接收 {{ overview.summary.command_succeeded }} / 共 {{ overview.summary.command_total }} 条
        {{ overview.summary.command_avg_ack_ms !== null ? `· 回执 ${overview.summary.command_avg_ack_ms} ms` : '' }}
      </small>
    </div>
    <div class="kpi-card">
      <span>电池与网络</span>
      <strong class="ok">
        {{ overview.summary.latest_battery !== null ? `${overview.summary.latest_battery}%` : '—' }}
        <em v-if="overview.summary.latest_voltage !== null" class="kpi-sub-val">{{ overview.summary.latest_voltage }}V</em>
      </strong>
      <small>
        {{ overview.summary.cellular_rat || '5G' }}
        {{ overview.summary.latest_signal_pct !== null ? `${overview.summary.latest_signal_pct}%` : '—' }}
        <template v-if="overview.summary.latest_battery_temp !== null">
          · 电池 {{ overview.summary.latest_battery_temp }}°C
        </template>
      </small>
    </div>
    <div class="kpi-card">
      <span>底盘与环境</span>
      <strong>{{ overview.summary.latest_chassis_mode || '—' }}</strong>
      <small>
        遇障 {{ overview.summary.obstacle_stop_events }} 次<template
          v-if="(overview.summary.rear_obstacle_events ?? 0) > 0"
        >
          · 后方障碍 {{ overview.summary.rear_obstacle_events }} 次
        </template>
        · 舵轮故障 {{ overview.summary.wheel_fault_events }}
        · 烟雾峰值 {{ overview.summary.max_smoke !== null ? overview.summary.max_smoke : '—' }}
      </small>
    </div>
    <div class="kpi-card">
      <span>操作与告警</span>
      <strong>{{ overview.summary.operation_count }} 次</strong>
      <small>
        高危 {{ overview.summary.dangerous_operation_count }} 次 · 告警 {{ overview.summary.alarm_count }} 次
      </small>
    </div>
  </section>

  <!-- 4 个功能页签 -->
  <nav class="tabs" role="tablist">
    <button type="button" role="tab" :class="{ active: mainTab === 'overview' }" @click="mainTab = 'overview'">
      运行概览
    </button>
    <button type="button" role="tab" :class="{ active: mainTab === 'trajectory' }" @click="mainTab = 'trajectory'">
      轨迹与曲线
    </button>
    <button type="button" role="tab" :class="{ active: mainTab === 'commands' }" @click="mainTab = 'commands'">
      指令统计
    </button>
    <button type="button" role="tab" :class="{ active: mainTab === 'raw' }" @click="mainTab = 'raw'">
      明细数据
    </button>
  </nav>

  <!-- 页签 1：运行概览 -->
  <section v-if="overview && mainTab === 'overview'" class="governance-layout" data-testid="analytics-governance">
    <div class="panel block-panel">
      <header class="block-head">
        <h3>数据采集通道</h3>
      </header>
      <div class="channel-grid">
        <article v-for="ch in overview.channels" :key="ch.key" class="channel-card" :data-status="ch.status">
          <div class="channel-top">
            <strong>{{ ch.name }}</strong>
            <StateChip :value="ch.status" />
          </div>
          <div class="channel-metrics">
            <span><b>{{ ch.count }}</b> 条</span>
            <span v-if="ch.avg_latency_ms !== null">延迟 <b>{{ ch.avg_latency_ms }} ms</b></span>
            <span>有效 <b>{{ ch.completeness_pct }}%</b></span>
          </div>
          <p class="channel-summary">{{ ch.summary }}</p>
          <footer class="channel-foot">
            <span>最新：{{ fmtDateTime(ch.latest_at) }}</span>
            <code class="mini-code">{{ ch.source_table }}</code>
          </footer>
        </article>
      </div>
    </div>

    <div class="governance-split">
      <!-- 左侧：运行分段 -->
      <div class="panel block-panel">
        <header class="block-head">
          <div>
            <h3>运行分段</h3>
            <p>按开机批次与停机间隔自动切分，点击查看对应轨迹。</p>
          </div>
        </header>
        <div v-if="!overview.sessions.length" class="empty-tip">当前时段无运行记录</div>
        <div v-else class="session-list">
          <button
            v-for="s in overview.sessions"
            :key="s.session_id || s.boot_id"
            type="button"
            class="session-row"
            :class="{ active: selectedSessionId === (s.session_id || s.boot_id) }"
            @click="toggleSessionFilter(s.session_id || s.boot_id)"
          >
            <div class="session-head">
              <strong>{{ fmtDateTime(s.start_at) }}</strong>
              <span class="session-dur">{{ fmtDuration(s.duration_sec) }}</span>
              <code class="mini-code">{{ s.session_id || s.boot_id.slice(0, 8) }}</code>
            </div>
            <div class="session-meta">
              <span>里程 <b>{{ s.distance_m }} m</b></span>
              <span>定位 <b>{{ s.localization_ok_pct }}%</b></span>
              <span v-if="s.min_battery !== null && s.max_battery !== null">
                电量 <b>{{ s.max_battery }}% → {{ s.min_battery }}%</b>
              </span>
              <span>{{ s.sample_count }} 帧</span>
              <span>指令 {{ s.command_count }} 条</span>
            </div>
          </button>
        </div>
      </div>

      <!-- 右侧：事件时间线 -->
      <div class="panel block-panel">
        <header class="block-head">
          <h3>事件时间线</h3>
          <div class="mini-filter-pills">
            <button
              v-for="ft in [
                ['ALL', '全部'],
                ['OPERATION', '按钮操作'],
                ['COMMAND', '控制指令'],
                ['TASK', '任务'],
                ['ALARM', '告警'],
              ]"
              :key="ft[0]"
              type="button"
              class="mini-pill"
              :class="{ active: timelineFilter === ft[0] }"
              @click="timelineFilter = ft[0] as typeof timelineFilter"
            >
              {{ ft[1] }}
            </button>
          </div>
        </header>
        <div v-if="!filteredTimeline.length" class="empty-tip">当前筛选条件下无记录</div>
        <div v-else class="timeline-list">
          <article v-for="(item, idx) in filteredTimeline" :key="`${item.occurred_at}-${idx}`" class="timeline-row">
            <div class="tl-left">
              <span class="kind-badge" :data-kind="item.kind">{{ KIND_LABELS[item.kind] }}</span>
              <time class="tl-time">{{ fmtDateTime(item.occurred_at) }}</time>
            </div>
            <div class="tl-body">
              <div class="tl-title-line">
                <strong class="tl-title">{{ fmtTimelineTitle(item).title }}</strong>
                <code
                  v-if="fmtTimelineTitle(item).code && fmtTimelineTitle(item).code !== fmtTimelineTitle(item).title"
                  class="mini-code"
                  >{{ fmtTimelineTitle(item).code }}</code
                >
                <StateChip :value="item.status" />
              </div>
              <div class="tl-sub">
                <span>{{ item.actor }}</span>
                <span v-if="item.vehicle_id">{{ item.vehicle_id }}</span>
                <span v-if="item.latency_ms !== null">回执 {{ item.latency_ms }} ms</span>
                <span v-if="item.reason" class="tl-reason">{{ fmtReason(item.reason) }}</span>
              </div>
            </div>
            <button type="button" class="evidence-btn" @click="detailDrawer = item">详情</button>
          </article>
        </div>
      </div>
    </div>
  </section>

  <!-- 页签 2：轨迹与曲线 -->
  <section v-if="overview && mainTab === 'trajectory'" class="trajectory-layout" data-testid="analytics-trajectory">
    <div v-if="selectedSessionId" class="session-banner">
      <span>当前运行段：<code>{{ selectedSessionId }}</code></span>
      <button type="button" class="secondary-button compact" @click="selectedSessionId = ''">显示全部</button>
    </div>
    <div class="chart-two-col">
      <div class="panel block-panel">
        <header class="block-head">
          <h3>二维轨迹（X-Y）</h3>
        </header>
        <div ref="trajChartEl" class="chart-box"></div>
      </div>

      <div class="panel block-panel">
        <header class="block-head">
          <h3>时序曲线</h3>
          <div class="mini-filter-pills">
            <button
              type="button"
              class="mini-pill"
              :class="{ active: chartMetric === 'pose_speed' }"
              @click="chartMetric = 'pose_speed'"
            >
              速度与坐标
            </button>
            <button
              type="button"
              class="mini-pill"
              :class="{ active: chartMetric === 'power_net' }"
              @click="chartMetric = 'power_net'"
            >
              电压与 5G
            </button>
            <button
              type="button"
              class="mini-pill"
              :class="{ active: chartMetric === 'battery_latency' }"
              @click="chartMetric = 'battery_latency'"
            >
              电量与延迟
            </button>
            <button
              type="button"
              class="mini-pill"
              :class="{ active: chartMetric === 'sensors' }"
              @click="chartMetric = 'sensors'"
            >
              烟雾与温度
            </button>
          </div>
        </header>
        <div ref="timeChartEl" class="chart-box"></div>
      </div>
    </div>
  </section>

  <!-- 页签 3：指令统计 -->
  <section v-if="overview && mainTab === 'commands'" class="commands-layout" data-testid="analytics-commands">
    <div class="panel block-panel">
      <header class="block-head">
        <h3>指令执行分布</h3>
      </header>
      <div v-if="!overview.command_breakdown.length" class="empty-tip">当前时段无指令记录</div>
      <div v-else class="cmd-analysis-split">
        <div ref="cmdChartEl" class="chart-box compact-chart"></div>
        <table class="summary-table">
          <thead>
            <tr>
              <th>指令</th>
              <th>总数</th>
              <th>接收/成功</th>
              <th>拒绝/失败</th>
              <th>成功率</th>
              <th>平均回执</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in overview.command_breakdown" :key="c.cmd">
              <td>
                <strong>{{ commandNameLabel(c.cmd) }}</strong>
                <code class="mini-code ml-1">{{ c.cmd }}</code>
              </td>
              <td>{{ c.total }}</td>
              <td class="text-ok">{{ c.succeeded }}</td>
              <td class="text-danger">{{ c.failed }}</td>
              <td><b>{{ c.success_pct }}%</b></td>
              <td>{{ c.avg_ack_ms !== null ? `${c.avg_ack_ms} ms` : '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="panel data-panel">
      <header class="block-head pad-head">
        <h3>指令回执记录</h3>
      </header>
      <DataTable
        :rows="rawRows"
        :loading="rawLoading"
        empty="当前时段无控制指令"
        :columns="[
          { key: 'issued_at', label: '下发时间' },
          { key: 'cmd', label: '控制指令' },
          { key: 'issued_by_name', label: '操作人' },
          { key: 'lifecycle_status', label: '状态' },
          { key: 'ack_status', label: '车端回执' },
          { key: 'ack_latency_ms', label: '耗时' },
          { key: 'ack_reason', label: '说明' },
        ]"
      >
        <template #issued_at="{ value }">{{ fmtDateTime(String(value || '')) }}</template>
        <template #cmd="{ value }">
          <span class="inline-action">
            <strong>{{ commandNameLabel(String(value || '')) }}</strong>
            <code class="mini-code">{{ value }}</code>
          </span>
        </template>
        <template #lifecycle_status="{ value }"><StateChip :value="String(value || '')" /></template>
        <template #ack_status="{ value }">
          <StateChip v-if="value" :value="String(value)" />
          <span v-else class="muted-text">等待回执</span>
        </template>
        <template #ack_latency_ms="{ value }">{{ value !== null && value !== undefined ? `${value} ms` : '—' }}</template>
        <template #ack_reason="{ value }">{{ fmtReason(String(value || '')) || '—' }}</template>
      </DataTable>
    </div>
  </section>

  <!-- 页签 4：明细数据 -->
  <section v-if="overview && mainTab === 'raw'" class="panel data-panel" data-testid="analytics-raw">
    <div class="tabs sub-tabs">
      <button type="button" :class="{ active: rawTab === 'telemetry' }" @click="loadRawTable('telemetry')">
        位姿遥测
      </button>
      <button type="button" :class="{ active: rawTab === 'sensors' }" @click="loadRawTable('sensors')">
        传感与底盘
      </button>
      <button type="button" :class="{ active: rawTab === 'commands' }" @click="loadRawTable('commands')">
        控制指令
      </button>
      <button type="button" :class="{ active: rawTab === 'tasks' }" @click="loadRawTable('tasks')">
        任务记录
      </button>
    </div>
    <DataTable
      :rows="rawRows"
      :loading="rawLoading"
      empty="当前时段无明细数据"
      :columns="
        rawTab === 'telemetry'
          ? [
              { key: 'ts', label: '接收时间' },
              { key: 'x', label: 'X (m)' },
              { key: 'y', label: 'Y (m)' },
              { key: 'theta_deg', label: '航向 (°)' },
              { key: 'speed', label: '速度 (m/s)' },
              { key: 'battery', label: '电量' },
              { key: 'localization_status', label: '定位' },
              { key: 'latency_ms', label: '延迟' },
            ]
          : rawTab === 'sensors'
            ? [
                { key: 'ts', label: '接收时间' },
                { key: 'voltage', label: '电压 (V)' },
                { key: 'signal_pct', label: '信号' },
                { key: 'battery_temp', label: '电池温度' },
                { key: 'smoke', label: '烟雾' },
                { key: 'top_ir_max', label: '红外最高温' },
              ]
            : rawTab === 'commands'
              ? [
                  { key: 'issued_at', label: '下发时间' },
                  { key: 'cmd', label: '控制指令' },
                  { key: 'issued_by_name', label: '操作人' },
                  { key: 'lifecycle_status', label: '状态' },
                  { key: 'ack_status', label: '车端回执' },
                  { key: 'ack_reason', label: '说明' },
                ]
              : [
                  { key: 'created_at', label: '创建时间' },
                  { key: 'task_code', label: '任务编号' },
                  { key: 'type', label: '类型' },
                  { key: 'status', label: '状态' },
                  { key: 'progress', label: '进度' },
                  { key: 'created_by_name', label: '创建人' },
                ]
      "
    >
      <template #ts="{ value }">{{ fmtDateTime(String(value || '')) }}</template>
      <template #issued_at="{ value }">{{ fmtDateTime(String(value || '')) }}</template>
      <template #created_at="{ value }">{{ fmtDateTime(String(value || '')) }}</template>
      <template #theta_deg="{ value }">{{ value !== null && value !== undefined ? `${value}°` : '—' }}</template>
      <template #speed="{ value }">{{ value !== null && value !== undefined ? `${Number(value).toFixed(2)}` : '0.00' }}</template>
      <template #battery="{ value }">{{ value !== null && value !== undefined ? `${value}%` : '—' }}</template>
      <template #voltage="{ value }">{{ value !== null && value !== undefined ? `${value} V` : '—' }}</template>
      <template #signal_pct="{ value }">{{ value !== null && value !== undefined ? `${value}%` : '—' }}</template>
      <template #battery_temp="{ value }">{{ value !== null && value !== undefined ? `${value}°C` : '—' }}</template>
      <template #smoke="{ value }">{{ value !== null && value !== undefined ? value : '—' }}</template>
      <template #top_ir_max="{ value }">{{ value !== null && value !== undefined ? `${value}°C` : '—' }}</template>
      <template #localization_status="{ value }">{{ localizationLabel(String(value || '')) }}</template>
      <template #latency_ms="{ value }">{{ value !== null && value !== undefined ? `${value} ms` : '—' }}</template>
      <template #cmd="{ value }">
        <span class="inline-action">
          <strong>{{ commandNameLabel(String(value || '')) }}</strong>
          <code class="mini-code">{{ value }}</code>
        </span>
      </template>
      <template #lifecycle_status="{ value }"><StateChip :value="String(value || '')" /></template>
      <template #ack_status="{ value }">
        <StateChip v-if="value" :value="String(value)" />
        <span v-else class="muted-text">等待回执</span>
      </template>
      <template #ack_reason="{ value }">{{ fmtReason(String(value || '')) || '—' }}</template>
      <template #type="{ value }">{{ taskTypeLabel(String(value || '')) }}</template>
      <template #status="{ value }"><StateChip :value="String(value || '')" /></template>
      <template #progress="{ value }">{{ `${Math.round(Number(value || 0) <= 1 ? Number(value || 0) * 100 : Number(value || 0))}%` }}</template>
    </DataTable>
  </section>

  <!-- 记录详情抽屉 -->
  <div v-if="detailDrawer" class="drawer-shade" @click.self="detailDrawer = null">
    <div class="drawer-card" data-testid="analytics-evidence-drawer">
      <button type="button" class="modal-close" aria-label="关闭" @click="detailDrawer = null">×</button>
      <h2>记录详情</h2>
      <div class="evidence-headline">
        <span class="kind-badge" :data-kind="detailDrawer.kind">{{ KIND_LABELS[detailDrawer.kind] }}</span>
        <strong>{{ fmtTimelineTitle(detailDrawer).title }}</strong>
        <code class="mini-code">{{ fmtTimelineTitle(detailDrawer).code }}</code>
      </div>
      <dl class="detail-grid">
        <dt>发生时间</dt>
        <dd>{{ fmtDateTime(detailDrawer.occurred_at) }}</dd>
        <dt>操作人 / 来源</dt>
        <dd>{{ detailDrawer.actor || '—' }}</dd>
        <dt>目标车辆</dt>
        <dd>{{ detailDrawer.vehicle_id || '—' }}</dd>
        <dt>状态</dt>
        <dd>{{ stateChipLabel(detailDrawer.status) }}</dd>
        <dt v-if="detailDrawer.latency_ms !== null">回执耗时</dt>
        <dd v-if="detailDrawer.latency_ms !== null">{{ detailDrawer.latency_ms }} ms</dd>
        <dt v-if="detailDrawer.reason">说明</dt>
        <dd v-if="detailDrawer.reason">{{ fmtReason(detailDrawer.reason) }}</dd>
        <template v-for="(val, key) in detailDrawer.evidence" :key="key">
          <dt>{{ detailFieldLabel(String(key)) }}</dt>
          <dd :class="{ 'evidence-json': typeof val === 'object' && val !== null }">
            {{ val === null || val === undefined || val === '' ? '—' : typeof val === 'object' ? JSON.stringify(val, null, 2) : val }}
          </dd>
        </template>
      </dl>
    </div>
  </div>
</template>

<style scoped>
.header-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.toolbar-select {
  height: 32px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 0 10px;
  font-size: 13px;
  background: #fff;
  color: #1e293b;
}
.window-pills {
  display: inline-flex;
  background: #f1f5f9;
  border-radius: 8px;
  padding: 2px;
  gap: 2px;
}
.window-pill {
  border: none;
  background: transparent;
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
}
.window-pill.active {
  background: #146cff;
  color: #fff;
}
.analytics-kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.kpi-card {
  background: #fff;
  border: 1px solid #dee6f2;
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.kpi-card span {
  font-size: 12px;
  color: #5f6f89;
}
.kpi-card strong {
  font-size: 20px;
  font-weight: 700;
  color: #1f3254;
  font-variant-numeric: tabular-nums;
  display: flex;
  align-items: baseline;
  gap: 6px;
}
.kpi-sub-val {
  font-style: normal;
  font-size: 13px;
  font-weight: 600;
  color: #475569;
}
.kpi-card strong.accent {
  color: #146cff;
}
.kpi-card strong.ok {
  color: #059669;
}
.kpi-card strong.warn {
  color: #d97706;
}
.kpi-card small {
  font-size: 11px;
  color: #64748b;
}
.governance-layout,
.trajectory-layout,
.commands-layout {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.block-panel {
  padding: 14px 16px;
}
.block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.block-head.pad-head {
  padding: 14px 16px 0;
  margin-bottom: 8px;
}
.block-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: #1e293b;
}
.block-head p {
  margin: 3px 0 0;
  font-size: 12px;
  color: #64748b;
}
.channel-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 10px;
}
.channel-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 11px 13px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.channel-card[data-status='HEALTHY'] {
  border-left: 3px solid #10b981;
}
.channel-card[data-status='DEGRADED'] {
  border-left: 3px solid #f59e0b;
}
.channel-card[data-status='EMPTY'] {
  border-left: 3px solid #cbd5e1;
}
.channel-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.channel-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 12px;
  color: #334155;
}
.channel-summary {
  margin: 0;
  font-size: 12px;
  color: #475569;
}
.channel-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  color: #64748b;
}
.governance-split {
  display: grid;
  grid-template-columns: minmax(320px, 0.95fr) minmax(420px, 1.45fr);
  gap: 14px;
}
@media (max-width: 1100px) {
  .governance-split,
  .chart-two-col,
  .cmd-analysis-split {
    grid-template-columns: 1fr !important;
  }
}
.session-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 460px;
  overflow-y: auto;
}
.session-row {
  text-align: left;
  border: 1px solid #e2e8f0;
  background: #fff;
  border-radius: 9px;
  padding: 10px 12px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.session-row:hover {
  border-color: #93c5fd;
  background: #f8fbff;
}
.session-row.active {
  border-color: #146cff;
  background: #eff6ff;
}
.session-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
  color: #1e293b;
}
.session-dur {
  font-size: 11px;
  font-weight: 600;
  color: #146cff;
  background: #dbeafe;
  border-radius: 999px;
  padding: 1px 8px;
}
.session-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 11.5px;
  color: #475569;
}
.mini-filter-pills {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 5px;
}
.mini-pill {
  border: 1px solid #cbd5e1;
  background: #fff;
  color: #475569;
  font-size: 11.5px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 999px;
  cursor: pointer;
}
.mini-pill.active {
  background: #146cff;
  border-color: #146cff;
  color: #fff;
}
.timeline-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 460px;
  overflow-y: auto;
}
.timeline-row {
  display: grid;
  grid-template-columns: 150px 1fr auto;
  gap: 10px;
  align-items: center;
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  padding: 9px 11px;
  background: #fff;
}
.tl-left {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.tl-time {
  font-size: 11px;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}
.kind-badge {
  display: inline-block;
  width: fit-content;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
}
.kind-badge[data-kind='OPERATION'] {
  background: #eff6ff;
  color: #1d4ed8;
}
.kind-badge[data-kind='COMMAND'] {
  background: #f0fdf4;
  color: #15803d;
}
.kind-badge[data-kind='TASK'] {
  background: #fefce8;
  color: #a16207;
}
.kind-badge[data-kind='ALARM'] {
  background: #fef2f2;
  color: #b91c1c;
}
.tl-title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.tl-title {
  font-size: 13px;
  color: #0f172a;
}
.tl-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 4px;
  font-size: 11.5px;
  color: #64748b;
}
.tl-reason {
  color: #b45309;
}
.evidence-btn {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 11.5px;
  font-weight: 600;
  padding: 4px 9px;
  border-radius: 6px;
  cursor: pointer;
}
.evidence-btn:hover {
  border-color: #146cff;
  color: #146cff;
}
.mini-code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 10.5px;
  color: #64748b;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  padding: 0 5px;
}
.ml-1 {
  margin-left: 6px;
}
.chart-two-col {
  display: grid;
  grid-template-columns: 1fr 1.2fr;
  gap: 14px;
}
.chart-box {
  width: 100%;
  height: 360px;
}
.chart-box.compact-chart {
  height: 290px;
}
.session-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1e40af;
  border-radius: 9px;
  padding: 8px 14px;
  font-size: 12.5px;
}
.cmd-analysis-split {
  display: grid;
  grid-template-columns: 1.15fr 1fr;
  gap: 14px;
  align-items: start;
}
.summary-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.summary-table th,
.summary-table td {
  padding: 8px 10px;
  text-align: left;
  border-bottom: 1px solid #edf2f7;
}
.summary-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 700;
}
.text-ok {
  color: #059669;
  font-weight: 600;
}
.text-danger {
  color: #dc2626;
  font-weight: 600;
}
.inline-action {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
}
.muted-text {
  color: #94a3b8;
  font-size: 12px;
}
.sub-tabs {
  padding: 10px 14px 0;
}
.empty-tip {
  padding: 28px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
}
.evidence-headline {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
  font-size: 14px;
}
.evidence-json {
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
