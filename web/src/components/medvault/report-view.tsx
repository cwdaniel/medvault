"use client"

// Reports: the slices, scan tags and measurements the patient collects for a doctor's appointment, exported as
// a PDF, and walked through full screen (appointment-view.tsx).
//   left:  the list of reports (new / delete, item counts)
//   right: the selected report: title, "about this appointment", the item cards (comparison slices
//          tags and measurements, in one order), Download PDF, Add all open questions, Walk through
// Panel sizes are remembered in this browser (useDefaultLayout).

import * as React from "react"
import { useDefaultLayout } from "react-resizable-panels"
import {
  ArrowDownIcon, ArrowUpIcon, CalendarClockIcon, CalendarOffIcon, CircleAlertIcon, DownloadIcon, FilePlusIcon, ListPlusIcon, LoaderIcon,
  ImageIcon, MapPinIcon, MessageCircleQuestionMarkIcon, PlaneIcon, PresentationIcon, RotateCcwIcon, RulerIcon, Trash2Icon, VideoIcon,
} from "lucide-react"
import { toast } from "sonner"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { api, fmtDate, isNotFound, post } from "@/lib/api"
import {
  DISCLAIMER, KIND_BADGE, QUALITY, diffUrl, imageUrl, needsPrepareAgain, reportPdfUrl, setUrl,
  type CompareSet, type Member, type QualityState, type Report, type ReportItem,
} from "@/lib/compare-api"
import {
  MAX_TEXT, MAX_TITLE, STATUSES, getTag, mappedInfo, snapshotUrl, tagColor, updateTag,
  type MappedInfo, type Tag, type TagStatus,
} from "@/lib/tags-api"
import { KIND_NAME, measureColor, measureName, measureSnapshotUrl, noPictureText, type ChainEntry } from "@/lib/measure-api"
import { flyTarget } from "@/lib/views-api"
import { cn } from "@/lib/utils"
import { ChainLine } from "./measure-card"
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

// ---- one tag item ---------------------------------------------------------------------------------

type TagText = "title" | "note" | "question" | "answer"

/** A tag in the report: live-linked (what is edited here is the tag itself, PUT /api/tags/{id}),
 * like the PDF block — snapshot (+ the same spot on the other date), title, status, note,
 * question, the doctor's answer. A deleted tag says so. */
