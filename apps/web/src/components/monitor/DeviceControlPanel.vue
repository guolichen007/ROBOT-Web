<script setup lang="ts">
import { computed, ref } from 'vue'
import VehicleAgentControls from '@/components/monitor/VehicleAgentControls.vue'
import type { AgentCommands } from '@/composables/useAgentCommands'
import type { ActionState } from '@/composables/useOperationReadiness'
import type { ParkingSlot } from '@/types'
import {
  DEVICE_QUALITY_LABEL,
  defaultFirebotDevices,
  type DevicePresentation,
} from '@/lib/device-presentation'

/**
 * WEB-R1C 设备页签：车辆启动/关闭 + 防火罩 展开/停止/回收 + 实际反馈。
 * 可用性只来自服务端 OperationReadiness（start_vehicle / shutdown_vehicle / fire_shield_*）；
 * 未接通的动作显示服务端给出的不可用原因。防火罩没有车端驱动与限位反馈来源：
 * 位置与限位一律显示“未知/未接入”，绝不显示“已展开/已回收”。
 * W4 §7.2：新增消防机械统一设备分组（伸缩杆/水阀/前后升降/门帘）。全部为合同候选展示：
 * 无真实端点、按钮恒禁用并说明原因、反馈恒 UNKNOWN；SIM 反馈 fixture 明确「模拟设备反馈」。
 *
 * WEB-HMI-UI-01：每台设备标题与「详情」入口同行（详情小字号右对齐）；默认折叠全部详细
 * 说明与反馈数据，点击详情展开完整状态/反馈来源/限位/互锁/不可用原因；设备不可用、控制
 * 冻结等关键原因仍以简短状态标识常驻显示，车辆离线提示保留。按钮组恒横向单行。
 */
const props = defineProps<{
  protocolBound: boolean
  commands: AgentCommands
  selectedSlotId: string | null
  slots: ParkingSlot[]
  actionState: (action: string) => ActionState
  /** W4：默认冻结投影；测试注入 SIM fixture 验证渲染（不代表实体动作通过） */
  devices?: DevicePresentation[]
}>()
const fireDevices = computed(() => props.devices ?? defaultFirebotDevices())

const power = computed(() =>
  [
    { action: 'start_vehicle', label: '启动' },
    { action: 'shutdown_vehicle', label: '关闭' },
  ].map((item) => ({ ...item, state: props.actionState(item.action) })),
)
const shield = computed(() =>
  [
    { action: 'fire_shield_open', label: '展开' },
    { action: 'fire_shield_stop', label: '停止' },
    { action: 'fire_shield_close', label: '回收' },
  ].map((item) => ({ ...item, state: props.actionState(item.action) })),
)
const shieldReason = computed(() =>
  [...new Set(shield.value.flatMap((item) => item.state.labels))].join('、'),
)
const powerReason = computed(() => [...new Set(power.value.flatMap((item) => item.state.labels))].join('、'))

