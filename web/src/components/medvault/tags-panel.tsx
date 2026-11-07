"use client"

// Tag lists: the side panel's "Tags" tab (this study's tags) and the rows the Questions view
// reuses. One global order (POST /api/tags/order); moving a tag swaps it with its visible
// neighbour, so filtered-out tags keep their places.

import * as React from "react"
import { ArrowDownIcon, ArrowUpIcon, MessageCircleQuestionMarkIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import {
  STATUSES, STATUS_LABEL, listTags, moveInOrder, orderTags, tagColor,
  type Tag, type TagStatus,
} from "@/lib/tags-api"
import { cn } from "@/lib/utils"
import { useMV } from "./store"
import { TagCard } from "./tag-card"

export type StatusFilter = TagStatus | "all"

export function StatusFilterBar({ value, onChange }: { value: StatusFilter; onChange: (v: StatusFilter) => void }) {
  return (
    <ToggleGroup size="sm" variant="outline" spacing={0} value={[value]} onValueChange={(v) => v[0] && onChange(v[0] as StatusFilter)}>
      <ToggleGroupItem value="all" className="px-2 text-xs">All</ToggleGroupItem>
      {STATUSES.map((s) => <ToggleGroupItem key={s.v} value={s.v} className="px-2 text-xs">{s.label}</ToggleGroupItem>)}
    </ToggleGroup>
  )
}

const STATUS_TONE: Record<TagStatus, string> = {
  open: "bg-flag/15 text-flag", asked: "bg-info/15 text-info", answered: "bg-ok/15 text-ok",
}

export function TagRow({ t, sub, current, onOpen, onMove, first, last }: {
  t: Tag; sub?: string; current?: boolean; onOpen: () => void
  onMove: (dir: -1 | 1) => void; first: boolean; last: boolean
}) {
  return (
    <div role="button" tabIndex={0} onClick={onOpen} onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onOpen() } }}
      className={cn("group flex cursor-pointer gap-2 rounded-lg border bg-card p-2.5 transition-colors hover:border-info/60",
        current && "ring-1 ring-info/70")}>
      <span className="mt-1 size-3 shrink-0 rounded-full" style={{ background: tagColor(t) }} />
      <div className="min-w-0 flex-1">
        <div className="flex items-start gap-2">
          <span className="min-w-0 flex-1 text-[13px] font-semibold break-words">{t.title}</span>
          <Badge className={cn("h-4 shrink-0 px-1.5 text-[10px]", STATUS_TONE[t.status])}>{STATUS_LABEL[t.status]}</Badge>
        </div>
        {sub && <div className="text-[11px] text-muted-foreground">{sub}</div>}
        {t.note && <div className="mt-1 line-clamp-2 text-xs text-muted-foreground">{t.note}</div>}
        {t.question && (
          <div className="mt-1 flex gap-1 text-xs">
            <MessageCircleQuestionMarkIcon className="mt-px size-3.5 shrink-0 text-info" />
            <span className="line-clamp-3">{t.question}</span>
          </div>
        )}
        {t.answer && <div className="mt-1 line-clamp-2 text-xs"><span className="text-muted-foreground">Answer: </span>{t.answer}</div>}
      </div>
      <div className="flex shrink-0 flex-col opacity-60 group-hover:opacity-100">
        <Button size="icon-xs" variant="ghost" disabled={first} title="Move up" onClick={(e) => { e.stopPropagation(); onMove(-1) }}><ArrowUpIcon /></Button>
        <Button size="icon-xs" variant="ghost" disabled={last} title="Move down" onClick={(e) => { e.stopPropagation(); onMove(1) }}><ArrowDownIcon /></Button>
      </div>
    </div>
  )
}

/** Reorder helper shared by both lists: optimistic local order, then the server's. */
export function useTagMover(setList: React.Dispatch<React.SetStateAction<Tag[] | null>>, bumpTags: () => void) {
  return React.useCallback(async (all: Tag[], visible: Tag[], id: number, dir: -1 | 1) => {
    const ids = moveInOrder(all.map((t) => t.id), visible.map((t) => t.id), id, dir)
    if (!ids) return
    const byId = new Map(all.map((t) => [t.id, t]))
    setList((cur) => {
      if (!cur) return cur
      const moved = new Set(ids)
      const order = ids.map((i) => byId.get(i)!)
      let k = 0
      return cur.map((t) => (moved.has(t.id) ? order[k++] : t))
    })
    try { await orderTags(ids) } catch (e) { toast.error((e as Error).message) }
    bumpTags()
  }, [setList, bumpTags])
}

export function TagsPanel() {
  const { study, series, tagTick, tagFocus, setTagFocus, tagDraft, setTagDraft, setTagTool, setWant3d, openTag, bumpTags } = useMV()
  const [filter, setFilter] = React.useState<StatusFilter>("all")
  const [got, setGot] = React.useState<{ study: string; list: Tag[] } | null>(null)
  const studyUid = study?.study_uid
  React.useEffect(() => {
    if (!studyUid) return
    let alive = true
    listTags({ study_uid: studyUid }).then((l) => alive && setGot({ study: studyUid, list: l })).catch(() => {})
    return () => { alive = false }
  }, [studyUid, tagTick])
  const all = got && got.study === studyUid ? got.list : null
  const setList: React.Dispatch<React.SetStateAction<Tag[] | null>> = React.useCallback((u) => {
    setGot((g) => {
      if (!g) return g
      const next = typeof u === "function" ? u(g.list) : u
      return next ? { ...g, list: next } : g
    })
  }, [])
  const move = useTagMover(setList, bumpTags)
  if (!study) return null
  const seriesName = new Map(study.series.map((s) => [s.series_uid, s.description || s.modality]))
  const shown = (all || []).filter((t) => filter === "all" || t.status === filter)
  return (
    <div className="flex flex-col gap-2.5">
      {tagDraft ? (
        <TagCard key={`draft-${tagDraft.image_index}-${tagDraft.point.join(",")}`} draft={tagDraft} onClose={() => setTagDraft(null)}
          onCreated={(t) => { setTagDraft(null); setTagTool(false); setTagFocus(t.id) }} />
      ) : tagFocus != null && (
        <TagCard key={tagFocus} tagId={tagFocus} onClose={() => setTagFocus(null)}
          onShow3d={series?.has_3d ? () => setWant3d(series.series_uid) : undefined} />
      )}
      <div className="flex flex-wrap items-center gap-2">
        <StatusFilterBar value={filter} onChange={setFilter} />
        <span className="ml-auto text-xs text-muted-foreground">{all ? `${all.length} tag${all.length === 1 ? "" : "s"}` : ""}</span>
      </div>
      {all && !all.length && (
        <p className="text-sm text-muted-foreground">
          No tags on this study yet. Turn on <b>Tag</b> in the viewer&apos;s toolbar (or press <b>T</b>), then click a spot — or press and drag around it — and write a note or a question for your doctor.
        </p>
      )}
      {all && !!all.length && !shown.length && <p className="text-sm text-muted-foreground">No {filter} tags.</p>}
      {shown.map((t, k) => (
        <TagRow key={t.id} t={t} current={t.id === tagFocus}
          sub={`${seriesName.get(t.series_uid) || "Series"}${t.series_uid === series?.series_uid ? " · this series" : ""}`}
          first={k === 0} last={k === shown.length - 1}
          onOpen={() => openTag(t)} onMove={(dir) => all && move(all, shown, t.id, dir)} />
      ))}
    </div>
  )
}
