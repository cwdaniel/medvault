"use client"

// The journey: what led to what, how each doctor sees it, what is still open on both sides, and every date. The local AI
// puts it together from the visits (medvault/records/journey.py); each line opens the record it comes from.

import * as React from "react"
import { CheckIcon, ClockIcon, CalendarCheckIcon, CircleAlertIcon, Loader2Icon, PauseIcon, PlayIcon, SparklesIcon, Trash2Icon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { api, post } from "@/lib/api"
import type { Journey, JourneyAsk, JourneyEvent } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { Doctor } from "./doctor-card"
import { Cloud, colorOf } from "./journey-cloud"
import { count, Dots, failed, useRecords } from "./records-parts"

const STEPS = { start: "Starting", read: "Reading your visits", topics: "Sorting them by problem", stories: "Working out what led to what", views: "Summing up what each doctor thinks", checks: "Checking what is still open" }
const link = "rounded-sm text-left underline decoration-dotted underline-offset-2 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"

/** The date of a record, which opens it. */
function When({ id, date }: { id: number; date?: string }) {
  const { open, byId } = useRecords()
  return <button type="button" className={cn(link, "shrink-0 text-xs text-muted-foreground tabular-nums")} onClick={() => open({ id })}>{date || byId.get(id)?.date || "Open"}</button>
}

const Wrote = ({ quote }: { quote: string }) => quote ? <span className="mt-0.5 block border-l-2 pl-2 text-xs text-muted-foreground">They wrote: &ldquo;{quote}&rdquo;</span> : null

export function JourneyTab() {
  const { ask, open } = useRecords()
  const [j, setJ] = React.useState<Journey | null>(null)
  const [topic, setTopic] = React.useState("")
  const [picked, setPicked] = React.useState<number | null>(null)
  const [tab, setTab] = React.useState("story")
  React.useEffect(() => { api<Journey>("/api/records/journey").then(setJ).catch(failed) }, [])
  const working = !!j?.busy && !j.busy.error
  React.useEffect(() => {
    if (!working) return
    const t = setInterval(() => { api<Journey>("/api/records/journey").then(setJ).catch(() => {}) }, 5000)
    return () => clearInterval(t)
  }, [working])
  const put = (what: { own?: string; paused?: boolean }) => post<Journey>("/api/records/journey", what, "PUT").then(setJ).catch(failed)

  if (!j) return <Loader2Icon className="mx-auto my-8 animate-spin text-muted-foreground" />
  if (!j.on) return <Begin n={j.events.length} begin={(own) => put({ own, paused: false })} />
  const byId = new Map(j.events.map((e) => [e.id, e])), told = j.topics.find((t) => t.name === topic) || j.topics[0], event = picked != null && byId.get(picked)
  const mine = <T extends { topic: string }>(some: T[]) => some.filter((x) => !topic || x.topic === topic)
  const due = j.asks.filter((a) => a.state === "late" || a.state === "waiting").length
  const pick = (name: string) => { setTopic(name); setPicked(null) }
  return (
    <div className="grid min-w-0 gap-4">
      <Progress j={j} pause={(paused) => put({ paused })} />
      {j.topics.length > 0 && <>
        <div className="flex flex-wrap gap-2" role="group" aria-label="Health problems">
          <Button size="sm" variant={topic ? "outline" : "secondary"} aria-pressed={!topic} onClick={() => pick("")}>Everything</Button>
          {j.topics.map((t, i) => (
            <Button key={t.name} size="sm" variant={topic === t.name ? "secondary" : "outline"} aria-pressed={topic === t.name} onClick={() => pick(topic === t.name ? "" : t.name)}>
              <span className="size-2 rounded-full" style={{ background: colorOf(i) }} />{t.name} <span className="text-muted-foreground tabular-nums">{t.count}</span>
            </Button>
          ))}
        </div>
        <Cloud j={j} topic={topic} picked={picked} pick={(e) => { setPicked(e.id); if (e.topic && topic) setTopic(e.topic) }} open={(name) => { setTopic(name); setTab("open") }} />
        {event ? <Event e={event} open={() => open({ id: event.id })} />
          : <p className="text-xs text-muted-foreground">Tap a star to see what it was. Bright lines show what led to what, and the small dots below are check-ups and the like. Long quiet times are shortened.</p>}
      </>}
      <Tabs value={tab} onValueChange={(t) => setTab(t as string)} className="gap-4">
        <TabsList className="max-w-full justify-start overflow-x-auto overflow-y-hidden [scrollbar-width:none]">
          <TabsTrigger value="story">The story</TabsTrigger>
          <TabsTrigger value="open">Still open{due > 0 && <Badge className="bg-flag/15 text-flag">{due}</Badge>}</TabsTrigger>
          <TabsTrigger value="doctors">How your doctors see it</TabsTrigger>
          <TabsTrigger value="dates">Every date</TabsTrigger>
        </TabsList>
        <TabsContent value="story" className="grid gap-4">
          {told ? (
            <section className="grid gap-4 rounded-lg border bg-card p-4">
              <div><h3 className="text-lg font-semibold">{told.name}</h3><Dots>{[`${told.first} to ${told.last}`, count(told.count, "visit or test", "visits and tests")]}</Dots></div>
              {told.now && <div className="rounded-lg bg-info/10 p-3 text-sm"><p className="font-medium">Where it stands</p><p>{told.now.text} <When id={told.now.record} /></p></div>}
              {told.steps.length ? (
                <ol className="grid text-sm">
                  {told.steps.map((s, i) => {
                    const e = byId.get(s.record), from = byId.get(s.from)
                    return (
                      <li key={s.record} className="grid grid-cols-[5.5rem_1rem_1fr] gap-x-2">
                        <span className="pt-px text-right"><When id={s.record} date={e?.date} /></span>
                        <span className="relative flex justify-center"><span className="z-10 mt-1.5 size-2.5 rounded-full" style={{ background: colorOf(j.topics.indexOf(told)) }} />
                          {i < told.steps.length - 1 && <span className="absolute top-2 -bottom-2 w-px bg-border" />}</span>
                        <span className="pb-4"><span className="block">{s.text}</span>
                          <Dots>{[e?.doctor && <Doctor name={e.doctor} />, from && i > 0 && from.id !== told.steps[i - 1].record && `came from ${from.title}, ${from.date}`]}</Dots></span>
                      </li>
                    )
                  })}
                </ol>
              ) : <p className="text-sm text-muted-foreground">{working ? "The AI is still writing this one." : "Not enough visits for a story yet. They are under Every date."}</p>}
              {told.open.length > 0 && <div className="grid gap-1.5 text-sm"><h4 className="font-medium">Not answered in your records</h4>
                <ul className="grid list-disc gap-1 pl-5">{told.open.map((x) => <li key={x.text}>{x.text} <When id={x.record} /></li>)}</ul></div>}
              <div className="flex flex-wrap gap-2">
                <Button size="sm" onClick={() => ask(`What should I ask my doctors next about "${told.name}"? Look at my health journey: where it stands, what isn't answered, and what is still open on their side and mine. Sort the questions by which doctor they are for.`)}><SparklesIcon /> What to ask next</Button>
                <Button size="sm" variant="outline" onClick={() => ask(`Make a timeline of "${told.name}" that I can show a new doctor: the dates, what was done, what came out of it, what each doctor thought, and what is still open. Use my health journey.`)}>Timeline for a new doctor</Button>
              </div>
            </section>
          ) : !working && <p className="text-sm text-muted-foreground">The AI found no health problem to follow yet. It needs visit notes or reports, not only results.</p>}
          <Own key={j.own} own={j.own} save={(own) => put({ own })} />
        </TabsContent>
        <TabsContent value="open"><Asks some={mine(j.asks)} set={setJ} working={working} /></TabsContent>
        <TabsContent value="doctors" className="grid gap-3">
          <p className="text-sm text-muted-foreground">What each doctor thinks, from their own notes. It says how they see it, not that they are right. If something is wrong, you can ask their office to correct your record.</p>
          {j.views.map((v) => (
            <section key={v.key} className="grid gap-2 rounded-lg border bg-card p-4">
              <div><h3 className="font-semibold"><Doctor name={v.name} /></h3><Dots>{[v.first === v.last ? v.last : `${v.first} to ${v.last}`, count(v.visits, "visit or test", "visits and tests")]}</Dots></div>
              <ul className="grid list-disc gap-2 pl-5 text-sm">{v.points.map((p, i) => <li key={i}>{p.text} <When id={p.record} /><Wrote quote={p.quote} /></li>)}</ul>
              <Button size="sm" variant="outline" className="justify-self-start" onClick={() => ask(`How does ${v.name} see my health, going by their notes, and how has that changed? Use my health journey. Then tell me what I could say or ask if I see it differently.`)}><SparklesIcon /> Talk it through</Button>
            </section>
          ))}
          {!j.views.length && <p className="text-sm text-muted-foreground">Nothing yet. It needs notes the doctors wrote.</p>}
        </TabsContent>
        <TabsContent value="dates"><Dates some={mine(j.events)} /></TabsContent>
      </Tabs>
      <div className="flex flex-wrap items-center gap-2 border-t pt-3">
        <p className="min-w-56 flex-1 text-xs text-muted-foreground">The AI on this server wrote this from the records and can get things wrong. The dates are the records&apos; own, and every date opens the record.
          {j.unread > 0 && ` It couldn't read ${count(j.unread, "visit")}.`}</p>
        <Button size="sm" variant="ghost" onClick={() => { if (window.confirm("Delete the journey? Your records stay. The AI has to read all visits again if you want it back.")) api("/api/records/journey", { method: "DELETE" }).then(() => api<Journey>("/api/records/journey")).then(setJ).catch(failed) }}><Trash2Icon /> Delete the journey</Button>
      </div>
    </div>
  )
}

function Begin({ n, begin }: { n: number; begin: (own: string) => void }) {
  const [own, setOwn] = React.useState("")
  return (
    <section className="grid gap-4 rounded-lg border bg-card p-5 text-sm">
      <div className="grid gap-1">
        <h3 className="text-lg font-semibold">See how it all hangs together</h3>
        <p>The AI on this server reads your {count(n, "visit or test", "visits and tests")} one by one and works out what led to what, how each doctor sees it, and what you or they still have to do.</p>
      </div>
      <OwnField own={own} set={setOwn} />
      <p className="text-muted-foreground">With many visits this can take hours. It goes on in the background, stops while you chat with the AI, and you can pause it. Later it only reads what is new.</p>
      <Button className="justify-self-start" disabled={!n} onClick={() => begin(own)}><SparklesIcon /> Make my journey</Button>
      {!n && <p className="text-muted-foreground">There are no visits or tests with a date yet. Connect MyChart or add files first.</p>}
    </section>
  )
}

const OwnField = ({ own, set }: { own: string; set: (own: string) => void }) => (
  <div className="grid gap-1.5">
    <Label htmlFor="mv-own">How would you tell it? (optional)</Label>
    <Textarea id="mv-own" rows={4} maxLength={4000} value={own} onChange={(e) => set(e.target.value)} placeholder="e.g. It started with dizzy spells. My family doctor sent me to an ear doctor, who found nothing and thought it could be migraine." />
    <p className="text-xs text-muted-foreground">It helps the AI see what belongs together. It isn&apos;t mixed up with what the doctors wrote.</p>
  </div>
)

function Own({ own, save }: { own: string; save: (own: string) => void }) {
  const [t, setT] = React.useState(own)
  return (
    <details className="rounded-lg border p-3 text-sm">
      <summary className="cursor-pointer font-medium">In your own words</summary>
      <div className="mt-3 grid gap-3"><OwnField own={t} set={setT} /><Button size="sm" className="justify-self-start" disabled={t.trim() === own} onClick={() => save(t)}>Save</Button></div>
    </details>
  )
}

function Progress({ j, pause }: { j: Journey; pause: (paused: boolean) => void }) {
  const b = j.busy
  if (j.paused) return <div className="flex flex-wrap items-center gap-2 rounded-lg border p-3 text-sm"><span className="flex-1">Paused. New visits aren&apos;t read.</span><Button size="sm" variant="outline" onClick={() => pause(false)}><PlayIcon /> Go on</Button></div>
  if (!b) return null
  if (b.error) return <p className="flex gap-2 rounded-lg bg-flag/10 p-3 text-sm"><CircleAlertIcon className="mt-0.5 size-4 shrink-0 text-flag" />{b.error}</p>
  return (
    <div className="grid gap-2 rounded-lg border p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Loader2Icon className="size-4 animate-spin text-info" />
        <span className="flex-1">{STEPS[b.step || "start"]}{b.of ? `: ${(b.n || 0) + 1} of ${b.of}` : ""}{b.waiting && ". Waiting while you chat with the AI"}</span>
        <Button size="sm" variant="outline" onClick={() => pause(true)}><PauseIcon /> Pause</Button>
      </div>
      {!!b.of && <div className="h-1 overflow-hidden rounded-full bg-muted"><div className="h-full bg-info" style={{ width: `${((b.n || 0) / b.of) * 100}%` }} /></div>}
    </div>
  )
}

function Event({ e, open }: { e: JourneyEvent; open: () => void }) {
  return (
    <section className="grid gap-1.5 rounded-lg border bg-card p-3 text-sm" aria-live="polite">
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-48 flex-1"><h3 className="font-semibold">{e.title}</h3><Dots>{[e.date, e.doctor && <Doctor name={e.doctor} />, e.place, e.topic]}</Dots></div>
        <Button size="sm" variant="outline" onClick={open}>Open it</Button>
      </div>
      {e.result && <p>{e.result}</p>}
      {e.saw.length > 0 && <ul className="grid list-disc gap-1 pl-5">{e.saw.map((x, i) => <li key={i}>{x.text}<Wrote quote={x.quote} /></li>)}</ul>}
    </section>
  )
}

const STATES = {
  late: { name: "Nothing since", icon: CircleAlertIcon, look: "bg-flag/15 text-flag" }, waiting: { name: "Waiting", icon: ClockIcon, look: "bg-info/15 text-info" },
  planned: { name: "Booked", icon: CalendarCheckIcon, look: "bg-ok/15 text-ok" }, done: { name: "Done", icon: CheckIcon, look: "bg-ok/15 text-ok" }, no: { name: "Not needed", icon: CheckIcon, look: "bg-muted text-muted-foreground" },
}

function Asks({ some, set, working }: { some: JourneyAsk[]; set: (j: Journey) => void; working: boolean }) {
  const { open, byId } = useRecords()
  const say = (a: JourneyAsk, mark: string) => post<Journey>("/api/records/journey/asks", { record: a.record, ask: a.id.split(":")[1], mark }, "PUT").then(set).catch(failed)
  const row = (a: JourneyAsk) => {
    const s = STATES[a.state], by = a.by != null && byId.get(a.by), left = a.state === "late" || a.state === "waiting"
    return (
      <li key={a.id} className="grid gap-1.5 rounded-lg border bg-card p-3 text-sm">
        <div className="flex flex-wrap items-start gap-2"><span className="min-w-40 flex-1 font-medium break-words">{a.what}</span><Badge className={s.look}><s.icon /> {s.name}</Badge></div>
        <Dots>{[<>asked for on <When key="w" id={a.record} date={a.date} /></>, a.doctor && <Doctor name={a.doctor} />]}</Dots>
        {by && !a.marked && <button type="button" className={cn(link, "text-xs")} onClick={() => open({ id: by.id })}>{a.state === "planned" ? "Booked for" : "Done on"} {by.date}: {by.title}</button>}
        <Wrote quote={a.quote} />
        <div className="flex gap-2">{left ? <><Button size="xs" variant="outline" onClick={() => say(a, "done")}>It&apos;s done</Button><Button size="xs" variant="ghost" onClick={() => say(a, "no")}>Not needed</Button></>
          : a.marked && <Button size="xs" variant="ghost" onClick={() => say(a, "")}>Undo</Button>}</div>
      </li>
    )
  }
  const order = ["late", "waiting", "planned"], sides = [["office", "On the doctors' side"], ["patient", "On your side"]] as const
  const over = some.filter((a) => !order.includes(a.state))
  return (
    <div className="grid gap-4">
      <p className="text-sm text-muted-foreground">What was asked for at your visits in the last two years. MedVault can only see what is in your records: something done elsewhere looks open here, so tick it off.</p>
      <div className="grid gap-4 md:grid-cols-2">
        {sides.map(([who, title]) => {
          const mine = some.filter((a) => a.who === who && order.includes(a.state)).sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state))
          return <section key={who} className="grid content-start gap-2"><h3 className="font-semibold">{title}</h3>
            {mine.length ? <ul className="grid gap-2">{mine.map(row)}</ul> : <p className="text-sm text-muted-foreground">{working ? "The AI is still looking." : "Nothing open."}</p>}</section>
        })}
      </div>
      {over.length > 0 && <details className="rounded-lg border p-3"><summary className="cursor-pointer text-sm font-medium">Done or not needed ({over.length})</summary><ul className="mt-3 grid gap-2 md:grid-cols-2">{over.map(row)}</ul></details>}
    </div>
  )
}

/** Oldest first: a journey starts at the beginning. */
function Dates({ some }: { some: JourneyEvent[] }) {
  const { open } = useRecords()
  return (
    <ol className="grid gap-1 text-sm">
      {some.map((e, i) => (
        <React.Fragment key={e.id}>
          {e.date.slice(0, 4) !== some[i - 1]?.date.slice(0, 4) && <li className="mt-3 text-base font-semibold first:mt-0">{e.date.slice(0, 4)}</li>}
          <li className="relative grid gap-x-3 rounded-lg px-2 py-1.5 hover:bg-accent sm:grid-cols-[5.5rem_1fr]">
            <span className="text-xs leading-5 text-muted-foreground tabular-nums">{e.date}</span>
            <span className="grid min-w-0"><button type="button" className="text-left font-medium break-words outline-none after:absolute after:inset-0 after:rounded-lg focus-visible:after:ring-2 focus-visible:after:ring-ring/50" onClick={() => open({ id: e.id })}>{e.title}</button>
              {e.result && <span>{e.result}</span>}<Dots>{[e.doctor && <Doctor name={e.doctor} />, e.place, e.topic]}</Dots></span>
          </li>
        </React.Fragment>
      ))}
    </ol>
  )
}
