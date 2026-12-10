/** V2 usuli yordamchilari: kalibrlash (cv_grok `calibrate.ts` ko'chirmasi) va parametrlar. */
import type { EquipmentParams, V2Config } from '@/hooks/use-tasks'

export function v2Of(p: EquipmentParams): V2Config {
  return p.v2 as V2Config
}

type ScoreSample = { t: number; value: number }
export type V2Calibration = { threshold: number; runningLow: number; stoppedHigh: number; separated: boolean }

const FLOOR = 1e-4

function quantile(values: number[], q: number): number {
  const sorted = [...values].sort((a, b) => a - b)
  if (!sorted.length) return Number.NaN
  const position = (sorted.length - 1) * q
  const low = Math.floor(position)
  const high = Math.ceil(position)
  return sorted[low] + (sorted[high] - sorted[low]) * (position - low)
}

/** Har `windowSeconds` oynaning cho'qqi qiymati. */
export function windowPeaks(samples: ScoreSample[], windowSeconds: number): number[] {
  if (!samples.length || windowSeconds <= 0) return []
  const start = samples[0].t
  const peaks = new Map<number, number>()
  for (const s of samples) {
    const i = Math.floor((s.t - start) / windowSeconds)
    peaks.set(i, Math.max(peaks.get(i) ?? 0, s.value))
  }
  return [...peaks.values()]
}

/** Chegara: eng sokin ishlash oynasi (cho'qqilar p10) va eng shovqinli to'xtash oynasi (p99) o'rtasi, log shkalada. */
export function calibrateThreshold(running: ScoreSample[], stopped: ScoreSample[], cycleSeconds: number): V2Calibration | null {
  const rp = windowPeaks(running, cycleSeconds)
  const sp = windowPeaks(stopped, cycleSeconds)
  if (rp.length < 3 || sp.length < 3) return null
  const runningLow = Math.max(FLOOR, quantile(rp, 0.1))
  const stoppedHigh = Math.max(FLOOR, quantile(sp, 0.99))
  const threshold = Math.exp((Math.log(runningLow) + Math.log(stoppedHigh)) / 2)
  return { threshold: Math.min(1, Math.max(0.001, Number(threshold.toFixed(4)))), runningLow, stoppedHigh, separated: runningLow > stoppedHigh }
}

/** Worker bilan bir xil impuls sanog'i (histerezis 0.7, min oraliq 0.3 s). */
export function countPulses(samples: ScoreSample[], threshold: number, release = 0.7, minGap = 0.3): number {
  let active = false
  let last = -Infinity
  let pulses = 0
  for (const s of samples) {
    if (active) {
      if (s.value < threshold * release) active = false
      continue
    }
    if (s.value < threshold) continue
    active = true
    if (s.t - last < minGap) continue
    last = s.t
    pulses += 1
  }
  return pulses
}
