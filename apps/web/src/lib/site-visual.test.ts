import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { computeSha256Hex } from '@/lib/scene3d/pcd-loader'
import {
  PLAN_A_2D_EXPECTED_ASSET_SHA256,
  POC01_EXPECTED_SVG_SHA256,
  checkSiteVisualCompatibility,
  resolveSiteVisualState,
  type NavMapIdentity,
  type SiteVisualManifest,
} from '@/lib/site-visual'
import manifestJson from '@/assets/site_visual/r002-poc01/site_visual_manifest.json'
import planA2dManifestJson from '@/assets/site_visual/r002-2d-v2/site_visual_manifest.json'

const SVG_DISK_PATH = path.resolve(
  __dirname,
  '../assets/site_visual/r002-poc01/site_visual_overlay.svg',
)
const PLAN_A_2D_ASSET_PATH = path.resolve(
  __dirname,
  '../assets/site_visual/r002-2d-v2/site_visual_2d.webp',
)

const REAL_NAV_MAP: NavMapIdentity = {
  width_px: 3228,
  height_px: 2912,
  resolution_m_per_px: 0.05,
  origin: { x: -46.440819, y: -43.806923, yaw: 0.0 },
  image_sha256: '3021d2a9d9adca8f5b7d6b4f2d966a0eb30f3e2f4a89d72c3f30d8ad4f803720',
  yaml_sha256: 'aa84e64d3b54278320da5aa8364b2982a12d6433a3398699a152b1595d8dd590',
}

describe('MAP-HOME-DIGITAL-TWIN PHASE 1 (POC-02): SITE_VISUAL contract', () => {
  it('exact match with real POC-01 manifest and real site_visual_overlay.svg SHA-256', async () => {
    const svgBuf = fs.readFileSync(SVG_DISK_PATH)
    const ab = svgBuf.buffer.slice(svgBuf.byteOffset, svgBuf.byteOffset + svgBuf.byteLength)
    const actualSha = await computeSha256Hex(ab)
    expect(actualSha).toBe(POC01_EXPECTED_SVG_SHA256)

    const res = checkSiteVisualCompatibility(
      REAL_NAV_MAP,
      manifestJson as SiteVisualManifest,
      actualSha,
    )
    expect(res).toEqual({ compatible: true, reason: 'COMPATIBLE' })

    // Also verify Plan A flat 2D WebP manifest & actual disk SHA-256
    const webpBuf = fs.readFileSync(PLAN_A_2D_ASSET_PATH)
    const webpAb = webpBuf.buffer.slice(webpBuf.byteOffset, webpBuf.byteOffset + webpBuf.byteLength)
    const actualWebpSha = await computeSha256Hex(webpAb)
    expect(actualWebpSha).toBe(PLAN_A_2D_EXPECTED_ASSET_SHA256)
    expect(
      checkSiteVisualCompatibility(
        REAL_NAV_MAP,
        planA2dManifestJson as SiteVisualManifest,
        actualWebpSha,
      ),
    ).toEqual({ compatible: true, reason: 'COMPATIBLE' })
  })

  it('rejects hash mismatch, origin/yaw mismatch, dimension/resolution mismatch, and invalid manifest', () => {
    const m = manifestJson as SiteVisualManifest

    expect(
      checkSiteVisualCompatibility(
        { ...REAL_NAV_MAP, image_sha256: '0'.repeat(64) },
        m,
        POC01_EXPECTED_SVG_SHA256,
      ),
    ).toEqual({ compatible: false, reason: 'IMAGE_SHA_MISMATCH' })

    expect(
      checkSiteVisualCompatibility(
        { ...REAL_NAV_MAP, yaml_sha256: '0'.repeat(64) },
        m,
        POC01_EXPECTED_SVG_SHA256,
      ),
    ).toEqual({ compatible: false, reason: 'YAML_SHA_MISMATCH' })

    expect(
      checkSiteVisualCompatibility(
        { ...REAL_NAV_MAP, width_px: 3200 },
        m,
        POC01_EXPECTED_SVG_SHA256,
      ),
    ).toEqual({ compatible: false, reason: 'DIMENSIONS_MISMATCH' })

    expect(
      checkSiteVisualCompatibility(
        { ...REAL_NAV_MAP, resolution_m_per_px: 0.1 },
        m,
        POC01_EXPECTED_SVG_SHA256,
      ),
    ).toEqual({ compatible: false, reason: 'RESOLUTION_MISMATCH' })

    expect(
      checkSiteVisualCompatibility(
        { ...REAL_NAV_MAP, origin: { ...REAL_NAV_MAP.origin, x: -45.0 } },
        m,
        POC01_EXPECTED_SVG_SHA256,
      ),
    ).toEqual({ compatible: false, reason: 'ORIGIN_MISMATCH' })

    expect(
      checkSiteVisualCompatibility(
        { ...REAL_NAV_MAP, origin: { ...REAL_NAV_MAP.origin, yaw: 0.15 } },
        m,
        POC01_EXPECTED_SVG_SHA256,
      ),
    ).toEqual({ compatible: false, reason: 'ORIGIN_YAW_MISMATCH' })

    expect(
      checkSiteVisualCompatibility(REAL_NAV_MAP, m, 'f'.repeat(64)),
    ).toEqual({ compatible: false, reason: 'SVG_SHA_MISMATCH' })

    expect(
      checkSiteVisualCompatibility(
        REAL_NAV_MAP,
        { ...m, visual_only: false },
        POC01_EXPECTED_SVG_SHA256,
      ),
    ).toEqual({ compatible: false, reason: 'MANIFEST_INVALID' })
  })

  it('enforces all 5 display conditions (identity, READY, rasterLoaded, !pcdDiagnostic, enabled)', () => {
    expect(
      resolveSiteVisualState({
        compatible: true,
        assetState: 'READY',
        rasterLoaded: true,
        pcdDiagnosticActive: false,
        enabled: true,
      }),
    ).toBe('VISIBLE')

    expect(
      resolveSiteVisualState({
        compatible: true,
        assetState: 'READY',
        rasterLoaded: true,
        pcdDiagnosticActive: false,
        enabled: false,
      }),
    ).toBe('OFF')

    expect(
      resolveSiteVisualState({
        compatible: true,
        assetState: 'LOADING',
        rasterLoaded: true,
        pcdDiagnosticActive: false,
        enabled: true,
      }),
    ).toBe('WAITING_BASE_MAP')

    expect(
      resolveSiteVisualState({
        compatible: true,
        assetState: 'READY',
        rasterLoaded: false,
        pcdDiagnosticActive: false,
        enabled: true,
      }),
    ).toBe('WAITING_BASE_MAP')

    expect(
      resolveSiteVisualState({
        compatible: true,
        assetState: 'READY',
        rasterLoaded: true,
        pcdDiagnosticActive: true,
        enabled: true,
      }),
    ).toBe('HIDDEN_BY_PCD_DIAGNOSTIC')

    expect(
      resolveSiteVisualState({
        compatible: false,
        assetState: 'READY',
        rasterLoaded: true,
        pcdDiagnosticActive: false,
        enabled: true,
      }),
    ).toBe('INCOMPATIBLE')
  })
})
