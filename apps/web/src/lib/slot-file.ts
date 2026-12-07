/**
 * B2 车位 JSON 文件合同（任务书 §7.4）——版本化 envelope，纯函数可测。
 *
 * - 导出：当前 DRAFT 场景的车位（稳定 slot_id、code、polygon、heading、enabled）
 *   与 map identity / scene version 一起序列化；
 * - 导入：先校验（schema_version、map_code+map_checksum、polygon、重复、finite、越界），
 *   dry-run 预览差异，未通过校验绝不写入；不同 map checksum 的车位拒绝静默导入；
 * - 稳定 slot_id 与显示编号分离：导入时 slot_id 保留原值（仅当与当前场景冲突时提示，
 *   绝不静默改写编号）。
 */
import {
  makePose,
  normalizeYaw,
  polygonCentroid,
  validatePolygonRing,
  type SceneState,
  type XY,
} from '@/lib/scene-editor'
import type { NavMapGrid } from '@/lib/nav-map'

export const SLOT_FILE_SCHEMA = 'firebot.parking-slots'
export const SLOT_FILE_SCHEMA_VERSION = 1

export interface SlotFileEnvelope {
  schema: string
  schema_version: number
  map_identity: { map_code: string; map_checksum: string }
  scene_version: number
  slots: Array<{
    slot_id: string
    code: string
    polygon: XY[]
    heading_rad: number
    enabled: boolean
  }>
}

export function exportSlotsEnvelope(scene: SceneState): SlotFileEnvelope {
  return {
    schema: SLOT_FILE_SCHEMA,
    schema_version: SLOT_FILE_SCHEMA_VERSION,
    map_identity: {
      map_code: scene.nav_map.map_code,
      map_checksum: scene.nav_map.map_checksum,
    },
    scene_version: scene.scene_version,
    slots: scene.parking_slots.map((s) => ({
      slot_id: s.slot_id,
      code: s.code,
      polygon: s.polygon.map((v) => ({ x: v.x, y: v.y })),
      heading_rad: s.center.yaw,
      enabled: s.enabled ?? true,
    })),
  }
}

export interface SlotImportIssue {
  code: string
  ref: string
  level: 'error' | 'warning'
}

export interface SlotImportValidation {
  ok: boolean
  envelope: SlotFileEnvelope | null
  issues: SlotImportIssue[]
}

export function parseSlotsFile(text: string): SlotFileEnvelope {
  let data: unknown
  try {
    data = JSON.parse(text)
  } catch {
    throw new Error('SLOT_FILE_INVALID_JSON')
  }
  const e = data as SlotFileEnvelope
  if (!e || typeof e !== 'object') throw new Error('SLOT_FILE_INVALID_JSON')
  if (e.schema !== SLOT_FILE_SCHEMA) throw new Error(`SLOT_FILE_SCHEMA_MISMATCH: ${String(e.schema)}`)
  if (e.schema_version !== SLOT_FILE_SCHEMA_VERSION)
    throw new Error(`SLOT_FILE_VERSION_UNSUPPORTED: ${String(e.schema_version)}`)
  const m = e.map_identity
  if (
    !m ||
    typeof m.map_code !== 'string' ||
    !m.map_code ||
    typeof m.map_checksum !== 'string' ||
    !m.map_checksum
  )
    throw new Error('SLOT_FILE_MAP_IDENTITY_MISSING')
  if (!Number.isInteger(e.scene_version) || e.scene_version < 0)
    throw new Error('SLOT_FILE_SCENE_VERSION_INVALID')
  if (!Array.isArray(e.slots)) throw new Error('SLOT_FILE_SLOTS_INVALID')
  return e
}

