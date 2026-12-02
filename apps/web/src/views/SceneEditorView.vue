<template>
  <section class="scene-editor" data-testid="scene-editor">
    <header class="se-bar">
      <div class="se-title">
        <h1>地图场景编辑器</h1>
        <span class="se-status" :data-status="editor?.scene.status ?? 'NONE'" data-testid="se-status">{{
          statusText
        }}</span>
        <span v-if="editor" class="se-note" data-testid="se-persist"
          >{{
            sceneId ? `服务器 ${editor.scene.status} rev ${serverRevision}` : '本地草稿 · 未保存到服务器'
          }}
          <template v-if="digest"> · 摘要 {{ digest.slice(0, 12) }}…</template> · 可通行性：待验证 ·
          发布≠加载≠运动授权</span
        >
      </div>
      <div class="se-actions">
        <label class="se-file">
          导入 YAML + PGM/PNG
          <input
            data-testid="se-import"
            type="file"
            multiple
            accept=".yaml,.yml,.pgm,.png"
            @change="onImport"
          />
        </label>
        <button
          type="button"
          :disabled="!editor?.canUndo"
          data-testid="se-undo"
          @click="act(() => editor!.undo())"
        >
          撤销
        </button>
        <button
          type="button"
          :disabled="!editor?.canRedo"
          data-testid="se-redo"
          @click="act(() => editor!.redo())"
        >
          重做
        </button>
        <button
          type="button"
          :disabled="!editor || !sceneId || saving || editor.scene.status !== 'DRAFT'"
          data-testid="se-save"
          @click="save"
        >
          {{ saving ? '保存中…' : '保存草稿' }}
        </button>
        <button
          v-if="editor && sceneId && editor.scene.status !== 'DRAFT'"
          type="button"
          :disabled="busy"
          data-testid="se-new-draft"
          @click="copyToDraft"
        >
          复制为新草稿
        </button>
        <button
          v-if="editor && sceneId && editor.scene.status === 'PUBLISHED'"
          type="button"
          :disabled="busy"
          data-testid="se-archive"
          @click="archive"
        >
          归档
        </button>
        <button type="button" :disabled="!editor" data-testid="se-validate" @click="runValidate">
          发布前校验
        </button>
        <button
          type="button"
          :disabled="!editor || !sceneId || busy || editor.scene.status !== 'DRAFT' || editor.dirty"
          :title="editor?.dirty ? '请先保存草稿' : '原子发布：校验、计算摘要并冻结为不可变资产'"
          data-testid="se-publish"
          @click="publish"
        >
          发布
        </button>
      </div>
    </header>

    <p
      v-if="error"
      class="se-error"
      :class="`level-${noticeLevel}`"
      :role="noticeLevel === 'error' ? 'alert' : 'status'"
      :data-level="noticeLevel"
      data-testid="se-error"
    >
      <span>{{ error }}</span>
      <button
        type="button"
        class="se-error-close"
        data-testid="se-error-dismiss"
        aria-label="关闭提示"
        @click="error = ''"
      >
        ×
      </button>
    </p>

    <section v-if="!editor" class="se-list" data-testid="se-scene-list">
      <h2>已保存场景</h2>
      <p v-if="!scenes.length" class="se-meta">暂无已保存场景；导入导航地图后保存即可在此重新打开。</p>
      <button
        v-for="item in scenes"
        :key="item.scene_id"
        type="button"
        class="se-item"
        :data-testid="`se-open-${item.version}`"
        @click="reopen(item.scene_id)"
      >
        {{ item.map_code }} · {{ item.version }} · {{ item.status }} rev {{ item.revision }} ·
        {{ item.points }} 点 / {{ item.routes }} 路线
        <span v-if="item.scene_digest" class="num">· {{ item.scene_digest.slice(0, 8) }}</span>
      </button>
    </section>
    <div v-if="!editor" class="se-empty">
      <p>
        导入 ROS map_server 导出的 YAML 与同名 PGM/PNG
        后开始编辑。文件只在浏览器内解析预览，服务端将重复校验。
      </p>
      <p>
        限制：YAML ≤ 64 KiB，图像 ≤ 10 MiB（与 API 上传上限一致），单边 ≤ 8192 px；YAML
        只允许引用同时上传的同名图像。导入后服务端复检并保存为草稿。
      </p>
    </div>

    <div v-else class="se-body">
      <aside class="se-tree" aria-label="资产树">
        <div v-for="group in groups" :key="group.kind" class="se-group">
          <div class="se-group-head">
            <button
              type="button"
              class="se-fold"
              :aria-expanded="!folded[group.kind]"
              :data-testid="`se-fold-${group.kind}`"
              @click="folded[group.kind] = !folded[group.kind]"
            >
              {{ folded[group.kind] ? '▸' : '▾' }} {{ group.label }}（{{ group.items.length }}）
            </button>
            <button
              type="button"
              :class="{ active: addKind === group.kind }"
              :data-testid="`se-add-${group.kind}`"
              @click="addKind = addKind === group.kind ? null : group.kind"
            >
              {{ addKind === group.kind ? '点击地图放置…' : '新增' }}
            </button>
          </div>
          <button
            v-for="p in folded[group.kind] ? [] : group.items"
            :key="p.point_id"
            type="button"
            class="se-item"
            :class="{ selected: p.point_id === selectedId }"
            @click="selectedId = p.point_id"
          >
            {{ p.code }}
            <span class="num"
              >{{ p.pose.x.toFixed(2) }}, {{ p.pose.y.toFixed(2) }}
              <i
                v-if="cellOf(p.point_id)"
                class="se-cell"
                :data-cell="cellOf(p.point_id)"
                :title="CELL_LABEL[cellOf(p.point_id)!]"
                >{{ CELL_MARK[cellOf(p.point_id)!] }}</i
              ></span
            >
          </button>
        </div>
        <div class="se-group">
          <div class="se-group-head">
            <span>路线（{{ editor.scene.routes.length }}）</span>
            <button
              type="button"
              :disabled="routeCandidates.length < 2"
              data-testid="se-add-route"
              @click="addRoute"
            >
              由巡检点生成
            </button>
          </div>
          <div v-for="r in editor.scene.routes" :key="r.route_id" class="se-item static">
            <input
              class="se-route-code"
              :value="r.code"
              :data-testid="`se-route-name-${r.code}`"
              aria-label="路线名称"
              @change="
                act(() => editor!.renameRoute(r.route_id, ($event.target as HTMLInputElement).value.trim()))
              "
            />
            <span class="se-meta"
              >{{ r.point_refs.length }} 点 · 参考连线 {{ editor.routeLength(r.route_id).toFixed(1) }} m ·
              {{ r.arrivals.filter((a) => a === 'STOP').length }} 停靠</span
            >
            <label class="se-meta"
              ><input
                type="checkbox"
                :checked="r.closed"
                :data-testid="`se-route-closed-${r.code}`"
                @change="
                  act(() => editor!.setRouteClosed(r.route_id, ($event.target as HTMLInputElement).checked))
                "
              />闭合</label
            >
            <button
              type="button"
              class="link"
              :data-testid="`se-reverse-${r.code}`"
              @click="reverseWithNotice(r.route_id)"
            >
              反向
            </button>
            <button
              type="button"
              class="link"
              :disabled="!selected"
              :data-testid="`se-append-${r.code}`"
              @click="act(() => editor!.appendToRoute(r.route_id, selected!.point_id))"
            >
              追加选中点
            </button>
            <ol class="se-waypoints" :data-testid="`se-route-${r.code}`">
              <li v-for="(ref, i) in r.point_refs" :key="i">
                {{ pointCode(ref) }}
                <button
                  type="button"
                  class="link"
                  :disabled="i === 0"
                  :data-testid="`se-up-${r.code}-${i}`"
                  aria-label="上移"
                  @click="act(() => editor!.moveRouteRef(r.route_id, i, i - 1))"
                >
                  ↑
                </button>
                <button
                  type="button"
                  class="link"
                  :disabled="i === r.point_refs.length - 1"
                  :data-testid="`se-down-${r.code}-${i}`"
                  aria-label="下移"
                  @click="act(() => editor!.moveRouteRef(r.route_id, i, i + 1))"
                >
                  ↓
                </button>
                <button
                  type="button"
                  class="link"
                  :disabled="r.point_refs.length <= 2"
                  :data-testid="`se-remove-${r.code}-${i}`"
                  aria-label="移出路线"
                  @click="act(() => editor!.removeRouteRef(r.route_id, i))"
                >
                  ✕
                </button>
                <button
                  type="button"
                  class="link"
                  :data-testid="`se-arrival-${r.code}-${i}`"
                  :aria-pressed="r.arrivals[i] === 'STOP'"
                  @click="
                    act(() =>
                      editor!.setArrival(r.route_id, i, r.arrivals[i] === 'STOP' ? 'PASS_THROUGH' : 'STOP'),
                    )
                  "
                >
                  {{ r.arrivals[i] === 'STOP' ? '停靠' : '经过' }}
                </button>
              </li>
            </ol>
          </div>
        </div>
        <div class="se-group">
          <div class="se-group-head">
            <span>车位（{{ editor.scene.parking_slots.length }}）</span>
            <button type="button" data-testid="se-add-slot" :disabled="!selected" @click="addSlotAtSelected">
              以选中点建车位
            </button>
          </div>
          <div class="se-tools-line">
            <button
              type="button"
              :class="{ active: slotTool === 'rect' }"
              data-testid="se-slot-tool-rect"
              @click="setSlotTool('rect')"
            >
              绘制矩形车位
            </button>
            <button
              type="button"
              :class="{ active: slotTool === 'poly' }"
              data-testid="se-slot-tool-poly"
              @click="setSlotTool('poly')"
            >
              手绘多边形车位
            </button>
          </div>
          <p v-if="slotTool" class="se-meta" data-testid="se-slot-tool-hint">
            {{
              slotTool === 'rect'
                ? '在画布上按住并拖动绘制矩形（默认轴对齐，画好后可用旋转手柄或属性面板调整朝向）'
                : '单击画布依次添加顶点，双击或回车完成（≥3 顶点），Esc 取消'
            }}
          </p>
          <button
            v-for="x in editor.scene.parking_slots"
            :key="x.slot_id"
            type="button"
            class="se-item"
            :class="{ selected: x.slot_id === selectedSlotId }"
            :data-testid="`se-slot-item-${x.code}`"
            @click="selectedSlotId = x.slot_id"
          >
            <span>{{ x.code }}<i v-if="!x.enabled" class="se-meta">· 已停用</i></span>
            <span class="num">{{ x.polygon.length }} 顶点</span>
          </button>
        </div>
        <div class="se-group">
          <div class="se-group-head">
            <span>右车道走廊（{{ editor.scene.corridors.length }}）</span>
            <button
              type="button"
              data-testid="se-add-corridor"
              :disabled="routeCandidates.length < 2"
              @click="addCorridor"
            >
              沿巡检点生成
            </button>
          </div>
          <div v-for="co in editor.scene.corridors" :key="co.corridor_id" class="se-item static">
            {{ co.code }} · {{ co.width_m }} m
          </div>
        </div>
        <div class="se-group" data-testid="se-teach">
          <div class="se-group-head"><span>当前位置示教</span></div>
          <label class="se-meta"
            >车辆 <input v-model="teachVehicle" data-testid="se-teach-vehicle" placeholder="vehicle_id"
          /></label>
          <button
            type="button"
            :disabled="!sceneId || busy || !teachVehicle.trim()"
            data-testid="se-teach-check"
            @click="checkTeach"
          >
            检查示教资格
          </button>
          <p
            v-if="teachCheck"
            class="se-meta"
            :class="teachCheck.eligible ? 'ok' : 'warn'"
            data-testid="se-teach-result"
          >
            {{ teachCheck.eligible ? '可示教' : `不可示教：${teachCheck.code}` }} · {{ teachCheck.detail }}
          </p>
          <button
            type="button"
            :disabled="!sceneId || busy || editor.dirty || !teachCheck?.eligible"
            data-testid="se-teach-go"
            @click="teach"
          >
            以车辆实时位姿建巡检点
          </button>
          <p class="se-meta">
            服务端读取车辆实时位姿：在线、定位 OK、位姿接收 ≤2 s 且车端观测时间可信、当前启动会话、
            场景已登记且车辆上报一致的导航地图校验和；不使用浏览器坐标。不满足时仍可人工编辑坐标。
          </p>
        </div>
        <div class="se-group" data-testid="se-checksum">
          <div class="se-group-head"><span>导航地图校验和</span></div>
          <input v-model="checksumInput" data-testid="se-checksum-input" placeholder="车端 map_checksum" />
          <button
            type="button"
            :disabled="!sceneId || busy || editor.dirty || editor.scene.status !== 'DRAFT'"
            data-testid="se-checksum-save"
            @click="saveChecksum"
          >
            登记
          </button>
        </div>
        <div class="se-group" data-testid="se-console">
          <div class="se-group-head"><span>首页显示（不是加载/授权）</span></div>
          <input v-model="consoleVehicle" data-testid="se-console-vehicle" placeholder="vehicle_id" />
          <button
            type="button"
            :disabled="!sceneId || busy || !consoleVehicle.trim()"
            data-testid="se-console-bind"
            @click="bindConsole"
          >
            设为该车首页场景
          </button>
          <p v-if="consoleState" class="se-meta" data-testid="se-console-state">{{ consoleState }}</p>
        </div>
      </aside>

      <div ref="canvasHost" class="se-canvas" data-testid="se-canvas">
        <svg
          :width="vp.width"
          :height="vp.height"
          @click="onCanvasClick"
          @pointerdown="startPan"
          @pointermove="onMove"
          @pointerup="endDrag"
          @pointerleave="endDrag"
          @wheel.prevent="onWheel"
        >
          <image
            v-if="preview"
            :href="preview"
            :x="imgBox.x"
            :y="imgBox.y"
            :width="imgBox.w"
            :height="imgBox.h"
            :transform="imgBox.t"
            preserveAspectRatio="none"
          />
          <g v-for="r in editor.scene.routes" :key="r.route_id">
            <line
              v-for="(s, i) in editor.routeSegments(r.route_id)"
              :key="i"
              v-bind="seg(s)"
              class="se-route"
              marker-end="url(#se-arrow)"
            />
          </g>
          <defs>
            <marker
              id="se-arrow"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="7"
              markerHeight="7"
              orient="auto-start-reverse"
            >
              <path d="M0,0 L10,5 L0,10 z" class="se-arrow" />
            </marker>
          </defs>
          <g v-if="drawSlotPreview" class="se-slot-g preview" data-testid="se-slot-draw-preview">
            <polygon :points="drawSlotPreview" class="se-slot" />
          </g>
          <g v-if="polySlotPreview.length" class="se-slot-g preview" data-testid="se-slot-poly-preview">
            <polyline :points="polySlotPreview" class="se-slot-polyline" />
            <circle
              v-for="(v, i) in polySlotPoints"
              :key="i"
              :cx="scr(v).x"
              :cy="scr(v).y"
              r="4"
              class="se-slot-vertex"
            />
          </g>
          <g
            v-for="x in editor.scene.parking_slots"
            :key="x.slot_id"
            class="se-slot-g"
            :class="{ dragging: x.slot_id === slotDragId }"
          >
            <polygon
              :points="slotScreenPoints(x)"
              class="se-slot"
              :class="{ selected: x.slot_id === selectedSlotId, disabled: !x.enabled }"
              :data-testid="`se-slot-${x.code}`"
              role="button"
              :tabindex="editor.scene.status === 'DRAFT' ? 0 : undefined"
              :aria-label="`车位 ${x.code}`"
              @pointerdown.stop="startSlotDrag(x.slot_id)"
              @click.stop="selectedSlotId = x.slot_id"
              @keydown.enter.prevent="selectedSlotId = x.slot_id"
            />
            <text
              :x="scr(x.center).x"
              :y="scr(x.center).y - 6"
              text-anchor="middle"
              class="se-slot-label"
              data-testid="se-slot-label"
            >
              {{ x.code }}
            </text>
            <g
              v-if="x.slot_id === selectedSlotId && editor.scene.status === 'DRAFT'"
              :transform="`translate(${scr(x.center).x},${scr(x.center).y})`"
            >
              <circle
                r="6"
                class="se-rotate"
                :data-testid="`se-slot-rotate-${x.code}`"
                @pointerdown.stop="startSlotRotate(x.slot_id)"
              />
            </g>
          </g>
          <!-- A1：1 m 作业包络预览（候选虚线琥珀 / 已选点浅蓝），只预览不运动 -->
          <g v-if="opPreviewPolys" class="se-op-preview" :class="{ candidate: opPreviewPolys.candidate }">
            <polygon :points="opPreviewPolys.body" class="se-op-body" data-testid="se-op-body-preview" />
            <polygon :points="opPreviewPolys.band" class="se-op-band" data-testid="se-op-band-preview" />
            <text
              v-if="opPreviewPolys.candidate"
              :x="scr(opSuggestion!.q).x"
              :y="scr(opSuggestion!.q).y - 6"
              text-anchor="middle"
              class="se-op-q-label"
            >
              边界参考点 q
            </text>
          </g>
          <g
            v-for="p in editor.scene.points"
            :key="p.point_id"
            :transform="`translate(${scr(posOf(p)).x},${scr(posOf(p)).y})`"
            class="se-point"
            :class="[p.kind, { selected: p.point_id === selectedId }]"
            :data-testid="`se-point-${p.code}`"
            @pointerdown.stop="startDrag(p.point_id)"
            @click.stop="selectedId = p.point_id"
          >
            <g :transform="`rotate(${headingDeg(p)})`">
              <circle r="8" />
              <line x1="0" y1="0" x2="16" y2="0" />
              <circle
                v-if="p.point_id === selectedId && editor.scene.status === 'DRAFT'"
                cx="22"
                cy="0"
                r="6"
                class="se-rotate"
                :data-testid="`se-rotate-${p.code}`"
                @pointerdown.stop="startRotate(p.point_id)"
              />
            </g>
            <text x="11" y="-10">{{ p.code }}</text>
          </g>
        </svg>
        <div class="se-cursor num" aria-live="polite">{{ cursorText }}</div>
        <div class="se-tools">
          <button
            v-for="l in layerOptions"
            :key="l.kind"
            type="button"
            :class="{ active: baseKind === l.kind }"
            :data-testid="`se-layer-${l.kind}`"
            @click="setBase(l.kind)"
          >
            {{ l.label }}
          </button>
          <button type="button" data-testid="se-zoom-in" aria-label="放大" @click="zoomBy(1.25)">＋</button>
          <button type="button" data-testid="se-zoom-out" aria-label="缩小" @click="zoomBy(0.8)">－</button>
          <button type="button" data-testid="se-zoom-reset" aria-label="全图" @click="zoomReset">全图</button>
        </div>
      </div>

      <aside class="se-inspector" aria-label="属性检查器" data-testid="se-inspector">
        <template v-if="selectedSlot">
          <h2>车位 {{ selectedSlot.code }}</h2>
          <label
            >编号<input
              :value="selectedSlot.code"
              data-testid="se-slot-code"
              @change="
                act(() =>
                  editor!.updateSlot(selectedSlot!.slot_id, {
                    code: ($event.target as HTMLInputElement).value.trim(),
                  }),
                )
              "
          /></label>
          <label class="se-meta"
            ><span
              ><input
                type="checkbox"
                :checked="selectedSlot.enabled"
                data-testid="se-slot-enabled"
                @change="
                  act(() =>
                    editor!.updateSlot(selectedSlot!.slot_id, {
                      enabled: ($event.target as HTMLInputElement).checked,
                    }),
                  )
                "
              />启用（停用后历史引用保留，但不可作为任务目标）</span
            ></label
          >
          <label
            >中心 X（米）<input
              type="number"
              step="0.01"
              :value="selectedSlot.center.x"
              data-testid="se-slot-cx"
              @change="
                commitSlotNumber(
                  $event,
                  (v) => ({ x: v }),
                  () => String(selectedSlot!.center.x),
                )
              "
          /></label>
          <label
            >中心 Y（米）<input
              type="number"
              step="0.01"
              :value="selectedSlot.center.y"
              data-testid="se-slot-cy"
              @change="
                commitSlotNumber(
                  $event,
                  (v) => ({ y: v }),
                  () => String(selectedSlot!.center.y),
                )
              "
          /></label>
          <label
            >朝向 yaw（度）<input
              type="number"
              step="1"
              :value="((selectedSlot.center.yaw * 180) / Math.PI).toFixed(1)"
              data-testid="se-slot-yaw"
              @change="
                commitSlotNumber(
                  $event,
                  (v) => ({ yaw: (v * Math.PI) / 180 }),
                  () => ((selectedSlot!.center.yaw * 180) / Math.PI).toFixed(1),
                )
              "
          /></label>
          <p v-if="slotRect" class="se-meta" data-testid="se-slot-rect-size">
            识别为矩形 · 长 {{ slotRect.length.toFixed(2) }} m × 宽 {{ slotRect.width.toFixed(2) }} m
          </p>
          <p v-else class="se-meta">
            任意多边形（{{ selectedSlot.polygon.length }} 顶点）；修改顶点坐标即可调整形状
          </p>
          <div class="se-slot-vertices" data-testid="se-slot-vertices">
            <div v-for="(v, i) in selectedSlot.polygon" :key="i" class="se-slot-vertex-row">
              <span class="num">V{{ i + 1 }}</span>
              <input
                type="number"
                step="0.01"
                :value="v.x"
                :aria-label="`顶点${i + 1} X`"
                @change="
                  act(() => {
                    const poly = selectedSlot!.polygon.map((q, k) =>
                      k === i ? { x: Number(($event.target as HTMLInputElement).value), y: q.y } : { ...q },
                    )
                    editor!.updateSlot(selectedSlot!.slot_id, { polygon: poly })
                  })
                "
              />
              <input
                type="number"
                step="0.01"
                :value="v.y"
                :aria-label="`顶点${i + 1} Y`"
                @change="
                  act(() => {
                    const poly = selectedSlot!.polygon.map((q, k) =>
                      k === i ? { x: q.x, y: Number(($event.target as HTMLInputElement).value) } : { ...q },
                    )
                    editor!.updateSlot(selectedSlot!.slot_id, { polygon: poly })
                  })
                "
              />
            </div>
          </div>
          <p class="se-meta">
            拖动多边形整体移动；中心手柄旋转（多边形与朝向一起转）；顶点精确输入走同一命令栈（一次撤销一步）。
          </p>
          <p class="se-meta" data-testid="se-slot-assoc">
            关联点位：{{
              editor
                .pointsOfSlot(selectedSlot.slot_id)
                .map((p) => `${p.code}(${kindLabel[p.kind]})`)
                .join('、') || '未配置检测/作业点（在运行地图上该车位不可作为导航目标）'
            }}
          </p>
          <section v-if="editor.scene.status === 'DRAFT'" class="se-op" data-testid="se-op-suggest">
            <h3>右侧 1 m 作业点建议</h3>
            <p class="se-meta">
              名义净距 {{ NOMINAL_OPERATION_GAP_M.toFixed(1) }} m（车体外缘→目标车外缘）· 门帘展开
              {{ DOOR_DEPTH_M.toFixed(2) }} m（CANDIDATE 预览）· 规划值，现场验证前不显示可安全展开
            </p>
            <template v-if="slotRect">
              <p class="se-meta">选择靠车道一侧边界（目标车外缘参考边；非矩形/转角车位不自动选边）：</p>
              <div class="se-op-edges" data-testid="se-op-edges">
                <button
                  v-for="(e, i) in slotEdges"
                  :key="i"
                  type="button"
                  :data-testid="`se-op-edge-${i}`"
                  @click="suggestOp(i)"
                >
                  边{{ i + 1 }}（{{ e.len.toFixed(2) }} m）
                </button>
              </div>
              <p v-if="opSuggestionError" class="se-meta warn" data-testid="se-op-suggest-error">
                {{ opSuggestionError }}
              </p>
              <template v-if="opSuggestion">
                <div class="se-op-adjust">
                  <label
                    >X（米）<input
                      type="number"
                      step="0.01"
                      :value="opSuggestion.pose.x.toFixed(3)"
                      data-testid="se-op-x"
                      @change="setOpNumber('x', $event)"
                  /></label>
                  <label
                    >Y（米）<input
                      type="number"
                      step="0.01"
                      :value="opSuggestion.pose.y.toFixed(3)"
                      data-testid="se-op-y"
                      @change="setOpNumber('y', $event)"
                  /></label>
                  <label
                    >yaw（度）<input
                      type="number"
                      step="1"
                      :value="((opSuggestion.pose.yaw * 180) / Math.PI).toFixed(1)"
                      data-testid="se-op-yaw"
                      @change="setOpNumber('yaw', $event)"
                  /></label>
                </div>
                <p class="se-meta num" data-testid="se-op-gaps">
                  名义 {{ opGaps?.nominal_gap_m.toFixed(2) }} m · 计划边界距离
                  {{ opGaps?.planned_gap_to_slot_boundary_m?.toFixed(3) ?? '—' }} m · 实测
                  {{ opGaps?.measured_gap_m ?? 'null' }} · 最小验证
                  {{ opGaps?.minimum_verified_gap_m ?? 'null' }}
                </p>
                <p
                  v-for="c in opChecks"
                  :key="c.code"
                  class="se-meta"
                  :class="c.level"
                  data-testid="se-op-check"
                >
                  {{ opCheckLabel[c.code] || c.code }} · {{ c.detail }}
                </p>
                <div class="se-op-actions">
                  <button
                    type="button"
                    :disabled="opBlocked"
                    :title="
                      opBlocked
                        ? '存在 error 级检查（占用/未知/重叠/走廊），确认前请先微调姿态'
                        : '生成 FIRE 作业点（一次撤销可回到生成前）'
                    "
                    data-testid="se-op-confirm"
                    @click="confirmOpSuggestion"
                  >
                    确认草稿
                  </button>
                  <button
                    type="button"
                    class="text-button"
                    data-testid="se-op-cancel"
                    @click="cancelOpSuggestion"
                  >
                    取消
                  </button>
                </div>
              </template>
            </template>
            <p v-else class="se-meta warn">非矩形车位：不自动选边，请手动放置消防作业点并编辑姿态。</p>
          </section>
          <button
            type="button"
            class="danger"
            data-testid="se-slot-delete"
            @click="
              act(() => {
                editor!.deleteSlot(selectedSlot!.slot_id)
                selectedSlotId = null
              })
            "
          >
            删除车位
          </button>
        </template>
        <template v-else-if="selected">
          <h2>{{ kindLabel[selected.kind] }}</h2>
          <label
            >编号<input
              :value="selected.code"
              data-testid="se-code"
              @change="patch({ code: ($event.target as HTMLInputElement).value })"
          /></label>
          <label
            >X（米）<input
              type="number"
              step="0.01"
              :value="selected.pose.x"
              data-testid="se-x"
              @change="
                commitNumber(
                  $event,
                  (v) => ({ x: v }),
                  () => String(selected!.pose.x),
                )
              "
          /></label>
          <label
            >Y（米）<input
              type="number"
              step="0.01"
              :value="selected.pose.y"
              data-testid="se-y"
              @change="
                commitNumber(
                  $event,
                  (v) => ({ y: v }),
                  () => String(selected!.pose.y),
                )
              "
          /></label>
          <label
            >yaw（度，0=+X 逆时针）<input
              type="number"
              step="1"
              :value="((selected.pose.yaw * 180) / Math.PI).toFixed(1)"
              data-testid="se-yaw"
              @change="
                commitNumber(
                  $event,
                  (v) => ({ yaw: (v * Math.PI) / 180 }),
                  () => ((selected!.pose.yaw * 180) / Math.PI).toFixed(1),
                )
              "
          /></label>
          <label
            >类型<select
              :value="selected.kind"
              data-testid="se-kind"
              @change="patch({ kind: ($event.target as HTMLSelectElement).value as PointKind })"
            >
              <option v-for="(label, kind) in kindLabel" :key="kind" :value="kind">{{ label }}</option>
            </select></label
          >
          <p class="se-meta">来源：{{ taughtLabel[selected.taught_from ?? 'MANUAL_INPUT'] }} · frame=map</p>
          <p
            class="se-meta"
            data-testid="se-cell-line"
            :class="cellOf(selected.point_id) === 'free' ? 'ok' : 'warn'"
          >
            栅格：{{
              cellOf(selected.point_id)
                ? CELL_LABEL[cellOf(selected.point_id)!]
                : '未保存或未检查（保存后由服务器按导航栅格检查）'
            }}
          </p>
          <p class="se-meta">
            坐标合法 ≠ 栅格空闲 ≠ 整车可通行；可通行性由车端导航验证。拖动地图上的方向箭头可旋转朝向。
          </p>
          <template v-if="selected.kind === 'FIRE_OPERATION'">
            <p class="se-meta warn" data-testid="se-gap-pending">
              作业净距名义 {{ NOMINAL_OPERATION_GAP_M.toFixed(1) }} m（右侧车体外缘→目标车外缘）· 门帘展开
              {{ DOOR_DEPTH_M.toFixed(2) }} m。规划值待现场验证：需实测作业侧净距、真实门帘包络、整车
              footprint、 定位误差与机械状态共同确认；未验证前该点保持
              PENDING_VERIFICATION，不作为真实运动依据。
            </p>
            <p v-if="opGaps" class="se-meta num" data-testid="se-op-point-gaps">
              名义 {{ opGaps.nominal_gap_m.toFixed(2) }} m · 计划边界距离
              {{ opGaps.planned_gap_to_slot_boundary_m?.toFixed(3) ?? '—' }} m · 实测
              {{ opGaps.measured_gap_m ?? 'null' }} · 最小验证 {{ opGaps.minimum_verified_gap_m ?? 'null' }}
            </p>
            <p v-for="c in opChecks" :key="c.code" class="se-meta" :class="c.level">
              {{ opCheckLabel[c.code] || c.code }} · {{ c.detail }}
            </p>
          </template>
          <button
            type="button"
            class="danger"
            data-testid="se-delete"
            @click="
              act(() => {
                editor!.deletePoint(selected!.point_id)
                selectedId = null
              })
            "
          >
            删除点位
          </button>
        </template>
        <template v-else>
          <h2>导航地图</h2>
          <dl class="se-meta-list num">
            <dt>图像</dt>
            <dd>{{ meta?.image }}</dd>
            <dt>分辨率</dt>
            <dd>{{ meta?.resolution }} m/px</dd>
            <dt>尺寸</dt>
            <dd>
              {{ grid?.widthPx }}×{{ grid?.heightPx }} px（{{ grid?.widthM.toFixed(1) }}×{{
                grid?.heightM.toFixed(1)
              }}
              m）
            </dd>
            <dt>原点</dt>
            <dd>{{ meta?.origin.x }}, {{ meta?.origin.y }}, {{ meta?.origin.yaw }}</dd>
            <dt>阈值</dt>
            <dd>
              free {{ meta?.free_thresh }} / occ {{ meta?.occupied_thresh }} / negate {{ meta?.negate }}
            </dd>
            <dt>摘要</dt>
            <dd>{{ editor.scene.nav_map.image_sha256.slice(0, 12) }}…</dd>
          </dl>
          <p class="se-meta">可通行性：待验证（无真实规划证据，不默认通过）</p>
        </template>
        <div v-if="issues.length" class="se-issues" data-testid="se-issues">
          <h3>校验结果</h3>
          <p v-for="(i, k) in issues" :key="k" :class="i.level">{{ issueText(i.code) }} · {{ i.ref }}</p>
        </div>
      </aside>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, triggerRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/lib/api'
