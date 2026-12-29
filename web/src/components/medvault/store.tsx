"use client"

// App-wide state: which study/series/image is open, viewer settings, and the polling of
// jobs/status. Components read it with useMV().

import * as React from "react"
import { toast } from "sonner"
import {
  api, enc, seriesUrl,
  type ChatMessage, type Finding, type Job, type SegResult, type SeriesDetail, type Status, type Study, type StudySummary,
} from "@/lib/api"
import { locateTag, type Draft } from "@/lib/tags-api"
import { locateMeasurement, type MeasureTool } from "@/lib/measure-api"
import type { FlyInit } from "./fly/state"
import { sendAssistant, type AssistantContext, type ViewerOp } from "@/lib/assistant-api"

/** Series that hold paperwork, screenshots or reports rather than scan images. */
const NOT_SCANS = new Set(["OT", "DOC", "SR", "PR", "KO", "SC"])

export type View =
  | { kind: "empty" } | { kind: "study" } | { kind: "chat" }
  | { kind: "compare"; setId?: number } | { kind: "report"; reportId?: number } | { kind: "questions" }
  | { kind: "visits"; visitId?: number }
  | { kind: "records"; tab?: "journey" } | { kind: "body" }
  | { kind: "appointment"; reportId: number }
  /** the three.js fly-through view of one series (#fly/<series uid>) */
  | { kind: "fly"; seriesUid: string }
export type Dialogs = "profile" | "details" | "import" | "whose" | null
export type Tab = "assistant" | "notes" | "organs" | "ask" | "tags" | "measure" | "info"

/** the point the user last clicked on the scan (3D: the picked / crosshair point in LPS mm;
 * 2D: the image and pixel), for the Assistant's "how big is this?" */
export type LastPoint = { lps?: [number, number, number]; pixel?: { image_index: number; x: number; y: number } }
/** a view command from the Assistant for the 2D viewer / 3D view (store.sendViewerCmd). The
 * store keeps the last few in order; each consumer handles the ones it understands with a seq
 * above the last it took. */
export type ViewerCmd = { seq: number; cmd: ViewerOp }
const VIEWER_CMDS_KEPT = 12
export type AssistantState = {
  conv: number | null
  msgs: ChatMessage[]
  busy: boolean
  /** the step running now, in plain words */
  live: string | null
  err: string | null
  /** bumps when the conversation list changed */
  tick: number
}

