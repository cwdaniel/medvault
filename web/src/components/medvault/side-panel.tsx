"use client"

import * as React from "react"
import { FlagIcon, Loader2Icon, VideoIcon } from "lucide-react"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { post, type BrainResult, type Finding, type SeriesDetail } from "@/lib/api"
import { parseNote, type NotePart } from "@/lib/notes"
import { listViews, type SavedView } from "@/lib/views-api"
import { cn } from "@/lib/utils"
import { segResult, useMV, visionNotes, type Tab } from "./store"
import { brainHint, fmtMl, groupVolumes } from "./brain-map"
import { RichText } from "./rich-text"
import { prettyName } from "./show-only"
import { TagsPanel } from "./tags-panel"
import { MeasurementsPanel } from "./measure-card"
import { AddToReportButton } from "./add-to-report"
import { AssistantChat } from "./assistant-chat"

function NoteText({ parts, q }: { parts: NotePart[]; q?: boolean }) {
  return (
    <div className="text-[13px] leading-relaxed whitespace-pre-wrap">
      {parts.map((p, i) => typeof p === "string" ? <RichText key={i} text={p} /> : (
        <span key={i} className={cn("mx-0.5 inline-block min-w-[17px] rounded px-1 text-center align-[1px] text-[11px] font-bold",
          q ? "bg-info/15 text-info" : "bg-flag/15 text-flag")}>{p.mark}</span>
      ))}
    </div>
  )
}

function NoteCard({ f, current, onClick, q, heading }: { f: Finding; current: boolean; onClick: () => void; q?: boolean; heading?: string }) {
  const { setFocusFid } = useMV()
  const p = parseNote(f.content as string, q ? "Q" : "")
  return (
    <div
      onClick={onClick}
      onMouseEnter={() => setFocusFid(String(f.id))}
      onMouseLeave={() => setFocusFid(null)}
      className={cn(
        "cursor-pointer rounded-lg border bg-card p-3 transition-colors hover:border-info/60",
        !q && f.title === "flag" && "border-l-4 border-l-flag",
        !q && f.title === "clear" && "border-l-4 border-l-ok",
        current && "ring-1 ring-info/70",
      )}
    >
      <div className="mb-1.5 flex justify-between text-xs text-muted-foreground">
        <span>Image {(f.image_index ?? 0) + 1}{p.boxes.length ? ` · ${p.boxes.length} marked` : ""}</span>
        {!q && <span>{f.title === "flag" ? <span className="text-flag"><FlagIcon className="mr-1 inline size-3" />worth a look</span> : f.title === "clear" ? "nothing obvious" : ""}</span>}
      </div>
      {heading && <div className="mb-2 text-[13px] font-semibold">{heading}</div>}
      <NoteText parts={p.parts} q={q} />
    </div>
  )
}

function Notes({ s }: { s: SeriesDetail }) {
  const { idx, setIdx, status } = useMV()
  const notes = visionNotes(s)
  const st = status?.ollama
  const sorted = [...notes].sort((a, b) => Number(b.title === "flag") - Number(a.title === "flag") || a.image_index - b.image_index)
  return (
    <div className="flex flex-col gap-2.5">
      {st && !st.vision_ok && <Alert className="border-flag/40 text-flag"><AlertDescription>{st.message || "Vision model unavailable"}</AlertDescription></Alert>}
      {!notes.length && <p className="text-sm text-muted-foreground">No AI notes for this series yet. Run AI on the study, or use the <b>Ask</b> tab on any image.</p>}
      {sorted.map((f) => <NoteCard key={f.id} f={f} current={f.image_index === idx} onClick={() => setIdx(f.image_index)} />)}
    </div>
  )
}

/** the "synthseg" finding: brain structures with their volumes, by group */
function BrainDetail({ r }: { r: BrainResult }) {
  const groups = groupVolumes(r)
  if (!groups.length) return null
  return (
    <section aria-labelledby="brain-detail-h" className="flex flex-col gap-1.5">
      <h3 id="brain-detail-h" className="text-[13px] font-semibold">Brain detail</h3>
      <p className="text-xs text-muted-foreground">
        Volumes are automatic estimates by {r.source || "SynthSeg"}, measured on this scan — not a clinical measurement.
        See them in 3D with Brain detail → Show only.
      </p>
      <table className="w-full text-[12.5px]">
        <thead><tr className="text-left text-muted-foreground"><th className="py-1 font-medium">Structure</th><th className="text-right font-medium">Volume</th></tr></thead>
        {groups.map((g) => (
          <tbody key={g.id}>
            <tr className="border-t">
              <th colSpan={2} scope="colgroup" className="pt-2 pb-0.5 text-left text-[11.5px] font-semibold text-muted-foreground">
                {g.label}{brainHint(g.id) ? <span className="font-normal"> · {brainHint(g.id)}</span> : null}
              </th>
            </tr>
            {g.rows.map((x) => (
              <tr key={x.id} className="border-t border-border/50">
                <td className="py-0.5">{x.name}</td><td className="text-right tabular-nums">{fmtMl(x.volume_ml)}</td>
              </tr>
            ))}
          </tbody>
        ))}
      </table>
    </section>
  )
}

