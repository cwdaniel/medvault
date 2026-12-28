"use client"

// Prepare for a visit: they describe what's going on in their own words, the local AI turns it into one
// page for the doctor, and they change, print or save it. What is typed is saved by itself.

import * as React from "react"
import { ArrowLeftIcon, Loader2Icon, PlusIcon, PrinterIcon, SparklesIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { api, post } from "@/lib/api"
import type { HealthRecord, Question, Records } from "@/lib/records-api"
import { usePeople } from "./people"
import { useMV } from "./store"
import { aboutVisit, asStory, Questions } from "./visit-questions"

type Texts = Record<"doctor" | "visit_date" | "story" | "concern" | "details" | "tried" | "also" | "questions" | "hoping" | "missing", string>
type Visit = Texts & { id: number; health: { label: string; value: string }[] }
type Row = Pick<Visit, "id" | "doctor" | "visit_date" | "concern" | "story">

const PAGE: { k: keyof Texts; label: string; hint?: string }[] = [
  { k: "concern", label: "Main concern" },
  { k: "details", label: "Details", hint: "One per line" },
  { k: "tried", label: "Already tried", hint: "One per line" },
  { k: "also", label: "Also to discuss", hint: "One per line" },
  { k: "questions", label: "Questions", hint: "One per line, most important first" },
  { k: "hoping", label: "Hoping to get from this visit" },
]

export function VisitView() {
  const { view, openVisits } = useMV()
  const id = view.kind === "visits" ? view.visitId : undefined
  return (
    <div className="h-full overflow-auto">
      <div className="mx-auto flex max-w-3xl flex-col gap-5 p-4 lg:p-6">
        {id == null ? <VisitList open={openVisits} /> : <VisitEditor key={id} id={id} back={() => openVisits()} />}
      </div>
    </div>
  )
}

function VisitList({ open }: { open: (id: number) => void }) {
  const { person } = usePeople()
  const [rows, setRows] = React.useState<Row[] | null>(null)
  const [busy, setBusy] = React.useState(false)
  React.useEffect(() => { api<Row[]>("/api/visits").then(setRows).catch((e) => toast.error((e as Error).message)) }, [])
  const add = async () => {
    setBusy(true)
    try { open((await post<Visit>("/api/visits", {})).id) } catch (e) { toast.error((e as Error).message); setBusy(false) }
  }
  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-xl font-semibold">Prepare for a visit</h2>
          <p className="text-sm text-muted-foreground">
            Describe what&apos;s going on with {person.name} in your own words. The AI turns it into one page the doctor can read quickly.
          </p>
        </div>
        <Button onClick={add} disabled={busy}><PlusIcon /> New visit</Button>
      </div>
      {rows?.map((v) => (
        <button key={v.id} onClick={() => open(v.id)} className="grid gap-1 rounded-lg border bg-card p-3 text-left hover:bg-accent">
          <span className="line-clamp-2 font-medium">{v.concern || v.story || "Not written yet"}</span>
          <span className="text-xs text-muted-foreground">{[v.visit_date || "No date yet", v.doctor].filter(Boolean).join(" · ")}</span>
        </button>
      ))}
      {rows && !rows.length && <p className="text-sm text-muted-foreground">No visits yet.</p>}
    </>
  )
}