function TagItemCard({ item, index, count, onMove, onRemove }: {
  item: ReportItem; index: number; count: number; onMove: (d: -1 | 1) => void; onRemove: () => void
}) {
  const { studies, tagTick, bumpTags, openTag } = useMV()
  const id = item.tag_id ?? -1
  // tag null = deleted (404); err = couldn't load it (connection, server error) — offer a Retry
  const [got, setGot] = React.useState<{ id: number; tag: Tag | null; err?: string } | null>(null)
  const [other, setOther] = React.useState<{ id: number; m: MappedInfo | null } | null>(null)
  const [retry, setRetry] = React.useState(0)
  // unsaved edits per field (a refetch after someone else's edit doesn't wipe what is being typed)
  const [edit, setEdit] = React.useState<Partial<Record<TagText, string>>>({})
  React.useEffect(() => {
    let alive = true
    getTag(id).then((t) => alive && setGot({ id, tag: t }))
      .catch((e) => alive && setGot((g) => {
        if (isNotFound(e)) return { id, tag: null }
        return g?.id === id && g.tag ? g : { id, tag: null, err: (e as Error).message || "error" } // a failed refresh keeps what is shown
      }))
    mappedInfo(id).then((m) => alive && setOther({ id, m })).catch(() => alive && setOther({ id, m: null }))
    return () => { alive = false }
  }, [id, tagTick, retry])
  const failed = got?.id === id && !!got.err
  const tag = got?.id === id ? got.tag : undefined // undefined = loading, null = deleted
  const info = other?.id === id ? other.m : null
  const mapped = info?.mapped ?? null
  const uncovered = info?.uncovered ?? null
  const quality = mapped ? QUALITY[mapped.quality_state as QualityState]?.text : undefined

  const head = (title: React.ReactNode) => (
    <div className="flex items-start gap-2">
      <div className="grid flex-1 gap-1">{title}</div>
      <Button size="icon-xs" variant="ghost" title="Move up" disabled={index === 0} onClick={() => onMove(-1)}><ArrowUpIcon /></Button>
      <Button size="icon-xs" variant="ghost" title="Move down" disabled={index === count - 1} onClick={() => onMove(1)}><ArrowDownIcon /></Button>
      <Button size="icon-xs" variant="ghost" title="Remove from report (the tag itself is kept)" onClick={onRemove}><Trash2Icon /></Button>
    </div>
  )
  if (failed) {
    return (
      <article className="grid gap-2 rounded-lg border border-dashed bg-card p-3">
        {head(<h3 className="text-sm font-semibold text-muted-foreground">Tag</h3>)}
        <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          Couldn&apos;t load this tag — check the connection.
          <Button size="xs" variant="outline" onClick={() => setRetry((x) => x + 1)}><RotateCcwIcon /> Retry</Button>
        </p>
      </article>
    )
  }
  if (tag === undefined) {
    return <article className="grid gap-3 rounded-lg border bg-card p-3">{head(<span className="flex items-center gap-2 text-sm text-muted-foreground"><LoaderIcon className="size-4 animate-spin" /> Loading tag…</span>)}</article>
  }
  if (tag === null) {
    return (
      <article className="grid gap-2 rounded-lg border border-dashed bg-card p-3">
        {head(<h3 className="text-sm font-semibold text-muted-foreground">Deleted tag</h3>)}
        <p className="text-sm text-muted-foreground">This tag was deleted.</p>
      </article>
    )
  }

  const val = (k: TagText) => edit[k] ?? tag[k] ?? ""
  const put = async (f: Partial<Pick<Tag, TagText | "status">>) => {
    try {
      const t = await updateTag(tag.id, f)
      setGot({ id, tag: t })
      setEdit((e) => { const n = { ...e }; for (const k of Object.keys(f)) delete n[k as TagText]; return n })
      bumpTags()
      toast.success("Saved", { duration: 1200 })
    } catch (e) { toast.error((e as Error).message) }
  }
  const blur = (k: TagText) => {
    const v = edit[k]
    if (v === undefined) return
    if (k === "title" && !v.trim()) { setEdit((e) => { const n = { ...e }; delete n.title; return n }); return } // a tag needs a title
    if (v.trim() !== (tag[k] ?? "").trim()) put({ [k]: v.trim() })
    else setEdit((e) => { const n = { ...e }; delete n[k]; return n })
  }
  const field = (k: TagText, label: React.ReactNode, ph: string, rows = 2) => (
    <div className="grid gap-1">
      <Label htmlFor={`mv-ti-${k}-${item.id}`} className="text-xs text-muted-foreground">{label}</Label>
      <Textarea id={`mv-ti-${k}-${item.id}`} rows={rows} maxLength={MAX_TEXT} value={val(k)} placeholder={ph}
        onChange={(e) => setEdit((x) => ({ ...x, [k]: e.target.value }))} onBlur={() => blur(k)} />
    </div>
  )
  const date = fmtDate(studies.find((s) => s.study_uid === tag.study_uid)?.study_date)

  return (
    <article className="grid gap-3 rounded-lg border bg-card p-3">
      {head(
        <div className="flex items-center gap-2">
          <span className="size-3 shrink-0 rounded-full" style={{ background: tagColor(tag) }} />
          <Input aria-label="Tag title" maxLength={MAX_TITLE} value={val("title")} className="h-8 border-transparent bg-transparent px-1 text-sm font-semibold shadow-none hover:border-input focus-visible:border-input dark:bg-transparent"
            onChange={(e) => setEdit((x) => ({ ...x, title: e.target.value }))} onBlur={() => blur("title")}
            onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur() }} />
          <Badge variant="outline" className="shrink-0 text-[10px]">Tag</Badge>
        </div>,
      )}
      <div className="flex flex-wrap gap-3">
        <figure className="w-40 shrink-0">
          <div className="relative aspect-square overflow-hidden rounded-md bg-black">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={snapshotUrl(tag, { size: 320 })} alt={`${tag.title} on the ${date || ""} scan`} loading="lazy" className="absolute inset-0 size-full object-contain" />
          </div>
          <figcaption className="mt-1 text-[11px] leading-snug">
            <div className="font-medium tabular-nums">{date || "Scan"}</div>
            <div className="text-muted-foreground">{tag.outline_lps || tag.pixel_outline ? "outline" : "point"}</div>
          </figcaption>
        </figure>
        {mapped && (
          <figure className="w-40 shrink-0">
            <div className="relative aspect-square overflow-hidden rounded-md bg-black">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={snapshotUrl(tag, { mapped: true, size: 320 })} alt={`Same spot on ${mapped.date}`} loading="lazy" className="absolute inset-0 size-full object-contain" />
            </div>
            <figcaption className="mt-1 text-[11px] leading-snug">
              <div className="flex items-center gap-1 font-medium tabular-nums"><CalendarClockIcon className="size-3" /> Same spot on {mapped.date}</div>
              <div className="text-flag">position approximate</div>
              {quality && <div className="text-muted-foreground">{quality}</div>}
            </figcaption>
          </figure>
        )}
        {!mapped && uncovered && (
          <div className="flex w-40 shrink-0 flex-col items-center justify-center gap-1 rounded-md border border-dashed p-2 text-center text-[11px] text-muted-foreground"
            title={`The ${uncovered.date} scan does not reach this spot`}>
            <CalendarOffIcon className="size-4" /> Not covered on {uncovered.date}
          </div>
        )}
        <div className="grid min-w-56 flex-1 content-start gap-2.5">
          <div className="grid gap-1">
            <Label id={`mv-ti-status-${item.id}`} className="text-xs text-muted-foreground">Status</Label>
            <ToggleGroup aria-labelledby={`mv-ti-status-${item.id}`} size="sm" variant="outline" spacing={0} value={[tag.status]}
              onValueChange={(v) => v[0] && v[0] !== tag.status && put({ status: v[0] as TagStatus })}>
              {STATUSES.map((st) => <ToggleGroupItem key={st.v} value={st.v} className="px-2.5 text-xs">{st.label}</ToggleGroupItem>)}
            </ToggleGroup>
          </div>
          {field("question", <span className="flex items-center gap-1"><MessageCircleQuestionMarkIcon className="size-3.5 text-info" /> Question for my doctor</span>, "e.g. Is this new since 2024?")}
          <Button size="xs" variant="ghost" className="justify-self-start px-1 text-info" onClick={() => openTag(tag)}><MapPinIcon /> Open on the scan</Button>
        </div>
      </div>
      <div className="grid gap-2.5 md:grid-cols-2">
        {field("note", "Note", "What you noticed")}
        {field("answer", "Doctor's answer", "What the doctor said")}
      </div>
    </article>
  )
}