function Organs({ s }: { s: SeriesDetail }) {
  const brain = s.findings.find((f) => f.kind === "synthseg")?.content as BrainResult | undefined
  const b = brain && typeof brain === "object" && (brain.structures?.length || brain.lobes?.length) ? brain : null
  if (!b) return <BodyOrgans s={s} />
  return (
    <div className="flex flex-col gap-4">
      <BrainDetail r={b} />
      {segResult(s) && <BodyOrgans s={s} />}
    </div>
  )
}

function BodyOrgans({ s }: { s: SeriesDetail }) {
  const { setIdx, idx, setFocusFid, status } = useMV()
  const r = segResult(s)
  if (s.modality !== "CT" && !r) return <p className="text-sm text-muted-foreground">Organ mapping (TotalSegmentator) runs on CT scans{s.modality === "MR" ? " and on one MRI series per study (other MRI series: map structures from the 3D view)" : ""}. This series is {s.modality}.</p>
  if (!r) return <p className="text-sm text-muted-foreground">No organ map yet. {status?.totalseg ? "Run AI on this study." : "TotalSegmentator is not installed. Run setup.bat again, then restart MedVault."}</p>
  if (r.error) return <Alert variant="destructive"><AlertDescription>{r.error}</AlertDescription></Alert>
  const atEdge = r.at_edge ?? []
  return (
    <div className="flex flex-col gap-2.5">
      {r.flags.map((f, i) => (
        <Alert key={i} className="cursor-pointer border-flag/40 text-flag" onClick={() => setIdx(f.slice ?? idx)}
          onMouseEnter={() => setFocusFid("seg")} onMouseLeave={() => setFocusFid(null)}>
          <AlertDescription className="text-flag">⚑ {f.note}{r.overlay && <span className="text-muted-foreground"> (dashed box on the image)</span>}</AlertDescription>
        </Alert>
      ))}
      {!!r.not_found.length && (
        <Alert className="border-flag/40"><AlertDescription>Not found on this scan: {r.not_found.join(", ").replace(/_/g, " ")}. Could be removed surgically, outside the scanned area, or a miss.</AlertDescription></Alert>
      )}
      {!!atEdge.length && (
        <p className="text-xs text-muted-foreground">
          Found but cut off by the scan edge: {atEdge.map(prettyName).join(", ")}. Shown in the 3D view, but no volume is measured (only part of {atEdge.length > 1 ? "each" : "it"} was scanned).
        </p>
      )}
      {(r.structures.length > 0 || !atEdge.length) && (
        <p className="text-xs text-muted-foreground">{r.structures.length} structure{r.structures.length === 1 ? "" : "s"} measured{r.structures.length ? <>. Click a row to jump to where it&apos;s largest{r.overlay ? "; turn on Organ overlay to see the map" : ""}</> : ""}.</p>
      )}
      {r.structures.length > 0 && <table className="w-full text-[12.5px]">
        <thead><tr className="text-left text-muted-foreground"><th className="py-1 font-medium">Structure</th><th className="font-medium">Volume (mL)</th><th className="font-medium">{r.intensity_unit === "signal" ? "Mean signal" : "Mean HU"}</th></tr></thead>
        <tbody>
          {r.structures.map((x) => (
            <tr key={x.name} className="cursor-pointer border-t hover:bg-muted/40" onClick={() => x.slice != null && setIdx(x.slice)}>
              <td className="py-1">{x.name.replace(/_/g, " ")}</td><td>{x.volume_ml}</td><td>{x.mean_hu}</td>
            </tr>
          ))}
        </tbody>
      </table>}
    </div>
  )
}

function Ask({ s }: { s: SeriesDetail }) {
  const { idx, setIdx, preset, wl, reloadSeries } = useMV()
  const [q, setQ] = React.useState("")
  const [busy, setBusy] = React.useState(false)
  const [err, setErr] = React.useState<string | null>(null)
  const qs = s.findings.filter((f) => f.kind === "question").reverse()
  const ask = async () => {
    setBusy(true); setErr(null)
    try {
      const body: Record<string, unknown> = { series_uid: s.series_uid, index: idx, question: q, preset }
      if (wl) { body.wc = wl.wc; body.ww = wl.ww } // send exactly what's on screen
      await post("/api/ask", body)
      setQ("")
      await reloadSeries()
    } catch (e) { setErr((e as Error).message) }
    setBusy(false)
  }
  return (
    <div className="flex flex-col gap-2.5">
      <p className="text-xs text-muted-foreground">Ask MedGemma about the image shown now (image <b>{idx + 1}</b>). It sees exactly what&apos;s on screen, including your brightness/contrast.</p>
      <Textarea rows={3} value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Is there anything unusual about the kidneys on this slice?" />
      <div className="flex justify-end">
        <Button onClick={ask} disabled={busy}>{busy ? <><Loader2Icon className="animate-spin" /> MedGemma is looking…</> : "Ask about this image"}</Button>
      </div>
      {err && <Alert variant="destructive"><AlertDescription>{err}</AlertDescription></Alert>}
      {qs.map((f) => <NoteCard key={f.id} f={f} q heading={f.title || ""} current={f.image_index === idx} onClick={() => setIdx(f.image_index ?? 0)} />)}
    </div>
  )
}

