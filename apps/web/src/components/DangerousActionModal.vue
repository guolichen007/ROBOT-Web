<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useDangerousActionState } from '@/composables/useDangerousAction'

const { pending, cancel, confirm } = useDangerousActionState()

const safetyChecked = ref(false)
const reason = ref('')

watch(
  () => pending.value,
  () => {
    safetyChecked.value = false
    reason.value = ''
  },
)

const req = computed(() => pending.value?.request ?? null)
const isCritical = computed(() => req.value?.riskLevel === 'CRITICAL')
const canConfirm = computed(() => {
  if (!req.value) return false
  if (req.value.requireSafetyCheck && !safetyChecked.value) return false
  return true
})

function onCancel(): void {
  cancel(reason.value.trim())
}

function onConfirm(): void {
  if (!canConfirm.value) return
  confirm(reason.value.trim())
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="req"
      class="danger-modal-backdrop"
      role="alertdialog"
      aria-modal="true"
      :aria-labelledby="'danger-modal-title'"
      data-testid="dangerous-action-modal"
      :data-risk-level="req.riskLevel"
      @click.self="onCancel"
    >
      <div class="danger-modal-card" :class="{ 'is-critical': isCritical }">
        <header class="danger-modal-head">
          <div class="danger-badge-row">
            <span class="danger-level-pill" :class="isCritical ? 'critical' : 'dangerous'">
              {{ isCritical ? '高危安全操作 · CRITICAL' : '危险操作警示 · DANGEROUS' }}
            </span>
            <span v-if="req.targetName" class="danger-target-pill">目标：{{ req.targetName }}</span>
          </div>
          <h2 id="danger-modal-title">{{ req.title }}</h2>
          <p class="danger-audit-note">
            本次操作（含确认执行或取消）将强制记入不可篡改审计日志并压缩留存，用于故障与责任追溯。
          </p>
        </header>

        <div class="danger-modal-body">
          <div class="danger-consequences">
            <strong>请核实以下影响与安全风险：</strong>
            <ul>
              <li v-for="(item, idx) in req.consequences" :key="idx">{{ item }}</li>
            </ul>
          </div>

          <label v-if="req.requireSafetyCheck" class="danger-check-box" data-testid="danger-safety-check">
            <input v-model="safetyChecked" type="checkbox" />
            <span>{{ req.safetyCheckLabel || '我已通过视频监控确认现场周边无人员/障碍风险，确认继续执行' }}</span>
          </label>

          <label v-if="req.allowReason !== false" class="danger-reason-field">
            <span>操作说明 / 备注（选填，将写入审计记录）</span>
            <input
              v-model="reason"
              type="text"
              maxlength="240"
              :placeholder="req.reasonPlaceholder || '例如：现场巡检异常需要立即处置 / 演练测试'"
              data-testid="danger-reason-input"
            />
          </label>
        </div>

        <footer class="danger-modal-foot">
          <button
            type="button"
            class="danger-btn-cancel"
            data-audit-ignore
            data-testid="danger-cancel-btn"
            @click="onCancel"
          >
            取消（记入拦截日志）
          </button>
          <button
            type="button"
            class="danger-btn-confirm"
            :class="isCritical ? 'critical' : 'dangerous'"
            :disabled="!canConfirm"
            data-audit-ignore
            data-testid="danger-confirm-btn"
            @click="onConfirm"
          >
            {{ req.confirmText || '确认执行' }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.danger-modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 2000;
  background: rgba(15, 23, 42, 0.58);
  backdrop-filter: blur(3px);
  display: grid;
  place-items: center;
  padding: 20px;
}

.danger-modal-card {
  width: min(540px, 95vw);
  background: #ffffff;
  border-radius: 14px;
  border: 2px solid #f59e0b;
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.32);
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.danger-modal-card.is-critical {
  border-color: #dc2626;
}

.danger-modal-head {
  padding: 16px 20px 14px;
  background: linear-gradient(135deg, #fffbeb, #fef3c7);
  border-bottom: 1px solid #fde68a;
}

.danger-modal-card.is-critical .danger-modal-head {
  background: linear-gradient(135deg, #fef2f2, #fee2e2);
  border-bottom-color: #fecaca;
}

.danger-badge-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}

.danger-level-pill {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.03em;
}

.danger-level-pill.critical {
  background: #dc2626;
  color: #ffffff;
}

.danger-level-pill.dangerous {
  background: #d97706;
  color: #ffffff;
}

.danger-target-pill {
  font-size: 12px;
  font-weight: 600;
  color: #334155;
  background: rgba(255, 255, 255, 0.85);
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  padding: 2px 10px;
}

.danger-modal-head h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: #0f172a;
}

.danger-audit-note {
  margin: 6px 0 0;
  font-size: 12px;
  color: #475569;
  line-height: 1.45;
}

.danger-modal-body {
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.danger-consequences {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 14px;
}

.danger-consequences strong {
  display: block;
  font-size: 13px;
  color: #1e293b;
  margin-bottom: 6px;
}

.danger-consequences ul {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 13px;
  color: #334155;
  line-height: 1.45;
}

.danger-check-box {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  font-size: 13px;
  font-weight: 600;
  color: #991b1b;
  cursor: pointer;
}

.danger-check-box input {
  margin-top: 2px;
  width: 16px;
  height: 16px;
  accent-color: #dc2626;
}

.danger-reason-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: #475569;
  font-weight: 600;
}

.danger-reason-field input {
  height: 36px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 0 12px;
  font-size: 13px;
  color: #0f172a;
}

.danger-reason-field input:focus {
  outline: none;
  border-color: #2563eb;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.14);
}

.danger-modal-foot {
  padding: 12px 20px 16px;
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  border-top: 1px solid #eef2f7;
  background: #fbfdff;
}

.danger-btn-cancel {
  height: 38px;
  padding: 0 16px;
  border-radius: 8px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.danger-btn-cancel:hover {
  background: #f1f5f9;
}

.danger-btn-confirm {
  height: 38px;
  padding: 0 18px;
  border-radius: 8px;
  border: none;
  color: #ffffff;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
}

.danger-btn-confirm.critical {
  background: linear-gradient(135deg, #ef4444, #b91c1c);
}

.danger-btn-confirm.dangerous {
  background: linear-gradient(135deg, #f59e0b, #d97706);
}

.danger-btn-confirm:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