type MV = {
  status: Status | null
  studies: StudySummary[]
  jobs: Job[]
  view: View
  study: Study | null
  series: SeriesDetail | null
  idx: number
  preset: string
  wl: { wc: number; ww: number } | null
  overlay: boolean
  marks: boolean
  focusFid: string | null
  tab: Tab
  dialog: Dialogs
  setIdx: (i: number) => void
  setPreset: (p: string) => void
  setWl: (w: MV["wl"]) => void
  setOverlay: (b: boolean) => void
  setMarks: (b: boolean) => void
  setFocusFid: (f: string | null) => void
  setTab: (t: Tab) => void
  setDialog: (d: Dialogs) => void
  /** open a study; `series` = open that series rather than the first visible one */
  openStudy: (uid: string, keepSeries?: boolean, series?: string) => Promise<void>
  openSeries: (uid: string, keepIdx?: boolean) => Promise<void>
  openChat: () => void
  openCompare: (setId?: number) => void
  openReport: (reportId?: number) => void
  openQuestions: () => void
  /** preparing for a doctor's visit: the list, or one of them */
  openVisits: (visitId?: number) => void
  openRecords: (tab?: "journey") => void
  /** where it hurts */
  openBody: () => void
  /** full-screen walkthrough of a report's tags (#appointment/<report id>) */
  openAppointment: (reportId: number) => void
  /** open the Fly view of a series; `init` = the NiiVue 3D view's Show only / map / cut, or a saved
   * view / a measurement or tag to frame, read once */
  openFly: (seriesUid: string, init?: Omit<FlyInit, "seriesUid">) => void
  /** what the last openFly handed over (FlyView reads it once, for its series) */
  flyInit: FlyInit | null
  /** the walkthrough the user stepped out of (Open in viewer / 3D), for "Back to the walkthrough" */
  apptReturn: number | null
  setApptReturn: (id: number | null) => void
  /** the tag whose card is open (top of the side panel's Tags tab; null = none) */
  tagFocus: number | null
  setTagFocus: (id: number | null) => void
  /** a spot just drawn with the Tag tool; its card (in the Tags tab) asks for the title */
  tagDraft: Draft | null
  setTagDraft: (d: Draft | null) => void
  /** series uid the tag card asked to show in 3D (the viewer opens its 3D view for it) */
  want3d: string | null
  setWant3d: (uid: string | null) => void
  /** the 2D viewer's Tag tool is on (left click/drag draws a tag) */
  tagTool: boolean
  setTagTool: (b: boolean) => void
  /** bumps whenever a tag is created, edited, reordered or deleted, so lists and overlays refetch */
  tagTick: number
  bumpTags: () => void
  /** open the tag's study and series, jump to the image showing it, open its card */
  openTag: (t: { id: number; study_uid: string; series_uid: string }) => Promise<void>
  /** the 2D viewer's measuring tool (null = off); turning one on turns the Tag tool off and back */
  measureTool: MeasureTool | null
  setMeasureTool: (t: MeasureTool | null) => void
  /** the measurement whose card is open (top of the Measurements tab) */
  measureFocus: number | null
  setMeasureFocus: (id: number | null) => void
  /** bumps whenever a measurement is created, edited or deleted */
  measureTick: number
  bumpMeasures: () => void
  /** open the measurement's study and series, jump to its image, open its card */
  openMeasurement: (m: { id: number; study_uid: string; series_uid: string }) => Promise<void>
  /** the Assistant's conversation (follows the user between Ask the AI and the viewer) */
  assistant: AssistantState
  assistantSend: (text: string) => Promise<void>
  assistantSelect: (conv: number | null) => void
  /** replay a reply's view ops (open the scan, focus the finding, 3D, …) — what a scan card's click does */
  runOps: (ops: ViewerOp[]) => Promise<void>
  lastPoint: LastPoint | null
  setLastPoint: (p: LastPoint | null) => void
  /** the viewer reports whether its 3D view is on (the Assistant's context) */
  in3d: boolean
  setIn3d: (b: boolean) => void
  viewerCmds: ViewerCmd[]
  sendViewerCmd: (cmd: ViewerOp) => void
  /** bumps whenever a comparison job changes, so the Compare view can refresh its set */
  compareTick: number
  reloadSeries: () => Promise<void>
  reloadStudies: () => Promise<void>
  closeStudy: () => void
}

/** what the page asks by itself doesn't count as using MedVault, or nobody would ever be signed out */
const UNASKED = { headers: { "X-Background": "1" } }

const Ctx = React.createContext<MV | null>(null)
export const useMV = () => {
  const c = React.useContext(Ctx)
  if (!c) throw new Error("useMV outside MVProvider")
  return c
}

export const visionNotes = (s: SeriesDetail | null) =>
  (s?.findings || []).filter((f) => f.kind === "vision") as (Finding & { content: string; image_index: number })[]
export const segResult = (s: SeriesDetail | null) =>
  ((s?.findings || []).find((f) => f.kind === "totalseg")?.content as SegResult | undefined) ?? null
export const hasOverlay = (s: SeriesDetail | null) => !!segResult(s)?.overlay

/** Leaving the walkthrough for another part of the app: drop its #appointment/<id> from the
 * address, so a reload doesn't go back into it. Done in the navigation itself, never in a view
 * effect (that would also strip the hash on a cold load of #appointment/<id>). */
const dropApptHash = () => {
  if (location.hash.startsWith("#appointment/") || location.hash.startsWith("#fly/")) history.replaceState(null, "", location.pathname + location.search)
}

