"use client"

// Measurements on the 2D viewer's current image: an SVG over the <img> in the image's DICOM pixel
// grid, exactly like tag-layer.tsx (same letterbox maths, viewBox -0.5 … cols-0.5, pixel centres
// at integers), drawn above the tags.
//
// With a measuring tool on (the toolbar's Measure menu):
//   Ruler       press-drag from end to end (or click both ends)
//   Diameters   press-drag the long axis; a perpendicular guide appears, then press-drag across
//               the short axis (held at 90° to the long one, judged in mm), or click once to
//               draw it straight through the long axis at that spot
//   Angle       three clicks: one arm's end, the corner, the other arm's end
//   Area        press-drag a freehand outline, or click its corners and press Enter / double-click
//   Brightness  an area that also measures the brightness inside it
//   Volume      outline the lesion on two or more slices (scroll between them with the tool on),
//               then "Finish volume"
// Esc cancels what is being drawn (then the volume being collected). Each finished drawing is
// saved straight away and its card opens in the side panel's Measurements tab.
//
// While a press-drag (or a multi-click drawing on one image) is in progress the viewer's wheel,
// arrows and playback are held (onDrawing), and the hold is always released: on Esc, on
// pointercancel / lostpointercapture, when the tool changes and when this layer unmounts.
//
// Adjusting: with no tool on, the measurement whose card is open shows round grips on its points
// (ruler ends, both diameters — the short axis stays at 90° in mm —, the angle's three points,
// an area's corners). Drag one and let go: the new points are saved (PUT, recomputed by the
// server; a measurement mapped from another date is then no longer "approximate"). Esc during the
// drag puts it back. One that only crosses this slice offers "Place on this slice" (its points
// projected onto this image, then adjust). Same capture and hold rules as drawing.
//
// Saved measurements are drawn from the server's display rule (as tags): "full" lines/outlines
// with their value, "± precision" and the X-ray scale note; "intersection" where they cross this
// slice; "n mm away" chips (top edge) that jump to their image.

import * as React from "react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import {
  KIND_NAME, createMeasurement, imageMeasurements, measureColor, updateMeasurement, valueLine,
  type ImageMeasurement, type Measurement, type MeasureTool, type NewMeasurement,
} from "@/lib/measure-api"
import { MAX_OUTLINE_POINTS, imageGeometry, type Geometry, type Pt } from "@/lib/tags-api"

const DRAG_PX = 4 // screen px a press must move to count as a drag
const SAME_PX = 5 // screen px: a click this close to the last corner adds no corner (double-click)

type Dims = { cols: number; rows: number }
/** a drawing that spans several presses on one image (clicked corners, a diameters' long axis) */
type Pend = { idx: number; tool: MeasureTool; pts: Pt[] }
/** outlines collected for a volume, one per image */
type Vol = { outlines: { image_index: number; pixel_points: Pt[] }[] }
/** kinds whose points can be dragged on the image */
const ADJUSTABLE = new Set(["ruler", "diameters", "angle", "area"])

const thin = (pts: Pt[]) => {
  if (pts.length <= MAX_OUTLINE_POINTS) return pts
  const k = Math.ceil(pts.length / MAX_OUTLINE_POINTS)
  return pts.filter((_, j) => j % k === 0)
}