import {
  apiErrorCode,
  apiErrorText,
  bindConsoleScene,
  archiveScene,
  newDraftFrom,
  pointChecks,
  type PointCheck,
  teachEligibility,
  type TeachEligibility,
  fetchLayerUrl,
  importScene,
  listScenes,
  loadNavImage,
  loadScene,
  publishScene,
  saveScene,
  setNavMapChecksum,
  teachPoint,
  toEditorState,
  type SceneListItem,
  type ServerScene,
} from '@/lib/scene-api'
import { MapAdapter, type Point } from '@/lib/map-adapter'
import {
  NavMapGrid,
  bindImage,
  parseMapYaml,
  parseRaster,
  sha256Hex,
  type NavMapMeta,
  type RasterInfo,
} from '@/lib/nav-map'
import {
  SceneEditor,
  detectRectangle,
  makePose,
  newSceneId,
  rectangleCorners,
  type Issue,
  type ParkingSlot,
  type PointKind,
  type Pose,
  type ScenePoint,
  type XY,
} from '@/lib/scene-editor'
import {
  NOMINAL_OPERATION_GAP_M,
  DOOR_DEPTH_M,
  blockingChecks,
  checkOperationEnvelope,
  operationGapDisplay,
  suggestRightSideOperationPoint,
  type EnvelopeContext,
  type OperationCheck,
} from '@/lib/operation-geometry'