export function MVProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = React.useState<Status | null>(null)
  const [studies, setStudies] = React.useState<StudySummary[]>([])
  const [jobs, setJobs] = React.useState<Job[]>([])
  const [view, setView] = React.useState<View>({ kind: "empty" })
  const [study, setStudy] = React.useState<Study | null>(null)
  const [series, setSeries] = React.useState<SeriesDetail | null>(null)
  const [idx, setIdxRaw] = React.useState(0)
  const [preset, setPresetRaw] = React.useState("auto")
  const [wl, setWl] = React.useState<MV["wl"]>(null)
  const [overlay, setOverlay] = React.useState(false)
  const [marks, setMarks] = React.useState(true)
  const [focusFid, setFocusFid] = React.useState<string | null>(null)
  const [tab, setTab] = React.useState<Tab>("notes")
  const [dialog, setDialog] = React.useState<Dialogs>(null)
  const [compareTick, setCompareTick] = React.useState(0)
  const [tagFocus, setTagFocus] = React.useState<number | null>(null)
  const [tagDraft, setTagDraft] = React.useState<Draft | null>(null)
  const [want3d, setWant3d] = React.useState<string | null>(null)
  const [tagTool, setTagToolRaw] = React.useState(false)
  const [tagTick, setTagTick] = React.useState(0)
  const [apptReturn, setApptReturn] = React.useState<number | null>(null)
  const [flyInit, setFlyInit] = React.useState<FlyInit | null>(null)
  const bumpTags = React.useCallback(() => setTagTick((t) => t + 1), [])
  const [measureTool, setMeasureToolRaw] = React.useState<MeasureTool | null>(null)
  const [measureFocus, setMeasureFocus] = React.useState<number | null>(null)
  const [measureTick, setMeasureTick] = React.useState(0)
  const bumpMeasures = React.useCallback(() => setMeasureTick((t) => t + 1), [])
  // one drawing tool at a time: the Tag tool and the measuring tools both own left clicks
  const setTagTool = React.useCallback((b: boolean) => { setTagToolRaw(b); if (b) setMeasureToolRaw(null) }, [])
  const setMeasureTool = React.useCallback((t: MeasureTool | null) => { setMeasureToolRaw(t); if (t) setTagToolRaw(false) }, [])
  const [assistant, setAssistant] = React.useState<AssistantState>({ conv: null, msgs: [], busy: false, live: null, err: null, tick: 0 })
  const [lastPoint, setLastPointRaw] = React.useState<LastPoint | null>(null)
  const setLastPoint = React.useCallback((p: LastPoint | null) => setLastPointRaw(p), [])
  const [in3d, setIn3d] = React.useState(false)
  const [viewerCmds, setViewerCmds] = React.useState<ViewerCmd[]>([])
  const cmdSeq = React.useRef(0)
  const sendViewerCmd = React.useCallback((cmd: ViewerOp) => {
    const seq = ++cmdSeq.current
    setViewerCmds((q) => [...q, { seq, cmd }].slice(-VIEWER_CMDS_KEPT))
  }, [])

  // refs so polling callbacks see current values without re-subscribing
  const seriesRef = React.useRef(series)
  const studyRef = React.useRef(study)
  const idxRef = React.useRef(idx)
  const viewRef = React.useRef(view)
  React.useLayoutEffect(() => { seriesRef.current = series; studyRef.current = study; idxRef.current = idx; viewRef.current = view })
  // a view left Fly (by any path): its #fly/<uid> must not outlive it, or a reload would go back
  // into Fly. Only on leaving it, so a cold load of #fly/<uid> (view still "empty") keeps it.
  const prevKind = React.useRef(view.kind)
  React.useEffect(() => {
    if (prevKind.current === "fly" && view.kind !== "fly" && location.hash.startsWith("#fly/")) history.replaceState(null, "", location.pathname + location.search)
    prevKind.current = view.kind
  }, [view.kind])

  const setIdx = React.useCallback((i: number) => {
    const n = seriesRef.current?.info.count || 0
    setIdxRaw(Math.max(0, Math.min(i, n - 1)))
  }, [])
  const setPreset = React.useCallback((p: string) => { setPresetRaw(p); setWl(null) }, [])

  const reloadStudies = React.useCallback(async () => {
    try { setStudies(await api<StudySummary[]>("/api/studies")) } catch { /* server restarting */ }
  }, [])

  const openSeries = React.useCallback(async (uid: string, keepIdx = false) => {
    const prev = seriesRef.current?.series_uid === uid ? idxRef.current : null
    const s = await api<SeriesDetail>(seriesUrl(uid))
    if (seriesRef.current?.series_uid !== uid) { setTagFocus(null); setTagDraft(null); setWant3d(null); setMeasureFocus(null) } // they belong to the old series
    seriesRef.current = s // setIdx clamps against it before the next render
    setSeries(s)
    setPresetRaw(s.default_preset); setWl(null)
    const n = s.info.count || 0
    const flags = visionNotes(s).filter((f) => f.title === "flag")
    setIdxRaw(keepIdx && prev != null ? prev : flags.length ? flags[0].image_index : Math.floor(n / 2))
    setOverlay((o) => o && hasOverlay(s))
  }, [])

  const openStudy = React.useCallback(async (uid: string, keepSeries = false, want?: string) => {
    dropApptHash()
    try {
      const st = await api<Study>(`/api/studies/${enc(uid)}`)
      const prevSeries = keepSeries ? seriesRef.current?.series_uid : null
      studyRef.current = st // openTag checks it before the next render
      setStudy(st)
      setView({ kind: "study" })
      const visible = st.series.filter((s) => !s.hidden && s.num_files > 0)
      const has = (u?: string | null) => !!u && st.series.some((s) => s.series_uid === u)
      // open on the first real scan, not scanned paperwork / screenshots / reports
      const scan = visible.find((s) => !NOT_SCANS.has((s.modality || "").toUpperCase()))
      const first = has(want) ? want : has(prevSeries) ? prevSeries : (scan || visible[0] || st.series[0])?.series_uid
      if (first) await openSeries(first, keepSeries)
      else setSeries(null)
    } catch (e) { toast.error(`Couldn't open study: ${(e as Error).message}`) }
  }, [openSeries])

  const reloadSeries = React.useCallback(async () => {
    const cur = seriesRef.current
    if (!cur) return
    try {
      const s = await api<SeriesDetail>(seriesUrl(cur.series_uid))
      if (JSON.stringify(s.findings) !== JSON.stringify(cur.findings)) setSeries(s)
    } catch { /* ignore */ }
  }, [])

  // leaving for another part of the app ends "Back to the walkthrough" (browsing studies, series
  // and tags keeps it: the user may look at a few series before going back)
  const openChat = React.useCallback(() => { dropApptHash(); setApptReturn(null); setView({ kind: "chat" }) }, [])
  const openCompare = React.useCallback((setId?: number) => { dropApptHash(); setApptReturn(null); setView({ kind: "compare", setId }) }, [])
  const openReport = React.useCallback((reportId?: number) => { dropApptHash(); setApptReturn(null); setView({ kind: "report", reportId }) }, [])
  const openQuestions = React.useCallback(() => { dropApptHash(); setApptReturn(null); setView({ kind: "questions" }) }, [])
  const openVisits = React.useCallback((visitId?: number) => { dropApptHash(); setApptReturn(null); setView({ kind: "visits", visitId }) }, [])
  const openRecords = React.useCallback((tab?: "journey") => { dropApptHash(); setApptReturn(null); setView({ kind: "records", tab }) }, [])
  const openBody = React.useCallback(() => { dropApptHash(); setApptReturn(null); setView({ kind: "body" }) }, [])
  const openAppointment = React.useCallback((reportId: number) => {
    setApptReturn(null)
    setView({ kind: "appointment", reportId })
    // keep the address in step (replaceState: no hashchange), so a reload stays in the walkthrough
    history.replaceState(null, "", `${location.pathname}${location.search}#appointment/${reportId}`)
  }, [])
  const openFly = React.useCallback((seriesUid: string, init?: Omit<FlyInit, "seriesUid">) => {
    setFlyInit(init ? { ...init, seriesUid } : null)
    setView({ kind: "fly", seriesUid })
    // keep the address in step (replaceState: no hashchange), so a reload stays in Fly
    history.replaceState(null, "", `${location.pathname}${location.search}#fly/${encodeURIComponent(seriesUid)}`)
  }, [])
  const closeStudy = React.useCallback(() => { dropApptHash(); setApptReturn(null); setStudy(null); setSeries(null); setTagFocus(null); setTagDraft(null); setMeasureFocus(null); setView({ kind: "empty" }) }, [])

  // each openTag call takes a number; an older call that finishes late stops at its next step
  const openTagSeq = React.useRef(0)
  const openTag = React.useCallback(async (t: { id: number; study_uid: string; series_uid: string }) => {
    const seq = ++openTagSeq.current
    const stale = () => seq !== openTagSeq.current
    if (studyRef.current?.study_uid !== t.study_uid) await openStudy(t.study_uid, false, t.series_uid)
    else { dropApptHash(); setView({ kind: "study" }) } // (from Fly or the walkthrough: drop its hash)
    if (stale() || studyRef.current?.study_uid !== t.study_uid) return // superseded, or couldn't open it (openStudy toasted)
    if (seriesRef.current?.series_uid !== t.series_uid) {
      try { await openSeries(t.series_uid) } catch (e) { if (!stale()) toast.error(`Couldn't open the series: ${(e as Error).message}`); return }
      if (stale()) return
    }
    try {
      const at = await locateTag(t.id, t.series_uid)
      if (stale()) return
      setIdx(at.image_index)
    } catch (e) { if (stale()) return; toast.error((e as Error).message) }
    setTab("tags")
    setTagFocus(t.id)
  }, [openStudy, openSeries, setIdx])

  // the same steps for a measurement (shares the sequence number: the newest open wins)
  const openMeasurement = React.useCallback(async (m: { id: number; study_uid: string; series_uid: string }) => {
    const seq = ++openTagSeq.current
    const stale = () => seq !== openTagSeq.current
    if (studyRef.current?.study_uid !== m.study_uid) await openStudy(m.study_uid, false, m.series_uid)
    else { dropApptHash(); setView({ kind: "study" }) } // (from Fly or the walkthrough: drop its hash)
    if (stale() || studyRef.current?.study_uid !== m.study_uid) return
    if (seriesRef.current?.series_uid !== m.series_uid) {
      try { await openSeries(m.series_uid) } catch (e) { if (!stale()) toast.error(`Couldn't open the series: ${(e as Error).message}`); return }
      if (stale()) return
    }
    try {
      const at = await locateMeasurement(m.id)
      if (stale()) return
      setIdx(at.image_index)
    } catch (e) { if (stale()) return; toast.error((e as Error).message) }
    setTab("measure")
    setMeasureFocus(m.id)
  }, [openStudy, openSeries, setIdx])

  // ---- the Assistant --------------------------------------------------------------------------
  const lastPointRef = React.useRef(lastPoint)
  const in3dRef = React.useRef(in3d)
  const measureFocusRef = React.useRef(measureFocus)
  const convRef = React.useRef(assistant.conv)
  React.useLayoutEffect(() => { lastPointRef.current = lastPoint; in3dRef.current = in3d; measureFocusRef.current = measureFocus; convRef.current = assistant.conv })

  /** execute the view commands a reply carried, in order */
  const runOps = React.useCallback(async (ops: ViewerOp[]) => {
    for (const o of ops) {
      try {
        if (o.op === "open_series") {
          const st = o.study_uid
          if (st && studyRef.current?.study_uid !== st) await openStudy(st, false, o.series_uid)
          else {
            dropApptHash(); setView({ kind: "study" })
            if (seriesRef.current?.series_uid !== o.series_uid) await openSeries(o.series_uid)
          }
          if (o.image_index != null) setIdx(o.image_index)
          setTab("assistant")
        } else if (o.op === "focus") {
          if (seriesRef.current?.series_uid !== o.series_uid) continue
          if (in3dRef.current) sendViewerCmd(o)
          else if (o.image_index != null) setIdx(o.image_index)
        } else if (o.op === "show_3d") {
          if (!o.on) setWant3d(null)
          sendViewerCmd(o)
        } else if (o.op === "show_only") {
          sendViewerCmd(o)
        } else if (o.op === "overlay") {
          setOverlay(o.on)
        } else if (o.op === "open_fly") {
          openFly(o.series_uid, { map: o.map === "brain" ? "brain" : o.map === "organs" ? "body" : undefined, showOnly: o.show_only, frame: o.frame ?? undefined })
        } else if (o.op === "measurement_focus") {
          setMeasureFocus(o.id)
        } else if (o.op === "refresh_measurements") {
          bumpMeasures()
        }
      } catch (e) { toast.error((e as Error).message) }
    }
  }, [openStudy, openSeries, setIdx, sendViewerCmd, openFly, bumpMeasures])

  const assistantSend = React.useCallback(async (text: string) => {
    const s = seriesRef.current
    const ctx: AssistantContext = {}
    if (s && viewRef.current.kind === "study") {
      ctx.series_uid = s.series_uid
      ctx.image_index = idxRef.current
      ctx.in_3d = in3dRef.current
      const p = lastPointRef.current
      if (p?.lps && in3dRef.current) ctx.point_lps = p.lps
      else if (p?.pixel && !in3dRef.current && p.pixel.image_index === idxRef.current) ctx.pixel = p.pixel
      else if (p?.lps) ctx.point_lps = p.lps
      if (measureFocusRef.current != null) ctx.measurement_id = measureFocusRef.current
    } else if (s && viewRef.current.kind === "fly") {
      ctx.series_uid = s.series_uid; ctx.in_3d = true
      if (lastPointRef.current?.lps) ctx.point_lps = lastPointRef.current.lps
    }
    setAssistant((a) => ({ ...a, busy: true, live: null, err: null, msgs: [...a.msgs, { role: "user", content: text, created_at: Date.now() / 1000 }] }))
    try {
      const r = await sendAssistant({ conv_id: convRef.current, message: text, context: ctx },
        (st) => setAssistant((a) => ({ ...a, live: st.done ? null : st.title })))
      setAssistant((a) => ({ ...a, busy: false, live: null, conv: r.conv_id, tick: a.tick + 1,
        msgs: [...a.msgs, { role: "assistant", content: r.reply, created_at: Date.now() / 1000, meta: { steps: r.steps, ops: r.ops, cards: r.cards } }] }))
      await runOps(r.ops)
    } catch (e) {
      setAssistant((a) => ({ ...a, busy: false, live: null, err: (e as Error).message, msgs: a.msgs.slice(0, -1) }))
      throw e
    }
  }, [runOps])

  const assistantSelect = React.useCallback((conv: number | null) => {
    setAssistant((a) => ({ ...a, conv, msgs: [], err: null }))
    if (conv != null) api<ChatMessage[]>(`/api/chats/${conv}`).then((m) => setAssistant((a) => a.conv === conv ? { ...a, msgs: m } : a)).catch(() => {})
  }, [])

  // ---- polling ----------------------------------------------------------------
  const lastSig = React.useRef("")
  const asked = React.useRef(new Set<number>())   // imports whose question was shown already
  React.useEffect(() => {
    let alive = true
    const loadStatus = async () => { try { const s = await api<Status>("/api/status", UNASKED); if (alive) setStatus(s) } catch {} }
    const loadJobs = async () => {
      let js: Job[]
      try { js = await api<Job[]>("/api/jobs", UNASKED) } catch { return }
      if (!alive) return
      const sig = JSON.stringify(js.map((j) => [j.id, j.status, j.message, Math.round(j.progress * 100)]))
      if (sig === lastSig.current) return
      const before = lastSig.current
      const finished = before && js.some((j) => j.status === "done" && !before.includes(`[${j.id},"done"`))
      lastSig.current = sig
      setJobs(js)
      const asking = js.find((j) => j.status === "asking" && !asked.current.has(j.id))
      if (asking) { asked.current.add(asking.id); setDialog((d) => d ?? "whose") }
      if (js.some((j) => j.kind === "compare")) setCompareTick((t) => t + 1)
      reloadStudies()
      // (not out of the Fly view: its own surface-building job finishing must not switch views)
      if (finished && studyRef.current && viewRef.current.kind !== "fly") openStudy(studyRef.current.study_uid, true)
      else if (studyRef.current && js.some((j) => j.status === "running")) reloadSeries()
    }
    loadStatus(); loadJobs()
    const a = setInterval(loadJobs, 2500), b = setInterval(loadStatus, 20000)
    return () => { alive = false; clearInterval(a); clearInterval(b) }
  }, [openStudy, reloadSeries, reloadStudies])

  // an address ending in #chat opens the chat (on load, or when typed later); #study/<uid>[/<series>[/3d]]
  // opens a study (and series, optionally straight in 3D); #compare[/<set id>]
  // opens the Compare view (the view itself reads an optional /<mode>/<plane>/<slice> tail),
  // #report[s][/<id>] the Reports view, #questions the Questions view, #visits[/<id>] visit prep, #records the health records and #appointment/<report id>
  // the full-screen walkthrough of that report's tags, #fly/<series uid> the Fly view of a series
  const started = React.useRef(false)
  React.useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash
      const num = (s?: string) => (s && /^\d+$/.test(s) ? Number(s) : undefined)
      const [head, id] = h.slice(1).split("/")
      if (h === "#chat") { started.current = true; openChat() }
      else if (h === "#questions") { started.current = true; openQuestions() }
      else if (h === "#records" || h.startsWith("#mychart?")) { started.current = true; openRecords() }
      else if (h === "#journey") { started.current = true; openRecords("journey") }
      else if (h === "#body") { started.current = true; openBody() }
      else if (head === "visits") { started.current = true; openVisits(num(id)) }
      else if (head === "compare") { started.current = true; openCompare(num(id)) }
      else if (head === "report" || head === "reports") { started.current = true; openReport(num(id)) }
      else if (head === "appointment" && num(id) != null) { started.current = true; openAppointment(num(id)!) }
      else if (head === "fly" && id) { started.current = true; openFly(decodeURIComponent(id)) }
      else if (head === "study" && id) {
        // #study/<study uid>[/<series uid>[/3d[/slices]]] — the viewer reads (and then clears) the /3d tail
        started.current = true
        const sid = h.slice(1).split("/")[2]
        openStudy(decodeURIComponent(id)).then(() => { if (sid) openSeries(decodeURIComponent(sid)).catch(() => {}) })
      }
    }
    window.addEventListener("hashchange", fromHash)
    queueMicrotask(fromHash)
    return () => window.removeEventListener("hashchange", fromHash)
  }, [openChat, openCompare, openReport, openQuestions, openVisits, openRecords, openBody, openAppointment, openFly, openStudy, openSeries])
  // otherwise start on Ask the AI (not straight into the newest scan); with no studies yet the
  // empty view's "Import a folder of scans" stays
  React.useEffect(() => {
    if (started.current || view.kind !== "empty" || !studies.length) return
    started.current = true
    openChat()
  }, [studies, view.kind, openChat])

  const value: MV = {
    status, studies, jobs, view, study, series, idx, preset, wl, overlay, marks, focusFid, tab, dialog,
    setIdx, setPreset, setWl, setOverlay, setMarks, setFocusFid, setTab, setDialog,
    openStudy, openSeries, openChat, openCompare, openReport, openQuestions, openVisits, openRecords, openBody, openAppointment, openFly, flyInit, apptReturn, setApptReturn, compareTick, reloadSeries, reloadStudies, closeStudy,
    tagFocus, setTagFocus, tagDraft, setTagDraft, want3d, setWant3d, tagTool, setTagTool, tagTick, bumpTags, openTag,
    measureTool, setMeasureTool, measureFocus, setMeasureFocus, measureTick, bumpMeasures, openMeasurement,
    assistant, assistantSend, assistantSelect, runOps, lastPoint, setLastPoint, in3d, setIn3d, viewerCmds, sendViewerCmd,
  }
  // for headless checks and debugging in the console (like canvas.flyEngine in Fly)
  if (typeof window !== "undefined") (window as unknown as { mvStore?: MV }).mvStore = value
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
