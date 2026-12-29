// Measuring in the Fly view: the 3D tools (Ruler, Diameters, Angle, Volume grown from a click),
// the three.js objects that draw measurements (every measurement of the series with a 3D
// position: lines, end points, a label with the value; grown volumes as a smooth mesh of their
// mask), and the half-placed measurement while the patient clicks its points.
//
// Everything goes into engine.measures, which the engine draws in a last pass over the meshes
// and the scan (a measurement is never lost inside the scan) and leaves out of captures without
// overlays. Points come from picking.ts in RAS; the server stores LPS (points_ras is converted
// there) and computes the values and the ± figures.

import * as THREE from "three"
import { api, request } from "@/lib/api"
import { measureColor, type Measurement } from "@/lib/measure-api"
import { disposeGroup } from "./overlays"
import { lpsToRas } from "./state"
import { GROW_SMOOTH_ITERATIONS, surfaceNets, workerSource, type GrowMesh, type MaskBox } from "./surface-nets"

export type Tool3D = "ruler" | "diameters" | "angle" | "volume_grow"
export const TOOLS_3D: Tool3D[] = ["ruler", "diameters", "angle", "volume_grow"]
export const TOOL3D_NAME: Record<Tool3D, string> = { ruler: "Ruler", diameters: "Diameters", angle: "Angle", volume_grow: "Volume (grow from a click)" }
export const TOOL3D_POINTS: Record<Tool3D, number> = { ruler: 2, diameters: 4, angle: 3, volume_grow: 1 }
/** what to click next, per tool and point count */
export function toolStep(t: Tool3D, n: number): string {
  if (t === "ruler") return n === 0 ? "Click the first end" : "Click the other end"
  if (t === "angle") return ["Click the end of the first arm", "Click the corner", "Click the end of the second arm"][n] ?? ""
  if (t === "diameters") return ["Long axis: click one end", "Long axis: click the other end", "Short axis: click one side", "Short axis: click the other side (kept at a right angle)"][n] ?? ""
  return "Click inside the spot to grow its volume from"
}

/** the measurements the Fly view draws: those of this series with points in 3D */
export const drawable = (m: Measurement, seriesUid: string) =>
  m.series_uid === seriesUid && Array.isArray(m.points_lps) && m.points_lps.length > 0

/**
 * The plane 3D Diameters lie in: the one through the long axis (a, b) that faces the patient at
 * the third click, so the short axis is measured across what they see, as on a slice facing
 * them. The short axis runs along long × view (on screen, at a right angle to the long axis);
 * the plane's unit normal is long × that (the view direction made perpendicular to the long
 * axis). If the patient looks along the long axis, the camera's up stands in for the view.
 * (The plane span(long, view) would put the short axis along the line of sight, i.e. a depth
 * the patient can't see or click across.)
 */
export function diametersPlane(a: THREE.Vector3, b: THREE.Vector3, view: THREE.Vector3, up: THREE.Vector3): THREE.Vector3 | null {
  const l = new THREE.Vector3().subVectors(b, a)
  if (l.lengthSq() < 1e-9) return null
  l.normalize()
  const s = new THREE.Vector3().crossVectors(l, view)
  if (s.lengthSq() < 1e-4) s.crossVectors(l, up)
  if (s.lengthSq() < 1e-9) return null
  return new THREE.Vector3().crossVectors(l, s.normalize()).normalize()
}

/**
 * Diameters in 3D, in one plane (`n`, see diametersPlane): the short-axis ends are projected into
 * the plane, then moved along the long axis so the short axis is at a right angle to it and
 * crosses it, at the clamped projection of the short axis's middle onto the long-axis segment.
 * `crosses` is false when both short-axis ends are on the same side of the long axis.
 */
export function squareDiameters(p: THREE.Vector3[], n: THREE.Vector3 | null): { pts: THREE.Vector3[]; crosses: boolean } {
  if (p.length < 3 || !n) return { pts: p, crosses: true }
  const a = p[0], l = new THREE.Vector3().subVectors(p[1], a)
  const len = l.length()
  if (len < 1e-6) return { pts: p, crosses: true }
  l.divideScalar(len)
  const inPlane = (q: THREE.Vector3) => q.clone().addScaledVector(n, -new THREE.Vector3().subVectors(q, a).dot(n))
  const c = inPlane(p[2])
  // the short axis direction: in the plane, at a right angle to the long axis
  const sdir = new THREE.Vector3().crossVectors(n, l).normalize()
  if (p.length < 4) {
    // while placing the 4th point: the first end, moved onto the long axis's perpendicular
    // through the clamped foot of c
    const t = THREE.MathUtils.clamp(new THREE.Vector3().subVectors(c, a).dot(l), 0, len)
    const foot = a.clone().addScaledVector(l, t)
    return { pts: [p[0], p[1], foot.addScaledVector(sdir, new THREE.Vector3().subVectors(c, foot).dot(sdir))], crosses: true }
  }
  const d = inPlane(p[3])
  const m = c.clone().add(d).multiplyScalar(0.5)
  const t = THREE.MathUtils.clamp(new THREE.Vector3().subVectors(m, a).dot(l), 0, len)
  const foot = a.clone().addScaledVector(l, t)
  const sc = new THREE.Vector3().subVectors(c, foot).dot(sdir), sd = new THREE.Vector3().subVectors(d, foot).dot(sdir)
  return {
    pts: [p[0], p[1], foot.clone().addScaledVector(sdir, sc), foot.clone().addScaledVector(sdir, sd)],
    crosses: sc * sd < 0,
  }
}

