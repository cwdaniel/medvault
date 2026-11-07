"use client"

// Appointment mode: a full-screen walkthrough of a report's tags and measurements, one per screen
// in the report's order (the report is the appointment — spec decision 8). Big snapshot of the tag on its image
// (or the same spot on the other date, captioned approximate), title, note, the question, status
// buttons, the doctor's answer (saved when the box loses focus), Back / Next and ← / →.
// A measurement slide shows it drawn on its image (or the item's capture), the value with
// ± precision, brightness, the X-ray note, "(approx.)" and the chain across dates. A saved view
// or picture slide shows the picture full size with its name and "(approx.)" when it is a view
// from another date; "Open in Fly" lands on the saved camera (or frames the measurement).
// "Open in viewer" / "Open in 3D" step out to the study; the site header then offers a way back.
// Laid out for a 1280×800 laptop shown to the doctor.

import * as React from "react"
import {
  ArrowLeftIcon, ArrowRightIcon, BoxIcon, CalendarClockIcon, CalendarOffIcon, LoaderIcon, MapPinIcon, MessageCircleQuestionMarkIcon, PlaneIcon, RotateCwIcon, XIcon,
} from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { api, fmtDate, isNotFound, post, seriesUrl, type SeriesDetail } from "@/lib/api"
import { QUALITY, type QualityState, type Report, type ReportItem } from "@/lib/compare-api"
import { KIND_NAME, measureColor, measureName, measureSnapshotUrl, noPictureText } from "@/lib/measure-api"
import { flyTarget } from "@/lib/views-api"
import { ChainLine } from "./measure-card"
import {
  MAX_TEXT, STATUSES, getTag, mappedInfo, snapshotUrl, tagColor, updateTag,
  type MappedInfo, type Tag, type TagStatus,
} from "@/lib/tags-api"
import { cn } from "@/lib/utils"
import { useMV } from "./store"

/** where the walkthrough was, per report, so stepping out to the viewer and back resumes there */
const POS_KEY = (id: number) => `mv-appt-${id}`
const readPos = (id: number) => { try { return Number(sessionStorage.getItem(POS_KEY(id))) || 0 } catch { return 0 } }
const writePos = (id: number, k: number) => { try { sessionStorage.setItem(POS_KEY(id), String(k)) } catch { /* private mode */ } }

/** tag null = deleted (the server said 404); err = it couldn't be loaded (connection, server error).
 * A measurement slide carries the report item (the server sends the live row, or deleted_text). */
type TagSlideT = { kind: "tag"; itemId: number; tagId: number; tag: Tag | null; err?: string }
type MeasureSlideT = { kind: "measurement"; itemId: number; item: ReportItem }
type PictureSlideT = { kind: "picture"; itemId: number; item: ReportItem }
type Slide = TagSlideT | MeasureSlideT | PictureSlideT

/** drop #appointment/<id> from the address where the walkthrough is left — not on unmount, which
 * StrictMode simulates and which also runs when another walkthrough replaces this one */
const clearHash = () => {
  if (location.hash.startsWith("#appointment/")) history.replaceState(null, "", location.pathname + location.search)
}

const inField = () => {
  const a = document.activeElement as HTMLElement | null
  return !!a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.tagName === "SELECT" || a.isContentEditable)
}

