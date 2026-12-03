<script setup lang="ts">
/**
 * WEB-FIRST G4：车辆接入合同只读面板（能力分级 + 统一 Adapter 状态 + 准入原因）。
 * 只读：不提供任何控制入口；所有准入以服务端 OperationReadiness 为唯一权威。
 */
import { onMounted, ref } from 'vue'
import { api, errorMessage } from '@/lib/api'

const props = defineProps<{ vehicleId: string }>()

interface CapItem {
  key: string
  group: string
  label: string
  level: 'UNKNOWN' | 'DECLARED' | 'CONTRACT_VERIFIED' | 'FIELD_VERIFIED'
  evidence: string[]
}
interface Mechanism {
  key: string
  label: string
  actions: string[]
  level: string
  control_state: string
  controllable: boolean
  contract: Record<string, string>
}
interface Capabilities {
  items: CapItem[]
  mechanisms: Mechanism[]
  protocol_version: string | null
  reported_at: string | null
  rule: string
}
interface AdapterStatus {
  adapter_name: string
  protocol_version: string | null
  real_control: string
  status: {
    boot_id: string | null
    received_at: string
    detail: {
      online_state: string
      freshness: 'FRESH' | 'STALE' | 'OFFLINE' | 'UNKNOWN'
      last_seen: string | null
      estop: 'UNKNOWN' | 'ACTIVE' | 'RELEASED'
      map_identity: Record<string, string | null>
    }
  }
  operation_readiness: {
    control_frozen: boolean
    freeze_reasons: string[]
    actions: Record<string, { allowed: boolean; reasons: string[] }>
  }
  stop_semantics: Record<string, string>
}

const caps = ref<Capabilities | null>(null)
const adapter = ref<AdapterStatus | null>(null)
const error = ref('')
const loading = ref(false)

const LEVEL_LABEL: Record<string, string> = {
  UNKNOWN: '未知',
  DECLARED: '已声明（未验证）',
  CONTRACT_VERIFIED: '合同已验证',
  FIELD_VERIFIED: '现场已验证',
}
const GROUP_LABEL: Record<string, string> = {
  chassis: '底盘',
  navigation: '导航',
  sensor: '传感器',
}
const FRESH_LABEL: Record<string, string> = {
  FRESH: '新鲜',
  STALE: '过期',
  OFFLINE: '离线',
  UNKNOWN: '未知',
}
const ESTOP_LABEL: Record<string, string> = { UNKNOWN: '未知', ACTIVE: '已触发', RELEASED: '未触发' }

function groups(items: CapItem[]): [string, CapItem[]][] {
  const out = new Map<string, CapItem[]>()
  for (const i of items) out.set(i.group, [...(out.get(i.group) ?? []), i])
  return [...out.entries()]
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const id = encodeURIComponent(props.vehicleId)
    const [c, a] = await Promise.all([
      api.get(`/robots/${id}/vehicle-capabilities`),
      api.get(`/robots/${id}/adapter-status`),
    ])
    caps.value = c.data
    adapter.value = a.data
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>

<template>
  <section class="vic" data-testid="vehicle-integration-contract">
    <header class="vic-head">
      <h4>接入合同与能力分级</h4>
      <button type="button" class="secondary-button compact" :disabled="loading" @click="load">刷新</button>
    </header>
    <p v-if="error" class="inline-notice" data-theme="error">{{ error }}</p>
    <template v-if="adapter">
      <dl class="vic-status" data-testid="vic-status">
        <div>
          <dt>适配器</dt>
          <dd class="mono">{{ adapter.adapter_name }} · {{ adapter.protocol_version || '—' }}</dd>
        </div>
        <div>
          <dt>真实控制</dt>
          <dd class="warn" data-testid="vic-real-control">{{ adapter.real_control }}</dd>
        </div>
        <div>
          <dt>数据新鲜度</dt>
          <dd :data-fresh="adapter.status.detail.freshness" data-testid="vic-freshness">
            {{ FRESH_LABEL[adapter.status.detail.freshness] }}
          </dd>
        </div>
        <div>
          <dt>boot_id</dt>
          <dd class="mono">{{ adapter.status.boot_id || '未知' }}</dd>
        </div>
        <div>
          <dt>急停</dt>
          <dd :class="{ warn: adapter.status.detail.estop !== 'RELEASED' }" data-testid="vic-estop">
            {{ ESTOP_LABEL[adapter.status.detail.estop] }}
          </dd>
        </div>
        <div>
          <dt>控制冻结</dt>
          <dd>
            {{ adapter.operation_readiness.control_frozen ? '是' : '否' }}
            <small v-if="adapter.operation_readiness.freeze_reasons.length">
              （{{ adapter.operation_readiness.freeze_reasons.join('、') }}）</small
            >
          </dd>
        </div>
      </dl>
    </template>
    <template v-if="caps">
      <p class="form-hint">{{ caps.rule }}</p>
      <div class="vic-grid">
        <div v-for="[group, items] in groups(caps.items)" :key="group" class="vic-group">
          <h5>{{ GROUP_LABEL[group] ?? group }}</h5>
          <ul>
            <li v-for="i in items" :key="i.key" :data-level="i.level" :data-testid="`vic-cap-${i.key}`">
              <span>{{ i.label }}</span>
              <b>{{ LEVEL_LABEL[i.level] }}</b>
            </li>
          </ul>
        </div>
        <div class="vic-group">
          <h5>机械设备</h5>
          <ul>
            <li
              v-for="m in caps.mechanisms"
              :key="m.key"
              :data-testid="`vic-mech-${m.key}`"
              data-level="UNKNOWN"
            >
              <span>{{ m.label }}</span>
              <b
                :title="
                  Object.entries(m.contract)
                    .map(([k, v]) => `${k}=${v}`)
                    .join(' ')
                "
                >{{ m.control_state }}</b
              >
            </li>
          </ul>
          <p class="form-hint">命令/ACK/反馈/开关限位/互锁/超时/停止方式/故障状态均未验证；不可控。</p>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.vic {
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px dashed var(--yd-border-strong);
  border-radius: 8px;
}
.vic-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.vic-head h4 {
  margin: 0;
}
.vic-status {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 4px 12px;
  margin: 8px 0;
}
.vic-status dt {
  color: var(--yd-text-3, #7d8aa0);
  font-size: 12px;
}
.vic-status dd {
  margin: 0;
}
.vic-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px;
}
.vic-group h5 {
  margin: 4px 0;
}
.vic-group ul {
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 12px;
}
.vic-group li {
  display: flex;
  justify-content: space-between;
  gap: 6px;
  padding: 2px 4px;
  border-left: 3px solid #9aa7ba;
}
.vic-group li[data-level='DECLARED'] {
  border-left-color: #1d4ed8;
}
.vic-group li[data-level='CONTRACT_VERIFIED'] {
  border-left-color: #c98a00;
}
.vic-group li[data-level='FIELD_VERIFIED'] {
  border-left-color: #2e9d57;
}
.warn {
  color: #b54708;
}
.mono {
  font-family: var(--yd-font-mono, monospace);
}
[data-fresh='STALE'],
[data-fresh='OFFLINE'],
[data-fresh='UNKNOWN'] {
  color: #b54708;
}
</style>
