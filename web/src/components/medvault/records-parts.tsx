"use client"

// What the pages of Health records share: everything that was loaded, how it hangs together, and how one entry looks.

import * as React from "react"
import { ActivityIcon, ArrowDownIcon, ArrowRightIcon, ArrowUpIcon, ChevronDownIcon, CircleAlertIcon, FileTextIcon, FlaskConicalIcon, PaperclipIcon, PillIcon, ScanLineIcon, ScissorsIcon, StethoscopeIcon, SyringeIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { KIND, type HealthRecord, type RecordKind, type RecordNotice, type Records, type Trend } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { Doctor } from "./doctor-card"
import { placesOf } from "./lab-chart"

export const TOLD: RecordKind[] = ["visit", "note", "test", "procedure", "vaccine", "document"]
export const ICON: Partial<Record<RecordKind, React.ComponentType<{ className?: string }>>> = {
  visit: StethoscopeIcon, note: FileTextIcon, test: ScanLineIcon, procedure: ScissorsIcon, vaccine: SyringeIcon, lab: FlaskConicalIcon, vital: ActivityIcon, medication: PillIcon,
}
export const outside = (r: HealthRecord) => !!r.data.flag && r.data.flag !== "normal"
export const count = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`
/** still to come, or today */
export const isUpcoming = (r: HealthRecord) => r.kind === "visit" && r.date.length === 10 && r.date >= new Date().toLocaleDateString("en-CA")
/** "Fri, Jan 15, 2027, 2:30 PM" */
export const whenOf = (r: HealthRecord) => new Date(`${r.date}T${r.data.time || "12:00"}`).toLocaleString([], { weekday: "short", year: "numeric", month: "short", day: "numeric", ...(r.data.time ? { hour: "numeric", minute: "2-digit" } : {}) })
export const failed = (e: unknown) => { toast.error((e as Error).message) }

/** plain: of a visit its record, to change it, instead of its page */
export type Open = { id: number; plain?: boolean } | { add: RecordKind; upcoming?: boolean } | null
export type Test = Omit<Records["tests"][number], "points" | "plot"> & { key: string; rows: HealthRecord[]; plot: HealthRecord[] }

type Shared = {
  all: Records
  byId: Map<number, HealthRecord>
  tests: Test[]
  /** the test a result belongs to */
  testOf: Map<number, Test>
  /** what belongs to a visit */
  partsOf: Map<number, HealthRecord[]>
  /** the records of everything else that are shown as a value of a test */
  asValue: Set<number>
  /** the hospitals with results, in the order they came in, so that each keeps its color */
  places: string[]
  open: (o: Open) => void
  ask: (text: string) => void
  reload: () => void
}
export const RecordsCtx = React.createContext<Shared | null>(null)
export const useRecords = () => React.useContext(RecordsCtx)!

export function RecordsShared({ all, open, ask, reload, children }: Pick<Shared, "all" | "open" | "ask" | "reload"> & { children: React.ReactNode }) {
  const joined = React.useMemo(() => {
    const every = [...all.records, ...all.measures], byId = new Map(every.map((r) => [r.id, r]))
    const rows = (ids: number[]) => ids.map((id) => byId.get(id)!)
    const tests = all.tests.map((t) => ({ ...t, key: `${t.kind}|${t.name}|${t.points[0]}`, rows: rows(t.points), plot: rows(t.plot) }))
    const partsOf = new Map<number, HealthRecord[]>()
    for (const r of every) if (r.visit_id != null) partsOf.set(r.visit_id, [...(partsOf.get(r.visit_id) || []), r])
    return {
      byId, tests, partsOf, testOf: new Map(tests.flatMap((t) => t.rows.map((r): [number, Test] => [r.id, t]))),
      asValue: new Set(all.measures.flatMap((m) => (byId.get(m.of!)?.kind === "other" ? [m.of!] : []))),
      places: placesOf(every.filter((r) => r.data.num != null && r.place).sort((a, b) => (a.of ?? a.id) - (b.of ?? b.id))),
    }
  }, [all])
  const { byId } = joined
  const show = (o: Open) => open(o && "id" in o && o.id < 0 ? { ...o, id: byId.get(o.id)!.of! } : o)
  return <RecordsCtx.Provider value={{ all, ...joined, open: show, ask, reload }}>{children}</RecordsCtx.Provider>
}

export const Unchecked = () => <Badge className="bg-flag/15 text-flag">Read by AI</Badge>

/** Small print, its parts separated by dots. */
export const Dots = ({ children, className }: { children: React.ReactNode[]; className?: string }) => (
  <span className={cn("text-xs text-muted-foreground", className)}>
    {children.filter(Boolean).map((x, i) => <React.Fragment key={i}>{i > 0 && " · "}{x}</React.Fragment>)}
  </span>
)

/** To the page of the visit this was part of. */
export function FromVisit({ r }: { r: HealthRecord }) {
  const { byId, open } = useRecords()
  const v = r.visit_id != null && byId.get(r.visit_id)
  if (!v) return null
  return <button type="button" className="relative z-10 rounded-sm underline underline-offset-2 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
    title={r.visit_by === "day" ? "The hospital didn't say which visit this belongs to. It's the only one that fits that day." : undefined}
    onClick={(e) => { e.stopPropagation(); open({ id: v.id }) }}>{v.title}, {v.date || "no date"}</button>
}

const covers = "text-left font-medium break-words outline-none after:absolute after:inset-0 after:rounded-lg focus-visible:after:ring-2 focus-visible:after:ring-ring/50"

export function TrendLine({ trend }: { trend: Trend }) {
  const Icon = trend.dir === "up" ? ArrowUpIcon : trend.dir === "down" ? ArrowDownIcon : ArrowRightIcon
  return <span className="flex gap-1 text-xs text-muted-foreground"><Icon className="mt-0.5 size-3 shrink-0" />{trend.text}</span>
}

/** The text of a record, with its headings. */
export const Body = ({ text }: { text: string }) => text.split("\n").reduce<React.ReactNode[][]>((out, line, i) => {
  if (line.startsWith("## ")) out.push([<h4 key={i} className="mt-2 font-semibold">{line.slice(3)}</h4>])
  else out[out.length - 1].push(<p key={i} className="break-words">{line || "\u00a0"}</p>)
  return out
}, [[]]).map((part, i) => <div key={i} className="grid gap-1">{part}</div>)

type Entry = { key: string; date: string; one?: HealthRecord; group?: HealthRecord[] }

/** Newest first, with the results of one panel on one day together. */
export function entriesOf(records: HealthRecord[]) {
  const out: Entry[] = [], groups = new Map<string, Entry>()
  for (const r of records) {
    if (r.kind === "lab" || r.kind === "vital") {
      const key = [r.kind, r.date, r.visit_id ?? "", r.kind === "lab" ? r.data.panel || "" : ""].join("|")
      let g = groups.get(key)
      if (!g) { g = { key, date: r.date, group: [] }; groups.set(key, g); out.push(g) }
      g.group!.push(r)
    } else out.push({ key: `r${r.id}`, date: r.date, one: r })
  }
  return out.sort((a, b) => b.date.localeCompare(a.date))
}

export function Entries({ entries, open }: { entries: Entry[]; open: (o: Open) => void }) {
  return entries.map((e, i) => {
    const year = e.date.slice(0, 4) || "No date"
    const first = i === 0 || (entries[i - 1].date.slice(0, 4) || "No date") !== year
    return (
      <React.Fragment key={e.key}>
        {first && <h3 className="mt-2 text-sm font-semibold text-muted-foreground">{year}</h3>}
        {e.one ? <Told r={e.one} open={open} /> : <Results group={e.group!} open={open} />}
      </React.Fragment>
    )
  })
}

/** what a visit has, in a few words */
function Has({ parts }: { parts: HealthRecord[] }) {
  const n = (...kinds: RecordKind[]) => parts.filter((r) => kinds.includes(r.kind)).length
  const off = parts.filter(outside).length
  const said = [n("lab", "vital") && count(n("lab", "vital"), "result"), n("test") && count(n("test"), "report"), n("note") && count(n("note"), "note"),
    n("procedure") && count(n("procedure"), "procedure"), n("vaccine") && count(n("vaccine"), "vaccine"), n("medication") && count(n("medication"), "medicine")].filter(Boolean)
  if (!said.length) return null
  return <span className="flex flex-wrap items-center gap-1.5">{said.map((x) => <Badge key={x as string} variant="secondary">{x}</Badge>)}{off > 0 && <Badge className="bg-flag/15 text-flag">{off} outside the range</Badge>}</span>
}

/** What a record that only says "see flowsheet" points to, or that it isn't here; and what a score stands for. */
export function PointsTo({ r }: { r: HealthRecord }) {
  const p = r.points_to
  if (!p) return r.score ? <span className="text-sm font-medium">{r.score}</span> : null
  if (p.text) return <span className="text-sm"><span className="text-muted-foreground">What it points to: </span><span className="font-medium">{p.text}</span></span>
  return <span className="flex gap-1.5 text-sm"><CircleAlertIcon className="mt-0.5 size-3.5 shrink-0 text-flag" />The result isn&apos;t in your records, only where the office keeps it. Ask them for it: {p.asked}.</span>
}

export function Told({ r, open, inVisit }: { r: HealthRecord; open: (o: Open) => void; inVisit?: boolean }) {
  const { partsOf } = useRecords()
  const Icon = ICON[r.kind] || FileTextIcon
  const about = r.data.about?.join(", ") || r.data.how || r.body.replace(/^## .*$/gm, "").trim()
  return (
    <div className="relative flex gap-3 rounded-lg border bg-card p-3 text-left hover:bg-accent">
      <Icon className="mt-0.5 size-4 shrink-0 text-info" />
      <div className="grid min-w-0 flex-1 gap-0.5">
        <span className="flex flex-wrap items-center gap-2"><button type="button" onClick={() => open({ id: r.id })} className={covers}>{r.title}</button>{!!r.attached && <Badge variant="secondary"><PaperclipIcon /> {count(r.attached, "file")}</Badge>}{r.by_ai && <Unchecked />}</span>
        <Dots>{[r.date ? (r.data.until ? `${r.date} to ${r.data.until}` : r.date) : "No date", r.data.what || KIND[r.kind], r.doctor && <Doctor name={r.doctor} />, r.place, !inVisit && r.visit_id != null && <FromVisit r={r} />,
          inVisit && r.visit_by === "day" && "same day"]}</Dots>
        {about && <span className="line-clamp-2 text-sm text-muted-foreground">{about}</span>}
        <PointsTo r={r} />
        {r.kind === "visit" && <Has parts={partsOf.get(r.id) || []} />}
      </div>
    </div>
  )
}

function Results({ group, open }: { group: HealthRecord[]; open: (o: Open) => void }) {
  const [shown, setShown] = React.useState(false)
  const r = group[0], Icon = ICON[r.kind]!
  const off = group.filter(outside).length
  return (
    <div className="rounded-lg border bg-card">
      <div className="relative flex w-full gap-3 rounded-lg p-3 text-left hover:bg-accent">
        <Icon className="mt-0.5 size-4 shrink-0 text-info" />
        <div className="grid min-w-0 flex-1 gap-0.5">
          <span className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => setShown(!shown)} aria-expanded={shown} className={covers}>{r.kind === "vital" ? "Measurements" : r.data.panel || (group.length === 1 ? r.title : "Lab results")}</button>
            {off > 0 && <Badge className="bg-flag/15 text-flag">{off} outside the range</Badge>}
            {group.some((x) => x.by_ai) && <Unchecked />}
          </span>
          <Dots>{[r.date || "No date", count(group.length, "result"), r.doctor && <Doctor name={r.doctor} />, r.place, r.visit_id != null && <FromVisit r={r} />]}</Dots>
        </div>
        <ChevronDownIcon className={cn("mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform", shown && "rotate-180")} />
      </div>
      {shown && <ResultTable rows={group} open={open} name />}
    </div>
  )
}

export function Value({ r }: { r: HealthRecord }) {
  return (
    <span className={cn("tabular-nums", outside(r) && "font-semibold")}>
      {r.data.value} {r.data.unit}
      {outside(r) && <span className="ml-1.5 inline-flex items-center gap-1 text-xs text-flag"><CircleAlertIcon className="size-3" />{r.data.flag}</span>}
    </span>
  )
}

export function ResultTable({ rows, open, name }: { rows: HealthRecord[]; open: (o: Open) => void; name?: boolean }) {
  return (
    <div className="overflow-x-auto border-t">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr><th className="px-3 py-1.5 font-normal">{name ? "Test" : "Date"}</th><th className="px-3 font-normal">Result</th><th className="px-3 font-normal">Normal range</th>{!name && <><th className="px-3 font-normal">Hospital</th><th className="px-3 font-normal">Visit</th></>}<th className="px-3 font-normal"><span className="sr-only">Notes</span></th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className="cursor-pointer border-t hover:bg-accent" onClick={() => open({ id: r.id })}>
              <td className="px-3 py-1.5"><button className="text-left hover:underline">{name ? r.title : r.date || "No date"}</button></td>
              <td className="px-3"><Value r={r} /></td>
              <td className="px-3 text-muted-foreground tabular-nums">{r.data.range}</td>
              {!name && <><td className="px-3 text-muted-foreground">{r.place}</td><td className="px-3 text-xs text-muted-foreground"><FromVisit r={r} /></td></>}
              <td className="px-3 text-right">{r.by_ai && <Unchecked />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** The hospital's own files with a record: pictures are shown, the others open or download. */
export function Attached({ r }: { r: HealthRecord }) {
  if (!r.files?.length) return null
  const at = (id: number) => `/api/records/files/${id}`
  const copied = r.files.filter((f) => f.text && !r.body.includes(f.text))
  return (
    <section className="grid gap-2">
      <h3 className="font-semibold">From the hospital</h3>
      <div className="flex flex-wrap items-start gap-2">
        {r.files.map((f) => ["jpg", "png", "gif"].includes(f.kind) ? (
          <a key={f.id} href={at(f.id)} target="_blank" rel="noopener" title={`Open ${f.name}`} className="overflow-hidden rounded-lg border bg-white">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={at(f.id)} alt={f.name} loading="lazy" className="max-h-80 max-w-full object-contain" />
          </a>
        ) : (
          <a key={f.id} href={at(f.id)} target="_blank" rel="noopener" className="flex max-w-full items-center gap-2 rounded-lg border bg-card px-3 py-2 hover:bg-accent">
            <PaperclipIcon className="size-4 shrink-0 text-info" /><span className="min-w-0 break-words">{f.name}</span><span className="text-xs text-muted-foreground uppercase">{f.kind === "bin" ? "file" : f.kind}</span>
          </a>
        ))}
      </div>
      {r.files.some((f) => f.status === "waiting" || f.status === "reading") && <p className="text-xs text-muted-foreground">The AI is copying out the text of what is only a picture.</p>}
      {copied.map((f) => (
        <details key={f.id} className="rounded-lg border p-2.5">
          <summary className="cursor-pointer">Text of {f.name}</summary>
          <p className="my-1.5 text-xs text-muted-foreground">Where the file is a picture, the AI copied this and can misread numbers. The file itself is what counts.</p>
          <Body text={f.text} />
        </details>
      ))}
    </section>
  )
}

/** Two reports side by side: what each says about the same thing, and by how much it differs. On a phone the name has a line of its own. */
export function SideBySide({ notice, date }: { notice: RecordNotice; date: string }) {
  const rows = notice.rows || []
  if (!rows.length) return null
  const line = "max-sm:grid max-sm:grid-cols-3 max-sm:py-1.5", cell = "py-1 pr-3 align-top break-words max-sm:py-0"
  return (
    <div className="grid gap-1.5">
      <table className="w-full text-sm tabular-nums max-sm:block">
        <thead className="text-left text-xs text-muted-foreground max-sm:block">
          <tr className={line}><th className={cn(cell, "font-normal max-sm:sr-only")}>Finding</th><th className={cn(cell, "font-normal")}>{notice.old?.date || "Before"}</th>
            <th className={cn(cell, "font-normal")}>{date}</th><th className={cn(cell, "font-normal")}>Difference</th></tr>
        </thead>
        <tbody className="max-sm:block">
          {rows.map((x, i) => (
            <tr key={i} className={cn(line, "border-t")}>
              <th scope="row" className={cn(cell, "text-left font-medium max-sm:col-span-3")}>{x.name}</th>
              <td className={cell}>{x.before || <span className="text-muted-foreground">Not mentioned</span>}</td>
              <td className={cell}>{x.now || <span className="text-muted-foreground">Not mentioned</span>}</td>
              <td className={cn(cell, x.says === "Same" && "text-muted-foreground")}>{x.says && <span className={cn("block", x.says !== "Same" && "font-semibold")}>{x.says}</span>}{x.by}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.some((x) => /\d × /.test(x.before + x.now)) && <p className="text-xs text-muted-foreground">Sizes are sorted largest first, because every report lists them in its own order. Small differences can come from the measuring itself.</p>}
    </div>
  )
}

export const KindSelect = ({ value, onChange, kinds, any, id }: { value: string; onChange: (k: string) => void; kinds: RecordKind[]; any?: string; id?: string }) => (
  <select id={id} value={value} onChange={(e) => onChange(e.target.value)} aria-label="Kind"
    className="h-8 rounded-lg border border-input bg-background px-2 text-sm">
    {any && <option value="">{any}</option>}
    {kinds.map((k) => <option key={k} value={k}>{KIND[k]}</option>)}
  </select>
)
