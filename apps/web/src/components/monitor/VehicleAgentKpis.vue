<script setup lang="ts">
/**
 * R002-R11 A1：battery/smoke KPI 一律消费 lib/telemetry-view.ts 唯一 selector
 * （Ingress battery_view/smoke_view 权威投影），禁止直读
 * agent_state.telemetry.battery/smog 或 robot.battery/robot.smoke。
 * 每张卡片带 data-source / data-freshness 证据属性供 Playwright 断言来源一致。
 */
import { smokeLabel, smokeSemantics } from '@/lib/measurements'
import { computed } from 'vue'
import { useMonitorStore } from '@/stores/monitor'
import { useSystemClock } from '@/composables/useSystemClock'
import { agentFreshness, metric } from '@/lib/vehicle-agent'
import {
  channelValueText,
  selectTelemetryGroup,
  TELEMETRY_FRESHNESS_LABEL,
  TELEMETRY_SOURCE_LABEL,
  type TelemetrySensorSelection,
} from '@/lib/telemetry-view'

const monitor = useMonitorStore()
const { now } = useSystemClock()
const nowMs = computed(() => now.value?.getTime() ?? Date.now())
const freshness = computed(() =>
  agentFreshness(monitor.robot, monitor.connected, nowMs.value),
)
const simulated = computed(() => monitor.robot?.simulation?.simulated === true)

const telemetry = computed(() => {
  const robot = monitor.robot
  const v1 = robot?.agent_protocol === 'VEHICLE_AGENT_V1'
  // V1 无 data_channel 合同：legacy 组新鲜度用 agent freshness 显式判定
  const v1Fresh = freshness.value.stale === false ? true : false
  return selectTelemetryGroup(
    {
      batteryView: robot?.battery_view,
      smokeView: robot?.smoke_view,
      batteryChannel: robot?.data_channels?.battery,
      smokeChannel: robot?.data_channels?.smoke,
      rawBattery: v1 ? robot?.agent_state?.telemetry?.battery?.percentage : robot?.battery,
      rawSmoke: v1 ? robot?.agent_state?.telemetry?.smog?.percentage : (robot?.smoke ?? null),
      legacyFreshBattery: v1 ? v1Fresh : null,
      legacyFreshSmoke: v1 ? v1Fresh : null,
    },
    nowMs.value,
  )
})

function sensorNote(s: TelemetrySensorSelection): string {
  return `服务器数据 · ${TELEMETRY_SOURCE_LABEL[s.source]} · ${TELEMETRY_FRESHNESS_LABEL[s.freshness]}`
}

const cards = computed(() => {
  const robot = monitor.robot
  const v1 = robot?.agent_protocol === 'VEHICLE_AGENT_V1'
  const chassis = robot?.agent_state?.status?.programs?.chassis
  const state = !freshness.value.online
    ? '离线'
    : v1
      ? robot?.agent_state?.status?.online !== true
        ? '--'
        : chassis === true || chassis === 'running' || chassis === 'ready'
          ? '已启动'
          : chassis === false || chassis === 'stopped'
            ? '未启动'
            : '--'
      : '在线'
  // G3-R2 硬件契约：不配置独立红外测温传感器 → 首页固定四项指标，不含温度卡片。
  // 即使后端仍收到历史/兼容 telemetry.thermal 或 top_ir，也不在此展示（热成像视频另由 VideoSurveillancePanel 承载）。
  const battery = telemetry.value.battery
  const smoke = telemetry.value.smoke
  return [
    {
      key: 'state',
      label: '智能车状态',
      value: state,
      stale: v1 ? freshness.value.statusStale : !freshness.value.online,
    },
    {
      key: 'battery',
      label: '电池',
      value: metric(battery.value, '%'),
      stale: battery.freshness !== 'FRESH',
      source: battery.source,
      freshness: battery.freshness,
      note: battery.freshness === 'FRESH' ? sensorNote(battery) : null,
    },
    {
      key: 'smoke',
      // Canonical 1.3 sensor.smoke 无已验证单位：在标签上常显，避免被误读为 % 或 ppm
      // WEB-R3: label/unit from the server measurement semantics (lib/measurements.ts)
      label: v1 ? '烟雾' : smokeLabel(robot),
      // V1 合同字段为 smog.percentage（0–100）；Canonical 1.3 sensor.smoke 单位未定义 → 不加单位
      value:
        smoke.freshness === 'FRESH' && smoke.value != null
          ? smoke.source === 'typed'
            ? `比例 ${channelValueText(smoke.value)}`
            : v1
              ? metric(smoke.value, '%')
              : metric(smoke.value)
          : '--',
      unitNote: v1 || smokeSemantics(robot).unit_verified ? '' : '单位待验证',
      stale: smoke.freshness !== 'FRESH',
      source: smoke.source,
      freshness: smoke.freshness,
      note: smoke.freshness === 'FRESH' ? sensorNote(smoke) : null,
    },
    {
      key: 'link',
      label: '通信状态 / 接收延迟',
      value: freshness.value.online ? metric(robot?.agent_state?.receive_latency_ms, 'ms') : '未连接',
      stale: !freshness.value.online,
    },
  ]
})
</script>

<template>
  <p v-if="simulated" class="hmi-sim-banner" role="note" data-testid="simulated-source-banner">
    SIMULATED · 模拟数据源（{{ monitor.robot?.vehicle_id }}）——非真实车辆/传感器
  </p>
  <section class="hmi-kpis" aria-label="车辆实时指标">
    <article
      v-for="card in cards"
      :key="card.key"
      class="panel hmi-kpi"
      :data-stale="card.stale"
      :data-kpi="card.key"
      :data-source="card.source"
      :data-freshness="card.freshness"
    >
      <span>{{ card.label }}</span>
      <strong
        :data-unknown="card.value === '--' ? 'true' : 'false'"
        :data-testid="`kpi-${card.key}-value`"
        >{{ card.value === '--' ? '未知' : card.value }}</strong
      >
      <small>{{
        card.value === '--'
          ? '无数据'
          : card.stale
            ? '陈旧 / 离线'
            : simulated
              ? '模拟数据（SIMULATED）'
              : card.note
                ? card.note
                : 'unitNote' in card && card.unitNote
                  ? `服务器数据 · ${card.unitNote}`
                  : '服务器数据'
      }}</small>
    </article>
  </section>
</template>
