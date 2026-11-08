// Things drawn over the scan in the Fly view: scan tags (a sphere at the point, a line along the
// outline, from /api/series/{uid}/tags3d via tags3d.ts's marksFrom: RAS already), the slice
// planes (front / top / side through the shared crosshair) and their crosshair lines, and the
// text of the controls hint ("?").

import * as THREE from "three"
import type { Mark3D } from "../tags3d"

export type SliceMode = "front" | "top" | "side"
/** the RAS axis each slice is perpendicular to (front = coronal, top = axial, side = sagittal) */
export const SLICE_AXIS: Record<SliceMode, 0 | 1 | 2> = { side: 0, front: 1, top: 2 }
/** the 3D Slicer colours, as in explore3d.ts: axial red, coronal green, sagittal yellow */
export const SLICE_RGB: Record<SliceMode, number> = { top: 0xeb5050, front: 0x5ac86e, side: 0xebc846 }
export const SLICE_NAME: Record<SliceMode, string> = { front: "Front (coronal)", top: "Top (axial)", side: "Side (sagittal)" }

/** three.js layers: 0 = everything, 1 = only in 3D viewports, 2+ = only in that slice viewport */
export const LAYER_3D = 1
export const LAYER_SLICE: Record<SliceMode, number> = { front: 2, top: 3, side: 4 }

/** tag markers; sizes scale with the scan (`scale` = its largest extent, mm), like tags3d.ts */
export function tagsGroup(marks: Mark3D[], scale: number, focus: number | null = null): THREE.Group {
  const g = new THREE.Group()
  g.name = "tags"
  const r = Math.max(1.5, scale * 0.013)
  const sphere = new THREE.IcosahedronGeometry(1, 2)
  for (const m of marks) {
    const rgb = m.mapped ? m.rgb.map((c) => Math.round(c * 0.55 + 255 * 0.45)) : m.rgb
    const color = new THREE.Color(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255)
    const k = (m.mapped ? 0.75 : 1) * (focus === m.id ? 1.35 : 1)
    const s = new THREE.Mesh(sphere, new THREE.MeshPhongMaterial({ color, shininess: 40 }))
    s.position.set(m.point[0], m.point[1], m.point[2])
    s.scale.setScalar(r * k)
    s.userData = { tagId: m.id, title: m.title, mapped: m.mapped }
    s.name = `tag ${m.id}`
    g.add(s)
    if (m.outline) {
      const geo = new THREE.BufferGeometry().setFromPoints(m.outline.map((p) => new THREE.Vector3(p[0], p[1], p[2])))
      const line = new THREE.LineLoop(geo, new THREE.LineBasicMaterial({ color, depthTest: true }))
      line.userData = { tagId: m.id }
      g.add(line)
    }
  }
  return g
}

export function disposeGroup(g: THREE.Object3D) {
  const geos = new Set<THREE.BufferGeometry>(), mats = new Set<THREE.Material>()
  g.traverse((o) => {
    const m = o as THREE.Mesh
    if (m.geometry) geos.add(m.geometry)
    if (m.material) for (const x of Array.isArray(m.material) ? m.material : [m.material]) mats.add(x)
  })
  for (const x of geos) x.dispose()
  for (const x of mats) x.dispose()
  g.removeFromParent()
}

/**
 * The three slice planes through the crosshair. Each mode has two copies sharing geometry:
 * one for 3D viewports (writes depth, so the volume rays stop at it; layer LAYER_3D, shown when
 * "Slices" is on) and one for its own slice viewport (no depth write: the structures in the
 * slab around it draw over it; layer LAYER_SLICE[mode]). Plus crosshair lines in each slice view.
 */
export class SlicePlanes {
  readonly group = new THREE.Group()
  private planes3d: Record<SliceMode, THREE.Mesh>
  private planes2d: Record<SliceMode, THREE.Mesh>
  private lines: Record<SliceMode, THREE.LineSegments>
  private frames: Record<SliceMode, THREE.LineSegments>
  private box: THREE.Box3

