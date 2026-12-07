<script setup lang="ts">
/**
 * G2-F 传感器独立状态：电池 / 烟雾 / 热成像 / 定位 / 边缘链路。
 * 每个通道独立显示状态（实时/陈旧/未知/不适用）与数值；无 Provider 一律显示 未知/不适用，
 * 绝不显示 0/false/正常。数值只在通道 CONNECTED 且新鲜时给出。
 *
 * R002-R11 A1：battery/smoke 主值与详情一律来自 lib/telemetry-view.ts 的唯一
 * selector（Ingress battery_view/smoke_view 权威投影）。禁止在本组件直读
 * robot.battery / robot.smoke / agent_state.telemetry.*。
 */
import { computed } from 'vue'
import {
  CHANNEL_STATE_LABEL,
  channelLiveState,
  channelValueText,
  selectTelemetryGroup,
  type ChannelLiveState,
} from '@/lib/telemetry-view'
import { useSystemClock } from '@/composables/useSystemClock'
import type { RobotState } from '@/types'
import type { PoseState } from '@/lib/scene-api'

const props = defineProps<{
  robot: RobotState
  poseState: PoseState
  now?: number
}>()

// R002-R11 A1：新鲜度必须随当前时间实时重派生（每秒跳动时钟）。
// 一次性缓存 Date.now() 会让晚到的视图时间戳被误判为“未来时钟偏斜”或长期陈旧。
const { now: clockNow } = useSystemClock()
const now = computed(() => props.now ?? clockNow.value?.getTime() ?? Date.now())
const channels = computed(() => props.robot.data_channels ?? {})

const telemetry = computed(() =>
  selectTelemetryGroup(
    {
      batteryView: props.robot.battery_view,
      smokeView: props.robot.smoke_view,
      batteryChannel: channels.value.battery,
      smokeChannel: channels.value.smoke,
      rawBattery: props.robot.battery ?? null,
      rawSmoke: props.robot.smoke,
    },
    now.value,
  ),
)

interface Row {
  key: string
  label: string
  state: ChannelLiveState
  value: string
  detail: string
}

