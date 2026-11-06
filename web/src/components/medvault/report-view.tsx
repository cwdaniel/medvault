"use client"

// Reports: the slices the patient collects for a doctor's appointment, exported as a PDF.
//   left:  the list of reports (new / delete, item counts)
//   right: the selected report: title, "about this appointment", the item cards, Download PDF
// Panel sizes are remembered in this browser (useDefaultLayout).

import * as React from "react"
import { useDefaultLayout } from "react-resizable-panels"
import {
  ArrowDownIcon, ArrowUpIcon, CircleAlertIcon, DownloadIcon, FilePlusIcon, LoaderIcon, RotateCcwIcon, Trash2Icon,
} from "lucide-react"
import { toast } from "sonner"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { api, fmtDate, post } from "@/lib/api"
import {
  DISCLAIMER, KIND_BADGE, QUALITY, diffUrl, imageUrl, needsPrepareAgain, reportPdfUrl, setUrl,
  type CompareSet, type Member, type Report, type ReportItem,
} from "@/lib/compare-api"
import { cn } from "@/lib/utils"
import { RichText } from "./rich-text"
import { useMV } from "./store"

const storage = typeof window !== "undefined" ? window.localStorage : undefined
const useLayout = (id: string) => useDefaultLayout({ id, storage })

const THUMB = 256
const flagged = (v: unknown) => v === true || v === 1

// ---- one thumbnail --------------------------------------------------------------------------------

function Thumb({ src, diff, date, seq, scanner, tone }: {
  src: string; diff?: string; date: string; seq: string; scanner: string; tone: "older" | "newer"
}) {
  return (
    <figure className="w-40 shrink-0">
      <div className="relative aspect-square overflow-hidden rounded-md bg-black">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={src} alt={`${date} ${seq} ${scanner}`} loading="lazy" className="absolute inset-0 size-full object-contain" />
        {diff && (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={diff} alt="" loading="lazy" className="absolute inset-0 size-full object-contain" />
        )}
      </div>
      <figcaption className="mt-1 text-[11px] leading-snug">
        <div className={cn("font-medium tabular-nums", tone === "older" ? "text-info" : "text-flag")}>{date} <span className="font-normal opacity-75">({tone})</span></div>
        <div className="break-words">{seq}</div>
        <div className="text-muted-foreground">{scanner || "scanner unknown"}</div>
      </figcaption>
    </figure>
  )
}

// ---- one item ------------------------------------------------------------------------------------

