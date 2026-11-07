"use client"

// The Fly view (#fly/<series uid>): fly through one series like a camera, Unreal-editor style,
// in 1–4 viewports over smooth structure meshes (Body = TotalSegmentator, Brain detail =
// SynthSeg; built by the backend, medvault/meshes.py) and a ray-marched volume render of the
// scan. Engine and controls: ./fly/*. Loaded on demand (next/dynamic, ssr: false) by page.tsx.
//
// State: this view owns its copy (FlyState: map, Show only, cut, crosshair, overlays), started
// once from what the NiiVue 3D view handed over (store.flyInit) and pushed to the engine in
// effects; the engine reports changes it makes itself (a click in a slice view moves the
// crosshair) through onStateChange. The engine's own `state` is the applied truth.

import * as React from "react"
import { NVImage } from "@niivue/niivue"
import { ArrowLeftIcon, BrainIcon, CircleHelpIcon, LayersIcon, ListFilterIcon, Loader2Icon, MapPinIcon, ScissorsIcon, BoxIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import { api, seriesUrl, type SeriesDetail } from "@/lib/api"
import { tags3d } from "@/lib/tags-api"
import { useMV } from "./store"
import { marksFrom } from "./tags3d"
import { prettyName, presetsFor, type OnlyMode, type Structure } from "./show-only"
import { brainGroup, brainPresets } from "./brain-map"
import { ShowOnlyPanel } from "./show-only-panel"
import { createEngine, SPEED_DEFAULT, type Engine, type ViewMode } from "./fly/engine"
import { attachFlyControls, isEditableTarget } from "./fly/controls"
import { SURFACE_DEFAULT, prepareLabels, prepareVolume, type NiftiLike, type PreparedVolume } from "./fly/volume-render"
import { fetchMeshes, MeshLayer } from "./fly/mesh-layer"
import { LAYOUTS, layoutRects, rectAt, type LayoutKind } from "./fly/layout"
import { CONTROLS_HINT, SLICE_NAME } from "./fly/overlays"
import { FLY_DEFAULT, cutAt, type ClipPlane, type FlyState, type MapKind } from "./fly/state"

/** the same windows as the 2D viewer (medvault/imaging.py PRESETS): centre / width, HU */
const CT_WINDOWS = [
  { id: "soft", label: "Soft tissue", c: 40, w: 400 },
  { id: "bone", label: "Bone", c: 400, w: 1800 },
  { id: "lung", label: "Lung", c: -600, w: 1500 },
  { id: "brain", label: "Brain", c: 40, w: 80 },
] as const

const MODES: { id: ViewMode; label: string; tip: string }[] = [
  { id: "free", label: "3D", tip: "Fly-through 3D camera" },
  { id: "front", label: "Front", tip: SLICE_NAME.front + " slice through the crosshair" },
  { id: "top", label: "Top", tip: SLICE_NAME.top + " slice through the crosshair" },
  { id: "side", label: "Side", tip: SLICE_NAME.side + " slice through the crosshair" },
]
const modesFor = (l: LayoutKind): ViewMode[] => (l === "4" ? ["free", "front", "top", "side"] : l === "1" ? ["free"] : ["free", "free"])

type CutSide = "front" | "top" | "side"
const CUTS: { id: CutSide; label: string; tip: string }[] = [
  { id: "front", label: "Front", tip: "Cut away the front half, at the crosshair (move it in a Front slice view, or scroll a Top / Side slice)" },
  { id: "top", label: "Top", tip: "Cut away the top half, at the crosshair" },
  { id: "side", label: "Side", tip: "Cut away the patient's left half, at the crosshair" },
]
const cutDirection = (c: CutSide, flip: boolean) =>
  c === "front" ? (flip ? "back" : "front") : c === "top" ? (flip ? "bottom" : "top") : flip ? "right" : "left"

type MeshState =
  | { key: string; status: "building"; jobId: number }
  | { key: string; status: "ready"; list: Structure[]; tris: number }
  | { key: string; status: "error"; msg: string }

const NO_LIST: Structure[] = []

type VolInfo = { log: string; auto: { min: number; max: number }; dims: number[]; src: number[]; mb: number }

/**
 * Fetch + parse a NIfTI and turn it into what the GPU needs, in one scope: the compressed bytes
 * and NiiVue's parsed voxels become garbage as soon as `make` is done (and the voxel array is
 * dropped from the NVImage explicitly, in case anything still holds it).
 */
async function loadNifti<T>(url: string, signal: AbortSignal, make: (img: NiftiLike) => Promise<T>): Promise<T> {
  const r = await fetch(url, { signal })
  if (!r.ok) throw new Error(await errText(r))
  let buf: ArrayBuffer | null = await r.arrayBuffer()
  let img: NVImage | null = await NVImage.loadFromUrl({ url: "x.nii.gz", name: "x.nii.gz", buffer: buf, colormap: "gray", opacity: 1 })
  buf = null
  try {
    return await make(img)
  } finally {
    img.img = undefined
    img = null
  }
}

const heapMB = () => {
  const m = (performance as unknown as { memory?: { usedJSHeapSize: number } }).memory
  return m ? `${Math.round(m.usedJSHeapSize / 1048576)} MB` : "n/a"
}

async function errText(r: Response) {
  try { const j = await r.json(); return (j?.error as string) || `${r.status} ${r.statusText}` } catch { return `${r.status} ${r.statusText}` }
}

export function FlyView({ seriesUid }: { seriesUid: string }) {
  const mv = useMV()
  const uid = seriesUid
  // what the NiiVue view handed over, read once
  const [init] = React.useState(() => (mv.flyInit?.seriesUid === seriesUid ? mv.flyInit : null))
  const [series, setSeries] = React.useState<SeriesDetail | null>(null)
  const [phase, setPhase] = React.useState<"series" | "volume" | "preparing" | "ready" | "error">("series")
  const [error, setError] = React.useState("")
  const [volInfo, setVolInfo] = React.useState<VolInfo | null>(null)
  const hostRef = React.useRef<HTMLDivElement>(null)
  const engineRef = React.useRef<Engine | null>(null)

  const [fly, setFly] = React.useState<FlyState>(() => ({ ...FLY_DEFAULT, showOnly: init?.showOnly ?? null }))
  const [mapPick, setMapPick] = React.useState<MapKind | null>(init?.map ?? null)
  const [customClip, setCustomClip] = React.useState<ClipPlane[] | null>(init?.clip?.length ? init.clip : null)
  const [cutSide, setCutSide] = React.useState<CutSide | null>(null)
  const [flip, setFlip] = React.useState(false)
  const [layout, setLayout] = React.useState<LayoutKind>("1")
  const [modes, setModes] = React.useState<ViewMode[]>(["free"])
  const [size, setSize] = React.useState({ w: 1, h: 1 })
  const [active, setActive] = React.useState(0)
  const [speed, setSpeed] = React.useState(SPEED_DEFAULT)
  const [perf, setPerf] = React.useState<{ ms: number; scale: number } | null>(null)
  const [hint, setHint] = React.useState(true)
  const [meshes, setMeshes] = React.useState<MeshState | null>(null)
  const [onlyOpen, setOnlyOpen] = React.useState(false)
  const [onlyMode, setOnlyMode] = React.useState<OnlyMode>(init?.onlyMode ?? "hide")
  const [fade, setFade] = React.useState(init?.fade ?? 0.7)
  const [showScan, setShowScan] = React.useState(true)
  const [opacity, setOpacity] = React.useState(0.5)
  const [surface, setSurface] = React.useState(SURFACE_DEFAULT)
  const [slices3d, setSlices3d] = React.useState(false)
  const [showMeshes, setShowMeshes] = React.useState(true)
  const [winId, setWinId] = React.useState<string | null>(null)

  // ---- the series ---------------------------------------------------------------------------
  React.useEffect(() => {
    let alive = true
    api<SeriesDetail>(seriesUrl(uid)).then((s) => {
      if (!alive) return
      if (!s.has_3d) { setError("This series has no 3D volume (single images, X-rays and cine loops can't be flown through)."); setPhase("error"); return }
      setSeries(s); setPhase("volume")
    }).catch((e) => { if (alive) { setError(`Couldn't open the series: ${(e as Error).message}`); setPhase("error") } })
    return () => { alive = false }
  }, [uid])
  const isCT = series?.modality === "CT"
  const haveSeries = !!series

  const hasBody = !!series?.has_labels, hasBrain = !!series?.has_brain_detail
  const map: MapKind | null = mapPick === "brain" && hasBrain ? "brain" : mapPick === "body" && hasBody ? "body"
    : hasBrain ? "brain" : hasBody ? "body" : null
  const meshKey = map ? `${uid}|${map}` : ""
  const meshNow = meshes && meshes.key === meshKey ? meshes : null

  // ---- engine + scan: a new canvas per mount (a lost WebGL context can't be reused) --------------
  React.useEffect(() => {
    const host = hostRef.current
    if (!host || !haveSeries) return
    let alive = true
    const abort = new AbortController()
    const canvas = document.createElement("canvas")
    canvas.tabIndex = 0 // keys fly only while the view has focus (or the right button is held)
    canvas.className = "absolute inset-0 block h-full w-full outline-none"
    canvas.setAttribute("aria-label", "Fly-through 3D view. Hold the right mouse button and move to look around, W A S D to fly; press ? for all controls.")
    host.prepend(canvas)
    let engine: Engine
    try {
      engine = createEngine(canvas)
    } catch (e) {
      canvas.remove()
      queueMicrotask(() => { if (alive) { setError(`This browser can't show 3D (WebGL 2 unavailable): ${(e as Error).message}`); setPhase("error") } })
      return () => { alive = false }
    }
    engineRef.current = engine
    // reachable from devtools / scripted checks as canvas.flyEngine (read-only)
    Object.defineProperty(canvas, "flyEngine", { value: engine })
    const offState = engine.onStateChange((s) => setFly((f) => (f.crosshair_lps === s.crosshair_lps ? f : { ...f, crosshair_lps: s.crosshair_lps })))
    let lastPerf = 0
    const offFrame = engine.onFrameTime((ms, scale) => {
      const now = performance.now()
      if (now - lastPerf < 500) return
      lastPerf = now
      setPerf({ ms: Math.round(ms), scale })
    })
    ;(async () => {
      try {
        // NiiVue only parses the NIfTI here (header, affine, voxels); three.js draws it
        const p: PreparedVolume = await loadNifti(`${seriesUrl(uid)}/volume.nii.gz`, abort.signal, (img) => {
          if (alive) setPhase("preparing")
          return prepareVolume(img, engine.max3dTextureSize, isCT)
        })
        if (!alive) return
        console.info(p.log)
        engine.setVolume(p) // uploads, then drops the JS copy of the voxels
        console.info(`[fly] JS heap after the scan is on the GPU: ${heapMB()}`)
        setVolInfo({ log: p.log, auto: p.auto, dims: p.dims, src: p.srcDims, mb: Math.round(p.bytes / 1048576) })
        setFly((f) => ({ ...f, crosshair_lps: engine.state.crosshair_lps }))
        setPhase("ready")
      } catch (e) {
        if (alive && !abort.signal.aborted) { setError(`The scan could not be loaded: ${(e as Error).message}`); setPhase("error") }
      }
    })()
    return () => {
      alive = false
      abort.abort()
      offState(); offFrame()
      engineRef.current = null
      engine.dispose()
      canvas.remove()
    }
  }, [uid, haveSeries, isCT])

  // the size of the drawing area (the viewport frames are laid out over it)
  React.useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const ro = new ResizeObserver(() => setSize({ w: Math.max(1, host.clientWidth), h: Math.max(1, host.clientHeight) }))
    ro.observe(host)
    return () => ro.disconnect()
  }, [])
  const rects = React.useMemo(() => layoutRects(layout, size.w, size.h), [layout, size.w, size.h])

  // ---- the structure meshes of the chosen map ---------------------------------------------------
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine) return
    if (!map) { engine.setMeshes(null); return }
    let alive = true
    const abort = new AbortController()
    const key = `${uid}|${map}`
    ;(async () => {
      try {
        const { index, bin } = await fetchMeshes(uid, map, abort.signal, (jobId) => { if (alive) setMeshes({ key, status: "building", jobId }) })
        if (!alive) return
        const t0 = performance.now()
        const layer = await MeshLayer.create(index, bin)
        if (!alive) { layer.dispose(); return }
        console.info(`[fly] ${map} surfaces: ${index.labels.length} structures, ${Math.round(layer.triangles() / 1000)}k triangles, ${(bin.byteLength / 1048576).toFixed(1)} MB, ready in ${Math.round(performance.now() - t0)} ms`)
        engine.setMeshes(layer)
        const list: Structure[] = index.labels.filter((l) => layer.meshes.has(l.id)).map((l) => map === "body"
          ? { id: l.id, name: prettyName(l.name), raw: l.name, rgb: l.color, ml: l.volume_ml }
          : { id: l.id, name: l.name, raw: l.name, rgb: l.color, group: brainGroup(l.name), ml: l.volume_ml })
        setMeshes({ key, status: "ready", list, tris: layer.triangles() })
      } catch (e) {
        if (alive && !abort.signal.aborted) setMeshes({ key, status: "error", msg: (e as Error).message })
      }
    })()
    return () => { alive = false; abort.abort() }
  }, [phase, uid, map])

  // ---- the same map's voxels: Show only strips the scan too (as in the NiiVue 3D view) ------------
  const [maskNote, setMaskNote] = React.useState<{ key: string; text: string } | null>(null)
  React.useEffect(() => {
    const engine = engineRef.current
    const vol = engine?.volume
    if (phase !== "ready" || !engine || !vol) return
    if (!map) { engine.setLabels(null); return }
    let alive = true
    const abort = new AbortController()
    const key = `${uid}|${map}`
    ;(async () => {
      try {
        const l = await loadNifti(`${seriesUrl(uid)}/${map === "brain" ? "synthseg-labels" : "labels"}.nii.gz`, abort.signal,
          (img) => prepareLabels(img, vol.prepared))
        if (!alive || engine.volume !== vol) return
        engine.setLabels(l)
        setMaskNote({ key, text: l ? "" : "The structure map doesn't line up with the scan, so Show only hides surfaces but not the scan." })
      } catch (e) {
        if (!alive || abort.signal.aborted) return
        engine.setLabels(null)
        setMaskNote({ key, text: `Show only can't strip the scan: ${(e as Error).message}` })
      }
    })()
    return () => { alive = false; abort.abort() }
  }, [phase, uid, map])

  // ---- tags ----------------------------------------------------------------------------------
  const tagTick = mv.tagTick
  const [tagCount, setTagCount] = React.useState(0)
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine) return
    let alive = true
    tags3d(uid).then((list) => {
      if (!alive || engineRef.current !== engine) return
      const marks = marksFrom(list)
      engine.setTags(marks)
      setTagCount(marks.length)
    }).catch(() => {})
    return () => { alive = false }
  }, [phase, uid, tagTick])

  // ---- shared state → engine --------------------------------------------------------------------
  const clip = React.useMemo<ClipPlane[]>(() => customClip ?? (cutSide ? [cutAt(cutDirection(cutSide, flip), fly.crosshair_lps)] : []),
    [customClip, cutSide, flip, fly.crosshair_lps])
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine) return
    engine.setState({ map: map ?? "body", showOnly: fly.showOnly, clip, overlays: fly.overlays })
  }, [phase, map, fly.showOnly, fly.overlays, clip, meshNow?.status])
  React.useEffect(() => { engineRef.current?.setOnlyStyle(onlyMode, fade) }, [onlyMode, fade, phase, meshNow?.status])

  const win = winId ?? (isCT ? (CT_WINDOWS.find((w) => w.id === series?.default_preset)?.id ?? "soft") : "auto")
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine || !volInfo) return
    const w = CT_WINDOWS.find((x) => x.id === win)
    if (isCT && w) engine.setWindow(w.c, w.w)
    else engine.setWindow((volInfo.auto.min + volInfo.auto.max) / 2, Math.max(1e-6, volInfo.auto.max - volInfo.auto.min))
  }, [phase, win, isCT, volInfo])
  React.useEffect(() => { engineRef.current?.setVolumeOpacity(opacity) }, [opacity, phase])
  React.useEffect(() => { engineRef.current?.setVolumeSurface(surface) }, [surface, phase])
  React.useEffect(() => { engineRef.current?.setShowVolume(showScan) }, [showScan, phase])
  React.useEffect(() => { engineRef.current?.setShowSlices(slices3d) }, [slices3d, phase])
  React.useEffect(() => { engineRef.current?.setShowMeshes(showMeshes) }, [showMeshes, phase])

  // ---- viewports + controls ------------------------------------------------------------------------
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine) return
    engine.setLayout(layout)
    engine.viewports.forEach((v, i) => v.setMode(modes[i] ?? "free"))
    const ctl = engine.viewports.map((v) => attachFlyControls(v, engine.canvas, { onSpeed: setSpeed }))
    return () => { for (const c of ctl) c.dispose() }
  }, [phase, layout, modes])

  const chooseLayout = (l: LayoutKind) => { setLayout(l); setModes(modesFor(l)) }
  const chooseMode = (i: number, m: ViewMode) => setModes((ms) => ms.map((x, k) => (k === i ? m : x)))
  const chooseMap = (m: MapKind) => { if (m === map) return; setMapPick(m); setFly((f) => ({ ...f, showOnly: null })) }
  const chooseCut = (c: CutSide | null) => { setCustomClip(null); setCutSide(c); if (!c) setFlip(false) }

  // "?" shows / hides the controls hint (never while typing)
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (isEditableTarget(e.target) || e.ctrlKey || e.metaKey || e.altKey) return
      if (e.key === "?") { e.preventDefault(); setHint((h) => !h) }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [])

  // the viewport under the cursor is the active one (keys and mouse act on it)
  const onHostMove = (e: React.PointerEvent) => {
    if (e.buttons) return
    const b = e.currentTarget.getBoundingClientRect()
    const i = rectAt(rects, e.clientX - b.left, e.clientY - b.top)
    if (i >= 0) setActive(i)
  }

  const back = async () => {
    if (!series) { mv.closeStudy(); return }
    await mv.openStudy(series.study_uid, false, uid)
    mv.setWant3d(uid)
  }

  const ready = phase === "ready"
  const onlySet = React.useMemo(() => (fly.showOnly ? new Set(fly.showOnly) : null), [fly.showOnly])
  const list = React.useMemo(() => (meshNow?.status === "ready" ? meshNow.list : NO_LIST), [meshNow])
  const presets = React.useMemo(() => (map === "brain" ? brainPresets(list) : presetsFor(list, isCT)), [list, map, isCT])
  const jobRow = meshNow?.status === "building" ? mv.jobs.find((j) => j.id === meshNow.jobId) : undefined
  const meshMsg = !map ? (ready ? "No structure map for this series yet (Map structures / Brain detail in the 3D view), so only the scan is shown." : "")
    : !meshNow ? (ready ? `Loading the ${map === "brain" ? "brain" : "body"} surfaces…` : "")
    : meshNow.status === "building" ? `Building smooth 3D surfaces (first time only)…${jobRow?.status === "running" ? ` ${Math.round(jobRow.progress * 100)}%` : ""}`
    : meshNow.status === "error" ? `3D surfaces unavailable: ${meshNow.msg}` : ""
  const modeOf = (i: number) => modes[i] ?? "free"
  const dims = volInfo ? volInfo.dims.join("×") : ""
  const down = volInfo && volInfo.dims.some((d, i) => d !== volInfo.src[i])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-1 border-b bg-card px-2 py-1.5">
        <Button size="xs" variant="ghost" onClick={back} title="Back to this series' 3D view"><ArrowLeftIcon /> Back</Button>
        <span className="mx-1 max-w-56 truncate text-[12px] font-medium" title={series?.description ?? ""}>{series?.description || "Series"}</span>
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        <div role="group" aria-label="Viewports" className="flex items-center gap-1">
          {LAYOUTS.map((l) => (
            <Button key={l.id} size="xs" variant={layout === l.id ? "secondary" : "ghost"} aria-pressed={layout === l.id}
              onClick={() => chooseLayout(l.id)} disabled={!ready} title={l.tip}>{l.label}</Button>
          ))}
        </div>
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        {(hasBody || hasBrain) && (
          <div role="group" aria-label="Structure map" className="flex items-center gap-1">
            <Button size="xs" variant={map === "body" ? "secondary" : "ghost"} aria-pressed={map === "body"} disabled={!ready || !hasBody}
              onClick={() => chooseMap("body")} title={hasBody ? "Body structures (TotalSegmentator)" : "No body structure map for this series"}>Body</Button>
            {hasBrain && (
              <Button size="xs" variant={map === "brain" ? "secondary" : "ghost"} aria-pressed={map === "brain"} disabled={!ready}
                onClick={() => chooseMap("brain")} title="Brain detail (SynthSeg): lobes, ventricles and deep structures"><BrainIcon /> Brain detail</Button>
            )}
            <Button size="xs" variant={showMeshes ? "secondary" : "ghost"} aria-pressed={showMeshes} disabled={!ready}
              onClick={() => setShowMeshes(!showMeshes)} title="The coloured structure surfaces (off: the scan alone)">Structures</Button>
            <Button size="xs" variant={onlyOpen || fly.showOnly ? "secondary" : "ghost"} aria-expanded={onlyOpen} disabled={!list.length}
              onClick={() => setOnlyOpen(!onlyOpen)} title="Show only some structures"><ListFilterIcon /> Show only{fly.showOnly ? ` (${fly.showOnly.length})` : ""}</Button>
          </div>
        )}
        <div role="group" aria-label="Cut" className="flex items-center gap-1">
          <ScissorsIcon className="ml-1 size-3.5 text-muted-foreground" aria-hidden />
          <Button size="xs" variant={!cutSide && !customClip ? "secondary" : "ghost"} aria-pressed={!cutSide && !customClip} disabled={!ready}
            onClick={() => chooseCut(null)} title="No cut">No cut</Button>
          {CUTS.map((c) => (
            <Button key={c.id} size="xs" variant={cutSide === c.id ? "secondary" : "ghost"} aria-pressed={cutSide === c.id} disabled={!ready}
              onClick={() => chooseCut(c.id)} title={c.tip}>{c.label}</Button>
          ))}
          {customClip && <span className="text-[11px] text-muted-foreground" title="The cut from the 3D view">(cut from 3D view)</span>}
          {cutSide && <Button size="xs" variant={flip ? "secondary" : "ghost"} aria-pressed={flip} onClick={() => setFlip(!flip)} title="Keep the other half instead">Flip</Button>}
        </div>
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        <Button size="xs" variant={showScan ? "secondary" : "ghost"} aria-pressed={showScan} disabled={!ready} onClick={() => setShowScan(!showScan)}
          title="The scan itself, as a see-through volume"><BoxIcon /> Scan</Button>
        <label className="flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground" title="How solid the scan looks (lower = see further in)">
          <Slider className="w-16 shrink-0 data-horizontal:w-16" min={0.05} max={1} step={0.05} value={[opacity]} disabled={!ready || !showScan} aria-label="Scan opacity"
            onValueChange={(v) => setOpacity(Array.isArray(v) ? v[0] : (v as number))} />
        </label>
        <label className="flex shrink-0 items-center gap-1 text-[11px] text-muted-foreground"
          title="Surface: uniform tissue is see-through and only its boundaries show, so you can fly inside. Solid: the scan as a dense volume (the old look).">
          Surface
          <Slider className="w-14 shrink-0 data-horizontal:w-14" min={0} max={1} step={0.05} value={[1 - surface]} disabled={!ready || !showScan} aria-label="Scan look: surface to solid"
            onValueChange={(v) => setSurface(1 - (Array.isArray(v) ? v[0] : (v as number)))} />
          Solid
        </label>
        {isCT && CT_WINDOWS.map((w) => (
          <Button key={w.id} size="xs" variant={win === w.id ? "secondary" : "ghost"} aria-pressed={win === w.id} disabled={!ready}
            onClick={() => setWinId(w.id)} title={`W ${w.w} / L ${w.c}`}>{w.label}</Button>
        ))}
        <Button size="xs" variant={slices3d ? "secondary" : "ghost"} aria-pressed={slices3d} disabled={!ready} onClick={() => setSlices3d(!slices3d)}
          title="Show the front, top and side slices (through the crosshair) in the 3D views"><LayersIcon /> Slices</Button>
        <Button size="xs" variant={fly.overlays.tags && tagCount ? "secondary" : "ghost"} aria-pressed={fly.overlays.tags} disabled={!ready || !tagCount}
          onClick={() => setFly((f) => ({ ...f, overlays: { ...f.overlays, tags: !f.overlays.tags } }))}
          title={tagCount ? "Show your tags" : "No tags on this series yet"}><MapPinIcon /> Tags{tagCount ? ` (${tagCount})` : ""}</Button>
        <Button size="xs" variant={hint ? "secondary" : "ghost"} aria-pressed={hint} onClick={() => setHint(!hint)} title="Controls (?)"><CircleHelpIcon /> ?</Button>
      </div>

      <div ref={hostRef} className="relative min-h-0 flex-1 overflow-hidden bg-black" onPointerMove={onHostMove}>
        {/* the canvas is prepended here by the effect */}
        {rects.map((r, i) => (
          <div key={i} className={`pointer-events-none absolute ${rects.length > 1 && active === i ? "ring-2 ring-sky-400/80 ring-inset" : ""}`}
            style={{ left: r.x, top: r.y, width: r.w, height: r.h }}>
            {ready && (
              <div className="pointer-events-auto absolute top-1.5 right-1.5 flex gap-0.5 rounded bg-black/55 p-0.5" role="group" aria-label={`View ${i + 1}`}>
                {MODES.map((m) => (
                  <button key={m.id} type="button" title={m.tip} aria-pressed={modeOf(i) === m.id} onClick={() => chooseMode(i, m.id)}
                    className={`rounded px-1.5 py-0.5 text-[11px] text-white/85 hover:bg-white/15 ${modeOf(i) === m.id ? "bg-white/25 text-white" : ""}`}>{m.label}</button>
                ))}
              </div>
            )}
            {modeOf(i) !== "free" && ready && (
              <span className="absolute bottom-1.5 left-2 text-[11px] text-white/70">{SLICE_NAME[modeOf(i) as Exclude<ViewMode, "free">]}</span>
            )}
          </div>
        ))}
        {onlyOpen && list.length > 0 && (
          <div className="pointer-events-none absolute inset-0">
            <ShowOnlyPanel list={list} presets={presets} only={onlySet}
              setOnly={(s) => setFly((f) => ({ ...f, showOnly: s ? [...s].sort((a, b) => a - b) : null }))}
              mode={onlyMode} setMode={setOnlyMode} fade={fade} setFade={setFade} onClose={() => setOnlyOpen(false)} />
          </div>
        )}
        {hint && ready && (
          <div className="pointer-events-auto absolute bottom-2 left-2 max-w-[22rem] rounded-md bg-black/70 px-2.5 py-2 text-[11px] leading-snug text-white/85 ring-1 ring-white/10" role="note" aria-label="Fly controls">
            <div className="mb-1 flex items-center justify-between"><b className="font-medium text-white">Controls</b>
              <button type="button" className="rounded px-1 text-white/60 hover:bg-white/15" onClick={() => setHint(false)} aria-label="Hide the controls">?</button></div>
            <ul className="space-y-0.5">
              {CONTROLS_HINT.map((h) => <li key={h.keys}><span className="text-white">{h.keys}</span> — {h.what}</li>)}
            </ul>
          </div>
        )}
        {(phase !== "ready" || meshMsg) && phase !== "error" && (
          <div className="pointer-events-none absolute inset-x-0 top-10 flex justify-center px-2" aria-live="polite">
            <span className="flex items-center gap-1.5 rounded bg-black/70 px-2.5 py-1 text-[12px] text-white/90">
              {(phase !== "ready" || meshNow?.status === "building" || (map && !meshNow)) && <Loader2Icon className="size-3.5 animate-spin" />}
              {phase === "series" ? "Opening the series…" : phase === "volume" ? "Downloading the scan…" : phase === "preparing" ? "Preparing the scan for 3D…" : meshMsg}
            </span>
          </div>
        )}
        {phase === "error" && (
          <div className="absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-white/80" role="alert">{error}</div>
        )}
        {ready && (
          <div className="pointer-events-none absolute right-2 bottom-1.5 text-right text-[11px] text-white/60 tabular-nums" title={volInfo?.log}>
            Speed {Math.round(speed)} mm/s
            {perf ? ` · ${Math.round(perf.scale * 100)}% · ${perf.ms} ms` : ""}
            {dims ? ` · scan ${dims}${down ? " (reduced to fit)" : ""}` : ""}
            {meshNow?.status === "ready" ? ` · ${Math.round(meshNow.tris / 1000)}k triangles` : ""}
            {maskNote?.key === meshKey && maskNote.text && meshNow?.status !== "error"
              ? <span className="block max-w-[40rem] truncate text-flag" title={maskNote.text}>{maskNote.text}</span> : null}
          </div>
        )}
      </div>
    </div>
  )
}
