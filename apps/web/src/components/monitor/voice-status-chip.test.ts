import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import VoiceStatusChip from './VoiceStatusChip.vue'

describe('VoiceStatusChip (W2-V projection display)', () => {
  it('shows the projected code + OWNER text + a marked audition button', async () => {
    const w = mount(VoiceStatusChip, { props: { code: 'V1', phase: 'EXECUTING' } })
    expect(w.find('[data-code="V1"]').text()).toBe('V1')
    expect(w.text()).toContain('车辆巡检中，请注意避让')
    await w.find('[data-testid="voice-audition"]').trigger('click')
    expect(w.emitted('audition')).toEqual([['V1']])
  })

  it('V2 obstacle text and V3 fire-mission text', () => {
    expect(mount(VoiceStatusChip, { props: { code: 'V2', phase: 'WAITING_OBSTACLE' } }).text()).toContain(
      '前方检测到障碍物，已停止巡检',
    )
    expect(mount(VoiceStatusChip, { props: { code: 'V3', phase: 'EXECUTING' } }).text()).toContain(
      '正在执行灭火任务，请注意避让',
    )
  })

  it('no projected event: off state with the current phase (never a fake voice)', () => {
    const w = mount(VoiceStatusChip, { props: { code: null, phase: 'PAUSED' } })
    expect(w.find('[data-testid="voice-off"]').exists()).toBe(true)
    expect(w.find('[data-testid="voice-audition"]').exists()).toBe(false)
  })

  it('is always labelled as a SIM projection (vehicle speaker not verified)', () => {
    const w = mount(VoiceStatusChip, { props: { code: 'V1', phase: 'EXECUTING' } })
    expect(w.text()).toContain('模拟投影 · 车载实播待车端合同')
  })
})
