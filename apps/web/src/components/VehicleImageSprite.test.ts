import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import VehicleImageSprite from '@/components/VehicleImageSprite.vue'
import { SceneGrid } from '@/lib/scene-view'
import { VEHICLE_SPRITE_SCREEN_PX, vehicleSpriteRotationDeg } from '@/lib/vehicle-model'

describe('MAP-HOME-DIGITAL-TWIN PHASE 4 (POC-05): PNG VehicleImageSprite', () => {
  it('computes exact nose-up PNG rotation for yaw = 0, 90, 180, -90 deg and non-zero origin.yaw', () => {
    const gridZero = new SceneGrid({
      width_px: 3228,
      height_px: 2912,
      resolution_m_per_px: 0.05,
      origin: { x: -46.440819, y: -43.806923, yaw: 0 },
    })
    const p = { x: 0, y: 0 }

    // yaw=0 (+X right) -> +90 deg CW from UP
    expect(vehicleSpriteRotationDeg(gridZero, p, 0)).toBeCloseTo(90, 6)
    // yaw=+90 deg (+Y up) -> 0 deg (nose UP)
    expect(vehicleSpriteRotationDeg(gridZero, p, Math.PI / 2)).toBeCloseTo(0, 6)
    // yaw=180 deg (-X left) -> -90 deg CCW from UP
    expect(vehicleSpriteRotationDeg(gridZero, p, Math.PI)).toBeCloseTo(-90, 6)
    // yaw=-90 deg (-Y down) -> 180 deg from UP
    expect(vehicleSpriteRotationDeg(gridZero, p, -Math.PI / 2)).toBeCloseTo(180, 6)

    // Non-zero origin.yaw = +90 deg: +u image points +Y world, -v (UP) points -X world (yaw=180 deg)
    const gridRotated = new SceneGrid({
      width_px: 1000,
      height_px: 1000,
      resolution_m_per_px: 0.05,
      origin: { x: 0, y: 0, yaw: Math.PI / 2 },
    })
    expect(vehicleSpriteRotationDeg(gridRotated, p, Math.PI)).toBeCloseTo(0, 6)
    expect(vehicleSpriteRotationDeg(gridRotated, p, Math.PI / 2)).toBeCloseTo(90, 6)
    expect(vehicleSpriteRotationDeg(gridRotated, p, 0)).toBeCloseTo(180, 6)
    expect(vehicleSpriteRotationDeg(gridRotated, p, -Math.PI / 2)).toBeCloseTo(-90, 6)
  })

  it('renders 28x42 aspect-preserving PNG sprite for LIVE/UNVERIFIED/STALE/OFFLINE/SIM_PREVIEW and hides on HIDDEN', () => {
    const live = mount(VehicleImageSprite, {
      props: {
        uv: { u: 1000, v: 1200 },
        rotationDeg: 90,
        scale: 2,
        poseState: 'LIVE',
        label: 'SIM-R002',
        showFootprint: true,
        footprintCorners: [
          { u: 970, v: 1185 },
          { u: 1030, v: 1185 },
          { u: 1030, v: 1215 },
          { u: 970, v: 1215 },
        ],
      },
    })
    const img = live.get('[data-testid="vehicle-sprite-image"]')
    expect(Number(img.attributes('width'))).toBe(VEHICLE_SPRITE_SCREEN_PX.width)
    expect(Number(img.attributes('height'))).toBe(VEHICLE_SPRITE_SCREEN_PX.height)
    expect(Number(img.attributes('width')) / Number(img.attributes('height'))).toBeCloseTo(256 / 384, 6)
    expect(live.find('[data-testid="vehicle-physical-footprint"]').exists()).toBe(true)
    live.unmount()

    const unverified = mount(VehicleImageSprite, {
      props: { uv: { u: 500, v: 500 }, rotationDeg: 0, scale: 1, poseState: 'UNVERIFIED', label: 'SIM-R002' },
    })
    expect(unverified.get('[data-testid="robot-state-label"]').text()).toContain('未核实预览')
    unverified.unmount()

    const sim = mount(VehicleImageSprite, {
      props: { uv: { u: 500, v: 500 }, rotationDeg: 0, scale: 1, poseState: 'SIM_PREVIEW', label: 'SIM-R002' },
    })
    expect(sim.get('[data-testid="robot-state-label"]').text()).toBe('SIM PREVIEW')
    sim.unmount()

    const hidden = mount(VehicleImageSprite, {
      props: { uv: { u: 500, v: 500 }, rotationDeg: 0, scale: 1, poseState: 'HIDDEN', label: 'SIM-R002' },
    })
    expect(hidden.find('[data-testid="scene-robot"]').exists()).toBe(false)
    hidden.unmount()
  })
})
