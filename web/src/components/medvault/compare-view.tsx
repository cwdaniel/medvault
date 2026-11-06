"use client"

// Compare over time: the same kind of scan from different dates, lined up.
//   left:   candidates (pairs MedVault found) and prepared comparison sets
//   centre: toolbar, then the panes (side by side | overlay | difference), slice scrubber
//   right:  alignment quality, slice warning, AI comparison, note, Add to report
// Older dates are always on the left / underneath-labelled in blue; the newest date is the
// reference (amber). Panel sizes are remembered in this browser (useDefaultLayout).

import * as React from "react"
import { useDefaultLayout } from "react-resizable-panels"
import {
  CheckIcon, CircleAlertIcon, FilePlusIcon, GitCompareArrowsIcon, LayersIcon, LoaderIcon, RotateCcwIcon, SparklesIcon,
  ThumbsDownIcon, ThumbsUpIcon, Trash2Icon, XIcon, ZapIcon,
} from "lucide-react"
import { toast } from "sonner"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Separator } from "@/components/ui/separator"
import { Slider } from "@/components/ui/slider"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { api, enc, fmtDate, post, type Job, type Study } from "@/lib/api"
import {
  DISCLAIMER, KIND_BADGE, PLANE_LABEL, QUALITY, diffUrl, imageUrl, needsPrepareAgain, pickSlices, setUrl, sliceUrl, windowUrl,
  type AiReply, type Candidate, type CompareSet, type Member, type Mode, type NewReportItem, type Plane,
  type Report, type SliceInfo, type Window,
} from "@/lib/compare-api"
import { cn } from "@/lib/utils"
import { ComparePane, type Layer, type PaneLabel } from "./compare-pane"
import { RichText } from "./rich-text"
import { useMV } from "./store"

const storage = typeof window !== "undefined" ? window.localStorage : undefined
const useLayout = (id: string) => useDefaultLayout({ id, storage })

/** series uid -> what the study list knows about it (for dates/descriptions before a set is ready) */
type Meta = Record<string, { date: string; desc: string }>

type MultiResult = { i: number; text: string }
/** "Compare several slices": results so far for one older date + plane */
type Multi = {
  key: string; label: string; total: number; done: number; results: MultiResult[]
  status: "running" | "done" | "cancelled" | "error"; err: string | null
}

const MODES: { v: Mode; label: string }[] = [
  { v: "side", label: "Side by side" }, { v: "overlay", label: "Overlay" }, { v: "diff", label: "Difference" },
]

/** #compare/<set>/<mode>/<plane>/<slice> — lets a bookmark or a screenshot open a given view */
function hashTail(setId: number) {
  if (typeof window === "undefined") return {}
  const [head, id, mode, plane, i] = window.location.hash.slice(1).split("/")
  if (head !== "compare" || Number(id) !== setId) return {}
  return {
    mode: MODES.some((m) => m.v === mode) ? (mode as Mode) : undefined,
    plane: plane && plane in PLANE_LABEL ? (plane as Plane) : undefined,
    i: i && /^\d+$/.test(i) ? Number(i) - 1 : undefined, // 1-based in the address, like the slice readout
  }
}

/** candidate labels end in " - related technique, not identical"; the badge already says it */
const stripRelated = (label: string) => label.replace(/\s*-\s*related technique, not identical$/i, "")

const fmtNum = (v: number) => (Math.abs(v) >= 10 ? String(Math.round(v)) : v.toPrecision(3))

function KindBadges({ kind }: { kind: string }) {
  const t = KIND_BADGE[kind]
  if (!t) return null
  return <Badge variant="outline" className="h-auto border-flag/40 py-0 text-left text-[10px] whitespace-normal text-flag">{t}</Badge>
}

function compareJob(jobs: Job[], set: CompareSet, jobId?: number) {
  return jobs.find((j) => j.id === jobId) ?? jobs.find((j) => j.kind === "compare" && j.target === (set.seq || `comparison ${set.id}`))
}

function Progress({ job }: { job?: Job }) {
  if (!job || (job.status !== "running" && job.status !== "queued")) return null
  return (
    <div className="mt-1">
      <div className="line-clamp-2 text-[11px] text-muted-foreground">{job.message}</div>
      <div className="mt-1 h-1 overflow-hidden rounded bg-muted">
        <div className="h-full bg-info transition-all" style={{ width: `${Math.round(job.progress * 100)}%` }} />
      </div>
    </div>
  )
}

// ---- left: candidates and sets ------------------------------------------------------------------

