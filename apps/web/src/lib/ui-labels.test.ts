import { describe, expect, it } from 'vitest'
import { commandNameLabel, detailFieldLabel, formatAuditActionParts } from './ui-labels'

describe('ui-labels 中文优先解析（操作日志 & 数据分析）', () => {
  it('优先显示中文按钮名称，将英文动作码保留为弱化编码', () => {
    const p1 = formatAuditActionParts('UI_CLICK_BTN_GENERIC', '连接视频')
    expect(p1.title).toBe('连接视频')
    expect(p1.code).toBe('UI_CLICK_BTN_GENERIC')

    const p2 = formatAuditActionParts('UI_CLICK_ENABLE_VIDEO_STREAM', '按需开启 监控相机 (RGB)')
    expect(p2.title).toBe('按需开启 监控相机 (RGB)')
    expect(p2.code).toBe('UI_CLICK_ENABLE_VIDEO_STREAM')

    const p3 = formatAuditActionParts('CLOUD_LINK_ENABLED', '')
    expect(p3.title).toBe('开启云端总开关')
    expect(p3.code).toBe('CLOUD_LINK_ENABLED')
  })

  it('控制指令与详情字段全部支持中文映射', () => {
    expect(commandNameLabel('V1_NAVIGATE')).toBe('前往目标车位')
    expect(commandNameLabel('V1_SPOT_RETURN')).toBe('车位返回（左移退位）')
    expect(detailFieldLabel('confirmation_state')).toBe('二次确认状态')
    expect(detailFieldLabel('after_json')).toBe('详细上下文数据')
  })
})
