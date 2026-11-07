"use client"

// The Fly view's side panel: saved views (Save, list, click to fly back, rename, delete, "Open on
// <other date>", Add to report…) and this scan's measurements (click to frame it, Add to report…,
// delete). Adding a view or a 3D-only measurement to a report takes a picture of it first (spec
// decision 2); the Fly view does the capturing (`capture`).

import * as React from "react"
import { CalendarClockIcon, CheckIcon, LoaderIcon, PencilIcon, PlusIcon, RulerIcon, Trash2Icon, VideoIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { measureColor, measureName, valueLine, type Measurement } from "@/lib/measure-api"
import {
  MAX_VIEW_NAME, addReportItem, deleteCapture, viewTargets,
  type Capture, type SavedView, type ViewTarget,
} from "@/lib/views-api"
import { post } from "@/lib/api"
import { cn } from "@/lib/utils"
import { AddToReportButton } from "../add-to-report"

/** add a view / measurement item with its picture; if the report has it already, its picture is
 * replaced by the new one (re-capture; the server deletes the old picture once no report item
 * shows it) */
export async function addWithPicture(rid: number, item: { kind: "view"; view_id: number } | { kind: "measurement"; measurement_id: number }, cap: Capture | null) {
  let r: { id: number; already?: boolean }
  try {
    r = await addReportItem(rid, { ...item, ...(cap ? { capture_id: cap.id } : {}) })
  } catch (e) {
    if (cap) await deleteCapture(cap.id).catch(() => {}) // no orphan picture
    throw e
  }
  if (r.already) {
    if (cap) {
      try {
        await post(`/api/reports/${rid}/items/${r.id}`, { capture_id: cap.id }, "PUT")
      } catch (e) {
        await deleteCapture(cap.id).catch(() => {}) // no orphan picture
        throw e
      }
    }
    return cap ? "Already in that report — its picture was replaced by this one" : "Already in that report"
  }
}

function ViewRow({ v, current, onOpen, onRename, onDelete, onOpenOn, capture }: {
  v: SavedView
  current: boolean
  onOpen: () => void
  onRename: (name: string) => Promise<void>
  onDelete: () => void
  onOpenOn: (t: ViewTarget) => void
  capture: () => Promise<Capture>
}) {
  const [edit, setEdit] = React.useState<string | null>(null)
  const [targets, setTargets] = React.useState<ViewTarget[] | null>(null)
  React.useEffect(() => {
    let alive = true
    viewTargets(v.id).then((t) => alive && setTargets(t)).catch(() => alive && setTargets([]))
    return () => { alive = false }
  }, [v.id])
  const save = async () => {
    if (edit === null) return
    const n = edit.trim()
    if (!n || n === v.name) { setEdit(null); return }
    try { await onRename(n); setEdit(null) } catch (e) { toast.error((e as Error).message) }
  }
  return (
    <div className={cn("grid gap-1 rounded-md border bg-card p-2", current && "border-info/70")}>
      {edit === null ? (
        <div className="flex items-center gap-1">
          <button className="min-w-0 flex-1 truncate text-left text-[13px] font-medium hover:text-info" onClick={onOpen} title="Fly back to this view">
            <VideoIcon className="mr-1 inline size-3.5 align-[-2px] text-muted-foreground" />{v.name}
          </button>
          <Button size="icon-xs" variant="ghost" title="Rename" onClick={() => setEdit(v.name)}><PencilIcon /></Button>
          <Button size="icon-xs" variant="ghost" className="text-muted-foreground hover:text-destructive" title="Delete this view" onClick={onDelete}><Trash2Icon /></Button>
        </div>
      ) : (
        <div className="flex items-center gap-1">
          <Input autoFocus className="h-7 text-[13px]" maxLength={MAX_VIEW_NAME} value={edit} aria-label="View name"
            onChange={(e) => setEdit(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") save(); if (e.key === "Escape") { e.stopPropagation(); setEdit(null) } }} />
          <Button size="icon-xs" variant="ghost" title="Save the name" onClick={save}><CheckIcon /></Button>
          <Button size="icon-xs" variant="ghost" title="Cancel" onClick={() => setEdit(null)}><XIcon /></Button>
        </div>
      )}
      {targets?.map((t) => (
        <Button key={t.series_uid} size="xs" variant="ghost" className="justify-self-start px-1 text-info" onClick={() => onOpenOn(t)}
          title={`${t.description ?? "Scan"} · mapped through the comparison, so the position is approximate`}>
          <CalendarClockIcon /> Open on {t.date || "the other date"}
        </Button>
      ))}
      <AddToReportButton compact label="Add to report…" className="justify-self-start" heading="Add this view to a report"
        description="A picture of the view is taken now and goes in the report with its name; you can open it in Fly from there."
        send={async (rid) => addWithPicture(rid, { kind: "view", view_id: v.id }, await capture())} />
    </div>
  )
}

export function ViewsPanel({ views, currentView, measures, selected, canSave, onSave, onOpen, onRename, onDelete, onOpenOn,
  captureView, onSelectMeasure, onDeleteMeasure, captureMeasure, onClose }: {
  views: SavedView[] | null
  currentView: number | null
  measures: Measurement[]
  selected: number | null
  canSave: boolean
  onSave: (name: string) => Promise<void>
  onOpen: (v: SavedView) => void
  onRename: (v: SavedView, name: string) => Promise<void>
  onDelete: (v: SavedView) => void
  onOpenOn: (v: SavedView, t: ViewTarget) => void
  captureView: (v: SavedView) => Promise<Capture>
  onSelectMeasure: (m: Measurement) => void
  onDeleteMeasure: (m: Measurement) => void
  /** a picture for a 3D-only measurement (null: it has its own 2D picture) */
  captureMeasure: (m: Measurement) => Promise<Capture | null>
  onClose: () => void
}) {
  const [name, setName] = React.useState<string | null>(null)
  const [saving, setSaving] = React.useState(false)
  const save = async () => {
    if (name === null || !name.trim()) return
    setSaving(true)
    try { await onSave(name.trim()); setName(null) } catch (e) { toast.error((e as Error).message) } finally { setSaving(false) }
  }
  return (
    <aside className="pointer-events-auto absolute top-2 right-2 bottom-8 z-10 flex w-72 flex-col overflow-hidden rounded-lg border bg-popover/95 text-popover-foreground shadow-lg backdrop-blur"
      aria-label="Saved views and measurements" onKeyDown={(e) => e.stopPropagation()}>
      <div className="flex items-center gap-2 border-b px-3 py-2">
        <b className="flex-1 text-sm">Views &amp; measurements</b>
        <Button size="icon-xs" variant="ghost" onClick={onClose} title="Close"><XIcon /></Button>
      </div>
      <div className="grid min-h-0 flex-1 content-start gap-3 overflow-auto p-2.5">
        <section className="grid gap-1.5" aria-labelledby="fly-views-h">
          <div className="flex items-center gap-2">
            <h3 id="fly-views-h" className="flex-1 text-[13px] font-semibold">Saved views</h3>
            {name === null && <Button size="xs" variant="outline" disabled={!canSave} onClick={() => setName(`View ${(views?.length ?? 0) + 1}`)}><PlusIcon /> Save view</Button>}
          </div>
          {name !== null && (
            <div className="grid gap-1.5 rounded-md border border-info/50 p-2">
              <label className="text-xs text-muted-foreground" htmlFor="fly-view-name">Name this view (the cameras, layout, cut and what is shown)</label>
              <Input id="fly-view-name" autoFocus maxLength={MAX_VIEW_NAME} value={name} onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter") save(); if (e.key === "Escape") { e.stopPropagation(); setName(null) } }} />
              <div className="flex gap-1.5">
                <Button size="xs" onClick={save} disabled={saving || !name.trim()}>{saving && <LoaderIcon className="animate-spin" />} Save</Button>
                <Button size="xs" variant="ghost" onClick={() => setName(null)}>Cancel</Button>
              </div>
            </div>
          )}
          {views === null && <div className="flex items-center gap-1.5 text-xs text-muted-foreground"><LoaderIcon className="size-3 animate-spin" /> Loading…</div>}
          {views && !views.length && name === null && (
            <p className="text-xs text-muted-foreground">No saved views on this scan yet. Fly to a spot, set up the views, then <b>Save view</b> to come back to it — or open it on your other scan date.</p>
          )}
          {views?.map((v) => (
            <ViewRow key={v.id} v={v} current={v.id === currentView} onOpen={() => onOpen(v)} onRename={(n) => onRename(v, n)}
              onDelete={() => onDelete(v)} onOpenOn={(t) => onOpenOn(v, t)} capture={() => captureView(v)} />
          ))}
        </section>
        <section className="grid gap-1.5" aria-labelledby="fly-measures-h">
          <h3 id="fly-measures-h" className="text-[13px] font-semibold">Measurements on this scan</h3>
          {!measures.length && <p className="text-xs text-muted-foreground">None yet. Pick a tool from <b>Measure</b> in the toolbar and click on what you see.</p>}
          {measures.map((m) => (
            <div key={m.id} className={cn("grid gap-1 rounded-md border bg-card p-2", m.id === selected && "border-info/70")}>
              <div className="flex items-start gap-1.5">
                <span className="mt-1 size-2.5 shrink-0 rounded-full" style={{ background: measureColor(m) }} />
                <button className="min-w-0 flex-1 text-left" onClick={() => onSelectMeasure(m)} title="Show it (F frames it)">
                  <div className="truncate text-[13px] font-medium"><RulerIcon className="mr-1 inline size-3 align-[-1px] text-muted-foreground" />{measureName(m)}</div>
                  <div className="text-[12px] tabular-nums">{valueLine(m)}</div>
                  {m.note && <div className="text-[11px] text-flag">{m.note}</div>}
                </button>
                <Button size="icon-xs" variant="ghost" className="text-muted-foreground hover:text-destructive" title="Delete this measurement" onClick={() => onDeleteMeasure(m)}><Trash2Icon /></Button>
              </div>
              <AddToReportButton compact label="Add to report…" className="justify-self-start" heading="Add this measurement to a report"
                description="It prints with its numbers, how precise they are, and a picture (taken now from this view when it was measured in 3D)."
                send={async (rid) => addWithPicture(rid, { kind: "measurement", measurement_id: m.id }, await captureMeasure(m))} />
            </div>
          ))}
        </section>
      </div>
    </aside>
  )
}
