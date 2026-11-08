// The Fly view's three.js engine: one WebGLRenderer, 1–4 viewports cut out of one canvas with
// scissor rectangles (so the GPU holds one copy of the scan), each with its own camera.
//
// Per viewport and frame:
//  1. scene pass → an offscreen target (colour + depth texture): structure meshes, tags, slice
//     planes, crosshair lines (layers pick what each viewport mode shows);
//  2. screen: copy that colour into the viewport, then (3D viewports) the ray-marched scan on top,
//     its rays stopping at the scene depth, so the scan and the meshes occlude each other
//     correctly and meshes inside the scan show through where the scan is see-through.
// Render on demand (render() asks for a frame); a dynamic render scale between 0.5 and 1.0
// steps down by 0.125 when the frame time averages > 33 ms over 30 frames (and back up when it
// averages < 18 ms).
//
// World space = RAS mm (= (−x, −y, z) of DICOM LPS). The public camera API speaks LPS.

import * as THREE from "three"
import { layoutRects, rectAt, viewportCount, type LayoutKind, type Rect } from "./layout"
import { FLY_DEFAULT, clipToThree, lpsToRas, rasToLps, type FlyState, type Vec3 } from "./state"
import { VolumeRender, type PreparedLabels, type PreparedVolume } from "./volume-render"
import { LAYER_3D, LAYER_SLICE, SLICE_AXIS, SlicePlanes, disposeGroup, tagsGroup, type SliceMode } from "./overlays"
import { INSIDE_OPACITY, type MeshLayer } from "./mesh-layer"
import type { Mark3D } from "../tags3d"
import { fadeGain, type OnlyMode } from "../show-only"

// colours are used as given (sRGB bytes straight to the screen), in every pass alike: the
// offscreen scene pass is copied to the screen by our own shader, so no colour-space step may
// differ between the two
THREE.ColorManagement.enabled = false

export type ViewMode = "free" | SliceMode
/**
 * A viewport camera in LPS. `mode` (filled by getCameraLPS) says which camera it is: a slice
 * view's camera is defined by the plane point (target_lps), ortho_height_mm and the shared
 * crosshair; setCameraLPS on a viewport in another mode applies what fits that mode (a free
 * camera on a slice viewport only re-centres it). Restore the layout/modes first.
 */
export type CameraLPS = { position_lps: Vec3; target_lps: Vec3; up_lps: Vec3; fov_deg: number; ortho_height_mm?: number; mode?: ViewMode }
export const SPEED_DEFAULT = 40 // mm/s
export const FOV = 50
export const RENDER_SCALE_MIN = 0.5
/** cut planes the GPU structure pick applies (more are ignored there) */
const MAX_PICK_PLANES = 8
const SLAB_MM = 0.75 // half-thickness of the structures drawn in a slice view
/** packed picks (no renderable float format): distances up to this many mm, 24 bits */
const PICK_RANGE_MM = 4096

const FREE_UP = new THREE.Vector3(0, 0, 1) // superior

export class Viewport {
  readonly index: number
  readonly engine: Engine
  readonly persp: THREE.PerspectiveCamera
  readonly ortho: THREE.OrthographicCamera
  mode: ViewMode = "free"
  /** CSS px within the canvas */
  rect: Rect = { x: 0, y: 0, w: 1, h: 1 }
  /** the point the camera looks at (orbit / pan / dolly pivot), RAS world */
  readonly target = new THREE.Vector3()
  /** slice views: the plane point at the view centre (its axis component follows the crosshair) */
  readonly sliceCentre = new THREE.Vector3()
  /** slice views: visible height, mm */
  sliceHeight = 200
  /** fly speed, mm/s */
  speed = SPEED_DEFAULT
  /** keyboard and mouse act on this viewport (the one under the cursor) */
  active = false
  /** structures this camera is inside (drawn see-through, not picked); see updateInside */
  inside = new Set<number>()
  private insideAt = new THREE.Vector3(Infinity, 0, 0)
  private insideLayer: MeshLayer | null = null
  private insideTime = 0
  private insideTimer: ReturnType<typeof setTimeout> | undefined

  /** recompute `inside` when the camera moved ≥ 1 mm (at most every 120 ms while flying; the
   * last position is always caught up) */
  updateInside() {
    const layer = this.engine.meshes
    if (this.mode !== "free" || !layer || !this.engine.showMeshes) { this.inside.clear(); return }
    const p = this.persp.position
    if (layer === this.insideLayer && p.distanceToSquared(this.insideAt) < 1) return
    const now = performance.now()
    if (now - this.insideTime < 120) {
      clearTimeout(this.insideTimer)
      this.insideTimer = setTimeout(() => this.engine.render(), 130)
      return
    }
    this.insideTime = now
    this.insideAt.copy(p)
    this.insideLayer = layer
    this.inside = layer.enclosing(p)
  }
  /** the Show only / mesh state changed: recompute on the next frame */
  resetInside() { this.insideLayer = null; this.insideTime = 0 }

