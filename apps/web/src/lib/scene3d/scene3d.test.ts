import fs from 'node:fs'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import SceneViewport3D from '@/components/scene3d/SceneViewport3D.vue'
import { parseGlbBinary } from '@/lib/scene3d/glb-loader'
import {
  REAL_OUTDOOR_3D_LOC_SHA256,
  computeSha256Hex,
  parsePcdBinaryToLod,
  parsePcdHeader,
} from '@/lib/scene3d/pcd-loader'
import {
  MAP_TO_GLTF_R,
  ROUND5_ORIGIN_XYZ,
  gltfToMap,
  mapToGltf,
  mat3Determinant,
  validateDisplaySceneManifest,
  vehicleHeadingGltf,
  type DisplaySceneManifest,
} from '@/lib/scene3d/math'

const FIXTURE_GLB =
  process.env.R002_GLB_FIXTURE ||
  'C:\\Users\\13576\\.gemini\\antigravity\\brain\\528b91c3-64e8-466d-808e-1e1d84a73ac5\\scratch\\r002_pkg\\fixtures\\observed_scene_candidate.glb'
const FIXTURE_PCD = process.env.R002_PCD_FIXTURE || ''

function buildSyntheticTestPcd(
  headerLines: string[],
  points: Array<[number, number, number, number]>,
  options?: { truncateBytes?: number; trailingBytes?: number },
): ArrayBuffer {
  const headerStr = `${headerLines.join('\n')}\n`
  const headerBytes = new TextEncoder().encode(headerStr)
  const payloadBytes = points.length * 16
  const total = Math.max(
    headerBytes.length,
    headerBytes.length + payloadBytes - (options?.truncateBytes ?? 0) + (options?.trailingBytes ?? 0),
  )
  const buf = new ArrayBuffer(total)
  new Uint8Array(buf, 0, headerBytes.length).set(headerBytes)
  const dv = new DataView(buf)
  const writablePayload = Math.min(payloadBytes, total - headerBytes.length)
  for (let i = 0; i < points.length; i++) {
    const off = headerBytes.length + i * 16
    if (off + 16 > headerBytes.length + writablePayload) break
    dv.setFloat32(off, points[i][0], true)
    dv.setFloat32(off + 4, points[i][1], true)
    dv.setFloat32(off + 8, points[i][2], true)
    dv.setFloat32(off + 12, points[i][3], true)
  }
  return buf
}

function makeValidConfirmedManifest(vehicleId = 'SIM-R002', sha = 'b'.repeat(64)): DisplaySceneManifest {
  return {
    schema: 'firebot.display-scene/1',
    vehicle_context: {
      robot_id: 'r1',
      vehicle_id: vehicleId,
      site_id: 's1',
      boot_id: 'boot-01',
      map_version_id: 'mv-1',
      mapping_session_id: 'ms1',
      frame_instance_id: 'frame-1',
      context_revision: 1,
    },
    source_assets: [{ asset_id: 'a1', role: 'pcd', sha256: 'a'.repeat(64) }],
    display_asset_id: 'd1',
    display_sha256: sha,
    build_version: '1.0.0',
    units: 'm',
    frame: 'map',
    map_to_gltf: {
      origin_xyz: [...ROUND5_ORIGIN_XYZ] as [number, number, number],
      rotation: MAP_TO_GLTF_R.map((r) => [...r]) as [
        [number, number, number],
        [number, number, number],
        [number, number, number],
      ],
    },
    review_status: 'CONFIRMED_DISPLAY',
    navigation_use: false,
  }
}

