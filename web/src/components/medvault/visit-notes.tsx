"use client"

// What somebody wants to bring up at a visit, and what came of it: notes, questions, and the answers. It is the same page that
// "Prepare for a visit" shows (medvault/visits.py), here next to the visit in the health records.

import * as React from "react"
import dynamic from "next/dynamic"
import { ClipboardListIcon, Loader2Icon, PersonStandingIcon, PlusIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { api, post } from "@/lib/api"
import type { Pain } from "@/lib/pains-api"
import type { HealthRecord, Question, Records } from "@/lib/records-api"
import { useDoctors, type Doctors } from "./doctor-field"
import { useMV } from "./store"
import { aboutVisit, Questions } from "./visit-questions"

// with three.js, so only once somebody opens it
const Conversation = dynamic(() => import("./conversation").then((m) => m.Conversation), { ssr: false })

export type Texts = Record<"doctor" | "visit_date" | "story" | "concern" | "details" | "tried" | "also" | "questions" | "hoping" | "missing", string>
/** answers: of the questions that were asked, what the doctor said */
export type Page = Texts & { id: number; record_id: number | null; answers: Record<string, string>; health: { label: string; value: string }[]
  /** where it hurts now, and whether that is on the page */
  pains: Pain[]; with_pains: boolean }
export type Change = Partial<Texts & Pick<Page, "answers" | "with_pains">>

const notSaved = (e: unknown) => toast.error(`Not saved: ${(e as Error).message}`)
export const linesOf = (text: string) => text.split("\n").map((x) => x.trim()).filter(Boolean)
/** more questions at the end of the list, each only once */
export const withMore = (questions: string, more: string[]) => [...new Set([...linesOf(questions), ...more.map((q) => q.replace(/\s+/g, " ").trim())])].filter(Boolean).join("\n").slice(0, 5000)

/** Saves what is typed by itself: a moment later, one after the other, so that an older one never wins, and when the page is left. */
export function useSaving(send: (texts: Change) => Promise<unknown>) {
  const waiting = React.useRef<Change>({})
  const timer = React.useRef<ReturnType<typeof setTimeout>>(undefined)
  const saving = React.useRef<Promise<unknown>>(Promise.resolve())
  const sender = React.useRef(send)
  React.useEffect(() => { sender.current = send })
  const now = React.useCallback(() => {
    clearTimeout(timer.current)
    const texts = waiting.current
    waiting.current = {}
    if (Object.keys(texts).length) {
      saving.current = saving.current.catch(() => {}).then(() => sender.current(texts)).catch((e) => {
        waiting.current = { ...texts, ...waiting.current }
        throw e
      })
    }
    return saving.current
  }, [])
  const later = React.useCallback((texts: Change) => {
    waiting.current = { ...waiting.current, ...texts }
    clearTimeout(timer.current)
    timer.current = setTimeout(() => { now().catch(notSaved) }, 800)
  }, [now])
  const forget = React.useCallback(() => { waiting.current = {}; clearTimeout(timer.current) }, [])
  React.useEffect(() => () => { now().catch(notSaved) }, [now])
  return { later, now, forget }
}

/** The questions with a tick for those that were asked, and room for the answer. */
export function QuestionList({ page, set, change }: { page: Pick<Page, "questions" | "answers">; set: (c: Change) => void; /** also add and remove them here */ change?: boolean }) {
  const ids = React.useId()
  const [one, setOne] = React.useState("")
  const { answers } = page
  // an answer stays, also when its question was put in other words since
  const list = [...new Set([...linesOf(page.questions), ...Object.keys(answers)])]
  const without = (q: string) => Object.fromEntries(Object.entries(answers).filter(([k]) => k !== q))
  const add = () => { if (one.trim()) { set({ questions: withMore(page.questions, [one]) }); setOne("") } }
  const remove = (q: string) => {
    if (answers[q] && !window.confirm("Remove this question and its answer?")) return
    set({ questions: linesOf(page.questions).filter((x) => x !== q).join("\n"), answers: without(q) })
  }
  return (
    <div className="grid gap-3 text-sm">
      {list.map((q, i) => (
        <div key={q} className="flex gap-2.5">
          <Checkbox id={`${ids}-${i}`} className="mt-0.5" checked={q in answers} onCheckedChange={(on) => {
            if (!on && answers[q] && !window.confirm("Remove the answer?")) return
            set({ answers: on ? { ...answers, [q]: "" } : without(q) })
          }} />
          <div className="grid min-w-0 flex-1 gap-1.5">
            <label htmlFor={`${ids}-${i}`} className="break-words">{q}</label>
            {q in answers && <Textarea rows={1} className="min-h-9" maxLength={5000} value={answers[q]} placeholder="What did they say?" aria-label={`Answer to: ${q}`} onChange={(e) => set({ answers: { ...answers, [q]: e.target.value } })} />}
          </div>
          {change && <Button size="icon-sm" variant="ghost" aria-label={`Remove: ${q}`} title="Remove" onClick={() => remove(q)}><Trash2Icon /></Button>}
        </div>
      ))}
      {list.length > 0 && <p className="text-xs text-muted-foreground">Tick a question once you&apos;ve asked it, and write down the answer.</p>}
      {change && (
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); add() }}>
          <Input value={one} maxLength={500} onChange={(e) => setOne(e.target.value)} placeholder="Add a question" aria-label="Add a question" />
          <Button type="submit" variant="outline" disabled={!one.trim()}><PlusIcon /> Add</Button>
        </form>
      )}
    </div>
  )
}