function ItemCard({ item, index, count, onMove, onRemove, onSave }: {
  item: ReportItem; index: number; count: number
  onMove: (d: -1 | 1) => void; onRemove: () => void; onSave: (note: string | null) => Promise<void>
}) {
  const { compareTick } = useMV()
  const [nonce, setNonce] = React.useState(0)
  const [got, setGot] = React.useState<{ id: number; set: CompareSet | null } | null>(null)
  React.useEffect(() => {
    let alive = true
    api<CompareSet>(setUrl(item.set_id))
      .then((s) => alive && setGot({ id: item.set_id, set: s }))
      .catch(() => alive && setGot({ id: item.set_id, set: null }))
    return () => { alive = false }
  }, [item.set_id, compareTick, nonce])
  const set = got?.id === item.set_id ? got.set : undefined // undefined = loading, null = gone
  const [note, setNote] = React.useState(item.note || "")
  const [busy, setBusy] = React.useState(false)

  const heading = [set?.seq || "Comparison", item.plane !== "image" ? item.plane : null, `position ${item.image_index + 1}`]
    .filter(Boolean).join(" · ")

  const prepareAgain = async () => {
    setBusy(true)
    try {
      await post(`${setUrl(item.set_id)}/prepare`, {})
      toast.success("Preparing this comparison again — it will refresh when done.")
      setNonce((x) => x + 1)
    } catch (e) { toast.error((e as Error).message) } finally { setBusy(false) }
  }
  const prepareBtn = (cls?: string) => (
    <Button size="xs" variant="outline" className={cls} disabled={busy} onClick={prepareAgain}>
      {busy ? <LoaderIcon className="animate-spin" /> : <RotateCcwIcon />} Prepare again
    </Button>
  )

  let visual: React.ReactNode = null
  let warn: React.ReactNode = null
  if (set === undefined) {
    visual = <div className="flex items-center gap-2 text-sm text-muted-foreground"><LoaderIcon className="size-4 animate-spin" /> Loading…</div>
  } else if (set === null) {
    visual = <p className="text-sm text-muted-foreground">This comparison is no longer available.</p>
  } else {
    const byUid = new Map(set.members.map((m) => [m.series_uid, m]))
    const olds = item.earlier_series_uids.map((u) => byUid.get(u)).filter((m): m is Member => !!m)
    const waiting = olds.some((m) => m.status === "queued" || m.status === "preparing")
    const failed = olds.find((m) => m.status === "error")
    if (!olds.length) {
      visual = <p className="text-sm text-muted-foreground">This comparison is no longer available.</p>
    } else if (waiting) {
      visual = (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <LoaderIcon className="size-4 animate-spin text-info" /> Preparing this comparison… (it updates when ready)
        </p>
      )
    } else if (failed || olds.some((m) => !m.info)) {
      visual = (
        <div className="flex flex-wrap items-center gap-2 text-sm text-destructive">
          <span>This comparison couldn&apos;t be prepared{failed?.message ? `: ${failed.message}` : "."}</span>
          {prepareBtn("ml-auto")}
        </div>
      )
    } else {
      const newest = olds[olds.length - 1]
      const info = newest.info!
      const al = flagged(item.aligned), nm = flagged(item.normalized)
      const px = (series: string, earlier: string) => imageUrl(item.set_id, {
        series, earlier, plane: item.plane, i: item.image_index, aligned: al, normalized: nm,
        wc: item.wc, ww: item.ww, size: THUMB,
      })
      visual = (
        <div>
          <div className="flex flex-wrap gap-3">
            {olds.map((m) => (
              <Thumb key={m.series_uid} tone="older" src={px(m.series_uid, m.series_uid)}
                date={fmtDate(m.info!.mov_date)} seq={m.info!.mov_label || ""} scanner={m.info!.mov_scanner} />
            ))}
            <Thumb tone="newer" src={px(set.reference_series_uid, newest.series_uid)}
              diff={item.mode === "diff" ? diffUrl(item.set_id, { earlier: newest.series_uid, plane: item.plane, i: item.image_index }) : undefined}
              date={fmtDate(info.ref_date)} seq={info.seq_label} scanner={info.ref_scanner} />
          </div>
          {item.mode === "diff" && (
            <p className="mt-1.5 text-[11px] text-muted-foreground">
              Difference (newer − older) drawn over the newer image: <span className="text-[rgb(90,150,235)]">blue = older brighter</span>,{" "}
              <span className="text-[rgb(255,90,90)]">red = newer brighter</span>; no colour = little or no change.
            </p>
          )}
          {item.mode === "overlay" && (
            <p className="mt-1.5 text-[11px] text-muted-foreground">
              Saved as an overlay (older on top of newer); the PDF shows it blended. Thumbnails here show the two dates side by side.
            </p>
          )}
        </div>
      )
      const q = olds.map((m) => ({ m, s: m.quality_state ?? "may_be_off" })).find((x) => x.s === "may_be_off" || x.s === "off")
      if (q) {
        warn = (
          <div className="flex flex-wrap items-center gap-2 rounded-md border border-flag/40 bg-flag/10 px-2 py-1.5 text-xs text-flag">
            <CircleAlertIcon className="size-4 shrink-0" />
            <span className="font-medium">{QUALITY[q.s].text}</span>
            {q.m.quality_note && <span>{q.m.quality_note}</span>}
            {olds.some(needsPrepareAgain) && prepareBtn("ml-auto")}
          </div>
        )
      }
    }
  }

  return (
    <article className="grid gap-3 rounded-lg border bg-card p-3">
      <div className="flex items-start gap-2">
        <div className="grid flex-1 gap-1">
          <h3 className="text-sm font-semibold">{heading}</h3>
          {set && KIND_BADGE[set.kind] && (
            <Badge variant="outline" className="h-auto w-fit border-flag/40 py-0 text-left text-[10px] whitespace-normal text-flag">{KIND_BADGE[set.kind]}</Badge>
          )}
        </div>
        <Button size="icon-xs" variant="ghost" title="Move up" disabled={index === 0} onClick={() => onMove(-1)}><ArrowUpIcon /></Button>
        <Button size="icon-xs" variant="ghost" title="Move down" disabled={index === count - 1} onClick={() => onMove(1)}><ArrowDownIcon /></Button>
        <Button size="icon-xs" variant="ghost" title="Remove from report" onClick={onRemove}><Trash2Icon /></Button>
      </div>
      {visual}
      {warn}
      {item.ai_text && (
        <div className="rounded-md border p-2 text-[13px] leading-relaxed">
          <div className="mb-1 text-[11px] text-muted-foreground">AI-assisted description (not a diagnosis)</div>
          <div className="whitespace-pre-wrap"><RichText text={item.ai_text} /></div>
        </div>
      )}
      <div className="grid gap-1">
        <Label htmlFor={`mv-item-note-${item.id}`} className="text-xs text-muted-foreground">My note</Label>
        <Textarea id={`mv-item-note-${item.id}`} rows={2} value={note} placeholder="e.g. Is this spot new since 2024?"
          onChange={(e) => setNote(e.target.value)}
          onBlur={() => { if (note.trim() !== (item.note || "").trim()) onSave(note.trim() || null) }} />
      </div>
    </article>
  )
}

