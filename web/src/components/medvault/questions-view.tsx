"use client"

// Questions: every scan tag across all studies, grouped by study (newest date first), filterable
// by status, reorderable within a study. Click a tag → its study/series/image opens with the
// tag's card. "Add all open questions to a report…" fills a report (= the appointment).

import * as React from "react"
import { MessageCircleQuestionMarkIcon } from "lucide-react"
import { fmtDate, post } from "@/lib/api"
import { listTags, type Tag } from "@/lib/tags-api"
import { AddToReportButton } from "./add-to-report"
import { useMV } from "./store"
import { StatusFilterBar, TagRow, useTagMover, type StatusFilter } from "./tags-panel"

export function QuestionsView() {
  const { studies, tagTick, openTag, bumpTags, openAppointment } = useMV()
  const [filter, setFilter] = React.useState<StatusFilter>("all")
  const [list, setList] = React.useState<Tag[] | null>(null)
  React.useEffect(() => {
    let alive = true
    listTags().then((l) => alive && setList(l)).catch(() => alive && setList([]))
    return () => { alive = false }
  }, [tagTick])
  const move = useTagMover(setList, bumpTags)

  const groups = React.useMemo(() => {
    const by = new Map<string, Tag[]>()
    for (const t of list || []) by.set(t.study_uid, [...(by.get(t.study_uid) || []), t])
    const meta = new Map(studies.map((s) => [s.study_uid, s]))
    return [...by.entries()].map(([uid, tags]) => ({ uid, tags, study: meta.get(uid) }))
      .sort((a, b) => (b.study?.study_date || "").localeCompare(a.study?.study_date || ""))
  }, [list, studies])
  const openCount = (list || []).filter((t) => t.status === "open" && t.question?.trim()).length

  return (
    <div className="h-full overflow-auto">
      <div className="mx-auto flex max-w-3xl flex-col gap-4 p-4 lg:p-6">
        <div className="flex flex-wrap items-center gap-3">
          <div className="min-w-0 flex-1">
            <h1 className="flex items-center gap-2 text-lg font-semibold"><MessageCircleQuestionMarkIcon className="size-5 text-info" /> Questions for my doctor</h1>
            <p className="text-sm text-muted-foreground">Every spot you tagged on your scans. Click one to open it on the scan.</p>
          </div>
          <AddToReportButton compact label="Add all open questions to a report…" disabled={!openCount}
            heading="Add your open questions to a report"
            description="Every tag that is still open and has a question goes into the report (tags already in it are skipped). The report is what you walk through with your doctor."
            send={async (id) => {
              const r = await post<{ added: number }>(`/api/reports/${id}/tags`, {})
              return r.added ? `Added ${r.added} open question${r.added === 1 ? "" : "s"}` : "Those questions are already in that report"
            }} />
          <AddToReportButton compact label="Walk through with my doctor…" disabled={!list?.length}
            heading="Walk through with my doctor"
            description="Pick the report for this appointment (or name a new one). Your open questions are added to it, then the walkthrough opens full screen, one tag at a time."
            send={async (id) => {
              const r = await post<{ added: number }>(`/api/reports/${id}/tags`, {})
              openAppointment(id)
              return r.added ? `Added ${r.added} open question${r.added === 1 ? "" : "s"} — walking through` : "Walking through this report"
            }} />
        </div>
        <StatusFilterBar value={filter} onChange={setFilter} />
        {list && !list.length && (
          <p className="text-sm text-muted-foreground">No tags yet. Open a scan, turn on <b>Tag</b> in the viewer&apos;s toolbar (or press <b>T</b>), and click the spot you want to ask about.</p>
        )}
        {groups.map((g) => {
          const shown = g.tags.filter((t) => filter === "all" || t.status === filter)
          if (!shown.length) return null
          return (
            <section key={g.uid} className="flex flex-col gap-2">
              <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                {fmtDate(g.study?.study_date) || "Unknown date"} · {g.study?.description || "Study"}
              </h2>
              {shown.map((t, k) => (
                <TagRow key={t.id} t={t} first={k === 0} last={k === shown.length - 1}
                  onOpen={() => openTag(t)} onMove={(dir) => move(g.tags, shown, t.id, dir)} />
              ))}
            </section>
          )
        })}
        {list && !!list.length && groups.every((g) => !g.tags.some((t) => filter === "all" || t.status === filter)) && (
          <p className="text-sm text-muted-foreground">No {filter} tags.</p>
        )}
      </div>
    </div>
  )
}
