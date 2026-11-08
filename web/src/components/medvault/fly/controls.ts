// Unreal-editor style camera controls for one Fly viewport.
//
// 3D (free) viewports:
//  - hold the right mouse button and move: look around (yaw about the patient's up axis, pitch
//    clamped short of straight up/down); while held, W/A/S/D fly forward/left/back/right, Q/E
//    down/up, and the wheel changes the fly speed (mm/s, default 40);
//  - W/A/S/D/Q/E also fly after a click in the view (the canvas has keyboard focus);
//  - Alt + left drag: orbit about the point under the cursor (a structure hit, else `pick`, else
//    the current look-at point); middle drag: pan; wheel: dolly; F: frame the selection.
// Slice (front / top / side) viewports: left click / drag moves the crosshair, wheel = next /
// previous slice, Ctrl + wheel = zoom, middle or right drag = pan, F = fit.
//
// Touch (phones, tablets): one finger drag orbits about the point under it (slice views: moves
// the crosshair); two fingers pinch to move closer / further (slice views: zoom) and drag to pan.
// A tap (a touch that didn't move) is left to the view: it picks a structure or places a point.
//
// Safety (Review Focus #1): key events whose target is an input, textarea, select or
// contenteditable are ignored; resetInput() — all keys up, motion stopped at once, no drift —
// runs on window blur, the tab going hidden, pointercancel and lostpointercapture (e.g. the
// right button released outside the window), and when the canvas loses focus.

import * as THREE from "three"
import type { Viewport } from "./engine"
import { SLICE_AXIS } from "./overlays"
import { rasToLps } from "./state"

export const SPEED_MIN = 2
export const SPEED_MAX = 800
const LOOK_DEG_PER_PX = 0.18
const PITCH_LIMIT = THREE.MathUtils.degToRad(88)
const UP = new THREE.Vector3(0, 0, 1)

export function isEditableTarget(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  if (!el || typeof el.tagName !== "string") return false
  const tag = el.tagName.toLowerCase()
  if (tag === "input" || tag === "textarea" || tag === "select") return true
  return !!el.isContentEditable || !!el.closest?.("[contenteditable=''],[contenteditable='true']")
}

export type FlyControlsOptions = {
  /** the point Alt + left drag orbits about (Task 6's picking); null = fall back */
  pick?: (xCss: number, yCss: number) => THREE.Vector3 | null
  /** what F frames (the selection); null = the shown structures / the scan */
  frame?: () => THREE.Box3 | null
  /** the fly speed changed (mm/s) */
  onSpeed?: (mmPerSec: number) => void
}

export type FlyControls = { resetInput: () => void; dispose: () => void }

/** a touch moves this far (CSS px) before it is a drag, not a tap */
export const TAP_SLOP_PX = 8

const MOVE_KEYS: Record<string, [number, number, number]> = {
  // [forward, right, up]
  KeyW: [1, 0, 0], KeyS: [-1, 0, 0], KeyA: [0, -1, 0], KeyD: [0, 1, 0], KeyQ: [0, 0, -1], KeyE: [0, 0, 1],
  ArrowUp: [1, 0, 0], ArrowDown: [-1, 0, 0], ArrowLeft: [0, -1, 0], ArrowRight: [0, 1, 0],
}

