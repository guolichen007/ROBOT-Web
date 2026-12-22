<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import VideoCard from '@/components/VideoCard.vue'
import { api } from '@/lib/api'
import { trackUiClick } from '@/lib/ui-audit'
import type { StreamInfo } from '@/types'

type SecondaryCameraType = 'depth_lidar' | 'roof_thermal'
type DepthLidarView = 'front' | 'rear'

const props = defineProps<{
  streams: StreamInfo[]
  /** R1-VIDEO-01 互斥 owner：浮窗打开期间这些 stream 由浮窗独占，docked 不得挂载 VideoCard */
  floatingTypes?: string[]
  /** 紧凑模式（用于地图编辑侧边抽屉等嵌入式场景） */
  compact?: boolean
  /** 云端全局总开关关闭时暂停拉流，避免后台反复重连 */
  cloudPaused?: boolean
}>()

const emit = defineEmits<{
  'secondary-change': [mode: SecondaryCameraType]
}>()

const userSelectedSecondary = ref<SecondaryCameraType | null>(null)
const depthLidarView = ref<DepthLidarView>('front')

const byType = computed(() => Object.fromEntries(props.streams.map((item) => [item.camera_type, item])))
const floating = computed(() => new Set(props.floatingTypes ?? []))

// 默认优先显示「雷达深度图 (depth_lidar)」，若旧设备仅登记红外流且用户未手动选择则平滑回退到红外
const activeSecondaryType = computed<SecondaryCameraType>(() => {
  if (userSelectedSecondary.value) return userSelectedSecondary.value
  if (byType.value.depth_lidar) return 'depth_lidar'
  if (byType.value.roof_thermal) return 'roof_thermal'
  return 'depth_lidar'
})

const secondaryLabel = computed(() =>
  activeSecondaryType.value === 'depth_lidar'
    ? depthLidarView.value === 'rear'
      ? '后雷达深度图'
      : '前雷达深度图'
    : '红外热成像',
)

const rgbStream = computed(() => byType.value.roof_rgb)
const secondaryStream = computed(() => {
  if (activeSecondaryType.value === 'depth_lidar' && depthLidarView.value === 'rear') {
    return byType.value.depth_lidar_rear ?? byType.value.depth_lidar
  }
  return byType.value[activeSecondaryType.value]
})

const secondaryConnectedStreamId = ref<string | null>(null)
let secondaryKeepaliveTimer = 0

function requestSecondaryDemand(
  streamId: string | undefined,
  enabled: boolean,
  keepalive = false,
  viewOverride?: DepthLidarView,
): void {
  if (!streamId) return
  const body: Record<string, unknown> = {
    enabled,
    ttl_s: 300,
    keepalive,
  }
  if (activeSecondaryType.value === 'depth_lidar' || viewOverride) {
    body.view = viewOverride ?? depthLidarView.value
  }
  void api.post(`/media/streams/${encodeURIComponent(streamId)}/demand`, body).catch(() => undefined)
}

function stopSecondaryDemand(): void {
  window.clearInterval(secondaryKeepaliveTimer)
  secondaryKeepaliveTimer = 0
  if (secondaryConnectedStreamId.value) {
    requestSecondaryDemand(secondaryConnectedStreamId.value, false, false)
    secondaryConnectedStreamId.value = null
  }
}

function onSecondaryConnectRequest(streamId: string): void {
  if (secondaryConnectedStreamId.value && secondaryConnectedStreamId.value !== streamId) {
    requestSecondaryDemand(secondaryConnectedStreamId.value, false, false)
  }
  secondaryConnectedStreamId.value = streamId
  requestSecondaryDemand(streamId, true, false)
  window.clearInterval(secondaryKeepaliveTimer)
  secondaryKeepaliveTimer = window.setInterval(() => {
    if (!props.cloudPaused && secondaryConnectedStreamId.value && !(typeof document !== 'undefined' && document.hidden)) {
      requestSecondaryDemand(secondaryConnectedStreamId.value, true, true)
    }
  }, 90_000)
}

