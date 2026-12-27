"use client"

// The Fly view (#fly/<series uid>): fly through one series like a camera, Unreal-editor style,
// in 1–4 viewports over smooth structure meshes (Body = TotalSegmentator, Brain detail =
// SynthSeg; built by the backend, medvault/meshes.py) and a ray-marched volume render of the
// scan. Engine and controls: ./fly/*. Loaded on demand (next/dynamic, ssr: false) by page.tsx.
//
// State: this view owns its copy (FlyState: map, Show only, cut, crosshair, overlays), started
// once from what was handed over (store.flyInit: the NiiVue 3D view's settings, or a saved view,
// or a measurement / tag to frame) and pushed to the engine in effects; the engine reports
// changes it makes itself (a click in a slice view moves the crosshair) through onStateChange.
// The engine's own `state` is the applied truth. Layout and viewport modes are React state: a
// saved view sets them first, then (in an effect, once the engine has the viewports) the cameras.
//
// Measuring (./fly/measure-tools.ts, ./fly/picking.ts): with a tool on, a left click lands on
// what is under the cursor (structure, slice plane, or the scan's rendered surface), shown
// beforehand by a hover marker; the server computes the values. Saved views and this scan's
// measurements are listed in ./fly/views-panel.tsx. Each viewport has a Picture button
// (1× / 2×, with or without overlays and the hint), uploaded as a capture.
//
// Spread (the toolbar slider) slides the structures apart so the hidden ones show; clicks on a
// spread structure are measured at its true position (./fly/picking.ts), saved measurements are
// drawn on the structure they lie on, and their numbers are the true size. With no tool on,
// pointing at a structure names it with its volume, and a click opens its card (Close up, Show
// only this). A grown volume (a tumour, cyst or vessel grown from a click) is a part too: it can
// be pointed at, clicked (its measurement card: name, size, over time, other dates) and, while
// spread, it is pulled out of the structure it sits in so it can be seen from every side.
//
// A lost WebGL context can't be recovered in place (the scan's CPU copy is dropped once it is on
// the GPU), so FlyView remounts the inner view on a new canvas, back on the same cameras and
// settings, saying "Graphics reset — reloading view", at half the texture budget and the lowest
// render scale; a second loss stops with GPU_RESETS_TEXT and a "Try again" button.

import * as React from "react"
import * as THREE from "three"
import { NVImage } from "@niivue/niivue"
import {
  ArrowLeftIcon, BookmarkIcon, BoxIcon, BrainIcon, CameraIcon, ChevronDownIcon, CircleHelpIcon, DownloadIcon, LayersIcon,
  ListFilterIcon, Loader2Icon, MapPinIcon, RotateCcwIcon, RulerIcon, ScissorsIcon, Trash2Icon, XIcon, ZoomInIcon,
} from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel,
  DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import { api, fmtDate, seriesUrl, type SeriesDetail, request } from "@/lib/api"
import { tags3d } from "@/lib/tags-api"
import { deleteMeasurement, listMeasurements, measureName, shortValueLine, valueLine, type Measurement } from "@/lib/measure-api"
import {
  addReportItem, deleteCapture, deleteView, getView, listViews, mappedView, saveView, updateView, uploadCapture,
  type Capture, type SavedView, type ViewCamera, type ViewTarget,
} from "@/lib/views-api"
import { useMV } from "./store"
import { marksFrom, type Mark3D } from "./tags3d"
import { prettyName, presetsFor, type OnlyMode, type Structure } from "./show-only"
import { brainGroup, brainPresets } from "./brain-map"
import { ShowOnlyPanel } from "./show-only-panel"
import { AddToReportButton } from "./add-to-report"
import { createEngine, RENDER_SCALE_MIN, SPEED_DEFAULT, type CameraLPS, type Engine, type ViewMode } from "./fly/engine"
import { TAP_SLOP_PX, attachFlyControls, isEditableTarget } from "./fly/controls"
import { SURFACE_DEFAULT, TEXTURE_BUDGET, prepareLabels, prepareVolume, type NiftiLike, type PreparedVolume } from "./fly/volume-render"
import { fetchMeshes, MeshLayer } from "./fly/mesh-layer"
import { LAYOUTS, layoutRects, rectAt, type LayoutKind } from "./fly/layout"
import { CONTROLS_HINT, SLICE_NAME } from "./fly/overlays"
import { FLY_DEFAULT, cutAt, lpsToRas, rasToLps, type ClipPlane, type FlyInit, type FlyState, type MapKind, type Vec3 } from "./fly/state"
import { pick, project, type PickHit, type PickSource } from "./fly/picking"
import { addWithPicture } from "./fly/views-panel"
import {
  TOOL3D_NAME, TOOL3D_POINTS, TOOLS_3D, anglePlane, createMeasurement3D, diametersPlane, disposeMeasureGroup, draftObject, drawable, fetchGrowMesh,
  measureBox, measureObject, squareDiameters, toolStep, type PlacePoint, type Tool3D,
} from "./fly/measure-tools"
import type { GrowMesh } from "./fly/surface-nets"
import { ViewsPanel } from "./fly/views-panel"
import { MeasureCard } from "./measure-card"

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

/** a saved view's layout (SavedView.layout): every viewport's mode and camera */
type ViewLayout = { v: 1; layout: LayoutKind; modes: ViewMode[]; cameras: CameraLPS[] }
/** a saved view's shared state (SavedView.state) */
type ViewState = {
  v: 1; map: MapKind | null; showOnly: number[] | null; cutSide: CutSide | null; flip: boolean; customClip: ClipPlane[] | null
  crosshair_lps: Vec3; overlays: FlyState["overlays"]; onlyMode: OnlyMode; fade: number
  showScan: boolean; opacity: number; surface: number; clear?: number; spread?: number; slices3d: boolean; showMeshes: boolean; win: string | null
}
type Snapshot = { layout: ViewLayout; state: ViewState }
type CurrentView = { id: number; name: string; approx: boolean; from?: string }
/** a clicked point, with the view direction and camera up at the click (for the diameters' plane) */
type DraftPoint = PickHit & { view: THREE.Vector3; up: THREE.Vector3 }
/** the plane of 3D Diameters: through the long axis and the view direction at the 3rd click */
const planeOf = (d: DraftPoint[]) => (d.length >= 3 ? diametersPlane(d[0].point_ras, d[1].point_ras, d[2].view, d[2].up) : null)

/** "Clear in front" slider's far end, mm (the starting camera is ~2 scan sizes away) */
const CLEAR_MAX_MM = 600
/** what a click with no tool picked: a structure (label id) or a grown volume (measurement id) */
type PartRef = { kind: "structure" | "grown"; id: number }
/** a point counts as on a grown volume's surface within this, mm */
const ON_GROWN_MM = 1.5

/** a structure's volume, as the lists show it */
const mlText = (ml?: number) => (ml == null ? "" : `${ml < 1 ? ml.toFixed(2) : ml < 100 ? ml.toFixed(1) : Math.round(ml)} mL`)
/**
 * Taps on a touch screen: a touch that lifts within TAP_SLOP_PX of where it went down, with no
 * second finger meanwhile (a drag orbits, two fingers pinch / pan: the camera controls' own).
 * Returns the pointer handlers; `onTap` gets canvas px.
 */
function tapTracker(local: (e: PointerEvent) => { x: number; y: number }, onTap: (x: number, y: number) => void) {
  const down = new Set<number>()
  let press: { id: number; x: number; y: number; multi: boolean } | null = null
  return {
    down(e: PointerEvent) {
      if (down.size && press) press.multi = true
      down.add(e.pointerId)
      if (down.size === 1) press = { id: e.pointerId, ...local(e), multi: false }
    },
    up(e: PointerEvent) {
      down.delete(e.pointerId)
      const p = press
      if (!p || p.id !== e.pointerId) return
      press = null
      const q = local(e)
      if (!p.multi && Math.hypot(q.x - p.x, q.y - p.y) <= TAP_SLOP_PX) onTap(q.x, q.y)
    },
    cancel(e: PointerEvent) { down.delete(e.pointerId); if (press?.id === e.pointerId) press = null },
  }
}

const PICK_WORD: Record<PickSource, string> = { mesh: "structure", plane: "slice", volume: "scan surface" }
const HINT_LINES = CONTROLS_HINT.map((h) => `${h.keys} — ${h.what}`)
const addV = (a: ArrayLike<number>, d: Vec3): Vec3 => [a[0] + d[0], a[1] + d[1], a[2] + d[2]]
const isLayoutKind = (x: unknown): x is LayoutKind => x === "1" || x === "2h" || x === "2v" || x === "4"