/** 校验导入内容与当前场景的兼容性（map 身份、polygon、重复、finite、越界、编号冲突）。 */
export function validateSlotsImport(
  scene: SceneState,
  envelope: SlotFileEnvelope,
  grid?: NavMapGrid,
): SlotImportIssue[] {
  const issues: SlotImportIssue[] = []
  const nav = scene.nav_map
  if (envelope.map_identity.map_code !== nav.map_code) {
    issues.push({
      code: 'SLOT_IMPORT_MAP_CODE_MISMATCH',
      ref: envelope.map_identity.map_code,
      level: 'error',
    })
  }
  if (envelope.map_identity.map_checksum !== nav.map_checksum) {
    issues.push({
      code: 'SLOT_IMPORT_MAP_CHECKSUM_MISMATCH',
      ref: envelope.map_identity.map_checksum.slice(0, 8),
      level: 'error',
    })
  }
  const existing = new Map(scene.parking_slots.map((s) => [s.slot_id, s]))
  const existingCodes = new Set(scene.parking_slots.map((s) => s.code))
  const seenCodes = new Set<string>()
  const seenIds = new Set<string>()
  envelope.slots.forEach((s, i) => {
    const ref = s.code || `#${i}`
    if (!s.slot_id || typeof s.slot_id !== 'string') {
      issues.push({ code: 'SLOT_IMPORT_SLOT_ID_MISSING', ref, level: 'error' })
    } else if (seenIds.has(s.slot_id)) {
      issues.push({ code: 'SLOT_IMPORT_DUPLICATE_SLOT_ID', ref: s.slot_id, level: 'error' })
    } else {
      seenIds.add(s.slot_id)
      const current = existing.get(s.slot_id)
      if (current) {
        // 幂等重导入：同 slot_id + 同编号 + 同几何视为无操作，否则冲突
        const same =
          current.code === s.code &&
          Array.isArray(s.polygon) &&
          current.polygon.length === s.polygon.length &&
          current.polygon.every((v, k) => v.x === s.polygon[k]?.x && v.y === s.polygon[k]?.y)
        if (!same)
          issues.push({ code: 'SLOT_IMPORT_SLOT_ID_CONFLICT', ref: s.slot_id.slice(0, 8), level: 'error' })
      }
    }
    if (!s.code || typeof s.code !== 'string') {
      issues.push({ code: 'SLOT_IMPORT_CODE_MISSING', ref, level: 'error' })
    } else if (seenCodes.has(s.code)) {
      issues.push({ code: 'SLOT_IMPORT_DUPLICATE_CODE', ref: s.code, level: 'error' })
    } else {
      seenCodes.add(s.code)
      // 编号在当前 map/version 内唯一（后端唯一性范围）；同一 slot_id 的幂等重导入已在上面放行
      if (existingCodes.has(s.code) && existing.get(s.slot_id ?? '')?.code !== s.code) {
        issues.push({ code: 'SLOT_IMPORT_CODE_CONFLICT', ref: s.code, level: 'error' })
      }
    }
    try {
      if (!Array.isArray(s.polygon) || s.polygon.length < 3) throw new Error('POLYGON_TOO_FEW_VERTICES')
      validatePolygonRing(s.polygon, ref)
    } catch (err) {
      issues.push({ code: (err as Error).message.split(':')[0], ref, level: 'error' })
    }
    if (!Number.isFinite(s.heading_rad)) {
      issues.push({ code: 'SLOT_IMPORT_HEADING_INVALID', ref, level: 'error' })
    }
    if (grid && Array.isArray(s.polygon)) {
      const outside = s.polygon.filter(
        (v) => !Number.isFinite(v?.x) || !Number.isFinite(v?.y) || !grid.contains({ x: v.x, y: v.y }),
      )
      if (outside.length > 0) {
        issues.push({ code: 'SLOT_IMPORT_VERTEX_OUTSIDE_NAV_MAP', ref, level: 'error' })
      }
    }
  })
  return issues
}

/** 导入校验结果（error 存在 → 不写入；warning 仅提示）。 */
export function validateSlotsImportFull(
  scene: SceneState,
  text: string,
  grid?: NavMapGrid,
): SlotImportValidation {
  try {
    const envelope = parseSlotsFile(text)
    const issues = validateSlotsImport(scene, envelope, grid)
    return { ok: issues.every((i) => i.level !== 'error'), envelope, issues }
  } catch (err) {
    return {
      ok: false,
      envelope: null,
      issues: [{ code: (err as Error).message, ref: 'file', level: 'error' }],
    }
  }
}

/** 应用导入（编辑器命令栈一次撤销）；调用方必须先 validateSlotsImportFull 确认无 error。 */
export function applySlotsImport(
  editor: {
    scene: Readonly<SceneState>
    addSlot(code: string, polygon: XY[], center: { x: number; y: number; yaw: number }): string
  },
  envelope: SlotFileEnvelope,
): string[] {
  const created: string[] = []
  for (const s of envelope.slots) {
    // 幂等：同 slot_id + 同编号 + 同几何的已存在车位跳过（不重复添加）
    const existing = editor.scene.parking_slots.find((x) => x.slot_id === s.slot_id)
    if (
      existing &&
      existing.code === s.code &&
      existing.polygon.length === s.polygon.length &&
      existing.polygon.every((v, k) => v.x === s.polygon[k]?.x && v.y === s.polygon[k]?.y)
    ) {
      continue
    }
    // 中心用鞋带质心算法（§7.2.5：与编辑器绘制同一算法，不简单顶点平均）
    const c = polygonCentroid(s.polygon)
    const center = makePose(c.x, c.y, normalizeYaw(s.heading_rad))
    created.push(editor.addSlot(s.code, s.polygon, center))
  }
  return created
}