const route = useRoute()
const router = useRouter()
const sceneId = ref<string | null>(null)
const serverRevision = ref(0)
const saving = ref(false)
const busy = ref(false)
const scenes = ref<SceneListItem[]>([])
const digest = ref<string | null>(null)
const teachVehicle = ref('')
const consoleVehicle = ref('R002')
const teachCheck = ref<TeachEligibility | null>(null)
const folded = reactive<Record<string, boolean>>({})
const checks = ref<Record<string, PointCheck['cell']>>({})
const CELL_LABEL: Record<PointCheck['cell'], string> = {
  free: '中心栅格空闲（不代表整车可通行）',
  occupied: '中心栅格为占用区，请复核',
  unknown: '中心栅格为未知区，请复核',
  outside: '点位在导航地图范围外',
}
const CELL_MARK: Record<PointCheck['cell'], string> = { free: '✓', occupied: '!', unknown: '?', outside: '✗' }
function cellOf(id: string): PointCheck['cell'] | undefined {
  return checks.value[id]
}
async function refreshChecks(): Promise<void> {
  if (!sceneId.value) return
  try {
    const r = await pointChecks(sceneId.value)
    checks.value = Object.fromEntries(r.points.map((p) => [p.point_id, p.cell]))
  } catch {
    checks.value = {}
  }
}
const rotateId = ref<string | null>(null)
function startRotate(id: string): void {
  rotateId.value = id
}
function reverseWithNotice(routeId: string): void {
  if (act(() => editor.value!.reverseRoute(routeId)))
    error.value =
      '已反向：仅反转航点顺序（停靠属性随航点移动）；各点位朝向保持原值，请逐点确认反向行驶时的到达朝向'
}
async function copyToDraft(): Promise<void> {
  if (!sceneId.value || !editor.value) return
  const version = `${editor.value.scene.nav_map.map_version}-d${Date.now().toString(36)}`.slice(0, 32)
  busy.value = true
  try {
    const created = await newDraftFrom(sceneId.value, version)
    await openServerScene(created.scene_id)
    await router.replace({ query: { ...route.query, scene: created.scene_id } })
    error.value = `已复制为新草稿 ${created.version}；原发布版本保持不变`
  } catch (err) {
    error.value = `复制新草稿被拒绝：${apiErrorText(err)}`
  } finally {
    busy.value = false
  }
}
async function archive(): Promise<void> {
  if (!sceneId.value) return
  await guarded('归档', () => archiveScene(sceneId.value!))
}
async function checkTeach(): Promise<void> {
  if (!sceneId.value) return
  try {
    teachCheck.value = await teachEligibility(sceneId.value, teachVehicle.value.trim())
  } catch (err) {
    teachCheck.value = null
    error.value = `示教资格检查失败：${apiErrorText(err)}`
  }
}
const consoleState = ref('')
// WEB-R2: the editor shows the same server-verified display layer as the console home page
const currentScene = shallowRef<ServerScene | null>(null)
const baseKind = ref<'OPERATIONAL' | 'RAW' | 'NAV'>('NAV')
let navPreview = ''
const layerOptions = computed(() => {
  const layers = currentScene.value?.display_layers ?? []
  const out: { kind: 'OPERATIONAL' | 'RAW' | 'NAV'; label: string }[] = []
  if (layers.some((l) => l.kind === 'OPERATIONAL')) out.push({ kind: 'OPERATIONAL', label: '运营图' })
  if (layers.some((l) => l.kind === 'RAW')) out.push({ kind: 'RAW', label: '原始图' })
  if (!out.length) out.push({ kind: 'NAV', label: '导航栅格' })
  return out
})
const checksumInput = ref('')