function SetList({ cands, sets, meta, current, jobFor, onPrepare, onDelete, onChoose }: {
  cands: Candidate[] | null
  sets: CompareSet[]
  meta: Meta
  current?: number
  jobFor: Record<number, number>
  onPrepare: (c: Candidate) => void
  onDelete: (s: CompareSet) => void
  onChoose: () => void
}) {
  const { openCompare, jobs } = useMV()
  const [busy, setBusy] = React.useState<string | null>(null)
  const ids = new Set(sets.map((s) => s.id))
  const fresh = (cands || []).filter((c) => !c.existing_set_id || !ids.has(c.existing_set_id))
  const dates = (uids: string[]) => uids.map((u) => meta[u]?.date).filter(Boolean).sort().join(" → ")
  const labelFor = (s: CompareSet) => stripRelated((cands || []).find((c) => c.existing_set_id === s.id)?.label || "")
  return (
    <div className="h-full overflow-auto p-3">
      <div className="mb-2 px-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">Comparisons</div>
      {!sets.length && <p className="px-1 text-sm text-muted-foreground">None prepared yet.</p>}
      <div className="grid gap-1.5">
        {sets.map((s) => {
          const job = compareJob(jobs, s, jobFor[s.id])
          const uids = [...s.members.map((m) => m.series_uid), s.reference_series_uid]
          return (
            <div key={s.id} role="button" tabIndex={0} onClick={() => openCompare(s.id)}
              onKeyDown={(e) => e.key === "Enter" && openCompare(s.id)}
              className={cn("group relative cursor-pointer rounded-lg border-2 border-transparent bg-card p-2 text-left text-sm transition-colors hover:border-muted-foreground/40",
                current === s.id && "border-info hover:border-info")}>
              <div className="pr-6 font-medium">{labelFor(s) || s.seq}</div>
              <div className="text-xs text-muted-foreground">{s.seq} · {dates(uids) || s.region}</div>
              <div className="mt-1 flex flex-wrap items-center gap-1">
                <KindBadges kind={s.kind} />
                {s.status === "ready" ? <span className="text-[11px] text-ok">Ready</span>
                  : s.status === "error" ? <span className="text-[11px] text-destructive">Couldn&apos;t prepare</span>
                  : <span className="flex items-center gap-1 text-[11px] text-info"><LoaderIcon className="size-3 animate-spin" />{s.status === "queued" ? "Waiting" : "Aligning"}</span>}
              </div>
              <Progress job={job} />
              <Button size="icon-xs" variant="ghost" title="Delete this comparison"
                className="absolute top-1.5 right-1.5 opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
                onClick={(e) => { e.stopPropagation(); onDelete(s) }}><Trash2Icon /></Button>
            </div>
          )
        })}
      </div>

      <div className="mt-5 mb-2 px-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">Found in your library</div>
      {cands === null && <p className="flex items-center gap-1.5 px-1 text-sm text-muted-foreground"><LoaderIcon className="size-3.5 animate-spin" /> Looking for matching scans…</p>}
      {cands !== null && !fresh.length && (
        <p className="px-1 text-sm leading-relaxed text-muted-foreground">
          {cands.length ? "Every pair found is prepared above." : "Nothing to compare yet. A comparison needs scans of the same type (for example a brain MRI FLAIR, or a chest X-ray) from two or more different dates."}
        </p>
      )}
      <div className="grid gap-1.5">
        {fresh.map((c) => {
          const key = `${c.reference_series_uid}|${c.earlier_series_uids.join(",")}`
          return (
            <div key={key} className="rounded-lg border bg-card/50 p-2 text-sm">
              <div className="font-medium">{stripRelated(c.label)}</div>
              <div className="text-xs text-muted-foreground">{c.seq} · {dates([...c.earlier_series_uids, c.reference_series_uid]) || c.region}</div>
              <div className="mt-1.5 flex flex-wrap items-center gap-1">
                <KindBadges kind={c.kind} />
                <Button size="xs" variant="secondary" className="ml-auto" disabled={busy === key}
                  onClick={async () => { setBusy(key); try { await onPrepare(c) } finally { setBusy(null) } }}>
                  {busy === key ? <LoaderIcon className="animate-spin" /> : <ZapIcon />} Prepare
                </Button>
              </div>
            </div>
          )
        })}
      </div>
      <Button size="sm" variant="outline" className="mt-4 w-full" onClick={onChoose}
        title="Pick the scans to compare yourself, for example when MedVault didn't pair them">
        <GitCompareArrowsIcon /> Choose your own pairing
      </Button>
    </div>
  )
}

// ---- choose your own pairing ---------------------------------------------------------------------