// WEB-HMI-UI-01：每个设备的详情区默认折叠；关键原因（简短状态标识）常驻不折叠。
const openDetails = ref<Set<string>>(new Set())
function isOpen(id: string): boolean {
  return openDetails.value.has(id)
}
function toggleDetail(id: string) {
  const next = new Set(openDetails.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  openDetails.value = next
}
</script>

<template>
  <section class="device-tab" aria-label="设备操作">
    <section class="device-block" data-testid="device-power">
      <div class="device-block-head">
        <h3>车辆</h3>
        <button
          type="button"
          class="device-detail-toggle"
          data-testid="device-detail-toggle-power"
          :aria-expanded="isOpen('power')"
          aria-controls="device-power-detail"
          @click="toggleDetail('power')"
        >
          详情
        </button>
      </div>
      <VehicleAgentControls
        v-if="protocolBound"
        :commands="commands"
        :actions="['start', 'close']"
        :selected-slot-id="selectedSlotId"
        :slots="slots"
        :detail-open="isOpen('power')"
      />
      <template v-else>
        <div class="device-actions device-actions--single-row" data-device-action-count="2">
          <button
            v-for="item in power"
            :key="item.action"
            type="button"
            :data-device-action="item.action"
            :disabled="!item.state.allowed"
            :aria-describedby="'device-power-reason'"
          >
            {{ item.label }}
          </button>
        </div>
        <small id="device-power-reason" data-testid="device-power-reason" class="device-reason">{{
          powerReason || '—'
        }}</small>
      </template>
    </section>
    <section class="device-block" data-testid="device-fire-shield">
      <div class="device-block-head">
        <h3>防火罩</h3>
        <button
          type="button"
          class="device-detail-toggle"
          data-testid="device-detail-toggle-fire-shield"
          :aria-expanded="isOpen('fire-shield')"
          aria-controls="device-fire-shield-detail"
          @click="toggleDetail('fire-shield')"
        >
          详情
        </button>
      </div>
      <div class="device-actions device-actions--single-row" data-device-action-count="3">
        <button
          v-for="item in shield"
          :key="item.action"
          type="button"
          :data-device-action="item.action"
          :disabled="!item.state.allowed"
          :aria-describedby="'device-shield-reason'"
        >
          {{ item.label }}
        </button>
      </div>
      <small id="device-shield-reason" data-testid="device-shield-reason" class="device-reason">{{
        shieldReason || '—'
      }}</small>
      <div
        id="device-fire-shield-detail"
        data-testid="device-fire-shield-detail"
        v-show="isOpen('fire-shield')"
        class="device-detail"
      >
        <dl class="device-feedback" aria-label="防火罩实际反馈">
          <div>
            <dt>位置</dt>
            <dd data-quality="UNKNOWN">未知</dd>
          </div>
          <div>
            <dt>开到位限位</dt>
            <dd data-quality="UNKNOWN">--</dd>
          </div>
          <div>
            <dt>关到位限位</dt>
            <dd data-quality="UNKNOWN">--</dd>
          </div>
          <div>
            <dt>反馈来源</dt>
            <dd data-quality="NOT_CONNECTED">未接入（无车端驱动/限位合同）</dd>
          </div>
        </dl>
      </div>
    </section>
    <!-- W4 §7.2 消防机械统一分组：全部合同候选，无真实端点/反馈 -->
    <section
      v-for="d in fireDevices"
      :key="d.deviceId"
      class="device-block"
      :data-testid="`device-${d.deviceId}`"
    >
      <div class="device-block-head">
        <h3>
          {{ d.label }}
          <span v-if="d.simulated" class="sim-badge" data-testid="sim-badge">模拟设备反馈</span>
        </h3>
        <button
          type="button"
          class="device-detail-toggle"
          :data-testid="`device-detail-toggle-${d.deviceId}`"
          :aria-expanded="isOpen(d.deviceId)"
          :aria-controls="`device-${d.deviceId}-detail`"
          @click="toggleDetail(d.deviceId)"
        >
          详情
        </button>
      </div>
      <div
        class="device-actions device-actions--single-row"
        :data-device-action-count="d.availableActions.length"
      >
        <button
          v-for="item in d.availableActions"
          :key="item.key"
          type="button"
          :data-device-action="item.key"
          :disabled="!item.allowed"
          :aria-describedby="`device-${d.deviceId}-reason`"
        >
          {{ item.label }}
        </button>
      </div>
      <small
        :id="`device-${d.deviceId}-reason`"
        :data-testid="`device-${d.deviceId}-reason`"
        class="device-reason"
        >{{ [...new Set(d.availableActions.flatMap((a) => a.reasons))].join('、') || '—' }}</small
      >
      <div
        :id="`device-${d.deviceId}-detail`"
        :data-testid="`device-${d.deviceId}-detail`"
        v-show="isOpen(d.deviceId)"
        class="device-detail"
      >
        <dl class="device-feedback" :aria-label="`${d.label}反馈`">
          <div>
            <dt>状态</dt>
            <dd :data-quality="d.quality" data-testid="device-state">
              {{ d.feedbackState ?? DEVICE_QUALITY_LABEL[d.quality] }}
            </dd>
          </div>
          <div>
            <dt>最近观测</dt>
            <dd>
              {{
                d.observedAt ? new Date(d.observedAt).toLocaleTimeString('zh-CN', { hour12: false }) : '--'
              }}
            </dd>
          </div>
          <div>
            <dt>当前操作</dt>
            <dd>{{ d.pendingOperationId ?? '--' }}</dd>
          </div>
          <div>
            <dt>来源</dt>
            <dd :data-quality="d.simulated ? 'SIM' : 'NOT_CONNECTED'">
              {{ d.simulated ? 'SIM 反馈（不代表实体动作通过）' : '未接入（无车端驱动/限位合同）' }}
            </dd>
          </div>
          <div>
            <dt>不可用原因</dt>
            <dd>{{ [...new Set(d.availableActions.flatMap((a) => a.reasons))].join('、') || '—' }}</dd>
          </div>
          <div v-if="d.note">
            <dt>说明</dt>
            <dd>{{ d.note }}</dd>
          </div>
        </dl>
      </div>
    </section>
  </section>
</template>

<style scoped>
.sim-badge {
  margin-left: 8px;
  padding: 0 6px;
  border-radius: 4px;
  background: var(--yd-warning-soft);
  color: #9a5a00;
  font-size: 12px;
  font-weight: 600;
}
</style>