/** the plane of a 3D angle (its three points), unit normal; null when they are in a line */
export function anglePlane(p: THREE.Vector3[]): THREE.Vector3 | null {
  if (p.length < 3) return null
  const n = new THREE.Vector3().crossVectors(new THREE.Vector3().subVectors(p[0], p[1]), new THREE.Vector3().subVectors(p[2], p[1]))
  return n.lengthSq() < 1e-9 ? null : n.normalize()
}

const hexColor = (c: string) => new THREE.Color(c)

/** a text label that keeps its size on screen (sizeAttenuation off), drawn over everything */
export function labelSprite(text: string, color: string, px = 13): THREE.Sprite {
  const k = 2 // texture px per CSS px (sharp on HiDPI and in 2× captures)
  const c = document.createElement("canvas")
  const ctx = c.getContext("2d")!
  const font = `600 ${px * k}px system-ui, sans-serif`
  ctx.font = font
  const w = Math.ceil(ctx.measureText(text).width) + 12 * k, h = Math.ceil(px * 1.6 * k)
  c.width = w; c.height = h
  ctx.font = font
  ctx.fillStyle = "rgba(0,0,0,0.72)"
  ctx.beginPath()
  ctx.roundRect(0, 0, w, h, 5 * k)
  ctx.fill()
  ctx.fillStyle = color
  ctx.fillRect(0, 0, 3 * k, h)
  ctx.fillStyle = "#ffffff"
  ctx.textBaseline = "middle"
  ctx.fillText(text, 7 * k, h / 2 + k)
  const tex = new THREE.CanvasTexture(c)
  tex.minFilter = THREE.LinearFilter
  tex.generateMipmaps = false
  const mat = new THREE.SpriteMaterial({ map: tex, depthTest: false, depthWrite: false, sizeAttenuation: false, transparent: true })
  // (sizeAttenuation off: a perspective camera then keeps the scale in clip space)
  const s = new THREE.Sprite(mat)
  // the same size on screen in every view: a fraction of the viewport height (≈ px CSS px tall
  // on a 700 px view), turned into the sprite's scale for the camera drawing it
  const hFrac = (h / k) / 700, aspect = w / h
  s.center.set(0, -0.35)
  s.onBeforeRender = (_r, _s, cam) => {
    const P = cam.projectionMatrix.elements
    const o = cam as THREE.OrthographicCamera
    const world = o.isOrthographicCamera ? hFrac * (o.top - o.bottom) / (o.zoom || 1) : hFrac * 2 / (P[5] || 1)
    if (Math.abs(s.scale.y - world) > 1e-9) { s.scale.set(world * aspect, world, 1); s.updateMatrixWorld() }
  }
  s.renderOrder = 20
  s.userData.labelTexture = tex
  return s
}

function lineMat(color: THREE.Color, dashed = false) {
  return dashed
    ? new THREE.LineDashedMaterial({ color, dashSize: 2, gapSize: 1.5, depthTest: false, transparent: true, opacity: 0.9 })
    : new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true, opacity: 0.95 })
}

function polyline(pts: THREE.Vector3[], color: THREE.Color, opts: { loop?: boolean; dashed?: boolean } = {}) {
  const g = new THREE.BufferGeometry().setFromPoints(pts)
  const l = opts.loop ? new THREE.LineLoop(g, lineMat(color, opts.dashed)) : new THREE.Line(g, lineMat(color, opts.dashed))
  if (opts.dashed) l.computeLineDistances()
  l.renderOrder = 10
  l.frustumCulled = false
  return l
}

const DOT = new THREE.IcosahedronGeometry(1, 2)

/** sizes from the scan's largest extent, like the tag markers */
export const dotRadius = (scale: number) => Math.max(0.4, scale * 0.0025)

function dot(p: THREE.Vector3, color: THREE.Color, r: number) {
  const s = new THREE.Mesh(DOT, new THREE.MeshBasicMaterial({ color, depthTest: false, transparent: true, opacity: 0.95 }))
  s.position.copy(p)
  s.scale.setScalar(r)
  s.renderOrder = 15
  s.userData.sharedGeometry = true
  return s
}

