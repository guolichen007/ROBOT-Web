import { describe, expect, it } from 'vitest'
import {
  applySlotsImport,
  exportSlotsEnvelope,
  parseSlotsFile,
  SLOT_FILE_SCHEMA,
  validateSlotsImportFull,
  type SlotFileEnvelope,
} from '@/lib/slot-file'
import { SceneEditor, makePose, polygonCentroid, type SceneState } from '@/lib/scene-editor'
import { NavMapGrid } from '@/lib/nav-map'

function blank(): SceneState {
  return {
    scene_id: 'a1000000-0000-4000-8000-000000000001',
    scene_version: 4,
    base_scene_version: 3,
    status: 'DRAFT',
    site_code: 'SIM_GAZEBO',
    nav_map: {
      map_code: 'SIM_GAZEBO_R002',
      map_version: 'sim-1',
      frame_id: 'map',
      resolution_m_per_px: 0.05,
      origin: makePose(-10, -10, 0),
      width_px: 400,
      height_px: 400,
      image_sha256: '1'.repeat(64),
      yaml_sha256: '2'.repeat(64),
      map_checksum: 'sim-gazebo-r002-v1',
      occupied_thresh: 0.65,
      free_thresh: 0.196,
      negate: 0,
    },
    points: [],
    parking_slots: [],
    routes: [],
    corridors: [],
  }
}

function boundsGrid(): NavMapGrid {
  return new NavMapGrid(
    {
      image: 'sim.pgm',
      resolution: 0.05,
      origin: { x: -10, y: -10, yaw: 0 },
      negate: 0,
      occupied_thresh: 0.65,
      free_thresh: 0.196,
      mode: 'trinary',
    },
    400,
    400,
  )
}

const rect = (x0: number, y0: number, x1: number, y1: number) => [
  { x: x0, y: y0 },
  { x: x1, y: y0 },
  { x: x1, y: y1 },
  { x: x0, y: y1 },
]

function seededEditor(): SceneEditor {
  const ed = new SceneEditor(blank(), boundsGrid())
  ed.addSlot('S-01', rect(1, 1, 3, 5), makePose(2, 3, 0))
  return ed
}

describe('exportSlotsEnvelope（§7.4 版本化 envelope）', () => {
  it('round-trip：导出 → 解析 → 几何/编号/方向一致', () => {
    const ed = seededEditor()
    const env = exportSlotsEnvelope(ed.scene)
    expect(env.schema).toBe(SLOT_FILE_SCHEMA)
    expect(env.schema_version).toBe(1)
    expect(env.map_identity).toEqual({ map_code: 'SIM_GAZEBO_R002', map_checksum: 'sim-gazebo-r002-v1' })
    expect(env.scene_version).toBe(4)
    expect(env.slots).toHaveLength(1)
    const s = env.slots[0]
    expect(s.code).toBe('S-01')
    expect(s.polygon).toEqual(rect(1, 1, 3, 5))
    expect(s.heading_rad).toBe(0)
    expect(s.enabled).toBe(true)
    // 解析回 envelope 一致
    const parsed = parseSlotsFile(JSON.stringify(env))
    expect(parsed).toEqual(env)
  })
})

describe('parseSlotsFile 负例（fail-closed）', () => {
  it('坏 JSON / schema 不符 / 版本不支持 / map identity 缺失 / scene_version 非法', () => {
    expect(() => parseSlotsFile('{oops')).toThrow('SLOT_FILE_INVALID_JSON')
    expect(() =>
      parseSlotsFile(
        JSON.stringify({ schema: 'other', schema_version: 1, map_identity: {}, scene_version: 1, slots: [] }),
      ),
    ).toThrow('SLOT_FILE_SCHEMA_MISMATCH')
    expect(() =>
      parseSlotsFile(
        JSON.stringify({
          schema: SLOT_FILE_SCHEMA,
          schema_version: 99,
          map_identity: {},
          scene_version: 1,
          slots: [],
        }),
      ),
    ).toThrow('SLOT_FILE_VERSION_UNSUPPORTED')
    expect(() =>
      parseSlotsFile(
        JSON.stringify({
          schema: SLOT_FILE_SCHEMA,
          schema_version: 1,
          map_identity: { map_code: '', map_checksum: '' },
          scene_version: 1,
          slots: [],
        }),
      ),
    ).toThrow('SLOT_FILE_MAP_IDENTITY_MISSING')
    expect(() =>
      parseSlotsFile(
        JSON.stringify({
          schema: SLOT_FILE_SCHEMA,
          schema_version: 1,
          map_identity: { map_code: 'x', map_checksum: 'y' },
          scene_version: -1,
          slots: [],
        }),
      ),
    ).toThrow('SLOT_FILE_SCENE_VERSION_INVALID')
  })
})

