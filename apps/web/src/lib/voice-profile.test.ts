import { describe, expect, it } from 'vitest'
import {
  VOICE_REPEAT_INTERVAL_S,
  VOICE_TEXT,
  decideVoice,
  obstacleVoice,
  runningVoice,
  voiceKey,
  type VoiceInput,
} from './voice-profile'

const BASE: VoiceInput = {
  vehicleId: 'firebot-sim-uat-01',
  bootId: 'boot-1',
  missionId: 'm1',
  missionKind: 'PATROL',
  phase: 'EXECUTING',
  goalEpoch: '0',
  safetyEvent: null,
  now: 1_000,
  lastAnnounce: null,
}

describe('voice profile mapping (W2-V)', () => {
  it('PATROL and RETURN_HOME run with V1; NAVIGATE_TO_POINT with V3', () => {
    expect(runningVoice('PATROL')).toBe('V1')
    expect(runningVoice('RETURN_HOME')).toBe('V1')
    expect(runningVoice('NAVIGATE_TO_POINT')).toBe('V3')
    expect(runningVoice(null)).toBeNull()
  })

  it('obstacle voice is defined only for PATROL / RETURN_HOME (V2); navigation obstacle voice stays undefined', () => {
    expect(obstacleVoice('PATROL')).toBe('V2')
    expect(obstacleVoice('RETURN_HOME')).toBe('V2')
    expect(obstacleVoice('NAVIGATE_TO_POINT')).toBeNull()
  })

  it('RUNNING patrol announces V1 once, then repeats only after the interval (steady policy)', () => {
    const first = decideVoice(BASE)
    expect(first.announce).toBe(true)
    expect(first.code).toBe('V1')
    expect(first.text).toBe(VOICE_TEXT.V1)
    const within = decideVoice({
      ...BASE,
      now: BASE.now + (VOICE_REPEAT_INTERVAL_S - 1) * 1000,
      lastAnnounce: { key: first.key!, at: BASE.now, code: 'V1' },
    })
    expect(within.announce).toBe(false)
    expect(within.repeat).toBe(true)
    const after = decideVoice({
      ...BASE,
      now: BASE.now + (VOICE_REPEAT_INTERVAL_S + 0.1) * 1000,
      lastAnnounce: { key: first.key!, at: BASE.now, code: 'V1' },
    })
    expect(after.announce).toBe(true)
  })

  it('obstacle WAITING switches to V2; clearing the obstacle and resuming EXECUTING switches back to V1 (announces again)', () => {
    const run = decideVoice(BASE)
    expect(run.announce).toBe(true)
    const obstacle = decideVoice({ ...BASE, phase: 'WAITING_OBSTACLE' })
    expect(obstacle.code).toBe('V2')
    expect(obstacle.announce).toBe(true)
    const resumed = decideVoice({
      ...BASE,
      lastAnnounce: { key: obstacle.key!, at: BASE.now, code: 'V2' },
    })
    // V1 再次播报（切换事件）；同一事件键去重只针对连续同键播报
    expect(resumed.code).toBe('V1')
    expect(resumed.announce).toBe(true)
    expect(resumed.key).not.toBe(obstacle.key)
  })

  it('a navigation mission in WAITING_OBSTACLE plays NOTHING (专用语音未定义，不误播“停止巡检”)', () => {
    const d = decideVoice({ ...BASE, missionKind: 'NAVIGATE_TO_POINT', phase: 'WAITING_OBSTACLE' })
    expect(d.code).toBeNull()
    expect(d.announce).toBe(false)
  })

  it('the same (vehicle,boot,mission,goal,phase_epoch,code) never re-announces from a reconnect', () => {
    const first = decideVoice(BASE)
    expect(first.announce).toBe(true)
    const replay = decideVoice({
      ...BASE,
      now: BASE.now + 2000,
      lastAnnounce: { key: first.key!, at: BASE.now, code: 'V1' },
    })
    expect(replay.announce).toBe(false)
  })

  it('a goal epoch change is a NEW event even in the same phase', () => {
    const first = decideVoice(BASE)
    const nextGoal = decideVoice({ ...BASE, goalEpoch: '1' })
    expect(nextGoal.announce).toBe(true)
    expect(nextGoal.key).not.toBe(first.key)
  })

  it('terminal / pause / boot change stops the loop and plays nothing (never replays old states)', () => {
    for (const phase of ['SUCCEEDED', 'FAILED', 'CANCELLED', 'PAUSED', 'NEEDS_REVIEW']) {
      const d = decideVoice({ ...BASE, phase })
      expect(d.announce).toBe(false)
      expect(d.code).toBeNull()
    }
    const bootChanged = decideVoice({ ...BASE, bootId: 'boot-2' })
    expect(bootChanged.announce).toBe(true) // 新 boot 是有效新事件，但旧循环停止由调用方处理
    const noMission = decideVoice({ ...BASE, missionId: null })
    expect(noMission.announce).toBe(false)
  })

  it('DISPATCHED / ACCEPTED phases do not announce (RUNNING 才开始播)', () => {
    for (const phase of ['DISPATCHED', 'ACCEPTED']) {
      expect(decideVoice({ ...BASE, phase }).announce).toBe(false)
    }
  })

  it('safety event outranks everything but has no contract text yet (silent, no fake emergency voice)', () => {
    const d = decideVoice({ ...BASE, safetyEvent: 'ESTOP_ACTIVE' })
    expect(d.announce).toBe(false)
    expect(d.code).toBeNull()
  })

  it('voiceKey is unique per code and stable across calls', () => {
    expect(voiceKey('v1', 'b1', 'm1', '0', 'V1')).toBe(voiceKey('v1', 'b1', 'm1', '0', 'V1'))
    expect(voiceKey('v1', 'b1', 'm1', '0', 'V1')).not.toBe(voiceKey('v1', 'b1', 'm1', '0', 'V2'))
    expect(voiceKey('v1', 'b1', 'm1', '1', 'V1')).not.toBe(voiceKey('v1', 'b1', 'm1', '0', 'V1'))
  })
})
