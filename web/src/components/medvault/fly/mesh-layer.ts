// Smooth structure meshes (Task 3's meshes/{map}.json + .bin) as three.js meshes.
//
// .json: {version, map, build_id, labels: [{id, name, color, v_offset, v_count, i_offset, i_count,
// volume_ml}]}; v_offset / i_offset are BYTE offsets into the .bin, v_count vertices (3 × float32,
// LPS mm), i_count indices (uint32, 0-based within the label's vertex block), little-endian.
// Positions are flipped to RAS world (−x, −y, z) here; the flip has det +1, so the outward
// winding the backend wrote stays outward.

import * as THREE from "three"
import { seriesUrl, request } from "@/lib/api"
import { fadeGain, type OnlyMode } from "../show-only"
import type { MapKind } from "./state"
import { taubin } from "./surface-nets"

export type MeshLabel = {
  id: number; name: string; color: [number, number, number]
  v_offset: number; v_count: number; i_offset: number; i_count: number; volume_ml: number
}
export type MeshIndex = { version: number; map: MapKind; build_id: string; labels: MeshLabel[]; triangles?: number }

export class MeshesUnavailable extends Error {}

const sleep = (ms: number, signal: AbortSignal) => new Promise<void>((res, rej) => {
  const onAbort = () => { clearTimeout(t); rej(new DOMException("aborted", "AbortError")) }
  const t = setTimeout(() => { signal.removeEventListener("abort", onAbort); res() }, ms)
  signal.addEventListener("abort", onAbort, { once: true })
})

async function errorText(r: Response) {
  try { const j = await r.json(); return (j?.error as string) || r.statusText } catch { return r.statusText }
}

/**
 * Index + bytes of one map's meshes. While the backend builds them (202 {job_id}) this polls
 * every 1.5 s and reports the job id; a 409 on the .bin (rebuilt in between) refetches the index.
 */
export async function fetchMeshes(uid: string, map: MapKind, signal: AbortSignal,
  onBuilding?: (jobId: number) => void): Promise<{ index: MeshIndex; bin: ArrayBuffer }> {
  const base = `${seriesUrl(uid)}/meshes/${map}`
  for (let attempt = 0; attempt < 4; attempt++) {
    let index: MeshIndex | null = null
    while (!index) {
      const r = await request(`${base}.json`, { signal, cache: "no-store" })
      if (r.status === 202) {
        const j = await r.json().catch(() => ({}))
        if (typeof j?.job_id === "number") onBuilding?.(j.job_id)
        await sleep(1500, signal)
        continue
      }
      if (!r.ok) throw new MeshesUnavailable(await errorText(r))
      index = await r.json() as MeshIndex
    }
    const b = await request(`${base}.bin?v=${encodeURIComponent(index.build_id)}`, { signal })
    if (b.status === 409) continue
    if (!b.ok) throw new MeshesUnavailable(await errorText(b))
    return { index, bin: await b.arrayBuffer() }
  }
  throw new MeshesUnavailable("the 3D surfaces kept being rebuilt; try again in a moment")
}

/** extra smoothing passes on the client (see taubin) */
export const CLIENT_SMOOTH_ITERATIONS = 12

const tick = () => new Promise<void>((r) => setTimeout(r, 0))

/** two skewed directions (not along a grid axis, where marching-cubes faces line up) */
const ENCLOSE_RAYS = [new THREE.Vector3(0.43, 0.61, 0.66).normalize(), new THREE.Vector3(-0.58, -0.31, 0.75).normalize()]
/** how see-through a structure the camera is inside is drawn */
export const INSIDE_OPACITY = 0.12
/** Spread: at 1, each part sits this much further out (2.5× its distance from the centre) */
export const SPREAD_GAIN = 1.5
/** a measured point belongs to the part whose surface is within this, mm */
export const PART_NEAR_MM = 3

/** All structures of one map. Visibility follows Show only; cut planes clip them. */
export class MeshLayer {
  readonly group = new THREE.Group()
  readonly meshes = new Map<number, THREE.Mesh>()
  readonly index: MeshIndex
  /** the cut planes in true (unspread) positions; each structure's material gets its own copy,
   * moved with the structure (see applyClip) */
  private planes: THREE.Plane[] = []
  private meshPlanes = new Map<number, THREE.Plane[]>()
  /** 0 = together .. 1 = fully spread apart (each structure only slides: no stretch, no turn) */
  spread = 0
  private kept: Set<number> | null = null
  /** shared by every structure's shader: cut away what is nearer the camera than this, mm (0 = off) */
  readonly nearCut = { value: 0 }

  /** build it without freezing the page (yields between structures) */
  static async create(index: MeshIndex, bin: ArrayBuffer, smooth = CLIENT_SMOOTH_ITERATIONS): Promise<MeshLayer> {
    const layer = new MeshLayer(index)
    for (const l of index.labels) {
      layer.add(l, bin, smooth)
      await tick()
    }
    return layer
  }

  private constructor(index: MeshIndex) {
    this.index = index
    this.group.name = `meshes-${index.map}`
  }

