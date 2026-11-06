"use client"

// Interactive 3D view of one series: a volume rendering you can rotate, optionally with the
// TotalSegmentator organ labels in colour, and an "all slices + 3D" layout with L/R/A/P/S/I
// letters so sides can be checked. Loaded on demand (next/dynamic, ssr:false) by viewer.tsx.
//
// NiiVue 0.69.0 (pinned; bundled into web/out so it works offline). It reads the NIfTI affines
// (RAS+) itself — nothing here flips or reorients anything.

import * as React from "react"
import { Niivue, NVImage, SHOW_RENDER, MULTIPLANAR_TYPE, type NiiVueLocation } from "@niivue/niivue"
import { BoxIcon, LayoutGridIcon, LayersIcon, Loader2Icon, RotateCcwIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import { seriesUrl, type SeriesDetail } from "@/lib/api"

export type Layout = "render" | "multi"
type Probe = { name: string | null; mm: [number, number, number]; inLabels: boolean }

// CT windows (HU): width / level
const CT_PRESETS = [
  { id: "soft", label: "Soft tissue", w: 400, l: 40 },
  { id: "bone", label: "Bone", w: 1800, l: 400 },
  { id: "lung", label: "Lung", w: 1500, l: -600 },
] as const

/** Fallback only (labels-colors.json missing): a deterministic colour per label id. Normally the
 * backend's palette is used, so an organ has the same colour here as in the 2D organ overlay. */
function labelColour(id: number): [number, number, number] {
  const h = (id * 137.508) % 360, s = 0.7, l = 0.55
  const f = (n: number) => {
    const k = (n + h / 30) % 12
    return Math.round(255 * (l - s * Math.min(l, 1 - l) * Math.max(-1, Math.min(k - 3, 9 - k, 1))))
  }
  return [f(0), f(8), f(4)]
}

// starting view: from the front, slightly above (azimuth 180 = anterior in NiiVue, checked
// against its orientation cube) — so patient right is on screen left, as in the 2D slices
const FRONT: [number, number] = [180, 15]

const pretty = (s: string) => s.replace(/_/g, " ")

/** "R 12 · A 30 · S 40 mm" from RAS+ millimetres (+x = patient right, +y = anterior, +z = superior). */
function rasText(mm: [number, number, number]) {
  const ax = (v: number, pos: string, neg: string) => `${v >= 0 ? pos : neg} ${Math.abs(v).toFixed(0)}`
  return `${ax(mm[0], "R", "L")} · ${ax(mm[1], "A", "P")} · ${ax(mm[2], "S", "I")} mm`
}

async function fetchOk(url: string, signal: AbortSignal): Promise<Response> {
  const r = await fetch(url, { signal })
  if (!r.ok) {
    const j = await r.json().catch(() => ({}))
    throw new Error(j.error || j.detail || `${r.status} ${r.statusText}`)
  }
  return r
}

export function View3D({ series, initialLayout = "render" }: { series: SeriesDetail; initialLayout?: Layout }) {
  const uid = series.series_uid
  const isCT = series.modality === "CT"
  const hostRef = React.useRef<HTMLDivElement>(null)
  const nvRef = React.useRef<Niivue | null>(null)
  const namesRef = React.useRef<Record<number, string>>({})
  const autoRef = React.useRef<{ min: number; max: number } | null>(null)

  const [phase, setPhase] = React.useState<"building" | "loading" | "ready" | "error">("building")
  const [error, setError] = React.useState("")
  const [labelNote, setLabelNote] = React.useState("")
  const [hasLabelVol, setHasLabelVol] = React.useState(false)
  const [legend, setLegend] = React.useState<{ id: number; name: string; rgb: [number, number, number] }[]>([])
  const [layout, setLayout] = React.useState<Layout>(initialLayout)
  const [showLabels, setShowLabels] = React.useState(true)
  const [labelOpacity, setLabelOpacity] = React.useState(0.8)
  const [preset, setPreset] = React.useState<string>(isCT ? "soft" : "auto")
  const [bri, setBri] = React.useState(0) // MR brightness, -1..1
  const [con, setCon] = React.useState(0) // MR contrast, -1..1
  const [wlTick, setWlTick] = React.useState(0) // re-apply a preset after NiiVue right-drag changed it
  const [hover, setHover] = React.useState<Probe | null>(null)
  const [picked, setPicked] = React.useState<Probe | null>(null)

  // ---- create NiiVue on a fresh canvas, load volume (+ labels); dispose on unmount ----------
  React.useEffect(() => {
    const host = hostRef.current
    if (!host) return
    let alive = true
    // a new canvas per mount: a canvas whose WebGL context was lost can't be reused
    const canvas = document.createElement("canvas")
    canvas.tabIndex = 0 // NiiVue's own keys only act while its canvas has focus
    canvas.className = "block h-full w-full outline-none"
    host.appendChild(canvas)
    const nv = new Niivue({
      backColor: [0, 0, 0, 1],
      // patient right on screen LEFT in axial/coronal slices, like the 2D viewer and radiology
      isRadiologicalConvention: true,
      isOrientationTextVisible: true,
      showAllOrientationMarkers: true,
      isOrientCube: true,
      multiplanarShowRender: SHOW_RENDER.ALWAYS,
      multiplanarLayout: MULTIPLANAR_TYPE.GRID,
      crosshairColor: [0.3, 0.8, 1, 0.9],
      crosshairWidth: 1,
      show3Dcrosshair: false,
      isColorbar: false,
      dragAndDropEnabled: false,
      viewModeHotKey: "", // we own the layout; don't let "V" cycle it behind our back
      loadingText: "",
      logLevel: "warn",
    })
    nvRef.current = nv
    const abort = new AbortController()

    const probe = (mm: ArrayLike<number>): Probe => {
      const p: Probe = { name: null, mm: [mm[0], mm[1], mm[2]], inLabels: false }
      const lab = nv.volumes[1] as NVImage | undefined
      if (!lab) return p
      // mm2vox gives voxel indices in NiiVue's RAS-reoriented grid (and getValue takes those,
      // permuting back to the file's order itself), so bound them by dimsRAS — not hdr.dims, which
      // is the file's native axis order and differs whenever the axes are permuted
      const v = lab.mm2vox(Array.from(mm).slice(0, 3)) as ArrayLike<number>
      const d = lab.dimsRAS
      if (!d || v[0] < 0 || v[1] < 0 || v[2] < 0 || v[0] >= d[1] || v[1] >= d[2] || v[2] >= d[3]) return p
      const val = Math.round(lab.getValue(v[0], v[1], v[2]))
      return { ...p, inLabels: true, name: val > 0 ? (namesRef.current[val] ?? `label ${val}`) : null }
    }
    nv.onLocationChange = (loc: unknown) => {
      if (!alive) return
      const l = loc as NiiVueLocation
      setPicked(probe(l.mm))
    }

    // hover: NiiVue only reports clicks, so look the label up ourselves on the 2D slice tiles
    let raf = 0
    const onMove = (e: PointerEvent) => {
      if (e.buttons || !nv.volumes.length) return
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const r = canvas.getBoundingClientRect(), dpr = nv.uiData.dpr || 1
        const frac = nv.canvasPos2frac([(e.clientX - r.left) * dpr, (e.clientY - r.top) * dpr])
        setHover(frac[0] < 0 ? null : probe(nv.frac2mm(frac)))
      })
    }
    const onLeave = () => { cancelAnimationFrame(raf); setHover(null) }
    // a plain click on the 3D render: NiiVue only depth-picks on touch (long-press / double-tap),
    // so ask it to here — the next draw reads the surface point under the cursor, moves the
    // crosshair there and fires onLocationChange. It picks the first visible surface.
    let down: [number, number] | null = null
    const onDown = (e: PointerEvent) => { down = e.button === 0 ? [e.clientX, e.clientY] : null }
    const onUp = (e: PointerEvent) => {
      const d = down
      down = null
      if (!d || Math.hypot(e.clientX - d[0], e.clientY - d[1]) > 4 || !nv.volumes.length) return
      const r = canvas.getBoundingClientRect(), dpr = nv.uiData.dpr || 1
      if (nv.inRenderTile((e.clientX - r.left) * dpr, (e.clientY - r.top) * dpr) < 0) return
      nv.uiData.mouseDepthPicker = true
      nv.drawScene()
      nv.drawScene()
    }
    canvas.addEventListener("pointermove", onMove)
    canvas.addEventListener("pointerleave", onLeave)
    canvas.addEventListener("pointerdown", onDown)
    canvas.addEventListener("pointerup", onUp)
    // the page itself must never scroll under the 3D view (NiiVue handles zoom/slice on the canvas)
    const stopWheel = (e: WheelEvent) => e.preventDefault()
    host.addEventListener("wheel", stopWheel, { passive: false })

    ;(async () => {
      try {
        await nv.attachToCanvas(canvas)
      } catch (e) {
        if (alive) { setError(`This browser can't show 3D (WebGL 2 unavailable): ${(e as Error).message}`); setPhase("error") }
        return
      }
      try {
        const base = seriesUrl(uid), signal = abort.signal
        const volP = fetchOk(`${base}/volume.nii.gz`, signal).then((r) => r.arrayBuffer())
        const labP = series.has_labels
          ? Promise.all([
              fetchOk(`${base}/labels.nii.gz`, signal).then((r) => r.arrayBuffer()),
              fetchOk(`${base}/labels.json`, signal).then((r) => r.json() as Promise<Record<string, string>>),
              // the 2D overlay's colours; without them fall back to our own palette
              fetchOk(`${base}/labels-colors.json`, signal)
                .then((r) => r.json() as Promise<Record<string, [number, number, number]>>).catch(() => null),
            ])
          : null
        labP?.catch(() => {}) // handled below; don't let an early rejection go unobserved
        const vol = await volP
        if (!alive) return
        setPhase("loading")
        let lab: [ArrayBuffer, Record<string, string>, Record<string, [number, number, number]> | null] | null = null
        if (labP) {
          try { lab = await labP } catch (e) { if (alive) setLabelNote(`Organ labels unavailable: ${(e as Error).message}`) }
        }
        if (!alive) return
        // we fetched the bytes ourselves (to show the API's error text); nv.loadVolumes() would
        // drop `buffer` and re-fetch, so build the NVImages directly. The .nii.gz name drives
        // format detection; NiiVue decompresses the gzip itself.
        const img = await NVImage.loadFromUrl({ url: "volume.nii.gz", name: "volume.nii.gz", buffer: vol, colormap: "gray", opacity: 1 })
        const labImg = lab
          ? await NVImage.loadFromUrl({ url: "labels.nii.gz", name: "labels.nii.gz", buffer: lab[0], colormap: "gray", opacity: 0.8 })
          : null
        if (!alive) return
        nv.addVolume(img)
        if (labImg) nv.addVolume(labImg)
        const v0 = nv.volumes[0]
        autoRef.current = { min: v0.cal_min ?? 0, max: v0.cal_max ?? 1 }
        if (lab && nv.volumes[1]) {
          // ids have gaps (e.g. 2,3,4,5): build the table from the keys; 0 = background, transparent
          const ids = Object.keys(lab[1]).map(Number).filter((n) => Number.isInteger(n) && n > 0).sort((a, b) => a - b)
          const names: Record<number, string> = {}
          ids.forEach((id) => { names[id] = pretty(lab![1][String(id)]) })
          namesRef.current = names
          const served = lab[2]
          const cols = ids.map((id) => {
            const c = served?.[String(id)]
            return Array.isArray(c) && c.length === 3 ? [c[0], c[1], c[2]] as [number, number, number] : labelColour(id)
          })
          nv.volumes[1].setColormapLabel({
            I: [0, ...ids], R: [0, ...cols.map((c) => c[0])], G: [0, ...cols.map((c) => c[1])],
            B: [0, ...cols.map((c) => c[2])], A: [0, ...ids.map(() => 255)], labels: ["", ...ids.map((id) => names[id])],
          })
          nv.updateGLVolume()
          setLegend(ids.map((id, k) => ({ id, name: names[id], rgb: cols[k] })))
          setHasLabelVol(true)
        }
        nv.setRenderAzimuthElevation(...FRONT)
        nv.setSliceType(nv.sliceTypeRender)
        setPhase("ready")
      } catch (e) {
        if (alive && !abort.signal.aborted) { setError((e as Error).message); setPhase("error") }
      }
    })()

    return () => {
      alive = false
      abort.abort() // stop downloading a volume nobody will see
      cancelAnimationFrame(raf)
      canvas.removeEventListener("pointermove", onMove)
      canvas.removeEventListener("pointerleave", onLeave)
      canvas.removeEventListener("pointerdown", onDown)
      canvas.removeEventListener("pointerup", onUp)
      host.removeEventListener("wheel", stopWheel)
      nvRef.current = null
      try { nv.cleanup() } catch { /* not attached yet */ }
      try {
        nv.volumes = []
        const gl = canvas.getContext("webgl2")
        gl?.getExtension("WEBGL_lose_context")?.loseContext() // free GPU memory now, not at GC time
      } catch { /* ignore */ }
      canvas.remove()
    }
  }, [uid, series.has_labels])

  // the canvas is created by the effect above; keep its accessible name current separately
  const desc = series.description
  React.useEffect(() => {
    hostRef.current?.querySelector("canvas")?.setAttribute("aria-label",
      `Interactive 3D view of ${desc || "this series"}. Drag to rotate, scroll to zoom; organ names and positions are shown below.`)
  }, [desc, uid, series.has_labels])

  // ---- apply controls to NiiVue ---------------------------------------------------------
  React.useEffect(() => {
    const nv = nvRef.current
    if (phase !== "ready" || !nv) return
    nv.setSliceType(layout === "render" ? nv.sliceTypeRender : nv.sliceTypeMultiplanar)
  }, [layout, phase])

  React.useEffect(() => {
    const nv = nvRef.current
    if (phase !== "ready" || !nv || !hasLabelVol || nv.volumes.length < 2) return
    nv.setOpacity(1, showLabels ? labelOpacity : 0)
  }, [showLabels, labelOpacity, hasLabelVol, phase])

  React.useEffect(() => {
    const nv = nvRef.current, auto = autoRef.current
    if (phase !== "ready" || !nv || !auto || !nv.volumes.length) return
    const v = nv.volumes[0]
    const p = CT_PRESETS.find((x) => x.id === preset)
    if (isCT && p) {
      v.cal_min = p.l - p.w / 2
      v.cal_max = p.l + p.w / 2
    } else {
      const w0 = Math.max(auto.max - auto.min, 1e-6), c0 = (auto.min + auto.max) / 2
      const w = w0 * Math.pow(2, -2 * con), c = c0 - bri * w0 * 0.5
      v.cal_min = c - w / 2
      v.cal_max = c + w / 2
    }
    nv.updateGLVolume()
  }, [preset, bri, con, isCT, phase, wlTick])

  const resetView = () => {
    const nv = nvRef.current
    if (!nv) return
    nv.setRenderAzimuthElevation(...FRONT)
    nv.scene.volScaleMultiplier = 1
    nv.drawScene()
  }

  const info = hover ?? picked
  const ready = phase === "ready"

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* 3D controls */}
      <div className="flex flex-wrap items-center gap-1 border-b bg-card px-2 py-1.5">
        <Button size="xs" variant={layout === "render" ? "secondary" : "ghost"} aria-pressed={layout === "render"}
          onClick={() => setLayout("render")} disabled={!ready} title="Just the rotatable 3D view"><BoxIcon /> Render only</Button>
        <Button size="xs" variant={layout === "multi" ? "secondary" : "ghost"} aria-pressed={layout === "multi"}
          onClick={() => setLayout("multi")} disabled={!ready} title="Axial, coronal and sagittal slices with the 3D view">
          <LayoutGridIcon /> Slices + 3D
        </Button>
        <Button size="xs" variant="ghost" onClick={resetView} disabled={!ready} title="Reset rotation and zoom"><RotateCcwIcon /> Reset</Button>
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        {isCT ? CT_PRESETS.map((p) => (
          <Button key={p.id} size="xs" variant={preset === p.id ? "secondary" : "ghost"} aria-pressed={preset === p.id}
            onClick={() => { setPreset(p.id); setWlTick((t) => t + 1) }} disabled={!ready} title={`W ${p.w} / L ${p.l}`}>{p.label}</Button>
        )) : (
          <>
            <Button size="xs" variant={bri === 0 && con === 0 ? "secondary" : "ghost"} aria-pressed={bri === 0 && con === 0}
              onClick={() => { setBri(0); setCon(0); setWlTick((t) => t + 1) }} disabled={!ready}>Auto</Button>
            <label className="flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground">Brightness
              <Slider className="w-20 shrink-0 data-horizontal:w-20" min={-1} max={1} step={0.02} value={[bri]} disabled={!ready} aria-label="Brightness"
                onValueChange={(v) => setBri(Array.isArray(v) ? v[0] : (v as number))} />
            </label>
            <label className="ml-2 flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground">Contrast
              <Slider className="w-20 shrink-0 data-horizontal:w-20" min={-1} max={1} step={0.02} value={[con]} disabled={!ready} aria-label="Contrast"
                onValueChange={(v) => setCon(Array.isArray(v) ? v[0] : (v as number))} />
            </label>
          </>
        )}
        {hasLabelVol && (
          <>
            <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
            <Button size="xs" variant={showLabels ? "secondary" : "ghost"} aria-pressed={showLabels}
              onClick={() => setShowLabels(!showLabels)} title="Colour the organs TotalSegmentator found">
              <LayersIcon /> Organ labels
            </Button>
            <label className="flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground">Opacity
              <Slider className="w-20 shrink-0 data-horizontal:w-20" min={0} max={1} step={0.05} value={[labelOpacity]} disabled={!showLabels} aria-label="Organ label opacity"
                onValueChange={(v) => setLabelOpacity(Array.isArray(v) ? v[0] : (v as number))} />
            </label>
          </>
        )}
        <span className="ml-auto hidden text-[11px] text-muted-foreground 2xl:inline">
          Drag = rotate · Scroll = zoom · Click = {hasLabelVol ? "name structure" : "show position"}{layout === "multi" ? " · Right-drag = contrast" : ""}
        </span>
      </div>

      {/* canvas host (the canvas is created/removed by the effect above) */}
      <div className="relative min-h-0 flex-1 overflow-hidden bg-black">
        <div ref={hostRef} className="absolute inset-0" />
        {(phase === "building" || phase === "loading") && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 text-sm text-white/80">
            <Loader2Icon className="size-4 animate-spin" />
            {phase === "building" ? "Building 3D volume… (the first time can take a few seconds)" : "Loading 3D view…"}
          </div>
        )}
        {phase === "error" && (
          <div className="absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-flag">{error}</div>
        )}
        {ready && (
          <div className="pointer-events-none absolute right-3 bottom-2 max-w-[70%] text-right text-xs leading-relaxed text-white/85 [text-shadow:0_1px_2px_#000]">
            {info ? (
              <>
                {hasLabelVol && <b className="font-medium">{info.name ?? (info.inLabels ? "no labelled structure" : "outside the scan")}</b>}
                {hasLabelVol && " · "}{rasText(info.mm)}
              </>
            ) : layout === "render" ? `Click the 3D view, or switch to Slices + 3D, to ${hasLabelVol ? "name a structure" : "read the position"}` : "Hover or click a slice"}
            {labelNote && <><br /><span className="text-flag">{labelNote}</span></>}
          </div>
        )}
        {ready && hasLabelVol && showLabels && legend.length > 0 && (
          <div className="pointer-events-none absolute top-2 right-3 max-h-[60%] overflow-hidden rounded-md bg-black/60 px-2 py-1 text-[11px] leading-5 text-white/90">
            {legend.map((l) => (
              <div key={l.id} className="flex items-center gap-1.5">
                <i className="inline-block size-2.5 rounded-sm" style={{ background: `rgb(${l.rgb.join(",")})` }} />{l.name}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
