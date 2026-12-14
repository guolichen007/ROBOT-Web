import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import VideoFloatingPanel from '@/components/monitor/VideoFloatingPanel.vue'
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

describe('VideoFloatingPanel（G2-D 浮窗）', () => {
  it('双路各自渲染（独立 VideoCard，各自显式连接）', () => {
    const wrapper = mount(VideoFloatingPanel, {
      props: { streams: [RGB, THERMAL], vehicleId: 'R002' },
      global: { stubs: { VideoCard: true, 't-button': true } },
    })
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(2)
    expect(wrapper.get('[data-testid="video-float-rgb"]').element).toBeTruthy()
    expect(wrapper.get('[data-testid="video-float-thermal"]').element).toBeTruthy()
    expect(wrapper.get('[data-testid="video-float-title"]').text()).toContain('R002')
  })

  it('缺流显示占位，不渲染 VideoCard', () => {
    const wrapper = mount(VideoFloatingPanel, {
      props: { streams: [RGB], vehicleId: 'R002' },
      global: { stubs: { VideoCard: true, 't-button': true } },
    })
    expect(wrapper.findAllComponents(VideoCard)).toHaveLength(1)
    expect(wrapper.get('[data-testid="video-float-thermal"]').text()).toContain('未登记')
  })

  it('最小化只保留标题栏；关闭 emit close', async () => {
    const wrapper = mount(VideoFloatingPanel, {
      props: { streams: [RGB, THERMAL], vehicleId: 'R002' },
      global: { stubs: { VideoCard: true, 't-button': true } },
    })
    await wrapper.get('[data-testid="video-float-minimize"]').trigger('click')
    expect(wrapper.get('[data-testid="video-float-window"]').classes()).toContain('minimized')
    expect(wrapper.find('[data-testid="video-float-body"]').exists()).toBe(false)
    await wrapper.get('[data-testid="video-float-close"]').trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('双击标题栏切换最大化', async () => {
    const wrapper = mount(VideoFloatingPanel, {
      props: { streams: [RGB, THERMAL], vehicleId: 'R002' },
      global: { stubs: { VideoCard: true, 't-button': true } },
    })
    await wrapper.get('[data-testid="video-float-title"]').trigger('dblclick')
    expect(wrapper.get('[data-testid="video-float-window"]').classes()).toContain('maximized')
    await wrapper.get('[data-testid="video-float-title"]').trigger('dblclick')
    expect(wrapper.get('[data-testid="video-float-window"]').classes()).not.toContain('maximized')
  })

  it('支持在雷达深度图与红外热成像之间一键切换', async () => {
    const DEPTH: StreamInfo = {
      stream_id: 'st-depth',
      id: 'r3',
      robot_id: 'r1',
      camera_type: 'depth_lidar',
      state: 'LIVE',
    }
    const wrapper = mount(VideoFloatingPanel, {
      props: { streams: [RGB, DEPTH, THERMAL], vehicleId: 'R002' },
      global: { stubs: { VideoCard: true, 't-button': true } },
    })
    expect(wrapper.get('[data-testid="video-float-switch-depth"]').classes()).toContain('active')
    await wrapper.get('[data-testid="video-float-switch-thermal"]').trigger('click')
    expect(wrapper.get('[data-testid="video-float-switch-thermal"]').classes()).toContain('active')
  })
})