// ---- one measurement item ------------------------------------------------------------------------

/** A measurement in the report: live-linked (the server sends the current row with each report
 * load), like the PDF block — its picture (the item's capture, else the measurement drawn on its
 * image), the value with ± precision, brightness, the X-ray note, "(approx.)", and the chain
 * across dates. A deleted measurement says so. */
function MeasureItemCard({ item, index, count, onMove, onRemove, onSave }: {
  item: ReportItem; index: number; count: number
  onMove: (d: -1 | 1) => void; onRemove: () => void; onSave: (note: string | null) => Promise<void>
}) {
  const { studies, openMeasurement, openFly } = useMV()
  const [note, setNote] = React.useState(item.note || "")
  const [imgGone, setImgGone] = React.useState<string | null>(null)
  const m = item.measurement
  const head = (title: React.ReactNode) => (
    <div className="flex items-start gap-2">
      <div className="grid flex-1 gap-1">{title}</div>
      <Button size="icon-xs" variant="ghost" title="Move up" disabled={index === 0} onClick={() => onMove(-1)}><ArrowUpIcon /></Button>
      <Button size="icon-xs" variant="ghost" title="Move down" disabled={index === count - 1} onClick={() => onMove(1)}><ArrowDownIcon /></Button>
      <Button size="icon-xs" variant="ghost" title="Remove from report (the measurement itself is kept)" onClick={onRemove}><Trash2Icon /></Button>
    </div>
  )
  if (!m) {
    return (
      <article className="grid gap-2 rounded-lg border border-dashed bg-card p-3">
        {head(<h3 className="text-sm font-semibold text-muted-foreground">Deleted measurement</h3>)}
        <p className="text-sm text-muted-foreground">{item.deleted_text || "This measurement was deleted."}</p>
      </article>
    )
  }
  const date = fmtDate(studies.find((s) => s.study_uid === m.study_uid)?.study_date)
  const src = item.capture ? item.capture.url : measureSnapshotUrl(m, 320)
  // the picture is approximate when the measurement is, or when it was taken while mapped
  const picApprox = m.approximate || !!item.capture?.approximate
  const entries: ChainEntry[] = item.chain ?? []
  return (
    <article className="grid gap-3 rounded-lg border bg-card p-3">
      {head(
        <div className="flex items-center gap-2">
          <span className="size-3 shrink-0 rounded-full" style={{ background: measureColor(m) }} />
          <h3 className="min-w-0 flex-1 text-sm font-semibold break-words">{measureName(m)}</h3>
          <Badge variant="outline" className="shrink-0 text-[10px]"><RulerIcon className="size-3" /> Measurement</Badge>
        </div>,
      )}
      <div className="flex flex-wrap gap-3">
        <figure className="w-40 shrink-0">
          <div className="relative aspect-square overflow-hidden rounded-md bg-black">
            {imgGone !== src ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={src} alt={`${measureName(m)} on the ${date || ""} scan`} loading="lazy" className="absolute inset-0 size-full object-contain"
                onError={() => setImgGone(src)} />
            ) : (
              <div className="absolute inset-0 flex items-center justify-center p-2 text-center text-[11px] text-white/70">{noPictureText(m)}</div>
            )}
          </div>
          <figcaption className="mt-1 text-[11px] leading-snug">
            <div className="font-medium tabular-nums">{date || "Scan"}{picApprox ? " · (approx.)" : ""}</div>
            <div className="text-muted-foreground">{KIND_NAME[m.kind]}</div>
            {item.capture_deleted_text && <div className="text-muted-foreground">{item.capture_deleted_text}</div>}
          </figcaption>
        </figure>
        <div className="grid min-w-56 flex-1 content-start gap-1.5">
          <div className="text-lg font-semibold tabular-nums">{m.text || "—"}{m.approximate && <span className="ml-1.5 text-sm font-normal text-flag">(approx.)</span>}</div>
          {m.precision_text && <div className="text-xs text-muted-foreground">{m.precision_text}</div>}
          {m.brightness_text && <div className="text-[13px]"><span className="text-muted-foreground">Brightness inside: </span>{m.brightness_text}</div>}
          {m.note && <div className="text-xs text-flag">{m.note}</div>}
          <ChainLine entries={entries} current={m.id} className="mt-1" />
          <div className="flex flex-wrap gap-1">
            <Button size="xs" variant="ghost" className="justify-self-start px-1 text-info" onClick={() => openMeasurement(m)}><MapPinIcon /> Open on the scan</Button>
            {m.points_lps && (
              <Button size="xs" variant="ghost" className="px-1 text-info" title="Open it in the fly-through 3D view, framed"
                onClick={() => openFly(m.series_uid, { frame: { kind: "measurement", id: m.id } })}><PlaneIcon /> Open in Fly</Button>
            )}
          </div>
        </div>
      </div>
      <div className="grid gap-1">
        <Label htmlFor={`mv-item-note-${item.id}`} className="text-xs text-muted-foreground">My note</Label>
        <Textarea id={`mv-item-note-${item.id}`} rows={2} value={note} placeholder="e.g. Has this grown since 2024?"
          onChange={(e) => setNote(e.target.value)}
          onBlur={() => { if (note.trim() !== (item.note || "").trim()) onSave(note.trim() || null) }} />
      </div>
    </article>
  )
}

