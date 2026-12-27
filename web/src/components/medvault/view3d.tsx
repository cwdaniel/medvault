"use client"

// Interactive 3D view of one series: a volume rendering you can rotate, optionally with a structure
// map in colour (the TotalSegmentator organ labels, "Body", or the SynthSeg brain map, "Brain
// detail": lobes, ventricles, deep structures, see brain-map.ts; swapped in place), and an
// "all slices + 3D" layout with L/R/A/P/S/I letters so sides can be checked. Loaded on demand
// (next/dynamic, ssr:false) by viewer.tsx.
//
// NiiVue 0.69.0 (pinned; bundled into web/out so it works offline). It reads the NIfTI affines
// (RAS+) itself — nothing here flips or reorients anything.
//
// Scan tags (tags3d.ts): each tag of this series (and tags mapped onto it from another date) is a
// sphere at its point plus a tube along its outline, one NVMesh in world RAS mm (server LPS →
// RAS = (−x, −y, z)). Meshes ignore voxel masking (Show only) and NiiVue's clip planes, and show
// faintly through the scan (meshXRay); a pin over the render (an SVG ring at each marker's
// projection, re-projected after every NiiVue draw) keeps them findable inside the head, under
// a cut or with Show only. Hover / click a marker = its title / its card. With the Tag tool on,
// click or drag on a slice tile makes a tag on that tile's plane (canvas px → texture frac →
// world mm via NiiVue's own conversions).

