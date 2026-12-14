import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import VideoSurveillancePanel from '@/components/monitor/VideoSurveillancePanel.vue'
import VideoCard from '@/components/VideoCard.vue'
import type { StreamInfo } from '@/types'

const RGB: StreamInfo = {
  stream_id: 'st-rgb',
  id: 'r1',
  robot_id: 'r1',
  camera_type: 'roof_rgb',
  state: 'LIVE',
}
const THERMAL: StreamInfo = {
  stream_id: 'st-th',
  id: 'r2',
  robot_id: 'r1',
  camera_type: 'roof_thermal',
  state: 'LIVE',
}

function mountPanel(floatingTypes: string[] = []) {
  return mount(VideoSurveillancePanel, {
    props: { streams: [RGB, THERMAL], floatingTypes },
    global: { stubs: { VideoCard: true, 't-button': true } },
  })
}

describe('VideoSurveillancePanel（R1-VIDEO-01 互斥 owner）', () => {
  it('浮窗未打开：docked 挂载两路 VideoCard', () => {
    const wrapper = mountPanel([])
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="video-floating-owner"]')).toHaveLength(0)
  })

  it('浮窗打开（rgb 独占）：docked 只挂 thermal，rgb 显示占位（同一 stream 唯一播放器）', () => {
    const wrapper = mountPanel(['roof_rgb'])
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(1)
    const placeholders = wrapper.findAll('[data-testid="video-floating-owner"]')
    expect(placeholders).toHaveLength(1)
    expect(placeholders[0].text()).toContain('已在视频浮窗播放')
  })

  it('浮窗打开（两路独占）：docked 零 VideoCard，两路占位', () => {
    const wrapper = mountPanel(['roof_rgb', 'roof_thermal'])
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(0)
    expect(wrapper.findAll('[data-testid="video-floating-owner"]')).toHaveLength(2)
  })

  it('关闭浮窗（floatingTypes 清空）：docked 恢复挂载两路', async () => {
    const wrapper = mountPanel(['roof_rgb', 'roof_thermal'])
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(0)
    await wrapper.setProps({ floatingTypes: [] })
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(2)
  })

  it('未登记流保持旧行为：VideoCard 自行显示未登记，不渲染浮窗占位', () => {
    const wrapper = mount(VideoSurveillancePanel, {
      props: { streams: [RGB], floatingTypes: ['roof_thermal'] },
      global: { stubs: { VideoCard: true, 't-button': true } },
    })
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(2)
    expect(wrapper.findAll('[data-testid="video-floating-owner"]')).toHaveLength(0)
  })

  it('同时登记 depth_lidar 与 roof_thermal 时默认显示雷达深度图，并支持一键切换红外热成像', async () => {
    const DEPTH: StreamInfo = {
      stream_id: 'st-depth',
      id: 'r3',
      robot_id: 'r1',
      camera_type: 'depth_lidar',
      state: 'LIVE',
    }
    const wrapper = mount(VideoSurveillancePanel, {
      props: { streams: [RGB, DEPTH, THERMAL], floatingTypes: [] },
      global: { stubs: { VideoCard: true, 't-button': true } },
    })
    expect(wrapper.find('[data-testid="depth-scale-bar"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="video-switch-depth"]').classes()).toContain('active')

    await wrapper.get('[data-testid="video-switch-thermal"]').trigger('click')
    expect(wrapper.find('[data-testid="depth-scale-bar"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="video-switch-thermal"]').classes()).toContain('active')
  })
})
