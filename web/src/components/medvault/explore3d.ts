// Geometry for the 3D view's "Explore" tools (cutaway clip planes, linked cut, slice planes).
// Pure functions: no React, no NiiVue instance — view3d.tsx feeds them NiiVue's numbers.
//
// NiiVue 0.69 clip-plane semantics (read from build/niivue/index.js, VolumeRenderer.ts +
// the render shaders' clipSampleRange):
//  - The ray caster works in texture "frac" space: the volume box is the unit cube 0..1 on each
//    axis, axes in NiiVue's RAS-reoriented grid (frac x+ = patient Right, y+ = Anterior,
//    z+ = Superior), centre 0.5. Not millimetres: a 200×200×140 mm box is still a unit cube.
//  - A plane [depth, azimuth, elevation] becomes n = sph2cartDeg(azimuth + 180, elevation),
//    sph2cartDeg(a, e) = [cos(-e)·cos(a-90), cos(-e)·sin(a-90), sin(-e)], and the KEPT side is
//    dot(n, p - 0.5) + depth >= 0. depth > 1 (NiiVue uses 2) disables the plane. Up to 6 planes.
//  - Several planes: the kept region is the intersection of their kept sides. With
//    opts.isClipPlanesCutaway the meaning inverts: that intersection is REMOVED instead — which
//    is what an octant ("corner") cut needs.
//  - opts.isClipAllVolumes: overlays (our organ labels, volume 1) are clipped too; NiiVue's
//    default (false) would leave the labels floating whole in the cut-away part.
// Rather than reason in NiiVue's azimuth convention we build the plane normal we want in frac
// space and invert sph2cartDeg exactly (toDAE below).

export type Vec3 = [number, number, number]
export type Axis = "sagittal" | "coronal" | "axial"
/** index of an axis in RAS / frac order */
export const AXIS_INDEX: Record<Axis, 0 | 1 | 2> = { sagittal: 0, coronal: 1, axial: 2 }
export const AXES: Axis[] = ["axial", "coronal", "sagittal"]

export type Explore = {
  /** a cut is applied */
  cut: boolean
  /** cut direction, anatomical: az 0 = from the front, 90 = from the patient's LEFT, -90 = from
   * the patient's right, ±180 = from the back; el 90 = from the top, -90 = from below */
  az: number
  el: number
  /** free cut depth 0..1: 0 = at the surface (nothing removed), 1 = through the far side */
  depth: number
  /** keep the other half (cut from the opposite side) */
  flip: boolean
  /** tie the cut to the current slice (crosshair) instead of the free Depth */
  linked: boolean
  /** linked only: three planes at the crosshair remove one octant */
  corner: boolean
  /** corner only: which octant is removed, ±1 per RAS axis (+1 = R / A / S side) */
  octant: Vec3
  /** slice planes drawn inside the 3D render */
  planes: Record<Axis, boolean>
  planeOpacity: number
}

export const EXPLORE_DEFAULT: Explore = {
  cut: false, az: 0, el: 0, depth: 0.5, flip: false, linked: false, corner: false, octant: [1, 1, 1],
  planes: { axial: false, coronal: false, sagittal: false }, planeOpacity: 0.4,
}

export const PRESETS = {
  front: { az: 0, el: 0, axis: "coronal" as Axis },
  side: { az: 90, el: 0, axis: "sagittal" as Axis },
  top: { az: 0, el: 90, axis: "axial" as Axis },
}
export type Preset = keyof typeof PRESETS

/** plane colours (RGB 0-255) — the 3D Slicer convention: axial red, coronal green, sagittal yellow */
export const PLANE_RGB: Record<Axis, Vec3> = { axial: [235, 80, 80], coronal: [90, 200, 110], sagittal: [235, 200, 70] }

/** NiiVue's "no clip plane" */
export const NO_CLIP: number[][] = [[2, 0, 0]]

const D2R = Math.PI / 180
const norm = (v: Vec3): Vec3 => {
  const l = Math.hypot(v[0], v[1], v[2]) || 1
  return [v[0] / l, v[1] / l, v[2] / l]
}

/** RAS unit vector pointing to the side that is cut away. */
export function cutDir(e: Pick<Explore, "az" | "el" | "flip">): Vec3 {
  const c = Math.cos(e.el * D2R)
  const v: Vec3 = [-c * Math.sin(e.az * D2R), c * Math.cos(e.az * D2R), Math.sin(e.el * D2R)]
  return e.flip ? [-v[0], -v[1], -v[2]] : v
}

/** which preset (if any) the free direction currently matches */
export function presetOf(e: Pick<Explore, "az" | "el">): Preset | null {
  if (Math.abs(e.el - 90) < 0.5) return "top"
  for (const p of ["front", "side"] as const) {
    if (Math.abs(e.el - PRESETS[p].el) < 0.5 && Math.abs(((e.az - PRESETS[p].az + 540) % 360) - 180) < 0.5) return p
  }
  return null
}

