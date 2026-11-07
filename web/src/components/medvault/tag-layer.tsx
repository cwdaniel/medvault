"use client"

// Scan tags on the 2D viewer's current image: an SVG over the <img>, in the image's DICOM pixel
// grid (viewBox -0.5 … cols-0.5, so pixel centres sit at integers like the server's). The <img>
// is object-fit: contain and the SVG uses preserveAspectRatio "meet" over the same box, so both
// letterbox the same way. Mouse positions are converted with that letterbox maths as a fraction
// of the shown image × the DICOM columns/rows (not the PNG's naturalWidth), so a downscaled PNG
// still maps to the right pixel.
//
// With the Tag tool on: click = point tag, press-drag = freehand outline (point = its centroid),
// Esc while dragging cancels. Display modes from the server: full (solid outline + point),
// intersection (dashed cut through this image), chip ("n mm away" pill at the bottom edge; click
// jumps). Tags mapped from another date are lighter and dotted, "from <date> · approximate".

import * as React from "react"
import {
  MAX_OUTLINE_POINTS, centroid, imageGeometry, imageTags, is2D, tagColor,
  type Draft, type Draft2D, type ImageTag, type Pt, type Tag,
} from "@/lib/tags-api"

const DRAG_PX = 4 // screen px a press must move to count as drawing an outline

