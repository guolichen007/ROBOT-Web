import { mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import SlotSelectDropdown from './SlotSelectDropdown.vue'

const options = [
  { value: '', label: '请选择停车位' },
  { value: 's1', label: 'A-01' },
  { value: 's2', label: 'A-02', disabled: true },
  { value: 's3', label: 'B-03' },
]

const wrappers: VueWrapper[] = []

function mountDropdown(value = '') {
  const wrapper = mount(SlotSelectDropdown, {
    props: { value, options, ariaLabel: '停车位' },
    attachTo: document.body,
  })
  wrappers.push(wrapper)
  return wrapper
}

afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  document.body.innerHTML = ''
})

const menu = () => document.querySelector('[data-testid="slot-select-menu"]') as HTMLElement | null
const optionEls = () => Array.from(document.querySelectorAll('[role="option"]')) as HTMLElement[]

describe('SlotSelectDropdown (upward ARIA listbox)', () => {
  it('renders a combobox trigger with the current selection and is closed by default', () => {
    const w = mountDropdown('s1')
    const trigger = w.get('[data-testid="slot-select-trigger"]')
    expect(trigger.attributes('role')).toBe('combobox')
    expect(trigger.attributes('aria-label')).toBe('停车位')
    expect(trigger.attributes('aria-expanded')).toBe('false')
    expect(trigger.attributes('aria-haspopup')).toBe('listbox')
    expect(trigger.text()).toContain('A-01')
    expect(menu()).toBeNull()
  })

  it('opens upward: teleported to body, fixed positioning anchored below the viewport top clamp', async () => {
    const w = mountDropdown()
    await w.get('[data-testid="slot-select-trigger"]').trigger('click')
    expect(menu()).not.toBeNull()
    expect(menu()!.getAttribute('role')).toBe('listbox')
    // 顶层弹层容器：菜单挂在 body 下，不受父级 overflow 裁剪
    expect(menu()!.parentElement).toBe(document.body)
    const style = (menu() as HTMLElement).style
    expect(style.position).toBe('fixed')
    // 向上展开：bottom 锚定（菜单底边不超过触发框顶边），maxHeight 被剩余空间封顶
    expect(Number.parseFloat(style.bottom)).toBeGreaterThanOrEqual(0)
    const maxHeight = Number.parseFloat(style.maxHeight)
    expect(Number.isFinite(maxHeight)).toBe(true)
    expect(maxHeight).toBeLessThanOrEqual(280)
    expect(optionEls()).toHaveLength(4)
  })

  it('marks the current selection and disabled slots with proper ARIA', async () => {
    const w = mountDropdown('s1')
    await w.get('[data-testid="slot-select-trigger"]').trigger('click')
    const els = optionEls()
    expect(els[0].getAttribute('aria-selected')).toBe('false')
    expect(els[1].getAttribute('aria-selected')).toBe('true')
    expect(els[2].getAttribute('aria-disabled')).toBe('true')
  })

  it('keyboard: ArrowDown opens, navigation skips disabled options, Enter selects', async () => {
    const w = mountDropdown()
    const trigger = w.get('[data-testid="slot-select-trigger"]')
    await trigger.trigger('keydown', { key: 'ArrowDown' })
    expect(trigger.attributes('aria-expanded')).toBe('true')
    // 打开时激活当前值（空值 → 「请选择停车位」）
    expect(optionEls()[0].classList.contains('is-active')).toBe(true)
    await trigger.trigger('keydown', { key: 'ArrowDown' })
    expect(optionEls()[1].classList.contains('is-active')).toBe(true)
    // 继续向下会跳过禁用的 A-02
    await trigger.trigger('keydown', { key: 'ArrowDown' })
    expect(optionEls()[3].classList.contains('is-active')).toBe(true)
    await trigger.trigger('keydown', { key: 'Enter' })
    expect(w.emitted('change')?.[0]).toEqual(['s3'])
    expect(menu()).toBeNull()
    // 关闭后焦点回到触发框
    expect(trigger.element).toBe(document.activeElement)
  })

  it('never selects a disabled option via click or Enter', async () => {
    const w = mountDropdown()
    const trigger = w.get('[data-testid="slot-select-trigger"]')
    await trigger.trigger('click')
    optionEls()[2].click()
    expect(w.emitted('change')).toBeUndefined()
    expect(menu()).not.toBeNull()
  })

  it('Escape closes and restores focus without emitting', async () => {
    const w = mountDropdown()
    const trigger = w.get('[data-testid="slot-select-trigger"]')
    await trigger.trigger('click')
    await trigger.trigger('keydown', { key: 'Escape' })
    expect(menu()).toBeNull()
    expect(w.emitted('change')).toBeUndefined()
    expect(trigger.element).toBe(document.activeElement)
  })

  it('click outside closes the menu', async () => {
    const w = mountDropdown()
    await w.get('[data-testid="slot-select-trigger"]').trigger('click')
    expect(menu()).not.toBeNull()
    document.body.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    await w.vm.$nextTick()
    expect(menu()).toBeNull()
  })

  it('pointerdown inside the menu does not close it, so the option click still selects', async () => {
    const w = mountDropdown()
    await w.get('[data-testid="slot-select-trigger"]').trigger('click')
    const opt = optionEls()[1]
    opt.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    await w.vm.$nextTick()
    expect(menu()).not.toBeNull()
    opt.click()
    await w.vm.$nextTick()
    expect(w.emitted('change')?.[0]).toEqual(['s1'])
    expect(menu()).toBeNull()
  })

  it('scrolling inside the menu keeps it open', async () => {
    const w = mountDropdown()
    await w.get('[data-testid="slot-select-trigger"]').trigger('click')
    const menuEl = menu()!
    menuEl.dispatchEvent(new Event('scroll', { bubbles: true }))
    await w.vm.$nextTick()
    expect(menu()).not.toBeNull()
  })

  it('clicking the empty option emits change with empty string (parent maps to null)', async () => {
    const w = mountDropdown('s1')
    await w.get('[data-testid="slot-select-trigger"]').trigger('click')
    optionEls()[0].click()
    expect(w.emitted('change')?.[0]).toEqual([''])
  })

  it('keyboard navigation wraps and Home/End jump to enabled edges', async () => {
    const w = mountDropdown()
    const trigger = w.get('[data-testid="slot-select-trigger"]')
    await trigger.trigger('click')
    await trigger.trigger('keydown', { key: 'ArrowUp' })
    expect(optionEls()[3].classList.contains('is-active')).toBe(true)
    await trigger.trigger('keydown', { key: 'End' })
    expect(optionEls()[3].classList.contains('is-active')).toBe(true)
    await trigger.trigger('keydown', { key: 'Home' })
    expect(optionEls()[0].classList.contains('is-active')).toBe(true)
  })
})
