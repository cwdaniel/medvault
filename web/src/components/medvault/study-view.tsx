"use client"

// One study: header, then resizable panels —
//   top:    AI summary | series thumbnails
//   bottom: image viewer | side panel (notes / organs / ask / info)
// Panel sizes are remembered in this browser (useDefaultLayout + localStorage).

import * as React from "react"
import { useDefaultLayout, usePanelRef } from "react-resizable-panels"
import { Columns2Icon, PrinterIcon, SparklesIcon, Trash2Icon, PencilIcon, UserRoundPenIcon } from "lucide-react"
import { toast } from "sonner"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { api, enc, fmtDate, post, type Study } from "@/lib/api"
import type { Candidate } from "@/lib/compare-api"
import { cn } from "@/lib/utils"
import { useIsMobile } from "@/hooks/use-mobile"
import { usePeople, type Person } from "./people"
import { useMV } from "./store"
import { Viewer } from "./viewer"
import { RichText } from "./rich-text"
import { SidePanel } from "./side-panel"

const storage = typeof window !== "undefined" ? window.localStorage : undefined

function useLayout(id: string) {
  return useDefaultLayout({ id, storage })
}

function StudyHeader() {
  const { study, series, setDialog, closeStudy, reloadStudies, openCompare, bumpTags } = useMV()
  const { me, person } = usePeople()
  // pairs of same-type scans across dates; the button shows when one includes a series of this study
  const [cands, setCands] = React.useState<{ study: string; list: Candidate[] } | null>(null)
  const studyUid = study?.study_uid
  React.useEffect(() => {
    if (!studyUid) return
    let alive = true
    api<Candidate[]>("/api/compare/candidates").then((c) => alive && setCands({ study: studyUid, list: c })).catch(() => {})
    return () => { alive = false }
  }, [studyUid])
  if (!study) return null
  const mine = new Set(study.series.map((s) => s.series_uid))
  const uidsOf = (c: Candidate) => [c.reference_series_uid, ...c.earlier_series_uids]
  const matches = cands?.study === study.study_uid ? cands.list.filter((c) => uidsOf(c).some((u) => mine.has(u))) : []
  const match = matches.find((c) => series && uidsOf(c).includes(series.series_uid)) ?? matches[0]
  const analyze = async () => {
    try { await post("/api/analyze", { study_uid: study.study_uid }); toast.success("AI queued — results fill in as each series finishes") }
    catch (e) { toast.error((e as Error).message) }
  }
  const remove = async () => {
    // fresh count: tags may have been added since the study was opened
    const n = await api<Study>(`/api/studies/${enc(study.study_uid)}`).then((s) => s.tag_count ?? 0).catch(() => study.tag_count ?? 0)
    const tags = n ? ` Its ${n} tag${n === 1 ? "" : "s"} (notes and questions for your doctor) will be deleted too.` : ""
    if (!confirm(`Remove this study and its copied images from MedVault?${tags} (Your CD is not affected.)`)) return
    await api(`/api/studies/${enc(study.study_uid)}`, { method: "DELETE" })
    closeStudy(); reloadStudies(); bumpTags()
  }
  const others = me.profiles.filter((p) => p.id !== person.id)
  const move = async (to: Person) => {
    if (!confirm(`Move this study from ${person.name} to ${to.name}? Tags and measurements go along. The AI's notes on it, comparisons with ${person.name}'s other scans and its places in ${person.name}'s reports are deleted.`)) return
    try {
      await post(`/api/studies/${enc(study.study_uid)}/move`, { profile_id: to.id })
      toast.success(`Moved to ${to.name}. Open ${to.name} and run the AI on it for new notes.`)
      closeStudy(); reloadStudies(); bumpTags()
    } catch (e) { toast.error((e as Error).message) }
  }
  return (
    <div className="no-print flex flex-wrap items-start gap-3 border-b px-4 py-3 lg:px-6">
      <div className="min-w-0 flex-1">
        <div className="text-sm text-muted-foreground">
          {fmtDate(study.study_date)} · {study.patient_name}
          {study.patient_line && ` · ${study.patient_line}`} · {study.series.length} series · from {study.source}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
          {study.reason
            ? <span>Reason: <b className="font-medium">{study.reason}</b></span>
            : <span className="text-muted-foreground">No reason for visit entered.</span>}
          {study.clinical_notes && <Badge variant="secondary">doctor&apos;s notes added</Badge>}
          <Button size="xs" variant="link" className="h-auto px-0 text-info" onClick={() => setDialog("details")}>
            <PencilIcon /> {study.reason || study.clinical_notes ? "Edit" : "Add"} visit details
          </Button>
        </div>
      </div>
      <div className="flex items-center gap-2">
        {match && (
          <Button variant="outline" onClick={() => openCompare(match.existing_set_id ?? undefined)}
            title={`Line this study up with the same scans from other dates (${match.label})`}>
            <Columns2Icon /> Compare with other dates
          </Button>
        )}
        <Button onClick={analyze} className="bg-info text-black hover:bg-info/85"><SparklesIcon /> Run AI on this study</Button>
        {study.summary && <Button variant="outline" onClick={() => window.print()}><PrinterIcon /> Print summary</Button>}
        {others.length > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger render={<Button variant="ghost" size="icon" title="Move this study to another person" />}><UserRoundPenIcon /></DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56">
              {others.map((p) => <DropdownMenuItem key={p.id} onClick={() => move(p)}>Move to {p.name}</DropdownMenuItem>)}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        <Button variant="ghost" size="icon" title="Remove this study from MedVault" onClick={remove}><Trash2Icon /></Button>
      </div>
    </div>
  )
}

function Summary() {
  const { study } = useMV()
  if (!study) return null
  return (
    <div className="h-full overflow-auto p-4 print:overflow-visible">
      <div className="mb-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">AI summary</div>
      {study.summary
        ? <div className="text-[13.5px] leading-relaxed whitespace-pre-wrap"><RichText text={study.summary} /></div>
        : <p className="text-sm text-muted-foreground">No AI summary yet. Click <b>Run AI on this study</b> — results fill in as each series finishes.</p>}
    </div>
  )
}

function SeriesStrip({ row = false }: { row?: boolean }) {
  const { study, series, openSeries } = useMV()
  // desktop: how many series sit below the visible part of the panel (it is easy to miss that
  // the panel scrolls or that the divider under it can be dragged down)
  const boxRef = React.useRef<HTMLDivElement>(null)
  const [below, setBelow] = React.useState(0)
  React.useEffect(() => {
    const box = boxRef.current
    if (row || !box) return
    const count = () => {
      const bottom = box.getBoundingClientRect().bottom
      setBelow(Array.from(box.querySelectorAll("[data-series]"))
        .filter((b) => b.getBoundingClientRect().top + 40 > bottom).length)
    }
    count()
    const ro = new ResizeObserver(count)
    ro.observe(box)
    box.addEventListener("scroll", count)
    return () => { ro.disconnect(); box.removeEventListener("scroll", count) }
  }, [row, study])
  if (!study) return null
  return (
    <div ref={boxRef} className={row ? "p-3" : "relative h-full overflow-auto p-3"}>
      <div className="mb-2 px-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">
        Series · {study.series.length}{row && " — tap one to view it"}
      </div>
      <div className={row ? "flex snap-x gap-2.5 overflow-x-auto pb-1" : "grid grid-cols-[repeat(auto-fill,minmax(118px,1fr))] gap-2.5"}>
        {study.series.map((s) => (
          <button key={s.series_uid} data-series title={s.description || ""} onClick={() => openSeries(s.series_uid)}
            className={cn("relative rounded-lg border-2 border-transparent bg-card p-1 text-left transition-colors hover:border-muted-foreground/40",
              row && "w-28 shrink-0 snap-start",
              series?.series_uid === s.series_uid && "border-info hover:border-info", s.hidden && "opacity-40")}>
            {!!s.flags && <Badge className="absolute top-2 right-2 h-4 bg-flag/90 px-1.5 text-[10px] text-black">{s.flags}</Badge>}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img loading="lazy" src={`/api/series/${enc(s.series_uid)}/thumb`} alt="" className="block h-20 w-full rounded bg-black object-contain" />
            <div className="mt-1 truncate text-[11px]">{s.description || "Series"}</div>
            <div className="text-[10px] text-muted-foreground">{s.modality} · {s.num_files} file{s.num_files === 1 ? "" : "s"}{s.seg ? " · organs" : ""}</div>
          </button>
        ))}
      </div>
      {below > 0 && (
        <button type="button" onClick={() => boxRef.current?.scrollBy({ top: boxRef.current.clientHeight * 0.8, behavior: "smooth" })}
          className="sticky bottom-0 mt-2 w-full rounded-md border bg-background/95 px-2 py-1 text-[12px] text-muted-foreground shadow-sm hover:text-foreground">
          ↓ {below} more series — scroll, or drag the divider below down
        </button>
      )}
    </div>
  )
}

const DISCLAIMER = "AI output from research models — it misses things and invents things. The radiologist’s report is the reference; use this to prepare questions for your doctor."

/** Phones: one scrolling page instead of resizable panes that would each be a few px wide. */
function MobileStudyView() {
  const { series } = useMV()
  return (
    <div className="h-full min-h-0 overflow-y-auto">
      <StudyHeader />
      <div className="no-print border-b"><SeriesStrip row /></div>
      <div className="no-print h-[75svh] border-b"><Viewer key={series?.series_uid ?? "none"} /></div>
      <div className="no-print h-[70svh] border-b"><SidePanel /></div>
      <div className="border-b"><Summary /></div>
      <div className="no-print px-4 py-2 text-[11.5px] text-muted-foreground">{DISCLAIMER}</div>
    </div>
  )
}

export function StudyView() {
  const mobile = useIsMobile()
  return mobile ? <MobileStudyView /> : <DesktopStudyView />
}

function DesktopStudyView() {
  const { series, tagDraft, tagFocus } = useMV()
  // a tag card (Tags tab) opening must be visible: re-open the side panel if it was collapsed
  const sideRef = usePanelRef()
  const card = !!tagDraft || tagFocus != null
  React.useEffect(() => {
    if (!card) return
    if (sideRef.current?.isCollapsed()) sideRef.current.expand()
  }, [card, sideRef])
  const v = useLayout("mv-study-v"), top = useLayout("mv-study-top"), work = useLayout("mv-study-work")
  return (
    <div className="flex h-full min-h-0 flex-col">
      <StudyHeader />
      <ResizablePanelGroup orientation="vertical" id="mv-study-v" className="min-h-0 flex-1" {...v}>
        <ResizablePanel id="top" defaultSize="30%" minSize="8%" collapsible>
          <ResizablePanelGroup orientation="horizontal" id="mv-study-top" {...top}>
            <ResizablePanel id="summary" defaultSize="55%" minSize="15%"><Summary /></ResizablePanel>
            <ResizableHandle withHandle className="no-print" />
            <ResizablePanel id="strip" minSize="15%" className="no-print"><SeriesStrip /></ResizablePanel>
          </ResizablePanelGroup>
        </ResizablePanel>
        <ResizableHandle withHandle className="no-print" />
        <ResizablePanel id="work" minSize="30%" className="no-print">
          <ResizablePanelGroup orientation="horizontal" id="mv-study-work" {...work}>
            <ResizablePanel id="viewer" minSize="30%"><Viewer key={series?.series_uid ?? "none"} /></ResizablePanel>
            <ResizableHandle withHandle />
            <ResizablePanel id="side" defaultSize="30%" minSize="15%" collapsible panelRef={sideRef}><SidePanel /></ResizablePanel>
          </ResizablePanelGroup>
        </ResizablePanel>
      </ResizablePanelGroup>
      <div className="no-print border-t px-4 py-2 text-[11.5px] text-muted-foreground lg:px-6">
        {DISCLAIMER}
      </div>
    </div>
  )
}
