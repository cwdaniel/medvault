"use client"

// Health records: everything from the doctors in one place. Files go in (a portal's download, PDFs, photos),
// or something is typed in; the local AI reads the documents and can be asked about all of it.

import * as React from "react"
import { ChevronDownIcon, LinkIcon, Loader2Icon, PencilIcon, PillIcon, PlusIcon, SparklesIcon, Trash2Icon, UploadIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { api, post, type Profile } from "@/lib/api"
import { addFile, KIND, type HealthRecord, type RecordFile, type RecordKind, type Records } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { Doctor, DoctorCards } from "./doctor-card"
import { DoctorField, useDoctors } from "./doctor-field"
import { LabChart, Legend, placesOf, Sparkline, time } from "./lab-chart"
import { JourneyTab } from "./journey"
import { MyChart } from "./mychart"
import { usePeople } from "./people"
import { Providers } from "./providers"
import { Noticed } from "./records-news"
import { Attached, Body, count, Dots, Entries, entriesOf, failed, FromVisit, KindSelect, outside, PointsTo, RecordsCtx, RecordsShared, ResultTable, SideBySide, TOLD, TrendLine, useRecords, Value, type Open, type Test } from "./records-parts"
import { useMV } from "./store"
import { Visits, VisitPage } from "./visit-page"
import { Questions } from "./visit-questions"

const ACCEPT = ".zip,.xml,.ics,.pdf,.txt,.md,image/jpeg,image/png"
type Tab = "journey" | "visits" | "time" | "labs" | "health" | "providers" | "other" | "files"

export function RecordsView({ start }: { start?: Tab }) {
  const { person } = usePeople()
  const { openChat, assistantSelect, assistantSend } = useMV()
  const [all, setAll] = React.useState<Records | null>(null)
  const [open, setOpen] = React.useState<Open>(null)
  const [visit, setVisit] = React.useState<number | null>(null)       // the one whose page is open, over the tabs
  const [tab, setTab] = React.useState<Tab>(start || "visits")
  const [who, setWho] = React.useState({ name: "", n: 0 })            // the provider to show; n: how often that tab was left, when they may have changed
  const box = React.useRef<HTMLDivElement>(null), was = React.useRef(0)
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
  // a visit has a page, everything else a window
  const show = (o: Open) => {
    const id = o && "id" in o && !o.plain && all?.records.find((r) => r.id === o.id)?.kind === "visit" ? o.id : null
    if (id == null) { setOpen(o); return }
    if (visit == null) was.current = box.current?.scrollTop || 0
    setOpen(null)
    setVisit(id)
    box.current?.scrollTo({ top: 0 })
  }
  const leave = () => { setVisit(null); setTimeout(() => box.current?.scrollTo({ top: was.current })) }
  const goTab = (t: Tab) => { if (tab === "providers") setWho((w) => ({ name: "", n: w.n + 1 })); setTab(t) }
  const goTo = React.useCallback((name: string) => { setOpen(null); setVisit(null); setWho((w) => ({ name, n: w.n + 1 })); setTab("providers"); box.current?.scrollTo({ top: 0 }) }, [])
  const ask = (text: string) => {
    openChat()
    assistantSelect(null)
    setTimeout(() => assistantSend(text).catch(failed))     // once the new conversation is the open one
  }

  const opened = visit != null && all?.records.find((r) => r.id === visit)
  return (
    <div ref={box} className="h-full overflow-auto"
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

        <div className={cn(opened && "hidden")}><MyChart connecting={connecting} setConnecting={setConnecting} reload={load} /></div>
        {!all ? <Loader2Icon className="m-auto animate-spin text-muted-foreground" />
          : !all.records.length && !all.files.length ? <HowTo />
          : (
            <DoctorCards goTo={goTo} fresh={`${who.n}|${all.records.length}`}>
              <RecordsShared all={all} open={show} ask={ask} reload={load}>
                {!opened && tab !== "journey" && <Noticed open={show} ask={ask} />}
                {opened && <VisitPage key={opened.id} v={opened} back={leave} />}
                <Tabs value={tab} onValueChange={(t) => goTab(t as Tab)} className={cn("gap-4", opened && "hidden")}>
                  <TabsList className="max-w-full justify-start overflow-x-auto overflow-y-hidden [scrollbar-width:none]">
                    <TabsTrigger value="journey">Journey</TabsTrigger>
                    <TabsTrigger value="visits">Visits</TabsTrigger>
                    <TabsTrigger value="time">Timeline</TabsTrigger>
                    <TabsTrigger value="labs">Lab results</TabsTrigger>
                    <TabsTrigger value="health">Medicines and conditions{all.not_in_info.length > 0 && <Badge variant="secondary">{all.not_in_info.length}</Badge>}</TabsTrigger>
                    <TabsTrigger value="providers">Providers</TabsTrigger>
                    {all.records.some((r) => r.kind === "other") && <TabsTrigger value="other">Everything else</TabsTrigger>}
                    <TabsTrigger value="files">Files{all.files.some((f) => f.unchecked || f.status === "error") && <Badge className="bg-flag/15 text-flag">Check</Badge>}</TabsTrigger>
                  </TabsList>
                  <TabsContent value="journey"><JourneyTab /></TabsContent>
                  <TabsContent value="visits"><Visits /></TabsContent>
                  <TabsContent value="time"><Timeline all={all} open={show} /></TabsContent>
                  <TabsContent value="labs"><Labs /></TabsContent>
                  <TabsContent value="health"><Health all={all} open={show} reload={load} /></TabsContent>
                  <TabsContent value="providers"><Providers key={who.n} find={who.name} records={all.records} show={(some) => <Entries entries={entriesOf(some)} open={show} />} /></TabsContent>
                  <TabsContent value="other"><Others records={all.records} open={show} /></TabsContent>
                  <TabsContent value="files"><Files files={all.files} reload={load} ask={ask} /></TabsContent>
                </Tabs>
                <Dialog open={!!open} onOpenChange={(o) => !o && setOpen(null)}>
                  {open && <RecordWindow key={"id" in open ? open.id : "new"} open={open} close={() => setOpen(null)} reload={load} ask={ask} added={(id) => { setVisit(id); box.current?.scrollTo({ top: 0 }) }} />}
                </Dialog>
              </RecordsShared>
            </DoctorCards>
          )}
        {all && !all.records.length && !all.files.length && (       // the very first one, typed in
          <Dialog open={!!open} onOpenChange={(o) => !o && setOpen(null)}>
            {open && <RecordWindow open={open} close={() => setOpen(null)} reload={load} ask={ask} />}
          </Dialog>
        )}
      </div>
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

// ---- timeline -------------------------------------------------------------------------------------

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

// ---- lab results ----------------------------------------------------------------------------------

/** its name and the panels it came in, so that "CBC" finds all of a blood count */
const names = (t: Test) => {
  const text = [t.name, ...new Set(t.rows.map((r) => r.data.panel))].join(" ").toLowerCase()
  return /complete blood count|blood count.*complete/.test(text) ? `${text} cbc` : text
}

function Labs() {
  const { tests, byId, places, open, ask } = useRecords()
  const [words, setWords] = React.useState("")
  const [only, setOnly] = React.useState<"" | "off" | "moving">("")
  const [shown, setShown] = React.useState<string | null>(null)
  const [picked, setPicked] = React.useState<string[]>([])
  const [doing, setDoing] = React.useState<"" | "together" | "questions">("")
  const some = tests.filter((t) => (!only || (only === "off" ? outside(t.rows.at(-1)!) : !!t.trend?.run)) && words.toLowerCase().split(/\s+/).every((w) => names(t).includes(w)))
  const mine = tests.filter((t) => picked.includes(t.key))
  const pick = (key: string, on: boolean) => { setPicked((p) => (on ? [...p, key] : p.filter((x) => x !== key))); if (doing === "questions") setDoing("") }
  if (!tests.length) return <p className="text-sm text-muted-foreground">No lab results yet.</p>
  return (
    <div className="grid gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Input className="min-w-48 flex-1" value={words} onChange={(e) => setWords(e.target.value)} placeholder="Find a test, or a panel such as CBC" aria-label="Find a test" />
        <Button variant={only === "off" ? "secondary" : "outline"} aria-pressed={only === "off"} onClick={() => setOnly(only === "off" ? "" : "off")}>Outside the range</Button>
        <Button variant={only === "moving" ? "secondary" : "outline"} aria-pressed={only === "moving"} title="At least three results in a row went the same way" onClick={() => setOnly(only === "moving" ? "" : "moving")}>Rising or falling</Button>
        <Button variant="outline" onClick={() => ask("Go through my latest lab results in plain language: which are outside the normal range, what has changed since earlier results, and what should I ask my doctor?")}>
          <SparklesIcon /> Explain my results
        </Button>
      </div>
      {!mine.length ? <p className="text-xs text-muted-foreground">Tick tests to see them on one timeline, or to have the AI find what to ask about them.</p> : (
        <div className="sticky top-0 z-20 grid max-h-[70vh] gap-3 overflow-auto rounded-lg border bg-popover p-3 shadow-md">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <b>{count(mine.length, "test")} ticked</b>
            <Button size="sm" variant={doing === "together" ? "secondary" : "outline"} aria-expanded={doing === "together"} onClick={() => setDoing(doing === "together" ? "" : "together")}>See them together</Button>
            <Button size="sm" variant={doing === "questions" ? "secondary" : "outline"} aria-expanded={doing === "questions"} disabled={mine.length > 40} onClick={() => setDoing(doing === "questions" ? "" : "questions")}>What to ask</Button>
            <Button size="sm" variant="outline" onClick={() => ask(`How have these results of mine changed over time, do they have anything to do with each other, and what should I ask my doctor? ${mine.slice(0, 15).map((t) => t.name).join(", ")}`)}><SparklesIcon /> Ask the AI</Button>
            <Button size="sm" variant="ghost" onClick={() => { setPicked([]); setDoing("") }}><XIcon /> Clear</Button>
          </div>
          {doing === "together" && <Together tests={mine} />}
          {doing === "questions" && <Questions url="/api/records/questions" body={{ record_ids: mine.map((t) => t.rows.at(-1)!.id) }} about={`My results of ${mine.slice(0, 8).map((t) => t.name).join(", ")}`}
            see={(id) => { const r = byId.get(id); return r ? { label: `See ${r.title}`, open: () => open({ id }) } : null }} />}
        </div>
      )}
      {some.map((t) => {
        const last = t.rows.at(-1)!, wide = shown === t.key
        const several = placesOf(t.plot).length > 1, left = t.rows.filter((r) => r.data.num != null && r.date).length - t.plot.length
        return (
          <div key={t.key} className="rounded-lg border bg-card">
            <div className="flex items-center rounded-lg hover:bg-accent">
              <Checkbox className="ml-3" checked={picked.includes(t.key)} onCheckedChange={(on) => pick(t.key, !!on)} aria-label={`Tick ${t.name}`} />
              <button onClick={() => setShown(wide ? null : t.key)} aria-expanded={wide} className="flex min-w-0 flex-1 items-center gap-3 p-3 text-left">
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
      })}
      {!some.length && <p className="text-sm text-muted-foreground">Nothing found.</p>}
    </div>
  )
}

/** Several tests under each other, over the same stretch of time. */
function Together({ tests }: { tests: Test[] }) {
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

/** what the chat is asked to do with a document's pictures (medvault/records/pictures.py) */
const look = (name: string, which: string) => `Look at the pictures in my document "${name}" (${which}) and tell me in plain language what they show, whether anything looks unusual, and what I should ask my doctor about it.`
const PICTURES = ["pdf", "jpg", "png", "gif"]

function Files({ files, reload, ask }: { files: RecordFile[]; reload: () => void; ask: (text: string) => void }) {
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
            {PICTURES.includes(f.kind) && <Button size="sm" variant="outline" onClick={() => ask(look(f.name, `file ${f.id}`))}><SparklesIcon /> Look at the pictures</Button>}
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

type Texts = Record<"title" | "date" | "doctor" | "place" | "body" | "value" | "unit" | "range", string>
const EMPTY: Texts = { title: "", date: "", doctor: "", place: "", body: "", value: "", unit: "", range: "" }

function RecordWindow({ open, close, reload, ask, added }: { open: NonNullable<Open>; close: () => void; reload: () => void; ask: (text: string) => void; /** an upcoming visit is there now */ added?: (id: number) => void }) {
  const { person } = usePeople()
  const shared = React.useContext(RecordsCtx)
  const doctors = useDoctors()
  const id = "id" in open ? open.id : null, upcoming = "add" in open && !!open.upcoming
  const [r, setR] = React.useState<HealthRecord | null>(null)
  const [kind, setKind] = React.useState<RecordKind>("add" in open ? open.add : "visit")
  const [t, setT] = React.useState<Texts | null>(id == null ? EMPTY : null)      // while it is being changed
  const [busy, setBusy] = React.useState(false)
  React.useEffect(() => {
    if (id != null) api<HealthRecord>(`/api/records/${id}`).then((x) => { setR(x); setKind(x.kind) }).catch((e) => { failed(e); close() })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id])
  const isNumber = kind === "lab" || kind === "vital"
  const listed = id != null ? shared?.byId.get(id) : undefined, test = id != null ? shared?.testOf.get(id) : undefined
  const run = async (what: () => Promise<unknown>) => {
    setBusy(true)
    try { await what(); reload(); close() } catch (e) { failed(e); setBusy(false) }
  }
  const save = () => run(async () => {
    const { value, unit, range, ...texts } = t!
    // changed by hand: what the lab said about it doesn't count any more
    const data = isNumber && (!r || value !== r.data.value || range !== (r.data.range || "")) ? { value, unit, range, flag: "" } : isNumber ? { unit } : undefined
    if (id != null) await post(`/api/records/${id}`, { ...texts, data }, "PUT")
    else {
      const made = await post<HealthRecord>("/api/records", { ...texts, title: texts.title.trim() || "Visit", kind, data })
      if (upcoming) added?.(made.id)
    }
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
          <DialogTitle>{upcoming ? "Add an upcoming visit" : id == null ? "Write one down" : "Change this record"}</DialogTitle>
          <DialogDescription>{person.name}&apos;s health records</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          {id == null && !upcoming && (
            <div className="grid gap-1.5"><Label htmlFor="mv-rec-kind">What is it?</Label>
              <KindSelect id="mv-rec-kind" value={kind} onChange={(k) => setKind(k as RecordKind)} kinds={Object.keys(KIND) as RecordKind[]} /></div>
          )}
          {field("title", upcoming ? "What is it for?" : kind === "visit" ? "What was it about?" : "Name", { autoFocus: id == null, ...(upcoming ? { placeholder: "e.g. Yearly check-up" } : {}) })}
          {isNumber && <div className="grid gap-3 sm:grid-cols-3">{field("value", "Result")}{field("unit", "Unit")}{field("range", "Normal range", { placeholder: "e.g. 4.0 - 5.6" })}</div>}
          <div className="grid gap-3 sm:grid-cols-3">
            {field("date", "Date", upcoming ? { type: "date", min: new Date().toLocaleDateString("en-CA") } : { placeholder: "2026-01-31" })}
            <div className="grid content-start gap-1.5"><Label htmlFor="mv-rec-doctor">Doctor</Label><DoctorField id="mv-rec-doctor" value={t.doctor} onChange={(doctor) => setT({ ...t, doctor })} doctors={doctors} placeholder="Search or type" /></div>
            {field("place", "Place")}
          </div>
          {upcoming ? <p className="text-xs text-muted-foreground">Next you can write down notes and questions for it.</p> : <div className="grid gap-1.5">
            <Label htmlFor="mv-rec-body">{kind === "visit" ? "What did the doctor say?" : "Notes"}</Label>
            <Textarea id="mv-rec-body" rows={8} maxLength={200000} className="max-h-[45vh]" value={t.body} onChange={(e) => setT({ ...t, body: e.target.value })} />
          </div>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => (id == null ? close() : setT(null))}>Cancel</Button>
          <Button onClick={save} disabled={busy || (upcoming ? t.date.length !== 10 : !t.title.trim())}>Save</Button>
        </DialogFooter>
      </DialogContent>
    )
  }
  return (
    <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle className="pr-6 break-words">{r?.title || "Opening"}</DialogTitle>
        <DialogDescription>{r && <Dots className="text-sm">{[r.data.what || KIND[r.kind], r.date || "No date", r.doctor && <Doctor name={r.doctor} />, r.place]}</Dots>}</DialogDescription>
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
          {listed && <PointsTo r={listed} />}
          {listed?.visit_id != null && <p>From the visit <FromVisit r={listed} /></p>}
          {r.data.notice?.by_ai && (
            <section className="grid gap-1.5 rounded-lg border p-3">
              <h3 className="font-semibold">Compared with the report before</h3>
              {r.data.notice.rows?.length ? <SideBySide notice={r.data.notice} date={r.date} /> : <p>{r.data.notice.text}</p>}
              <p className="text-xs text-muted-foreground">Compared by AI, so check it against both reports.</p>
            </section>
          )}
          {test?.trend && <TrendLine trend={test.trend} />}
          {test && test.plot.length > 1 && <LabChart name={test.name} points={test.plot} places={shared!.places} at={r.id} />}
          {[r.data.about?.join(", "), r.data.with && `Also there: ${r.data.with.join(", ")}`, r.data.how, r.data.reaction && `Reaction: ${r.data.reaction}`, r.data.severity, r.data.stop && `Until ${r.data.stop}`]
            .filter(Boolean).map((x) => <p key={x as string}>{x}</p>)}
          <Attached r={r} />
          <Body text={r.body} />
        </div>
      )}
      {r && (
        <DialogFooter className="flex-wrap">
          <Button variant="ghost" className="sm:mr-auto" disabled={busy}
            onClick={() => { if (window.confirm("Delete this record?")) void run(() => api(`/api/records/${r.id}`, { method: "DELETE" })) }}><Trash2Icon /> Delete</Button>
          {r.file_id != null && <Button variant="outline" onClick={() => openOriginal(r.file_id!, r.data.pages?.[0])}>Original</Button>}
          <Button variant="outline" onClick={() => setT({ title: r.title, date: r.date, doctor: r.doctor, place: r.place, body: r.body,
            value: r.data.value || "", unit: r.data.unit || "", range: r.data.range || "" })}><PencilIcon /> Change</Button>
          {(PICTURES.includes(r.file_kind || "") || r.files?.some((f) => PICTURES.includes(f.kind))) &&
            <Button variant="outline" onClick={() => { close(); ask(look(r.title, `record ${r.id}`)) }}>Look at the pictures</Button>}
          <Button onClick={() => { close(); ask(`Explain this from my health records in plain language, and what I should ask my doctor about it: ${(r.data.what || KIND[r.kind]).toLowerCase()} "${r.title}"${r.date ? ` of ${r.date}` : ""} (record ${r.id}).`) }}>
            <SparklesIcon /> Ask the AI</Button>
        </DialogFooter>
      )}
    </DialogContent>
  )
}
