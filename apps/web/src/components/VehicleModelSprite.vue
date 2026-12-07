<script setup lang="ts">
/**
 * R002 SVG 车模（G2-B）：红色车身、黄黑警示、车头/车尾标记、中心点、车头箭头、车辆标签。
 * 车身按世界坐标（3.0×1.5 m 源码名义值）绘制；只有 pose 存在且非 HIDDEN 时父组件才渲染本组件。
 */
import type { ProjectedModel } from '@/lib/vehicle-model'

defineProps<{ model: ProjectedModel; label: string }>()
</script>

<template>
  <g class="robot-model" data-testid="scene-robot">
    <!-- 红色车身（世界尺寸） -->
    <polygon
      :points="model.corners.map((p) => `${p.u},${p.v}`).join(' ')"
      class="robot-body"
      data-testid="robot-body"
    />
    <!-- 黄黑警示条：前缘 + 后缘（黑虚线上叠黄实线） -->
    <g class="robot-warning" data-testid="robot-warning">
      <polyline
        :points="`${model.corners[0].u},${model.corners[0].v} ${model.corners[1].u},${model.corners[1].v}`"
        class="stripe-yellow"
      />
      <polyline
        :points="`${model.corners[0].u},${model.corners[0].v} ${model.corners[1].u},${model.corners[1].v}`"
        class="stripe-black"
      />
      <polyline
        :points="`${model.corners[2].u},${model.corners[2].v} ${model.corners[3].u},${model.corners[3].v}`"
        class="stripe-yellow"
      />
      <polyline
        :points="`${model.corners[2].u},${model.corners[2].v} ${model.corners[3].u},${model.corners[3].v}`"
        class="stripe-black"
      />
    </g>
    <!-- 车头 / 车尾标记 -->
    <circle
      :cx="model.front.u"
      :cy="model.front.v"
      r="2.5"
      class="robot-front-dot"
      data-testid="robot-front"
    />
    <circle :cx="model.rear.u" :cy="model.rear.v" r="2.5" class="robot-rear-dot" data-testid="robot-rear" />
    <!-- 中心点 -->
    <circle :cx="model.center.u" :cy="model.center.v" r="2" class="robot-center" data-testid="robot-center" />
    <!-- 车头方向箭头 -->
    <line
      :x1="model.front.u"
      :y1="model.front.v"
      :x2="model.heading.u"
      :y2="model.heading.v"
      class="robot-arrow"
      marker-end="url(#robot-arrowhead)"
      data-testid="robot-arrow"
    />
    <defs>
      <marker
        id="robot-arrowhead"
        viewBox="0 0 8 8"
        refX="7"
        refY="4"
        markerWidth="8"
        markerHeight="8"
        orient="auto-start-reverse"
      >
        <path d="M0,0 L8,4 L0,8 Z" class="robot-arrowhead" />
      </marker>
    </defs>
    <!-- 车辆标签（R002） -->
    <text
      :x="model.center.u"
      :y="model.center.v"
      text-anchor="middle"
      class="robot-label"
      data-testid="robot-label"
    >
      {{ label }}
    </text>
  </g>
</template>

<style scoped>
.robot-body {
  fill: #c62828;
  fill-opacity: 0.92;
  stroke: #7f1d1d;
  stroke-width: 1;
}
.stripe-yellow {
  fill: none;
  stroke: #f9a825;
  stroke-width: 3;
}
.stripe-black {
  fill: none;
  stroke: #1a1a1a;
  stroke-width: 3;
  stroke-dasharray: 6 6;
}
.robot-front-dot {
  fill: #ffffff;
  stroke: #1a1a1a;
  stroke-width: 0.8;
}
.robot-rear-dot {
  fill: #1a1a1a;
  stroke: #ffffff;
  stroke-width: 0.8;
}
.robot-center {
  fill: #ffffff;
  stroke: #7f1d1d;
  stroke-width: 0.8;
}
.robot-arrow {
  stroke: #1a1a1a;
  stroke-width: 2.5;
  marker-end: url(#robot-arrowhead);
}
.robot-arrowhead {
  fill: #1a1a1a;
}
.robot-label {
  font-size: 11px;
  font-weight: 700;
  fill: #7f1d1d;
  paint-order: stroke;
  stroke: #ffffff;
  stroke-width: 3;
  translate: 0 20px;
}
</style>
