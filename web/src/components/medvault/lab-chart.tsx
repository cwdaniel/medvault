"use client"

// One test over time: a line through its results, with the normal range behind it, and a mark for each hospital when there
// are several. Which results can be compared is decided on the server (medvault/records/store.py); the others are only in the table.

import * as React from "react"
import type { HealthRecord } from "@/lib/records-api"

/** a day in ms; "2026" and "2026-01" count from their first day */
export const time = (day: string) => Date.parse(`${day}-01-01`.slice(0, 10))

/** the hospitals of these results */
export const placesOf = (points: HealthRecord[]) => [...new Set(points.map((p) => p.place))]

const SHAPES = ["M0-4.5A4.5 4.5 0 1 1 0 4.5A4.5 4.5 0 1 1 0-4.5Z", "M-4-4H4V4H-4Z", "M0-5.2L5 3.8H-5Z", "M0-5.4L5.4 0L0 5.4L-5.4 0Z"]
/** A hospital looks the same in every chart; from the fourth on, and without a name, they share one look. */
function Mark({ place, places, big }: { place: string; places: string[]; big?: boolean }) {
  const i = places.indexOf(place), n = place && i >= 0 && i < 3 ? i : 3
  return <path d={SHAPES[n]} transform={big ? "scale(1.3)" : undefined} strokeWidth={2} className="stroke-card" style={{ fill: n < 3 ? `var(--place-${n + 1})` : "var(--muted-foreground)" }} />
}

export function Legend({ points, places }: { points: HealthRecord[]; places: string[] }) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
      {placesOf(points).map((p) => (
        <li key={p} className="flex items-center gap-1.5"><svg width={14} height={14} viewBox="-7 -7 14 14" aria-hidden><Mark place={p} places={places} /></svg>{p || "Hospital not named"}</li>
      ))}
    </ul>
  )
}

/** round steps that cover from..to */
function ticks(from: number, to: number) {
  const raw = (to - from) / 3
  const power = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw)!
  const out = []
  for (let n = Math.floor(from / step); n <= Math.ceil(to / step); n++) out.push(Number((n * step).toPrecision(10)))
  return out
}

export function Sparkline({ points }: { points: HealthRecord[] }) {
  const some = points.slice(-12)
  if (some.length < 2) return null
  const values = some.map((p) => p.data.num!)
  const low = Math.min(...values), high = Math.max(...values)
  const at = some.map((_, i) => [3 + (74 * i) / (some.length - 1), high === low ? 12 : 21 - (18 * (values[i] - low)) / (high - low)])
  return (
    <svg width={80} height={24} aria-hidden className="shrink-0 overflow-visible">
      <polyline points={at.map((p) => p.join(",")).join(" ")} fill="none" strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" className="stroke-muted-foreground/60" />
      <circle cx={at.at(-1)![0]} cy={at.at(-1)![1]} r={3} className="fill-info" />
    </svg>
  )
}