/** What the AI finds to ask about a visit that was: the ones that are kept go into this page. */
function FromEarlier({ doctor, add }: { doctor: string; add: (about: string, some: Question[]) => void }) {
  const [all, setAll] = React.useState<HealthRecord[] | null>(null)
  const [busy, setBusy] = React.useState(false)
  const [id, setId] = React.useState("")
  const load = async () => {
    setBusy(true)
    try { setAll((await api<Records>("/api/records")).records.filter((r) => r.kind === "visit").sort((a, b) => b.date.localeCompare(a.date))) }
    catch (e) { toast.error((e as Error).message) } finally { setBusy(false) }
  }
  if (!all) return <Button variant="outline" className="justify-self-start" onClick={load} disabled={busy}>{busy && <Loader2Icon className="animate-spin" />} Add questions from an earlier visit</Button>
  if (!all.length) return <p className="text-sm text-muted-foreground">There are no visits in Health records yet.</p>
  const v = all.find((r) => String(r.id) === id)
  const theirs = all.filter((r) => doctor.trim() && r.doctor.toLowerCase().includes(doctor.trim().toLowerCase()))
  const option = (r: HealthRecord) => <option key={r.id} value={r.id}>{[r.date || "No date", r.title, r.doctor].filter(Boolean).join(", ")}</option>
  return (
    <section className="grid gap-3 rounded-lg border bg-card p-3">
      <div className="grid gap-1.5">
        <Label htmlFor="mv-visit-earlier">Questions from an earlier visit</Label>
        <select id="mv-visit-earlier" value={id} onChange={(e) => setId(e.target.value)} className="h-8 w-full min-w-0 rounded-lg border border-input bg-background px-2 text-sm">
          <option value="">Pick the visit</option>
          {theirs.length > 0 && <optgroup label={`With ${doctor.trim()}`}>{theirs.map(option)}</optgroup>}
          <optgroup label={theirs.length ? "Others" : "All visits"}>{all.filter((r) => !theirs.includes(r)).map(option)}</optgroup>
        </select>
      </div>
      {v && <Questions key={v.id} url={`/api/records/${v.id}/questions`} kept={v.data.questions} about={aboutVisit(v)} take={(some) => { add(aboutVisit(v), some); setId("") }} />}
    </section>
  )
}

