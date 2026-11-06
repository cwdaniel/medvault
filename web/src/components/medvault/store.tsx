"use client"

// App-wide state: which study/series/image is open, viewer settings, and the polling of
// jobs/status. Components read it with useMV().

import * as React from "react"
import { toast } from "sonner"
import {
  api, enc, seriesUrl,
  type Finding, type Job, type SegResult, type SeriesDetail, type Status, type Study, type StudySummary,
} from "@/lib/api"

export type View =
  | { kind: "empty" } | { kind: "study" } | { kind: "chat" }
  | { kind: "compare"; setId?: number } | { kind: "report"; reportId?: number }
export type Dialogs = "profile" | "details" | "import" | null
export type Tab = "notes" | "organs" | "ask" | "info"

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
  openStudy: (uid: string, keepSeries?: boolean) => Promise<void>
  openSeries: (uid: string, keepIdx?: boolean) => Promise<void>
  openChat: () => void
  openCompare: (setId?: number) => void
  openReport: (reportId?: number) => void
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

  // refs so polling callbacks see current values without re-subscribing
  const seriesRef = React.useRef(series)
  const studyRef = React.useRef(study)
  const idxRef = React.useRef(idx)
  React.useLayoutEffect(() => { seriesRef.current = series; studyRef.current = study; idxRef.current = idx })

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
    seriesRef.current = s // setIdx clamps against it before the next render
    setSeries(s)
    setPresetRaw(s.default_preset); setWl(null)
    const n = s.info.count || 0
    const flags = visionNotes(s).filter((f) => f.title === "flag")
    setIdxRaw(keepIdx && prev != null ? prev : flags.length ? flags[0].image_index : Math.floor(n / 2))
    setOverlay((o) => o && hasOverlay(s))
  }, [])

  const openStudy = React.useCallback(async (uid: string, keepSeries = false) => {
    try {
      const st = await api<Study>(`/api/studies/${enc(uid)}`)
      const prevSeries = keepSeries ? seriesRef.current?.series_uid : null
      setStudy(st)
      setView({ kind: "study" })
      const visible = st.series.filter((s) => !s.hidden && s.num_files > 0)
      const first = prevSeries && st.series.some((s) => s.series_uid === prevSeries)
        ? prevSeries : (visible[0] || st.series[0])?.series_uid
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

  const openChat = React.useCallback(() => { setView({ kind: "chat" }) }, [])
  const openCompare = React.useCallback((setId?: number) => { setView({ kind: "compare", setId }) }, [])
  const openReport = React.useCallback((reportId?: number) => { setView({ kind: "report", reportId }) }, [])
  const closeStudy = React.useCallback(() => { setStudy(null); setSeries(null); setView({ kind: "empty" }) }, [])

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
      if (finished && studyRef.current) openStudy(studyRef.current.study_uid, true)
      else if (studyRef.current && js.some((j) => j.status === "running")) reloadSeries()
    }
    loadStatus(); loadJobs()
    const a = setInterval(loadJobs, 2500), b = setInterval(loadStatus, 20000)
    return () => { alive = false; clearInterval(a); clearInterval(b) }
  }, [openStudy, reloadSeries, reloadStudies])

  // an address ending in #chat opens the chat (on load, or when typed later); #study/<uid>[/<series>[/3d]]
  // opens a study (and series, optionally straight in 3D); #compare[/<set id>]
  // opens the Compare view (the view itself reads an optional /<mode>/<plane>/<slice> tail) and
  // #report[s][/<id>] the Reports view
  const started = React.useRef(false)
  React.useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash
      const num = (s?: string) => (s && /^\d+$/.test(s) ? Number(s) : undefined)
      const [head, id] = h.slice(1).split("/")
      if (h === "#chat") { started.current = true; openChat() }
      else if (head === "compare") { started.current = true; openCompare(num(id)) }
      else if (head === "report" || head === "reports") { started.current = true; openReport(num(id)) }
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
  }, [openChat, openCompare, openReport, openStudy, openSeries])
  // otherwise open the newest study on first load
  React.useEffect(() => {
    if (started.current || view.kind !== "empty" || !studies.length) return
    started.current = true
    openStudy(studies[0].study_uid)
  }, [studies, view.kind, openStudy])

  const value: MV = {
    status, studies, jobs, view, study, series, idx, preset, wl, overlay, marks, focusFid, tab, dialog,
    setIdx, setPreset, setWl, setOverlay, setMarks, setFocusFid, setTab, setDialog,
    openStudy, openSeries, openChat, openCompare, openReport, compareTick, reloadSeries, reloadStudies, closeStudy,
  }
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
