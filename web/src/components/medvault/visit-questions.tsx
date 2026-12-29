"use client"

// Questions for the doctor that the local AI finds in one visit, or in some test results (medvault/records/questions.py),
// sorted by how soon each needs an answer. The ones that are kept go into a page for the next visit.

import * as React from "react"
import { Loader2Icon, SparklesIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { post } from "@/lib/api"
import type { HealthRecord, Question } from "@/lib/records-api"
import { isUpcoming, RecordsCtx, whenOf } from "./records-parts"
import { useMV } from "./store"

const WHEN: [Question["when"], string, string][] = [
  ["soon", "Don't wait for the next visit", "Call the office about these."],
  ["visit", "For the next visit", ""],
  ["message", "A message is enough", "Send these to the office, for example in MyChart."],
]

/** What goes into the visit prep, so that the AI can write the page from it. */
export const asStory = (about: string, some: Question[]) => [`${about}. I want to ask:`, ...some.map((q) => `- ${q.question}${q.why ? ` (${q.why})` : ""}`)].join("\n")

export function Questions({ url, body, kept, about, doctor = "", see, take, done, before }: {
  /** what to ask the server for them */
  url: string; body?: unknown
  /** those from the last time */
  kept?: { day: string; list: Question[] }
  /** "My visit on 2026-01-05 (Office Visit)" */
  about: string; doctor?: string
  see?: (record: number) => { label: string; open: () => void } | null
  /** instead of a new visit prep */
  take?: (some: Question[]) => void
  done?: () => void
  /** first, such as saving what they are about */
  before?: () => Promise<unknown>
}) {
  const { openVisits } = useMV()
  const ids = React.useId()
  const shared = React.useContext(RecordsCtx)
  const coming = take ? [] : (shared?.all.records || []).filter(isUpcoming).sort((a, b) => a.date.localeCompare(b.date))
  const [to, setTo] = React.useState<string>()       // the visit they are for; "" is a page of its own
  const goal = coming.find((r) => String(r.id) === (to ?? String((coming.find((x) => doctor && x.doctor === doctor) || coming[0])?.id)))
  const [got, setGot] = React.useState(kept)
  const [off, setOff] = React.useState<number[]>([])
  const [busy, setBusy] = React.useState<"" | "ask" | "put">("")
  const run = async (what: "ask" | "put", act: () => Promise<unknown>) => {
    setBusy(what)
    try { await act() } catch (e) { toast.error((e as Error).message) } finally { setBusy("") }
  }
  const ask = () => run("ask", async () => { await before?.(); setGot(await post<NonNullable<typeof kept>>(url, body || {})); setOff([]); done?.() })
  const list = got?.list || [], some = list.filter((_, i) => !off.includes(i))
  const put = () => take ? take(some) : run("put", async () => {
    if (goal) {
      const page = await post<{ id: number; questions: string }>(`/api/visits/for/${goal.id}`, {})
      const all = [...new Set([...page.questions.split("\n"), ...some.map((q) => q.question)])].filter(Boolean)
      await post(`/api/visits/${page.id}`, { questions: all.join("\n").slice(0, 5000) }, "PUT")
      toast.success(`Added to your visit on ${whenOf(goal)}`)
      shared!.open({ id: goal.id })
      return
    }
    const v = await post<{ id: number }>("/api/visits", { doctor, story: asStory(about, some).slice(0, 10000), questions: some.map((q) => q.question).join("\n").slice(0, 5000) })
    openVisits(v.id)
  })
  return (
    <div className="grid gap-3 text-sm">
      {got && !list.length && <p className="text-muted-foreground">The AI found nothing to ask here.</p>}
      {WHEN.map(([when, title, hint]) => list.some((q) => q.when === when) && (
        <section key={when} className="grid gap-2">
          <h4 className="font-semibold">{title}{hint && <span className="ml-2 font-normal text-muted-foreground">{hint}</span>}</h4>
          {list.map((q, i) => {
            const from = q.when === when && q.record != null && see?.(q.record)
            return q.when === when && (
              <div key={i} className="flex gap-2.5">
                <Checkbox id={`${ids}-${i}`} className="mt-0.5" checked={!off.includes(i)} onCheckedChange={(on) => setOff((o) => (on ? o.filter((x) => x !== i) : [...o, i]))} />
                <div className="grid min-w-0 gap-0.5">
                  <label htmlFor={`${ids}-${i}`} className="break-words">{q.question}</label>
                  <p className="text-xs text-muted-foreground">{q.why} {from && <button type="button" onClick={from.open} className="underline underline-offset-2 hover:text-foreground">{from.label}</button>}</p>
                </div>
              </div>
            )
          })}
        </section>
      ))}
      {list.length > 0 && coming.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor={`${ids}-to`}>Ask them at</label>
          <select id={`${ids}-to`} value={goal?.id ?? ""} onChange={(e) => setTo(e.target.value)} className="h-8 max-w-full min-w-0 rounded-lg border border-input bg-background px-2 text-sm">
            {coming.map((r) => <option key={r.id} value={r.id}>{[whenOf(r), r.doctor || r.title].join(", ")}</option>)}
            <option value="">Another visit</option>
          </select>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {list.length > 0 && <Button size="sm" disabled={!some.length || !!busy} onClick={put}>{take ? "Add these" : goal ? "Add to that visit" : "Prepare a visit with these"}</Button>}
        <Button size="sm" variant={list.length ? "ghost" : "default"} disabled={!!busy} onClick={ask}>
          {busy === "ask" ? <Loader2Icon className="animate-spin" /> : <SparklesIcon />} {busy === "ask" ? "The AI is reading, this can take a minute or more" : got ? "Ask again" : "Find questions to ask"}
        </Button>
        {got?.day && <span className="text-xs text-muted-foreground">From {got.day}</span>}
      </div>
      {list.length > 0 && <p className="text-xs text-muted-foreground">Written and sorted by AI, which can be wrong or miss something. If you feel unwell or something worries you, call now, whatever it says here.</p>}
    </div>
  )
}

/** "My visit on 2026-01-05 with Ann Lee, MD (Office Visit: Headache)" */
export const aboutVisit = (v: HealthRecord) =>
  `My visit on ${v.date || "an unknown date"}${v.doctor ? ` with ${v.doctor}` : ""} (${v.title}${v.data.about?.length ? `: ${v.data.about.join(", ")}` : ""})`