/** a saved view (its picture) or a picture on its own */
function PictureSlide({ item, onLeave }: { item: ReportItem; onLeave: () => void }) {
  const { studies, openFly } = useMV()
  const [imgOk, setImgOk] = React.useState<string | null>(null)
  const isView = item.kind === "view"
  const c = item.capture
  if (isView ? !item.view : !c) {
    return (
      <div className="flex flex-1 items-center justify-center p-8 text-center text-lg text-muted-foreground">
        {item.deleted_text || (isView ? "This view was deleted." : "This picture was deleted.")}
      </div>
    )
  }
  const name = isView ? item.view?.name || "Saved view" : "Picture"
  const approx = !!c?.approximate
  const date = fmtDate(studies.find((s) => s.study_uid === item.view?.study_uid)?.study_date)
  const go = flyTarget(item)
  const src = c?.url ?? null
  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 p-4 md:grid-cols-[minmax(0,1fr)_minmax(300px,360px)]">
      <section className="flex min-h-0 flex-col gap-2">
        <div className="relative min-h-0 flex-1 overflow-hidden rounded-lg bg-black">
          {src && (
            // eslint-disable-next-line @next/next/no-img-element
            <img key={src} src={src} alt={name + (approx ? " (approx.)" : "")} className="absolute inset-0 size-full object-contain"
              onLoad={() => setImgOk(src)} onError={() => setImgOk("error:" + src)} />
          )}
          {src && imgOk !== src && imgOk !== "error:" + src && (
            <div className="absolute inset-0 flex items-center justify-center gap-2 text-sm text-white/70"><LoaderIcon className="size-4 animate-spin" /> Loading picture…</div>
          )}
          {(!src || imgOk === "error:" + src) && (
            <div className="absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-white/70">
              {item.capture_deleted_text || (src ? "Couldn't load the picture — check the connection" : "No picture of this view yet")}
            </div>
          )}
        </div>
        {approx && <p className="text-sm text-muted-foreground"><b className="text-flag">position approximate</b> — a view from another date, mapped through the comparison&apos;s alignment</p>}
      </section>
      <section className="flex min-h-0 flex-col gap-4 overflow-auto pr-1">
        <div>
          <h2 className="text-2xl leading-tight font-semibold break-words">{name}{approx && <span className="ml-2 text-lg font-normal text-flag">(approx.)</span>}</h2>
          <div className="text-sm text-muted-foreground">{isView ? "Saved 3D view" : "Picture"}{isView && date ? " · " + date : ""}</div>
        </div>
        {item.note && <p className="text-base leading-relaxed whitespace-pre-wrap">{item.note}</p>}
        {go && (
          <div className="mt-auto flex flex-wrap gap-2 pt-1">
            <Button variant="outline" onClick={() => { onLeave(); openFly(go.uid, go.init) }}><PlaneIcon /> Open in Fly</Button>
          </div>
        )}
      </section>
    </div>
  )
}

function MeasureSlide({ item, onLeave }: { item: ReportItem; onLeave: () => void }) {
  const { studies, openMeasurement, openFly } = useMV()
  const [imgOk, setImgOk] = React.useState<string | null>(null)
  const m = item.measurement
  if (!m) {
    return (
      <div className="flex flex-1 items-center justify-center p-8 text-center text-lg text-muted-foreground">
        {item.deleted_text || "This measurement was deleted."}
      </div>
    )
  }
  const date = fmtDate(studies.find((s) => s.study_uid === m.study_uid)?.study_date)
  const src = item.capture ? item.capture.url : measureSnapshotUrl(m, 1024)
  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 p-4 md:grid-cols-[minmax(0,1fr)_minmax(340px,400px)]">
      <section className="flex min-h-0 flex-col gap-2">
        <div className="relative min-h-0 flex-1 overflow-hidden rounded-lg bg-black">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img key={src} src={src} alt={`${measureName(m)} on the ${date || ""} scan`}
            className="absolute inset-0 size-full object-contain" onLoad={() => setImgOk(src)} onError={() => setImgOk(`error:${src}`)} />
          {imgOk !== src && imgOk !== `error:${src}` && (
            <div className="absolute inset-0 flex items-center justify-center gap-2 text-sm text-white/70"><LoaderIcon className="size-4 animate-spin" /> Loading image…</div>
          )}
          {imgOk === `error:${src}` && (
            <div className="absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-white/70">{noPictureText(m)}</div>
          )}
        </div>
        <p className="text-sm text-muted-foreground">
          {date}{m.approximate ? <> · <b className="text-flag">position approximate</b> — mapped from another date through the comparison&apos;s alignment</>
            : item.capture?.approximate ? <> · <b className="text-flag">picture (approx.)</b> — taken while the position was mapped from another date</> : ""}
        </p>
      </section>
      <section className="flex min-h-0 flex-col gap-4 overflow-auto pr-1">
        <div className="flex items-start gap-2.5">
          <span className="mt-2 size-3.5 shrink-0 rounded-full" style={{ background: measureColor(m) }} />
          <div>
            <h2 className="text-2xl leading-tight font-semibold break-words">{measureName(m)}</h2>
            <div className="text-sm text-muted-foreground">{KIND_NAME[m.kind]}</div>
          </div>
        </div>
        <div>
          <div className="text-4xl font-semibold tabular-nums">{m.text || "—"}{m.approximate && <span className="ml-2 text-lg font-normal text-flag">(approx.)</span>}</div>
          {m.precision_text && <div className="mt-1 text-base text-muted-foreground">{m.precision_text}</div>}
          {m.brightness_text && <div className="mt-2 text-base"><span className="text-muted-foreground">Brightness inside: </span>{m.brightness_text}</div>}
          {m.note && <div className="mt-2 text-sm text-flag">{m.note}</div>}
        </div>
        <ChainLine entries={item.chain ?? []} current={m.id} className="text-base" />
        {item.note && <p className="text-base leading-relaxed whitespace-pre-wrap">{item.note}</p>}
        <div className="mt-auto flex flex-wrap gap-2 pt-1">
          <Button variant="outline" onClick={() => { onLeave(); openMeasurement(m) }}><MapPinIcon /> Open in viewer</Button>
          {m.points_lps && (
            <Button variant="outline" onClick={() => { onLeave(); openFly(m.series_uid, { frame: { kind: "measurement", id: m.id } }) }}><PlaneIcon /> Open in Fly</Button>
          )}
        </div>
      </section>
    </div>
  )
}

