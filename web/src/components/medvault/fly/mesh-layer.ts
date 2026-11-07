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

/**
 * Taubin smoothing in place (λ 0.5, μ −0.53: shrink then inflate, so the volume stays; uniform
 * weights over the triangle edges). The backend already smooths 10 passes; a few more here take
 * the 1-voxel terraces of the label map off surfaces seen from a few mm away. Vertices without
 * neighbours stay put.
 */
export function taubin(pos: Float32Array, idx: Uint32Array, iterations: number, lam = 0.5, mu = -0.53) {
  const n = pos.length / 3
  if (!n || !iterations) return
  const deg = new Uint32Array(n)
  for (let t = 0; t < idx.length; t += 3) { deg[idx[t]] += 2; deg[idx[t + 1]] += 2; deg[idx[t + 2]] += 2 }
  const start = new Uint32Array(n + 1)
  for (let i = 0; i < n; i++) start[i + 1] = start[i] + deg[i]
  const adj = new Uint32Array(start[n])
  const fill = start.slice(0, n)
  for (let t = 0; t < idx.length; t += 3) {
    const a = idx[t], b = idx[t + 1], c = idx[t + 2]
    adj[fill[a]++] = b; adj[fill[a]++] = c
    adj[fill[b]++] = a; adj[fill[b]++] = c
    adj[fill[c]++] = a; adj[fill[c]++] = b
  }
  const tmp = new Float32Array(pos.length)
  for (let it = 0; it < iterations * 2; it++) {
    const f = it % 2 === 0 ? lam : mu
    for (let v = 0; v < n; v++) {
      const s = start[v], e = start[v + 1], o = v * 3
      if (e === s) { tmp[o] = pos[o]; tmp[o + 1] = pos[o + 1]; tmp[o + 2] = pos[o + 2]; continue }
      let x = 0, y = 0, z = 0
      for (let k = s; k < e; k++) { const u = adj[k] * 3; x += pos[u]; y += pos[u + 1]; z += pos[u + 2] }
      const inv = 1 / (e - s)
      tmp[o] = pos[o] + f * (x * inv - pos[o])
      tmp[o + 1] = pos[o + 1] + f * (y * inv - pos[o + 1])
      tmp[o + 2] = pos[o + 2] + f * (z * inv - pos[o + 2])
    }
    pos.set(tmp)
  }
}

const tick = () => new Promise<void>((r) => setTimeout(r, 0))

/** All structures of one map. Visibility follows Show only; cut planes clip them. */
export class MeshLayer {
  readonly group = new THREE.Group()
  readonly meshes = new Map<number, THREE.Mesh>()
  readonly index: MeshIndex
  private planes: THREE.Plane[] = []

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
