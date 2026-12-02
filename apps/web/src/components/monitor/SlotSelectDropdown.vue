<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronUpIcon } from 'tdesign-icons-vue-next'

/**
 * WEB-HMI-UI-01：目标车位向上弹出的 ARIA 列表框（listbox pattern）。
 *
 * - 菜单从选择框上方向上展开（fixed + bottom 锚定触发框顶部，天然向上增长）；
 * - Teleport 到 body 顶层弹层容器，避免父级 overflow 裁剪；
 * - 菜单高度不超过屏幕剩余空间（min(配置上限, 触发框上方剩余高度)），选项多时菜单内部滚动；
 * - 左右夹紧，不超出浏览器可视区域；
 * - 键盘：↑/↓/Home/End/Enter/Escape/Tab；焦点在关闭后回到触发框；
 * - 禁用车位 aria-disabled 且不可选中；当前选中项 aria-selected；
 * - 只 emit change 更新 selectedSlotId，绝不发送导航命令。
 */
export interface SlotOption {
  value: string
  label: string
  disabled?: boolean
}

let uidSeq = 0

const props = withDefaults(
  defineProps<{
    value: string
    options: SlotOption[]
    ariaLabel?: string
    /** 菜单最大高度（px），再与屏幕剩余空间取小 */
    maxMenuHeight?: number
  }>(),
  { ariaLabel: '停车位', maxMenuHeight: 280 },
)
const emit = defineEmits<{ change: [value: string] }>()

const uid = `slot-select-${++uidSeq}`
const menuId = `${uid}-menu`
const open = ref(false)
const trigger = ref<HTMLButtonElement>()
const activeIndex = ref(-1)
const menuBottom = ref(0)
const menuLeft = ref(0)
const menuWidth = ref(0)
const menuMaxHeight = ref(props.maxMenuHeight)
const bodyWidth = ref(0)

const selected = computed(() => props.options.find((option) => option.value === props.value))
const label = computed(() => selected.value?.label || '请选择停车位')
const activeId = computed(() =>
  activeIndex.value >= 0 && activeIndex.value < props.options.length
    ? `${menuId}-opt-${activeIndex.value}`
    : undefined,
)
const menuStyle = computed(() => ({
  position: 'fixed' as const,
  left: `${menuLeft.value}px`,
  bottom: `${menuBottom.value}px`,
  width: `${menuWidth.value}px`,
  maxHeight: `${menuMaxHeight.value}px`,
}))
/** 允许被选中的选项下标（跳过禁用项） */
const enabledIndexes = computed(() =>
  props.options.map((option, i) => (option.disabled ? -1 : i)).filter((i) => i >= 0),
)

function placeMenu() {
  const el = trigger.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  const margin = 4
  const edge = 8
  bodyWidth.value = window.innerWidth
  // 上方剩余空间 = 触发框顶部到视口顶部的距离；菜单高度取「配置上限」与「剩余空间」的较小值
  const above = Math.max(0, rect.top - margin - edge)
  menuMaxHeight.value = Math.max(64, Math.min(props.maxMenuHeight, above))
  menuWidth.value = Math.max(rect.width, 160)
  menuLeft.value = Math.min(
    Math.max(edge, rect.left),
    Math.max(edge, window.innerWidth - menuWidth.value - edge),
  )
  menuBottom.value = Math.max(edge, window.innerHeight - rect.top + margin)
}

function openMenu() {
  if (open.value) return
  open.value = true
  const index = props.options.findIndex((option) => option.value === props.value)
  activeIndex.value = enabledIndexes.value.includes(index) ? index : (enabledIndexes.value[0] ?? -1)
  void nextTick(placeMenu)
}

function closeMenu(restoreFocus = true) {
  if (!open.value) return
  open.value = false
  activeIndex.value = -1
  if (restoreFocus) trigger.value?.focus()
}

function moveActive(delta: number) {
  const indexes = enabledIndexes.value
  if (!indexes.length) return
  const at = indexes.indexOf(activeIndex.value)
  const next = at < 0 ? indexes[0] : indexes[(at + delta + indexes.length) % indexes.length]
  activeIndex.value = next
}

function select(index: number) {
  const option = props.options[index]
  if (!option || option.disabled) return
  closeMenu()
  if (option.value !== props.value) emit('change', option.value)
}

