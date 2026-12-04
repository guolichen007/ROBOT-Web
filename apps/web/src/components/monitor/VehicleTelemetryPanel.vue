<script setup lang="ts">
/**
 * G2-F 传感器独立状态：电池 / 烟雾 / 热成像 / 定位 / 边缘链路。
 * 每个通道独立显示状态（实时/陈旧/未知/不适用）与数值；无 Provider 一律显示 未知/不适用，
 * 绝不显示 0/false/正常。数值只在通道 CONNECTED 且新鲜时给出。
 */
import { computed } from 'vue'
import {
  CHANNEL_STALE_MS,
  CHANNEL_STATE_LABEL,
  channelLiveState,
  channelValueText,
  type ChannelLiveState,
} from '@/lib/telemetry-view'
import type { RobotState, TelemetryView } from '@/types'
import type { PoseState } from '@/lib/scene-api'

const props = defineProps<{
  robot: RobotState
  poseState: PoseState
  now?: number
}>()

const now = computed(() => props.now ?? Date.now())
const channels = computed(() => props.robot.data_channels ?? {})

function viewFresh(view: TelemetryView | null, at: number): boolean {
  if (!view?.view_received_at) return false
  const parsed = Date.parse(view.view_received_at)
  if (Number.isNaN(parsed)) return false
  return at - parsed <= CHANNEL_STALE_MS
}

interface Row {
  key: string
  label: string
  state: ChannelLiveState
  value: string
  detail: string
}

const rows = computed<Row[]>(() => {
  const robot = props.robot
  const batteryChannel = channels.value.battery
  const batteryState = channelLiveState(batteryChannel, now.value)
  // R1-TEL-01：归一化数据源视图（Ingress 权威投影）——主值与详情同一条样本；
  // 无视图时保持历史 legacy 显示路径（兼容旧 ingress/REST 快照）。
  const batteryView = (robot.battery_view as TelemetryView | null) ?? null
  const hasBatteryView = robot.battery_view != null
  const batteryFresh = viewFresh(batteryView, now.value)
  const batteryValue = batteryState === 'LIVE'
    ? hasBatteryView
      ? batteryFresh && batteryView?.value != null
        ? `${channelValueText(batteryView.value)} %`
        : '未知'
      : channelValueText(robot.battery ?? null)
    : '未知'
  const batteryDetail = !hasBatteryView
    ? (robot.battery_info as Record<string, unknown> | null)
      ? `电压 ${channelValueText((robot.battery_info as Record<string, unknown>).battery_voltage as number | null | undefined)} V · ` +
        `温度 ${channelValueText((robot.battery_info as Record<string, unknown>).battery_temperature as number | null | undefined)} ℃ · ` +
        `容量 ${channelValueText((robot.battery_info as Record<string, unknown>).battery_capacity as number | null | undefined)} Ah · ` +
        `循环 ${channelValueText((robot.battery_info as Record<string, unknown>).battery_cycle_count as number | null | undefined)}`
      : '结构化字段未上报'
    : !batteryFresh
      ? '样本已陈旧'
      : batteryView?.source === 'typed' && batteryView.detail
        ? `电压 ${channelValueText(batteryView.detail.battery_voltage as number | null | undefined)} V · ` +
          `温度 ${channelValueText(batteryView.detail.battery_temperature as number | null | undefined)} ℃ · ` +
          `容量 ${channelValueText(batteryView.detail.battery_capacity as number | null | undefined)} Ah · ` +
          `循环 ${channelValueText(batteryView.detail.battery_cycle_count as number | null | undefined)}`
        : batteryView?.source === 'legacy'
          ? '数值来源 legacy（无结构化详情）'
          : '结构化字段未上报'

  const smokeChannel = channels.value.smoke
  const smokeState = channelLiveState(smokeChannel, now.value)
  const smokeView = (robot.smoke_view as TelemetryView | null) ?? null
  const hasSmokeView = robot.smoke_view != null
  const smokeFresh = viewFresh(smokeView, now.value)
  const smokeValue = smokeState === 'LIVE'
    ? hasSmokeView
      ? smokeFresh && smokeView?.value != null
        ? smokeView.source === 'typed'
          ? `比例 ${channelValueText(smokeView.value)}`
          : channelValueText(smokeView.value)
        : '未知'
      : channelValueText(robot.smoke ?? null)
    : '未知'
  const smokeDetail = !hasSmokeView
    ? (robot.smog_status as Record<string, unknown> | null)
      ? `原始值 ${channelValueText((robot.smog_status as Record<string, unknown>).raw_value as number | null | undefined)} · ` +
        `报警 ${(robot.smog_status as Record<string, unknown>).alarm === true ? '是' : (robot.smog_status as Record<string, unknown>).alarm === false ? '否' : '未知'}`
      : '结构化字段未上报'
    : !smokeFresh
      ? '样本已陈旧'
      : smokeView?.source === 'typed' && smokeView.detail
        ? `原始值 ${channelValueText(smokeView.detail.raw_value as number | null | undefined)} · ` +
          `报警 ${smokeView.detail.alarm === true ? '是' : smokeView.detail.alarm === false ? '否' : '未知'}`
        : smokeView?.source === 'legacy'
          ? '数值来源 legacy（无结构化详情）'
          : '结构化字段未上报'

  const thermalChannel = channels.value.thermal
  const thermalState = channelLiveState(thermalChannel, now.value)
  const thermalValue =
    thermalState === 'LIVE' ? channelValueText(robot.thermal?.value ?? null) : '未知'
  const thermalDetail = robot.thermal
    ? `接收 ${robot.thermal.received_at ?? '未知'}`
    : '热成像 Provider 未上报'

  const pose = props.poseState
  const poseLabel: Record<string, string> = {
    LIVE: '实时',
    UNVERIFIED: '未核实',
    STALE: '陈旧',
    OFFLINE: '离线',
    UNKNOWN: '未知',
    HIDDEN: '隐藏',
  }
  const poseChannelState: ChannelLiveState =
    pose === 'LIVE'
      ? 'LIVE'
      : pose === 'STALE' || pose === 'OFFLINE' || pose === 'UNVERIFIED'
        ? 'STALE'
        : 'UNKNOWN'

  const edgeState: ChannelLiveState =
    robot.online_state === 'ONLINE'
      ? channelLiveState(
          { channel: 'edge', support_state: 'CONNECTED', quality: 'GOOD', source_kind: 'PLATFORM', last_received_at: robot.server_received_at ?? robot.last_seen_at ?? null },
          now.value,
        )
      : 'UNKNOWN'
  const edgeValue = robot.online_state === 'ONLINE' ? '在线' : '未知'

  return [
    { key: 'battery', label: '电池', state: batteryState, value: batteryValue, detail: batteryDetail },
    { key: 'smoke', label: '烟雾', state: smokeState, value: smokeValue, detail: smokeDetail },
    { key: 'thermal', label: '热成像', state: thermalState, value: `${thermalValue}${thermalState === 'LIVE' ? ' ℃' : ''}`, detail: thermalDetail },
    { key: 'localization', label: '定位', state: poseChannelState, value: poseLabel[pose] ?? '未知', detail: `状态 ${pose}` },
    { key: 'edge', label: '边缘链路', state: edgeState, value: edgeValue, detail: `最后接收 ${robot.server_received_at ?? '未知'}` },
  ]
})
</script>

