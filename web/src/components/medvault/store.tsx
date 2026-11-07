"use client"

// App-wide state: which study/series/image is open, viewer settings, and the polling of
// jobs/status. Components read it with useMV().

import * as React from "react"
import { toast } from "sonner"
import {
  api, enc, seriesUrl,
  type Finding, type Job, type SegResult, type SeriesDetail, type Status, type Study, type StudySummary,
} from "@/lib/api"
import { locateTag, type Draft } from "@/lib/tags-api"
import { locateMeasurement, type MeasureTool } from "@/lib/measure-api"
import type { FlyInit } from "./fly/state"

export type View =
  | { kind: "empty" } | { kind: "study" } | { kind: "chat" }
  | { kind: "compare"; setId?: number } | { kind: "report"; reportId?: number } | { kind: "questions" }
  | { kind: "appointment"; reportId: number }
  /** the three.js fly-through view of one series (#fly/<series uid>) */
  | { kind: "fly"; seriesUid: string }
export type Dialogs = "profile" | "details" | "import" | null
export type Tab = "notes" | "organs" | "ask" | "tags" | "measure" | "info"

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
  /** bumps whenever a comparison job changes, so the Compare view can refresh its set */
  compareTick: number
  reloadSeries: () => Promise<void>
  reloadStudies: () => Promise<void>
  closeStudy: () => void
}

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
      const first = has(want) ? want : has(prevSeries) ? prevSeries : (visible[0] || st.series[0])?.series_uid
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

  // ---- polling ----------------------------------------------------------------
  const lastSig = React.useRef("")
  React.useEffect(() => {
    let alive = true
    const loadStatus = async () => { try { const s = await api<Status>("/api/status"); if (alive) setStatus(s) } catch {} }
    const loadJobs = async () => {
      let js: Job[]
      try { js = await api<Job[]>("/api/jobs") } catch { return }
      if (!alive) return
      const sig = JSON.stringify(js.map((j) => [j.id, j.status, j.message, Math.round(j.progress * 100)]))
      if (sig === lastSig.current) return
      const before = lastSig.current
      const finished = before && js.some((j) => j.status === "done" && !before.includes(`[${j.id},"done"`))
      lastSig.current = sig
      setJobs(js)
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
  // #report[s][/<id>] the Reports view, #questions the Questions view and #appointment/<report id>
  // the full-screen walkthrough of that report's tags, #fly/<series uid> the Fly view of a series
  const started = React.useRef(false)
  React.useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash
      const num = (s?: string) => (s && /^\d+$/.test(s) ? Number(s) : undefined)
      const [head, id] = h.slice(1).split("/")
      if (h === "#chat") { started.current = true; openChat() }
      else if (h === "#questions") { started.current = true; openQuestions() }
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
  }, [openChat, openCompare, openReport, openQuestions, openAppointment, openFly, openStudy, openSeries])
  // otherwise start on Ask the AI (not straight into the newest scan); with no studies yet the
  // empty view's "Insert an imaging CD" stays
  React.useEffect(() => {
    if (started.current || view.kind !== "empty" || !studies.length) return
    started.current = true
    openChat()
  }, [studies, view.kind, openChat])

  const value: MV = {
    status, studies, jobs, view, study, series, idx, preset, wl, overlay, marks, focusFid, tab, dialog,
    setIdx, setPreset, setWl, setOverlay, setMarks, setFocusFid, setTab, setDialog,
    openStudy, openSeries, openChat, openCompare, openReport, openQuestions, openAppointment, openFly, flyInit, apptReturn, setApptReturn, compareTick, reloadSeries, reloadStudies, closeStudy,
    tagFocus, setTagFocus, tagDraft, setTagDraft, want3d, setWant3d, tagTool, setTagTool, tagTick, bumpTags, openTag,
    measureTool, setMeasureTool, measureFocus, setMeasureFocus, measureTick, bumpMeasures, openMeasurement,
  }
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
