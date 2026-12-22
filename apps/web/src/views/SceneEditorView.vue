<template>
  <section class="scene-editor" data-testid="scene-editor">
    <div class="se-mode-switcher" data-testid="se-workspace-mode-bar">
      <div class="se-mode-intro">
        <strong>场景与巡逻路线编辑器</strong>
        <span>可视化点选车位/通道生成车端巡检路线并下发操作员权限；底图替换与多边形微调可切至高级模式。</span>
      </div>
      <div class="se-mode-tabs" role="group" aria-label="编辑器工作模式">
        <button
          type="button"
          class="se-mode-tab"
          :class="{ active: editorWorkspaceMode === 'patrol' }"
          data-testid="se-mode-patrol"
          @click="editorWorkspaceMode = 'patrol'"
        >
          巡逻路线可视化编辑（实车直通）
        </button>
        <button
          type="button"
          class="se-mode-tab"
          :class="{ active: editorWorkspaceMode === 'advanced' }"
          data-testid="se-mode-advanced"
          @click="editorWorkspaceMode = 'advanced'"
        >
          底图与场景版本管理（YAML / PGM）
        </button>
        <RouterLink to="/parking" class="se-mode-link">地图与点位总览 →</RouterLink>
      </div>
    </div>

    <PatrolRouteStudio v-if="editorWorkspaceMode === 'patrol'" />

    <template v-else>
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
        <label class="se-meta se-site" data-testid="se-site-field"
          >导入站点
          <select v-model="importSiteId" data-testid="se-import-site" aria-label="导入站点">
            <option value="">{{ sites.length > 1 ? '请选择站点（多站点必选）' : '请选择站点' }}</option>
            <option v-for="s in sites" :key="s.id" :value="s.id">{{ s.code }} · {{ s.name }}</option>
          </select>
        </label>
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
          v-if="editor && sceneId"
          type="button"
          :disabled="busy || (editor.scene.status === 'DRAFT' && editor.dirty)"
          :title="
            editor.scene.status === 'DRAFT' && editor.dirty
              ? '请先保存草稿：复制以服务器已保存版本为源'
              : '复制为独立新草稿（源版本保持不变，点位/路线 UID 保留）'
          "
          data-testid="se-new-draft"
          @click="copyToDraft"
        >
          复制为新草稿
        </button>
        <button
          v-if="editor && sceneId"
          type="button"
          :class="{ active: compareOpen }"
          data-testid="se-compare-toggle"
          @click="toggleCompare"
        >
          版本比较
        </button>
        <button
          v-if="editor && sceneId && editor.scene.status === 'PUBLISHED' && auth.can('map.publish')"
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
          v-if="auth.can('map.publish')"
          type="button"
          :disabled="!editor || !sceneId || busy || saving || editor.scene.status !== 'DRAFT'"
          title="自动补齐默认返航点（如缺失）、保存草稿、登记校验和、发布版本并绑定至首页"
          data-testid="se-publish"
          @click="publishToHome"
        >
          {{ busy || saving ? '发布中…' : '发布' }}
        </button>
        <button
          type="button"
          class="se-btn-primary"
          :class="{ active: remoteTeachOpen }"
          data-testid="se-remote-teach-toggle"
          title="打开实时双路视频（RGB + 雷达深度/红外）与远程遥控采点面板"
          @click="remoteTeachOpen = !remoteTeachOpen"
        >
          {{ remoteTeachOpen ? '收起远程视频/遥控' : '远程视频与遥控采点' }}
        </button>
        <button
          v-if="editor"
          type="button"
          class="se-btn-success"
          data-testid="se-go-monitor"
          title="前往总览监控页，按已标注车位与巡检路线执行任务"
          @click="router.push('/monitor')"
        >
          前往监控执行 →
        </button>
      </div>
    </header>

    <!-- 5 步闭环地图编辑引导条：导入底图 → 标注车位 → 实车/自动标点 → 巡检路线 → 发布并下发监控 -->
    <nav v-if="editor" class="se-workflow-bar" data-testid="se-workflow-bar" aria-label="地图编辑闭环流程">
      <div class="wf-step done">
        <span class="wf-num">1</span>
        <div class="wf-text">
          <strong>底图就绪</strong>
          <small>{{ editor.scene.nav_map.map_code }}</small>
        </div>
      </div>
      <span class="wf-arrow">→</span>
      <div class="wf-step" :class="{ done: editor.scene.parking_slots.length > 0 }">
        <span class="wf-num">2</span>
        <div class="wf-text">
          <strong>车位标注</strong>
          <small>{{ editor.scene.parking_slots.length }} 个车位</small>
        </div>
        <button
          v-if="editor.scene.status === 'DRAFT'"
          type="button"
          class="wf-action"
          data-testid="se-wf-import-r002"
          @click="importR002RegisteredSlots"
        >
          导入52车位
        </button>
      </div>
      <span class="wf-arrow">→</span>
      <div class="wf-step" :class="{ done: editor.scene.points.length > 0 }">
        <span class="wf-num">3</span>
        <div class="wf-text">
          <strong>点位与遥控采点</strong>
          <small>{{ editor.scene.points.length }} 个点位</small>
        </div>
        <button
          type="button"
          class="wf-action"
          data-testid="se-wf-open-teach"
          @click="remoteTeachOpen = true"
        >
          视频遥控采点
        </button>
      </div>
      <span class="wf-arrow">→</span>
      <div class="wf-step" :class="{ done: editor.scene.routes.length > 0 }">
        <span class="wf-num">4</span>
        <div class="wf-text">
          <strong>沿车位巡检路线</strong>
          <small>{{ editor.scene.routes.length }} 条路线</small>
        </div>
        <button
          v-if="editor.scene.status === 'DRAFT'"
          type="button"
          class="wf-action"
          :disabled="!editor.scene.parking_slots.length"
          data-testid="se-wf-gen-patrol"
          @click="generatePatrolFromSlots"
        >
          一键生成巡检
        </button>
      </div>
      <span class="wf-arrow">→</span>
      <div class="wf-step" :class="{ done: editor.scene.status === 'PUBLISHED' && Boolean(consoleState) }">
        <span class="wf-num">5</span>
        <div class="wf-text">
          <strong>发布并下发首页</strong>
          <small>
            {{
              editor.scene.status === 'PUBLISHED'
                ? consoleState
                  ? '已发布且已绑定车辆'
                  : '已发布 · 待绑定车辆'
                : editor.dirty
                  ? '草稿有未保存修改'
                  : '草稿已保存 · 可发布'
            }}
          </small>
        </div>
        <button
          v-if="editor.scene.status === 'DRAFT' && sceneId && auth.can('map.publish')"
          type="button"
          class="wf-action primary"
          :disabled="busy || saving"
          data-testid="se-wf-publish"
          title="自动补齐默认返航点（如缺失）、保存草稿、登记底图校验和、发布版本并立即绑定到首页车辆"
          @click="publishToHome"
        >
          {{ busy || saving ? '发布中…' : '一键发布到首页' }}
        </button>
        <button
          v-else-if="editor.scene.status === 'DRAFT' && editor.dirty && sceneId"
          type="button"
          class="wf-action primary"
          :disabled="saving"
          data-testid="se-wf-save"
          @click="save"
        >
          保存草稿
        </button>
        <button
          v-else-if="editor.scene.status === 'DRAFT' && sceneId && !editor.scene.nav_map.map_checksum"
          type="button"
          class="wf-action primary"
          :disabled="busy"
          data-testid="se-wf-register-checksum"
          title="自动以当前导航底图 SHA256 登记车端 map_checksum，登记后即可发布"
          @click="autoRegisterMapChecksum"
        >
          一键登记校验和
        </button>
        <button
          v-else-if="sceneId"
          type="button"
          class="wf-action primary"
          :disabled="busy || !consoleVehicle.trim()"
          data-testid="se-wf-bind"
          @click="bindConsole"
        >
          绑定到 {{ consoleVehicle || '车辆' }}
        </button>
      </div>
    </nav>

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

    <p v-if="backupOffer" class="se-error level-warning" role="status" data-testid="se-backup-offer">
      <span
        >发现本机未保存修改备份（{{ new Date(backupOffer.saved_at).toLocaleString() }}，基于 rev
        {{ backupOffer.base_revision }}）。</span
      >
      <button type="button" data-testid="se-backup-restore" @click="restoreBackup">恢复</button>
      <button type="button" data-testid="se-backup-discard" @click="discardBackup">丢弃</button>
    </p>

    <section v-if="!editor" class="se-list" data-testid="se-scene-list">
      <h2>已保存场景</h2>
      <div class="se-list-tools">
        <input
          v-model="sceneQ"
          type="search"
          placeholder="搜索 map_code / 版本号"
          aria-label="搜索场景"
          data-testid="se-scene-search"
          @keyup.enter="resetScenePage"
        />
        <select v-model="sceneStatus" aria-label="状态筛选" data-testid="se-scene-status">
          <option value="">全部状态</option>
          <option value="DRAFT">DRAFT</option>
          <option value="PUBLISHED">PUBLISHED</option>
          <option value="ARCHIVED">ARCHIVED</option>
        </select>
      </div>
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
        <span v-if="item.nav_map_checksum" class="num">
          · checksum {{ item.nav_map_checksum.slice(0, 8) }}
        </span>
        <span v-if="item.has_nav_image" class="num">· 栅格</span>
      </button>
      <div class="se-list-pager" data-testid="se-scene-pager">
        <button type="button" :disabled="scenePage <= 1" data-testid="se-scene-prev" @click="scenePage -= 1">
          上一页
        </button>
        <span>第 {{ scenePage }} 页 · 共 {{ sceneTotal }} 条</span>
        <button
          type="button"
          :disabled="scenePage * SCENE_PAGE_SIZE >= sceneTotal"
          data-testid="se-scene-next"
          @click="scenePage += 1"
        >
          下一页
        </button>
      </div>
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

    <div v-else class="se-body" :class="{ 'with-teach-drawer': remoteTeachOpen }">
      <aside class="se-tree" aria-label="资产树">
        <!-- B1：点位编号搜索（对象列表查询；空查询显示全部） -->
        <input
          v-model="pointQuery"
          type="search"
          class="se-search"
          placeholder="搜索点位编号"
          aria-label="搜索点位编号"
          data-testid="se-point-search"
        />
        <!-- 巡检点多选与一键批量删除工具条 -->
        <div
          v-if="editor.scene.status === 'DRAFT' && editor.scene.points.length"
          class="se-batch-bar"
          data-testid="se-point-batch-bar"
        >
          <button
            type="button"
            class="se-mini-btn"
            data-testid="se-select-all-inspection"
            @click="toggleSelectAllInspectionPoints"
          >
            {{ allInspectionSelected ? '取消全选' : '全选巡检点' }}
          </button>
          <button
            type="button"
            class="se-mini-btn danger"
            :disabled="!selectedPointIds.length"
            data-testid="se-delete-selected-points"
            @click="deleteSelectedPoints"
          >
            删除选中({{ selectedPointIds.length }})
          </button>
          <button
            type="button"
            class="se-mini-btn danger"
            :disabled="!inspectionPointsCount"
            data-testid="se-clear-inspection-points"
            @click="clearAllInspectionPoints"
          >
            清空全部巡检点
          </button>
        </div>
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
          <div
            v-for="p in folded[group.kind] ? [] : group.items"
            :key="p.point_id"
            class="se-item-row"
          >
            <input
              v-if="editor.scene.status === 'DRAFT'"
              type="checkbox"
              class="se-point-check"
              :checked="selectedPointIds.includes(p.point_id)"
              :aria-label="`多选点位 ${p.code}`"
              :data-testid="`se-check-point-${p.code}`"
              @change="togglePointMultiSelect(p.point_id)"
            />
            <button
              type="button"
              class="se-item"
              :class="{ selected: p.point_id === selectedId }"
              :data-testid="`se-list-point-${p.code}`"
              @click="selectPointInTree(p.point_id)"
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
            <button
              type="button"
              :class="{ active: routeBuild !== null }"
              :disabled="editor.scene.status !== 'DRAFT'"
              data-testid="se-route-build"
              @click="toggleRouteBuild"
            >
              {{ routeBuild !== null ? '取消选点' : '选点新建' }}
            </button>
          </div>
          <div v-if="routeBuild !== null" class="se-route-build" data-testid="se-route-build-panel">
            <p class="se-meta">依次点击地图上的点位加入新路线（≥2 点；末点自动停靠）：</p>
            <p class="num" data-testid="se-route-build-list">
              {{ routeBuild.map((id) => pointCode(id)).join(' → ') || '（尚未选点）' }}
            </p>
            <button
              type="button"
              :disabled="routeBuild.length < 2"
              data-testid="se-route-build-done"
              @click="finishRouteBuild"
            >
              完成新建
            </button>
          </div>
          <div
            v-for="r in editor.scene.routes"
            :key="r.route_id"
            class="se-item static"
            :class="{ selected: r.route_id === selectedRouteId }"
            :data-testid="`se-route-item-${r.code}`"
          >
            <input
              class="se-route-code"
              :value="r.code"
              :data-testid="`se-route-name-${r.code}`"
              aria-label="路线名称"
              @focus="selectedRouteId = r.route_id"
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
              :data-testid="`se-route-preview-${r.code}`"
              :aria-pressed="r.route_id === selectedRouteId"
              @click="selectedRouteId = selectedRouteId === r.route_id ? null : r.route_id"
            >
              预览
            </button>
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
            <button
              type="button"
              class="link"
              :data-testid="`se-route-copy-${r.code}`"
              @click="copyRoute(r.route_id)"
            >
              复制
            </button>
            <button
              type="button"
              class="link danger-link"
              :data-testid="`se-route-delete-${r.code}`"
              @click="routeDeleteId = r.route_id"
            >
              删除路线
            </button>
            <div
              v-if="routeDeleteId === r.route_id"
              class="se-confirm"
              role="alertdialog"
              :aria-label="`确认删除路线 ${r.code}`"
              :data-testid="`se-route-delete-confirm-${r.code}`"
            >
              <span
                >确认删除整条路线 {{ r.code }}？（{{
                  r.point_refs.length
                }}
                个航点；点位本身保留，可撤销）</span
              >
              <button
                type="button"
                class="danger"
                data-testid="se-route-delete-yes"
                @click="deleteRoute(r.route_id)"
              >
                确认删除
              </button>
              <button type="button" data-testid="se-route-delete-no" @click="routeDeleteId = null">
                取消
              </button>
            </div>
            <ol class="se-waypoints" :data-testid="`se-route-${r.code}`">
              <li v-for="(ref, i) in r.point_refs" :key="i">
                {{ pointCode(ref) }}
                <button
                  type="button"
                  class="link"
                  :disabled="!selected"
                  :data-testid="`se-insert-${r.code}-${i}`"
                  aria-label="在此前插入选中点"
                  :title="selected ? `在此前插入 ${selected.code}` : '先选中一个点位'"
                  @click="act(() => editor!.insertRouteRef(r.route_id, i, selected!.point_id))"
                >
                  ＋
                </button>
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
            <button
              type="button"
              :class="{ active: parkingRowOpen }"
              :disabled="editor.scene.status !== 'DRAFT'"
              data-testid="se-parking-row-toggle"
              @click="parkingRowOpen = !parkingRowOpen"
            >
              整排生成车位
            </button>
          </div>
          <div v-if="editor.scene.status === 'DRAFT'" class="se-tools-line">
            <button
              type="button"
              data-testid="se-import-r002-slots"
              title="一键导入已配准的 R002 标准 52 车位 (01~52)，单步可撤销"
              @click="importR002RegisteredSlots"
            >
              导入 R002 52车位
            </button>
            <button
              type="button"
              :disabled="!editor.scene.parking_slots.length"
              data-testid="se-generate-slot-patrol"
              title="按启用车位自动生成车位前巡检点并串联成巡检路线"
              @click="generatePatrolFromSlots"
            >
              沿车位生成巡检路线
            </button>
          </div>
          <div v-if="editor.scene.status === 'DRAFT' && editor.scene.parking_slots.length" class="se-tools-line">
            <button
              type="button"
              data-testid="se-strip-slot-prefix"
              title="去除车位编号中的字母前缀（如 A-01 → 01），仅保留数字"
              @click="stripSlotPrefixes"
            >
              车位仅留数字
            </button>
            <button
              type="button"
              class="danger"
              data-testid="se-clear-all-slots"
              title="一键清空当前草稿中的全部车位（支持撤销）"
              @click="clearAllSlots"
            >
              清空车位
            </button>
          </div>
          <div v-if="parkingRowOpen && editor.scene.status === 'DRAFT'" class="se-parking-row-box" data-testid="se-parking-row-panel">
            <div class="se-tools-line">
              <label>前缀 <input v-model="rowSpec.prefix" type="text" data-testid="se-row-prefix" style="width: 56px" /></label>
              <label>数量 <input v-model.number="rowSpec.count" type="number" min="1" max="100" data-testid="se-row-count" style="width: 52px" /></label>
              <label>起号 <input v-model.number="rowSpec.startIndex" type="number" min="1" data-testid="se-row-start" style="width: 52px" /></label>
            </div>
            <div class="se-tools-line">
              <label>X(m) <input v-model.number="rowSpec.startX" type="number" step="0.5" data-testid="se-row-x" style="width: 60px" /></label>
              <label>Y(m) <input v-model.number="rowSpec.startY" type="number" step="0.5" data-testid="se-row-y" style="width: 60px" /></label>
              <label>宽(m) <input v-model.number="rowSpec.slotWidthM" type="number" step="0.1" style="width: 54px" /></label>
              <label>长(m) <input v-model.number="rowSpec.slotLengthM" type="number" step="0.1" style="width: 54px" /></label>
            </div>
            <div class="se-tools-line">
              <label><input v-model="rowSpec.autoCreatePoint" type="checkbox" /> 同步生成巡检点</label>
              <button type="button" data-testid="se-parking-row-apply" @click="applyParkingRow">
                批量生成（单步可撤销）
              </button>
            </div>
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
            <span>{{ formatSlotLabel(x.code) }}<i v-if="!x.enabled" class="se-meta">· 已停用</i></span>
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
            <button
              type="button"
              :class="{ active: corridorTool }"
              :disabled="editor.scene.status !== 'DRAFT'"
              data-testid="se-corridor-tool"
              @click="toggleCorridorTool"
            >
              {{ corridorTool ? '取消绘制' : '绘制中心线' }}
            </button>
          </div>
          <p v-if="corridorTool" class="se-meta" data-testid="se-corridor-tool-hint">
            单击画布依次添加中心线顶点（顺序即通行方向，右车道位于行进方向右侧），双击或回车完成（≥2 点），Esc
            取消
          </p>
          <button
            v-for="co in editor.scene.corridors"
            :key="co.corridor_id"
            type="button"
            class="se-item"
            :class="{ selected: co.corridor_id === selectedCorridorId }"
            :data-testid="`se-corridor-item-${co.code}`"
            @click="selectCorridor(co.corridor_id)"
          >
            <span>{{ co.code }}</span>
            <span class="num">{{ co.width_m }} m · {{ co.centerline.length }} 点</span>
          </button>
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
          <div class="se-group-head">
            <span>导航地图校验和</span>
            <button
              v-if="editor.scene.status === 'DRAFT'"
              type="button"
              :disabled="!sceneId || busy || editor.dirty"
              data-testid="se-checksum-auto"
              title="自动填入当前底图 SHA256 并登记"
              @click="autoRegisterMapChecksum"
            >
              使用底图摘要
            </button>
          </div>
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
          <input
            v-model="consoleVehicle"
            list="se-vehicle-options"
            data-testid="se-console-vehicle"
            placeholder="vehicle_id（如 firebot-vehicle-02）"
          />
          <datalist id="se-vehicle-options">
            <option v-for="r in monitor.snapshot.robots" :key="r.vehicle_id" :value="r.vehicle_id">
              {{ r.name || r.vehicle_id }}
            </option>
          </datalist>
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
          :class="{ 'is-move-unlocked': panZoomUnlocked, 'is-drawing': Boolean(addKind || slotTool || corridorTool) }"
          @click="onCanvasClick"
          @pointerdown="startPan"
          @pointermove="onMove"
          @pointerup="endDrag"
          @pointerleave="endDrag"
          @wheel.prevent="onWheel"
        >
          <image
            v-if="preview && baseVisible"
            :href="preview"
            :x="imgBox.x"
            :y="imgBox.y"
            :width="imgBox.w"
            :height="imgBox.h"
            :transform="imgBox.t"
            :opacity="baseOpacity"
            preserveAspectRatio="none"
            data-testid="se-base-image"
          />
          <image
            v-if="showSiteVisualOverlay && baseVisible"
            :href="siteVisualOverlayAssetUrl"
            :x="imgBox.x"
            :y="imgBox.y"
            :width="imgBox.w"
            :height="imgBox.h"
            :transform="imgBox.t"
            :opacity="baseOpacity"
            preserveAspectRatio="none"
            data-testid="se-site-visual-overlay"
          />
          <g v-if="overlayVisible.corridors" class="se-corridors">
            <g
              v-for="co in editor.scene.corridors"
              :key="co.corridor_id"
              class="se-corridor-g"
              :class="{ selected: co.corridor_id === selectedCorridorId }"
            >
              <polygon
                :points="corridorScreenPoints(co.corridor_id)"
                class="se-corridor"
                :data-testid="`se-corridor-${co.code}`"
                @click.stop="selectCorridor(co.corridor_id)"
              />
              <polyline :points="polylineScreen(co.centerline)" class="se-corridor-center" />
            </g>
            <polyline
              v-if="corridorDraft.length"
              :points="polylineScreen(corridorDraft)"
              class="se-corridor-center draft"
              data-testid="se-corridor-draft"
            />
          </g>
          <g
            v-for="r in overlayVisible.routes ? editor.scene.routes : []"
            :key="r.route_id"
            :class="{ 'se-route-selected': r.route_id === selectedRouteId }"
            :data-testid="`se-route-line-${r.code}`"
          >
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
            v-for="x in overlayVisible.slots ? editor.scene.parking_slots : []"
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
              :y="scr(x.center).y + 3"
              text-anchor="middle"
              class="se-slot-label"
              data-testid="se-slot-label"
            >
              {{ formatSlotLabel(x.code) }}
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
            v-for="p in overlayVisible.points ? editor.scene.points : []"
            :key="p.point_id"
            :transform="`translate(${scr(posOf(p)).x},${scr(posOf(p)).y})`"
            class="se-point"
            :class="[
              p.kind,
              { selected: p.point_id === selectedId, 'in-route-build': routeBuild?.includes(p.point_id) },
            ]"
            :data-testid="`se-point-${p.code}`"
            @pointerdown.stop="routeBuild === null && startDrag(p.point_id)"
            @click.stop="onPointClick(p.point_id)"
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
          <!-- 实时车辆位姿标记：边看视频遥控驾驶边在编辑器画布观察车辆位置 -->
          <g
            v-if="liveRobotMarker"
            :transform="`translate(${liveRobotMarker.sx},${liveRobotMarker.sy})`"
            class="se-live-robot"
            data-testid="se-live-robot-marker"
          >
            <circle r="18" class="se-robot-halo" />
            <g :transform="`rotate(${liveRobotMarker.rotDeg})`">
              <image
                :href="robotTopdownUrl"
                x="-11"
                y="-17"
                width="22"
                height="34"
                preserveAspectRatio="xMidYMid meet"
              />
            </g>
            <text y="-22" text-anchor="middle" class="se-robot-tag">{{ liveRobotMarker.vehicleId }}</text>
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
          <button
            type="button"
            :class="{ active: showSiteVisualOverlay }"
            data-testid="se-site-visual-toggle"
            title="叠加配准后的 2D 美化场地图作为可视化参考"
            @click="showSiteVisualOverlay = !showSiteVisualOverlay"
          >
            美化底图
          </button>
          <button
            type="button"
            :class="{ active: panZoomUnlocked }"
            :aria-pressed="panZoomUnlocked"
            data-testid="se-move-toggle"
            :title="panZoomUnlocked ? '点击固定画布视窗（禁止拖动与缩放）' : '当前画布固定，点击后可拖动平移和缩放'"
            @click="panZoomUnlocked = !panZoomUnlocked"
          >
            {{ panZoomUnlocked ? '移动中' : '移动' }}
          </button>
          <button
            type="button"
            data-testid="se-zoom-in"
            aria-label="放大"
            :disabled="!panZoomUnlocked"
            :title="panZoomUnlocked ? '放大画布' : '请先点击「移动」解锁拖动与缩放'"
            @click="zoomBy(1.25)"
          >
            ＋
          </button>
          <button
            type="button"
            data-testid="se-zoom-out"
            aria-label="缩小"
            :disabled="!panZoomUnlocked"
            :title="panZoomUnlocked ? '缩小画布' : '请先点击「移动」解锁拖动与缩放'"
            @click="zoomBy(0.8)"
          >
            －
          </button>
          <button
            type="button"
            data-testid="se-zoom-fit"
            aria-label="默认视窗"
            title="适应当前车位与场地的默认合适尺寸"
            @click="fitBusinessBounds"
          >
            默认视窗
          </button>
          <button type="button" data-testid="se-zoom-reset" aria-label="全图" @click="zoomReset">全图</button>
          <button
            type="button"
            :class="{ active: layerPanelOpen }"
            :aria-expanded="layerPanelOpen"
            aria-controls="se-layer-panel"
            data-testid="se-layer-panel-toggle"
            @click="layerPanelOpen = !layerPanelOpen"
          >
            图层
          </button>
          <!-- B2 车位文件与编号工具 -->
          <button
            type="button"
            :disabled="!editor || !editor.scene.parking_slots.length"
            data-testid="se-slot-export"
            title="导出车位 JSON（地图身份 + 场景版本 + 车位几何/编号/方向）"
            @click="exportSlotsFile"
          >
            导出车位
          </button>
          <button
            type="button"
            :disabled="!editor"
            data-testid="se-slot-import"
            title="导入车位 JSON（先校验预览，确认才写入）"
            @click="slotImportInput?.click()"
          >
            导入车位
          </button>
          <input
            ref="slotImportInput"
            type="file"
            accept=".json,application/json"
            class="se-hidden-file"
            data-testid="se-slot-import-input"
            @change="onSlotImportFile"
          />
          <button
            type="button"
            :disabled="!editor || !editor.scene.parking_slots.length"
            data-testid="se-slot-renumber"
            title="批量编号：指定 Zone 与排序方向，预览差异后确认（显式动作，不静默改写）"
            @click="renumberOpen = !renumberOpen"
          >
            批量编号
          </button>
        </div>
        <div v-show="layerPanelOpen" id="se-layer-panel" class="se-layer-panel" data-testid="se-layer-panel">
          <label class="se-meta"
            ><input v-model="baseVisible" type="checkbox" data-testid="se-base-visible" />底图（{{
              baseLabel
            }}）</label
          >
          <label class="se-meta"
            >透明度
            <input
              v-model.number="baseOpacity"
              type="range"
              min="0.1"
              max="1"
              step="0.05"
              data-testid="se-base-opacity"
              aria-label="底图透明度"
            />
            <span class="num">{{ Math.round(baseOpacity * 100) }}%</span></label
          >
          <label v-for="o in overlayOptions" :key="o.key" class="se-meta"
            ><input v-model="overlayVisible[o.key]" type="checkbox" :data-testid="`se-overlay-${o.key}`" />{{
              o.label
            }}</label
          >
          <dl class="se-layer-identity num" data-testid="se-layer-identity">
            <template v-for="row in layerIdentity" :key="row.kind">
              <dt>{{ row.label }}</dt>
              <dd :title="row.sha ?? undefined">{{ row.sha ? `${row.sha.slice(0, 16)}…` : '—' }}</dd>
            </template>
            <dt>坐标</dt>
            <dd>
              res {{ meta?.resolution }} m/px · origin ({{ meta?.origin.x }}, {{ meta?.origin.y }}, yaw
              {{ meta?.origin.yaw }}) · 所有图层同一 map→屏幕变换
            </dd>
          </dl>
        </div>
      </div>

      <aside class="se-inspector" aria-label="属性检查器" data-testid="se-inspector">
        <template v-if="selectedCorridor">
          <h2>走廊 {{ selectedCorridor.code }}</h2>
          <label
            >编号<input
              :value="selectedCorridor.code"
              data-testid="se-corridor-code"
              @change="
                act(() =>
                  editor!.updateCorridor(selectedCorridor!.corridor_id, {
                    code: ($event.target as HTMLInputElement).value.trim(),
                  }),
                )
              "
          /></label>
          <label
            >宽度（米，0.5–10）<input
              type="number"
              step="0.1"
              min="0.5"
              max="10"
              :value="selectedCorridor.width_m"
              data-testid="se-corridor-width"
              @change="commitCorridorWidth($event)"
          /></label>
          <p class="se-meta">中心线顺序 = 通行方向；右车道位于行进方向右侧。</p>
          <div class="se-slot-vertices" data-testid="se-corridor-vertices">
            <div v-for="(v, i) in selectedCorridor.centerline" :key="i" class="se-slot-vertex-row">
              <span class="num">C{{ i + 1 }}</span>
              <input
                type="number"
                step="0.01"
                :value="v.x"
                :aria-label="`中心线顶点${i + 1} X`"
                :data-testid="`se-corridor-v${i}-x`"
                @change="commitCorridorVertex($event, i, 'x')"
              />
              <input
                type="number"
                step="0.01"
                :value="v.y"
                :aria-label="`中心线顶点${i + 1} Y`"
                :data-testid="`se-corridor-v${i}-y`"
                @change="commitCorridorVertex($event, i, 'y')"
              />
              <button
                type="button"
                class="link"
                :disabled="selectedCorridor.centerline.length <= 2"
                :aria-label="`删除中心线顶点${i + 1}`"
                @click="removeCorridorVertex(i)"
              >
                ✕
              </button>
            </div>
          </div>
          <p class="se-meta" data-testid="se-corridor-routes">
            关联路线：{{
              editor.scene.routes
                .filter((r) => r.corridor_refs.includes(selectedCorridor!.corridor_id))
                .map((r) => r.code)
                .join('、') || '无'
            }}
          </p>
          <div class="se-tools-line">
            <select v-model="corridorLinkRoute" data-testid="se-corridor-link-route" aria-label="选择路线">
              <option value="">选择路线…</option>
              <option v-for="r in editor.scene.routes" :key="r.route_id" :value="r.route_id">
                {{ r.code }}
              </option>
            </select>
            <button
              type="button"
              :disabled="!corridorLinkRoute"
              data-testid="se-corridor-link"
              @click="toggleCorridorLink"
            >
              {{ corridorLinked ? '解除关联' : '关联' }}
            </button>
          </div>
          <div class="se-tools-line">
            <button
              type="button"
              data-testid="se-corridor-reverse"
              @click="act(() => editor!.reverseCorridor(selectedCorridor!.corridor_id))"
            >
              反转方向
            </button>
            <button
              type="button"
              class="danger"
              data-testid="se-corridor-delete"
              @click="
                act(() => {
                  editor!.deleteCorridor(selectedCorridor!.corridor_id)
                  selectedCorridorId = null
                })
              "
            >
              删除走廊
            </button>
          </div>
        </template>
        <template v-else-if="selectedSlot">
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
                :data-testid="`se-slot-v${i}-x`"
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
                :data-testid="`se-slot-v${i}-y`"
                @change="
                  act(() => {
                    const poly = selectedSlot!.polygon.map((q, k) =>
                      k === i ? { x: q.x, y: Number(($event.target as HTMLInputElement).value) } : { ...q },
                    )
                    editor!.updateSlot(selectedSlot!.slot_id, { polygon: poly })
                  })
                "
              />
              <button
                type="button"
                class="link"
                :aria-label="`在顶点${i + 1}后插入顶点`"
                :data-testid="`se-slot-v${i}-insert`"
                @click="act(() => editor!.insertSlotVertex(selectedSlot!.slot_id, i))"
              >
                ＋
              </button>
              <button
                type="button"
                class="link"
                :disabled="selectedSlot.polygon.length <= 3"
                :aria-label="`删除顶点${i + 1}`"
                :data-testid="`se-slot-v${i}-remove`"
                @click="act(() => editor!.removeSlotVertex(selectedSlot!.slot_id, i))"
              >
                ✕
              </button>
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
          <label
            >位置容差（米，空=默认）<input
              type="number"
              step="0.01"
              min="0.01"
              max="2"
              :value="selected.xy_tolerance_m ?? ''"
              data-testid="se-xy-tol"
              @change="commitTolerance($event, 'xy_tolerance_m', 1)"
          /></label>
          <label
            >朝向容差（度，空=默认）<input
              type="number"
              step="1"
              min="1"
              max="180"
              :value="
                selected.yaw_tolerance_rad ? ((selected.yaw_tolerance_rad * 180) / Math.PI).toFixed(1) : ''
              "
              data-testid="se-yaw-tol"
              @change="commitTolerance($event, 'yaw_tolerance_rad', Math.PI / 180)"
          /></label>
          <p class="se-meta" data-testid="se-point-uid">
            稳定 UID：{{ selected.point_id }}（改名不改变引用身份）
          </p>
          <p class="se-meta" data-testid="se-point-routes">
            被路线引用：{{
              editor.scene.routes
                .filter((r) => r.point_refs.includes(selected!.point_id))
                .map((r) => r.code)
                .join('、') || '无'
            }}
          </p>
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
        <div v-if="publishReport" class="se-issues" data-testid="se-publish-checks">
          <h3>发布前分级检查</h3>
          <p
            v-for="l in publishReport.levels"
            :key="l.level"
            class="se-level"
            :data-level="l.level"
            :data-status="l.status"
            :data-testid="`se-check-${l.level}`"
          >
            <b>{{ l.order }}. {{ l.label }}</b>
            <span class="se-level-status">{{ l.status }}</span>
            <small>{{ l.note }}</small>
            <small v-for="(f, k) in l.findings" :key="k" class="warn"
              >{{ issueText(f.code) }} · {{ f.ref }}</small
            >
          </p>
          <p class="se-meta" data-testid="se-check-envelope">
            右侧作业包络：名义净距 {{ publishReport.operation_envelope.nominal_gap_m.toFixed(1) }} m · 实测
            null · 最小验证 null · {{ publishReport.operation_envelope.status }}
          </p>
          <p class="se-meta warn">几何/拓扑 PASS ≠ 导航 PASS：整车扫掠、规划器可达性与现场验证均未验证。</p>
        </div>
        <div v-if="issues.length && !publishReport" class="se-issues" data-testid="se-issues">
          <h3>校验结果</h3>
          <p v-for="(i, k) in issues" :key="k" :class="i.level">{{ issueText(i.code) }} · {{ i.ref }}</p>
        </div>
      </aside>

      <EditorRemoteTeachDrawer
        v-if="remoteTeachOpen"
        v-model:vehicle-id="linkedVehicleId"
        :is-draft="editor.scene.status === 'DRAFT'"
        :scene-id="sceneId"
        :teach-eligible="Boolean(teachCheck?.eligible)"
        @focus-robot="focusRobotOnCanvas"
        @record-pose-point="recordPointFromLivePose"
        @check-teach="checkTeachForVehicle"
        @close="remoteTeachOpen = false"
      />
    </div>

    <section v-if="editor && compareOpen" class="se-compare" data-testid="se-compare" aria-label="版本比较">
      <header class="se-compare-head">
        <h2>版本比较</h2>
        <label class="se-meta"
          >基准版本
          <select v-model="compareBaseId" data-testid="se-compare-base" aria-label="基准版本">
            <option value="">选择基准版本…</option>
            <option v-for="s in compareCandidates" :key="s.scene_id" :value="s.scene_id">
              {{ s.map_code }} · {{ s.version }} · {{ s.status }} rev {{ s.revision }}
            </option>
          </select></label
        >
        <span class="se-meta">→ 当前 {{ editor.scene.nav_map.map_version }}（服务器已保存版本）</span>
        <button
          type="button"
          :disabled="!compareBaseId || comparing"
          data-testid="se-compare-run"
          @click="runCompare"
        >
          {{ comparing ? '比较中…' : '比较' }}
        </button>
      </header>
      <template v-if="sceneDiff">
        <p
          class="se-meta"
          :class="sceneDiff.same_map_identity ? 'ok' : 'warn'"
          data-testid="se-compare-identity"
        >
          地图身份：{{
            sceneDiff.same_map_identity ? '一致（导航图/YAML/校验和/展示层/几何参数）' : '不一致'
          }}
        </p>
        <ul v-if="sceneDiff.identity.length" class="se-diff-list">
          <li v-for="c in sceneDiff.identity" :key="c.field" data-kind="MODIFIED">
            {{ c.field }}：{{ shortVal(c.before) }} → {{ shortVal(c.after) }}
          </li>
        </ul>
        <p v-if="diffEmpty" class="se-meta ok" data-testid="se-compare-empty">两个版本内容一致</p>
        <div class="se-diff-grid">
          <section v-for="g in diffGroups" :key="g.key" :data-testid="`se-diff-${g.key}`">
            <h3>
              {{ g.label }}
              <span class="num"
                >+{{ sceneDiff.summary[g.key].ADDED }} ~{{ sceneDiff.summary[g.key].MODIFIED }} −{{
                  sceneDiff.summary[g.key].REMOVED
                }}</span
              >
            </h3>
            <ul class="se-diff-list">
              <li
                v-for="d in sceneDiff[g.key]"
                :key="d.uid"
                :data-kind="d.kind"
                :data-testid="`se-diff-${g.key}-${d.code}`"
              >
                <b>{{ diffKindLabel[d.kind] }}</b> {{ d.code }}
                <small v-for="c in d.changes" :key="c.field">{{ c.field }}</small>
              </li>
            </ul>
          </section>
        </div>
      </template>
    </section>
    </template>
  </section>
  <!-- B2 导入 dry-run 预览 -->
  <div
    v-if="slotImportResult"
    class="se-slot-import-panel"
    data-testid="se-slot-import-panel"
    role="dialog"
    aria-label="车位导入预览"
  >
    <p class="se-meta">
      导入预览：{{ slotImportResult.envelope?.slots.length ?? 0 }} 个车位 · map
      {{ slotImportResult.envelope?.map_identity.map_code ?? '?' }} · checksum
      {{ (slotImportResult.envelope?.map_identity.map_checksum ?? '').slice(0, 8) }}…
    </p>
    <ul class="se-import-issues">
      <li
        v-for="(issue, i) in slotImportResult.issues"
        :key="i"
        :class="`level-${issue.level}`"
        :data-testid="`se-slot-import-issue-${issue.code}`"
      >
        {{ issue.level.toUpperCase() }} {{ issue.code }} × {{ issue.ref }}
      </li>
    </ul>
    <div class="se-import-actions">
      <button
        type="button"
        :disabled="!slotImportResult.ok"
        data-testid="se-slot-import-confirm"
        @click="confirmSlotImport"
      >
        确认导入（一次撤销可恢复）
      </button>
      <button type="button" data-testid="se-slot-import-cancel" @click="slotImportResult = null">取消</button>
    </div>
  </div>
  <!-- B2 批量编号预览 -->
  <div
    v-if="renumberOpen"
    class="se-slot-import-panel"
    data-testid="se-renumber-panel"
    role="dialog"
    aria-label="批量编号预览"
  >
    <label class="se-meta"
      >Zone
      <input v-model="renumberZone" type="text" class="se-zone-input" data-testid="se-renumber-zone" />
    </label>
    <label class="se-meta"
      >排序方向（deg）
      <input
        v-model.number="renumberDir"
        type="number"
        step="1"
        class="se-zone-input"
        data-testid="se-renumber-dir"
      />
    </label>
    <button type="button" data-testid="se-renumber-propose" @click="proposeRenumberNow">生成提案</button>
    <template v-if="renumberProposal">
      <ul class="se-import-issues">
        <li
          v-for="c in renumberProposal.changes"
          :key="c.slot_id"
          data-testid="`se-renumber-change-${c.slot_id}`"
        >
          {{ c.from }} → {{ c.to }}
        </li>
        <li
          v-for="c in renumberProposal.conflicts"
          :key="c.slot_id"
          class="level-warning"
          :data-testid="`se-renumber-conflict-${c.slot_id}`"
        >
          冲突 {{ c.to }}（{{ c.reason }}）——跳过
        </li>
      </ul>
      <div class="se-import-actions">
        <button
          type="button"
          :disabled="!renumberProposal.changes.length"
          data-testid="se-renumber-confirm"
          @click="confirmRenumber"
        >
          确认重编号（一次撤销可恢复）
        </button>
        <button type="button" data-testid="se-renumber-cancel" @click="cancelRenumber">取消</button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, triggerRef, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import EditorRemoteTeachDrawer from '@/components/editor/EditorRemoteTeachDrawer.vue'
