<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, errorMessage, keepaliveRequest } from '@/lib/api'
import { newUuid } from '@/lib/id'
import { useAuthStore } from '@/stores/auth'
import type { RobotState } from '@/types'

const props = withDefaults(
  defineProps<{
    robot?: RobotState
    showSafety?: boolean
    serverAllowed?: boolean | null
    compact?: boolean
    chassisMode?: 'ROS_AUTO' | 'MANUAL' | 'UNKNOWN'
  }>(),
  { showSafety: true, serverAllowed: null, compact: false, chassisMode: 'UNKNOWN' },
)
const emit = defineEmits<{ notice: [message: string, tone?: string] }>()
const auth = useAuthStore()
const lease = ref<{ lease_id: string; control_session_id: string; expires_at: string } | null>(null)
const activeDirection = ref('')
const seq = ref(0)
const busy = ref(false)
const acquiringLease = ref(false)
const lastRttMs = ref<number | null>(null)
const signalDegraded = ref(false)
const signalTripReason = ref('')
let pulseTimer = 0
let jogStopTimer = 0
let pulseInFlight = false
let consecutiveErrors = 0
let pointerHeld = false
let pressStartedAt = 0
const TAP_JOG_THRESHOLD_MS = 320
const TAP_JOG_DURATION_MS = 750
const HIGH_RTT_WARN_MS = 350
const HIGH_RTT_CUTOFF_MS = 900
const MAX_CONSECUTIVE_ERRORS = 2

const DIRECTION_LABELS: Record<string, string> = {
  forward: '前进',
  backward: '后退',
  strafe_left: '左移',
  strafe_right: '右移',
  rotate_left: '左旋',
  rotate_right: '右旋',
}

const supports = (command: string): boolean => Boolean(props.robot?.supported_commands?.includes(command))
const safetyReady = (command: string): boolean => props.robot?.safety_command_ready?.[command] === true
// WEB-R1C: on the console the server OperationReadiness.manual_control decision is REQUIRED on top
// of the local checks (it can only restrict further; null = standalone use outside the console).
const available = computed(
  () =>
    props.serverAllowed !== false &&
    props.robot?.online_state === 'ONLINE' &&
    !props.robot.estop_active &&
    props.robot.manual_control_ready === true &&
    supports('manual_control'),
)

async function acquire(): Promise<boolean> {
  if (lease.value) return true
  if (acquiringLease.value) return false
  if (!auth.can('robot.control.manual')) {
    emit('notice', '无手动控制权限，未申请控制租约', 'danger')
    return false
  }
  if (props.chassisMode === 'MANUAL') {
    emit('notice', '当前底盘为硬件遥控器手动模式 (0)，云端遥控需在 ROS 模式 (3) 下操作，请先切回 ROS 模式 (3)', 'danger')
    return false
  }
  if (!available.value) {
    emit('notice', '机器人离线、陈旧或处于急停状态，无法手动控制', 'danger')
    return false
  }
  acquiringLease.value = true
  try {
    lease.value = (
      await api.post(`/robots/${props.robot?.vehicle_id}/manual-lease`, {
        control_session_id: newUuid(),
      })
    ).data
    emit('notice', `已获得 ${props.robot?.vehicle_id || '当前车辆'} 手动控制租约`, 'ok')
    return true
  } catch (error) {
    const msg = errorMessage(error)
    if (msg.includes('ACTIVE_TASK_CONFLICT') || msg.includes('存在自动任务')) {
      emit('notice', '检测到残留任务状态，请先点击「停止/清除任务」将运行态归零后再遥控', 'danger')
    } else {
      emit('notice', msg, 'danger')
    }
    return false
  } finally {
    acquiringLease.value = false
  }
}

