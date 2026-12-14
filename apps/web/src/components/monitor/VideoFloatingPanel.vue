<script setup lang="ts">
/**
 * G2-D 视频浮窗：RGB + 雷达深度图/红外热成像 双路独立（各自显式点击才连接，VideoCard 内
 * WHEP/ticket/首帧门控/资源释放已实现）；拖动/缩放/最小化/最大化/吸附/关闭。
 * 切车：父组件以 :key=vehicle_id 重建本组件，全部 VideoCard 随 unmount 释放 peer/timer。
 * ticket 仅存内存（VideoCard 局部变量），不持久化。
 */
import { computed, onBeforeUnmount, ref } from 'vue'
import { CloseIcon, FullscreenExitIcon, FullscreenIcon, RemoveIcon } from 'tdesign-icons-vue-next'
import VideoCard from '@/components/VideoCard.vue'
import {
  clampBounds,
  dragBounds,
  maximizeBounds,
  resizeBounds,
  TITLE_BAR_H,
  type ContainerBounds,
  type FloatingBounds,
} from '@/lib/floating-window'
import type { StreamInfo } from '@/types'

type SecondaryCameraType = 'depth_lidar' | 'roof_thermal'

const props = defineProps<{
  streams: StreamInfo[]
  vehicleId: string
}>()

const emit = defineEmits<{ close: [] }>()

const container = ref<HTMLDivElement>()
const bounds = ref<FloatingBounds>({ x: 24, y: 48, w: 740, h: 430 })
const minimized = ref(false)
const maximized = ref(false)
const saved = ref<FloatingBounds | null>(null)
const userSelectedSecondary = ref<SecondaryCameraType | null>(null)
let dragStart: { px: number; py: number; b: FloatingBounds } | null = null
let resizeStart: { px: number; py: number; b: FloatingBounds } | null = null

const rgb = computed(() => props.streams.find((s) => s.camera_type === 'roof_rgb'))
const depthLidar = computed(() => props.streams.find((s) => s.camera_type === 'depth_lidar'))
const thermal = computed(() => props.streams.find((s) => s.camera_type === 'roof_thermal'))

const activeSecondaryType = computed<SecondaryCameraType>(() => {
  if (userSelectedSecondary.value) return userSelectedSecondary.value
  if (depthLidar.value) return 'depth_lidar'
  if (thermal.value) return 'roof_thermal'
  return 'depth_lidar'
})

const secondaryStream = computed(() =>
  activeSecondaryType.value === 'depth_lidar' ? depthLidar.value : thermal.value,
)
const secondaryTitle = computed(() =>
  activeSecondaryType.value === 'depth_lidar' ? '雷达深度图' : '红外热成像',
)

function containerSize(): ContainerBounds {
  const el = container.value
  return { w: el?.clientWidth ?? window.innerWidth, h: el?.clientHeight ?? window.innerHeight }
}

