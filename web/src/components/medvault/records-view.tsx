"use client"

// Health records: everything from the doctors in one place. Files go in (a portal's download, PDFs, photos),
// or something is typed in; the local AI reads the documents and can be asked about all of it.

import * as React from "react"
import { ActivityIcon, ChevronDownIcon, CircleAlertIcon, FileTextIcon, FlaskConicalIcon, LinkIcon, Loader2Icon, PencilIcon, PillIcon, PlusIcon, ScanLineIcon, ScissorsIcon, SparklesIcon, StethoscopeIcon, SyringeIcon, Trash2Icon, UploadIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { api, post, type Profile } from "@/lib/api"
import { addFile, KIND, type HealthRecord, type RecordFile, type RecordKind, type Records } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { LabChart, Legend, placesOf, plotted, Sparkline } from "./lab-chart"
import { MyChart } from "./mychart"
import { usePeople } from "./people"
import { Providers } from "./providers"
import { useMV } from "./store"

const ACCEPT = ".zip,.xml,.pdf,.txt,.md,image/jpeg,image/png"
const TOLD: RecordKind[] = ["visit", "note", "test", "procedure", "vaccine", "document"]
const ICON: Partial<Record<RecordKind, React.ComponentType<{ className?: string }>>> = {
  visit: StethoscopeIcon, note: StethoscopeIcon, test: ScanLineIcon, procedure: ScissorsIcon, vaccine: SyringeIcon, lab: FlaskConicalIcon, vital: ActivityIcon,
}
const outside = (r: HealthRecord) => !!r.data.flag && r.data.flag !== "normal"
const count = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`
const failed = (e: unknown) => { toast.error((e as Error).message) }

type Open = { id: number } | { add: RecordKind } | null

export function RecordsView() {
  const { person } = usePeople()
  const { openChat, assistantSelect, assistantSend } = useMV()
  const [all, setAll] = React.useState<Records | null>(null)
  const [open, setOpen] = React.useState<Open>(null)
  const [sending, setSending] = React.useState("")
  const [over, setOver] = React.useState(false)
  const [connecting, setConnecting] = React.useState(false)
  const pick = React.useRef<HTMLInputElement>(null)

  const load = React.useCallback(() => api<Records>("/api/records").then(setAll).catch(failed), [])
  React.useEffect(() => { void load() }, [load])
  const reading = all?.files.some((f) => f.status === "waiting" || f.status === "reading")
  React.useEffect(() => {
    if (!reading) return
    const t = setInterval(load, 4000)
    return () => clearInterval(t)
  }, [reading, load])

  const add = async (files: File[]) => {
    const sum = { records: 0, reading: 0, known: 0, scans: 0 }
    for (const [i, f] of files.entries()) {
      setSending(files.length > 1 ? `Adding ${i + 1} of ${files.length}` : "Adding")
      try {
        const got = await addFile(f, (q) => window.confirm(q))
        if (got) { sum.records += got.records; sum.reading += got.reading; sum.known += got.known; sum.scans += got.scans ? 1 : 0 }
      } catch (e) { toast.error(`${f.name}: ${(e as Error).message}`) }
    }
    setSending("")
    const says = [sum.records && `Added ${count(sum.records, "record")}`, sum.reading && `The AI is reading ${count(sum.reading, "document")}`,
      sum.scans && "Importing the scans", sum.known && `${count(sum.known, "file was", "files were")} already here`].filter(Boolean)
    if (says.length) toast.success(says.join(". "))
    void load()
  }
  const ask = (text: string) => {
    openChat()
    assistantSelect(null)
    setTimeout(() => assistantSend(text).catch(failed))     // once the new conversation is the open one
  }

  return (
    <div className="h-full overflow-auto"
      onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true) } }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false) }}
      onDrop={(e) => { e.preventDefault(); setOver(false); void add([...e.dataTransfer.files]) }}>
      <div className={cn("mx-auto flex min-h-full max-w-4xl flex-col gap-5 p-4 lg:p-6", over && "bg-info/5 ring-2 ring-info ring-inset")}>
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-56 flex-1">
            <h2 className="text-xl font-semibold">Health records</h2>
            <p className="text-sm text-muted-foreground">{person.name}&apos;s visits, test results and documents, from every doctor.</p>
          </div>
          <Button variant="outline" onClick={() => setOpen({ add: "visit" })}><PlusIcon /> Write one down</Button>
          <Button variant="outline" onClick={() => setConnecting(true)}><LinkIcon /> Connect MyChart</Button>
          <Button onClick={() => pick.current?.click()} disabled={!!sending}>
            {sending ? <Loader2Icon className="animate-spin" /> : <UploadIcon />} {sending || "Add files"}
          </Button>
          <input ref={pick} type="file" multiple hidden accept={ACCEPT} onChange={(e) => { void add([...(e.target.files || [])]); e.target.value = "" }} />
        </div>

        <MyChart connecting={connecting} setConnecting={setConnecting} reload={load} />
        {!all ? <Loader2Icon className="m-auto animate-spin text-muted-foreground" />
          : !all.records.length && !all.files.length ? <HowTo />
          : (
            <Tabs defaultValue="time" className="gap-4">
              <TabsList className="max-w-full overflow-x-auto">
                <TabsTrigger value="time">Timeline</TabsTrigger>
                <TabsTrigger value="labs">Lab results</TabsTrigger>
                <TabsTrigger value="health">Medicines and conditions{all.not_in_info.length > 0 && <Badge variant="secondary">{all.not_in_info.length}</Badge>}</TabsTrigger>
                <TabsTrigger value="providers">Providers</TabsTrigger>
                {all.records.some((r) => r.kind === "other") && <TabsTrigger value="other">Everything else</TabsTrigger>}
                <TabsTrigger value="files">Files{all.files.some((f) => f.unchecked || f.status === "error") && <Badge className="bg-flag/15 text-flag">Check</Badge>}</TabsTrigger>
              </TabsList>
              <TabsContent value="time"><Timeline all={all} open={setOpen} /></TabsContent>
              <TabsContent value="labs"><Labs all={all} open={setOpen} ask={ask} /></TabsContent>
              <TabsContent value="health"><Health all={all} open={setOpen} reload={load} /></TabsContent>
              <TabsContent value="providers"><Providers records={all.records} show={(some) => <Entries entries={entriesOf(some)} open={setOpen} />} /></TabsContent>
              <TabsContent value="other"><Others records={all.records} open={setOpen} /></TabsContent>
              <TabsContent value="files"><Files files={all.files} reload={load} /></TabsContent>
            </Tabs>
          )}
      </div>
      <Dialog open={!!open} onOpenChange={(o) => !o && setOpen(null)}>
        {open && <RecordWindow key={"id" in open ? open.id : "new"} open={open} close={() => setOpen(null)} reload={load} ask={ask} />}
      </Dialog>
    </div>
  )
}

function HowTo() {
  return (
    <div className="grid gap-4 rounded-lg border border-dashed p-5 text-sm leading-relaxed">
      <div>
        <h3 className="font-semibold">Straight from MyChart</h3>
        <p className="text-muted-foreground">
          Press &quot;Connect MyChart&quot;, sign in at your hospital, and MedVault gets the visits, notes, results and medicines, and looks for new ones every day.
        </p>
      </div>
      <div>
        <h3 className="font-semibold">With a file from MyChart or another patient portal</h3>
        <p className="text-muted-foreground">
          Sign in there in your browser and look for a download of your health summary or visit records, often under Sharing Hub, Document Center or
          Health Summary. Then add the ZIP it gives you here as it is. The names differ from hospital to hospital. If it only offers a PDF, that works too.
        </p>
      </div>
      <div>
        <h3 className="font-semibold">From anywhere else</h3>
        <p className="text-muted-foreground">
          Add PDFs or photos of lab results, letters and visit summaries. The AI on this server reads them and sorts what&apos;s in them. A ZIP with scans works here too.
        </p>
      </div>
      <div>
        <h3 className="font-semibold">From memory</h3>
        <p className="text-muted-foreground">After a visit, use &quot;Write one down&quot; for what the doctor said.</p>
      </div>
    </div>
  )
}

const Unchecked = () => <Badge className="bg-flag/15 text-flag">Read by AI</Badge>

// ---- timeline -------------------------------------------------------------------------------------

type Entry = { key: string; date: string; one?: HealthRecord; group?: HealthRecord[] }

/** Newest first, with the results of one panel on one day together. */
function entriesOf(records: HealthRecord[]) {
  const out: Entry[] = [], groups = new Map<string, Entry>()
  for (const r of records) {
    if (r.kind === "lab" || r.kind === "vital") {
      const key = [r.kind, r.date, r.kind === "lab" ? r.data.panel || "" : ""].join("|")
      let g = groups.get(key)
      if (!g) { g = { key, date: r.date, group: [] }; groups.set(key, g); out.push(g) }
      g.group!.push(r)
    } else out.push({ key: `r${r.id}`, date: r.date, one: r })
  }
  return out.sort((a, b) => b.date.localeCompare(a.date))
}

function Entries({ entries, open }: { entries: Entry[]; open: (o: Open) => void }) {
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

function Timeline({ all, open }: { all: Records; open: (o: Open) => void }) {
  const [words, setWords] = React.useState("")
  const [kind, setKind] = React.useState("")
  const entries = React.useMemo(() => entriesOf(all.records.filter((r) => TOLD.includes(r.kind) || r.kind === "lab" || r.kind === "vital")), [all.records])
  const want = words.toLowerCase().split(/\s+/).filter(Boolean)
  const shown = entries.filter((e) => {
    const some = e.group || [e.one!]
    const text = some.map((r) => [r.title, r.doctor, r.place, r.body, r.date, r.data.panel, KIND[r.kind], ...(r.data.about || []), ...(r.data.with || [])].join(" ")).join(" ").toLowerCase()
    return (!kind || some[0].kind === kind) && want.every((w) => text.includes(w))
  })
  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap gap-2">
        <Input className="min-w-48 flex-1" value={words} onChange={(e) => setWords(e.target.value)} placeholder="Find a doctor, test or place" aria-label="Find" />
        <KindSelect value={kind} onChange={setKind} kinds={[...TOLD, "lab", "vital"]} any="Everything" />
      </div>
      <Entries entries={shown} open={open} />
      {!shown.length && <p className="text-sm text-muted-foreground">Nothing found.</p>}
    </div>
  )
}

function Told({ r, open }: { r: HealthRecord; open: (o: Open) => void }) {
  const Icon = ICON[r.kind] || FileTextIcon
  const about = r.data.about?.join(", ") || r.body.replace(/^## .*$/gm, "").trim()
  return (
    <button onClick={() => open({ id: r.id })} className="flex gap-3 rounded-lg border bg-card p-3 text-left hover:bg-accent">
      <Icon className="mt-0.5 size-4 shrink-0 text-info" />
      <span className="grid min-w-0 flex-1 gap-0.5">
        <span className="flex flex-wrap items-center gap-2"><span className="font-medium break-words">{r.title}</span>{r.by_ai && <Unchecked />}</span>
        <span className="text-xs text-muted-foreground">{[r.date || "No date", KIND[r.kind], r.doctor, r.place].filter(Boolean).join(" · ")}</span>
        {about && <span className="line-clamp-2 text-sm text-muted-foreground">{about}</span>}
      </span>
    </button>
  )
}

function Results({ group, open }: { group: HealthRecord[]; open: (o: Open) => void }) {
  const [shown, setShown] = React.useState(false)
  const r = group[0], Icon = ICON[r.kind]!
  const off = group.filter(outside).length
  return (
    <div className="rounded-lg border bg-card">
      <button onClick={() => setShown(!shown)} aria-expanded={shown} className="flex w-full gap-3 rounded-lg p-3 text-left hover:bg-accent">
        <Icon className="mt-0.5 size-4 shrink-0 text-info" />
        <span className="grid min-w-0 flex-1 gap-0.5">
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-medium break-words">{r.kind === "vital" ? "Measurements" : r.data.panel || (group.length === 1 ? r.title : "Lab results")}</span>
            {off > 0 && <Badge className="bg-flag/15 text-flag">{off} outside the range</Badge>}
            {group.some((x) => x.by_ai) && <Unchecked />}
          </span>
          <span className="text-xs text-muted-foreground">{[r.date || "No date", count(group.length, "result"), r.doctor, r.place].filter(Boolean).join(" · ")}</span>
        </span>
        <ChevronDownIcon className={cn("mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform", shown && "rotate-180")} />
      </button>
      {shown && <ResultTable rows={group} open={open} name />}
    </div>
  )
}

function Value({ r }: { r: HealthRecord }) {
  return (
    <span className={cn("tabular-nums", outside(r) && "font-semibold")}>
      {r.data.value} {r.data.unit}
      {outside(r) && <span className="ml-1.5 inline-flex items-center gap-1 text-xs text-flag"><CircleAlertIcon className="size-3" />{r.data.flag}</span>}
    </span>
  )
}

function ResultTable({ rows, open, name }: { rows: HealthRecord[]; open: (o: Open) => void; name?: boolean }) {
  return (
    <div className="overflow-x-auto border-t">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr><th className="px-3 py-1.5 font-normal">{name ? "Test" : "Date"}</th><th className="px-3 font-normal">Result</th><th className="px-3 font-normal">Normal range</th>{!name && <th className="px-3 font-normal">Hospital</th>}<th className="px-3 font-normal"><span className="sr-only">Notes</span></th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className="cursor-pointer border-t hover:bg-accent" onClick={() => open({ id: r.id })}>
              <td className="px-3 py-1.5"><button className="text-left hover:underline">{name ? r.title : r.date || "No date"}</button></td>
              <td className="px-3"><Value r={r} /></td>
              <td className="px-3 text-muted-foreground tabular-nums">{r.data.range}</td>
              {!name && <td className="px-3 text-muted-foreground">{r.place}</td>}
              <td className="px-3 text-right">{r.by_ai && <Unchecked />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---- lab results ----------------------------------------------------------------------------------

function Labs({ all, open, ask }: { all: Records; open: (o: Open) => void; ask: (text: string) => void }) {
  const [words, setWords] = React.useState("")
  const [only, setOnly] = React.useState(false)
  const [shown, setShown] = React.useState<string | null>(null)
  const byId = React.useMemo(() => new Map(all.records.map((r) => [r.id, r])), [all.records])
  // in the order they came in, so that a hospital keeps its color
  const places = React.useMemo(() => placesOf(all.records.filter((r) => r.data.num != null && r.place).sort((a, b) => a.id - b.id)), [all.records])
  /** its name and the panels it came in, so that "CBC" finds all of a blood count */
  const names = (t: { name: string; rows: HealthRecord[] }) => {
    const text = [t.name, ...new Set(t.rows.map((r) => r.data.panel))].join(" ").toLowerCase()
    return /complete blood count|blood count.*complete/.test(text) ? `${text} cbc` : text
  }
  const tests = all.tests.map((t) => ({ ...t, key: `${t.kind}|${t.name}|${t.points[0]}`, rows: t.points.map((id) => byId.get(id)!) }))
  const some = tests.filter((t) => (!only || outside(t.rows.at(-1)!)) && words.toLowerCase().split(/\s+/).every((w) => names(t).includes(w)))
  if (!tests.length) return <p className="text-sm text-muted-foreground">No lab results yet.</p>
  return (
    <div className="grid gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Input className="min-w-48 flex-1" value={words} onChange={(e) => setWords(e.target.value)} placeholder="Find a test, or a panel such as CBC" aria-label="Find a test" />
        <Button variant={only ? "secondary" : "outline"} aria-pressed={only} onClick={() => setOnly(!only)}>Outside the range</Button>
        <Button variant="outline" onClick={() => ask("Go through my latest lab results in plain language: which are outside the normal range, what has changed since earlier results, and what should I ask my doctor?")}>
          <SparklesIcon /> Explain my results
        </Button>
      </div>
      {some.map((t) => {
        const last = t.rows.at(-1)!, wide = shown === t.key
        const some = plotted(t.rows), several = placesOf(some).length > 1, left = t.rows.filter((r) => r.data.num != null && r.date).length - some.length
        return (
          <div key={t.key} className="rounded-lg border bg-card">
            <button onClick={() => setShown(wide ? null : t.key)} aria-expanded={wide} className="flex w-full items-center gap-3 rounded-lg p-3 text-left hover:bg-accent">
              <span className="grid min-w-0 flex-1 gap-0.5">
                <span className="font-medium break-words">{t.name}</span>
                <span className="text-xs text-muted-foreground">{[last.date || "No date", t.rows.length > 1 && count(t.rows.length, "result"), placesOf(t.rows).length > 1 && count(placesOf(t.rows).length, "hospital"), last.data.range && `normal ${last.data.range}`].filter(Boolean).join(" · ")}</span>
              </span>
              <span className="hidden sm:block"><Sparkline points={t.rows} /></span>
              <span className="text-right"><Value r={last} /></span>
              <ChevronDownIcon className={cn("size-4 shrink-0 text-muted-foreground transition-transform", wide && "rotate-180")} />
            </button>
            {wide && (
              <>
                {some.length > 1 && (
                  <div className="grid gap-1 border-t p-3">
                    <p className="text-xs text-muted-foreground">{[some.at(-1)!.data.unit, some.at(-1)!.data.range && `the shaded area is the normal range${several ? ` at ${some.at(-1)!.place || "the latest hospital"}` : ""}`].filter(Boolean).join(", ")}</p>
                    {several && <Legend points={some} places={places} />}
                    <LabChart name={t.name} points={t.rows} places={places} />
                    {several && <p className="text-xs text-muted-foreground">Labs measure a little differently, so a small jump between hospitals can come from the lab. Compare each result with its own normal range below.</p>}
                    {left > 0 && <p className="text-xs text-muted-foreground">{count(left, "result")} in another unit: only in the table.</p>}
                  </div>
                )}
                <ResultTable rows={[...t.rows].reverse()} open={open} />
              </>
            )}
          </div>
        )
      })}
      {!some.length && <p className="text-sm text-muted-foreground">Nothing found.</p>}
    </div>
  )
}

// ---- everything else --------------------------------------------------------------------------------

/** What MyChart shares and nothing here has a page for (medvault/mychart/extras.py). */
function Others({ records, open }: { records: HealthRecord[]; open: (o: Open) => void }) {
  const [words, setWords] = React.useState("")
  const groups = new Map<string, HealthRecord[]>()
  for (const r of records) {
    if (r.kind !== "other" || !words.toLowerCase().split(/\s+/).every((w) => [r.title, r.body, r.place, r.doctor, r.data.what].join(" ").toLowerCase().includes(w))) continue
    const what = r.data.what || KIND.other
    groups.set(what, [...(groups.get(what) || []), r])
  }
  return (
    <div className="grid gap-2">
      <Input value={words} onChange={(e) => setWords(e.target.value)} placeholder="Find anything else MyChart shares" aria-label="Find" />
      {[...groups].sort(([a], [b]) => a.localeCompare(b)).map(([what, some]) => (
        <details key={what} open={!!words || some.length <= 8} className="rounded-lg border bg-card">
          <summary className="cursor-pointer p-3 text-sm font-medium">{what} <span className="font-normal text-muted-foreground">{some.length.toLocaleString()}</span></summary>
          <ul className="border-t p-1">
            {some.slice(0, 300).map((r) => (
              <li key={r.id}>
                <button onClick={() => open({ id: r.id })} className="grid w-full gap-0.5 rounded-md p-2 text-left text-sm hover:bg-accent">
                  <span className="break-words">{r.title}</span>
                  <span className="text-xs text-muted-foreground">{[r.date || "No date", r.doctor, r.place].filter(Boolean).join(" · ")}</span>
                </button>
              </li>
            ))}
            {some.length > 300 && <li className="p-2 text-xs text-muted-foreground">Only the newest 300. Search to find older ones.</li>}
          </ul>
        </details>
      ))}
      {!groups.size && <p className="text-sm text-muted-foreground">Nothing found.</p>}
    </div>
  )
}

// ---- medicines, allergies, conditions -------------------------------------------------------------

function Health({ all, open, reload }: { all: Records; open: (o: Open) => void; reload: () => void }) {
  const { setDialog } = useMV()
  const { person } = usePeople()
  const [busy, setBusy] = React.useState(false)
  const put = async (some: Records["not_in_info"]) => {
    setBusy(true)
    try {
      const p = await api<Profile>("/api/profile")
      const fields: Record<string, string> = {}
      for (const x of some) fields[x.field] = [fields[x.field] ?? p[x.field], x.text].filter(Boolean).join("\n")
      await post("/api/profile", fields, "PUT")
      toast.success("Added to Health info")
      reload()
    } catch (e) { failed(e) } finally { setBusy(false) }
  }
  const of = (kind: RecordKind, past = false) => all.records.filter((r) => r.kind === kind && (r.data.state === "past") === past)
  const about = (r: HealthRecord) => [r.data.how, r.data.reaction, r.data.severity, r.date && `since ${r.date}`, r.data.stop && `until ${r.data.stop}`,
    r.data.last_listed && `last listed ${r.data.last_listed}`].filter(Boolean).join(" · ")
  return (
    <div className="grid gap-5">
      {all.not_in_info.length > 0 && (
        <section className="grid gap-2 rounded-lg border border-dashed p-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="min-w-56 flex-1">
              <h3 className="text-sm font-semibold">Not in Health info yet</h3>
              <p className="text-xs text-muted-foreground">Visit prep and the scan summaries use {person.name}&apos;s Health info. Add what&apos;s right.</p>
            </div>
            <Button size="sm" variant="ghost" onClick={() => setDialog("profile")}>Open Health info</Button>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => put(all.not_in_info)}>Add all</Button>
          </div>
          {all.not_in_info.map((x) => (
            <div key={x.id} className="flex items-center gap-2 text-sm">
              <span className="min-w-0 flex-1 break-words">{x.text} <span className="text-xs text-muted-foreground">{x.field}</span></span>
              <Button size="xs" variant="outline" disabled={busy} onClick={() => put([x])}>Add</Button>
            </div>
          ))}
        </section>
      )}
      {([["Current medicines", "medication", false], ["Allergies", "allergy", false], ["Conditions", "condition", false],
        ["Earlier medicines", "medication", true], ["Earlier conditions", "condition", true]] as const).map(([title, kind, past]) => {
        const rows = of(kind, past)
        if (past && !rows.length) return null
        return (
          <section key={title} className="grid gap-1.5">
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-semibold">{title}</h3>
              {!past && <Button size="xs" variant="ghost" onClick={() => open({ add: kind })}><PlusIcon /> Add</Button>}
            </div>
            {rows.map((r) => (
              <button key={r.id} onClick={() => open({ id: r.id })} className="flex gap-3 rounded-lg border bg-card p-2.5 text-left text-sm hover:bg-accent">
                {kind === "medication" && <PillIcon className="mt-0.5 size-4 shrink-0 text-info" />}
                <span className="grid min-w-0">
                  <span className="font-medium break-words">{r.title}</span>
                  {about(r) && <span className="text-xs text-muted-foreground">{about(r)}</span>}
                </span>
              </button>
            ))}
            {!rows.length && <p className="text-sm text-muted-foreground">None in the records.</p>}
          </section>
        )
      })}
    </div>
  )
}

// ---- files ----------------------------------------------------------------------------------------

function Files({ files, reload }: { files: RecordFile[]; reload: () => void }) {
  const act = async (what: Promise<unknown>) => { try { await what } catch (e) { failed(e) } reload() }
  if (!files.length) return <p className="text-sm text-muted-foreground">No files yet.</p>
  return (
    <div className="grid gap-2">
      {files.map((f) => {
        const url = `/api/records/files/${f.id}`, busy = f.status === "waiting" || f.status === "reading"
        return (
          <div key={f.id} className="flex flex-wrap items-center gap-2 rounded-lg border bg-card p-3 text-sm">
            <div className="grid min-w-48 flex-1 gap-0.5">
              <span className="font-medium break-words">{f.name}</span>
              <span className={cn("flex items-center gap-1.5 text-xs text-muted-foreground", f.status === "error" && "text-destructive")}>
                {busy && <Loader2Icon className="size-3 animate-spin" />}
                {f.status === "done" ? count(f.records, "record") : f.message || "Waiting for the AI"}
              </span>
              {f.unchecked > 0 && !busy && <span className="text-xs text-flag">The AI read this. Compare it with the original.</span>}
            </div>
            {f.unchecked > 0 && !busy && <Button size="sm" variant="outline" onClick={() => act(post(`${url}/checked`, {}))}>It&apos;s right</Button>}
            <Button size="sm" variant="outline" onClick={() => openOriginal(f.id)}>Original</Button>
            {f.status === "error" && <Button size="sm" variant="outline" onClick={() => act(post(`${url}/read`, {}))}>Read again</Button>}
            <Button size="icon-sm" variant="ghost" aria-label={`Delete ${f.name}`} title="Delete"
              onClick={() => { if (window.confirm("Delete this file and the records that came from it?")) void act(api(url, { method: "DELETE" })) }}><Trash2Icon /></Button>
          </div>
        )
      })}
    </div>
  )
}

const openOriginal = (id: number, page?: number) => window.open(`/api/records/files/${id}${page ? `#page=${page}` : ""}`, "_blank", "noopener")

// ---- one record -----------------------------------------------------------------------------------

const KindSelect = ({ value, onChange, kinds, any, id }: { value: string; onChange: (k: string) => void; kinds: RecordKind[]; any?: string; id?: string }) => (
  <select id={id} value={value} onChange={(e) => onChange(e.target.value)} aria-label="Kind"
    className="h-8 rounded-lg border border-input bg-background px-2 text-sm">
    {any && <option value="">{any}</option>}
    {kinds.map((k) => <option key={k} value={k}>{KIND[k]}</option>)}
  </select>
)

type Texts = Record<"title" | "date" | "doctor" | "place" | "body" | "value" | "unit" | "range", string>
const EMPTY: Texts = { title: "", date: "", doctor: "", place: "", body: "", value: "", unit: "", range: "" }

function RecordWindow({ open, close, reload, ask }: { open: NonNullable<Open>; close: () => void; reload: () => void; ask: (text: string) => void }) {
  const { person } = usePeople()
  const id = "id" in open ? open.id : null
  const [r, setR] = React.useState<HealthRecord | null>(null)
  const [kind, setKind] = React.useState<RecordKind>("add" in open ? open.add : "visit")
  const [t, setT] = React.useState<Texts | null>(id == null ? EMPTY : null)      // while it is being changed
  const [busy, setBusy] = React.useState(false)
  React.useEffect(() => {
    if (id != null) api<HealthRecord>(`/api/records/${id}`).then((x) => { setR(x); setKind(x.kind) }).catch((e) => { failed(e); close() })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id])
  const isNumber = kind === "lab" || kind === "vital"
  const run = async (what: () => Promise<unknown>) => {
    setBusy(true)
    try { await what(); reload(); close() } catch (e) { failed(e); setBusy(false) }
  }
  const save = () => run(async () => {
    const { value, unit, range, ...texts } = t!
    // changed by hand: what the lab said about it doesn't count any more
    const data = isNumber && (!r || value !== r.data.value || range !== (r.data.range || "")) ? { value, unit, range, flag: "" } : isNumber ? { unit } : undefined
    await (id == null ? post("/api/records", { ...texts, kind, data }) : post(`/api/records/${id}`, { ...texts, data }, "PUT"))
  })
  const field = (k: keyof Texts, label: string, more?: React.ComponentProps<"input">) => (
    <div className="grid gap-1.5">
      <Label htmlFor={`mv-rec-${k}`}>{label}</Label>
      <Input id={`mv-rec-${k}`} maxLength={300} value={t![k]} onChange={(e) => setT({ ...t!, [k]: e.target.value })} {...more} />
    </div>
  )

  if (t) {
    return (
      <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{id == null ? "Write one down" : "Change this record"}</DialogTitle>
          <DialogDescription>{person.name}&apos;s health records</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          {id == null && (
            <div className="grid gap-1.5"><Label htmlFor="mv-rec-kind">What is it?</Label>
              <KindSelect id="mv-rec-kind" value={kind} onChange={(k) => setKind(k as RecordKind)} kinds={Object.keys(KIND) as RecordKind[]} /></div>
          )}
          {field("title", kind === "visit" ? "What was it about?" : "Name", { autoFocus: id == null })}
          {isNumber && <div className="grid gap-3 sm:grid-cols-3">{field("value", "Result")}{field("unit", "Unit")}{field("range", "Normal range", { placeholder: "e.g. 4.0 - 5.6" })}</div>}
          <div className="grid gap-3 sm:grid-cols-3">
            {field("date", "Date", { placeholder: "2026-01-31" })}{field("doctor", "Doctor")}{field("place", "Place")}
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="mv-rec-body">{kind === "visit" ? "What did the doctor say?" : "Notes"}</Label>
            <Textarea id="mv-rec-body" rows={8} maxLength={200000} className="max-h-[45vh]" value={t.body} onChange={(e) => setT({ ...t, body: e.target.value })} />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => (id == null ? close() : setT(null))}>Cancel</Button>
          <Button onClick={save} disabled={busy || !t.title.trim()}>Save</Button>
        </DialogFooter>
      </DialogContent>
    )
  }
  return (
    <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle className="pr-6 break-words">{r?.title || "Opening"}</DialogTitle>
        <DialogDescription>{r && [r.data.what || KIND[r.kind], r.date || "No date", r.doctor, r.place].filter(Boolean).join(" · ")}</DialogDescription>
      </DialogHeader>
      {!r ? <Loader2Icon className="m-auto animate-spin text-muted-foreground" /> : (
        <div className="grid min-w-0 gap-3 text-sm">
          {r.by_ai && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg bg-flag/10 p-2.5">
              <span className="min-w-48 flex-1">The AI read this from a document. Compare it with the original.</span>
              <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => post(`/api/records/${r.id}`, {}, "PUT"))}>It&apos;s right</Button>
            </div>
          )}
          {isNumber && <p className="text-base"><Value r={r} />{r.data.range && <span className="ml-3 text-sm text-muted-foreground">normal {r.data.range}</span>}</p>}
          {r.data.panel && <p className="text-muted-foreground">Part of {r.data.panel}</p>}
          {[r.data.about?.join(", "), r.data.with && `Also there: ${r.data.with.join(", ")}`, r.data.how, r.data.reaction && `Reaction: ${r.data.reaction}`, r.data.severity, r.data.stop && `Until ${r.data.stop}`]
            .filter(Boolean).map((x) => <p key={x as string}>{x}</p>)}
          {r.body.split("\n").reduce<React.ReactNode[][]>((out, line, i) => {      // headings, and the text between them
            if (line.startsWith("## ")) out.push([<h4 key={i} className="mt-2 font-semibold">{line.slice(3)}</h4>])
            else out[out.length - 1].push(<p key={i} className="break-words">{line || "\u00a0"}</p>)
            return out
          }, [[]]).map((part, i) => <div key={i} className="grid gap-1">{part}</div>)}
        </div>
      )}
      {r && (
        <DialogFooter className="flex-wrap">
          <Button variant="ghost" className="sm:mr-auto" disabled={busy}
            onClick={() => { if (window.confirm("Delete this record?")) void run(() => api(`/api/records/${r.id}`, { method: "DELETE" })) }}><Trash2Icon /> Delete</Button>
          {r.file_id != null && <Button variant="outline" onClick={() => openOriginal(r.file_id!, r.data.pages?.[0])}>Original</Button>}
          <Button variant="outline" onClick={() => setT({ title: r.title, date: r.date, doctor: r.doctor, place: r.place, body: r.body,
            value: r.data.value || "", unit: r.data.unit || "", range: r.data.range || "" })}><PencilIcon /> Change</Button>
          <Button onClick={() => { close(); ask(`Explain this from my health records in plain language, and what I should ask my doctor about it: ${(r.data.what || KIND[r.kind]).toLowerCase()} "${r.title}"${r.date ? ` of ${r.date}` : ""} (record ${r.id}).`) }}>
            <SparklesIcon /> Ask the AI</Button>
        </DialogFooter>
      )}
    </DialogContent>
  )
}
