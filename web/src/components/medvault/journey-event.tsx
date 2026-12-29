"use client"

// What is beside the timeline of the journey when a mark is pressed: what happened there, what it came from, what followed,
// and what was asked for.

import * as React from "react"
import { CalendarCheckIcon, CheckIcon, ChevronLeftIcon, ChevronRightIcon, CircleAlertIcon, ClockIcon, SparklesIcon, XIcon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { Journey, JourneyEvent } from "@/lib/records-api"
import { Doctor } from "./doctor-card"
import { colorOf, timeOf, TypeIcon } from "./journey-map"
import { count, Dots, outside, useRecords, Value } from "./records-parts"

export const link = "rounded-sm text-left underline decoration-dotted underline-offset-2 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
export const Wrote = ({ quote }: { quote: string }) => quote ? <span className="mt-0.5 block border-l-2 pl-2 text-xs text-muted-foreground">They wrote: &ldquo;{quote}&rdquo;</span> : null
export const STATES = {
  late: { name: "Nothing since", icon: CircleAlertIcon, look: "bg-flag/15 text-flag" }, waiting: { name: "Waiting", icon: ClockIcon, look: "bg-info/15 text-info" },
  planned: { name: "Booked", icon: CalendarCheckIcon, look: "bg-ok/15 text-ok" }, done: { name: "Done", icon: CheckIcon, look: "bg-ok/15 text-ok" }, no: { name: "Not needed", icon: CheckIcon, look: "bg-muted text-muted-foreground" },
}

/** "6 weeks" between two dates */
function apart(from: string, to: string) {
  const days = Math.round(Math.abs(timeOf(to) - timeOf(from)) / 864e5)
  return !days ? "the same day" : days < 14 ? count(days, "day") : days < 70 ? count(Math.round(days / 7), "week") : days < 700 ? count(Math.round(days / 30.4), "month") : count(Math.round(days / 365.25), "year")
}
const Head = ({ children }: { children: React.ReactNode }) => <h4 className="text-xs font-medium text-muted-foreground">{children}</h4>

export function EventDetails({ some, all, j, pick }: { some: JourneyEvent[]; /** oldest first, with the booked ones */ all: JourneyEvent[]; j: Journey; pick: (ids: number[]) => void }) {
  const { open, ask, partsOf } = useRecords()
  const close = <Button size="icon-sm" variant="ghost" className="-mt-1 -mr-1 shrink-0" aria-label="Close the details" onClick={() => pick([])}><XIcon /></Button>
  const line = (e: JourneyEvent, says?: string) => (
      <button key={e.id} type="button" onClick={() => pick([e.id])} className="flex w-full gap-2 rounded-md border px-2.5 py-1.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring/50">
        <TypeIcon e={e} className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
        <span className="min-w-0"><span className="block leading-snug break-words">{e.title}</span><span className="block text-xs text-muted-foreground tabular-nums">{[e.date, says].filter(Boolean).join(", ")}</span></span>
      </button>
  )
  if (some.length > 1) return (
    <div className="grid gap-3 text-sm">
      <div className="flex items-start gap-2"><h3 className="flex-1 font-semibold">{count(some.length, "visit or test", "visits and tests")}, {some[0].date}{some.at(-1)!.date !== some[0].date && ` to ${some.at(-1)!.date}`}</h3>{close}</div>
      <div className="grid gap-1.5">{some.map((e) => line(e, e.doctor))}</div>
    </div>
  )
  const e = some[0], t = j.topics.findIndex((x) => x.name === e.topic), steps = j.topics[t]?.steps || []
  const step = steps.find((s) => s.record === e.id), at = (id: number) => all.find((x) => x.id === id)
  const from = step && at(step.from), led = steps.filter((s) => s.from === e.id).flatMap((s) => at(s.record) || [])
  const row = all.filter((x) => x.topic === e.topic), i = row.findIndex((x) => x.id === e.id), before = row[i - 1], after = row[i + 1]
  const parts = partsOf.get(e.id) || [], off = parts.filter(outside), numbers = parts.filter((r) => r.kind === "lab" || r.kind === "vital").length, reports = parts.filter((r) => r.kind === "test" || r.kind === "procedure")
  const asks = j.asks.filter((a) => a.record === e.id)
  return (
    <div className="grid gap-4 text-sm" aria-live="polite">
      <div className="grid gap-1">
        <div className="flex items-start gap-2">
          <TypeIcon e={e} className="mt-0.5 size-4 shrink-0" style={{ color: e.topic ? colorOf(t) : "var(--muted-foreground)" }} />
          <h3 className="min-w-0 flex-1 text-base leading-snug font-semibold break-words">{e.title}</h3>{close}
        </div>
        <span className="tabular-nums">{e.date.length === 10 ? new Date(timeOf(e.date)).toLocaleDateString("en-US", { timeZone: "UTC", weekday: "long", year: "numeric", month: "long", day: "numeric" }) : e.date}</span>
        <Dots>{[e.doctor && <Doctor name={e.doctor} />, e.place, e.topic]}</Dots>
      </div>
      {step?.text && <p className="border-l-2 pl-3" style={{ borderColor: colorOf(t) }}>{step.text}</p>}
      {e.result && <div className="grid gap-1"><Head>What came out of it</Head><p>{e.result}</p></div>}
      {e.saw.length > 0 && <div className="grid gap-1"><Head>How the doctor saw it</Head><ul className="grid gap-2">{e.saw.map((x, n) => <li key={n}>{x.text}<Wrote quote={x.quote} /></li>)}</ul></div>}
      {(numbers > 0 || reports.length > 0) && (
        <div className="grid gap-1.5"><Head>Results from that visit</Head>
          {off.slice(0, 6).map((r) => <button key={r.id} type="button" onClick={() => open({ id: r.id })} className="flex justify-between gap-3 rounded-sm text-left hover:underline"><span className="min-w-0 break-words">{r.title}</span><Value r={r} /></button>)}
          {reports.slice(0, 4).map((r) => <button key={r.id} type="button" onClick={() => open({ id: r.id })} className={link}>{r.title}</button>)}
          {numbers > 0 && <span className="text-xs text-muted-foreground">{count(numbers, "value")}, {off.length ? `${off.length} outside the range` : "none marked outside the range"}</span>}
        </div>
      )}
      {asks.length > 0 && <div className="grid gap-1.5"><Head>Asked for here</Head>{asks.map((a) => { const s = STATES[a.state]; return <div key={a.id} className="flex items-start gap-2"><span className="min-w-0 flex-1 break-words">{a.what}</span><Badge className={s.look}><s.icon /> {s.name}</Badge></div> })}</div>}
      {from && <div className="grid gap-1.5"><Head>Came from</Head>{line(from, `${apart(from.date, e.date)} earlier`)}</div>}
      {led.length > 0 && <div className="grid gap-1.5"><Head>Led to</Head>{led.map((x) => line(x, `${apart(e.date, x.date)} later`))}</div>}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => open({ id: e.id })}>Open {e.kind === "visit" ? "the visit" : "the record"}</Button>
        <Button size="sm" variant="outline" onClick={() => ask(`Explain "${e.title}" of ${e.date} (record ${e.id}) in plain language: why it was done, what came out of it, what it changed for me, and what I should still ask about it. Use my health journey.`)}><SparklesIcon /> Explain it</Button>
      </div>
      <div className="grid grid-cols-2 gap-2 border-t pt-3">
        <Button size="sm" variant="ghost" className="justify-start" disabled={!before} title={before?.title} onClick={() => pick([before.id])}><ChevronLeftIcon /> {before ? `${apart(before.date, e.date)} earlier` : "The first"}</Button>
        <Button size="sm" variant="ghost" className="justify-end" disabled={!after} title={after?.title} onClick={() => pick([after.id])}>{after ? `${apart(e.date, after.date)} later` : "The latest"} <ChevronRightIcon /></Button>
      </div>
    </div>
  )
}