  constructor(box: THREE.Box3, mat3d: THREE.Material, mat2d: THREE.Material) {
    this.box = box.clone()
    const size = box.getSize(new THREE.Vector3())
    const mk = <T>(f: (m: SliceMode) => T) => ({ front: f("front"), top: f("top"), side: f("side") })
    const geo = mk((m) => {
      // a quad through the origin perpendicular to the axis, big enough for the whole box
      const a = SLICE_AXIS[m], u = (a + 1) % 3, v = (a + 2) % 3
      const half = [size.x * 0.51, size.y * 0.51, size.z * 0.51]
      const pos: number[] = []
      for (const [su, sv] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
        const p = [0, 0, 0]
        p[u] = su * half[u]; p[v] = sv * half[v]
        pos.push(p[0], p[1], p[2])
      }
      const g = new THREE.BufferGeometry()
      g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3))
      g.setIndex([0, 1, 2, 0, 2, 3])
      g.computeBoundingSphere()
      return g
    })
    this.planes3d = mk((m) => { const p = new THREE.Mesh(geo[m], mat3d); p.layers.set(LAYER_3D); p.name = `slice-3d-${m}`; return p })
    this.planes2d = mk((m) => { const p = new THREE.Mesh(geo[m], mat2d); p.layers.set(LAYER_SLICE[m]); p.renderOrder = -10; p.name = `slice-2d-${m}`; return p })
    this.lines = mk((m) => {
      const l = new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ vertexColors: true, depthTest: false, transparent: true, opacity: 0.85 }))
      l.layers.set(LAYER_SLICE[m]); l.renderOrder = 10; l.frustumCulled = false
      return l
    })
    this.frames = mk((m) => {
      const l = new THREE.LineSegments(new THREE.EdgesGeometry(geo[m]), new THREE.LineBasicMaterial({ color: SLICE_RGB[m] }))
      l.layers.set(LAYER_3D)
      return l
    })
    for (const m of ["front", "top", "side"] as SliceMode[]) this.group.add(this.planes3d[m], this.planes2d[m], this.lines[m], this.frames[m])
    this.group.name = "slice planes"
  }

  /** move the planes (and lines) to the crosshair, RAS */
  setCrosshair(c: THREE.Vector3) {
    const b = this.box
    for (const m of ["front", "top", "side"] as SliceMode[]) {
      const a = SLICE_AXIS[m]
      const centre = b.getCenter(new THREE.Vector3())
      centre.setComponent(a, c.getComponent(a))
      this.planes3d[m].position.copy(centre)
      this.planes2d[m].position.copy(centre)
      this.frames[m].position.copy(centre)
      // the other two planes' traces in this slice, in their colours
      const pts: number[] = [], cols: number[] = []
      for (const o of ["front", "top", "side"] as SliceMode[]) {
        if (o === m) continue
        const ao = SLICE_AXIS[o], along = 3 - a - ao
        const p0 = c.clone(), p1 = c.clone()
        p0.setComponent(along, b.min.getComponent(along)); p1.setComponent(along, b.max.getComponent(along))
        pts.push(p0.x, p0.y, p0.z, p1.x, p1.y, p1.z)
        const col = new THREE.Color(SLICE_RGB[o])
        cols.push(col.r, col.g, col.b, col.r, col.g, col.b)
      }
      const g = this.lines[m].geometry
      g.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3))
      g.setAttribute("color", new THREE.Float32BufferAttribute(cols, 3))
      g.computeBoundingSphere()
    }
  }

  /** which slice planes the 3D viewports show */
  show3d(on: boolean) {
    for (const m of ["front", "top", "side"] as SliceMode[]) { this.planes3d[m].visible = on; this.frames[m].visible = on }
  }

  /** the slice planes 3D viewports may hit (for picking later) */
  get meshes3d() { return Object.values(this.planes3d) }

  dispose() { disposeGroup(this.group) }
}

/** the "?" overlay: what each control does */
export const CONTROLS_HINT: { keys: string; what: string }[] = [
  { keys: "Right mouse + move", what: "look around" },
  { keys: "W A S D", what: "fly (hold right mouse, or click the view first)" },
  { keys: "Q / E", what: "down / up · right mouse + scroll: speed" },
  { keys: "Alt + left drag", what: "orbit the point under the cursor" },
  { keys: "Middle drag", what: "pan · scroll: forward / back" },
  { keys: "F", what: "frame the shown structures" },
  { keys: "Clear in front", what: "cut away what is between you and the spot (toolbar slider)" },
  { keys: "Click a structure", what: "its name, volume and Close up (point at one to name it)" },
  { keys: "Spread", what: "slide the structures apart; measurements stay true size (toolbar slider)" },
  { keys: "Slice views", what: "click: crosshair · scroll: slice · Ctrl+scroll: zoom" },
  { keys: "Touch", what: "drag: orbit · pinch: closer / further · two fingers: pan · tap: pick / place a point" },
  { keys: "?", what: "hide / show this help" },
]
