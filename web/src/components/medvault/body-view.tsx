"use client"

// Where it hurts: tap the body, say what it is like. The marks are on the page for the doctor (visit-view.tsx) and the AI knows them.
// Without WebGL, and for the keyboard, an area can be picked from the list.

import * as React from "react"
import { ClipboardListIcon, Loader2Icon, MaximizeIcon, SparklesIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { api, post } from "@/lib/api"
import { OFTEN, strength, TYPES, type Figure, type Pain, type Pains, type Spot } from "@/lib/pains-api"
import { cn } from "@/lib/utils"
import { BodyEngine, type Zoom } from "./body/engine"
import { usePeople } from "./people"
import { useMV } from "./store"

type Changes = Partial<Pick<Pain, "level" | "types" | "since" | "often" | "note" | "region" | "figure" | "spot">>
const failed = (e: unknown) => toast.error((e as Error).message)
const day = (ago: number) => new Date(Date.now() - ago * 864e5).toLocaleDateString("en-CA")
const picker = "h-9 rounded-md border bg-background px-2 text-sm"

/** What is marked, and changing it. What is typed is saved a moment later, and when the page is left. */
export function usePains() {
  const [all, setAll] = React.useState<Pains | null>(null)
  const [figure, setFigure] = React.useState<Figure>("female")
  const [sel, setSel] = React.useState<number | null>(null)
  React.useEffect(() => { api<Pains>("/api/pains").then((r) => { setFigure(r.figure); setAll(r) }).catch(failed) }, [])
  const waiting = React.useRef(new Map<number, Changes>())
  const timer = React.useRef<ReturnType<typeof setTimeout>>(undefined)
  const save = React.useCallback(async () => {
    clearTimeout(timer.current)
    const some = [...waiting.current]
    waiting.current.clear()
    for (const [id, c] of some) {
      const p = await post<Pain>(`/api/pains/${id}`, c, "PUT")
      setAll((o) => o && { ...o, pains: o.pains.map((x) => (x.id === id ? { ...p, ...waiting.current.get(id) } : x)) })
    }
  }, [])
  React.useEffect(() => () => { save().catch(failed) }, [save])
  const now = React.useMemo(() => all?.pains.filter((p) => !p.ended) ?? [], [all])
  const put = (p: Pain) => setAll((o) => o && { ...o, pains: o.pains.some((x) => x.id === p.id) ? o.pains.map((x) => (x.id === p.id ? p : x)) : [...o.pains, p] })
  return {
    ready: !!all, figure, setFigure, sel, setSel, save, now, gone: all?.pains.filter((p) => p.ended) ?? [], names: all?.areas[figure] ?? {},
    change: (id: number, c: Changes) => {
      setAll((o) => o && { ...o, pains: o.pains.map((p) => (p.id === id ? { ...p, ...c } : p)) })
      waiting.current.set(id, { ...waiting.current.get(id), ...c })
      clearTimeout(timer.current)
      timer.current = setTimeout(() => { save().catch(failed) }, 500)
    },
    add: async (region: string, spot: Spot | null) => {
      try {
        const p = await post<Pain>("/api/pains", { figure, region, spot })
        put(p)
        setSel(p.id)
      } catch (e) { failed(e) }
    },
    end: async (p: Pain, ended: boolean) => {
      try { await save(); put(await post<Pain>(`/api/pains/${p.id}`, { ended }, "PUT")); setSel(ended ? null : p.id) } catch (e) { failed(e) }
    },
    remove: async (p: Pain) => {
      if (!window.confirm(`Delete "${p.name}"? If it stopped hurting, choose "It's gone" instead, which keeps it.`)) return
      try {
        await save()
        await api(`/api/pains/${p.id}`, { method: "DELETE" })
        setAll((o) => o && { ...o, pains: o.pains.filter((x) => x.id !== p.id) })
        setSel(null)
      } catch (e) { failed(e) }
    },
  }
}
export type Body = ReturnType<typeof usePains>

export function BodyView() {
  const { openVisits, openChat, assistantSelect, assistantSend } = useMV()
  const { person } = usePeople()
  const body = usePains()
  const engine = React.useRef<BodyEngine | null>(null)
  if (!body.ready) return <Loader2Icon className="m-auto animate-spin text-muted-foreground" />
  const ask = async () => {
    try {
      await body.save()
      const { pains } = await api<Pains>("/api/pains")
      openChat()
      assistantSelect(null)
      setTimeout(() => assistantSend(`This is where it hurts:\n${pains.filter((p) => !p.ended).map((p) => `- ${p.text}`).join("\n")}\n\nLook in my health records and scans for anything that has to do with it. Then tell me in plain language what it could come from, when I shouldn't wait for an appointment, and what to ask my doctor.`).catch(failed))
    } catch (e) { failed(e) }
  }
  return (
    <div className="grid h-full min-h-0 overflow-auto lg:grid-cols-[minmax(0,1fr)_minmax(320px,400px)] lg:overflow-hidden">
      <Stage body={body} engineRef={engine} className="h-[68vh] min-h-96" />
      <section aria-label="Details" className="flex flex-col gap-4 p-4 lg:overflow-auto lg:p-5">
        <div>
          <h2 className="text-xl font-semibold">Where does it hurt?</h2>
          <p className="text-sm text-muted-foreground">Tap the spot on the body to mark it for {person.name}. Drag to turn it, pinch or scroll to zoom.</p>
        </div>
        <Marks body={body} engineRef={engine} />
        {body.now.length > 0 && (
          <div className="grid gap-2 border-t pt-4">
            <Button onClick={() => { body.save().then(() => openVisits()).catch(failed) }}><ClipboardListIcon /> Prepare for a visit</Button>
            <Button variant="outline" onClick={ask}><SparklesIcon /> Ask the AI about it</Button>
            <p className="text-xs text-muted-foreground">The marks are printed on the page for the doctor. The areas describe where it hurts. They don&apos;t say what it comes from.</p>
          </div>
        )}
        <p className="text-xs text-muted-foreground">In an emergency, such as chest pain, trouble breathing or sudden weakness, call your emergency number.</p>
      </section>
    </div>
  )
}

/** The list beside the body: what is marked, and what the chosen mark is like. */
export function Marks({ body, engineRef }: { body: Body; engineRef: React.RefObject<BodyEngine | null> }) {
  const { now, gone, names, sel, setSel, add, end, remove } = body
  const p = now.find((x) => x.id === sel)
  return (
    <>
      <div className="grid gap-1.5">
        <Label htmlFor="mv-pain-add">Or choose an area</Label>
        <select id="mv-pain-add" className={picker} value="" onChange={(e) => { if (e.target.value) void add(e.target.value, engineRef.current?.anchor(e.target.value) ?? null) }}>
          <option value="">Select an area</option>
          {Object.entries(names).sort(([, a], [, b]) => a.replace(/^(Left|Right) /, "").localeCompare(b.replace(/^(Left|Right) /, ""))).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select>
      </div>
      {now.length ? (
        <ul className="grid gap-1.5">
          {now.map((x, i) => (
            <li key={x.id}>
              <button aria-pressed={x.id === sel} onClick={() => setSel(x.id === sel ? null : x.id)}
                className={cn("flex w-full items-center gap-2 rounded-lg border bg-card px-3 py-2 text-left text-sm hover:bg-accent", x.id === sel && "border-info bg-accent")}>
                <span className="min-w-0 flex-1 break-words">{i + 1}. {x.name}</span>
                <span className="text-xs text-muted-foreground">{strength(x.level)}</span><b className="w-5 text-right tabular-nums" title="of 10">{x.level}</b>
              </button>
            </li>
          ))}
        </ul>
      ) : <p className="text-sm text-muted-foreground">Nothing marked.</p>}
      {p && <PainForm key={p.id} p={p} change={(c) => body.change(p.id, c)} end={() => end(p, true)} remove={() => remove(p)} />}
      {gone.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">Gone ({gone.length})</summary>
          <ul className="mt-2 grid gap-1.5">
            {gone.map((x) => (
              <li key={x.id} className="flex items-start gap-2 rounded-lg border p-2">
                <span className="min-w-0 flex-1 break-words">{x.text}</span>
                <Button size="xs" variant="outline" onClick={() => end(x, false)}>It&apos;s back</Button>
                <Button size="icon-xs" variant="ghost" aria-label={`Delete ${x.name}`} onClick={() => remove(x)}><Trash2Icon /></Button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}

function PainForm({ p, change, end, remove }: { p: Pain; change: (c: Changes) => void; end: () => void; remove: () => void }) {
  const before = Object.entries(p.levels).sort(([a], [b]) => a.localeCompare(b))
  return (
    <div className="grid gap-4 rounded-lg border bg-card p-3">
      <h3 className="font-semibold">{p.name}</h3>
      <div className="grid gap-1">
        <Label htmlFor="mv-pain-level">How strong is it?</Label>
        <div className="flex items-baseline gap-2"><span className="text-3xl font-bold tabular-nums">{p.level}</span><span>{strength(p.level)}</span></div>
        <input id="mv-pain-level" type="range" min={0} max={10} step={1} value={p.level} aria-valuetext={`${p.level}, ${strength(p.level)}`} className="h-9 w-full accent-info"
          onChange={(e) => change({ level: Number(e.target.value) })} />
        <div className="flex justify-between text-xs text-muted-foreground"><span>0, no pain</span><span>10, worst possible</span></div>
        {before.length > 1 && <p className="text-xs text-muted-foreground">So far: {before.map(([d, n]) => `${n} on ${d}`).join(", ")}</p>}
      </div>
      <Chips label="What does it feel like?" all={TYPES} on={p.types} set={(t) => change({ types: p.types.includes(t) ? p.types.filter((x) => x !== t) : [...p.types, t] })} />
      <div className="grid gap-1.5">
        <Label htmlFor="mv-pain-since">When did it start, roughly?</Label>
        <Input id="mv-pain-since" type="date" max={day(0)} value={p.since} onChange={(e) => change({ since: e.target.value })} />
        <div className="flex flex-wrap gap-1.5">
          {([["Today", 0], ["A week ago", 7], ["A month ago", 30], ["3 months ago", 91], ["A year ago", 365]] as const).map(([label, ago]) => (
            <Button key={label} size="xs" variant="outline" onClick={() => change({ since: day(ago) })}>{label}</Button>
          ))}
        </div>
      </div>
      <Chips label="How often is it there?" all={OFTEN} on={[p.often]} set={(t) => change({ often: p.often === t ? "" : t })} />
      <div className="grid gap-1.5">
        <Label htmlFor="mv-pain-note">What makes it better or worse?</Label>
        <Textarea id="mv-pain-note" rows={2} maxLength={2000} value={p.note} onChange={(e) => change({ note: e.target.value })} />
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={end}>It&apos;s gone</Button>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={remove}><Trash2Icon /> Delete</Button>
      </div>
    </div>
  )
}

function Chips({ label, all, on, set }: { label: string; all: string[]; on: string[]; set: (t: string) => void }) {
  return (
    <fieldset className="grid gap-1.5">
      <legend className="mb-1.5 text-sm font-medium">{label}</legend>
      <div className="flex flex-wrap gap-1.5">
        {all.map((t) => <Button key={t} size="sm" className="rounded-full" variant={on.includes(t) ? "default" : "outline"} aria-pressed={on.includes(t)} onClick={() => set(t)}>{t}</Button>)}
      </div>
    </fieldset>
  )
}

const onStage = "border-white/30 bg-slate-900/70 text-white hover:bg-slate-700 hover:text-white dark:border-white/30 dark:bg-slate-900/70 dark:hover:bg-slate-700"
const chosen = "bg-white text-slate-900 hover:bg-white hover:text-slate-900 dark:bg-white dark:hover:bg-white"

export function Stage({ body, engineRef, className }: { body: Body; engineRef: React.RefObject<BodyEngine | null>; /** its height on a phone */ className: string }) {
  const { figure, setFigure, now: marks, sel, setSel: select, add, names } = body
  const host = React.useRef<HTMLDivElement>(null), canvas = React.useRef<HTMLCanvasElement>(null), pins = React.useRef<HTMLDivElement>(null)
  const [state, setState] = React.useState<"loading" | "ready" | "none">("loading")
  const [flat, setFlat] = React.useState(false)
  const [over, setOver] = React.useState<{ region: string; x: number; y: number } | null>(null)
  const [sides, setSides] = React.useState(["", ""])
  const adding = React.useRef(add)
  React.useEffect(() => { adding.current = add })
  React.useEffect(() => {
    let e: BodyEngine
    try { e = new BodyEngine(host.current!, canvas.current!, pins.current!, { add: (r, s) => adding.current(r, s), hover: setOver, sides: (l, r) => setSides([l, r]) }) }
    catch { queueMicrotask(() => setState("none")); return }
    engineRef.current = e
    return () => { e.dispose(); engineRef.current = null }
  }, [engineRef])
  React.useEffect(() => {
    let alive = true
    engineRef.current?.show(figure).then(() => { if (alive) setState("ready") }).catch(() => { if (alive) setState("none") })
    return () => { alive = false }
  }, [figure, engineRef])
  React.useEffect(() => { engineRef.current?.setMarks(marks) }, [marks, engineRef])
  React.useEffect(() => { engineRef.current?.setFlat(flat) }, [flat, engineRef])
  React.useEffect(() => { engineRef.current?.face(sel) }, [sel, engineRef])
  const choice = (label: string, on: boolean, go: () => void) => <Button key={label} size="sm" variant="outline" aria-pressed={on} className={cn(onStage, on && chosen)} onClick={go}>{label}</Button>

  return (
    <section ref={host} aria-label="Body" className={cn("relative overflow-hidden bg-slate-800 text-white select-none lg:h-full", className)}>
      <canvas ref={canvas} className="absolute inset-0 block size-full" aria-label="A body to mark. The list beside it does the same with the keyboard." />
      {state !== "ready" && (
        <div className="absolute inset-0 grid place-items-center p-6 text-center text-sm">
          {state === "loading" ? <Loader2Icon className="animate-spin" /> : "This browser can't show the body. Choose the area from the list instead."}
        </div>
      )}
      <div ref={pins}>
        {marks.map((m, i) => (
          <button key={m.id} data-id={m.id} aria-label={`Mark ${i + 1}, ${m.name}`} onClick={() => select(m.id)} style={{ visibility: "hidden" }}
            className={cn("absolute -mt-3.5 -ml-3.5 size-7 rounded-full border-2 border-white bg-red-800 text-xs font-bold", m.id === sel && "ring-4 ring-white/50")}>{i + 1}</button>
        ))}
      </div>
      {over && names[over.region] && (
        <div className="pointer-events-none absolute -translate-x-1/2 -translate-y-[150%] rounded-md bg-white px-2 py-1 text-xs whitespace-nowrap text-slate-900" style={{ left: over.x, top: Math.max(over.y, 40) }}>{names[over.region]}</div>
      )}
      {state === "ready" && sides.map((s, i) => (
        <span key={i} className={cn("pointer-events-none absolute text-xs text-white/80", flat ? "bottom-3 w-1/2 text-center" : "top-1/2", i ? (flat ? "right-0" : "right-3") : flat ? "left-0" : "left-3")}>{s}</span>
      ))}
      <div className="pointer-events-none absolute inset-x-3 top-3 flex flex-wrap justify-between gap-2 *:pointer-events-auto">
        <div className="flex gap-1" role="group" aria-label="Figure">{choice("Male", figure === "male", () => setFigure("male"))}{choice("Female", figure === "female", () => setFigure("female"))}</div>
        <div className="flex gap-1" role="group" aria-label="How it is shown">
          {choice("3D", !flat, () => setFlat(false))}{choice("Flat", flat, () => setFlat(true))}
          <Button size="icon-sm" variant="outline" className={onStage} aria-label="Full screen" title="Full screen, to show the doctor"
            onClick={() => { const el = host.current; if (document.fullscreenElement) void document.exitFullscreen(); else el?.requestFullscreen?.().catch(() => {}) }}><MaximizeIcon /></Button>
        </div>
      </div>
      {!flat && (
        <div className="pointer-events-none absolute inset-x-3 bottom-3 flex flex-wrap justify-between gap-2 *:pointer-events-auto">
          <div className="flex gap-1" role="group" aria-label="Turn">
            {([["Front", 0], ["Back", 180], ["Left", 90], ["Right", -90]] as const).map(([label, d]) => <Button key={label} size="sm" variant="outline" className={onStage} onClick={() => engineRef.current?.turn(d)}>{label}</Button>)}
          </div>
          <select aria-label="Close-up" className={cn("h-8 rounded-md border px-2 text-sm", onStage)} onChange={(e) => engineRef.current?.setZoom(e.target.value as Zoom)}>
            <option value="body">Whole body</option><option value="head">Head and neck</option><option value="torso">Torso</option><option value="handl">Left hand</option>
            <option value="handr">Right hand</option><option value="legs">Legs</option><option value="feet">Feet</option>
          </select>
        </div>
      )}
    </section>
  )
}