function onTriggerKeydown(event: KeyboardEvent) {
  switch (event.key) {
    case 'ArrowDown':
    case 'ArrowUp':
      event.preventDefault()
      if (!open.value) {
        openMenu()
      } else {
        moveActive(event.key === 'ArrowDown' ? 1 : -1)
      }
      break
    case 'Home':
      if (!open.value) break
      event.preventDefault()
      activeIndex.value = enabledIndexes.value[0] ?? -1
      break
    case 'End':
      if (!open.value) break
      event.preventDefault()
      activeIndex.value = enabledIndexes.value[enabledIndexes.value.length - 1] ?? -1
      break
    case 'Enter':
    case ' ':
      if (open.value && activeIndex.value >= 0) {
        event.preventDefault()
        select(activeIndex.value)
      }
      break
    case 'Escape':
      if (open.value) {
        event.preventDefault()
        closeMenu()
      }
      break
    case 'Tab':
      closeMenu(false)
      break
    default:
      break
  }
}

function onMenuKeydown(event: KeyboardEvent) {
  // 菜单里只处理导航键；Enter/Space 由选项自身 click 语义处理（listbox 模式下避免重复触发）
  if (['ArrowDown', 'ArrowUp', 'Home', 'End', 'Escape', 'Tab'].includes(event.key)) {
    onTriggerKeydown(event)
  }
}

function insideMenu(target: Node | null): boolean {
  if (!target) return false
  const menuEl = document.getElementById(menuId)
  return Boolean(menuEl && (menuEl === target || menuEl.contains(target)))
}
function onDocumentPointerdown(event: PointerEvent) {
  const target = event.target as Node | null
  if (!open.value || !target) return
  const host = trigger.value?.closest('.slot-select')
  if (host && (host === target || host.contains(target))) return
  // 菜单自身（Teleport 到 body）内的点击不算外部点击：否则 pointerdown 先收起菜单，
  // 选项的 click 事件随之丢失，无法选择
  if (insideMenu(target)) return
  closeMenu(false)
}
function onWindowEvent(event: Event) {
  // 菜单内部滚动不算外部滚动（选项多时需要菜单内滚动）；其余滚动/缩放会让
  // fixed 定位失效（触发框已移动），直接收起，避免菜单悬空
  if (insideMenu(event.target as Node | null)) return
  if (open.value) closeMenu(false)
}

watch(open, (value) => {
  if (value) {
    document.addEventListener('pointerdown', onDocumentPointerdown, true)
    window.addEventListener('resize', onWindowEvent)
    window.addEventListener('scroll', onWindowEvent, true)
  } else {
    document.removeEventListener('pointerdown', onDocumentPointerdown, true)
    window.removeEventListener('resize', onWindowEvent)
    window.removeEventListener('scroll', onWindowEvent, true)
  }
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerdown, true)
  window.removeEventListener('resize', onWindowEvent)
  window.removeEventListener('scroll', onWindowEvent, true)
})
</script>

<template>
  <div class="slot-select" :class="{ 'is-open': open }">
    <button
      ref="trigger"
      type="button"
      class="slot-select-trigger"
      role="combobox"
      :aria-label="ariaLabel"
      :aria-expanded="open"
      aria-haspopup="listbox"
      :aria-controls="open ? menuId : undefined"
      :aria-activedescendant="open ? activeId : undefined"
      data-testid="slot-select-trigger"
      @click="open ? closeMenu() : openMenu()"
      @keydown="onTriggerKeydown"
    >
      <span class="slot-select-value">{{ label }}</span>
      <ChevronUpIcon class="slot-select-chevron" :class="{ 'is-flipped': open }" />
    </button>
    <Teleport to="body">
      <div
        v-if="open"
        :id="menuId"
        class="slot-select-menu"
        role="listbox"
        data-testid="slot-select-menu"
        :style="menuStyle"
        @keydown="onMenuKeydown"
      >
        <div
          v-for="(option, i) in options"
          :key="option.value"
          :id="`${menuId}-opt-${i}`"
          class="slot-select-option"
          role="option"
          :class="{
            'is-selected': option.value === value,
            'is-disabled': option.disabled,
            'is-active': i === activeIndex,
          }"
          :aria-selected="option.value === value"
          :aria-disabled="option.disabled || undefined"
          @pointerenter="option.disabled ? undefined : (activeIndex = i)"
          @click="select(i)"
        >
          {{ option.label }}
        </div>
      </div>
    </Teleport>
  </div>
</template>
