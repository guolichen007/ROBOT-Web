<script setup lang="ts">
/**
 * WEB-FIRST G3：场景巡检计划 V2（与旧版计划分区展示）。
 *
 * - 计划只能引用 PUBLISHED 场景；保存后冻结场景身份与路线快照（服务端权威）。
 * - 执行周期：单次 / 每天 / 每周（多时刻）、IANA 时区、可选有效日期区间；预演只计算。
 * - 航点动作只做配置，能力未知显式标注；消防设备动作不在可选项中（服务端也会拒绝）。
 * - 「启用自动执行」恒禁用：服务端 /enable 恒 409 PLAN_EXECUTION_FORBIDDEN，前端不提供可用入口。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import StateChip from '@/components/StateChip.vue'
import { errorMessage } from '@/lib/api'
import { newUuid } from '@/lib/id'
import {
  ACTION_LABEL,
  CAPABILITY_LABEL,
  POLICY_LABEL,
  STATUS_LABEL,
  TIMEZONES,
  WEEKDAYS,
  copyPlan,
  createPlan,
  getPlan,
  listPlans,
  nextActionId,
  normalizeSchedule,
  planOptions,
  previewPlan,
  previewSchedule,
  sceneRoutes,
  scheduleBlocker,
  scheduleText,
  transitionPlan,
  updatePlan,
  type ActionType,
  type FailurePolicy,
  type PlanOptions,
  type PreviewResult,
  type RouteSnapshot,
  type SceneRoutes,
  type ScenePatrolPlan,
  type V2Schedule,
  type WaypointAction,
} from '@/lib/scene-plans'

const props = defineProps<{ canEdit: boolean }>()

const plans = ref<ScenePatrolPlan[]>([])
const loading = ref(false)
const listError = ref('')
const filters = reactive({ status: '', vehicle_id: '', q: '' })
const options = ref<PlanOptions | null>(null)
const notice = ref('')
const noticeTheme = ref<'ok' | 'error'>('ok')
const busy = ref(false)

// ---------------------------------------------------------------- editor state
const editorOpen = ref(false)
const editing = ref<ScenePatrolPlan | null>(null)
const createKey = ref('')
const form = reactive({
  name: '',
  description: '',
  vehicle_id: '',
  scene_id: '',
  route_id: '',
})
const schedule = reactive<V2Schedule>({
  frequency: 'DAILY',
  times: ['08:30'],
  weekdays: [],
  date: null,
  timezone: 'Asia/Shanghai',
  valid_from: null,
  valid_until: null,
})
const actions = ref<WaypointAction[]>([])
const routesInfo = ref<SceneRoutes | null>(null)
const routesError = ref('')
const draftPreview = ref<PreviewResult | null>(null)
const draftPreviewError = ref('')
const newTime = ref('09:00')

// ---------------------------------------------------------------- detail state
const detail = ref<ScenePatrolPlan | null>(null)
const detailPreview = ref<PreviewResult | null>(null)
const detailError = ref('')
const copyName = ref('')

const vehicles = computed(() => options.value?.vehicles ?? [])
const scenesForVehicle = computed(() => {
  const v = vehicles.value.find((x) => x.vehicle_id === form.vehicle_id)
  return (options.value?.scenes ?? []).filter((s) => !v || s.site_id === v.site_id)
})
const selectedScene = computed(() => options.value?.scenes.find((s) => s.scene_id === form.scene_id))
const selectedRoute = computed<RouteSnapshot | undefined>(() =>
  routesInfo.value?.routes.find((r) => r.route_id === form.route_id),
)
const actionTypes = computed<ActionType[]>(() => options.value?.action_types ?? [])

const formBlocker = computed(() => {
  if (!form.name.trim()) return '请填写计划名称'
  if (!form.vehicle_id) return '请选择执行车辆'
  if (!form.scene_id) return '请选择已发布场景'
  if (!routesInfo.value) return routesError.value || '正在加载场景路线…'
  if (!form.route_id || !selectedRoute.value) return '请选择场景路线'
  const s = scheduleBlocker(schedule)
  if (s) return s
  for (const a of actions.value) {
    if (!selectedRoute.value.waypoints.some((w) => w.point_id === a.point_id))
      return `动作 ${a.action_id} 所在点位不在路线中`
    if (a.action_type === 'WAIT') {
      const sec = Number(a.params?.seconds ?? 0)
      if (!(sec >= 1 && sec <= a.timeout_s)) return `动作 ${a.action_id}：等待秒数需在 1–超时之间`
    }
  }
  return ''
})

function say(text: string, theme: 'ok' | 'error' = 'ok'): void {
  notice.value = text
  noticeTheme.value = theme
}

async function load(): Promise<void> {
  loading.value = true
  listError.value = ''
  try {
    const params: Record<string, string> = {}
    for (const [k, v] of Object.entries(filters)) if (v) params[k] = v
    plans.value = await listPlans(params)
  } catch (err) {
    listError.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

async function loadOptions(): Promise<void> {
  try {
    options.value = await planOptions()
  } catch (err) {
    say(`计划选项加载失败：${errorMessage(err)}`, 'error')
  }
}

function resetForm(): void {
  Object.assign(form, { name: '', description: '', vehicle_id: '', scene_id: '', route_id: '' })
  Object.assign(schedule, {
    frequency: 'DAILY',
    times: ['08:30'],
    weekdays: [],
    date: null,
    timezone: 'Asia/Shanghai',
    valid_from: null,
    valid_until: null,
  })
  actions.value = []
  routesInfo.value = null
  draftPreview.value = null
  draftPreviewError.value = ''
}

function openCreate(): void {
  resetForm()
  editing.value = null
  createKey.value = newUuid()
  if (vehicles.value.length === 1) form.vehicle_id = vehicles.value[0].vehicle_id
  editorOpen.value = true
}

async function openEdit(plan: ScenePatrolPlan): Promise<void> {
  resetForm()
  editing.value = plan
  Object.assign(form, {
    name: plan.name,
    description: plan.description ?? '',
    vehicle_id: plan.vehicle_id ?? '',
    scene_id: plan.scene_id,
    route_id: plan.route_id,
  })
  Object.assign(schedule, { ...plan.schedule, weekdays: plan.schedule.weekdays ?? [] })
  actions.value = plan.waypoint_actions.map((a) => ({ ...a, params: { ...(a.params ?? {}) } }))
  editorOpen.value = true
  await loadRoutes()
}

async function loadRoutes(): Promise<void> {
  routesInfo.value = null
  routesError.value = ''
  if (!form.scene_id) return
  try {
    routesInfo.value = await sceneRoutes(form.scene_id)
  } catch (err) {
    routesError.value = `场景路线加载失败：${errorMessage(err)}`
  }
}

watch(
  () => form.scene_id,
  async (id, old) => {
    if (id === old) return
    if (old !== undefined && editorOpen.value) {
      form.route_id = ''
      actions.value = []
    }
    await loadRoutes()
  },
)
watch(
  () => form.route_id,
  (id, old) => {
    // 换路线 → 不在新路线上的动作作废（不静默迁移到其他点位）
    if (old && id !== old) {
      const points = new Set(selectedRoute.value?.waypoints.map((w) => w.point_id) ?? [])
      actions.value = actions.value.filter((a) => points.has(a.point_id))
    }
  },
)

function addTime(): void {
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(newTime.value)) return
  if (!schedule.times.includes(newTime.value)) schedule.times = [...schedule.times, newTime.value].sort()
}
function removeTime(t: string): void {
  schedule.times = schedule.times.filter((x) => x !== t)
}

function addAction(pointId: string): void {
  const sameNode = actions.value.filter((a) => a.point_id === pointId)
  actions.value = [
    ...actions.value,
    {
      action_id: nextActionId(actions.value),
      action_type: 'CAPTURE_RGB',
      point_id: pointId,
      order: sameNode.length ? Math.max(...sameNode.map((a) => a.order)) + 1 : 0,
      timeout_s: 30,
      required: true,
      failure_policy: 'REQUIRE_OPERATOR',
      params: {},
    },
  ]
}
function actionsOf(pointId: string): WaypointAction[] {
  return actions.value.filter((a) => a.point_id === pointId).sort((a, b) => a.order - b.order)
}
function removeAction(id: string): void {
  actions.value = actions.value.filter((a) => a.action_id !== id)
}
function moveAction(a: WaypointAction, delta: number): void {
  const list = actionsOf(a.point_id)
  const i = list.findIndex((x) => x.action_id === a.action_id)
  const j = i + delta
  if (j < 0 || j >= list.length) return
  const other = list[j]
  const tmp = a.order
  a.order = other.order
  other.order = tmp
  actions.value = [...actions.value]
}
function setActionType(a: WaypointAction, type: ActionType): void {
  a.action_type = type
  if (type === 'WAIT') a.params = { seconds: Math.min(10, a.timeout_s) }
  else a.params = {}
  actions.value = [...actions.value]
}

function body() {
  return {
    name: form.name.trim(),
    description: form.description,
    vehicle_id: form.vehicle_id,
    scene_id: form.scene_id,
    route_id: form.route_id,
    expected_scene_digest: routesInfo.value?.scene_digest ?? '',
    schedule: normalizeSchedule(schedule),
    waypoint_actions: actions.value.map((a) => ({
      action_id: a.action_id,
      action_type: a.action_type,
      point_id: a.point_id,
      order: a.order,
      timeout_s: Number(a.timeout_s),
      required: a.required,
      failure_policy: a.failure_policy,
      params: a.params ?? {},
    })),
  }
}

async function runDraftPreview(): Promise<void> {
  draftPreviewError.value = ''
  const blocker = scheduleBlocker(schedule)
  if (blocker) {
    draftPreviewError.value = blocker
    return
  }
  try {
    draftPreview.value = await previewSchedule(schedule, form.vehicle_id || null, editing.value?.id ?? null)
  } catch (err) {
    draftPreview.value = null
    draftPreviewError.value = errorMessage(err)
  }
}

async function save(): Promise<void> {
  if (busy.value || formBlocker.value) return
  busy.value = true
  try {
    const saved = editing.value
      ? await updatePlan(editing.value.id, body(), editing.value.revision)
      : await createPlan(body(), createKey.value)
    say(`已保存 ${saved.plan_code} · rev ${saved.revision}（仅草稿与预演，不生成任务/命令）`)
    editorOpen.value = false
    await load()
    await openDetail(saved)
  } catch (err) {
    say(`保存被拒绝：${errorMessage(err)}`, 'error')
  } finally {
    busy.value = false
  }
}

async function openDetail(plan: ScenePatrolPlan): Promise<void> {
  detailError.value = ''
  detailPreview.value = null
  copyName.value = `${plan.name}-副本`
  try {
    detail.value = await getPlan(plan.id)
  } catch (err) {
    detailError.value = errorMessage(err)
  }
}

async function runDetailPreview(): Promise<void> {
  if (!detail.value) return
  try {
    detailPreview.value = await previewPlan(detail.value.id, 5)
  } catch (err) {
    detailError.value = errorMessage(err)
  }
}

async function transition(action: 'pause' | 'resume' | 'archive'): Promise<void> {
  if (!detail.value || busy.value) return
  if (
    action === 'archive' &&
    !window.confirm(`确认归档计划 ${detail.value.plan_code}？归档后不可编辑（可复制）。`)
  )
    return
  busy.value = true
  try {
    detail.value = await transitionPlan(detail.value.id, action, detail.value.revision)
    say(`${detail.value.plan_code} → ${STATUS_LABEL[detail.value.status]}（rev ${detail.value.revision}）`)
    await load()
  } catch (err) {
    say(`操作被拒绝：${errorMessage(err)}`, 'error')
  } finally {
    busy.value = false
  }
}

async function copy(): Promise<void> {
  if (!detail.value || !copyName.value.trim() || busy.value) return
  busy.value = true
  try {
    const created = await copyPlan(detail.value.id, copyName.value.trim())
    say(`已复制为 ${created.plan_code}（冻结快照原样复制）`)
    await load()
    await openDetail(created)
  } catch (err) {
    say(`复制被拒绝：${errorMessage(err)}`, 'error')
  } finally {
    busy.value = false
  }
}

function waypointCode(plan: ScenePatrolPlan | null, pointId: string): string {
  return plan?.route_snapshot.waypoints.find((w) => w.point_id === pointId)?.code ?? pointId.slice(0, 8)
}
function fmtLocal(iso: string): string {
  return iso.replace('T', ' ').slice(0, 16) + ' ' + iso.slice(19)
}

onMounted(async () => {
  await Promise.all([load(), loadOptions()])
})
defineExpose({ load })
const policies: FailurePolicy[] = ['STOP', 'CONTINUE', 'REQUIRE_OPERATOR']
</script>

<template>
  <section class="panel content-card v2plan" data-testid="v2-plan-panel">
    <div class="panel-heading">
      <h2>场景巡检计划 V2</h2>
      <button
        v-if="props.canEdit"
        type="button"
        class="primary-button compact"
        data-testid="v2-plan-new"
        @click="openCreate"
      >
        新建 V2 计划
      </button>
    </div>
    <p class="safety-note">
      <strong>仅草稿与时间预演（PREVIEW_ONLY）</strong>
      计划只引用已发布场景并冻结场景身份与路线快照；保存/预演不创建任务、命令、出站事件或 MQTT
      消息。自动执行未授权。
    </p>
    <p v-if="notice" class="inline-notice" :data-theme="noticeTheme" data-testid="v2-plan-notice">
      {{ notice }}
    </p>

    <form class="filter-bar" @submit.prevent="load">
      <label
        >状态<select v-model="filters.status" data-testid="v2-filter-status">
          <option value="">全部</option>
          <option value="DRAFT">草稿</option>
          <option value="PAUSED">已暂停</option>
          <option value="ARCHIVED">已归档</option>
        </select></label
      >
      <label
        >车辆<select v-model="filters.vehicle_id">
          <option value="">全部</option>
          <option v-for="v in vehicles" :key="v.vehicle_id" :value="v.vehicle_id">{{ v.vehicle_id }}</option>
        </select></label
      >
      <label>名称<input v-model="filters.q" placeholder="计划名称 / 编号" data-testid="v2-filter-q" /></label>
      <div class="filter-actions"><button class="secondary-button compact" type="submit">查询</button></div>
    </form>

    <p v-if="listError" class="inline-notice" data-theme="error">{{ listError }}</p>
    <table class="v2-table" data-testid="v2-plan-table">
      <thead>
        <tr>
          <th>编号</th>
          <th>名称</th>
          <th>车辆</th>
          <th>场景 / 路线</th>
          <th>执行周期</th>
          <th>状态</th>
          <th>rev</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-if="loading">
          <td colspan="8" class="muted">加载中…</td>
        </tr>
        <tr v-else-if="!plans.length">
          <td colspan="8" class="muted">暂无 V2 场景巡检计划</td>
        </tr>
        <tr v-for="p in plans" v-else :key="p.id" :data-testid="`v2-plan-row-${p.plan_code}`">
          <td class="num">{{ p.plan_code }}</td>
          <td>{{ p.name }}</td>
          <td>{{ p.vehicle_id }}</td>
          <td>
            {{ p.nav_map_code }} rev {{ p.scene_version }} · {{ p.route_code_snapshot }}
            <small
              v-if="p.scene_identity_state !== 'FROZEN_MATCH'"
              class="warn"
              :title="`场景当前状态 ${p.scene_current_status}；计划保留冻结快照`"
              >场景已非发布态</small
            >
          </td>
          <td>{{ scheduleText(p.schedule) }}</td>
          <td><StateChip :value="p.status" /> <small class="form-hint">仅预演</small></td>
          <td class="num">{{ p.revision }}</td>
          <td>
            <div class="table-actions">
              <button type="button" :data-testid="`v2-plan-detail-${p.plan_code}`" @click="openDetail(p)">
                详情
              </button>
              <button
                v-if="props.canEdit && p.status !== 'ARCHIVED'"
                type="button"
                :data-testid="`v2-plan-edit-${p.plan_code}`"
                @click="openEdit(p)"
              >
                编辑
              </button>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
  </section>

  <!-- 编辑器 -->
  <div v-if="editorOpen" class="drawer-shade" @click.self="editorOpen = false">
    <form class="drawer-card v2-drawer" data-testid="v2-plan-editor" @submit.prevent="save">
      <button type="button" class="modal-close" aria-label="关闭" @click="editorOpen = false">×</button>
      <span class="eyebrow">V2 · PREVIEW_ONLY</span>
      <h2>{{ editing ? `编辑 ${editing.plan_code} · rev ${editing.revision}` : '新建场景巡检计划' }}</h2>

      <fieldset>
        <legend>基本信息</legend>
        <label>计划名称<input v-model="form.name" maxlength="128" required data-testid="v2-name" /></label>
        <label>说明<input v-model="form.description" maxlength="2000" data-testid="v2-description" /></label>
        <label
          >执行车辆<select v-model="form.vehicle_id" required data-testid="v2-vehicle-select">
            <option value="" disabled>选择车辆</option>
            <option v-for="v in vehicles" :key="v.vehicle_id" :value="v.vehicle_id">
              {{ v.vehicle_id }} · {{ v.name }}
            </option>
          </select></label
        >
      </fieldset>

      <fieldset>
        <legend>场景（仅已发布）</legend>
        <label
          >场景版本<select v-model="form.scene_id" required data-testid="v2-scene-select">
            <option value="" disabled>
              {{ scenesForVehicle.length ? '选择已发布场景' : '该车辆站点暂无已发布场景' }}
            </option>
            <option v-for="s in scenesForVehicle" :key="s.scene_id" :value="s.scene_id">
              {{ s.map_code }} · {{ s.version }} · rev {{ s.revision }}
            </option>
          </select></label
        >
        <dl v-if="routesInfo" class="v2-identity num" data-testid="v2-scene-identity">
          <dt>scene_digest</dt>
          <dd :title="routesInfo.scene_digest">{{ routesInfo.scene_digest.slice(0, 16) }}…</dd>
          <dt>导航地图</dt>
          <dd>{{ routesInfo.nav_map_code }} · checksum {{ routesInfo.nav_map_checksum }}</dd>
          <dt>身份一致性</dt>
          <dd :class="selectedScene?.scene_digest === routesInfo.scene_digest ? 'ok' : 'warn'">
            {{
              selectedScene?.scene_digest === routesInfo.scene_digest
                ? '一致（保存时冻结）'
                : '不一致，请刷新'
            }}
          </dd>
        </dl>
        <p v-if="routesError" class="inline-notice" data-theme="error">{{ routesError }}</p>
      </fieldset>

      <fieldset v-if="routesInfo">
        <legend>路线</legend>
        <label
          >场景路线<select v-model="form.route_id" required data-testid="v2-route-select">
            <option value="" disabled>选择路线</option>
            <option v-for="r in routesInfo.routes" :key="r.route_id" :value="r.route_id">
              {{ r.code }} · {{ r.waypoints.length }} 航点{{ r.closed ? ' · 闭合' : '' }}
            </option>
          </select></label
        >
        <template v-if="selectedRoute">
          <p class="form-hint" data-testid="v2-route-meta">
            起点 {{ selectedRoute.waypoints[0]?.code }} · HOME
            {{
              selectedRoute.home_point_id
                ? routesInfo.routes.length &&
                  (selectedRoute.waypoints.find((w) => w.point_id === selectedRoute!.home_point_id)?.code ??
                    '场景 HOME 点')
                : '无'
            }}
            · {{ selectedRoute.closed ? '闭合（回到起点）' : '非闭合' }}
            <template v-if="selectedRoute.corridor_refs.length">
              · 关联走廊 {{ selectedRoute.corridor_refs.length }}</template
            >
          </p>
          <ol class="v2-waypoints" data-testid="v2-waypoints">
            <li v-for="w in selectedRoute.waypoints" :key="w.index" :data-testid="`v2-wp-${w.code}`">
              <div class="v2-wp-head">
                <b>{{ w.index + 1 }}. {{ w.code }}</b>
                <span class="tag" :data-arrival="w.arrival">{{
                  w.arrival === 'STOP' ? '停靠' : '经过'
                }}</span>
                <small class="num">({{ w.pose.x.toFixed(2) }}, {{ w.pose.y.toFixed(2) }})</small>
                <button
                  type="button"
                  class="link"
                  :data-testid="`v2-add-action-${w.code}`"
                  @click="addAction(w.point_id)"
                >
                  ＋动作
                </button>
              </div>
              <div
                v-for="(a, k) in actionsOf(w.point_id)"
                :key="a.action_id"
                class="v2-action"
                :data-testid="`v2-action-${a.action_id}`"
              >
                <span class="num">{{ a.action_id }}</span>
                <select
                  :value="a.action_type"
                  :aria-label="`${a.action_id} 动作类型`"
                  :data-testid="`v2-action-type-${a.action_id}`"
                  @change="setActionType(a, ($event.target as HTMLSelectElement).value as ActionType)"
                >
                  <option v-for="t in actionTypes" :key="t" :value="t">{{ ACTION_LABEL[t] }}</option>
                </select>
                <label class="inline"
                  >超时<input
                    v-model.number="a.timeout_s"
                    type="number"
                    min="1"
                    max="3600"
                    :data-testid="`v2-action-timeout-${a.action_id}`"
                  />s</label
                >
                <label v-if="a.action_type === 'WAIT'" class="inline"
                  >等待<input
                    v-model.number="a.params!.seconds"
                    type="number"
                    min="1"
                    :max="a.timeout_s"
                    :data-testid="`v2-action-wait-${a.action_id}`"
                  />s</label
                >
                <label class="inline"><input v-model="a.required" type="checkbox" />必需</label>
                <select v-model="a.failure_policy" :aria-label="`${a.action_id} 失败策略`">
                  <option v-for="p in policies" :key="p" :value="p">{{ POLICY_LABEL[p] }}</option>
                </select>
                <button
                  type="button"
                  class="link"
                  :disabled="k === 0"
                  aria-label="上移"
                  @click="moveAction(a, -1)"
                >
                  ↑
                </button>
                <button
                  type="button"
                  class="link"
                  :disabled="k === actionsOf(w.point_id).length - 1"
                  aria-label="下移"
                  @click="moveAction(a, 1)"
                >
                  ↓
                </button>
                <button
                  type="button"
                  class="link danger-link"
                  aria-label="删除动作"
                  @click="removeAction(a.action_id)"
                >
                  ✕
                </button>
                <small v-if="a.capability_state" class="cap" :data-cap="a.capability_state">{{
                  CAPABILITY_LABEL[a.capability_state] ?? a.capability_state
                }}</small>
              </div>
            </li>
          </ol>
          <p class="form-hint">
            动作只是配置，不发送设备命令；能力以服务端车辆能力分级为准（未知显示「能力未知」，不默认已接入）。消防设备动作不进入自动巡检序列。
          </p>
        </template>
      </fieldset>

      <fieldset>
        <legend>执行周期</legend>
        <div class="v2-row">
          <label
            >频率<select v-model="schedule.frequency" data-testid="v2-frequency">
              <option value="ONCE">单次</option>
              <option value="DAILY">每天</option>
              <option value="WEEKLY">每周</option>
            </select></label
          >
          <label v-if="schedule.frequency === 'ONCE'"
            >日期<input v-model="schedule.date" type="date" data-testid="v2-date"
          /></label>
          <label
            >时区（IANA）<input
              v-model="schedule.timezone"
              list="v2-tz"
              data-testid="v2-timezone"
              placeholder="Asia/Shanghai"
          /></label>
          <datalist id="v2-tz">
            <option v-for="tz in TIMEZONES" :key="tz" :value="tz" />
          </datalist>
        </div>
        <fieldset v-if="schedule.frequency === 'WEEKLY'" class="weekday-picker" data-testid="v2-weekdays">
          <legend>星期</legend>
          <label v-for="d in WEEKDAYS" :key="d.value"
            ><input v-model="schedule.weekdays" type="checkbox" :value="d.value" />{{ d.label }}</label
          >
        </fieldset>
        <div class="v2-row">
          <span>时刻：</span>
          <span v-for="t in schedule.times" :key="t" class="chip num" :data-testid="`v2-time-${t}`"
            >{{ t
            }}<button type="button" class="link" aria-label="删除时刻" @click="removeTime(t)">✕</button></span
          >
          <input v-model="newTime" type="time" data-testid="v2-new-time" aria-label="新增时刻" />
          <button type="button" class="secondary-button compact" data-testid="v2-add-time" @click="addTime">
            添加时刻
          </button>
        </div>
        <div class="v2-row">
          <label
            >有效期从<input v-model="schedule.valid_from" type="date" data-testid="v2-valid-from"
          /></label>
          <label>至<input v-model="schedule.valid_until" type="date" data-testid="v2-valid-until" /></label>
        </div>
        <div class="v2-row">
          <button
            type="button"
            class="secondary-button compact"
            data-testid="v2-draft-preview"
            @click="runDraftPreview"
          >
            预演未来 5 次
          </button>
          <span class="form-hint">按所选时区由服务端计算（不是浏览器时区）；只计算不执行。</span>
        </div>
        <p v-if="draftPreviewError" class="inline-notice" data-theme="error">{{ draftPreviewError }}</p>
        <div v-if="draftPreview" data-testid="v2-draft-preview-result">
          <span v-for="o in draftPreview.occurrences" :key="o.utc" class="occ num">{{
            fmtLocal(o.local)
          }}</span>
          <p v-for="n in draftPreview.notes" :key="n" class="form-hint warn">{{ n }}</p>
          <p v-for="c in draftPreview.conflicts" :key="c.plan_id + c.at" class="form-hint warn">
            与 {{ c.plan_code }} 在 {{ c.at }} 相差
            {{ Math.round(c.delta_s / 60) }} 分钟（同车辆时间冲突提示）
          </p>
        </div>
      </fieldset>

      <p v-if="formBlocker" class="form-hint" data-testid="v2-form-blocker">{{ formBlocker }}</p>
      <div class="drawer-actions">
        <button type="button" class="secondary-button compact" @click="editorOpen = false">取消</button>
        <button
          class="primary-button compact"
          type="submit"
          data-testid="v2-save"
          :disabled="busy || Boolean(formBlocker)"
          :title="formBlocker || '保存草稿（冻结场景身份与路线快照）'"
        >
          {{ busy ? '保存中…' : editing ? '保存修改' : '保存草稿' }}
        </button>
      </div>
    </form>
  </div>

  <!-- 详情 -->
  <div v-if="detail" class="drawer-shade" @click.self="detail = null">
    <div class="drawer-card v2-drawer" data-testid="v2-plan-detail">
      <button type="button" class="modal-close" aria-label="关闭" @click="detail = null">×</button>
      <span class="eyebrow">{{ detail.plan_code }} · rev {{ detail.revision }}</span>
      <h2>{{ detail.name }}</h2>
      <p v-if="detailError" class="inline-notice" data-theme="error">{{ detailError }}</p>
      <dl class="detail-grid">
        <dt>状态</dt>
        <dd data-testid="v2-detail-status"><StateChip :value="detail.status" /> · 执行模式 PREVIEW_ONLY</dd>
        <dt>车辆</dt>
        <dd>{{ detail.vehicle_id }} · {{ detail.robot_name }}</dd>
        <dt>冻结场景身份</dt>
        <dd class="num" data-testid="v2-detail-identity">
          {{ detail.nav_map_code }} rev {{ detail.scene_version }} · digest
          {{ detail.scene_digest.slice(0, 16) }}… · checksum {{ detail.nav_map_checksum }}
          <span :class="detail.scene_identity_state === 'FROZEN_MATCH' ? 'ok' : 'warn'">
            （{{
              detail.scene_identity_state === 'FROZEN_MATCH'
                ? '场景仍为该发布版本'
                : `场景当前 ${detail.scene_current_status}`
            }}）
          </span>
        </dd>
        <dt>路线快照</dt>
        <dd data-testid="v2-detail-route">
          {{ detail.route_code_snapshot }} ·
          {{
            detail.route_snapshot.waypoints
              .map((w) => `${w.code}${w.arrival === 'STOP' ? '■' : '→'}`)
              .join(' ')
          }}
          {{ detail.route_snapshot.closed ? '· 闭合' : '' }}
        </dd>
        <dt>航点动作</dt>
        <dd data-testid="v2-detail-actions">
          <div v-if="!detail.waypoint_actions.length" class="muted">未配置</div>
          <div v-for="a in detail.waypoint_actions" :key="a.action_id">
            {{ waypointCode(detail, a.point_id) }} · {{ a.order + 1 }}. {{ ACTION_LABEL[a.action_type] }} ·
            超时 {{ a.timeout_s }}s · {{ a.required ? '必需' : '可选' }} ·
            {{ POLICY_LABEL[a.failure_policy] }}
            <small class="cap" :data-cap="a.capability_state">{{
              CAPABILITY_LABEL[a.capability_state ?? ''] ?? a.capability_state
            }}</small>
          </div>
        </dd>
        <dt>执行周期</dt>
        <dd>{{ scheduleText(detail.schedule) }}</dd>
        <dt>修改</dt>
        <dd>
          创建 {{ detail.created_by_name }} {{ detail.created_at?.slice(0, 19) }} · 最近
          {{ detail.updated_by_name }}
          {{ detail.updated_at?.slice(0, 19) }}
        </dd>
      </dl>
      <div class="v2-row">
        <button
          type="button"
          class="secondary-button compact"
          data-testid="v2-detail-preview"
          @click="runDetailPreview"
        >
          时间预演
        </button>
        <template v-if="props.canEdit">
          <button
            v-if="detail.status === 'DRAFT'"
            type="button"
            class="secondary-button compact"
            data-testid="v2-pause"
            :disabled="busy"
            @click="transition('pause')"
          >
            暂停
          </button>
          <button
            v-if="detail.status === 'PAUSED'"
            type="button"
            class="secondary-button compact"
            data-testid="v2-resume"
            :disabled="busy"
            @click="transition('resume')"
          >
            恢复草稿
          </button>
          <button
            v-if="detail.status !== 'ARCHIVED'"
            type="button"
            class="secondary-button compact"
            data-testid="v2-archive"
            :disabled="busy"
            @click="transition('archive')"
          >
            归档
          </button>
          <button
            v-if="detail.status !== 'ARCHIVED'"
            type="button"
            class="secondary-button compact"
            data-testid="v2-detail-edit"
            @click="
              () => {
                const p = detail!
                detail = null
                openEdit(p)
              }
            "
          >
            编辑
          </button>
        </template>
        <button
          type="button"
          class="primary-button compact"
          disabled
          data-testid="v2-enable"
          title="服务端恒拒绝（409 PLAN_EXECUTION_FORBIDDEN）：SCHEDULE_EXECUTION=PREVIEW_ONLY，自动执行未授权"
        >
          启用自动执行（未授权）
        </button>
      </div>
      <div v-if="props.canEdit" class="v2-row">
        <input v-model="copyName" maxlength="128" aria-label="副本名称" data-testid="v2-copy-name" />
        <button
          type="button"
          class="secondary-button compact"
          data-testid="v2-copy"
          :disabled="busy || !copyName.trim()"
          @click="copy"
        >
          复制为新草稿
        </button>
      </div>
      <div v-if="detailPreview" data-testid="v2-detail-preview-result">
        <p class="form-hint">
          未来触发（{{ detailPreview.timezone }}）——只计算，real_execution=false，未写入任何记录：
        </p>
        <span v-for="o in detailPreview.occurrences" :key="o.utc" class="occ num">{{
          fmtLocal(o.local)
        }}</span>
        <p v-for="r in detailPreview.planning_reasons ?? []" :key="r" class="form-hint warn">
          计划期原因：{{ r }}
        </p>
        <p v-for="n in detailPreview.notes" :key="n" class="form-hint warn">{{ n }}</p>
        <p class="form-hint">
          运行期门禁（执行时判定）：{{ (detailPreview.runtime_gates ?? []).join('、') }}
        </p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.v2plan {
  margin-top: 16px;
}
.v2-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.v2-table th,
.v2-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--yd-border);
  text-align: left;
  vertical-align: top;
}
.v2-table .muted,
.muted {
  color: var(--yd-text-3, #7d8aa0);
}
.v2-drawer {
  width: min(880px, 96vw);
  max-height: 92vh;
  overflow: auto;
}
.v2-drawer fieldset {
  margin: 10px 0;
  padding: 8px 10px;
  border: 1px solid var(--yd-border);
  border-radius: 8px;
}
.v2-drawer legend {
  padding: 0 4px;
  font-weight: 600;
}
.v2-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  align-items: center;
  margin: 6px 0;
}
.v2-identity {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 10px;
  margin: 6px 0;
  font-size: 12px;
}
.v2-identity dd {
  margin: 0;
}
.v2-waypoints {
  margin: 6px 0;
  padding-left: 0;
  list-style: none;
}
.v2-waypoints > li {
  padding: 6px 0;
  border-bottom: 1px dashed var(--yd-border);
}
.v2-wp-head {
  display: flex;
  gap: 8px;
  align-items: center;
}
.tag {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--yd-surface-soft);
  font-size: 12px;
}
.tag[data-arrival='STOP'] {
  color: #b54708;
  background: #fff4e5;
}
.v2-action {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin: 4px 0 0 18px;
  font-size: 12px;
}
.v2-action input[type='number'] {
  width: 64px;
}
.inline {
  display: inline-flex;
  gap: 4px;
  align-items: center;
}
.cap {
  padding: 0 6px;
  border-radius: 4px;
  background: #eef2f7;
}
.cap[data-cap='CAPABILITY_UNKNOWN'],
.cap[data-cap='UNKNOWN'] {
  color: #b54708;
  background: #fff4e5;
}
.cap[data-cap='DECLARED'] {
  color: #1d4ed8;
  background: #eaf1ff;
}
.chip {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 2px 8px;
  border-radius: 12px;
  background: var(--yd-surface-soft);
}
.occ {
  display: inline-block;
  margin: 2px 6px 2px 0;
  padding: 2px 8px;
  border-radius: 4px;
  background: var(--yd-surface-soft);
}
.ok {
  color: #0f7a4b;
}
.warn {
  color: #b54708;
}
.danger-link {
  color: #c62828;
}
</style>