/** the anatomical axis closest to the (un-flipped) cut direction */
export function dominantAxis(e: Pick<Explore, "az" | "el">): Axis {
  const v = cutDir({ ...e, flip: false }).map(Math.abs)
  return v[2] >= v[0] && v[2] >= v[1] ? "axial" : v[0] > v[1] ? "sagittal" : "coronal"
}

/** [depth, azimuth, elevation] for NiiVue whose kept side is dot(n, p-0.5) + d >= 0 (n in frac space). */
export function toDAE(n: Vec3, d: number): number[] {
  const u = norm(n)
  const elev = -Math.asin(Math.max(-1, Math.min(1, u[2]))) / D2R
  const azi = Math.atan2(u[1], u[0]) / D2R - 90
  return [d, azi, elev]
}

/** Inverse of toDAE: NiiVue's own plane normal for a [d, azi, elev] (isRemoved mirrors its shader test with it). */
export function daeNormal(dae: number[]): Vec3 {
  const phi = -dae[2] * D2R, th = ((dae[1] + 180 - 90) % 360) * D2R
  return [Math.cos(phi) * Math.cos(th), Math.cos(phi) * Math.sin(th), Math.sin(phi)]
}

/** direction (RAS, mm) → plane normal in frac space. extMM = the box size in mm per axis. */
function fracNormal(dirRAS: Vec3, extMM: Vec3): Vec3 {
  return norm([dirRAS[0] * extMM[0], dirRAS[1] * extMM[1], dirRAS[2] * extMM[2]])
}

/** One free cut plane: remove the dirRAS side; t = 0 surface .. 1 through the far side. */
export function freePlane(dirRAS: Vec3, t: number, extMM: Vec3): number[] {
  const nf = fracNormal(dirRAS, extMM)
  const h = 0.5 * (Math.abs(nf[0]) + Math.abs(nf[1]) + Math.abs(nf[2])) // half-extent of the cube along nf
  // removed: dot(nf, p-0.5) > s  ⇔  kept: dot(-nf, p-0.5) + s >= 0
  return toDAE([-nf[0], -nf[1], -nf[2]], h * (1 - 2 * t))
}

/** Linked cut along one axis at the crosshair (frac); `sign` = +1 removes the R / A / S side. */
export function slicePlane(axis: Axis, sign: number, cross: Vec3): number[] {
  const i = AXIS_INDEX[axis]
  const n: Vec3 = [0, 0, 0]
  n[i] = -sign // kept side points away from the removed one
  // kept: -sign·(p_i - 0.5) + d >= 0 with the boundary at p_i = c  →  d = sign·(c - 0.5)
  return toDAE(n, sign * (cross[i] - 0.5))
}

/** Corner cut (use with isClipPlanesCutaway): the planes' kept sides intersect in the octant to remove. */
export function cornerPlanes(cross: Vec3, octant: Vec3): number[][] {
  return [0, 1, 2].map((i) => {
    const n: Vec3 = [0, 0, 0]
    n[i] = octant[i]
    return toDAE(n, -octant[i] * (cross[i] - 0.5)) // octant[i]·(p_i - c_i) >= 0
  })
}

/** Depth slider value 0..1 for a linked cut, from the crosshair. */
export function linkedDepth(e: Explore, cross: Vec3): number {
  if (e.corner) return (e.octant[0] > 0 ? 1 - cross[0] : cross[0]) / 3 + (e.octant[1] > 0 ? 1 - cross[1] : cross[1]) / 3 + (e.octant[2] > 0 ? 1 - cross[2] : cross[2]) / 3
  const axis = dominantAxis(e), i = AXIS_INDEX[axis], sign = Math.sign(cutDir(e)[i]) || 1
  return sign > 0 ? 1 - cross[i] : cross[i]
}

/** Crosshair (frac) for a linked Depth slider value — only the cut axis (or, for a corner, the
 * diagonal toward the removed octant) moves. */
export function crossForDepth(e: Explore, cross: Vec3, t: number): Vec3 {
  const out: Vec3 = [...cross]
  const at = (sign: number) => (sign > 0 ? 1 - t : t)
  if (e.corner) return [at(e.octant[0]), at(e.octant[1]), at(e.octant[2])]
  const i = AXIS_INDEX[dominantAxis(e)]
  out[i] = at(Math.sign(cutDir(e)[i]) || 1)
  return out
}

/** All clip planes for the current state, and whether NiiVue's cutaway mode is needed. */
export function clipPlanesFor(e: Explore, cross: Vec3, extMM: Vec3): { planes: number[][]; cutaway: boolean } {
  if (!e.cut) return { planes: NO_CLIP, cutaway: false }
  if (e.linked && e.corner) return { planes: cornerPlanes(cross, e.octant), cutaway: true }
  if (e.linked) {
    const axis = dominantAxis(e), i = AXIS_INDEX[axis]
    return { planes: [slicePlane(axis, Math.sign(cutDir(e)[i]) || 1, cross)], cutaway: false }
  }
  return { planes: [freePlane(cutDir(e), e.depth, extMM)], cutaway: false }
}