const kindLabel: Record<PointKind, string> = {
  INSPECTION: '巡检点',
  FIRE_OPERATION: '消防作业点',
  RETURN_HOME: '返航点',
  WAITING: '等待点',
  TRANSIT: '过渡点',
}
const taughtLabel = { MANUAL_INPUT: '精确输入', MAP_CLICK: '地图放置', VEHICLE_POSE: '当前位置示教' }
const issueLabel: Record<string, string> = {
  RETURN_HOME_POINT_MISSING: '缺少返航点',
  POINT_OUTSIDE_NAV_MAP: '点位超出导航地图范围',
  ROUTE_TOO_SHORT: '路线点数不足',
  ROUTE_POINT_REF_MISSING: '路线引用了不存在的点位',
  TRAVERSABILITY_PENDING_VERIFICATION: '可通行性待真实规划验证',
  NAV_MAP_IDENTITY_INCOMPLETE: '导航地图身份不完整',
}

const editor = shallowRef<SceneEditor | null>(null)
const grid = shallowRef<NavMapGrid | null>(null)
const meta = shallowRef<NavMapMeta | null>(null)
const preview = ref('')
const error = ref('')
// WEB-R4 UI: success / warning / refusal use distinct styles (R3 showed 已复制 in error red)
const noticeLevel = computed<'error' | 'warning' | 'success'>(() => {
  const text = error.value
  if (/被拒绝|失败|错误|冲突/.test(text)) return 'error'
  if (/未修改|注意|未核实|未知区/.test(text)) return 'warning'
  return 'success'
})
const issues = ref<Issue[]>([])
const selectedId = ref<string | null>(null)
const addKind = ref<PointKind | null>(null)
const dragId = ref<string | null>(null)
const dragPos = ref<Point | null>(null)
const cursor = ref<Point | null>(null)
// ---------------------------------------------------------------- W1 slot editing state
const selectedSlotId = ref<string | null>(null)
const slotTool = ref<'rect' | 'poly' | null>(null)
const slotDragId = ref<string | null>(null)
const slotDragPos = ref<Point | null>(null)
const slotDragOrigin = ref<Point>({ x: 0, y: 0 })
const slotRotateId = ref<string | null>(null)
const slotRotatePreview = ref<number | null>(null)
const drawSlot = ref<{ p0: Point; p1: Point } | null>(null)
const polySlotPoints = ref<Point[]>([])
const canvasHost = ref<HTMLElement | null>(null)
const vp = reactive({ width: 800, height: 560 })
const adapter = new MapAdapter({ width_m: 1, height_m: 1, origin_x: 0, origin_y: 0, rotation_rad: 0 }, vp)
let observer: ResizeObserver | null = null
// ---------------------------------------------------------------- A1：1 m 右侧作业姿态
const raster = shallowRef<RasterInfo | null>(null)
const opSuggestion = ref<{ slotId: string; edgeIndex: number; pose: Pose; q: XY } | null>(null)
const opSuggestionError = ref('')

function opContext(ownSlotId: string | null): EnvelopeContext {
  const e = editor.value!
  return {
    slots: e.scene.parking_slots,
    ownSlotId,
    corridors: e.scene.corridors.map((c) => ({
      corridor_id: c.corridor_id,
      code: c.code,
      polygon: e.corridorPolygon(c.corridor_id),
    })),
    grid: grid.value,
    raster: raster.value,
  }
}

/** 候选姿态（未确认）的包络与逐项检查（编辑页实时本地计算，保存后以服务器预检为准）。 */
const opEnvelope = computed(() => {
  const s = opSuggestion.value
  if (!s || !editor.value) return null
  return checkOperationEnvelope(s.pose, opContext(s.slotId))
})
/** 已选 FIRE_OPERATION 点的包络（持久预览；重登后由同一姿态重算，一致）。 */
const selectedOpEnvelope = computed(() => {
  const p = selected.value
  if (!p || p.kind !== 'FIRE_OPERATION' || !editor.value) return null
  const slotId = editor.value.scene.parking_slots.find((x) => x.code === p.parking_slot_code)?.slot_id ?? null
  return checkOperationEnvelope(p.pose, opContext(slotId))
})
const opChecks = computed<OperationCheck[]>(() => {
  const env = opSuggestion.value ? opEnvelope.value : selectedOpEnvelope.value
  return env?.checks ?? []
})
const opBlocked = computed(() => blockingChecks(opChecks.value).length > 0)
const opGaps = computed(() => {
  const env = opSuggestion.value ? opEnvelope.value : selectedOpEnvelope.value
  return env ? operationGapDisplay(env) : null
})
/** 矩形车位四条边界边（目标车外缘参考边候选；q 取边中点，不是车位中心）。 */
const slotEdges = computed(() => {
  const slot = selectedSlot.value
  if (!slot) return []
  return slot.polygon.map((a, i) => {
    const b = slot.polygon[(i + 1) % slot.polygon.length]
    return { a, b, len: Math.hypot(b.x - a.x, b.y - a.y) }
  })
})
/** 画布预览：候选包络（虚线琥珀）与选中点包络（浅蓝），同一 scr 变换。 */
const opPreviewPolys = computed(() => {
  const env = opSuggestion.value ? opEnvelope.value : selectedOpEnvelope.value
  if (!env) return null
  const pts = (poly: XY[]) => poly.map((p) => `${scr(p).x},${scr(p).y}`).join(' ')
  return { body: pts(env.body), band: pts(env.band), candidate: Boolean(opSuggestion.value) }
})