function Info({ s }: { s: SeriesDetail }) {
  const rows: [string, unknown][] = [["Series", s.description], ["Modality", s.modality], ["Body part", s.body_part], ["Images", s.info.count],
    ...Object.entries(s.info).filter(([k]) => k !== "count")]
  return (
    <div>
      <table className="w-full text-[12.5px]">
        <tbody>
          {rows.filter((r) => r[1] !== "" && r[1] != null).map(([k, v]) => (
            <tr key={k} className="border-t first:border-t-0"><td className="py-1 pr-3 text-muted-foreground">{k}</td><td className="break-all">{String(v)}</td></tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 text-xs break-all text-muted-foreground">Stored in {s.path}</p>
    </div>
  )
}

export function SidePanel() {
  const { series, tab, setTab } = useMV()
  if (!series) return null
  return (
    <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="flex h-full min-h-0 flex-col gap-0 bg-card">
      <TabsList variant="line" className="w-full shrink-0 justify-start border-b px-2">
        <TabsTrigger value="assistant">Assistant</TabsTrigger>
        <TabsTrigger value="notes">AI notes</TabsTrigger>
        <TabsTrigger value="organs">Organs</TabsTrigger>
        <TabsTrigger value="ask">Ask</TabsTrigger>
        <TabsTrigger value="tags">Tags</TabsTrigger>
        <TabsTrigger value="measure">Measurements</TabsTrigger>
        <TabsTrigger value="info">Info</TabsTrigger>
      </TabsList>
      <div className="min-h-0 flex-1 overflow-auto p-3">
        <TabsContent value="assistant" className="h-full"><AssistantChat compact /></TabsContent>
        <TabsContent value="notes"><Notes s={series} /></TabsContent>
        <TabsContent value="organs"><Organs s={series} /></TabsContent>
        <TabsContent value="ask"><Ask s={series} /></TabsContent>
        <TabsContent value="tags"><TagsPanel /></TabsContent>
        <TabsContent value="measure"><MeasurementsPanel /><SavedViewsList /></TabsContent>
        <TabsContent value="info"><Info s={series} /></TabsContent>
      </div>
    </Tabs>
  )
}

/** the Measurements tab's "Saved views": this study's Fly views; a click opens Fly on it */
function SavedViewsList() {
  const { study, series, openFly, openStudy } = useMV()
  const studyUid = study?.study_uid
  const [got, setGot] = React.useState<{ study: string; list: SavedView[] | null } | null>(null)
  React.useEffect(() => {
    if (!studyUid) return
    let alive = true
    listViews({ study_uid: studyUid }).then((l) => alive && setGot({ study: studyUid, list: l })).catch(() => alive && setGot({ study: studyUid, list: null }))
    return () => { alive = false }
  }, [studyUid])
  const list = got && got.study === studyUid ? got.list : null
  if (!study) return null
  const name = new Map(study.series.map((s) => [s.series_uid, s.description || s.modality]))
  return (
    <section className="mt-4 flex flex-col gap-1.5 border-t pt-3" aria-labelledby="mv-saved-views-h">
      <h3 id="mv-saved-views-h" className="text-[13px] font-semibold">Saved views</h3>
      {list === null && got?.study === studyUid && <p className="text-xs text-destructive">Couldn&apos;t load the saved views — check the connection.</p>}
      {list && !list.length && (
        <p className="text-xs text-muted-foreground">
          None yet. Open a scan in <b>Fly</b> (the 3D view&apos;s Fly button), fly to a spot, then <b>Views → Save view</b> to come back to it.
        </p>
      )}
      {list?.map((v) => (
        <div key={v.id} className="grid gap-1 rounded-lg border bg-card px-2.5 py-2 transition-colors hover:border-info/60">
          <button onClick={() => openFly(v.series_uid, { view: { id: v.id } })} className="flex items-center gap-2 text-left" title="Open this view in Fly">
            <VideoIcon className="size-3.5 shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[13px] font-medium">{v.name}</span>
              <span className="block text-[11px] text-muted-foreground">{name.get(v.series_uid) || "Series"}{v.series_uid === series?.series_uid ? " · this series" : ""}</span>
            </span>
          </button>
          <AddToReportButton compact label="Add to report…" className="justify-self-start" heading="Add this view to a report"
            description="The fly-through view opens on it for a moment to take its picture, then brings you back here."
            send={async (rid) => {
              const back = study.study_uid
              openFly(v.series_uid, { view: { id: v.id }, addToReport: { reportId: rid, back: () => { openStudy(back, true) } } })
              return "Taking its picture in the fly-through view…"
            }} />
        </div>
      ))}
    </section>
  )
}