// ---- one saved view / picture item -----------------------------------------------------------------

/** A saved view (with the picture taken when it was added) or a picture on its own. A deleted
 * view or picture says so. */
function PictureItemCard({ item, index, count, onMove, onRemove, onSave }: {
  item: ReportItem; index: number; count: number
  onMove: (d: -1 | 1) => void; onRemove: () => void; onSave: (note: string | null) => Promise<void>
}) {
  const { studies, openFly } = useMV()
  const [note, setNote] = React.useState(item.note || "")
  const [imgGone, setImgGone] = React.useState<string | null>(null)
  const isView = item.kind === "view"
  const c = item.capture
  const gone = isView ? !item.view : !c
  const name = isView ? item.view?.name || "Saved view" : "Picture"
  const approx = !!c?.approximate
  const study = studies.find((s) => s.study_uid === item.view?.study_uid) ?? null
  const date = fmtDate(study?.study_date)
  const go = flyTarget(item)
  return (
    <article className={cn("grid gap-3 rounded-lg border bg-card p-3", gone && "border-dashed")}>
      <div className="flex items-start gap-2">
        <div className="flex flex-1 items-center gap-2">
          {isView ? <VideoIcon className="size-3.5 shrink-0 text-muted-foreground" /> : <ImageIcon className="size-3.5 shrink-0 text-muted-foreground" />}
          <h3 className={cn("min-w-0 flex-1 text-sm font-semibold break-words", gone && "text-muted-foreground")}>
            {gone ? (isView ? "Deleted view" : "Deleted picture") : name}{approx && !gone ? <span className="ml-1.5 text-xs font-normal text-flag">(approx.)</span> : null}
          </h3>
          <Badge variant="outline" className="shrink-0 text-[10px]">{isView ? "Saved view" : "Picture"}</Badge>
        </div>
        <Button size="icon-xs" variant="ghost" title="Move up" disabled={index === 0} onClick={() => onMove(-1)}><ArrowUpIcon /></Button>
        <Button size="icon-xs" variant="ghost" title="Move down" disabled={index === count - 1} onClick={() => onMove(1)}><ArrowDownIcon /></Button>
        <Button size="icon-xs" variant="ghost" title={isView ? "Remove from report (the view itself is kept)" : "Remove from report"} onClick={onRemove}><Trash2Icon /></Button>
      </div>
      {gone ? (
        <p className="text-sm text-muted-foreground">{item.deleted_text || (isView ? "This view was deleted." : "This picture was deleted.")}</p>
      ) : (
        <div className="flex flex-wrap gap-3">
          <figure className="w-72 max-w-full shrink-0">
            <div className="relative aspect-[4/3] overflow-hidden rounded-md bg-black">
              {c && imgGone !== c.url ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={c.url} alt={name + (approx ? " (approx.)" : "")} loading="lazy" className="absolute inset-0 size-full object-contain" onError={() => setImgGone(c.url)} />
              ) : (
                <div className="absolute inset-0 flex items-center justify-center p-2 text-center text-[11px] text-white/70">
                  {item.capture_deleted_text || (c ? "Couldn't load the picture — check the connection" : "No picture yet — open it in Fly and add it again")}
                </div>
              )}
            </div>
            <figcaption className="mt-1 text-[11px] leading-snug text-muted-foreground">
              {c?.width ? c.width + " × " + c.height + " px" : ""}{isView && date ? " · saved on the " + date + " scan" : ""}
              {approx ? <> · <b className="text-flag">position approximate</b> — mapped from another date</> : ""}
            </figcaption>
          </figure>
          <div className="grid min-w-48 flex-1 content-start gap-1.5">
            {go && (
              <Button size="xs" variant="ghost" className="justify-self-start px-1 text-info" title="Open it in the fly-through 3D view"
                onClick={() => openFly(go.uid, go.init)}><PlaneIcon /> Open in Fly</Button>
            )}
          </div>
        </div>
      )}
      <div className="grid gap-1">
        <Label htmlFor={"mv-item-note-" + item.id} className="text-xs text-muted-foreground">My note</Label>
        <Textarea id={"mv-item-note-" + item.id} rows={2} value={note} placeholder="e.g. This is the spot I asked about"
          onChange={(e) => setNote(e.target.value)}
          onBlur={() => { if (note.trim() !== (item.note || "").trim()) onSave(note.trim() || null) }} />
      </div>
    </article>
  )
}

