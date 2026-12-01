// W2-V: 语音投影循环。只消费任务反馈状态：重连不回放、状态失效停止上一循环、
// 稳态按 SIM 参数间隔重复。浏览器 TTS 仅“试听”（带非执行标记），不控制车辆。
import { onUnmounted, ref, watch } from 'vue'
import {
  VOICE_REPEAT_INTERVAL_S,
  VOICE_TEXT,
  decideVoice,
  type VoiceCode,
  type VoiceDecision,
  type VoiceInput,
} from '@/lib/voice-profile'

export interface VoiceAnnouncer {
  decision: Readonly<import('vue').Ref<VoiceDecision | null>>
  /** 试听：浏览器语音合成预览（明确非车载）；无 speechSynthesis 时静默返回 false */
  audition: (code: VoiceCode) => boolean
}

export function useVoiceAnnouncer(
  getInput: () => Omit<VoiceInput, 'now' | 'lastAnnounce'> | null,
): VoiceAnnouncer {
  const decision = ref<VoiceDecision | null>(null)
  const last = ref<VoiceInput['lastAnnounce']>(null)
  let timer: number | undefined

  function tick(): void {
    const input = getInput()
    if (!input) {
      decision.value = null
      last.value = null // 状态失效：停止上一循环
      return
    }
    const d = decideVoice({ ...input, now: Date.now(), lastAnnounce: last.value })
    decision.value = d
    if (d.announce && d.code) last.value = { key: d.key!, at: Date.now(), code: d.code }
    if (timer) window.clearTimeout(timer)
    timer = undefined
    if (d.repeat && d.code) timer = window.setTimeout(tick, VOICE_REPEAT_INTERVAL_S * 1000)
  }

  function audition(code: VoiceCode): boolean {
    if (typeof window === 'undefined' || !('speechSynthesis' in window)) return false
    const u = new SpeechSynthesisUtterance(VOICE_TEXT[code])
    u.lang = 'zh-CN'
    window.speechSynthesis.cancel()
    window.speechSynthesis.speak(u)
    return true
  }

  const stop = watch(getInput, () => tick(), { immediate: true })

  onUnmounted(() => {
    if (timer) window.clearTimeout(timer)
    stop()
  })

  return { decision, audition }
}
