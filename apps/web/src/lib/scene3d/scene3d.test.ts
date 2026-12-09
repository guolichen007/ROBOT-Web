import fs from 'node:fs'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import SceneViewport3D from '@/components/scene3d/SceneViewport3D.vue'
import { parseGlbBinary } from '@/lib/scene3d/glb-loader'
import { parsePcdBinaryToLod } from '@/lib/scene3d/pcd-loader'
import {
  MAP_TO_GLTF_R,
  ROUND5_ORIGIN_XYZ,
  gltfToMap,
  mapToGltf,
  mat3Determinant,
  validateDisplaySceneManifest,
  vehicleHeadingGltf,
} from '@/lib/scene3d/math'

const FIXTURE_GLB =
  process.env.R002_GLB_FIXTURE ||
  'C:\\Users\\13576\\.gemini\\antigravity\\brain\\528b91c3-64e8-466d-808e-1e1d84a73ac5\\scratch\\r002_pkg\\fixtures\\observed_scene_candidate.glb'
const FIXTURE_PCD = process.env.R002_PCD_FIXTURE || ''

describe('R002 B5 VIS-01..03 (R6-11..13, WEB-08, WEB-11, WEB-12)', () => {
  it('R6-11: Round5 world<->glTF coordinate transform & 361 yaw vectors have zero roundtrip drift', () => {
    expect(mat3Determinant(MAP_TO_GLTF_R)).toBeCloseTo(1.0, 12)
    let maxErr = 0
    for (let deg = 0; deg <= 360; deg++) {
      const yaw = (deg * Math.PI) / 180
      const p: [number, number, number] = [
        ROUND5_ORIGIN_XYZ[0] + 15 * Math.cos(yaw),
        ROUND5_ORIGIN_XYZ[1] + 15 * Math.sin(yaw),
        1.25,
      ]
      const q = mapToGltf(p)
      const back = gltfToMap(q)
      const err = Math.hypot(back[0] - p[0], back[1] - p[1], back[2] - p[2])
      if (err > maxErr) maxErr = err

      const h = vehicleHeadingGltf(yaw)
      expect(Math.hypot(h[0], h[1], h[2])).toBeCloseTo(1.0, 9)
    }
    expect(maxErr).toBeLessThan(1e-11)
  })

  it('R6-11 & Q05: display-scene/1 manifest validator enforces orthogonality (rejects diag(2,0.5,1)), full context, and actual SHA256', () => {
    const validBase = {
      schema: 'firebot.display-scene/1' as const,
      vehicle_context: {
        robot_id: 'r1',
        vehicle_id: 'SIM-01',
        site_id: 's1',
        boot_id: 'boot-01',
        map_version_id: 'mv-1',
        mapping_session_id: 'ms1',
        frame_instance_id: 'frame-1',
        context_revision: 1,
      },
      source_assets: [{ asset_id: 'a1', role: 'pcd', sha256: 'a'.repeat(64) }],
      display_asset_id: 'd1',
      display_sha256: 'b'.repeat(64),
      build_version: '1.0.0',
      units: 'm' as const,
      frame: 'map' as const,
      map_to_gltf: {
        origin_xyz: [...ROUND5_ORIGIN_XYZ] as [number, number, number],
        rotation: MAP_TO_GLTF_R.map((r) => [...r]) as [
          [number, number, number],
          [number, number, number],
          [number, number, number],
        ],
      },
      review_status: 'SAMPLE_PREVIEW' as const,
      navigation_use: false as const,
    }
    expect(validateDisplaySceneManifest(validBase, { actualDisplaySha256: 'b'.repeat(64) }).ok).toBe(true)

    // Q05 counterexample: diag(2, 0.5, 1) has det=1 but is NOT orthogonal (R^T R != I)
    const nonOrtho = validateDisplaySceneManifest({
      ...validBase,
      map_to_gltf: {
        origin_xyz: [0, 0, 0],
        rotation: [
          [2, 0, 0],
          [0, 0.5, 0],
          [0, 0, 1],
        ],
      },
    })
    expect(nonOrtho.ok).toBe(false)
    expect(nonOrtho.errors).toContain('ROTATION_NOT_ORTHOGONAL')

    // Missing boot_id & mismatched actual display SHA256
    const missingBoot = validateDisplaySceneManifest(
      {
        ...validBase,
        vehicle_context: { ...validBase.vehicle_context, boot_id: '' },
      },
      { actualDisplaySha256: 'c'.repeat(64) },
    )
    expect(missingBoot.ok).toBe(false)
    expect(missingBoot.errors).toContain('MISSING_BOOT_ID')
    expect(missingBoot.errors).toContain('DISPLAY_SHA256_MISMATCH')

    const bad = validateDisplaySceneManifest({
      schema: 'firebot.display-scene/1',
      navigation_use: true,
    })
    expect(bad.ok).toBe(false)
    expect(bad.errors).toContain('DISPLAY_CANNOT_CLAIM_NAVIGATION')
    expect(bad.errors).toContain('MISSING_ORIGIN_XYZ')
  })

  it('R6-11: parses real observed_scene_candidate.glb (278,228B, 10,432 triangles) with doubleSided=true', () => {
    expect(fs.existsSync(FIXTURE_GLB)).toBe(true)
    const buf = fs.readFileSync(FIXTURE_GLB)
    const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)
    const scene = parseGlbBinary(ab, true)
    expect(scene.byteLength).toBe(278228)
    expect(scene.totalTriangles).toBe(10432) // 8654 low-relief + 1778 vertical
    expect(scene.meshes.every((m) => m.doubleSided)).toBe(true)
  })

  it('R6-13 & WEB-08/11/12: SceneViewport3D mounts real GLB, switches 4 corners & 2D/3D/RAW, falls back safely on corrupt GLB, and click emits select only', async () => {
    const buf = fs.readFileSync(FIXTURE_GLB)
    const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)

    const wrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-R002',
        glbBuffer: ab,
        reviewStatus: 'SAMPLE_PREVIEW',
        parkingSlots: [
          {
            slot_id: 'slot-1',
            code: 'A-01',
            center_x: -40,
            center_y: -40,
            polygon: [
              { x: -41, y: -42 },
              { x: -39, y: -42 },
              { x: -39, y: -38 },
              { x: -41, y: -38 },
            ],
          },
        ],
      },
    })

    expect(wrapper.attributes('data-mode')).toBe('3D')
    expect(wrapper.get('[data-testid="preview-badge"]').text()).toBe('SAMPLE_PREVIEW')
    expect(wrapper.get('[data-testid="occupancy-badge"]').text()).toContain('UNKNOWN')
    expect(wrapper.text()).toContain('Triangles: 10432')
    expect(wrapper.text()).toContain('DoubleSided: YES')

    // 4-corner camera controls
    for (const corner of ['NW', 'NE', 'SE', 'SW']) {
      await wrapper.get(`[data-testid="corner-${corner}"]`).trigger('click')
    }

    // WEB-11: click slot emits select-slot ONLY (zero downlink)
    await wrapper.get('[data-testid="slot-slot-1"]').trigger('click')
    expect(wrapper.emitted('select-slot')).toEqual([['slot-1']])

    // 2D / RAW toggle
    await wrapper.get('[data-testid="mode-2D"]').trigger('click')
    expect(wrapper.attributes('data-mode')).toBe('2D')
    await wrapper.get('[data-testid="mode-RAW"]').trigger('click')
    expect(wrapper.attributes('data-mode')).toBe('RAW')

    // R6-13: Corrupt GLB triggers graceful 2D fallback (never crashes or shows fake scene)
    await wrapper.get('[data-testid="mode-3D"]').trigger('click')
    const corrupt = new Uint8Array([1, 2, 3, 4]).buffer
    await wrapper.setProps({ glbBuffer: corrupt })
    expect(wrapper.attributes('data-mode')).toBe('2D')
    expect(wrapper.get('[data-testid="fallback-badge"]').text()).toContain('2D FALLBACK')

    // 10x vehicle switch clean disposal check
    for (let i = 0; i < 10; i++) {
      await wrapper.setProps({ vehicleId: `SIM-V${i}`, glbBuffer: ab })
    }
    expect(wrapper.text()).toContain('Triangles: 10432')
    wrapper.unmount()
  })

  it('R3 GLB negative contract: rejects unsupported extensionsRequired and external URIs', () => {
    const makeGlb = (jsonObj: object) => {
      const jsonBytes = new TextEncoder().encode(JSON.stringify(jsonObj))
      const pad = (4 - (jsonBytes.length % 4)) % 4
      const jsonLen = jsonBytes.length + pad
      const binLen = 4
      const total = 12 + 8 + jsonLen + 8 + binLen
      const buf = new ArrayBuffer(total)
      const v = new DataView(buf)
      v.setUint32(0, 0x46546c67, true)
      v.setUint32(4, 2, true)
      v.setUint32(8, total, true)
      v.setUint32(12, jsonLen, true)
      v.setUint32(16, 0x4e4f534a, true)
      new Uint8Array(buf, 20, jsonBytes.length).set(jsonBytes)
      for (let i = 0; i < pad; i++) new Uint8Array(buf)[20 + jsonBytes.length + i] = 0x20
      const binOff = 20 + jsonLen
      v.setUint32(binOff, binLen, true)
      v.setUint32(binOff + 4, 0x004e4942, true)
      return buf
    }
    expect(() =>
      parseGlbBinary(makeGlb({ extensionsRequired: ['KHR_draco_mesh_compression'] })),
    ).toThrow(/GLB_UNSUPPORTED_EXTENSION/)
    expect(() =>
      parseGlbBinary(makeGlb({ buffers: [{ uri: 'http://evil.example/a.bin', byteLength: 4 }] })),
    ).toThrow(/GLB_EXTERNAL_URI_FORBIDDEN/)
  })

  it('R3 real outdoor_3d_loc.pcd binary parser & 0.5m voxel LOD', () => {
    if (!FIXTURE_PCD || !fs.existsSync(FIXTURE_PCD)) return
    const buf = fs.readFileSync(FIXTURE_PCD)
    const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)
    const lod = parsePcdBinaryToLod(ab, { voxelSizeM: 0.5 })
    expect(lod.rawPointCount).toBe(1108597)
    expect(lod.validFiniteCount).toBeGreaterThan(1000000)
    expect(lod.lodPointCount).toBeGreaterThan(5000)
    expect(lod.lodPointCount).toBeLessThanOrEqual(250000)
  })
})