function suggestOp(edgeIndex: number): void {
  const slot = selectedSlot.value
  if (!slot) return
  opSuggestionError.value = ''
  const s = suggestRightSideOperationPoint(slot, edgeIndex)
  if (!s.ok) {
    opSuggestion.value = null
    opSuggestionError.value = `${s.code}：${s.detail}`
    return
  }
  opSuggestion.value = { slotId: slot.slot_id, edgeIndex, pose: s.pose, q: s.q }
}
function setOpNumber(key: 'x' | 'y' | 'yaw', e: Event): void {
  const el = e.target as HTMLInputElement
  const raw = el.value.trim()
  const current = opSuggestion.value?.pose
  if (!current) return
  const restore = () => {
    el.value = key === 'yaw' ? String(((current[key] as number) * 180) / Math.PI) : String(current[key])
  }
  if (raw === '') {
    error.value = '操作被拒绝：EMPTY_INPUT: 数值不能为空，未修改'
    restore()
    return
  }
  const v = Number(raw)
  if (!Number.isFinite(v)) {
    error.value = '操作被拒绝：NON_FINITE_NUMBER: 数值非法，未修改'
    restore()
    return
  }
  try {
    opSuggestion.value!.pose = makePose(
      key === 'x' ? v : current.x,
      key === 'y' ? v : current.y,
      key === 'yaw' ? (v * Math.PI) / 180 : current.yaw,
    )
  } catch (err) {
    error.value = `操作被拒绝：${(err as Error).message}`
    restore()
    return
  }
  triggerRef(editor)
}
function cancelOpSuggestion(): void {
  opSuggestion.value = null
  opSuggestionError.value = ''
}
/** 确认草稿：建议 + 全部微调合并为一次 addPoint（一个 undo 原子事务）。 */
function confirmOpSuggestion(): void {
  const s = opSuggestion.value
  if (!s || !editor.value) return
  act(() => {
    const slot = editor.value!.scene.parking_slots.find((x) => x.slot_id === s.slotId)
    const id = editor.value!.addPoint({
      kind: 'FIRE_OPERATION',
      code: nextFreePointCode('FIRE_OPERATION'),
      pose: s.pose,
      parking_slot_code: slot?.code ?? null,
      taught_from: 'MAP_CLICK', // 几何建议 = 地图几何生成，非车辆位姿示教
    })
    selectedId.value = id
    selectedSlotId.value = null
  })
  opSuggestion.value = null
  opSuggestionError.value = ''
}
const opCheckLabel: Record<string, string> = {
  OPERATION_NO_BOUNDARY: '未关联车位边界',
  OPERATION_BOUNDARY_EDGE_AMBIGUOUS: '边界不明确',
  OPERATION_PLANNED_GAP_NEGATIVE: '计划净距为负',
  OPERATION_ENVELOPE_OUTSIDE_NAV_MAP: '包络超出地图',
  OPERATION_ENVELOPE_OCCUPIED_CELLS: '覆盖占用栅格',
  OPERATION_ENVELOPE_UNKNOWN_CELLS: '覆盖未知栅格',
  OPERATION_GRID_UNAVAILABLE: '栅格不可用',
  OPERATION_BODY_OVERLAPS_SLOT: '车体与他车位重叠',
  OPERATION_BAND_OVERLAPS_SLOT: '门帘带与他车位重叠',
  OPERATION_BODY_ENTERS_OWN_SLOT: '车体进入目标车位',
  OPERATION_BAND_ENTERS_OWN_SLOT: '门帘带进入目标车位',
  OPERATION_ENVELOPE_BLOCKS_CORRIDOR: '包络进入右车道走廊',
  OPERATION_FIELD_VERIFICATION_PENDING: '现场验证待办',
}

function act(fn: () => void): boolean {
  let ok = true
  try {
    error.value = ''
    fn()
  } catch (e) {
    error.value = `操作被拒绝：${(e as Error).message}`
    ok = false
  }
  triggerRef(editor)
  return ok
}

const statusText = computed(() =>
  editor.value
    ? `${editor.value.scene.status} · v${editor.value.scene.scene_version}${editor.value.dirty ? ' · 有未保存修改' : ''}`
    : '未加载地图',
)
const groups = computed(() => {
  const s = editor.value?.scene
  return (['INSPECTION', 'FIRE_OPERATION', 'RETURN_HOME', 'WAITING', 'TRANSIT'] as PointKind[]).map(
    (kind) => ({
      kind,
      label: kindLabel[kind],
      items: s ? s.points.filter((p) => p.kind === kind) : [],
    }),
  )
})
const selected = computed<ScenePoint | undefined>(() =>
  editor.value?.scene.points.find((p) => p.point_id === selectedId.value),
)
// ---------------------------------------------------------------- W1 slot computed
const selectedSlot = computed<ParkingSlot | undefined>(() =>
  editor.value?.scene.parking_slots.find((x) => x.slot_id === selectedSlotId.value),
)
const slotRect = computed(() => (selectedSlot.value ? detectRectangle(selectedSlot.value.polygon) : null))
/** slot polygon -> SVG points string through the SAME world->screen transform as everything else */
function slotScreenPoints(x: ParkingSlot): string {
  return x.polygon.map((v) => `${scr(v).x},${scr(v).y}`).join(' ')
}
function slotScreenPointsPreview(poly: Point[]): string {
  return poly.map((v) => `${scr(v).x},${scr(v).y}`).join(' ')
}
const drawSlotPreview = computed<string | null>(() => {
  const d = drawSlot.value
  if (!d) return null
  const dx = Math.abs(d.p1.x - d.p0.x)
  const dy = Math.abs(d.p1.y - d.p0.y)
  if (dx < 0.005 || dy < 0.005) return null
  const corners = rectangleCorners((d.p0.x + d.p1.x) / 2, (d.p0.y + d.p1.y) / 2, 0, dx, dy)
  return slotScreenPointsPreview(corners)
})
const polySlotPreview = computed<string>(() =>
  polySlotPoints.value.length
    ? slotScreenPointsPreview([...polySlotPoints.value, polySlotPoints.value[0]])
    : '',
)
// 默认巡检路线只取巡检点；返航/等待/过渡点不得被自动并入巡检路线
const routeCandidates = computed(
  () => editor.value?.scene.points.filter((p) => p.kind === 'INSPECTION') ?? [],
)
const cursorText = computed(() =>
  cursor.value
    ? `x ${cursor.value.x.toFixed(3)} m · y ${cursor.value.y.toFixed(3)} m`
    : '移动鼠标查看世界坐标',
)

// world <-> screen (geometry from the nav map, so screen is drawing only)
function scr(p: Point): Point {
  void vp.width
  void editor.value
  return adapter.worldToScreen(p)
}
/** Screen heading from two world points, so map rotation and the y-flip are both honoured. */
function headingDeg(p: ScenePoint): number {
  const yaw = p.point_id === rotateId.value && rotatePreview.value != null ? rotatePreview.value : p.pose.yaw
  const a = scr(posOf(p))
  const b = scr({ x: posOf(p).x + Math.cos(yaw), y: posOf(p).y + Math.sin(yaw) })
  return (Math.atan2(b.y - a.y, b.x - a.x) * 180) / Math.PI
}
function seg(s: { from: Point; to: Point }) {
  const a = scr(s.from)
  const b = scr(s.to)
  return { x1: a.x, y1: a.y, x2: b.x, y2: b.y }
}
const imgBox = computed(() => {
  void vp.width
  if (!grid.value) return { x: 0, y: 0, w: 0, h: 0, t: '' }
  // 底图控制点复用 scr()（而非直接 adapter.worldToScreen）：
  // scr() 读取 editor.value，使 imgBox 与覆盖层拥有同等的响应式依赖——
  // zoom/pan 后 triggerRef(editor) 会同时重算底图与点位，消除几何分离（DEF-UAT-01）。
  const tl = scr(grid.value.pixelToWorld(0, 0))
  const tr = scr(grid.value.pixelToWorld(grid.value.widthPx, 0))
  const w = Math.hypot(tr.x - tl.x, tr.y - tl.y)
  const angle = (Math.atan2(tr.y - tl.y, tr.x - tl.x) * 180) / Math.PI
  return {
    x: tl.x,
    y: tl.y,
    w,
    h: w * (grid.value.heightPx / grid.value.widthPx),
    t: `rotate(${angle} ${tl.x} ${tl.y})`,
  }
})

/** pointer -> SVG user space via the inverse screen CTM (no manual DOM offsets) -> world */
function svgXY(e: MouseEvent): Point {
  const el = (e.currentTarget as Element).closest('svg') as SVGSVGElement | null
  const ctm = el?.getScreenCTM()
  if (!el || !ctm) {
    const rect = (e.currentTarget as SVGElement).getBoundingClientRect()
    return { x: e.clientX - rect.left, y: e.clientY - rect.top }
  }
  const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(ctm.inverse())
  return { x: p.x, y: p.y }
}
function eventWorld(e: MouseEvent): Point {
  return adapter.screenToWorld(svgXY(e))
}
let pan: { x: number; y: number; moved: boolean } | null = null
let suppressClick = false
function startPan(e: PointerEvent): void {
  if (addKind.value || dragId.value || e.button !== 0) return
  // W1: the rectangle tool draws instead of panning; polygon tool pans normally and adds vertices on click
  if (slotTool.value === 'rect' && editor.value?.scene.status === 'DRAFT') {
    const at = eventWorld(e)
    drawSlot.value = { p0: at, p1: at }
    return
  }
  const at = svgXY(e)
  pan = { x: at.x, y: at.y, moved: false }
}
function zoomBy(factor: number, at?: Point): void {
  const anchor = at ?? { x: vp.width / 2, y: vp.height / 2 }
  const world = adapter.screenToWorld(anchor)
  adapter.setZoom(adapter.getZoom() * factor)
  const after = adapter.worldToScreen(world)
  adapter.panBy(anchor.x - after.x, anchor.y - after.y)
  triggerRef(editor)
}
function zoomReset(): void {
  adapter.reset()
  triggerRef(editor)
}
function onWheel(e: WheelEvent): void {
  zoomBy(e.deltaY < 0 ? 1.2 : 1 / 1.2, svgXY(e))
}
async function setBase(kind: 'OPERATIONAL' | 'RAW' | 'NAV'): Promise<void> {
  baseKind.value = kind
  const s = currentScene.value
  const layer = s?.display_layers?.find((l) => l.kind === kind)
  if (!s || !layer) {
    preview.value = navPreview
    return
  }
  try {
    const url = await fetchLayerUrl(s.scene_id, layer)
    if (currentScene.value?.scene_id === s.scene_id && baseKind.value === kind) preview.value = url
  } catch {
    error.value = '展示底图加载失败'
  }
}
async function bindConsole(): Promise<void> {
  if (!sceneId.value) return
  busy.value = true
  try {
    const v = await bindConsoleScene(sceneId.value, consoleVehicle.value.trim())
    const label: Record<string, string> = {
      LOADED: '车端已加载确认',
      BOUND_PUBLISHED: '已发布 · 未加载',
      BOUND_DRAFT_PREVIEW: '草稿预览（不可用于任务）',
      BOUND_ARCHIVED: '已归档',
      NONE: '未绑定',
    }
    consoleState.value = `${v.vehicle_id} 首页：${label[v.mode] ?? v.mode} · 地图身份 ${v.map_identity.state}`
    error.value = ''
  } catch (err) {
    error.value = `设为首页场景被拒绝：${apiErrorText(err)}`
  } finally {
    busy.value = false
  }
}
function onMove(e: PointerEvent): void {
  if (pan) {
    const at = svgXY(e)
    if (Math.hypot(at.x - pan.x, at.y - pan.y) > 3) pan.moved = true
    if (pan.moved) {
      adapter.panBy(at.x - pan.x, at.y - pan.y)
      pan.x = at.x
      pan.y = at.y
      triggerRef(editor)
    }
  }
  cursor.value = eventWorld(e)
  if (drawSlot.value) {
    drawSlot.value = { p0: drawSlot.value.p0, p1: cursor.value }
    return
  }
  if (rotateId.value) {
    const p = editor.value?.scene.points.find((q) => q.point_id === rotateId.value)
    if (p) rotatePreview.value = Math.atan2(cursor.value.y - p.pose.y, cursor.value.x - p.pose.x)
    return
  }
  if (dragId.value) dragPos.value = { x: round(cursor.value.x), y: round(cursor.value.y) }
  if (slotRotateId.value) {
    const s = editor.value?.scene.parking_slots.find((q) => q.slot_id === slotRotateId.value)
    if (s) slotRotatePreview.value = Math.atan2(cursor.value.y - s.center.y, cursor.value.x - s.center.x)
    return
  }
  if (slotDragId.value) {
    const s = editor.value?.scene.parking_slots.find((q) => q.slot_id === slotDragId.value)
    if (s) {
      slotDragPos.value = {
        x: round(s.center.x + cursor.value.x - slotDragOrigin.value.x),
        y: round(s.center.y + cursor.value.y - slotDragOrigin.value.y),
      }
    }
  }
}
/** Drag shows a ghost and commits ONE undo step on release. */
const rotatePreview = ref<number | null>(null)
function endDrag(): void {
  if (rotateId.value) {
    const id = rotateId.value
    const yaw = rotatePreview.value
    rotateId.value = null
    rotatePreview.value = null
    suppressClick = true
    // one undo step per rotation, yaw rounded to 0.001 rad
    if (yaw != null) act(() => editor.value!.updatePoint(id, { yaw: Math.round(yaw * 1000) / 1000 }))
    return
  }
  // W1: rectangle draw commit — one undo step, auto-numbered code, axis-aligned by drag
  if (drawSlot.value) {
    const d = drawSlot.value
    drawSlot.value = null
    suppressClick = true
    const dx = Math.abs(d.p1.x - d.p0.x)
    const dy = Math.abs(d.p1.y - d.p0.y)
    if (dx < 0.005 || dy < 0.005) {
      error.value = '操作被拒绝：RECTANGLE_SIZE_INVALID: 矩形长宽过小，未创建'
      return
    }
    const corners = rectangleCorners((d.p0.x + d.p1.x) / 2, (d.p0.y + d.p1.y) / 2, 0, dx, dy)
    act(() => {
      const id = editor.value!.addSlot(editor.value!.nextSlotCode(), corners, makePose(0, 0, 0))
      // center = geometric centre of the drawn rectangle, yaw=0 (rotate afterwards)
      editor.value!.updateSlot(id, {
        x: (d.p0.x + d.p1.x) / 2,
        y: (d.p0.y + d.p1.y) / 2,
        yaw: 0,
      })
      selectedSlotId.value = id
    })
    slotTool.value = null
    return
  }
  // W1: slot rotation commit — polygon + centre yaw together, one undo step
  if (slotRotateId.value) {
    const id = slotRotateId.value
    const yaw = slotRotatePreview.value
    slotRotateId.value = null
    slotRotatePreview.value = null
    suppressClick = true
    if (yaw != null) act(() => editor.value!.rotateSlot(id, Math.round(yaw * 1000) / 1000))
    return
  }
  // W1: slot drag commit — translate by the delta, one undo step
  if (slotDragId.value) {
    const id = slotDragId.value
    const pos = slotDragPos.value
    slotDragId.value = null
    slotDragPos.value = null
    if (id && pos && editor.value) {
      const s = editor.value.scene.parking_slots.find((q) => q.slot_id === id)
      if (s) act(() => editor.value!.moveSlot(id, pos.x - s.center.x, pos.y - s.center.y))
    }
    return
  }
  if (pan?.moved) suppressClick = true
  pan = null
  const id = dragId.value
  const pos = dragPos.value
  dragId.value = null
  dragPos.value = null
  if (id && pos && editor.value) act(() => editor.value!.updatePoint(id, pos))
}
function posOf(p: ScenePoint): Point {
  return p.point_id === dragId.value && dragPos.value ? dragPos.value : p.pose
}
function startDrag(id: string): void {
  selectedId.value = id
  dragId.value = id
}