import * as React from "react"
import { Niivue, NVImage, NVMesh, SHOW_RENDER, MULTIPLANAR_TYPE, type NiiVueLocation } from "@niivue/niivue"
import { BoxIcon, BrainIcon, LayoutGridIcon, LayersIcon, ListFilterIcon, Loader2Icon, MapPinIcon, PlaneIcon, RotateCcwIcon, ScissorsIcon, SparklesIcon, TagIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import { post, seriesUrl, type SeriesDetail, request } from "@/lib/api"
import { MAX_OUTLINE_POINTS, centroid, draftKey, is2D, tags3d, type Pt, type Vec3 as V3 } from "@/lib/tags-api"
import { ExploreBar } from "./explore-bar"
import {
  AXES, AXIS_INDEX, EXPLORE_DEFAULT, NO_CLIP, cameraDir, clipPlanesFor, crossForDepth, daeNormal, dominantAxis, facingOctant,
  isRemoved, linkedDepth, planeMesh, type Explore, type Vec3,
} from "./explore3d"
import { brainGroup, brainHint, brainPresets, fmtMl, volumeIndex, type BrainVolumes } from "./brain-map"
import { minOf, prettyName, sameGrid, presetsFor, writeMasked, type OnlyMode, type Structure } from "./show-only"
import { ShowOnlyPanel } from "./show-only-panel"
import { useMV } from "./store"
import { dist, marksFrom, tagsMesh, tileNormal, type Mark3D } from "./tags3d"
import { clipFromNiivue } from "./fly/state"

export type Layout = "render" | "multi"
/** hidden: the voxel is a structure that "Show only" leaves out (so it isn't named) */
type Probe = { name: string | null; id?: number; mm: [number, number, number]; inLabels: boolean; hidden?: boolean }

/** which structure map colours the 3D view: TotalSegmentator ("body", labels.*) or the SynthSeg
 * brain map ("brain", synthseg-labels.*). Both are on the served volume's grid. */
export type MapKind = "body" | "brain"
type LabelSet = { buf: ArrayBuffer; names: Record<string, string>; colors: Record<string, [number, number, number]> | null; vols: BrainVolumes | null }

type Voxels = Float32Array | Float64Array | Int8Array | Uint8Array | Int16Array | Uint16Array | Int32Array | Uint32Array
/** "Show only" masking state: the label voxels (same grid as the scan), an untouched copy of the
 * scan's voxels while a filter is on (null when off: the scan's own array is then the original),
 * and the background value hidden voxels are set to. */
type Mask = { labels: Voxels; max: number; orig: Voxels | null; bg: number | null; lutFiltered: boolean }

/**
 * NiiVue gets the structure map renumbered 1..n (in `list` order; 0 = background), not the map's
 * own ids: with sparse ids (the brain map's lobes are 101..206) NiiVue 0.69's 3D render shows the
 * background as a grey box over the whole scan, worse the larger the id range. `ids` (dense → id)
 * turns a voxel value back into the structure id everything else uses. Voxels with an id not in
 * the list become background. In place; returns ids.
 */
function denseLabels(img: Voxels, list: Structure[]): number[] {
  const ids = [0, ...list.map((s) => s.id)]
  const top = Math.max(0, ...ids)
  const lut = new Uint16Array(top + 1)
  ids.forEach((id, k) => { if (k) lut[id] = k })
  for (let i = 0; i < img.length; i++) {
    const v = Math.round(img[i])
    img[i] = v > 0 && v <= top ? lut[v] : 0
  }
  return ids
}

/** label colour table (renumbered, see denseLabels) with the structures "Show only" leaves out
 * made transparent */
function setLabelLut(lab: NVImage, list: Structure[], only: ReadonlySet<number> | null) {
  lab.setColormapLabel({
    I: [0, ...list.map((_, k) => k + 1)], R: [0, ...list.map((s) => s.rgb[0])], G: [0, ...list.map((s) => s.rgb[1])],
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

/** Create / update / hide a mesh (slice planes, scan tags); returns it (created lazily, then reused). */
function syncPlaneMesh(nv: Niivue, mesh: NVMesh | null, g: ReturnType<typeof planeMesh>, opacity: number, name = "slice planes"): NVMesh | null {
  if (g && !mesh) {
    mesh = new NVMesh(g.pts, g.tris, name, g.rgba, opacity, true, nv.gl)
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

const AXIS_OF_TILE = ["axial", "coronal", "sagittal"] as const
/** frac axis held constant on a tile: axial = z (2), coronal = y (1), sagittal = x (0) */
const TILE_AXIS = [2, 1, 0] as const
type Tile = { i: number; kind: 0 | 1 | 2 | 4; l: number; t: number; w: number; h: number }
/** the tile under canvas px (x, y); handles mirrored tiles (negative width in screenSlices) */
function tileAt(nv: Niivue, x: number, y: number): Tile | null {
  const ss = nv.screenSlices
  for (let i = 0; i < ss.length; i++) {
    let [l, w] = [ss[i].leftTopWidthHeight[0], ss[i].leftTopWidthHeight[2]]
    const [t, h] = [ss[i].leftTopWidthHeight[1], ss[i].leftTopWidthHeight[3]]
    if (w < 0) { l += w; w = -w }
    const k = ss[i].axCorSag as number
    if ((k <= 2 || k === 4) && x >= l && y >= t && x <= l + w && y <= t + h) return { i, kind: k as Tile["kind"], l, t, w, h }
  }
  return null
}
/** a spot just drawn on a slice tile (world RAS mm), plus where it was drawn on screen */
type Drawn = { point: V3; outline?: V3[]; normal: V3; tile: (typeof AXIS_OF_TILE)[number]; css: Pt[] }
const NO_MARKS: Mark3D[] = []
/** a tag marker as projected onto the 3D render (CSS px in the canvas host) */
type Pin = { m: Mark3D; x: number; y: number; ly: number }
const TAG_HIT_PX = 12 // CSS px from a marker on the 3D render that counts as "on it"
const TAG_HIT_MM = 5 // mm from a tag point on a slice tile

async function fetchOk(url: string, signal: AbortSignal): Promise<Response> {
  const r = await request(url, { signal })
  if (!r.ok) {
    const j = await r.json().catch(() => ({}))
    throw new Error(j.error || j.detail || `${r.status} ${r.statusText}`)
  }
  return r
}

/** one structure map's label volume, names, colours (+ volumes for the brain map) */
async function fetchLabelSet(uid: string, kind: MapKind, signal: AbortSignal): Promise<LabelSet> {
  const base = seriesUrl(uid), p = kind === "brain" ? "synthseg-labels" : "labels"
  const [buf, names, colors, vols] = await Promise.all([
    fetchOk(`${base}/${p}.nii.gz`, signal).then((r) => r.arrayBuffer()),
    fetchOk(`${base}/${p}.json`, signal).then((r) => r.json() as Promise<Record<string, string>>),
    // the 2D overlay's colours (FreeSurfer's LUT for the brain map); without them our own palette
    fetchOk(`${base}/${p}-colors.json`, signal).then((r) => r.json() as Promise<Record<string, [number, number, number]>>).catch(() => null),
    kind === "brain" ? fetchOk(`${base}/synthseg-volumes.json`, signal).then((r) => r.json() as Promise<BrainVolumes>).catch(() => null) : null,
  ])
  return { buf, names, colors, vols }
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
  // the structure map now in nv.volumes[1] (key = labelKey below), and a bump per scan load
  const [loaded, setLoaded] = React.useState<{ key: string; kind: MapKind } | null>(null)
  const [scanTick, setScanTick] = React.useState(0)
  const shownRef = React.useRef<{ key: string; kind: MapKind } | null>(null) // = loaded, for the effects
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
  /** nv.volumes[1]'s voxel value → structure id (see denseLabels) */
  const labelIdsRef = React.useRef<number[]>([0])
  const onlyRef = React.useRef<ReadonlySet<number> | null>(null)
  // Map structures (MR without labels): POST /segment, then follow the job in the store's polling
  const mv = useMV()
  const setLastPoint = mv.setLastPoint
  const viewerCmds = mv.viewerCmds
  const [segJob, setSegJob] = React.useState<number | null>(null)
  const [segErr, setSegErr] = React.useState("")
  const [segBusy, setSegBusy] = React.useState(false)
  // Scan tags: markers in the render, Tag tool on the slice tiles (shared with the 2D viewer)
  const { tagTool, setTagTool, tagDraft, setTagDraft, tagFocus, setTagFocus, setTab, tagTick } = mv
  const [tagsGot, setTagsGot] = React.useState<{ key: string; marks: Mark3D[] } | null>(null)
  const [showTags, setShowTags] = React.useState(true)
  const [tagHover, setTagHover] = React.useState<Mark3D | null>(null)
  const [live, setLive] = React.useState<Pt[] | null>(null) // outline being drawn, CSS px in the host
  const [draftCss, setDraftCss] = React.useState<{ key: string; at: string; pts: Pt[] } | null>(null)
  const [pins, setPins] = React.useState<Pin[]>([]) // markers projected onto the render, CSS px in the host
  const tagMeshRef = React.useRef<NVMesh | null>(null)
  const marksRef = React.useRef<Mark3D[]>([])
  const showTagsRef = React.useRef(true)
  const toolRef = React.useRef(false)
  const tagUi = React.useRef({
    open: (id: number) => { void id },
    draw: (d: Drawn) => { void d },
  })

  // a new structure map (e.g. re-mapped after a mismatch) replaces the totalseg finding: reload
  const segStamp = series.findings.find((f) => f.kind === "totalseg")?.created_at ?? 0
  const brainStamp = series.findings.find((f) => f.kind === "synthseg")?.created_at ?? 0
  // Structure map: Brain detail by default where it exists (brain MRs), else Body. The choice is
  // per series ({uid, map}: another series starts from its own default again).
  const hasBrain = !!series.has_brain_detail
  const [mapPick, setMapPick] = React.useState<{ uid: string; map: MapKind } | null>(null)
  const picked3d = mapPick?.uid === uid ? mapPick.map : null
  const map: MapKind = hasBrain && (picked3d !== "body" || !series.has_labels) ? "brain" : "body"
  const labelSrc: MapKind | null = map === "brain" ? "brain" : series.has_labels ? "body" : null
  const labelKey = labelSrc ? `${uid}|${labelSrc}|${labelSrc === "brain" ? brainStamp : segStamp}` : ""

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
      const raw = Math.round(lab.getValue(v[0], v[1], v[2]))
      const val = labelIdsRef.current[raw] ?? 0
      // a structure "Show only" leaves out is not named (it's hidden or faded on screen)
      const sel = onlyRef.current
      if (val > 0 && sel && !sel.has(val)) return { ...p, inLabels: true, hidden: true }
      return { ...p, inLabels: true, id: val > 0 ? val : undefined, name: val > 0 ? (namesRef.current[val] ?? `label ${val}`) : null }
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
      setLastPoint({ lps: [-mm[0], -mm[1], mm[2]] }) // NiiVue's mm is RAS; the Assistant's "this spot" is LPS
      prevCross = crossOf(nv)
      setCross(prevCross)
    }
    // anything NiiVue itself does to the clip planes (right-drag in the render rotates the active
    // plane, scroll over the render would move its depth) is undone: the Explore row owns the cut
    // Fade works in the display window: re-fade when a right-drag changes it
    nv.onIntensityChange = () => { if (alive) setWinTick((t) => t + 1) }
    nv.onClipPlaneChange = () => writeClipPlanes(nv, appliedRef.current.planes)

    // the scan tag under canvas px (x, y): on the 3D render, the marker whose projection is within
    // TAG_HIT_PX (NiiVue's own MVP matrix and screen-point maths, so it matches the mesh); on a
    // slice tile, the tag point nearest the world point under the cursor, within TAG_HIT_MM
    const tagAt = (x: number, y: number): Mark3D | null => {
      const marks = marksRef.current
      if (!showTagsRef.current || !marks.length || !nv.volumes.length) return null
      const tile = tileAt(nv, x, y)
      if (!tile) return null
      let best: Mark3D | null = null, bd = Infinity
      if (tile.kind === 4) {
        const ltwh = nv.screenSlices[tile.i].leftTopWidthHeight
        const [mvp] = nv.calculateMvpMatrix(null, ltwh, nv.scene.renderAzimuth, nv.scene.renderElevation)
        const lim = TAG_HIT_PX * (nv.uiData.dpr || 1)
        for (const m of marks) {
          const sp = nv.calculateScreenPoint(m.point, mvp, ltwh)
          const d = Math.hypot(sp[0] - x, sp[1] - y)
          if (d < lim && d < bd) { bd = d; best = m }
        }
        return best
      }
      const f = nv.screenXY2TextureFrac(x, y, tile.i, true)
      if (f[0] < 0) return null
      const mm = nv.frac2mm(f, 0, true)
      for (const m of marks) {
        const d = dist(m.point, mm)
        if (d < TAG_HIT_MM && d < bd) { bd = d; best = m }
      }
      return best
    }
    // pins: after every NiiVue draw (rotation, zoom, cut, layout, resize…) project the markers
    // onto the render tile with the same MVP matrix the meshes were drawn with
    let pinRaf = 0
    const projectPins = () => {
      cancelAnimationFrame(pinRaf)
      pinRaf = requestAnimationFrame(() => {
        if (!alive) return
        const marks = showTagsRef.current ? marksRef.current : []
        const tile = nv.screenSlices.find((t) => (t.axCorSag as number) === 4)
        if (!tile || !marks.length || !nv.volumes.length) { setPins((p) => (p.length ? [] : p)); return }
        const ltwh = tile.leftTopWidthHeight
        const [mvp] = nv.calculateMvpMatrix(null, ltwh, nv.scene.renderAzimuth, nv.scene.renderElevation)
        const dpr = nv.uiData.dpr || 1, r = canvas.getBoundingClientRect(), hr = host.getBoundingClientRect()
        const out: Pin[] = []
        for (const m of marks) {
          const sp = nv.calculateScreenPoint(m.point, mvp, ltwh)
          if (!(sp[0] >= ltwh[0] && sp[1] >= ltwh[1] && sp[0] <= ltwh[0] + ltwh[2] && sp[1] <= ltwh[1] + ltwh[3])) continue
          const x = sp[0] / dpr + r.left - hr.left, y = sp[1] / dpr + r.top - hr.top
          out.push({ m, x, y, ly: y + 4 })
        }
        // keep titles of nearby pins from printing over each other: push later ones down
        const byY = [...out].sort((a, b) => a.y - b.y)
        byY.forEach((p, k) => {
          for (const q of byY.slice(0, k)) if (Math.abs(q.x - p.x) < 140 && p.ly < q.ly + 14) p.ly = q.ly + 14
        })
        setPins((p) => (p.length === out.length && p.every((q, k) => q.m === out[k].m && Math.abs(q.x - out[k].x) < 0.5 && Math.abs(q.y - out[k].y) < 0.5 && q.ly === out[k].ly) ? p : out))
      })
    }
    const drawCore = nv.drawScene.bind(nv)
    nv.drawScene = () => { const s = drawCore(); projectPins(); return s }
    // hover: NiiVue only reports clicks, so look the label up ourselves on the 2D slice tiles
    let raf = 0
    const onMove = (e: PointerEvent) => {
      if (e.buttons || !nv.volumes.length) return
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const r = canvas.getBoundingClientRect(), dpr = nv.uiData.dpr || 1
        const x = (e.clientX - r.left) * dpr, y = (e.clientY - r.top) * dpr
        const frac = nv.canvasPos2frac([x, y])
        setHover(frac[0] < 0 ? null : probe(nv.frac2mm(frac)))
        const t = tagAt(x, y)
        setTagHover((h) => (h?.id === t?.id && h?.mapped === t?.mapped ? h : t))
        canvas.style.cursor = t && !toolRef.current ? "pointer" : ""
      })
    }
    const onLeave = () => { cancelAnimationFrame(raf); setHover(null); setTagHover(null) }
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
      const x = (e.clientX - r.left) * dpr, y = (e.clientY - r.top) * dpr
      // a click on a tag marker (render) or next to a tag point (slice tile) opens its card
      const hit = toolRef.current ? null : tagAt(x, y)
      if (hit) tagUi.current.open(hit.id)
      if (hit || nv.inRenderTile(x, y) < 0) return
      // NiiVue draws meshes in its pick pass too: hide the slice-plane and tag meshes for that one
      // draw, so a click picks the scan, never a plane or a marker floating in empty space
      const hide = [meshRef.current, tagMeshRef.current].filter((m): m is NVMesh => !!m)
      const shown = hide.map((m) => m.visible)
      hide.forEach((m) => { m.visible = false })
      nv.uiData.mouseDepthPicker = true
      renderPick = true
      nv.drawScene()
      renderPick = false
      hide.forEach((m, k) => { m.visible = shown[k] })
      nv.drawScene()
    }

    // ---- Tag tool on the slice tiles: click = point, press-drag = outline in the tile's plane ----
    // Capture-phase listeners on the host run before NiiVue's canvas listeners; a press that
    // starts a tag is kept from NiiVue (no crosshair move, no slice scroll, no keys) until release.
    type Drawing = { id: number; tile: Tile; axis: 0 | 1 | 2; sx: number; sy: number; lx: number; ly: number; moved: boolean; fr: V3[]; css: Pt[] }
    let drawing: Drawing | null = null
    /** canvas device px of a pointer (clamped into tile t when given) */
    const canvasPx = (e: { clientX: number; clientY: number }, t?: Tile): [number, number] => {
      const r = canvas.getBoundingClientRect(), dpr = nv.uiData.dpr || 1
      let x = (e.clientX - r.left) * dpr, y = (e.clientY - r.top) * dpr
      if (t) { x = Math.min(t.l + t.w - 0.5, Math.max(t.l + 0.5, x)); y = Math.min(t.t + t.h - 0.5, Math.max(t.t + 0.5, y)) }
      return [x, y]
    }
    /** canvas device px → CSS px in the host (where the drawing overlay lives) */
    const hostPx = (x: number, y: number): Pt => {
      const r = canvas.getBoundingClientRect(), hr = host.getBoundingClientRect(), dpr = nv.uiData.dpr || 1
      return [x / dpr + r.left - hr.left, y / dpr + r.top - hr.top]
    }
    /** texture frac for canvas px on tile t, kept on voxel centres inside the volume */
    const fracOn = (t: Tile, x: number, y: number, strict: boolean): V3 | null => {
      const f = nv.screenXY2TextureFrac(x, y, t.i, strict)
      if (f[0] < 0 && strict) return null
      const d = nv.volumes[0].dimsRAS ?? [3, 1, 1, 1]
      return [0, 1, 2].map((k) => Math.min(1 - 0.5 / d[k + 1], Math.max(0.5 / d[k + 1], f[k]))) as V3
    }
    const endDrawing = () => {
      drawing = null
      setLive(null)
      window.removeEventListener("pointermove", onDrawMove, true)
      window.removeEventListener("pointerup", onDrawUp, true)
      window.removeEventListener("pointercancel", onDrawCancel, true)
    }
    const onDrawDown = (e: PointerEvent) => {
      if (!toolRef.current || e.button !== 0 || drawing || !nv.volumes.length) return
      const [x, y] = canvasPx(e)
      const t = tileAt(nv, x, y)
      if (!t || t.kind > 2) return // the 3D render tile: no tags there (normal rotate / pick)
      const f = fracOn(t, x, y, true)
      if (!f) return
      e.preventDefault() // also stops the compatibility mousedown NiiVue listens to
      e.stopPropagation()
      drawing = { id: e.pointerId, tile: t, axis: TILE_AXIS[t.kind as 0 | 1 | 2], sx: e.clientX, sy: e.clientY, lx: e.clientX, ly: e.clientY, moved: false, fr: [f], css: [hostPx(x, y)] }
      window.addEventListener("pointermove", onDrawMove, true)
      window.addEventListener("pointerup", onDrawUp, true)
      window.addEventListener("pointercancel", onDrawCancel, true)
    }
    function onDrawMove(e: PointerEvent) {
      const d = drawing
      if (!d || e.pointerId !== d.id) return
      e.stopPropagation()
      if (Math.hypot(e.clientX - d.lx, e.clientY - d.ly) < 1) return // one sample per screen pixel
      d.lx = e.clientX; d.ly = e.clientY
      if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) >= 4) d.moved = true
      const [x, y] = canvasPx(e, d.tile)
      const f = fracOn(d.tile, x, y, false)
      if (!f) return
      f[d.axis] = d.fr[0][d.axis] // stay on the slice the drag started on
      d.fr.push(f)
      d.css.push(hostPx(x, y))
      if (d.moved) setLive([...d.css])
    }
    function onDrawUp(e: PointerEvent) {
      const d = drawing
      if (!d || e.pointerId !== d.id) return
      e.stopPropagation()
      endDrawing()
      if (!toolRef.current) return
      const mm = (f: V3): V3 => { const m = nv.frac2mm(f, 0, true); return [m[0], m[1], m[2]] }
      const normal = tileNormal((f) => nv.frac2mm(f, 0, true), d.fr[0], d.axis)
      const tile = AXIS_OF_TILE[d.tile.kind as 0 | 1 | 2]
      if (!d.moved || d.fr.length < 3) { tagUi.current.draw({ point: mm(d.fr[0]), normal, tile, css: [d.css[0]] }); return }
      let fr = d.fr, css = d.css
      if (fr.length > MAX_OUTLINE_POINTS) { // very long drags: keep an even subset
        const k = Math.ceil(fr.length / MAX_OUTLINE_POINTS)
        fr = fr.filter((_, j) => j % k === 0); css = css.filter((_, j) => j % k === 0)
      }
      // point = the outline's area centroid, in the tile's plane (its two in-plane frac axes)
      const j = (d.axis + 1) % 3, k = (d.axis + 2) % 3
      const c = centroid(fr.map((f) => [f[j], f[k]] as Pt))
      const cf: V3 = [...fr[0]]
      cf[j] = c[0]; cf[k] = c[1]
      tagUi.current.draw({ point: mm(cf), outline: fr.map(mm), normal, tile, css })
    }
    function onDrawCancel(e: PointerEvent) { if (drawing && e.pointerId === drawing.id) endDrawing() }
    // while a tag is being drawn NiiVue gets no mouse, wheel or keys (Esc cancels the drawing)
    const holdMouse = (e: MouseEvent) => { if (drawing) e.stopPropagation() }
    const holdWheel = (e: WheelEvent) => { if (drawing) { e.preventDefault(); e.stopPropagation() } }
    const holdKeys = (e: KeyboardEvent) => {
      if (!drawing) return
      e.stopPropagation()
      if (e.key === "Escape") { e.preventDefault(); endDrawing() }
    }
    host.addEventListener("pointerdown", onDrawDown, true)
    for (const t of ["mousedown", "mousemove", "mouseup"] as const) host.addEventListener(t, holdMouse, true)
    host.addEventListener("wheel", holdWheel, { capture: true, passive: false })
    window.addEventListener("keydown", holdKeys, true)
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
        // reachable from devtools / scripted checks as canvas.niivue (read-only)
        if (!("niivue" in canvas)) Object.defineProperty(canvas, "niivue", { value: nv })
      } catch (e) {
        if (alive) { setError(`This browser can't show 3D (WebGL 2 unavailable): ${(e as Error).message}`); setPhase("error") }
        return
      }
      // another series in the same view: show the loading state and re-run the "apply controls"
      // effects once its scan is in
      if (alive) setPhase((p) => (p === "ready" ? "building" : p))
      try {
        const vol = await fetchOk(`${seriesUrl(uid)}/volume.nii.gz`, abort.signal).then((r) => r.arrayBuffer())
        if (!alive) return
        setPhase("loading")
        // we fetched the bytes ourselves (to show the API's error text); nv.loadVolumes() would
        // drop `buffer` and re-fetch, so build the NVImage directly. The .nii.gz name drives
        // format detection; NiiVue decompresses the gzip itself.
        const img = await NVImage.loadFromUrl({ url: "volume.nii.gz", name: "volume.nii.gz", buffer: vol, colormap: "gray", opacity: 1 })
        if (!alive) return
        nv.addVolume(img)
        const v0 = nv.volumes[0]
        autoRef.current = { min: v0.cal_min ?? 0, max: v0.cal_max ?? 1 }
        // the structure map (labels) is loaded, and swapped, by the effect below, on this scan
        setHasLabelVol(false)
        setLoaded(null)
        shownRef.current = null
        nv.setClipPlaneColor([0, 0, 0, 0])
        nv.setRenderAzimuthElevation(...FRONT)
        nv.setSliceType(nv.sliceTypeRender)
        setCross(crossOf(nv))
        setScanTick((t) => t + 1)
        setPhase("ready")
      } catch (e) {
        if (alive && !abort.signal.aborted) { setError((e as Error).message); setPhase("error") }
      }
    })()

    return () => {
      alive = false
      abort.abort() // stop downloading a volume nobody will see
      cancelAnimationFrame(raf)
      cancelAnimationFrame(pinRaf)
      canvas.removeEventListener("pointermove", onMove)
      canvas.removeEventListener("pointerleave", onLeave)
      canvas.removeEventListener("pointerdown", onDown)
      canvas.removeEventListener("pointerup", onUp)
      host.removeEventListener("wheel", stopWheel)
      host.removeEventListener("wheel", zoomWheel, { capture: true })
      endDrawing()
      host.removeEventListener("pointerdown", onDrawDown, true)
      for (const t of ["mousedown", "mousemove", "mouseup"] as const) host.removeEventListener(t, holdMouse, true)
      host.removeEventListener("wheel", holdWheel, { capture: true })
      window.removeEventListener("keydown", holdKeys, true)
      nvRef.current = null
      meshRef.current = null // freed with the GL context below
      tagMeshRef.current = null
      maskRef.current = null // drop the scan copy + label voxels (Show only) with the volumes
      try { nv.cleanup() } catch { /* not attached yet */ }
      try {
        nv.volumes = []
        const gl = canvas.getContext("webgl2")
        gl?.getExtension("WEBGL_lose_context")?.loseContext() // free GPU memory now, not at GC time
      } catch { /* ignore */ }
      canvas.remove()
    }
    // only a new series rebuilds the view: labels arriving after Map structures / Brain detail, or a
    // re-map, are swapped in place by the effect below (camera, cut and slices kept)
  }, [uid, setLastPoint]) // (setLastPoint is a stable store callback)

  // ---- the structure map: load it onto the scan, or swap Body <-> Brain detail in place ----------
  // Only nv.volumes[1] changes: camera, cut, slice positions (crosshair) and tag meshes stay.
  // Show only is reset (its selection is per map): the scan is restored from the untouched copy
  // before the new labels go in.
  React.useEffect(() => {
    const nv = nvRef.current
    if (phase !== "ready" || !nv || !nv.volumes.length) return
    if ((shownRef.current?.key ?? "") === labelKey) return // already on screen (e.g. a reverted switch)
    let alive = true
    const abort = new AbortController()
    const current = () => alive && nvRef.current === nv && nv.volumes.length > 0
    ;(async () => {
      if (!labelSrc) { // the map went away (no labels any more): drop it from the view
        await Promise.resolve()
        if (!current()) return
        const m = maskRef.current
        if (m?.orig) (nv.volumes[0].img as Voxels).set(m.orig)
        maskRef.current = null
        while (nv.volumes.length > 1) nv.removeVolume(nv.volumes[nv.volumes.length - 1])
        shownRef.current = null
        setOnly(null); setLegend([]); setCanFilter(false); setGridOff(false); setHasLabelVol(false); setLoaded(null)
        return
      }
      let got: LabelSet
      let lab: NVImage
      try {
        got = await fetchLabelSet(uid, labelSrc, abort.signal)
        lab = await NVImage.loadFromUrl({ url: "labels.nii.gz", name: "labels.nii.gz", buffer: got.buf, colormap: "gray", opacity: 0.8 })
      } catch (e) {
        if (current() && !abort.signal.aborted) {
          setLabelNote(`${labelSrc === "brain" ? "Brain detail" : "Organ labels"} unavailable: ${(e as Error).message}`)
          // a failed switch: the toggle goes back to the map that is still on screen
          const shown = shownRef.current
          if (shown && shown.kind !== labelSrc) setMapPick({ uid, map: shown.kind })
        }
        return
      }
      if (!current()) return
      // put the scan back the way it was (Show only rewrote its voxels), then swap the label volume
      const m = maskRef.current
      if (m?.orig) (nv.volumes[0].img as Voxels).set(m.orig)
      maskRef.current = null
      while (nv.volumes.length > 1) nv.removeVolume(nv.volumes[nv.volumes.length - 1])
      // ids have gaps (e.g. 2,3,4,5): build the table from the keys; 0 = background, transparent
      const raw = got.names
      const ids = Object.keys(raw).map(Number).filter((n) => Number.isInteger(n) && n > 0).sort((a, b) => a - b)
      const vols = volumeIndex(got.vols)
      const list: Structure[] = ids.map((id) => {
        const c = got.colors?.[String(id)]
        const rgb = Array.isArray(c) && c.length === 3 ? [c[0], c[1], c[2]] as [number, number, number] : labelColour(id)
        const r = raw[String(id)]
        if (labelSrc === "body") return { id, name: prettyName(r), raw: r, rgb }
        const v = vols[id]
        return { id, name: r, raw: r, rgb, group: brainGroup(r, v?.group), ...(v ? { ml: v.volume_ml } : {}) }
      })
      const names: Record<number, string> = {}
      for (const l of list) names[l.id] = l.name
      namesRef.current = names
      labelIdsRef.current = denseLabels(lab.img as Voxels, list)
      nv.addVolume(lab)
      setLabelLut(lab, list, null)
      nv.updateGLVolume()
      // Show only needs the labels on the scan's own voxel grid. selected[] is sized by the
      // largest id; a stray voxel value above it simply counts as "not selected".
      const same = sameGrid(lab, nv.volumes[0])
      if (same) maskRef.current = { labels: lab.img as Voxels, max: list.length, orig: null, bg: null, lutFiltered: false }
      setOnly(null)
      setHover(null)
      setPicked(null)
      setLabelNote("")
      setCanFilter(same)
      setGridOff(!same)
      setLegend(list)
      setHasLabelVol(true)
      shownRef.current = { key: labelKey, kind: labelSrc }
      setLoaded({ key: labelKey, kind: labelSrc })
    })()
    return () => { alive = false; abort.abort() }
  }, [phase, scanTick, uid, labelSrc, labelKey])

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
  }, [showLabels, labelOpacity, hasLabelVol, phase, loaded])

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
        // the label voxels are renumbered (denseLabels): select by position
        const sel = new Uint8Array(m.max + 1)
        labelIdsRef.current.forEach((id, k) => { if (k && only.has(id)) sel[k] = 1 })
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

  // ---- scan tags ------------------------------------------------------------------------
  React.useEffect(() => {
    let alive = true
    const key = `${uid}:${tagTick}`
    tags3d(uid).then((l) => alive && setTagsGot({ key, marks: marksFrom(l) }))
      .catch(() => alive && setTagsGot({ key, marks: [] }))
    return () => { alive = false }
  }, [uid, tagTick])
  const marks = tagsGot?.marks ?? NO_MARKS
  const draft3d = tagDraft && !is2D(tagDraft) ? tagDraft : null
  React.useEffect(() => { marksRef.current = marks }, [marks])
  React.useEffect(() => { showTagsRef.current = showTags }, [showTags])
  React.useEffect(() => { toolRef.current = tagTool }, [tagTool])
  // the markers + outlines (+ the unsaved draft) as one mesh, rebuilt when any of them change
  React.useEffect(() => {
    const nv = nvRef.current
    if (phase !== "ready" || !nv || !nv.volumes.length) return
    const ext = extentMM(nv.volumes[0])
    const g = tagsMesh(showTags ? marks : [], draft3d?.ras ?? null, Math.max(...ext), tagFocus)
    tagMeshRef.current = syncPlaneMesh(nv, tagMeshRef.current, g, 1, "scan tags")
    nv.drawScene()
  }, [marks, showTags, draft3d, tagFocus, phase])
  // "Show in 3D" / "Open in 3D": move the crosshair to the focused tag once, so the slice tiles
  // pass through it (the inverse of the Tag tool's frac2mm(f, 0, true))
  const centredOn = React.useRef<string | null>(null)
  React.useEffect(() => {
    const nv = nvRef.current
    if (phase !== "ready" || !nv || !nv.volumes.length || tagFocus == null) return
    const m = marks.find((x) => x.id === tagFocus && !x.mapped)
    const key = `${uid}:${tagFocus}`
    if (!m || centredOn.current === key) return
    centredOn.current = key
    const f = nv.mm2frac([m.point[0], m.point[1], m.point[2]], 0, true)
    if (![0, 1, 2].every((i) => Number.isFinite(f[i]) && f[i] >= 0 && f[i] <= 1)) return
    for (let i = 0; i < 3; i++) nv.scene.crosshairPos[i] = f[i]
    nv.createOnLocationChange()
    nv.drawScene()
  }, [marks, tagFocus, phase, uid])
  // where on screen the draft was drawn (the overlay below), valid while the tiles stay put
  const tilesAt = `${layout}|${cross.join(",")}`
  React.useEffect(() => {
    tagUi.current = {
      open: (id) => { setTagDraft(null); setTagFocus(id); setTab("tags") },
      draw: (d) => {
        const draft = { ras: { point: d.point, outline: d.outline, normal: d.normal }, tile: d.tile }
        setTagDraft(draft)
        setDraftCss({ key: draftKey(draft), at: tilesAt, pts: d.css })
        setTagFocus(null)
        setTab("tags")
      },
    }
  })
  const toggleTool = React.useCallback(() => {
    const on = !tagTool
    setTagTool(on)
    if (on) setLayout("multi") // tags are drawn on the slice tiles
  }, [tagTool, setTagTool])
  // T = Tag tool, Esc = drop the unsaved spot, then the tool (the 2D viewer's keys are off in 3D)
  React.useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return
      const a = document.activeElement as HTMLElement | null
      if (a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.isContentEditable)) return
      if (e.key === "t" && phase === "ready") toggleTool()
      else if (e.key === "Escape") {
        if (draft3d) setTagDraft(null)
        else if (tagTool) setTagTool(false)
      }
    }
    window.addEventListener("keydown", h)
    return () => window.removeEventListener("keydown", h)
  }, [toggleTool, draft3d, tagTool, setTagDraft, setTagTool, phase])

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
  const loadedKind = loaded?.kind
  // "Fly": the three.js fly-through view, started once from this view's Show only, map and cut
  const openFly = () => {
    const nv = nvRef.current
    const a = appliedRef.current
    const clip = nv && nv.volumes.length
      ? clipFromNiivue(a.planes, a.cutaway, (f) => nv.frac2mm(f, 0, true) as ArrayLike<number>, (d) => daeNormal(d))
      : []
    mv.openFly(uid, { map: loadedKind ?? map, showOnly: only ? [...only] : null, clip, onlyMode, fade })
  }
  const onlyPresets = React.useMemo(() => (loadedKind === "brain" ? brainPresets(legend) : presetsFor(legend, isCT)), [legend, isCT, loadedKind])
  const isBrainMap = loadedKind === "brain"
  // the new map is on its way (a switch, or brain detail just finished)
  const swapping = ready && !!labelKey && loaded?.key !== labelKey && !labelNote
  const chooseMap = (m: MapKind) => {
    if (m === map) return
    setMapPick({ uid, map: m })
    setOnly(null) // a selection belongs to one map's ids
    setLabelNote("") // a new attempt (an earlier failure's note would hide its spinner)
  }
  // the Assistant's view commands. "show_only" (these structures, on their map) adjusts this
  // view's own state while rendering, once the view is ready and its labels are on the right map
  // (React's adjust-state-while-rendering pattern); "focus" moves NiiVue's crosshair in an effect.
  // (commands from before this view mounted still count: "show only" usually follows "show 3D")
  const [seenCmd, setSeenCmd] = React.useState(0)
  const pendingCmd = phase === "ready" ? viewerCmds.find((c) => c.seq > seenCmd && (c.cmd.op === "show_only" || c.cmd.op === "focus")) ?? null : null
  if (pendingCmd && pendingCmd.cmd.op === "show_only") {
    const c = pendingCmd.cmd
    const want: MapKind | null = c.map === "brain" ? "brain" : c.map === "organs" ? "body" : null
    if (want && loadedKind !== want) {
      if (want !== map) chooseMap(want) // then wait for that map's labels
    } else if (!c.ids) {
      setSeenCmd(pendingCmd.seq)
      if (only) setOnly(null)
    } else if (legend.length) {
      setSeenCmd(pendingCmd.seq)
      setOnly(new Set(c.ids)); setOnlyMode(c.mode); setOnlyOpen(true)
    }
  }
  const focusCmd = phase === "ready" ? viewerCmds.filter((c) => c.cmd.op === "focus").pop() ?? null : null
  const focusSeen = React.useRef(0)
  React.useEffect(() => {
    if (!focusCmd || focusCmd.cmd.op !== "focus" || focusSeen.current >= focusCmd.seq) return
    const c = focusCmd.cmd
    const nv = nvRef.current
    if (!nv || !nv.volumes.length) return
    focusSeen.current = focusCmd.seq
    const f = nv.mm2frac([-c.lps[0], -c.lps[1], c.lps[2]], 0, true)
    if (![0, 1, 2].every((i) => Number.isFinite(f[i]) && f[i] >= 0 && f[i] <= 1)) return
    for (let i = 0; i < 3; i++) nv.scene.crosshairPos[i] = f[i]
    nv.createOnLocationChange()
    nv.drawScene()
  }, [focusCmd])
  // the structure under the pointer / last click, with its volume and a hint (brain map)
  const infoStruct = isBrainMap && info?.id != null ? legend.find((l) => l.id === info.id) : undefined
  const infoHint = brainHint(infoStruct?.group)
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

  // Map brain detail (SynthSeg, local Docker service): POST /brain-detail, then follow the job in
  // the store's polling (it re-opens the series when the job is done, so has_brain_detail flips
  // and the effect above loads the brain map in place). The same done-but-nothing pattern as above.
  const [bdJob, setBdJob] = React.useState<{ uid: string; id: number } | null>(null)
  const [bdErr, setBdErr] = React.useState<{ uid: string; msg: string } | null>(null)
  const [bdBusy, setBdBusy] = React.useState(false)
  const [bdDone, setBdDone] = React.useState<SeriesDetail | null>(null)
  const bdJobId = (bdJob?.uid === uid ? bdJob.id : null) ?? series.brain_detail_job ?? null
  const bdJobRow = bdJobId != null ? mv.jobs.find((j) => j.id === bdJobId) : undefined
  if (bdJobRow?.status === "done" && !bdDone) setBdDone(series)
  const bdDoneNone = bdJobRow?.status === "done" && !hasBrain && !!bdDone && bdDone !== series
  const bdRunning = bdJobId != null && !hasBrain && !bdDoneNone &&
    (!bdJobRow || bdJobRow.status === "queued" || bdJobRow.status === "running" || bdJobRow.status === "done")
  const bdMsg = (bdErr?.uid === uid ? bdErr.msg : "") ||
    (bdJobRow?.status === "error" && !hasBrain ? bdJobRow.message
      : bdDoneNone ? "Brain detail finished, but no brain map was made for this series." : "")
  const offerBrain = !hasBrain && (!!series.can_brain_detail || !!series.brain_detail_eligible)
  const mapBrain = async () => {
    setBdBusy(true)
    setBdErr(null)
    setBdDone(null)
    try {
      const r = await post<{ job: number }>(`${seriesUrl(uid)}/brain-detail`, {})
      setBdJob({ uid, id: r.job })
    } catch (e) { setBdErr({ uid, msg: (e as Error).message }) } // 503 = how to start the service; 400 = why not
    setBdBusy(false)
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
        <Button size="xs" variant={tagTool ? "secondary" : "ghost"} aria-pressed={tagTool} onClick={toggleTool} disabled={!ready}
          title="Tag a spot on a slice: click for a point, press and drag to outline it (T)">
          <TagIcon /> Tag
        </Button>
        <Button size="xs" variant={showTags && marks.length ? "secondary" : "ghost"} aria-pressed={showTags} onClick={() => setShowTags(!showTags)}
          disabled={!ready || !marks.length} title={marks.length ? "Show your tags in 3D" : "No tags on this series yet"}>
          <MapPinIcon /> Tags{marks.length ? ` (${marks.length})` : ""}
        </Button>
        <Button size="xs" variant="ghost" onClick={openFly} disabled={!ready}
          title="Fly through the scan like a camera: get close, look from inside, up to four views, smooth surfaces">
          <PlaneIcon /> Fly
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
        {(hasBrain || offerBrain || bdRunning || bdMsg) && (
          <>
            <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
            {hasBrain && (
              <div role="group" aria-label="Structure map" className="flex items-center gap-1">
                <Button size="xs" variant={map === "body" ? "secondary" : "ghost"} aria-pressed={map === "body"}
                  onClick={() => chooseMap("body")} disabled={!ready || !series.has_labels}
                  title={series.has_labels ? "Body structures (TotalSegmentator): the whole brain, skull, spine, muscles…" : "No body structure map for this series yet (Map structures)"}>
                  Body
                </Button>
                <Button size="xs" variant={map === "brain" ? "secondary" : "ghost"} aria-pressed={map === "brain"}
                  onClick={() => chooseMap("brain")} disabled={!ready}
                  title="Brain detail (FreeSurfer SynthSeg): lobes, ventricles and deep brain structures">
                  <BrainIcon /> Brain detail
                </Button>
                {swapping && <Loader2Icon className="size-3.5 animate-spin text-muted-foreground" aria-label="Loading the structure map" />}
              </div>
            )}
            {!hasBrain && (bdRunning ? (
              <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground" aria-live="polite">
                <Loader2Icon className="size-3.5 animate-spin" />
                {bdJobRow?.status === "done" ? "Brain mapped, loading it…"
                  : <>Mapping brain detail… this runs on your PC{bdJobRow?.status === "running" ? ` (${Math.round(bdJobRow.progress * 100)}%${bdJobRow.message ? ` · ${bdJobRow.message}` : ""})` : " (waiting to start)"}</>}
              </span>
            ) : offerBrain && (
              <Button size="xs" variant="ghost" onClick={mapBrain} disabled={!ready || bdBusy}
                title="Map the lobes, ventricles and deep brain structures with FreeSurfer SynthSeg (local Docker service; a few minutes on CPU)">
                {bdBusy ? <Loader2Icon className="animate-spin" /> : <BrainIcon />} Map brain detail
              </Button>
            ))}
            {bdMsg && !hasBrain && <span className="text-[11px] text-flag" role="alert">{bdMsg}</span>}
          </>
        )}
        {hasLabelVol && (
          <>
            <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
            <Button size="xs" variant={showLabels ? "secondary" : "ghost"} aria-pressed={showLabels}
              onClick={() => setShowLabels(!showLabels)} title={isBrainMap ? "Colour the brain structures SynthSeg found" : "Colour the organs TotalSegmentator found"}>
              <LayersIcon /> {isBrainMap ? "Brain labels" : "Organ labels"}
            </Button>
            <label className="flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground">Opacity
              <Slider className="w-20 shrink-0 data-horizontal:w-20" min={0} max={1} step={0.05} value={[labelOpacity]} disabled={!showLabels} aria-label="Organ label opacity"
                onValueChange={(v) => setLabelOpacity(Array.isArray(v) ? v[0] : (v as number))} />
            </label>
            {canFilter && (
              <Button size="xs" variant={onlyOpen || only ? "secondary" : "ghost"} aria-expanded={onlyOpen} className="ml-1"
                onClick={() => setOnlyOpen(!onlyOpen)} disabled={!ready}
                title={isBrainMap ? "Show only some brain structures (e.g. the ventricles or the lobes): strip the rest away"
                  : "Show only some structures (e.g. just the brain or the spine): strip skin, skull and the rest away"}>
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
        {!series.has_labels && (series.can_segment || mapping || jobErr) && (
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
          {tagTool ? "Tag tool: click a slice = point · drag on a slice = outline · Esc = cancel" : <>Drag = rotate · Scroll = zoom · Click = {hasLabelVol ? "name structure" : "show position"}{layout === "multi" ? " · Right-drag = contrast" : ""}</>}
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
            {tagHover ? (
              <>
                <b className="font-medium" style={{ color: `rgb(${tagHover.rgb.join(",")})` }}>● {tagHover.title}</b>
                {tagHover.mapped ? ` — from ${tagHover.fromDate || "another date"} · position approximate` : ""} · click to open
              </>
            ) : info ? (
              <>
                {hasLabelVol && <b className="font-medium">{info.name ?? (info.hidden ? "not one of the structures shown" : info.inLabels ? "no labelled structure" : "outside the scan")}</b>}
                {infoStruct?.ml != null && ` · ${fmtMl(infoStruct.ml)}`}
                {infoHint && <> · <span className="text-white/75">{infoHint}</span></>}
                {hasLabelVol && " · "}{rasText(info.mm)}
              </>
            ) : layout === "render" ? `Click the 3D view, or switch to Slices + 3D, to ${hasLabelVol ? "name a structure" : "read the position"}` : "Hover or click a slice"}
            {labelNote && <><br /><span className="text-flag">{labelNote}</span></>}
          </div>
        )}
        {ready && (live || (draft3d && draftCss?.key === draftKey(draft3d) && draftCss.at === tilesAt)) && (
          <svg className="pointer-events-none absolute inset-0 size-full" aria-hidden>
            {(() => {
              const pts = live ?? draftCss!.pts
              const d = pts.map((p) => `${p[0]},${p[1]}`).join(" ")
              if (pts.length < 2) return <circle cx={pts[0][0]} cy={pts[0][1]} r={5} fill="#fff" stroke="#000" strokeWidth={2} />
              return (
                <>
                  <polyline points={d} fill="none" stroke="#000" strokeWidth={4} strokeOpacity={0.6} strokeLinejoin="round" />
                  <polyline points={d} fill="none" stroke="#fff" strokeWidth={2} strokeDasharray={live ? undefined : "6 4"} strokeLinejoin="round" />
                  {!live && <polygon points={d} fill="#fff" fillOpacity={0.08} stroke="none" />}
                </>
              )
            })()}
          </svg>
        )}
        {ready && showTags && pins.length > 0 && (
          <svg className="pointer-events-none absolute inset-0 size-full" aria-hidden>
            {pins.map(({ m, x, y, ly }) => {
              const c = `rgb(${m.rgb.join(",")})`, hot = tagHover?.id === m.id || tagFocus === m.id
              return (
                <g key={`${m.mapped ? "m" : "o"}${m.id}`} opacity={m.mapped ? 0.8 : 1}>
                  <circle cx={x} cy={y} r={hot ? 9 : 7} fill="none" stroke="#000" strokeOpacity={0.7} strokeWidth={4.5} />
                  <circle cx={x} cy={y} r={hot ? 9 : 7} fill="none" stroke={c} strokeWidth={2.2} strokeDasharray={m.mapped ? "3 2.5" : undefined} />
                  <text x={x + 12} y={ly} fontSize={12} fill="#fff" stroke="#000" strokeWidth={3} paintOrder="stroke" strokeLinejoin="round">
                    {m.title.length > 28 ? `${m.title.slice(0, 27)}…` : m.title}{m.mapped ? " (approx.)" : ""}
                  </text>
                </g>
              )
            })}
          </svg>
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