const signalBadge = computed(() => {
  if (signalTripReason.value) {
    return { text: signalTripReason.value, tone: 'bad' as const }
  }
  if (lastRttMs.value == null) {
    return { text: '链路待测', tone: 'muted' as const }
  }
  if (lastRttMs.value >= HIGH_RTT_WARN_MS || signalDegraded.value) {
    return { text: `延迟 ${lastRttMs.value}ms · 降速保护`, tone: 'warn' as const }
  }
  return { text: `链路 ${lastRttMs.value}ms · 稳定`, tone: 'ok' as const }
})

function vector(direction: string): { linear: number; lateral: number; angular: number } {
  const profile = props.robot?.motion_profile
  // 工业遥操安全：高延迟 (>350ms) 时自动降速至 55%，防止延迟导致刹停距离拉长
  const speedScale = signalDegraded.value ? 0.55 : 1.0
  const forward = (profile?.max_manual_forward_mps ?? 0) * speedScale
  const reverse = (profile?.reverse_allowed ? (profile.max_manual_reverse_mps ?? 0) : 0) * speedScale
  const lateral = Math.min(0.4, (profile?.max_manual_forward_mps ?? 0) || 0.4) * speedScale
  const angular = (profile?.max_manual_angular_radps ?? 0) * speedScale
  return (
    {
      forward: { linear: forward, lateral: 0, angular: 0 },
      backward: { linear: -reverse, lateral: 0, angular: 0 },
      strafe_left: { linear: 0, lateral, angular: 0 },
      strafe_right: { linear: 0, lateral: -lateral, angular: 0 },
      rotate_left: { linear: 0, lateral: 0, angular },
      rotate_right: { linear: 0, lateral: 0, angular: -angular },
      left: { linear: 0, lateral: 0, angular },
      right: { linear: 0, lateral: 0, angular: -angular },
    }[direction] || { linear: 0, lateral: 0, angular: 0 }
  )
}

async function pulse(): Promise<void> {
  if (!lease.value || !activeDirection.value) return
  // 资格在租约期间失效（服务端 readiness 或权限变化）→ 不再发送任何控制帧
  if (!available.value || !auth.can('robot.control.manual')) return
  // 防止慢网络下请求并发堆积乱序到达
  if (pulseInFlight) return
  pulseInFlight = true
  seq.value += 1
  const t0 = performance.now()
  try {
    await api.post(`/robots/${props.robot?.vehicle_id}/commands/manual`, {
      lease_id: lease.value.lease_id,
      control_session_id: lease.value.control_session_id,
      seq: seq.value,
      ...vector(activeDirection.value),
    })
    const rtt = Math.round(performance.now() - t0)
    lastRttMs.value = rtt
    consecutiveErrors = 0
    signalTripReason.value = ''
    signalDegraded.value = rtt >= HIGH_RTT_WARN_MS
    if (rtt >= HIGH_RTT_CUTOFF_MS) {
      signalTripReason.value = `高延迟 ${rtt}ms 已锁零`
      emit('notice', `遥控链路延迟高达 ${rtt}ms（>900ms 安全阈值），已自动锁零停车`, 'danger')
      await stopAndRelease('遥控链路高延迟安全锁零')
    }
  } catch (error) {
    consecutiveErrors += 1
    if (consecutiveErrors >= MAX_CONSECUTIVE_ERRORS) {
      signalTripReason.value = '信号中断已锁零'
      emit('notice', `控制信号连续异常（${errorMessage(error)}），已自动锁零并释放租约`, 'danger')
      await stopAndRelease('控制信号中断安全锁零')
    } else {
      signalDegraded.value = true
      emit('notice', `遥控脉冲波动（重试中）：${errorMessage(error)}`, 'warn')
    }
  } finally {
    pulseInFlight = false
  }
}

async function sendZeroPulse(): Promise<void> {
  if (!lease.value || !available.value || !auth.can('robot.control.manual')) return
  seq.value += 1
  try {
    await api.post(`/robots/${props.robot?.vehicle_id}/commands/manual`, {
      lease_id: lease.value.lease_id,
      control_session_id: lease.value.control_session_id,
      seq: seq.value,
      linear: 0,
      lateral: 0,
      angular: 0,
    })
  } catch {
    /* watchdog and stop-motion remain safety backup */
  }
}