export function MeasureLayer({ uid, idx, imgRef, nat, tool, tagTool, focus, tick, onCreated, onChanged, onOpen, onJump, onDrawing }: {
  uid: string
  idx: number
  imgRef: React.RefObject<HTMLImageElement | null>
  nat: { w: number; h: number } | null
  tool: MeasureTool | null
  /** the Tag tool is on: measurements don't take clicks (the press tags what is under them) */
  tagTool: boolean
  focus: number | null
  tick: number
  onCreated: (m: Measurement) => void
  /** a measurement's points were moved (saved) */
  onChanged: (m: Measurement) => void
  onOpen: (m: Measurement) => void
  onJump: (m: Measurement) => void
  /** a drawing starts (true) / ends (false): the viewer holds image changes meanwhile */
  onDrawing: (active: boolean) => void
}) {
  // ---- this image's measurements + pixel grid ------------------------------------------------
  const key = `${uid}:${idx}:${tick}`
  const [got, setGot] = React.useState<{ key: string; items: ImageMeasurement[]; geo: Geometry | null } | null>(null)
  React.useEffect(() => {
    let alive = true
    Promise.all([imageMeasurements(uid, idx).catch(() => [] as ImageMeasurement[]), imageGeometry(uid, idx).catch(() => null)])
      .then(([items, geo]) => alive && setGot({ key: `${uid}:${idx}:${tick}`, items, geo }))
    return () => { alive = false }
  }, [uid, idx, tick])
  const cur = got?.key === key ? got : null
  const items = cur?.items ?? []
  const sameImage = !!got && got.key.startsWith(`${uid}:${idx}:`)
  const geo = cur?.geo ?? (sameImage ? got!.geo : null)
  const dims: Dims | null = geo ? { cols: geo.cols, rows: geo.rows } : (sameImage || cur) && nat ? { cols: nat.w, rows: nat.h } : null
  // mm per pixel along x (columns) and y (rows), for right angles in real space; geometry-less
  // images are taken as square pixels (X-ray detectors are)
  const sx = geo ? geo.spacing[1] : 1, sy = geo ? geo.spacing[0] : 1

  // ---- drawing state --------------------------------------------------------------------------
  type Press = { id: number; idx: number; dims: Dims; sx: number; sy: number; lx: number; ly: number; moved: boolean; pts: Pt[] }
  const press = React.useRef<Press | null>(null)
  const [live, setLive] = React.useState<{ idx: number; pts: Pt[] } | null>(null) // the press being dragged
  const [pend, setPend] = React.useState<Pend | null>(null)
  const [hover, setHover] = React.useState<{ idx: number; p: Pt } | null>(null)
  const [vol, setVol] = React.useState<Vol | null>(null)
  const [saving, setSaving] = React.useState<{ idx: number; tool: MeasureTool; pts: Pt[] } | null>(null)
  // dragging a grip of a saved measurement (edit: the pointer, which point, the points so far)
  type Edit = { id: number; mid: number; kind: string; idx: number; k: number; orig: Pt[]; pts: Pt[] }
  const edit = React.useRef<Edit | null>(null)
  const [editLive, setEditLive] = React.useState<{ mid: number; idx: number; pts: Pt[] } | null>(null)
  const svgRef = React.useRef<SVGSVGElement>(null)
  // a tool change drops whatever was being drawn (derived-state reset during render, not an effect)
  const [prevTool, setPrevTool] = React.useState(tool)
  if (prevTool !== tool) {
    setPrevTool(tool)
    setPend(null); setLive(null); setVol(null)
  }
  // a multi-press drawing belongs to its image: scrolling away drops it
  const [prevIdx, setPrevIdx] = React.useState(idx)
  if (prevIdx !== idx) {
    setPrevIdx(idx)
    if (pend) setPend(null)
  }

  // the viewer's hold on wheel / arrows / playback: while pressing, and while a drawing on this
  // image waits for its next click (not between a volume's slices: scrolling is the point there).
  // The effect's cleanup releases it on every change and on unmount.
  const locked = !!live || !!editLive || (!!pend && pend.tool !== "volume")
  const onDrawingRef = React.useRef(onDrawing)
  React.useEffect(() => { onDrawingRef.current = onDrawing }, [onDrawing])
  React.useEffect(() => {
    if (!locked) return
    onDrawingRef.current(true)
    return () => onDrawingRef.current(false)
  }, [locked])
  // a press still captured when the layer goes away: forget it
  React.useEffect(() => () => { press.current = null; edit.current = null }, [])

  /** client (screen) position → image pixel (x = column, y = row; centres at integers) */
  const toPx = (cx: number, cy: number, clamp: boolean, grid = dims): Pt | null => {
    const img = imgRef.current
    if (!img?.naturalWidth || !grid) return null
    const b = img.getBoundingClientRect()
    const sc = Math.min(b.width / img.naturalWidth, b.height / img.naturalHeight)
    const w = img.naturalWidth * sc, h = img.naturalHeight * sc
    const ox = b.left + (b.width - w) / 2, oy = b.top + (b.height - h) / 2
    let u = (cx - ox) / w, v = (cy - oy) / h
    if (!clamp && (u < 0 || u > 1 || v < 0 || v > 1)) return null
    u = Math.min(1, Math.max(0, u)); v = Math.min(1, Math.max(0, v))
    return [u * grid.cols - 0.5, v * grid.rows - 0.5]
  }
  /** screen px per image px (for "too close" checks) */
  const screenScale = () => {
    const img = imgRef.current
    if (!img?.naturalWidth || !dims) return 1
    const b = img.getBoundingClientRect()
    return Math.min(b.width / dims.cols, b.height / dims.rows)
  }

  /** the short axis of a diameters drawing: from c towards m, held at right angles (in mm) to a→b */
  const perp = (a: Pt, b: Pt, c: Pt, m: Pt): Pt => {
    const lx = (b[0] - a[0]) * sx, ly = (b[1] - a[1]) * sy
    const n = Math.hypot(lx, ly) || 1
    const ux = -ly / n, uy = lx / n // unit perpendicular, mm
    const t = (m[0] - c[0]) * sx * ux + (m[1] - c[1]) * sy * uy
    return [c[0] + (t * ux) / sx, c[1] + (t * uy) / sy]
  }
  /** a click at p: the short axis straight through the long axis there (p and its mirror image) */
  const across = (a: Pt, b: Pt, p: Pt): [Pt, Pt] => {
    const ax = (b[0] - a[0]) * sx, ay = (b[1] - a[1]) * sy
    const n2 = ax * ax + ay * ay || 1
    const t = ((p[0] - a[0]) * sx * ax + (p[1] - a[1]) * sy * ay) / n2
    const f: Pt = [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]
    const q = perp(a, b, f, p)
    return [q, [2 * f[0] - q[0], 2 * f[1] - q[1]]]
  }

  /** diameters: the short axis turned back to 90° (in mm) to the long one, about its middle */
  const reperp = (q: Pt[]): Pt[] => {
    const [a, b, c0, d0] = q
    const c: Pt = [(c0[0] + d0[0]) / 2, (c0[1] + d0[1]) / 2]
    const t = perp(a, b, c, c0)
    return [a, b, t, [2 * c[0] - t[0], 2 * c[1] - t[1]]]
  }
  /** the points with point k moved to p (a diameters' short axis stays at right angles) */
  const moveTo = (kind: string, q: Pt[], k: number, p: Pt): Pt[] => {
    const n = q.map((x) => [x[0], x[1]] as Pt)
    if (kind === "diameters" && k >= 2) { n[k] = perp(n[0], n[1], n[5 - k], p); return n }
    n[k] = p
    return kind === "diameters" ? reperp(n) : n
  }
  /** LPS → this image's pixel (row/column are orthonormal in practice) */
  const lpsToPx = (p: number[]): Pt | null => {
    if (!geo) return null
    const d = [p[0] - geo.origin[0], p[1] - geo.origin[1], p[2] - geo.origin[2]]
    const dot = (v: number[]) => d[0] * v[0] + d[1] * v[1] + d[2] * v[2]
    return [dot(geo.row) / geo.spacing[1], dot(geo.col) / geo.spacing[0]]
  }
  /** keep: "Place on this slice" (projected, not adjusted: a mapped row stays approximate) */
  const move = async (m: Measurement, i: number, pts: Pt[], keep = false) => {
    try {
      const n = await updateMeasurement(m.id, { image_index: i, pixel_points: pts, ...(keep ? { keep_approximate: true } : {}) })
      onChanged(n)
    } catch (e) { toast.error((e as Error).message || "Couldn't move the measurement") }
  }
  /** "Place on this slice": the points projected onto this image (kept inside it); still the
   * registration's points, so a mapped one stays "(approx.)" until a handle is dragged */
  const placeHere = (m: Measurement) => {
    if (!dims || !m.points_lps) return
    const lim = (v: number, n: number) => Math.min(n - 0.5, Math.max(-0.5, v))
    let pts = (m.points_lps as number[][]).map(lpsToPx).filter((q): q is Pt => !!q).map((q) => [lim(q[0], dims.cols), lim(q[1], dims.rows)] as Pt)
    if (m.kind === "diameters" && pts.length === 4) pts = reperp(pts)
    if (pts.length) move(m, idx, pts, true)
  }
  const startEdit = (e: React.PointerEvent, m: Measurement, pts: Pt[], k: number) => {
    if (tool || tagTool || e.button !== 0 || edit.current || press.current) return
    e.stopPropagation(); e.preventDefault()
    svgRef.current?.setPointerCapture(e.pointerId)
    edit.current = { id: e.pointerId, mid: m.id, kind: m.kind, idx, k, orig: pts, pts }
    setEditLive({ mid: m.id, idx, pts })
  }
  const endEdit = (save: boolean) => {
    const ed = edit.current
    edit.current = null
    if (!ed) return
    const moved = ed.pts.some((q, j) => q[0] !== ed.orig[j][0] || q[1] !== ed.orig[j][1])
    if (!save || !moved || ed.idx !== idx) { setEditLive(null); return }
    const m = items.find((it) => it.measurement.id === ed.mid)?.measurement
    if (!m) { setEditLive(null); return }
    move(m, ed.idx, ed.pts).finally(() => setEditLive(null))
  }

  // ---- saving ---------------------------------------------------------------------------------
  const save = async (body: NewMeasurement, shown: { idx: number; tool: MeasureTool; pts: Pt[] }) => {
    setSaving(shown)
    try {
      const m = await createMeasurement(body)
      onCreated(m)
    } catch (e) { toast.error((e as Error).message || "Couldn't save the measurement") }
    finally { setSaving(null) }
  }
  const finish = (t: MeasureTool, i: number, pts: Pt[]) => {
    setPend(null)
    if (t === "volume") {
      setVol((v) => {
        const rest = (v?.outlines ?? []).filter((o) => o.image_index !== i) // drawing again on a slice replaces it
        return { outlines: [...rest, { image_index: i, pixel_points: pts }].sort((x, y) => x.image_index - y.image_index) }
      })
      return
    }
    const kind = t === "brightness" ? "area" : t
    save({ series_uid: uid, kind, image_index: i, pixel_points: pts, ...(t === "brightness" ? { brightness: true } : {}) }, { idx: i, tool: t, pts })
  }
  const finishVolume = () => {
    if (!vol || vol.outlines.length < 2) return
    const outlines = vol.outlines
    setVol(null)
    save({ series_uid: uid, kind: "volume_outlines", outlines }, { idx: -1, tool: "volume", pts: [] })
  }
  const closePolygon = () => {
    if (!pend || pend.idx !== idx || pend.pts.length < 3 || !["area", "brightness", "volume"].includes(pend.tool)) return false
    finish(pend.tool, pend.idx, pend.pts)
    return true
  }

  // ---- pointer --------------------------------------------------------------------------------
  const onPointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!tool || e.button !== 0 || !cur || !dims || press.current || saving) return // !cur: this image's grid hasn't arrived yet
    if (tool === "volume" && !geo) { toast.error("A volume needs a scan with 3D positions (not an X-ray)"); return }
    const p = toPx(e.clientX, e.clientY, false)
    if (!p) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    press.current = { id: e.pointerId, idx, dims, sx: e.clientX, sy: e.clientY, lx: e.clientX, ly: e.clientY, moved: false, pts: [p] }
    setLive({ idx, pts: [p] })
  }
  const onPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const ed = edit.current
    if (ed && e.pointerId === ed.id) {
      const p = toPx(e.clientX, e.clientY, true)
      if (!p) return
      ed.pts = moveTo(ed.kind, ed.pts, ed.k, p)
      setEditLive({ mid: ed.mid, idx: ed.idx, pts: ed.pts })
      return
    }
    const d = press.current
    if (!d || e.pointerId !== d.id) {
      // no press: the cursor shows where the next click lands (angle arms, clicked corners, the short axis)
      if (tool && pend && pend.idx === idx) {
        const p = toPx(e.clientX, e.clientY, true)
        if (p) setHover({ idx, p })
      }
      return
    }
    if (Math.hypot(e.clientX - d.lx, e.clientY - d.ly) < 1) return // one sample per screen pixel
    d.lx = e.clientX; d.ly = e.clientY
    if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) >= DRAG_PX) d.moved = true
    const p = toPx(e.clientX, e.clientY, true, d.dims)
    if (!p) return
    const freehand = (tool === "area" || tool === "brightness" || tool === "volume") && !(pend && pend.idx === d.idx)
    if (freehand) d.pts.push(p)
    else d.pts = [d.pts[0], p]
    if (d.moved) setLive({ idx: d.idx, pts: [...d.pts] })
    setHover({ idx: d.idx, p })
  }
  const endPress = () => { press.current = null; setLive(null) }
  const onPointerUp = (e: React.PointerEvent<SVGSVGElement>) => {
    if (edit.current && e.pointerId === edit.current.id) { endEdit(true); return }
    const d = press.current
    if (!d || e.pointerId !== d.id) return
    endPress()
    if (!tool || d.idx !== idx) return // the tool was switched off, or the image changed under the press
    const down = d.pts[0], up = d.pts[d.pts.length - 1]
    const p = pend && pend.idx === d.idx && pend.tool === tool ? pend : null
    const sc = screenScale()
    switch (tool) {
      case "ruler":
        if (d.moved) finish(tool, d.idx, [down, up])
        else if (p) finish(tool, d.idx, [p.pts[0], down])
        else setPend({ idx: d.idx, tool, pts: [down] })
        return
      case "diameters":
        if (!p || p.pts.length < 2) { // the long axis
          if (d.moved) setPend({ idx: d.idx, tool, pts: [down, up] })
          else if (p) setPend({ idx: d.idx, tool, pts: [p.pts[0], down] })
          else setPend({ idx: d.idx, tool, pts: [down] })
          return
        }
        if (d.moved) finish(tool, d.idx, [p.pts[0], p.pts[1], down, perp(p.pts[0], p.pts[1], down, up)])
        else finish(tool, d.idx, [p.pts[0], p.pts[1], ...across(p.pts[0], p.pts[1], down)])
        return
      case "angle": {
        const pts = [...(p?.pts ?? []), down]
        if (pts.length >= 3) finish(tool, d.idx, pts.slice(0, 3))
        else setPend({ idx: d.idx, tool, pts })
        return
      }
      default: // area, brightness, volume
        if (d.moved && !p) {
          if (d.pts.length >= 3) finish(tool, d.idx, thin(d.pts))
          else toast.info("Draw the outline a little bigger")
          return
        }
        if (p) {
          const last = p.pts[p.pts.length - 1]
          if (Math.hypot(down[0] - last[0], down[1] - last[1]) * sc < SAME_PX) return // the 2nd click of a double-click
          setPend({ ...p, pts: [...p.pts, down] })
        } else setPend({ idx: d.idx, tool, pts: [down] })
    }
  }

  // Esc cancels (what is being drawn, then the volume being collected); Enter closes a clicked
  // outline or finishes the volume. Capture phase: runs before the viewer's own keys.
  const active = !!live || !!pend || !!vol || !!editLive
  React.useEffect(() => {
    if (!active) return
    const h = (e: KeyboardEvent) => {
      const t = document.activeElement?.tagName
      if (t === "INPUT" || t === "TEXTAREA" || (document.activeElement as HTMLElement)?.isContentEditable) return
      if (e.key === "Escape") {
        e.preventDefault()
        if (edit.current) endEdit(false) // put the dragged point back
        else if (press.current || live) { press.current = null; setLive(null) }
        else if (pend) setPend(null)
        else if (vol && (vol.outlines.length < 2 || confirm(`Discard the outlines on ${vol.outlines.length} slices?`))) setVol(null)
      } else if (e.key === "Enter") {
        if (closePolygon()) e.preventDefault()
        else if (!pend && vol && vol.outlines.length >= 2) { e.preventDefault(); finishVolume() }
      }
    }
    window.addEventListener("keydown", h, true)
    return () => window.removeEventListener("keydown", h, true)
  })

  if (!dims) return null
  const { cols, rows } = dims
  const fs = Math.max(cols, rows) * 0.028
  const r = Math.max(cols, rows) * 0.006
  const path = (pts: Pt[]) => pts.map((q) => `${q[0]},${q[1]}`).join(" ")
  const chips = items.filter((it) => it.display.mode === "chip")
  const shown = items.filter((it) => it.display.mode === "full" || it.display.mode === "intersection")
  const hv = hover && hover.idx === idx ? hover.p : null
  const pd = pend && pend.idx === idx && pend.tool === tool ? pend : null

  /** value lines next to a measurement: "label: 12 × 8 mm (approx.)", "± 0.5 mm in-plane, …",
   * brightness, the X-ray scale note */
  const labelLines = (m: Measurement, cut: boolean) => [
    `${m.label ? `${m.label}: ` : ""}${m.text || KIND_NAME[m.kind]}${m.approximate ? " (approx.)" : ""}${cut ? " (cuts this slice)" : ""}`,
    m.precision_text, m.brightness_text ? `Brightness ${m.brightness_text}` : "", m.note || "",
  ].filter(Boolean)
  /** the label beside the drawing: right of it when it fits, else left of it, else under it */
  const label = (lines: string[], pts: Pt[], hot: boolean) => {
    const xs = pts.map((q) => q[0]), ys = pts.map((q) => q[1])
    const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys)
    const w = Math.max(...lines.map((t, k) => t.length * (k ? 0.78 : 1))) * fs * 0.56 // rough text width
    const h = fs * 1.15 * lines.length
    const gap = r * 2
    let x: number, y: number, anchor: "start" | "end" = "start"
    if (maxX + gap + w <= cols - 0.5) { x = maxX + gap; y = (minY + maxY) / 2 - h / 2 + fs }
    else if (minX - gap - w >= -0.5) { x = minX - gap; anchor = "end"; y = (minY + maxY) / 2 - h / 2 + fs }
    else { x = Math.max(-0.5 + fs * 0.3, Math.min(cols - 0.5 - w, (minX + maxX) / 2 - w / 2)); y = maxY + gap + fs }
    y = Math.max(fs * 1.1, Math.min(rows - 0.5 - h + fs * 0.8, y))
    return (
      <text x={x} y={y} fontSize={fs} strokeWidth={fs * 0.18} textAnchor={anchor} className={hot ? "hot" : undefined}>
        {lines.map((t, k) => <tspan key={k} x={x} dy={k ? fs * 1.15 : 0} fontSize={k ? fs * 0.78 : fs} fontWeight={k ? 600 : 700}>{t}</tspan>)}
      </text>
    )
  }

  /** the shape of one drawing (saved or being drawn) */
  const shape = (kind: string, pts: Pt[], cls: string) => {
    if (kind === "ruler" || kind === "diameters") {
      const segs = kind === "ruler" ? [[0, 1]] : [[0, 1], [2, 3]]
      return segs.filter(([a, b]) => pts[a] && pts[b]).map(([a, b]) => (
        <React.Fragment key={`${a}${b}`}>
          <polyline className="halo" points={path([pts[a], pts[b]])} />
          <polyline className={cls} points={path([pts[a], pts[b]])} />
          <circle className="end" cx={pts[a][0]} cy={pts[a][1]} r={r * 0.6} />
          <circle className="end" cx={pts[b][0]} cy={pts[b][1]} r={r * 0.6} />
        </React.Fragment>
      ))
    }
    if (kind === "angle") {
      return (
        <>
          <polyline className="halo" points={path(pts)} />
          <polyline className={cls} points={path(pts)} />
          {pts.map((q, k) => <circle key={k} className="end" cx={q[0]} cy={q[1]} r={r * 0.6} />)}
        </>
      )
    }
    return <><polygon className="halo" points={path(pts)} /><polygon className={cls} points={path(pts)} /></>
  }

  // the drawing in progress (press-drag, clicked points + the cursor, the diameters guide)
  let draft: React.ReactNode = null
  if (live && live.idx === idx && live.pts.length > 1 && !pd) {
    const k = tool === "brightness" || tool === "volume" ? "area" : tool ?? "ruler"
    draft = (k === "area")
      ? <><polyline className="halo" points={path(live.pts)} /><polyline className="line" points={path(live.pts)} /></>
      : shape(k === "diameters" ? "ruler" : k, live.pts, "line")
  } else if (pd) {
    const pts = pd.pts
    if (pd.tool === "diameters" && pts.length >= 2) {
      const [a, b] = pts
      const mid: Pt = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
      const L = Math.max(cols, rows) * 0.06
      const g1 = perp(a, b, mid, [mid[0] + 1, mid[1]]), g2 = perp(a, b, mid, [mid[0], mid[1] + 1])
      const gv = Math.hypot(g1[0] - mid[0], g1[1] - mid[1]) > Math.hypot(g2[0] - mid[0], g2[1] - mid[1]) ? g1 : g2
      const gx = gv[0] - mid[0], gy = gv[1] - mid[1], gn = Math.hypot(gx, gy) || 1
      const guide = [[mid[0] - (gx / gn) * L, mid[1] - (gy / gn) * L], [mid[0] + (gx / gn) * L, mid[1] + (gy / gn) * L]] as Pt[]
      const short = live && live.idx === idx && live.pts.length > 1 ? [live.pts[0], perp(a, b, live.pts[0], live.pts[live.pts.length - 1])] as Pt[]
        : hv ? across(a, b, hv) : null
      draft = (
        <>
          {shape("ruler", [a, b], "line")}
          <polyline className="guide" points={path(guide)} />
          {short && shape("ruler", short, "line dashed")}
        </>
      )
    } else {
      const withCursor = hv ? [...pts, hv] : pts
      const poly = pd.tool === "area" || pd.tool === "brightness" || pd.tool === "volume"
      draft = (
        <>
          {withCursor.length > 1 && <><polyline className="halo" points={path(withCursor)} /><polyline className="line" points={path(withCursor)} /></>}
          {poly && withCursor.length > 2 && <polyline className="line dashed" points={path([withCursor[withCursor.length - 1], withCursor[0]])} />}
          {pts.map((q, k) => <circle key={k} className="end" cx={q[0]} cy={q[1]} r={r * 0.6} />)}
        </>
      )
    }
  } else if (saving && saving.idx === idx) {
    draft = shape(saving.tool === "brightness" || saving.tool === "volume" ? "area" : saving.tool, saving.pts, "line")
  }
  // the open measurement, when it only crosses (or sits near) this slice: offer to place it here
  const placeable = items.find((it) => it.measurement.id === focus && (it.display.mode === "intersection" || it.display.mode === "chip")
    && ADJUSTABLE.has(it.measurement.kind) && !!it.measurement.points_lps && !!geo)
  const volHere = tool === "volume" ? vol?.outlines.find((o) => o.image_index === idx) : undefined
  const volCount = vol?.outlines.length ?? 0

  return (
    <>
      <svg
        ref={svgRef}
        className={tool ? "measures drawing" : tagTool ? "measures inert" : "measures"}
        viewBox={`-0.5 -0.5 ${cols} ${rows}`} preserveAspectRatio="xMidYMid meet"
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp}
        onPointerCancel={() => { if (press.current) endPress(); if (edit.current) endEdit(false) }}
        // capture lost without a pointerup (element re-rendered away, window blur…): end the press
        // (a grip being dragged goes back)
        onLostPointerCapture={(e) => {
          if (press.current?.id === e.pointerId) endPress()
          if (edit.current?.id === e.pointerId) endEdit(false)
        }}
        onPointerLeave={() => setHover(null)}
        onDoubleClick={(e) => { if (tool) { e.preventDefault(); closePolygon() } }}
        onClick={(e) => { if (tool) e.stopPropagation() }} // no click-to-name while measuring
      >
        {tool && <rect x={-0.5} y={-0.5} width={cols} height={rows} fill="transparent" />}
        {shown.map(({ measurement: m, display: d }) => {
          const hot = focus === m.id
          const cls = m.approximate ? "line dotted" : "line"
          const full = d.mode === "full"
          let body: React.ReactNode
          let at: Pt[] = []
          const ed = editLive && editLive.mid === m.id && editLive.idx === idx ? editLive.pts : null
          const pts = ed ?? d.points
          // grips on the open measurement's points (no tool on)
          const grips = hot && full && !tool && !tagTool && ADJUSTABLE.has(m.kind) && pts.length >= 2
          if (full && m.kind === "volume_grow" && d.point) {
            body = <circle className="ring" cx={d.point[0]} cy={d.point[1]} r={r * 2} />
            at = [d.point]
          } else if (full && pts.length >= 2) {
            body = shape(m.kind === "volume_outlines" ? "area" : m.kind, pts, ed ? "line" : cls)
            at = pts
          } else {
            // crossing this slice: the cut of an outline (dashed), or where its lines pass through
            body = (
              <>
                {d.segments.map((s, k) => (
                  <React.Fragment key={k}><polyline className="halo" points={path(s)} /><polyline className="line dashed" points={path(s)} /></React.Fragment>
                ))}
                {d.points.map((q, k) => <circle key={k} className="cut" cx={q[0]} cy={q[1]} r={r} />)}
              </>
            )
            const all = [...d.points, ...d.segments.flat()]
            at = all.length ? all : d.point ? [d.point] : []
          }
          return (
            <g key={m.id} className={`measure${hot ? " hot" : ""}${m.approximate ? " approx" : ""}`} style={{ color: measureColor(m) }}
              onClick={(e) => { if (!tool) { e.stopPropagation(); onOpen(m) } }}>
              <title>{`${m.label || KIND_NAME[m.kind]} — ${valueLine(m)}`}</title>
              {body}
              {at.length > 0 && !ed && label(labelLines(m, !full), at, hot)}
              {grips && pts.map((q, k) => (
                <circle key={`g${k}`} className="grip" cx={q[0]} cy={q[1]} r={m.kind === "area" ? r * 0.8 : r * 1.3}
                  onPointerDown={(e) => startEdit(e, m, pts, k)} onClick={(e) => e.stopPropagation()}>
                  <title>Drag to adjust</title>
                </circle>
              ))}
            </g>
          )
        })}
        {chips.map(({ measurement: m, display: d }, k) => {
          const text = `${m.label || KIND_NAME[m.kind]} ${m.text} · ${Math.round(d.dist_mm ?? 0)} mm away`
          const w = Math.min(cols * 0.9, text.length * fs * 0.5 + fs * 1.6), h = fs * 1.4
          const cx = d.point?.[0] ?? cols / 2
          const x = Math.min(cols - 0.5 - w - fs * 0.4, Math.max(-0.5 + fs * 0.4, cx - w / 2))
          const y = -0.5 + rows * 0.09 + k * (h + fs * 0.3)
          return (
            <g key={`chip${m.id}`} className="chip" style={{ color: measureColor(m) }}
              role="button" tabIndex={0} aria-label={text} onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => { e.stopPropagation(); onJump(m) }}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); onJump(m) } }}>
              <title>Jump to the image with this measurement</title>
              <rect x={x} y={y} width={w} height={h} rx={h / 2} />
              <circle cx={x + h / 2} cy={y + h / 2} r={fs * 0.26} />
              <text x={x + h * 0.95} y={y + h * 0.7} fontSize={fs * 0.85}>{text}</text>
            </g>
          )
        })}
        {volHere && (
          <g className="draft">
            <polygon className="halo" points={path(volHere.pixel_points)} />
            <polygon className="line dashed" points={path(volHere.pixel_points)} />
          </g>
        )}
        {draft && <g className="draft">{draft}</g>}
      </svg>
      {!tool && placeable && (
        <div className="absolute bottom-3 left-1/2 z-10 flex -translate-x-1/2 flex-wrap items-center gap-2 rounded-lg border bg-card/95 px-3 py-1.5 text-xs shadow-md"
          onClick={(e) => e.stopPropagation()} onPointerDown={(e) => e.stopPropagation()}>
          <span>{placeable.display.mode === "chip" ? `This measurement is ${Math.round(placeable.display.dist_mm ?? 0)} mm from this slice.` : "This measurement only crosses this slice."}</span>
          <Button size="xs" onClick={() => placeHere(placeable.measurement)}>Place on this slice</Button>
        </div>
      )}
      {tool === "volume" && (
        <div className="absolute bottom-3 left-1/2 z-10 flex -translate-x-1/2 flex-wrap items-center gap-2 rounded-lg border bg-card/95 px-3 py-1.5 text-xs shadow-md"
          onClick={(e) => e.stopPropagation()} onPointerDown={(e) => e.stopPropagation()}>
          <span>
            {volCount ? <>Volume: outlined on <b>{volCount}</b> slice{volCount === 1 ? "" : "s"} ({vol!.outlines.map((o) => o.image_index + 1).join(", ")})</> : "Volume: outline the spot on this slice"}
            {volCount < 2 ? " — scroll to another slice and outline it again" : ""}
          </span>
          <Button size="xs" disabled={volCount < 2 || !!saving} onClick={finishVolume}>Finish volume</Button>
          {volCount > 0 && <Button size="xs" variant="ghost" onClick={() => setVol(null)}>Cancel</Button>}
        </div>
      )}
    </>
  )
}