import PatrolRouteStudio from '@/components/editor/PatrolRouteStudio.vue'
import { useAuthStore } from '@/stores/auth'
import { useMonitorStore } from '@/stores/monitor'
import { api } from '@/lib/api'
import { trackUiClick } from '@/lib/ui-audit'
import { R002_REGISTERED_52_SLOTS } from '@/lib/site-visual-slots'
import siteVisualOverlayAssetUrl from '@/assets/site_visual/r002-2d-v2/site_visual_2d.webp?url'
import robotTopdownUrl from '@/assets/yd/map/robot_topdown_v4.png'
import { previewParkingRow } from '@/lib/parking-row'
import { compareScenes, isEmptyDiff, type SceneDiff, type DiffKind } from '@/lib/scene-diff'
import { buildPublishChecks, type PublishCheckReport } from '@/lib/publish-checks'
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
  proposeRenumber,
  rectangleCorners,
  type Issue,
  type ParkingSlot,
  type PointKind,
  type Pose,
  type RenumberProposal,
  type ScenePoint,
  type SceneState,
  type XY,
} from '@/lib/scene-editor'
import {
  applySlotsImport,
  exportSlotsEnvelope,
  validateSlotsImportFull,
  type SlotImportValidation,
} from '@/lib/slot-file'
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
const editorWorkspaceMode = ref<'patrol' | 'advanced'>(
  route.query.scene || route.query.mode || route.query.tab === 'advanced' ? 'advanced' : 'patrol',
)
const sceneId = ref<string | null>(null)
const serverRevision = ref(0)
const saving = ref(false)
const busy = ref(false)
const scenes = ref<SceneListItem[]>([])
const auth = useAuthStore()
const monitor = useMonitorStore()
const remoteTeachOpen = ref(false)
const showSiteVisualOverlay = ref(false)
const panZoomUnlocked = ref(false)
const linkedVehicleId = ref('firebot-vehicle-02')
const selectedPointIds = ref<string[]>([])