function selectSecondary(mode: SecondaryCameraType): void {
  if (activeSecondaryType.value === mode && userSelectedSecondary.value === mode) return
  stopSecondaryDemand()
  userSelectedSecondary.value = mode
  emit('secondary-change', mode)
  trackUiClick('SWITCH_VIDEO_SECONDARY', {
    target: mode === 'depth_lidar' ? '雷达深度图' : '红外热成像',
    detail: { mode },
  })
}

function selectDepthView(view: DepthLidarView): void {
  const modeChanged = activeSecondaryType.value !== 'depth_lidar'
  const viewChanged = depthLidarView.value !== view
  const hasSeparateRear = Boolean(byType.value.depth_lidar_rear)
  if (viewChanged && hasSeparateRear && secondaryConnectedStreamId.value) {
    stopSecondaryDemand()
  }
  depthLidarView.value = view
  if (modeChanged) {
    selectSecondary('depth_lidar')
    return
  }
  if (viewChanged && !hasSeparateRear && secondaryConnectedStreamId.value) {
    requestSecondaryDemand(secondaryConnectedStreamId.value, true, false, view)
  }
  if (viewChanged) {
    trackUiClick('SWITCH_DEPTH_LIDAR_VIEW', {
      target: `admin:${view}`,
      label: `切换雷达深度视角（${view === 'rear' ? '后雷达' : '前雷达'}）`,
      detail: { view },
    })
  }
}

onUnmounted(() => {
  stopSecondaryDemand()
})
</script>
<template>
  <section class="panel video-surveillance" :class="{ 'is-compact': compact }">
    <header class="video-surveillance-head">
      <span>视频监控</span>
      <span class="video-head-hint">RGB + 深度/红外可切</span>
    </header>
    <div class="video-grid">
      <!-- 窗口 1：可见光主相机 -->
      <div class="hmi-camera" data-testid="video-slot-rgb">
        <div class="hmi-camera-head">
          <h3>监控相机</h3>
          <span class="camera-tag">RGB</span>
        </div>
        <!-- R1-VIDEO-01：同一路 stream 同时最多一个播放器实例（浮窗打开时 docked 不挂载）；
             未登记流保持旧行为（VideoCard 自行显示未登记） -->
        <div v-if="cloudPaused" class="video-paused-box" data-testid="video-cloud-paused">
          <strong>云端接收已全局关闭</strong>
          <span>视频拉流已暂停 · 打开总开关后自动重连</span>
        </div>
        <VideoCard
          v-else-if="!floating.has('roof_rgb') || !rgbStream"
          class="video-active-card"
          :stream="rgbStream"
          title="监控相机"
          :active="true"
          prominent
        />
        <p v-else class="video-floating-owner" data-testid="video-floating-owner">已在视频浮窗播放</p>
      </div>

      <!-- 窗口 2：雷达深度图 / 红外热成像 一键切换 -->
      <div class="hmi-camera" data-testid="video-slot-secondary">
        <div class="hmi-camera-top">
          <div class="hmi-camera-head">
            <h3>{{ secondaryLabel }}</h3>
            <div class="camera-mode-switch" role="group" aria-label="深度与红外窗口切换">
              <button
                type="button"
                class="camera-switch-btn"
                :class="{ active: activeSecondaryType === 'depth_lidar' && depthLidarView === 'front' }"
                :aria-pressed="activeSecondaryType === 'depth_lidar' && depthLidarView === 'front'"
                data-testid="video-switch-depth"
                @click="selectDepthView('front')"
              >
                深度:前
              </button>
              <button
                type="button"
                class="camera-switch-btn"
                :class="{ active: activeSecondaryType === 'depth_lidar' && depthLidarView === 'rear' }"
                :aria-pressed="activeSecondaryType === 'depth_lidar' && depthLidarView === 'rear'"
                data-testid="video-switch-depth-rear"
                @click="selectDepthView('rear')"
              >
                深度:后
              </button>
              <button
                type="button"
                class="camera-switch-btn"
                :class="{ active: activeSecondaryType === 'roof_thermal' }"
                :aria-pressed="activeSecondaryType === 'roof_thermal'"
                data-testid="video-switch-thermal"
                @click="selectSecondary('roof_thermal')"
              >
                红外热成像
              </button>
            </div>
          </div>
          <div
            v-if="activeSecondaryType === 'depth_lidar'"
            class="depth-scale-bar"
            data-testid="depth-scale-bar"
            title="伪彩深度距离映射（近红 → 中绿 → 远蓝）"
          >
            <span>0.5m</span>
            <span class="depth-scale-gradient" />
            <span>4m</span>
            <span class="depth-scale-gradient depth-scale-far" />
            <span>12m+</span>
          </div>
        </div>
        <!-- :key 确保切换流类型时先彻底卸载旧 VideoCard（断开原 WHEP 会话）再挂载目标流 -->
        <div v-if="cloudPaused" class="video-paused-box" data-testid="video-cloud-paused-secondary">
          <strong>云端接收已全局关闭</strong>
          <span>{{ secondaryLabel }}已暂停拉流</span>
        </div>
        <VideoCard
          v-else-if="!floating.has(activeSecondaryType) || !secondaryStream"
          :key="`${activeSecondaryType}-${activeSecondaryType === 'depth_lidar' ? depthLidarView : 'std'}`"
          class="video-active-card"
          :stream="secondaryStream"
          :title="secondaryLabel"
          :active="true"
          :demand-stream="true"
          prominent
          @connect-request="onSecondaryConnectRequest"
          @manual-disconnect="stopSecondaryDemand"
        />
        <p v-else class="video-floating-owner" data-testid="video-floating-owner">已在视频浮窗播放</p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.video-surveillance-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.video-head-hint {
  font-size: 11px;
  font-weight: 500;
  color: #64748b;
}