function onTitlePointerDown(event: PointerEvent): void {
  if (maximized.value || minimized.value) return
  // 操作按钮（最小化/最大化/关闭）不得被标题栏拖动捕获：pointer capture 会吞掉按钮 click
  const target = event.target as HTMLElement | null
  if (target?.closest('.video-float-actions')) return
  dragStart = { px: event.clientX, py: event.clientY, b: bounds.value }
  ;(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId)
  const onMove = (move: PointerEvent) => {
    if (!dragStart) return
    bounds.value = dragBounds(
      dragStart.b,
      move.clientX - dragStart.px,
      move.clientY - dragStart.py,
      containerSize(),
    )
  }
  const onUp = () => {
    dragStart = null
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

function onResizePointerDown(event: PointerEvent): void {
  if (maximized.value || minimized.value) return
  resizeStart = { px: event.clientX, py: event.clientY, b: bounds.value }
  event.preventDefault()
  const onMove = (move: PointerEvent) => {
    if (!resizeStart) return
    bounds.value = resizeBounds(
      resizeStart.b,
      move.clientX - resizeStart.px,
      move.clientY - resizeStart.py,
      containerSize(),
    )
  }
  const onUp = () => {
    resizeStart = null
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

function toggleMaximize(): void {
  if (maximized.value) {
    bounds.value = saved.value ?? clampBounds(bounds.value, containerSize())
    maximized.value = false
    saved.value = null
  } else {
    saved.value = bounds.value
    bounds.value = maximizeBounds(containerSize())
    maximized.value = true
    minimized.value = false
  }
}

function toggleMinimize(): void {
  minimized.value = !minimized.value
  if (minimized.value) maximized.value = false
}

function close(): void {
  emit('close')
}

const style = computed(() => {
  const b = bounds.value
  return {
    left: `${b.x}px`,
    top: `${b.y}px`,
    width: `${b.w}px`,
    height: minimized.value ? `${TITLE_BAR_H}px` : `${b.h}px`,
  }
})

onBeforeUnmount(() => {
  dragStart = null
  resizeStart = null
})
</script>

<template>
  <div ref="container" class="video-float-container" data-testid="video-float-container">
    <section
      class="video-float-window"
      :class="{ minimized, maximized }"
      :style="style"
      aria-label="视频浮窗"
      data-testid="video-float-window"
    >
      <header
        class="video-float-title"
        data-testid="video-float-title"
        @pointerdown="onTitlePointerDown"
        @dblclick="toggleMaximize"
      >
        <span class="video-float-label">视频浮窗 · {{ vehicleId }}</span>
        <span class="video-float-actions" @pointerdown.stop>
          <button
            type="button"
            :aria-label="minimized ? '还原' : '最小化'"
            data-testid="video-float-minimize"
            @click.stop="toggleMinimize"
          >
            <RemoveIcon />
          </button>
          <button
            type="button"
            :aria-label="maximized ? '还原' : '最大化'"
            data-testid="video-float-maximize"
            @click.stop="toggleMaximize"
          >
            <FullscreenExitIcon v-if="maximized" />
            <FullscreenIcon v-else />
          </button>
          <button type="button" aria-label="关闭" data-testid="video-float-close" @click.stop="close">
            <CloseIcon />
          </button>
        </span>
      </header>
      <div v-if="!minimized" class="video-float-body" data-testid="video-float-body">
        <div class="video-float-stream" data-testid="video-float-rgb">
          <div class="video-float-pane-head">
            <span>RGB 可见光</span>
          </div>
          <VideoCard v-if="rgb" :stream="rgb" title="RGB 可见光" prominent />
          <p v-else class="video-float-empty">RGB 流未登记</p>
        </div>
        <div class="video-float-stream" data-testid="video-float-thermal">
          <div class="video-float-pane-head">
            <span>{{ secondaryTitle }}</span>
            <span class="float-switch-group">
              <button
                type="button"
                class="float-switch-btn"
                :class="{ active: activeSecondaryType === 'depth_lidar' }"
                data-testid="video-float-switch-depth"
                @click="userSelectedSecondary = 'depth_lidar'"
              >
                雷达深度
              </button>
              <button
                type="button"
                class="float-switch-btn"
                :class="{ active: activeSecondaryType === 'roof_thermal' }"
                data-testid="video-float-switch-thermal"
                @click="userSelectedSecondary = 'roof_thermal'"
              >
                红外热成像
              </button>
            </span>
          </div>
          <VideoCard
            v-if="secondaryStream"
            :key="activeSecondaryType"
            :stream="secondaryStream"
            :title="secondaryTitle"
          />
          <p v-else class="video-float-empty">{{ secondaryTitle }}流未登记</p>
        </div>
      </div>
      <span
        v-if="!minimized && !maximized"
        class="video-float-resize"
        data-testid="video-float-resize"
        @pointerdown="onResizePointerDown"
      />
    </section>
  </div>
</template>

<style scoped>
.video-float-container {
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 300;
}
.video-float-window {
  position: absolute;
  pointer-events: auto;
  display: flex;
  flex-direction: column;
  background: #ffffff;
  border: 1px solid #9fb3c8;
  border-radius: 8px;
  box-shadow: 0 8px 30px rgb(15 38 66 / 28%);
  overflow: hidden;
}
.video-float-window.maximized {
  border-radius: 8px;
}
.video-float-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 36px;
  padding: 0 8px;
  background: #243b53;
  color: #f0f4f8;
  cursor: grab;
  user-select: none;
  flex: 0 0 auto;
}
.video-float-title:active {
  cursor: grabbing;
}
.video-float-label {
  font-size: 13px;
  font-weight: 600;
}
.video-float-actions {
  display: flex;
  gap: 2px;
}
.video-float-actions button {
  border: none;
  background: transparent;
  color: #d9e2ec;
  cursor: pointer;
  padding: 4px;
  display: inline-flex;
}
.video-float-actions button:hover {
  color: #ffffff;
}
.video-float-body {
  flex: 1 1 auto;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  padding: 8px;
  min-height: 0;
  overflow: hidden;
}
.video-float-stream {
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.video-float-pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  font-weight: 600;
  color: #1e293b;
}
.float-switch-group {
  display: inline-flex;
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 5px;
  padding: 1px;
  gap: 2px;
}
.float-switch-btn {
  border: none;
  background: transparent;
  color: #475569;
  font-size: 11px;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
  cursor: pointer;
}
.float-switch-btn.active {
  background: #1d4ed8;
  color: #ffffff;
}
.video-float-empty {
  color: #6b7a90;
  font-size: 12px;
  margin: 8px;
}
.video-float-resize {
  position: absolute;
  right: 0;
  bottom: 0;
  width: 16px;
  height: 16px;
  cursor: nwse-resize;
}
.video-float-resize::after {
  content: '';
  position: absolute;
  right: 3px;
  bottom: 3px;
  border-right: 2px solid #9fb3c8;
  border-bottom: 2px solid #9fb3c8;
  width: 8px;
  height: 8px;
}
</style>
