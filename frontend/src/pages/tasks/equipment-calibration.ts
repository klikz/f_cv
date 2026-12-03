import type { EquipmentParams } from '@/hooks/use-tasks'

/** Kalibrlash natijasi: sikl maydonlari takrorlanuvchi harakat topilmasa bo'lmaydi. */
export type Calibration = {
  motion_threshold: number
  max_pause_sec: number | null
  stop_level: number
  run_level: number
  period_sec: number | null
  returns_per_cycle?: number
  peak_min_height?: number
  peak_min_distance_sec?: number
  reference_cycle_sec?: number
  home_exit_threshold?: number | null
  home_return_threshold?: number | null
}

/** Kalibrlash natijasini parametrlarga qo'llash (dialogdagi "eski → yangi" ham shundan). */
export function applyCalibration(p: EquipmentParams, c: Calibration): EquipmentParams {
  const n = { ...p, motion_threshold: c.motion_threshold }
  if (c.max_pause_sec != null) {
    n.max_pause_sec = c.max_pause_sec
    n.min_off_sec = Math.max(p.min_off_sec, Math.ceil(c.max_pause_sec * 1.5))
  }
  if (c.returns_per_cycle != null) n.returns_per_cycle = c.returns_per_cycle
  if (c.peak_min_height != null) n.peak_min_height = c.peak_min_height
  if (c.peak_min_distance_sec != null) n.peak_min_distance_sec = c.peak_min_distance_sec
  if (c.home_exit_threshold != null && c.home_return_threshold != null) {
    n.home_exit_threshold = c.home_exit_threshold
    n.home_return_threshold = c.home_return_threshold
  }
  if (!p.auto_reference && c.reference_cycle_sec != null) n.reference_cycle_sec = c.reference_cycle_sec
  return n
}