// ---- saved views from the server: layout and state are opaque JSON there, so anything stored by
// another client is checked here and the bad parts dropped (never thrown inside an effect)
const isNum = (x: unknown): x is number => typeof x === "number" && Number.isFinite(x)
const isVec3 = (x: unknown): x is Vec3 => Array.isArray(x) && x.length === 3 && x.every(isNum)
const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x)
const VIEW_MODES: readonly string[] = ["free", "front", "top", "side"]
const CUT_SIDES: readonly string[] = ["front", "top", "side"]
function cleanCamera(c: unknown): CameraLPS | null {
  if (!isObj(c) || !isVec3(c.position_lps) || !isVec3(c.target_lps) || !isVec3(c.up_lps)) return null
  return {
    position_lps: c.position_lps, target_lps: c.target_lps, up_lps: c.up_lps,
    fov_deg: isNum(c.fov_deg) && c.fov_deg > 1 && c.fov_deg < 170 ? c.fov_deg : 50,
    ...(isNum(c.ortho_height_mm) && c.ortho_height_mm > 0 ? { ortho_height_mm: c.ortho_height_mm } : {}),
    ...(typeof c.mode === "string" && VIEW_MODES.includes(c.mode) ? { mode: c.mode as ViewMode } : {}),
  }
}
/** a stored layout, with every camera that isn't three 3-number arrays left out (null) */
function cleanLayout(raw: unknown): (Omit<ViewLayout, "cameras"> & { cameras: (CameraLPS | null)[] }) | null {
  if (!isObj(raw)) return null
  const modes = Array.isArray(raw.modes) && raw.modes.every((m) => typeof m === "string" && VIEW_MODES.includes(m)) ? raw.modes as ViewMode[] : []
  return { v: 1, layout: isLayoutKind(raw.layout) ? raw.layout : "1", modes, cameras: Array.isArray(raw.cameras) ? raw.cameras.map(cleanCamera) : [] }
}
/** a stored shared state, each field kept only when it has the right shape */
function cleanState(raw: unknown): Partial<ViewState> | null {
  if (!isObj(raw)) return null
  const st: Partial<ViewState> = {}
  if (raw.map === "body" || raw.map === "brain" || raw.map === null) st.map = raw.map
  if (Array.isArray(raw.showOnly) && raw.showOnly.every(isNum)) st.showOnly = raw.showOnly
  if (typeof raw.cutSide === "string" && CUT_SIDES.includes(raw.cutSide)) st.cutSide = raw.cutSide as CutSide
  st.flip = raw.flip === true
  if (Array.isArray(raw.customClip)) {
    const cl = raw.customClip.filter((c): c is ClipPlane => isObj(c) && isVec3(c.normal_lps) && isNum(c.offset_mm))
    st.customClip = cl.length ? cl : null
  }
  if (isVec3(raw.crosshair_lps)) st.crosshair_lps = raw.crosshair_lps
  if (isObj(raw.overlays) && typeof raw.overlays.tags === "boolean" && typeof raw.overlays.measurements === "boolean")
    st.overlays = { tags: raw.overlays.tags, measurements: raw.overlays.measurements }
  if (raw.onlyMode === "hide" || raw.onlyMode === "fade") st.onlyMode = raw.onlyMode
  for (const k of ["fade", "opacity", "surface", "clear", "spread"] as const) if (isNum(raw[k])) st[k] = raw[k] as number
  st.showScan = raw.showScan !== false
  st.slices3d = raw.slices3d === true
  st.showMeshes = raw.showMeshes !== false
  st.win = typeof raw.win === "string" ? raw.win : null
  return st
}

/**
 * Fetch + parse a NIfTI and turn it into what the GPU needs, in one scope: the compressed bytes
 * and NiiVue's parsed voxels become garbage as soon as `make` is done (and the voxel array is
 * dropped from the NVImage explicitly, in case anything still holds it).
 */
/** the compressed scan of the current series, kept by FlyView for its remounts */
type VolKeep = { current: { url: string; buf: ArrayBuffer } | null }

