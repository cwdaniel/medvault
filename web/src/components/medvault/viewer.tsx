"use client"

// The image viewer: window presets, AI highlight boxes, organ overlay, scrolling through
// slices/frames, right-drag brightness/contrast, click-to-name a structure, scan tags (Tag tool:
// click = point, drag = outline; see tag-layer.tsx), measuring (Measure menu: ruler, diameters, angle,
// area, brightness, volume from outlines; see measure-layer.tsx).

import * as React from "react"
import dynamic from "next/dynamic"
import { BoxIcon, ChevronDownIcon, ChevronLeftIcon, ChevronRightIcon, EyeIcon, EyeOffIcon, ImageIcon, LayersIcon, PauseIcon, PlaneIcon, PlayIcon, RulerIcon, SquareDashedIcon, TagIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { api, post, seriesUrl, type Highlight } from "@/lib/api"
import { parseNote, type Box } from "@/lib/notes"
import { cn } from "@/lib/utils"
import { locateTag, type Draft, type Tag } from "@/lib/tags-api"
import { hasOverlay, segResult, useMV, visionNotes } from "./store"
import { TagLayer } from "./tag-layer"
import { MeasureLayer } from "./measure-layer"
import { getMeasurement, TOOL_NAME, type Measurement, type MeasureTool } from "@/lib/measure-api"

const TOOLS: MeasureTool[] = ["ruler", "diameters", "angle", "area", "brightness", "volume"]
const TOOL_HINT: Record<MeasureTool, string> = {
  ruler: "Ruler: drag from end to end",
  diameters: "Diameters: drag the long axis, then drag (or click) across it",
  angle: "Angle: click an arm, the corner, the other arm",
  area: "Area: drag around it, or click the corners and press Enter",
  brightness: "Brightness: drag around it, or click the corners and press Enter",
  volume: "Volume: outline it on 2+ slices (scroll between), then Finish volume",
}

const CT_PRESETS = ["soft", "liver", "bone", "lung", "brain", "auto"]
const label = (p: string) => (p === "auto" ? "Auto" : p[0].toUpperCase() + p.slice(1))

const NONE: Highlight[] = []

// NiiVue (WebGL) only loads in the browser, and only once someone opens 3D
const View3D = dynamic(() => import("./view3d").then((m) => m.View3D), {
  ssr: false,
  loading: () => <div className="flex h-full items-center justify-center text-sm text-muted-foreground">Loading 3D viewer…</div>,
})

/** #study/<study uid>/<series uid>/3d[/slices] opens this series straight in 3D (see store.tsx):
 * null, "render" or "multi" (the "Slices + 3D" layout) */
const hash3d = (uid?: string): "render" | "multi" | null => {
  if (typeof window === "undefined" || !uid) return null
  const p = window.location.hash.slice(1).split("/").map(decodeURIComponent)
  if (p[0] !== "study" || p[2] !== uid || p[3] !== "3d") return null
  return p[4] === "slices" ? "multi" : "render"
}

type Mark ={ cls: "vision" | "question" | "seg"; fid: string; tag: string; box: Box }

export function Viewer() {
  const mv = useMV()
  const { series, idx, setIdx, preset, setPreset, wl, setWl, overlay, setOverlay, marks, setMarks, focusFid, study, tagFocus, setTagFocus, tagTick } = mv
  // Tag tool (T): left click / drag on the image makes a tag; the draft (drawn, not saved yet)
  // gets its card in the side panel's Tags tab
  const { tagTool: tool, setTagTool: setTool, tagDraft: draft, setTagDraft: setDraft, want3d, setWant3d, setTab } = mv
  const { setIn3d, setLastPoint, viewerCmds } = mv
  // the measuring tools (Measure menu; M = the last one used): left click / drag measures
  const { measureTool: mtool, setMeasureTool: setMtool, measureFocus, setMeasureFocus, measureTick, bumpMeasures, openMeasurement } = mv
  const [lastTool, setLastTool] = React.useState<MeasureTool>("ruler")
  const stageRef = React.useRef<HTMLDivElement>(null)
  const imgRef = React.useRef<HTMLImageElement>(null)
  const [nat, setNat] = React.useState<{ w: number; h: number } | null>(null)
  const [segFor, setSegFor] = React.useState<{ key: string; items: Highlight[] }>({ key: "", items: [] })
  const [tip, setTip] = React.useState<{ x: number; y: number; text: string } | null>(null)
  const [playing, setPlaying] = React.useState(false)
  const pickTool = React.useCallback((t: MeasureTool | null) => { setMtool(t); if (t) setLastTool(t); setPlaying(false) }, [setMtool])
  // the viewer is keyed by series, so switching series unmounts View3D (disposing NiiVue)
  const [from3dHash] = React.useState(() => hash3d(series?.series_uid))
  const [show3d, setShow3d] = React.useState(from3dHash !== null)
  // the tag card's "Show in 3D" asks via want3d
  const in3d = (show3d || (!!want3d && want3d === series?.series_uid)) && !!series?.has_3d
  // the /3d address is consumed once: clear it so picking this series again opens it in 2D
  React.useEffect(() => {
    if (from3dHash) history.replaceState(null, "", location.pathname + location.search)
  }, [from3dHash])
  // the Assistant's context: is 3D on
  React.useEffect(() => { setIn3d(in3d); return () => setIn3d(false) }, [in3d, setIn3d])
  // its "show_3d" command switches this view (own state, adjusted while rendering; the store
  // clears want3d itself when turning 3D off)
  const [seenCmd, setSeenCmd] = React.useState(() => viewerCmds[viewerCmds.length - 1]?.seq ?? 0)
  const newest3d = viewerCmds.filter((c) => c.seq > seenCmd && c.cmd.op === "show_3d").pop()
  if (newest3d && newest3d.cmd.op === "show_3d") {
    setSeenCmd(newest3d.seq)
    if (show3d !== newest3d.cmd.on) setShow3d(newest3d.cmd.on)
    if (playing) setPlaying(false)
  }

  const n = series?.info.count || 0
  const uid = series?.series_uid
  const idxRef = React.useRef(idx)
  React.useEffect(() => { idxRef.current = idx }, [idx])
  // true while a Tag-tool press-drag is in progress: wheel, arrows and playback hold the image
  const drawingRef = React.useRef(false)
  const onDrawing = React.useCallback((active: boolean) => {
    drawingRef.current = active
    if (active) setPlaying(false)
  }, [])

  const imgUrl = React.useCallback((i: number) => {
    if (!uid) return ""
    const u = `${seriesUrl(uid)}/image/${i}?preset=${preset}`
    return wl ? `${u}&wc=${wl.wc.toFixed(1)}&ww=${wl.ww.toFixed(1)}` : u
  }, [uid, preset, wl])

  // ---- preload neighbours so scrolling is smooth --------------------------------
  const cache = React.useRef(new Map<string, HTMLImageElement>())
  React.useEffect(() => {
    for (let d = 1; d <= 6; d++) for (const j of [idx + d, idx - d]) {
      if (j < 0 || j >= n) continue
      const u = imgUrl(j)
      if (cache.current.has(u)) continue
      const im = new Image(); im.src = u; cache.current.set(u, im)
      if (cache.current.size > 400) cache.current.delete(cache.current.keys().next().value!)
    }
  }, [idx, n, imgUrl])

  // ---- highlight boxes ----------------------------------------------------------------
  const segFlags = !!(segResult(series)?.overlay && segResult(series)?.flags?.length)
  const segKey = `${uid}:${idx}`
  React.useEffect(() => {
    if (!uid || !segFlags) return
    let alive = true
    api<Highlight[]>(`${seriesUrl(uid)}/highlights/${idx}`)
      .then((r) => alive && setSegFor({ key: `${uid}:${idx}`, items: r })).catch(() => {})
    return () => { alive = false }
  }, [uid, idx, segFlags])
  const seg = segFlags && segFor.key === segKey ? segFor.items : NONE

  const groups: Mark[] = React.useMemo(() => {
    if (!series) return []
    const out: Mark[] = []
    for (const f of series.findings) {
      if (f.image_index !== idx || (f.kind !== "vision" && f.kind !== "question")) continue
      const q = f.kind === "question"
      parseNote(f.content as string, q ? "Q" : "").boxes.forEach((b) =>
        out.push({ cls: q ? "question" : "vision", fid: String(f.id), tag: b.n, box: b.box }))
    }
    seg.forEach((s) => out.push({ cls: "seg", fid: "seg", tag: s.label, box: s.box }))
    return out
  }, [series, idx, seg])

  // ---- wheel = next/previous image (needs a non-passive listener to stop page scroll) ---
  React.useEffect(() => {
    const el = stageRef.current
    if (!el) return
    const h = (e: WheelEvent) => { e.preventDefault(); if (!drawingRef.current) setIdx(idxRef.current + (e.deltaY > 0 ? 1 : -1)) }
    el.addEventListener("wheel", h, { passive: false })
    return () => el.removeEventListener("wheel", h)
  }, [setIdx, uid, in3d]) // in3d: the stage is a new element after leaving 3D

  // ---- playback (the viewer is keyed by series, so switching series stops it) -------------
  React.useEffect(() => {
    if (!playing || n < 2 || in3d) return
    const ms = series?.modality === "CT" || series?.modality === "MR" ? 80 : 120
    const t = setInterval(() => { if (!drawingRef.current) setIdx((idxRef.current + 1) % n) }, ms)
    return () => clearInterval(t)
  }, [playing, n, series?.modality, setIdx, in3d])

  // ---- flags ----------------------------------------------------------------------------
  const flagIdx = React.useMemo(
    () => visionNotes(series).filter((f) => f.title === "flag").map((f) => f.image_index).sort((a, b) => a - b),
    [series])
  const nextFlag = React.useCallback((dir: number) => {
    if (!flagIdx.length) return
    const i = idxRef.current
    setIdx(dir > 0 ? (flagIdx.find((x) => x > i) ?? flagIdx[0]) : ([...flagIdx].reverse().find((x) => x < i) ?? flagIdx[flagIdx.length - 1]))
  }, [flagIdx, setIdx])

  // ---- keyboard -------------------------------------------------------------------------
  const ov = hasOverlay(series)
  React.useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return // e.g. Esc already cancelled an outline being drawn
      const t = document.activeElement?.tagName
      if (!uid || t === "INPUT" || t === "TEXTAREA" || (document.activeElement as HTMLElement)?.isContentEditable) return
      if (in3d || t === "CANVAS") return // 3D view open: NiiVue handles keys on its own canvas
      if (drawingRef.current && e.key !== "Escape") return // hold the image while drawing a tag
      if (e.key === "ArrowDown" || e.key === "ArrowRight") setIdx(idxRef.current + 1)
      else if (e.key === "ArrowUp" || e.key === "ArrowLeft") setIdx(idxRef.current - 1)
      else if (e.key === " ") { e.preventDefault(); setPlaying((p) => !p) }
      else if (e.key === "f") nextFlag(1)
      else if (e.key === "o" && ov) setOverlay(!overlay)
      else if (e.key === "h") setMarks(!marks)
      else if (e.key === "t" && !e.ctrlKey && !e.metaKey && !e.altKey) { setTool(!tool); setPlaying(false) }
      else if (e.key === "m" && !e.ctrlKey && !e.metaKey && !e.altKey) pickTool(mtool ? null : lastTool)
      else if (e.key === "Escape") {
        if (draft) setDraft(null)
        else if (tagFocus != null) setTagFocus(null)
        else if (tool) setTool(false)
        else if (measureFocus != null) setMeasureFocus(null)
        else if (mtool) pickTool(null)
      }
    }
    window.addEventListener("keydown", h)
    return () => window.removeEventListener("keydown", h)
  }, [uid, setIdx, nextFlag, ov, overlay, setOverlay, marks, setMarks, in3d, draft, setDraft, tagFocus, setTagFocus, tool, setTool, mtool, lastTool, pickTool, measureFocus, setMeasureFocus])

  // ---- right-drag = brightness / contrast -------------------------------------------------
  const drag = React.useRef<{ x: number; y: number; wc: number; ww: number } | null>(null)
  const wlTimer = React.useRef<ReturnType<typeof setTimeout>>(undefined)
  // ---- one-finger swipe up/down = next/previous image (phones: there's no wheel) -----------
  const swipe = React.useRef<{ id: number; y: number; idx: number; moved: boolean } | null>(null)
  const swiped = React.useRef(false)
  const onPointerDown = async (e: React.PointerEvent) => {
    if (e.pointerType === "touch") {
      swiped.current = false
      if (!tool && !mtool && e.isPrimary) swipe.current = { id: e.pointerId, y: e.clientY, idx: idxRef.current, moved: false }
      return
    }
    if (e.button !== 2 || !uid || series?.modality === "OT") return
    const x = e.clientX, y = e.clientY
    const base = wl || await api<{ wc?: number; ww?: number }>(`${seriesUrl(uid)}/window/${idx}?preset=${preset}`)
    if (base.ww == null || base.wc == null) return
    drag.current = { x, y, wc: base.wc, ww: base.ww }
  }
  React.useEffect(() => {
    const move = (e: PointerEvent) => {
      const d = drag.current
      if (!d) return
      const k = Math.max(d.ww / 300, 0.5)
      const next = { ww: Math.max(1, d.ww + (e.clientX - d.x) * k), wc: d.wc + (e.clientY - d.y) * k }
      clearTimeout(wlTimer.current)
      wlTimer.current = setTimeout(() => setWl(next), 60)
    }
    const up = () => { drag.current = null }
    window.addEventListener("pointermove", move)
    window.addEventListener("pointerup", up)
    return () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up) }
  }, [setWl])

  const onTouchMove = (e: React.PointerEvent) => {
    const sw = swipe.current
    if (!sw || sw.id !== e.pointerId || drawingRef.current) return
    const step = Math.round((sw.y - e.clientY) / 12) // 12 px per image
    if (!sw.moved && Math.abs(sw.y - e.clientY) < 8) return
    sw.moved = true; swiped.current = true
    setIdx(sw.idx + step)
  }
  const onTouchEnd = (e: React.PointerEvent) => { if (swipe.current?.id === e.pointerId) swipe.current = null }

  // ---- click = name the structure under the cursor (organ map) ----------------------------
  const tipTimer = React.useRef<ReturnType<typeof setTimeout>>(undefined)
  const onClick = async (e: React.MouseEvent) => {
    if (tool || mtool) return // the Tag tool / a measuring tool owns left clicks
    if (swiped.current) { swiped.current = false; return } // the end of a swipe through images
    const img = imgRef.current, stage = stageRef.current
    // the image's pixel size: this image's, or (still loading after a fast scroll) the last one's
    // (every image of a series has the same size)
    const nw = img?.naturalWidth || nat?.w || 0, nh = img?.naturalHeight || nat?.h || 0
    if (!img || !nw || !nh || !stage || !uid) { setTip(null); return }
    // account for object-fit: contain letterboxing
    const b = img.getBoundingClientRect(), sc = Math.min(b.width / nw, b.height / nh)
    const w = nw * sc, h = nh * sc, ox = b.left + (b.width - w) / 2, oy = b.top + (b.height - h) / 2
    if (e.clientX < ox || e.clientX > ox + w || e.clientY < oy || e.clientY > oy + h) return
    const x = Math.floor((e.clientX - ox) / sc), y = Math.floor((e.clientY - oy) / sc)
    setLastPoint({ pixel: { image_index: idx, x: x + 0.5, y: y + 0.5 } }) // the Assistant's "this spot"
    if (!ov) { setTip(null); return }
    const j = await api<{ name: string | null }>(`${seriesUrl(uid)}/label?i=${idx}&x=${x}&y=${y}`)
    const sr = stage.getBoundingClientRect()
    setTip({ x: e.clientX - sr.left + 12, y: e.clientY - sr.top + 12, text: j.name ? j.name.replace(/_/g, " ") : "no labelled structure here" })
    clearTimeout(tipTimer.current)
    tipTimer.current = setTimeout(() => setTip(null), 2500)
  }

  // ---- tags -----------------------------------------------------------------------------
  const onDraw = (d: Draft) => { setDraft(d); setTagFocus(null); setPlaying(false); setTab("tags") }
  const openCard = (t: Tag) => { setDraft(null); setTagFocus(t.id); setTab("tags") }
  const jumpTo = (t: Tag) => {
    if (!uid) return
    locateTag(t.id, uid).then((l) => { setIdx(l.image_index); openCard(t) }).catch(() => {})
  }

  // ---- measurements --------------------------------------------------------------------------
  const onMeasured = (m: Measurement) => { bumpMeasures(); setMeasureFocus(m.id); setTagFocus(null); setDraft(null); setTab("measure") }
  const openMeasure = (m: Measurement) => { setMeasureFocus(m.id); setTab("measure") }
  const jumpToMeasure = (m: Measurement) => { openMeasurement(m).catch(() => {}) }

  if (!series) return <div className="flex h-full items-center justify-center text-sm text-muted-foreground">Pick a series above.</div>

  const presets = series.modality === "CT" ? CT_PRESETS : ["auto"]
  const note = visionNotes(series).find((f) => f.image_index === idx)
  const fs = nat ? Math.max(nat.w, nat.h) * 0.03 : 12
  const inf = series.info

  return (
    <div className="flex h-full min-h-0 flex-col bg-black">
      {/* toolbar */}
      <div className="flex flex-wrap items-center gap-1 border-b bg-card px-2 py-1.5">
        {series.has_3d && (
          <>
            <Button size="xs" variant={in3d ? "secondary" : "ghost"} aria-pressed={in3d}
              onClick={() => { setShow3d(!in3d); if (in3d) setWant3d(null); setPlaying(false) }}
              title={in3d ? "Back to the 2D images" : "Rotatable 3D view of this series"}>
              {in3d ? <><ImageIcon /> Back to 2D</> : <><BoxIcon /> 3D view</>}
            </Button>
            <Button size="xs" variant="ghost"
              onClick={async () => {
                setPlaying(false)
                // the open measurement may belong to another series of the study: open that one
                let uid = series.series_uid
                if (measureFocus != null) uid = (await getMeasurement(measureFocus).catch(() => null))?.series_uid ?? uid
                mv.openFly(uid, measureFocus != null ? { frame: { kind: "measurement", id: measureFocus } } : tagFocus != null ? { frame: { kind: "tag", id: tagFocus } } : undefined)
              }}
              title={measureFocus != null ? "Open in Fly: the fly-through 3D view, framed on the open measurement"
                : tagFocus != null ? "Open in Fly: the fly-through 3D view, framed on the open tag" : "Open in Fly: fly through this series in 3D"}>
              <PlaneIcon /> Fly
            </Button>
            <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
          </>
        )}
        {!in3d && <>
        {presets.map((p) => (
          <Button key={p} size="xs" variant={preset === p && !wl ? "secondary" : "ghost"} onClick={() => setPreset(p)}>{label(p)}</Button>
        ))}
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        <Button size="xs" variant={marks ? "secondary" : "ghost"} onClick={() => setMarks(!marks)} title="Boxes around what the AI found (H)">
          <SquareDashedIcon /> Highlights
        </Button>
        {ov && (
          <Button size="xs" variant={overlay ? "secondary" : "ghost"} onClick={() => setOverlay(!overlay)} title="Coloured organ map (O)">
            <LayersIcon /> Organ overlay
          </Button>
        )}
        <Button size="xs" variant={tool ? "secondary" : "ghost"} aria-pressed={tool} onClick={() => { setTool(!tool); setPlaying(false) }}
          title="Tag a spot: click for a point, press and drag to outline it (T)">
          <TagIcon /> Tag
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger render={
            <Button size="xs" variant={mtool ? "secondary" : "ghost"} aria-pressed={!!mtool}
              title="Measure on the image: ruler, diameters, angle, area, brightness, volume (M)" />
          }>
            <RulerIcon /> {mtool ? TOOL_NAME[mtool] : "Measure"} <ChevronDownIcon />
          </DropdownMenuTrigger>
          {/* focus is not handed back to the button: the arrow keys must keep stepping through the images */}
          <DropdownMenuContent className="w-56" finalFocus={false}>
            <DropdownMenuGroup>
              <DropdownMenuLabel>Measure</DropdownMenuLabel>
              <DropdownMenuRadioGroup value={mtool ?? ""} onValueChange={(v) => pickTool((v as MeasureTool) || null)}>
                {TOOLS.map((t) => (
                  <DropdownMenuRadioItem key={t} value={t} closeOnClick disabled={t === "volume" && !series.has_3d}>
                    {TOOL_NAME[t]}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </DropdownMenuGroup>
            {mtool && <><DropdownMenuSeparator /><DropdownMenuItem onClick={() => pickTool(null)}>Stop measuring (Esc)</DropdownMenuItem></>}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button size="xs" variant="ghost" onClick={() => nextFlag(-1)} disabled={!flagIdx.length} title="Previous flagged image"><ChevronLeftIcon /> flag</Button>
        <Button size="xs" variant="ghost" onClick={() => nextFlag(1)} disabled={!flagIdx.length} title="Next flagged image (F)">flag <ChevronRightIcon /></Button>
        <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
        </>}
        <Button size="xs" variant="ghost" onClick={async () => {
          await post(`${seriesUrl(series.series_uid)}/hide`, {})
          if (study) mv.openStudy(study.study_uid, true)
        }}>
          {series.hidden ? <><EyeIcon /> Unhide series</> : <><EyeOffIcon /> Hide series</>}
        </Button>
        {!in3d && (
          <span className="ml-auto hidden text-[11px] text-muted-foreground xl:inline">
            {tool ? "Tag tool: click = point · drag = outline · Esc = cancel" : mtool ? `${TOOL_HINT[mtool]} · Esc = cancel` : "Scroll = images · Right-drag = brightness/contrast · Click = name structure"}
          </span>
        )}
      </div>

      {in3d ? <div className="min-h-0 flex-1"><View3D series={series} initialLayout={from3dHash ?? "render"} /></div> : <>
      {/* image */}
      <div
        ref={stageRef}
        className="relative min-h-0 flex-1 cursor-crosshair touch-none overflow-hidden select-none"
        onPointerDown={onPointerDown} onPointerMove={onTouchMove} onPointerUp={onTouchEnd} onPointerCancel={onTouchEnd}
        onContextMenu={(e) => e.preventDefault()}
        onClick={onClick}
      >
        {n > 0 && (
          <>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img ref={imgRef} src={imgUrl(idx)} alt="" draggable={false}
              className="absolute inset-0 h-full w-full object-contain"
              onLoad={(e) => setNat({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })} />
            {overlay && ov && (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={`${seriesUrl(series.series_uid)}/overlay/${idx}`} alt="" draggable={false}
                className="pointer-events-none absolute inset-0 h-full w-full object-contain" />
            )}
            {marks && nat && (
              <svg className={cn("marks", focusFid != null && "focus")} viewBox={`0 0 ${nat.w} ${nat.h}`} preserveAspectRatio="xMidYMid meet">
                {groups.map((g, k) => {
                  const [x1, y1, x2, y2] = [g.box[0] * nat.w, g.box[1] * nat.h, g.box[2] * nat.w, g.box[3] * nat.h]
                  const ty = y1 > fs * 1.2 ? y1 - fs * 0.3 : y2 + fs // label above the box, or below if no room
                  return (
                    <g key={k} className={cn(g.cls, focusFid === g.fid && "hot")}>
                      <rect x={x1} y={y1} width={x2 - x1} height={y2 - y1} rx={fs * 0.2} />
                      <text x={x1} y={ty} fontSize={fs} strokeWidth={fs * 0.18}>{g.tag}</text>
                    </g>
                  )
                })}
              </svg>
            )}
            <TagLayer uid={series.series_uid} idx={idx} imgRef={imgRef} nat={nat} tool={tool} draft={draft}
              focus={tagFocus} tick={tagTick} onDraw={onDraw} onOpen={openCard} onJump={jumpTo} onDrawing={onDrawing} />
            <MeasureLayer uid={series.series_uid} idx={idx} imgRef={imgRef} nat={nat} tool={mtool} tagTool={tool} focus={measureFocus}
              tick={measureTick} onCreated={onMeasured} onChanged={bumpMeasures} onOpen={openMeasure} onJump={jumpToMeasure} onDrawing={onDrawing} />
          </>
        )}
        <div className="pointer-events-none absolute top-2 left-3 text-xs leading-relaxed text-white/85 [text-shadow:0_1px_2px_#000]">
          {series.description}<br />
          {series.modality}{inf.SliceThickness ? ` · ${inf.SliceThickness} mm` : ""}
        </div>
        <div className="pointer-events-none absolute top-2 right-3 text-right text-xs leading-relaxed text-white/85 [text-shadow:0_1px_2px_#000]">
          {wl ? `W ${Math.round(wl.ww)} / L ${Math.round(wl.wc)}` : preset}
          {note && <><br /><span className={note.title === "flag" ? "text-flag" : "text-ok"}>AI: {note.title === "flag" ? "flagged" : "reviewed"}</span></>}
        </div>
        {!n && <div className="absolute inset-0 flex items-center justify-center text-sm text-muted-foreground">No images in this series</div>}
        {tip && (
          <div className="pointer-events-none absolute rounded-md border bg-black/80 px-2 py-1 text-xs" style={{ left: tip.x, top: tip.y }}>{tip.text}</div>
        )}
      </div>

      {/* scrubber */}
      <div className="flex items-center gap-3 border-t bg-card px-3 py-2">
        <Button size="icon-sm" variant="ghost" onClick={() => setPlaying((p) => !p)} disabled={n < 2} title="Play (Space)">
          {playing ? <PauseIcon /> : <PlayIcon />}
        </Button>
        <div className="relative flex-1 pt-2">
          <div className="pointer-events-none absolute inset-x-0 top-0 h-1.5">
            {visionNotes(series).map((f) => (
              <i key={f.id} className={cn("absolute h-1.5 w-[3px] -translate-x-px rounded-sm",
                f.title === "flag" ? "bg-flag" : f.title === "clear" ? "bg-ok" : "bg-muted-foreground")}
                style={{ left: `${n > 1 ? (f.image_index / (n - 1)) * 100 : 0}%` }} />
            ))}
          </div>
          <Slider min={0} max={Math.max(n - 1, 0)} step={1} value={[idx]} disabled={n < 2}
            onValueChange={(v) => setIdx(Array.isArray(v) ? v[0] : (v as number))} />
        </div>
        <span className="min-w-16 text-right text-xs text-muted-foreground tabular-nums">{n ? `${idx + 1} / ${n}` : "—"}</span>
      </div>
      </>}
    </div>
  )
}