/** Has the AI look for questions: in what there is from this doctor if they are in the records, or in one earlier visit. */
export function Suggest({ doctor, doctors, add }: { doctor: string; doctors: Doctors; add: (some: string[]) => void }) {
  const [shown, setShown] = React.useState(false)
  const [all, setAll] = React.useState<HealthRecord[] | null>(null)
  const [id, setId] = React.useState("")
  const [n, setN] = React.useState(0)
  const show = () => {
    setShown(true)
    const today = new Date().toLocaleDateString("en-CA")
    api<Records>("/api/records").then((r) => setAll(r.records.filter((x) => x.kind === "visit" && x.date <= today).sort((a, b) => b.date.localeCompare(a.date))))
      .catch((e) => { toast.error((e as Error).message); setAll([]) })
  }
  if (!shown) return <Button variant="outline" className="justify-self-start" onClick={show}>Let the AI find questions in my records</Button>
  if (!all || !doctors.all) return <Loader2Icon className="animate-spin text-muted-foreground" />
  const known = doctors.find(doctor), v = all.find((r) => String(r.id) === id)
  const theirs = known ? all.filter((r) => known.ids.includes(r.id)) : []
  const take = (some: Question[]) => { add(some.map((q) => q.question)); setId(""); setN(n + 1); toast.success(some.length === 1 ? "Added the question" : `Added ${some.length} questions`) }
  const option = (r: HealthRecord) => <option key={r.id} value={r.id}>{[r.date || "No date", r.title, r.doctor].filter(Boolean).join(", ")}</option>
  return (
    <section className="grid gap-4 rounded-lg border border-dashed p-3">
      {known && (known.last ? (
        <div className="grid gap-2">
          <h4 className="text-sm font-semibold">From your history with {known.name}</h4>
          <p className="text-xs text-muted-foreground">The AI reads the last visits with them, the notes and the results that belong to those.</p>
          <Questions key={`${known.key}-${n}`} url="/api/records/questions" body={{ doctor: known.name }} about={`My visits with ${known.name}`} take={take} />
        </div>
      ) : <p className="text-sm text-muted-foreground">There is nothing from {known.name} in your records yet.</p>)}
      {!known && doctor.trim() && <p className="text-sm text-muted-foreground">{doctor.trim()} isn&apos;t in your records, so there is no history to look through. Write your own questions, or pick an earlier visit with somebody else.</p>}
      {all.length > 0 && (
        <div className="grid gap-1.5">
          <Label htmlFor="mv-visit-earlier">From one earlier visit</Label>
          <select id="mv-visit-earlier" value={id} onChange={(e) => setId(e.target.value)} className="h-8 w-full min-w-0 rounded-lg border border-input bg-background px-2 text-sm">
            <option value="">Pick the visit</option>
            {theirs.length > 0 && <optgroup label={`With ${known!.name}`}>{theirs.map(option)}</optgroup>}
            <optgroup label={theirs.length ? "Others" : "All visits"}>{all.filter((r) => !theirs.includes(r)).map(option)}</optgroup>
          </select>
        </div>
      )}
      {v && <Questions key={v.id} url={`/api/records/${v.id}/questions`} kept={v.data.questions} about={aboutVisit(v)} take={take} />}
    </section>
  )
}

