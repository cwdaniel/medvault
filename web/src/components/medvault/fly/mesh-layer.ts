// Smooth structure meshes (Task 3's meshes/{map}.json + .bin) as three.js meshes.
//
// .json: {version, map, build_id, labels: [{id, name, color, v_offset, v_count, i_offset, i_count,
// volume_ml}]}; v_offset / i_offset are BYTE offsets into the .bin, v_count vertices (3 × float32,
// LPS mm), i_count indices (uint32, 0-based within the label's vertex block), little-endian.
// Positions are flipped to RAS world (−x, −y, z) here; the flip has det +1, so the outward
// winding the backend wrote stays outward.

import * as THREE from "three"
import { seriesUrl } from "@/lib/api"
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
      const r = await fetch(`${base}.json`, { signal, cache: "no-store" })
      if (r.status === 202) {
        const j = await r.json().catch(() => ({}))
        if (typeof j?.job_id === "number") onBuilding?.(j.job_id)
        await sleep(1500, signal)
        continue
      }
      if (!r.ok) throw new MeshesUnavailable(await errorText(r))
      index = await r.json() as MeshIndex
    }
    const b = await fetch(`${base}.bin?v=${encodeURIComponent(index.build_id)}`, { signal })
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

/** All structures of one map. Visibility follows Show only; cut planes clip them. */
export class MeshLayer {
  readonly group = new THREE.Group()
  readonly meshes = new Map<number, THREE.Mesh>()
  readonly index: MeshIndex
  private planes: THREE.Plane[] = []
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
  }

  /** cut planes (three.js planes in RAS, removed where on the negative side of all). The same
   * count again only updates the values in place (no shader rebuild while a linked cut moves). */
  setClip(planes: THREE.Plane[]) {
    if (planes.length === this.planes.length && planes.length) {
      planes.forEach((p, i) => this.planes[i].copy(p))
      return
    }
    this.planes = planes.map((p) => p.clone())
    for (const mesh of this.meshes.values()) {
      const m = mesh.material as THREE.Material
      m.clippingPlanes = this.planes.length ? this.planes : null
      m.needsUpdate = true
    }
  }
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
      if (!mesh.visible || m.transparent || !mesh.geometry.boundingBox?.containsPoint(p)) continue
      let odd = 0
      for (const d of ENCLOSE_RAYS) {
        rc.set(p, d)
        if (rc.intersectObject(mesh, false).length % 2 === 1) odd++
      }
      if (odd === ENCLOSE_RAYS.length) out.add(id)
    }
    return out
  }

  /** world box of the shown (or given) structures */
  bounds(ids?: Iterable<number>): THREE.Box3 {
    const b = new THREE.Box3()
    const list = ids ? [...ids].map((i) => this.meshes.get(i)).filter(Boolean) as THREE.Mesh[] : [...this.meshes.values()].filter((m) => m.visible)
    for (const m of list) if (m.geometry.boundingBox) b.union(m.geometry.boundingBox)
    return b
  }

  triangles() { let n = 0; for (const m of this.meshes.values()) n += (m.geometry.index?.count ?? 0) / 3; return n }

  dispose() {
    for (const m of this.meshes.values()) { m.geometry.dispose(); (m.material as THREE.Material).dispose() }
    this.meshes.clear()
    this.group.clear()
  }
}
