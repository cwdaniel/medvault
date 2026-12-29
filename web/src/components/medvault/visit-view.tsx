"use client"

// Prepare for a visit: they describe what's going on in their own words, the local AI turns it into one
// page for the doctor, and they change, print or save it. What is typed is saved by itself.

import * as React from "react"
import dynamic from "next/dynamic"
import { ArrowLeftIcon, Loader2Icon, PersonStandingIcon, PlusIcon, PrinterIcon, SparklesIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { api, post } from "@/lib/api"
import { usePeople } from "./people"
import { useMV } from "./store"
import { DoctorField, useDoctors } from "./doctor-field"
import { linesOf, QuestionList, Suggest, useSaving, withMore, type Change, type Page, type Texts } from "./visit-notes"

// with three.js, so only once somebody opens it
const Conversation = dynamic(() => import("./conversation").then((m) => m.Conversation), { ssr: false })

type Row = Pick<Page, "id" | "doctor" | "visit_date" | "concern" | "story"> & { first: string; questions: number; asked: number }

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
  const today = new Date().toLocaleDateString("en-CA")
  const add = async () => {
    setBusy(true)
    try { open((await post<Page>("/api/visits", {})).id) } catch (e) { toast.error((e as Error).message); setBusy(false) }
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
      {[["Coming up", rows?.filter((v) => v.visit_date >= today).sort((a, b) => a.visit_date.localeCompare(b.visit_date))], ["Others", rows?.filter((v) => v.visit_date < today)] ].map(([title, some]) => !!some?.length && (
        <React.Fragment key={title as string}>
          {rows!.some((v) => v.visit_date >= today) && <h3 className="text-sm font-semibold text-muted-foreground">{title as string}</h3>}
          {(some as Row[]).map((v) => (
            <button key={v.id} onClick={() => open(v.id)} className="grid gap-1 rounded-lg border bg-card p-3 text-left hover:bg-accent">
              <span className="line-clamp-2 font-medium">{v.concern || v.story || v.first || "Not written yet"}</span>
              <span className="text-xs text-muted-foreground">{[v.visit_date || "No date yet", v.doctor, v.questions > 0 && `${v.questions} question${v.questions === 1 ? "" : "s"}${v.asked ? `, ${v.asked} asked` : ""}`].filter(Boolean).join(" · ")}</span>
            </button>
          ))}
        </React.Fragment>
      ))}
      {rows && !rows.length && <p className="text-sm text-muted-foreground">No visits yet.</p>}
    </>
  )
}

function VisitEditor({ id, back }: { id: number; back: () => void }) {
  const { dialog, setDialog } = useMV()
  const [talking, setTalking] = React.useState(false)
  const [v, setV] = React.useState<Page | null>(null)
  const [busy, setBusy] = React.useState(false)
  const [answers, setAnswers] = React.useState<Record<string, string>>({})
  const doctors = useDoctors()
  const url = `/api/visits/${id}`

  const { later, now: save, forget } = useSaving((texts) => post(url, texts, "PUT"))
  const set = (texts: Change) => { setV((o) => o && { ...o, ...texts }); later(texts) }

  // again when the Health info window or the one with the body closes, for what was changed there
  const elsewhere = dialog === "profile" || talking
  React.useEffect(() => {
    if (elsewhere) return
    let alive = true
    api<Page>(url).then((r) => alive && setV((o) => (o ? { ...o, health: r.health, pains: r.pains } : r)))
      .catch((e) => { if (alive) { toast.error((e as Error).message); back() } })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, elsewhere])

  if (!v) return <Loader2Icon className="m-auto animate-spin text-muted-foreground" />

  const write = async () => {
    const told = v.missing.split("\n").filter((q) => answers[q]?.trim()).map((q) => `${q} ${answers[q].trim()}`)
    if (told.length) set({ story: [v.story.trim(), ...told].join("\n") })
    setBusy(true)
    try { await save(); setV(await post<Page>(`${url}/write`, {})); setAnswers({}) }
    catch (e) { toast.error((e as Error).message) }
    finally { setBusy(false) }
  }
  const print = async () => {
    const tab = window.open("", "_blank")     // now, or the browser takes it for a pop-up
    try { await save(); if (tab) tab.location.href = `${url}/pdf` }
    catch (e) { tab?.close(); toast.error((e as Error).message) }
  }
  const remove = async () => {
    if (!window.confirm("Delete this page, with its questions and answers?")) return
    forget()
    try { await api(url, { method: "DELETE" }); back() } catch (e) { toast.error((e as Error).message) }
  }
  const written = PAGE.some(({ k }) => v[k].trim())
  const again = PAGE.some(({ k }) => k !== "questions" && v[k].trim())      // questions are also there before the AI has written anything
  const hurts = v.with_pains && v.pains.length > 0
  const missing = v.missing.split("\n").filter(Boolean)

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="sm" onClick={back}><ArrowLeftIcon /> All visits</Button>
        <Button variant="ghost" size="sm" className="ml-auto" onClick={remove}><Trash2Icon /> Delete</Button>
        {(written || hurts) && <Button size="sm" onClick={print}><PrinterIcon /> Print or save as PDF</Button>}
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor="mv-visit-doctor">Doctor</Label>
          <DoctorField id="mv-visit-doctor" value={v.doctor} onChange={(doctor) => set({ doctor })} doctors={doctors} />
        </div>
        <div className="grid content-start gap-1.5">
          <Label htmlFor="mv-visit-date">Date</Label>
          <Input id="mv-visit-date" type="date" disabled={v.record_id != null && !!v.visit_date} title={v.record_id != null ? "From the visit in Health records" : undefined} value={v.visit_date} onChange={(e) => set({ visit_date: e.target.value })} />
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

      <section className="grid gap-2 rounded-lg border p-3 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          {v.pains.length > 0
            ? <label className="flex min-w-48 flex-1 items-center gap-2 font-medium"><Checkbox checked={v.with_pains} onCheckedChange={(on) => set({ with_pains: on === true })} /> Put where it hurts on the page</label>
            : <span className="min-w-48 flex-1 text-muted-foreground">Show it on a body, put it in words, and collect your questions, all in one window.</span>}
          <Button size="sm" disabled={busy} onClick={() => setTalking(true)}><PersonStandingIcon /> {v.pains.length ? "Open the body and questions" : "Show where it hurts"}</Button>
        </div>
        {hurts && <ol className="list-inside list-decimal text-muted-foreground">{v.pains.map((p) => <li key={p.id}>{p.text}</li>)}</ol>}
      </section>

      {talking && <Conversation page={v} set={set} doctor={v.doctor} close={() => setTalking(false)} write={write} writeLabel={again ? "Write the page again" : "Write the page"} />}

      <Suggest doctor={v.doctor} doctors={doctors} add={(some) => set({ questions: withMore(v.questions, some) })} />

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
        <Button onClick={write} disabled={busy || (!v.story.trim() && !v.questions.trim() && !hurts)} variant={again ? "outline" : "default"}>
          {busy ? <Loader2Icon className="animate-spin" /> : <SparklesIcon />}
          {busy ? "Writing the page…" : again ? "Write the page again" : "Write the page"}
        </Button>
        {again && !busy && <span className="text-xs text-muted-foreground">This replaces your changes to the page below.</span>}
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

      {(linesOf(v.questions).length > 0 || Object.keys(v.answers).length > 0) && (
        <section className="grid gap-3 rounded-lg border bg-card p-4">
          <h3 className="font-semibold">At the visit</h3>
          <QuestionList page={v} set={set} />
        </section>
      )}
    </>
  )
}