<template>
  <details class="telemetry-panel" data-testid="vehicle-telemetry">
    <summary class="telemetry-title" data-testid="telemetry-toggle">传感器状态</summary>
    <table class="telemetry-table">
      <tbody>
        <tr v-for="row in rows" :key="row.key" :data-testid="`telemetry-${row.key}`">
          <th scope="row">{{ row.label }}</th>
          <td class="telemetry-state" :class="`state-${row.state.toLowerCase()}`" :data-testid="`telemetry-${row.key}-state`">
            {{ CHANNEL_STATE_LABEL[row.state] }}
          </td>
          <td class="telemetry-value" :data-testid="`telemetry-${row.key}-value`">{{ row.value }}</td>
          <td class="telemetry-detail" :title="row.detail" :data-testid="`telemetry-${row.key}-detail`">{{ row.detail }}</td>
        </tr>
      </tbody>
    </table>
  </details>
</template>

<style scoped>
.telemetry-panel {
  border: 1px solid #dfe6ef;
  border-radius: 8px;
  padding: 4px 12px;
  background: #ffffff;
  min-width: 0;
  max-width: 100%;
}
.telemetry-title {
  margin: 4px 0;
  font-size: 13px;
  color: #33415c;
  cursor: pointer;
  user-select: none;
  list-style-position: inside;
}
.telemetry-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  table-layout: fixed;
}
.telemetry-table th {
  text-align: left;
  font-weight: 600;
  color: #33415c;
  padding: 3px 6px 3px 0;
  width: 64px;
}
.telemetry-table td {
  padding: 3px 6px;
  color: #33415c;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.telemetry-value {
  font-variant-numeric: tabular-nums;
  width: 56px;
}
.telemetry-detail {
  color: #6b7a90;
}
.state-live {
  color: #1e7d32;
  font-weight: 600;
}
.state-stale {
  color: #b26a00;
}
.state-unknown {
  color: #6b7a90;
}
.state-unavailable {
  color: #6b7a90;
  font-style: italic;
}
</style>
