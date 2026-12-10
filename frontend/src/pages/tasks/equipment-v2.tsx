import type { ECharts } from 'echarts'
import { Crosshair, GraduationCap, Loader2, PencilLine, Eraser, TriangleAlert, Wand2, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { baseOption, Chart, useChartTheme } from '@/components/common/chart'
import { NumberField, SelectField } from '@/components/common/fields'
import { HintIcon, Term } from '@/components/common/term'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import { Switch } from '@/components/ui/switch'
import { taskKeys, type EquipmentParams, type V2Config, type V2CycleModel } from '@/hooks/use-tasks'
import { api } from '@/lib/api'
import { notify } from '@/lib/notify'
import type { Point, V2Live } from '@/lib/types'
import { cn } from '@/lib/utils'
import { calibrateThreshold, countPulses, v2Of } from '@/lib/v2-calibrate'

// ---------------------------------------------------------------- sozlamalar paneli

const CLOCK_LABEL: Record<string, string> = { unknown: "Noma'lum", running: 'Ishlayapti', idle_pending: 'Sikl yo\'q — kutilmoqda', stopped: "To'xtagan" }
const REASON_LABEL: Record<string, string> = { lighting: "Yorug'lik sakradi (nazorat zonasi)", occluded: "Zonani odam to'sib turibdi", stale: "Kadr yo'q", config: 'Sozlama xato' }

/** "V2" usuli sozlamalari: zonalar, signal, ish holati, sikl sanash, o'rgatilgan shakllar. */
export function V2Settings({
  cameraId,
  v2,
  setV2,
  shapes,
  onTool,
  onClear,
  models,
  live,
  dirty,
}: {
  cameraId: number
  v2: V2Config
  setV2: (patch: Partial<V2Config>) => void
  shapes: { roi: boolean; light: boolean; ref: boolean }
  onTool: (k: string) => void
  onClear: (k: 'v2light' | 'v2ref') => void
  models: V2CycleModel[]
  live: V2Live | null | undefined
  dirty: boolean
}) {
  const [teach, setTeach] = useState(false)
  const usesMotion = v2.signal_mode !== 'light'
  const usesLight = v2.signal_mode !== 'motion'
  const idleBad = v2.idle_timeout_seconds < v2.cycle_seconds * 2
  return (
    <>
      {live && (
        <section className="space-y-1 rounded-lg border p-2.5 text-xs">
          <div className="flex items-center justify-between">
            <span className="text-muted-foreground">Joriy holat</span>
            <Badge
              className={cn(
                live.clock_state === 'running' && 'bg-success/15 text-success',
                live.clock_state === 'idle_pending' && 'bg-warning/15 text-warning',
                live.clock_state === 'stopped' && 'bg-danger/15 text-danger',
              )}
              variant={live.clock_state === 'unknown' || !live.clock_state ? 'outline' : undefined}
            >
              {CLOCK_LABEL[live.clock_state ?? 'unknown']}
              {live.clock_state === 'idle_pending' && live.idle_remaining_sec != null ? ` · ${Math.ceil(live.idle_remaining_sec)} s` : ''}
            </Badge>
          </div>
          {live.reason && <p className="text-warning">{live.error ?? REASON_LABEL[live.reason] ?? live.reason}</p>}
          <p className="num text-muted-foreground">
            {live.motion_score != null && <>harakat {(live.motion_score * 100).toFixed(1)}% · </>}
            {live.light_score != null && <>lampa {(live.light_score * 100).toFixed(0)}% {live.lamp_on ? '(yoniq)' : "(o'chiq)"} · </>}
            {live.cycles_per_min ? `${live.cycles_per_min} sikl/daq` : '0 sikl/daq'}
            {live.person_in_zone ? ' · zonada odam' : ''}
          </p>
          {v2.person_veto && live.person_model === false && <p className="text-warning">Odam modeli topilmadi — veto ishlamayapti{live.person_error ? ` (${live.person_error})` : ''}</p>}
        </section>
      )}
      <section className="space-y-2">
        <h2 className="font-semibold">1. Hududlar</h2>
        <ZoneRow label={<Term id="roi" className="text-sm">Harakat zonasi</Term>} drawn={shapes.roi} required={usesMotion} onDraw={() => onTool('roi')} />
        <ZoneRow
          label={<Term id="v2Reference" className="text-sm">Nazorat zonasi <span className="text-xs text-muted-foreground">(ixtiyoriy)</span></Term>}
          drawn={shapes.ref}
          onDraw={() => onTool('v2ref')}
          onClear={() => onClear('v2ref')}
        />
        <ZoneRow
          label={<Term id="v2Lamp" className="text-sm">Lampa zonasi {!usesLight && <span className="text-xs text-muted-foreground">(ixtiyoriy)</span>}</Term>}
          drawn={shapes.light}
          required={usesLight}
          onDraw={() => onTool('v2light')}
          onClear={() => onClear('v2light')}
        />
      </section>
      <Separator />
      <section className="space-y-3">
        <h2 className="font-semibold">2. Signal va ish holati</h2>
        <SelectField
          id="v2mode"
          label="Signal"
          value={v2.signal_mode}
          onChange={(v) => setV2({ signal_mode: v })}
          options={[
            { value: 'motion', label: "Faqat harakat (lampa yo'q)" },
            { value: 'light', label: 'Faqat lampa' },
            { value: 'both', label: 'Lampa va harakat (ikkalasi ham)' },
          ]}
        />
        <div className="grid grid-cols-2 gap-3">
          <NumberField id="v2cycle" label="Sikl vaqti" unit="s" value={v2.cycle_seconds} onChange={(v) => setV2({ cycle_seconds: v ?? 8 })} min={1} max={600} step={0.5} />
          <NumberField
            id="v2idle"
            label={<Term id="v2Idle" className="text-sm" />}
            unit="s"
            value={v2.idle_timeout_seconds}
            onChange={(v) => setV2({ idle_timeout_seconds: Math.round(v ?? 120) })}
            min={10}
            max={86400}
            step={5}
          />
        </div>
        {idleBad && <p className="text-xs text-danger">To'xtash taymeri sikl vaqtining kamida 2 baravari bo'lishi kerak ({v2.cycle_seconds * 2} s)</p>}
        {usesMotion && (
          <div className="grid grid-cols-2 gap-3">
            <NumberField
              id="v2thr"
              label="Harakat chegarasi"
              unit="% zona"
              value={Math.round(v2.motion_threshold * 1000) / 10}
              onChange={(v) => setV2({ motion_threshold: Math.min(100, Math.max(0.1, v ?? 2)) / 100 })}
              min={0.1}
              max={100}
              step={0.1}
            />
            <NumberField
              id="v2resume"
              label={<Term id="v2Resume" className="text-sm">Qayta ishga tushish</Term>}
              unit="sikl"
              value={v2.resume_cycles}
              onChange={(v) => setV2({ resume_cycles: Math.min(10, Math.max(1, Math.round(v ?? 2))) })}
              min={1}
              max={10}
            />
          </div>
        )}
        {usesLight && (
          <div className="grid grid-cols-2 gap-3">
            <SelectField
              id="v2color"
              label="Lampa rangi"
              value={v2.light_color}
              onChange={(v) => setV2({ light_color: v })}
              options={[
                { value: 'green', label: 'Yashil' },
                { value: 'yellow', label: 'Sariq' },
                { value: 'red', label: 'Qizil' },
                { value: 'any', label: 'Har qanday yorqin' },
              ]}
            />
            <NumberField
              id="v2lthr"
              label="Lampa chegarasi"
              unit="% zona"
              value={Math.round(v2.light_threshold * 100)}
              onChange={(v) => setV2({ light_threshold: Math.min(100, Math.max(1, v ?? 30)) / 100 })}
              min={1}
              max={100}
            />
          </div>
        )}
      </section>
      {usesMotion && (
        <>
          <Separator />
          <section className="space-y-3">
            <h2 className="flex items-center gap-1 font-semibold">
              3. Sikl sanash <HintIcon id="cycle" />
            </h2>
            <SelectField
              id="v2count"
              label="Usul"
              value={v2.count_mode}
              onChange={(v) => setV2({ count_mode: v })}
              options={[
                { value: 'pulse', label: 'Harakat impulslari' },
                ...(models.length ? [{ value: 'template' as const, label: "O'rgatilgan sikl shakli" }] : []),
              ]}
              hint={!models.length ? "Shakl bo'yicha sanash uchun avval siklni o'rgating" : v2.count_mode === 'template' ? "Faqat tanilgan sikllar ish dalili: shaklsiz harakat ish vaqti emas" : undefined}
            />
            {v2.count_mode === 'pulse' && (
              <NumberField
                id="v2ppc"
                label="Sikldagi impulslar"
                value={v2.pulses_per_cycle}
                onChange={(v) => setV2({ pulses_per_cycle: Math.min(10, Math.max(1, Math.round(v ?? 1))) })}
                min={1}
                max={10}
                hint="Tushib-ko'tariladigan press 2 impuls berishi mumkin"
              />
            )}
            <div className="space-y-1.5 rounded-md border p-2">
              <div className="flex items-center justify-between gap-2">
                <Term id="v2Template" className="text-sm" />
                <Button size="xs" variant="outline" onClick={() => setTeach(true)} disabled={dirty || !shapes.roi} title={dirty ? "Avval o'zgarishlarni saqlang" : undefined}>
                  <GraduationCap /> O'rgatish
                </Button>
              </div>
              {models.length ? (
                <VariantList cameraId={cameraId} models={models} activeVariant={live?.match_variant ?? null} />
              ) : (
                <p className="text-xs text-muted-foreground">O'rgatilmagan. 10–20 sikl va 30 s tinch turishni ko'rsating.</p>
              )}
            </div>
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor="v2veto" className="flex items-center gap-1 text-sm">
                <Term id="v2Veto" />
              </Label>
              <Switch id="v2veto" checked={v2.person_veto} onCheckedChange={(v) => setV2({ person_veto: v })} />
            </div>
          </section>
        </>
      )}
      <V2Teach cameraId={cameraId} open={teach} onClose={() => setTeach(false)} models={models} live={live} />
    </>
  )
}

function ZoneRow({ label, drawn, required, onDraw, onClear }: { label: React.ReactNode; drawn: boolean; required?: boolean; onDraw: () => void; onClear?: () => void }) {
  return (
    <div className="flex items-center justify-between gap-2">
      {label}
      <div className="flex gap-1">
        <Button size="xs" variant={drawn || !required ? 'outline' : 'default'} onClick={onDraw}>
          <PencilLine /> {drawn ? 'Qayta' : 'Chizish'}
        </Button>
        {drawn && onClear && (
          <Button size="icon-xs" variant="ghost" onClick={onClear} aria-label="O'chirish">
            <Eraser />
          </Button>
        )}
      </div>
    </div>
  )
}

function VariantList({ cameraId, models, activeVariant }: { cameraId: number; models: V2CycleModel[]; activeVariant: number | null }) {
  const qc = useQueryClient()
  const [busy, setBusy] = useState<number | null>(null)
  const remove = async (i: number) => {
    setBusy(i)
    try {
      await api.delete(`/cameras/${cameraId}/equipment/v2/teach/variants/${i}`)
      await qc.invalidateQueries({ queryKey: taskKeys.equipment(cameraId) })
      notify.success("Sikl varianti o'chirildi")
    } catch (e) {
      notify.error("O'chirib bo'lmadi", e)
    } finally {
      setBusy(null)
    }
  }
  return (
    <div className="space-y-1">
      {models.map((m, i) => (
        <div key={`${m.trained_at}-${i}`} className={cn('flex items-center justify-between gap-2 rounded bg-muted px-2 py-1 text-xs', activeVariant === i && models.length > 1 && 'ring-1 ring-primary/50')}>
          <span className="num">
            {i + 1}. {m.samples} sikl · median {m.duration_median.toFixed(1)} s · tanish {Math.round(m.recall * 100)}%
          </span>
          <Button size="icon-xs" variant="ghost" disabled={busy !== null} onClick={() => void remove(i)} aria-label="Variantni o'chirish">
            {busy === i ? <Loader2 className="animate-spin" /> : <X />}
          </Button>
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------- o'rgatish (cv_grok RuntimeTeach)

const TARGET_CYCLES = 20
const MIN_CYCLES = 10
const STOPPED_TARGET = 30
const MAX_VARIANTS = 3

type TeachCycle = { index: number; start: number; end: number; duration: number; excluded: boolean; cost?: number | null; matched?: boolean; outlier?: boolean }
type TeachResult = {
  model: V2CycleModel
  cycles: TeachCycle[]
  recall: number
  false_cycles: number
  stopped_seconds: number
  warnings: string[]
  suggested: { cycle_seconds: number; idle_timeout_seconds: number }
  template_motion: number[]
  cycle_motion: number[][]
}
type TeachSession = {
  id: number
  status: 'recording' | 'recorded' | 'fitted' | 'applied' | 'cancelled'
  cycles: TeachCycle[]
  open_cycle_since: number | null
  stopped_seconds: number
  open_stopped: boolean
  samples: number
  result: TeachResult | null
  error: string | null
  server_time: number
}

function ShapeChart({ template, cycles }: { template: number[]; cycles: number[][] }) {
  const top = Math.max(0.001, ...template, ...cycles.flat())
  const line = (values: number[]) => values.map((v, i) => `${((i / Math.max(1, values.length - 1)) * 100).toFixed(2)},${(40 - (v / top) * 38).toFixed(2)}`).join(' ')
  return (
    <svg className="h-28 w-full rounded bg-muted" preserveAspectRatio="none" viewBox="0 0 100 42">
      {cycles.map((v, i) => (
        <polyline key={i} fill="none" points={line(v)} className="stroke-muted-foreground" strokeOpacity="0.4" strokeWidth="0.3" />
      ))}
      <polyline fill="none" points={line(template)} className="stroke-primary" strokeWidth="0.8" />
    </svg>
  )
}

function V2Teach({ cameraId, open, onClose, models, live }: { cameraId: number; open: boolean; onClose: () => void; models: V2CycleModel[]; live: V2Live | null | undefined }) {
  const qc = useQueryClient()
  const base = `/cameras/${cameraId}/equipment/v2/teach`
  const [continuous, setContinuous] = useState(false)
  const [useSuggested, setUseSuggested] = useState(true)
  const [busy, setBusy] = useState(false)
  const { data: session, refetch, dataUpdatedAt } = useQuery({
    queryKey: ['v2-teach', cameraId],
    queryFn: () => api.get<TeachSession | null>(base),
    enabled: open,
    refetchInterval: (q) => (open && q.state.data?.status === 'recording' ? 1000 : false),
  })
  const clockOffset = session ? session.server_time - dataUpdatedAt / 1000 : 0

  async function call(path: string, method: 'post' | 'delete' = 'post', body?: Record<string, unknown>) {
    setBusy(true)
    try {
      const next = method === 'post' ? await api.post<TeachSession>(`${base}${path}`, body ?? {}) : await api.delete<TeachSession>(`${base}${path}`)
      qc.setQueryData(['v2-teach', cameraId], next)
      return next
    } catch (e) {
      notify.error("So'rov bajarilmadi", e)
      return null
    } finally {
      setBusy(false)
    }
  }
  const mark = (kind: string) => void call('/mark', 'post', { kind })
  const apply = async (mode: 'replace' | 'add') => {
    const next = await call('/apply', 'post', { use_suggested: useSuggested, mode })
    if (next) {
      await qc.invalidateQueries({ queryKey: taskKeys.equipment(cameraId) })
      notify.success("Sikl shakli qo'llandi", 'Sanash usuli — o\'rgatilgan shakl')
      onClose()
    }
  }

  const recording = session?.status === 'recording'
  const primary = () => {
    if (!recording || busy) return
    if (continuous) mark('cycle_next')
    else mark(session?.open_cycle_since ? 'cycle_stop' : 'cycle_start')
  }
  const primaryRef = useRef(primary)
  useEffect(() => {
    primaryRef.current = primary
  })
  useEffect(() => {
    if (!recording || !open) return
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName
      if (e.code !== 'Space' || tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return
      e.preventDefault()
      primaryRef.current()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [recording, open])
  const [nowMs, setNowMs] = useState(0)
  useEffect(() => {
    if (!recording) return
    const h = window.setInterval(() => setNowMs(Date.now()), 500)
    return () => window.clearInterval(h)
  }, [recording])

  const serverNow = nowMs / 1000 + clockOffset
  const used = session?.cycles.filter((c) => !c.excluded).length ?? 0
  const result = session?.result ?? null
  const report = new Map((result?.cycles ?? []).map((c) => [c.index, c]))
  const active = !!session && ['recording', 'recorded', 'fitted'].includes(session.status)

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Siklni o'rgatish</DialogTitle>
          <DialogDescription>
            Uskunaga 10–20 sikl va 30 s tinch turishni ko'rsating: harakat shakli shablon bo'ladi va sikllar shu shakl bo'yicha sanaladi — zonadagi qo'l yoki titrash sanalmaydi.
            {models.length ? ` Hozir ${models.length}/${MAX_VARIANTS} variant.` : ''}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3 text-sm">
          {!active && (
            <Button disabled={busy} onClick={() => void call('/start').then(() => refetch())}>
              {busy ? <Loader2 className="animate-spin" /> : <GraduationCap />} {models.length ? "Qayta o'rgatish" : 'Boshlash'}
            </Button>
          )}
          {recording && session && (
            <>
              <p className="text-muted-foreground">
                Harakat yozilmoqda: <span className="num text-foreground">{session.samples}</span> namuna
                {live && !live.teaching ? <span className="text-warning"> (kamera kutilmoqda…)</span> : null}
              </p>
              <div className="space-y-1">
                <p className="font-medium">1. Tinch turish ({STOPPED_TARGET} s uskuna qimirlamay turganda)</p>
                <div className="flex items-center gap-3">
                  <Button size="sm" variant={session.open_stopped ? 'destructive' : 'outline'} disabled={busy} onClick={() => mark(session.open_stopped ? 'stopped_stop' : 'stopped_start')}>
                    {session.open_stopped ? "Tinch namunani to'xtatish" : 'Tinch namunani boshlash'}
                  </Button>
                  <span className="num text-muted-foreground">{Math.round(session.stopped_seconds)} s yozildi</span>
                </div>
              </div>
              <div className="space-y-1">
                <p className="font-medium">2. Sikllarni belgilang (bo'sh joy tugmasi ham ishlaydi)</p>
                <label className="flex items-center gap-2 text-muted-foreground">
                  <Checkbox checked={continuous} onCheckedChange={(v) => setContinuous(v === true)} />
                  Uskuna sikldan siklga uzluksiz ishlaydi: bitta «Keyingi sikl» bosilishi siklni yopib, keyingisini ochadi
                </label>
                <div className="flex flex-wrap items-center gap-3">
                  <Button disabled={busy} onClick={primary}>
                    {continuous ? 'Keyingi sikl' : session.open_cycle_since ? 'Sikl tugadi' : 'Sikl boshlandi'}
                  </Button>
                  {continuous && session.open_cycle_since && (
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => mark('cycle_stop')}>
                      Oxirgi siklni yopish
                    </Button>
                  )}
                  <span className="num text-lg font-semibold">
                    {used} / {TARGET_CYCLES}
                  </span>
                  {session.open_cycle_since && <span className="num text-muted-foreground">ochiq {Math.max(0, serverNow - session.open_cycle_since).toFixed(1)} s</span>}
                </div>
              </div>
            </>
          )}
          {active && session && session.cycles.length > 0 && (
            <div className="max-h-48 overflow-y-auto rounded border">
              <table className="w-full text-left text-xs">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="px-2 py-1">#</th>
                    <th>Davomiylik</th>
                    <th>Moslik</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {session.cycles.map((c) => {
                    const r = report.get(c.index)
                    return (
                      <tr key={c.index} className={cn('border-t', c.excluded && 'text-muted-foreground line-through')}>
                        <td className="px-2 py-0.5">{c.index + 1}</td>
                        <td className="num">{c.duration.toFixed(1)} s</td>
                        <td>{r && !c.excluded ? <span className={r.outlier ? 'text-warning' : r.matched ? 'text-success' : 'text-danger'}>{r.outlier ? "g'alati" : r.matched ? 'tanildi' : 'tanilmadi'}</span> : null}</td>
                        <td className="text-right">
                          {!c.excluded && (
                            <Button size="icon-xs" variant="ghost" disabled={busy} onClick={() => void call(`/cycles/${c.index}`, 'delete')} aria-label="Siklni chiqarish">
                              <X />
                            </Button>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          {session?.error && session.status !== 'cancelled' && <p className="text-danger">{session.error}</p>}
          {session?.status === 'fitted' && result && (
            <div className="space-y-2">
              <p>
                Belgilangan sikllarning <b>{Math.round(result.recall * 100)}%</b> tanildi · tinch turishda soxta sikllar:{' '}
                <span className={result.false_cycles ? 'text-warning' : 'text-success'}>{result.false_cycles}</span>
              </p>
              <ShapeChart template={result.template_motion} cycles={result.cycle_motion} />
              <p className="text-xs text-muted-foreground">Asosiy rang — o'rganilgan sikl shakli; kulrang — har bir belgilangan sikl.</p>
              {result.warnings.map((w) => (
                <p key={w} className="flex gap-1.5 text-warning">
                  <TriangleAlert className="size-4 shrink-0" /> {w}
                </p>
              ))}
              <label className="flex items-center gap-2">
                <Checkbox checked={useSuggested} onCheckedChange={(v) => setUseSuggested(v === true)} />
                Sikl vaqtini {result.suggested.cycle_seconds} s va to'xtash taymerini {result.suggested.idle_timeout_seconds} s qilib ham qo'yish
              </label>
            </div>
          )}
        </div>
        <DialogFooter className="flex-wrap gap-2">
          {recording && (
            <Button disabled={busy || used < MIN_CYCLES} onClick={() => void call('/finish')}>
              Tugatish va o'rganish ({used < MIN_CYCLES ? `yana ${MIN_CYCLES - used} ta` : 'tayyor'})
            </Button>
          )}
          {(session?.status === 'recorded' || (session?.status === 'applied' && models.length > 0)) && (
            <Button variant="outline" disabled={busy} onClick={() => void call('/refit')}>
              Qayta hisoblash
            </Button>
          )}
          {session?.status === 'fitted' && (
            <>
              <Button disabled={busy} onClick={() => void apply('replace')}>
                {models.length ? 'Barcha variantlarni almashtirish' : "Qo'llash"}
              </Button>
              {models.length > 0 && (
                <Button variant="outline" disabled={busy || models.length >= MAX_VARIANTS} onClick={() => void apply('add')}>
                  Variant sifatida qo'shish ({models.length + 1}/{MAX_VARIANTS})
                </Button>
              )}
            </>
          )}
          {active && (
            <Button variant="ghost" disabled={busy} onClick={() => void call('/cancel')}>
              Bekor qilish
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

// ---------------------------------------------------------------- signal grafigi

// t, harakat %, 0, holat, lampa bali (0–1), nazorat zonasi bali (0–1), odam (0/1)
type V2Point = [number, number, number, string, number | null, number | null, number]
type CycleMark = { start: number; end: number; duration: number; micro: boolean }
type Preview = {
  intervals: [string, number, number][]
  cycles: CycleMark[]
  summary: { run_seconds: number; stop_seconds: number; utilization_pct: number | null; cycles: number; avg_cycle_sec: number | null; micro_stops: number; mode: string; error: string | null } | null
}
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

/** V2 jonli signali: harakat %, lampa, holat fonida, sikllar; "Sinov" — saqlanmagan sozlama saqlangan signalda;
 * "Kalibrlash" — ishlayapti / to'xtagan oraliqlaridan chegara taklifi (cv_grok calibrate). */
export function V2Signal({
  cameraId,
  config,
  roi,
  previewable,
  stale,
  pendingMethod,
  onPatch,
}: {
  cameraId: number
  config: EquipmentParams
  roi: Point[] | null
  previewable: boolean
  stale: boolean
  pendingMethod: { from: string; to: string } | null
  onPatch: (p: Partial<V2Config>) => void
}) {
  const v2 = v2Of(config)
  const t = useChartTheme()
  const [win, setWin] = useState(300)
  const [view, setView] = useState<'auto' | 'live' | 'preview'>('auto')
  const mode = view === 'auto' ? (previewable ? 'preview' : 'live') : view
  const [cal, setCal] = useState<{ sel: Range | null; run: Range | null; stop: Range | null } | null>(null)
  const frozen = cal !== null
  const chartRef = useRef<ECharts | null>(null)
  const { data } = useQuery({
    queryKey: ['eq-signal', cameraId, win],
    queryFn: () => api.get<{ points: V2Point[] }>(`/cameras/${cameraId}/equipment/signal`, { query: { seconds: win, max_points: 1500 } }),
    refetchInterval: frozen ? false : 1000,
    enabled: !pendingMethod,
  })
  const { data: cycles } = useQuery({
    queryKey: ['eq-cycles', cameraId, win],
    queryFn: () => api.get<CycleMark[]>(`/cameras/${cameraId}/equipment/cycles`, { query: { seconds: win } }),
    refetchInterval: frozen ? false : 2000,
    enabled: !pendingMethod,
  })
  const dparams = useDebounced({ config, roi }, 400)
  const { data: preview, isFetching: previewLoading } = useQuery({
    queryKey: ['eq-preview', cameraId, win, JSON.stringify(dparams)],
    queryFn: () => api.post<Preview>(`/cameras/${cameraId}/equipment/preview`, { params: dparams.config, roi_polygon: dparams.roi, seconds: win }),
    enabled: mode === 'preview' && !pendingMethod,
    refetchInterval: frozen ? false : 5000,
    placeholderData: keepPreviousData,
    retry: false,
  })
  const pts = useMemo(() => data?.points ?? [], [data])
  const thr = Math.round(v2.motion_threshold * 1000) / 10
  const usesLight = v2.signal_mode !== 'motion'
  const hasLight = pts.some((p) => p[4] != null)

  const live = useMemo(() => {
    const r = pts.filter((p) => p[3] === 'r').length
    const st = pts.filter((p) => p[3] === 's').length
    return { util: r + st ? Math.round((r / (r + st)) * 1000) / 10 : null, cycles: cycles?.length ?? 0 }
  }, [pts, cycles])

  const option = useMemo(() => {
    const color = (s: string) => (s === 'r' || s === 'running' ? t.success : t.danger)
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
    const mark = (r: Range | null, c: string, name: string) =>
      r ? [[{ name, xAxis: r[0] * 1000, itemStyle: { color: c, opacity: 0.28 }, label: { show: true, position: 'insideTop', color: c, fontSize: 11 } }, { xAxis: r[1] * 1000 }]] : []
    if (cal) areas.push(...mark(cal.run, t.success, 'Ishlayapti'), ...mark(cal.stop, t.danger, "To'xtagan"), ...mark(cal.sel, t.warning, 'Belgilangan'))
    const cyc = mode === 'preview' ? (preview?.cycles ?? []) : (cycles ?? [])
    const b = baseOption(t)
    const lightThr = Math.round(v2.light_threshold * 100)
    return {
      ...b,
      grid: { left: 36, right: 12, top: 12, bottom: 22 },
      tooltip: { ...b.tooltip, valueFormatter: (v: number) => (v == null ? '—' : `${v?.toFixed?.(1)}%`) },
      xAxis: { ...b.xAxis, type: 'time', axisLabel: { ...b.xAxis.axisLabel, formatter: '{HH}:{mm}:{ss}' } },
      yAxis: { ...b.yAxis, type: 'value', min: 0, max: (v: { max: number }) => Math.max(thr * 2.5, usesLight && hasLight ? 100 : 0, Math.ceil(v.max * 1.1)) },
      series: [
        {
          name: 'Harakat %',
          type: 'line',
          showSymbol: false,
          data: pts.map((p) => [p[0] * 1000, p[1]]),
          lineStyle: { width: 1.5 },
          markLine: { symbol: 'none', silent: true, data: [{ yAxis: thr, lineStyle: { color: t.warning, type: 'dashed', width: 2 }, label: { formatter: `chegara ${thr}%`, color: t.warning } }] },
          markArea: { silent: true, itemStyle: { opacity: mode === 'preview' ? 0.12 : 0.08 }, data: areas },
        },
        ...(hasLight
          ? [
              {
                name: 'Lampa %',
                type: 'line',
                showSymbol: false,
                data: pts.map((p) => [p[0] * 1000, p[4] == null ? null : p[4] * 100]),
                lineStyle: { width: 1, type: 'dotted' },
                markLine: usesLight ? { symbol: 'none', silent: true, data: [{ yAxis: lightThr, lineStyle: { color: t.series[3], type: 'dotted' }, label: { formatter: `lampa ${lightThr}%` } }] } : undefined,
              },
            ]
          : []),
        {
          name: 'Sikl',
          type: 'scatter',
          symbolSize: 7,
          data: cyc.map((c) => ({ value: [c.end * 1000, 0], itemStyle: { color: c.micro ? t.danger : t.series[2] } })),
          tooltip: { formatter: (p: { dataIndex: number }) => `Sikl: ${cyc[p.dataIndex]?.duration.toFixed(2)} s` },
        },
      ],
    }
  }, [pts, cycles, preview, mode, cal, thr, t, usesLight, hasLight, v2.light_threshold])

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

  // kalibrlash natijasi (mijoz tomonida, cv_grok bilan bir xil formula)
  const calResult = useMemo(() => {
    if (!cal?.run || !cal.stop) return null
    const inR = (r: Range) => (p: V2Point) => p[0] >= r[0] && p[0] <= r[1]
    const series = (r: Range, k: 'm' | 'l') =>
      pts.filter(inR(r)).flatMap((p) => (k === 'm' ? [{ t: p[0], value: p[1] / 100 }] : p[4] == null ? [] : [{ t: p[0], value: p[4] }]))
    const motion = v2.signal_mode !== 'light' ? calibrateThreshold(series(cal.run, 'm'), series(cal.stop, 'm'), v2.cycle_seconds) : null
    const light = v2.signal_mode !== 'motion' ? calibrateThreshold(series(cal.run, 'l'), series(cal.stop, 'l'), v2.cycle_seconds) : null
    const pulses = motion ? countPulses(series(cal.run, 'm'), motion.threshold) : null
    return { motion, light, pulses, runSec: cal.run[1] - cal.run[0] }
  }, [cal, pts, v2.signal_mode, v2.cycle_seconds])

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
              <button key={m} type="button" className={cn('rounded px-1.5', mode === m && 'bg-accent text-foreground')} onClick={() => setView(m)}>
                {m === 'live' ? 'Haqiqiy' : 'Sinov'}
              </button>
            ))}
          </div>
          <span className="num truncate">
            {mode === 'preview' ? (
              ps ? (
                ps.error ? (
                  <span className="text-danger">{ps.error}</span>
                ) : (
                  <>
                    <span className="text-foreground">Sinov:</span> {ps.cycles} sikl · ish {ps.utilization_pct ?? '—'}%{ps.avg_cycle_sec ? ` · o'rtacha ${ps.avg_cycle_sec} s` : ''}
                    <span className="opacity-70">
                      {' '}
                      | haqiqiy: {live.cycles} sikl · ish {live.util ?? '—'}%
                    </span>
                  </>
                )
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
          <Button size="xs" variant={frozen ? 'default' : 'outline'} onClick={() => setCal(frozen ? null : { sel: null, run: null, stop: null })} title="Grafikda ishlayapti / to'xtagan oraliqlarini belgilab chegarani hisoblash">
            <Crosshair /> Kalibrlash
          </Button>
          {[60, 300, 900, 1800].map((s) => (
            <button key={s} type="button" className={cn('rounded px-1.5', win === s && 'bg-accent text-foreground')} onClick={() => setWin(s)}>
              {s < 120 ? `${s} s` : `${s / 60} daq`}
            </button>
          ))}
        </div>
      </div>
      {cal && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-warning/40 bg-warning/5 px-2 py-1 text-xs">
          <span className="text-muted-foreground">{cal.sel ? 'Belgilangan oraliq — bu:' : "Grafik to'xtatildi. Oraliqni sudrab belgilang (ishlash ≥ 5 sikl, to'xtash ~30 s)"}</span>
          <Button size="xs" variant="outline" disabled={!cal.sel} onClick={() => assign('run')}>
            Ishlayapti
          </Button>
          <Button size="xs" variant="outline" disabled={!cal.sel} onClick={() => assign('stop')}>
            To'xtagan
          </Button>
          {calResult?.motion && (
            <span className={cn('num', !calResult.motion.separated && 'text-warning')}>
              harakat: chegara {(calResult.motion.threshold * 100).toFixed(1)}%
              {!calResult.motion.separated && ' (to\'xtash shovqini ish darajasiga yetadi — zonani harakatlanuvchi qismga ko\'chiring)'}
            </span>
          )}
          {calResult?.light && <span className="num">lampa: {(calResult.light.threshold * 100).toFixed(0)}%</span>}
          {cal.run && cal.stop && !calResult?.motion && !calResult?.light && <span className="text-warning">Oraliqlar qisqa — har birida kamida 3 sikl uzunligi kerak</span>}
          <div className="ml-auto flex gap-1">
            <Button
              size="xs"
              disabled={!calResult?.motion && !calResult?.light}
              onClick={() => {
                const patch: Partial<V2Config> = {}
                if (calResult?.motion) patch.motion_threshold = calResult.motion.threshold
                if (calResult?.light) patch.light_threshold = Math.max(0.01, calResult.light.threshold)
                onPatch(patch)
                setCal(null)
                setView('auto')
              }}
            >
              <Wand2 /> Qo'llash
            </Button>
            <Button size="icon-xs" variant="ghost" onClick={() => setCal(null)} aria-label="Kalibrlashni bekor qilish">
              <X />
            </Button>
          </div>
        </div>
      )}
      {mode === 'preview' && stale && <p className="px-1 text-xs text-warning">Hududlar o'zgargan: sinov eski zonalar signalida. Aniq natija uchun avval saqlang.</p>}
      {pts.length ? (
        <div className="relative min-h-0 flex-1">
          <Chart option={option} height="100%" className="absolute inset-0" onReady={(c) => (chartRef.current = c)} />
          {frozen && <div className="absolute inset-0 cursor-crosshair touch-none" onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} />}
        </div>
      ) : (
        <div className="flex flex-1 items-center justify-center text-sm text-muted-foreground">Signal yo'q — harakat zonasini chizib saqlang va vazifani yoqing</div>
      )}
      {v2.signal_mode !== 'light' && (
        <input
          type="range"
          min={0.1}
          max={Math.max(10, Math.ceil(Math.max(...pts.map((p) => p[1]), 0)))}
          step={0.1}
          value={thr}
          onChange={(e) => onPatch({ motion_threshold: Number(e.target.value) / 100 })}
          className="w-full accent-warning"
          aria-label="Harakat chegarasi"
          title="Harakat chegarasi"
        />
      )}
    </div>
  )
}