const mid = (a: THREE.Vector3, b: THREE.Vector3) => a.clone().add(b).multiplyScalar(0.5)

/** where a measurement's k-th saved (true) point is drawn: Spread moves it with the structure it
 * is on (the identity when together) */
export type PlacePoint = (p: THREE.Vector3, k: number) => THREE.Vector3

/** the drawing of one measurement (its grown mesh added later when it has loaded); `place` moves
 * its points to where their structures are drawn (Spread) */
export function measureObject(m: Measurement, scale: number, text: string, selected: boolean, grow?: GrowMesh | null, place?: PlacePoint): THREE.Group {
  const g = new THREE.Group()
  g.name = `measurement ${m.id}`
  g.userData = { measurementId: m.id }
  const css = measureColor(m)
  const col = hexColor(css)
  const r = dotRadius(scale) * (selected ? 1.4 : 1)
  const dashed = m.approximate
  const pts3 = (m.points_lps as number[][][] | number[][])
  let anchor: THREE.Vector3 | null = null
  let k = 0
  const at = (q: number[]) => { const p = lpsToRas(q); return place ? place(p, k++) : p }
  if (m.kind === "volume_outlines") {
    for (const o of pts3 as number[][][]) {
      const p = o.map(at)
      if (p.length >= 3) g.add(polyline(p, col, { loop: true, dashed }))
      anchor ??= p[0]
    }
  } else if (m.kind === "volume_grow") {
    const raw = lpsToRas((pts3 as number[][])[0])
    const seed = at((pts3 as number[][])[0])
    g.add(dot(seed, col, r))
    anchor = seed
    if (grow) { const gm = growObject(grow, css, selected); gm.position.copy(seed).sub(raw); gm.userData.growOf = m.id; g.add(gm) }
  } else {
    const p = (pts3 as number[][]).map(at)
    if (m.kind === "ruler" && p.length >= 2) { g.add(polyline([p[0], p[1]], col, { dashed })); anchor = mid(p[0], p[1]) }
    else if (m.kind === "diameters" && p.length >= 4) {
      g.add(polyline([p[0], p[1]], col, { dashed }), polyline([p[2], p[3]], col, { dashed }))
      anchor = mid(p[0], p[1])
    } else if (m.kind === "angle" && p.length >= 3) { g.add(polyline([p[0], p[1], p[2]], col, { dashed })); anchor = p[1] }
    else if (m.kind === "area" && p.length >= 3) { g.add(polyline(p, col, { loop: true, dashed })); anchor = p[0] }
    for (const q of m.kind === "area" ? [] : p) g.add(dot(q, col, r))
  }
  if (anchor && text) {
    const s = labelSprite(text, css)
    s.position.copy(anchor)
    g.add(s)
  }
  return g
}

/** a grown volume's surface: lit, a little see-through so the seed and lines stay visible */
export function growObject(m: GrowMesh, color: string, selected: boolean): THREE.Mesh {
  const geo = new THREE.BufferGeometry()
  geo.setAttribute("position", new THREE.BufferAttribute(m.pos, 3))
  geo.setIndex(new THREE.BufferAttribute(m.idx, 1))
  geo.computeVertexNormals()
  geo.computeBoundingBox()
  geo.computeBoundingSphere()
  const mat = new THREE.MeshPhongMaterial({
    color: hexColor(color), side: THREE.DoubleSide, transparent: true, opacity: selected ? 0.8 : 0.62,
    shininess: 30, depthWrite: true,
  })
  const mesh = new THREE.Mesh(geo, mat)
  mesh.renderOrder = 5
  mesh.name = "grown volume"
  return mesh
}

/** the half-placed measurement: its points so far (and the lines between them) */
export function draftObject(tool: Tool3D, pts: THREE.Vector3[], scale: number): THREE.Group {
  const g = new THREE.Group()
  g.name = "measurement draft"
  const col = new THREE.Color("#facc15")
  const r = dotRadius(scale)
  for (const p of pts) g.add(dot(p, col, r))
  if (tool === "angle" && pts.length >= 2) g.add(polyline(pts.slice(0, 3), col))
  else if (pts.length >= 2) g.add(polyline([pts[0], pts[1]], col))
  if (tool === "diameters" && pts.length >= 4) g.add(polyline([pts[2], pts[3]], col))
  return g
}

