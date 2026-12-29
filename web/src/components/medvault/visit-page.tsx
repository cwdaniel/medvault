"use client"

// Every visit, and one visit with all that belongs to it: who was there, results next to earlier ones, reports, notes,
// medicines, scans, and what to ask about it.

import * as React from "react"
import { ArrowLeftIcon, CalendarIcon, CalendarPlusIcon, ChevronDownIcon, Loader2Icon, PencilIcon, ScanLineIcon, SparklesIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { api, fmtDate } from "@/lib/api"
import type { HealthRecord } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { Doctor } from "./doctor-card"
import { LabChart, Legend, placesOf, Sparkline } from "./lab-chart"
import { Body, count, Dots, Entries, entriesOf, failed, isUpcoming, outside, Told, TrendLine, useRecords, Value, whenOf } from "./records-parts"
import { useMV } from "./store"
import { VisitNotes } from "./visit-notes"
import { aboutVisit, Questions } from "./visit-questions"

const Unlisted = ({ v }: { v: HealthRecord }) => v.data.unlisted ? <p className="text-sm text-flag">Not on the hospital&apos;s list of {v.data.unlisted} any more. It may have been moved or cancelled, so check with them.</p> : null

/** What is coming up, the soonest first. */
function Upcoming() {
  const { all, open } = useRecords()
  const some = all.records.filter(isUpcoming).sort((a, b) => (a.date + (a.data.time || "")).localeCompare(b.date + (b.data.time || "")))
  return (
    <section className="grid gap-2 rounded-lg border border-info/40 bg-info/5 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="flex flex-1 items-center gap-2 font-semibold"><CalendarIcon className="size-4 text-info" /> Coming up</h3>
        <Button size="sm" variant="outline" onClick={() => open({ add: "visit", upcoming: true })}><CalendarPlusIcon /> Add an upcoming visit</Button>
      </div>
      {some.map((v) => (
        <div key={v.id} className="relative grid gap-0.5 rounded-lg border bg-card p-3 hover:bg-accent">
          <button type="button" onClick={() => open({ id: v.id })} className="text-left font-medium break-words outline-none after:absolute after:inset-0 after:rounded-lg focus-visible:after:ring-2 focus-visible:after:ring-ring/50">{whenOf(v)}</button>
          <Dots className="text-sm">{[v.title, v.doctor && <Doctor name={v.doctor} />, v.place]}</Dots>
          <Unlisted v={v} />
        </div>
      ))}
      <p className="text-xs text-muted-foreground">{some.length ? "Open one to write down notes and questions for it." : "Nothing yet. Add a visit to collect notes and questions for it."} Epic doesn&apos;t let MedVault read your
        appointments. It shows those your hospital puts in its health summary. For the others, add them here, or add the calendar file your portal has for the appointment.</p>
    </section>
  )
}

export function Visits() {
  const { all, partsOf, open } = useRecords()
  const [words, setWords] = React.useState("")
  const [type, setType] = React.useState("")
  const [full, setFull] = React.useState(false)
  const visits = React.useMemo(() => all.records.filter((r) => r.kind === "visit" && (!isUpcoming(r) || r.data.visit)), [all.records])
  const types = React.useMemo(() => {
    const n = new Map<string, number>()
    for (const v of visits) n.set(v.title, (n.get(v.title) || 0) + 1)
    return [...n].sort((a, b) => b[1] - a[1])
  }, [visits])
  const some = visits.filter((v) => {
    const parts = partsOf.get(v.id) || []
    if (type && v.title !== type || full && !parts.length) return false
    const text = [v, ...parts].map((r) => [r.title, r.doctor, r.place, r.date, r.body, r.data.panel, ...(r.data.about || []), ...(r.data.with || [])].join(" ")).join(" ").toLowerCase()
    return words.toLowerCase().split(/\s+/).every((w) => text.includes(w))
  })
  if (!visits.length) return <div className="grid gap-3"><Upcoming /><p className="text-sm text-muted-foreground">No earlier visits yet. They come with the records, or use &quot;Write one down&quot;.</p></div>
  const old = visits.some((v) => v.link_id != null && !v.data.visit)
  return (
    <div className="grid gap-3">
      <Upcoming />
      <div className="flex flex-wrap gap-2">
        <Input className="min-w-48 flex-1" value={words} onChange={(e) => setWords(e.target.value)} placeholder="Find a doctor, a reason, or a test that was done" aria-label="Find a visit" />
        <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Kind of visit" className="h-8 max-w-full rounded-lg border border-input bg-background px-2 text-sm">
          <option value="">All kinds of visits</option>
          {types.map(([t, n]) => <option key={t} value={t}>{t} ({n})</option>)}
        </select>
        <Button variant={full ? "secondary" : "outline"} aria-pressed={full} onClick={() => setFull(!full)}>With results or notes</Button>
      </div>
      {old && <p className="rounded-lg border border-dashed p-3 text-sm">These visits came in before MedVault asked which results and notes belong to them. Press <b>Check now</b> next to your hospital above to get that. Until then only what is from the same day is shown.</p>}
      <Entries entries={entriesOf(some)} open={open} />
      {!some.length && <p className="text-sm text-muted-foreground">Nothing found.</p>}
    </div>
  )
}

const Part = ({ title, children }: { title: string; children: React.ReactNode }) => (
  <section className="grid gap-2"><h3 className="text-sm font-semibold">{title}</h3>{children}</section>
)

export function VisitPage({ v, back }: { v: HealthRecord; back: () => void }) {
  const { all, partsOf, byId, asValue, open, ask, reload } = useRecords()
  const { studies, openStudy } = useMV()
  const [body, setBody] = React.useState(v.body)
  React.useEffect(() => { api<HealthRecord>(`/api/records/${v.id}`).then((r) => setBody(r.body)).catch(failed) }, [v])        // v is another one after a change
  const parts = partsOf.get(v.id) || []
  const of = (...kinds: HealthRecord["kind"][]) => parts.filter((r) => kinds.includes(r.kind))
  const numbers = of("lab", "vital"), notes = of("note", "document")
  const upcoming = isUpcoming(v), been = !upcoming || !!v.data.visit || parts.length > 0      // today's can be over already
  const same = all.records.filter((r) => r.kind === "visit" && v.doctor && r.doctor === v.doctor && r.date).sort((a, b) => a.date.localeCompare(b.date))
  const at = same.findIndex((r) => r.id === v.id), before = at > 0 && same[at - 1], after = at >= 0 && same[at + 1]
  const scans = studies.filter((s) => v.date.length === 10 && fmtDate(s.study_date) >= v.date && fmtDate(s.study_date) <= (v.data.until || v.date))
  const rest = [["Test and scan reports", of("test")], ["Procedures and vaccines", of("procedure", "vaccine")], ["Medicines ordered", of("medication")],
    ["Diagnoses, orders and the rest", of("condition", "allergy", "other").filter((r) => !asValue.has(r.id))]] as const
  return (
    <div className="grid gap-5">
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="sm" onClick={back}><ArrowLeftIcon /> Back</Button>
        <Button variant="ghost" size="sm" className="ml-auto" onClick={() => open({ id: v.id, plain: true })}><PencilIcon /> Change or delete</Button>
        {been && <Button variant="outline" size="sm" onClick={() => ask(`Explain my visit "${v.title}"${v.date ? ` of ${v.date}` : ""} in plain language: why I was there, what was found, what the results say next to earlier ones, and what happens next (record ${v.id}).`)}><SparklesIcon /> Explain this visit</Button>}
      </div>
      <div className="grid gap-2 rounded-lg border bg-card p-4">
        <h2 className="text-lg font-semibold break-words">{v.title}</h2>
        {upcoming && <p className="flex items-center gap-2 font-medium"><CalendarIcon className="size-4 text-info" /> {whenOf(v)}</p>}
        <Unlisted v={v} />
        <Dots className="text-sm">{[upcoming ? "" : v.data.until ? `${v.date} to ${v.data.until}` : v.date || "No date", v.place]}</Dots>
        {!!(v.doctor || v.data.with?.length) && (
          <p className="text-sm">With {[v.doctor, ...(v.data.with || [])].filter(Boolean).map((n, i) => <React.Fragment key={n}>{i > 0 && ", "}<Doctor name={n} /></React.Fragment>)}</p>
        )}
        {!!v.data.about?.length && <p className="text-sm">{v.data.about.join(", ")}</p>}
        {body && <div className="mt-1 grid gap-2 text-sm"><Body text={body} /></div>}
        {(before || after) && (
          <div className="flex flex-wrap gap-2 pt-1">
            {before && <Button size="sm" variant="outline" onClick={() => open({ id: before.id })}>Visit before: {before.date}</Button>}
            {after && <Button size="sm" variant="outline" onClick={() => open({ id: after.id })}>Visit after: {after.date}</Button>}
          </div>
        )}
      </div>

      <VisitNotes key={v.id} v={v} upcoming={upcoming} />

      {been && <section className="grid gap-3 rounded-lg border bg-card p-4">
        <h3 className="font-semibold">What to ask about this visit</h3>
        <Questions url={`/api/records/${v.id}/questions`} kept={v.data.questions} about={aboutVisit(v)} doctor={v.doctor} done={reload}
          see={(id) => { const r = byId.get(id); return r && r.id !== v.id ? { label: `See ${r.title}`, open: () => open({ id }) } : null }} />
      </section>}

      {numbers.length > 0 && <Part title={`Results (${numbers.length})`}><VisitResults rows={numbers} /></Part>}
      {scans.length > 0 && (
        <Part title="Scans in MedVault from that day">
          {scans.map((s) => <Button key={s.study_uid} variant="outline" className="justify-self-start" onClick={() => void openStudy(s.study_uid)}><ScanLineIcon /> {s.description || s.modalities || "Scan"}</Button>)}
        </Part>
      )}
      {notes.length > 0 && <Part title="Notes">{notes.map((r) => <Note key={r.id} r={r} />)}</Part>}
      {rest.map(([title, some]) => some.length > 0 && <Part key={title} title={title}>{some.map((r) => <Told key={r.id} r={r} open={open} inVisit />)}</Part>)}
      {been && !parts.length && !scans.length && (
        <p className="text-sm text-muted-foreground">
          {v.link_id != null && !v.data.visit ? "Nothing is linked to this visit yet. Go back and press Check now next to your hospital: it then says which results and notes belong here."
            : "The hospital has no results or notes for this visit."}
        </p>
      )}
    </div>
  )
}

/** A note, opened where it is. */
function Note({ r }: { r: HealthRecord }) {
  const { open } = useRecords()
  const [shown, setShown] = React.useState(false)
  const [text, setText] = React.useState<string | null>(null)
  const toggle = () => {
    setShown(!shown)
    if (text == null) api<HealthRecord>(`/api/records/${r.id}`).then((x) => setText(x.body)).catch(failed)
  }
  return (
    <div className="rounded-lg border bg-card">
      <div className="relative flex gap-3 p-3 hover:bg-accent">
        <div className="grid min-w-0 flex-1 gap-0.5">
          <button type="button" onClick={toggle} aria-expanded={shown} className="text-left font-medium break-words outline-none after:absolute after:inset-0 after:rounded-lg focus-visible:after:ring-2 focus-visible:after:ring-ring/50">{r.title}</button>
          <Dots>{[r.date || "No date", r.doctor && <Doctor name={r.doctor} />, r.visit_by === "day" && "same day"]}</Dots>
          {!shown && <span className="line-clamp-2 text-sm text-muted-foreground">{r.body}</span>}
        </div>
        <ChevronDownIcon className={cn("mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform", shown && "rotate-180")} />
      </div>
      {shown && (
        <div className="grid gap-2 border-t p-3 text-sm">
          {text == null ? <Loader2Icon className="animate-spin text-muted-foreground" /> : <Body text={text} />}
          <Button size="sm" variant="ghost" className="justify-self-start" onClick={() => open({ id: r.id })}>Open this note</Button>
        </div>
      )}
    </div>
  )
}

/** The results of a visit, those outside their range first, each next to the one before and the newest since. */
function VisitResults({ rows }: { rows: HealthRecord[] }) {
  const { testOf, places, open } = useRecords()
  const [shown, setShown] = React.useState<number | null>(null)
  const some = [...rows].sort((a, b) => Number(outside(b)) - Number(outside(a)) || (a.data.panel || "").localeCompare(b.data.panel || "") || a.title.localeCompare(b.title))
  const said = (r?: HealthRecord | false) => r ? <><span className="tabular-nums">{r.data.value}</span> <span className="text-xs">{r.date}</span></> : ""
  return (
    <div className="overflow-x-auto rounded-lg border bg-card">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr>{["Test", "Result", "Normal range", "Before", "Newest since", ""].map((h) => <th key={h} className="px-3 py-1.5 font-normal">{h || <span className="sr-only">Over time</span>}</th>)}</tr>
        </thead>
        <tbody>
          {some.map((r) => {
            const t = testOf.get(r.id), i = t ? t.plot.findIndex((p) => p.id === r.id) : -1, wide = shown === r.id
            const before = i > 0 && t!.plot[i - 1], newest = i >= 0 && i < t!.plot.length - 1 && t!.plot.at(-1)
            return (
              <React.Fragment key={r.id}>
                <tr className="cursor-pointer border-t hover:bg-accent" onClick={() => setShown(wide ? null : r.id)}>
                  <td className="px-3 py-1.5"><button className="text-left hover:underline" aria-expanded={wide}>{r.title}</button>{r.data.panel && <span className="block text-xs text-muted-foreground">{r.data.panel}</span>}</td>
                  <td className="px-3"><Value r={r} /></td>
                  <td className="px-3 text-muted-foreground tabular-nums">{r.data.range}</td>
                  <td className="px-3 whitespace-nowrap text-muted-foreground">{said(before)}</td>
                  <td className="px-3 whitespace-nowrap text-muted-foreground">{said(newest)}</td>
                  <td className="px-3">{t && <Sparkline points={t.plot} />}</td>
                </tr>
                {wide && (
                  <tr className="border-t"><td colSpan={6} className="p-3">
                    <div className="grid gap-2">
                      {t?.trend && <TrendLine trend={t.trend} />}
                      {t && placesOf(t.plot).length > 1 && <Legend points={t.plot} places={places} />}
                      {t && t.plot.length > 1 ? <LabChart name={t.name} points={t.plot} places={places} at={r.id} /> : <p className="text-muted-foreground">There is no other result to compare it with.</p>}
                      <Button size="sm" variant="outline" className="justify-self-start" onClick={() => open({ id: r.id })}>Open this result</Button>
                    </div>
                  </td></tr>
                )}
              </React.Fragment>
            )
          })}
        </tbody>
      </table>
      <p className="border-t px-3 py-2 text-xs text-muted-foreground">{count(rows.length, "result")}, those outside their range first. Press one to see it over time.</p>
    </div>
  )
}
