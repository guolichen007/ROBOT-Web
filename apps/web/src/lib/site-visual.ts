/**
 * Firebot R002 MAP-HOME-DIGITAL-TWIN PHASE 1 (POC-02) — Georeferenced SITE_VISUAL contract.
 *
 * Strictly verifies that a visual-only SVG overlay (`firebot.site-visual/1`) matches the active
 * navigation map's exact identity (`image_sha256`, `yaml_sha256`, `width_px`, `height_px`,
 * `resolution_m_per_px`, `origin.x/y/yaw`) AND the SVG file's own SHA-256 digest before allowing
 * display. Never alters navigation semantics or OPERATIONAL/RAW display layers.
 */

export interface SiteVisualManifest {
  schema: string
  asset_id: string
  visual_only: boolean
  coordinate_space: string
  overlay_file?: string
  overlay_mime?: string
  width_px: number
  height_px: number
  nav_image_sha256: string
  nav_yaml_sha256: string
  resolution_m_per_px: number
  origin: readonly number[]
  output_sha256?: Record<string, string>
}

export interface NavMapIdentity {
  width_px: number
  height_px: number
  resolution_m_per_px: number
  origin: { x: number; y: number; yaw: number | null }
  image_sha256?: string | null
  yaml_sha256?: string | null
}

export type SiteVisualCompatReason =
  | 'COMPATIBLE'
  | 'MANIFEST_INVALID'
  | 'IMAGE_SHA_MISMATCH'
  | 'YAML_SHA_MISMATCH'
  | 'DIMENSIONS_MISMATCH'
  | 'RESOLUTION_MISMATCH'
  | 'ORIGIN_MISMATCH'
  | 'ORIGIN_YAW_MISMATCH'
  | 'SVG_SHA_MISMATCH'

export interface SiteVisualCompatResult {
  compatible: boolean
  reason: SiteVisualCompatReason
}

export type SiteVisualState =
  | 'VISIBLE'
  | 'OFF'
  | 'INCOMPATIBLE'
  | 'WAITING_BASE_MAP'
  | 'HIDDEN_BY_PCD_DIAGNOSTIC'

export const POC01_EXPECTED_SVG_SHA256 =
  '4ff0efe28d5659da71ac059d25855ed54ce8b2039e7391a71372b6941224ebd5'
export const PLAN_A_2D_EXPECTED_ASSET_SHA256 =
  '29306e43a23d9f8973d1078b8e02bb236eff8bbfc3315f9890336bd695d4a79f'

export function checkSiteVisualCompatibility(
  navMap: NavMapIdentity | null | undefined,
  manifest: SiteVisualManifest | null | undefined,
  actualSvgSha256: string | null | undefined,
): SiteVisualCompatResult {
  if (
    !navMap ||
    !manifest ||
    manifest.schema !== 'firebot.site-visual/1' ||
    manifest.visual_only !== true ||
    manifest.coordinate_space !== 'nav_image_pixel_edges' ||
    !Array.isArray(manifest.origin) ||
    manifest.origin.length < 3
  ) {
    return { compatible: false, reason: 'MANIFEST_INVALID' }
  }

  const expectedImgSha = (manifest.nav_image_sha256 || '').toLowerCase()
  const actualImgSha = (navMap.image_sha256 || '').toLowerCase()
  if (!expectedImgSha || actualImgSha !== expectedImgSha) {
    return { compatible: false, reason: 'IMAGE_SHA_MISMATCH' }
  }

  const expectedYamlSha = (manifest.nav_yaml_sha256 || '').toLowerCase()
  const actualYamlSha = (navMap.yaml_sha256 || '').toLowerCase()
  if (!expectedYamlSha || actualYamlSha !== expectedYamlSha) {
    return { compatible: false, reason: 'YAML_SHA_MISMATCH' }
  }

  if (navMap.width_px !== manifest.width_px || navMap.height_px !== manifest.height_px) {
    return { compatible: false, reason: 'DIMENSIONS_MISMATCH' }
  }

  if (Math.abs(navMap.resolution_m_per_px - manifest.resolution_m_per_px) > 1e-6) {
    return { compatible: false, reason: 'RESOLUTION_MISMATCH' }
  }

  if (
    Math.abs(navMap.origin.x - manifest.origin[0]) > 1e-5 ||
    Math.abs(navMap.origin.y - manifest.origin[1]) > 1e-5
  ) {
    return { compatible: false, reason: 'ORIGIN_MISMATCH' }
  }

  const navYaw = navMap.origin.yaw ?? 0
  const manYaw = manifest.origin[2] ?? 0
  if (Math.abs(navYaw - manYaw) > 1e-5) {
    return { compatible: false, reason: 'ORIGIN_YAW_MISMATCH' }
  }

  const overlayFile = manifest.overlay_file || 'site_visual_overlay.svg'
  const expectedAssetSha = (
    manifest.output_sha256?.[overlayFile] ||
    (overlayFile === 'site_visual_overlay.svg' ? POC01_EXPECTED_SVG_SHA256 : '')
  ).toLowerCase()
  const normActualSvgSha = (actualSvgSha256 || '').toLowerCase()
  if (!expectedAssetSha || !normActualSvgSha || normActualSvgSha !== expectedAssetSha) {
    return { compatible: false, reason: 'SVG_SHA_MISMATCH' }
  }

  return { compatible: true, reason: 'COMPATIBLE' }
}

export function resolveSiteVisualState(input: {
  compatible: boolean
  assetState: string
  rasterLoaded: boolean
  pcdDiagnosticActive: boolean
  enabled: boolean
}): SiteVisualState {
  if (input.pcdDiagnosticActive) return 'HIDDEN_BY_PCD_DIAGNOSTIC'
  if (!input.compatible) return 'INCOMPATIBLE'
  if (input.assetState !== 'READY' || !input.rasterLoaded) return 'WAITING_BASE_MAP'
  if (!input.enabled) return 'OFF'
  return 'VISIBLE'
}
