"use client"

// The tag card, at the top of the side panel's Tags tab: a new tag right after drawing it (title required),
// or an existing one — title, note, question for my doctor, colour, status, the doctor's answer,
// Delete, Add to report…, Show in 3D.

import * as React from "react"
import { BoxIcon, CheckIcon, LoaderIcon, MapPinIcon, RotateCcwIcon, Trash2Icon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { fmtDate, isNotFound, post } from "@/lib/api"
import {
  COLOR_NAME, MAX_TEXT, MAX_TITLE, PALETTE, STATUSES, createTag, deleteTag, getTag, is2D, tagColor, updateTag,
  type Draft, type Tag, type TagStatus,
} from "@/lib/tags-api"
import { cn } from "@/lib/utils"
import { AddToReportButton } from "./add-to-report"
import { useMV } from "./store"

/** color null = not picked yet (a new tag then gets the server's next palette colour) */
type Fields = { title: string; note: string; question: string; color: string | null; status: TagStatus; answer: string }

const fromTag = (t: Tag): Fields => ({
  title: t.title, note: t.note ?? "", question: t.question ?? "", color: tagColor(t), status: t.status, answer: t.answer ?? "",
})
const TEXT = ["title", "note", "question", "answer"] as const
type TextKey = (typeof TEXT)[number]
const without = <T extends object>(o: T, keys: string[]) => {
  const n = { ...o } as Record<string, unknown>
  for (const k of keys) delete n[k]
  return n as T
}

export function TagCard({ tagId, draft, onClose, onCreated, onShow3d }: {
  /** an existing tag, or … */
  tagId?: number
  /** … a just-drawn spot to make a new tag from */
  draft?: Draft
  onClose: () => void
  onCreated?: (t: Tag) => void
  /** shown when this series has a 3D view */
  onShow3d?: () => void
}) {
  const { series, study, studies, preset, wl, bumpTags, tagTick, setTagFocus, openTag } = useMV()
  const [tag, setTag] = React.useState<Tag | null>(null)
  const [gone, setGone] = React.useState(false) // the server says it was deleted
  const [retry, setRetry] = React.useState(0)
  // a new tag's fields …
  const [draftF, setDraftF] = React.useState<Fields>(() => ({
    title: "", note: "", question: "", color: null, status: "open", answer: "",
  }))
  // … or, for a saved tag, only what is being changed here: everything else shows the saved
  // value, so a refetch (tagTick — e.g. the doctor's answer typed in the walkthrough) shows up
  // and a save never sends a stale copy of a field this card didn't touch
  const [edit, setEdit] = React.useState<Partial<Fields>>({})
  const f: Fields = tag ? { ...fromTag(tag), ...edit } : draftF
  const tagRef = React.useRef<Tag | null>(null)
  React.useEffect(() => { tagRef.current = tag }, [tag])
  const [saving, setSaving] = React.useState(false)
  const savingRef = React.useRef(false) // a ref too: two Enters in one tick both see the old state
  const [err, setErr] = React.useState<string | null>(null)
  const isNew = tagId == null

  React.useEffect(() => {
    if (tagId == null) return
    let alive = true
    getTag(tagId).then((t) => { if (alive) { setTag(t); setGone(false); setErr(null) } })
      .catch((e) => {
        if (!alive) return
        if (isNotFound(e)) { setTag(null); setGone(true) }
        else if (!tagRef.current) setErr((e as Error).message || "Couldn't load this tag") // a failed refresh keeps what is shown
      })
    return () => { alive = false }
  }, [tagId, tagTick, retry])

  const set = <K extends keyof Fields>(k: K, v: Fields[K]) => {
    if (tag) setEdit((o) => ({ ...o, [k]: v }))
    else setDraftF((o) => ({ ...o, [k]: v }))
  }
  /** the text fields this card changed, as they would be saved */
  const changed = (t: Tag) => {
    const saved = fromTag(t), out: Partial<Record<TextKey, string>> = {}
    for (const k of TEXT) {
      const v = edit[k]
      if (v === undefined) continue
      const val = k === "title" ? v.trim() : v
      if (val !== saved[k]) out[k] = val
    }
    return out
  }
  const dirty = !!tag && Object.keys(changed(tag)).length > 0

  const save = async () => {
    if (savingRef.current) return // Enter pressed again while the first save is in flight
    if (!f.title.trim()) { setErr("Give the tag a short title"); return }
    savingRef.current = true; setSaving(true); setErr(null)
    try {
      if (isNew && draft && series && study) {
        const t = await createTag({
          study_uid: study.study_uid, series_uid: series.series_uid, title: f.title.trim(),
          note: f.note.trim() || undefined, question: f.question.trim() || undefined, color: f.color ?? undefined,
          // the 2D window the user saw goes with a 2D tag; a 3D-drawn one gets the server's default
          ...(is2D(draft)
            ? { image_index: draft.image_index, point_px: draft.point, outline_px: draft.outline, preset, ...(wl ? { wc: wl.wc, ww: wl.ww } : {}) }
            : { point_ras: draft.ras.point, outline_ras: draft.ras.outline, plane_normal_ras: draft.ras.normal }),
        })
        bumpTags()
        toast.success("Tag saved")
        onCreated?.(t)
      } else if (tag) {
        const sent = changed(tag)
        if (Object.keys(sent).length) {
          const t = await updateTag(tag.id, sent)
          setTag(t); bumpTags()
        }
        // drop the edits that were saved (keep anything typed while the save was in flight)
        setEdit((o) => without(o, TEXT.filter((k) => o[k] === undefined || (k === "title" ? o[k]!.trim() : o[k]) === (sent[k] ?? fromTag(tag)[k]))))
      }
    } catch (e) { setErr((e as Error).message) } finally { savingRef.current = false; setSaving(false) }
  }
  // status and colour of a saved tag change straight away (handy while talking to the doctor)
  const quick = async (k: "status" | "color", v: string) => {
    if (k === "color" && !tag && f.color === v) { set("color", null); return } // new tag: click again = automatic
    set(k, v as Fields[typeof k])
    if (!tag) return
    try { const t = await updateTag(tag.id, { [k]: v }); setTag(t); bumpTags() }
    catch (e) { setErr((e as Error).message) } // back to what is saved
    finally { setEdit((o) => (o[k] === v ? without(o, [k]) : o)) }
  }
  const remove = async () => {
    if (!tag || !confirm(`Delete the tag “${tag.title}”? Reports that include it will say it was deleted.`)) return
    try { await deleteTag(tag.id); bumpTags(); setTagFocus(null); toast.success("Tag deleted") }
    catch (e) { toast.error((e as Error).message) }
  }

  const elsewhere = tag && series && tag.series_uid !== series.series_uid
  const drawnOn = tag && fmtDate(studies.find((s) => s.study_uid === tag.study_uid)?.study_date)
  const where = draft ? (is2D(draft) ? `Image ${draft.image_index + 1} · ${draft.outline ? "outline" : "point"}` : `3D ${draft.tile} slice · ${draft.ras.outline ? "outline" : "point"}`) : tag ? (tag.outline_lps || tag.pixel_outline ? "Outline" : "Point") : ""

  return (
    <div className="flex flex-col rounded-lg border border-info/50 bg-card text-card-foreground shadow-sm"
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onClose() } }}>
      <div className="flex items-center gap-2 border-b px-3 py-2">
        <span className={cn("size-3 shrink-0 rounded-full", !f.color && "border border-dashed border-muted-foreground")} style={{ background: f.color ?? undefined }} />
        <span className="flex-1 text-sm font-semibold">{isNew ? "New tag" : "Tag"}</span>
        <span className="text-xs text-muted-foreground">{where}</span>
        <Button size="icon-xs" variant="ghost" onClick={onClose} title={isNew ? "Cancel (Esc)" : "Close (Esc)"}><XIcon /></Button>
      </div>
      {!isNew && !tag && !err && !gone && <div className="flex items-center gap-1.5 p-3 text-sm text-muted-foreground"><LoaderIcon className="size-3.5 animate-spin" /> Loading…</div>}
      {!isNew && gone && <div className="p-3 text-sm text-muted-foreground">This tag was deleted.</div>}
      {(isNew || tag) && (
        <div className="grid gap-2.5 p-3">
          {elsewhere && (
            <div className="rounded-md border border-info/40 bg-info/10 px-2 py-1.5 text-xs">
              Drawn on the {drawnOn || "other"} scan. Shown here mapped — <b>position approximate</b>.
              <Button size="xs" variant="link" className="h-auto px-0 text-info" onClick={() => openTag(tag)}><MapPinIcon /> Open where it was drawn</Button>
            </div>
          )}
          <div className="grid gap-1">
            <Label htmlFor="mv-tag-title">Title</Label>
            <Input id="mv-tag-title" autoFocus={isNew} maxLength={MAX_TITLE} value={f.title} placeholder="e.g. Bright spot near the left ventricle"
              onChange={(e) => set("title", e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") save() }} />
          </div>
          <div className="grid gap-1">
            <Label htmlFor="mv-tag-note">Note</Label>
            <Textarea id="mv-tag-note" rows={2} maxLength={MAX_TEXT} value={f.note} placeholder="What you noticed"
              onChange={(e) => set("note", e.target.value)} />
          </div>
          <div className="grid gap-1">
            <Label htmlFor="mv-tag-q">Question for my doctor</Label>
            <Textarea id="mv-tag-q" rows={2} maxLength={MAX_TEXT} value={f.question} placeholder="e.g. Is this new since 2024?"
              onChange={(e) => set("question", e.target.value)} />
          </div>
          <div className="flex items-center gap-1.5" role="radiogroup" aria-label="Colour">
            <span className="mr-1 text-xs text-muted-foreground">Colour</span>
            {PALETTE.map((c) => (
              <button key={c} role="radio" aria-checked={f.color === c} aria-label={COLOR_NAME[c] ?? c} title={COLOR_NAME[c] ?? c} onClick={() => quick("color", c)}
                className={cn("flex size-5 items-center justify-center rounded-full ring-offset-2 ring-offset-card", f.color === c && "ring-2 ring-foreground")}
                style={{ background: c }}>
                {f.color === c && <CheckIcon className="size-3 text-black" />}
              </button>
            ))}
          </div>
          {!isNew && (
            <>
              <div className="grid gap-1">
                <Label id="mv-tag-status">Status</Label>
                <ToggleGroup aria-labelledby="mv-tag-status" size="sm" variant="outline" spacing={0} value={[f.status]} onValueChange={(v) => v[0] && quick("status", v[0] as TagStatus)}>
                  {STATUSES.map((s) => <ToggleGroupItem key={s.v} value={s.v} className="px-2.5 text-xs">{s.label}</ToggleGroupItem>)}
                </ToggleGroup>
              </div>
              <div className="grid gap-1">
                <Label htmlFor="mv-tag-a">Doctor&apos;s answer</Label>
                <Textarea id="mv-tag-a" rows={2} maxLength={MAX_TEXT} value={f.answer} placeholder="What the doctor said"
                  onChange={(e) => set("answer", e.target.value)} />
              </div>
            </>
          )}
          {err && <div className="text-xs text-destructive">{err}</div>}
          <div className="flex flex-wrap items-center gap-1.5">
            {(isNew || dirty) && (
              <Button size="sm" onClick={save} disabled={saving || !f.title.trim()}>
                {saving && <LoaderIcon className="animate-spin" />} {isNew ? "Save tag" : "Save changes"}
              </Button>
            )}
            {isNew && <Button size="sm" variant="ghost" onClick={onClose}>Cancel</Button>}
            {tag && (
              <>
                <AddToReportButton compact label="Add to report…" heading="Add this tag to a report"
                  description="The report collects what you want to go through with your doctor — the tag prints with its image, note and question."
                  send={async (id) => {
                    const r = await post<{ id: number; already?: boolean }>(`/api/reports/${id}/items`, { kind: "tag", tag_id: tag.id })
                    if (r.already) return "This tag is already in that report"
                  }} />
                {onShow3d && !elsewhere && <Button size="xs" variant="outline" onClick={onShow3d}><BoxIcon /> Show in 3D</Button>}
                <Button size="icon-xs" variant="ghost" className="ml-auto text-muted-foreground hover:text-destructive" title="Delete this tag" onClick={remove}><Trash2Icon /></Button>
              </>
            )}
          </div>
        </div>
      )}
      {err && !isNew && !tag && !gone && (
        <div className="flex flex-wrap items-center gap-2 p-3 text-xs text-destructive">
          Couldn&apos;t load this tag — check the connection.
          <Button size="xs" variant="outline" onClick={() => { setErr(null); setRetry((x) => x + 1) }}><RotateCcwIcon /> Retry</Button>
        </div>
      )}
    </div>
  )
}