/** Is a frac point inside the part the cut removes? (mirror of the shader's test) */
export function isRemoved(p: Vec3, planes: number[][], cutaway: boolean): boolean {
  const active = planes.filter((d) => d[0] <= 1)
  if (!active.length) return false
  const keptByAll = active.every((d) => {
    const n = daeNormal(d)
    return n[0] * (p[0] - 0.5) + n[1] * (p[1] - 0.5) + n[2] * (p[2] - 0.5) + d[0] >= 0
  })
  return cutaway ? keptByAll : !keptByAll
}

/** Unit RAS vector from the volume toward NiiVue's 3D camera (renderAzimuth / renderElevation):
 * azimuth 180 = viewed from the front, 90 = from the patient's left, 0 = from behind. Derived
 * from calculateModelMatrix / calculateRayDirection in NiiVue 0.69 (VolumeRenderer.ts). */
export function cameraDir(azimuth: number, elevation: number): Vec3 {
  const c = Math.cos(elevation * D2R)
  return [-Math.sin(azimuth * D2R) * c, -Math.cos(azimuth * D2R) * c, Math.sin(elevation * D2R)]
}

/** the octant that faces the camera (the corner a viewer would want removed) */
export function facingOctant(azimuth: number, elevation: number): Vec3 {
  const v = cameraDir(azimuth, elevation)
  return [v[0] >= 0 ? 1 : -1, v[1] >= 0 ? 1 : -1, v[2] >= 0 ? 1 : -1]
}

/** Plain-language side names for the removed half (RAS sign per axis). */
export function sideName(axis: Axis, sign: number): string {
  if (axis === "axial") return sign > 0 ? "top" : "bottom"
  if (axis === "coronal") return sign > 0 ? "front" : "back"
  return sign > 0 ? "patient's right" : "patient's left"
}

/**
 * Triangles for the slice planes drawn inside the 3D render: per plane a translucent fill plus a
 * brighter frame, both faces (NiiVue culls back faces). Corners are frac → mm through NiiVue's
 * own frac2mm, so the planes sit exactly where the 2D slices are (also for oblique scans).
 * `frameOnly` axes (those a linked cut lies on) get only the frame, so the cut face keeps its
 * true scan intensities.
 */
export function planeMesh(
  axes: Axis[], cross: Vec3, frac2mm: (f: Vec3) => ArrayLike<number>, frameOnly: Axis[],
): { pts: Float32Array; tris: Uint32Array; rgba: Uint8Array } | null {
  const pts: number[] = [], tris: number[] = [], rgba: number[] = []
  const quad = (corners: Vec3[], rgb: Vec3, a: number) => {
    // two copies of the quad, opposite windings, separate vertices (so normals don't cancel)
    for (const flipW of [false, true]) {
      const base = pts.length / 3
      for (const c of corners) {
        const m = frac2mm(c)
        pts.push(m[0], m[1], m[2])
        rgba.push(rgb[0], rgb[1], rgb[2], a)
      }
      if (flipW) tris.push(base, base + 2, base + 1, base, base + 3, base + 2)
      else tris.push(base, base + 1, base + 2, base, base + 2, base + 3)
    }
  }
  for (const axis of axes) {
    const i = AXIS_INDEX[axis], j = (i + 1) % 3, k = (i + 2) % 3
    const at = (u: number, v: number): Vec3 => {
      const f: Vec3 = [0, 0, 0]
      f[i] = cross[i]; f[j] = u; f[k] = v
      return f
    }
    const rgb = PLANE_RGB[axis]
    const dim: Vec3 = [Math.round(rgb[0] * 0.55), Math.round(rgb[1] * 0.55), Math.round(rgb[2] * 0.55)]
    const w = 0.012 // frame width, fraction of the box
    if (!frameOnly.includes(axis)) quad([at(w, w), at(1 - w, w), at(1 - w, 1 - w), at(w, 1 - w)], dim, 255)
    quad([at(0, 0), at(1, 0), at(1, w), at(0, w)], rgb, 255)
    quad([at(0, 1 - w), at(1, 1 - w), at(1, 1), at(0, 1)], rgb, 255)
    quad([at(0, w), at(w, w), at(w, 1 - w), at(0, 1 - w)], rgb, 255)
    quad([at(1 - w, w), at(1, w), at(1, 1 - w), at(1 - w, 1 - w)], rgb, 255)
  }
  if (!tris.length) return null
  return { pts: new Float32Array(pts), tris: new Uint32Array(tris), rgba: new Uint8Array(rgba) }
}