// ---- the selected report --------------------------------------------------------------------------

function ReportEditor({ report, reload }: { report: Report; reload: () => void }) {
  const [title, setTitle] = React.useState(report.title)
  const [appt, setAppt] = React.useState(report.appointment || "")
  const items = React.useMemo(() => report.items || [], [report.items])

  const save = async (fields: { title?: string; appointment?: string | null }) => {
    try {
      await post(`/api/reports/${report.id}`, fields, "PUT")
      toast.success("Saved", { duration: 1200 })
      reload()
    } catch (e) { toast.error((e as Error).message) }
  }
  const saveItem = async (id: number, note: string | null) => {
    try { await post(`/api/reports/${report.id}/items/${id}`, { note }, "PUT"); toast.success("Saved", { duration: 1200 }); reload() }
    catch (e) { toast.error((e as Error).message) }
  }
  const move = async (k: number, d: -1 | 1) => {
    const ids = items.map((x) => x.id)
    ;[ids[k], ids[k + d]] = [ids[k + d], ids[k]]
    try { await post(`/api/reports/${report.id}/order`, { item_ids: ids }); reload() }
    catch (e) { toast.error((e as Error).message) }
  }
  const remove = async (id: number) => {
    if (!confirm("Remove this slice from the report? The comparison itself is not affected.")) return
    try { await api(`/api/reports/${report.id}/items/${id}`, { method: "DELETE" }); reload() }
    catch (e) { toast.error((e as Error).message) }
  }

  return (
    <div className="h-full overflow-auto">
      <div className="mx-auto grid max-w-4xl gap-4 p-4">
        <div className="flex flex-wrap items-end gap-3">
          <div className="grid min-w-60 flex-1 gap-1">
            <Label htmlFor="mv-report-title" className="text-xs text-muted-foreground">Report title</Label>
            <Input id="mv-report-title" value={title} onChange={(e) => setTitle(e.target.value)}
              onBlur={() => {
                if (!title.trim()) { setTitle(report.title); return }
                if (title.trim() !== report.title) save({ title: title.trim() })
              }} />
          </div>
          {items.length ? (
            <Button nativeButton={false} render={<a href={reportPdfUrl(report.id)} download />}><DownloadIcon /> Download PDF</Button>
          ) : (
            <Button disabled title="Add at least one slice first"><DownloadIcon /> Download PDF</Button>
          )}
        </div>
        {!items.length && <p className="-mt-2 text-xs text-muted-foreground">Add at least one slice to download the PDF.</p>}

        <div className="grid gap-1">
          <Label htmlFor="mv-report-appt" className="text-xs text-muted-foreground">About this appointment / my questions</Label>
          <Textarea id="mv-report-appt" rows={3} value={appt} placeholder="e.g. Neurology, 12 March. Is the spot on the left new?"
            onChange={(e) => setAppt(e.target.value)}
            onBlur={() => { if (appt.trim() !== (report.appointment || "").trim()) save({ appointment: appt.trim() || null }) }} />
        </div>

        {!items.length ? (
          <div className="rounded-lg border border-dashed p-6 text-center text-sm leading-relaxed text-muted-foreground">
            No slices in this report yet. Open <b>Compare over time</b>, find the slice you want to show, and press <b>Add to report</b>.
          </div>
        ) : (
          <div className="grid gap-3">
            {items.map((it, k) => (
              <ItemCard key={it.id} item={it} index={k} count={items.length}
                onMove={(d) => move(k, d)} onRemove={() => remove(it.id)} onSave={(n) => saveItem(it.id, n)} />
            ))}
          </div>
        )}
        <p className="border-t pt-3 text-[11.5px] text-muted-foreground">{DISCLAIMER}</p>
      </div>
    </div>
  )
}

function Selected({ id, onChanged }: { id: number; onChanged: () => void }) {
  const [got, setGot] = React.useState<{ id: number; r: Report | null; err?: string } | null>(null)
  const [nonce, setNonce] = React.useState(0)
  React.useEffect(() => {
    let alive = true
    api<Report>(`/api/reports/${id}`)
      .then((r) => alive && setGot({ id, r }))
      .catch((e) => alive && setGot({ id, r: null, err: (e as Error).message }))
    return () => { alive = false }
  }, [id, nonce])
  const reload = React.useCallback(() => { setNonce((x) => x + 1); onChanged() }, [onChanged])
  if (!got || got.id !== id) {
    return <div className="flex items-center gap-2 p-6 text-sm text-muted-foreground"><LoaderIcon className="size-4 animate-spin" /> Loading…</div>
  }
  if (!got.r) return <div className="p-6 text-sm text-destructive">{got.err}</div>
  return <ReportEditor key={got.r.id} report={got.r} reload={reload} />
}

