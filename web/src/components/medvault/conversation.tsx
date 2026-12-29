"use client"

// Getting ready to talk to the doctor, in one window over the page of a visit: show where it hurts, say it in your own words, and collect
// what to ask. All of it is part of that page (medvault/visits.py), so at the visit the same window shows the body next to the questions.

import * as React from "react"
import { ArrowRightIcon, ClipboardListIcon, Loader2Icon, PlusIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import type { Pain } from "@/lib/pains-api"
import type { BodyEngine } from "./body/engine"
import { Marks, Stage, usePains } from "./body-view"
import { linesOf, QuestionList, withMore, type Change, type Page } from "./visit-notes"
import { Questions } from "./visit-questions"

const OFTEN: Record<string, string> = { Constant: "It's there all the time.", "Comes and goes": "It comes and goes.", "Only with movement": "It only hurts when moving." }
const list = (some: string[]) => (some.length < 2 ? some.join("") : `${some.slice(0, -1).join(", ")} and ${some.at(-1)}`)
const date = (day: string) => new Date(`${day}T12:00`).toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" })

/** a mark the way one would say it */
function spoken(p: Pain) {
  const before = Object.entries(p.levels).sort(([a], [b]) => a.localeCompare(b)).filter(([, n]) => n !== p.level).at(-1)
  return [`${p.name}: ${p.level ? `it's a ${p.level} out of 10` : "it doesn't hurt right now"}${p.types.length ? ` and feels ${list(p.types.map((t) => t.toLowerCase()))}` : ""}.`,
    before && `It was a ${before[1]} on ${date(before[0])}.`, OFTEN[p.often], p.since && `It started around ${date(p.since)}.`, p.note.replace(/\s+/g, " ").trim()].filter(Boolean).join(" ")
}
const STARTS = ["It gets in the way of ", "Already tried: ", "What worries me most: ", "What I hope to get from this visit: "]
const ASK = ["what could it come from?", "do I need a test or a scan?", "what can I do for it at home?", "what should I avoid?", "how long until it should get better?", "when should I call right away?"]

type Step = "show" | "say" | "ask"

export function Conversation({ page, set, doctor, close, write, writeLabel }: {
  page: Pick<Page, "story" | "questions" | "answers">; set: (c: Change) => void; doctor: string
  /** the window is to go; what was marked is saved */
  close: () => void; write: () => void; writeLabel: string
}) {
  const body = usePains()
  const engine = React.useRef<BodyEngine | null>(null)
  const words = React.useRef<HTMLTextAreaElement>(null)
  const [step, setStep] = React.useState<Step>("show")
  const [about, setAbout] = React.useState<number | null>(null)
  const leave = async (then?: () => void) => {
    try { await body.save() } catch (e) { toast.error(`Not saved: ${(e as Error).message}`); return }
    close()
    then?.()
  }
  const more = (text: string) => set({ story: [page.story.trimEnd(), text].filter(Boolean).join("\n").slice(0, 10000) })
  const start = (text: string) => {
    more(text)
    setTimeout(() => { const el = words.current; el?.focus(); el?.setSelectionRange(el.value.length, el.value.length) })
  }
  const said = body.now.map(spoken).filter((x) => !page.story.includes(x))
  const asked = linesOf(page.questions), mark = body.now.find((p) => p.id === (about ?? body.sel)) ?? body.now[0]
  const starters = mark ? ASK.map((q) => `${mark.name}: ${q}`).filter((q) => !asked.includes(q)) : []
  const next = (to: Step, label: string) => <Button className="justify-self-start" onClick={() => setStep(to)}>{label} <ArrowRightIcon /></Button>

  return (
    <Dialog open onOpenChange={(open) => { if (!open) void leave() }}>
      <DialogContent className="flex h-[96dvh] max-w-[calc(100%-1rem)] flex-col gap-0 overflow-hidden p-0 sm:max-w-[min(97vw,1500px)]">
        <DialogHeader className="border-b p-3 pr-12">
          <DialogTitle>{doctor.trim() ? `Talking to ${doctor.trim()}` : "Talking to the doctor"}</DialogTitle>
          <DialogDescription>Show where it hurts, put it in your own words, and collect what to ask. It all goes on the page for this visit.</DialogDescription>
        </DialogHeader>
        {!body.ready ? <Loader2Icon className="m-auto animate-spin text-muted-foreground" /> : (
          <div className="grid min-h-0 flex-1 grid-rows-[auto_auto] overflow-auto lg:grid-cols-[minmax(0,1fr)_minmax(360px,460px)] lg:grid-rows-1 lg:overflow-hidden">
            <Stage body={body} engineRef={engine} className="h-[48dvh] min-h-72" />
            <Tabs value={step} onValueChange={(s) => setStep(s as Step)} className="min-h-0 gap-4 p-4 lg:overflow-auto">
              <TabsList className="w-full shrink-0">
                <TabsTrigger value="show">1. Show{body.now.length > 0 && ` (${body.now.length})`}</TabsTrigger>
                <TabsTrigger value="say">2. Say</TabsTrigger>
                <TabsTrigger value="ask">3. Ask{asked.length > 0 && ` (${asked.length})`}</TabsTrigger>
              </TabsList>

              <TabsContent value="show" className="grid content-start gap-4">
                <p className="text-muted-foreground">Tap the spot on the body to mark it. Drag to turn it, pinch or scroll to zoom.</p>
                <Marks body={body} engineRef={engine} />
                {next("say", "Put it in words")}
              </TabsContent>

              <TabsContent value="say" className="grid content-start gap-4">
                {said.length > 0 && (
                  <section className="grid gap-2 rounded-lg border bg-card p-3">
                    <h3 className="font-semibold">From what you marked</h3>
                    {said.map((x) => <p key={x} className="break-words">{x}</p>)}
                    <Button size="sm" variant="outline" className="justify-self-start" onClick={() => more(said.join("\n"))}><PlusIcon /> Start with this</Button>
                  </section>
                )}
                <div className="grid gap-1.5">
                  <Label htmlFor="mv-talk-story">In your own words</Label>
                  <Textarea ref={words} id="mv-talk-story" rows={8} className="min-h-40" maxLength={10000} value={page.story} onChange={(e) => set({ story: e.target.value })}
                    placeholder="What's wrong, since when, what you've tried, and what worries you." />
                </div>
                <div className="grid gap-1.5">
                  <p className="text-xs text-muted-foreground">Doctors often want to know:</p>
                  <div className="flex flex-wrap gap-1.5">
                    {STARTS.filter((x) => !page.story.includes(x.trim())).map((x) => <Button key={x} size="sm" variant="outline" className="rounded-full" onClick={() => start(x)}>{x.replace(/:? $/, "")}</Button>)}
                  </div>
                </div>
                {next("ask", "What to ask")}
              </TabsContent>

              <TabsContent value="ask" className="grid content-start gap-4">
                {mark && (
                  <section className="grid gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="font-semibold">Ask about</h3>
                      {body.now.length > 1 ? (
                        <select aria-label="Which mark" className="h-8 min-w-0 rounded-lg border border-input bg-background px-2 text-sm" value={mark.id} onChange={(e) => { setAbout(Number(e.target.value)); body.setSel(Number(e.target.value)) }}>
                          {body.now.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                        </select>
                      ) : <span>{mark.name}</span>}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {starters.map((q) => {
                        const short = q.slice(mark.name.length + 2)
                        return <Button key={q} size="sm" variant="outline" className="h-auto rounded-full py-1 text-left whitespace-normal" onClick={() => set({ questions: withMore(page.questions, [q]) })}><PlusIcon /> {short[0].toUpperCase() + short.slice(1)}</Button>
                      })}
                    </div>
                  </section>
                )}
                <section className="grid gap-2">
                  <h3 className="font-semibold">Your list</h3>
                  <QuestionList page={page} set={set} change />
                </section>
                {mark && (
                  <section className="grid gap-2 rounded-lg border border-dashed p-3">
                    <h3 className="font-semibold">From your records</h3>
                    <p className="text-xs text-muted-foreground">The AI reads what you marked and the visits, notes and reports that mention it.</p>
                    <Questions url="/api/records/questions" body={{ pains: true }} about="Where it hurts" before={body.save}
                      take={(some) => { set({ questions: withMore(page.questions, some.map((q) => q.question)) }); toast.success(some.length === 1 ? "Added the question" : `Added ${some.length} questions`) }} />
                  </section>
                )}
                <Button className="justify-self-start" disabled={!body.now.length && !page.story.trim() && !asked.length} onClick={() => leave(write)}><ClipboardListIcon /> {writeLabel}</Button>
              </TabsContent>
              <p className="text-xs text-muted-foreground">Saved as you go. In an emergency, such as chest pain, trouble breathing or sudden weakness, call your emergency number.</p>
            </Tabs>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
