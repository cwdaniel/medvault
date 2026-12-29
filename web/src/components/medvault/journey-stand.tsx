"use client"

// Where I stand: each health problem in a few lines, and what is new since the last visit. And what has been checked: what
// could be behind a problem and what became of it, every test for it, what was tried, and what was asked for and isn't done.

import * as React from "react"
import { CalendarCheckIcon, CircleCheckIcon, FootprintsIcon, SparklesIcon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { HealthRecord, Journey, JourneyAsk, JourneyEvent } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { Doctor } from "./doctor-card"
import { link, STATES, Wrote } from "./journey-event"
import { colorOf } from "./journey-map"
import { count, Dots, entriesOf, outside, useRecords } from "./records-parts"

type Topic = Journey["topics"][number]
export type Go = (tab: string, topic?: string) => void
const CAME = { helped: "helped", no: "didn't help", stopped: "stopped", now: "still going on", "": "" }
const today = () => new Date().toLocaleDateString("en-CA")
const isOpen = (a: JourneyAsk) => a.state === "late" || a.state === "waiting"

/** The date of a record, which opens it. */
export function When({ id, date }: { id: number; date?: string }) {
  const { open, byId } = useRecords()
  return <button type="button" className={cn(link, "shrink-0 text-xs text-muted-foreground tabular-nums")} onClick={() => open({ id })}>{date || byId.get(id)?.date || "Open"}</button>
}
/** The date of a record and who wrote it. */
function By({ id }: { id: number }) {
  const { byId } = useRecords(), doctor = byId.get(id)?.doctor
  return <Dots>{[<When key="w" id={id} />, doctor && <Doctor name={doctor} />]}</Dots>
}
const Named = ({ t, i }: { t: Topic; i: number }) => <h3 className="flex items-start gap-2 text-base leading-snug font-semibold"><span className="mt-1.5 size-2.5 shrink-0 rounded-full" style={{ background: colorOf(i) }} />{t.name}</h3>
const Row = ({ name, children }: { name: string; children: React.ReactNode }) => <div className="grid gap-x-3 sm:grid-cols-[7.5rem_1fr]"><dt className="text-muted-foreground">{name}</dt><dd className="min-w-0 break-words">{children}</dd></div>

// ---- where I stand -------------------------------------------------------------------------------

export function Stand({ j, coming, go, working }: { j: Journey; coming: JourneyEvent[]; go: Go; working: boolean }) {
  const [since] = React.useState(() => new Date(Date.now() - 730 * 864e5).toLocaleDateString("en-CA"))
  const all = j.topics.map((t, i) => ({ t, i })), live = ({ t }: { t: Topic }) => t.last >= since || j.asks.some((a) => a.topic === t.name && isOpen(a)) || coming.some((e) => e.topic === t.name)
  const now = all.filter(live).sort((a, b) => b.t.last.localeCompare(a.t.last)), quiet = all.filter((x) => !live(x))
  return (
    <div className="grid gap-4">
      <Since j={j} go={go} />
      {!all.length && <p className="text-sm text-muted-foreground">{working ? "The AI is still reading your visits. What it finds shows up here." : "The AI found no health problem to follow yet. It needs visit notes or reports, not only results."}</p>}
      <div className="grid items-start gap-4 lg:grid-cols-2">{now.map(({ t, i }) => <Problem key={t.name} t={t} i={i} j={j} coming={coming} go={go} />)}</div>
      {quiet.length > 0 && (
        <details className="rounded-lg border p-3 text-sm" open={!now.length}>
          <summary className="cursor-pointer font-medium">Nothing in the last two years ({quiet.length})</summary>
          <ul className="mt-3 grid gap-2">{quiet.map(({ t }) => <li key={t.name}><button type="button" className={link} onClick={() => go("story", t.name)}>{t.name}</button> <span className="text-muted-foreground">until {t.last}{t.now && `. ${t.now.text}`}</span></li>)}</ul>
        </details>
      )}
    </div>
  )
}

function Problem({ t, i, j, coming, go }: { t: Topic; i: number; j: Journey; coming: JourneyEvent[]; go: Go }) {
  const { open, ask } = useRecords()
  const causes = t.checked?.causes || [], of = (state: string) => causes.filter((c) => c.state === state), likely = of("likely"), out = of("out"), unsettled = of("open")
  const asks = j.asks.filter((a) => a.topic === t.name && isOpen(a)).sort((a, b) => Number(b.state === "late") - Number(a.state === "late") || Number(b.who === "patient") - Number(a.who === "patient"))
  const booked = coming.filter((e) => e.topic === t.name).sort((a, b) => a.date.localeCompare(b.date))[0], first = booked ? undefined : asks[0], rest = asks.filter((a) => a !== first)
  const newest = j.events.filter((e) => e.topic === t.name).at(-1)
  return (
    <section className="grid gap-3 rounded-lg border bg-card p-4 text-sm">
      <div><Named t={t} i={i} /><Dots className="pl-4.5">{[t.first === t.last ? t.last : `${t.first} to ${t.last}`, count(t.count, "visit or test", "visits and tests")]}</Dots></div>
      <dl className="grid gap-2">
        <Row name="Now">{t.now ? <>{t.now.text} <When id={t.now.record} /></> : newest && <>{newest.result || newest.title} <When id={newest.id} date={newest.date} /></>}</Row>
        {t.checked && <Row name="Doctors think">{likely.length ? likely.map((c) => <span key={c.name} className="block">{c.name} <When id={c.record} /></span>) : "Nobody names a cause in your records."}</Row>}
        {out.length > 0 && <Row name="Ruled out">{out.map((c) => c.name).join(", ")}</Row>}
        {unsettled.length > 0 && <Row name="Not settled">{unsettled.map((c) => c.name).join(", ")}</Row>}
        {!!t.checked?.tried.length && <Row name="Tried">{t.checked.tried.map((x) => x.what + (CAME[x.came] && ` (${CAME[x.came]})`)).join(", ")}</Row>}
        {rest.length > 0 && <Row name="Waiting on">{rest.slice(0, 3).map((a) => <span key={a.id} className="block">{a.what} <span className="text-xs text-muted-foreground">{a.who === "patient" ? "you" : "their office"}{a.state === "late" && ", nothing since"} {a.date}</span></span>)}
          {rest.length > 3 && <button type="button" className={cn(link, "text-xs text-muted-foreground")} onClick={() => go("open", t.name)}>and {rest.length - 3} more</button>}</Row>}
      </dl>
      <div className="flex gap-2.5 rounded-md bg-info/10 p-3">
        {booked ? <CalendarCheckIcon className="mt-0.5 size-4 shrink-0 text-ok" /> : <FootprintsIcon className="mt-0.5 size-4 shrink-0 text-info" />}
        <div className="min-w-0"><p className="font-medium">Next step</p>
          {booked ? <p>{booked.title} on {booked.date}{booked.doctor && ` with ${booked.doctor}`}. <button type="button" className={link} onClick={() => open({ id: booked.id })}>Get ready for it</button></p>
            : first ? <p>{first.who === "patient" ? "Yours to do: " : first.state === "late" ? `Ask ${first.doctor ? `the office of ${first.doctor}` : "the office"} about: ` : "Their office still has to: "}{first.what}. <When id={first.record} date={`From ${first.date}`} /></p>
              : <p>Nothing is booked or open in your records. Ask your doctor what comes next, or whether this is done.</p>}
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={() => go("checked", t.name)}>What&apos;s been checked</Button>
        <Button size="sm" variant="outline" onClick={() => go("story", t.name)}>The story</Button>
        <Button size="sm" variant="ghost" onClick={() => ask(`What should I ask my doctors next about "${t.name}"? Look at my health journey: where it stands, what was ruled out, what isn't answered, and what is still open on their side and mine. Sort the questions by which doctor they are for.`)}><SparklesIcon /> What to ask next</Button>
      </div>
    </section>
  )
}

const NEW = { test: "Report", procedure: "Procedure", document: "Document", note: "Note", medication: "Medicine", condition: "Condition", vaccine: "Vaccine" } as Partial<Record<HealthRecord["kind"], string>>

/** What came in after the last visit, and what came out of it. */
function Since({ j, go }: { j: Journey; go: Go }) {
  const { all, open, byId } = useRecords(), [day] = React.useState(today)
  const last = j.events.filter((e) => e.kind === "visit" && e.date.length === 10).at(-1)
  if (!last) return null
  const results = ["lab", "vital", "test", "procedure"]
  const fresh = entriesOf(all.records.filter((r) => !r.data.unlisted && r.date.length === 10 && r.date <= day && (r.visit_id === last.id ? results.includes(r.kind) : r.date > last.date && (results.includes(r.kind) || NEW[r.kind]))))
  const done = j.asks.filter((a) => a.state === "done" && a.by != null && (byId.get(a.by)?.date || "") >= last.date)
  return (
    <section className="grid gap-3 rounded-lg border bg-card p-4 text-sm">
      <div><h3 className="text-base font-semibold">Since your last visit</h3>
        <Dots>{[<button key="v" type="button" className={link} onClick={() => open({ id: last.id })}>{last.title}</button>, last.date, last.doctor && <Doctor name={last.doctor} />]}</Dots></div>
      {fresh.length > 0 && (
        <ul className="grid gap-x-6 gap-y-2 md:grid-cols-2">
          {fresh.slice(0, 8).map((x) => {
            const rows = x.group || [x.one!], r = rows[0], off = rows.filter(outside), notes = rows.flatMap((y) => y.data.notice?.text || []).slice(0, 2)
            const name = x.one ? r.title : r.kind === "vital" ? "Vital signs" : r.data.panel || (rows.length === 1 ? r.title : "Lab results")
            return (
              <li key={x.key} className="grid grid-cols-[5.5rem_1fr] gap-x-2">
                <span className="pt-px text-xs leading-5 text-muted-foreground tabular-nums">{x.date}</span>
                <span className="min-w-0"><button type="button" className={cn(link, "break-words")} onClick={() => open({ id: r.id })}>{name}</button>
                  <span className="text-muted-foreground"> {x.one ? NEW[r.kind] : count(rows.length, "value")}</span>
                  {off.length > 0 && <span className="block text-xs text-flag">Outside the range: {off.slice(0, 3).map((y) => y.title).join(", ")}{off.length > 3 && ` and ${off.length - 3} more`}</span>}
                  {notes.map((n) => <span key={n} className="line-clamp-2 text-xs">{n}</span>)}</span>
              </li>
            )
          })}
        </ul>
      )}
      {fresh.length > 8 && <p className="text-xs text-muted-foreground">And {fresh.length - 8} more, under Timeline above.</p>}
      {done.length > 0 && <p className="flex gap-2"><CircleCheckIcon className="mt-0.5 size-4 shrink-0 text-ok" /><span>Done since: <button type="button" className={link} onClick={() => go("open", "")}>{done.map((a) => a.what).join(", ")}</button></span></p>}
      {!fresh.length && !done.length && <p className="text-muted-foreground">Nothing new has come in since then.</p>}
    </section>
  )
}

// ---- what has been checked -----------------------------------------------------------------------

const GROUPS = [["likely", "What doctors think it is", "Nobody names a cause in your records."], ["out", "Ruled out", "Nothing was ruled out in writing."], ["open", "Named, but not settled", "Nothing is left hanging."]] as const

export function Checked({ j, topic, working }: { j: Journey; topic: string; working: boolean }) {
  const { open, ask } = useRecords()
  return (
    <div className="grid gap-4">
      <p className="max-w-4xl text-sm text-muted-foreground">What could be behind each problem, going by what your doctors and reports say. &ldquo;Ruled out&rdquo; means one of them wrote so. No test rules out everything, so ask what it leaves open.</p>
      {j.topics.map((t, i) => {
        if (topic && t.name !== topic) return null
        const tests = t.tests || []       // a server from before this page has none
        const missing = j.asks.filter((a) => a.topic === t.name && (isOpen(a) || a.state === "planned") && a.kind !== "visit")
        return (
          <section key={t.name} className="grid gap-5 rounded-lg border bg-card p-4 text-sm">
            <div className="flex flex-wrap items-start justify-between gap-2"><Named t={t} i={i} />
              <Button size="sm" variant="outline" onClick={() => ask(`Go through what has been checked for "${t.name}" with me, using my health journey: what each test can and can't show, which conclusions my doctors drew from them and what those rest on, and what I could ask about what is left open.`)}><SparklesIcon /> Talk it through</Button></div>
            {t.checked ? (
              <div className="grid gap-5 md:grid-cols-3">
                {GROUPS.map(([state, title, none]) => {
                  const mine = t.checked!.causes.filter((c) => c.state === state)
                  return (
                    <div key={state} className="grid content-start gap-2"><h4 className="border-b pb-1.5 font-medium">{title}{mine.length > 0 && <span className="ml-1.5 text-muted-foreground tabular-nums">{mine.length}</span>}</h4>
                      {mine.length ? <ul className="grid gap-3">{mine.map((c) => <li key={c.name}><span className="font-medium">{c.name}</span>{c.why && <span className="block">{c.why}</span>}<By id={c.record} /><Wrote quote={c.quote} /></li>)}</ul> : <p className="text-muted-foreground">{none}</p>}
                    </div>
                  )
                })}
              </div>
            ) : <p className="text-muted-foreground">{working ? "The AI is still going through this one." : "The AI goes through this the next time it looks at your visits, within an hour."}</p>}
            {tests.length > 0 && (
              <div className="grid gap-1"><h4 className="font-medium">Tests so far <span className="text-muted-foreground tabular-nums">{tests.length}</span></h4>
                <div className="overflow-x-auto"><table className="w-full min-w-[34rem] text-left"><thead><tr className="border-b text-xs text-muted-foreground">{["Date", "Test", "Looking for", "What it showed"].map((x) => <th key={x} className="py-1.5 pr-4 font-normal">{x}</th>)}</tr></thead>
                  <tbody>{tests.map((x, n) => (
                    <tr key={n} className="border-b align-top last:border-0"><td className="py-2 pr-4 text-xs leading-5 whitespace-nowrap text-muted-foreground tabular-nums">{x.date}</td>
                      <td className="py-2 pr-4"><button type="button" className={link} onClick={() => open({ id: x.record })}>{x.title}</button></td><td className="py-2 pr-4 text-muted-foreground">{x.looked}</td>
                      <td className="py-2">{x.showed || (x.written === false ? <span className="text-muted-foreground">No result in your records</span> : <button type="button" className={link} onClick={() => open({ id: x.record })}>Read the result</button>)}</td></tr>
                  ))}</tbody></table></div>
              </div>
            )}
            <div className="grid gap-5 md:grid-cols-2">
              <div className="grid content-start gap-2"><h4 className="font-medium">Asked for, not checked yet</h4>
                {missing.length ? <ul className="grid gap-2">{missing.map((a) => { const s = STATES[a.state]; return <li key={a.id} className="flex items-start gap-2"><span className="min-w-0 flex-1 break-words">{a.what} <When id={a.record} date={a.date} /></span><Badge className={s.look}><s.icon /> {s.name}</Badge></li> })}</ul>
                  : <p className="text-muted-foreground">Nothing that was asked for in the last two years is missing.</p>}</div>
              {!!t.checked?.tried.length && <div className="grid content-start gap-2"><h4 className="font-medium">What was tried</h4>
                <ul className="grid gap-2">{t.checked.tried.map((x, n) => <li key={n}>{x.what}{CAME[x.came] && <span className="text-muted-foreground">, {CAME[x.came]}</span>} <When id={x.record} /><Wrote quote={x.quote} /></li>)}</ul></div>}
            </div>
          </section>
        )
      })}
      {!j.topics.length && <p className="text-sm text-muted-foreground">{working ? "The AI is still reading your visits." : "The AI found no health problem to follow yet."}</p>}
    </div>
  )
}