  constructor(engine: Engine, index: number) {
    this.engine = engine
    this.index = index
    this.persp = new THREE.PerspectiveCamera(FOV, 1, 0.5, 4000)
    this.persp.up.copy(FREE_UP)
    this.ortho = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 10000)
  }

  get camera(): THREE.PerspectiveCamera | THREE.OrthographicCamera { return this.mode === "free" ? this.persp : this.ortho }

  requestRender() { this.engine.render() }

  setMode(m: ViewMode) {
    if (m === this.mode) return
    this.mode = m
    if (m !== "free") {
      const b = this.engine.bounds()
      this.sliceCentre.copy(b.getCenter(new THREE.Vector3()))
      const s = b.getSize(new THREE.Vector3())
      const a = SLICE_AXIS[m], u = (a + 1) % 3, v = (a + 2) % 3
      const aspect = this.rect.w / Math.max(1, this.rect.h)
      const hU = s.getComponent(u), hV = s.getComponent(v)
      // up is S for front/side, A for top: the screen-vertical extent
      const vert = m === "top" ? s.y : s.z, horiz = m === "side" ? s.y : s.x
      this.sliceHeight = Math.max(vert, horiz / aspect, Math.min(hU, hV)) * 1.08
    }
    this.updateCamera()
    this.engine.render()
  }

  /** place the camera for its mode (slice views: from the crosshair and the pan / zoom) */
  updateCamera() {
    const aspect = this.rect.w / Math.max(1, this.rect.h)
    if (this.mode === "free") {
      this.persp.aspect = aspect
      this.persp.updateProjectionMatrix()
      return
    }
    const e = this.engine, b = e.bounds()
    const dist = Math.max(500, b.getSize(new THREE.Vector3()).length() * 2)
    const c = this.sliceCentre.clone()
    const a = SLICE_AXIS[this.mode]
    c.setComponent(a, e.crosshairRas.getComponent(a))
    // radiological convention, like the 2D viewer: front = seen from the front (patient's right on
    // screen left), top = seen from the feet (anterior up), side = seen from the patient's left
    const o = this.ortho
    if (this.mode === "front") { o.position.set(c.x, c.y + dist, c.z); o.up.set(0, 0, 1) }
    else if (this.mode === "top") { o.position.set(c.x, c.y, c.z - dist); o.up.set(0, 1, 0) }
    else { o.position.set(c.x - dist, c.y, c.z); o.up.set(0, 0, 1) }
    o.lookAt(c)
    const h = this.sliceHeight / 2
    o.left = -h * aspect; o.right = h * aspect; o.top = h; o.bottom = -h
    o.near = dist - b.getSize(new THREE.Vector3()).length() - 10
    o.near = Math.max(0.1, o.near)
    o.far = dist + b.getSize(new THREE.Vector3()).length() + 10
    o.updateProjectionMatrix()
    o.updateMatrixWorld()
  }

  /** the camera as LPS (the saved-view format; slice views add ortho_height_mm, fov 0) */
  getCameraLPS(): CameraLPS {
    const cam = this.camera
    cam.updateMatrixWorld()
    const up = new THREE.Vector3(0, 1, 0).transformDirection(cam.matrixWorld)
    if (this.mode === "free") {
      return { position_lps: rasToLps(this.persp.position), target_lps: rasToLps(this.target), up_lps: rasToLps(up), fov_deg: this.persp.fov, mode: "free" }
    }
    const c = this.sliceCentre.clone()
    const a = SLICE_AXIS[this.mode]
    c.setComponent(a, this.engine.crosshairRas.getComponent(a))
    return { position_lps: rasToLps(this.ortho.position), target_lps: rasToLps(c), up_lps: rasToLps(up), fov_deg: 0, ortho_height_mm: this.sliceHeight, mode: this.mode }
  }

  /** put the camera there (LPS); animate = fly there smoothly (≈ 0.6 s) */
  setCameraLPS(c: CameraLPS, animate: boolean) {
    if (this.mode !== "free") {
      this.sliceCentre.copy(lpsToRas(c.target_lps))
      if (c.ortho_height_mm && c.ortho_height_mm > 0) this.sliceHeight = c.ortho_height_mm
      this.updateCamera()
      this.engine.render()
      return
    }
    const pos = lpsToRas(c.position_lps), tgt = lpsToRas(c.target_lps)
    let up = lpsToRas(c.up_lps)
    if (up.lengthSq() < 1e-9) up = FREE_UP.clone()
    if (c.fov_deg > 1 && c.fov_deg < 170) { this.persp.fov = c.fov_deg; this.persp.updateProjectionMatrix() }
    if (!animate) { this.place(pos, tgt, up); return }
    this.engine.animateCamera(this, pos, tgt, up, 600)
  }

  /** set position + look-at + up directly (RAS) */
  place(pos: THREE.Vector3, tgt: THREE.Vector3, up: THREE.Vector3 = FREE_UP) {
    this.persp.position.copy(pos)
    this.target.copy(tgt)
    this.persp.up.copy(up).normalize()
    this.persp.lookAt(tgt)
    this.persp.updateMatrixWorld()
    this.engine.render()
  }

  /** look at `box` from the current direction so it fills the view (F) */
  frame(box: THREE.Box3, animate = true) {
    if (box.isEmpty()) return
    if (this.mode !== "free") {
      this.sliceCentre.copy(box.getCenter(new THREE.Vector3()))
      const s = box.getSize(new THREE.Vector3())
      this.sliceHeight = Math.max(5, s.length() * 0.75)
      this.updateCamera()
      this.engine.render()
      return
    }
    const sphere = box.getBoundingSphere(new THREE.Sphere())
    const fwd = new THREE.Vector3().subVectors(this.target, this.persp.position)
    if (fwd.lengthSq() < 1e-9) fwd.set(0, -1, 0)
    fwd.normalize()
    const half = THREE.MathUtils.degToRad(this.persp.fov / 2)
    const fit = Math.min(half, Math.atan(Math.tan(half) * this.persp.aspect))
    const dist = Math.max(sphere.radius, 2) / Math.sin(fit) * 1.05
    const pos = sphere.center.clone().addScaledVector(fwd, -dist)
    if (animate) this.engine.animateCamera(this, pos, sphere.center, this.persp.up.clone(), 450)
    else this.place(pos, sphere.center, this.persp.up.clone())
  }

  /** CSS px within the viewport → normalised device coords */
  ndc(xCss: number, yCss: number): THREE.Vector2 {
    return new THREE.Vector2(((xCss - this.rect.x) / this.rect.w) * 2 - 1, -(((yCss - this.rect.y) / this.rect.h) * 2 - 1))
  }

  /** a ray from the camera through CSS px (x, y) of the canvas */
  ray(xCss: number, yCss: number): THREE.Raycaster {
    const rc = new THREE.Raycaster()
    rc.setFromCamera(this.ndc(xCss, yCss), this.camera)
    rc.layers.mask = this.camera.layers.mask
    return rc
  }
}

type Ticker = (dt: number) => boolean

export class Engine {
  readonly canvas: HTMLCanvasElement
  readonly renderer: THREE.WebGLRenderer
  /** meshes, tags, slice planes, lights (not the scan: it has its own pass) */
  readonly scene = new THREE.Scene()
  /** tags: left out of captures without overlays */
  readonly overlays = new THREE.Group()
  /**
   * Measurements (lines, points, labels, grown volumes): drawn in a last pass over everything
   * (the meshes and the ray-marched scan), so a measurement is never hidden inside the scan;
   * they test depth only against each other. Left out of captures without overlays, and hidden
   * by state.overlays.measurements.
   */
  readonly measures = new THREE.Group()
  private topScene = new THREE.Scene()
  private topHead = new THREE.DirectionalLight(0xffffff, 1.8)
  readonly viewports: Viewport[] = []
  layout: LayoutKind = "1"
  state: FlyState = structuredClone(FLY_DEFAULT)
  readonly crosshairRas = new THREE.Vector3()
  volume: VolumeRender | null = null
  meshes: MeshLayer | null = null
  slices: SlicePlanes | null = null
  showVolume = true
  showSlices3d = false
  /** Spread (0 = together): the structures slid apart (MeshLayer.setSpread). While spread, the
   * scan render and the 3D slices are hidden: they can't be split into parts */
  spread = 0
  get volumeOn() { return this.showVolume && this.spread === 0 }
  get slicesOn() { return this.showSlices3d && this.spread === 0 }
  private movedCbs = new Set<() => void>()
  /** the structures moved (Spread, or Show only changed the centre they spread from) */
  onPartsMoved(cb: () => void) { this.movedCbs.add(cb); return () => { this.movedCbs.delete(cb) } }
  private partsMoved() { for (const cb of this.movedCbs) cb() }
  renderScale = 1
  /** the adaptive render scale never steps above this (lowered after a lost WebGL context) */
  private maxRenderScale = 1
  readonly maxTextureSize: number
  readonly max3dTextureSize: number

