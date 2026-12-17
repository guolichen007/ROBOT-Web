<script setup lang="ts">
/**
 * Firebot R002 MAP-HOME-DIGITAL-TWIN PHASE 4 (POC-05) — 2D-First PNG Vehicle Sprite.
 *
 * Reuses `robot_topdown_v4.png` (256x384 RGBA, nose facing UP) rendered at constant 28x42 CSS px
 * on screen (`scale(k)`). Receives already-verified pose UV, rotation (`grid.headingDeg + 90`),
 * and pose state from parent; NEVER duplicates pose identity/freshness logic or treats the PNG
 * 2:3 aspect ratio as physical vehicle footprint (optional `footprintCorners` uses URDF 3.0x1.5m).
 */
import { computed } from 'vue'
import robotTopdownImg from '@/assets/yd/map/robot_topdown_v4.png'
import { VEHICLE_SPRITE_SCREEN_PX } from '@/lib/vehicle-model'

export type VehicleSpriteState = 'LIVE' | 'UNVERIFIED' | 'STALE' | 'OFFLINE' | 'HIDDEN' | 'SIM_PREVIEW'

const props = withDefaults(
  defineProps<{
    uv: { u: number; v: number }
    rotationDeg: number
    scale: number
    poseState: VehicleSpriteState
    label: string
    /** Optional real URDF 3.0x1.5m projected footprint corners (never derived from PNG aspect ratio). */
    footprintCorners?: Array<{ u: number; v: number }> | null
    showFootprint?: boolean
    subtitle?: string
    /** Optional world-metric size in map UV pixels (scales naturally with zoom to match parking slot size). */
    worldSizeUv?: { width: number; height: number } | null
  }>(),
  {
    footprintCorners: null,
    showFootprint: false,
    subtitle: '',
    worldSizeUv: null,
  },
)

const effectiveScale = computed(() => (props.worldSizeUv ? 1 : props.scale))
const widthPx = computed(() => props.worldSizeUv?.width ?? VEHICLE_SPRITE_SCREEN_PX.width)
const heightPx = computed(() => props.worldSizeUv?.height ?? VEHICLE_SPRITE_SCREEN_PX.height)
const haloRadius = computed(() => (props.worldSizeUv ? Math.max(widthPx.value, heightPx.value) * 0.54 : 25))
const previewRadius = computed(() => (props.worldSizeUv ? Math.max(widthPx.value, heightPx.value) * 0.52 : 24))
const arrowTipY = computed(() => (props.worldSizeUv ? -heightPx.value * 0.68 : -39))
const arrowBaseY = computed(() => (props.worldSizeUv ? -heightPx.value * 0.5 : -28))
const arrowHalfW = computed(() => (props.worldSizeUv ? widthPx.value * 0.16 : 6))
</script>

<template>
  <g
    v-if="poseState !== 'HIDDEN'"
    class="vehicle-image-sprite"
    :class="`state-${poseState.toLowerCase()}`"
    :data-testid="
      poseState === 'LIVE'
        ? 'scene-robot'
        : poseState === 'UNVERIFIED' || poseState === 'SIM_PREVIEW'
          ? 'scene-robot-preview'
          : 'scene-robot-ghost'
    "
    :data-sprite-kind="'png-topdown'"
    :data-pose-state="poseState"
    :data-rotation-deg="rotationDeg.toFixed(2)"
  >
    <!-- Optional real-dimension URDF 3.0x1.5m physical footprint (strictly separate from PNG sprite size) -->
    <polygon
      v-if="showFootprint && footprintCorners && footprintCorners.length >= 3"
      :points="footprintCorners.map((p) => `${p.u},${p.v}`).join(' ')"
      class="vehicle-footprint"
      data-testid="vehicle-physical-footprint"
    />

    <g :transform="`translate(${uv.u} ${uv.v}) scale(${effectiveScale})`">
      <circle
        v-if="poseState === 'UNVERIFIED' || poseState === 'SIM_PREVIEW'"
        :r="previewRadius"
        class="sprite-preview-ring"
        :class="{ sim: poseState === 'SIM_PREVIEW' }"
      />
      <circle v-else-if="poseState === 'LIVE'" :r="haloRadius" class="sprite-live-halo" />

      <g :transform="`rotate(${rotationDeg})`" data-testid="vehicle-sprite-rotator">
        <polygon
          v-if="poseState === 'LIVE' || poseState === 'UNVERIFIED'"
          :points="`0,${arrowTipY} ${-arrowHalfW},${arrowBaseY} ${arrowHalfW},${arrowBaseY}`"
          class="sprite-heading-pointer"
          data-testid="vehicle-heading-pointer"
        />
        <image
          :href="robotTopdownImg"
          :x="-widthPx / 2"
          :y="-heightPx / 2"
          :width="widthPx"
          :height="heightPx"
          preserveAspectRatio="xMidYMid meet"
          class="sprite-image"
          data-testid="vehicle-sprite-image"
        />
      </g>

      <text v-if="label" x="0" :y="heightPx / 2 + 10" text-anchor="middle" class="sprite-label" data-testid="robot-label">
        {{ label }}
      </text>
      <text
        v-if="
          (subtitle || label) &&
          (poseState === 'UNVERIFIED' || poseState === 'SIM_PREVIEW' || poseState === 'STALE' || poseState === 'OFFLINE')
        "
        x="0"
        :y="heightPx / 2 + 22"
        text-anchor="middle"
        class="sprite-sub-label"
        data-testid="robot-state-label"
      >
        {{
          subtitle ||
          (poseState === 'SIM_PREVIEW'
            ? 'SIM PREVIEW'
            : poseState === 'UNVERIFIED'
              ? '未核实预览'
              : poseState === 'STALE'
                ? '位姿陈旧'
                : '车辆离线')
        }}
      </text>
    </g>
  </g>
</template>

<style scoped>
.vehicle-image-sprite {
  pointer-events: none;
}
.vehicle-footprint {
  fill: rgba(198, 40, 40, 0.14);
  stroke: #b91c1c;
  stroke-width: 1.5;
  stroke-dasharray: 4 3;
}
.sprite-live-halo {
  fill: rgba(56, 189, 248, 0.18);
  stroke: #38bdf8;
  stroke-width: 2.2;
}
.sprite-heading-pointer {
  fill: #38bdf8;
  stroke: #ffffff;
  stroke-width: 1.2;
}
.sprite-preview-ring {
  fill: rgba(245, 158, 11, 0.14);
  stroke: #d97706;
  stroke-width: 1.8;
  stroke-dasharray: 4 3;
}
.sprite-preview-ring.sim {
  fill: rgba(14, 165, 233, 0.14);
  stroke: #0284c7;
}
.state-stale .sprite-image,
.state-offline .sprite-image {
  opacity: 0.48;
  filter: grayscale(0.45);
}
.state-unverified .sprite-image {
  opacity: 0.85;
}
.sprite-label {
  font-size: 11px;
  font-weight: 700;
  fill: #1e293b;
  paint-order: stroke;
  stroke: #ffffff;
  stroke-width: 3;
}
.sprite-sub-label {
  font-size: 10px;
  font-weight: 600;
  fill: #b45309;
  paint-order: stroke;
  stroke: #ffffff;
  stroke-width: 2.5;
}
.state-sim_preview .sprite-sub-label {
  fill: #0369a1;
}
.state-stale .sprite-sub-label,
.state-offline .sprite-sub-label {
  fill: #64748b;
}
</style>
