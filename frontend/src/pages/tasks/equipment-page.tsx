import { Crosshair, Eraser, Loader2, PencilLine, Plus, Save, TriangleAlert, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router'
import { Advanced, NumberField, SelectField } from '@/components/common/fields'
import { ErrorState } from '@/components/common/states'
import { HintIcon, Term } from '@/components/common/term'
import { ShapeEditor, useShapeHistory, type ShapeDef, type ShapeMap } from '@/components/draw/shape-editor'
import { overlayPalette } from '@/components/video/overlay'
import { useCameraFeed } from '@/components/video/use-feed'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { useCamera } from '@/hooks/use-cameras'
import { useDocumentTitle } from '@/hooks/use-document-title'
import { useHotkeys } from '@/hooks/use-hotkeys'
import { useEquipmentConfig, useSaveConfig, useTasks, V2_DEFAULTS, type EquipmentConfig, type EquipmentMethod, type EquipmentParams, type V2Config } from '@/hooks/use-tasks'
import { useUnsavedGuard } from '@/hooks/use-unsaved-guard'
import { glossary } from '@/lib/glossary'
import { notify } from '@/lib/notify'
import type { Point } from '@/lib/types'
import { cn } from '@/lib/utils'
import { EditorToolbar } from './editor-toolbar'
import { applyCalibration } from './equipment-calibration'
import { AutoDetect, EquipmentSignal, HomeReference } from './equipment-extras'
import { v2Of } from '@/lib/v2-calibrate'
import { V2Settings, V2Signal } from './equipment-v2'

type Params = EquipmentParams
const MAX_EXCLUDE = 6

function toShapes(c: EquipmentConfig): ShapeMap {
  const m: ShapeMap = {
    roi: c.roi_polygon,
    control: c.control_zone,
    kp: c.kp_point ? [c.kp_point] : null,
    wp: c.kp_waypoints,
    v2light: c.v2?.light_roi ?? null,
    v2ref: c.v2?.reference_roi ?? null,
  }
  c.exclude_zones.forEach((z, i) => (m[`exclude${i}`] = z))
  return m
}

/** Yo'l uzunligi (kadr balandligi ulushida): pozitsiyalar orasidagi eng katta masofa — backend `stroke_of` bilan bir xil. */
function strokeOf(wps: Point[], aspect: number) {
  let best = 0
  for (let i = 0; i < wps.length; i++)
    for (let j = i + 1; j < wps.length; j++) best = Math.max(best, Math.hypot((wps[i][0] - wps[j][0]) * aspect, wps[i][1] - wps[j][1]))
  return best
}

const METHOD_TERM = { zone: 'methodZone', keypoint: 'methodKeypoint', v2: 'methodV2' } as const
const METHODS: { value: EquipmentMethod; term: (typeof METHOD_TERM)[EquipmentMethod]; desc: string }[] = [
  { value: 'zone', term: 'methodZone', desc: "ROI ichidagi harakat foizi bo'yicha holat va sikl" },
  { value: 'keypoint', term: 'methodKeypoint', desc: "Bitta nuqtaning etalon pozitsiyalar bo'yicha harakati" },
  { value: 'v2', term: 'methodV2', desc: "Harakat impulslari / o'rgatilgan sikl shakli, lampa, to'xtash taymeri (cv_grok mantig'i)" },
]
const methodName = (m: EquipmentMethod) => glossary[METHOD_TERM[m]].term

/** V2 sozlamalari parametr sifatida: zonalar (shakllar) va o'rgatilgan shablonlar (server saqlaydi) chiqariladi. */
function v2Params(v: V2Config | null): V2Config {
  const { light_roi: _l, reference_roi: _r, cycle_models: _m, ...rest } = { ...V2_DEFAULTS, ...(v ?? {}) }
  void [_l, _r, _m]
  return { ...rest, light_roi: null, reference_roi: null }
}

export function EquipmentPage() {
  const id = Number(useParams().id)
  const { data: cam } = useCamera(id)
  useDocumentTitle(cam ? `${cam.name} — Uskuna sozlamalari` : 'Uskuna sozlamalari')
  const { data: cfg, isLoading, error, refetch } = useEquipmentConfig(id)
  const { data: tasks } = useTasks(id)
  const save = useSaveConfig<EquipmentConfig>(id, 'equipment')
  const { hub, states } = useCameraFeed(id, 'analysis')
  const [tool, setTool] = useState<string | null>(null)
  const [params, setParams] = useState<Params | null>(null)
  const [initialParams, setInitialParams] = useState<Params | null>(null)
  const hist = useShapeHistory({ roi: null, control: null, kp: null, wp: null, v2light: null, v2ref: null })
  const [initialShapes, setInitialShapes] = useState<ShapeMap>({})

  useEffect(() => {
    if (!cfg) return
    const { stream: _s, roi_polygon: _r, control_zone: _c, exclude_zones: _e, home_reference: _h, signal_version: _v, kp_point: _k, kp_waypoints: _w, ...rest } = cfg
    void [_s, _r, _c, _e, _h, _v, _k, _w]
    const sh = toShapes(cfg)
    hist.reset(sh)
    setInitialShapes(sh)
    const p = { ...rest, v2: v2Params(cfg.v2) }
    setParams(p)
    setInitialParams(p)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cfg])

  const pal = overlayPalette()
  const kp = params?.method === 'keypoint'
  const isV2 = params?.method === 'v2'
  const excludeKeys = Object.keys(hist.shapes).filter((k) => k.startsWith('exclude') && hist.shapes[k])
  const size = tasks ? tasks.stream_sizes[tasks.analysis_stream] : null
  const aspect = size ? size[0] / size[1] : 16 / 9
  const wps = hist.shapes.wp && hist.shapes.wp.length >= 2 ? hist.shapes.wp : null
  const tol = params?.kp_tolerance_pct ?? 15
  const radius = wps ? (tol / 100) * strokeOf(wps, aspect) : null
  const defs: Record<string, ShapeDef> = useMemo(() => {
    if (isV2)
      return {
        roi: { kind: 'polygon', color: pal.success, label: 'Harakat zonasi', fillAlpha: 0.08 },
        v2ref: { kind: 'polygon', color: pal.neutral, label: 'Nazorat', dash: [4, 4], fillAlpha: 0.05 },
        v2light: { kind: 'polygon', color: pal.warning, label: 'Lampa', fillAlpha: 0.12 },
      }
    if (kp)
      return {
        roi: { kind: 'polygon', color: pal.success, label: 'Qidiruv hududi', dash: [6, 4], fillAlpha: 0.04 },
        wp: { kind: 'points', color: pal.roi, label: 'Etalon', radius },
        kp: { kind: 'point', color: pal.warning, label: 'Nuqta' },
      }
    const d: Record<string, ShapeDef> = {
      roi: { kind: 'polygon', color: pal.success, label: 'ROI', fillAlpha: 0.08 },
      control: { kind: 'polygon', color: pal.roi, label: 'Nazorat', dash: [4, 4], fillAlpha: 0.05 },
    }
    for (let i = 0; i < MAX_EXCLUDE; i++) d[`exclude${i}`] = { kind: 'polygon', color: pal.neutral, label: `Istisno ${i + 1}`, dash: [2, 3], fillAlpha: 0.25 }
    return d
  }, [pal.success, pal.roi, pal.neutral, pal.warning, kp, isV2, radius])

  // etalon pozitsiyalari — shakl sifatida tahrirlanadi, lekin hisob parametri (sinovda darhol ko'rinadi)
  const { wp: _wp, ...geomShapes } = hist.shapes
  const { wp: _wp0, ...geomInitial } = initialShapes
  void [_wp, _wp0]
  const shapesDirty = JSON.stringify(geomShapes) !== JSON.stringify(geomInitial)
  const wpDirty = JSON.stringify(hist.shapes.wp ?? null) !== JSON.stringify(initialShapes.wp ?? null)
  const paramsDirty = JSON.stringify(params) !== JSON.stringify(initialParams)
  const dirty = shapesDirty || paramsDirty || wpDirty
  const v2light = hist.shapes.v2light?.length ? hist.shapes.v2light : null
  const v2ref = hist.shapes.v2ref?.length ? hist.shapes.v2ref : null
  const withV2Zones = (p: Params): Params => (p.v2 ? { ...p, v2: { ...p.v2, light_roi: v2light, reference_roi: v2ref } } : p)
  const previewConfig = useMemo(
    () => (params ? { ...params, kp_waypoints: wps, v2: params.v2 ? { ...params.v2, light_roi: v2light, reference_roi: v2ref } : params.v2 } : null),
    [params, wps, v2light, v2ref],
  )
  // saqlangan (hozir hisoblayotgan) usul; tanlov o'zgargan bo'lsa — saqlangach almashadi
  const savedMethod: EquipmentMethod = cfg?.method ?? 'zone'
  const methodPending = !!params && params.method !== savedMethod
  useUnsavedGuard(dirty)

  useHotkeys([
    { combo: 'mod+z', handler: hist.undo },
    { combo: 'mod+y', handler: hist.redo },
    { combo: 'mod+s', handler: () => void doSave(), allowInInput: true },
  ])

  async function doSave() {
    if (!params) return
    const sh = hist.shapes
    const excl = Object.keys(sh)
      .filter((k) => k.startsWith('exclude'))
      .sort()
      .map((k) => sh[k])
      .filter((z): z is Point[] => !!z && z.length >= 3)
    try {
      await save.mutateAsync({
        ...withV2Zones(params),
        stream: tasks?.analysis_stream ?? 'main',
        roi_polygon: sh.roi?.length ? sh.roi : null,
        control_zone: sh.control?.length ? sh.control : null,
        exclude_zones: excl,
        home_reference: cfg?.home_reference ?? null,
        signal_version: 2,
        kp_point: sh.kp?.[0] ?? null,
        kp_waypoints: sh.wp && sh.wp.length >= 2 ? sh.wp : null,
      })
      setInitialShapes(sh)
      setInitialParams(params)
      notify.success('Uskuna sozlamalari saqlandi')
    } catch (e) {
      notify.error('Saqlab bo\'lmadi', e)
    }
  }

  const set = <K extends keyof Params>(k: K, v: Params[K]) => setParams((p) => (p ? { ...p, [k]: v } : p))
  const nextExclude = () => {
    for (let i = 0; i < MAX_EXCLUDE; i++) if (!hist.shapes[`exclude${i}`]?.length) return `exclude${i}`
    return null
  }

  if (error) return <ErrorState error={error} onRetry={() => refetch()} />
  const roiOk = (hist.shapes.roi?.length ?? 0) >= 3
  const kpOk = !!hist.shapes.kp?.length
  const v2 = params?.v2 ? v2Of(params) : null
  const v2Ok = !!v2 && (v2.signal_mode === 'light' || roiOk) && (v2.signal_mode === 'motion' || !!v2light) && v2.idle_timeout_seconds >= v2.cycle_seconds * 2
  const canSave = isV2 ? v2Ok : kp ? kpOk : roiOk
  const setV2 = (patch: Partial<V2Config>) => setParams((p) => (p ? { ...p, v2: { ...(p.v2 ?? V2_DEFAULTS), ...patch } } : p))
  const toolHint = !tool ? undefined : tool === 'kp' ? 'Uskunaning harakatlanuvchi, teksturali nuqtasini bosing' : tool === 'wp' ? "Pozitsiyalarni harakat tartibida bosing (A — boshlang'ich); tugatish — A nuqta yoki Enter" : 'Poligon nuqtalarini bosing; yopish — birinchi nuqta yoki Enter'

  return (
    <div className="flex h-full min-h-0 flex-1">
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="relative min-h-0 flex-1 bg-video-bg">
          {isLoading ? (
            <Skeleton className="h-full w-full" />
          ) : (
            <ShapeEditor hub={hub} cameraId={id} defs={defs} shapes={hist.shapes} onChange={hist.change} tool={tool} onToolDone={() => setTool(null)} className="absolute inset-0" />
          )}
        </div>
        <div className="h-64 shrink-0 border-t p-2">
          {previewConfig && isV2 && (
            <V2Signal
              cameraId={id}
              config={previewConfig}
              roi={hist.shapes.roi?.length ? hist.shapes.roi : null}
              previewable={paramsDirty}
              stale={shapesDirty}
              pendingMethod={methodPending ? { from: methodName(savedMethod), to: methodName(params!.method) } : null}
              onPatch={setV2}
            />
          )}
          {previewConfig && !isV2 && (
            <EquipmentSignal
              cameraId={id}
              config={previewConfig}
              previewable={paramsDirty || wpDirty}
              pendingMethod={methodPending ? { from: methodName(savedMethod), to: methodName(params!.method) } : null}
              stale={shapesDirty}
              hasWaypoints={kp && !!(wpDirty ? wps : cfg?.kp_waypoints)}
              onThreshold={(v) => set('motion_threshold', Math.round(v * 10) / 10)}
              onCalibrate={(c) => setParams((p) => (p ? applyCalibration(p, c) : p))}
              onTeach={(r) => {
                hist.change({ ...hist.shapes, wp: r.waypoints }, true)
                set('kp_tolerance_pct', r.tolerance_pct)
              }}
            />
          )}
        </div>
        <EditorToolbar canUndo={hist.canUndo} canRedo={hist.canRedo} onUndo={hist.undo} onRedo={hist.redo} hint={toolHint} />
      </div>
      <aside className="flex w-[360px] shrink-0 flex-col border-l">
        <div className="flex-1 space-y-4 overflow-y-auto p-4">
          {params && (
            <section className="space-y-2">
              <h2 className="font-semibold">Hisoblash usuli</h2>
              <p className="text-xs text-muted-foreground">Faqat bittasi yoqiladi: biri yoqilsa, boshqalarining hisobi to'liq o'chadi (sozlamalari saqlanib qoladi).</p>
              <div className="space-y-1.5">
                {METHODS.map((m) => {
                  const on = params.method === m.value
                  const active = savedMethod === m.value
                  return (
                    <div key={m.value} className={cn('flex items-start gap-2.5 rounded-lg border p-2.5 transition-colors', on ? 'border-primary/60 bg-primary/5' : 'opacity-70')}>
                      <Checkbox
                        id={`method-${m.value}`}
                        className="mt-0.5"
                        checked={on}
                        onCheckedChange={(v) => {
                          if (v !== true || on) return // kamida bittasi doim yoqilgan
                          setTool(null)
                          set('method', m.value)
                        }}
                        title={on ? "Kamida bitta usul yoqilgan bo'lishi kerak — boshqasini yoqing" : undefined}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <Label htmlFor={`method-${m.value}`} className="cursor-pointer text-sm font-medium">
                            {glossary[m.term].term}
                          </Label>
                          <HintIcon id={m.term} />
                          <span className="ml-auto">
                            {on && active && <Badge className="bg-success/15 text-success">Hisoblayapti</Badge>}
                            {on && !active && <Badge className="bg-warning/15 text-warning">Saqlangach yoqiladi</Badge>}
                            {!on && active && <Badge className="bg-danger/15 text-danger">Saqlangach o'chadi</Badge>}
                            {!on && !active && <Badge variant="outline" className="text-muted-foreground">O'chirilgan</Badge>}
                          </span>
                        </div>
                        <p className="text-xs text-muted-foreground">{m.desc}</p>
                      </div>
                    </div>
                  )
                })}
              </div>
            </section>
          )}
          {isV2 && params && v2 ? (
            <V2Settings
              cameraId={id}
              v2={v2}
              setV2={setV2}
              shapes={{ roi: roiOk, light: !!v2light, ref: !!v2ref }}
              onTool={setTool}
              onClear={(k) => hist.change({ ...hist.shapes, [k]: null }, true)}
              models={cfg?.v2?.cycle_models ?? []}
              live={states[id]?.live?.equipment?.v2}
              dirty={dirty}
            />
          ) : kp && params ? (
            <KeypointSettings
              cameraId={id}
              params={params}
              set={set}
              homeReference={cfg?.home_reference ?? null}
              point={hist.shapes.kp?.[0] ?? null}
              waypoints={wps}
              roiOk={roiOk}
              onTool={setTool}
              onClear={(k) => hist.change({ ...hist.shapes, [k]: null }, true)}
            />
          ) : (
            <>
            <section className="space-y-2">
              <h2 className="font-semibold">1. Hududlar</h2>
              <div className="flex items-center justify-between gap-2">
                <Term id="roi" className="text-sm" />
                <div className="flex gap-1">
                  <Button size="xs" variant={roiOk ? 'outline' : 'default'} onClick={() => setTool('roi')}>
                    <PencilLine /> {roiOk ? 'Qayta' : 'Chizish'}
                  </Button>
                </div>
              </div>
              <div className="flex items-center justify-between gap-2">
                <Term id="controlZone" className="text-sm">
                  Nazorat zonasi <span className="text-xs text-muted-foreground">(ixtiyoriy)</span>
                </Term>
                <div className="flex gap-1">
                  <Button size="xs" variant="outline" onClick={() => setTool('control')}>
                    <PencilLine /> {hist.shapes.control?.length ? 'Qayta' : 'Chizish'}
                  </Button>
                  {!!hist.shapes.control?.length && (
                    <Button size="icon-xs" variant="ghost" onClick={() => hist.change({ ...hist.shapes, control: null }, true)} aria-label="Nazorat zonasini o'chirish">
                      <Eraser />
                    </Button>
                  )}
                </div>
              </div>
              <div className="space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <Term id="excludeZone" className="text-sm">
                    Istisno zonalari <span className="text-xs text-muted-foreground">(ixtiyoriy)</span>
                  </Term>
                  <Button
                    size="xs"
                    variant="outline"
                    disabled={!nextExclude()}
                    onClick={() => {
                      const k = nextExclude()
                      if (k) setTool(k)
                    }}
                  >
                    <Plus /> Qo'shish
                  </Button>
                </div>
                {excludeKeys.map((k, i) => (
                  <div key={k} className="flex items-center justify-between rounded-md bg-muted px-2 py-1 text-xs">
                    Istisno {i + 1}
                    <Button size="icon-xs" variant="ghost" onClick={() => hist.change({ ...hist.shapes, [k]: null }, true)} aria-label="O'chirish">
                      <X />
                    </Button>
                  </div>
                ))}
              </div>
            </section>
            <Separator />
            {params && (
              <>
                <section className="space-y-3">
                  <h2 className="font-semibold">2. Ish holati</h2>
                  <NumberField id="thr" label="Harakat chegarasi" unit="% ROI" value={params.motion_threshold} onChange={(v) => set('motion_threshold', v ?? 2)} min={0.1} max={100} step={0.1} hint="Grafikdagi chiziqni sudrab ham o'zgartirish mumkin" />
                  <div className="grid grid-cols-2 gap-3">
                    <NumberField id="minon" label="Min. ish vaqti" unit="s" value={params.min_on_sec} onChange={(v) => set('min_on_sec', v ?? 3)} min={0} step={0.5} />
                    <NumberField id="minoff" label="Min. to'xtash" unit="s" value={params.min_off_sec} onChange={(v) => set('min_off_sec', v ?? 10)} min={0} step={1} />
                  </div>
                  <NumberField
                    id="maxpause"
                    label={<Term id="maxPause" className="text-sm" />}
                    unit="s"
                    value={params.max_pause_sec}
                    onChange={(v) => set('max_pause_sec', v)}
                    min={0.5}
                    max={600}
                    step={0.5}
                    nullable
                    hint={params.max_pause_sec != null && params.max_pause_sec > params.min_off_sec ? "Min. to'xtashdan katta — amalda min. to'xtash ishlatiladi" : 'Eng oson: grafik ustidagi "Kalibrlash" tugmasi'}
                  />
                </section>
                <Separator />
                <section className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h2 className="flex items-center gap-1 font-semibold">
                      3. Sikl <HintIcon id="cycle" />
                    </h2>
                    <AutoDetect
                      cameraId={id}
                      onApply={(sg) =>
                        setParams((p) =>
                          p
                            ? {
                                ...p,
                                returns_per_cycle: sg.returns_per_cycle,
                                motion_threshold: sg.motion_threshold,
                                peak_min_height: sg.peak_min_height,
                                peak_min_distance_sec: sg.peak_min_distance_sec,
                                home_exit_threshold: sg.home_exit_threshold ?? p.home_exit_threshold,
                                home_return_threshold: sg.home_return_threshold ?? p.home_return_threshold,
                                reference_cycle_sec: p.auto_reference ? p.reference_cycle_sec : sg.reference_cycle_sec,
                              }
                            : p,
                        )
                      }
                    />
                  </div>
                  <SelectField
                    id="mode"
                    label="Sikl rejimi"
                    value={params.cycle_mode}
                    onChange={(v) => set('cycle_mode', v)}
                    options={[
                      { value: 'home', label: 'Tayanch holat bo\'yicha (asosiy)' },
                      { value: 'peaks', label: "Harakat cho'qqilari bo'yicha" },
                      { value: 'off', label: 'Sikl sanalmaydi' },
                    ]}
                  />
                  {params.cycle_mode !== 'off' && (
                    <NumberField
                      id="k"
                      label={params.cycle_mode === 'home' ? 'Siklga qaytishlar soni (K)' : "Siklga cho'qqilar soni (K)"}
                      value={params.returns_per_cycle}
                      onChange={(v) => set('returns_per_cycle', Math.max(1, Math.round(v ?? 1)))}
                      min={1}
                      max={20}
                      hint="Press — 1 (bitta tushib-ko'tarilish); ikki marta aylanish — 2"
                    />
                  )}
                  {params.cycle_mode === 'home' && cfg && cfg.signal_version < 2 && (
                    <div className="flex gap-2 rounded-md border border-warning/40 bg-warning/5 p-2 text-xs">
                      <TriangleAlert className="size-4 shrink-0 text-warning" />
                      <span>Tayanchdan farq endi yorug'likka chidamli usulda hisoblanadi. "Chiqdi/qaytdi" chegaralarini qayta kalibrlang (grafikda "Kalibrlash" yoki "Avto-aniqlash") va saqlang.</span>
                    </div>
                  )}
                  {params.cycle_mode === 'home' && <HomeReference cameraId={id} value={cfg?.home_reference ?? null} />}
                  <div className="flex items-center justify-between gap-2">
                    <Label htmlFor="autoref" className="flex items-center gap-1 text-sm">
                      <Term id="referenceCycle" />: avtomatik
                    </Label>
                    <Switch id="autoref" checked={params.auto_reference} onCheckedChange={(v) => set('auto_reference', v)} />
                  </div>
                  {!params.auto_reference && (
                    <NumberField id="ref" label="Etalon sikl vaqti" unit="s" value={params.reference_cycle_sec} onChange={(v) => set('reference_cycle_sec', v)} min={0.1} step={0.1} nullable />
                  )}
                </section>
                <Advanced>
                  <NumberField id="exit" label="'Chiqdi' chegarasi (tayanchdan farq)" unit="%" value={params.home_exit_threshold} onChange={(v) => set('home_exit_threshold', v ?? 12)} step={0.5} />
                  <NumberField id="ret" label="'Qaytdi' chegarasi" unit="%" value={params.home_return_threshold} onChange={(v) => set('home_return_threshold', v ?? 6)} step={0.5} />
                  <NumberField id="ph" label="Cho'qqi minimal balandligi" unit="%" value={params.peak_min_height} onChange={(v) => set('peak_min_height', v ?? 5)} step={0.5} />
                  <NumberField id="pd" label="Cho'qqilar orasidagi min. vaqt" unit="s" value={params.peak_min_distance_sec} onChange={(v) => set('peak_min_distance_sec', v ?? 0.5)} step={0.1} />
                  <NumberField id="ms" label="Mikro-to'xtash koeffitsienti" unit="× etalon" value={params.micro_stop_factor} onChange={(v) => set('micro_stop_factor', v ?? 1.5)} min={1.05} step={0.05} />
                </Advanced>
              </>
            )}
            </>
          )}
        </div>
        <div className="flex items-center justify-end gap-2 border-t p-3">
          <Button variant="ghost" size="sm" asChild>
            <Link to={`/cameras/${id}`}>Bekor qilish</Link>
          </Button>
          <Button size="sm" onClick={() => void doSave()} disabled={save.isPending || !dirty || !canSave} title={canSave ? undefined : isV2 ? "Kerakli zonalarni chizing va to'xtash taymerini tekshiring" : kp ? 'Avval kuzatiladigan nuqtani tanlang' : 'Avval ROI hududini chizing'}>
            {save.isPending ? <Loader2 className="animate-spin" /> : <Save />} Saqlash
          </Button>
        </div>
      </aside>
    </div>
  )
}

/** "Nuqta kuzatuvi" usuli sozlamalari: tayanch kadr va nuqta, harakat etaloni, ish holati. */
function KeypointSettings({
  cameraId,
  params,
  set,
  homeReference,
  point,
  waypoints,
  roiOk,
  onTool,
  onClear,
}: {
  cameraId: number
  params: Params
  set: <K extends keyof Params>(k: K, v: Params[K]) => void
  homeReference: string | null
  point: Point | null
  waypoints: Point[] | null
  roiOk: boolean
  onTool: (k: string) => void
  onClear: (k: 'roi' | 'wp' | 'kp') => void
}) {
  const labels = 'ABCDEFGH'
  return (
    <>
      <section className="space-y-2">
        <h2 className="font-semibold">1. Nuqta</h2>
        <HomeReference
          cameraId={cameraId}
          value={homeReference}
          marker={{ point, patch: params.kp_patch }}
          hint="Nuqta shabloni shu kadrdan kesiladi: kadrni uskuna A (boshlang'ich) holatida turganda oling, nuqtani ham shu holatda tanlang."
        />
        <div className="flex items-center justify-between gap-2">
          <Term id="kpPoint" className="text-sm" />
          <Button size="xs" variant={point ? 'outline' : 'default'} onClick={() => onTool('kp')}>
            <Crosshair /> {point ? 'Qayta tanlash' : 'Tanlash'}
          </Button>
        </div>
        <NumberField
          id="kppatch"
          label="Shablon o'lchami"
          unit="% kadr eni"
          value={Math.round(params.kp_patch * 1000) / 10}
          onChange={(v) => set('kp_patch', Math.min(25, Math.max(1, v ?? 5)) / 100)}
          min={1}
          max={25}
          step={0.5}
          hint="Nuqta atrofidagi kvadrat (tayanch kadrda sariq). Qismning o'zi sig'adigan, lekin fon kam tushadigan o'lcham tanlang."
        />
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm">
            Qidiruv hududi <span className="text-xs text-muted-foreground">(ixtiyoriy)</span>
          </span>
          <div className="flex gap-1">
            <Button size="xs" variant="outline" onClick={() => onTool('roi')}>
              <PencilLine /> {roiOk ? 'Qayta' : 'Chizish'}
            </Button>
            {roiOk && (
              <Button size="icon-xs" variant="ghost" onClick={() => onClear('roi')} aria-label="Qidiruv hududini o'chirish">
                <Eraser />
              </Button>
            )}
          </div>
        </div>
      </section>
      <Separator />
      <section className="space-y-3">
        <h2 className="flex items-center gap-1 font-semibold">
          2. <Term id="kpReference" />
        </h2>
        {waypoints ? (
          <div className="flex items-center justify-between gap-2 rounded-md bg-muted px-2 py-1.5 text-sm">
            <span className="num">
              {waypoints.map((_, i) => labels[i]).join(' → ')} → A <span className="text-xs text-muted-foreground">({waypoints.length} pozitsiya)</span>
            </span>
            <Button size="icon-xs" variant="ghost" onClick={() => onClear('wp')} aria-label="Etalonni o'chirish">
              <X />
            </Button>
          </div>
        ) : (
          <p className="rounded-md border border-dashed p-2 text-xs text-muted-foreground">
            Olinmagan. Nuqtani saqlab, uskuna bir necha sikl ishlagach grafikdagi <b>Etalon</b> tugmasini bosing va bitta to'liq siklni belgilang.
          </p>
        )}
        <div className="flex justify-end">
          <Button size="xs" variant="ghost" onClick={() => onTool('wp')}>
            <PencilLine /> Qo'lda chizish
          </Button>
        </div>
        <NumberField
          id="kptol"
          label={<Term id="kpTolerance" className="text-sm" />}
          unit="% yo'l"
          value={params.kp_tolerance_pct}
          onChange={(v) => set('kp_tolerance_pct', Math.min(50, Math.max(1, v ?? 15)))}
          min={1}
          max={50}
          step={1}
          hint="Kadrdagi doiralar — har pozitsiyaning bardosh radiusi"
        />
        <input
          type="range"
          min={1}
          max={50}
          step={1}
          value={params.kp_tolerance_pct}
          onChange={(e) => set('kp_tolerance_pct', Number(e.target.value))}
          className="w-full accent-warning"
          aria-label="Bardosh"
        />
      </section>
      <Separator />
      <section className="space-y-3">
        <h2 className="flex items-center gap-1 font-semibold">
          3. Ish holati <HintIcon id="cycle" />
        </h2>
        <p className="text-xs text-muted-foreground">Holat faqat sikllardan: sikl qayd etilsa — sikl boshidan ishlayapti; kutish vaqti ichida yangi sikl bo'lmasa — to'xtagan.</p>
        <NumberField
          id="kpwait"
          label={<Term id="kpWait" className="text-sm" />}
          unit="s"
          value={params.max_pause_sec}
          onChange={(v) => set('max_pause_sec', v)}
          min={0.5}
          max={600}
          step={0.5}
          nullable
          hint="Bo'sh — avtomatik"
        />
        <NumberField id="kpminoff" label="Min. to'xtash" unit="s" value={params.min_off_sec} onChange={(v) => set('min_off_sec', v ?? 10)} min={0} step={1} />
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor="kpautoref" className="flex items-center gap-1 text-sm">
            <Term id="referenceCycle" />: avtomatik
          </Label>
          <Switch id="kpautoref" checked={params.auto_reference} onCheckedChange={(v) => set('auto_reference', v)} />
        </div>
        {!params.auto_reference && (
          <NumberField id="kpref" label="Etalon sikl vaqti" unit="s" value={params.reference_cycle_sec} onChange={(v) => set('reference_cycle_sec', v)} min={0.1} step={0.1} nullable />
        )}
      </section>
      <Advanced>
        <NumberField id="kpms" label="Mikro-to'xtash koeffitsienti" unit="× etalon" value={params.micro_stop_factor} onChange={(v) => set('micro_stop_factor', v ?? 1.5)} min={1.05} step={0.05} />
      </Advanced>
    </>
  )
}