function TagSlide({ slide, onTag, onLeave, onRetry }: {
  slide: TagSlideT
  onTag: (t: Tag) => void
  onLeave: () => void
  onRetry: () => void
}) {
  const { studies, openTag, setWant3d, bumpTags } = useMV()
  const t = slide.tag
  const [other, setOther] = React.useState<{ id: number; m: MappedInfo | null } | null>(null)
  const [series, setSeries] = React.useState<{ uid: string; s: SeriesDetail | null } | null>(null)
  const [showOther, setShowOther] = React.useState(false)
  // undefined = not edited: shows the saved answer, so a refetch (tagTick) never leaves a stale copy to save
  const [answerEdit, setAnswerEdit] = React.useState<string | undefined>(undefined)
  const [saving, setSaving] = React.useState(false)
  const [imgOk, setImgOk] = React.useState<string | null>(null) // the src that has loaded
  const tagId = t?.id, uid = t?.series_uid
  React.useEffect(() => {
    if (tagId == null) return
    let alive = true
    mappedInfo(tagId).then((m) => alive && setOther({ id: tagId, m })).catch(() => alive && setOther({ id: tagId, m: null }))
    return () => { alive = false }
  }, [tagId])
  React.useEffect(() => {
    if (!uid) return
    let alive = true
    api<SeriesDetail>(seriesUrl(uid)).then((s) => alive && setSeries({ uid, s })).catch(() => alive && setSeries({ uid, s: null }))
    return () => { alive = false }
  }, [uid])

  if (slide.err) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-lg text-muted-foreground">
        <p>Couldn&apos;t load this tag — check the connection.</p>
        <Button variant="outline" onClick={onRetry}><RotateCwIcon /> Retry</Button>
      </div>
    )
  }
  if (!t) {
    return (
      <div className="flex flex-1 items-center justify-center p-8 text-center text-lg text-muted-foreground">
        This tag was deleted.
      </div>
    )
  }
  const info = other?.id === t.id ? other.m : null
  const mapped = info?.mapped ?? null
  const uncovered = info?.uncovered ?? null
  const quality = mapped ? QUALITY[mapped.quality_state as QualityState]?.text : undefined
  const answer = answerEdit ?? t.answer ?? ""
  const sd = series?.uid === t.series_uid ? series.s : null
  const date = fmtDate(studies.find((s) => s.study_uid === t.study_uid)?.study_date)
  const alt = showOther && mapped
  const src = snapshotUrl(t, { mapped: !!alt, size: 1024 })
  const color = tagColor(t)

  const save = async (f: Partial<Pick<Tag, "status" | "answer">>) => {
    setSaving(true)
    try { const n = await updateTag(t.id, f); onTag(n); if ("answer" in f) setAnswerEdit(undefined); bumpTags() }
    catch (e) { toast.error((e as Error).message) } finally { setSaving(false) }
  }
  const openViewer = async (in3d: boolean) => {
    onLeave()
    await openTag(t)
    if (in3d) setWant3d(t.series_uid)
  }

  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 p-4 md:grid-cols-[minmax(0,1fr)_minmax(340px,400px)]">
      {/* the image */}
      <section className="flex min-h-0 flex-col gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <ToggleGroup size="sm" variant="outline" spacing={0} value={[alt ? "other" : "own"]}
            onValueChange={(v) => v[0] && setShowOther(v[0] === "other")} aria-label="Which date">
            <ToggleGroupItem value="own" className="px-3">This scan{date ? ` · ${date}` : ""}</ToggleGroupItem>
            {mapped && <ToggleGroupItem value="other" className="px-3"><CalendarClockIcon /> Same spot on {fmtDate(mapped.date) || mapped.date}</ToggleGroupItem>}
          </ToggleGroup>
          {!mapped && uncovered && (
            <span className="flex items-center gap-1 text-sm text-muted-foreground" title={`The ${uncovered.date} scan does not reach this spot`}>
              <CalendarOffIcon className="size-4" /> Not covered on {fmtDate(uncovered.date) || uncovered.date}
            </span>
          )}
        </div>
        <div className="relative min-h-0 flex-1 overflow-hidden rounded-lg bg-black">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img key={src} src={src} alt={`${t.title}${alt ? `, same spot on ${mapped.date}` : ""}`}
            className="absolute inset-0 size-full object-contain" onLoad={() => setImgOk(src)} onError={() => setImgOk(`error:${src}`)} />
          {imgOk !== src && imgOk !== `error:${src}` && (
            <div className="absolute inset-0 flex items-center justify-center gap-2 text-sm text-white/70"><LoaderIcon className="size-4 animate-spin" /> Loading image…</div>
          )}
          {imgOk === `error:${src}` && (
            <div className="absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-white/70">The image for this tag is no longer available.</div>
          )}
        </div>
        <p className="text-sm text-muted-foreground">
          {alt ? <><b className="text-flag">Position approximate</b> — mapped from the {date || "tagged"} scan through the comparison&apos;s alignment{quality ? ` (${quality.toLowerCase()})` : ""}.</>
            : <>{[date, sd?.description, sd?.modality].filter(Boolean).join(" · ")}{t.outline_lps || t.pixel_outline ? " · outline drawn in the tag's colour" : ""}</>}
        </p>
      </section>

      {/* the words */}
      <section className="flex min-h-0 flex-col gap-4 overflow-auto pr-1">
        <div className="flex items-start gap-2.5">
          <span className="mt-2 size-3.5 shrink-0 rounded-full" style={{ background: color }} />
          <h2 className="text-2xl leading-tight font-semibold break-words">{t.title}</h2>
        </div>
        {t.note && <p className="text-base leading-relaxed whitespace-pre-wrap">{t.note}</p>}
        {t.question?.trim() ? (
          <div className="rounded-lg border border-info/50 bg-info/10 p-3">
            <div className="mb-1 flex items-center gap-1.5 text-xs font-medium tracking-wide text-info uppercase"><MessageCircleQuestionMarkIcon className="size-4" /> My question</div>
            <p className="text-lg leading-snug whitespace-pre-wrap">{t.question}</p>
          </div>
        ) : <p className="text-sm text-muted-foreground">No question written for this tag.</p>}
        <div className="grid gap-1.5">
          <Label id={`mv-appt-status-${t.id}`}>Status</Label>
          <ToggleGroup aria-labelledby={`mv-appt-status-${t.id}`} variant="outline" spacing={0} value={[t.status]}
            onValueChange={(v) => v[0] && v[0] !== t.status && save({ status: v[0] as TagStatus })}>
            {STATUSES.map((s) => <ToggleGroupItem key={s.v} value={s.v} className="px-4 aria-pressed:bg-info/20 aria-pressed:text-info">{s.label}</ToggleGroupItem>)}
          </ToggleGroup>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={`mv-appt-answer-${t.id}`}>Doctor&apos;s answer {saving && <LoaderIcon className="size-3.5 animate-spin text-muted-foreground" />}</Label>
          <Textarea id={`mv-appt-answer-${t.id}`} rows={5} maxLength={MAX_TEXT} value={answer} placeholder="What the doctor said (saved when you click elsewhere)"
            className="text-base" onChange={(e) => setAnswerEdit(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); e.currentTarget.blur() } }}
            onBlur={() => {
              if (answerEdit === undefined) return
              if (answerEdit.trim() !== (t.answer ?? "").trim()) save({ answer: answerEdit.trim() })
              else setAnswerEdit(undefined)
            }} />
        </div>
        <div className="mt-auto flex flex-wrap gap-2 pt-1">
          <Button variant="outline" onClick={() => openViewer(false)}><MapPinIcon /> Open in viewer</Button>
          {t.point_lps && sd?.has_3d && <Button variant="outline" onClick={() => openViewer(true)}><BoxIcon /> Open in 3D</Button>}
        </div>
      </section>
    </div>
  )
}