// ---- the view -------------------------------------------------------------------------------------

export function ReportView() {
  const { view, openReport } = useMV()
  const [reports, setReports] = React.useState<Report[] | null>(null)
  const [tick, setTick] = React.useState(0)
  const [creating, setCreating] = React.useState(false)
  const want = view.kind === "report" ? view.reportId : undefined

  // the list is reloaded when a report is opened, created or deleted, and once more when its
  // item count may have changed (the selected report calls back through `want`)
  React.useEffect(() => {
    let alive = true
    api<Report[]>("/api/reports").then((r) => alive && setReports(r)).catch((e) => {
      if (alive) { setReports([]); toast.error((e as Error).message) }
    })
    return () => { alive = false }
  }, [tick, want])

  const current = reports === null ? undefined : reports.find((r) => r.id === want)?.id ?? reports[0]?.id

  const create = async () => {
    setCreating(true)
    try {
      const r = await post<{ id: number }>("/api/reports", { title: `For my appointment — ${new Date().toLocaleDateString("sv")}` })
      setTick((t) => t + 1)
      openReport(r.id)
    } catch (e) { toast.error((e as Error).message) } finally { setCreating(false) }
  }
  const remove = async (r: Report) => {
    if (!confirm(`Delete the report “${r.title}”? The comparisons themselves are not affected.`)) return
    try {
      await api(`/api/reports/${r.id}`, { method: "DELETE" })
      if (current === r.id) openReport()
      setTick((t) => t + 1)
    } catch (e) { toast.error((e as Error).message) }
  }

  const layout = useLayout("mv-reports")
  return (
    <ResizablePanelGroup orientation="horizontal" id="mv-reports" className="min-h-0 flex-1" {...layout}>
      <ResizablePanel id="list" defaultSize="22%" minSize="14%" collapsible>
        <div className="h-full overflow-auto p-3">
          <div className="mb-2 flex items-center px-1">
            <span className="text-xs font-medium tracking-wide text-muted-foreground uppercase">Reports</span>
            <Button size="xs" variant="secondary" className="ml-auto" disabled={creating} onClick={create}>
              {creating ? <LoaderIcon className="animate-spin" /> : <FilePlusIcon />} New
            </Button>
          </div>
          {reports === null && <p className="flex items-center gap-1.5 px-1 text-sm text-muted-foreground"><LoaderIcon className="size-3.5 animate-spin" /> Loading…</p>}
          {reports?.length === 0 && (
            <p className="px-1 text-sm leading-relaxed text-muted-foreground">
              No reports yet. Press <b>New</b>, or use <b>Add to report</b> in Compare over time.
            </p>
          )}
          <div className="grid gap-1.5">
            {reports?.map((r) => (
              <div key={r.id} role="button" tabIndex={0} onClick={() => openReport(r.id)}
                onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openReport(r.id) } }}
                className={cn("group relative cursor-pointer rounded-lg border-2 border-transparent bg-card p-2 text-sm transition-colors hover:border-muted-foreground/40",
                  current === r.id && "border-info hover:border-info")}>
                <div className="pr-6 font-medium">{r.title}</div>
                <div className="text-xs text-muted-foreground">
                  {r.n_items ?? 0} {r.n_items === 1 ? "slice" : "slices"}
                  {r.appointment ? ` · ${r.appointment.slice(0, 40)}` : ""}
                </div>
                <Button size="icon-xs" variant="ghost" title="Delete this report"
                  className="absolute top-1.5 right-1.5 opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
                  onClick={(e) => { e.stopPropagation(); remove(r) }} onKeyDown={(e) => e.stopPropagation()}><Trash2Icon /></Button>
              </div>
            ))}
          </div>
        </div>
      </ResizablePanel>
      <ResizableHandle withHandle />
      <ResizablePanel id="report" minSize="40%">
        {current != null ? <Selected key={current} id={current} onChanged={() => setTick((t) => t + 1)} /> : (
          <div className="m-auto max-w-md p-6 text-center leading-relaxed text-muted-foreground">
            <h2 className="mb-2 text-xl font-semibold text-foreground">Reports</h2>
            <p>{reports === null ? "Loading…" : "A report collects the slices you want to show your doctor, with your notes, as a PDF. Open Compare over time and press Add to report to start one."}</p>
            <p className="mt-4 text-xs">{DISCLAIMER}</p>
          </div>
        )}
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