/** points: those that can be compared (Test.plot). span: the time it covers, for charts that are read together. at: a result to point out. */
export function LabChart({ name, points: some, places, span, at }: { name: string; points: HealthRecord[]; places: string[]; span?: [number, number]; at?: number }) {
  const several = placesOf(some).length > 1
  const box = React.useRef<HTMLDivElement>(null)
  const [width, setWidth] = React.useState(0)
  const [on, setOn] = React.useState<number | null>(null)
  React.useEffect(() => {
    if (!box.current) return
    const watch = new ResizeObserver(([e]) => setWidth(e.contentRect.width))
    watch.observe(box.current)
    return () => watch.disconnect()
  }, [])
  if (some.length < 2) return null

  const H = 190, LEFT = 44, RIGHT = 52, TOP = 12, BOTTOM = 26
  const last = some.at(-1)!
  const { low, high } = last.data
  const values = some.map((p) => p.data.num!)
  const y = ticks(...(() => {
    const all = [...values, ...[low, high].filter((v): v is number => v != null)]
    const a = Math.min(...all), b = Math.max(...all)
    return a === b ? [a - 1, b + 1] as const : [a, b] as const
  })())
  const [y0, y1] = [y[0], y.at(-1)!]
  const [t0, t1] = span || [time(some[0].date), time(last.date)]
  const X = (p: HealthRecord, i: number) => LEFT + (width - LEFT - RIGHT) * (t1 > t0 ? (time(p.date) - t0) / (t1 - t0) : i / (some.length - 1))
  const Y = (v: number) => TOP + (H - TOP - BOTTOM) * (1 - (v - y0) / (y1 - y0))
  const xs = some.map(X)
  const hit = on == null ? null : some[on]
  const follow = (e: React.PointerEvent<SVGSVGElement>) => {
    const px = e.clientX - e.currentTarget.getBoundingClientRect().left
    setOn(xs.reduce((best, x, i) => (Math.abs(x - px) < Math.abs(xs[best] - px) ? i : best), 0))
  }
  const key = (e: React.KeyboardEvent) => {
    const step = e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0
    if (!step) return
    e.preventDefault()
    setOn((o) => Math.max(0, Math.min(some.length - 1, (o ?? (step > 0 ? -1 : some.length)) + step)))
  }

  return (
    <div ref={box} className="relative" style={{ height: H }}>
      {width > 0 && (
        <svg width={width} height={H} tabIndex={0} role="img" aria-label={`${name} over time; the table below has every result`}
          className="block touch-pan-y rounded outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          onPointerMove={follow} onPointerDown={follow} onPointerLeave={() => setOn(null)} onKeyDown={key} onBlur={() => setOn(null)}>
          {(low != null || high != null) && (
            <rect x={LEFT} width={width - LEFT - RIGHT} y={Y(high ?? y1)} height={Math.max(0, Y(low ?? y0) - Y(high ?? y1))} className="fill-ok/10" />
          )}
          {y.map((v) => (
            <g key={v}>
              <line x1={LEFT} x2={width - RIGHT} y1={Y(v)} y2={Y(v)} className="stroke-border" />
              <text x={LEFT - 8} y={Y(v)} dy="0.35em" textAnchor="end" className="fill-muted-foreground text-[11px] tabular-nums">{v.toLocaleString()}</text>
            </g>
          ))}
          <text x={LEFT} y={H - 8} className="fill-muted-foreground text-[11px]">{span ? new Date(t0).toISOString().slice(0, 10) : some[0].date}</text>
          <text x={width - RIGHT} y={H - 8} textAnchor="end" className="fill-muted-foreground text-[11px]">{span ? new Date(t1).toISOString().slice(0, 10) : last.date}</text>
          {some.map((p, i) => p.id === at && <line key="at" x1={xs[i]} x2={xs[i]} y1={TOP} y2={H - BOTTOM} strokeDasharray="3 3" className="stroke-foreground/50" />)}
          {hit && <line x1={xs[on!]} x2={xs[on!]} y1={TOP} y2={H - BOTTOM} className="stroke-muted-foreground/60" />}
          <polyline points={some.map((p, i) => `${xs[i]},${Y(values[i])}`).join(" ")} fill="none" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" className={several ? "stroke-muted-foreground/60" : "stroke-info"} />
          {some.map((p, i) => several ? (
            <g key={p.id} transform={`translate(${xs[i]} ${Y(values[i])})`}><Mark place={p.place} places={places} big={i === on} /></g>
          ) : (
            <circle key={p.id} cx={xs[i]} cy={Y(values[i])} r={i === on ? 5 : 4} strokeWidth={2} className="fill-info stroke-card" />
          ))}
          <text x={xs.at(-1)! + 9} y={Y(values.at(-1)!)} dy="0.35em" className="fill-foreground text-xs font-medium">{last.data.value}</text>
        </svg>
      )}
      {hit && (
        <div className="pointer-events-none absolute top-0 z-10 rounded-md border bg-popover px-2.5 py-1.5 text-xs whitespace-nowrap shadow-md"
          style={xs[on!] > width / 2 ? { right: width - xs[on!] + 10 } : { left: xs[on!] + 10 }}>
          <div className="text-sm font-semibold">{hit.data.value} {hit.data.unit}</div>
          <div className="text-muted-foreground">{hit.date}{hit.data.flag && hit.data.flag !== "normal" && ` · ${hit.data.flag}`}</div>
          {several && <div className="flex items-center gap-1"><svg width={12} height={12} viewBox="-7 -7 14 14" aria-hidden><Mark place={hit.place} places={places} /></svg>{hit.place || "Hospital not named"}</div>}
          {several && hit.data.range && <div className="text-muted-foreground">normal there: {hit.data.range}</div>}
        </div>
      )}
    </div>
  )
}