.video-paused-box {
  flex: 1 1 auto;
  min-height: 120px;
  border-radius: 8px;
  border: 1px dashed #cbd5e1;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  text-align: center;
  padding: 12px;
}

.video-paused-box strong {
  font-size: 12.5px;
  color: #b45309;
}

.video-paused-box span {
  font-size: 11px;
  color: #64748b;
}

.hmi-camera-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 4px;
}

.hmi-camera-head h3 {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: #1e293b;
}

.camera-tag {
  font-size: 10px;
  font-weight: 600;
  color: #2563eb;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 4px;
  padding: 1px 6px;
}

.camera-mode-switch {
  display: inline-flex;
  align-items: center;
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 2px;
  gap: 2px;
}

.camera-switch-btn {
  border: none;
  background: transparent;
  color: #475569;
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 4px;
  cursor: pointer;
  line-height: 1.3;
  transition: background 0.15s ease, color 0.15s ease;
}

.camera-switch-btn:hover {
  color: #0f172a;
}

.camera-switch-btn.active {
  background: #1d4ed8;
  color: #ffffff;
  box-shadow: 0 1px 2px rgb(29 78 216 / 28%);
}

.depth-scale-bar {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-bottom: 4px;
  font-size: 10px;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}

.depth-scale-gradient {
  flex: 1 1 auto;
  height: 5px;
  border-radius: 999px;
  background: linear-gradient(90deg, #dc2626 0%, #f59e0b 45%, #22c55e 100%);
}

.depth-scale-gradient.depth-scale-far {
  background: linear-gradient(90deg, #22c55e 0%, #06b6d4 50%, #1d4ed8 100%);
}

.video-floating-owner {
  color: #6b7a90;
  font-size: 12px;
  margin: 8px 4px;
}

.video-surveillance.is-compact {
  padding: 8px;
}

.video-surveillance.is-compact .video-grid {
  gap: 8px;
}
</style>