async function stopMotionKeepLease(): Promise<void> {
  window.clearInterval(pulseTimer)
  pulseTimer = 0
  window.clearTimeout(jogStopTimer)
  jogStopTimer = 0
  const hadDir = Boolean(activeDirection.value)
  activeDirection.value = ''
  if (hadDir && lease.value) {
    await sendZeroPulse()
  }
}

async function start(direction: string): Promise<void> {
  if (acquiringLease.value) return
  window.clearTimeout(jogStopTimer)
  jogStopTimer = 0
  window.clearInterval(pulseTimer)
  pulseTimer = 0
  pointerHeld = true
  pressStartedAt = Date.now()
  if (!(await acquire())) {
    pointerHeld = false
    return
  }
  activeDirection.value = direction
  await pulse()
  pulseTimer = window.setInterval(() => void pulse(), 150)
  // 若用户是短按点击（松键发生在租约返回前），自动执行一段受控点动（~750ms）后安全停车，不吞掉点击
  if (!pointerHeld) {
    jogStopTimer = window.setTimeout(() => {
      void stopMotionKeepLease()
    }, TAP_JOG_DURATION_MS)
  }
}

function handlePointerUp(): void {
  if (!pointerHeld) return
  pointerHeld = false
  if (!activeDirection.value) return
  const heldMs = Date.now() - pressStartedAt
  // 高延迟/信号降级时禁用点动惯性续行：松键即停，遵循 ISO 3691-4 Hold-to-Run 原则
  if (!signalDegraded.value && heldMs < TAP_JOG_THRESHOLD_MS) {
    // 短按点动：补足一小段受控步进后自动回零停车（可随时点「停止」立即中断）
    const remaining = Math.max(200, TAP_JOG_DURATION_MS - heldMs)
    window.clearTimeout(jogStopTimer)
    jogStopTimer = window.setTimeout(() => {
      void stopMotionKeepLease()
    }, remaining)
    return
  }
  void stopMotionKeepLease()
}

async function stopAndRelease(reason = '手动控制结束'): Promise<void> {
  pointerHeld = false
  window.clearInterval(pulseTimer)
  pulseTimer = 0
  window.clearTimeout(jogStopTimer)
  jogStopTimer = 0
  const held = lease.value
  activeDirection.value = ''
  if (!held) return
  let message = '停止指令已发送，等待车端 ACK'
  let tone = 'warn'
  try {
    await api.post(
      `/robots/${props.robot?.vehicle_id}/commands/stop-motion`,
      {},
      { headers: { 'Idempotency-Key': newUuid() } },
    )
  } catch (error) {
    message = `停止指令未确认：${errorMessage(error)}`
    tone = 'danger'
  }
  await safeRelease(reason, false)
  emit('notice', `${message}；${reason}`, tone)
}

async function safeRelease(reason: string, notify = true): Promise<void> {
  const held = lease.value
  lease.value = null
  if (!held) return
  try {
    await api.delete(`/robots/${props.robot?.vehicle_id}/manual-lease`)
  } catch {
    /* WebSocket disconnect and server TTL remain the safety fallback. */
  }
  if (notify) emit('notice', reason)
}

function keepaliveStopAndRelease(reason: string): void {
  pointerHeld = false
  window.clearInterval(pulseTimer)
  pulseTimer = 0
  window.clearTimeout(jogStopTimer)
  jogStopTimer = 0
  activeDirection.value = ''
  const held = lease.value
  lease.value = null
  const vehicleId = props.robot?.vehicle_id
  if (!held || !vehicleId) return
  void keepaliveRequest(`/robots/${vehicleId}/commands/stop-motion`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': newUuid(),
    },
    body: '{}',
  }).catch(() => undefined)
  void keepaliveRequest(`/robots/${vehicleId}/manual-lease`, { method: 'DELETE' }).catch(() => undefined)
  emit('notice', `停止指令已发送，等待车端 ACK；${reason}`, 'warn')
}

