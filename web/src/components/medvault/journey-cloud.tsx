"use client"

// The journey as a cloud: time from left to right, a glow for each health problem, a star for each visit or test, and
// lines from what led to what. A tap on a star shows what it was.

import * as React from "react"
import { ZoomInIcon, ZoomOutIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import type { Journey, JourneyEvent } from "@/lib/records-api"
import { cn } from "@/lib/utils"

const LANE = 126, TOP = 40, LEFT = 24, DUST = 56, LABEL = 132
/** the three biggest have a color, always the same; the rest is told apart by its name and place */
export const colorOf = (i: number) => (i >= 0 && i < 3 ? `var(--place-${i + 1})` : "#8e9bb0")

type Star = { e: JourneyEvent; x: number; y: number; lane: number; big: boolean }

/** Later is always further right, long quiet times are shortened, and names don't run into each other. */
function place(j: Journey) {
  const lane = new Map(j.topics.map((t, i) => [t.name, i])), big = new Set(j.topics.flatMap((t) => t.steps.map((s) => s.record)))
  const last = new Map<number, { x: number; named: number }>()
  const stars: Star[] = [], years: { x: number; name: string }[] = []
  let x = LEFT, day = 0
  j.events.forEach((e, i) => {
    const l = e.topic ? lane.get(e.topic)! : j.topics.length, now = Date.parse(e.date.padEnd(10, "-01").slice(0, 10)) / 864e5 || day
    const at = last.get(l) || { x: -99, named: -999 }, named = big.has(e.id)
    x = Math.max(x + (day ? Math.min(Math.max((now - day) * 0.7, l === j.topics.length ? 5 : 9), 80) : 16), at.x + (e.topic ? 22 : 12), named ? at.named + LABEL + 8 : 0)
    day = now
    last.set(l, { x, named: named ? x : at.named })
    const year = e.date.slice(0, 4)
    if (years.at(-1)?.name !== year) years.push({ x, name: year })
    stars.push({ e, x, lane: l, big: named, y: e.topic ? TOP + l * LANE + 50 + Math.sin(i * 2.4) * 13 : TOP + l * LANE + 22 + Math.sin(i * 2.4) * 9 })
  })
  return { stars, years, end: x }
}

const bend = (a: Star, b: Star) => { const m = (a.x + b.x) / 2; return `M${a.x},${a.y} C${m},${a.y} ${m},${b.y} ${b.x},${b.y}` }

/** the haze from one visit to the next, uneven like a cloud */
const between = (a: Star, b: Star) => {
  const n = Math.min(Math.floor((b.x - a.x) / 34), 40)
  return Array.from({ length: Math.max(n, 0) }, (_, i) => {
    const t = (i + 1) / (n + 1), seed = a.x * 0.13 + i * 2.7
    return [a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t + Math.sin(seed) * 17, 25 + Math.abs(Math.cos(seed * 1.7)) * 16]
  })
}

export function Cloud({ j, topic, picked, pick, open }: { j: Journey; topic: string; picked: number | null; pick: (e: JourneyEvent) => void; open: (topic: string) => void }) {
  const { stars, years, end } = React.useMemo(() => place(j), [j])
  const [room, setRoom] = React.useState(0)
  const [near, setNear] = React.useState(false)       // zoomed in; otherwise all of it fits
  const [over, setOver] = React.useState<Star | null>(null)
  const watch = React.useCallback((el: HTMLDivElement | null) => {
    if (!el) return
    const o = new ResizeObserver(() => setRoom(el.clientWidth))
    o.observe(el)
    return () => o.disconnect()
  }, [])
  const fit = (room - LEFT - LABEL) / Math.max(end - LEFT, 1), scale = near ? Math.max(1, fit) : fit, at = (x: number) => LEFT + (x - LEFT) * scale
  const all = stars.map((s) => ({ ...s, x: at(s.x) })), w = Math.max(room, at(end) + LABEL), h = TOP + j.topics.length * LANE + (all.some((s) => !s.e.topic) ? DUST : 0) + 8
  const byId = new Map(all.map((s) => [s.e.id, s]))
  // names where there is room for them: the first and the last of each problem, and what fits between
  const named = new Set(j.topics.flatMap((_, i) => {
    const big = all.filter((s) => s.lane === i && s.big), end = big.at(-1)
    let free = -Infinity
    return big.filter((s) => { const ok = s.x >= free && (s === end || end!.x - s.x >= LABEL + 6 || s === big[0]); if (ok) free = s.x + LABEL + 6; return ok }).map((s) => s.e.id)
  }))
  const marks = years.filter((y, i) => i === years.length - 1 || at(years[i + 1].x) - at(y.x) > 36)
  const dim = (name: string) => (topic && topic !== name ? "opacity-20" : "")
  return (
    // always a night sky, also in the light theme
    <div className="dark relative">
    <div ref={watch} className="relative overflow-x-auto rounded-lg border bg-[#080b12] text-foreground" tabIndex={0} role="group" aria-label="The journey as a cloud, oldest on the left">
      <div className="relative" style={{ width: w, height: h }}>
        <svg width={w} height={h} className="absolute inset-0" aria-hidden>
          <defs><filter id="mv-haze" x="-20%" y="-60%" width="140%" height="220%"><feGaussianBlur stdDeviation="20" /></filter></defs>
          {marks.map((y) => <line key={y.name} x1={at(y.x)} x2={at(y.x)} y1={24} y2={h} stroke="#fff" strokeOpacity={0.09} />)}
          {j.topics.map((t, i) => {
            const mine = all.filter((s) => s.lane === i), color = colorOf(i)
            return (
              <g key={t.name} className={cn("transition-opacity", dim(t.name))}>
                <g filter="url(#mv-haze)" style={{ mixBlendMode: "screen" }}>
                  {mine.map((s, n) => <React.Fragment key={s.e.id}>
                    <circle cx={s.x} cy={s.y} r={s.big ? 46 : 30} fill={color} opacity={s.big ? 0.34 : 0.22} />
                    <circle cx={s.x + Math.sin(n * 5.1) * 34} cy={s.y + Math.cos(n * 3.7) * 26} r={24} fill={color} opacity={0.2} />
                    {n > 0 && between(mine[n - 1], s).map(([x, y, r], k) => <circle key={k} cx={x} cy={y} r={r} fill={color} opacity={0.17} />)}
                  </React.Fragment>)}
                </g>
                {mine.slice(1).map((s, n) => <path key={s.e.id} d={bend(mine[n], s)} fill="none" stroke={color} strokeOpacity={0.35} />)}
                {t.steps.map((s) => { const a = byId.get(s.from), b = byId.get(s.record); return a && b && <path key={s.record} d={bend(a, b)} fill="none" stroke={color} strokeWidth={2} /> })}
              </g>
            )
          })}
        </svg>
        {marks.map((y) => <span key={y.name} className="absolute top-1.5 text-xs text-muted-foreground tabular-nums" style={{ left: at(y.x) + 4 }}>{y.name}</span>)}
        {j.topics.map((t, i) => {
          const mine = all.filter((s) => s.lane === i), late = j.asks.filter((a) => a.topic === t.name && (a.state === "late" || a.state === "waiting")).length
          if (!mine.length) return null
          return (
            <React.Fragment key={t.name}>
              <span className={cn("absolute text-sm font-semibold whitespace-nowrap transition-opacity", dim(t.name))} style={{ left: mine[0].x - 6, top: TOP + i * LANE - 4 }}>{t.name}</span>
              {late > 0 && (
                <button type="button" onClick={() => open(t.name)} style={{ left: mine[mine.length - 1].x + 24, top: mine[mine.length - 1].y - 13 }}
                  className={cn("absolute flex items-center gap-1.5 rounded-full px-1.5 py-1 text-xs whitespace-nowrap outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring", dim(t.name))}>
                  <span className="size-3 rounded-full border-2 border-dashed border-flag" />{late} still open
                </button>
              )}
            </React.Fragment>
          )
        })}
        {all.map((s) => (
          <button key={s.e.id} type="button" onClick={() => pick(s.e)} aria-pressed={picked === s.e.id} aria-label={`${s.e.date}, ${s.e.title}${s.e.doctor ? `, ${s.e.doctor}` : ""}`}
            onPointerEnter={(p) => p.pointerType === "mouse" && setOver(s)} onPointerLeave={() => setOver(null)} onFocus={() => setOver(s)} onBlur={() => setOver(null)}
            style={{ left: s.x - 12, top: s.y - 12 }} className={cn("group absolute grid size-6 place-items-center rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring", s.e.topic ? dim(s.e.topic) : topic && "opacity-20")}>
            <span className={cn("rounded-full bg-white ring-2 transition-transform group-hover:scale-150", s.big ? "size-3" : s.e.topic ? "size-2" : "size-1 bg-white/60 ring-0", picked === s.e.id && "scale-150")}
              style={{ "--tw-ring-color": s.e.topic ? colorOf(s.lane) : undefined, boxShadow: s.big ? `0 0 0 2px ${colorOf(s.lane)}, 0 0 14px 3px ${colorOf(s.lane)}` : undefined } as React.CSSProperties} />
            {named.has(s.e.id) && <span className="pointer-events-none absolute left-0 line-clamp-2 text-left text-xs leading-tight text-foreground/90" style={{ width: LABEL, top: TOP + s.lane * LANE + 88 - s.y }}>{s.e.title}</span>}
          </button>
        ))}
        {over && (
          <div className="pointer-events-none absolute z-20 w-60 rounded-lg border bg-popover p-2 text-xs shadow-lg"
            style={{ left: Math.max(4, Math.min(over.x - 120, w - 244)), ...(over.y > 110 ? { bottom: h - over.y + 16 } : { top: over.y + 16 }) }}>
            <p className="font-medium text-foreground">{over.e.title}</p>
            <p className="text-muted-foreground">{[over.e.date, over.e.doctor].filter(Boolean).join(", ")}</p>
            {over.e.result && <p className="mt-1 line-clamp-3">{over.e.result}</p>}
          </div>
        )}
      </div>
    </div>
    {fit < 1 && <Button size="xs" variant="outline" className="absolute top-1.5 right-1.5 bg-[#080b12] text-foreground" onClick={() => setNear(!near)}>{near ? <><ZoomOutIcon /> Show all</> : <><ZoomInIcon /> Zoom in</>}</Button>}
    </div>
  )
}