/** On the page of a visit. */
export function VisitNotes({ v, upcoming }: { v: HealthRecord; upcoming: boolean }) {
  const { openVisits } = useMV()
  const doctors = useDoctors()
  const [page, setPage] = React.useState<Pick<Page, "story" | "questions" | "answers"> | null>(null)
  const [shown, setShown] = React.useState(upcoming)
  const [talking, setTalking] = React.useState(false)
  const id = React.useRef<number | null>(null)
  const url = `/api/visits/for/${v.id}`
  React.useEffect(() => {
    let here = true
    api<{ page: Page | null }>(url).then(({ page: p }) => {
      if (!here) return
      id.current = p?.id ?? null
      setPage(p || { story: "", questions: "", answers: {} })
      if (p) setShown(true)
    }).catch((e) => toast.error((e as Error).message))
    return () => { here = false }
  }, [url])
  const there = async () => (id.current ??= (await post<Page>(url, {})).id)       // made with the first word
  const { later, now } = useSaving(async (texts) => { await post(`/api/visits/${await there()}`, texts, "PUT") })
  const set = (c: Change) => { setPage((o) => o && { ...o, ...c }); later(c) }
  const write = async () => { try { await now(); openVisits(await there()) } catch (e) { toast.error((e as Error).message) } }
  if (!shown) return <Button variant="outline" className="justify-self-start" onClick={() => setShown(true)}><PlusIcon /> Add my own notes or questions</Button>
  return (
    <section className="grid gap-4 rounded-lg border bg-card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="flex-1 font-semibold">{upcoming ? "For this visit" : "My notes and questions"}</h3>
        {upcoming && <Button size="sm" disabled={!page} onClick={() => setTalking(true)}><PersonStandingIcon /> Show where it hurts</Button>}
        <Button size="sm" variant="outline" disabled={!page} onClick={write}><ClipboardListIcon /> {upcoming ? "Make a page for the doctor" : "Open the page for the doctor"}</Button>
      </div>
      {talking && page && <Conversation page={page} set={set} doctor={v.doctor} close={() => setTalking(false)} write={write} writeLabel="Make a page for the doctor" />}
      {!page ? <Loader2Icon className="animate-spin text-muted-foreground" /> : (
        <>
          <div className="grid gap-1.5">
            <Label htmlFor="mv-notes">Notes</Label>
            <Textarea id="mv-notes" rows={3} maxLength={10000} value={page.story} onChange={(e) => set({ story: e.target.value })}
              placeholder={upcoming ? "What's going on, and what you don't want to forget. Add to it until the visit." : "What you want to remember about this visit."} />
          </div>
          <div className="grid gap-2">
            <h4 className="text-sm font-medium">Questions</h4>
            <QuestionList page={page} set={set} change />
          </div>
          {upcoming && <Suggest doctor={v.doctor} doctors={doctors} add={(some) => set({ questions: withMore(page.questions, some) })} />}
          <p className="text-xs text-muted-foreground">Saved as you type.{upcoming && " If something gets worse or worries you, don't wait for the visit. Call."}</p>
        </>
      )}
    </section>
  )
}