async function emergencyStop(): Promise<void> {
  if (!safetyReady('emergency_stop')) {
    emit('notice', '服务器未就绪：急停命令不可用', 'danger')
    return
  }
  window.clearInterval(pulseTimer)
  activeDirection.value = ''
  busy.value = true
  try {
    const { data } = await api.post(
      `/robots/${props.robot?.vehicle_id}/commands/emergency-stop`,
      {},
      {
        headers: { 'Idempotency-Key': newUuid() },
      },
    )
    lease.value = null
    emit(
      'notice',
      data.lifecycle_status === 'PUBLISHED_UNCONFIRMED'
        ? '软件急停未送达/未确认'
        : '软件急停已发送，等待 ACK',
      'danger',
    )
  } catch (error) {
    emit('notice', errorMessage(error), 'danger')
  } finally {
    busy.value = false
  }
}

async function resetEstop(): Promise<void> {
  if (!safetyReady('reset_estop')) {
    emit('notice', '服务器未就绪：急停复位不可用', 'danger')
    return
  }
  try {
    await api.post(
      `/robots/${props.robot?.vehicle_id}/commands/reset-estop`,
      {},
      { headers: { 'Idempotency-Key': newUuid() } },
    )
    emit('notice', '急停复位已发送，等待 ACK', 'warn')
  } catch (error) {
    emit('notice', errorMessage(error), 'danger')
  }
}

function safetyRelease(): void {
  pointerHeld = false
  if (lease.value) void stopAndRelease('页面失焦，租约已释放')
}
function visibilityRelease(): void {
  if (document.hidden) keepaliveStopAndRelease('页面隐藏，租约已释放')
}
function pageHideRelease(): void {
  keepaliveStopAndRelease('控制页面已关闭')
}

watch(
  () => [available.value, auth.can('robot.control.manual')],
  ([isAvailable, permitted]) => {
    if (lease.value && (!isAvailable || !permitted)) void stopAndRelease('控制条件失效，租约已释放')
  },
)

onMounted(() => {
  window.addEventListener('blur', safetyRelease)
  window.addEventListener('pointerup', handlePointerUp)
  window.addEventListener('pointercancel', handlePointerUp)
  document.addEventListener('visibilitychange', visibilityRelease)
  window.addEventListener('pagehide', pageHideRelease)
})
onUnmounted(() => {
  window.clearInterval(pulseTimer)
  window.clearTimeout(jogStopTimer)
  window.removeEventListener('blur', safetyRelease)
  window.removeEventListener('pointerup', handlePointerUp)
  window.removeEventListener('pointercancel', handlePointerUp)
  document.removeEventListener('visibilitychange', visibilityRelease)
  window.removeEventListener('pagehide', pageHideRelease)
  if (lease.value) keepaliveStopAndRelease('控制页面已关闭')
})
</script>

