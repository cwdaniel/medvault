"use client"

// The tests of Health records: those of one panel, such as an EKG or a blood count, in one table with a column for each
// date, and one test on its own with its chart. What belongs to a panel is decided in medvault/records/together.py.

import * as React from "react"
import { ChevronDownIcon, CircleAlertIcon, SparklesIcon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import type { HealthRecord } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { LabChart, Legend, placesOf, Sparkline, time } from "./lab-chart"
import { count, outside, ResultTable, TrendLine, useRecords, Value, type Test } from "./records-parts"

/** The panels with more than one test; the others stand on their own. */
export function panelsOf(tests: Test[]) {
  const panels = new Map<string, Test[]>()
  for (const t of tests) if (t.panel) panels.set(t.panel, [...(panels.get(t.panel) || []), t])
  return [...panels].filter(([, all]) => all.length > 1)
}

/** a column: one day at one hospital */
const columnOf = (r: HealthRecord) => `${r.date}|${r.place}`
const FEW = 5

export function Panel({ name, tests }: { name: string; tests: Test[] }) {
  const { places, open, ask } = useRecords()
  const [shown, setShown] = React.useState(false)
  const [all, setAll] = React.useState(false)
  const [charts, setCharts] = React.useState(false)
  const [told, setTold] = React.useState(false)
  const [wide, setWide] = React.useState<string | null>(null)
  const days = [...new Set(tests.flatMap((t) => t.rows.map(columnOf)))].sort((a, b) => b.localeCompare(a))
  const columns = all ? days : days.slice(0, FEW)
  const last = tests.filter((t) => t.rows.some((r) => columnOf(r) === days[0])), off = tests.filter((t) => outside(t.rows.at(-1)!)).length
  const several = placesOf(tests.flatMap((t) => t.rows)).length > 1, ranges = tests.some((t) => t.rows.some((r) => r.data.range))
  return (
    <div className="min-w-0 rounded-lg border bg-card">
      <button onClick={() => setShown(!shown)} aria-expanded={shown} className="flex w-full items-start gap-3 rounded-lg p-3 text-left hover:bg-accent">
        <span className="grid min-w-0 flex-1 gap-1">
          <span className="flex flex-wrap items-center gap-2"><span className="font-medium">{name}</span>{off > 0 && <Badge className="bg-flag/15 text-flag">{off} outside the range</Badge>}</span>
          <span className="text-xs text-muted-foreground">{[count(tests.length, "value"), count(days.length, "date"), `newest ${days[0].split("|")[0] || "without a date"}`].join(" · ")}</span>
          {!shown && (
            <span className="flex flex-wrap gap-x-4 gap-y-0.5 text-sm">
              {last.slice(0, 8).map((t) => <span key={t.key}><span className="text-muted-foreground">{t.name}</span> <Value r={t.rows.findLast((r) => columnOf(r) === days[0])!} /></span>)}
              {last.length > 8 && <span className="text-muted-foreground">and {last.length - 8} more</span>}
            </span>
          )}
        </span>
        <ChevronDownIcon className={cn("mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform", shown && "rotate-180")} />
      </button>
      {shown && (
        <div className="border-t">
          <div className="flex flex-wrap gap-2 p-3">
            <Button size="sm" variant={charts ? "secondary" : "outline"} aria-pressed={charts} onClick={() => setCharts(!charts)}>{charts ? "Show the table" : "Show all charts"}</Button>
            {tests.some((t) => t.about) && !charts && <Button size="sm" variant={told ? "secondary" : "outline"} aria-pressed={told} onClick={() => setTold(!told)}>What the values mean</Button>}
            <Button size="sm" variant="outline" onClick={() => ask(`Explain my ${name} results in plain language: what the newest values say together, what has changed since the earlier ones, and what I should ask my doctor.`)}><SparklesIcon /> Explain them</Button>
          </div>
          {charts ? <div className="p-3 pt-0"><Together tests={tests} /></div> : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-muted-foreground">
                  <tr className="border-t align-bottom">
                    <th className="sticky left-0 z-10 bg-card px-3 py-1.5 font-normal">Value</th>
                    {columns.map((c, i) => { const [day, place] = c.split("|"); return <th key={c} className={cn("px-3 py-1.5 font-normal", !i && "font-medium text-foreground")}><span className="block whitespace-nowrap">{day || "No date"}</span>{several && <span className="block max-w-32 break-words">{place}</span>}</th> })}
                    {ranges && <th className="px-3 py-1.5 font-normal">Normal range</th>}<th className="px-3 py-1.5 font-normal"><span className="sr-only">Over time</span></th>
                  </tr>
                </thead>
                <tbody>
                  {tests.map((t) => {
                    const newest = t.rows.at(-1)!, unit = newest.data.unit, range = t.rows.findLast((r) => r.data.range)?.data.range
                    return (
                      <React.Fragment key={t.key}>
                        <tr className="border-t align-top">
                          <th scope="row" className="sticky left-0 z-10 max-w-44 min-w-28 bg-card px-3 py-1.5 text-left font-normal sm:max-w-64">
                            <button className="text-left font-medium break-words hover:underline" aria-expanded={wide === t.key} onClick={() => setWide(wide === t.key ? null : t.key)}>{t.name}</button>
                            {unit && <span className="text-xs text-muted-foreground"> {unit}</span>}
                          </th>
                          {columns.map((c) => {
                            const r = t.rows.findLast((x) => columnOf(x) === c)
                            return <td key={c} className="px-3 py-1.5 tabular-nums">{r && (
                              <button className={cn("text-left hover:underline", outside(r) && "font-semibold")} title="Open the record it is from" onClick={() => open({ id: r.id })}>
                                {r.data.value}{r.data.unit !== unit && r.data.unit && <span className="ml-1 text-xs font-normal text-muted-foreground">{r.data.unit}</span>}
                                {outside(r) && <span className="ml-1 inline-flex items-center gap-0.5 text-xs text-flag"><CircleAlertIcon className="size-3" />{r.data.flag}</span>}
                              </button>
                            )}</td>
                          })}
                          {ranges && <td className="px-3 py-1.5 whitespace-nowrap text-muted-foreground tabular-nums">{range}</td>}
                          <td className="px-3 py-1"><Sparkline points={t.plot} /></td>
                        </tr>
                        {told && t.about && <tr><td colSpan={columns.length + 3} className="px-3 pb-2"><p className="sticky left-3 max-w-[min(36rem,75vw)] text-xs text-muted-foreground">{t.about}</p></td></tr>}
                        {wide === t.key && (
                          <tr className="border-t"><td colSpan={columns.length + 3} className="p-3">
                            <div className="grid gap-2">
                              {t.about && !told && <p className="text-muted-foreground">{t.about}</p>}
                              {t.trend && <TrendLine trend={t.trend} />}
                              {t.plot.length > 1 ? <>{placesOf(t.plot).length > 1 && <Legend points={t.plot} places={places} />}<LabChart name={t.name} points={t.plot} places={places} /></>
                                : <p className="text-muted-foreground">There is no other result to compare it with.</p>}
                            </div>
                          </td></tr>
                        )}
                      </React.Fragment>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          {!charts && <div className="flex flex-wrap items-center gap-2 border-t px-3 py-2 text-xs text-muted-foreground">
            <span>Press a name for its chart, or a number for the record it is from.</span>
            {days.length > FEW && <Button size="xs" variant="ghost" onClick={() => setAll(!all)}>{all ? "Show only the newest" : `Show all ${days.length} dates`}</Button>}
          </div>}
        </div>
      )}
    </div>
  )
}

export function TestRow({ t, picked, pick }: { t: Test; picked: boolean; pick: (on: boolean) => void }) {
  const { places, open } = useRecords()
  const [wide, setWide] = React.useState(false)
  const last = t.rows.at(-1)!
  const several = placesOf(t.plot).length > 1, left = t.rows.filter((r) => r.data.num != null && r.date).length - t.plot.length
  return (
    <div className="rounded-lg border bg-card">
      <div className="flex items-center rounded-lg hover:bg-accent">
        <Checkbox className="ml-3" checked={picked} onCheckedChange={(on) => pick(!!on)} aria-label={`Tick ${t.name}`} />
        <button onClick={() => setWide(!wide)} aria-expanded={wide} className="flex min-w-0 flex-1 items-center gap-3 p-3 text-left">
          <span className="grid min-w-0 flex-1 gap-0.5">
            <span className="font-medium break-words">{t.name}</span>
            <span className="text-xs text-muted-foreground">{[last.date || "No date", t.rows.length > 1 && count(t.rows.length, "result"), placesOf(t.rows).length > 1 && count(placesOf(t.rows).length, "hospital"), last.data.range && `normal ${last.data.range}`].filter(Boolean).join(" · ")}</span>
            {t.trend && <TrendLine trend={t.trend} />}
          </span>
          <span className="hidden sm:block"><Sparkline points={t.plot} /></span>
          <span className="text-right"><Value r={last} /></span>
          <ChevronDownIcon className={cn("size-4 shrink-0 text-muted-foreground transition-transform", wide && "rotate-180")} />
        </button>
      </div>
      {wide && (
        <>
          {t.about && <p className="border-t p-3 text-sm text-muted-foreground">{t.about}</p>}
          {t.plot.length > 1 && (
            <div className="grid gap-1 border-t p-3">
              <p className="text-xs text-muted-foreground">{[t.plot.at(-1)!.data.unit, t.plot.at(-1)!.data.range && `the shaded area is the normal range${several ? ` at ${t.plot.at(-1)!.place || "the latest hospital"}` : ""}`].filter(Boolean).join(", ")}</p>
              {several && <Legend points={t.plot} places={places} />}
              <LabChart name={t.name} points={t.plot} places={places} />
              {several && <p className="text-xs text-muted-foreground">Labs measure a little differently, so a small jump between hospitals can come from the lab. Compare each result with its own normal range below.</p>}
              {left > 0 && <p className="text-xs text-muted-foreground">{count(left, "result")} in another unit: only in the table.</p>}
            </div>
          )}
          <ResultTable rows={[...t.rows].reverse()} open={open} />
        </>
      )}
    </div>
  )
}

/** Several tests under each other, over the same stretch of time. */
export function Together({ tests }: { tests: Test[] }) {
  const { places } = useRecords()
  const some = tests.filter((t) => t.plot.length > 1), alone = tests.filter((t) => t.plot.length < 2)
  const days = some.flatMap((t) => t.plot.map((p) => time(p.date)))
  const span: [number, number] = [Math.min(...days), Math.max(...days)]
  return (
    <div className="grid gap-4">
      {some.map((t) => (
        <div key={t.key} className="grid gap-1">
          <p className="text-sm font-medium">{t.name} <span className="font-normal text-muted-foreground">{t.plot.at(-1)!.data.unit}</span></p>
          {t.trend && <TrendLine trend={t.trend} />}
          <LabChart name={t.name} points={t.plot} places={places} span={span} />
        </div>
      ))}
      {placesOf(some.flatMap((t) => t.plot)).length > 1 && <Legend points={some.flatMap((t) => t.plot)} places={places} />}
      {alone.length > 0 && <p className="text-xs text-muted-foreground">Only one result to show so far: {alone.map((t) => t.name).join(", ")}.</p>}
    </div>
  )
}