/** dispose a group made here (shared dot geometry kept) */
export function disposeMeasureGroup(g: THREE.Object3D) {
  g.traverse((o) => {
    const t = (o as THREE.Sprite).userData?.labelTexture as THREE.Texture | undefined
    if (t) t.dispose()
  })
  const keep = new Set<THREE.BufferGeometry>([DOT])
  const geos = new Set<THREE.BufferGeometry>(), mats = new Set<THREE.Material>()
  g.traverse((o) => {
    const m = o as THREE.Mesh
    if (m.geometry && !keep.has(m.geometry)) geos.add(m.geometry)
    if (m.material) for (const x of Array.isArray(m.material) ? m.material : [m.material]) mats.add(x)
  })
  for (const x of geos) x.dispose()
  for (const x of mats) x.dispose()
  g.removeFromParent()
}
export { disposeGroup }

/** the box F frames for a measurement (its points, a grown volume's mesh), a little padded */
export function measureBox(m: Measurement, grow?: GrowMesh | null): THREE.Box3 {
  const b = new THREE.Box3()
  const add = (q: number[]) => b.expandByPoint(lpsToRas(q))
  if (m.kind === "volume_outlines") for (const o of (m.points_lps as number[][][]) ?? []) o.forEach(add)
  else for (const q of (m.points_lps as number[][]) ?? []) add(q)
  if (grow) {
    for (let i = 0; i < grow.pos.length; i += 3) b.expandByPoint(new THREE.Vector3(grow.pos[i], grow.pos[i + 1], grow.pos[i + 2]))
  } else if (m.kind === "volume_grow") {
    const bb = (m.values as unknown as { mask_bbox?: MaskBox }).mask_bbox
    const r = bb ? Math.max(...bb.size.map((s, i) => s * bb.spacing[i])) / 2 : 15
    b.expandByScalar(r)
  }
  const s = b.getSize(new THREE.Vector3()).length()
  return b.isEmpty() ? b : b.expandByScalar(Math.max(4, s * 0.25))
}

// ---- grown volumes: mask.bin → mesh (in a worker) ------------------------------------------------

let worker: Worker | null | undefined
let nextJob = 1
const pending = new Map<number, { res: (m: GrowMesh) => void; rej: (e: Error) => void }>()

function getWorker(): Worker | null {
  if (worker !== undefined) return worker
  try {
    // from a Blob: the kernel's source text (the static export has no worker bundling)
    // (the URL is kept: the worker loads it asynchronously; one per page)
    const url = URL.createObjectURL(new Blob([workerSource()], { type: "text/javascript" }))
    worker = new Worker(url)
    worker.onmessage = (e: MessageEvent<{ id: number; pos?: Float32Array; idx?: Uint32Array; error?: string }>) => {
      const p = pending.get(e.data.id)
      if (!p) return
      pending.delete(e.data.id)
      if (e.data.pos && e.data.idx) p.res({ pos: e.data.pos, idx: e.data.idx })
      else p.rej(new Error(e.data.error || "meshing failed"))
    }
    worker.onerror = (e) => {
      // the worker can't run here: mesh on the main thread from now on
      console.warn(`[fly] meshing worker failed (${e.message || "error"}): meshing on the main thread`)
      for (const p of pending.values()) p.rej(new Error("worker unavailable"))
      pending.clear()
      worker?.terminate()
      worker = null
    }
  } catch (e) {
    console.warn(`[fly] no meshing worker (${(e as Error).message}): meshing on the main thread`)
    worker = null
  }
  return worker
}

function meshInWorker(mask: Uint8Array, box: MaskBox): Promise<GrowMesh> {
  const w = getWorker()
  if (!w) return Promise.resolve(surfaceNets(mask, box))
  const id = nextJob++
  return new Promise<GrowMesh>((res, rej) => {
    pending.set(id, { res, rej })
    w.postMessage({ id, mask, box, smooth: GROW_SMOOTH_ITERATIONS }, [mask.buffer])
  }).catch(() => surfaceNets(mask, box))
}

/** the mesh of a grown volume (fetches its mask; meshed off the main thread when it can) */
export async function fetchGrowMesh(m: Measurement, signal?: AbortSignal): Promise<GrowMesh> {
  const box = (m.values as unknown as { mask_bbox?: MaskBox }).mask_bbox
  if (!box) throw new Error("this volume has no region")
  const r = await request(`/api/measurements/${m.id}/mask.bin`, { signal, cache: "no-store" })
  if (!r.ok) {
    const j = await r.json().catch(() => ({}))
    throw new Error((j as { error?: string }).error || r.statusText)
  }
  const buf = new Uint8Array(await r.arrayBuffer())
  // a copy goes to the worker (the transfer empties it), so the main-thread fallback still has one
  return meshInWorker(buf.slice(), box).catch(() => surfaceNets(buf, box))
}

/** POST helper kept here so fly-view stays about the UI */
export const createMeasurement3D = (body: { series_uid: string; kind: Tool3D; points_ras: number[][]; plane_normal_ras?: number[]; tolerance?: number; surface_pick?: boolean; label?: string }) =>
  api<Measurement>("/api/measurements", { method: "POST", body: JSON.stringify(body) })
