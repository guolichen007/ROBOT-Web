<script setup lang="ts">
/**
 * G2-E 任务时间线：task_id/type/status/phase/时间/失败原因，全部来自服务端任务快照
 * （Monitor snapshot + WS event store）。NEEDS_REVIEW 高亮且绝不视为成功；
 * 百分比只显示服务端真实 EXECUTING progress，缺失显示 —（不伪造）。
 */
import { computed } from 'vue'
import { TASK_STATUS_LABEL, TASK_TYPE_LABEL, taskIsSuccess, taskProgressText } from '@/lib/telemetry-view'
import type { Task } from '@/types'

const props = defineProps<{ tasks: Task[] }>()

const timeOf = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleTimeString('zh-CN', { hour12: false }) : '—'

const ordered = computed(() =>
  [...props.tasks].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at)).slice(0, 20),
)
</script>

<template>
  <details class="task-panel" data-testid="task-timeline">
    <summary class="task-title" data-testid="task-timeline-toggle">任务时间线</summary>
    <p v-if="!ordered.length" class="task-empty" data-testid="task-empty">暂无任务记录。</p>
    <table v-else class="task-table">
      <thead>
        <tr>
          <th>任务</th>
          <th>类型</th>
          <th>状态</th>
          <th>阶段</th>
          <th>进度</th>
          <th>开始</th>
          <th>完成</th>
          <th>失败原因</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="task in ordered" :key="task.id" :data-testid="`task-row-${task.task_code}`">
          <td class="task-code" :title="task.id">{{ task.task_code }}</td>
          <td>{{ TASK_TYPE_LABEL[task.type] ?? task.type }}</td>
          <td>
            <span
              class="task-status"
              :class="{
                'status-review': task.status === 'NEEDS_REVIEW',
                'status-success': taskIsSuccess(task.status),
                'status-failed': task.status === 'FAILED',
              }"
              :data-testid="`task-status-${task.task_code}`"
            >
              {{ TASK_STATUS_LABEL[task.status] ?? task.status }}
            </span>
          </td>
          <td>{{ task.phase }}</td>
          <td class="task-progress" :data-testid="`task-progress-${task.task_code}`">
            {{ taskProgressText(task) }}
          </td>
          <td>{{ timeOf(task.started_at) }}</td>
          <td>{{ timeOf(task.completed_at) }}</td>
          <td class="task-failure" :title="task.failure_message ?? ''">
            {{ task.failure_code ?? task.failure_message ?? '—' }}
          </td>
        </tr>
      </tbody>
    </table>
  </details>
</template>

<style scoped>
.task-panel {
  border: 1px solid #dfe6ef;
  border-radius: 8px;
  padding: 4px 12px;
  background: #ffffff;
  overflow-x: auto;
  min-width: 0;
  max-width: 100%;
}
.task-title {
  margin: 4px 0;
  font-size: 13px;
  color: #33415c;
  cursor: pointer;
  user-select: none;
  list-style-position: inside;
}
.task-empty {
  color: #6b7a90;
  font-size: 12px;
}
.task-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  table-layout: fixed;
}
.task-table th {
  text-align: left;
  color: #6b7a90;
  font-weight: 600;
  padding: 4px 8px;
  border-bottom: 1px solid #dfe6ef;
  overflow: hidden;
  text-overflow: ellipsis;
}
.task-table td {
  padding: 4px 8px;
  border-bottom: 1px solid #f0f3f7;
  color: #33415c;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.task-code {
  font-family: monospace;
}
.task-progress {
  font-variant-numeric: tabular-nums;
}
.task-failure {
  color: #b3261e;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.task-status {
  padding: 1px 8px;
  border-radius: 10px;
  background: #eef2f7;
  color: #33415c;
}
.status-review {
  background: #fff3e0;
  color: #b26a00;
  font-weight: 700;
}
.status-success {
  background: #e6f4ea;
  color: #1e7d32;
}
.status-failed {
  background: #fdecea;
  color: #b3261e;
}
</style>
