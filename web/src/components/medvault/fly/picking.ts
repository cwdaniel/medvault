// What a click in a Fly viewport lands on: what the patient sees under the cursor (spec decision 1).
//
// 3D viewports, in order:
//  1. a visible structure mesh (raycast; faded, hidden and cut-away structures are skipped), or a
//     visible slice plane ("Slices" on) when it is nearer;
//  2. otherwise the first point along the ray where the scan's volume render becomes visible at
//     the current window / opacity / cut / Show only (read back from the ray-march shader in pick
//     mode). The scan is drawn over the meshes, so when it is visibly in front of the structure
//     (more than SCAN_IN_FRONT_MM nearer along the ray) the scan point is what is seen and wins.
// Slice viewports (front / top / side): the point on the slice under the cursor.
//
// Spread (structures slid apart): a hit on a structure is where it is drawn (`shown_ras`); its
// true position (`point_ras`, what is measured and saved) is that point with the structure's
// slide taken back off. Structures only slide, so distances on one are unchanged, and between two
// they come out true.
//
// `fast` (the hover marker): the structure hit comes from a 1-pixel GPU pick (engine.meshPickAt)
// instead of the CPU raycast over every triangle, which is fine per click but too slow per mouse
// move; nothing is redrawn on screen.

import * as THREE from "three"
import type { Viewport } from "./engine"
import { SLICE_AXIS } from "./overlays"
import { isCut } from "./state"

export type PickSource = "mesh" | "plane" | "volume"
export type PickHit = {
  /** RAS world mm, in the true anatomy (Spread taken off) */
  point_ras: THREE.Vector3
  /** where it is drawn now (differs from point_ras only on a spread structure) */
  shown_ras: THREE.Vector3
  /** the structure it is on (label id), when on one */
  part?: number
  /** the grown volume it is on (its measurement id), when on one */
  grown?: number
  source: PickSource
  /** the surface normal there (RAS, unit) when known: meshes and slice planes */
  normal_ras?: THREE.Vector3
}

const SCAN_IN_FRONT_MM = 2

/** the point under CSS px (x, y) of the canvas in viewport `vp`, or null (nothing there) */
export function pick(vp: Viewport, x: number, y: number, opts: { fast?: boolean } = {}): PickHit | null {
  const e = vp.engine
  const rc = vp.ray(x, y)
  const box = e.bounds()
  if (vp.mode !== "free") {
    // the slice plane through the crosshair
    const a = SLICE_AXIS[vp.mode]
    const o = rc.ray.origin, d = rc.ray.direction
    const t = (e.crosshairRas.getComponent(a) - o.getComponent(a)) / (d.getComponent(a) || 1e-9)
    const p = o.clone().addScaledVector(d, t)
    p.setComponent(a, e.crosshairRas.getComponent(a))
    if (!box.expandByScalar(1).containsPoint(p)) return null
    return { point_ras: p, shown_ras: p.clone(), source: "plane", normal_ras: new THREE.Vector3().setComponent(a, 1) }
  }

  // 0. a grown volume: drawn over everything, so when it is under the cursor it is what is seen
  const g = e.raycastGrown(vp, x, y)
  if (g) return { point_ras: g.point.clone().sub(g.object.position), shown_ras: g.point, grown: g.id, source: "mesh" }

  let best: PickHit | null = null
  let bestT = Infinity
  const origin = rc.ray.origin
  // 1. structure meshes
  const layer = e.meshes
  if (opts.fast) {
    const h = e.meshPickAt(vp, x, y)
    if (h && layer) { best = { point_ras: layer.toTrue(h.point, h.id), shown_ras: h.point, part: h.id, source: "mesh" }; bestT = h.point.distanceTo(origin) }
  } else if (e.showMeshes && layer) {
    const h = e.raycastMeshes(vp, x, y)
    if (h) {
      const n = h.face ? h.face.normal.clone().transformDirection(h.object.matrixWorld) : undefined
      if (n && n.dot(rc.ray.direction) > 0) n.negate() // towards the viewer (meshes are double sided)
      const id = h.object.userData.labelId as number | undefined
      best = { point_ras: layer.toTrue(h.point, id), shown_ras: h.point.clone(), part: id, source: "mesh", normal_ras: n }
      bestT = h.distance
    }
  }
  // …or a slice plane drawn in 3D, when nearer
  if (e.slicesOn && e.slices) {
    for (const m of ["front", "top", "side"] as const) {
      const a = SLICE_AXIS[m]
      const d = rc.ray.direction.getComponent(a)
      if (Math.abs(d) < 1e-9) continue
      const t = (e.crosshairRas.getComponent(a) - origin.getComponent(a)) / d
      if (t <= 0 || t >= bestT) continue
      const p = origin.clone().addScaledVector(rc.ray.direction, t)
      p.setComponent(a, e.crosshairRas.getComponent(a))
      if (!box.containsPoint(p) || isCut(e.state.clip, p)) continue
      const n = new THREE.Vector3().setComponent(a, d > 0 ? -1 : 1)
      best = { point_ras: p, shown_ras: p.clone(), source: "plane", normal_ras: n }
      bestT = t
    }
  }
  // 2. the scan's rendered surface: where nothing else was hit, or visibly in front of it
  const v = opts.fast ? e.volumeHitQuiet(vp, x, y) : e.volumeHitAt(vp, x, y)
  if (v) {
    const t = v.distanceTo(origin)
    if (!best || t < bestT - SCAN_IN_FRONT_MM) return { point_ras: v, shown_ras: v.clone(), source: "volume" }
  }
  return best
}

/** CSS px (canvas) of a RAS point seen by `vp`, or null when behind the camera / off its rectangle */
export function project(vp: Viewport, p: THREE.Vector3): { x: number; y: number } | null {
  const cam = vp.camera
  cam.updateMatrixWorld()
  const q = p.clone().project(cam)
  if (q.z < -1 || q.z > 1) return null
  const x = vp.rect.x + ((q.x + 1) / 2) * vp.rect.w
  const y = vp.rect.y + ((1 - q.y) / 2) * vp.rect.h
  if (x < vp.rect.x || x > vp.rect.x + vp.rect.w || y < vp.rect.y || y > vp.rect.y + vp.rect.h) return null
  return { x, y }
}
