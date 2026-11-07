// Scan tags in the 3D view: triangle geometry for NiiVue meshes (a small sphere at each tag's
// point, a thin tube along its closed outline), all in NiiVue world mm (RAS+). Pure functions:
// view3d.tsx feeds them the tags (converted from the server's LPS) and hands the result to an
// NVMesh, like the slice-plane mesh in explore3d.ts.
//
// Tags are stored in DICOM LPS mm; NiiVue world (the volume's NIfTI sform, built from the same
// DICOM geometry) is RAS mm: RAS = (−x, −y, z) of LPS.

import type { Tag3D, Vec3 } from "@/lib/tags-api"
import { tagColor } from "@/lib/tags-api"

export const lpsToRas = (p: ArrayLike<number>): Vec3 => [-p[0], -p[1], p[2]]

/** one tag as the 3D view draws it */
export type Mark3D = { id: number; title: string; point: Vec3; outline: Vec3[] | null; rgb: Vec3; mapped: boolean; fromDate?: string }

export function hexRgb(c: string): Vec3 {
  const m = /^#([0-9a-f]{6})$/i.exec(c)
  if (!m) return [239, 68, 68]
  const n = parseInt(m[1], 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

export function marksFrom(list: Tag3D[]): Mark3D[] {
  return list.map((x) => ({
    id: x.tag.id, title: x.tag.title, point: lpsToRas(x.point_lps),
    outline: x.outline_lps && x.outline_lps.length >= 2 ? x.outline_lps.map(lpsToRas) : null,
    rgb: hexRgb(tagColor(x.tag)), mapped: x.mapped, fromDate: x.from_date,
  }))
}

const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
const cross = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
const dot = (a: Vec3, b: Vec3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
const unit = (v: Vec3): Vec3 => { const l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / l, v[1] / l, v[2] / l] }
export const dist = (a: ArrayLike<number>, b: ArrayLike<number>) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2])

/** Unit normal of a slice tile's plane in world RAS from three frac → mm points (works for
 * oblique volumes too: NiiVue's 2D tiles are planes of constant voxel index, so the true normal
 * is the cross product of the two in-plane voxel directions in world mm). Points toward +axis. */
export function tileNormal(frac2mm: (f: Vec3) => ArrayLike<number>, f: Vec3, axis: 0 | 1 | 2): Vec3 {
  const j = (axis + 1) % 3, k = (axis + 2) % 3
  const at = (d: number, e: number, g: number): Vec3 => {
    const q: Vec3 = [...f]
    q[j] += d; q[k] += e; q[axis] += g
    const m = frac2mm(q)
    return [m[0], m[1], m[2]]
  }
  const o = at(0, 0, 0)
  let n = unit(cross(sub(at(0.1, 0, 0), o), sub(at(0, 0.1, 0), o)))
  if (dot(n, sub(at(0, 0, 0.1), o)) < 0) n = [-n[0], -n[1], -n[2]]
  return n
}

type Geo = { pts: number[]; tris: number[]; rgba: number[] }