// ---------------------------------------------------------------- W1 slot tools
function setSlotTool(tool: 'rect' | 'poly'): void {
  if (editor.value?.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 发布/归档场景不可编辑，请先复制为新草稿'
    return
  }
  slotTool.value = slotTool.value === tool ? null : tool
  drawSlot.value = null
  polySlotPoints.value = []
  addKind.value = null
  selectedId.value = null
}
function startSlotDrag(id: string): void {
  if (editor.value?.scene.status !== 'DRAFT') return
  selectedSlotId.value = id
  selectedId.value = null
  slotDragId.value = id
  slotDragOrigin.value = cursor.value ?? { x: 0, y: 0 }
}
function startSlotRotate(id: string): void {
  if (editor.value?.scene.status !== 'DRAFT') return
  selectedSlotId.value = id
  slotRotateId.value = id
  slotRotatePreview.value = null
}
function commitSlotNumber(
  e: Event,
  build: (value: number) => Parameters<SceneEditor['updateSlot']>[1],
  current: () => string,
): void {
  const el = e.target as HTMLInputElement
  const raw = el.value.trim()
  const restore = () => {
    el.value = current()
  }
  if (!selectedSlot.value) return
  if (raw === '') {
    error.value = '操作被拒绝：EMPTY_INPUT: 数值不能为空，未修改'
    restore()
    return
  }
  const v = Number(raw)
  if (!Number.isFinite(v)) {
    error.value = '操作被拒绝：NON_FINITE_NUMBER: 数值非法，未修改'
    restore()
    return
  }
  if (!act(() => editor.value!.updateSlot(selectedSlot.value!.slot_id, build(v)))) restore()
}
function cancelSlotTool(): void {
  slotTool.value = null
  drawSlot.value = null
  polySlotPoints.value = []
}
function round(v: number): number {
  return Math.round(v * 1000) / 1000
}
function onCanvasClick(e: MouseEvent): void {
  if (suppressClick) {
    suppressClick = false
    return
  }
  if (!editor.value) return
  // W1: polygon slot tool collects vertices on click (finish: double-click / Enter / button)
  if (slotTool.value === 'poly') {
    const w = eventWorld(e)
    const now = Date.now()
    if (polySlotPoints.value.length && now - lastPolyClick < 400) {
      finishPolySlot()
      return
    }
    lastPolyClick = now
    polySlotPoints.value = [...polySlotPoints.value, { x: round(w.x), y: round(w.y) }]
    return
  }
  if (!addKind.value) return
  const w = eventWorld(e)
  const kind = addKind.value
  act(() => {
    selectedId.value = editor.value!.addPoint({
      kind,
      code: nextFreePointCode(kind),
      pose: makePose(round(w.x), round(w.y), 0),
      taught_from: 'MAP_CLICK',
    })
  })
  addKind.value = null
}
/** W1: free-code auto numbering for points too (deletion reuse-safe, never length+1). */
function nextFreePointCode(kind: PointKind): string {
  const prefix = {
    INSPECTION: 'INSP',
    FIRE_OPERATION: 'FIRE',
    RETURN_HOME: 'HOME',
    WAITING: 'WAIT',
    TRANSIT: 'TR',
  }[kind]
  const existing = editor.value?.scene.points.map((p) => p.code) ?? []
  return nextFreeCodeFor(existing, prefix)
}
function nextFreeCodeFor(existing: string[], prefix: string): string {
  const used = new Set(existing)
  for (let i = 1; ; i++) {
    const candidate = `${prefix}-${String(i).padStart(2, '0')}`
    if (!used.has(candidate)) return candidate
  }
}
/** double-click detection for polygon finishing: two canvas clicks within 400 ms */
let lastPolyClick = 0
function finishPolySlot(): void {
  const pts = polySlotPoints.value
  if (pts.length >= 3) {
    act(() => {
      const id = editor.value!.addSlot(
        editor.value!.nextSlotCode(),
        pts,
        makePose(polyCentroid(pts).x, polyCentroid(pts).y, 0),
      )
      selectedSlotId.value = id
    })
  } else {
    error.value = `操作被拒绝：POLYGON_TOO_FEW_VERTICES: 至少 3 个顶点（当前 ${pts.length}），未创建`
  }
  cancelSlotTool()
}
function polyCentroid(pts: Point[]): Point {
  let area = 0
  let cx = 0
  let cy = 0
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i]
    const b = pts[(i + 1) % pts.length]
    const w = a.x * b.y - b.x * a.y
    area += w
    cx += (a.x + b.x) * w
    cy += (a.y + b.y) * w
  }
  if (Math.abs(area) < 1e-9) {
    const n = pts.length
    return {
      x: pts.reduce((s, p) => s + p.x, 0) / n,
      y: pts.reduce((s, p) => s + p.y, 0) / n,
    }
  }
  return { x: cx / (3 * area), y: cy / (3 * area) }
}
/**
 * Precise numeric input. Empty / non-numeric text is REJECTED (never coerced to 0) and the
 * field is restored to the model value so the screen never shows a value the model lacks.
 */
function commitNumber(
  e: Event,
  build: (value: number) => Parameters<SceneEditor['updatePoint']>[1],
  current: () => string,
): void {
  const el = e.target as HTMLInputElement
  const raw = el.value.trim()
  const restore = () => {
    el.value = current()
  }
  if (!selected.value) return
  if (raw === '') {
    error.value = '操作被拒绝：EMPTY_INPUT: 坐标/角度不能为空，未修改'
    restore()
    return
  }
  if (!patch(build(Number(raw)))) restore()
}
function patch(p: Parameters<SceneEditor['updatePoint']>[1]): boolean {
  if (!selected.value) return false
  return act(() => editor.value!.updatePoint(selected.value!.point_id, p))
}
function addRoute(): void {
  act(() =>
    editor.value!.addRoute(
      nextFreeCodeFor(
        editor.value!.scene.routes.map((r) => r.code),
        'R',
      ),
      routeCandidates.value.map((p) => p.point_id),
    ),
  )
}
function runValidate(): void {
  issues.value = editor.value?.validate() ?? []
}
function issueText(code: string): string {
  return issueLabel[code] ?? code
}

function rasterPreview(raster: RasterInfo, file: File): Promise<string> {
  if (raster.format === 'png') return Promise.resolve(URL.createObjectURL(file))
  const c = document.createElement('canvas')
  c.width = raster.width
  c.height = raster.height
  const ctx = c.getContext('2d')
  if (!ctx || !raster.data) return Promise.resolve('')
  const img = ctx.createImageData(raster.width, raster.height)
  const scale = 255 / (raster.maxval || 255)
  raster.data.forEach((v, i) => {
    const g = v * scale
    img.data.set([g, g, g, 255], i * 4)
  })
  ctx.putImageData(img, 0, 0)
  return Promise.resolve(c.toDataURL('image/png'))
}