// ---- the selected report --------------------------------------------------------------------------

function ReportEditor({ report, reload }: { report: Report; reload: () => void }) {
  const { openAppointment } = useMV()
  const [title, setTitle] = React.useState(report.title)
  const [adding, setAdding] = React.useState(false)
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
  const remove = async (id: number, kind?: string) => {
    if (!confirm(kind === "tag" ? "Remove this tag from the report? The tag itself is kept."
      : kind === "measurement" ? "Remove this measurement from the report? The measurement itself is kept."
      : kind === "view" ? "Remove this view from the report? The saved view itself is kept."
      : kind === "capture" ? "Remove this picture from the report?"
      : "Remove this slice from the report? The comparison itself is not affected.")) return
    try { await api(`/api/reports/${report.id}/items/${id}`, { method: "DELETE" }); reload() }
    catch (e) { toast.error((e as Error).message) }
  }

  const addOpen = async () => {
    setAdding(true)
    try {
      const r = await post<{ added: number }>(`/api/reports/${report.id}/tags`, {})
      toast.success(r.added ? `Added ${r.added} open question${r.added === 1 ? "" : "s"}` : "No open questions to add — they are all in this report already")
      if (r.added) reload()
    } catch (e) { toast.error((e as Error).message) } finally { setAdding(false) }
  }
  const nTags = items.filter((x) => x.kind === "tag").length
  const nMeasures = items.filter((x) => x.kind === "measurement").length
  const nPics = items.filter((x) => x.kind === "view" || x.kind === "capture").length
  const nWalk = nTags + nMeasures + nPics
  const walkWhat = [nTags ? `${nTags} tag${nTags === 1 ? "" : "s"}` : "", nMeasures ? `${nMeasures} measurement${nMeasures === 1 ? "" : "s"}` : "",
    nPics ? `${nPics} view${nPics === 1 ? "" : "s"} / picture${nPics === 1 ? "" : "s"}` : ""].filter(Boolean).join(", ")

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
            <Button disabled title="Add at least one slice or tag first"><DownloadIcon /> Download PDF</Button>
          )}
        </div>
        <div className="-mt-1 flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" disabled={!nWalk} onClick={() => openAppointment(report.id)}
            title={nWalk ? "Go through this report's tags and measurements full screen, one at a time, with your doctor" : "Add tags or measurements to this report first"}>
            <PresentationIcon /> Walk through with my doctor{nWalk ? ` (${walkWhat})` : ""}
          </Button>
          <Button size="sm" variant="outline" disabled={adding} onClick={addOpen}
            title="Add every tag that is still open and has a question (tags already here are skipped)">
            {adding ? <LoaderIcon className="animate-spin" /> : <ListPlusIcon />} Add all open questions
          </Button>
        </div>
        {!items.length && <p className="-mt-2 text-xs text-muted-foreground">Add at least one slice or tag to download the PDF.</p>}

        <div className="grid gap-1">
          <Label htmlFor="mv-report-appt" className="text-xs text-muted-foreground">About this appointment / my questions</Label>
          <Textarea id="mv-report-appt" rows={3} value={appt} placeholder="e.g. Neurology, 12 March. Is the spot on the left new?"
            onChange={(e) => setAppt(e.target.value)}
            onBlur={() => { if (appt.trim() !== (report.appointment || "").trim()) save({ appointment: appt.trim() || null }) }} />
        </div>

        {!items.length ? (
          <div className="rounded-lg border border-dashed p-6 text-center text-sm leading-relaxed text-muted-foreground">
            Nothing in this report yet. Press <b>Add all open questions</b> to bring in the spots you tagged, or open <b>Compare over time</b>, find the slice you want to show, and press <b>Add to report</b>.
          </div>
        ) : (
          <div className="grid gap-3">
            {items.map((it, k) => it.kind === "tag" ? (
              <TagItemCard key={it.id} item={it} index={k} count={items.length}
                onMove={(d) => move(k, d)} onRemove={() => remove(it.id, "tag")} />
            ) : it.kind === "measurement" ? (
              <MeasureItemCard key={it.id} item={it} index={k} count={items.length}
                onMove={(d) => move(k, d)} onRemove={() => remove(it.id, "measurement")} onSave={(n) => saveItem(it.id, n)} />
            ) : it.kind === "view" || it.kind === "capture" ? (
              <PictureItemCard key={it.id} item={it} index={k} count={items.length}
                onMove={(d) => move(k, d)} onRemove={() => remove(it.id, it.kind)} onSave={(n) => saveItem(it.id, n)} />
            ) : (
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
  const { measureTick } = useMV()
  const [got, setGot] = React.useState<{ id: number; r: Report | null; err?: string } | null>(null)
  const [nonce, setNonce] = React.useState(0)
  React.useEffect(() => {
    let alive = true
    api<Report>(`/api/reports/${id}`)
      .then((r) => alive && setGot({ id, r }))
      .catch((e) => alive && setGot({ id, r: null, err: (e as Error).message }))
    return () => { alive = false }
  }, [id, nonce, measureTick])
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
                  {r.n_items ?? 0} {r.n_items === 1 ? "item" : "items"}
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
            <p>{reports === null ? "Loading…" : "A report collects the slices and tagged spots you want to show your doctor, with your notes and questions, as a PDF — and is what you walk through at the appointment. Press New, or Add to report on a tag or in Compare over time."}</p>
            <p className="mt-4 text-xs">{DISCLAIMER}</p>
          </div>
        )}
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