describe('R002 B5 & MAP-REAL-DATA-01 VIS-01..03 (R6-11..13, Q05, Q11)', () => {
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
    const validBase = makeValidConfirmedManifest('SIM-01', 'b'.repeat(64))
    expect(validateDisplaySceneManifest(validBase, { actualDisplaySha256: 'b'.repeat(64) }).ok).toBe(true)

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
    if (!fs.existsSync(FIXTURE_GLB)) return
    const buf = fs.readFileSync(FIXTURE_GLB)
    const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)
    const scene = parseGlbBinary(ab, true)
    expect(scene.byteLength).toBe(278228)
    expect(scene.totalTriangles).toBe(10432)
    expect(scene.meshes.every((m) => m.doubleSided)).toBe(true)
  })

  it('WP2/WP3: SAMPLE_PREVIEW isolates semantic overlays, empty base geometry falls back even with slots, and CONFIRMED_DISPLAY enforces manifest', async () => {
    const sampleSlot = {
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
    }

    // 1. Empty base geometry MUST fallback even when parkingSlots.length > 0
    const emptyWrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-R002',
        reviewStatus: 'SAMPLE_PREVIEW',
        parkingSlots: [sampleSlot],
        strictWebgl2: false,
      },
    })
    expect(emptyWrapper.attributes('data-mode')).toBe('2D')
    expect(emptyWrapper.attributes('data-fallback')).toBe('NO_BASE_GEOMETRY')
    expect(emptyWrapper.emitted('fallback')?.[0]).toEqual(['NO_BASE_GEOMETRY'])
    emptyWrapper.unmount()

    // 2. strictWebgl2=true in jsdom (no WebGL2) emits WEBGL2_UNAVAILABLE fallback
    const pcdBuf = buildSyntheticTestPcd(
      [
        '# .PCD v0.7',
        'VERSION 0.7',
        'FIELDS x y z intensity',
        'SIZE 4 4 4 4',
        'TYPE F F F F',
        'COUNT 1 1 1 1',
        'WIDTH 2',
        'HEIGHT 1',
        'POINTS 2',
        'DATA binary',
      ],
      [
        [1, 2, 0.5, 14],
        [3, 4, 1.0, 40],
      ],
    )
    const tinyLod = parsePcdBinaryToLod(pcdBuf, { voxelSizeM: 0.5 })
    const noGlWrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-R002',
        pcdLod: tinyLod,
        reviewStatus: 'SAMPLE_PREVIEW',
        strictWebgl2: true,
      },
    })
    await noGlWrapper.vm.$nextTick()
    expect(noGlWrapper.attributes('data-fallback')).toBe('WEBGL2_UNAVAILABLE')
    expect(noGlWrapper.emitted('fallback')?.some((e) => e[0] === 'WEBGL2_UNAVAILABLE')).toBe(true)
    noGlWrapper.unmount()

    // 3. SAMPLE_PREVIEW with PCD-only stays 3D, auto-enables PCD layer, and hides all semantic overlays
    const previewWrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-R002',
        pcdLod: tinyLod,
        reviewStatus: 'SAMPLE_PREVIEW',
        parkingSlots: [sampleSlot],
        strictWebgl2: false,
      },
    })
    expect(previewWrapper.attributes('data-mode')).toBe('3D')
    expect(previewWrapper.attributes('data-sample-isolated')).toBe('true')
    expect(previewWrapper.get('[data-testid="detached-identity-banner"]').text()).toContain(
      'SAMPLE_PREVIEW / DETACHED / NAVIGATION_USE=false',
    )
    expect(previewWrapper.find('[data-testid="slot-slot-1"]').exists()).toBe(false)
    expect(previewWrapper.get('[data-testid="toggle-pcd"]').classes()).toContain('active')
    previewWrapper.unmount()

    // 4. CONFIRMED_DISPLAY without manifest -> rejected
    const missingManifestWrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-R002',
        pcdLod: tinyLod,
        reviewStatus: 'CONFIRMED_DISPLAY',
        strictWebgl2: false,
      },
    })
    expect(missingManifestWrapper.attributes('data-fallback')).toBe('CONFIRMED_DISPLAY_REQUIRES_MANIFEST')
    missingManifestWrapper.unmount()

    // 5. CONFIRMED_DISPLAY with wrong SHA or wrong vehicle context -> rejected
    const validManifest = makeValidConfirmedManifest('SIM-R002', 'b'.repeat(64))
    const wrongShaWrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-R002',
        pcdLod: tinyLod,
        reviewStatus: 'CONFIRMED_DISPLAY',
        manifest: validManifest,
        actualDisplaySha256: 'c'.repeat(64),
        strictWebgl2: false,
      },
    })
    expect(wrongShaWrapper.attributes('data-fallback')).toContain('DISPLAY_SHA256_MISMATCH')
    wrongShaWrapper.unmount()

    const wrongVehWrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-OTHER',
        pcdLod: tinyLod,
        reviewStatus: 'CONFIRMED_DISPLAY',
        manifest: validManifest,
        actualDisplaySha256: 'b'.repeat(64),
        strictWebgl2: false,
      },
    })
    expect(wrongVehWrapper.attributes('data-fallback')).toBe('MANIFEST_VEHICLE_CONTEXT_MISMATCH')
    wrongVehWrapper.unmount()

    // 6. CONFIRMED_DISPLAY with valid manifest + matching SHA/context enables read-only slot picking
    const confirmedWrapper = mount(SceneViewport3D, {
      props: {
        vehicleId: 'SIM-R002',
        pcdLod: tinyLod,
        reviewStatus: 'CONFIRMED_DISPLAY',
        manifest: validManifest,
        actualDisplaySha256: 'b'.repeat(64),
        parkingSlots: [sampleSlot],
        strictWebgl2: false,
      },
    })
    expect(confirmedWrapper.attributes('data-sample-isolated')).toBe('false')
    await confirmedWrapper.get('[data-testid="slot-slot-1"]').trigger('click')
    expect(confirmedWrapper.emitted('select-slot')).toEqual([['slot-1']])
    confirmedWrapper.unmount()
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

  it('MAP-REAL-DATA-01 PCD parser negative contracts: header/schema/length/NaN/limit enforcement', () => {
    const validLines = [
      'VERSION 0.7',
      'FIELDS x y z intensity',
      'SIZE 4 4 4 4',
      'TYPE F F F F',
      'COUNT 1 1 1 1',
      'WIDTH 2',
      'HEIGHT 1',
      'POINTS 2',
      'DATA binary',
    ]
    const pts: Array<[number, number, number, number]> = [
      [1, 2, 3, 10],
      [4, 5, 6, 30],
    ]

    // Missing/wrong VERSION
    expect(() =>
      parsePcdHeader(buildSyntheticTestPcd(validLines.slice(1), pts)),
    ).toThrow(/PCD_INVALID_VERSION/)

    // Wrong field order / missing intensity
    expect(() =>
      parsePcdHeader(
        buildSyntheticTestPcd(
          validLines.map((l) => (l.startsWith('FIELDS') ? 'FIELDS x y intensity z' : l)),
          pts,
        ),
      ),
    ).toThrow(/PCD_UNSUPPORTED_FIELDS/)

    // Wrong SIZE / TYPE / COUNT
    expect(() =>
      parsePcdHeader(
        buildSyntheticTestPcd(
          validLines.map((l) => (l.startsWith('SIZE') ? 'SIZE 8 4 4 4' : l)),
          pts,
        ),
      ),
    ).toThrow(/PCD_UNSUPPORTED_SIZE/)
    expect(() =>
      parsePcdHeader(
        buildSyntheticTestPcd(
          validLines.map((l) => (l.startsWith('TYPE') ? 'TYPE F F F U' : l)),
          pts,
        ),
      ),
    ).toThrow(/PCD_UNSUPPORTED_TYPE/)
    expect(() =>
      parsePcdHeader(
        buildSyntheticTestPcd(
          validLines.map((l) => (l.startsWith('COUNT') ? 'COUNT 1 1 1 2' : l)),
          pts,
        ),
      ),
    ).toThrow(/PCD_UNSUPPORTED_COUNT/)

    // WIDTH * HEIGHT != POINTS
    expect(() =>
      parsePcdHeader(
        buildSyntheticTestPcd(
          validLines.map((l) => (l.startsWith('WIDTH') ? 'WIDTH 3' : l)),
          pts,
        ),
      ),
    ).toThrow(/PCD_WIDTH_HEIGHT_POINTS_MISMATCH/)

    // Truncated payload
    expect(() =>
      parsePcdHeader(buildSyntheticTestPcd(validLines, pts, { truncateBytes: 4 })),
    ).toThrow(/PCD_TRUNCATED_BINARY_BODY/)

    // Extra trailing bytes
    expect(() =>
      parsePcdHeader(buildSyntheticTestPcd(validLines, pts, { trailingBytes: 4 })),
    ).toThrow(/PCD_TRAILING_BYTES/)

    // Exceeds maxPoints
    expect(() =>
      parsePcdHeader(buildSyntheticTestPcd(validLines, pts), { maxPoints: 1 }),
    ).toThrow(/PCD_TOO_MANY_POINTS/)

    // NaN / Infinity filtered cleanly with explicit count (no bogus coordinates)
    const nanBuf = buildSyntheticTestPcd(
      validLines.map((l) => (l.startsWith('WIDTH') ? 'WIDTH 3' : l.startsWith('POINTS') ? 'POINTS 3' : l)),
      [
        [Number.NaN, 1, 2, 10],
        [1, Number.POSITIVE_INFINITY, 2, 20],
        [10, 20, 1.5, 35],
      ],
    )
    const nanLod = parsePcdBinaryToLod(nanBuf, { voxelSizeM: 0.5 })
    expect(nanLod.rawPointCount).toBe(3)
    expect(nanLod.validFiniteCount).toBe(1)
    expect(nanLod.nonFiniteCount).toBe(2)
    expect(nanLod.lodPointCount).toBe(1)
    expect(nanLod.mapPositions[0]).toBeCloseTo(10, 4)
    expect(nanLod.mapPositions[1]).toBeCloseTo(20, 4)
    expect(Number.isFinite(nanLod.intensities[0])).toBe(true)
  })

  it('MAP-REAL-DATA-01 real outdoor_3d_loc.pcd SHA256, 0.5m / 0.3m / 0.2m LOD, bounds, and intensity', async () => {
    if (process.env.R002_REQUIRE_REAL_PCD === '1' && (!FIXTURE_PCD || !fs.existsSync(FIXTURE_PCD))) {
      throw new Error('R002_REAL_PCD_FIXTURE_REQUIRED')
    }
    if (!FIXTURE_PCD || !fs.existsSync(FIXTURE_PCD)) return

    const buf = fs.readFileSync(FIXTURE_PCD)
    const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)
    expect(ab.byteLength).toBe(17_737_744)

    const sha256 = await computeSha256Hex(ab)
    expect(sha256).toBe(REAL_OUTDOOR_3D_LOC_SHA256)

    const lod05 = parsePcdBinaryToLod(ab, { voxelSizeM: 0.5, sourceSha256: sha256 })
    const lod03 = parsePcdBinaryToLod(ab, { voxelSizeM: 0.3, sourceSha256: sha256 })
    const lod02 = parsePcdBinaryToLod(ab, { voxelSizeM: 0.2, sourceSha256: sha256, maxLodPoints: 600_000 })

    expect(lod05.rawPointCount).toBe(1_108_597)
    expect(lod05.validFiniteCount).toBeGreaterThan(1_000_000)
    expect(lod05.lodPointCount).toBeGreaterThan(10_000)
    expect(lod03.lodPointCount).toBeGreaterThan(lod05.lodPointCount)
    expect(lod02.lodPointCount).toBeGreaterThan(lod03.lodPointCount)

    // Verify finite map & glTF bounds match real outdoor_3d_loc.pcd full spatial extent
    expect(lod03.boundsMap.min[0]).toBeLessThan(-46)
    expect(lod03.boundsMap.max[0]).toBeGreaterThan(110)
    expect(lod03.boundsMap.min[1]).toBeLessThan(-43)
    expect(lod03.boundsMap.max[1]).toBeGreaterThan(100)
    for (let i = 0; i < 3; i++) {
      expect(Number.isFinite(lod03.boundsGltf.min[i])).toBe(true)
      expect(Number.isFinite(lod03.boundsGltf.max[i])).toBe(true)
    }
    // Intensities finite & in [0, 1]
    for (let i = 0; i < Math.min(1000, lod03.intensities.length); i++) {
      expect(Number.isFinite(lod03.intensities[i])).toBe(true)
      expect(lod03.intensities[i]).toBeGreaterThanOrEqual(0)
      expect(lod03.intensities[i]).toBeLessThanOrEqual(1)
    }

    console.info(
      JSON.stringify({
        real_pcd_sha256: sha256,
        raw_points: lod05.rawPointCount,
        valid_finite_points: lod05.validFiniteCount,
        non_finite_points: lod05.nonFiniteCount,
        lod_0_5m: { points: lod05.lodPointCount, parse_ms: lod05.parseDurationMs },
        lod_0_3m: { points: lod03.lodPointCount, parse_ms: lod03.parseDurationMs },
        lod_0_2m: { points: lod02.lodPointCount, parse_ms: lod02.parseDurationMs },
        bounds_map: lod03.boundsMap,
        bounds_gltf: lod03.boundsGltf,
      }),
    )
  })
})