function formatSlotLabel(code: string): string {
  const stripped = code.replace(/^[A-Za-z]+-/, '')
  return stripped || code
}

const inspectionPointsCount = computed(
  () => editor.value?.scene.points.filter((p) => p.kind === 'INSPECTION').length ?? 0,
)
const allInspectionSelected = computed(() => {
  const insp = editor.value?.scene.points.filter((p) => p.kind === 'INSPECTION') ?? []
  return insp.length > 0 && insp.every((p) => selectedPointIds.value.includes(p.point_id))
})

function togglePointMultiSelect(pointId: string): void {
  if (selectedPointIds.value.includes(pointId)) {
    selectedPointIds.value = selectedPointIds.value.filter((id) => id !== pointId)
  } else {
    selectedPointIds.value = [...selectedPointIds.value, pointId]
  }
}

function toggleSelectAllInspectionPoints(): void {
  const insp = editor.value?.scene.points.filter((p) => p.kind === 'INSPECTION') ?? []
  if (!insp.length) {
    selectedPointIds.value = []
    return
  }
  const inspIds = new Set(insp.map((p) => p.point_id))
  if (allInspectionSelected.value) {
    selectedPointIds.value = selectedPointIds.value.filter((id) => !inspIds.has(id))
  } else {
    const merged = new Set(selectedPointIds.value)
    for (const id of inspIds) merged.add(id)
    selectedPointIds.value = Array.from(merged)
  }
}