async function onImport(e: Event): Promise<void> {
  error.value = ''
  const files = Array.from((e.target as HTMLInputElement).files ?? [])
  const yamlFile = files.find((f) => /\.ya?ml$/i.test(f.name))
  const imageFile = files.find((f) => /\.(pgm|png)$/i.test(f.name))
  try {
    if (!yamlFile || !imageFile) throw new Error('需同时选择 YAML 与 PGM/PNG 两个文件')
    const yamlBytes = new Uint8Array(await yamlFile.arrayBuffer())
    const m = parseMapYaml(new TextDecoder().decode(yamlBytes), yamlBytes.length)
    bindImage(m, imageFile.name)
    const imageBytes = new Uint8Array(await imageFile.arrayBuffer())
    const parsed = parseRaster(imageFile.name, imageBytes)
    raster.value = parsed
    const g = new NavMapGrid(m, parsed.width, parsed.height)
    const [imgSha, yamlSha] = await Promise.all([sha256Hex(imageBytes), sha256Hex(yamlBytes)])
    const mapCode = m.image
      .replace(/\.(pgm|png)$/i, '')
      .toUpperCase()
      .replace(/[^A-Z0-9_.-]/g, '_')
    meta.value = m
    grid.value = g
    adapter.setMap(g.geometry())
    adapter.reset()
    preview.value = await rasterPreview(parsed, imageFile)
    editor.value = new SceneEditor(
      {
        scene_id: newSceneId(),
        scene_version: 1,
        base_scene_version: null,
        status: 'DRAFT',
        site_code: 'LOCAL_DRAFT',
        nav_map: {
          map_code: mapCode,
          map_version: yamlSha.slice(0, 8),
          frame_id: 'map',
          resolution_m_per_px: m.resolution,
          origin: makePose(m.origin.x, m.origin.y, m.origin.yaw),
          width_px: parsed.width,
          height_px: parsed.height,
          image_sha256: imgSha,
          yaml_sha256: yamlSha,
          map_checksum: '',
          occupied_thresh: m.occupied_thresh,
          free_thresh: m.free_thresh,
          negate: m.negate,
        },
        points: [],
        parking_slots: [],
        routes: [],
        corridors: [],
      },
      g,
    )
    selectedId.value = null
    issues.value = []
    // local preview passed -> server validates again and becomes the authority
    const sites = (await api.get('/sites')).data as { id: string }[]
    if (!sites.length) throw new Error('没有可用站点')
    const created = await importScene(
      sites[0].id,
      mapCode.slice(0, 64) || 'NAV_MAP',
      `d${Date.now().toString(36)}`,
      yamlFile,
      imageFile,
    )
    await openServerScene(created.scene_id, imageFile)
    await router.replace({ query: { ...route.query, scene: created.scene_id } })
  } catch (err) {
    const code = apiErrorCode(err)
    error.value = `导入被拒绝：${code || (err as Error).message}`
  }
}

async function openServerScene(id: string, localImage?: File): Promise<void> {
  const s = await loadScene(id)
  const layers = s.display_layers ?? []
  const hasLayer = layers.length > 0 && !localImage
  // with a verified display layer the 4 MB navigation raster is not downloaded/decoded at all
  const bytes = hasLayer
    ? null
    : localImage
      ? new Uint8Array(await localImage.arrayBuffer())
      : await loadNavImage(s)
  const name = localImage?.name ?? (bytes && bytes[0] === 0x89 ? 'nav.png' : 'nav.pgm')
  const parsed: RasterInfo = bytes
    ? parseRaster(name, bytes)
    : { format: 'pgm', width: s.nav_map.width_px, height: s.nav_map.height_px }
  raster.value = parsed.data ? parsed : null
  const m: NavMapMeta = {
    image: name,
    resolution: s.nav_map.resolution_m_per_px,
    origin: { x: s.nav_map.origin.x, y: s.nav_map.origin.y, yaw: s.nav_map.origin.yaw ?? 0 },
    negate: s.nav_map.negate,
    occupied_thresh: s.nav_map.occupied_thresh,
    free_thresh: s.nav_map.free_thresh,
    mode: 'trinary',
  }
  const g = new NavMapGrid(m, parsed.width, parsed.height)
  meta.value = m
  grid.value = g
  adapter.setMap(g.geometry())
  adapter.reset()
  navPreview = bytes ? await rasterPreview(parsed, localImage ?? new File([new Uint8Array(bytes)], name)) : ''
  currentScene.value = s
  preview.value = navPreview
  baseKind.value = 'NAV'
  if (hasLayer) await setBase(layers.some((l) => l.kind === 'OPERATIONAL') ? 'OPERATIONAL' : 'RAW')
  applyServer(s)
  sceneId.value = s.scene_id
  selectedId.value = null
  void refreshChecks()
}

async function save(): Promise<void> {
  if (!editor.value || !sceneId.value) return
  saving.value = true
  try {
    const saved = await saveScene(sceneId.value, serverRevision.value, editor.value.scene)
    serverRevision.value = saved.revision
    editor.value.markSaved()
    void refreshChecks()
    digest.value = saved.scene_digest ?? null
    error.value = ''
    triggerRef(editor)
  } catch (err) {
    const code = apiErrorCode(err)
    error.value =
      code === 'REVISION_CONFLICT'
        ? '保存被拒绝：REVISION_CONFLICT · 场景已被他人修改，本地修改未覆盖服务器；请重新加载后再编辑'
        : `保存被拒绝：${code || (err as Error).message}`
  } finally {
    saving.value = false
  }
}

function pointCode(id: string): string {
  return editor.value?.scene.points.find((p) => p.point_id === id)?.code ?? '?'
}
function applyServer(s: ServerScene): void {
  if (currentScene.value?.scene_id === s.scene_id) currentScene.value = s
  const g = grid.value ?? undefined
  editor.value = new SceneEditor(toEditorState(s), g)
  serverRevision.value = s.revision
  digest.value = s.scene_digest ?? null
  checksumInput.value = s.nav_map.map_checksum ?? checksumInput.value
  // W1: a fresh server snapshot never keeps stale local selections
  selectedId.value = null
  selectedSlotId.value = null
  cancelSlotTool()
}
async function guarded(label: string, fn: () => Promise<ServerScene>): Promise<void> {
  busy.value = true
  try {
    applyServer(await fn())
    error.value = ''
  } catch (err) {
    error.value = `${label}被拒绝：${apiErrorText(err)}`
  } finally {
    busy.value = false
    triggerRef(editor)
  }
}
function publish(): Promise<void> {
  return guarded('发布', () => publishScene(sceneId.value!, serverRevision.value))
}
function saveChecksum(): Promise<void> {
  return guarded('登记校验和', () =>
    setNavMapChecksum(sceneId.value!, serverRevision.value, checksumInput.value.trim()),
  )
}
function teach(): Promise<void> {
  const n = (editor.value?.scene.points.length ?? 0) + 1
  return guarded('示教', () =>
    teachPoint(sceneId.value!, serverRevision.value, {
      vehicle_id: teachVehicle.value.trim(),
      point_id: newSceneId(),
      code: `T${n}`,
      kind: 'INSPECTION',
    }),
  )
}
function addSlotAtSelected(): void {
  const p = selected.value
  if (!p) return
  const { x, y, yaw } = p.pose
  act(() => {
    // W1: auto-numbered code (never length+1) and a yaw-rotated rectangle (2.4 x 5.0 m template);
    // the anchor point is ASSOCIATED with the slot (parking_slot_code), so the console bar can
    // offer it as a navigation target.
    const code = editor.value!.nextSlotCode()
    const corners = rectangleCorners(x, y, yaw, 5.0, 2.4)
    const id = editor.value!.addSlot(code, corners, makePose(x, y, yaw))
    editor.value!.updatePoint(p.point_id, { parking_slot_code: code })
    selectedSlotId.value = id
    selectedId.value = null
  })
}
function addCorridor(): void {
  const pts = routeCandidates.value.map((p) => ({ x: p.pose.x, y: p.pose.y }))
  act(() => {
    editor.value!.addCorridor(
      nextFreeCodeFor(
        editor.value!.scene.corridors.map((c) => c.code),
        'LANE',
      ),
      pts,
      1.2,
    )
  })
}
async function reopen(id: string): Promise<void> {
  try {
    await openServerScene(id)
    await router.replace({ query: { ...route.query, scene: id } })
  } catch (err) {
    error.value = `加载场景失败：${apiErrorText(err)}`
  }
}

function onKey(e: KeyboardEvent): void {
  if (!editor.value) return
  // W1: Escape cancels the active slot tool / preview without touching the model
  if (e.key === 'Escape') {
    cancelSlotTool()
    drawSlot.value = null
    return
  }
  if ((e.target as HTMLElement)?.tagName === 'INPUT') return
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z')
    act(() => (e.shiftKey ? editor.value!.redo() : editor.value!.undo()))
  if (e.key === 'Enter' && slotTool.value === 'poly') finishPolySlot()
}

// W1 §5.2: leaving with an unsaved draft asks the browser to confirm (never a silent discard)
function beforeUnload(e: BeforeUnloadEvent): void {
  if (editor.value?.dirty) {
    e.preventDefault()
    e.returnValue = ''
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('beforeunload', beforeUnload)
  const id = typeof route.query.scene === 'string' ? route.query.scene : ''
  listScenes()
    .then((items) => (scenes.value = items))
    .catch(() => (scenes.value = []))
  if (id) {
    openServerScene(id).catch((err) => {
      error.value = `加载场景失败：${apiErrorText(err)}`
    })
  }
  observer = new ResizeObserver(([entry]) => {
    vp.width = Math.max(320, Math.floor(entry.contentRect.width))
    vp.height = Math.max(320, Math.floor(entry.contentRect.height))
    adapter.setViewport({ ...vp })
    triggerRef(editor)
  })
})
// The canvas only exists after a map is imported (v-if), so observe it when it appears.
watch(canvasHost, (el, prev) => {
  if (prev) observer?.unobserve(prev)
  if (el) observer?.observe(el)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('beforeunload', beforeUnload)
  observer?.disconnect()
})
</script>

