"use client"

// The measurement card, at the top of the side panel's Measurements tab: the value with its
// ± precision, brightness, the X-ray scale note, "(approx.)" for one mapped from another date;
// label and colour (saved straight away, partial PUT), Delete, Add to report…, "Measure the same
// spot on <date>" (only for measurements with a 3D position: never on X-ray / fluoro), and the
// chain across dates ("2024-02-06: 12 × 8 mm → 2026-01-30: 14 × 9 mm").
// Also the Measurements tab itself (this study's measurements).

import * as React from "react"
import { CalendarClockIcon, CheckIcon, LoaderIcon, MapPinIcon, PlaneIcon, RotateCcwIcon, RulerIcon, Trash2Icon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { fmtDate, isNotFound, post } from "@/lib/api"
import {
  KIND_NAME, MAX_LABEL, chain, deleteMeasurement, getMeasurement, listMeasurements, measureColor, measureName, measureTargets,
  chainEntryText, sameSpot, updateMeasurement, valueLine,
  type ChainEntry, type Measurement, type Target,
} from "@/lib/measure-api"
import { COLOR_NAME, PALETTE } from "@/lib/tags-api"
import { cn } from "@/lib/utils"
import { AddToReportButton } from "./add-to-report"
import { useMV } from "./store"

/** "2024-02-06: 12 × 8 mm ± 1.5 mm → 2026-01-30: 14 × 9 mm ± 1.5 mm (approx.)", each entry a link
 * to that measurement */
export function ChainLine({ entries, current, onOpen, className }: {
  entries: ChainEntry[]; current?: number; onOpen?: (e: ChainEntry) => void; className?: string
}) {
  if (entries.length < 2) return null
  return (
    <p className={cn("text-xs leading-relaxed", className)}>
      <span className="text-muted-foreground">Over time: </span>
      {entries.map((e, k) => (
        <React.Fragment key={e.id}>
          {k > 0 && <span className="text-muted-foreground"> → </span>}
          {onOpen && e.id !== current ? (
            <button className="underline decoration-dotted underline-offset-2 hover:text-info" onClick={() => onOpen(e)}>
              {chainEntryText(e)}
            </button>
          ) : (
            <span className={e.id === current ? "font-semibold" : undefined}>{chainEntryText(e)}</span>
          )}
        </React.Fragment>
      ))}
    </p>
  )
}

export function MeasureCard({ id, onClose, inFly = false }: { id: number; onClose: () => void; /** shown inside Fly: no "Open in Fly" */ inFly?: boolean }) {
  const { studies, series, measureTick, bumpMeasures, setMeasureFocus, openMeasurement, openFly } = useMV()
  const [got, setGot] = React.useState<{ id: number; m: Measurement | null; err?: string } | null>(null)
  const [links, setLinks] = React.useState<{ id: number; chain: ChainEntry[]; targets: Target[] } | null>(null)
  const [retry, setRetry] = React.useState(0)
  const [labelEdit, setLabelEdit] = React.useState<string | undefined>(undefined) // undefined = shows the saved label
  const [busy, setBusy] = React.useState<string | null>(null)
  const [err, setErr] = React.useState<string | null>(null)

  React.useEffect(() => {
    let alive = true
    getMeasurement(id).then((m) => alive && setGot({ id, m }))
      .catch((e) => alive && setGot((g) => {
        if (isNotFound(e)) return { id, m: null }
        return g?.id === id && g.m ? g : { id, m: null, err: (e as Error).message || "error" } // a failed refresh keeps what is shown
      }))
    Promise.all([chain(id).catch(() => [] as ChainEntry[]), measureTargets(id).catch(() => [] as Target[])])
      .then(([c, t]) => alive && setLinks({ id, chain: c, targets: t }))
    return () => { alive = false }
  }, [id, measureTick, retry])
  const m = got?.id === id ? got.m : undefined // undefined = loading, null = deleted
  const failed = got?.id === id && !!got.err
  const lk = links?.id === id ? links : null

  const put = async (f: { label?: string | null; color?: string }) => {
    setErr(null)
    try {
      const n = await updateMeasurement(id, f)
      setGot({ id, m: n })
      if ("label" in f) setLabelEdit(undefined)
      bumpMeasures()
    } catch (e) { setErr((e as Error).message) }
  }
  const saveLabel = () => {
    if (labelEdit === undefined || !m) return
    if (labelEdit.trim() !== (m.label ?? "")) put({ label: labelEdit.trim() || null })
    else setLabelEdit(undefined)
  }
  const remove = async () => {
    if (!m || !confirm(`Delete this measurement (${valueLine(m)})? Reports that include it will say it was deleted.`)) return
    try { await deleteMeasurement(m.id); bumpMeasures(); setMeasureFocus(null); toast.success("Measurement deleted") }
    catch (e) { toast.error((e as Error).message) }
  }
  const remeasure = async (t: Target) => {
    if (!m) return
    setBusy(t.series_uid); setErr(null)
    try {
      const n = await sameSpot(m.id, t.series_uid)
      bumpMeasures()
      toast.success(`Measured the same spot on ${t.date}: ${n.text} — position approximate, check it on the image`)
      await openMeasurement(n)
    } catch (e) { setErr((e as Error).message) } finally { setBusy(null) }
  }
  const openEntry = (e: { id: number }) => {
    getMeasurement(e.id).then((x) => openMeasurement(x)).catch((er) => toast.error((er as Error).message))
  }

  const date = m ? fmtDate(studies.find((s) => s.study_uid === m.study_uid)?.study_date) : ""
  const elsewhere = m && series && m.series_uid !== series.series_uid
  const label = labelEdit ?? m?.label ?? ""
  const color = m ? measureColor(m) : undefined
  /** measured in 3D only: lies on no single 2D image, so its report picture comes from Fly */
  const threeD = !!m && !!m.points_lps && !m.sop_instance_uid && m.kind !== "volume_outlines"

  return (
    <div className="flex flex-col rounded-lg border border-info/50 bg-card text-card-foreground shadow-sm"
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onClose() } }}>
      <div className="flex items-center gap-2 border-b px-3 py-2">
        <span className="size-3 shrink-0 rounded-full" style={{ background: color }} />
        <span className="flex-1 text-sm font-semibold">{m ? measureName(m) : "Measurement"}</span>
        {m && <span className="text-xs text-muted-foreground">{KIND_NAME[m.kind]}{date ? ` · ${date}` : ""}</span>}
        <Button size="icon-xs" variant="ghost" onClick={onClose} title="Close (Esc)"><XIcon /></Button>
      </div>
      {m === undefined && !failed && <div className="flex items-center gap-1.5 p-3 text-sm text-muted-foreground"><LoaderIcon className="size-3.5 animate-spin" /> Loading…</div>}
      {failed && !m && (
        <div className="flex flex-wrap items-center gap-2 p-3 text-xs text-destructive">
          Couldn&apos;t load this measurement — check the connection.
          <Button size="xs" variant="outline" onClick={() => setRetry((x) => x + 1)}><RotateCcwIcon /> Retry</Button>
        </div>
      )}
      {m === null && !failed && <div className="p-3 text-sm text-muted-foreground">This measurement was deleted.</div>}
      {m && (
        <div className="grid gap-2.5 p-3">
          <div>
            <div className="text-xl font-semibold tabular-nums">{m.text || "—"}{m.approximate && <span className="ml-1.5 text-sm font-normal text-flag">(approx.)</span>}</div>
            {m.precision_text && <div className="text-xs text-muted-foreground">{m.precision_text}</div>}
            {m.brightness_text && <div className="mt-1 text-[13px]"><span className="text-muted-foreground">Brightness inside: </span>{m.brightness_text}</div>}
            {m.note && <div className="mt-1 text-xs text-flag">{m.note}</div>}
          </div>
          {m.approximate && (
            <div className="rounded-md border border-flag/40 bg-flag/10 px-2 py-1.5 text-xs">
              Mapped from another date through the comparison&apos;s alignment — <b>position approximate</b>. Drag the ends to match what you see on this date.
            </div>
          )}
          {!m.approximate && m.source_measurement_id != null && (
            <div className="text-xs text-muted-foreground">Measured from another date, then adjusted by you on this scan.</div>
          )}
          {!m.approximate && ["ruler", "diameters", "angle", "area"].includes(m.kind) && (
            <div className="text-xs text-muted-foreground">To adjust it, drag the round handles on the image.</div>
          )}
          {elsewhere && (
            <Button size="xs" variant="link" className="h-auto justify-self-start px-0 text-info" onClick={() => openMeasurement(m)}><MapPinIcon /> Open where it was measured</Button>
          )}
          {!inFly && m.points_lps && (m.series_uid !== series?.series_uid || series.has_3d) && (
            <Button size="xs" variant="link" className="h-auto justify-self-start px-0 text-info" title="See it in the fly-through 3D view, framed"
              onClick={() => openFly(m.series_uid, { frame: { kind: "measurement", id: m.id } })}><PlaneIcon /> Open in Fly</Button>
          )}
          {lk && <ChainLine entries={lk.chain} current={m.id} onOpen={openEntry} />}
          <div className="grid gap-1">
            <Label htmlFor="mv-measure-label">Label</Label>
            <Input id="mv-measure-label" maxLength={MAX_LABEL} value={label} placeholder="e.g. Cyst, left kidney"
              onChange={(e) => setLabelEdit(e.target.value)} onBlur={saveLabel}
              onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur() }} />
          </div>
          <div className="flex items-center gap-1.5" role="radiogroup" aria-label="Colour">
            <span className="mr-1 text-xs text-muted-foreground">Colour</span>
            {PALETTE.map((c) => (
              <button key={c} role="radio" aria-checked={color === c} aria-label={COLOR_NAME[c] ?? c} title={COLOR_NAME[c] ?? c}
                onClick={() => color !== c && put({ color: c })}
                className={cn("flex size-5 items-center justify-center rounded-full ring-offset-2 ring-offset-card", color === c && "ring-2 ring-foreground")}
                style={{ background: c }}>
                {color === c && <CheckIcon className="size-3 text-black" />}
              </button>
            ))}
          </div>
          {m.points_lps && lk && lk.targets.length > 0 && (
            <div className="grid gap-1">
              {lk.targets.map((t) => t.measurement_id != null ? (
                <Button key={t.series_uid} size="xs" variant="ghost" className="justify-self-start px-1 text-info"
                  onClick={() => openEntry({ id: t.measurement_id! })}>
                  <CalendarClockIcon /> Open the {t.date} measurement
                </Button>
              ) : (
                <Button key={t.series_uid} size="xs" variant="outline" className="justify-self-start" disabled={!!busy}
                  title={t.description ? `${t.description} · the points are mapped through the comparison, so check them` : undefined}
                  onClick={() => remeasure(t)}>
                  {busy === t.series_uid ? <LoaderIcon className="animate-spin" /> : <CalendarClockIcon />} Measure the same spot on {t.date}
                </Button>
              ))}
            </div>
          )}
          {err && <div className="text-xs text-destructive">{err}</div>}
          <div className="flex flex-wrap items-center gap-1.5">
            <AddToReportButton compact label="Add to report…" heading="Add this measurement to a report"
              description={threeD
                ? "It was measured in 3D, so the fly-through view opens on it for a moment to take its picture, then brings you back here."
                : "The report collects what you want to go through with your doctor — the measurement prints with its picture, its numbers and how precise they are."}
              send={async (rid) => {
                if (threeD) {
                  // a 3D-only measurement gets its picture from Fly (decision 2), then back here
                  openFly(m.series_uid, { frame: { kind: "measurement", id: m.id }, addToReport: { reportId: rid, back: () => { openMeasurement(m) } } })
                  return "Taking its picture in the fly-through view…"
                }
                const r = await post<{ id: number; already?: boolean }>(`/api/reports/${rid}/items`, { kind: "measurement", measurement_id: m.id })
                if (r.already) return "This measurement is already in that report"
              }} />
            <Button size="icon-xs" variant="ghost" className="ml-auto text-muted-foreground hover:text-destructive" title="Delete this measurement" onClick={remove}><Trash2Icon /></Button>
          </div>
        </div>
      )}
    </div>
  )
}