/** add a triangle facing away from `inside` (NiiVue culls back faces) */
function tri(g: Geo, a: Vec3, b: Vec3, c: Vec3, inside: Vec3, rgba: number[]) {
  const n = cross(sub(b, a), sub(c, a))
  const mid: Vec3 = [(a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3, (a[2] + b[2] + c[2]) / 3]
  const v = dot(n, sub(mid, inside)) >= 0 ? [a, b, c] : [a, c, b]
  const base = g.pts.length / 3
  for (const p of v) { g.pts.push(p[0], p[1], p[2]); g.rgba.push(...rgba) }
  g.tris.push(base, base + 1, base + 2)
}

// icosahedron (20 faces, for outline joints) and subdivided once (80 faces: the tag point)
const [ICO20, ICO] = (() => {
  const t = (1 + Math.sqrt(5)) / 2
  const v: Vec3[] = [[-1, t, 0], [1, t, 0], [-1, -t, 0], [1, -t, 0], [0, -1, t], [0, 1, t], [0, -1, -t], [0, 1, -t], [t, 0, -1], [t, 0, 1], [-t, 0, -1], [-t, 0, 1]].map((p) => unit(p as Vec3))
  const f = [[0, 11, 5], [0, 5, 1], [0, 1, 7], [0, 7, 10], [0, 10, 11], [1, 5, 9], [5, 11, 4], [11, 10, 2], [10, 7, 6], [7, 1, 8], [3, 9, 4], [3, 4, 2], [3, 2, 6], [3, 6, 8], [3, 8, 9], [4, 9, 5], [2, 4, 11], [6, 2, 10], [8, 6, 7], [9, 8, 1]]
  const base = f.map(([i, j, k]) => [v[i], v[j], v[k]] as [Vec3, Vec3, Vec3])
  const out: [Vec3, Vec3, Vec3][] = []
  const mid = (a: Vec3, b: Vec3) => unit([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2])
  for (const [i, j, k] of f) {
    const a = v[i], b = v[j], c = v[k], ab = mid(a, b), bc = mid(b, c), ca = mid(c, a)
    out.push([a, ab, ca], [b, bc, ab], [c, ca, bc], [ab, bc, ca])
  }
  return [base, out]
})()

function sphere(g: Geo, c: Vec3, r: number, rgba: number[], faces = ICO) {
  const at = (p: Vec3): Vec3 => [c[0] + p[0] * r, c[1] + p[1] * r, c[2] + p[2] * r]
  for (const [a, b, d] of faces) tri(g, at(a), at(b), at(d), c, rgba)
}

/** a closed tube (6 sides) through the outline's vertices */
function tube(g: Geo, pts: Vec3[], r: number, rgba: number[]) {
  const n = pts.length
  for (let s = 0; s < n; s++) {
    const a = pts[s], b = pts[(s + 1) % n]
    const d = sub(b, a)
    if (Math.hypot(d[0], d[1], d[2]) < 1e-6) continue
    const dn = unit(d)
    const ref: Vec3 = Math.abs(dn[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0]
    const u = unit(cross(dn, ref)), v = cross(dn, u)
    const ring = (o: Vec3) => Array.from({ length: 6 }, (_, k) => {
      const th = (k / 6) * 2 * Math.PI, cs = Math.cos(th) * r, sn = Math.sin(th) * r
      return [o[0] + u[0] * cs + v[0] * sn, o[1] + u[1] * cs + v[1] * sn, o[2] + u[2] * cs + v[2] * sn] as Vec3
    })
    const ra = ring(a), rb = ring(b)
    const mid: Vec3 = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2]
    for (let k = 0; k < 6; k++) {
      const k1 = (k + 1) % 6
      tri(g, ra[k], rb[k], rb[k1], mid, rgba)
      tri(g, ra[k], rb[k1], ra[k1], mid, rgba)
    }
    // a small ball at each vertex closes the joints
    sphere(g, a, r * 1.08, rgba, ICO20)
  }
}

export type MeshGeo = { pts: Float32Array; tris: Uint32Array; rgba: Uint8Array }

/**
 * One mesh for every tag (and the not-yet-saved draft): sphere at the point, tube along the
 * outline. Sizes scale with the volume (`scale` = its largest extent in mm). Mapped tags (from
 * another date, approximate) are lighter and smaller; the focused tag is a little bigger.
 */
export function tagsMesh(marks: Mark3D[], draft: { point: Vec3; outline?: Vec3[] } | null, scale: number, focus: number | null): MeshGeo | null {
  const g: Geo = { pts: [], tris: [], rgba: [] }
  const r = Math.max(1.5, scale * 0.013), lw = Math.max(0.45, scale * 0.0035)
  for (const m of marks) {
    const rgb = m.mapped ? m.rgb.map((c) => Math.round(c * 0.55 + 255 * 0.45)) : m.rgb
    const rgba = [rgb[0], rgb[1], rgb[2], 255]
    const k = (m.mapped ? 0.75 : 1) * (focus === m.id ? 1.35 : 1)
    sphere(g, m.point, r * k, rgba)
    if (m.outline) tube(g, m.outline, lw * (m.mapped ? 0.8 : 1), rgba)
  }
  if (draft) {
    const w = [255, 255, 255, 255]
    sphere(g, draft.point, r, w)
    if (draft.outline && draft.outline.length >= 3) tube(g, draft.outline, lw, w)
  }
  if (!g.tris.length) return null
  return { pts: new Float32Array(g.pts), tris: new Uint32Array(g.tris), rgba: new Uint8Array(g.rgba) }
}
