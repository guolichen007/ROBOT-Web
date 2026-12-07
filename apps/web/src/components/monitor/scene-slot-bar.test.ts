import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import SceneSlotBar from './SceneSlotBar.vue'
import type { ServerPoint, ServerSlot } from '@/lib/scene-api'

function slot(over: Partial<ServerSlot> = {}): ServerSlot {
  return {
    slot_id: 'slot-1',
    code: 'S-01',
    polygon: [
      { x: 0, y: 0 },
      { x: 5, y: 0 },
      { x: 5, y: 2.4 },
      { x: 0, y: 2.4 },
    ],
    center_x: 2.5,
    center_y: 1.2,
    center_yaw: 0,
    enabled: true,
    ...over,
  }
}
function pt(over: Partial<ServerPoint> = {}): ServerPoint {
  return {
    point_id: 'p1',
    code: 'INSP-01',
    kind: 'INSPECTION',
    x: 2.5,
    y: 1.2,
    yaw: 0,
    taught_from: 'MAP_CLICK',
    slot_id: 'slot-1',
    ...over,
  }
}

describe('SceneSlotBar (W1 §5.3 preview-only selection)', () => {
  it('lists INSPECTION / FIRE_OPERATION targets; picking one emits pick (no motion of its own)', async () => {
    const w = mount(SceneSlotBar, {
      props: {
        parkingSlot: slot(),
        points: [
          pt({ point_id: 'p1', code: 'INSP-01', kind: 'INSPECTION' }),
          pt({ point_id: 'p2', code: 'FIRE-01', kind: 'FIRE_OPERATION' }),
          pt({ point_id: 'p3', code: 'WAIT-01', kind: 'WAITING' }),
        ],
      },
    })
    const targets = w.findAll('[data-testid^="scene-slot-target-"]')
    expect(targets).toHaveLength(2)
    expect(targets.map((t) => t.text()).join(',')).toContain('INSP-01')
    expect(targets.map((t) => t.text()).join(',')).toContain('FIRE-01')
    await targets[0]!.trigger('click')
    expect(w.emitted('pick')).toEqual([['p1']])
    expect(w.emitted('navigate')).toBeUndefined()
    expect(w.find('[data-testid="scene-slot-no-targets"]').exists()).toBe(false)
  })

  it('shows the no-target message and edit entry (never invents a nearest point)', async () => {
    const w = mount(SceneSlotBar, {
      props: { parkingSlot: slot(), points: [pt({ kind: 'RETURN_HOME', code: 'HOME' })], canEdit: true },
    })
    expect(w.find('[data-testid="scene-slot-no-targets"]').exists()).toBe(true)
    await w.find('[data-testid="scene-slot-edit"]').trigger('click')
    expect(w.emitted('edit')).toHaveLength(1)
  })

  it('shows edit entry even when targets are already configured when canEdit=true', async () => {
    const w = mount(SceneSlotBar, {
      props: {
        parkingSlot: slot(),
        points: [pt({ point_id: 'p1', code: 'INSP-01', kind: 'INSPECTION' })],
        canEdit: true,
      },
    })
    expect(w.find('[data-testid="scene-slot-targets"]').exists()).toBe(true)
    const editBtn = w.find('[data-testid="scene-slot-edit"]')
    expect(editBtn.exists()).toBe(true)
    await editBtn.trigger('click')
    expect(w.emitted('edit')).toHaveLength(1)
  })

  it('hides the edit entry without map.edit permission', () => {
    const w = mount(SceneSlotBar, { props: { parkingSlot: slot(), points: [], canEdit: false } })
    expect(w.find('[data-testid="scene-slot-edit"]').exists()).toBe(false)
    const wWithTargets = mount(SceneSlotBar, {
      props: { parkingSlot: slot(), points: [pt()], canEdit: false },
    })
    expect(wWithTargets.find('[data-testid="scene-slot-edit"]').exists()).toBe(false)
  })

  it('marks a disabled slot as unusable as a task target', () => {
    const w = mount(SceneSlotBar, {
      props: { parkingSlot: slot({ enabled: false }), points: [pt()] },
    })
    expect(w.find('[data-testid="scene-slot-disabled"]').exists()).toBe(true)
  })

  it('cancel emits once and clears nothing else', async () => {
    const w = mount(SceneSlotBar, { props: { parkingSlot: slot(), points: [pt()] } })
    await w.find('[data-testid="scene-slot-cancel"]').trigger('click')
    expect(w.emitted('cancel')).toHaveLength(1)
  })
})