export function attachFlyControls(viewport: Viewport, dom: HTMLElement, opts: FlyControlsOptions = {}): FlyControls {
  const vp = viewport
  const engine = vp.engine
  const keys = new Set<string>()
  const velocity = new THREE.Vector3() // world mm/s
  let drag: null | { kind: "look" | "orbit" | "pan" | "cross"; id: number; x: number; y: number; pivot?: THREE.Vector3 } = null
  let ticking = false
  // touch: the fingers down on this viewport, and the gesture they make
  const touches = new Map<number, { x: number; y: number }>()
  let touch: null | { kind: "one" | "two"; moved: boolean; pivot?: THREE.Vector3; dist: number; mid: { x: number; y: number } } = null

  const local = (e: { clientX: number; clientY: number }) => {
    const b = dom.getBoundingClientRect()
    return { x: e.clientX - b.left, y: e.clientY - b.top }
  }
  const inside = (x: number, y: number) => x >= vp.rect.x && x < vp.rect.x + vp.rect.w && y >= vp.rect.y && y < vp.rect.y + vp.rect.h
  const looking = () => drag?.kind === "look"
  const forward = () => new THREE.Vector3().subVectors(vp.target, vp.persp.position).normalize()
  const targetDist = () => Math.max(2, vp.persp.position.distanceTo(vp.target))

  // ---- motion ---------------------------------------------------------------------------------
  const wish = () => {
    const w = new THREE.Vector3()
    if (vp.mode !== "free") return w
    const f = forward(), right = new THREE.Vector3().crossVectors(f, UP)
    if (right.lengthSq() < 1e-9) right.set(1, 0, 0)
    right.normalize()
    for (const k of keys) {
      const m = MOVE_KEYS[k]
      if (!m) continue
      w.addScaledVector(f, m[0]).addScaledVector(right, m[1]).addScaledVector(UP, m[2])
    }
    return w.lengthSq() > 0 ? w.normalize().multiplyScalar(vp.speed) : w
  }
  const tick = (dt: number) => {
    if (vp.mode !== "free" || !dt) { velocity.set(0, 0, 0); ticking = keys.size > 0; return ticking }
    const want = wish()
    // quick, smooth start and stop (≈ 80 ms), never coasting on after the keys are up
    const a = 1 - Math.exp(-dt * 14)
    velocity.lerp(want, a)
    if (!keys.size && velocity.length() < vp.speed * 0.02) velocity.set(0, 0, 0)
    if (velocity.lengthSq() > 0) {
      const step = velocity.clone().multiplyScalar(dt)
      vp.persp.position.add(step)
      vp.target.add(step)
      vp.persp.lookAt(vp.target)
      vp.persp.updateMatrixWorld()
    }
    ticking = keys.size > 0 || velocity.lengthSq() > 0
    return ticking
  }
  const startTick = () => { if (!ticking) { ticking = true; engine.stopAnimation(vp); engine.addTicker(tick) } }

  const resetInput = () => {
    keys.clear()
    velocity.set(0, 0, 0)
    if (drag) {
      try { dom.releasePointerCapture(drag.id) } catch { /* not captured */ }
      drag = null
    }
    for (const id of touches.keys()) { try { dom.releasePointerCapture(id) } catch { /* not captured */ } }
    touches.clear()
    touch = null
    if (ticking) { engine.removeTicker(tick); ticking = false }
    dom.style.cursor = ""
    engine.render()
  }

  // ---- look / orbit / pan ---------------------------------------------------------------------
  const look = (dx: number, dy: number) => {
    const f = forward()
    let yaw = Math.atan2(f.y, f.x), pitch = Math.asin(THREE.MathUtils.clamp(f.z, -1, 1))
    yaw -= THREE.MathUtils.degToRad(dx * LOOK_DEG_PER_PX)
    pitch = THREE.MathUtils.clamp(pitch - THREE.MathUtils.degToRad(dy * LOOK_DEG_PER_PX), -PITCH_LIMIT, PITCH_LIMIT)
    const d = targetDist()
    const nf = new THREE.Vector3(Math.cos(pitch) * Math.cos(yaw), Math.cos(pitch) * Math.sin(yaw), Math.sin(pitch))
    vp.target.copy(vp.persp.position).addScaledVector(nf, d)
    vp.persp.up.copy(UP)
    vp.persp.lookAt(vp.target)
    vp.persp.updateMatrixWorld()
  }
  const orbit = (pivot: THREE.Vector3, dx: number, dy: number) => {
    const off = new THREE.Vector3().subVectors(vp.persp.position, pivot)
    const r = off.length()
    if (r < 1e-6) return
    let yaw = Math.atan2(off.y, off.x), pitch = Math.asin(THREE.MathUtils.clamp(off.z / r, -1, 1))
    yaw -= THREE.MathUtils.degToRad(dx * 0.3)
    pitch = THREE.MathUtils.clamp(pitch + THREE.MathUtils.degToRad(dy * 0.3), -PITCH_LIMIT, PITCH_LIMIT)
    vp.persp.position.set(pivot.x + r * Math.cos(pitch) * Math.cos(yaw), pivot.y + r * Math.cos(pitch) * Math.sin(yaw), pivot.z + r * Math.sin(pitch))
    vp.target.copy(pivot)
    vp.persp.up.copy(UP)
    vp.persp.lookAt(pivot)
    vp.persp.updateMatrixWorld()
  }
  const pan = (dx: number, dy: number) => {
    const cam = vp.camera
    cam.updateMatrixWorld()
    const right = new THREE.Vector3(1, 0, 0).transformDirection(cam.matrixWorld)
    const up = new THREE.Vector3(0, 1, 0).transformDirection(cam.matrixWorld)
    if (vp.mode === "free") {
      const mmPerPx = (2 * targetDist() * Math.tan(THREE.MathUtils.degToRad(vp.persp.fov / 2))) / Math.max(1, vp.rect.h)
      const d = right.multiplyScalar(-dx * mmPerPx).addScaledVector(up, dy * mmPerPx)
      vp.persp.position.add(d)
      vp.target.add(d)
      vp.persp.updateMatrixWorld()
    } else {
      const mmPerPx = vp.sliceHeight / Math.max(1, vp.rect.h)
      vp.sliceCentre.addScaledVector(right, -dx * mmPerPx).addScaledVector(up, dy * mmPerPx)
      vp.updateCamera()
    }
  }
  const dolly = (sign: number) => {
    const d = targetDist()
    const step = THREE.MathUtils.clamp(d * 0.12, 1, 200) * sign
    const f = forward()
    vp.persp.position.addScaledVector(f, step)
    // never pass the look-at point: push it ahead
    if (vp.persp.position.distanceTo(vp.target) < 2 || forward().dot(f) < 0) vp.target.copy(vp.persp.position).addScaledVector(f, Math.max(2, d - step))
    vp.persp.lookAt(vp.target)
    vp.persp.updateMatrixWorld()
  }
  /** the crosshair to the point under (x, y) on this slice */
  const crossAt = (x: number, y: number) => {
    if (vp.mode === "free") return
    const rc = vp.ray(x, y)
    const a = SLICE_AXIS[vp.mode]
    const p = rc.ray.origin.clone()
    const d = rc.ray.direction
    const t = (engine.crosshairRas.getComponent(a) - p.getComponent(a)) / (d.getComponent(a) || 1e-9)
    p.addScaledVector(d, t)
    p.setComponent(a, engine.crosshairRas.getComponent(a))
    engine.changeState({ crosshair_lps: rasToLps(p) })
  }

  // ---- touch ------------------------------------------------------------------------------------
  const pair = () => {
    const [a, b] = [...touches.values()]
    return { dist: Math.hypot(a.x - b.x, a.y - b.y), mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } }
  }
  const touchDown = (e: PointerEvent, x: number, y: number) => {
    if (touches.size >= 2 || (!touches.size && !inside(x, y))) return
    touches.set(e.pointerId, { x, y })
    try { dom.setPointerCapture(e.pointerId) } catch { /* synthetic */ }
    engine.stopAnimation(vp)
    if (touches.size === 1) {
      const pivot = vp.mode === "free" ? (opts.pick?.(x, y) ?? vp.target.clone()) : undefined
      touch = { kind: "one", moved: false, pivot, dist: 0, mid: { x, y } }
    } else {
      const p = pair()
      touch = { kind: "two", moved: true, dist: p.dist, mid: p.mid }
    }
  }
  const touchMove = (e: PointerEvent) => {
    const t = touches.get(e.pointerId)
    if (!t || !touch) return
    const { x, y } = local(e)
    const dx = x - t.x, dy = y - t.y
    t.x = x; t.y = y
    if (touch.kind === "one") {
      if (!touch.moved && Math.hypot(x - touch.mid.x, y - touch.mid.y) < TAP_SLOP_PX) return
      if (!touch.moved) { touch.moved = true; if (vp.mode !== "free") crossAt(touch.mid.x, touch.mid.y) }
      if (vp.mode === "free") orbit(touch.pivot ?? vp.target.clone(), dx, dy)
      else crossAt(x, y)
    } else if (touches.size === 2) {
      const p = pair()
      const ratio = p.dist / Math.max(1, touch.dist)
      pan(p.mid.x - touch.mid.x, p.mid.y - touch.mid.y)
      if (vp.mode === "free") {
        // fingers apart = closer: move by the share of the distance the pinch changed
        const d = targetDist()
        const step = THREE.MathUtils.clamp(d * (1 - 1 / ratio), -d * 0.5, d * 0.5)
        const f = forward()
        vp.persp.position.addScaledVector(f, step)
        if (vp.persp.position.distanceTo(vp.target) < 2 || forward().dot(f) < 0) vp.target.copy(vp.persp.position).addScaledVector(f, Math.max(2, d - step))
        vp.persp.lookAt(vp.target)
        vp.persp.updateMatrixWorld()
      } else {
        vp.sliceHeight = THREE.MathUtils.clamp(vp.sliceHeight / ratio, 5, 3000)
        vp.updateCamera()
      }
      touch.dist = p.dist; touch.mid = p.mid
    }
    engine.render()
  }
  const touchUp = (e: PointerEvent) => {
    if (!touches.delete(e.pointerId)) return
    try { dom.releasePointerCapture(e.pointerId) } catch { /* not captured */ }
    // lifting one of two fingers: the other carries on as a one-finger drag (no tap)
    if (touches.size === 1) {
      const [rest] = [...touches.values()]
      touch = { kind: "one", moved: true, pivot: vp.target.clone(), dist: 0, mid: { ...rest } }
    } else if (!touches.size) {
      // a slice view tap moves the crosshair (a 3D tap is the view's: pick / place a point)
      if (touch?.kind === "one" && !touch.moved && vp.mode !== "free") crossAt(touch.mid.x, touch.mid.y)
      touch = null
    }
    engine.render()
  }

  // ---- DOM events -------------------------------------------------------------------------------
  const onDown = (e: PointerEvent) => {
    const { x, y } = local(e)
    if (e.pointerType === "touch") { if (!drag) touchDown(e, x, y); return }
    if (!inside(x, y) || drag) return
    let kind: "look" | "orbit" | "pan" | "cross" | null = null
    let pivot: THREE.Vector3 | undefined
    if (vp.mode === "free") {
      if (e.button === 2) kind = "look"
      else if (e.button === 1) kind = "pan"
      else if (e.button === 0 && e.altKey) {
        kind = "orbit"
        pivot = opts.pick?.(x, y) ?? engine.raycastMeshes(vp, x, y)?.point ?? engine.volumeHitAt(vp, x, y) ?? vp.target.clone()
      }
    } else {
      if (e.button === 1 || e.button === 2) kind = "pan"
      else if (e.button === 0) kind = "cross"
    }
    if (!kind) return
    e.preventDefault()
    dom.focus({ preventScroll: true })
    engine.stopAnimation(vp)
    drag = { kind, id: e.pointerId, x: e.clientX, y: e.clientY, pivot }
    try { dom.setPointerCapture(e.pointerId) } catch { /* synthetic */ }
    if (kind === "look") dom.style.cursor = "none"
    if (kind === "cross") crossAt(x, y)
    engine.render()
  }
  const onMove = (e: PointerEvent) => {
    if (e.pointerType === "touch") { touchMove(e); return }
    if (!drag || e.pointerId !== drag.id) return
    const dx = e.movementX || e.clientX - drag.x, dy = e.movementY || e.clientY - drag.y
    drag.x = e.clientX; drag.y = e.clientY
    if (!dx && !dy) return
    if (drag.kind === "look") look(dx, dy)
    else if (drag.kind === "orbit" && drag.pivot) orbit(drag.pivot, dx, dy)
    else if (drag.kind === "pan") pan(dx, dy)
    else if (drag.kind === "cross") { const { x, y } = local(e); crossAt(x, y) }
    engine.render()
  }
  const onUp = (e: PointerEvent) => {
    if (e.pointerType === "touch") { touchUp(e); return }
    if (!drag || e.pointerId !== drag.id) return
    try { dom.releasePointerCapture(e.pointerId) } catch { /* not captured */ }
    const wasLook = drag.kind === "look"
    drag = null
    dom.style.cursor = ""
    // letting go of the right button ends right-held flying (keys still held keep flying only
    // while the view has focus, which it has: we focused it on the press)
    if (wasLook) engine.render()
  }
  const onCancel = () => resetInput()
  const onLost = (e: PointerEvent) => { if ((drag && e.pointerId === drag.id) || touches.has(e.pointerId)) resetInput() }
  const onWheel = (e: WheelEvent) => {
    const { x, y } = local(e)
    if (!(looking() || inside(x, y))) return
    e.preventDefault()
    const sign = e.deltaY < 0 ? 1 : e.deltaY > 0 ? -1 : 0
    if (!sign) return
    engine.stopAnimation(vp)
    if (vp.mode === "free") {
      if (looking()) {
        vp.speed = THREE.MathUtils.clamp(vp.speed * (sign > 0 ? 1.25 : 0.8), SPEED_MIN, SPEED_MAX)
        opts.onSpeed?.(vp.speed)
      } else dolly(sign)
    } else if (e.ctrlKey || e.metaKey) {
      vp.sliceHeight = THREE.MathUtils.clamp(vp.sliceHeight * (sign > 0 ? 0.88 : 1.12), 5, 3000)
      vp.updateCamera()
    } else {
      const a = SLICE_AXIS[vp.mode]
      const p = engine.crosshairRas.clone()
      // wheel up = toward the viewer of this slice
      const toward = vp.mode === "front" ? 1 : vp.mode === "top" ? -1 : -1
      const b = engine.bounds()
      p.setComponent(a, THREE.MathUtils.clamp(p.getComponent(a) + sign * toward * engine.sliceStep(a), b.min.getComponent(a), b.max.getComponent(a)))
      engine.changeState({ crosshair_lps: rasToLps(p) })
    }
    engine.render()
  }
  const onContext = (e: MouseEvent) => { const { x, y } = local(e); if (inside(x, y) || drag) e.preventDefault() }

  const onKeyDown = (e: KeyboardEvent) => {
    if (isEditableTarget(e.target)) return
    if (e.ctrlKey || e.metaKey || e.altKey) return
    // only the viewport under the cursor, and only while the view has focus or right is held
    if (!vp.active || !(looking() || document.activeElement === dom)) return
    if (e.code === "KeyF") {
      e.preventDefault()
      const box = opts.frame?.() ?? engine.frameBox()
      vp.frame(box)
      return
    }
    if (!MOVE_KEYS[e.code] || vp.mode !== "free") return
    e.preventDefault()
    keys.add(e.code)
    startTick()
  }
  // key-ups always count (wherever focus went), so a key can never stay "held"
  const onKeyUp = (e: KeyboardEvent) => { keys.delete(e.code) }
  const onBlur = () => resetInput()
  const onVis = () => { if (document.visibilityState !== "visible") resetInput() }

  dom.addEventListener("pointerdown", onDown)
  dom.addEventListener("pointermove", onMove)
  dom.addEventListener("pointerup", onUp)
  dom.addEventListener("pointercancel", onCancel)
  dom.addEventListener("lostpointercapture", onLost)
  dom.addEventListener("wheel", onWheel, { passive: false })
  dom.addEventListener("contextmenu", onContext)
  dom.addEventListener("blur", onBlur)
  window.addEventListener("keydown", onKeyDown)
  window.addEventListener("keyup", onKeyUp)
  window.addEventListener("blur", onBlur)
  document.addEventListener("visibilitychange", onVis)

  return {
    resetInput,
    dispose: () => {
      resetInput()
      dom.removeEventListener("pointerdown", onDown)
      dom.removeEventListener("pointermove", onMove)
      dom.removeEventListener("pointerup", onUp)
      dom.removeEventListener("pointercancel", onCancel)
      dom.removeEventListener("lostpointercapture", onLost)
      dom.removeEventListener("wheel", onWheel)
      dom.removeEventListener("contextmenu", onContext)
      dom.removeEventListener("blur", onBlur)
      window.removeEventListener("keydown", onKeyDown)
      window.removeEventListener("keyup", onKeyUp)
      window.removeEventListener("blur", onBlur)
      document.removeEventListener("visibilitychange", onVis)
    },
  }
}