const rows = computed<Row[]>(() => {
  const robot = props.robot
  const battery = telemetry.value.battery
  const batteryState: ChannelLiveState =
    battery.freshness === 'FRESH'
      ? 'LIVE'
      : battery.channelState === 'UNAVAILABLE'
        ? 'UNAVAILABLE'
        : battery.freshness === 'STALE'
          ? 'STALE'
          : 'UNKNOWN'
  const batteryValue =
    battery.freshness === 'FRESH' && battery.value != null
      ? battery.viewReceivedAt
        ? `${channelValueText(battery.value)} %`
        : channelValueText(battery.value)
      : '未知'
  const batteryInfo = robot.battery_info as Record<string, unknown> | null
  const batteryDetail = battery.groupDemoted
    ? '页面已选择 typed 样本组，本通道无新鲜 typed 样本（不显示 legacy 数值）'
    : battery.viewSuppressed
      ? '样本已陈旧'
      : battery.freshness === 'FRESH' && battery.source === 'typed' && battery.detail
        ? `电压 ${channelValueText(battery.detail.battery_voltage as number | null | undefined)} V · ` +
          `温度 ${channelValueText(battery.detail.battery_temperature as number | null | undefined)} ℃ · ` +
          `容量 ${channelValueText(battery.detail.battery_capacity as number | null | undefined)} Ah · ` +
          `循环 ${channelValueText(battery.detail.battery_cycle_count as number | null | undefined)}`
        : battery.freshness === 'FRESH' && battery.source === 'legacy'
          ? battery.viewReceivedAt
            ? '数值来源 legacy（无结构化详情）'
            : batteryInfo
              ? `电压 ${channelValueText(batteryInfo.battery_voltage as number | null | undefined)} V · ` +
                `温度 ${channelValueText(batteryInfo.battery_temperature as number | null | undefined)} ℃ · ` +
                `容量 ${channelValueText(batteryInfo.battery_capacity as number | null | undefined)} Ah · ` +
                `循环 ${channelValueText(batteryInfo.battery_cycle_count as number | null | undefined)}`
              : '结构化字段未上报'
          : '结构化字段未上报'

  const smoke = telemetry.value.smoke
  const smokeState: ChannelLiveState =
    smoke.freshness === 'FRESH'
      ? 'LIVE'
      : smoke.channelState === 'UNAVAILABLE'
        ? 'UNAVAILABLE'
        : smoke.freshness === 'STALE'
          ? 'STALE'
          : 'UNKNOWN'
  const smokeValue =
    smoke.freshness === 'FRESH' && smoke.value != null
      ? smoke.source === 'typed'
        ? `比例 ${channelValueText(smoke.value)}`
        : channelValueText(smoke.value)
      : '未知'
  const smogStatus = robot.smog_status as Record<string, unknown> | null
  const smokeDetail = smoke.groupDemoted
    ? '页面已选择 typed 样本组，本通道无新鲜 typed 样本（不显示 legacy 数值）'
    : smoke.viewSuppressed
      ? '样本已陈旧'
      : smoke.freshness === 'FRESH' && smoke.source === 'typed' && smoke.detail
        ? `原始值 ${channelValueText(smoke.detail.raw_value as number | null | undefined)} · ` +
          `报警 ${smoke.detail.alarm === true ? '是' : smoke.detail.alarm === false ? '否' : '未知'}`
        : smoke.freshness === 'FRESH' && smoke.source === 'legacy'
          ? smoke.viewReceivedAt
            ? '数值来源 legacy（无结构化详情）'
            : smogStatus
              ? `原始值 ${channelValueText(smogStatus.raw_value as number | null | undefined)} · ` +
                `报警 ${smogStatus.alarm === true ? '是' : smogStatus.alarm === false ? '否' : '未知'}`
              : '结构化字段未上报'
          : '结构化字段未上报'

  const thermalChannel = channels.value.thermal
  const thermalState = channelLiveState(thermalChannel, now.value)
  const thermalValue = thermalState === 'LIVE' ? channelValueText(robot.thermal?.value ?? null) : '未知'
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
          {
            channel: 'edge',
            support_state: 'CONNECTED',
            quality: 'GOOD',
            source_kind: 'PLATFORM',
            last_received_at: robot.server_received_at ?? robot.last_seen_at ?? null,
          },
          now.value,
        )
      : 'UNKNOWN'
  const edgeValue = robot.online_state === 'ONLINE' ? '在线' : '未知'

  return [
    { key: 'battery', label: '电池', state: batteryState, value: batteryValue, detail: batteryDetail },
    { key: 'smoke', label: '烟雾', state: smokeState, value: smokeValue, detail: smokeDetail },
    {
      key: 'thermal',
      label: '热成像',
      state: thermalState,
      value: `${thermalValue}${thermalState === 'LIVE' ? ' ℃' : ''}`,
      detail: thermalDetail,
    },
    {
      key: 'localization',
      label: '定位',
      state: poseChannelState,
      value: poseLabel[pose] ?? '未知',
      detail: `状态 ${pose}`,
    },
    {
      key: 'edge',
      label: '边缘链路',
      state: edgeState,
      value: edgeValue,
      detail: `最后接收 ${robot.server_received_at ?? '未知'}`,
    },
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
          <td
            class="telemetry-state"
            :class="`state-${row.state.toLowerCase()}`"
            :data-testid="`telemetry-${row.key}-state`"
          >
            {{ CHANNEL_STATE_LABEL[row.state] }}
          </td>
          <td class="telemetry-value" :data-testid="`telemetry-${row.key}-value`">{{ row.value }}</td>
          <td class="telemetry-detail" :title="row.detail" :data-testid="`telemetry-${row.key}-detail`">
            {{ row.detail }}
          </td>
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
