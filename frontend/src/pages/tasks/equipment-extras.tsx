import type { ECharts } from 'echarts'
import { Camera, Crosshair, Footprints, Loader2, Sparkles, Wand2, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { baseOption, Chart, useChartTheme } from '@/components/common/chart'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import type { EquipmentParams } from '@/hooks/use-tasks'
import type { Point } from '@/lib/types'
import { api } from '@/lib/api'
import { notify } from '@/lib/notify'
import { cn } from '@/lib/utils'
import { applyCalibration, type Calibration } from './equipment-calibration'

// t, harakat % (nuqta kuzatuvida — A dan masofa), tayanchdan farq %, holat, [x, y] — nuqta kuzatuvida
type SignalPoint = [number, number, number, string, (number | null)?, (number | null)?]
/** Nuqta kuzatuvi: etalon sikldan olingan pozitsiyalar */
export type TeachResult = { waypoints: Point[]; tolerance_pct: number; duration_sec: number; stroke: number; warning: string | null }
type CycleMark = { start: number; end: number; duration: number; micro: boolean }
type PreviewSummary = {
  run_seconds: number
  stop_seconds: number
  utilization_pct: number | null
  cycles: number
  avg_cycle_sec: number | null
  micro_stops: number
  reference_cycle_sec: number | null
  mode: string
}
type Preview = { intervals: [string, number, number][]; cycles: CycleMark[]; summary: PreviewSummary | null }
type Range = [number, number]

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const h = setTimeout(() => setV(value), ms)
    return () => clearTimeout(h)
  }, [value, ms])
  return v
}

const fmtSec = (s: number) => (s < 60 ? `${s.toFixed(1)} s` : `${Math.floor(s / 60)} daq ${Math.round(s % 60)} s`)

/**
 * Jonli signal grafigi: harakat %, chegara chizig'i, holat fonida, sikllar belgilari.
 * - "Sinov" ko'rinishi: saqlanmagan sozlama oxirgi daqiqalar signalida qanday natija berishi (backend replay).
 * - "Kalibrlash": grafik to'xtatiladi, foydalanuvchi oraliqlarni belgilab "ishlayapti" / "to'xtagan" deydi.
 * - Nuqta kuzatuvi usulida: signal — nuqtaning A dan masofasi; "Etalon" — bitta to'liq siklni belgilab
 *   pozitsiyalarni olish (backend `/keypoint/teach`).
 */