export function AppointmentView({ reportId }: { reportId: number }) {
  const { openReport, setApptReturn, tagTick, measureTick } = useMV()
  const [got, setGot] = React.useState<{ id: number; report: Report | null; slides: Slide[]; err?: string } | null>(null)
  const [pos, setPos] = React.useState(() => readPos(reportId))
  const [busy, setBusy] = React.useState(false)
  const [nonce, setNonce] = React.useState(0)

  // the report's tag items in report order, each with its tag (null when it was deleted)
  React.useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const r = await api<Report>(`/api/reports/${reportId}`)
        const items = (r.items || []).filter((i) => (i.kind === "tag" && i.tag_id != null) || i.kind === "measurement" || i.kind === "view" || i.kind === "capture")
        // only a 404 means deleted; a dropped connection / server error offers a Retry instead
        const tags = await Promise.all(items.map((i) => i.kind !== "tag" ? null : getTag(i.tag_id!).then(
          (tag): { tag: Tag | null; err?: string } => ({ tag }),
          (e) => (isNotFound(e) ? { tag: null } : { tag: null, err: (e as Error).message || "error" }))))
        if (alive) setGot((g) => {
          const before = new Map(g?.id === reportId ? g.slides.flatMap((s) => s.kind === "tag" ? [[s.tagId, s.tag] as const] : []) : [])
          return {
            id: reportId, report: r,
            slides: items.map((i, k): Slide => {
              const t = tags[k]
              if (!t) return i.kind === "measurement" ? { kind: "measurement", itemId: i.id, item: i } : { kind: "picture", itemId: i.id, item: i }
              const was = before.get(i.tag_id!)
              return t.err && was ? { kind: "tag", itemId: i.id, tagId: i.tag_id!, tag: was } : { kind: "tag", itemId: i.id, tagId: i.tag_id!, ...t } // a failed refresh keeps what is shown
            }),
          }
        })
      } catch (e) { if (alive) setGot({ id: reportId, report: null, slides: [], err: (e as Error).message }) }
    })()
    return () => { alive = false }
  }, [reportId, nonce, tagTick, measureTick]) // a tag / measurement edited anywhere in the app (the position is kept)

  const slides = got?.id === reportId ? got.slides : []
  const n = slides.length
  const k = Math.min(pos, Math.max(n - 1, 0))
  React.useEffect(() => { if (n) writePos(reportId, k) }, [reportId, k, n])
  const go = React.useCallback((d: number) => setPos((p) => Math.max(0, Math.min(n - 1, Math.min(p, n - 1) + d))), [n])
  const exit = React.useCallback(() => { clearHash(); openReport(reportId) }, [openReport, reportId])

  // ← / → step, Esc leaves (all ignored while typing in a field). Not gated on defaultPrevented:
  // the status toggle group's own arrow-key focus handling must not swallow "next".
  React.useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || inField()) return
      if (e.key === "ArrowRight" || e.key === "PageDown") { e.preventDefault(); go(1) }
      else if (e.key === "ArrowLeft" || e.key === "PageUp") { e.preventDefault(); go(-1) }
      else if (e.key === "Escape") exit()
    }
    window.addEventListener("keydown", h)
    return () => window.removeEventListener("keydown", h)
  }, [go, exit])

  const addOpen = async () => {
    setBusy(true)
    try {
      const r = await post<{ added: number }>(`/api/reports/${reportId}/tags`, {})
      toast.success(r.added ? `Added ${r.added} open question${r.added === 1 ? "" : "s"}` : "No open questions to add")
      setNonce((x) => x + 1)
    } catch (e) { toast.error((e as Error).message) } finally { setBusy(false) }
  }
  const setTag = (t: Tag) => setGot((g) => g && { ...g, slides: g.slides.map((s) => (s.kind === "tag" && s.tagId === t.id ? { ...s, tag: t } : s)) })

  const cur = slides[k]
  return (
    <div className="fixed inset-0 z-50 flex flex-col bg-background text-foreground" role="dialog" aria-modal="true" aria-label="Appointment walkthrough">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b px-4">
        <span className="text-xs font-medium tracking-wide text-muted-foreground uppercase">Appointment</span>
        <h1 className="min-w-0 flex-1 truncate text-base font-semibold">{got?.report?.title ?? "Loading…"}</h1>
        {n > 0 && <span className="text-sm text-muted-foreground tabular-nums" aria-live="polite">{k + 1} of {n}</span>}
        <Button variant="ghost" size="sm" onClick={exit} title="Leave the walkthrough (Esc)"><XIcon /> Exit</Button>
      </header>

      {!got || got.id !== reportId ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-muted-foreground"><LoaderIcon className="size-4 animate-spin" /> Loading…</div>
      ) : got.err ? (
        <div className="flex flex-1 items-center justify-center p-6 text-destructive">{got.err}</div>
      ) : !n ? (
        <div className="m-auto grid max-w-md gap-3 p-6 text-center text-muted-foreground">
          <p>This report has no tags, measurements or views yet. Tag or measure spots on your scans (the <b>Tag</b> and <b>Measure</b> tools in the viewer), then add them here.</p>
          <Button className="justify-self-center" onClick={addOpen} disabled={busy}>{busy && <LoaderIcon className="animate-spin" />} Add all open questions</Button>
        </div>
      ) : (
        cur.kind === "measurement" ? (
          <MeasureSlide key={cur.itemId} item={cur.item} onLeave={() => { clearHash(); setApptReturn(reportId) }} />
        ) : cur.kind === "picture" ? (
          <PictureSlide key={cur.itemId} item={cur.item} onLeave={() => { clearHash(); setApptReturn(reportId) }} />
        ) : (
          <TagSlide key={cur.itemId} slide={cur} onTag={setTag} onRetry={() => setNonce((x) => x + 1)}
            onLeave={() => { clearHash(); setApptReturn(reportId) }} />
        )
      )}

      {n > 0 && (
        <footer className="flex h-14 shrink-0 items-center gap-3 border-t px-4">
          <Button variant="outline" size="lg" onClick={() => go(-1)} disabled={k === 0} title="Previous (←)"><ArrowLeftIcon /> Back</Button>
          <div className="flex flex-1 items-center justify-center gap-1.5" aria-hidden>
            {slides.map((s, j) => (
              <button key={s.itemId} tabIndex={-1} onClick={() => setPos(j)}
                title={s.kind === "tag" ? s.tag?.title ?? "Deleted tag" : s.kind === "picture" ? (s.item.view?.name ?? (s.item.kind === "view" ? "Deleted view" : "Picture")) : s.item.measurement ? measureName(s.item.measurement) : "Deleted measurement"}
                className={cn("h-2 rounded-full transition-all", j === k ? "w-6 bg-info" : "w-2 bg-muted-foreground/40 hover:bg-muted-foreground")}
                style={j === k ? (s.kind === "tag" ? (s.tag ? { background: tagColor(s.tag) } : undefined) : s.kind === "measurement" && s.item.measurement ? { background: measureColor(s.item.measurement) } : undefined) : undefined} />
            ))}
          </div>
          <Button size="lg" onClick={() => go(1)} disabled={k >= n - 1} title="Next (→)">Next <ArrowRightIcon /></Button>
        </footer>
      )}
    </div>
  )
}