<style scoped>
.scene-editor {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: calc(100vh - var(--yd-topbar-height) - 32px);
  min-height: 520px;
}
.se-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.se-title {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
}
.se-title h1 {
  margin: 0;
  font-size: 20px;
  color: var(--yd-text);
}
.se-status {
  padding: 2px 8px;
  border-radius: var(--yd-radius-sm);
  background: var(--yd-primary-soft);
  color: var(--yd-primary);
  font-size: 13px;
}
.se-note {
  color: var(--yd-text-2);
  font-size: 13px;
}
.se-actions {
  display: flex;
  gap: 8px;
}
.se-actions button,
.se-file,
.se-group-head button,
.se-inspector button {
  min-height: 36px;
  padding: 0 12px;
  border: 1px solid var(--yd-border-strong);
  border-radius: var(--yd-radius-sm);
  background: var(--yd-surface);
  color: var(--yd-text);
  font: inherit;
  font-size: 14px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
}
.se-actions button:disabled {
  color: var(--yd-text-3);
  cursor: not-allowed;
}
.se-file input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
}
.se-file:focus-within,
button:focus-visible,
input:focus-visible {
  outline: 2px solid var(--yd-primary);
  outline-offset: 2px;
}
.se-error-close {
  margin-left: auto;
  border: 0;
  background: none;
  color: inherit;
  font-size: 18px;
  cursor: pointer;
  min-height: 0;
}
.se-error.level-success {
  border-color: var(--yd-success-border, #9fd9b9) !important;
  background: var(--yd-success-soft, #e8f7ef) !important;
  color: #0f7a4b !important;
}
.se-error.level-warning {
  border-color: #f3cf96 !important;
  background: var(--yd-warning-soft, #fff6e6) !important;
  color: #9a5a00 !important;
}
.se-error {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  padding: 8px 12px;
  border: 1px solid var(--yd-danger-border);
  background: var(--yd-danger-soft);
  color: var(--yd-danger);
  border-radius: var(--yd-radius-sm);
}
.se-empty {
  padding: 32px;
  border: 1px dashed var(--yd-border-strong);
  border-radius: var(--yd-radius-md);
  color: var(--yd-text-2);
  background: var(--yd-surface);
}
.se-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr) 280px;
  gap: 12px;
}
.se-tree,
.se-inspector {
  overflow: auto;
  background: var(--yd-surface);
  border: 1px solid var(--yd-border);
  border-radius: var(--yd-radius-md);
  padding: 12px;
}
.se-group + .se-group {
  margin-top: 14px;
}
.se-group-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  color: var(--yd-text);
  font-size: 14px;
  margin-bottom: 6px;
}
.se-group-head button {
  min-height: 30px;
  padding: 0 8px;
  font-size: 13px;
}
.se-group-head button.active {
  border-color: var(--yd-primary);
  color: var(--yd-primary);
  background: var(--yd-primary-soft);
}
.se-item {
  display: flex;
  width: 100%;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border: 0;
  background: none;
  border-radius: var(--yd-radius-sm);
  color: var(--yd-text);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.se-item.selected {
  background: var(--yd-primary-soft);
  color: var(--yd-primary);
}
.se-item.static {
  cursor: default;
  flex-wrap: wrap;
}
.se-item.static > .se-waypoints {
  flex-basis: 100%;
}
.se-item .link {
  border: 0;
  background: none;
  color: var(--yd-primary);
  cursor: pointer;
  min-height: 0;
  padding: 0;
}
.num {
  font-variant-numeric: tabular-nums;
  color: var(--yd-text-2);
}
.se-canvas {
  position: relative;
  min-width: 0;
  min-height: 0;
  background: var(--yd-surface-soft);
  border: 1px solid var(--yd-border);
  border-radius: var(--yd-radius-md);
  overflow: hidden;
}
.se-canvas image,
.se-point line,
.se-point text,
.se-tools {
  position: absolute;
  right: 10px;
  top: 10px;
  display: flex;
  gap: 4px;
}
.se-tools button {
  padding: 3px 8px;
  border: 1px solid var(--yd-border-strong);
  border-radius: 6px;
  background: #fff;
  font-size: 12px;
}
.se-tools button.active {
  color: var(--yd-primary);
  background: var(--yd-primary-soft);
}
.se-route {
  pointer-events: none;
}
.se-canvas svg {
  position: absolute;
  inset: 0;
  display: block;
  cursor: crosshair;
}
.se-cursor {
  position: absolute;
  left: 12px;
  bottom: 10px;
  padding: 2px 8px;
  background: var(--yd-surface);
  border: 1px solid var(--yd-border);
  border-radius: var(--yd-radius-sm);
  font-size: 12px;
}
.se-route {
  stroke: var(--yd-primary);
  stroke-width: 2;
  stroke-dasharray: 6 4;
}
.se-arrow {
  fill: var(--yd-primary);
}
.se-point {
  cursor: grab;
}
.se-point circle {
  fill: var(--yd-surface);
  stroke: var(--yd-primary);
  stroke-width: 2.5;
}
.se-point line {
  stroke: var(--yd-primary);
  stroke-width: 2.5;
}
.se-point text {
  fill: var(--yd-text);
  font-size: 12px;
  transform: none;
}
.se-point.FIRE_OPERATION circle,
.se-point.FIRE_OPERATION line {
  stroke: var(--yd-danger);
}
.se-point.RETURN_HOME circle,
.se-point.RETURN_HOME line {
  stroke: var(--yd-success);
}
.se-point.selected circle {
  fill: var(--yd-primary-soft);
  stroke-width: 4;
}
.se-inspector h2 {
  margin: 0 0 10px;
  font-size: 16px;
  color: var(--yd-text);
}
.se-inspector label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 10px;
  font-size: 13px;
  color: var(--yd-text-2);
}
.se-inspector input {
  min-height: 34px;
  padding: 0 8px;
  border: 1px solid var(--yd-border-strong);
  border-radius: var(--yd-radius-sm);
  font: inherit;
  color: var(--yd-text);
  font-variant-numeric: tabular-nums;
}
.se-inspector .danger {
  color: var(--yd-danger);
  border-color: var(--yd-danger-border);
}
.se-meta {
  font-size: 12px;
  color: var(--yd-text-2);
}
.se-fold {
  border: 0;
  background: none;
  padding: 0;
  font: inherit;
  color: inherit;
  cursor: pointer;
}
.se-cell {
  font-style: normal;
  font-weight: 700;
  margin-left: 4px;
}
.se-cell[data-cell='free'] {
  color: var(--yd-success);
}
.se-cell[data-cell='occupied'],
.se-cell[data-cell='unknown'] {
  color: #9a5a00;
}
.se-cell[data-cell='outside'] {
  color: var(--yd-danger);
}
.se-rotate {
  fill: #fff;
  stroke: var(--yd-primary);
  stroke-width: 2;
  cursor: grab;
}
/* ---------------------------------------------------------------- W1 slot editing */
.se-tools-line {
  display: flex;
  gap: 6px;
  margin: 4px 0 6px;
}
.se-tools-line button {
  min-height: 30px;
  padding: 0 8px;
  font-size: 13px;
  border: 1px solid var(--yd-border-strong);
  border-radius: var(--yd-radius-sm);
  background: var(--yd-surface);
  cursor: pointer;
}
.se-tools-line button.active {
  color: var(--yd-primary);
  background: var(--yd-primary-soft);
  border-color: var(--yd-primary);
}
.se-slot {
  fill: rgba(20, 108, 255, 0.08);
  stroke: #146cff;
  stroke-width: 2;
  cursor: grab;
}
.se-slot.selected {
  fill: rgba(20, 108, 255, 0.22);
  stroke-width: 3;
  stroke: #b77900;
}
.se-slot.disabled {
  fill: rgba(125, 138, 160, 0.08);
  stroke: #7d8aa0;
  stroke-dasharray: 5 4;
}
.se-slot-g.preview .se-slot {
  fill: rgba(20, 108, 255, 0.12);
  stroke-dasharray: 4 3;
  pointer-events: none;
}
.se-slot-g.dragging .se-slot {
  fill: rgba(255, 207, 74, 0.25);
  pointer-events: none;
}
.se-slot-polyline {
  fill: none;
  stroke: #146cff;
  stroke-width: 2;
  stroke-dasharray: 4 3;
  pointer-events: none;
}
.se-slot-vertex {
  fill: #fff;
  stroke: #146cff;
  stroke-width: 2;
  pointer-events: none;
}
.se-slot-label {
  pointer-events: none;
  font: 600 12px var(--yd-mono);
  fill: #1f3254;
  paint-order: stroke;
  stroke: rgba(255, 255, 255, 0.92);
  stroke-width: 3px;
}
.se-slot-vertices {
  display: grid;
  gap: 4px;
  margin-bottom: 10px;
  max-height: 180px;
  overflow: auto;
}
.se-slot-vertex-row {
  display: grid;
  grid-template-columns: 30px 1fr 1fr;
  gap: 4px;
  align-items: center;
}
.se-slot-vertex-row input {
  min-height: 30px;
  padding: 0 6px;
  border: 1px solid var(--yd-border-strong);
  border-radius: var(--yd-radius-sm);
  font: inherit;
  font-variant-numeric: tabular-nums;
}
.se-route-code {
  width: 120px;
  font-weight: 600;
}
.se-meta.ok {
  color: #0f7a4b;
}
.se-meta.warn {
  color: #9a5a00;
}
.se-meta-list {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 4px 10px;
  font-size: 13px;
  margin: 0;
}
.se-meta-list dt {
  color: var(--yd-text-3);
}
.se-meta-list dd {
  margin: 0;
  color: var(--yd-text);
  word-break: break-all;
}
.se-issues {
  margin-top: 14px;
  border-top: 1px solid var(--yd-border-soft);
  padding-top: 10px;
}
.se-issues h3 {
  margin: 0 0 6px;
  font-size: 14px;
}
.se-issues p {
  margin: 2px 0;
  font-size: 13px;
}
.se-issues .error {
  color: var(--yd-danger);
}
.se-issues .warning {
  color: var(--yd-warning);
}
@media (max-width: 1400px) {
  .se-body {
    grid-template-columns: 200px minmax(0, 1fr) 240px;
  }
}
.se-list {
  display: grid;
  gap: 6px;
  max-width: 720px;
}
.se-list h2 {
  margin: 0;
  font-size: 15px;
}
.se-waypoints {
  margin: 4px 0 0;
  padding-left: 22px;
  font-size: 12px;
}
.se-waypoints li {
  display: flex;
  align-items: center;
  gap: 4px;
  line-height: 22px;
}
.se-waypoints li > button:first-of-type {
  margin-left: auto;
}
.se-waypoints .link:disabled {
  color: var(--yd-text-3);
  cursor: not-allowed;
}
.se-waypoints button[aria-pressed='true'] {
  color: var(--yd-danger);
  font-weight: 700;
}
/* ---------------------------------------------------------------- A1：1 m 作业包络 */
.se-op-preview polygon {
  pointer-events: none;
}
.se-op-preview .se-op-body {
  fill: rgba(20, 108, 255, 0.1);
  stroke: #146cff;
  stroke-width: 1.5;
  stroke-dasharray: 5 3;
}
.se-op-preview.candidate .se-op-body {
  fill: rgba(255, 207, 74, 0.16);
  stroke: #b77900;
}
.se-op-preview .se-op-band {
  fill: rgba(237, 63, 63, 0.12);
  stroke: #ed3f3f;
  stroke-width: 1.5;
  stroke-dasharray: 3 3;
}
.se-op-preview .se-op-q-label {
  pointer-events: none;
  font: 600 10px var(--yd-mono);
  fill: #b77900;
  paint-order: stroke;
  stroke: rgba(255, 255, 255, 0.92);
  stroke-width: 3px;
}
.se-op {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--yd-border);
}
.se-op h3 {
  margin: 0;
  font-size: 13px;
}
.se-op-edges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.se-op-edges button {
  padding: 3px 8px;
  border: 1px solid var(--yd-border-strong);
  border-radius: 4px;
  background: #fff;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.se-op-edges button:hover,
.se-op-edges button:focus-visible {
  border-color: var(--yd-primary);
  color: var(--yd-primary);
}
.se-op-adjust {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.se-op-adjust label {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
}
.se-op-adjust input {
  width: 76px;
}
.se-op-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.se-op-actions button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
