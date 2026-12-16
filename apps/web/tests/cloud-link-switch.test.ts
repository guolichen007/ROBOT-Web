import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import VideoSurveillancePanel from '@/components/monitor/VideoSurveillancePanel.vue'
import { useMonitorStore } from '@/stores/monitor'

const { getMock, postMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
}))

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: {
    get: getMock,
    post: postMock,
  },
}))

beforeEach(() => {
  setActivePinia(createPinia())
  getMock.mockReset()
  postMock.mockReset()
})

describe('Cloud master link switch (shutdown all & reconnect)', () => {
  it('toggles cloud link off/on via API and reacts to system.cloud_link WS events', async () => {
    const monitor = useMonitorStore()
    expect(monitor.cloudLink.enabled).toBe(true)

    postMock.mockResolvedValueOnce({
      data: {
        enabled: false,
        updated_by: 'admin',
        reason: '车端调整',
        mqtt_ingress_paused: true,
      },
    })
    getMock.mockResolvedValueOnce({
      data: {
        snapshot_watermark: '1-0',
        site: null,
        map: null,
        map_version: null,
        parking_slots: [],
        inspection_points: [],
        extinguish_points: [],
        trajectories: [],
        robots: [],
        alarms: [],
        tasks: [],
        streams: [],
        cloud_link: { enabled: false, updated_by: 'admin', mqtt_ingress_paused: true },
      },
    })

    const offState = await monitor.toggleCloudLink(false, '车端调整')
    expect(postMock).toHaveBeenCalledWith('/system/cloud-link', {
      enabled: false,
      reason: '车端调整',
    })
    expect(offState.enabled).toBe(false)
    expect(monitor.cloudLink.enabled).toBe(false)

    // Real-time WS event from another admin tab flips it back ON
    monitor.applyEvent({
      stream_id: '2-0',
      event_type: 'system.cloud_link',
      data: { enabled: true, updated_by: 'admin', mqtt_ingress_paused: false },
    })
    expect(monitor.cloudLink.enabled).toBe(true)
  })

  it('pauses video players cleanly when cloudPaused is true and resumes when false', async () => {
    const wrapper = mount(VideoSurveillancePanel, {
      props: {
        streams: [
          {
            id: 's1',
            robot_id: 'r2',
            camera_type: 'roof_rgb',
            stream_name: 'firebot-vehicle-02-roof_rgb',
            playback_url: '/media/whep/r2-rgb',
            status: 'ONLINE',
          } as any,
        ],
        cloudPaused: true,
      },
      global: { stubs: { VideoCard: { template: '<div data-testid="stub-video-card" />' } } },
    })

    expect(wrapper.find('[data-testid="video-cloud-paused"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="stub-video-card"]').exists()).toBe(false)

    await wrapper.setProps({ cloudPaused: false })
    expect(wrapper.find('[data-testid="video-cloud-paused"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="stub-video-card"]').exists()).toBe(true)
  })
})