/** the side panel's Measurements tab: the open card, then this study's measurements */
export function MeasurementsPanel() {
  const { study, series, measureTick, measureFocus, setMeasureFocus, openMeasurement, setMeasureTool, measureTool } = useMV()
  const [got, setGot] = React.useState<{ study: string; list: Measurement[] | null; err?: string } | null>(null)
  const [retry, setRetry] = React.useState(0)
  const studyUid = study?.study_uid
  React.useEffect(() => {
    if (!studyUid) return
    let alive = true
    listMeasurements(studyUid).then((l) => alive && setGot({ study: studyUid, list: l }))
      .catch((e) => alive && setGot((g) => g?.study === studyUid && g.list ? g : { study: studyUid, list: null, err: (e as Error).message || "error" })) // a failed refresh keeps the list
    return () => { alive = false }
  }, [studyUid, measureTick, retry])
  const all = got && got.study === studyUid ? got.list : null
  const listErr = got && got.study === studyUid && !got.list ? got.err : null
  if (!study) return null
  const seriesName = new Map(study.series.map((s) => [s.series_uid, s.description || s.modality]))
  return (
    <div className="flex flex-col gap-2.5">
      {measureFocus != null && <MeasureCard key={measureFocus} id={measureFocus} onClose={() => setMeasureFocus(null)} />}
      <div className="flex items-center gap-2">
        {!measureTool && (
          <Button size="xs" variant="outline" onClick={() => setMeasureTool("ruler")}><RulerIcon /> Measure</Button>
        )}
        <span className="ml-auto text-xs text-muted-foreground">{all ? `${all.length} measurement${all.length === 1 ? "" : "s"}` : ""}</span>
      </div>
      {listErr && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-destructive">
          Couldn&apos;t load the measurements — check the connection.
          <Button size="xs" variant="outline" onClick={() => setRetry((x) => x + 1)}><RotateCcwIcon /> Retry</Button>
        </div>
      )}
      {all && !all.length && (
        <p className="text-sm text-muted-foreground">
          No measurements on this study yet. Pick a tool from <b>Measure</b> in the viewer&apos;s toolbar (or press <b>M</b>) — a ruler, two diameters (“12 × 8 mm”), an angle, an area, the brightness inside an outline, or a volume from outlines on several slices.
          Every number comes with how precise the scan allows.
        </p>
      )}
      {all?.map((m) => (
        <div key={m.id} role="button" tabIndex={0} onClick={() => openMeasurement(m)}
          onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openMeasurement(m) } }}
          className={cn("flex cursor-pointer gap-2 rounded-lg border bg-card p-2.5 transition-colors hover:border-info/60", m.id === measureFocus && "ring-1 ring-info/70")}>
          <span className="mt-1 size-3 shrink-0 rounded-full" style={{ background: measureColor(m) }} />
          <div className="min-w-0 flex-1">
            <div className="flex items-start gap-2">
              <span className="min-w-0 flex-1 text-[13px] font-semibold break-words">{measureName(m)}</span>
              {m.approximate && <Badge className="h-4 shrink-0 bg-flag/15 px-1.5 text-[10px] text-flag">approx.</Badge>}
            </div>
            <div className="text-[13px] tabular-nums">{m.text} <span className="text-xs text-muted-foreground">{m.precision_text}</span></div>
            {m.brightness_text && <div className="text-xs text-muted-foreground">{m.brightness_text}</div>}
            <div className="text-[11px] text-muted-foreground">
              {seriesName.get(m.series_uid) || "Series"}{m.series_uid === series?.series_uid ? " · this series" : ""}
            </div>
          </div>
        </div>
      ))}
    </div>
  )
}
