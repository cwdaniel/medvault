// The body one can turn and tap (web/public/body/*.glb, made by tools/body-models/build.py): one mesh per area, named after it.
// Metres, y up, facing +z, so the patient's left is at +x. In 3D, or flat from the front and the back side by side.

import * as THREE from "three"
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js"
import type { Figure, Spot } from "@/lib/pains-api"

export type Mark = { id: number; figure: Figure; region: string; spot: Spot | null; level: number }
export type Zoom = "body" | "head" | "torso" | "handl" | "handr" | "legs" | "feet"
type On = {
  add: (region: string, spot: Spot) => void
  hover: (at: { region: string; x: number; y: number } | null) => void
  /** what is at the left and at the right of the picture */
  sides: (left: string, right: string) => void
}
type Area = { lit: THREE.MeshStandardMaterial; flat: THREE.MeshBasicMaterial; mesh: THREE.Mesh }
type Body = { group: THREE.Group; areas: Map<string, Area> }

const SIZE: Record<Figure, number> = { male: 1, female: 0.935 }      // as in pains.py
const FOV = 24
const VIEW: Record<Zoom, [number, number, number, number]> = {       // where to look, and how much of the height to show
  body: [0, 0.89, 0, 2.02], head: [0, 1.61, 0, 0.52], torso: [0, 1.2, 0, 0.95], handl: [0.4, 0.84, 0, 0.42], handr: [-0.4, 0.84, 0, 0.42], legs: [0, 0.45, 0, 1.1], feet: [0, 0.08, 0.03, 0.5],
}
const SKIN = [0.8, 0.74, 0.68], MILD = [0.9, 0.5, 0.36], WORST = [0.62, 0.05, 0.03]
const mix = (a: number[], b: number[], t: number) => a.map((v, i) => v + (b[i] - v) * t)
const loaded = new Map<Figure, Promise<THREE.Group>>()

function load(figure: Figure) {
  let it = loaded.get(figure)
  if (!it) {
    it = new GLTFLoader().loadAsync(`/body/body-${figure}.glb`).then((g) => g.scene)
    it.catch(() => loaded.delete(figure))
    loaded.set(figure, it)
  }
  return it
}

/** the edges that only one triangle has: where an area ends */
function outline(g: THREE.BufferGeometry) {
  const index = g.index!.array, p = g.attributes.position.array, seen = new Map<number, [number, number] | null>(), n = p.length / 3
  for (let t = 0; t < index.length; t += 3)
    for (let k = 0; k < 3; k++) {
      const a = index[t + k], b = index[t + ((k + 1) % 3)], key = Math.min(a, b) * n + Math.max(a, b)
      seen.set(key, seen.has(key) ? null : [a, b])
    }
  const out: number[] = []
  for (const e of seen.values()) if (e) for (const i of e) out.push(p[i * 3], p[i * 3 + 1], p[i * 3 + 2])
  return new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(out, 3))
}