function deletePointsAndCleanRoutes(ids: Set<string>, label: string): void {
  if (!editor.value || ids.size === 0) return
  if (editor.value.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 请先复制为新草稿再删除点位'
    return
  }
  const s = editor.value.scene
  const deletedCount = s.points.filter((p) => ids.has(p.point_id)).length
  if (deletedCount === 0) return
  const nextPoints = s.points.filter((p) => !ids.has(p.point_id))
  let removedRoutes = 0
  let updatedRoutes = 0
  const nextRoutes: SceneState['routes'] = []
  for (const r of s.routes) {
    if (!r.point_refs.some((refId) => ids.has(refId))) {
      nextRoutes.push(r)
      continue
    }
    const keptRefs: string[] = []
    const keptArrivals: SceneState['routes'][number]['arrivals'] = []
    for (let i = 0; i < r.point_refs.length; i++) {
      const refId = r.point_refs[i]
      if (ids.has(refId)) continue
      if (keptRefs.length > 0 && keptRefs[keptRefs.length - 1] === refId) continue
      keptRefs.push(refId)
      keptArrivals.push(r.arrivals[i] ?? 'STOP')
    }
    if (keptRefs.length < 2) {
      removedRoutes += 1
      continue
    }
    keptArrivals[keptArrivals.length - 1] = 'STOP'
    updatedRoutes += 1
    nextRoutes.push({ ...r, point_refs: keptRefs, arrivals: keptArrivals })
  }
  if (
    act(() => {
      editor.value!.replaceContent({
        scene_id: s.scene_id,
        nav_map: s.nav_map,
        points: nextPoints,
        parking_slots: s.parking_slots,
        routes: nextRoutes,
        corridors: s.corridors,
      })
    })
  ) {
    selectedPointIds.value = selectedPointIds.value.filter((id) => !ids.has(id))
    if (selectedId.value && ids.has(selectedId.value)) selectedId.value = null
    if (selectedRouteId.value && !nextRoutes.some((r) => r.route_id === selectedRouteId.value)) {
      selectedRouteId.value = null
    }
    const routeNote =
      removedRoutes || updatedRoutes
        ? `（同步清理 ${removedRoutes} 条不足2点的路线，更新 ${updatedRoutes} 条路线）`
        : ''
    error.value = `已${label} ${deletedCount} 个点位${routeNote}，单步可撤销`
    trackUiClick('EDITOR_BULK_DELETE_POINTS', { target: `${label}:${deletedCount}` })
  }
}

function deleteSelectedPoints(): void {
  if (!selectedPointIds.value.length) return
  deletePointsAndCleanRoutes(new Set(selectedPointIds.value), '批量删除选中')
}

function clearAllInspectionPoints(): void {
  if (!editor.value) return
  const ids = new Set(
    editor.value.scene.points.filter((p) => p.kind === 'INSPECTION').map((p) => p.point_id),
  )
  if (!ids.size) return
  deletePointsAndCleanRoutes(ids, '一键清空全部巡检')
}

function stripSlotPrefixes(): void {
  if (!editor.value) return
  if (editor.value.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 请先复制为新草稿再修改车位编号'
    return
  }
  const s = editor.value.scene
  const renameMap = new Map<string, string>()
  const used = new Set<string>()
  const nextSlots = s.parking_slots.map((slot) => {
    const clean = formatSlotLabel(slot.code)
    if (clean !== slot.code && !used.has(clean)) {
      renameMap.set(slot.code, clean)
      used.add(clean)
      return { ...slot, code: clean }
    }
    used.add(slot.code)
    return slot
  })
  if (renameMap.size === 0) {
    error.value = '当前所有车位编号均已无字母前缀，无需转换'
    return
  }
  const nextPoints = s.points.map((p) =>
    p.parking_slot_code && renameMap.has(p.parking_slot_code)
      ? { ...p, parking_slot_code: renameMap.get(p.parking_slot_code)! }
      : p,
  )
  if (
    act(() => {
      editor.value!.replaceContent({
        scene_id: s.scene_id,
        nav_map: s.nav_map,
        points: nextPoints,
        parking_slots: nextSlots,
        routes: s.routes,
        corridors: s.corridors,
      })
    })
  ) {
    error.value = `已将 ${renameMap.size} 个车位编号去除前缀仅保留数字，单步可撤销`
  }
}

function clearAllSlots(): void {
  if (!editor.value) return
  if (editor.value.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 请先复制为新草稿再清空车位'
    return
  }
  const s = editor.value.scene
  if (!s.parking_slots.length) return
  const count = s.parking_slots.length
  const nextPoints = s.points.map((p) => (p.parking_slot_code ? { ...p, parking_slot_code: null } : p))
  if (
    act(() => {
      editor.value!.replaceContent({
        scene_id: s.scene_id,
        nav_map: s.nav_map,
        points: nextPoints,
        parking_slots: [],
        routes: s.routes,
        corridors: s.corridors,
      })
    })
  ) {
    selectedSlotId.value = null
    error.value = `已清空全部 ${count} 个车位，单步可撤销`
  }
}

async function autoRegisterMapChecksum(): Promise<void> {
  if (!editor.value || !sceneId.value) return
  if (editor.value.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 仅草稿可登记导航地图校验和'
    return
  }
  if (editor.value.dirty) {
    await save()
    if (editor.value.dirty) return
  }
  const digestHex = editor.value.scene.nav_map.image_sha256?.trim()
  if (!digestHex) {
    error.value = '当前导航底图缺少 SHA256 摘要，请手工输入车端 map_checksum'
    return
  }
  checksumInput.value = digestHex
  await saveChecksum()
  if (!error.value) {
    error.value = `已登记导航地图校验和 (${digestHex.slice(0, 12)}…)，现在可以点击发布`
  }
}
const sceneQ = ref('')
const sceneStatus = ref<'DRAFT' | 'PUBLISHED' | 'ARCHIVED' | ''>('')
const scenePage = ref(1)
const sceneTotal = ref(0)
const SCENE_PAGE_SIZE = 20

async function loadSceneList(): Promise<void> {
  const result = await listScenes({
    page: scenePage.value,
    page_size: SCENE_PAGE_SIZE,
    q: sceneQ.value || undefined,
    status: sceneStatus.value || undefined,
  })
  scenes.value = result.items
  sceneTotal.value = result.total
}

function resetScenePage(): void {
  scenePage.value = 1
  void loadSceneList().catch(() => (scenes.value = []))
}