export function EquipmentSignal({
  cameraId,
  config,
  previewable,
  stale,
  onThreshold,
  onCalibrate,
  hasWaypoints = false,
  onTeach,
  pendingMethod = null,
}: {
  cameraId: number
  config: EquipmentParams & { kp_waypoints?: Point[] | null }
  previewable: boolean
  stale: boolean
  onThreshold: (v: number) => void
  onCalibrate: (c: Calibration) => void
  /** Nuqta kuzatuvi: saqlangan yoki tahrirdagi etalon bor (grafik birligi — yo'l %) */
  hasWaypoints?: boolean
  onTeach?: (r: TeachResult) => void
  /** Hisoblash usuli tanlovi o'zgargan, hali saqlanmagan: eski usul signali ko'rsatilmaydi */
  pendingMethod?: { from: string; to: string } | null
}) {
  const kp = config.method === 'keypoint'
  const t = useChartTheme()
  const [win, setWin] = useState(300)
  const [view, setView] = useState<'auto' | 'live' | 'preview'>('auto')
  const mode = view === 'auto' ? (previewable ? 'preview' : 'live') : view
  const [cal, setCal] = useState<{ sel: Range | null; run: Range | null; stop: Range | null } | null>(null)
  const [teaching, setTeaching] = useState(false)
  const [calBusy, setCalBusy] = useState(false)
  const [calResult, setCalResult] = useState<Calibration | null>(null)
  const frozen = cal !== null
  const chartRef = useRef<ECharts | null>(null)

  const { data } = useQuery({
    queryKey: ['eq-signal', cameraId, win],
    queryFn: () => api.get<{ points: SignalPoint[] }>(`/cameras/${cameraId}/equipment/signal`, { query: { seconds: win, max_points: 1200 } }),
    refetchInterval: frozen ? false : 1000,
  })
  const { data: cycles } = useQuery({
    queryKey: ['eq-cycles', cameraId, win],
    queryFn: () => api.get<CycleMark[]>(`/cameras/${cameraId}/equipment/cycles`, { query: { seconds: win } }),
    refetchInterval: frozen ? false : 2000,
  })
  const dparams = useDebounced(config, 400)
  const { data: preview, isFetching: previewLoading } = useQuery({
    queryKey: ['eq-preview', cameraId, win, JSON.stringify(dparams)],
    queryFn: () => api.post<Preview>(`/cameras/${cameraId}/equipment/preview`, { params: dparams, seconds: win }),
    enabled: mode === 'preview',
    refetchInterval: frozen ? false : 5000,
    placeholderData: keepPreviousData,
    retry: false,
  })
  const pts = useMemo(() => data?.points ?? [], [data])
  const thr = config.motion_threshold

  const live = useMemo(() => {
    const r = pts.filter((p) => p[3] === 'r').length
    const st = pts.filter((p) => p[3] === 's').length
    return { util: r + st ? Math.round((r / (r + st)) * 1000) / 10 : null, cycles: cycles?.length ?? 0 }
  }, [pts, cycles])

  const option = useMemo(() => {
    const motion = pts.map((p) => [p[0] * 1000, p[1]])
    const home = pts.map((p) => [p[0] * 1000, p[2]])
    const color = (s: string) => (s === 'r' || s === 'running' ? t.success : t.danger)
    // holat fonida (yashil — ishlayapti, qizil — to'xtagan): haqiqiy yoki sinov natijasi
    const areas: object[][] = []
    if (mode === 'preview' && preview) {
      for (const [st, a, b] of preview.intervals) if (st !== 'unknown') areas.push([{ xAxis: a * 1000, itemStyle: { color: color(st) } }, { xAxis: b * 1000 }])
    } else {
      let cur: string | null = null
      let start = 0
      for (const p of pts) {
        if (p[3] !== cur) {
          if (cur && cur !== 'u') areas.push([{ xAxis: start, itemStyle: { color: color(cur) } }, { xAxis: p[0] * 1000 }])
          cur = p[3]
          start = p[0] * 1000
        }
      }
      if (cur && cur !== 'u' && pts.length) areas.push([{ xAxis: start, itemStyle: { color: color(cur) } }, { xAxis: pts[pts.length - 1][0] * 1000 }])
    }
    // kalibrlash belgilari
    const mark = (r: Range | null, c: string, name: string) =>
      r ? [[{ name, xAxis: r[0] * 1000, itemStyle: { color: c, opacity: 0.28 }, label: { show: true, position: 'insideTop', color: c, fontSize: 11 } }, { xAxis: r[1] * 1000 }]] : []
    if (cal) areas.push(...mark(cal.run, t.success, 'Ishlayapti'), ...mark(cal.stop, t.danger, "To'xtagan"), ...mark(cal.sel, t.warning, kp ? 'Etalon sikl' : 'Belgilangan'))
    // nuqta kuzatuvi: kuzatuv yo'qolgan kadrlar — uzilish (null)
    const kpMotion = kp ? pts.map((p) => [p[0] * 1000, p.length > 4 && p[4] == null ? null : p[1]]) : motion
    const tol = config.kp_tolerance_pct
    const kpLine = kp && hasWaypoints ? [{ yAxis: tol, lineStyle: { color: t.warning, type: 'dashed', width: 2 }, label: { formatter: `A — bardosh ${tol}%`, color: t.warning } }] : []
    const cyc = mode === 'preview' ? (preview?.cycles ?? []) : (cycles ?? [])
    const b = baseOption(t)
    return {
      ...b,
      grid: { left: 36, right: 12, top: 12, bottom: 22 },
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => (v == null ? "yo'qolgan" : `${v?.toFixed?.(1)}%`) },
      xAxis: { ...b.xAxis, type: 'time', axisLabel: { ...b.xAxis.axisLabel, formatter: '{HH}:{mm}:{ss}' } },
      yAxis: { ...b.yAxis, type: 'value', min: 0, max: (v: { max: number }) => (kp ? Math.max(hasWaypoints ? 110 : 5, Math.ceil(v.max * 1.1)) : Math.max(thr * 2, Math.ceil(v.max * 1.1))) },
      series: [
        {
          name: kp ? (hasWaypoints ? "A dan masofa (yo'l %)" : 'Siljish (kadr %)') : 'Harakat %',
          type: 'line',
          showSymbol: false,
          connectNulls: false,
          data: kpMotion,
          lineStyle: { width: 1.5 },
          markLine: {
            symbol: 'none',
            silent: true,
            data: kp ? kpLine : [{ yAxis: thr, lineStyle: { color: t.warning, type: 'dashed', width: 2 }, label: { formatter: `chegara ${thr}%`, color: t.warning } }],
          },
          markArea: { silent: true, itemStyle: { opacity: mode === 'preview' ? 0.12 : 0.08 }, data: areas },
        },
        ...(!kp && config.cycle_mode === 'home' ? [{ name: 'Tayanchdan farq %', type: 'line', showSymbol: false, data: home, lineStyle: { width: 1, type: 'dotted' } }] : []),
        {
          name: 'Sikl',
          type: 'scatter',
          symbolSize: 7,
          data: cyc.map((c) => ({ value: [c.end * 1000, 0], itemStyle: { color: c.micro ? t.danger : t.series[2] } })),
          tooltip: { formatter: (p: { dataIndex: number }) => `Sikl: ${cyc[p.dataIndex]?.duration.toFixed(2)} s` },
        },
      ],
    }
  }, [pts, cycles, preview, mode, cal, thr, t, config.cycle_mode, kp, hasWaypoints, config.kp_tolerance_pct])

  // kalibrlash: grafik ustidagi shaffof qatlamda sudrab oraliq belgilash (piksel → vaqt — echarts koordinatasi)
  const dragFrom = useRef<number | null>(null)
  const toTime = (e: ReactPointerEvent<HTMLDivElement>) => {
    const c = chartRef.current
    if (!c) return null
    const v = c.convertFromPixel({ xAxisIndex: 0 }, e.clientX - e.currentTarget.getBoundingClientRect().left) as unknown
    return typeof v === 'number' && Number.isFinite(v) ? v / 1000 : null
  }
  const setSel = (a: number, b: number) => setCal((c) => (c ? { ...c, sel: a < b ? [a, b] : [b, a] } : c))
  const onDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    const v = toTime(e)
    if (v == null) return
    e.currentTarget.setPointerCapture(e.pointerId)
    dragFrom.current = v
  }
  const onMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const v = dragFrom.current != null ? toTime(e) : null
    if (v != null && dragFrom.current != null && Math.abs(v - dragFrom.current) > 0.5) setSel(dragFrom.current, v)
  }
  const onUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    const v = toTime(e)
    if (v != null && dragFrom.current != null && Math.abs(v - dragFrom.current) > 0.5) setSel(dragFrom.current, v)
    dragFrom.current = null
  }

  const assign = (k: 'run' | 'stop') => setCal((c) => (c && c.sel ? { ...c, [k]: c.sel, sel: null } : c))
  const runCalibrate = async () => {
    if (!cal?.run) return
    setCalBusy(true)
    try {
      setCalResult(await api.post<Calibration>(`/cameras/${cameraId}/equipment/calibrate`, { run: cal.run, stop: cal.stop }))
    } catch (e) {
      notify.error("Kalibrlab bo'lmadi", e)
    } finally {
      setCalBusy(false)
    }
  }

  const runTeach = async () => {
    if (!cal?.sel || !onTeach) return
    setTeaching(true)
    try {
      const r = await api.post<TeachResult>(`/cameras/${cameraId}/equipment/keypoint/teach`, { start: cal.sel[0], end: cal.sel[1] })
      onTeach(r)
      setCal(null)
      setView('auto')
      notify.success(`Etalon olindi: ${r.waypoints.length} ta pozitsiya, sikl ≈ ${r.duration_sec} s`, "Kadrda pozitsiyalarni surib tuzatish mumkin. Sinov ko'rinishida natijani tekshiring va saqlang.")
      if (r.warning) notify.warning(r.warning)
    } catch (e) {
      notify.error("Etalonni olib bo'lmadi", e)
    } finally {
      setTeaching(false)
    }
  }

  const ps = preview?.summary
  if (pendingMethod)
    return (
      <div className="flex h-full flex-col items-center justify-center gap-1 text-center text-sm">
        <span className="font-medium">
          Hisoblash usuli: {pendingMethod.from} → {pendingMethod.to}
        </span>
        <span className="max-w-xl text-xs text-muted-foreground">
          Saqlang — «{pendingMethod.from}» hisobi to'liq to'xtaydi, uning signali tozalanadi va shu yerda «{pendingMethod.to}» signali chiqa boshlaydi.
        </span>
      </div>
    )
  return (
    <div className="flex h-full flex-col gap-1">
      <div className="flex items-center justify-between gap-2 px-1 text-xs text-muted-foreground">
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex shrink-0 rounded-md border p-0.5">
            {(['live', 'preview'] as const).map((m) => (
              <button
                key={m}
                type="button"
                className={cn('rounded px-1.5', mode === m && 'bg-accent text-foreground')}
                onClick={() => setView(m)}
                title={m === 'preview' ? "Saqlanmagan sozlamani oxirgi daqiqalar signalida sinash" : 'Hozirgi saqlangan sozlama natijasi'}
              >
                {m === 'live' ? 'Haqiqiy' : 'Sinov'}
              </button>
            ))}
          </div>
          <span className="num truncate">
            {mode === 'preview' ? (
              ps ? (
                <>
                  <span className="text-foreground">Sinov:</span> {ps.cycles} sikl · ish {ps.utilization_pct ?? '—'}%{ps.avg_cycle_sec ? ` · o'rtacha ${ps.avg_cycle_sec} s` : ''}
                  {ps.micro_stops ? ` · mikro ${ps.micro_stops}` : ''}
                  {!kp && config.cycle_mode === 'home' && ps.mode === 'peaks' ? " · (tayanch kadr yo'q — cho'qqilar)" : ''}
                  {kp && ps.mode === 'off' ? ' · (etalon yo\'q — sikl sanalmaydi)' : ''}
                  <span className="opacity-70">
                    {' '}
                    | haqiqiy: {live.cycles} sikl · ish {live.util ?? '—'}%
                  </span>
                </>
              ) : previewLoading ? (
                'Sinalmoqda…'
              ) : (
                "Sinov natijasi yo'q"
              )
            ) : (
              <>
                {live.cycles} sikl · ish {live.util ?? '—'}% (oxirgi {fmtSec(win)})
              </>
            )}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {kp ? (
            <Button size="xs" variant={frozen ? 'default' : 'outline'} onClick={() => setCal(frozen ? null : { sel: null, run: null, stop: null })} title="Grafikda bitta to'liq siklni belgilab harakat etalonini olish">
              <Footprints /> Etalon
            </Button>
          ) : (
            <Button size="xs" variant={frozen ? 'default' : 'outline'} onClick={() => setCal(frozen ? null : { sel: null, run: null, stop: null })} title="Grafikda oraliq belgilab parametrlarni hisoblash">
              <Crosshair /> Kalibrlash
            </Button>
          )}
          {[60, 300, 900, 1800].map((s) => (
            <button key={s} type="button" className={cn('rounded px-1.5', win === s && 'bg-accent text-foreground')} onClick={() => setWin(s)}>
              {s < 120 ? `${s} s` : `${s / 60} daq`}
            </button>
          ))}
        </div>
      </div>
      {cal && kp && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-warning/40 bg-warning/5 px-2 py-1 text-xs">
          <span className="text-muted-foreground">
            {cal.sel
              ? `Belgilangan: ${fmtSec(cal.sel[1] - cal.sel[0])}. Oraliq nuqta A da turgan paytdan boshlanib, bitta sikldan keyin yana A da tugashi kerak.`
              : "Grafik to'xtatildi. Bitta to'liq siklni sudrab belgilang (A dan boshlab, A ga qaytguncha)"}
          </span>
          <div className="ml-auto flex gap-1">
            <Button size="xs" disabled={!cal.sel || teaching} onClick={() => void runTeach()}>
              {teaching ? <Loader2 className="animate-spin" /> : <Footprints />} Etalon sifatida olish
            </Button>
            <Button size="icon-xs" variant="ghost" onClick={() => setCal(null)} aria-label="Bekor qilish">
              <X />
            </Button>
          </div>
        </div>
      )}
      {cal && !kp && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-warning/40 bg-warning/5 px-2 py-1 text-xs">
          <span className="text-muted-foreground">
            {cal.sel ? 'Belgilangan oraliq — bu:' : "Grafik to'xtatildi. Sichqoncha bilan oraliqni sudrab belgilang"}
          </span>
          <Button size="xs" variant="outline" disabled={!cal.sel} onClick={() => assign('run')}>
            Ishlayapti
          </Button>
          <Button size="xs" variant="outline" disabled={!cal.sel} onClick={() => assign('stop')}>
            To'xtagan
          </Button>
          <span className="num text-muted-foreground">
            {cal.run ? `ish: ${fmtSec(cal.run[1] - cal.run[0])}` : 'ish: —'} · {cal.stop ? `to'xtash: ${fmtSec(cal.stop[1] - cal.stop[0])}` : "to'xtash: — (ixtiyoriy)"}
          </span>
          <div className="ml-auto flex gap-1">
            <Button size="xs" disabled={!cal.run || calBusy} onClick={() => void runCalibrate()}>
              {calBusy ? <Loader2 className="animate-spin" /> : <Wand2 />} Hisoblash
            </Button>
            <Button size="icon-xs" variant="ghost" onClick={() => setCal(null)} aria-label="Kalibrlashni bekor qilish">
              <X />
            </Button>
          </div>
        </div>
      )}
      {mode === 'preview' && stale && (
        <p className="px-1 text-xs text-warning">
          {kp ? "Nuqta yoki tayanch o'zgargan: sinov eski kuzatuv signalida. Aniq natija uchun avval saqlang." : "Hududlar o'zgargan: sinov eski ROI signalida. Aniq natija uchun avval saqlang."}
        </p>
      )}
      {pts.length ? (
        <div className="relative min-h-0 flex-1">
          <Chart option={option} height="100%" className="absolute inset-0" onReady={(c) => (chartRef.current = c)} />
          {frozen && <div className="absolute inset-0 cursor-crosshair touch-none" onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} />}
        </div>
      ) : (
        <div className="flex flex-1 items-center justify-center text-sm text-muted-foreground">
          {kp ? "Signal yo'q — tayanch kadr oling, nuqtani tanlab saqlang va vazifani yoqing" : "Signal yo'q — ROI chizib saqlang va vazifani yoqing"}
        </div>
      )}
      {!kp && <ThresholdPicker max={Math.max(10, ...pts.map((p) => p[1]))} value={thr} onChange={onThreshold} />}
      <CalibrationDialog
        result={calResult}
        current={config}
        onClose={() => setCalResult(null)}
        onApply={(c) => {
          onCalibrate(c)
          setCalResult(null)
          setCal(null)
          setView('auto')
        }}
      />
    </div>
  )
}