export function TagLayer({ uid, idx, imgRef, nat, tool, draft, focus, tick, onDraw, onOpen, onJump, onDrawing }: {
  uid: string
  idx: number
  imgRef: React.RefObject<HTMLImageElement | null>
  nat: { w: number; h: number } | null
  tool: boolean
  draft: Draft | null
  focus: number | null
  tick: number
  onDraw: (d: Draft2D) => void
  onOpen: (t: Tag, mapped: boolean) => void
  onJump: (t: Tag) => void
  /** a press-drag starts (true) / ends (false): the viewer holds image changes meanwhile */
  onDrawing: (active: boolean) => void
}) {
  // tags + the image's pixel grid, fetched per image (and again when tags change)
  const key = `${uid}:${idx}:${tick}`
  const [got, setGot] = React.useState<{ key: string; items: ImageTag[]; dims: { cols: number; rows: number } | null } | null>(null)
  React.useEffect(() => {
    let alive = true
    Promise.all([imageTags(uid, idx).catch(() => [] as ImageTag[]), imageGeometry(uid, idx).catch(() => null)])
      .then(([items, g]) => alive && setGot({ key: `${uid}:${idx}:${tick}`, items, dims: g ? { cols: g.cols, rows: g.rows } : null }))
    return () => { alive = false }
  }, [uid, idx, tick])
  const cur = got?.key === key ? got : null
  // keep showing the last image's tags until this one's arrive only if it's the same image
  const items = cur?.items ?? []
  // the pixel grid: DICOM columns/rows when known, else the PNG itself (geometry-less images are
  // rendered at full size)
  const dims = cur?.dims ?? (got?.key.startsWith(`${uid}:${idx}:`) ? got.dims : null) ?? (nat ? { cols: nat.w, rows: nat.h } : null)

  // ---- drawing ------------------------------------------------------------------------------
  // the image index and pixel grid are captured at press time, so a drawing always belongs to the
  // image it started on (if that image changes anyway, the drawing is dropped)
  type Drawing = { id: number; idx: number; dims: { cols: number; rows: number }; sx: number; sy: number; lx: number; ly: number; moved: boolean; pts: Pt[] }
  const drawing = React.useRef<Drawing | null>(null)
  const [live, setLive] = React.useState<{ idx: number; pts: Pt[] } | null>(null)
  const stop = () => { drawing.current = null; setLive(null); onDrawing(false) }
  // never leave the viewer's drag lock (wheel / arrows / playback held) on: unmounting mid-drag
  // (e.g. switching to 3D) releases it. The latest onDrawing is kept in a ref for that cleanup.
  const onDrawingRef = React.useRef(onDrawing)
  React.useEffect(() => { onDrawingRef.current = onDrawing }, [onDrawing])
  React.useEffect(() => () => { if (drawing.current) { drawing.current = null; onDrawingRef.current(false) } }, [])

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

  const onPointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!tool || e.button !== 0 || !cur || !dims || drawing.current) return // !cur: this image's grid hasn't arrived yet
    const p = toPx(e.clientX, e.clientY, false)
    if (!p) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    drawing.current = { id: e.pointerId, idx, dims, sx: e.clientX, sy: e.clientY, lx: e.clientX, ly: e.clientY, moved: false, pts: [p] }
    setLive({ idx, pts: [] })
    onDrawing(true)
  }
  const onPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const d = drawing.current
    if (!d || e.pointerId !== d.id) return
    if (Math.hypot(e.clientX - d.lx, e.clientY - d.ly) < 1) return // one sample per screen pixel
    d.lx = e.clientX; d.ly = e.clientY
    if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) >= DRAG_PX) d.moved = true
    const p = toPx(e.clientX, e.clientY, true, d.dims)
    if (p) d.pts.push(p)
    if (d.moved) setLive({ idx: d.idx, pts: [...d.pts] })
  }
  const onPointerUp = (e: React.PointerEvent<SVGSVGElement>) => {
    const d = drawing.current
    if (!d || e.pointerId !== d.id) return
    stop()
    // the tool was switched off, or the image changed under the drag: drop it
    if (!tool || d.idx !== idx) return
    if (!d.moved || d.pts.length < 3) { onDraw({ image_index: d.idx, point: d.pts[0] }); return }
    let pts = d.pts
    if (pts.length > MAX_OUTLINE_POINTS) { // very long drags: keep an even subset
      const k = Math.ceil(pts.length / MAX_OUTLINE_POINTS)
      pts = pts.filter((_, j) => j % k === 0)
    }
    onDraw({ image_index: d.idx, point: centroid(pts), outline: pts })
  }
  // Esc from the press on cancels the drawing (capture phase: runs before the viewer's own keys)
  const pressed = !!live
  React.useEffect(() => {
    if (!pressed) return
    const h = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || !drawing.current) return
      e.preventDefault()
      drawing.current = null
      setLive(null)
      onDrawing(false)
    }
    window.addEventListener("keydown", h, true)
    return () => window.removeEventListener("keydown", h, true)
  }, [pressed, onDrawing])

  if (!dims) return null
  const { cols, rows } = dims
  const fs = Math.max(cols, rows) * 0.026
  const r = Math.max(cols, rows) * 0.007
  const path = (pts: Pt[]) => pts.map((p) => `${p[0]},${p[1]}`).join(" ")
  const chips = items.filter((it) => it.display.mode === "chip")
  const shown = items.filter((it) => it.display.mode === "full" || it.display.mode === "intersection")

  return (
    <svg
      className={tool ? "tags drawing" : "tags"}
      viewBox={`-0.5 -0.5 ${cols} ${rows}`} preserveAspectRatio="xMidYMid meet"
      onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp}
      onPointerCancel={() => { if (drawing.current) stop() }}
      // capture lost without a pointerup (element re-rendered away, window blur…): end the drag
      onLostPointerCapture={(e) => { if (drawing.current?.id === e.pointerId) stop() }}
      onClick={(e) => { if (tool) e.stopPropagation() }} // no click-to-name while tagging
    >
      {tool && <rect x={-0.5} y={-0.5} width={cols} height={rows} fill="transparent" />}
      {shown.map(({ tag, display: d, mapped, from_date }) => {
        const c = tagColor(tag)
        const hot = focus === tag.id
        const label = d.point ?? d.points[0] ?? d.segments[0]?.[0]
        const hover = mapped ? `${tag.title} — from ${from_date} · approximate` : tag.title
        return (
          <g key={`${mapped ? "m" : "o"}${tag.id}`} className={`tag${mapped ? " mapped" : ""}${hot ? " hot" : ""}`}
            style={{ color: c }} onClick={(e) => { if (!tool) { e.stopPropagation(); onOpen(tag, !!mapped) } }}>
            <title>{hover}</title>
            {d.mode === "full" && d.points.length >= 2 && (
              <>
                <polygon className="halo" points={path(d.points)} />
                <polygon className={mapped ? "line dotted" : "line"} points={path(d.points)} />
              </>
            )}
            {d.segments.map((s, k) => (
              <React.Fragment key={k}>
                <polyline className="halo" points={path(s)} />
                <polyline className={mapped ? "line dotted" : "line dashed"} points={path(s)} />
              </React.Fragment>
            ))}
            {d.point && <circle className="dot" cx={d.point[0]} cy={d.point[1]} r={hot ? r * 1.4 : r} />}
            {label && (
              <text x={label[0] + r * 1.8} y={label[1] - r * 1.8} fontSize={fs} strokeWidth={fs * 0.18}>
                {tag.title}{mapped ? " (approx.)" : ""}
              </text>
            )}
          </g>
        )
      })}
      {chips.map(({ tag, display: d, mapped, from_date }, k) => {
        const text = `${tag.title} · ${Math.round(d.dist_mm ?? 0)} mm away`
        const w = Math.min(cols * 0.9, text.length * fs * 0.56 + fs * 1.6), h = fs * 1.5
        const cx = d.point?.[0] ?? cols / 2
        const x = Math.min(cols - 0.5 - w - fs * 0.4, Math.max(-0.5 + fs * 0.4, cx - w / 2))
        const y = rows - 0.5 - (k + 1) * (h + fs * 0.35)
        return (
          <g key={`chip${mapped ? "m" : "o"}${tag.id}`} className={`chip${mapped ? " mapped" : ""}`} style={{ color: tagColor(tag) }}
            role="button" tabIndex={0} aria-label={text} onPointerDown={(e) => e.stopPropagation()}
            onClick={(e) => { e.stopPropagation(); onJump(tag) }}
            onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); onJump(tag) } }}>
            <title>{mapped ? `Jump to this tag (from ${from_date} · approximate)` : "Jump to the image with this tag"}</title>
            <rect x={x} y={y} width={w} height={h} rx={h / 2} />
            <circle cx={x + h / 2} cy={y + h / 2} r={fs * 0.28} />
            <text x={x + h * 0.95} y={y + h * 0.7} fontSize={fs * 0.92}>{text}</text>
          </g>
        )
      })}
      {is2D(draft) && draft.image_index === idx && (
        <g className="tag draft">
          {draft.outline && <><polygon className="halo" points={path(draft.outline)} /><polygon className="line dashed" points={path(draft.outline)} /></>}
          <circle className="dot" cx={draft.point[0]} cy={draft.point[1]} r={r} />
        </g>
      )}
      {live && live.idx === idx && live.pts.length > 1 && (
        <g className="tag draft">
          <polyline className="halo" points={path(live.pts)} />
          <polyline className="line" points={path(live.pts)} />
        </g>
      )}
    </svg>
  )
}