function VisitEditor({ id, back }: { id: number; back: () => void }) {
  const { dialog, setDialog } = useMV()
  const [v, setV] = React.useState<Visit | null>(null)
  const [busy, setBusy] = React.useState(false)
  const [answers, setAnswers] = React.useState<Record<string, string>>({})
  const url = `/api/visits/${id}`

  // what was typed and isn't saved yet; saves go one after the other, so an older one never wins
  const waiting = React.useRef<Partial<Texts>>({})
  const timer = React.useRef<ReturnType<typeof setTimeout>>(undefined)
  const saving = React.useRef<Promise<unknown>>(Promise.resolve())
  const save = React.useCallback(() => {
    clearTimeout(timer.current)
    const texts = waiting.current
    waiting.current = {}
    if (Object.keys(texts).length) {
      saving.current = saving.current.catch(() => {}).then(() => post(url, texts, "PUT")).catch((e) => {
        waiting.current = { ...texts, ...waiting.current }
        throw e
      })
    }
    return saving.current
  }, [url])
  const saveNow = React.useCallback(() => { save().catch((e) => toast.error(`Not saved: ${(e as Error).message}`)) }, [save])
  const set = (texts: Partial<Texts>) => {
    setV((o) => o && { ...o, ...texts })
    waiting.current = { ...waiting.current, ...texts }
    clearTimeout(timer.current)
    timer.current = setTimeout(saveNow, 800)
  }
  React.useEffect(() => saveNow, [saveNow])     // leaving the page saves the rest

  // again when the Health info window closes, for what was changed there
  const inHealth = dialog === "profile"
  React.useEffect(() => {
    if (inHealth) return
    let alive = true
    api<Visit>(url).then((r) => alive && setV((o) => (o ? { ...o, health: r.health } : r)))
      .catch((e) => { if (alive) { toast.error((e as Error).message); back() } })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, inHealth])

  if (!v) return <Loader2Icon className="m-auto animate-spin text-muted-foreground" />

  const write = async () => {
    const told = v.missing.split("\n").filter((q) => answers[q]?.trim()).map((q) => `${q} ${answers[q].trim()}`)
    if (told.length) set({ story: [v.story.trim(), ...told].join("\n") })
    setBusy(true)
    try { await save(); setV(await post<Visit>(`${url}/write`, {})); setAnswers({}) }
    catch (e) { toast.error((e as Error).message) }
    finally { setBusy(false) }
  }
  const print = async () => {
    const tab = window.open("", "_blank")     // now, or the browser takes it for a pop-up
    try { await save(); if (tab) tab.location.href = `${url}/pdf` }
    catch (e) { tab?.close(); toast.error((e as Error).message) }
  }
  const remove = async () => {
    if (!window.confirm("Delete this visit?")) return
    waiting.current = {}
    clearTimeout(timer.current)
    try { await api(url, { method: "DELETE" }); back() } catch (e) { toast.error((e as Error).message) }
  }
  const written = PAGE.some(({ k }) => v[k].trim())
  const missing = v.missing.split("\n").filter(Boolean)

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="sm" onClick={back}><ArrowLeftIcon /> All visits</Button>
        <Button variant="ghost" size="sm" className="ml-auto" onClick={remove}><Trash2Icon /> Delete</Button>
        {written && <Button size="sm" onClick={print}><PrinterIcon /> Print or save as PDF</Button>}
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor="mv-visit-doctor">Doctor</Label>
          <Input id="mv-visit-doctor" value={v.doctor} maxLength={200} placeholder="Optional" onChange={(e) => set({ doctor: e.target.value })} />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="mv-visit-date">Date</Label>
          <Input id="mv-visit-date" type="date" value={v.visit_date} onChange={(e) => set({ visit_date: e.target.value })} />
        </div>
      </div>

      <div className="grid gap-1.5">
        <Label htmlFor="mv-visit-story">What&apos;s going on?</Label>
        <Textarea id="mv-visit-story" rows={7} className="min-h-40" maxLength={10000} value={v.story} disabled={busy}
          placeholder="Write it the way you'd say it: what's wrong, since when, what you've tried, what worries you, what you want to ask."
          onChange={(e) => set({ story: e.target.value })} />
        <p className="text-xs text-muted-foreground">
          In an emergency, such as chest pain, trouble breathing or sudden weakness, don&apos;t wait for the visit. Call your emergency number.
        </p>
      </div>

      <FromEarlier doctor={v.doctor} add={(about, some) => {
        set({ story: [v.story.trim(), asStory(about, some)].filter(Boolean).join("\n\n").slice(0, 10000),
          questions: [v.questions.trim(), ...some.map((q) => q.question)].filter(Boolean).join("\n").slice(0, 5000) })
        toast.success(some.length === 1 ? "Added the question" : `Added ${some.length} questions`)
      }} />

      {missing.length > 0 && (
        <section className="grid gap-3 rounded-lg border border-dashed p-3">
          <div>
            <h3 className="text-sm font-semibold">The doctor will probably ask</h3>
            <p className="text-xs text-muted-foreground">Answer what you can, then write the page again. These questions aren&apos;t printed.</p>
          </div>
          {missing.map((q, i) => (
            <div key={q} className="grid gap-1">
              <Label htmlFor={`mv-visit-q${i}`} className="font-normal">{q}</Label>
              <Input id={`mv-visit-q${i}`} value={answers[q] || ""} maxLength={500} disabled={busy}
                onChange={(e) => setAnswers((o) => ({ ...o, [q]: e.target.value }))} />
            </div>
          ))}
        </section>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={write} disabled={busy || !v.story.trim()} variant={written ? "outline" : "default"}>
          {busy ? <Loader2Icon className="animate-spin" /> : <SparklesIcon />}
          {busy ? "Writing the page…" : written ? "Write the page again" : "Write the page"}
        </Button>
        {written && !busy && <span className="text-xs text-muted-foreground">This replaces your changes to the page below.</span>}
      </div>

      {written && (
        <section className="grid gap-4 rounded-lg border bg-card p-4">
          <div>
            <h3 className="font-semibold">For the doctor</h3>
            <p className="text-xs text-muted-foreground">Written by AI from your words. Check it and change anything that isn&apos;t right.</p>
          </div>
          {PAGE.map(({ k, label, hint }) => (
            <div key={k} className="grid gap-1.5">
              <Label htmlFor={`mv-visit-${k}`}>{label}{hint && <span className="font-normal text-muted-foreground">{hint}</span>}</Label>
              <Textarea id={`mv-visit-${k}`} rows={1} className="min-h-9" maxLength={5000} value={v[k]} disabled={busy}
                onChange={(e) => set({ [k]: e.target.value })} />
            </div>
          ))}
          <div className="grid gap-1.5">
            <div className="flex items-center gap-2 text-sm font-medium">
              Health info <Button size="xs" variant="outline" onClick={() => setDialog("profile")}>Change</Button>
            </div>
            <dl className="grid gap-1 text-sm">
              {v.health.map((h) => (
                <div key={h.label} className="flex gap-2">
                  <dt className="w-28 shrink-0 text-muted-foreground">{h.label}</dt>
                  <dd className="whitespace-pre-wrap">{h.value || <span className="text-flag">Not filled in</span>}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>
      )}
    </>
  )
}
