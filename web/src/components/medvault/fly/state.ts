// Shared state of the Fly view (one copy, drawn by every viewport) and the coordinate helpers.
//
// Coordinates: DICOM LPS mm is canonical (DB, API, FlyState). three.js world space is RAS mm =
// (−x, −y, z) of LPS, the same convention as NiiVue and tags3d.ts. The flip diag(−1, −1, 1) is
// orthogonal with det +1, so dot products, lengths and triangle winding are the same in both.

import * as THREE from "three"

export type Vec3 = [number, number, number]
export type MapKind = "body" | "brain"

/**
 * One cut plane. A point p (LPS mm) is on the plane's REMOVED side when
 * dot(normal_lps, p) > offset_mm. The scan, structures and slice planes are cut away where a point
 * is on the removed side of EVERY plane in `clip` (so one plane removes a half space, and three
 * planes can remove one corner, like the NiiVue view's corner cut). Empty = no cut.
 */
export type ClipPlane = { normal_lps: Vec3; offset_mm: number }

export type FlyState = {
  map: MapKind
  /** label ids kept by Show only (of `map`); null = everything */
  showOnly: number[] | null
  clip: ClipPlane[]
  /** the shared crosshair: the slice viewports (front / top / side) go through it */
  crosshair_lps: Vec3
  overlays: { tags: boolean; measurements: boolean }
}

/** what the NiiVue 3D view hands over once when its "Fly" button opens this view */
export type FlyInit = {
  seriesUid: string; map?: MapKind; showOnly?: number[] | null; clip?: ClipPlane[]
  /** how Show only treats the rest there (hidden or faded, and how much) */
  onlyMode?: "hide" | "fade"; fade?: number
  /** open on a saved view; mapped = the view belongs to another date's scan and its camera is
   * mapped onto this one through the comparison (shown "(approx.)") */
  view?: { id: number; mapped?: boolean }
  /** frame a measurement or a tag when the view opens */
  frame?: { kind: "measurement" | "tag"; id: number }
  /** then take a picture of it (the view, or the framed measurement) and add it to this report
   * with the picture (spec decision 2), and go `back` to where the patient was */
  addToReport?: { reportId: number; back?: () => void }
}

export const FLY_DEFAULT: FlyState = {
  map: "body", showOnly: null, clip: [], crosshair_lps: [0, 0, 0], overlays: { tags: true, measurements: true },
}

export const lpsToRas = (p: ArrayLike<number>): THREE.Vector3 => new THREE.Vector3(-p[0], -p[1], p[2])
export const rasToLps = (v: THREE.Vector3): Vec3 => [-v.x, -v.y, v.z]

/** THREE.Plane for a ClipPlane, in RAS world. three.js clips the plane's NEGATIVE side:
 * distance = −n·x + offset < 0 ⇔ n·x > offset (the removed side). Use with clipIntersection = true. */
export function clipToThree(c: ClipPlane): THREE.Plane {
  const n = lpsToRas(c.normal_lps)
  const l = n.length() || 1
  return new THREE.Plane(n.clone().multiplyScalar(-1 / l), c.offset_mm / l)
}

/** Is a RAS world point cut away by these planes? (mirror of the shaders' test) */
export function isCut(clip: ClipPlane[], pRas: THREE.Vector3): boolean {
  if (!clip.length) return false
  const p = rasToLps(pRas)
  return clip.every((c) => c.normal_lps[0] * p[0] + c.normal_lps[1] * p[1] + c.normal_lps[2] * p[2] > c.offset_mm)
}

/** Patient directions in LPS (the side a cut removes). */
export const SIDE_LPS: Record<"front" | "back" | "top" | "bottom" | "left" | "right", Vec3> = {
  front: [0, -1, 0], back: [0, 1, 0], top: [0, 0, 1], bottom: [0, 0, -1], left: [1, 0, 0], right: [-1, 0, 0],
}

/** a cut through `at` (LPS) that removes the `side` half */
export function cutAt(side: keyof typeof SIDE_LPS, at: Vec3): ClipPlane {
  const n = SIDE_LPS[side]
  return { normal_lps: [...n], offset_mm: n[0] * at[0] + n[1] * at[1] + n[2] * at[2] }
}

/**
 * NiiVue clip planes ([depth, azimuth, elevation] in its texture "frac" space, see explore3d.ts)
 * → ClipPlanes in LPS mm. NiiVue keeps dot(n_f, f − 0.5) + d >= 0 per plane; without cutaway the
 * removed part is where any plane fails (the view only ever uses one such plane), with cutaway
 * (corner) the removed part is where all planes hold. `frac2mm` maps frac → RAS mm (affine).
 */
export function clipFromNiivue(planes: number[][], cutaway: boolean, frac2mm: (f: Vec3) => ArrayLike<number>,
  daeNormal: (dae: number[]) => Vec3): ClipPlane[] {
  const active = planes.filter((d) => d[0] <= 1)
  if (!active.length) return []
  const o = frac2mm([0, 0, 0])
  const cols = [0, 1, 2].map((i) => { const f: Vec3 = [0, 0, 0]; f[i] = 1; const m = frac2mm(f); return [m[0] - o[0], m[1] - o[1], m[2] - o[2]] })
  // R (frac → mm, columns = cols) and T = o: m = R f + T
  const R = new THREE.Matrix3().set(
    cols[0][0], cols[1][0], cols[2][0],
    cols[0][1], cols[1][1], cols[2][1],
    cols[0][2], cols[1][2], cols[2][2])
  if (Math.abs(R.determinant()) < 1e-9) return []
  const RinvT = R.clone().invert().transpose()
  const T = new THREE.Vector3(o[0], o[1], o[2])
  const toMM = (a: THREE.Vector3, b: number): ClipPlane | null => {
    // removed ⇔ a·f + b > 0 ⇔ (R⁻ᵀa)·m + (b − (R⁻ᵀa)·T) > 0
    const N = a.clone().applyMatrix3(RinvT)
    const L = N.length()
    if (L < 1e-12) return null
    const off = -(b - N.dot(T)) / L
    N.divideScalar(L)
    return { normal_lps: [-N.x, -N.y, N.z], offset_mm: off }
  }
  const out: ClipPlane[] = []
  for (const d of active) {
    const nf = daeNormal(d)
    const n = new THREE.Vector3(nf[0], nf[1], nf[2])
    const half = 0.5 * (n.x + n.y + n.z)
    // kept ⇔ n·f − n·0.5 + d >= 0
    const c = cutaway ? toMM(n, d[0] - half) : toMM(n.clone().negate(), half - d[0])
    if (c) out.push(c)
  }
  return cutaway || out.length <= 1 ? out : out.slice(0, 1)
}