watch([sceneQ, sceneStatus, scenePage], () => {
  if (!editor.value) void loadSceneList().catch(() => (scenes.value = []))
})
const digest = ref<string | null>(null)
const teachVehicle = ref('')
const consoleVehicle = ref('firebot-vehicle-02')
const teachCheck = ref<TeachEligibility | null>(null)
const folded = reactive<Record<string, boolean>>({})
/** B1：点位编号搜索（对象列表查询） */
const pointQuery = ref('')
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
  const sourceStatus = editor.value.scene.status
  const version = `${editor.value.scene.nav_map.map_version}-d${Date.now().toString(36)}`.slice(0, 32)
  busy.value = true
  try {
    const created = await newDraftFrom(sceneId.value, version)
    await openServerScene(created.scene_id)
    await router.replace({ query: { ...route.query, scene: created.scene_id } })
    error.value = `已复制为新草稿 ${created.version}；源${sourceStatus === 'DRAFT' ? '草稿' : '发布版本'}保持不变`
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

// ---------------------------------------------------------------- WEB-FIRST G1：站点 / 图层 / 路线 / 走廊 / 比较
interface SiteRow {
  id: string
  code: string
  name: string
}
const sites = ref<SiteRow[]>([])
/** 导入站点：唯一站点时可预选；多站点必须显式选择（绝不默认 sites[0]） */
const importSiteId = ref('')
async function loadSites(): Promise<void> {
  try {
    sites.value = (await api.get('/sites')).data as SiteRow[]
  } catch {
    sites.value = []
  }
  if (sites.value.length === 1) importSiteId.value = sites.value[0].id
  else if (!sites.value.some((s) => s.id === importSiteId.value)) importSiteId.value = ''
}

// 图层：底图显隐 + 透明度；覆盖层分组显隐。所有图层共用同一 map→屏幕变换（scr）。
const layerPanelOpen = ref(false)
const baseVisible = ref(true)
const baseOpacity = ref(1)
const overlayVisible = reactive({ points: true, routes: true, slots: true, corridors: true })
const overlayOptions = [
  { key: 'points', label: '点位' },
  { key: 'routes', label: '路线' },
  { key: 'slots', label: '车位' },
  { key: 'corridors', label: '走廊' },
] as const
const baseLabel = computed(
  () => layerOptions.value.find((l) => l.kind === baseKind.value)?.label ?? '导航栅格',
)
const layerIdentity = computed(() => {
  const s = currentScene.value
  const nav = editor.value?.scene.nav_map
  const layer = (k: 'OPERATIONAL' | 'RAW') => s?.display_layers?.find((l) => l.kind === k)?.sha256 ?? null
  return [
    { kind: 'NAV', label: 'NAV 导航图', sha: nav?.image_sha256 ?? null },
    { kind: 'YAML', label: 'NAV YAML', sha: nav?.yaml_sha256 ?? null },
    { kind: 'OPERATIONAL', label: 'OPERATIONAL', sha: layer('OPERATIONAL') },
    { kind: 'RAW', label: 'RAW', sha: layer('RAW') },
    { kind: 'CHECKSUM', label: '地图校验和', sha: nav?.map_checksum || null },
  ]
})

// 路线：选中高亮预览、二次确认删除、复制、选点新建
const selectedRouteId = ref<string | null>(null)
const routeDeleteId = ref<string | null>(null)
const routeBuild = ref<string[] | null>(null)
function deleteRoute(routeId: string): void {
  const code = editor.value?.scene.routes.find((r) => r.route_id === routeId)?.code
  if (
    act(() => {
      editor.value!.deleteRoute(routeId)
      if (selectedRouteId.value === routeId) selectedRouteId.value = null
    })
  )
    error.value = `已删除路线 ${code}（本地草稿；点位保留，可撤销；保存后生效）`
  routeDeleteId.value = null
}
function copyRoute(routeId: string): void {
  const src = editor.value?.scene.routes.find((r) => r.route_id === routeId)
  if (!src) return
  const code = nextFreeCodeFor(
    editor.value!.scene.routes.map((r) => r.code),
    `${src.code}-C`.slice(0, 58),
  )
  act(() => {
    selectedRouteId.value = editor.value!.copyRoute(routeId, code)
  })
}
function clearTools(): void {
  slotTool.value = null
  drawSlot.value = null
  polySlotPoints.value = []
  addKind.value = null
  corridorTool.value = false
  corridorDraft.value = []
  routeBuild.value = null
}
function toggleRouteBuild(): void {
  const on = routeBuild.value === null
  clearTools()
  if (on) routeBuild.value = []
}
function onPointClick(id: string): void {
  if (routeBuild.value !== null) {
    const list = routeBuild.value
    if (list[list.length - 1] !== id) routeBuild.value = [...list, id]
    return
  }
  selectedId.value = id
}
/** B1：对象列表选中后自动平移到目标（世界坐标不变，仅移动视口） */
function selectPointInTree(id: string): void {
  onPointClick(id)
  const p = editor.value?.scene.points.find((q) => q.point_id === id)
  if (!p) return
  const s = adapter.worldToScreen(p.pose)
  adapter.panBy(vp.width / 2 - s.x, vp.height / 2 - s.y)
}
function finishRouteBuild(): void {
  const refs = routeBuild.value ?? []
  if (refs.length < 2) return
  act(() => {
    selectedRouteId.value = editor.value!.addRoute(
      nextFreeCodeFor(
        editor.value!.scene.routes.map((r) => r.code),
        'R',
      ),
      refs,
    )
  })
  routeBuild.value = null
}

// 走廊：选中编辑、绘制中心线、宽度/顶点/方向/关联
const selectedCorridorId = ref<string | null>(null)
const corridorTool = ref(false)
const corridorDraft = ref<Point[]>([])
const corridorLinkRoute = ref('')
let lastCorridorClick = 0
const selectedCorridor = computed(() =>
  editor.value?.scene.corridors.find((c) => c.corridor_id === selectedCorridorId.value),
)
const corridorLinked = computed(() => {
  const r = editor.value?.scene.routes.find((x) => x.route_id === corridorLinkRoute.value)
  return Boolean(r && selectedCorridorId.value && r.corridor_refs.includes(selectedCorridorId.value))
})
function selectCorridor(id: string): void {
  selectedId.value = null
  selectedSlotId.value = null
  selectedCorridorId.value = id
}
function toggleCorridorTool(): void {
  const on = !corridorTool.value
  clearTools()
  corridorTool.value = on
}
function finishCorridor(): void {
  const pts = corridorDraft.value
  if (pts.length >= 2) {
    act(() => {
      const id = editor.value!.addCorridor(
        nextFreeCodeFor(
          editor.value!.scene.corridors.map((c) => c.code),
          'LANE',
        ),
        pts,
        1.2,
      )
      selectCorridor(id)
    })
  } else {
    error.value = `操作被拒绝：CORRIDOR_TOO_SHORT: 中心线至少 2 个点（当前 ${pts.length}），未创建`
  }
  corridorTool.value = false
  corridorDraft.value = []
}
function polylineScreen(pts: readonly XY[]): string {
  return pts.map((v) => `${scr(v).x},${scr(v).y}`).join(' ')
}
function corridorScreenPoints(id: string): string {
  try {
    return polylineScreen(editor.value!.corridorPolygon(id))
  } catch {
    return ''
  }
}
function commitCorridorWidth(e: Event): void {
  const el = e.target as HTMLInputElement
  const c = selectedCorridor.value
  if (!c) return
  const v = Number(el.value.trim())
  if (el.value.trim() === '' || !Number.isFinite(v)) {
    error.value = '操作被拒绝：NON_FINITE_NUMBER: 宽度非法，未修改'
    el.value = String(c.width_m)
    return
  }
  if (Math.abs(v - c.width_m) < 1e-9) return // 未变化（含拒绝回滚后的失焦 change）：不产生空撤销步、不清提示
  if (!act(() => editor.value!.updateCorridor(c.corridor_id, { width_m: v }))) el.value = String(c.width_m)
}
function commitCorridorVertex(e: Event, index: number, axis: 'x' | 'y'): void {
  const el = e.target as HTMLInputElement
  const c = selectedCorridor.value
  if (!c) return
  const v = Number(el.value.trim())
  if (el.value.trim() === '' || !Number.isFinite(v)) {
    error.value = '操作被拒绝：NON_FINITE_NUMBER: 坐标非法，未修改'
    el.value = String(c.centerline[index][axis])
    return
  }
  if (Math.abs(v - c.centerline[index][axis]) < 1e-9) return
  const line = c.centerline.map((p, i) => (i === index ? { ...p, [axis]: v } : { ...p }))
  if (!act(() => editor.value!.updateCorridor(c.corridor_id, { centerline: line })))
    el.value = String(c.centerline[index][axis])
}
function removeCorridorVertex(index: number): void {
  const c = selectedCorridor.value
  if (!c) return
  act(() =>
    editor.value!.updateCorridor(c.corridor_id, { centerline: c.centerline.filter((_, i) => i !== index) }),
  )
}
function toggleCorridorLink(): void {
  const c = selectedCorridor.value
  const routeId = corridorLinkRoute.value
  if (!c || !routeId) return
  act(() =>
    corridorLinked.value
      ? editor.value!.unlinkCorridor(routeId, c.corridor_id)
      : editor.value!.linkCorridor(routeId, c.corridor_id),
  )
}

// 点位容差：空 = 清除（服务器默认）；超出服务端上限拒绝
function commitTolerance(e: Event, key: 'xy_tolerance_m' | 'yaw_tolerance_rad', scale: number): void {
  const el = e.target as HTMLInputElement
  const raw = el.value.trim()
  const p = selected.value
  if (!p) return
  const restore = () => {
    const v = p[key]
    el.value = v ? (key === 'yaw_tolerance_rad' ? ((v * 180) / Math.PI).toFixed(1) : String(v)) : ''
  }
  if (raw === '') {
    if (p[key] === undefined) return // 无变化：不产生空撤销步、不清除提示
    if (!act(() => editor.value!.updatePoint(p.point_id, { [key]: null }))) restore()
    return
  }
  const v = Number(raw)
  if (!Number.isFinite(v)) {
    error.value = '操作被拒绝：NON_FINITE_NUMBER: 容差非法，未修改'
    restore()
    return
  }
  // 拒绝后输入框已回滚为模型值；失焦时浏览器会再发一次 change——值未变则忽略
  if (p[key] !== undefined && Math.abs(v * scale - (p[key] as number)) < 1e-9) return
  if (!act(() => editor.value!.updatePoint(p.point_id, { [key]: v * scale }))) restore()
}

// 发布前分级检查结果（runValidate 生成）
const publishReport = ref<PublishCheckReport | null>(null)

// 版本比较：以稳定 UID 对比两个服务器已保存版本
const compareOpen = ref(false)
const compareBaseId = ref('')
const comparing = ref(false)
const sceneDiff = shallowRef<SceneDiff | null>(null)
const diffKindLabel: Record<DiffKind, string> = { ADDED: '新增', MODIFIED: '修改', REMOVED: '删除' }
const diffGroups = [
  { key: 'points', label: '点位' },
  { key: 'routes', label: '路线' },
  { key: 'parking_slots', label: '车位' },
  { key: 'corridors', label: '走廊' },
] as const
const compareCandidates = computed(() =>
  scenes.value.filter(
    (s) => s.scene_id !== sceneId.value && s.map_code === (currentScene.value?.map_code ?? s.map_code),
  ),
)
const diffEmpty = computed(() => (sceneDiff.value ? isEmptyDiff(sceneDiff.value) : false))
function shortVal(v: unknown): string {
  if (v == null) return 'null'
  const text = typeof v === 'string' ? v : JSON.stringify(v)
  return text.length > 20 ? `${text.slice(0, 16)}…` : text
}
async function toggleCompare(): Promise<void> {
  compareOpen.value = !compareOpen.value
  if (!compareOpen.value) return
  try {
    await loadSceneList()
  } catch {
    /* 列表刷新失败时沿用已有列表 */
  }
}
async function runCompare(): Promise<void> {
  if (!sceneId.value || !compareBaseId.value) return
  comparing.value = true
  try {
    const [base, target] = await Promise.all([loadScene(compareBaseId.value), loadScene(sceneId.value)])
    sceneDiff.value = compareScenes(base, target)
    if (editor.value?.dirty) error.value = '注意：比较的是服务器已保存版本，当前有未保存修改未计入'
  } catch (err) {
    error.value = `版本比较失败：${apiErrorText(err)}`
  } finally {
    comparing.value = false
  }
}

// 本地未保存备份：刷新 / 保存失败后不丢失修改（仅同一服务器 revision 上可恢复）
interface DraftBackup {
  scene_id: string
  base_revision: number
  saved_at: string
  nav_image_sha256: string
  points: ScenePoint[]
  parking_slots: ParkingSlot[]
  routes: SceneState['routes']
  corridors: SceneState['corridors']
}
// shallowRef：备份是 localStorage 解析出的普通对象；深 ref 会把数组包成 Proxy，structuredClone 拒绝
const backupOffer = shallowRef<DraftBackup | null>(null)
const backupKey = (id: string) => `firebot.scene-editor.backup.${id}`
function writeBackup(): void {
  const e = editor.value
  const id = sceneId.value
  if (!e || !id || e.scene.status !== 'DRAFT') return
  try {
    if (!e.dirty) {
      localStorage.removeItem(backupKey(id))
      return
    }
    const s = e.scene
    const data: DraftBackup = {
      scene_id: id,
      base_revision: serverRevision.value,
      saved_at: new Date().toISOString(),
      nav_image_sha256: s.nav_map.image_sha256,
      points: structuredClone(s.points) as ScenePoint[],
      parking_slots: structuredClone(s.parking_slots) as ParkingSlot[],
      routes: structuredClone(s.routes) as SceneState['routes'],
      corridors: structuredClone(s.corridors) as SceneState['corridors'],
    }
    localStorage.setItem(backupKey(id), JSON.stringify(data))
  } catch {
    /* 存储不可用（隐私模式/配额）时不阻断编辑 */
  }
}
function readBackup(id: string): DraftBackup | null {
  try {
    const raw = localStorage.getItem(backupKey(id))
    return raw ? (JSON.parse(raw) as DraftBackup) : null
  } catch {
    return null
  }
}
function restoreBackup(): void {
  const b = backupOffer.value
  if (!b || !editor.value) return
  const s = editor.value.scene
  if (
    act(() =>
      editor.value!.replaceContent({
        scene_id: s.scene_id,
        nav_map: { ...s.nav_map, image_sha256: b.nav_image_sha256 },
        points: b.points,
        parking_slots: b.parking_slots,
        routes: b.routes,
        corridors: b.corridors,
      }),
    )
  )
    error.value = `已恢复本地未保存修改（${new Date(b.saved_at).toLocaleString()}）；请确认后保存草稿`
  backupOffer.value = null
}
function discardBackup(): void {
  if (sceneId.value) localStorage.removeItem(backupKey(sceneId.value))
  backupOffer.value = null
}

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
  RETURN_HOME_POINT_AMBIGUOUS: '返航点不唯一',
  POINT_OUTSIDE_NAV_MAP: '点位超出导航地图范围',
  POINT_SLOT_REF_MISSING: '点位引用的车位不存在',
  ROUTE_TOO_SHORT: '路线点数不足',
  ROUTE_POINT_REF_MISSING: '路线引用了不存在的点位',
  ROUTE_FINAL_WAYPOINT_NOT_STOP: '路线末点必须停靠',
  ROUTE_REPEATED_ADJACENT_POINT: '路线相邻航点重复',
  ROUTE_CORRIDOR_REF_MISSING: '路线引用了不存在的走廊',
  ROUTE_ARRIVALS_MISALIGNED: '停靠属性与航点不对齐',
  CORRIDOR_TOO_SHORT: '走廊中心线点数不足',
  CORRIDOR_DUPLICATE_VERTEX: '走廊中心线相邻点重合',
  CORRIDOR_WIDTH_OUT_OF_RANGE: '走廊宽度超出范围',
  POLYGON_SELF_INTERSECTION: '车位多边形自交',
  POLYGON_DUPLICATE_VERTEX: '车位多边形顶点重复',
  POLYGON_ZERO_AREA: '车位面积为零',
  POLYGON_TOO_FEW_VERTICES: '车位顶点不足',
  GRID_CENTER_OCCUPIED: '点位中心为占用栅格',
  GRID_CENTER_OUTSIDE: '点位中心在地图外',
  GRID_CENTER_UNKNOWN: '点位中心为未知栅格',
  GRID_CHECK_MISSING: '点位栅格未检查',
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
  const q = pointQuery.value.trim().toLowerCase()
  return (['INSPECTION', 'FIRE_OPERATION', 'RETURN_HOME', 'WAITING', 'TRANSIT'] as PointKind[]).map(
    (kind) => ({
      kind,
      label: kindLabel[kind],
      items: s ? s.points.filter((p) => p.kind === kind && (!q || p.code.toLowerCase().includes(q))) : [],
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
  if (!panZoomUnlocked.value) return
  const at = svgXY(e)
  pan = { x: at.x, y: at.y, moved: false }
}
function zoomBy(factor: number, at?: Point): void {
  if (!panZoomUnlocked.value) return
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
let pendingFitBusiness = false
function fitBusinessBounds(): void {
  if (!editor.value || !grid.value) {
    adapter.reset()
    triggerRef(editor)
    return
  }
  const pts: XY[] = []
  for (const s of editor.value.scene.parking_slots) {
    for (const v of s.polygon) {
      if (Number.isFinite(v.x) && Number.isFinite(v.y)) pts.push(v)
    }
  }
  for (const p of editor.value.scene.points) {
    if (Number.isFinite(p.pose.x) && Number.isFinite(p.pose.y)) pts.push(p.pose)
  }
  if (!pts.length) {
    adapter.reset()
    triggerRef(editor)
    return
  }
  adapter.reset()
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const p of pts) {
    if (p.x < minX) minX = p.x
    if (p.x > maxX) maxX = p.x
    if (p.y < minY) minY = p.y
    if (p.y > maxY) maxY = p.y
  }
  const padM = 9
  const corners = [
    { x: minX - padM, y: minY - padM },
    { x: maxX + padM, y: minY - padM },
    { x: maxX + padM, y: maxY + padM },
    { x: minX - padM, y: maxY + padM },
  ].map((w) => adapter.worldToScreen(w))
  const sMinX = Math.min(...corners.map((c) => c.x))
  const sMaxX = Math.max(...corners.map((c) => c.x))
  const sMinY = Math.min(...corners.map((c) => c.y))
  const sMaxY = Math.max(...corners.map((c) => c.y))
  const boxW = Math.max(1, sMaxX - sMinX)
  const boxH = Math.max(1, sMaxY - sMinY)
  const zoomCandidate = Math.min((vp.width * 0.94) / boxW, (vp.height * 0.92) / boxH)
  if (Number.isFinite(zoomCandidate) && zoomCandidate > 0) {
    adapter.setZoom(Math.min(6, Math.max(0.5, zoomCandidate)))
  }
  adapter.centerOn({ x: (minX + maxX) / 2, y: (minY + maxY) / 2 })
  triggerRef(editor)
}
function onWheel(e: WheelEvent): void {
  if (!panZoomUnlocked.value) return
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
// ---------------------------------------------------------------- B2 车位文件与编号
const slotImportInput = ref<HTMLInputElement | null>(null)
const slotImportResult = ref<SlotImportValidation | null>(null)
const renumberOpen = ref(false)
const renumberZone = ref('A')
const renumberDir = ref(0)
const renumberProposal = ref<RenumberProposal | null>(null)

async function onSlotImportFile(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !editor.value) return
  try {
    const text = await file.text()
    slotImportResult.value = validateSlotsImportFull(editor.value.scene, text, grid.value ?? undefined)
  } catch {
    slotImportResult.value = {
      ok: false,
      envelope: null,
      issues: [{ code: 'SLOT_FILE_READ_FAILED', ref: file.name, level: 'error' }],
    }
  }
}
function confirmSlotImport(): void {
  const r = slotImportResult.value
  if (!r?.ok || !r.envelope || !editor.value) return
  act(() => {
    applySlotsImport(editor.value!, r.envelope!)
  })
  slotImportResult.value = null
}
function exportSlotsFile(): void {
  if (!editor.value) return
  const env = exportSlotsEnvelope(editor.value.scene)
  const blob = new Blob([JSON.stringify(env, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `slots-${env.map_identity.map_code}-v${env.scene_version}.json`
  a.click()
  URL.revokeObjectURL(url)
}
function proposeRenumberNow(): void {
  if (!editor.value) return
  try {
    renumberProposal.value = proposeRenumber(
      editor.value.scene.parking_slots,
      renumberZone.value.trim() || 'A',
      Number(renumberDir.value) || 0,
    )
    error.value = ''
  } catch (err) {
    renumberProposal.value = null
    error.value = `操作被拒绝：${(err as Error).message}`
  }
}
function confirmRenumber(): void {
  const p = renumberProposal.value
  if (!p || !editor.value) return
  act(() => {
    editor.value!.applyRenumber(p)
  })
  renumberProposal.value = null
  renumberOpen.value = false
}
function cancelRenumber(): void {
  renumberProposal.value = null
  renumberOpen.value = false
}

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
  corridorTool.value = false
  corridorDraft.value = []
  routeBuild.value = null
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
  // WEB-FIRST G1：走廊中心线绘制——单击加点，双击完成
  if (corridorTool.value) {
    const w = eventWorld(e)
    const now = Date.now()
    if (corridorDraft.value.length && now - lastCorridorClick < 400) {
      finishCorridor()
      return
    }
    lastCorridorClick = now
    corridorDraft.value = [...corridorDraft.value, { x: round(w.x), y: round(w.y) }]
    return
  }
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
  publishReport.value = editor.value
    ? buildPublishChecks(
        editor.value.scene,
        issues.value,
        // 服务器栅格检查只对应「已保存」的版本：有未保存修改时不复用旧结果
        sceneId.value && !editor.value.dirty && Object.keys(checks.value).length ? checks.value : null,
      )
    : null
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
  // WEB-FIRST G1：导入站点必须显式选择（多站点环境绝不默认 sites[0]）
  if (!sites.value.length) await loadSites()
  const siteId = importSiteId.value
  if (!siteId || !sites.value.some((s) => s.id === siteId)) {
    error.value = '导入被拒绝：SITE_REQUIRED · 请先在「导入站点」中明确选择目标站点'
    ;(e.target as HTMLInputElement).value = ''
    return
  }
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
    const created = await importScene(
      siteId,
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
  showSiteVisualOverlay.value = s.nav_map.width_px === 3228 && s.nav_map.height_px === 2912
  sceneId.value = s.scene_id
  selectedId.value = null
  pendingFitBusiness = true
  fitBusinessBounds()
  applyRouteQueryIntent()
  void refreshChecks()
  // 本地未保存备份：仅当备份基于当前服务器 revision 且地图身份一致时才提供恢复
  const b = readBackup(s.scene_id)
  if (
    b &&
    s.status === 'DRAFT' &&
    b.base_revision === s.revision &&
    b.nav_image_sha256 === s.nav_map.image_sha256
  ) {
    backupOffer.value = b
  } else {
    backupOffer.value = null
    if (b) localStorage.removeItem(backupKey(s.scene_id))
  }
}

async function save(): Promise<void> {
  if (!editor.value || !sceneId.value) return
  saving.value = true
  try {
    const saved = await saveScene(sceneId.value, serverRevision.value, editor.value.scene)
    serverRevision.value = saved.revision
    editor.value.markSaved()
    localStorage.removeItem(backupKey(sceneId.value))
    publishReport.value = null
    void refreshChecks()
    digest.value = saved.scene_digest ?? null
    error.value = ''
    triggerRef(editor)
  } catch (err) {
    const code = apiErrorCode(err)
    // 保存失败不丢修改：编辑器状态原样保留 + 本地备份（刷新后可恢复）
    writeBackup()
    error.value =
      code === 'REVISION_CONFLICT'
        ? '保存被拒绝：REVISION_CONFLICT · 场景已被他人修改，本地修改未覆盖服务器（已在本机保留备份）；请重新加载后再编辑'
        : `保存被拒绝：${code || (err as Error).message}（本地修改仍保留，可重试保存）`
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
  selectedPointIds.value = []
  selectedSlotId.value = null
  selectedCorridorId.value = null
  selectedRouteId.value = null
  routeDeleteId.value = null
  publishReport.value = null
  cancelSlotTool()
  corridorTool.value = false
  corridorDraft.value = []
  routeBuild.value = null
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
async function publishToHome(): Promise<void> {
  if (!editor.value || !sceneId.value) return
  if (editor.value.scene.status !== 'DRAFT') {
    await bindConsole()
    return
  }
  let addedDefaultHome = false
  const homeCount = editor.value.scene.points.filter((p) => p.kind === 'RETURN_HOME').length
  if (homeCount === 0) {
    const firstRegistered = R002_REGISTERED_52_SLOTS[0]
    let homePose = firstRegistered
      ? makePose(round(firstRegistered.front_x), round(firstRegistered.front_y), round(firstRegistered.front_yaw))
      : makePose(0, 0, 0)
    if (grid.value && !grid.value.contains({ x: homePose.x, y: homePose.y })) {
      const center = grid.value.pixelToWorld(grid.value.widthPx / 2, grid.value.heightPx / 2)
      homePose = makePose(round(center.x), round(center.y), 0)
    }
    const ok = act(() => {
      editor.value!.addPoint({
        kind: 'RETURN_HOME',
        code: nextFreePointCode('RETURN_HOME'),
        pose: homePose,
        taught_from: 'MAP_CLICK',
      })
    })
    if (!ok) return
    addedDefaultHome = true
  } else if (homeCount > 1) {
    error.value = '发布被拒绝：当前存在多个返航点（RETURN_HOME），请仅保留 1 个返航点后再发布'
    return
  }
  if (editor.value.dirty) {
    await save()
    if (editor.value.dirty) return
  }
  if (!editor.value.scene.nav_map.map_checksum) {
    const digestHex = editor.value.scene.nav_map.image_sha256?.trim()
    if (!digestHex) {
      error.value = '发布被拒绝：当前底图缺少 SHA256 摘要，请先在左侧手工登记导航地图校验和'
      return
    }
    checksumInput.value = digestHex
    await saveChecksum()
    if (!editor.value.scene.nav_map.map_checksum) return
  }
  busy.value = true
  try {
    const published = await publishScene(sceneId.value, serverRevision.value)
    applyServer(published)
    const targetVehicle =
      consoleVehicle.value.trim() ||
      monitor.robot?.vehicle_id ||
      monitor.snapshot.robots.find((r) => r.vehicle_id === 'firebot-vehicle-02')?.vehicle_id ||
      monitor.snapshot.robots[0]?.vehicle_id ||
      'firebot-vehicle-02'
    consoleVehicle.value = targetVehicle
    let bindNote = ''
    try {
      const v = await bindConsoleScene(sceneId.value, targetVehicle)
      const label: Record<string, string> = {
        LOADED: '车端已加载确认',
        BOUND_PUBLISHED: '已发布 · 已设为首页展示',
        BOUND_DRAFT_PREVIEW: '草稿预览',
        BOUND_ARCHIVED: '已归档',
        NONE: '未绑定',
      }
      consoleState.value = `${v.vehicle_id} 首页：${label[v.mode] ?? v.mode} · 地图身份 ${v.map_identity.state}`
      bindNote = `并已绑定至 ${v.vehicle_id} 首页展示`
    } catch (bindErr) {
      bindNote = `（版本已发布，自动绑定 ${targetVehicle} 失败：${apiErrorText(bindErr)}，可在左侧“首页显示”手动绑定）`
    }
    const homeNote = addedDefaultHome ? '（已自动补齐默认返航点 HOME-01）' : ''
    error.value = `已发布版本${homeNote}${bindNote}，点击右上角「前往监控执行 →」即可查看首页效果`
    trackUiClick('EDITOR_PUBLISH_TO_HOME', { target: targetVehicle })
  } catch (err) {
    error.value = `发布被拒绝：${apiErrorText(err)}`
  } finally {
    busy.value = false
    triggerRef(editor)
  }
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

const parkingRowOpen = ref(false)
const rowSpec = reactive({
  prefix: '',
  startIndex: 1,
  count: 4,
  startX: 2.0,
  startY: 2.0,
  slotWidthM: 2.5,
  slotLengthM: 5.0,
  gapM: 0.2,
  yawRad: 0.0,
  autoCreatePoint: true,
})

function applyParkingRow(): void {
  if (!editor.value) return
  const pitch = Math.max(0.2, rowSpec.slotWidthM + rowSpec.gapM)
  const dx = Math.cos(rowSpec.yawRad) * pitch * Math.max(1, rowSpec.count)
  const dy = Math.sin(rowSpec.yawRad) * pitch * Math.max(1, rowSpec.count)
  const preview = previewParkingRow(
    {
      start: { x: rowSpec.startX, y: rowSpec.startY },
      end: { x: rowSpec.startX + dx, y: rowSpec.startY + dy },
      width_m: rowSpec.slotWidthM,
      depth_m: rowSpec.slotLengthM,
      pitch_m: pitch,
      count: rowSpec.count,
      side: 1,
      prefix: rowSpec.prefix,
      start_number: rowSpec.startIndex,
      pad_width: 2,
    },
    editor.value.scene.parking_slots,
  )
  if (!preview.ok || preview.slots.length === 0) {
    error.value = preview.errors[0]?.message || '整排车位参数校验未通过'
    return
  }
  act(() => {
    const addedIds = editor.value!.applyParkingRowBatch(preview.slots)
    if (rowSpec.autoCreatePoint) {
      const offset = rowSpec.slotLengthM / 2 + 1.8
      for (const s of preview.slots) {
        const px = round(s.center.x + Math.cos(s.center.yaw) * offset)
        const py = round(s.center.y + Math.sin(s.center.yaw) * offset)
        editor.value!.addPoint({
          kind: 'INSPECTION',
          code: nextFreeCodeFor(
            editor.value!.scene.points.map((p) => p.code),
            `INSP-${s.code}`,
          ),
          pose: makePose(px, py, s.center.yaw),
          parking_slot_code: s.code,
          taught_from: 'MAP_CLICK',
        })
      }
    }
    if (addedIds.length > 0) {
      selectedSlotId.value = addedIds[0]
      selectedId.value = null
    }
  })
  parkingRowOpen.value = false
  trackUiClick('EDITOR_APPLY_PARKING_ROW', { target: `${rowSpec.prefix}x${rowSpec.count}` })
}

const r002SlotByCode = new Map(R002_REGISTERED_52_SLOTS.map((s) => [s.code, s]))

function importR002RegisteredSlots(): void {
  if (!editor.value) return
  if (editor.value.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 请先点击「复制为新草稿」再导入车位'
    return
  }
  const existingCodes = new Set(editor.value.scene.parking_slots.map((s) => formatSlotLabel(s.code)))
  const toImport = R002_REGISTERED_52_SLOTS.filter((s) => !existingCodes.has(formatSlotLabel(s.code))).map((s) => ({
    slot_id: newSceneId(),
    code: s.code,
    polygon: s.polygon.map((v) => ({ x: v.x, y: v.y })),
    center: makePose(s.center_x, s.center_y, s.center_yaw),
    enabled: s.enabled,
  }))
  if (!toImport.length) {
    error.value = 'R002 标准 52 车位 (01~52) 已全部存在于当前草稿中'
    return
  }
  if (
    act(() => {
      const ids = editor.value!.applyParkingRowBatch(toImport)
      if (ids.length) {
        selectedSlotId.value = ids[0]
        selectedId.value = null
      }
    })
  ) {
    fitBusinessBounds()
    error.value = `已一键导入 ${toImport.length} 个 R002 已配准车位 (01~52)，单步可撤销`
    trackUiClick('EDITOR_IMPORT_R002_52_SLOTS', { target: String(toImport.length) })
  }
}

function generatePatrolFromSlots(): void {
  if (!editor.value) return
  if (editor.value.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 请先复制为新草稿再生成巡检点与路线'
    return
  }
  const enabledSlots = editor.value.scene.parking_slots.filter((s) => s.enabled !== false)
  if (enabledSlots.length < 2) {
    error.value = '至少需要 2 个已启用车位才能自动生成沿车位巡检路线'
    return
  }
  let createdPoints = 0
  let routeCode = ''
  if (
    act(() => {
      const pointIds: string[] = []
      for (const slot of enabledSlots) {
        const existing = editor.value!.scene.points.find(
          (p) => p.kind === 'INSPECTION' && p.parking_slot_code === slot.code,
        )
        if (existing) {
          pointIds.push(existing.point_id)
          continue
        }
        const registered = r002SlotByCode.get(slot.code) ?? r002SlotByCode.get(formatSlotLabel(slot.code))
        const pose = registered
          ? makePose(registered.front_x, registered.front_y, registered.front_yaw)
          : makePose(
              round(slot.center.x + Math.cos(slot.center.yaw) * 3.6),
              round(slot.center.y + Math.sin(slot.center.yaw) * 3.6),
              slot.center.yaw,
            )
        const preferred = `INSP-${slot.code.replace(/[^A-Za-z0-9_.-]/g, '')}`
        const usedCodes = new Set(editor.value!.scene.points.map((p) => p.code))
        const code = usedCodes.has(preferred)
          ? nextFreeCodeFor(
              editor.value!.scene.points.map((p) => p.code),
              'INSP',
            )
          : preferred
        const pid = editor.value!.addPoint({
          kind: 'INSPECTION',
          code,
          pose,
          parking_slot_code: slot.code,
          taught_from: 'MAP_CLICK',
        })
        pointIds.push(pid)
        createdPoints += 1
      }
      routeCode = nextFreeCodeFor(
        editor.value!.scene.routes.map((r) => r.code),
        'PATROL-SLOTS',
      )
      selectedRouteId.value = editor.value!.addRoute(routeCode, pointIds)
    })
  ) {
    error.value = `已沿 ${enabledSlots.length} 个车位生成巡检路线 ${routeCode}（新增 ${createdPoints} 个车位巡检点），保存并发布后即可在监控页一键巡检`
    trackUiClick('EDITOR_GENERATE_SLOT_PATROL', { target: `${routeCode}:${enabledSlots.length}` })
  }
}

const linkedRobot = computed(() => {
  const id = linkedVehicleId.value.trim()
  if (id) {
    const found = monitor.snapshot.robots.find((r) => r.vehicle_id === id)
    if (found) return found
  }
  return monitor.robot ?? monitor.snapshot.robots[0]
})

const liveRobotMarker = computed(() => {
  const r = linkedRobot.value
  if (
    !r ||
    !editor.value ||
    typeof r.x !== 'number' ||
    typeof r.y !== 'number' ||
    !Number.isFinite(r.x) ||
    !Number.isFinite(r.y)
  )
    return null
  const p = scr({ x: r.x, y: r.y })
  const yaw = typeof r.theta === 'number' && Number.isFinite(r.theta) ? r.theta : 0
  const ahead = scr({ x: r.x + Math.cos(yaw), y: r.y + Math.sin(yaw) })
  const rotDeg = (Math.atan2(ahead.y - p.y, ahead.x - p.x) * 180) / Math.PI + 90
  return { sx: p.x, sy: p.y, rotDeg, vehicleId: r.vehicle_id }
})

watch(
  () => monitor.snapshot.robots,
  (robots) => {
    if (!robots.length) return
    const preferred =
      monitor.robot?.vehicle_id ??
      robots.find((r) => r.vehicle_id === 'firebot-vehicle-02')?.vehicle_id ??
      robots[0].vehicle_id
    if (!robots.some((r) => r.vehicle_id === consoleVehicle.value)) {
      consoleVehicle.value = preferred
    }
    if (!robots.some((r) => r.vehicle_id === linkedVehicleId.value)) {
      linkedVehicleId.value = preferred
    }
  },
  { immediate: true },
)

watch(linkedVehicleId, (next) => {
  const trimmed = next.trim()
  if (trimmed) {
    teachVehicle.value = trimmed
    consoleVehicle.value = trimmed
  }
})

function focusRobotOnCanvas(pose: { x: number; y: number; yaw: number }): void {
  if (!editor.value) return
  adapter.centerOn({ x: pose.x, y: pose.y })
  triggerRef(editor)
}

function recordPointFromLivePose(payload: {
  kind: PointKind
  x: number
  y: number
  yaw: number
  vehicleId: string
}): void {
  if (!editor.value) return
  if (editor.value.scene.status !== 'DRAFT') {
    error.value = '操作被拒绝：SCENE_NOT_DRAFT: 请先复制为新草稿再以车辆位姿采点'
    return
  }
  let createdCode = ''
  if (
    act(() => {
      createdCode = nextFreePointCode(payload.kind)
      const id = editor.value!.addPoint({
        kind: payload.kind,
        code: createdCode,
        pose: makePose(round(payload.x), round(payload.y), round(payload.yaw)),
        taught_from: 'VEHICLE_POSE',
      })
      selectedId.value = id
      selectedSlotId.value = null
      selectedCorridorId.value = null
    })
  ) {
    error.value = `已按车辆 ${payload.vehicleId} 当前实时位姿 (${payload.x.toFixed(2)}, ${payload.y.toFixed(2)}) 创建${kindLabel[payload.kind]} ${createdCode}（可撤销）`
  }
}

async function checkTeachForVehicle(vehicleId: string): Promise<void> {
  teachVehicle.value = vehicleId
  await checkTeach()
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
    corridorTool.value = false
    corridorDraft.value = []
    routeBuild.value = null
    routeDeleteId.value = null
    return
  }
  const tag = (e.target as HTMLElement)?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z')
    act(() => (e.shiftKey ? editor.value!.redo() : editor.value!.undo()))
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') act(() => editor.value!.redo())
  if (e.key === 'Enter' && slotTool.value === 'poly') finishPolySlot()
  if (e.key === 'Enter' && corridorTool.value) finishCorridor()
  if ((e.key === 'Delete' || e.key === 'Backspace') && editor.value.scene.status === 'DRAFT') {
    if (selectedId.value) {
      const id = selectedId.value
      act(() => {
        editor.value!.deletePoint(id)
        selectedId.value = null
      })
    } else if (selectedSlotId.value) {
      const id = selectedSlotId.value
      act(() => {
        editor.value!.deleteSlot(id)
        selectedSlotId.value = null
      })
    } else if (selectedCorridorId.value) {
      const id = selectedCorridorId.value
      act(() => {
        editor.value!.deleteCorridor(id)
        selectedCorridorId.value = null
      })
    }
  }
}

watch([selectedId, selectedSlotId], ([p, s]) => {
  if (p || s) selectedCorridorId.value = null
})
watch(editor, () => writeBackup(), { flush: 'post' })

// W1 §5.2: leaving with an unsaved draft asks the browser to confirm (never a silent discard)
function beforeUnload(e: BeforeUnloadEvent): void {
  if (editor.value?.dirty) {
    writeBackup()
    e.preventDefault()
    e.returnValue = ''
  }
}
// WEB-FIRST G1：应用内路由离开同样确认（beforeunload 只覆盖刷新/关闭标签页）
onBeforeRouteLeave(() => {
  if (!editor.value?.dirty) return true
  writeBackup()
  return window.confirm('场景草稿有未保存修改（已在本机保留备份）。确定离开编辑器吗？')
})

function focusSlotInViewport(slot: ParkingSlot): void {
  if (!grid.value || !slot.polygon.length) return
  adapter.reset()
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const p of slot.polygon) {
    if (p.x < minX) minX = p.x
    if (p.x > maxX) maxX = p.x
    if (p.y < minY) minY = p.y
    if (p.y > maxY) maxY = p.y
  }
  const topLeft = adapter.worldToScreen({ x: minX, y: maxY })
  const bottomRight = adapter.worldToScreen({ x: maxX, y: minY })
  const boxW = Math.max(1, Math.abs(bottomRight.x - topLeft.x))
  const boxH = Math.max(1, Math.abs(bottomRight.y - topLeft.y))
  const targetRatio = 0.4
  const zoomCandidate = Math.min((vp.width * targetRatio) / boxW, (vp.height * targetRatio) / boxH)
  if (Number.isFinite(zoomCandidate) && zoomCandidate > 0) {
    adapter.setZoom(Math.min(4, Math.max(1, zoomCandidate)))
  }
  adapter.centerOn({ x: (minX + maxX) / 2, y: (minY + maxY) / 2 })
  triggerRef(editor)
}

let pendingFocusSlotId: string | null = null

function applyRouteQueryIntent(): void {
  if (!editor.value) return
  const qSlotId = typeof route.query.slot_id === 'string' ? route.query.slot_id.trim() : ''
  const qMode = typeof route.query.mode === 'string' ? route.query.mode.trim() : ''
  if (qSlotId) {
    const target = editor.value.scene.parking_slots.find((s) => s.slot_id === qSlotId)
    if (target) {
      selectedSlotId.value = target.slot_id
      selectedId.value = null
      selectedCorridorId.value = null
      selectedRouteId.value = null
      pendingFocusSlotId = target.slot_id
      focusSlotInViewport(target)
      error.value = ''
    } else {
      selectedSlotId.value = null
      pendingFocusSlotId = null
      error.value = '该车位不属于当前场景或已删除'
    }
    return
  }
  pendingFocusSlotId = null
  if (qMode === 'parking') {
    if (editor.value.scene.status === 'DRAFT') {
      clearTools()
      slotTool.value = 'rect'
      selectedId.value = null
      selectedCorridorId.value = null
      selectedRouteId.value = null
      error.value = ''
    } else {
      cancelSlotTool()
      error.value = '当前为发布/归档只读版本，不可直接新增车位；请先点击“复制为新草稿”'
    }
  }
}

watch(
  () => [route.query.scene, route.query.slot_id, route.query.mode],
  ([nextScene, nextSlotId, nextMode], [prevScene, prevSlotId, prevMode]) => {
    const id = typeof nextScene === 'string' ? nextScene.trim() : ''
    if (id && id !== sceneId.value && nextScene !== prevScene) {
      openServerScene(id).catch((err) => {
        error.value = `加载场景失败：${apiErrorText(err)}`
      })
      return
    }
    if (editor.value && (nextSlotId !== prevSlotId || nextMode !== prevMode)) {
      applyRouteQueryIntent()
    }
  },
)

onMounted(() => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('beforeunload', beforeUnload)
  void loadSites()
  if (!monitor.snapshot.robots.length) {
    void monitor.start().catch(() => {})
  }
  const id = typeof route.query.scene === 'string' ? route.query.scene : ''
  loadSceneList().catch(() => (scenes.value = []))
  if (id) {
    openServerScene(id).catch((err) => {
      error.value = `加载场景失败：${apiErrorText(err)}`
    })
  }
  observer = new ResizeObserver(([entry]) => {
    vp.width = Math.max(320, Math.floor(entry.contentRect.width))
    vp.height = Math.max(320, Math.floor(entry.contentRect.height))
    adapter.setViewport({ ...vp })
    if (pendingFocusSlotId && editor.value) {
      const target = editor.value.scene.parking_slots.find((s) => s.slot_id === pendingFocusSlotId)
      pendingFocusSlotId = null
      pendingFitBusiness = false
      if (target) focusSlotInViewport(target)
    } else if (pendingFitBusiness && editor.value) {
      pendingFitBusiness = false
      fitBusinessBounds()
    }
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
.se-search {
  width: 100%;
  margin-bottom: 6px;
  padding: 5px 8px;
  border: 1px solid var(--yd-border);
  border-radius: 6px;
  font: 500 12px var(--yd-mono);
  color: var(--yd-text-2);
  background: #fff;
}
.se-search:focus-visible {
  outline: 2px solid var(--yd-primary-soft, #cfe3ff);
}
.se-hidden-file {
  display: none;
}
.se-slot-import-panel {
  position: fixed;
  left: 50%;
  top: 96px;
  transform: translateX(-50%);
  z-index: 40;
  width: min(560px, calc(100vw - 48px));
  padding: 12px;
  background: #fff;
  border: 1px solid var(--yd-border-strong, #c9d4e3);
  border-radius: 8px;
  box-shadow: var(--yd-shadow-md, 0 6px 18px rgba(0, 0, 0, 0.16));
}
.se-slot-import-panel .se-meta {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  margin-right: 12px;
}
.se-zone-input {
  width: 90px;
  padding: 3px 6px;
  border: 1px solid var(--yd-border);
  border-radius: 4px;
}
.se-import-issues {
  margin: 8px 0;
  padding: 0;
  list-style: none;
  max-height: 200px;
  overflow: auto;
  font: 500 12px var(--yd-mono);
}
.se-import-issues li.level-error {
  color: #b42323;
}
.se-import-issues li.level-warning {
  color: #9a5a00;
}
.se-import-actions {
  display: flex;
  gap: 8px;
}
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
  grid-template-columns: 260px minmax(0, 1fr) 280px;
  gap: 12px;
}
.se-body.with-teach-drawer {
  grid-template-columns: 250px minmax(0, 1fr) 250px 356px;
}
.se-btn-primary {
  background: #eff6ff !important;
  border-color: #3b82f6 !important;
  color: #1d4ed8 !important;
  font-weight: 600;
}
.se-btn-primary.active {
  background: #1d4ed8 !important;
  color: #ffffff !important;
}
.se-btn-success {
  background: #ecfdf5 !important;
  border-color: #10b981 !important;
  color: #047857 !important;
  font-weight: 600;
}
.se-workflow-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 10px;
  overflow-x: auto;
}
.wf-step {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 10px;
  border-radius: 8px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  white-space: nowrap;
}
.wf-step.done {
  border-color: #86efac;
  background: #f0fdf4;
}
.wf-num {
  width: 22px;
  height: 22px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 700;
  background: #e2e8f0;
  color: #334155;
}
.wf-step.done .wf-num {
  background: #16a34a;
  color: #ffffff;
}
.wf-text {
  display: flex;
  flex-direction: column;
  line-height: 1.2;
}
.wf-text strong {
  font-size: 12px;
  color: #0f172a;
}
.wf-text small {
  font-size: 11px;
  color: #64748b;
}
.wf-arrow {
  color: #94a3b8;
  font-weight: 700;
}
.wf-action {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #1e293b;
  border-radius: 6px;
  padding: 3px 8px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.wf-action:hover:not(:disabled) {
  border-color: #2563eb;
  color: #1d4ed8;
  background: #eff6ff;
}
.wf-action.primary {
  background: #1d4ed8;
  border-color: #1d4ed8;
  color: #ffffff;
}
.wf-action.primary:hover:not(:disabled) {
  background: #1e40af;
  color: #ffffff;
}
.wf-action:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.se-live-robot {
  pointer-events: none;
}
.se-robot-halo {
  fill: rgba(37, 99, 235, 0.14);
  stroke: #2563eb;
  stroke-width: 1.5;
  stroke-dasharray: 4 3;
}
.se-robot-tag {
  font-size: 11px;
  font-weight: 700;
  fill: #1d4ed8;
  paint-order: stroke;
  stroke: #ffffff;
  stroke-width: 3px;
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
.se-batch-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: 8px;
}
.se-mini-btn {
  padding: 3px 7px;
  font-size: 11px;
  font-weight: 600;
  border: 1px solid var(--yd-border-strong);
  border-radius: var(--yd-radius-sm);
  background: var(--yd-surface);
  color: var(--yd-text);
  cursor: pointer;
}
.se-mini-btn.danger {
  color: #b42323;
  border-color: #f4b6b6;
  background: #fff5f5;
}
.se-mini-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.se-item-row {
  display: flex;
  align-items: center;
  gap: 4px;
}
.se-item-row .se-item {
  flex: 1;
  min-width: 0;
}
.se-point-check {
  width: 14px;
  height: 14px;
  margin: 0 2px;
  accent-color: var(--yd-primary);
  cursor: pointer;
  flex-shrink: 0;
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
  left: 10px;
  top: 10px;
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 4px;
  /* 工具条限制在画布宽度内换行（窄视口不再溢出覆盖左侧资产树）；空隙不拦截画布平移 */
  pointer-events: none;
}
.se-tools button {
  pointer-events: auto;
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
  cursor: default;
}
.se-canvas svg.is-move-unlocked {
  cursor: grab;
}
.se-canvas svg.is-drawing {
  cursor: crosshair;
}
.se-tools button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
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
.se-tools-line button.danger {
  color: #b42323;
  border-color: #f4b6b6;
  background: #fff5f5;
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
  /* 编号 | X | Y | 插入 | 删除：数值列可收缩（minmax 0），按钮列固定，不撑破检查器宽度 */
  grid-template-columns: 26px minmax(0, 1fr) minmax(0, 1fr) repeat(2, 22px);
  gap: 4px;
  align-items: center;
}
.se-slot-vertex-row button {
  min-width: 0;
  padding: 0;
}
.se-slot-vertex-row input {
  min-width: 0;
  width: 100%;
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
/* WEB-FIRST G1：图层面板 / 走廊 / 路线高亮 / 二次确认 / 分级检查 / 版本比较 */
.se-site select {
  margin-left: 4px;
  max-width: 200px;
}
.se-layer-panel {
  position: absolute;
  right: 10px;
  top: 44px;
  z-index: 3;
  display: grid;
  gap: 6px;
  width: 280px;
  padding: 10px;
  border: 1px solid var(--yd-border-strong);
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.97);
  box-shadow: 0 6px 18px rgba(15, 30, 60, 0.12);
}
.se-layer-panel label {
  display: flex;
  align-items: center;
  gap: 6px;
}
.se-layer-identity {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 8px;
  margin: 4px 0 0;
  font-size: 11px;
  color: var(--yd-text-muted, #5b6b82);
}
.se-layer-identity dd {
  margin: 0;
  word-break: break-all;
}
.se-corridor {
  fill: rgba(0, 150, 110, 0.12);
  stroke: rgba(0, 120, 90, 0.7);
  stroke-width: 1.5;
  cursor: pointer;
}
.se-corridor-g.selected .se-corridor {
  fill: rgba(0, 150, 110, 0.26);
  stroke-width: 2.5;
}
.se-corridor-center {
  fill: none;
  stroke: #00785a;
  stroke-width: 1.5;
  stroke-dasharray: 3 3;
  pointer-events: none;
}
.se-corridor-center.draft {
  stroke: #b77900;
  stroke-width: 2.5;
}
.se-route-selected .se-route {
  stroke: #b77900;
  stroke-width: 4;
  stroke-dasharray: none;
}
.se-point.in-route-build circle {
  stroke: #b77900;
  stroke-width: 3;
}
.se-confirm {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  width: 100%;
  margin: 4px 0;
  padding: 6px 8px;
  border: 1px solid #d64545;
  border-radius: 6px;
  background: #fff4f4;
  font-size: 12px;
}
.danger-link {
  color: #c62828;
}
.se-route-build {
  padding: 6px 8px;
  border: 1px dashed var(--yd-border-strong);
  border-radius: 6px;
}
.se-level {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 2px 8px;
  margin: 4px 0;
  padding: 4px 6px;
  border-left: 3px solid #9aa7ba;
  background: #f7f9fc;
}
.se-level small {
  grid-column: 1 / -1;
  color: var(--yd-text-muted, #5b6b82);
}
.se-level-status {
  font-family: var(--yd-font-mono, monospace);
  font-size: 12px;
}
.se-level[data-status='PASS'] {
  border-left-color: #2e9d57;
}
.se-level[data-status='WARN'] {
  border-left-color: #c98a00;
}
.se-level[data-status='FAIL'] {
  border-left-color: #d64545;
}
.se-level[data-status='NOT_VERIFIED'],
.se-level[data-status='NOT_RUN'] {
  border-left-color: #7d8aa0;
  background: #f2f4f8;
}
.se-compare {
  padding: 10px 12px;
  border: 1px solid var(--yd-border-strong);
  border-radius: 8px;
  background: #fff;
  max-height: 38vh;
  overflow: auto;
}
.se-compare-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.se-compare-head h2 {
  margin: 0;
  font-size: 16px;
}
.se-diff-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.se-diff-grid h3 {
  margin: 6px 0;
  font-size: 13px;
}
.se-diff-list {
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 12px;
}
.se-diff-list li {
  margin: 2px 0;
  padding: 2px 6px;
  border-left: 3px solid #9aa7ba;
}
.se-diff-list li small {
  margin-left: 4px;
  color: var(--yd-text-muted, #5b6b82);
}
.se-diff-list li[data-kind='ADDED'] {
  border-left-color: #2e9d57;
  background: #f0faf3;
}
.se-diff-list li[data-kind='REMOVED'] {
  border-left-color: #d64545;
  background: #fff4f4;
  text-decoration: line-through;
}
.se-diff-list li[data-kind='MODIFIED'] {
  border-left-color: #c98a00;
  background: #fff9ec;
}
.se-mode-switcher {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  margin-bottom: 8px;
  background: #ffffff;
  border: 1px solid #dbe4f0;
  border-radius: 10px;
}
.se-mode-intro {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.se-mode-intro strong {
  font-size: 15px;
  color: #0f172a;
}
.se-mode-intro span {
  font-size: 12px;
  color: #64748b;
}
.se-mode-tabs {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.se-mode-tab {
  height: 31px;
  padding: 0 12px;
  border-radius: 7px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 12.5px;
  font-weight: 700;
  cursor: pointer;
}
.se-mode-tab.active {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}
.se-mode-link {
  height: 31px;
  padding: 0 10px;
  border-radius: 7px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 700;
  text-decoration: none;
  display: inline-flex;
  align-items: center;
}
</style>