describe('validateSlotsImportFull（map 身份/编号/polygon/越界 fail-closed）', () => {
  const good: SlotFileEnvelope = {
    schema: SLOT_FILE_SCHEMA,
    schema_version: 1,
    map_identity: { map_code: 'SIM_GAZEBO_R002', map_checksum: 'sim-gazebo-r002-v1' },
    scene_version: 4,
    slots: [
      {
        slot_id: 'b2000000-0000-4000-8000-000000000002',
        code: 'S-02',
        polygon: rect(0, 0, 2, 2),
        heading_rad: 0.5,
        enabled: true,
      },
    ],
  }

  it('合法内容 → ok，无 error', () => {
    const r = validateSlotsImportFull(seededEditor().scene, JSON.stringify(good), boundsGrid())
    expect(r.ok).toBe(true)
    expect(r.issues.filter((i) => i.level === 'error')).toHaveLength(0)
  })

  it('map checksum 不符 → error，拒绝导入', () => {
    const r = validateSlotsImportFull(
      seededEditor().scene,
      JSON.stringify({ ...good, map_identity: { ...good.map_identity, map_checksum: 'other-checksum' } }),
      boundsGrid(),
    )
    expect(r.ok).toBe(false)
    expect(r.issues.some((i) => i.code === 'SLOT_IMPORT_MAP_CHECKSUM_MISMATCH')).toBe(true)
  })

  it('重复编号 / 无效 polygon / 越界顶点 → error', () => {
    const ed = seededEditor()
    const dup = { ...good, slots: [{ ...good.slots[0], slot_id: 'b3', code: 'S-01' }] }
    expect(validateSlotsImportFull(ed.scene, JSON.stringify(dup), boundsGrid()).ok).toBe(false)
    const badPoly = {
      ...good,
      slots: [{ ...good.slots[0], slot_id: 'b4', code: 'S-03', polygon: rect(0, 0, 2, 2).slice(0, 2) }],
    }
    expect(validateSlotsImportFull(ed.scene, JSON.stringify(badPoly), boundsGrid()).ok).toBe(false)
    const outside = {
      ...good,
      slots: [{ ...good.slots[0], slot_id: 'b5', code: 'S-04', polygon: rect(100, 100, 102, 102) }],
    }
    const r = validateSlotsImportFull(ed.scene, JSON.stringify(outside), boundsGrid())
    expect(r.ok).toBe(false)
    expect(r.issues.some((i) => i.code === 'SLOT_IMPORT_VERTEX_OUTSIDE_NAV_MAP')).toBe(true)
  })
})

describe('applySlotsImport（确认后一次写入；质心一致）', () => {
  it('导入后车位与导出文件几何一致，中心为鞋带质心', () => {
    const ed = seededEditor()
    const env: SlotFileEnvelope = {
      schema: SLOT_FILE_SCHEMA,
      schema_version: 1,
      map_identity: { map_code: 'SIM_GAZEBO_R002', map_checksum: 'sim-gazebo-r002-v1' },
      scene_version: 4,
      slots: [
        {
          slot_id: 'b2000000-0000-4000-8000-000000000002',
          code: 'S-02',
          polygon: rect(0, 0, 2, 4),
          heading_rad: 0.25,
          enabled: true,
        },
      ],
    }
    const r = validateSlotsImportFull(ed.scene, JSON.stringify(env), boundsGrid())
    expect(r.ok).toBe(true)
    const before = ed.scene.parking_slots.length
    const created = applySlotsImport(ed, env)
    expect(created).toHaveLength(1)
    expect(ed.scene.parking_slots).toHaveLength(before + 1)
    const s = ed.scene.parking_slots.find((x) => x.code === 'S-02')!
    expect(s.polygon).toEqual(rect(0, 0, 2, 4))
    const c = polygonCentroid(rect(0, 0, 2, 4))
    expect(s.center.x).toBeCloseTo(c.x, 9)
    expect(s.center.y).toBeCloseTo(c.y, 9)
    expect(s.center.yaw).toBeCloseTo(0.25, 9)
    // 一次撤销回到导入前
    ed.undo()
    expect(ed.scene.parking_slots).toHaveLength(before)
  })

  it('幂等：同文件重复导入跳过已存在车位，不重复添加', () => {
    const ed = seededEditor()
    const env = exportSlotsEnvelope(ed.scene)
    const r = validateSlotsImportFull(ed.scene, JSON.stringify(env), boundsGrid())
    expect(r.ok).toBe(true)
    const created = applySlotsImport(ed, env)
    expect(created).toHaveLength(0)
    expect(ed.scene.parking_slots).toHaveLength(1)
  })
})
