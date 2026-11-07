"use client"

// Interactive 3D view of one series: a volume rendering you can rotate, optionally with the
// TotalSegmentator organ labels in colour, and an "all slices + 3D" layout with L/R/A/P/S/I
// letters so sides can be checked. Loaded on demand (next/dynamic, ssr:false) by viewer.tsx.
//
// NiiVue 0.69.0 (pinned; bundled into web/out so it works offline). It reads the NIfTI affines
// (RAS+) itself — nothing here flips or reorients anything.

import * as React from "react"
import { Niivue, NVImage, NVMesh, SHOW_RENDER, MULTIPLANAR_TYPE, type NiiVueLocation } from "@niivue/niivue"
import { BoxIcon, LayoutGridIcon, LayersIcon, ListFilterIcon, Loader2Icon, RotateCcwIcon, ScissorsIcon, SparklesIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import { post, seriesUrl, type SeriesDetail } from "@/lib/api"
import { ExploreBar } from "./explore-bar"
import {
  AXES, AXIS_INDEX, EXPLORE_DEFAULT, NO_CLIP, cameraDir, clipPlanesFor, crossForDepth, dominantAxis, facingOctant,
  isRemoved, linkedDepth, planeMesh, type Explore, type Vec3,
} from "./explore3d"
import { minOf, prettyName, sameGrid, presetsFor, writeMasked, type OnlyMode, type Structure } from "./show-only"
import { ShowOnlyPanel } from "./show-only-panel"
import { useMV } from "./store"

export type Layout = "render" | "multi"
/** hidden: the voxel is a structure that "Show only" leaves out (so it isn't named) */
type Probe = { name: string | null; mm: [number, number, number]; inLabels: boolean; hidden?: boolean }

type Voxels = Float32Array | Float64Array | Int8Array | Uint8Array | Int16Array | Uint16Array | Int32Array | Uint32Array
/** "Show only" masking state: the label voxels (same grid as the scan), an untouched copy of the
 * scan's voxels while a filter is on (null when off: the scan's own array is then the original),
 * and the background value hidden voxels are set to. */
type Mask = { labels: Voxels; max: number; orig: Voxels | null; bg: number | null; lutFiltered: boolean }

/** label colour table with the structures "Show only" leaves out made transparent */
function setLabelLut(lab: NVImage, list: Structure[], only: ReadonlySet<number> | null) {
  lab.setColormapLabel({
    I: [0, ...list.map((s) => s.id)], R: [0, ...list.map((s) => s.rgb[0])], G: [0, ...list.map((s) => s.rgb[1])],
    B: [0, ...list.map((s) => s.rgb[2])], A: [0, ...list.map((s) => (!only || only.has(s.id) ? 255 : 0))],
    labels: ["", ...list.map((s) => s.name)],
  })
}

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

/** "R 12 · A 30 · S 40 mm" from RAS+ millimetres (+x = patient right, +y = anterior, +z = superior). */
function rasText(mm: [number, number, number]) {
  const ax = (v: number, pos: string, neg: string) => `${v >= 0 ? pos : neg} ${Math.abs(v).toFixed(0)}`
  return `${ax(mm[0], "R", "L")} · ${ax(mm[1], "A", "P")} · ${ax(mm[2], "S", "I")} mm`
}

/** box size in mm per RAS axis (NiiVue's reoriented grid) */
function extentMM(v: NVImage): Vec3 {
  const d = v.dimsRAS ?? [3, 1, 1, 1], p = v.pixDimsRAS ?? [1, 1, 1, 1]
  return [d[1] * p[1], d[2] * p[2], d[3] * p[3]]
}

const crossOf = (nv: Niivue): Vec3 => [nv.scene.crosshairPos[0], nv.scene.crosshairPos[1], nv.scene.crosshairPos[2]]
const clipActive = (planes: number[][]) => planes.some((d) => d[0] < 1.8)

/** Write clip planes into NiiVue's scene without drawing (same conversion as setClipPlanes). */
function writeClipPlanes(nv: Niivue, planes: number[][]) {
  nv.scene.clipPlaneDepthAziElevs = planes.map((d) => [...d])
  nv.scene.clipPlanes = planes.map((d) => {
    const n = nv.sph2cartDeg(d[1], d[2])
    return [n[0], n[1], n[2], -d[0]]
  })
}

/** Create / update / hide the slice-plane mesh; returns the mesh (created lazily, then reused). */
function syncPlaneMesh(nv: Niivue, mesh: NVMesh | null, g: ReturnType<typeof planeMesh>, opacity: number): NVMesh | null {
  if (g && !mesh) {
    mesh = new NVMesh(g.pts, g.tris, "slice planes", g.rgba, opacity, true, nv.gl)
    nv.addMesh(mesh)
  } else if (g && mesh) {
    mesh.pts = g.pts
    mesh.tris = g.tris
    mesh.rgba255 = g.rgba
    mesh.updateMesh(nv.gl)
  }
  if (mesh) {
    mesh.visible = !!g
    mesh.opacity = opacity
  }
  return mesh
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
  const [legend, setLegend] = React.useState<Structure[]>([])
  const [layout, setLayout] = React.useState<Layout>(initialLayout)
  const [showLabels, setShowLabels] = React.useState(true)
  const [labelOpacity, setLabelOpacity] = React.useState(0.8)
  const [preset, setPreset] = React.useState<string>(isCT ? "soft" : "auto")
  const [bri, setBri] = React.useState(0) // MR brightness, -1..1
  const [con, setCon] = React.useState(0) // MR contrast, -1..1
  const [wlTick, setWlTick] = React.useState(0) // re-apply a preset after NiiVue right-drag changed it
  const [hover, setHover] = React.useState<Probe | null>(null)
  const [picked, setPicked] = React.useState<Probe | null>(null)
  // Explore: cutaway + slice planes (geometry in explore3d.ts)
  const [exploreOpen, setExploreOpen] = React.useState(false)
  const [explore, setExplore] = React.useState<Explore>(EXPLORE_DEFAULT)
  const [cross, setCross] = React.useState<Vec3>([0.5, 0.5, 0.5]) // crosshair, frac (= the 2D slices)
  const exploreRef = React.useRef<Explore>(EXPLORE_DEFAULT)
  const appliedRef = React.useRef<{ planes: number[][]; cutaway: boolean }>({ planes: NO_CLIP, cutaway: false })
  const meshRef = React.useRef<NVMesh | null>(null)
  // Show only… (structure filter; masking in show-only.ts)
  const [onlyOpen, setOnlyOpen] = React.useState(false)
  const [only, setOnly] = React.useState<ReadonlySet<number> | null>(null) // null = everything
  const [onlyMode, setOnlyMode] = React.useState<OnlyMode>("hide")
  const [fade, setFade] = React.useState(0.7)
  const [canFilter, setCanFilter] = React.useState(false)
  const [gridOff, setGridOff] = React.useState(false) // labels exist but don't line up with the scan
  const [winTick, setWinTick] = React.useState(0) // NiiVue right-drag changed the display window
  const maskRef = React.useRef<Mask | null>(null)
  const onlyRef = React.useRef<ReadonlySet<number> | null>(null)
  // Map structures (MR without labels): POST /segment, then follow the job in the store's polling
  const mv = useMV()
  const [segJob, setSegJob] = React.useState<number | null>(null)
  const [segErr, setSegErr] = React.useState("")
  const [segBusy, setSegBusy] = React.useState(false)

  // a new structure map (e.g. re-mapped after a mismatch) replaces the totalseg finding: reload
  const segStamp = series.findings.find((f) => f.kind === "totalseg")?.created_at ?? 0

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
      // NiiVue's clip-plane keys ("C" cycles preset planes, "P" the active plane) would change the
      // cut behind React; the Explore row owns it
      clipPlaneHotKey: "",
      cycleClipPlaneHotKey: "",
      isClipAllVolumes: true, // the organ labels are cut exactly like the scan
      clipPlaneColor: [0, 0, 0, 0], // no tint: the cut face shows the real scan intensities
      meshThicknessOn2D: 0, // the slice-plane mesh is for the 3D render only, never the 2D tiles
      meshXRay: 0.35, // ...and shows faintly where it runs inside the head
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
      // a structure "Show only" leaves out is not named (it's hidden or faded on screen)
      const sel = onlyRef.current
      if (val > 0 && sel && !sel.has(val)) return { ...p, inLabels: true, hidden: true }
      return { ...p, inLabels: true, name: val > 0 ? (namesRef.current[val] ?? `label ${val}`) : null }
    }
    // a click on the 3D render (see onUp) depth-picks a point. With a cut, NiiVue 0.69's picking
    // shader still finds label voxels inside the removed part (its overlay pass ignores the clip
    // planes), so walk the pick away from the camera until it's on the visible cut face. With a
    // linked cut, a render click names the structure but doesn't move the cut: the cut axis (all
    // three for a corner) keeps its slice.
    let renderPick = false
    let prevCross: Vec3 = [0.5, 0.5, 0.5]
    nv.onLocationChange = (loc: unknown) => {
      if (!alive) return
      const l = loc as NiiVueLocation
      let mm: ArrayLike<number> = l.mm
      if (renderPick && nv.volumes.length) {
        renderPick = false
        const { planes, cutaway } = appliedRef.current
        const e = exploreRef.current
        const f = crossOf(nv)
        if (clipActive(planes) && isRemoved(f, planes, cutaway)) {
          const ext = extentMM(nv.volumes[0])
          const c = cameraDir(nv.scene.renderAzimuth, nv.scene.renderElevation)
          const step: Vec3 = [-c[0] / ext[0], -c[1] / ext[1], -c[2] / ext[2]]
          const s = 0.0025 / Math.max(Math.hypot(step[0], step[1], step[2]), 1e-9)
          for (let k = 0; k < 800 && isRemoved(f, planes, cutaway); k++) for (let i = 0; i < 3; i++) f[i] += step[i] * s
          for (let i = 0; i < 3; i++) f[i] = Math.min(1, Math.max(0, f[i]))
          mm = nv.frac2mm(f)
        }
        const next: Vec3 = [...f]
        if (e.cut && e.linked) {
          const locked = e.corner ? [0, 1, 2] : [AXIS_INDEX[dominantAxis(e)]]
          for (const i of locked) next[i] = prevCross[i]
        }
        if (next.some((v, i) => v !== nv.scene.crosshairPos[i])) {
          for (let i = 0; i < 3; i++) nv.scene.crosshairPos[i] = next[i]
          requestAnimationFrame(() => { if (alive) nv.drawScene() })
        }
      }
      setPicked(probe(mm))
      prevCross = crossOf(nv)
      setCross(prevCross)
    }
    // anything NiiVue itself does to the clip planes (right-drag in the render rotates the active
    // plane, scroll over the render would move its depth) is undone: the Explore row owns the cut
    // Fade works in the display window: re-fade when a right-drag changes it
    nv.onIntensityChange = () => { if (alive) setWinTick((t) => t + 1) }
    nv.onClipPlaneChange = () => writeClipPlanes(nv, appliedRef.current.planes)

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
      // NiiVue draws meshes in its pick pass too: hide the slice-plane mesh for that one draw, so a
      // click picks the scan, never a plane floating in empty space
      const mesh = meshRef.current, meshShown = !!mesh?.visible
      if (mesh) mesh.visible = false
      nv.uiData.mouseDepthPicker = true
      renderPick = true
      nv.drawScene()
      renderPick = false
      if (mesh) mesh.visible = meshShown
      nv.drawScene()
    }
    canvas.addEventListener("pointermove", onMove)
    canvas.addEventListener("pointerleave", onLeave)
    canvas.addEventListener("pointerdown", onDown)
    canvas.addEventListener("pointerup", onUp)
    // the page itself must never scroll under the 3D view (NiiVue handles zoom/slice on the canvas)
    const stopWheel = (e: WheelEvent) => e.preventDefault()
    host.addEventListener("wheel", stopWheel, { passive: false })
    // With a cut active NiiVue turns scroll-over-the-render into "move the clip plane" (sliceScroll3D).
    // Keep scroll = zoom everywhere (Depth is the cut control): zoom exactly like NiiVue does
    // (x1.1 / x0.9, clamped 0.5..2) and stop the event before NiiVue's canvas listener sees it.
    const zoomWheel = (e: WheelEvent) => {
      if (!clipActive(appliedRef.current.planes) || !nv.volumes.length) return
      const r = canvas.getBoundingClientRect(), dpr = nv.uiData.dpr || 1
      if (nv.inRenderTile((e.clientX - r.left) * dpr, (e.clientY - r.top) * dpr) < 0) return
      e.preventDefault()
      e.stopPropagation()
      const z = nv.scene.volScaleMultiplier
      // same direction as NiiVue (measured in 0.69: wheel up, deltaY < 0, zooms out)
      nv.scene.volScaleMultiplier = e.deltaY < 0 ? Math.max(0.5, z * 0.9) : Math.min(2, z * 1.1)
      nv.drawScene()
    }
    host.addEventListener("wheel", zoomWheel, { capture: true, passive: false })

    ;(async () => {
      try {
        await nv.attachToCanvas(canvas)
      } catch (e) {
        if (alive) { setError(`This browser can't show 3D (WebGL 2 unavailable): ${(e as Error).message}`); setPhase("error") }
        return
      }
      // reloading in place (labels just arrived after "Map structures"): show the loading state
      // and re-run the "apply controls" effects once the new volumes are in
      if (alive) setPhase((p) => (p === "ready" ? "building" : p))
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
          ids.forEach((id) => { names[id] = prettyName(lab![1][String(id)]) })
          namesRef.current = names
          const served = lab[2]
          const list: Structure[] = ids.map((id) => {
            const c = served?.[String(id)]
            const rgb = Array.isArray(c) && c.length === 3 ? [c[0], c[1], c[2]] as [number, number, number] : labelColour(id)
            return { id, name: names[id], raw: lab![1][String(id)], rgb }
          })
          setLabelLut(nv.volumes[1], list, null)
          nv.updateGLVolume()
          // Show only needs the labels on the scan's own voxel grid. selected[] is sized by the
          // largest labels.json id; a stray voxel value above it simply counts as "not selected".
          const same = sameGrid(nv.volumes[1], nv.volumes[0])
          if (same) maskRef.current = { labels: nv.volumes[1].img as Voxels, max: ids.length ? ids[ids.length - 1] : 0, orig: null, bg: null, lutFiltered: false }
          setCanFilter(same)
          setGridOff(!same)
          setLegend(list)
          setHasLabelVol(true)
        }
        nv.setClipPlaneColor([0, 0, 0, 0])
        nv.setRenderAzimuthElevation(...FRONT)
        nv.setSliceType(nv.sliceTypeRender)
        setCross(crossOf(nv))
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
      host.removeEventListener("wheel", zoomWheel, { capture: true })
      nvRef.current = null
      meshRef.current = null // freed with the GL context below
      maskRef.current = null // drop the scan copy + label voxels (Show only) with the volumes
      try { nv.cleanup() } catch { /* not attached yet */ }
      try {
        nv.volumes = []
        const gl = canvas.getContext("webgl2")
        gl?.getExtension("WEBGL_lose_context")?.loseContext() // free GPU memory now, not at GC time
      } catch { /* ignore */ }
      canvas.remove()
    }
  }, [uid, series.has_labels, segStamp])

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

  React.useEffect(() => { exploreRef.current = explore }, [explore])
  React.useEffect(() => { onlyRef.current = only }, [only])

  // a fade depends on the display window (presets, brightness / contrast, right-drag); a hide doesn't.
  // (This effect is declared before the window effect below, but its debounced work runs after it.)
  const fadeWin = onlyMode === "fade" && only ? `${preset}|${bri}|${con}|${wlTick}|${winTick}` : ""
  // Show only… -> the scan's voxels + the label colours. The first filter keeps an untouched copy
  // of the scan; each change rewrites the scan's own array from it in one pass (show-only.ts),
  // then NiiVue re-uploads the textures. Debounced so ticking boxes / dragging Fade stays smooth.
  // "All" (only = null) copies the original back and drops the copy.
  React.useEffect(() => {
    const nv = nvRef.current, m = maskRef.current
    if (phase !== "ready" || !nv || !m || nv.volumes.length < 2) return
    if (!only && !m.orig && !m.lutFiltered) return // already the untouched scan
    const t = setTimeout(() => {
      if (nvRef.current !== nv || maskRef.current !== m) return
      const img = nv.volumes[0].img as Voxels
      if (!only) {
        if (m.orig) img.set(m.orig)
        m.orig = null
      } else {
        if (!m.orig) m.orig = img.slice() as Voxels
        if (m.bg === null) m.bg = minOf(m.orig)
        const sel = new Uint8Array(m.max + 1)
        for (const id of only) if (id >= 0 && id <= m.max) sel[id] = 1
        // Fade dims toward the display window's floor (cal_min, converted to raw voxel units)
        const v0 = nv.volumes[0], slope = v0.hdr?.scl_slope || 1, inter = v0.hdr?.scl_inter || 0
        const lo = Math.max(m.bg, ((v0.cal_min ?? m.bg) - inter) / slope)
        writeMasked(img, m.orig, m.labels, sel, m.bg, onlyMode, fade, Number.isFinite(lo) ? lo : m.bg)
      }
      setLabelLut(nv.volumes[1], legend, only)
      m.lutFiltered = !!only
      nv.updateGLVolume()
    }, 120)
    return () => clearTimeout(t)
  }, [only, onlyMode, fade, legend, phase, fadeWin])

  // cut + slice planes -> NiiVue, whenever the controls or the crosshair (= the 2D slices) change
  React.useEffect(() => {
    const nv = nvRef.current
    if (phase !== "ready" || !nv || !nv.volumes.length) return
    const applied = clipPlanesFor(explore, cross, extentMM(nv.volumes[0]))
    appliedRef.current = applied
    nv.opts.isClipPlanesCutaway = applied.cutaway
    nv.uiData.activeClipPlaneIndex = 0
    // slice planes: one mesh, rebuilt in place (frame only on the plane(s) a linked cut lies on)
    const axes = AXES.filter((a) => explore.planes[a])
    const frameOnly = !explore.cut || !explore.linked ? [] : explore.corner ? AXES : [dominantAxis(explore)]
    const g = planeMesh(axes, cross, (f) => nv.frac2mm(f, 0, true), frameOnly)
    meshRef.current = syncPlaneMesh(nv, meshRef.current, g, explore.planeOpacity)
    nv.setClipPlanes(applied.planes) // draws
  }, [explore, cross, phase])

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
  const depth = explore.linked ? linkedDepth(explore, cross) : explore.depth
  const onDepth = (t: number) => {
    if (!explore.linked) { setExplore((x) => ({ ...x, cut: true, depth: t })); return }
    if (!explore.cut) setExplore((x) => ({ ...x, cut: true }))
    const nv = nvRef.current
    const d = nv?.volumes[0]?.dimsRAS
    if (!nv || !d) return
    // linked: Depth moves the slice itself (whole voxels, so the 2D tiles land on a voxel centre)
    const want = crossForDepth(explore, cross, t)
    for (let i = 0; i < 3; i++) {
      const n = d[i + 1]
      nv.scene.crosshairPos[i] = (Math.min(n - 1, Math.max(0, Math.round(want[i] * n - 0.5))) + 0.5) / n
    }
    nv.createOnLocationChange()
    nv.drawScene()
  }
  const onCorner = () => {
    const nv = nvRef.current
    const octant = nv ? facingOctant(nv.scene.renderAzimuth, nv.scene.renderElevation) : EXPLORE_DEFAULT.octant
    setExplore((x) => ({ ...x, cut: true, linked: true, corner: true, octant, flip: false }))
  }
  const onlyPresets = React.useMemo(() => presetsFor(legend, isCT), [legend, isCT])
  const shownLegend = only ? legend.filter((l) => only.has(l.id)) : legend

  // Map structures: our POSTed job, or one already queued/running when the view opened
  const jobId = segJob ?? series.segment_job
  const job = jobId != null ? mv.jobs.find((j) => j.id === jobId) : undefined
  // when the job is done the store re-opens the series (has_labels flips, the effect above reloads);
  // remember which series detail we saw at "done" so a reload that still has no labels isn't
  // mistaken for "still loading" (React's adjust-state-while-rendering pattern)
  const [doneSeries, setDoneSeries] = React.useState<SeriesDetail | null>(null)
  if (job?.status === "done" && !doneSeries) setDoneSeries(series)
  const doneNoLabels = job?.status === "done" && !series.has_labels && !!doneSeries && doneSeries !== series
  const mapping = jobId != null && !series.has_labels && !doneNoLabels &&
    (!job || job.status === "queued" || job.status === "running" || job.status === "done")
  const jobErr = job?.status === "error" && !series.has_labels ? job.message
    : doneNoLabels ? "Mapping finished, but no structures were found to show in 3D." : ""
  const mapStructures = async () => {
    setSegBusy(true)
    setSegErr("")
    setDoneSeries(null)
    try {
      const r = await post<{ job: number }>(`${seriesUrl(uid)}/segment`, {})
      setSegJob(r.job)
    } catch (e) { setSegErr((e as Error).message) }
    setSegBusy(false)
  }

  const where = `${series.body_part ?? ""} ${series.description ?? ""}`
  // (brain MRs are often tagged CSPINE / NECK by the scanner)
  const noun = /head|brain|skull|neuro|cran|orbit|sinus|c-?spine|neck/i.test(where) || (!isCT && !series.body_part) ? "the head" : "the scan"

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
        <Button size="xs" variant={exploreOpen || explore.cut ? "secondary" : "ghost"} aria-expanded={exploreOpen}
          onClick={() => setExploreOpen(!exploreOpen)} disabled={!ready}
          title="Explore inside: cut into the scan and show where the slices are, while you rotate">
          <ScissorsIcon /> Explore{explore.cut && !exploreOpen ? " (cut on)" : ""}
        </Button>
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
            {canFilter && (
              <Button size="xs" variant={onlyOpen || only ? "secondary" : "ghost"} aria-expanded={onlyOpen} className="ml-1"
                onClick={() => setOnlyOpen(!onlyOpen)} disabled={!ready}
                title="Show only some structures (e.g. just the brain or the spine): strip skin, skull and the rest away">
                <ListFilterIcon /> Show only…{only && !onlyOpen ? ` (${only.size} of ${legend.length})` : ""}
              </Button>
            )}
            {gridOff && (
              <>
                <span className="ml-1 text-[11px] text-flag" role="status">Structure map doesn&apos;t line up with this scan — re-map it</span>
                {series.can_segment && (job?.status === "queued" || job?.status === "running" ? (
                  <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground" aria-live="polite">
                    <Loader2Icon className="size-3.5 animate-spin" /> Mapping structures… this runs on your PC
                  </span>
                ) : (
                  <Button size="xs" variant="ghost" onClick={mapStructures} disabled={!ready || segBusy}
                    title="Map the structures again on this scan with TotalSegmentator">
                    {segBusy ? <Loader2Icon className="animate-spin" /> : <SparklesIcon />} Map structures (about a minute)
                  </Button>
                ))}
                {segErr && <span className="text-[11px] text-flag" role="alert">{segErr}</span>}
              </>
            )}
          </>
        )}
        {!hasLabelVol && !series.has_labels && (series.can_segment || mapping || jobErr) && (
          <>
            <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
            {mapping ? (
              <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground" aria-live="polite">
                <Loader2Icon className="size-3.5 animate-spin" />
                {job?.status === "done" ? "Structures mapped, loading them…"
                  : <>Mapping structures… this runs on your PC{job && job.status === "running" ? ` (${Math.round(job.progress * 100)}%${job.message ? ` · ${job.message}` : ""})` : " (waiting to start)"}</>}
              </span>
            ) : series.can_segment && (
              <Button size="xs" variant="ghost" onClick={mapStructures} disabled={!ready || segBusy}
                title="Find the brain, spinal cord, vertebrae and other structures with TotalSegmentator, so you can show only some of them in 3D">
                {segBusy ? <Loader2Icon className="animate-spin" /> : <SparklesIcon />} Map structures (about a minute)
              </Button>
            )}
            {(segErr || jobErr) && <span className="text-[11px] text-flag" role="alert">{segErr || jobErr}</span>}
          </>
        )}
        <span className="ml-auto hidden text-[11px] text-muted-foreground 2xl:inline">
          Drag = rotate · Scroll = zoom · Click = {hasLabelVol ? "name structure" : "show position"}{layout === "multi" ? " · Right-drag = contrast" : ""}
        </span>
      </div>

      {exploreOpen && (
        <ExploreBar e={explore} set={setExplore} depth={depth} onDepth={onDepth} onCorner={onCorner}
          disabled={!ready} noun={noun} hasLabels={hasLabelVol && showLabels} />
      )}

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
                {hasLabelVol && <b className="font-medium">{info.name ?? (info.hidden ? "not one of the structures shown" : info.inLabels ? "no labelled structure" : "outside the scan")}</b>}
                {hasLabelVol && " · "}{rasText(info.mm)}
              </>
            ) : layout === "render" ? `Click the 3D view, or switch to Slices + 3D, to ${hasLabelVol ? "name a structure" : "read the position"}` : "Hover or click a slice"}
            {labelNote && <><br /><span className="text-flag">{labelNote}</span></>}
          </div>
        )}
        {ready && canFilter && onlyOpen && (
          <ShowOnlyPanel list={legend} presets={onlyPresets} only={only} setOnly={setOnly} mode={onlyMode} setMode={setOnlyMode}
            fade={fade} setFade={setFade} onClose={() => setOnlyOpen(false)} />
        )}
        {ready && hasLabelVol && showLabels && shownLegend.length > 0 && (
          <div className="pointer-events-none absolute top-2 right-3 max-h-[60%] overflow-hidden rounded-md bg-black/60 px-2 py-1 text-[11px] leading-5 text-white/90">
            {shownLegend.map((l) => (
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
