"use client"

// The journey on a timeline that can be dragged and zoomed: a row for each health problem, a mark for each visit or test at
// its true date, and lines from what led to what. What is too close together becomes one mark with a number, until it is zoomed
// in. Pressing a mark opens what it was beside it (journey-event.tsx).

import * as React from "react"
import { FileTextIcon, Maximize2Icon, Minimize2Icon, MinusIcon, PlusIcon, ScanLineIcon, ScissorsIcon, SearchIcon, StethoscopeIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import type { Journey, JourneyEvent } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { count } from "./records-parts"

/** the three biggest have a color, always the same; the rest is told apart by its row */
export const colorOf = (i: number) => (i >= 0 && i < 3 ? `var(--place-${i + 1})` : "var(--muted-foreground)")

const TYPES = [["visit", "Visits", StethoscopeIcon], ["test", "Tests and scans", ScanLineIcon], ["procedure", "Procedures", ScissorsIcon], ["note", "Notes and letters", FileTextIcon]] as const
const typeOf = (e: JourneyEvent) => TYPES.find(([k]) => k === e.kind)?.[0] || "note"
const ICONS = { visit: StethoscopeIcon, test: ScanLineIcon, procedure: ScissorsIcon, note: FileTextIcon }
export function TypeIcon({ e, ...how }: { e: JourneyEvent; className?: string; style?: React.CSSProperties }) {
  const Icon = ICONS[typeOf(e)]
  return <Icon {...how} />
}

const DAY = 864e5, CLOSEST = 10 * DAY, AXIS = 30, ROW = 92, BASE = 38, NEAR = 24, LABEL = 150, STRIP = 44
type Span = { a: number; b: number }
type Mark = { key: string; from: number; to: number; events: JourneyEvent[]; step: JourneyEvent | undefined }
export const timeOf = (date: string) => Date.parse(date.padEnd(10, "-01").slice(0, 10))
const now = () => timeOf(new Date().toLocaleDateString("en-CA"))
const say = (t: number, how: Intl.DateTimeFormatOptions) => new Date(t).toLocaleDateString("en-US", { timeZone: "UTC", ...how })

/** Dates for the axis, as many as there is room for: days, weeks, months, quarters or years. */
function ticks({ a, b }: Span, width: number) {
  const room = (width / (b - a)) * DAY, out: { t: number; name: string; strong: boolean }[] = []
  const week = room * 7 >= 62
  if (week) {
    const step = room >= 62 ? 1 : 7
    for (let d = Math.ceil((a / DAY - 4) / step) * step + 4; d * DAY <= b; d++) if ((d - 4) % step === 0) out.push({ t: d * DAY, name: say(d * DAY, { month: "short", day: "numeric" }), strong: false })
    return out
  }
  const months = [1, 3, 12, 24, 60, 120].find((m) => m * 30.4 * room >= 52) || 240
  for (let m = Math.floor(new Date(a).getUTCFullYear() * 12 / months) * months; ; m += months) {
    const t = Date.UTC(Math.floor(m / 12), m % 12, 1)
    if (t > b) return out
    if (t >= a) out.push({ t, name: m % 12 ? say(t, { month: "short" }) : `${m / 12}`, strong: m % 12 === 0 })
  }
}

export function JourneyMap({ j, coming, topic, setTopic, picked, pick, showOpen, children }: {
  j: Journey; /** booked visits */ coming: JourneyEvent[]; topic: string; setTopic: (name: string) => void
  picked: number[]; pick: (ids: number[]) => void; showOpen: (topic: string) => void; /** the details of what is picked */ children?: React.ReactNode
}) {
  const [today] = React.useState(now)
  const [size, setSize] = React.useState({ w: 0, h: 0 })
  const [view, setView] = React.useState<Span | null>(null)       // null: all of it
  const [over, setOver] = React.useState<{ m: Mark; row: number } | null>(null)
  const [off, setOff] = React.useState<string[]>([])
  const [words, setWords] = React.useState("")
  const [big, setBig] = React.useState(false)
  const box = React.useRef<HTMLDivElement>(null)

  const events = React.useMemo(() => [...j.events, ...coming].filter((e) => !off.includes(typeOf(e))), [j.events, coming, off])
  const whole = React.useMemo((): Span => {
    const all = [...j.events, ...coming].map((e) => timeOf(e.date)), a = Math.min(today - 30 * DAY, ...all), b = Math.max(today, ...all), more = Math.max((b - a) * 0.03, 8 * DAY)
    return { a: a - more, b: b + more }
  }, [j.events, coming, today])
  const steps = React.useMemo(() => new Set(j.topics.flatMap((t) => t.steps.map((s) => s.record))), [j.topics])
  const rows = React.useMemo(() => [...j.topics.map((t) => t.name), ...(events.some((e) => !e.topic) ? [""] : [])].map((name) => ({ name, mine: events.filter((e) => e.topic === name).sort((a, b) => a.date.localeCompare(b.date)) })), [j.topics, events])

  const { a, b } = view || whole
  const side = size.w >= 620 ? 184 : 0, width = Math.max(size.w - side, 1), X = (t: number) => side + ((t - a) / (b - a)) * width
  const tall = big ? Math.max(ROW, Math.min(150, (size.h - AXIS) / rows.length)) : ROW, H = AXIS + rows.length * tall, baseOf = (row: number) => AXIS + row * tall + BASE

  // ---- moving around ----
  const live = React.useRef<Span>({ a, b }), run = React.useRef(0)
  React.useEffect(() => { live.current = { a, b } }, [a, b])
  /** inside of what there is, and not closer than makes sense */
  const keep = React.useCallback((s: Span): Span | null => {
    const all = whole.b - whole.a, span = Math.min(Math.max(s.b - s.a, CLOSEST), all)
    if (span >= all * 0.999) return null
    const from = Math.min(Math.max((s.a + s.b - span) / 2, whole.a), whole.b - span)
    return { a: from, b: from + span }
  }, [whole])
  const set = React.useCallback((s: Span) => { cancelAnimationFrame(run.current); const to = keep(s); live.current = to || whole; setView(to) }, [keep, whole])
  const glide = React.useCallback((s: Span) => {
    cancelAnimationFrame(run.current)
    const from = live.current, to = keep(s), goal = to || whole, long = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 1 : 280
    let start = 0
    const step = (at: number) => {
      start ||= at
      const p = Math.min((at - start + 1) / long, 1), q = 1 - (1 - p) ** 3
      setView(p < 1 ? { a: from.a + (goal.a - from.a) * q, b: from.b + (goal.b - from.b) * q } : to)
      if (p < 1) run.current = requestAnimationFrame(step)
    }
    run.current = requestAnimationFrame(step)
  }, [keep, whole])
  React.useEffect(() => () => cancelAnimationFrame(run.current), [])
  const zoomed = (s: Span, by: number, t = (s.a + s.b) / 2): Span => ({ a: t - (t - s.a) * by, b: t + (s.b - t) * by })
  /** so that these are seen with some room around them */
  const around = React.useCallback((some: JourneyEvent[]) => {
    const all = some.map((e) => timeOf(e.date)), from = Math.min(...all), to = Math.max(...all), more = Math.max((to - from) * 0.12, 12 * DAY)
    return { a: from - more, b: to + more }
  }, [])

  React.useEffect(() => {
    const el = box.current
    if (!el) return
    const watch = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }))
    watch.observe(el)
    let scrolled = 0
    const scroll = (e: globalThis.Event) => { if (e.target !== el) scrolled = Date.now() }
    const wheel = (e: WheelEvent) => {
      if (Date.now() - scrolled < 250) return       // the page is being scrolled past it
      const s = live.current, left = el.getBoundingClientRect().left + side, wide = Math.max(el.clientWidth - side, 1), scale = e.deltaMode ? 30 : 1
      const across = e.shiftKey ? e.deltaY || e.deltaX : Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : 0
      if (!across && e.deltaY > 0 && s.b - s.a >= (whole.b - whole.a) * 0.999) return        // all of it is there already: the page scrolls on
      e.preventDefault()
      if (across) { const by = (across * scale / wide) * (s.b - s.a); set({ a: s.a + by, b: s.b + by }); return }
      const t = s.a + (Math.max(e.clientX - left, 0) / wide) * (s.b - s.a)
      set({ a: t - (t - s.a) * Math.exp(Math.max(-120, Math.min(120, e.deltaY * scale)) * 0.0025), b: t + (s.b - t) * Math.exp(Math.max(-120, Math.min(120, e.deltaY * scale)) * 0.0025) })
    }
    el.addEventListener("wheel", wheel, { passive: false })
    window.addEventListener("scroll", scroll, true)
    return () => { watch.disconnect(); el.removeEventListener("wheel", wheel); window.removeEventListener("scroll", scroll, true) }
  }, [set, side, whole])

  const fingers = React.useRef(new Map<number, { x: number; y: number }>()), dragged = React.useRef(0)
  const down = (e: React.PointerEvent) => { if (e.button) return; if (!fingers.current.size) dragged.current = 0; fingers.current.set(e.pointerId, { x: e.clientX, y: e.clientY }) }
  const move = (e: React.PointerEvent<HTMLDivElement>) => {
    const was = fingers.current.get(e.pointerId)
    if (!was) return
    const s = live.current, other = [...fingers.current].find(([id]) => id !== e.pointerId)?.[1], per = (s.b - s.a) / width, dx = e.clientX - was.x
    dragged.current += Math.abs(dx) + Math.abs(e.clientY - was.y)
    if (dragged.current < 5) return
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.setPointerCapture(e.pointerId)       // only now, or a click would never reach the marks
    setOver(null)
    if (other) {
      const left = e.currentTarget.getBoundingClientRect().left + side, by = Math.max(Math.abs(was.x - other.x), 12) / Math.max(Math.abs(e.clientX - other.x), 12)
      set(zoomed(s, by, s.a + ((was.x + other.x) / 2 - left) * per))
    } else {
      set({ a: s.a - dx * per, b: s.b - dx * per })
      e.currentTarget.scrollTop -= e.pointerType === "mouse" ? e.clientY - was.y : 0
    }
    fingers.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
  }
  const up = (e: React.PointerEvent) => { fingers.current.delete(e.pointerId) }
  const key = (e: React.KeyboardEvent) => {
    const by = (b - a) * 0.2
    const to = { ArrowLeft: { a: a - by, b: b - by }, ArrowRight: { a: a + by, b: b + by }, "+": zoomed({ a, b }, 0.6), "=": zoomed({ a, b }, 0.6), "-": zoomed({ a, b }, 1.7), "0": whole }[e.key]
    if (to) { e.preventDefault(); glide(to) }
  }
  React.useEffect(() => {
    if (!big) return
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape" && !document.querySelector("[role=dialog]")) setBig(false) }
    window.addEventListener("keydown", esc)
    return () => window.removeEventListener("keydown", esc)
  }, [big])
  // what was picked elsewhere, such as in the story, comes into view
  const first = picked[0]
  React.useEffect(() => {
    const e = first != null && [...j.events, ...coming].find((x) => x.id === first)
    if (!e) return
    const t = timeOf(e.date), s = live.current, span = s.b - s.a
    if (t < s.a + span * 0.04 || t > s.b - span * 0.04) glide({ a: t - span / 2, b: t + span / 2 })
  }, [first, j.events, coming, glide])

  // ---- what is where ----
  const near = (NEAR / width) * (b - a)
  const marks = rows.map(({ mine }) => {
    const out: Mark[] = []
    for (const e of mine) {
      const t = timeOf(e.date), last = out.at(-1)
      if (last && t - last.from < near) { last.events.push(e); last.to = t; if (steps.has(e.id)) last.step ||= e }
      else out.push({ key: `${e.id}`, from: t, to: t, events: [e], step: steps.has(e.id) ? e : undefined })
    }
    return out
  })
  const xOf = (m: Mark) => X(m.from), seen = (x: number) => x > side - 14 && x < size.w + 14
  const asked = words.toLowerCase().split(/\s+/).filter(Boolean)
  const fits = (e: JourneyEvent) => asked.every((w) => [e.title, e.date, e.doctor, e.place, e.topic, e.result, ...e.saw.map((x) => x.text)].join(" ").toLowerCase().includes(w))
  const hits = asked.length ? events.filter(fits).sort((x, y) => x.date.localeCompare(y.date)) : []
  const isPicked = (m: Mark) => m.events.some((e) => picked.includes(e.id))
  const faint = (m: Mark, name: string) => (topic && topic !== name) || (asked.length > 0 && !m.events.some(fits))
  /** names where there is room: first of what is picked, then of the turning points from the newest on, then of the rest */
  const labelsOf = (row: number) => {
    const taken: [number, number][] = [], some = marks[row].filter((m) => seen(xOf(m)) && (m.step || m.events.length === 1 || isPicked(m)))
    const rank = (m: Mark) => (isPicked(m) ? 0 : m.step ? 1 : 2)
    return some.sort((p, q) => rank(p) - rank(q) || q.from - p.from).flatMap((m) => {
      const left = Math.max(side + 4, Math.min(xOf(m) - 11, size.w - LABEL - 4))
      if (taken.some(([from, to]) => left < to + 10 && left + LABEL > from - 10)) return []
      taken.push([left, left + LABEL])
      return [{ m, left, e: m.events.find((e) => picked.includes(e.id)) || m.step || m.events[0] }]
    })
  }
  const press = (m: Mark) => {
    if (m.events.length === 1) pick([m.events[0].id])
    else {
      const to = around(m.events)
      if (m.to === m.from || b - a <= (to.b - to.a) * 1.1) pick(m.events.map((e) => e.id))       // no zooming tells them apart
      else { setOver(null); glide(to) }
    }
  }
  const choose = (name: string) => {
    if (topic === name) { setTopic(""); glide(whole); return }
    setTopic(name)
    const mine = rows.find((r) => r.name === name)?.mine
    if (mine?.length) glide(around(mine))
  }
  const next = () => { if (hits.length) pick([(hits.find((e) => timeOf(e.date) > timeOf(hits.find((x) => x.id === first)?.date || "0001")) || hits[0]).id]) }
  const close = b - a < 200 * DAY, says = close ? { month: "short", day: "numeric", year: "numeric" } as const : { month: "short", year: "numeric" } as const

  return (
    <section aria-label="Timeline of the journey" className={cn("overflow-hidden rounded-lg border bg-card", big && "fixed inset-0 z-40 flex flex-col rounded-none border-0")}>
      <div className="flex flex-wrap items-center gap-2 border-b p-2">
        <form className="relative min-w-44 flex-1 sm:max-w-72" onSubmit={(e) => { e.preventDefault(); next() }}>
          <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input value={words} onChange={(e) => setWords(e.target.value)} className="pl-8" placeholder="Find a visit, test or doctor" aria-label="Find in the journey. Enter goes to the next one" />
        </form>
        {asked.length > 0 && <Button size="sm" variant="ghost" disabled={!hits.length} onClick={next}>{hits.length ? `${hits.length} found, go to next` : "Nothing found"}</Button>}
        <span className="ml-auto px-1 text-xs whitespace-nowrap text-muted-foreground tabular-nums">{say(a, says)} to {say(b, says)}</span>
        <Button size="sm" variant="outline" onClick={() => glide({ a: today - 365 * DAY, b: whole.b })}>Last 12 months</Button>
        <Button size="sm" variant="outline" disabled={!view && !topic} onClick={() => { setTopic(""); glide(whole) }}>Show all</Button>
        <div className="flex gap-1">
          <Button size="icon-sm" variant="outline" aria-label="Zoom out" title="Zoom out" disabled={!view} onClick={() => glide(zoomed({ a, b }, 2))}><MinusIcon /></Button>
          <Button size="icon-sm" variant="outline" aria-label="Zoom in" title="Zoom in" disabled={b - a <= CLOSEST * 1.01} onClick={() => glide(zoomed({ a, b }, 0.5))}><PlusIcon /></Button>
          <Button size="icon-sm" variant="outline" aria-label={big ? "Make it small again" : "Fill the window"} title={big ? "Make it small again" : "Fill the window"} aria-pressed={big} onClick={() => setBig(!big)}>{big ? <Minimize2Icon /> : <Maximize2Icon />}</Button>
        </div>
      </div>

      <div className={cn("grid", children && "lg:grid-cols-[minmax(0,1fr)_22rem]", big && "min-h-0 flex-1 max-lg:overflow-y-auto")}>
        <div className={cn("flex min-w-0 flex-col", big && "min-h-0")}>
          <div ref={box} tabIndex={0} role="group" aria-label="Timeline, oldest on the left. Arrow keys move it, plus and minus zoom" onKeyDown={key}
            onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onDoubleClick={(e) => { if (e.target === e.currentTarget || !(e.target as Element).closest("button")) { const r = e.currentTarget.getBoundingClientRect(); glide(zoomed({ a, b }, 0.4, a + ((e.clientX - r.left - side) / width) * (b - a))) } }}
            onClickCapture={(e) => { if (dragged.current >= 5 && e.detail) { e.stopPropagation(); e.preventDefault() } }}
            className={cn("relative cursor-grab touch-pan-y overflow-x-hidden overflow-y-auto outline-none select-none focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset active:cursor-grabbing", big && "min-h-0 flex-1")} style={big ? undefined : { height: Math.min(H, 640) }}>
            {size.w > 0 && (
              <div className="relative" style={{ height: H }}>
                <svg width={size.w} height={H} className="absolute inset-0" aria-hidden>
                  <defs>{rows.map((r, i) => <marker key={r.name} id={`mv-tip-${i}`} viewBox="0 0 6 6" refX={5} refY={3} markerWidth={5} markerHeight={5} orient="auto"><path d="M0 0L6 3L0 6Z" fill={r.name ? colorOf(i) : "var(--muted-foreground)"} /></marker>)}</defs>
                  {rows.map((r, i) => <rect key={r.name} x={0} width={size.w} y={AXIS + i * tall} height={tall} className={cn(i % 2 ? "fill-transparent" : "fill-foreground/[0.02]")} />)}
                  {ticks({ a, b }, width).map((t) => <line key={t.t} x1={X(t.t)} x2={X(t.t)} y1={AXIS} y2={H} className={t.strong ? "stroke-foreground/15" : "stroke-foreground/6"} />)}
                  {rows.map((r, i) => {
                    const y = baseOf(i), color = r.name ? colorOf(i) : "var(--muted-foreground)", at = new Map(marks[i].flatMap((m) => m.events.map((e): [number, Mark] => [e.id, m])))
                    if (!r.mine.length) return null
                    return (
                      <g key={r.name} className={cn("transition-opacity", topic && topic !== r.name && "opacity-25")}>
                        <line x1={xOf(marks[i][0])} x2={xOf(marks[i].at(-1)!)} y1={y} y2={y} stroke={color} strokeWidth={2} strokeOpacity={r.name ? 0.4 : 0.2} />
                        {j.topics[i]?.steps.map((s) => {
                          const from = at.get(s.from), to = at.get(s.record)
                          if (!from || !to || from === to) return null
                          const [p, q] = [xOf(from), xOf(to)], h = Math.min(20, 6 + Math.abs(q - p) * 0.1), on = picked.includes(s.record) || picked.includes(s.from)
                          return <path key={s.record} d={`M${p} ${y - 12}C${p + (q - p) * 0.2} ${y - 12 - h} ${q - (q - p) * 0.2} ${y - 12 - h} ${q} ${y - 13}`} fill="none" stroke={color} strokeWidth={on ? 2 : 1.25} strokeOpacity={on ? 1 : 0.55} markerEnd={`url(#mv-tip-${i})`} />
                        })}
                      </g>
                    )
                  })}
                  <line x1={X(today)} x2={X(today)} y1={AXIS} y2={H} strokeDasharray="4 3" className="stroke-foreground/50" />
                </svg>

                {rows.map((r, i) => {
                  const color = r.name ? colorOf(i) : "var(--muted-foreground)", y = baseOf(i)
                  return (
                    <React.Fragment key={r.name}>
                      {marks[i].map((m) => {
                        const x = xOf(m)
                        if (!seen(x)) return null
                        const one = m.events.length === 1, e = m.events[0], on = isPicked(m), later = m.from > today
                        return (
                          <button key={m.key} type="button" onClick={() => press(m)} aria-pressed={on} style={{ left: x - 12, top: y - 12, opacity: faint(m, r.name) ? 0.2 : 1 }}
                            aria-label={one ? `${e.date}, ${e.title}${e.doctor ? `, ${e.doctor}` : ""}` : `${m.events.length} visits and tests, ${e.date} to ${m.events.at(-1)!.date}. Zoom in`}
                            onPointerEnter={(p) => p.pointerType === "mouse" && !fingers.current.size && setOver({ m, row: i })} onPointerLeave={() => setOver(null)} onFocus={(f) => f.target.matches(":focus-visible") && setOver({ m, row: i })} onBlur={() => setOver(null)}
                            className="group absolute grid size-6 cursor-pointer place-items-center rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring">
                            {m.step || !one ? (
                              <span className={cn("grid h-[22px] min-w-[22px] place-items-center rounded-full border-[1.5px] bg-card px-1 text-[11px] leading-none font-semibold text-foreground tabular-nums group-hover:bg-accent", later && "border-dashed", !m.step && "font-medium text-muted-foreground")}
                                style={{ borderColor: color, ...(on ? { background: color, color: "var(--card)" } : {}) }}>{one ? <TypeIcon e={e} className="size-3" style={on ? undefined : { color }} /> : m.events.length}</span>
                            ) : <span className={cn("size-2.5 rounded-full border-[1.5px] group-hover:scale-125", later && "border-dashed")} style={{ borderColor: color, background: later ? "var(--card)" : color, boxShadow: on ? `0 0 0 3px var(--card), 0 0 0 5px ${color}` : undefined }} />}
                          </button>
                        )
                      })}
                      {labelsOf(i).map(({ m, left, e }) => (
                        <button key={m.key} type="button" tabIndex={-1} aria-hidden onClick={() => press(m)} style={{ left, top: y + 15, width: LABEL, opacity: faint(m, r.name) ? 0.2 : 1, textShadow: "0 0 3px var(--card), 0 0 3px var(--card), 0 0 3px var(--card)" }}
                          className="absolute cursor-pointer text-left leading-tight">
                          <span className={cn("block truncate text-xs", m.step || isPicked(m) ? "font-medium" : "text-muted-foreground")}>{e.title}</span>
                          <span className="block truncate text-[11px] text-muted-foreground tabular-nums">{m.events.length > 1 ? `and ${m.events.length - 1} more, ${e.date.slice(0, 7)}` : [e.date, e.doctor].filter(Boolean).join(", ")}</span>
                        </button>
                      ))}
                    </React.Fragment>
                  )
                })}

                <div className="pointer-events-none sticky top-0 z-10 border-b bg-card" style={{ height: AXIS }}>
                  {ticks({ a, b }, width).map((t) => X(t.t) > side - 2 && X(t.t) < size.w - 20 && Math.abs(X(t.t) + 18 - X(today)) > 44 && <span key={t.t} style={{ left: X(t.t) + 5 }} className={cn("absolute top-2 text-xs whitespace-nowrap tabular-nums", t.strong ? "font-semibold" : "text-muted-foreground")}>{t.name}</span>)}
                  {seen(X(today)) && <span style={{ left: Math.min(X(today), size.w - 24) }} className="absolute top-1.5 -translate-x-1/2 rounded bg-foreground px-1.5 py-0.5 text-[11px] font-medium text-background">Today</span>}
                  {side > 0 && <span className="absolute inset-y-0 left-0 border-r bg-card" style={{ width: side }} />}
                </div>
                {rows.map((r, i) => {
                  const due = j.asks.filter((x) => x.topic === r.name && (x.state === "late" || x.state === "waiting")).length
                  return (
                    <div key={r.name} style={{ top: AXIS + i * tall, ...(side ? { width: side, height: tall } : {}) }}
                      className={cn("absolute left-0 flex", side ? cn("flex-col gap-0.5 border-r border-b p-2.5", topic === r.name && r.name ? "bg-accent" : "bg-card") : "max-w-full items-baseline gap-2 px-2 pt-0.5")}>
                      <button type="button" disabled={!r.name} aria-pressed={!!r.name && topic === r.name} onClick={() => choose(r.name)} title={r.name ? "Show only this one" : undefined}
                        className="flex min-w-0 cursor-pointer items-start gap-2 text-left text-sm leading-tight font-semibold outline-none hover:underline focus-visible:underline disabled:cursor-default disabled:font-medium disabled:text-muted-foreground disabled:no-underline">
                        <span className="mt-1 size-2 shrink-0 rounded-full" style={{ background: r.name ? colorOf(i) : "var(--muted-foreground)" }} /><span className={cn("break-words", side ? "line-clamp-2" : "truncate text-xs")}>{r.name || "Everything else"}</span>
                      </button>
                      {side > 0 && <span className="pl-4 text-xs text-muted-foreground">{count(r.mine.length, "visit or test", "visits and tests")}</span>}
                      {due > 0 && <button type="button" onClick={() => showOpen(r.name)} className={cn("cursor-pointer text-left text-xs whitespace-nowrap text-flag outline-none hover:underline focus-visible:underline", side && "pl-4")}>{due} still open</button>}
                    </div>
                  )
                })}

                {over && (
                  <div className="pointer-events-none absolute z-20 w-64 rounded-md border bg-popover p-2.5 text-xs shadow-lg"
                    style={{ left: Math.max(side + 4, Math.min(xOf(over.m) - 128, size.w - 260)), ...(over.row < rows.length - 1 || rows.length === 1 ? { top: baseOf(over.row) + 18 } : { bottom: H - baseOf(over.row) + 18 }) }}>
                    {over.m.events.length === 1 ? <>
                      <p className="text-sm leading-tight font-medium">{over.m.events[0].title}</p>
                      <p className="mt-0.5 text-muted-foreground tabular-nums">{[over.m.events[0].date, over.m.events[0].doctor, over.m.from > today && "booked"].filter(Boolean).join(", ")}</p>
                      {(over.m.events[0].result || over.m.events[0].saw[0]) && <p className="mt-1.5 line-clamp-3">{over.m.events[0].result || over.m.events[0].saw[0].text}</p>}
                    </> : <>
                      <ul className="grid gap-1">{over.m.events.slice(0, 6).map((e) => <li key={e.id} className="flex gap-2"><span className="shrink-0 text-muted-foreground tabular-nums">{e.date}</span><span className="truncate">{e.title}</span></li>)}</ul>
                      <p className="mt-1.5 text-muted-foreground">{over.m.events.length > 6 && `And ${over.m.events.length - 6} more. `}Press to open them up.</p>
                    </>}
                  </div>
                )}
              </div>
            )}
          </div>
          {size.w > 0 && <Overview rows={rows.map((r) => r.mine)} whole={whole} view={{ a, b }} side={side} width={size.w - side} today={today} set={set} />}
          <div className="flex flex-wrap items-center gap-x-1 gap-y-1 border-t px-2 py-1.5 text-xs text-muted-foreground">
            {TYPES.filter(([k]) => [...j.events, ...coming].some((e) => typeOf(e) === k)).map(([k, name, Icon]) => (
              <Button key={k} size="xs" variant="ghost" aria-pressed={!off.includes(k)} title={off.includes(k) ? "Show them" : "Hide them"} className={cn(off.includes(k) && "line-through opacity-50")} onClick={() => setOff(off.includes(k) ? off.filter((x) => x !== k) : [...off, k])}><Icon /> {name}</Button>
            ))}
            <span className="px-1.5">Drag to move, scroll or pinch to zoom, press a mark for the details.</span>
          </div>
        </div>
        {children && <aside className="relative min-w-0 border-t lg:border-t-0 lg:border-l"><div className="p-4 lg:absolute lg:inset-0 lg:overflow-y-auto">{children}</div></aside>}
      </div>
    </section>
  )
}