async function loadNifti<T>(url: string, signal: AbortSignal, make: (img: NiftiLike) => Promise<T>, keep?: VolKeep): Promise<T> {
  let buf: ArrayBuffer | null = null
  const kept = keep?.current
  if (kept && kept.url === url && kept.buf.byteLength) buf = kept.buf.slice(0) // NiiVue gets its own copy
  if (!buf) {
    const r = await request(url, { signal })
    if (!r.ok) throw new Error(await errText(r))
    buf = await r.arrayBuffer()
    if (keep) keep.current = { url, buf: buf.slice(0) }
  }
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

/** a measurement's points (RAS; outlines: every outline point) */
function probePoints(m: Measurement): THREE.Vector3[] {
  if (!Array.isArray(m.points_lps)) return []
  const flat = m.kind === "volume_outlines" ? (m.points_lps as number[][][]).flat() : (m.points_lps as number[][])
  return flat.map((q) => lpsToRas(q))
}

/** losses of the WebGL context in one Fly mount before it stops reloading and asks */
const MAX_LOSSES = 2
const MIN_BUDGET = 32 * 1024 * 1024
export const GPU_RESETS_TEXT = "This computer's graphics keeps resetting. Try a smaller view (1 viewport) or close other tabs."

/**
 * The Fly view; a lost WebGL context remounts the inner view on a new canvas (same settings), at
 * half the texture budget each time and the lowest render scale, so a weak GPU gets a smaller
 * scan instead of the same one again. After MAX_LOSSES it stops and asks: a reload loop would
 * keep the tab busy for nothing. A remount doesn't download the scan again: FlyView keeps its
 * compressed bytes (volKeep) until it unmounts. (A reopen of Fly may still be a 304: the server
 * sends an ETag, though browsers don't keep entries this large in their HTTP cache.)
 */
export function FlyView({ seriesUid }: { seriesUid: string }) {
  const mv = useMV()
  // what was handed over, read once
  const [boot] = React.useState(() => (mv.flyInit?.seriesUid === seriesUid ? mv.flyInit : null))
  const [gen, setGen] = React.useState(0)
  const [losses, setLosses] = React.useState(0)
  const [stopped, setStopped] = React.useState<{ study: string | null } | null>(null)
  const [resume, setResume] = React.useState<Snapshot | null>(null)
  const lossCount = React.useRef(0)
  const volKeep = React.useRef<VolKeep["current"]>(null)
  React.useEffect(() => () => { volKeep.current = null }, [])
  const onLost = React.useCallback((snap: Snapshot | null, study: string | null) => {
    // keep the last good snapshot when this mount never got as far as taking one
    if (snap) setResume(snap)
    const next = ++lossCount.current
    setLosses(next)
    if (next >= MAX_LOSSES) setStopped({ study })
    else setGen((g) => g + 1)
  }, [])
  if (stopped) {
    const back = async () => {
      if (!stopped.study) { mv.closeStudy(); return }
      await mv.openStudy(stopped.study, false, seriesUid)
      mv.setWant3d(seriesUid)
    }
    return (
      <div className="flex h-full min-h-0 flex-col items-center justify-center gap-4 bg-black p-6 text-center text-sm text-white/80" role="alert">
        <p className="max-w-md leading-relaxed">{GPU_RESETS_TEXT}</p>
        <div className="flex gap-2">
          <Button variant="outline" onClick={back}><ArrowLeftIcon /> Back</Button>
          <Button onClick={() => { setStopped(null); setGen((g) => g + 1) }}><RotateCcwIcon /> Try again</Button>
        </div>
      </div>
    )
  }
  const budget = Math.max(MIN_BUDGET, TEXTURE_BUDGET / 2 ** losses)
  // a loss before the hand-over was applied (snapshot null) starts from the hand-over again
  return <FlyInner key={gen} seriesUid={seriesUid} init={resume ? null : boot} resume={resume} recovered={gen > 0}
    budget={budget} lowRes={losses > 0} volKeep={volKeep} onLost={onLost} />
}

function FlyInner({ seriesUid, init, resume, recovered, budget, lowRes, volKeep, onLost }: {
  seriesUid: string
  init: FlyInit | null
  resume: Snapshot | null
  recovered: boolean
  /** the scan's GPU texture budget (bytes): halved after each lost context */
  budget: number
  /** after a lost context: keep the render scale at its minimum */
  lowRes: boolean
  /** the compressed scan, kept across remounts (read only inside the loading effect) */
  volKeep: VolKeep
  onLost: (snap: Snapshot | null, studyUid: string | null) => void
}) {
  const mv = useMV()
  const uid = seriesUid
  const [series, setSeries] = React.useState<SeriesDetail | null>(null)
  const [phase, setPhase] = React.useState<"series" | "volume" | "preparing" | "ready" | "error">("series")
  const [error, setError] = React.useState("")
  const [volInfo, setVolInfo] = React.useState<VolInfo | null>(null)
  const [lost, setLost] = React.useState(false)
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
  const [hint, setHint] = React.useState(!resume)
  const [meshes, setMeshes] = React.useState<MeshState | null>(null)
  const [onlyOpen, setOnlyOpen] = React.useState(false)
  const [onlyMode, setOnlyMode] = React.useState<OnlyMode>(init?.onlyMode ?? "hide")
  const [fade, setFade] = React.useState(init?.fade ?? 0.7)
  const [showScan, setShowScan] = React.useState(true)
  const [opacity, setOpacity] = React.useState(1)
  const [surface, setSurface] = React.useState(SURFACE_DEFAULT)
  /** "Clear in front": mm cut away in front of each 3D camera (0 = off) */
  const [clear, setClear] = React.useState(0)
  /** Spread: 0 = together .. 1 = the structures slid apart */
  const [spread, setSpread] = React.useState(0)
  /** no tool on: the structure under the pointer, and the one clicked (its card) */
  const [partHover, setPartHover] = React.useState<{ x: number; y: number } & PartRef | null>(null)
  const [part, setPart] = React.useState<PartRef | null>(null)
  /** bumped when the engine moved the structures (measurements are redrawn on them) */
  const [partsTick, setPartsTick] = React.useState(0)
  React.useEffect(() => {
    const e = engineRef.current
    if (phase !== "ready" || !e) return
    return e.onPartsMoved(() => setPartsTick((t) => t + 1))
  }, [phase])
  const [slices3d, setSlices3d] = React.useState(false)
  const [showMeshes, setShowMeshes] = React.useState(true)
  const [winId, setWinId] = React.useState<string | null>(null)

  // measuring
  const [tool, setTool] = React.useState<Tool3D | null>(null)
  const [draft, setDraft] = React.useState<DraftPoint[]>([])
  const [hover, setHover] = React.useState<{ x: number; y: number; source: PickSource; fx?: number; fy?: number } | null>(null)
  const [measures, setMeasures] = React.useState<Measurement[]>([])
  const [measuresLoaded, setMeasuresLoaded] = React.useState(false)
  const [autoMsg, setAutoMsg] = React.useState<string | null>(null)
  /** measurements added to a report from this view (Grow again must not delete them) */
  const reported = React.useRef(new Set<number>())
  const [selected, setSelected] = React.useState<number | null>(null)
  const [grown, setGrown] = React.useState<Map<string, GrowMesh>>(() => new Map())
  const [grow, setGrow] = React.useState<{ seed: PickHit | null; tol: number; m: Measurement | null; busy: boolean; err: string | null } | null>(null)
  // saved views, captures
  const [panelOpen, setPanelOpen] = React.useState(false)
  const [views, setViews] = React.useState<SavedView[] | null>(null)
  const [viewsTick, setViewsTick] = React.useState(0)
  const [currentView, setCurrentView] = React.useState<CurrentView | null>(null)
  const [shot, setShot] = React.useState<{ cap: Capture; vp: number } | null>(null)
  const [shotOpts, setShotOpts] = React.useState({ overlays: true, hint: false })
  const [shooting, setShooting] = React.useState<number | null>(null)
  const [tagMarks, setTagMarks] = React.useState<Mark3D[]>([])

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

  // the hand-over (init: a saved view, something to frame, a picture for a report) is done
  const handedOver = React.useRef(!init?.view && !init?.frame && !init?.addToReport)
  // the latest settings, for snapshots taken from event handlers (a lost context, Save view)
  const latest = React.useRef<{ map: MapKind | null; fly: FlyState; cutSide: CutSide | null; flip: boolean; customClip: ClipPlane[] | null; onlyMode: OnlyMode; fade: number; showScan: boolean; opacity: number; surface: number; clear: number; spread: number; slices3d: boolean; showMeshes: boolean; winId: string | null; layout: LayoutKind; modes: ViewMode[] } | null>(null)
  React.useEffect(() => {
    latest.current = { map, fly, cutSide, flip, customClip, onlyMode, fade, showScan, opacity, surface, clear, spread, slices3d, showMeshes, winId, layout, modes }
  })
  const onLostRef = React.useRef(onLost)
  const studyRef = React.useRef<string | null>(null)
  React.useEffect(() => { onLostRef.current = onLost; studyRef.current = series?.study_uid ?? null })

  /** the view as it is now: every viewport's camera, the layout and the shared state */
  const snapshot = React.useCallback((): Snapshot | null => {
    const e = engineRef.current, l = latest.current
    if (!e || !l) return null
    return {
      layout: { v: 1, layout: l.layout, modes: l.modes, cameras: e.viewports.map((vp) => vp.getCameraLPS()) },
      state: {
        v: 1, map: l.map, showOnly: l.fly.showOnly, cutSide: l.cutSide, flip: l.flip, customClip: l.customClip,
        crosshair_lps: [...e.state.crosshair_lps] as Vec3, overlays: l.fly.overlays, onlyMode: l.onlyMode, fade: l.fade,
        showScan: l.showScan, opacity: l.opacity, surface: l.surface, clear: l.clear, spread: l.spread, slices3d: l.slices3d, showMeshes: l.showMeshes, win: l.winId,
      },
    }
  }, [])

  // ---- engine + scan: a new canvas per mount (a lost WebGL context can't be reused) --------------
  React.useEffect(() => {
    const host = hostRef.current
    if (!host || !haveSeries) return
    let alive = true
    const abort = new AbortController()
    const canvas = document.createElement("canvas")
    canvas.tabIndex = 0 // keys fly only while the view has focus (or the right button is held)
    canvas.style.touchAction = "none" // touch drags turn the view, not scroll or zoom the page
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
    if (lowRes) engine.capRenderScale(RENDER_SCALE_MIN)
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
    // the GPU dropped the context (driver reset, too many contexts, a GPU switch): the scan is no
    // longer on the GPU and its CPU copy is gone, so remount on a new canvas with these settings
    let lostTimer = 0
    const offLost = engine.onContextLost(() => {
      if (!alive || lostTimer) return
      console.warn("[fly] WebGL context lost: reloading the view")
      // (not yet applied: the saved view / frame / picture for a report, which the remount redoes)
      const snap = engine.volume && handedOver.current ? snapshot() : null
      setLost(true)
      lostTimer = window.setTimeout(() => onLostRef.current(snap, studyRef.current), 300)
    })
    ;(async () => {
      try {
        // NiiVue only parses the NIfTI here (header, affine, voxels); three.js draws it
        const p: PreparedVolume = await loadNifti(`${seriesUrl(uid)}/volume.nii.gz`, abort.signal, (img) => {
          if (alive) setPhase("preparing")
          return prepareVolume(img, engine.max3dTextureSize, isCT, budget)
        }, volKeep)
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
      clearTimeout(lostTimer)
      offState(); offFrame(); offLost()
      engineRef.current = null
      engine.dispose()
      canvas.remove()
    }
  }, [uid, haveSeries, isCT, snapshot, budget, lowRes, volKeep])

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
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine) return
    let alive = true
    tags3d(uid).then((list) => {
      if (!alive || engineRef.current !== engine) return
      const marks = marksFrom(list)
      engine.setTags(marks)
      setTagMarks(marks)
    }).catch(() => {})
    return () => { alive = false }
  }, [phase, uid, tagTick])
  const tagCount = tagMarks.length

  // ---- measurements: this series' ones with a 3D position, and grown volumes' meshes ---------------
  const measureTick = mv.measureTick
  const studyUid = series?.study_uid
  React.useEffect(() => {
    if (phase !== "ready" || !studyUid) return
    let alive = true
    listMeasurements(studyUid).then((l) => { if (alive) { setMeasures(l.filter((m) => drawable(m, uid))); setMeasuresLoaded(true) } }).catch(() => {})
    return () => { alive = false }
  }, [phase, studyUid, uid, measureTick])
  const growKey = (m: Measurement) => `${m.id}@${m.updated_at}`
  React.useEffect(() => {
    const want = measures.filter((m) => m.kind === "volume_grow" && !grown.has(growKey(m)))
    if (!want.length) return
    const keep = new Set(measures.map(growKey))
    let alive = true
    const abort = new AbortController()
    for (const m of want) {
      const t0 = performance.now()
      fetchGrowMesh(m, abort.signal).then((g) => {
        if (!alive) return
        console.info(`[fly] grown volume ${m.id}: ${g.idx.length / 3} triangles in ${Math.round(performance.now() - t0)} ms`)
        // (meshes of measurements no longer listed, e.g. replaced by Grow again, are dropped)
        setGrown((x) => new Map([...x].filter(([k]) => keep.has(k))).set(growKey(m), g))
      }).catch((e) => { if (alive && !abort.signal.aborted) console.warn(`[fly] grown volume ${m.id}: ${(e as Error).message}`) })
    }
    return () => { alive = false; abort.abort() }
  }, [measures, grown])
  // Spread: which structure each saved point lies on (looked up once per point and layer: the
  // nearest-surface search reads every vertex near it), so it can be drawn where that structure is
  const partCache = React.useRef<{ layer: MeshLayer | null; parts: Map<string, number | null> }>({ layer: null, parts: new Map() })
  const partOf = React.useCallback((key: string, find: (l: MeshLayer) => number | null): number | null => {
    const l = engineRef.current?.meshes ?? null
    if (!l) return null
    const c = partCache.current
    if (c.layer !== l) { c.layer = l; c.parts = new Map() }
    if (!c.parts.has(key)) c.parts.set(key, find(l))
    return c.parts.get(key) ?? null
  }, [])
  /**
   * How far a grown volume is moved while spread: with the structure it sits in, plus pulled out
   * of it (away from that structure's centre, by half its size at full Spread), so a tumour
   * inside a lobe comes out where it can be seen. Zero when together.
   */
  const grownShift = React.useCallback((m: Measurement): THREE.Vector3 => {
    const e = engineRef.current, l = e?.meshes
    const out = new THREE.Vector3()
    if (!e || !l || !spread) return out
    const key = growKey(m)
    const pts = probePoints(m)
    if (!pts[0]) return out
    const host = partOf(key, (x) => x.containingPart(pts[0]) ?? x.nearestPart(pts))
    out.copy(l.offset(host))
    const gm = grown.get(key)
    const c = gm ? new THREE.Box3().setFromArray(gm.pos).getCenter(new THREE.Vector3()) : pts[0].clone()
    const hb = host != null ? l.meshes.get(host)?.geometry.boundingBox ?? null : null
    const box = hb ?? e.bounds()
    const dir = c.clone().sub(box.getCenter(new THREE.Vector3()))
    if (dir.lengthSq() < 1) dir.copy(c).sub(e.bounds().getCenter(new THREE.Vector3()))
    if (dir.lengthSq() < 1) dir.set(0, 0, 1)
    return out.addScaledVector(dir.normalize(), (box.getSize(new THREE.Vector3()).length() / 2) * spread)
  }, [spread, partOf, grown])
  /** the grown volume whose surface true point `p` lies on (within ON_GROWN_MM), or null */
  const grownCache = React.useRef<{ grown: Map<string, GrowMesh> | null; at: Map<string, Measurement | null> }>({ grown: null, at: new Map() })
  const onGrown = React.useCallback((key: string, p: THREE.Vector3): Measurement | null => {
    const c = grownCache.current
    if (c.grown !== grown) { c.grown = grown; c.at = new Map() }
    if (!c.at.has(key)) {
      let best: { m: Measurement; d: number } | null = null
      for (const m of measures) {
        const g = m.kind === "volume_grow" ? grown.get(growKey(m)) : undefined
        if (!g) continue
        let d2 = Infinity
        for (let k = 0; k < g.pos.length; k += 3) {
          const dx = g.pos[k] - p.x, dy = g.pos[k + 1] - p.y, dz = g.pos[k + 2] - p.z
          d2 = Math.min(d2, dx * dx + dy * dy + dz * dz)
        }
        if (d2 <= ON_GROWN_MM * ON_GROWN_MM && (!best || d2 < best.d)) best = { m, d: d2 }
      }
      c.at.set(key, best?.m ?? null)
    }
    return c.at.get(key) ?? null
  }, [grown, measures])
  /** where a true point is drawn now: on the grown volume or structure it was picked on */
  const shownOf = React.useCallback((p: THREE.Vector3, on: { part?: number; grown?: number }) => {
    const l = engineRef.current?.meshes
    if (on.grown != null) { const m = measures.find((x) => x.id === on.grown); return m ? p.clone().add(grownShift(m)) : p.clone() }
    return l ? l.toShown(p, on.part) : p.clone()
  }, [measures, grownShift])
  /** where measurement `m`'s points are drawn while spread (undefined = together: where saved) */
  const placeFor = React.useCallback((m: Measurement): PlacePoint | undefined => {
    const l = engineRef.current?.meshes
    if (!l || !spread) return undefined
    const key = growKey(m)
    if (m.kind === "volume_grow") { const d = grownShift(m); return (p) => p.clone().add(d) }
    const at = (p: THREE.Vector3, k: string, find: () => number | null) => {
      const g = onGrown(k, p) // measured on a grown volume's surface: drawn on it, wherever it went
      return g ? p.clone().add(grownShift(g)) : l.toShown(p, partOf(k, find))
    }
    if (m.kind === "ruler" || m.kind === "diameters" || m.kind === "angle") {
      // each end on its own structure (a ruler between two structures spans the gap)
      return (p, k) => at(p, `${key}#${k}`, () => l.nearestPart([p]))
    }
    // the whole drawing moves with one structure: the one it lies on
    const pts = probePoints(m)
    if (!pts[0]) return undefined
    const d = at(pts[0], key, () => l.nearestPart(pts)).sub(pts[0])
    return (p) => p.clone().add(d)
  }, [spread, partOf, grownShift, onGrown])
  /** a measurement's frame box where it is drawn now */
  const measureBoxShown = React.useCallback((m: Measurement) => {
    const b = measureBox(m, grown.get(growKey(m)))
    const place = placeFor(m)
    if (!place || b.isEmpty()) return b
    const c = b.getCenter(new THREE.Vector3())
    const first = probePoints(m)[0] ?? c
    return b.translate(place(first.clone(), 0).sub(first))
  }, [grown, placeFor])
  // draw them (rebuilt when the list, a mesh, the selection or the Spread changes)
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine) return
    const s = engine.bounds().getSize(new THREE.Vector3())
    const scale = Math.max(s.x, s.y, s.z)
    const g = new THREE.Group()
    g.name = "saved measurements"
    for (const m of measures) {
      // while spread the gaps on screen aren't real: the number is (measured on the true anatomy)
      const text = shortValueLine(m) + (spread ? " · true size" : "")
      g.add(measureObject(m, scale, text, m.id === selected, grown.get(growKey(m)), placeFor(m)))
    }
    engine.measures.add(g)
    engine.render()
    return () => { disposeMeasureGroup(g); engine.render() }
  }, [phase, measures, grown, selected, spread, placeFor, partsTick])
  // the half-placed one
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine || !tool || !draft.length) return
    const s = engine.bounds().getSize(new THREE.Vector3())
    const pts = draft.map((d) => d.point_ras)
    // (measured in true positions; each point drawn on its structure, wherever Spread put it)
    const shown = (tool === "diameters" ? squareDiameters(pts, planeOf(draft)).pts : pts).map((p, k) => shownOf(p, draft[k] ?? {}))
    const g = draftObject(tool, shown, Math.max(s.x, s.y, s.z))
    engine.measures.add(g)
    engine.render()
    return () => { disposeMeasureGroup(g); engine.render() }
  }, [phase, tool, draft, partsTick, shownOf])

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
  const winWidth = (() => {
    const w = CT_WINDOWS.find((x) => x.id === win)
    if (isCT && w) return w.w
    return volInfo ? Math.max(1e-6, volInfo.auto.max - volInfo.auto.min) : 1
  })()
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine || !volInfo) return
    const w = CT_WINDOWS.find((x) => x.id === win)
    if (isCT && w) engine.setWindow(w.c, w.w)
    else engine.setWindow((volInfo.auto.min + volInfo.auto.max) / 2, Math.max(1e-6, volInfo.auto.max - volInfo.auto.min))
  }, [phase, win, isCT, volInfo])
  React.useEffect(() => { engineRef.current?.setVolumeOpacity(opacity) }, [opacity, phase])
  React.useEffect(() => { engineRef.current?.setVolumeSurface(surface) }, [surface, phase])
  React.useEffect(() => { engineRef.current?.setNearCut(clear) }, [clear, phase])
  React.useEffect(() => { engineRef.current?.setSpread(spread) }, [spread, phase, meshNow?.status])
  React.useEffect(() => { engineRef.current?.setShowVolume(showScan) }, [showScan, phase])
  React.useEffect(() => { engineRef.current?.setShowSlices(slices3d) }, [slices3d, phase])
  React.useEffect(() => { engineRef.current?.setShowMeshes(showMeshes) }, [showMeshes, phase])

  // ---- viewports + controls ------------------------------------------------------------------------
  // what F frames: the selected measurement (else the controls' default)
  const frameRef = React.useRef<() => THREE.Box3 | null>(() => null)
  React.useEffect(() => {
    const m = measures.find((x) => x.id === selected)
    frameRef.current = () => (m ? measureBoxShown(m) : null)
  }, [measures, selected, measureBoxShown])
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine) return
    engine.setLayout(layout)
    engine.viewports.forEach((v, i) => v.setMode(modes[i] ?? "free"))
    const ctl = engine.viewports.map((v) => attachFlyControls(v, engine.canvas, {
      onSpeed: setSpeed,
      frame: () => frameRef.current(),
      pick: (x, y) => pick(v, x, y)?.shown_ras ?? null,
    }))
    return () => { for (const c of ctl) c.dispose() }
  }, [phase, layout, modes])

  // restoring a view: the layout / modes go through React state first; then (here, once the
  // engine has those viewports) the crosshair and every camera
  const pending = React.useRef<{ cams: (CameraLPS | null)[]; crosshair: Vec3 | null; animate: boolean; done: () => void } | null>(null)
  const [restoreTick, setRestoreTick] = React.useState(0)
  React.useEffect(() => {
    const engine = engineRef.current, p = pending.current
    if (phase !== "ready" || !engine || !p || engine.viewports.length !== modes.length) return
    pending.current = null
    if (p.crosshair) engine.changeState({ crosshair_lps: p.crosshair })
    engine.viewports.forEach((vp, i) => { const c = p.cams[i]; if (c) vp.setCameraLPS(c, p.animate) })
    engine.render()
    p.done()
  }, [phase, layout, modes, restoreTick])

  /** apply a saved layout + state; `main` replaces the main 3D camera (a view mapped onto this
   * date), `shift` moves everything else by the same amount (LPS mm) */
  const restore = React.useCallback((lay: ReturnType<typeof cleanLayout>, st: Partial<ViewState> | null, main: ViewCamera | null, o: { animate: boolean; shift?: Vec3 }) => {
    const d: Vec3 = o.shift ?? [0, 0, 0]
    const nextLayout = lay && isLayoutKind(lay.layout) ? lay.layout : latest.current?.layout ?? "1"
    const nextModes = lay && Array.isArray(lay.modes) && lay.modes.length === layoutRects(nextLayout, 1, 1).length ? lay.modes : modesFor(nextLayout)
    const cams: (CameraLPS | null)[] = (lay?.cameras ?? []).map((c) => (c ? { ...c, position_lps: addV(c.position_lps, d), target_lps: addV(c.target_lps, d) } : null))
    const mainIdx = Math.max(0, nextModes.indexOf("free"))
    if (main) cams[mainIdx] = { ...main, mode: "free" }
    setLayout(nextLayout); setModes(nextModes)
    if (st) {
      if (st.map !== undefined) setMapPick(st.map)
      setFly((f) => ({ ...f, showOnly: st.showOnly ?? null, overlays: st.overlays ?? f.overlays }))
      setCutSide(st.cutSide ?? null); setFlip(!!st.flip)
      setCustomClip(st.customClip?.length ? st.customClip.map((c) => ({ normal_lps: c.normal_lps, offset_mm: c.offset_mm + c.normal_lps[0] * d[0] + c.normal_lps[1] * d[1] + c.normal_lps[2] * d[2] })) : null)
      if (st.onlyMode) setOnlyMode(st.onlyMode)
      if (typeof st.fade === "number") setFade(st.fade)
      setShowScan(st.showScan !== false)
      if (typeof st.opacity === "number") setOpacity(st.opacity)
      if (typeof st.surface === "number") setSurface(st.surface)
      setClear(typeof st.clear === "number" ? st.clear : 0)
      setSpread(typeof st.spread === "number" ? THREE.MathUtils.clamp(st.spread, 0, 1) : 0)
      setSlices3d(!!st.slices3d); setShowMeshes(st.showMeshes !== false)
      setWinId(st.win ?? null)
    }
    return new Promise<void>((done) => {
      pending.current = { cams, crosshair: st?.crosshair_lps ? addV(st.crosshair_lps, d) : null, animate: o.animate, done }
      setRestoreTick((t) => t + 1)
    })
  }, [])

  /** open a saved view (this series, or mapped onto it from another date) */
  const openView = React.useCallback(async (v: SavedView, animate: boolean) => {
    const lay = cleanLayout(v.layout), st = cleanState(v.state)
    if (v.series_uid === uid) {
      setCurrentView({ id: v.id, name: v.name, approx: false })
      return restore(lay, st, v.camera, { animate })
    }
    const m = await mappedView(v.id, uid)
    const shift: Vec3 = v.camera ? [0, 1, 2].map((k) => m.camera.target_lps[k] - v.camera!.target_lps[k]) as Vec3 : [0, 0, 0]
    const from = fmtDate(mv.studies.find((s) => s.study_uid === v.study_uid)?.study_date)
    setCurrentView({ id: v.id, name: v.name, approx: true, from })
    return restore(lay, st, m.camera, { animate, shift })
  }, [uid, restore, mv.studies])

  // "Add to report" from outside Fly (decision 2): once the view / measurement is in place and the
  // surfaces have loaded, a 1x picture with overlays, the item with it, then back where they were
  const meshReady = React.useRef(false)
  React.useEffect(() => { meshReady.current = !map || meshNow?.status === "ready" || meshNow?.status === "error" })
  const openReport = mv.openReport
  const autoAdd = React.useCallback(async (item: { kind: "view"; view_id: number } | { kind: "measurement"; measurement_id: number }) => {
    const task = init?.addToReport
    if (!task) return
    setAutoMsg("Taking a picture for the report…")
    try {
      for (let k = 0; k < 100 && !meshReady.current; k++) await new Promise((r) => setTimeout(r, 300))
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(null))))
      const e = engineRef.current
      if (!e) throw new Error("the view closed")
      const i = Math.max(0, e.viewports.findIndex((v) => v.mode === "free"))
      const blob = await e.captureViewport(i, 1, { overlays: true })
      const cap = await uploadCapture(blob, { series_uid: uid, ...(item.kind === "view" ? { view_id: item.view_id } : { measurement_id: item.measurement_id }) })
      const msg = await addWithPicture(task.reportId, item, cap)
      if (item.kind === "measurement") reported.current.add(item.measurement_id)
      handedOver.current = true
      toast.success(msg || "Added to the report, with a picture from the 3D view", { action: { label: "Open report", onClick: () => openReport(task.reportId) } })
      task.back?.()
    } catch (err) {
      handedOver.current = true
      toast.error(`Couldn't add it with a picture: ${(err as Error).message}`)
    } finally { setAutoMsg(null) }
  }, [init, uid, openReport])

  // what was handed over: a saved view, a lost context's settings, or something to frame
  const started = React.useRef(false)
  React.useEffect(() => {
    if (phase !== "ready" || started.current) return
    started.current = true
    if (resume) { restore(resume.layout, resume.state, null, { animate: false }); return }
    if (init?.view) {
      const vid = init.view.id
      getView(vid).then((v) => openView(v, false)).then(() => {
        if (init.addToReport) autoAdd({ kind: "view", view_id: vid })
        else handedOver.current = true
      }).catch((e) => { handedOver.current = true; toast.error(`Couldn't open the saved view: ${(e as Error).message}`) })
    }
  }, [phase, resume, init, restore, openView, autoAdd])
  // a measurement / tag to frame, once it has loaded
  const framed = React.useRef(false)
  React.useEffect(() => {
    const engine = engineRef.current, f = init?.frame
    if (phase !== "ready" || !engine || !f || framed.current) return
    // the surfaces first (what is around it is chosen from them)
    if (map && meshNow?.status !== "ready" && meshNow?.status !== "error") return
    let box: THREE.Box3 | null = null
    let normal: THREE.Vector3 | null = null
    let probes: THREE.Vector3[] = []
    if (f.kind === "measurement") {
      const m = measures.find((x) => x.id === f.id)
      if (!m) return
      box = measureBox(m, grown.get(growKey(m)))
      if (m.kind === "volume_grow" && !grown.has(growKey(m))) return // wait for its mesh
      if (m.plane_normal) normal = lpsToRas(m.plane_normal)
      probes = probePoints(m)
      setSelected(m.id)
    } else {
      const t = tagMarks.find((x) => x.id === f.id)
      if (!t) return
      box = new THREE.Box3().setFromPoints([t.point, ...(t.outline ?? [])].map((p) => new THREE.Vector3(p[0], p[1], p[2])))
      box.expandByScalar(Math.max(15, box.getSize(new THREE.Vector3()).length() * 0.3))
    }
    framed.current = true
    const vp = engine.viewports.find((v) => v.mode === "free") ?? engine.viewports[0]
    const c = box.getCenter(new THREE.Vector3())
    if (vp.mode === "free" && normal && normal.lengthSq() > 1e-9) {
      // face its plane (a diameters' or angle's), from the side the camera is on
      const n = normal.clone().normalize()
      if (n.dot(vp.persp.position.clone().sub(c)) < 0) n.negate()
      const up = Math.abs(n.z) > 0.95 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1)
      vp.place(c.clone().addScaledVector(n, 100), c, up)
    }
    vp.frame(box, false)
    // what is measured or tagged usually lies inside a structure (a ventricle inside the brain):
    // show only the structure it was measured on (or the tag sits on); with none, cut away the
    // half between the camera and it, through its centre. So the view and the picture show it, not the outside
    // of the brain ("Show only → All" / "No cut" undo it)
    if (vp.mode === "free") {
      const on = engine.meshes ? engine.meshes.nearestPart(probes.length ? probes : [c]) : null
      if (on != null) setFly((s) => ({ ...s, showOnly: [on] }))
      else {
        const n = rasToLps(vp.persp.position.clone().sub(c).normalize())
        const cl = rasToLps(c)
        setCutSide(null)
        setCustomClip([{ normal_lps: n, offset_mm: n[0] * cl[0] + n[1] * cl[1] + n[2] * cl[2] }])
      }
    }
    if (f.kind === "measurement" && init?.addToReport) autoAdd({ kind: "measurement", measurement_id: f.id })
    else handedOver.current = true
  }, [phase, init, measures, tagMarks, grown, autoAdd, map, meshNow?.status])
  // asked to frame something that isn't on this scan's list (another series, deleted)
  React.useEffect(() => {
    const f = init?.frame
    if (!f || framed.current || !measuresLoaded || f.kind !== "measurement" || measures.some((x) => x.id === f.id)) return
    framed.current = true
    handedOver.current = true
    toast.message("That measurement isn't on this scan in 3D, so Fly opened without framing it")
  }, [init, measures, measuresLoaded])

  const chooseLayout = (l: LayoutKind) => { setLayout(l); setModes(modesFor(l)) }
  const chooseMode = (i: number, m: ViewMode) => setModes((ms) => ms.map((x, k) => (k === i ? m : x)))
  const chooseMap = (m: MapKind) => { if (m === map) return; setMapPick(m); setFly((f) => ({ ...f, showOnly: null })) }
  const chooseCut = (c: CutSide | null) => { setCustomClip(null); setCutSide(c); if (!c) setFlip(false) }

  // ---- measuring: clicks, the hover marker, keys -----------------------------------------------------
  const chooseTool = (t: Tool3D | null) => { setTool(t); setDraft([]); setHover(null); if (t !== "volume_grow") setGrow(null) }
  const draftRef = React.useRef<DraftPoint[]>([])
  const shownOfRef = React.useRef(shownOf)
  React.useEffect(() => { shownOfRef.current = shownOf })
  React.useEffect(() => { draftRef.current = draft })
  const growRef = React.useRef(grow)
  React.useEffect(() => { growRef.current = grow })
  const tolDefault = Math.round(winWidth * 0.12 * 100) / 100

  const bumpMeasures = mv.bumpMeasures
  const finish = React.useCallback(async (t: Tool3D, hits: DraftPoint[]) => {
    if (!series) return
    // diameters and angles lie in one plane, sent with them (plane_normal_ras)
    let pts = hits.map((h) => h.point_ras)
    let normal: THREE.Vector3 | null = null
    if (t === "diameters") {
      normal = planeOf(hits)
      const sq = squareDiameters(pts, normal)
      if (!sq.crosses) {
        setDraft(hits.slice(0, 2))
        toast.error("The short axis has to cross the long one — click on both sides of it")
        return
      }
      pts = sq.pts
    } else if (t === "angle") normal = anglePlane(pts)
    try {
      const m = await createMeasurement3D({
        series_uid: series.series_uid, kind: t, points_ras: pts.map((p) => [p.x, p.y, p.z]),
        ...(normal ? { plane_normal_ras: [normal.x, normal.y, normal.z] } : {}),
        surface_pick: hits.some((h) => h.source === "volume"),
      })
      setDraft([])
      setSelected(m.id)
      bumpMeasures()
      toast.success(`${TOOL3D_NAME[t]}: ${valueLine(m)}`)
    } catch (e) {
      setDraft([])
      toast.error((e as Error).message)
    }
  }, [series, bumpMeasures])

  const runGrow = React.useCallback(async (seed: PickHit, tol: number, replace: Measurement | null) => {
    if (!series) return
    setGrow({ seed, tol, m: replace, busy: true, err: null })
    try {
      const m = await createMeasurement3D({
        series_uid: series.series_uid, kind: "volume_grow", points_ras: [[seed.point_ras.x, seed.point_ras.y, seed.point_ras.z]],
        tolerance: tol, surface_pick: seed.source === "volume",
      })
      // the previous try goes, unless it was put in a report meanwhile (that row stays)
      if (replace && !reported.current.has(replace.id)) await deleteMeasurement(replace.id).catch(() => {})
      const before = replace?.values?.volume_ml, now = m.values?.volume_ml
      const leak = before && now && now > before * 1.6
        ? `From ${before < 1 ? before.toFixed(2) : before.toFixed(1)} to ${now < 1 ? now.toFixed(2) : now.toFixed(1)} mL: the region may have leaked into a neighbouring structure — check the surface, or lower the tolerance`
        : null
      setGrow({ seed, tol, m, busy: false, err: leak })
      setSelected(m.id)
      bumpMeasures()
    } catch (e) {
      setGrow({ seed, tol, m: replace, busy: false, err: (e as Error).message })
    }
  }, [series, bumpMeasures])

  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine || !tool) return
    const canvas = engine.canvas
    const local = (e: { clientX: number; clientY: number }) => { const b = canvas.getBoundingClientRect(); return { x: e.clientX - b.left, y: e.clientY - b.top } }
    // a left click places a point (not Alt: that orbits); runs before the camera controls. A
    // touch goes on to the controls (a drag turns the view) and places its point on a tap
    const place = (x: number, y: number) => {
      const vp = engine.viewportAt(x, y)
      if (!vp) return
      const hit = pick(vp, x, y)
      if (!hit) { toast.message("Nothing there to measure on — point at a structure, a slice or the scan"); return }
      setHover(null)
      if (tool === "volume_grow") {
        // a structure's or the scan's surface is the boundary itself: start the region a little
        // inside it (along the view ray), so the seed's neighbourhood is the spot, not its edge
        let seed = hit
        if (hit.source !== "plane") {
          const ax = [0, 1, 2] as const
          const step = Math.min(2, Math.max(1, ...ax.map((a) => engine.sliceStep(a))) * 1.5)
          seed = { ...hit, point_ras: hit.point_ras.clone().addScaledVector(vp.ray(x, y).ray.direction, step) }
        }
        const g = growRef.current
        runGrow(seed, g?.tol ?? tolDefault, null)
        return
      }
      vp.camera.updateMatrixWorld()
      const next = [...draftRef.current, { ...hit, view: vp.ray(x, y).ray.direction.clone(), up: new THREE.Vector3(0, 1, 0).transformDirection(vp.camera.matrixWorld) }]
      if (next.length >= TOOL3D_POINTS[tool]) finish(tool, next)
      else setDraft(next)
    }
    const taps = tapTracker(local, place)
    const onDown = (e: PointerEvent) => {
      if (e.pointerType === "touch") { taps.down(e); return }
      if (e.button !== 0 || e.altKey) return
      const { x, y } = local(e)
      if (!engine.viewportAt(x, y)) return
      e.stopImmediatePropagation()
      e.preventDefault()
      canvas.focus({ preventScroll: true })
      place(x, y)
    }
    const onUp = (e: PointerEvent) => { if (e.pointerType === "touch") taps.up(e) }
    const onCancel = (e: PointerEvent) => taps.cancel(e)
    // the hover marker: at most ~10 picks a second, only after the pointer moved, GPU picking
    let last = 0, lx = -99, ly = -99, timer = 0
    const run = (x: number, y: number) => {
      last = performance.now()
      const vp = engine.viewportAt(x, y)
      const hit = vp ? pick(vp, x, y, { fast: true }) : null
      if (!vp || !hit) { setHover(null); return }
      const at = project(vp, hit.shown_ras) ?? { x, y }
      const d = draftRef.current
      const lastPt = d[d.length - 1]
      // the line the next click draws: from the last point (not across the diameters' two axes)
      const from = lastPt && tool !== "volume_grow" && !(tool === "diameters" && d.length === 2)
        ? project(vp, shownOfRef.current(lastPt.point_ras, lastPt)) : null
      setHover({ x: at.x, y: at.y, source: hit.source, fx: from?.x, fy: from?.y })
    }
    const onMove = (e: PointerEvent) => {
      if (e.buttons || e.pointerType === "touch") { setHover(null); return }
      const { x, y } = local(e)
      if (Math.abs(x - lx) < 2 && Math.abs(y - ly) < 2) return
      lx = x; ly = y
      clearTimeout(timer)
      const wait = 100 - (performance.now() - last)
      if (wait <= 0) run(x, y)
      else timer = window.setTimeout(() => run(lx, ly), wait)
    }
    const onLeave = () => { clearTimeout(timer); setHover(null) }
    const onWheel = () => setHover(null)
    canvas.addEventListener("pointerdown", onDown, true)
    canvas.addEventListener("pointerup", onUp)
    canvas.addEventListener("pointercancel", onCancel)
    canvas.addEventListener("pointermove", onMove)
    canvas.addEventListener("pointerleave", onLeave)
    canvas.addEventListener("wheel", onWheel, { passive: true })
    return () => {
      clearTimeout(timer)
      canvas.removeEventListener("pointerdown", onDown, true)
      canvas.removeEventListener("pointerup", onUp)
      canvas.removeEventListener("pointercancel", onCancel)
      canvas.removeEventListener("pointermove", onMove)
      canvas.removeEventListener("pointerleave", onLeave)
      canvas.removeEventListener("wheel", onWheel)
    }
  }, [phase, tool, finish, runGrow, tolDefault])

  // no tool on: pointing at a structure names it (with its volume); a click (not a drag) opens
  // its card. GPU picks, at most ~10 a second
  React.useEffect(() => {
    const engine = engineRef.current
    if (phase !== "ready" || !engine || tool) return
    const canvas = engine.canvas
    const local = (e: { clientX: number; clientY: number }) => { const b = canvas.getBoundingClientRect(); return { x: e.clientX - b.left, y: e.clientY - b.top } }
    const at = (x: number, y: number): PartRef | null => {
      const vp = engine.viewportAt(x, y)
      if (!vp || vp.mode !== "free") return null
      const g = engine.raycastGrown(vp, x, y) // (drawn over everything: seen first)
      if (g) return { kind: "grown", id: g.id }
      const h = engine.meshPickAt(vp, x, y)
      return h ? { kind: "structure", id: h.id } : null
    }
    let last = 0, lx = -99, ly = -99, timer = 0
    let press: { x: number; y: number } | null = null
    const run = (x: number, y: number) => {
      last = performance.now()
      const h = at(x, y)
      setPartHover(h ? { x, y, ...h } : null)
    }
    const onMove = (e: PointerEvent) => {
      if (e.buttons || e.pointerType === "touch") { setPartHover(null); return }
      const { x, y } = local(e)
      if (Math.abs(x - lx) < 2 && Math.abs(y - ly) < 2) return
      lx = x; ly = y
      clearTimeout(timer)
      const wait = 100 - (performance.now() - last)
      if (wait <= 0) run(x, y)
      else timer = window.setTimeout(() => run(lx, ly), wait)
    }
    const taps = tapTracker(local, (x, y) => { setPartHover(null); setPart(at(x, y)) })
    const onDown = (e: PointerEvent) => {
      if (e.pointerType === "touch") { press = null; taps.down(e); return }
      press = e.button === 0 && !e.altKey ? local(e) : null
    }
    const onCancel = (e: PointerEvent) => taps.cancel(e)
    const onUp = (e: PointerEvent) => {
      if (e.pointerType === "touch") { taps.up(e); return }
      const p = press
      press = null
      if (!p || e.button !== 0) return
      const { x, y } = local(e)
      if (Math.hypot(x - p.x, y - p.y) > 5) return
      const h = at(x, y)
      setPartHover(null)
      setPart(h)
    }
    const onLeave = () => { clearTimeout(timer); setPartHover(null) }
    canvas.addEventListener("pointermove", onMove)
    canvas.addEventListener("pointerdown", onDown)
    canvas.addEventListener("pointerup", onUp)
    canvas.addEventListener("pointercancel", onCancel)
    canvas.addEventListener("pointerleave", onLeave)
    canvas.addEventListener("wheel", onLeave, { passive: true })
    return () => {
      clearTimeout(timer)
      setPartHover(null)
      canvas.removeEventListener("pointercancel", onCancel)
      canvas.removeEventListener("pointermove", onMove)
      canvas.removeEventListener("pointerdown", onDown)
      canvas.removeEventListener("pointerup", onUp)
      canvas.removeEventListener("pointerleave", onLeave)
      canvas.removeEventListener("wheel", onLeave)
    }
  }, [phase, tool])

  // "?" shows / hides the controls hint; Esc stops measuring, Backspace takes the last point back
  // (never while typing)
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (isEditableTarget(e.target) || e.ctrlKey || e.metaKey || e.altKey) return
      if (e.key === "?") { e.preventDefault(); setHint((h) => !h) }
      else if (e.key === "Escape" && (tool || draft.length)) { e.preventDefault(); if (draft.length) setDraft([]); else { setTool(null); setGrow(null) } setHover(null) }
      else if (e.key === "Backspace" && draft.length) { e.preventDefault(); setDraft((d) => d.slice(0, -1)) }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [tool, draft.length])

  // ---- saved views ---------------------------------------------------------------------------------
  React.useEffect(() => {
    if (phase !== "ready") return
    let alive = true
    listViews({ series_uid: uid }).then((v) => alive && setViews(v)).catch(() => alive && setViews([]))
    return () => { alive = false }
  }, [phase, uid, viewsTick])

  const mainCamera = (s: Snapshot): ViewCamera => {
    const i = Math.max(0, s.layout.modes.indexOf("free"))
    const c = s.layout.cameras[i] ?? s.layout.cameras[0]
    return { position_lps: c.position_lps, target_lps: c.target_lps, up_lps: c.up_lps, fov_deg: c.fov_deg >= 1 && c.fov_deg <= 179 ? c.fov_deg : 50 }
  }
  const saveCurrent = async (name: string) => {
    const s = snapshot()
    if (!s) return
    const v = await saveView({ series_uid: uid, name, camera: mainCamera(s), layout: s.layout, state: s.state })
    setCurrentView({ id: v.id, name: v.name, approx: false })
    setViewsTick((t) => t + 1)
    toast.success(`Saved “${v.name}”`)
  }
  const renameView = async (v: SavedView, name: string) => {
    await updateView(v.id, { name })
    setViewsTick((t) => t + 1)
    setCurrentView((c) => (c?.id === v.id ? { ...c, name } : c))
  }
  const removeView = async (v: SavedView) => {
    if (!confirm(`Delete the saved view “${v.name}”? Reports that include it will say it was deleted.`)) return
    try { await deleteView(v.id); setViewsTick((t) => t + 1); setCurrentView((c) => (c?.id === v.id ? null : c)) }
    catch (e) { toast.error((e as Error).message) }
  }
  const openOn = (v: SavedView, t: ViewTarget) => mv.openFly(t.series_uid, { view: { id: v.id, mapped: true } })

  // ---- captures --------------------------------------------------------------------------------------
  const takePicture = async (i: number, scale: 1 | 2, link: { view_id?: number; measurement_id?: number } = {}, opts = shotOpts) => {
    const engine = engineRef.current
    if (!engine) throw new Error("the view isn't ready")
    const blob = await engine.captureViewport(i, scale, { overlays: opts.overlays, hint: opts.hint ? HINT_LINES : undefined })
    return uploadCapture(blob, { series_uid: uid, ...link, approximate: !!currentView?.approx && link.view_id === currentView.id })
  }
  const shoot = async (i: number, scale: 1 | 2) => {
    setShooting(i)
    try {
      const cap = await takePicture(i, scale, currentView ? { view_id: currentView.id } : {})
      setShot({ cap, vp: i })
    } catch (e) { toast.error(`The picture couldn't be saved: ${(e as Error).message}`) } finally { setShooting(null) }
  }
  const mainViewport = () => {
    const e = engineRef.current
    if (!e) return 0
    const i = e.viewports.findIndex((v) => v.mode === "free")
    return i >= 0 ? i : 0
  }
  /** a picture of a saved view (Add to report): open it, then capture its main 3D viewport */
  const captureView = async (v: SavedView) => {
    await openView(v, false)
    await new Promise((r) => requestAnimationFrame(() => r(null)))
    return takePicture(mainViewport(), 1, { view_id: v.id }, { overlays: true, hint: false })
  }
  /** a picture of a measurement made in 3D (one on a 2D image prints that image instead) */
  const captureMeasure = async (m: Measurement): Promise<Capture | null> => {
    const e = engineRef.current
    if (!e || m.sop_instance_uid) return null
    setSelected(m.id)
    const i = mainViewport()
    const vp = e.viewports[i]
    const box = measureBoxShown(m)
    const c = box.getCenter(new THREE.Vector3())
    if (!project(vp, c)) vp.frame(box, false) // not in view: frame it first
    reported.current.add(m.id) // (it is going into a report: Grow again keeps it)
    await new Promise((r) => requestAnimationFrame(() => r(null)))
    return takePicture(i, 1, { measurement_id: m.id }, { overlays: true, hint: false })
  }
  const removeMeasure = async (m: Measurement) => {
    if (!confirm(`Delete this measurement (${valueLine(m)})? Reports that include it will say it was deleted.`)) return
    try { await deleteMeasurement(m.id); if (selected === m.id) setSelected(null); mv.bumpMeasures() }
    catch (e) { toast.error((e as Error).message) }
  }
  const selectMeasure = (m: Measurement) => {
    setSelected(m.id)
    const e = engineRef.current
    if (!e) return
    const vp = e.viewports[e.activeIndex >= 0 && e.viewports[e.activeIndex].mode === "free" ? e.activeIndex : mainViewport()]
    vp.frame(measureBoxShown(m), true)
  }

  /** frame one structure where it is drawn: in a second 3D viewport when one is open (the
   * overview stays), else the main one */
  const closeUp = (id: number) => {
    setPartHover(null)
    const e = engineRef.current
    const l = e?.meshes
    if (!e || !l) return
    const box = l.bounds([id])
    if (box.isEmpty()) return
    setPartHover(null)
    const free = e.viewports.map((v, i) => (v.mode === "free" ? i : -1)).filter((i) => i >= 0)
    const main = mainViewport()
    const i = free.find((k) => k !== main) ?? (free.length ? free[0] : 0)
    e.viewports[i].frame(box, true)
  }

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

  const ready = phase === "ready" && !lost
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
  const resetMsg = lost || (recovered && phase !== "ready" && phase !== "error")
  const tolMax = Math.max(tolDefault * 4, 1)
  const tolStep = tolMax > 50 ? 1 : tolMax > 5 ? 0.1 : 0.01
  const growMeasure = grow?.m ? measures.find((m) => m.id === grow.m!.id) ?? grow.m : null
  const partInfo = part?.kind === "structure" ? list.find((x) => x.id === part.id) : undefined
  const partGrown = part?.kind === "grown" ? measures.find((m) => m.id === part.id) : undefined
  const hoverText = (() => {
    if (!partHover) return null
    if (partHover.kind === "grown") { const m = measures.find((x) => x.id === partHover.id); return m ? { name: measureName(m), extra: m.text } : null }
    const st = list.find((x) => x.id === partHover.id)
    return st ? { name: st.name, extra: st.ml != null ? mlText(st.ml) : "" } : null
  })()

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
          {customClip && <span className="text-[11px] text-muted-foreground" title="The cut from the 3D view or a saved view">(cut kept)</span>}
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
          title="Surface: uniform tissue is see-through and only its boundaries show, so you can fly inside. Solid (the default): the scan as a dense, lit volume, like the 3D view.">
          Surface
          <Slider className="w-14 shrink-0 data-horizontal:w-14" min={0} max={1} step={0.05} value={[1 - surface]} disabled={!ready || !showScan} aria-label="Scan look: surface to solid"
            onValueChange={(v) => setSurface(1 - (Array.isArray(v) ? v[0] : (v as number)))} />
          Solid
        </label>
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        <label className="flex shrink-0 items-center gap-1 text-[11px] text-muted-foreground"
          title="Clear in front: cut away everything (structures and scan) nearer the camera than this, to see what is behind it. 0 = off. Structures you fly inside are see-through anyway.">
          Clear in front
          {/* squared: fine steps near the camera, and still the whole way in from the starting view */}
          <Slider className="w-20 shrink-0 data-horizontal:w-20" min={0} max={1} step={0.005} value={[Math.sqrt(clear / CLEAR_MAX_MM)]} disabled={!ready} aria-label="Clear in front of the camera, mm"
            onValueChange={(v) => { const f = Array.isArray(v) ? v[0] : (v as number); setClear(Math.round(CLEAR_MAX_MM * f * f)) }} />
          <span className="w-10 tabular-nums">{clear ? `${clear} mm` : "off"}</span>
        </label>
        <label className="flex shrink-0 items-center gap-1 text-[11px] text-muted-foreground"
          title="Spread: slide the structures apart so the hidden ones show (the scan picture and slices hide meanwhile). Measuring on them still gives their true size. 0 = together.">
          Spread
          <Slider className="w-16 shrink-0 data-horizontal:w-16" min={0} max={1} step={0.01} value={[spread]} disabled={!ready || meshNow?.status !== "ready"} aria-label="Spread the structures apart"
            onValueChange={(v) => setSpread(Array.isArray(v) ? v[0] : (v as number))} />
          <span className="w-8 tabular-nums">{spread ? `${Math.round(spread * 100)}%` : "off"}</span>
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
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        <DropdownMenu>
          <DropdownMenuTrigger render={
            <Button size="xs" variant={tool ? "secondary" : "ghost"} aria-pressed={!!tool} disabled={!ready}
              title="Measure in 3D: click on what you see (a structure, a slice, or the scan's surface)" />
          }>
            <RulerIcon /> {tool ? TOOL3D_NAME[tool].replace(/ \(.*\)$/, "") : "Measure"} <ChevronDownIcon />
          </DropdownMenuTrigger>
          <DropdownMenuContent className="w-60" finalFocus={false}>
            <DropdownMenuGroup>
              <DropdownMenuLabel>Measure in 3D</DropdownMenuLabel>
              <DropdownMenuRadioGroup value={tool ?? ""} onValueChange={(v) => chooseTool((v as Tool3D) || null)}>
                {TOOLS_3D.map((t) => <DropdownMenuRadioItem key={t} value={t} closeOnClick>{TOOL3D_NAME[t]}</DropdownMenuRadioItem>)}
              </DropdownMenuRadioGroup>
            </DropdownMenuGroup>
            <DropdownMenuSeparator />
            <DropdownMenuCheckboxItem checked={fly.overlays.measurements}
              onCheckedChange={(c) => setFly((f) => ({ ...f, overlays: { ...f.overlays, measurements: !!c } }))}>
              Show measurements{measures.length ? ` (${measures.length})` : ""}
            </DropdownMenuCheckboxItem>
            {tool && <DropdownMenuItem onClick={() => chooseTool(null)}>Stop measuring (Esc)</DropdownMenuItem>}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button size="xs" variant={panelOpen ? "secondary" : "ghost"} aria-pressed={panelOpen} disabled={!ready} onClick={() => setPanelOpen(!panelOpen)}
          title="Saved views and this scan's measurements"><BookmarkIcon /> Views{views?.length ? ` (${views.length})` : ""}</Button>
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
                <DropdownMenu>
                  <DropdownMenuTrigger render={
                    <button type="button" title="Take a full-size picture of this view" aria-label={`Picture of view ${i + 1}`}
                      className="ml-0.5 rounded px-1.5 py-0.5 text-white/85 hover:bg-white/15" />
                  }>
                    {shooting === i ? <Loader2Icon className="size-3.5 animate-spin" /> : <CameraIcon className="size-3.5" />}
                  </DropdownMenuTrigger>
                  <DropdownMenuContent className="w-60" finalFocus={false}>
                    <DropdownMenuGroup>
                      <DropdownMenuLabel>Picture of this view</DropdownMenuLabel>
                      <DropdownMenuItem onClick={() => shoot(i, 1)}>Full size (1×)</DropdownMenuItem>
                      <DropdownMenuItem onClick={() => shoot(i, 2)}>Twice the size (2×)</DropdownMenuItem>
                    </DropdownMenuGroup>
                    <DropdownMenuSeparator />
                    <DropdownMenuCheckboxItem checked={shotOpts.overlays} onCheckedChange={(c) => setShotOpts((o) => ({ ...o, overlays: !!c }))}>
                      Include tags and measurements
                    </DropdownMenuCheckboxItem>
                    <DropdownMenuCheckboxItem checked={shotOpts.hint} onCheckedChange={(c) => setShotOpts((o) => ({ ...o, hint: !!c }))}>
                      Include the controls hint
                    </DropdownMenuCheckboxItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            )}
            {modeOf(i) !== "free" && ready && (
              <span className="absolute bottom-1.5 left-2 text-[11px] text-white/70">{SLICE_NAME[modeOf(i) as Exclude<ViewMode, "free">]}</span>
            )}
          </div>
        ))}
        {/* no tool: the structure under the pointer */}
        {!tool && ready && partHover && hoverText && (
          <div className="pointer-events-none absolute z-10 rounded bg-black/75 px-2 py-0.5 text-[12px] whitespace-nowrap text-white ring-1 ring-white/10"
            style={{ left: partHover.x + 14, top: partHover.y + 12 }}>
            {hoverText.name}{hoverText.extra ? <span className="text-white/70"> · {hoverText.extra}</span> : null}
          </div>
        )}
        {/* a clicked grown volume: its measurement card (name, size, over time, other dates) */}
        {ready && partGrown && (
          <div className="pointer-events-auto absolute top-12 left-2 z-10 flex max-h-[calc(100%-4rem)] w-80 flex-col gap-1.5 overflow-y-auto">
            <div className="flex flex-wrap gap-1.5">
              <Button size="xs" variant="secondary" onClick={() => { setPartHover(null); const e = engineRef.current; const vp = e?.viewports[mainViewport()]; vp?.frame(measureBoxShown(partGrown), true) }}><ZoomInIcon /> Close up</Button>
              <Button size="xs" variant="secondary" onClick={() => chooseTool("diameters")}><RulerIcon /> Measure on it</Button>
            </div>
            <MeasureCard id={partGrown.id} inFly onClose={() => setPart(null)} />
          </div>
        )}
        {/* the clicked structure's card */}
        {ready && partInfo && (
          <div className="pointer-events-auto absolute top-12 left-2 z-10 w-64 rounded-md bg-black/80 p-2.5 text-[12px] text-white/90 ring-1 ring-white/10"
            role="dialog" aria-label={partInfo.name} onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); setPart(null) } }}>
            <div className="flex items-start gap-2">
              <span className="mt-1 size-3 shrink-0 rounded-full" style={{ background: `rgb(${partInfo.rgb.join(",")})` }} />
              <div className="min-w-0 flex-1">
                <div className="font-medium break-words text-white">{partInfo.name}</div>
                {partInfo.ml != null && <div className="tabular-nums">Volume {mlText(partInfo.ml)}</div>}
              </div>
              <button type="button" className="rounded px-1 text-white/60 hover:bg-white/15" onClick={() => setPart(null)} aria-label="Close"><XIcon className="size-3.5" /></button>
            </div>
            <div className="mt-2 flex flex-wrap gap-1.5">
              <Button size="xs" variant="secondary" onClick={() => closeUp(partInfo.id)}
                title={layout === "1" ? "Fly the camera to it" : "Frame it in the second 3D view, keeping this one"}><ZoomInIcon /> Close up</Button>
              <Button size="xs" variant="ghost" className="text-white/85 hover:bg-white/15" onClick={() => setFly((f) => ({ ...f, showOnly: [partInfo.id] }))}>Show only this</Button>
              <Button size="xs" variant="ghost" className="text-white/85 hover:bg-white/15" onClick={() => chooseTool("ruler")}><RulerIcon /> Measure</Button>
            </div>
            {spread > 0 && <p className="mt-1.5 text-[11px] text-white/60">Measurements on spread structures are their true size.</p>}
          </div>
        )}
        {/* the hover marker: where a click will land (and the line to the last point) */}
        {tool && hover && ready && (
          <svg className="pointer-events-none absolute inset-0 size-full" aria-hidden>
            {hover.fx != null && hover.fy != null && <line x1={hover.fx} y1={hover.fy} x2={hover.x} y2={hover.y} stroke="#facc15" strokeWidth={1.5} strokeDasharray="5 4" />}
            <circle cx={hover.x} cy={hover.y} r={7} fill="none" stroke={hover.source === "volume" ? "#fb923c" : hover.source === "plane" ? "#facc15" : "#22d3ee"} strokeWidth={2} />
            <circle cx={hover.x} cy={hover.y} r={1.8} fill="#fff" />
            <text x={hover.x + 11} y={hover.y - 9} fill="#fff" fontSize={11} style={{ paintOrder: "stroke", stroke: "rgba(0,0,0,.75)", strokeWidth: 3 }}>{PICK_WORD[hover.source]}</text>
          </svg>
        )}
        {tool && ready && (
          <div className="pointer-events-auto absolute top-2 left-1/2 z-10 flex max-w-[min(42rem,92%)] -translate-x-1/2 flex-wrap items-center gap-2 rounded-md bg-black/75 px-2.5 py-1.5 text-[12px] text-white/90 ring-1 ring-white/10"
            role="status" aria-live="polite" onKeyDown={(e) => e.stopPropagation()}>
            <RulerIcon className="size-3.5 text-amber-300" aria-hidden />
            <b className="font-medium">{TOOL3D_NAME[tool]}</b>
            {tool !== "volume_grow" && <span>{toolStep(tool, draft.length)}{draft.length ? " · Backspace: undo" : ""} · Esc: stop</span>}
            {tool === "volume_grow" && (
              <>
                <span>{grow ? "Tolerance" : toolStep(tool, 0)}</span>
                <label className="flex items-center gap-1.5" title={`How far from the brightness at the click a voxel may be and still count (${isCT ? "HU" : "relative brightness (no units on MRI)"})`}>
                  ±
                  <Slider className="w-28 data-horizontal:w-28" min={tolStep} max={tolMax} step={tolStep} value={[grow?.tol ?? tolDefault]} aria-label="Grow tolerance"
                    onValueChange={(v) => { const t = Array.isArray(v) ? v[0] : (v as number); setGrow((g) => (g ? { ...g, tol: t } : { seed: null, tol: t, m: null, busy: false, err: null })) }} />
                  <span className="w-14 tabular-nums">{(grow?.tol ?? tolDefault).toFixed(tolStep < 1 ? 1 : 0)}{isCT ? " HU" : ""}</span>
                </label>
                {grow?.seed && (
                  <Button size="xs" variant="secondary" disabled={grow.busy} onClick={() => grow.seed && runGrow(grow.seed, grow.tol, grow.m)}>
                    {grow.busy && <Loader2Icon className="animate-spin" />} Grow again
                  </Button>
                )}
                {grow?.busy && !grow.m && <span className="flex items-center gap-1"><Loader2Icon className="size-3 animate-spin" /> Growing…</span>}
                {growMeasure && !grow?.busy && <span className="tabular-nums">{valueLine(growMeasure)}</span>}
                {growMeasure?.note && <span className="text-amber-300">{growMeasure.note}</span>}
                {grow?.err && <span className="text-red-300">{grow.err}</span>}
                <span className="text-white/60">Esc: stop</span>
              </>
            )}
            <Button size="icon-xs" variant="ghost" className="text-white/70 hover:bg-white/15" onClick={() => chooseTool(null)} title="Stop measuring (Esc)"><XIcon /></Button>
          </div>
        )}
        {autoMsg && (
          <div className="pointer-events-none absolute inset-x-0 top-10 z-20 flex justify-center px-2" role="status" aria-live="polite">
            <span className="flex items-center gap-1.5 rounded bg-sky-600/90 px-2.5 py-1 text-[12px] font-medium text-white"><Loader2Icon className="size-3.5 animate-spin" /> {autoMsg}</span>
          </div>
        )}
        {currentView && ready && !tool && (
          <div className="pointer-events-auto absolute top-2 left-2 flex max-w-[28rem] items-center gap-1.5 rounded bg-black/70 px-2 py-1 text-[12px] text-white/90">
            <BookmarkIcon className="size-3.5 text-sky-300" aria-hidden />
            <span className="truncate">{currentView.name}{currentView.approx ? <> — from {currentView.from || "another date"} <b className="font-medium text-amber-300">(approx.)</b></> : ""}</span>
            <button type="button" className="rounded px-1 text-white/60 hover:bg-white/15" onClick={() => setCurrentView(null)} aria-label="Dismiss"><XIcon className="size-3" /></button>
          </div>
        )}
        {onlyOpen && list.length > 0 && (
          <div className="pointer-events-none absolute inset-0">
            <ShowOnlyPanel list={list} presets={presets} only={onlySet}
              setOnly={(s) => setFly((f) => ({ ...f, showOnly: s ? [...s].sort((a, b) => a - b) : null }))}
              mode={onlyMode} setMode={setOnlyMode} fade={fade} setFade={setFade} onClose={() => setOnlyOpen(false)} />
          </div>
        )}
        {panelOpen && ready && (
          <ViewsPanel views={views} currentView={currentView?.id ?? null} measures={measures} selected={selected} canSave={ready}
            onSave={saveCurrent} onOpen={(v) => { openView(v, true).catch((e) => toast.error((e as Error).message)) }} onRename={renameView}
            onDelete={removeView} onOpenOn={openOn} captureView={captureView}
            onSelectMeasure={selectMeasure} onDeleteMeasure={removeMeasure} captureMeasure={captureMeasure} onClose={() => setPanelOpen(false)} />
        )}
        {hint && ready && (
          <div className="pointer-events-none absolute bottom-2 left-2 max-w-[22rem] rounded-md bg-black/70 px-2.5 py-2 text-[11px] leading-snug text-white/85 ring-1 ring-white/10" role="note" aria-label="Fly controls">
            <div className="mb-1 flex items-center justify-between"><b className="font-medium text-white">Controls</b>
              <button type="button" className="pointer-events-auto rounded px-1 text-white/60 hover:bg-white/15" onClick={() => setHint(false)} aria-label="Hide the controls">?</button></div>
            <ul className="space-y-0.5">
              {CONTROLS_HINT.map((h) => <li key={h.keys}><span className="text-white">{h.keys}</span> — {h.what}</li>)}
            </ul>
          </div>
        )}
        {resetMsg && (
          <div className="pointer-events-none absolute inset-x-0 top-10 z-20 flex justify-center px-2" role="alert">
            <span className="flex items-center gap-1.5 rounded bg-amber-500/90 px-2.5 py-1 text-[12px] font-medium text-black">
              <Loader2Icon className="size-3.5 animate-spin" /> Graphics reset — reloading view
            </span>
          </div>
        )}
        {!resetMsg && (phase !== "ready" || meshMsg) && phase !== "error" && (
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
            {spread > 0 ? <span className="block text-sky-300">Spread: the scan and slices are hidden · measurements are true size</span> : null}
            {maskNote?.key === meshKey && maskNote.text && meshNow?.status !== "error"
              ? <span className="block max-w-[40rem] truncate text-flag" title={maskNote.text}>{maskNote.text}</span> : null}
          </div>
        )}
      </div>

      <Dialog open={!!shot} onOpenChange={(o) => !o && setShot(null)}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Picture saved</DialogTitle>
            <DialogDescription>
              {shot ? `${shot.cap.width} × ${shot.cap.height} px${shot.cap.approximate ? " · (approx.) — a view from another date" : ""}. Add it to a report for your doctor, or download it.` : ""}
            </DialogDescription>
          </DialogHeader>
          {shot && (
            // eslint-disable-next-line @next/next/no-img-element
            <img src={shot.cap.url} alt="The picture just taken" className="max-h-72 w-full rounded-md bg-black object-contain" />
          )}
          <DialogFooter className="gap-2 sm:justify-between">
            <Button variant="ghost" className="text-muted-foreground hover:text-destructive" onClick={async () => {
              if (!shot) return
              try { await deleteCapture(shot.cap.id); setShot(null); toast.success("Picture deleted") } catch (e) { toast.error((e as Error).message) }
            }}><Trash2Icon /> Delete</Button>
            <div className="flex gap-2">
              {shot && (
                <Button variant="outline" nativeButton={false}
                  render={<a href={shot.cap.url} download={`medvault-${(series?.description || "fly").replace(/[^\w-]+/g, "_")}-${shot.cap.id}.png`} />}>
                  <DownloadIcon /> Download
                </Button>
              )}
              {shot && (
                <AddToReportButton compact label="Add to report…" className="h-8" heading="Add this picture to a report"
                  description="The picture goes into the report as it is; the PDF prints it full width."
                  send={async (rid) => {
                    const r = await addReportItem(rid, { kind: "capture", capture_id: shot.cap.id })
                    if (r.already) return "This picture is already in that report"
                  }} />
              )}
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