function ThresholdPicker({ value, max, onChange }: { value: number; max: number; onChange: (v: number) => void }) {
  return (
    <input
      type="range"
      min={0.1}
      max={Math.ceil(max)}
      step={0.1}
      value={value}
      onChange={(e) => onChange(Number(e.target.value))}
      className="w-full accent-warning"
      aria-label="Harakat chegarasi"
      title="Harakat chegarasi"
    />
  )
}

const CAL_ROWS: { key: keyof EquipmentParams; label: string; unit: string }[] = [
  { key: 'motion_threshold', label: 'Harakat chegarasi', unit: '%' },
  { key: 'max_pause_sec', label: 'Maks. pauza', unit: 's' },
  { key: 'min_off_sec', label: "Min. to'xtash", unit: 's' },
  { key: 'returns_per_cycle', label: 'Siklda qaytish/cho\'qqi (K)', unit: '' },
  { key: 'peak_min_height', label: "Cho'qqi balandligi", unit: '%' },
  { key: 'home_exit_threshold', label: "'Chiqdi' chegarasi", unit: '%' },
  { key: 'home_return_threshold', label: "'Qaytdi' chegarasi", unit: '%' },
  { key: 'reference_cycle_sec', label: 'Etalon sikl', unit: 's' },
]

/** Kalibrlash natijasi: eski → yangi qiymatlar; qabul qilinsa formaga yoziladi (saqlash — alohida). */
function CalibrationDialog({ result, current, onClose, onApply }: { result: Calibration | null; current: EquipmentParams; onClose: () => void; onApply: (c: Calibration) => void }) {
  const next = result ? applyCalibration(current, result) : null
  const fmt = (v: unknown, unit: string) => (v == null ? 'avto' : `${v}${unit ? ` ${unit}` : ''}`)
  return (
    <Dialog open={!!result} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Kalibrlash natijasi</DialogTitle>
          <DialogDescription>
            To'xtagan holat signali ~{result?.stop_level}%, ishlayotgan ~{result?.run_level}%.
            {result?.period_sec ? ` Sikl davri ≈ ${result.period_sec} s.` : ' Takrorlanuvchi sikl topilmadi — sikl parametrlari o\'zgarmaydi.'}
          </DialogDescription>
        </DialogHeader>
        {result && next && (
          <div className="grid grid-cols-[1fr_auto_auto_auto] gap-x-3 gap-y-1.5 text-sm">
            {CAL_ROWS.filter((r) => next[r.key] !== current[r.key]).map((r) => (
              <div key={r.key} className="contents">
                <span className="text-muted-foreground">{r.label}</span>
                <span className="num text-muted-foreground line-through">{fmt(current[r.key], r.unit)}</span>
                <span className="text-muted-foreground">→</span>
                <span className="num font-medium">{fmt(next[r.key], r.unit)}</span>
              </div>
            ))}
            {CAL_ROWS.every((r) => next[r.key] === current[r.key]) && <span className="col-span-4 text-muted-foreground">Joriy sozlamalar allaqachon mos.</span>}
          </div>
        )}
        <p className="text-xs text-muted-foreground">Qabul qilingach "Sinov" ko'rinishida natijani tekshiring, keyin saqlang.</p>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            Bekor qilish
          </Button>
          <Button onClick={() => result && onApply(result)}>Qabul qilish</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/**
 * Tayanch kadr: joriy kadrdan olish yoki avtomatik taklif (eng so'nggi tinch holat).
 * Nuqta kuzatuvida `marker` — kadrdagi kuzatiladigan nuqta va shablon kvadrati (aynan shu kadrdan kesiladi).
 */
export function HomeReference({ cameraId, value, marker, hint }: { cameraId: number; value: string | null; marker?: { point: Point | null; patch: number }; hint?: string }) {
  const qc = useQueryClient()
  const [busy, setBusy] = useState<string | null>(null)
  const [ver, setVer] = useState(0)
  const [ratio, setRatio] = useState(16 / 9)
  const take = async (fromCandidate: boolean) => {
    setBusy(fromCandidate ? 'c' : 'n')
    try {
      await api.post(`/cameras/${cameraId}/equipment/home`, undefined, { query: { from_candidate: fromCandidate }, timeoutMs: 30000 })
      notify.success('Tayanch kadr saqlandi')
      setVer((v) => v + 1)
      void qc.invalidateQueries({ queryKey: ['equipment-config', cameraId] })
      void qc.invalidateQueries({ queryKey: ['tasks', cameraId] })
    } catch (e) {
      notify.error("Tayanch kadrni olib bo'lmadi", e)
    } finally {
      setBusy(null)
    }
  }
  return (
    <div className="space-y-2 rounded-lg border p-2.5">
      <div className="text-sm font-medium">Tayanch ("uy") kadr</div>
      {value ? (
        <div className="relative w-full overflow-hidden rounded border bg-video-bg" style={{ aspectRatio: ratio }}>
          <img
            src={`/api/cameras/${cameraId}/equipment/home.jpg?v=${ver}-${value}`}
            alt="Tayanch kadr"
            className="absolute inset-0 h-full w-full object-contain"
            onLoad={(e) => e.currentTarget.naturalHeight && setRatio(e.currentTarget.naturalWidth / e.currentTarget.naturalHeight)}
          />
          {marker?.point && (
            <div
              className="pointer-events-none absolute border-2 border-warning"
              style={{
                left: `${marker.point[0] * 100}%`,
                top: `${marker.point[1] * 100}%`,
                width: `${marker.patch * 100}%`,
                aspectRatio: 1,
                transform: 'translate(-50%, -50%)',
              }}
            />
          )}
        </div>
      ) : (
        <p className="text-xs text-warning">Olinmagan — uskuna boshlang'ich holatida turganda oling.</p>
      )}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      <div className="flex gap-2">
        <Button size="xs" variant="outline" onClick={() => void take(false)} disabled={!!busy}>
          {busy === 'n' ? <Loader2 className="animate-spin" /> : <Camera />} Hozirgi kadr
        </Button>
        <Button size="xs" variant="outline" onClick={() => void take(true)} disabled={!!busy} title="Eng so'nggi tinch holat kadri">
          {busy === 'c' ? <Loader2 className="animate-spin" /> : <Sparkles />} Avto taklif
        </Button>
      </div>
    </div>
  )
}

type Suggestion = {
  period_sec: number
  returns_per_cycle: number
  motion_threshold: number
  peak_min_height: number
  peak_min_distance_sec: number
  home_exit_threshold: number | null
  home_return_threshold: number | null
  reference_cycle_sec: number
}

/** Avto-aniqlash: davr va parametrlar taklifi; qabul qilinsa formaga yoziladi. */
export function AutoDetect({ cameraId, onApply }: { cameraId: number; onApply: (s: Suggestion) => void }) {
  const [busy, setBusy] = useState(false)
  const [s, setS] = useState<Suggestion | null>(null)
  const run = async () => {
    setBusy(true)
    try {
      setS(await api.post<Suggestion>(`/cameras/${cameraId}/equipment/autodetect`))
    } catch (e) {
      notify.error("Aniqlab bo'lmadi", e)
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Button size="xs" variant="outline" onClick={run} disabled={busy}>
        {busy ? <Loader2 className="animate-spin" /> : <Wand2 />} Avto-aniqlash
      </Button>
      <Dialog open={!!s} onOpenChange={(o) => !o && setS(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Taklif qilingan parametrlar</DialogTitle>
            <DialogDescription>Oxirgi daqiqalardagi signal avtokorrelyatsiyasi bo'yicha.</DialogDescription>
          </DialogHeader>
          {s && (
            <div className="grid grid-cols-2 gap-2 text-sm">
              <span className="text-muted-foreground">Sikl davri</span>
              <span className="num">{s.period_sec} s</span>
              <span className="text-muted-foreground">Siklda qaytish/cho'qqi (K)</span>
              <span className="num">{s.returns_per_cycle}</span>
              <span className="text-muted-foreground">Harakat chegarasi</span>
              <span className="num">{s.motion_threshold}%</span>
              <span className="text-muted-foreground">Cho'qqi balandligi</span>
              <span className="num">{s.peak_min_height}%</span>
              {s.home_exit_threshold != null && (
                <>
                  <span className="text-muted-foreground">Tayanch: chiqdi / qaytdi</span>
                  <span className="num">
                    {s.home_exit_threshold}% / {s.home_return_threshold}%
                  </span>
                </>
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="ghost" onClick={() => setS(null)}>
              Bekor qilish
            </Button>
            <Button
              onClick={() => {
                if (s) onApply(s)
                setS(null)
              }}
            >
              Qabul qilish
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