<template>
  <section class="control-panel panel" :class="{ 'control-panel--compact': compact }">
    <div v-if="!compact" class="panel-heading">
      <div>
        <span class="eyebrow">手动控制</span>
        <h3>全向手动遥控</h3>
      </div>
      <span class="lease-state" :class="lease ? 'held' : ''">{{ lease ? '租约 HELD' : '无租约' }}</span>
    </div>
    <div v-else class="compact-manual-head">
      <strong>全向手动遥控（松键即停 / 信号保护）</strong>
      <div class="compact-manual-pills">
        <span class="signal-pill" :class="`sig-${signalBadge.tone}`" data-testid="manual-signal-badge">
          {{ signalBadge.text }}
        </span>
        <span class="lease-state" :class="lease ? 'held' : ''">
          {{ activeDirection ? `移动中：${DIRECTION_LABELS[activeDirection] || activeDirection}` : lease ? '租约就绪' : '无租约' }}
        </span>
      </div>
    </div>
    <div
      class="control-grid control-grid--omni"
      :class="{ disabled: !auth.can('robot.control.manual') || !available }"
      data-testid="manual-omni-grid"
    >
      <button
        type="button"
        class="direction rotate-left"
        :class="{ active: activeDirection === 'rotate_left' }"
        data-testid="manual-dir-rotate-left"
        :disabled="busy || !auth.can('robot.control.manual') || !available"
        @pointerdown.prevent="start('rotate_left')"
      >
        ↶<small>左旋</small>
      </button>
      <button
        type="button"
        class="direction forward"
        :class="{ active: activeDirection === 'forward' }"
        data-testid="manual-dir-forward"
        :disabled="busy || !auth.can('robot.control.manual') || !available"
        @pointerdown.prevent="start('forward')"
      >
        ↑<small>前进</small>
      </button>
      <button
        type="button"
        class="direction rotate-right"
        :class="{ active: activeDirection === 'rotate_right' }"
        data-testid="manual-dir-rotate-right"
        :disabled="busy || !auth.can('robot.control.manual') || !available"
        @pointerdown.prevent="start('rotate_right')"
      >
        ↷<small>右旋</small>
      </button>
      <button
        type="button"
        class="direction left strafe-left"
        :class="{ active: activeDirection === 'strafe_left' }"
        data-testid="manual-dir-strafe-left"
        :disabled="busy || !auth.can('robot.control.manual') || !available"
        @pointerdown.prevent="start('strafe_left')"
      >
        ←<small>左移</small>
      </button>
      <button
        type="button"
        class="direction stop"
        data-testid="manual-dir-stop"
        :disabled="
          busy || !auth.can('robot.control.stop') || !supports('stop_motion') || !safetyReady('stop_motion')
        "
        @click="stopAndRelease('停止并释放租约')"
      >
        ■<small>停止</small>
      </button>
      <button
        type="button"
        class="direction right strafe-right"
        :class="{ active: activeDirection === 'strafe_right' }"
        data-testid="manual-dir-strafe-right"
        :disabled="busy || !auth.can('robot.control.manual') || !available"
        @pointerdown.prevent="start('strafe_right')"
      >
        →<small>右移</small>
      </button>
      <button
        type="button"
        class="direction backward"
        :class="{ active: activeDirection === 'backward' }"
        data-testid="manual-dir-backward"
        :disabled="busy || !auth.can('robot.control.manual') || !available"
        @pointerdown.prevent="start('backward')"
      >
        ↓<small>后退</small>
      </button>
    </div>
    <p class="safety-note">150 ms 脉冲 · 650 ms 车端 watchdog 锁零 · &gt;350 ms 自动降速 · &gt;900 ms 自动停机</p>
    <div v-if="showSafety" class="estop-row">
      <button
        v-if="!robot?.estop_active"
        class="estop-button"
        :disabled="
          busy ||
          !auth.can('robot.control.estop') ||
          !supports('emergency_stop') ||
          !safetyReady('emergency_stop')
        "
        @click="emergencyStop"
      >
        软件急停
      </button>
      <button
        v-else
        class="reset-button"
        :disabled="
          busy ||
          !auth.can('robot.control.reset_estop') ||
          !supports('reset_estop') ||
          !safetyReady('reset_estop')
        "
        @click="resetEstop"
      >
        复位软件急停
      </button>
      <small>软件急停不等于物理急停</small>
    </div>
  </section>
</template>

<style scoped>
.compact-manual-pills {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}
.signal-pill {
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #f1f5f9;
  color: #475569;
  white-space: nowrap;
}
.signal-pill.sig-ok {
  border-color: #86efac;
  background: #ecfdf5;
  color: #15803d;
}
.signal-pill.sig-warn {
  border-color: #fcd34d;
  background: #fffbeb;
  color: #b45309;
}
.signal-pill.sig-bad {
  border-color: #fca5a5;
  background: #fef2f2;
  color: #dc2626;
}
</style>