export class BodyEngine {
  private renderer: THREE.WebGLRenderer
  private scene = new THREE.Scene()
  private cam = new THREE.PerspectiveCamera(FOV, 1, 0.05, 30)
  private ortho = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 10)
  private ray = new THREE.Raycaster()
  private line = new THREE.LineBasicMaterial({ color: 0x6b4a3c, transparent: true, opacity: 0.42 })
  private bodies = new Map<Figure, Body>()
  private figure: Figure = "female"
  private marks: (Mark & { at: Spot | null })[] = []
  private hovered: string | null = null
  private flat = false
  private zoom: Zoom = "body"
  private yaw = -0.35
  private pitch = 0.05
  private dist = 4.4
  private target = new THREE.Vector3()
  private w = 1
  private h = 1
  private dirty = true
  private frame = 0
  private sides = ""
  private sizes: ResizeObserver
  private stop = new AbortController()

  /** pins: its children have data-id, the id of a mark; they are put where the marks are. Throws without WebGL. */
  constructor(private host: HTMLElement, private canvas: HTMLCanvasElement, private pins: HTMLElement, private on: On) {
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true })
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    const key = new THREE.DirectionalLight(0xfff4e8, 2.1), fill = new THREE.DirectionalLight(0xbfe6e6, 0.9)
    key.position.set(-1.4, 1.6, 1.6); fill.position.set(1.5, 0.6, -1.8)
    for (const l of [key, fill]) { l.target.position.set(0, 0, -1); this.cam.add(l, l.target) }
    this.scene.add(this.cam, new THREE.HemisphereLight(0xffffff, 0x4b7f82, 1.5))
    this.sizes = new ResizeObserver(() => {
      this.w = host.clientWidth || 1; this.h = host.clientHeight || 1
      this.renderer.setSize(this.w, this.h, false)
      this.cam.aspect = this.w / this.h
      this.cam.updateProjectionMatrix()
      this.look()
      this.dirty = false
      this.draw()       // now: the new size has emptied the picture
    })
    this.sizes.observe(host)
    this.listen()
    const loop = () => { this.frame = requestAnimationFrame(loop); if (this.dirty) { this.dirty = false; this.draw() } }
    loop()
  }

  dispose() {
    cancelAnimationFrame(this.frame)
    this.stop.abort()
    this.sizes.disconnect()
    for (const { areas, group } of this.bodies.values()) {
      for (const a of areas.values()) { a.lit.dispose(); a.flat.dispose() }
      group.traverse((o) => { if (o instanceof THREE.LineSegments) o.geometry.dispose() })
    }
    this.line.dispose()
    this.renderer.dispose()
  }

  async show(figure: Figure) {
    this.figure = figure
    if (!this.bodies.has(figure)) {
      const from = await load(figure)
      if (this.stop.signal.aborted || this.bodies.has(figure)) return
      const group = new THREE.Group(), areas = new Map<string, Area>()
      const under = { polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }     // so that the outlines are on top
      from.traverse((o) => {
        if (!(o instanceof THREE.Mesh)) return
        const lit = new THREE.MeshStandardMaterial({ roughness: 0.75, ...under }), flat = new THREE.MeshBasicMaterial(under)
        const mesh = new THREE.Mesh(o.geometry, lit)
        mesh.name = o.name
        areas.set(o.name, { lit, flat, mesh })
        group.add(mesh, new THREE.LineSegments(outline(o.geometry), this.line))
      })
      this.scene.add(group)
      this.bodies.set(figure, { group, areas })
    }
    for (const [f, b] of this.bodies) b.group.visible = f === this.figure
    this.hovered = null
    this.setMarks(this.marks)
    this.look()
  }

  setMarks(marks: Mark[]) {
    this.marks = marks.map((m) => ({ ...m, at: m.spot && m.figure === this.figure ? m.spot : this.anchor(m.region, m.spot && m.spot.p.map((v) => (v * SIZE[this.figure]) / SIZE[m.figure])) }))
    this.paint()
  }

  setFlat(flat: boolean) { this.flat = flat; this.canvas.style.touchAction = flat ? "pan-y" : "none"; this.paint() }

  turn(degrees: number) { this.yaw = (degrees * Math.PI) / 180; this.pitch = 0; this.look() }

  setZoom(zoom: Zoom) { this.zoom = zoom; if (zoom === "feet") this.pitch = 0.5; this.look() }

  /** turn the body until this mark is in view */
  face(id: number | null) {
    const m = this.marks.find((x) => x.id === id)
    if (m?.at && !this.flat && !this.facing(m.at)) { this.yaw = Math.atan2(m.at.n[0], m.at.n[2]); this.pitch = 0 }
    this.dirty = true
  }

  /** a point on the skin of an area: the nearest to `to`, or the middle of it */
  anchor(region: string, to: number[] | null = null): Spot | null {
    const g = this.bodies.get(this.figure)?.areas.get(region)?.mesh.geometry
    if (!g) return null
    const p = g.attributes.position.array, n = g.attributes.normal.array, count = p.length / 3, normal = [0, 0, 0]
    let c = to
    if (!c) {
      const mid = [0, 0, 0]
      for (let i = 0; i < p.length; i++) { mid[i % 3] += p[i] / count; normal[i % 3] += n[i] / count }
      c = mid.map((v, k) => v + normal[k] * 0.02)
    }
    let best = Infinity, at = 0
    for (let i = 0; i < p.length; i += 3) {
      const d = (p[i] - c[0]) ** 2 + (p[i + 1] - c[1]) ** 2 + (p[i + 2] - c[2]) ** 2 - 0.004 * (n[i] * normal[0] + n[i + 1] * normal[1] + n[i + 2] * normal[2])
      if (d < best) { best = d; at = i }
    }
    return { p: [p[at], p[at + 1], p[at + 2]], n: [n[at], n[at + 1], n[at + 2]] }
  }

  // ---- drawing ---------------------------------------------------------------------------------

  private paint() {
    const b = this.bodies.get(this.figure), levels = new Map<string, number>()
    for (const m of this.marks) levels.set(m.region, Math.max(m.level, levels.get(m.region) ?? 0))
    for (const [region, a] of b?.areas ?? []) {
      const level = levels.get(region)
      let c = level == null ? SKIN : mix(MILD, WORST, level / 10)
      if (region === this.hovered) c = mix(c, [1, 1, 1], 0.45)
      a.lit.color.setRGB(c[0], c[1], c[2]); a.flat.color.setRGB(c[0], c[1], c[2])
      a.mesh.material = this.flat ? a.flat : a.lit
    }
    this.dirty = true
  }

  private look() {
    const [x, y, z, height] = VIEW[this.zoom], k = SIZE[this.figure], width = this.zoom === "body" ? 1.02 : this.zoom === "torso" ? 0.8 : height
    this.target.set(x * k * (k < 1 ? 0.93 : 1), y * k, z * k)
    this.dist = (Math.max(height * (this.zoom === "body" ? 1.13 : 1), width / (this.w / this.h)) * k) / 2 / Math.tan((FOV * Math.PI) / 360)
    this.dirty = true
  }

  private facing(at: Spot) {
    const e = this.cam.position.toArray()
    return at.n.reduce((sum, v, i) => sum + v * (e[i] - at.p[i]), 0) > 0
  }

  /** the flat view of one side takes half of the width */
  private aim(back: boolean) {
    const k = SIZE[this.figure], h = Math.max((1.86 * k * this.h) / Math.max(this.h - 90, 60), (1.0 * k) / (this.w / 2 / this.h)), w = (h * this.w) / 2 / this.h
    const y = 0.89 * k - (30 / this.h) * h, o = this.ortho
    o.left = -w / 2; o.right = w / 2; o.top = h / 2; o.bottom = -h / 2
    o.position.set(0, y, back ? -3 : 3)
    o.lookAt(0, y, 0)
    o.updateProjectionMatrix()
    o.updateMatrixWorld()
  }

  private draw() {
    const { renderer: r, w, h } = this, at = new THREE.Vector3()
    const pin = (m: Mark, x: number, y: number, seen: boolean) => {
      const el = this.pins.querySelector<HTMLElement>(`[data-id="${m.id}"]`)
      if (el) { el.style.visibility = seen ? "visible" : "hidden"; el.style.left = `${x}px`; el.style.top = `${y}px` }
    }
    let sides: [string, string] = ["Front", "Back"]
    if (this.flat) {
      r.setScissorTest(true)
      for (const back of [false, true]) {
        const left = back ? w / 2 : 0
        this.aim(back)
        r.setViewport(left, 0, w / 2, h)
        r.setScissor(left, 0, w / 2, h)
        r.render(this.scene, this.ortho)
        for (const m of this.marks) if (m.at && m.at.n[2] < 0 === back) {
          at.fromArray(m.at.p).project(this.ortho)
          pin(m, left + (((at.x + 1) / 2) * w) / 2, ((1 - at.y) / 2) * h, true)
        }
      }
    } else {
      r.setScissorTest(false)
      r.setViewport(0, 0, w, h)
      const c = this.cam, up = Math.cos(this.pitch)
      c.position.set(this.target.x + Math.sin(this.yaw) * up * this.dist, this.target.y + Math.sin(this.pitch) * this.dist, this.target.z + Math.cos(this.yaw) * up * this.dist)
      c.lookAt(this.target)
      c.updateMatrixWorld()
      r.render(this.scene, c)
      for (const m of this.marks) if (m.at) {
        at.fromArray(m.at.p).project(c)
        pin(m, ((at.x + 1) / 2) * w, ((1 - at.y) / 2) * h, this.facing(m.at) && Math.abs(at.x) < 1 && Math.abs(at.y) < 1)
      }
      const turned = Math.cos(this.yaw)
      sides = turned > 0.35 ? ["Right side", "Left side"] : turned < -0.35 ? ["Left side", "Right side"] : ["", ""]
    }
    if (sides.join() !== this.sides) { this.sides = sides.join(); this.on.sides(...sides) }
  }

  // ---- fingers and mouse ------------------------------------------------------------------------

  private hit(e: PointerEvent) {
    const box = this.canvas.getBoundingClientRect(), x = e.clientX - box.left, y = e.clientY - box.top, b = this.bodies.get(this.figure)
    if (!b) return null
    let c: THREE.Camera = this.cam, nx = (x / this.w) * 2 - 1
    if (this.flat) {
      const back = x > this.w / 2
      this.aim(back)
      c = this.ortho
      nx = ((x - (back ? this.w / 2 : 0)) / (this.w / 2)) * 2 - 1
    }
    this.ray.setFromCamera(new THREE.Vector2(nx, 1 - (y / this.h) * 2), c)
    const h = this.ray.intersectObjects([...b.areas.values()].map((a) => a.mesh), false)[0]
    return h?.face ? { region: h.object.name, x, y, spot: { p: h.point.toArray(), n: h.face.normal.toArray() } } : null
  }

  private hover(region: string | null) { if (region !== this.hovered) { this.hovered = region; this.paint() } }

  private listen() {
    const g = this.canvas, down = new Map<number, [number, number]>(), how = { signal: this.stop.signal }
    let moved = 0, gap = 0, over: PointerEvent | null = null
    const zoom = (by: number) => { this.dist = Math.min(9, Math.max(0.6, this.dist * by)); this.dirty = true }
    const slide = (dx: number, dy: number) => {
      const s = (this.dist * Math.tan((FOV * Math.PI) / 360) * 2) / this.h / (down.size || 1)
      this.target.x -= dx * s * Math.cos(this.yaw)
      this.target.z += dx * s * Math.sin(this.yaw)
      this.target.y = Math.min(1.8, Math.max(0, this.target.y + dy * s))
    }
    g.addEventListener("pointerdown", (e) => {
      g.setPointerCapture(e.pointerId)
      down.set(e.pointerId, [e.clientX, e.clientY])
      moved = down.size === 1 ? 0 : 99
      gap = 0
      this.on.hover(null)
    }, how)
    g.addEventListener("pointermove", (e) => {
      const was = down.get(e.pointerId)
      if (!was) {
        if (e.pointerType !== "mouse") return
        if (!over) requestAnimationFrame(() => {
          const h = over && !this.stop.signal.aborted ? this.hit(over) : null
          over = null
          this.hover(h?.region ?? null)
          g.style.cursor = h ? "pointer" : "grab"
          this.on.hover(h)
        })
        over = e
        return
      }
      const dx = e.clientX - was[0], dy = e.clientY - was[1]
      down.set(e.pointerId, [e.clientX, e.clientY])
      moved += Math.abs(dx) + Math.abs(dy)
      if (this.flat) return
      if (down.size === 2) {
        const [a, b] = [...down.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1])
        if (gap && d) zoom(gap / d)
        gap = d
        slide(dx, dy)
      } else if (e.buttons & 2 || e.shiftKey) slide(dx, dy)
      else if (moved > 5) {
        this.yaw -= dx * 0.009
        this.pitch = Math.min(1.35, Math.max(-1.35, this.pitch + dy * 0.007))
      }
      this.dirty = true
    }, how)
    g.addEventListener("pointerup", (e) => {
      down.delete(e.pointerId)
      gap = 0
      const h = moved < 6 && e.button === 0 ? this.hit(e) : null
      if (h) this.on.add(h.region, h.spot)
    }, how)
    g.addEventListener("pointercancel", (e) => { down.delete(e.pointerId); gap = 0; moved = 99 }, how)
    g.addEventListener("pointerleave", () => { over = null; this.hover(null); this.on.hover(null) }, how)
    g.addEventListener("contextmenu", (e) => e.preventDefault(), how)
    g.addEventListener("wheel", (e) => { if (!this.flat) { e.preventDefault(); zoom(Math.exp(e.deltaY * 0.001)) } }, { ...how, passive: false })
  }
}