/** All of the time in a narrow strip. The window in it is what is shown above: it can be dragged, also by its edges. */
function Overview({ rows, whole, view, side, width, today, set }: { rows: JourneyEvent[][]; whole: Span; view: Span; side: number; width: number; today: number; set: (s: Span) => void }) {
  const hold = React.useRef<{ part: "a" | "b" | "both"; at: number; from: Span } | null>(null)
  const per = (whole.b - whole.a) / Math.max(width, 1), X = (t: number) => (t - whole.a) / per, a = X(view.a), b = X(view.b), high = (STRIP - 16) / Math.max(rows.length, 1)
  const down = (e: React.PointerEvent<SVGSVGElement>) => {
    const x = e.clientX - e.currentTarget.getBoundingClientRect().left, span = view.b - view.a, t = whole.a + x * per
    const part = Math.abs(x - a) < 9 ? "a" : Math.abs(x - b) < 9 ? "b" : "both", from = part === "both" && (x < a || x > b) ? { a: t - span / 2, b: t + span / 2 } : view
    e.currentTarget.setPointerCapture(e.pointerId)
    hold.current = { part, at: x, from }
    if (from !== view) set(from)
  }
  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    const h = hold.current
    if (!h) return
    const by = (e.clientX - e.currentTarget.getBoundingClientRect().left - h.at) * per
    set({ a: h.part === "b" ? h.from.a : Math.min(h.from.a + by, h.part === "a" ? h.from.b - CLOSEST : Infinity), b: h.part === "a" ? h.from.b : Math.max(h.from.b + by, h.part === "b" ? h.from.a + CLOSEST : -Infinity) })
  }
  return (
    <div className="flex border-t" aria-hidden>
      {side > 0 && <span className="shrink-0 border-r px-2.5 py-1.5 text-xs text-muted-foreground" style={{ width: side }}>All of it</span>}
      <svg width={width} height={STRIP} className="block cursor-pointer touch-none bg-muted/30" onPointerDown={down} onPointerMove={move} onPointerUp={() => { hold.current = null }} onPointerCancel={() => { hold.current = null }}>
        {rows.map((mine, i) => mine.map((e) => <rect key={e.id} x={X(timeOf(e.date)) - 1} y={4 + i * high} width={2} height={Math.max(high - 2, 2)} style={{ fill: e.topic ? colorOf(i) : "var(--muted-foreground)" }} opacity={e.topic ? 0.9 : 0.5} />))}
        {ticks(whole, width).filter((t) => t.strong).map((t) => <text key={t.t} x={X(t.t) + 2} y={STRIP - 3} className="fill-muted-foreground text-[10px]">{t.name}</text>)}
        <line x1={X(today)} x2={X(today)} y1={0} y2={STRIP} strokeDasharray="3 3" className="stroke-foreground/40" />
        <rect x={0} width={Math.max(a, 0)} height={STRIP} className="fill-background/70" /><rect x={b} width={Math.max(width - b, 0)} height={STRIP} className="fill-background/70" />
        <rect x={a + 0.5} y={0.5} width={Math.max(b - a - 1, 4)} height={STRIP - 1} rx={3} className="cursor-grab fill-foreground/5 stroke-foreground/40" />
        {[a, b].map((x, i) => <rect key={i} x={Math.min(Math.max(x - 2, 0), width - 4)} y={STRIP / 2 - 8} width={4} height={16} rx={2} className="cursor-ew-resize fill-foreground/60" />)}
      </svg>
    </div>
  )
}