  private volScene = new THREE.Scene()
  private blitScene = new THREE.Scene()
  private blitCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1)
  private blitMat: THREE.ShaderMaterial
  private target: THREE.WebGLRenderTarget
  private head = new THREE.DirectionalLight(0xffffff, 2.9)
  private tags: THREE.Group | null = null
  private pickRT: THREE.WebGLRenderTarget | null = null
  private dirty = true
  private raf = 0
  private last = 0
  private prevTick = 0
  private prevDrawn = false
  private samples: number[] = []
  private samplesB2b: boolean[] = []
  private frameCbs = new Set<(ms: number, scale: number) => void>()
  private stateCbs = new Set<(s: FlyState) => void>()
  private tickers = new Set<Ticker>()
  private ro: ResizeObserver
  private size = { w: 1, h: 1 }
  private disposed = false
  private onPointer: (e: PointerEvent) => void
  private onLost: (e: Event) => void
  private lostCbs = new Set<() => void>()
  private meshPickRT: THREE.WebGLRenderTarget | null = null
  private meshPickMat: THREE.ShaderMaterial | null = null

  constructor(canvas: HTMLCanvasElement) {
    this.canvas = canvas
    const r = new THREE.WebGLRenderer({ canvas, antialias: false, alpha: false, powerPreference: "high-performance", preserveDrawingBuffer: false })
    r.outputColorSpace = THREE.LinearSRGBColorSpace
    r.localClippingEnabled = true
    r.autoClear = false
    r.setClearColor(0x000000, 1)
    this.renderer = r
    const gl = r.getContext() as WebGL2RenderingContext
    this.maxTextureSize = gl.getParameter(gl.MAX_TEXTURE_SIZE)
    this.max3dTextureSize = gl.getParameter(gl.MAX_3D_TEXTURE_SIZE)
    this.target = new THREE.WebGLRenderTarget(1, 1, { samples: 4, depthBuffer: true })
    this.target.depthTexture = new THREE.DepthTexture(1, 1)
    this.blitMat = new THREE.ShaderMaterial({
      vertexShader: "void main() { gl_Position = vec4(position.xy, 0.0, 1.0); }",
      fragmentShader: "uniform sampler2D uColor; uniform vec2 uBuf; void main() { gl_FragColor = texture2D(uColor, gl_FragCoord.xy / uBuf); }",
      uniforms: { uColor: { value: null }, uBuf: { value: new THREE.Vector2(1, 1) } },
      depthTest: false, depthWrite: false,
    })
    const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), this.blitMat)
    quad.frustumCulled = false
    this.blitScene.add(quad)
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.6))
    this.head.layers.enableAll()
    this.scene.add(this.head, this.head.target)
    // tags are drawn in the last pass with the measurements (topScene), over the scan: they mark
    // spots inside the body, which the (solid) scan would otherwise hide, as in the 3D view
    this.overlays.name = "overlays"
    this.measures.name = "measurements"
    this.topScene.add(new THREE.AmbientLight(0xffffff, 1.2), this.topHead, this.topHead.target, this.overlays, this.measures)
    // a lost WebGL context: the scan's and labels' CPU copies were dropped after upload, so the
    // view can't be rebuilt in place; tell the owner (fly-view remounts and re-fetches)
    this.onLost = (e: Event) => { e.preventDefault(); for (const cb of this.lostCbs) cb() }
    canvas.addEventListener("webglcontextlost", this.onLost)
    this.viewports.push(new Viewport(this, 0))
    this.viewports[0].active = true
    this.ro = new ResizeObserver(() => this.resize())
    this.ro.observe(canvas)
    this.resize()
    // the viewport under the cursor is the active one (not while a button is held: a drag that
    // leaves its viewport keeps acting on it)
    this.onPointer = (e: PointerEvent) => {
      if (e.type === "pointermove" && e.buttons) return
      const b = canvas.getBoundingClientRect()
      const i = rectAt(this.viewports.map((v) => v.rect), e.clientX - b.left, e.clientY - b.top)
      if (i >= 0) this.setActive(i)
    }
    canvas.addEventListener("pointermove", this.onPointer)
    canvas.addEventListener("pointerdown", this.onPointer, true)
    const loop = (t: number) => {
      if (this.disposed) return
      this.raf = requestAnimationFrame(loop)
      const dt = this.last ? Math.min(0.1, (t - this.last) / 1000) : 0
      this.last = t
      for (const k of [...this.tickers]) if (!k(dt)) this.tickers.delete(k); else this.dirty = true
      if (this.dirty) {
        // moving again after a sharp still frame: back to the adaptive scale
        if (this.sharp) this.applyPixelRatio()
        const t0 = performance.now()
        this.renderNow()
        this.lastDrawn = t
        // frame time: while frames are drawn back to back, the interval between them (the GPU
        // holds the animation frames back when it can't keep up), else this frame's CPU time
        const b2b = !!this.prevTick && this.prevDrawn
        this.sample(b2b ? t - this.prevTick : performance.now() - t0, b2b)
        this.prevDrawn = true
      } else {
        this.prevDrawn = false
        // the camera has stopped (nothing drawn for 250 ms) while the adaptive scale is below
        // full: draw one frame at full resolution, so a still view is as sharp as the GPU allows
        if (!this.sharp && this.renderScale < this.maxRenderScale && this.lastDrawn && t - this.lastDrawn > 250) {
          this.applyPixelRatio(this.maxRenderScale)
          this.renderNow()
        }
      }
      this.prevTick = t
    }
    this.raf = requestAnimationFrame(loop)
  }

  // ---- layout / viewports -----------------------------------------------------------------

  setLayout(l: LayoutKind) {
    this.layout = l
    const n = viewportCount(l)
    while (this.viewports.length > n) { const vp = this.viewports.pop()!; this.stopAnimation(vp) }
    while (this.viewports.length < n) {
      const vp = new Viewport(this, this.viewports.length)
      this.viewports.push(vp)
      this.resetViewport(vp, l === "4" ? (["free", "front", "top", "side"] as ViewMode[])[vp.index] : "free")
    }
    if (!this.viewports.some((v) => v.active)) this.setActive(0)
    this.layoutRects()
    this.render()
  }

  setActive(i: number) {
    this.viewports.forEach((v, k) => { v.active = k === i })
  }
  get activeIndex() { return this.viewports.findIndex((v) => v.active) }

  /** a viewport at its start: 3D from the front (the second 3D view from the patient's left), or a slice */
  resetViewport(vp: Viewport, mode: ViewMode = vp.mode) {
    vp.mode = "free"
    const b = this.bounds()
    const c = b.getCenter(new THREE.Vector3())
    const r = Math.max(50, b.getSize(new THREE.Vector3()).length() / 2)
    const dist = r / Math.sin(THREE.MathUtils.degToRad(FOV / 2)) * 0.9
    const dir = vp.index === 1 ? new THREE.Vector3(-1, 0, 0) : new THREE.Vector3(0, 1, 0)
    vp.place(c.clone().addScaledVector(dir, dist), c, FREE_UP.clone())
    if (mode !== "free") vp.setMode(mode)
  }

  private layoutRects() {
    const rects = layoutRects(this.layout, this.size.w, this.size.h)
    this.viewports.forEach((v, i) => { v.rect = rects[i]; v.updateCamera() })
  }

  viewportAt(xCss: number, yCss: number): Viewport | null {
    const i = rectAt(this.viewports.map((v) => v.rect), xCss, yCss)
    return i >= 0 ? this.viewports[i] : null
  }

  private resize() {
    const w = Math.max(1, this.canvas.clientWidth), h = Math.max(1, this.canvas.clientHeight)
    this.size = { w, h }
    this.applyPixelRatio()
    this.layoutRects()
    this.render()
  }

  /** cap the render scale (and drop to it now): after a lost context, draw fewer pixels */
  capRenderScale(max: number) {
    this.maxRenderScale = Math.min(1, Math.max(RENDER_SCALE_MIN, max))
    if (this.renderScale > this.maxRenderScale) {
      this.renderScale = this.maxRenderScale
      this.applyPixelRatio()
      this.render()
    }
  }

  /** the last frame was the full-resolution still frame (see the loop) */
  private sharp = false
  private lastDrawn = 0
  private applyPixelRatio(scale = this.renderScale) {
    this.sharp = scale > this.renderScale
    const dpr = (typeof window !== "undefined" ? window.devicePixelRatio : 1) || 1
    this.renderer.setPixelRatio(dpr * scale)
    this.renderer.setSize(this.size.w, this.size.h, false)
    const buf = this.renderer.getDrawingBufferSize(new THREE.Vector2())
    this.target.setSize(buf.x, buf.y)
  }

  // ---- content ----------------------------------------------------------------------------

  /** the scan (replaces any earlier one); the crosshair starts at its centre */
  setVolume(p: PreparedVolume): VolumeRender {
    this.volume?.dispose()
    this.volume?.box.removeFromParent()
    this.slices?.dispose()
    const v = new VolumeRender(p)
    v.upload(this.renderer)
    this.volume = v
    this.volScene.add(v.box)
    v.setClip(this.state.clip)
    this.slices = new SlicePlanes(v.worldBox, v.sliceMaterial(true), v.sliceMaterial(false))
    this.slices.show3d(this.slicesOn)
    this.scene.add(this.slices.group)
    this.setCrosshairRas(v.worldBox.getCenter(new THREE.Vector3()), false)
    for (const vp of this.viewports) this.resetViewport(vp)
    this.render()
    return v
  }

  /** structure meshes (null = none); the previous layer is disposed */
  setMeshes(layer: MeshLayer | null) {
    if (this.meshes && this.meshes !== layer) { this.meshes.group.removeFromParent(); this.meshes.dispose() }
    this.meshes = layer
    if (layer) {
      this.scene.add(layer.group)
      layer.group.visible = this.showMeshes
      layer.setClip(this.state.clip.map(clipToThree))
      layer.setShowOnly(this.state.showOnly, this.onlyStyle.mode, this.onlyStyle.fade)
      layer.setSpread(this.spread)
    }
    this.partsMoved()
    this.render()
  }

  setTags(marks: Mark3D[], focus: number | null = null) {
    if (this.tags) disposeGroup(this.tags)
    const s = this.bounds().getSize(new THREE.Vector3())
    this.tags = marks.length ? tagsGroup(marks, Math.max(s.x, s.y, s.z), focus) : null
    if (this.tags) { this.tags.visible = this.state.overlays.tags; this.overlays.add(this.tags) }
    this.render()
  }

  /** shared state from outside (the React view): only the given fields change; no event */
  setState(patch: Partial<FlyState>) { this.applyState(patch) }
  /** a change made inside the engine (e.g. a click in a slice view moved the crosshair):
   * applied, then told to the onStateChange listeners */
  changeState(patch: Partial<FlyState>) { const s = this.applyState(patch); for (const cb of this.stateCbs) cb(s) }
  private applyState(patch: Partial<FlyState>): FlyState {
    const s = { ...this.state, ...patch }
    this.state = s
    if (patch.showOnly !== undefined) this.applyOnly()
    if (patch.clip) {
      this.volume?.setClip(s.clip)
      this.meshes?.setClip(s.clip.map(clipToThree))
    }
    if (patch.crosshair_lps) this.applyCrosshair(lpsToRas(s.crosshair_lps))
    if (patch.overlays && this.tags) this.tags.visible = s.overlays.tags
    if (patch.overlays) this.measures.visible = s.overlays.measurements
    this.render()
    return s
  }
  onStateChange(cb: (s: FlyState) => void) { this.stateCbs.add(cb); return () => { this.stateCbs.delete(cb) } }

  setCrosshairRas(p: THREE.Vector3, emit = true) {
    if (emit) this.changeState({ crosshair_lps: rasToLps(p) })
    else { this.state = { ...this.state, crosshair_lps: rasToLps(p) }; this.applyCrosshair(p) }
  }
  private applyCrosshair(p: THREE.Vector3) {
    this.crosshairRas.copy(p)
    this.slices?.setCrosshair(p)
    for (const v of this.viewports) if (v.mode !== "free") v.updateCamera()
  }

  /** how Show only treats the structures it leaves out (hidden, or see-through) */
  onlyStyle: { mode: OnlyMode; fade: number } = { mode: "hide", fade: 0.7 }
  setOnlyStyle(mode: OnlyMode, fade: number) {
    this.onlyStyle = { mode, fade }
    this.applyOnly()
    this.render()
  }
  /** Show only → the meshes and (with a structure map on its grid) the scan */
  private applyOnly() {
    const { mode, fade } = this.onlyStyle
    this.meshes?.setShowOnly(this.state.showOnly, mode, fade)
    if (this.meshes && this.spread) this.partsMoved()
    for (const v of this.viewports) v.resetInside()
    this.volume?.setVisibility(this.state.showOnly, mode === "hide" ? 0 : fadeGain(fade))
  }

  /** the structure map's voxels for masking the scan by Show only (null = none) */
  setLabels(l: PreparedLabels | null) {
    this.volume?.setLabels(l)
    if (this.volume && l) this.volume.upload(this.renderer)
    this.applyOnly()
    this.render()
  }

  setWindow(center: number, width: number) { this.volume?.setWindow(center, width); this.render() }
  setVolumeOpacity(f: number) { this.volume?.setOpacity(f); this.render() }
  /** the scan's look: 0 = solid .. 1 = surfaces (uniform tissue see-through) */
  setVolumeSurface(f: number) { this.volume?.setSurface(f); this.render() }
  /** "Clear in front": structures and scan nearer a 3D view's camera than this are cut away, mm */
  nearCut = 0
  setNearCut(mm: number) { this.nearCut = Math.max(0, mm); this.render() }
  setShowVolume(b: boolean) { this.showVolume = b; this.render() }
  /** the structure meshes on / off (the scan alone, e.g. to fly through tissue) */
  showMeshes = true
  setShowMeshes(b: boolean) { this.showMeshes = b; if (this.meshes) this.meshes.group.visible = b; for (const v of this.viewports) v.resetInside(); this.render() }
  setShowSlices(b: boolean) { this.showSlices3d = b; this.slices?.show3d(this.slicesOn); this.render() }
  /** spread the structures apart (0 = together .. 1) */
  setSpread(f: number) {
    this.spread = Math.max(0, f)
    this.meshes?.setSpread(this.spread)
    this.slices?.show3d(this.slicesOn)
    for (const v of this.viewports) v.resetInside()
    this.partsMoved()
    this.render()
  }

  /** the scan's box (or the meshes', before the scan is in) */
  bounds(): THREE.Box3 {
    if (this.volume) return this.volume.worldBox.clone()
    const b = this.meshes?.bounds() ?? new THREE.Box3()
    return b.isEmpty() ? new THREE.Box3(new THREE.Vector3(-100, -100, -100), new THREE.Vector3(100, 100, 100)) : b
  }

  /** what F frames by default: the shown structures, else the scan */
  frameBox(): THREE.Box3 {
    const m = this.meshes?.bounds()
    return m && !m.isEmpty() ? m : this.bounds()
  }

  /** a lost WebGL context (the owner rebuilds the view); returns unsubscribe */
  onContextLost(cb: () => void) { this.lostCbs.add(cb); return () => { this.lostCbs.delete(cb) } }

  /** the nearest visible structure mesh under CSS px (x, y) of the canvas, RAS */
  raycastMeshes(vp: Viewport, xCss: number, yCss: number): THREE.Intersection | null {
    if (!this.meshes) return null
    const rc = vp.ray(xCss, yCss)
    const skip = new Set([...vp.inside].map((id) => this.meshes!.meshes.get(id)))
    const hits = rc.intersectObjects([...this.meshes.meshes.values()].filter((m) => m.visible && !skip.has(m) && !(m.material as THREE.Material).transparent), false)
    const clip = this.state.clip
    for (const h of hits) {
      if (vp.mode === "free" && h.distance < this.nearCut) continue // cleared away in front
      if (clip.length && clip.every((c) => { const p = rasToLps(h.point.clone().sub(h.object.position)); return c.normal_lps[0] * p[0] + c.normal_lps[1] * p[1] + c.normal_lps[2] * p[2] > c.offset_mm })) continue
      return h
    }
    return null
  }

  /** the nearest grown volume (a measurement's surface, drawn over everything) under CSS px
   * (x, y): where it is drawn, and its measurement id; null = none */
  raycastGrown(vp: Viewport, xCss: number, yCss: number): { point: THREE.Vector3; id: number; object: THREE.Object3D; distance: number } | null {
    if (!this.measures.visible || vp.mode !== "free") return null
    const list: THREE.Object3D[] = []
    this.measures.traverseVisible((o) => { if (o.userData.growOf != null) list.push(o) })
    if (!list.length) return null
    this.measures.updateMatrixWorld()
    const h = vp.ray(xCss, yCss).intersectObjects(list, false)[0]
    return h ? { point: h.point.clone(), id: h.object.userData.growOf as number, object: h.object, distance: h.distance } : null
  }

  /**
   * The first point along the ray through CSS px (x, y) where the scan render becomes visible
   * (accumulated opacity > 0.3 at the current window, opacity and cut), RAS; null = nothing.
   * One pixel, rendered by the ray-march shader in pick mode into a float target.
   */
  volumeHitAt(vp: Viewport, xCss: number, yCss: number): THREE.Vector3 | null {
    if (!this.volume || vp.mode !== "free" || !this.volumeOn) return null
    try { return this.volumePick(vp, xCss, yCss) } finally { this.render() }
  }

  /** volumeHitAt without asking for a new frame (the pick draws into its own 1×1 target only):
   * for the hover marker, which must not redraw the whole view on every mouse move */
  volumeHitQuiet(vp: Viewport, xCss: number, yCss: number): THREE.Vector3 | null {
    if (!this.volume || vp.mode !== "free" || !this.volumeOn) return null
    return this.volumePick(vp, xCss, yCss)
  }

  /**
   * How 1-pixel picks come back: float positions (EXT_color_buffer_float), half-float positions
   * (EXT_color_buffer_half_float, about 0.1 mm over a 250 mm box), else the distance from the eye
   * packed into RGBA8 (24 bits over PICK_RANGE_MM), turned back into a point along the pixel's ray.
   */
  get pickEncoding(): "float" | "half" | "packed" {
    if (!this.pickEnc) {
      const ex = this.renderer.extensions
      this.pickEnc = ex.has("EXT_color_buffer_float") ? "float" : ex.has("EXT_color_buffer_half_float") ? "half" : "packed"
      if (this.pickEnc === "packed") console.info("[fly] no renderable float format: picks use packed distances")
    }
    return this.pickEnc
  }
  private pickEnc: "float" | "half" | "packed" | null = null
  private pickTarget(depth: boolean) {
    const enc = this.pickEncoding
    return new THREE.WebGLRenderTarget(1, 1, { type: enc === "float" ? THREE.FloatType : enc === "half" ? THREE.HalfFloatType : THREE.UnsignedByteType, depthBuffer: depth })
  }
  /** read the 1×1 pick target: [x, y, z, hit] (packed: [distance mm, 0, 0, hit]) */
  private readPick(rt: THREE.WebGLRenderTarget): number[] {
    const enc = this.pickEncoding
    if (enc === "float") { const f = new Float32Array(4); this.renderer.readRenderTargetPixels(rt, 0, 0, 1, 1, f); return [...f] }
    if (enc === "half") { const h = new Uint16Array(4); this.renderer.readRenderTargetPixels(rt, 0, 0, 1, 1, h); return Array.from(h, (x) => THREE.DataUtils.fromHalfFloat(x)) }
    const b = new Uint8Array(4)
    this.renderer.readRenderTargetPixels(rt, 0, 0, 1, 1, b)
    return [((b[0] * 65536 + b[1] * 256 + b[2]) / 16777215) * PICK_RANGE_MM, 0, 0, b[3] / 255]
  }

  private volumePick(vp: Viewport, xCss: number, yCss: number): THREE.Vector3 | null {
    const v = this.volume!
    v.setNearCut(this.nearCut) // (what "Clear in front" removed can't be picked)
    // one 1×1 target, reused (the hover marker calls this often)
    if (!this.pickRT) this.pickRT = this.pickTarget(false)
    const rt = this.pickRT
    const packed = this.pickEncoding === "packed"
    // (the pixel's ray, taken before the 1-pixel view offset changes the projection)
    const ray = packed ? vp.ray(xCss, yCss).ray : null
    const cam = vp.persp
    try {
      cam.setViewOffset(vp.rect.w, vp.rect.h, xCss - vp.rect.x, yCss - vp.rect.y, 1, 1)
      cam.updateProjectionMatrix()
      v.setPick(packed ? "packed" : true)
      v.prepareCamera(cam, new THREE.Vector4(0, 0, 1, 1), new THREE.Vector2(1, 1), null)
      this.renderer.setRenderTarget(rt)
      this.renderer.setClearColor(0x000000, 0)
      this.renderer.clear()
      this.renderer.render(this.volScene, cam)
      const px = this.readPick(rt)
      if (px[3] < 0.5) return null
      if (ray) return ray.origin.clone().addScaledVector(ray.direction, px[0])
      return new THREE.Vector3(px[0], px[1], px[2]).applyMatrix4(v.texToWorld)
    } finally {
      cam.clearViewOffset()
      cam.updateProjectionMatrix()
      v.setPick(false)
      this.renderer.setClearColor(0x000000, 1)
      this.renderer.setRenderTarget(null)
    }
  }

  /**
   * The nearest visible, opaque structure-mesh point under CSS px (x, y), RAS as drawn, and the
   * structure it is on, from the GPU: one pixel of the meshes drawn with a material that writes
   * the world position (or its packed distance, pickEncoding) and the structure's index (alpha).
   * Cut planes are applied to the true (unspread) position, like the meshes' own. Cheap enough
   * for the hover marker (the 1-pixel frustum culls almost every structure), unlike the
   * brute-force raycast. Draws nothing on screen.
   */
  meshPickAt(vp: Viewport, xCss: number, yCss: number): { point: THREE.Vector3; id: number } | null {
    const layer = this.meshes
    if (!layer || !this.showMeshes || vp.mode !== "free") return null
    const packed = this.pickEncoding === "packed"
    if (!this.meshPickRT) {
      this.meshPickRT = this.pickTarget(true)
      this.meshPickMat = new THREE.ShaderMaterial({
        uniforms: {
          uPacked: { value: packed }, uPickRange: { value: PICK_RANGE_MM }, uNearCut: { value: 0 }, uPart: { value: 0 },
          uPlanes: { value: Array.from({ length: MAX_PICK_PLANES }, () => new THREE.Vector4()) }, uPlaneCount: { value: 0 },
        },
        vertexShader: [
          "varying vec3 vWorld;",
          "varying vec3 vTrue;",
          "void main() {",
          "  vTrue = position;", // (the geometry is in true RAS; Spread only moves the object)
          "  vWorld = (modelMatrix * vec4(position, 1.0)).xyz;",
          "  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);",
          "}",
        ].join("\n"),
        fragmentShader: [
          `#define MAX_PLANES ${MAX_PICK_PLANES}`,
          "uniform bool uPacked;",
          "uniform float uPickRange;",
          "uniform float uNearCut;",
          "uniform float uPart;",
          "uniform vec4 uPlanes[MAX_PLANES];",
          "uniform int uPlaneCount;",
          "varying vec3 vWorld;",
          "varying vec3 vTrue;",
          "void main() {",
          // cut away where on the negative side of every plane (clipIntersection, as the meshes)
          "  if (uPlaneCount > 0) {",
          "    bool cut = true;",
          "    for (int i = 0; i < MAX_PLANES; i++) {",
          "      if (i >= uPlaneCount) break;",
          "      if (dot(uPlanes[i].xyz, vTrue) + uPlanes[i].w >= 0.0) { cut = false; break; }",
          "    }",
          "    if (cut) discard;",
          "  }",
          "  if (uNearCut > 0.0 && length(vWorld - cameraPosition) < uNearCut) discard;",
          // alpha: a hit (>= 0.5) and which structure (float: 1 + index; packed: (128 + index) / 255)
          "  if (!uPacked) { gl_FragColor = vec4(vWorld, 1.0 + uPart); return; }",
          "  float q = floor(clamp(length(vWorld - cameraPosition) / uPickRange, 0.0, 1.0) * 16777215.0);",
          "  float r = floor(q / 65536.0), g = floor((q - r * 65536.0) / 256.0), b = q - r * 65536.0 - g * 256.0;",
          "  gl_FragColor = vec4(r / 255.0, g / 255.0, b / 255.0, (128.0 + uPart) / 255.0);",
          "}",
        ].join("\n"),
        side: THREE.DoubleSide,
      })
    }
    const rt = this.meshPickRT, mat = this.meshPickMat!
    mat.uniforms.uNearCut.value = this.nearCut
    const planes = layer.clip.slice(0, MAX_PICK_PLANES)
    mat.uniforms.uPlaneCount.value = planes.length
    planes.forEach((p, i) => (mat.uniforms.uPlanes.value[i] as THREE.Vector4).set(p.normal.x, p.normal.y, p.normal.z, p.constant))
    const cam = vp.persp
    const hidden: THREE.Object3D[] = []
    const hide = (o: THREE.Object3D) => { if (o.visible) { o.visible = false; hidden.push(o) } }
    for (const m of layer.meshes.values()) if ((m.material as THREE.Material).transparent) hide(m)
    for (const id of vp.inside) { const m = layer.meshes.get(id); if (m) hide(m) }
    hide(this.overlays)
    if (this.slices) hide(this.slices.group)
    // each structure says which it is (its index, into alpha) as it is drawn
    const ids = [...layer.meshes.keys()]
    const before = new Map<THREE.Mesh, THREE.Object3D["onBeforeRender"]>()
    ids.forEach((id, k) => {
      const m = layer.meshes.get(id)!
      before.set(m, m.onBeforeRender)
      m.onBeforeRender = () => { mat.uniforms.uPart.value = k; mat.uniformsNeedUpdate = true }
    })
    const mask = cam.layers.mask
    // (the pixel's ray, taken before the 1-pixel view offset changes the projection)
    const ray = packed ? vp.ray(xCss, yCss).ray : null
    try {
      cam.setViewOffset(vp.rect.w, vp.rect.h, xCss - vp.rect.x, yCss - vp.rect.y, 1, 1)
      cam.updateProjectionMatrix()
      cam.layers.set(0)
      this.scene.overrideMaterial = mat
      this.renderer.setRenderTarget(rt)
      this.renderer.setClearColor(0x000000, 0)
      this.renderer.clear()
      this.renderer.render(this.scene, cam)
      const px = this.readPick(rt)
      if (px[3] < 0.5) return null
      const id = ids[packed ? Math.round(px[3] * 255) - 128 : Math.round(px[3]) - 1]
      if (id == null) return null
      const point = ray ? ray.origin.clone().addScaledVector(ray.direction, px[0]) : new THREE.Vector3(px[0], px[1], px[2])
      return { point, id }
    } finally {
      for (const [m, f] of before) m.onBeforeRender = f
      this.scene.overrideMaterial = null
      for (const o of hidden) o.visible = true
      cam.layers.mask = mask
      cam.clearViewOffset()
      cam.updateProjectionMatrix()
      this.renderer.setClearColor(0x000000, 1)
      this.renderer.setRenderTarget(null)
    }
  }

  /** one slice step along a RAS axis, mm (the texture grid's spacing on the nearest voxel axis) */
  sliceStep(axis: 0 | 1 | 2): number {
    const v = this.volume
    if (!v) return 1
    const M = v.texToWorld, d = v.prepared.dims
    let best = 1, bestDot = -1
    for (let i = 0; i < 3; i++) {
      const col = new THREE.Vector3().setFromMatrixColumn(M, i).divideScalar(d[i]) // one voxel, mm
      const dot = Math.abs(col.getComponent(axis)) / (col.length() || 1)
      if (dot > bestDot) { bestDot = dot; best = col.length() }
    }
    return best
  }

  // ---- animation / tickers --------------------------------------------------------------------

  /** run `k(dt)` every frame while it returns true (each true frame renders) */
  addTicker(k: Ticker) { this.tickers.add(k); this.render() }
  removeTicker(k: Ticker) { this.tickers.delete(k) }

  animateCamera(vp: Viewport, pos: THREE.Vector3, tgt: THREE.Vector3, up: THREE.Vector3, ms: number) {
    const p0 = vp.persp.position.clone(), t0 = vp.target.clone(), u0 = vp.persp.up.clone()
    let t = 0
    const k: Ticker = (dt) => {
      t = Math.min(1, t + (dt * 1000) / ms)
      const e = t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2
      vp.place(p0.clone().lerp(pos, e), t0.clone().lerp(tgt, e), u0.clone().lerp(up, e).normalize())
      return t < 1
    }
    for (const x of this.anims.get(vp) ?? []) this.tickers.delete(x)
    this.anims.set(vp, [k])
    this.addTicker(k)
  }
  private anims = new Map<Viewport, Ticker[]>()
  /** stop a camera animation (the user took over) */
  stopAnimation(vp: Viewport) { for (const x of this.anims.get(vp) ?? []) this.tickers.delete(x); this.anims.delete(vp) }

  // ---- rendering ------------------------------------------------------------------------------

  /** ask for a frame (drawn on the next animation frame) */
  render() { this.dirty = true }

  onFrameTime(cb: (ms: number, scale: number) => void) { this.frameCbs.add(cb); return () => { this.frameCbs.delete(cb) } }

  renderNow() {
    if (this.disposed) return
    this.dirty = false
    const r = this.renderer
    const buf = r.getDrawingBufferSize(new THREE.Vector2())
    r.setRenderTarget(null)
    r.setScissorTest(false)
    r.clear()
    for (const vp of this.viewports) this.drawViewport(vp, null, buf, this.cssToBuf(vp.rect, buf))
  }

  /** `b2b`: an interval between frames drawn back to back (includes the GPU's time). A lone
   * frame's sample is only its CPU time, which says nothing about the GPU: it may count toward
   * stepping down (it is a lower bound) but never toward stepping up. */
  private sample(ms: number, b2b: boolean) {
    for (const cb of this.frameCbs) cb(ms, this.renderScale)
    this.samples.push(ms)
    this.samplesB2b.push(b2b)
    // 30 frames, or sooner when frames are very slow (5 frames > 100 ms: a weak GPU shouldn't
    // need seconds of slide show before the scale drops)
    const slow = this.samples.length >= 5 && this.samples.slice(-5).every((x) => x > 100)
    if (this.samples.length < 30 && !slow) return
    const avg = this.samples.reduce((a, b) => a + b, 0) / this.samples.length
    const allB2b = this.samplesB2b.length >= 30 && this.samplesB2b.every(Boolean)
    this.samples = []
    this.samplesB2b = []
    let s = this.renderScale
    if (avg > 33 && s > RENDER_SCALE_MIN) s = Math.max(RENDER_SCALE_MIN, s - 0.125)
    else if (avg < 18 && s < this.maxRenderScale && allB2b) s = Math.min(this.maxRenderScale, s + 0.125)
    if (s !== this.renderScale) {
      this.renderScale = s
      this.applyPixelRatio()
      this.render()
    }
  }

  /** CSS rect → drawing-buffer px (origin bottom-left), the same rounding for every pass */
  private cssToBuf(r: Rect, buf: THREE.Vector2): THREE.Vector4 {
    const sx = buf.x / this.size.w, sy = buf.y / this.size.h
    const x = Math.round(r.x * sx), w = Math.round((r.x + r.w) * sx) - x
    const yTop = Math.round(r.y * sy), yBot = Math.round((r.y + r.h) * sy)
    return new THREE.Vector4(x, buf.y - yBot, w, yBot - yTop)
  }

  /** both passes of one viewport into `out` (null = the canvas) at `vp` (buffer px of `out`) */
  /** draw the structures `vp` is inside see-through for one render; returns the undo */
  private fadeInside(vp: Viewport): () => void {
    const layer = this.meshes
    if (!layer || !vp.inside.size) return () => {}
    const saved: [THREE.MeshPhongMaterial, boolean, number, boolean][] = []
    for (const id of vp.inside) {
      const mesh = layer.meshes.get(id)
      if (!mesh?.visible) continue
      const m = mesh.material as THREE.MeshPhongMaterial
      if (m.transparent) continue
      saved.push([m, m.transparent, m.opacity, m.depthWrite])
      m.transparent = true; m.opacity = INSIDE_OPACITY; m.depthWrite = false
    }
    return () => { for (const [m, t, o, d] of saved) { m.transparent = t; m.opacity = o; m.depthWrite = d } }
  }

  private drawViewport(vp: Viewport, out: THREE.WebGLRenderTarget | null, buf: THREE.Vector2, px: THREE.Vector4, sceneTarget = this.target) {
    const r = this.renderer
    const cam = vp.camera
    if (vp.mode === "free") { vp.persp.aspect = px.z / Math.max(1, px.w); vp.persp.updateProjectionMatrix() }
    cam.layers.set(0)
    cam.layers.enable(vp.mode === "free" ? LAYER_3D : LAYER_SLICE[vp.mode])
    // key light from just above-left of the camera: lit straight from the eye every surface
    // facing it is equally bright and shapes look flat
    cam.updateMatrixWorld()
    const fwd = new THREE.Vector3(0, 0, -1).transformDirection(cam.matrixWorld)
    const lightDir = new THREE.Vector3(0.35, -0.45, -1).normalize().transformDirection(cam.matrixWorld)
    this.head.position.copy(cam.position)
    this.head.target.position.copy(cam.position).add(lightDir)
    this.head.target.updateMatrixWorld()
    // slice views draw only a thin slab of the structures around the slice
    if (vp.mode !== "free") {
      const a = SLICE_AXIS[vp.mode], c = this.crosshairRas.getComponent(a)
      const n = new THREE.Vector3().setComponent(a, 1)
      r.clippingPlanes = [new THREE.Plane(n.clone(), -(c - SLAB_MM)), new THREE.Plane(n.clone().negate(), c + SLAB_MM)]
    } else r.clippingPlanes = []

    // 1. scene → offscreen colour + depth (structures this camera is inside: see-through)
    vp.updateInside()
    const restore = this.fadeInside(vp)
    const cut = vp.mode === "free" ? this.nearCut : 0
    if (this.meshes) this.meshes.nearCut.value = cut
    this.volume?.setNearCut(cut)
    sceneTarget.viewport.copy(px)
    sceneTarget.scissor.copy(px)
    sceneTarget.scissorTest = true
    r.setRenderTarget(sceneTarget)
    r.clear()
    r.render(this.scene, cam)
    r.clippingPlanes = []
    restore()

    // 2. copy to the output, then the scan on top
    r.setRenderTarget(out)
    if (out) { out.viewport.copy(px); out.scissor.copy(px); out.scissorTest = true }
    else {
      const d = r.getPixelRatio()
      r.setViewport(px.x / d, px.y / d, px.z / d, px.w / d)
      r.setScissor(px.x / d, px.y / d, px.z / d, px.w / d)
      r.setScissorTest(true)
    }
    this.blitMat.uniforms.uColor.value = sceneTarget.texture
    this.blitMat.uniforms.uBuf.value.copy(buf)
    r.render(this.blitScene, this.blitCam)
    if (vp.mode === "free" && this.volume && this.volumeOn) {
      this.volume.prepareCamera(cam, px, buf, sceneTarget.depthTexture)
      r.render(this.volScene, cam)
    }
    // 3. tags and measurements over everything (slice views: only where they cross the slice)
    const tagsOn = this.overlays.visible && !!this.tags?.visible && this.tags.children.length > 0
    if ((this.measures.visible && this.measures.children.length) || tagsOn) {
      this.topHead.position.copy(cam.position)
      this.topHead.target.position.copy(cam.position).add(fwd)
      this.topHead.target.updateMatrixWorld()
      if (vp.mode !== "free") {
        const a = SLICE_AXIS[vp.mode], c = this.crosshairRas.getComponent(a)
        const n = new THREE.Vector3().setComponent(a, 1)
        const slab = Math.max(SLAB_MM, this.sliceStep(a) / 2)
        r.clippingPlanes = [new THREE.Plane(n.clone(), -(c - slab)), new THREE.Plane(n.clone().negate(), c + slab)]
      }
      r.clearDepth()
      r.render(this.topScene, cam)
      r.clippingPlanes = []
    }
    if (!out) r.setScissorTest(false)
  }

  /**
   * A PNG of one viewport at the canvas's native resolution (× devicePixelRatio, not the dynamic
   * render scale) or 2×, with or without the overlays (tags; measurements once Task 6 adds them).
   */
  async captureViewport(i: number, scale: 1 | 2, opts: { overlays: boolean; hint?: string[] }): Promise<Blob> {
    const vp = this.viewports[i]
    if (!vp) throw new Error(`no viewport ${i}`)
    const dpr = (typeof window !== "undefined" ? window.devicePixelRatio : 1) || 1
    const lim = Math.min(this.maxTextureSize, 8192)
    let W = Math.round(vp.rect.w * dpr * scale), H = Math.round(vp.rect.h * dpr * scale)
    const k = Math.min(1, lim / Math.max(W, H))
    W = Math.max(1, Math.floor(W * k)); H = Math.max(1, Math.floor(H * k))
    const sceneRT = new THREE.WebGLRenderTarget(W, H, { samples: 4, depthBuffer: true })
    sceneRT.depthTexture = new THREE.DepthTexture(W, H)
    const outRT = new THREE.WebGLRenderTarget(W, H, { depthBuffer: true })
    const vis = this.overlays.visible, mvis = this.measures.visible
    const pixels = new Uint8Array(W * H * 4)
    try {
      this.overlays.visible = opts.overlays
      this.measures.visible = opts.overlays && this.state.overlays.measurements
      const r = this.renderer
      r.setRenderTarget(outRT)
      r.setScissorTest(false)
      r.clear()
      const full = new THREE.Vector4(0, 0, W, H)
      this.drawViewport(vp, outRT, new THREE.Vector2(W, H), full, sceneRT)
      r.readRenderTargetPixels(outRT, 0, 0, W, H, pixels)
    } finally {
      this.overlays.visible = vis
      this.measures.visible = mvis
      this.renderer.setRenderTarget(null)
      sceneRT.dispose()
      outRT.dispose()
      if (vp.mode === "free") vp.updateCamera()
      this.render()
    }
    const c = document.createElement("canvas")
    c.width = W; c.height = H
    const ctx = c.getContext("2d")!
    const img = ctx.createImageData(W, H)
    const row = W * 4
    for (let y = 0; y < H; y++) img.data.set(pixels.subarray((H - 1 - y) * row, (H - y) * row), y * row)
    for (let p = 3; p < img.data.length; p += 4) img.data[p] = 255
    ctx.putImageData(img, 0, 0)
    if (opts.hint?.length) drawHint(ctx, opts.hint, W, H, W / Math.max(1, vp.rect.w))
    return new Promise((res, rej) => c.toBlob((b) => (b ? res(b) : rej(new Error("the picture could not be made"))), "image/png"))
  }

  dispose() {
    this.disposed = true
    cancelAnimationFrame(this.raf)
    this.ro.disconnect()
    this.canvas.removeEventListener("pointermove", this.onPointer)
    this.canvas.removeEventListener("pointerdown", this.onPointer, true)
    this.canvas.removeEventListener("webglcontextlost", this.onLost)
    this.lostCbs.clear()
    this.tickers.clear()
    this.meshes?.dispose()
    this.volume?.dispose()
    this.slices?.dispose()
    if (this.tags) disposeGroup(this.tags)
    this.pickRT?.dispose()
    this.meshPickRT?.dispose()
    this.meshPickMat?.dispose()
    this.target.depthTexture?.dispose()
    this.target.dispose()
    this.blitMat.dispose()
    this.renderer.dispose()
    // free the GPU context now (not when the canvas is collected); a lost one is gone already
    if (!this.renderer.getContext().isContextLost()) { try { this.renderer.forceContextLoss() } catch { /* already lost */ } }
  }
}

/** the controls hint drawn into a capture (bottom left, like the on-screen one); k = px per CSS px */
function drawHint(ctx: CanvasRenderingContext2D, lines: string[], W: number, H: number, k: number) {
  const fs = Math.round(11 * k), lh = Math.round(fs * 1.35), pad = Math.round(8 * k)
  ctx.font = `${fs}px system-ui, sans-serif`
  const w = Math.min(W - 2 * pad, Math.max(...lines.map((l) => ctx.measureText(l).width)) + 2 * pad)
  const h = lines.length * lh + 2 * pad
  ctx.fillStyle = "rgba(0,0,0,0.7)"
  ctx.fillRect(pad, H - h - pad, w, h)
  ctx.fillStyle = "rgba(255,255,255,0.88)"
  ctx.textBaseline = "top"
  lines.forEach((l, j) => ctx.fillText(l, 2 * pad, H - h + j * lh, w - 2 * pad))
}

export function createEngine(canvas: HTMLCanvasElement): Engine {
  return new Engine(canvas)
}
