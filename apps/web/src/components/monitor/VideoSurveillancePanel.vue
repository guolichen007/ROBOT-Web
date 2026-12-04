<script setup lang="ts">
import { computed } from 'vue'
import VideoCard from '@/components/VideoCard.vue'
import type { StreamInfo } from '@/types'

const props = defineProps<{
  streams: StreamInfo[]
  /** R1-VIDEO-01 互斥 owner：浮窗打开期间这些 stream 由浮窗独占，docked 不得挂载 VideoCard */
  floatingTypes?: string[]
}>()

// 两路同时挂载，切换控制面板不销毁播放器会话。
const CAMS = [
  { type: 'roof_rgb', label: '监控相机' },
  { type: 'roof_thermal', label: '红外热成像' },
] as const

const byType = computed(() => Object.fromEntries(props.streams.map((item) => [item.camera_type, item])))
const floating = computed(() => new Set(props.floatingTypes ?? []))
const cards = computed(() =>
  CAMS.map((cam) => ({ type: cam.type, label: cam.label, stream: byType.value[cam.type] })),
)
</script>
<template>
  <section class="panel video-surveillance">
    <header class="video-surveillance-head"><span>视频监控</span></header>
    <div class="video-grid">
      <div v-for="card in cards" :key="card.type" class="hmi-camera">
        <h3>{{ card.label }}</h3>
        <!-- R1-VIDEO-01：同一路 stream 同时最多一个播放器实例（浮窗打开时 docked 不挂载）；
             未登记流保持旧行为（VideoCard 自行显示未登记） -->
        <VideoCard
          v-if="!floating.has(card.type) || !card.stream"
          class="video-active-card"
          :stream="card.stream"
          :title="card.label"
          :active="true"
          prominent
        />
        <p v-else class="video-floating-owner" data-testid="video-floating-owner">
          已在视频浮窗播放
        </p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.video-floating-owner {
  color: #6b7a90;
  font-size: 12px;
  margin: 8px 4px;
}
</style>