  private add(l: MeshLabel, bin: ArrayBuffer, smooth: number) {
    if (!l.v_count || !l.i_count) return
    if (l.v_offset + l.v_count * 12 > bin.byteLength || l.i_offset + l.i_count * 4 > bin.byteLength) return
    // copies (aligned, and the x/y flip must not touch the shared buffer)
    const pos = new Float32Array(bin.slice(l.v_offset, l.v_offset + l.v_count * 12))
    for (let i = 0; i < pos.length; i += 3) { pos[i] = -pos[i]; pos[i + 1] = -pos[i + 1] }
    const idx = new Uint32Array(bin.slice(l.i_offset, l.i_offset + l.i_count * 4))
    for (let i = 0; i < idx.length; i++) if (idx[i] >= l.v_count) return // a damaged block: skip the structure
    taubin(pos, idx, smooth)
    const g = new THREE.BufferGeometry()
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3))
    g.setIndex(new THREE.BufferAttribute(idx, 1))
    g.computeVertexNormals()
    g.computeBoundingBox()
    g.computeBoundingSphere()
    const m = new THREE.MeshPhongMaterial({
      color: new THREE.Color(l.color[0] / 255, l.color[1] / 255, l.color[2] / 255),
      shininess: 18, specular: new THREE.Color(0.12, 0.12, 0.12), side: THREE.DoubleSide,
      clipIntersection: true,
    })
    // "Clear in front": fragments nearer the camera than nearCut mm are cut away
    m.onBeforeCompile = (sh) => {
      sh.uniforms.uNearCut = this.nearCut
      sh.fragmentShader = "uniform float uNearCut;\n" + sh.fragmentShader.replace("#include <clipping_planes_fragment>",
        "#include <clipping_planes_fragment>\n  if (uNearCut > 0.0 && length(vViewPosition) < uNearCut) discard;")
    }
    m.customProgramCacheKey = () => "mv-near-cut"
    const mesh = new THREE.Mesh(g, m)
    mesh.name = l.name
    mesh.userData = { labelId: l.id, name: l.name, volume_ml: l.volume_ml }
    this.meshes.set(l.id, mesh)
    this.group.add(mesh)
  }

  /** Show only: kept ids (null = all). "hide" hides the rest; "fade" draws them see-through. */
  setShowOnly(only: ReadonlySet<number> | number[] | null, mode: OnlyMode = "hide", fade = 0.7) {
    const keep = only ? new Set(only) : null
    this.kept = keep
    const a = fadeGain(fade)
    for (const [id, mesh] of this.meshes) {
      const kept = !keep || keep.has(id)
      const m = mesh.material as THREE.MeshPhongMaterial
      if (kept) {
        mesh.visible = true
        if (m.transparent) { m.transparent = false; m.opacity = 1; m.depthWrite = true; m.needsUpdate = true }
      } else if (mode === "hide" || a <= 0.01) {
        mesh.visible = false
      } else {
        mesh.visible = true
        const op = Math.max(0.06, a)
        if (!m.transparent || m.opacity !== op) { m.transparent = true; m.opacity = op; m.depthWrite = false; m.needsUpdate = true }
      }
    }
    this.setSpread(this.spread) // (the centre is the kept structures')
  }

  /**
   * Spread the kept structures apart (0 = together): each moves outward from the centre of the
   * kept ones by (its centre − that centre) × f × SPREAD_GAIN. Only object positions change (no
   * geometry or shader rebuild); the cut planes move with each structure so they still cut the
   * true anatomy.
   */
  setSpread(f: number) {
    this.spread = Math.max(0, f)
    const ids = [...this.meshes.keys()].filter((id) => !this.kept || this.kept.has(id))
    const c = new THREE.Vector3()
    if (this.spread > 0 && ids.length) {
      const b = new THREE.Box3()
      for (const id of ids) { const bb = this.meshes.get(id)!.geometry.boundingBox; if (bb) b.union(bb) }
      b.getCenter(c)
    }
    for (const mesh of this.meshes.values()) {
      const bb = mesh.geometry.boundingBox
      if (this.spread > 0 && bb) bb.getCenter(mesh.position).sub(c).multiplyScalar(this.spread * SPREAD_GAIN)
      else mesh.position.set(0, 0, 0)
      mesh.updateMatrixWorld()
    }
    this.applyClip()
  }
  /** how far structure `id` is moved by Spread (RAS mm; zero when together) */
  offset(id: number | null | undefined): THREE.Vector3 {
    const m = id == null ? undefined : this.meshes.get(id)
    return m ? m.position.clone() : new THREE.Vector3()
  }
  /** a point as drawn → its true position (the structure it is on slid back) */
  toTrue(shown: THREE.Vector3, id: number | null | undefined) { return shown.clone().sub(this.offset(id)) }
  /** a true point on structure `id` → where it is drawn now */
  toShown(p: THREE.Vector3, id: number | null | undefined) { return p.clone().add(this.offset(id)) }

  /**
   * The structure true points `pts` lie on: the one whose surface is nearest (median over the
   * points of the distance to the nearest vertex, about 1 mm apart on these meshes); null when
   * none is within PART_NEAR_MM (made on a slice or the scan, not on a structure).
   */
  nearestPart(pts: THREE.Vector3[]): number | null {
    if (!pts.length) return null
    let best: { id: number; d: number } | null = null
    for (const [id, mesh] of this.meshes) {
      const bb = mesh.geometry.boundingBox
      if (!bb || !pts.some((p) => bb.distanceToPoint(p) < PART_NEAR_MM)) continue
      const arr = (mesh.geometry.getAttribute("position") as THREE.BufferAttribute).array as Float32Array
      const ds = pts.map((p) => {
        let m = Infinity
        for (let k = 0; k < arr.length; k += 3) {
          const dx = arr[k] - p.x, dy = arr[k + 1] - p.y, dz = arr[k + 2] - p.z
          const d = dx * dx + dy * dy + dz * dz
          if (d < m) m = d
        }
        return Math.sqrt(m)
      }).sort((a, b) => a - b)
      const med = ds[Math.floor(ds.length / 2)]
      if (!best || med < best.d) best = { id, d: med }
    }
    return best && best.d <= PART_NEAR_MM ? best.id : null
  }

  /** cut planes (three.js planes in RAS, removed where on the negative side of all). The same
   * count again only updates the values in place (no shader rebuild while a linked cut moves). */
  setClip(planes: THREE.Plane[]) {
    const same = planes.length === this.planes.length
    this.planes = planes.map((p) => p.clone())
    this.applyClip(!same)
  }
  /** each structure's copy of the cut planes, moved by its Spread offset (a plane n·x + c = 0
   * over geometry slid by o becomes n·x + (c − n·o) = 0) */
  private applyClip(rebuild = false) {
    for (const [id, mesh] of this.meshes) {
      const m = mesh.material as THREE.Material
      let own = this.meshPlanes.get(id)
      if (rebuild || !own || own.length !== this.planes.length) {
        own = this.planes.map((p) => p.clone())
        this.meshPlanes.set(id, own)
        m.clippingPlanes = own.length ? own : null
        m.needsUpdate = true
      }
      own.forEach((p, i) => { p.copy(this.planes[i]); p.constant -= p.normal.dot(mesh.position) })
    }
  }
  /** the cut planes, in true positions */
  get clip() { return this.planes }

  /**
   * The shown, opaque structures that enclose RAS point `p` (the camera flew inside them): seen
   * from inside, a structure's own wall fills the view, so the engine draws these see-through.
   * Inside = an odd number of crossings along each of two rays (both must agree, so a small
   * hole in a surface can't flip the answer).
   */
  enclosing(p: THREE.Vector3): Set<number> {
    const out = new Set<number>()
    const rc = new THREE.Raycaster()
    rc.layers.enableAll()
    for (const [id, mesh] of this.meshes) {
      const m = mesh.material as THREE.Material
      if (!mesh.visible || m.transparent || !mesh.geometry.boundingBox?.containsPoint(p.clone().sub(mesh.position))) continue
      let odd = 0
      for (const d of ENCLOSE_RAYS) {
        rc.set(p, d)
        if (rc.intersectObject(mesh, false).length % 2 === 1) odd++
      }
      if (odd === ENCLOSE_RAYS.length) out.add(id)
    }
    return out
  }

  /** the innermost structure (shown or not) whose surface encloses TRUE point `p`, or null:
   * for a point inside a structure rather than on its surface (a grown volume's seed) */
  containingPart(p: THREE.Vector3): number | null {
    const rc = new THREE.Raycaster()
    rc.layers.enableAll()
    let best: { id: number; v: number } | null = null
    for (const [id, mesh] of this.meshes) {
      const bb = mesh.geometry.boundingBox
      if (!bb?.containsPoint(p)) continue
      const o = p.clone().add(mesh.position) // (the mesh is drawn slid by its offset)
      if (!ENCLOSE_RAYS.every((d) => { rc.set(o, d); return rc.intersectObject(mesh, false).length % 2 === 1 })) continue
      const s = bb.getSize(new THREE.Vector3()), v = s.x * s.y * s.z
      if (!best || v < best.v) best = { id, v }
    }
    return best?.id ?? null
  }

  /** world box of the shown (or given) structures, where they are drawn (spread or not) */
  bounds(ids?: Iterable<number>): THREE.Box3 {
    const b = new THREE.Box3()
    const list = ids ? [...ids].map((i) => this.meshes.get(i)).filter(Boolean) as THREE.Mesh[] : [...this.meshes.values()].filter((m) => m.visible)
    for (const m of list) if (m.geometry.boundingBox) b.union(m.geometry.boundingBox.clone().translate(m.position))
    return b
  }

  triangles() { let n = 0; for (const m of this.meshes.values()) n += (m.geometry.index?.count ?? 0) / 3; return n }

  dispose() {
    for (const m of this.meshes.values()) { m.geometry.dispose(); (m.material as THREE.Material).dispose() }
    this.meshes.clear()
    this.meshPlanes.clear()
    this.group.clear()
  }
}