function PairingDialog({ studies, onClose, onCreated }: {
  studies: Study[] | null
  onClose: () => void
  onCreated: (id: number, job: number) => void
}) {
  const [ref, setRef] = React.useState<string | null>(null)
  const [olds, setOlds] = React.useState<string[]>([])
  const [busy, setBusy] = React.useState(false)
  const [err, setErr] = React.useState<string | null>(null)
  const groups = React.useMemo(() => (studies || [])
    .map((st) => ({ st, series: st.series.filter((s) => !s.hidden && s.num_files > 0) }))
    .filter((g) => g.st.study_date && g.series.length)
    .sort((a, b) => (b.st.study_date || "").localeCompare(a.st.study_date || "")), [studies])
  const dateOf = React.useMemo(() => new Map(groups.flatMap((g) => g.series.map((s) => [s.series_uid, g.st.study_date || ""] as const))), [groups])
  const refDate = ref ? dateOf.get(ref) || "" : ""

  const pickRef = (uid: string) => {
    setErr(null); setRef(uid)
    const d = dateOf.get(uid) || ""
    setOlds((o) => o.filter((u) => (dateOf.get(u) || "") < d))
  }
  const toggleOld = (uid: string) => {
    setErr(null)
    // one older series per date
    setOlds((o) => (o.includes(uid) ? o.filter((u) => u !== uid) : [...o.filter((u) => dateOf.get(u) !== dateOf.get(uid)), uid]))
  }
  const submit = async () => {
    if (!ref || !olds.length) return
    setBusy(true); setErr(null)
    try {
      const r = await post<{ id: number; job: number }>("/api/compare/sets", { reference_series_uid: ref, earlier_series_uids: olds })
      onCreated(r.id, r.job)
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const footer = !ref ? "Pick the newer scan." : !olds.length ? "Pick at least one older scan." : `${olds.length + 1} dates selected.`
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Choose your own pairing</DialogTitle>
          <DialogDescription>
            Pick one scan from the newest date, then one or more of the same kind from earlier dates. MedVault only compares like with
            like (never a scan with contrast against one without), and labels a pairing it can&apos;t check as &ldquo;paired by you&rdquo;.
          </DialogDescription>
        </DialogHeader>
        <div className="grid max-h-[55vh] gap-3 overflow-auto pr-1 text-sm">
          {studies === null && <div className="flex items-center gap-1.5 text-muted-foreground"><LoaderIcon className="size-3.5 animate-spin" /> Loading your scans…</div>}
          {studies !== null && !groups.length && <p className="text-muted-foreground">No scans with a date were found.</p>}
          {groups.map(({ st, series }) => (
            <div key={st.study_uid}>
              <div className="mb-1 text-xs font-medium text-muted-foreground">
                <span className="tabular-nums">{fmtDate(st.study_date)}</span> · {st.description || "Study"}
              </div>
              <div className="grid gap-1">
                {series.map((se) => {
                  const d = st.study_date || ""
                  const isRef = ref === se.series_uid
                  const isOld = olds.includes(se.series_uid)
                  const canOld = !!ref && d < refDate
                  return (
                    <div key={se.series_uid} className={cn("flex items-center gap-2 rounded-md border px-2 py-1.5",
                      isRef && "border-flag bg-flag/10", isOld && "border-info bg-info/10")}>
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-medium">{se.description || "(no description)"}</div>
                        <div className="text-[11px] text-muted-foreground">{se.modality} · {se.num_files} {se.num_files === 1 ? "image" : "images"}</div>
                      </div>
                      <Button size="xs" variant={isRef ? "secondary" : "outline"} aria-pressed={isRef} onClick={() => pickRef(se.series_uid)}
                        title="Use as the newer scan (the reference the others are lined up to)">
                        {isRef && <CheckIcon />} Newer
                      </Button>
                      <Button size="xs" variant={isOld ? "secondary" : "outline"} aria-pressed={isOld} disabled={!canOld} onClick={() => toggleOld(se.series_uid)}
                        title={!ref ? "Pick the newer scan first" : canOld ? "Compare this earlier scan with the newer one" : "Only scans from an earlier date than the newer one"}>
                        {isOld && <CheckIcon />} Older
                      </Button>
                    </div>
                  )
                })}
              </div>
            </div>
          ))}
        </div>
        {err && <div className="rounded-md border border-destructive/40 bg-destructive/10 px-2 py-1.5 text-sm text-destructive">{err}</div>}
        <DialogFooter>
          <span className="mr-auto self-center text-xs text-muted-foreground">{footer}</span>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button onClick={submit} disabled={busy || !ref || !olds.length}>
            {busy && <LoaderIcon className="animate-spin" />} Prepare
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

// ---- add to report -----------------------------------------------------------------------------

function AddToReport({ build, disabled, compact }: { build: () => NewReportItem; disabled?: boolean; compact?: boolean }) {
  const { openReport } = useMV()
  const [open, setOpen] = React.useState(false)
  const [reports, setReports] = React.useState<Report[] | null>(null)
  const [pick, setPick] = React.useState<number | "new">("new")
  const [title, setTitle] = React.useState("")
  const [saving, setSaving] = React.useState(false)
  const start = () => {
    setOpen(true); setReports(null)
    api<Report[]>("/api/reports").then((r) => { setReports(r); setPick(r.length ? r[0].id : "new") })
      .catch((e) => { setReports([]); toast.error((e as Error).message) })
    setTitle(`For my appointment — ${new Date().toISOString().slice(0, 10)}`)
  }
  const save = async () => {
    setSaving(true)
    try {
      const item = build()
      const id = pick === "new" ? (await post<{ id: number }>("/api/reports", { title })).id : pick
      await post(`/api/reports/${id}/items`, item)
      const name = pick === "new" ? title : reports?.find((r) => r.id === pick)?.title
      setOpen(false)
      toast.success(`Added to “${name}”`, { action: { label: "Open report", onClick: () => openReport(id) } })
    } catch (e) { toast.error((e as Error).message) } finally { setSaving(false) }
  }
  return (
    <>
      <Button className={compact ? undefined : "w-full"} size={compact ? "xs" : "default"} variant="outline" disabled={disabled} onClick={start}><FilePlusIcon /> Add to report</Button>
      <Dialog open={open} onOpenChange={(o) => !o && setOpen(false)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Add this view to a report</DialogTitle>
            <DialogDescription>The report collects the slices you want to show your doctor, with your notes, as a PDF.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            {reports === null && <div className="flex items-center gap-1.5 text-muted-foreground"><LoaderIcon className="size-3.5 animate-spin" /> Loading reports…</div>}
            {reports?.map((r) => (
              <button key={r.id} onClick={() => setPick(r.id)} aria-pressed={pick === r.id}
                className={cn("rounded-lg border px-3 py-2 text-left hover:bg-muted", pick === r.id && "border-info bg-info/10")}>
                <div className="font-medium">{r.title}</div>
                {r.appointment && <div className="text-xs text-muted-foreground">Appointment {r.appointment}</div>}
              </button>
            ))}
            {reports !== null && (
              <div role="button" tabIndex={-1} aria-pressed={pick === "new"}
                className={cn("grid gap-1.5 rounded-lg border px-3 py-2", pick === "new" && "border-info bg-info/10")}
                onClick={() => setPick("new")}>
                <Label htmlFor="mv-new-report" className="font-medium">New report</Label>
                <Input id="mv-new-report" value={title} onChange={(e) => setTitle(e.target.value)} onFocus={() => setPick("new")} />
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button onClick={save} disabled={saving || reports === null || (pick === "new" && !title.trim())}>
              {saving && <LoaderIcon className="animate-spin" />} Add
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}

// ---- the panes ---------------------------------------------------------------------------------

function SidePanes({ panes }: { panes: { key: string; labels: PaneLabel[]; layers: Layer[]; footer?: React.ReactNode; corner?: React.ReactNode }[] }) {
  const id = `mv-compare-panes-${panes.length}`
  const layout = useLayout(id)
  return (
    <ResizablePanelGroup orientation="horizontal" id={id} {...layout}>
      {panes.map((p, k) => (
        <React.Fragment key={p.key}>
          {k > 0 && <ResizableHandle withHandle />}
          <ResizablePanel id={`p${k}`} minSize="15%">
            <ComparePane labels={p.labels} layers={p.layers} footer={p.footer} corner={p.corner} />
          </ResizablePanel>
        </React.Fragment>
      ))}
    </ResizablePanelGroup>
  )
}

const preloaded = new Map<string, HTMLImageElement>()
function preload(u: string) {
  if (preloaded.has(u)) return
  const im = new Image(); im.src = u; preloaded.set(u, im)
  if (preloaded.size > 300) preloaded.delete(preloaded.keys().next().value!)
}

function DiffLegend({ adc, raw }: { adc: boolean; raw: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
      <span className="text-[rgb(90,150,235)]">older brighter</span>
      <div className="h-2.5 w-36 rounded-sm" style={{ background: "linear-gradient(90deg, rgb(56,128,230), #fff, rgb(255,56,56))" }} />
      <span className="text-[rgb(255,90,90)]">newer brighter</span>
      <span>{adc ? "scale ±1 ×10⁻³ mm²/s (newer − older)" : "scale ±3 × the newer scan's brightness spread"} · no colour = little or no change</span>
      {raw && <span className="text-flag">The difference always uses the aligned, brightness-matched images.</span>}
    </div>
  )
}

// ---- one ready set -----------------------------------------------------------------------------

function Workspace({ set, meta, reload }: { set: CompareSet; meta: Meta; reload: () => void }) {
  const ready = React.useMemo(() => set.members
    .filter((m): m is Member & { info: NonNullable<Member["info"]> } => m.status === "ready" && !!m.info)
    .sort((a, b) => (a.info.mov_date || "").localeCompare(b.info.mov_date || "")), [set])
  const failed = set.members.filter((m) => m.status === "error")
  const init = React.useMemo(() => hashTail(set.id), [set.id])
  const adc = set.kind === "adc"

  const [earlierSel, setEarlier] = React.useState(ready[ready.length - 1].series_uid)
  const member = ready.find((m) => m.series_uid === earlierSel) ?? ready[ready.length - 1]
  const earlier = member.series_uid
  const info = member.info
  const [mode, setMode] = React.useState<Mode>(init.mode ?? "side")
  const [planeSel, setPlane] = React.useState<Plane | undefined>(init.plane)
  const plane: Plane = planeSel && info.planes.includes(planeSel) ? planeSel : info.planes[0]
  const n = Math.max(1, info.n[plane] ?? 1)
  const [idxSel, setIdxSel] = React.useState<number | null>(init.i ?? null)
  const i = Math.max(0, Math.min(idxSel ?? Math.floor(n / 2), n - 1))
  const [aligned, setAligned] = React.useState(true)
  const [normSel, setNormalized] = React.useState(true)
  // The server's `normalized` flag = one window shared by every pane (the brightness-matched arrays). ADC maps are never
  // brightness-matched, but the backend keeps them raw in those files, so ADC always uses the
  // shared window while the switch reads "off".
  const matched = !adc && normSel
  const sharedWindow = adc || normSel
  const [fade, setFade] = React.useState(0.5)
  const [flicker, setFlicker] = React.useState(false)
  const [phase, setPhase] = React.useState(true) // flicker: true = older showing
  const [wlOverride, setWlOverride] = React.useState<Window | null>(null)
  const [autoWin, setAutoWin] = React.useState<{ key: string; w: Window } | null>(null)
  const [winErr, setWinErr] = React.useState<{ key: string; msg: string } | null>(null)
  const [slices, setSlices] = React.useState<{ key: string; byUid: Record<string, SliceInfo> } | null>(null)
  const [ai, setAi] = React.useState<{ key: string; text: string; label: string } | null>(null)
  const [aiBusy, setAiBusy] = React.useState(false)
  const [aiErr, setAiErr] = React.useState<string | null>(null)
  const [note, setNote] = React.useState("")
  const [multi, setMulti] = React.useState<Multi | null>(null)

  const sliceKey = `${earlier}|${plane}|${i}`
  const resetWl = () => setWlOverride(null)

  // ---- scrolling: one index for every pane --------------------------------------------------
  const nRef = React.useRef(n), iRef = React.useRef(i)
  React.useLayoutEffect(() => { nRef.current = n; iRef.current = i })
  const go = React.useCallback((j: number) => setIdxSel(Math.max(0, Math.min(j, nRef.current - 1))), [])
  const stageRef = React.useRef<HTMLDivElement>(null)
  React.useEffect(() => {
    const el = stageRef.current
    if (!el) return
    const h = (e: WheelEvent) => { e.preventDefault(); go(iRef.current + (e.deltaY > 0 ? 1 : -1)) }
    el.addEventListener("wheel", h, { passive: false })
    return () => el.removeEventListener("wheel", h)
  }, [go])
  React.useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const a = document.activeElement as HTMLElement | null
      if (a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.isContentEditable
        || a.closest("[role=dialog],[role=slider],[role=separator],[data-slot=toggle-group-item],[data-slot=resizable-handle]"))) return
      if (e.key === "ArrowDown" || e.key === "ArrowRight") { e.preventDefault(); go(iRef.current + 1) }
      else if (e.key === "ArrowUp" || e.key === "ArrowLeft") { e.preventDefault(); go(iRef.current - 1) }
    }
    window.addEventListener("keydown", h)
    return () => window.removeEventListener("keydown", h)
  }, [go])

  // ---- flicker -----------------------------------------------------------------------------------
  React.useEffect(() => {
    if (!flicker) return
    const t = setInterval(() => setPhase((p) => !p), 400)
    return () => clearInterval(t)
  }, [flicker])

  // ---- shared window (readout + base for right-drag) and slice positions ------------------------
  React.useEffect(() => {
    if (!sharedWindow) return
    let alive = true
    api<Window>(windowUrl(set.id, { earlier, plane, i, normalized: sharedWindow }))
      .then((w) => alive && setAutoWin({ key: `${sliceKey}|${sharedWindow}`, w }))
      .catch((e) => alive && setWinErr({ key: `${sliceKey}|${sharedWindow}`, msg: (e as Error).message }))
    return () => { alive = false }
  }, [set.id, earlier, plane, i, sharedWindow, sliceKey])
  const win = sharedWindow ? wlOverride ?? (autoWin?.key === `${sliceKey}|${sharedWindow}` ? autoWin.w : null) : null
  const winError = sharedWindow && !win && winErr?.key === `${sliceKey}|${sharedWindow}` ? winErr.msg : null

  React.useEffect(() => {
    let alive = true
    Promise.all(ready.map((m) => api<SliceInfo>(sliceUrl(set.id, { earlier: m.series_uid, plane, i }))
      .then((r) => [m.series_uid, r] as const).catch(() => null)))
      .then((rs) => alive && setSlices({ key: `${plane}|${i}`, byUid: Object.fromEntries(rs.filter((r) => r !== null)) }))
    return () => { alive = false }
  }, [set.id, ready, plane, i])
  const sliceOf = (uid: string) => (slices?.key === `${plane}|${i}` ? slices.byUid[uid] : undefined)
  /** 2D stacks show the nearest acquired older slice: always say how far it is (amber when far) */
  const offsetOf = (uid: string) => {
    const m = ready.find((r) => r.series_uid === uid)
    const s = sliceOf(uid)
    if (!s || m?.info.dims !== "2d") return null
    return { text: `Older slice is ${Math.abs(s.offset_mm).toFixed(1)} mm from this position`, warn: s.warn }
  }

  // ---- image URLs ----------------------------------------------------------------------------------
  // Two dates, no manual adjustment: the server applies this slice's shared window (the same values
  // /window returns) to both panes. Three dates: each older pane is served from its own cache, so the
  // fetched window goes into every URL to guarantee one window. Once adjusted, the chosen W/L does.
  const wl = sharedWindow ? wlOverride ?? (ready.length > 1 ? win : null) : null
  const refUrl = React.useCallback((j: number) => imageUrl(set.id, {
    series: set.reference_series_uid, earlier, plane, i: j, aligned, normalized: sharedWindow, wc: wl?.wc, ww: wl?.ww,
  }), [set.id, set.reference_series_uid, earlier, plane, aligned, sharedWindow, wl])
  const oldUrl = React.useCallback((uid: string, j: number) => imageUrl(set.id, {
    series: uid, earlier: uid, plane, i: j, aligned, normalized: sharedWindow, wc: wl?.wc, ww: wl?.ww,
  }), [set.id, plane, aligned, sharedWindow, wl])
  const dUrl = React.useCallback((j: number) => diffUrl(set.id, { earlier, plane, i: j }), [set.id, earlier, plane])

  React.useEffect(() => {
    for (let d = 1; d <= 3; d++) for (const j of [i + d, i - d]) {
      if (j < 0 || j >= n) continue
      preload(refUrl(j))
      if (mode === "side") ready.forEach((m) => preload(oldUrl(m.series_uid, j)))
      else if (mode === "overlay") preload(oldUrl(earlier, j))
      else preload(dUrl(j))
    }
  }, [i, n, mode, ready, earlier, refUrl, oldUrl, dUrl])

  // ---- right-drag = brightness/contrast for every pane (only when brightness-matched) -------------
  const drag = React.useRef<{ x: number; y: number; wc: number; ww: number } | null>(null)
  const wlTimer = React.useRef<ReturnType<typeof setTimeout>>(undefined)
  const pressed = React.useRef(0) // id of the right-press in progress (0 = none)
  const onPointerDown = async (e: React.PointerEvent) => {
    if (e.button !== 2 || !sharedWindow) return
    const x = e.clientX, y = e.clientY
    const press = pressed.current = performance.now() || 1
    let base = win
    if (!base) {
      try { base = await api<Window>(windowUrl(set.id, { earlier, plane, i, normalized: sharedWindow })) }
      catch (err) { setWinErr({ key: `${sliceKey}|${sharedWindow}`, msg: (err as Error).message }); return }
    }
    if (pressed.current !== press) return // released (or pressed again) while the window was loading
    drag.current = { x, y, wc: base.wc, ww: base.ww }
  }
  React.useEffect(() => {
    const move = (e: PointerEvent) => {
      const d = drag.current
      if (!d) return
      if (!(e.buttons & 2)) { drag.current = null; return } // released somewhere we didn't hear about
      const k = d.ww / 300
      const next = { ww: Math.max(d.ww / 100, d.ww + (e.clientX - d.x) * k), wc: d.wc + (e.clientY - d.y) * k }
      clearTimeout(wlTimer.current)
      wlTimer.current = setTimeout(() => setWlOverride(next), 60)
    }
    const up = () => { drag.current = null; pressed.current = 0 }
    window.addEventListener("pointermove", move)
    window.addEventListener("pointerup", up)
    return () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up) }
  }, [])

  // ---- labels ------------------------------------------------------------------------------------
  const olderLabel = (m: typeof member, extra?: Partial<PaneLabel>): PaneLabel => ({
    date: fmtDate(m.info.mov_date) || meta[m.series_uid]?.date || "",
    seq: m.info.mov_label || meta[m.series_uid]?.desc || "", scanner: m.info.mov_scanner, tone: "older", ...extra,
  })
  const newerLabel = (extra?: Partial<PaneLabel>): PaneLabel => ({
    date: fmtDate(info.ref_date) || meta[set.reference_series_uid]?.date || "",
    seq: info.seq_label || meta[set.reference_series_uid]?.desc || "", scanner: info.ref_scanner, tone: "newer", ...extra,
  })
  const warnFoot = (uid: string) => {
    const o = offsetOf(uid)
    return o ? <span className={o.warn ? "text-flag" : "text-white/75"}>{o.text}</span> : null
  }
  const corner = <>{PLANE_LABEL[plane]} {i + 1}/{n}{!aligned && <><br /><span className="text-flag">not aligned</span></>}</>

  let stage: React.ReactNode
  if (mode === "side") {
    stage = <SidePanes panes={[
      ...ready.map((m) => ({ key: m.series_uid, labels: [olderLabel(m)], layers: [{ src: oldUrl(m.series_uid, i) }], footer: warnFoot(m.series_uid), corner })),
      { key: "ref", labels: [newerLabel()], layers: [{ src: refUrl(i) }], corner },
    ]} />
  } else if (mode === "overlay") {
    const op = flicker ? (phase ? 1 : 0) : fade
    stage = <ComparePane
      labels={[
        olderLabel(member, { note: flicker ? (phase ? "showing" : "hidden") : `on top at ${Math.round(fade * 100)}%`, dim: flicker && !phase }),
        newerLabel({ note: flicker ? (phase ? "hidden" : "showing") : "underneath", dim: flicker && phase }),
      ]}
      layers={[{ src: refUrl(i) }, { src: oldUrl(earlier, i), opacity: op }]}
      footer={warnFoot(earlier)} corner={corner} />
  } else {
    stage = <ComparePane
      labels={[olderLabel(member, { note: "difference against this date" }), newerLabel({ note: "underneath, difference on top" })]}
      layers={[{ src: refUrl(i) }, { src: dUrl(i) }]}
      footer={warnFoot(earlier)} corner={corner} />
  }

  // ---- right panel actions -----------------------------------------------------------------------
  const qs = member.quality_state ?? "may_be_off" // unknown: never claim it looks good
  const q = QUALITY[qs]
  const flag = async (f: "good" | "off") => {
    try {
      await post(`${setUrl(set.id)}/members/${enc(earlier)}/quality`, { flag: member.user_quality === f ? null : f })
      reload()
    } catch (e) { toast.error((e as Error).message) }
  }
  const prepareAgain = async () => {
    try {
      await post(`${setUrl(set.id)}/prepare`, {})
      toast.success("Preparing this comparison again — it will refresh when done.")
      reload()
    } catch (e) { toast.error((e as Error).message) }
  }
  const askAi = async () => {
    setAiBusy(true); setAiErr(null)
    const key = sliceKey, label = `${PLANE_LABEL[plane]} slice ${i + 1} · vs ${olderLabel(member).date}`
    try {
      const r = await post<AiReply>(`${setUrl(set.id)}/ai`, { earlier, plane, i })
      setAi({ key, text: r.text, label })
    } catch (e) { setAiErr((e as Error).message) } finally { setAiBusy(false) }
  }
  const aiHere = ai?.key === sliceKey
  const buildItem = (): NewReportItem => ({
    set_id: set.id,
    earlier_series_uids: mode === "side" ? ready.map((m) => m.series_uid) : [earlier],
    plane, image_index: i, mode, alpha: fade, aligned: aligned ? 1 : 0, normalized: sharedWindow ? 1 : 0,
    wc: win?.wc ?? null, ww: win?.ww ?? null, ai_text: aiHere ? ai.text : null, note: note.trim() || null,
  })

  // ---- whole pair: the AI on ~6 evenly spaced slices, one request at a time --------------------
  const multiAbort = React.useRef<AbortController | null>(null)
  React.useEffect(() => () => multiAbort.current?.abort(), [])
  const multiKey = `${earlier}|${plane}`
  const askSeveral = async () => {
    const picks = pickSlices(n, 6)
    const ctl = new AbortController()
    multiAbort.current = ctl
    const label = `${PLANE_LABEL[plane]} · vs ${olderLabel(member).date}`
    const base = { key: multiKey, label, total: picks.length, results: [] as MultiResult[] }
    setMulti({ ...base, done: 0, status: "running", err: null })
    for (let k = 0; k < picks.length; k++) {
      try {
        const r = await api<AiReply>(`${setUrl(set.id)}/ai`, {
          method: "POST", body: JSON.stringify({ earlier, plane, i: picks[k] }), signal: ctl.signal,
        })
        base.results = [...base.results, { i: picks[k], text: r.text }]
        setMulti({ ...base, done: k + 1, status: k + 1 === picks.length ? "done" : "running", err: null })
      } catch (e) {
        const cancelled = ctl.signal.aborted
        setMulti({ ...base, done: k, status: cancelled ? "cancelled" : "error", err: cancelled ? null : (e as Error).message })
        break
      }
    }
    if (multiAbort.current === ctl) multiAbort.current = null
  }
  const multiBusy = multi?.status === "running"
  const offHere = offsetOf(earlier)
  const switchMode = (m: Mode) => { setMode(m); if (m !== "overlay") setFlicker(false) }

  const work = useLayout("mv-compare-work")
  return (
    <ResizablePanelGroup orientation="horizontal" id="mv-compare-work" {...work}>
      <ResizablePanel id="centre" minSize="35%">
        <div className="flex h-full min-h-0 flex-col">
          {/* toolbar */}
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b bg-card px-2 py-1.5 text-xs">
            <ToggleGroup size="sm" variant="outline" spacing={0} value={[mode]} onValueChange={(v) => v[0] && switchMode(v[0] as Mode)}>
              {MODES.map((m) => <ToggleGroupItem key={m.v} value={m.v} className="px-2 text-xs">{m.label}</ToggleGroupItem>)}
            </ToggleGroup>
            {info.planes.length > 1 && (
              <ToggleGroup size="sm" spacing={0} value={[plane]} onValueChange={(v) => { if (v[0]) { setPlane(v[0] as Plane); setIdxSel(null); resetWl() } }}>
                {info.planes.map((p) => <ToggleGroupItem key={p} value={p} className="px-2 text-xs">{PLANE_LABEL[p]}</ToggleGroupItem>)}
              </ToggleGroup>
            )}
            <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
            <label className="flex items-center gap-1.5" title="Rotate/shift the older scan onto the newer one">
              <Switch checked={aligned} onCheckedChange={setAligned} /> Aligned
            </label>
            <label className={cn("flex items-center gap-1.5", adc && "opacity-60")}
              title={adc ? "ADC values are measured, so they're never brightness-matched" : "Even out brightness differences between scanners"}>
              <Switch checked={matched} disabled={adc} onCheckedChange={(c) => { setNormalized(c); resetWl() }} /> Brightness-matched
            </label>
            {ready.length > 1 && (
              <>
                <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
                <span className="text-muted-foreground">Older date</span>
                <ToggleGroup size="sm" spacing={0} value={[earlier]} onValueChange={(v) => { if (v[0]) { setEarlier(v[0] as string); resetWl() } }}>
                  {ready.map((m) => <ToggleGroupItem key={m.series_uid} value={m.series_uid} className="px-2 text-xs text-info">{olderLabel(m).date}</ToggleGroupItem>)}
                </ToggleGroup>
              </>
            )}
            {mode !== "diff" && (
              <Button size="xs" variant={flicker ? "secondary" : "ghost"} title="Swap between the dates every 0.4 s" aria-pressed={flicker}
                onClick={() => { if (mode !== "overlay") setMode("overlay"); setFlicker(!flicker); setPhase(true) }}>
                <ZapIcon /> Flicker
              </Button>
            )}
            {mode === "overlay" && !flicker && (
              <div className="flex w-40 items-center gap-2">
                <span className="text-muted-foreground">Fade</span>
                <Slider min={0} max={100} step={1} value={[Math.round(fade * 100)]}
                  onValueChange={(v) => setFade((Array.isArray(v) ? v[0] : (v as number)) / 100)} />
              </div>
            )}
            <span className="ml-auto flex items-center gap-1 text-muted-foreground tabular-nums" title="Right-drag on an image to adjust brightness/contrast for every pane">
              {sharedWindow
                ? win ? `W ${fmtNum(win.ww)} / L ${fmtNum(win.wc)}${wlOverride ? "" : " (auto, shared)"}`
                  : winError ? <span className="text-flag" title={winError}>Shared brightness unavailable: {winError}</span> : "W/L …"
                : "Auto brightness for each scan"}
              {wlOverride && <Button size="icon-xs" variant="ghost" title="Back to automatic" onClick={resetWl}><RotateCcwIcon /></Button>}
            </span>
          </div>

          {/* panes */}
          <div ref={stageRef} className="relative min-h-0 flex-1 cursor-crosshair" onPointerDown={onPointerDown} onContextMenu={(e) => e.preventDefault()}>
            {stage}
          </div>

          {/* scrubber + slice warning + legend */}
          <div className="grid gap-1.5 border-t bg-card px-3 py-2">
            <div className="flex items-center gap-3">
              <Slider className="flex-1" min={0} max={Math.max(n - 1, 0)} step={1} value={[i]} disabled={n < 2}
                onValueChange={(v) => go(Array.isArray(v) ? v[0] : (v as number))} />
              <span className="min-w-16 text-right text-xs text-muted-foreground tabular-nums">{i + 1} / {n}</span>
            </div>
            {mode === "diff" && <DiffLegend adc={adc} raw={!aligned || (!adc && !normSel)} />}
            <div className="text-[11px] text-muted-foreground">
              Scroll, arrow keys or the slider move every pane together · Right-drag = brightness/contrast{sharedWindow ? " for all panes" : " (turn on Brightness-matched)"}
            </div>
          </div>
          <div className="border-t px-3 py-2 text-[11.5px] text-muted-foreground">{DISCLAIMER}</div>
        </div>
      </ResizablePanel>
      <ResizableHandle withHandle />
      <ResizablePanel id="side" defaultSize="26%" minSize="16%" collapsible>
        <div className="grid h-full content-start gap-4 overflow-auto p-3 text-sm">
          <div>
            <div className="font-medium">{set.seq}</div>
            <div className="text-xs text-muted-foreground">
              {[...ready.map((m) => olderLabel(m).date), newerLabel().date].join(" → ")} · {set.region}
            </div>
            <div className="mt-1.5 flex flex-wrap gap-1"><KindBadges kind={set.kind} /></div>
            {!!failed.length && (
              <div className="mt-2 text-xs text-destructive">
                {failed.map((m) => <div key={m.series_uid}>{m.message || "One date couldn't be prepared."}</div>)}
              </div>
            )}
          </div>

          <section className="grid gap-2">
            <div className="text-xs font-medium tracking-wide text-muted-foreground uppercase">Alignment{ready.length > 1 ? ` · ${olderLabel(member).date}` : ""}</div>
            <div className={cn("flex items-center gap-1.5 rounded-md border px-2 py-1.5",
              q.tone === "ok" ? "border-ok/40 bg-ok/10 text-ok" : "border-flag/40 bg-flag/10 text-flag")}>
              {q.tone === "ok" ? <CheckIcon className="size-4" /> : <CircleAlertIcon className="size-4" />}
              <span className="font-medium">{q.text}</span>
              {member.auto_quality != null && <span className="ml-auto shrink-0 text-[11px] whitespace-nowrap opacity-75 tabular-nums" title="How well the shapes match after alignment (0–1)">score {member.auto_quality.toFixed(2)}</span>}
            </div>
            <div className="flex gap-1.5">
              <Button size="sm" variant={member.user_quality === "good" ? "secondary" : "outline"} className="flex-1" aria-pressed={member.user_quality === "good"} onClick={() => flag("good")}><ThumbsUpIcon /> Looks good</Button>
              <Button size="sm" variant={member.user_quality === "off" ? "secondary" : "outline"} className="flex-1" aria-pressed={member.user_quality === "off"} onClick={() => flag("off")}><ThumbsDownIcon /> Looks off</Button>
            </div>
            {member.quality_note && <div className="text-xs text-flag">{member.quality_note}</div>}
            {needsPrepareAgain(member) && (
              <Button size="sm" variant="outline" onClick={prepareAgain}><RotateCcwIcon /> Prepare again</Button>
            )}
            {offHere && <div className={cn("text-xs", offHere.warn ? "text-flag" : "text-muted-foreground")}>{offHere.text}</div>}
          </section>

          <section className="grid gap-2">
            <div className="text-xs font-medium tracking-wide text-muted-foreground uppercase">This slice</div>
            <div className="flex flex-wrap gap-1.5">
              <Button variant="outline" className="flex-1" onClick={askAi} disabled={aiBusy || multiBusy}>
                {aiBusy ? <LoaderIcon className="animate-spin" /> : <SparklesIcon />} {aiBusy ? "Asking the AI…" : "Compare with AI"}
              </Button>
              <Button variant="outline" className="flex-1" onClick={askSeveral} disabled={aiBusy || multiBusy}
                title="Ask the AI about 6 evenly spaced slices of this pair, one after another">
                <LayersIcon /> Compare several slices
              </Button>
            </div>
            {aiBusy && <div className="text-xs text-muted-foreground">This can take up to a minute.</div>}
            {aiErr && <div className="text-xs text-destructive">{aiErr}</div>}
            {ai && (
              <div className={cn("rounded-md border p-2 text-[13px] leading-relaxed", !aiHere && "opacity-60")}>
                <div className="mb-1 text-[11px] text-muted-foreground">AI · {ai.label}{!aiHere && " — not this slice, so it won't go into the report"}</div>
                <div className="whitespace-pre-wrap"><RichText text={ai.text} /></div>
              </div>
            )}
            <Label htmlFor="mv-compare-note" className="text-xs text-muted-foreground">My note</Label>
            <Textarea id="mv-compare-note" rows={3} value={note} onChange={(e) => setNote(e.target.value)}
              placeholder="e.g. Is this spot new since 2024?" />
            <AddToReport build={buildItem} />
          </section>

          {multi && (
            <section className="grid gap-2">
              <div className="flex items-center gap-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">
                <span className="flex-1">Several slices · {multi.label}</span>
                {multiBusy && <Button size="xs" variant="ghost" onClick={() => multiAbort.current?.abort()}><XIcon /> Cancel</Button>}
              </div>
              {multi.key !== multiKey && <div className="text-xs text-muted-foreground">These are for another date or plane than the one shown.</div>}
              {multiBusy && (
                <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  <LoaderIcon className="size-3.5 animate-spin" /> Slice {multi.done + 1} of {multi.total}… (each can take up to a minute)
                </div>
              )}
              {multi.status === "cancelled" && <div className="text-xs text-muted-foreground">Stopped after {multi.done} of {multi.total} slices.</div>}
              {multi.err && <div className="text-xs text-destructive">Stopped after {multi.done} of {multi.total} slices: {multi.err}</div>}
              {multi.results.map((r) => {
                const here = multi.key === multiKey
                return (
                  <div key={r.i} className={cn("rounded-md border p-2 text-[13px] leading-relaxed", here && r.i === i && "border-info")}>
                    <div className="mb-1 flex items-center gap-2">
                      <button className="text-[11px] font-medium text-info underline-offset-2 hover:underline disabled:text-muted-foreground disabled:no-underline"
                        disabled={!here} onClick={() => go(r.i)} title={here ? "Show this slice" : undefined}>
                        Slice {r.i + 1} of {n}
                      </button>
                      {here && (
                        <span className="ml-auto">
                          <AddToReport compact build={() => ({
                            ...buildItem(), image_index: r.i, ai_text: r.text,
                            // the shown W/L belongs to the shown slice; another slice gets its own automatic one
                            wc: r.i === i ? win?.wc ?? null : null, ww: r.i === i ? win?.ww ?? null : null,
                          })} />
                        </span>
                      )}
                    </div>
                    <div className="whitespace-pre-wrap"><RichText text={r.text} /></div>
                  </div>
                )
              })}
            </section>
          )}
        </div>
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}

// ---- a set that is loading / preparing / failed --------------------------------------------------

function SetPanel({ setId, meta, jobFor }: { setId: number; meta: Meta; jobFor: Record<number, number> }) {
  const { compareTick, jobs } = useMV()
  const [got, setGot] = React.useState<{ set: CompareSet | null; err: string | null } | null>(null)
  const [nonce, setNonce] = React.useState(0)
  React.useEffect(() => {
    let alive = true
    api<CompareSet>(setUrl(setId))
      .then((s) => alive && setGot({ set: s, err: null }))
      .catch((e) => alive && setGot((g) => ({ set: g?.set ?? null, err: (e as Error).message })))
    return () => { alive = false }
  }, [setId, compareTick, nonce])
  const reload = React.useCallback(() => setNonce((x) => x + 1), [])

  const set = got?.set
  if (!set) {
    return (
      <div className="m-auto p-6 text-sm text-muted-foreground">
        {got?.err ? <span className="text-destructive">{got.err}</span> : <span className="flex items-center gap-2"><LoaderIcon className="size-4 animate-spin" /> Loading…</span>}
      </div>
    )
  }
  if (set.members.some((m) => m.status === "ready" && m.info)) return <Workspace set={set} meta={meta} reload={reload} />
  const job = compareJob(jobs, set, jobFor[set.id])
  return (
    <div className="m-auto grid max-w-md gap-3 p-6 text-sm">
      <h2 className="text-lg font-semibold">{set.seq}</h2>
      <KindBadges kind={set.kind} />
      {set.status === "error" ? (
        <div className="text-destructive">
          {set.message || "This comparison couldn't be prepared."}
          {set.members.filter((m) => m.message).map((m) => <div key={m.series_uid} className="mt-1 text-xs">{m.message}</div>)}
        </div>
      ) : (
        <>
          <p className="flex items-center gap-2 text-muted-foreground">
            <LoaderIcon className="size-4 animate-spin text-info" />
            {set.status === "queued" ? "Waiting to start…" : "Aligning the scans — this can take a few minutes for 3D scans."}
          </p>
          <Progress job={job} />
        </>
      )}
      <p className="text-xs text-muted-foreground">{DISCLAIMER}</p>
    </div>
  )
}

// ---- the view ----------------------------------------------------------------------------------

export function CompareView() {
  const { view, openCompare, studies, compareTick } = useMV()
  const setId = view.kind === "compare" ? view.setId : undefined
  const [cands, setCands] = React.useState<Candidate[] | null>(null)
  const [sets, setSets] = React.useState<CompareSet[]>([])
  const [meta, setMeta] = React.useState<Meta>({})
  const [jobFor, setJobFor] = React.useState<Record<number, number>>({})
  const [candTick, setCandTick] = React.useState(0)
  const [full, setFull] = React.useState<Study[] | null>(null)
  const [choosing, setChoosing] = React.useState(false)

  React.useEffect(() => {
    let alive = true
    api<Candidate[]>("/api/compare/candidates").then((c) => alive && setCands(c))
      .catch((e) => { if (alive) { setCands([]); toast.error(`Couldn't look for comparisons: ${(e as Error).message}`) } })
    return () => { alive = false }
  }, [candTick])
  React.useEffect(() => {
    let alive = true
    api<CompareSet[]>("/api/compare/sets").then((s) => alive && setSets(s)).catch(() => {})
    return () => { alive = false }
  }, [compareTick, candTick])

  // dates and descriptions of every series, from the study list (one request per study)
  const studyKey = studies.map((s) => s.study_uid).join(",")
  React.useEffect(() => {
    let alive = true
    Promise.all(studyKey.split(",").filter(Boolean).map((u) => api<Study>(`/api/studies/${enc(u)}`).catch(() => null)))
      .then((sts) => {
        if (!alive) return
        const m: Meta = {}
        for (const st of sts) if (st) for (const s of st.series) m[s.series_uid] = { date: fmtDate(st.study_date), desc: s.description || "" }
        setMeta(m)
        setFull(sts.filter((st): st is Study => st !== null))
      })
    return () => { alive = false }
  }, [studyKey])

  const prepare = async (c: Candidate) => {
    try {
      const r = await post<{ id: number; job: number }>("/api/compare/sets", {
        reference_series_uid: c.reference_series_uid, earlier_series_uids: c.earlier_series_uids,
        kind: c.kind, region: c.region, seq: c.seq,
      })
      setJobFor((j) => ({ ...j, [r.id]: r.job }))
      setCandTick((t) => t + 1)
      openCompare(r.id)
    } catch (e) { toast.error((e as Error).message) }
  }
  const created = (id: number, job: number) => {
    setChoosing(false)
    setJobFor((j) => ({ ...j, [id]: job }))
    setCandTick((t) => t + 1)
    openCompare(id)
  }
  const remove = async (s: CompareSet) => {
    if (!confirm("Delete this comparison? The scans themselves are not affected; you can prepare it again. Report items that use it will show as “no longer available”.")) return
    try {
      await api(setUrl(s.id), { method: "DELETE" })
      if (setId === s.id) openCompare()
      setCandTick((t) => t + 1)
    } catch (e) { toast.error((e as Error).message) }
  }

  const outer = useLayout("mv-compare")
  const empty = cands !== null && !cands.length && !sets.length
  return (
    <ResizablePanelGroup orientation="horizontal" id="mv-compare" className="min-h-0 flex-1" {...outer}>
      <ResizablePanel id="list" defaultSize="20%" minSize="12%" collapsible>
        <SetList cands={cands} sets={sets} meta={meta} current={setId} jobFor={jobFor} onPrepare={prepare} onDelete={remove}
          onChoose={() => setChoosing(true)} />
        {choosing && <PairingDialog studies={full} onClose={() => setChoosing(false)} onCreated={created} />}
      </ResizablePanel>
      <ResizableHandle withHandle />
      <ResizablePanel id="work" minSize="40%">
        <div className="flex h-full min-h-0 flex-col">
          {setId != null ? <SetPanel key={setId} setId={setId} meta={meta} jobFor={jobFor} /> : (
            <div className="m-auto max-w-md p-6 text-center leading-relaxed text-muted-foreground">
              <h2 className="mb-2 text-xl font-semibold text-foreground">Compare over time</h2>
              {empty ? (
                <p>Comparing needs scans of the same type — for example two brain MRIs with a FLAIR series, or two chest X-rays —
                  from different dates. Import the older disc too and the pairs MedVault finds will show up on the left.</p>
              ) : (
                <p>Pick a comparison on the left, or press <b>Prepare</b> on a pair MedVault found. Preparing lines the older scan
                  up with the newest one; 3D scans take a few minutes.</p>
              )}
              <p className="mt-4 text-xs">{DISCLAIMER}</p>
            </div>
          )}
        </div>
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
