"use client"

// The 3D view's "Show only…" panel: tick the structures to keep (with their label colours),
// quick presets (Brain / Spine / Organs), All / None, and how the rest is treated (hidden or
// faded). Pure UI: View3D owns the selection and applies it to NiiVue (see show-only.ts).

import * as React from "react"
import { XIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Slider } from "@/components/ui/slider"
import type { OnlyMode, OnlyPreset, Structure } from "./show-only"

const FADE_TIP = "How much dimmer everything that isn't ticked gets (within the current brightness/contrast): " +
  "30% = a bit dimmer, 50% = a quarter as bright, 70% = faint but still visible (see-through in 3D), 100% = gone, same as Hide"

const sameSet = (a: ReadonlySet<number>, ids: number[]) => a.size === ids.length && ids.every((i) => a.has(i))

export function ShowOnlyPanel({ list, presets, only, setOnly, mode, setMode, fade, setFade, onClose }: {
  list: Structure[]
  presets: OnlyPreset[]
  /** selected label ids; null = everything (filter off) */
  only: ReadonlySet<number> | null
  setOnly: (s: ReadonlySet<number> | null) => void
  mode: OnlyMode
  setMode: (m: OnlyMode) => void
  fade: number
  setFade: (f: number) => void
  onClose: () => void
}) {
  const [q, setQ] = React.useState("")
  const all = React.useMemo(() => list.map((s) => s.id), [list])
  const sel = only ?? new Set(all)
  // "all ticked" is the same as the filter being off: keep one canonical form (null)
  const commit = (s: Set<number>) => setOnly(sameSet(s, all) ? null : s)
  const toggle = (id: number) => {
    const s = new Set(sel)
    if (s.has(id)) s.delete(id)
    else s.add(id)
    commit(s)
  }
  const shown = q.trim() ? list.filter((s) => s.name.toLowerCase().includes(q.trim().toLowerCase())) : list
  const btn = "h-6 px-2 text-[11px] text-white hover:bg-white/15 hover:text-white"
  return (
    <div role="group" aria-label="Show only some structures"
      className="pointer-events-auto absolute top-2 left-3 flex max-h-[calc(100%-1rem)] w-64 flex-col rounded-md bg-black/75 p-2 text-[12px] text-white/90 shadow-lg ring-1 ring-white/15">
      <div className="mb-1 flex items-center justify-between">
        <b className="text-[12px] font-medium">Show only…</b>
        <button type="button" onClick={onClose} aria-label="Close Show only" className="rounded p-0.5 hover:bg-white/15"><XIcon className="size-3.5" /></button>
      </div>
      {presets.length > 0 && (
        <div className="mb-1 flex flex-wrap gap-1">
          {presets.map((p) => {
            const on = !!only && sameSet(only, p.ids)
            return (
              <Button key={p.id} size="xs" variant="ghost" aria-pressed={on} title={p.tip} onClick={() => commit(new Set(p.ids))}
                className={`${btn} ${on ? "bg-white/25" : "bg-white/5"}`}>{p.label}</Button>
            )
          })}
        </div>
      )}
      <div className="mb-1 flex items-center gap-1">
        <Button size="xs" variant="ghost" className={btn} onClick={() => setOnly(null)} aria-pressed={!only} title="Show everything again (the untouched scan)">All</Button>
        <Button size="xs" variant="ghost" className={btn} onClick={() => setOnly(new Set())} title="Untick everything, then tick what you want">None</Button>
        <span className="ml-auto text-[11px] text-white/60">{only ? `${only.size} of ${list.length}` : "showing all"}</span>
      </div>
      {list.length > 12 && (
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter structures…" aria-label="Filter structures"
          className="mb-1 h-6 rounded border border-white/20 bg-white/10 px-1.5 text-[12px] text-white outline-none placeholder:text-white/50 focus-visible:border-white/50" />
      )}
      <ul className="min-h-0 flex-1 overflow-auto pr-1">
        {shown.map((s) => (
          <li key={s.id}>
            <label className="flex cursor-pointer items-center gap-1.5 rounded px-1 py-0.5 hover:bg-white/10">
              <input type="checkbox" checked={sel.has(s.id)} onChange={() => toggle(s.id)} className="size-3.5 accent-sky-400" />
              <i className="inline-block size-2.5 shrink-0 rounded-sm" style={{ background: `rgb(${s.rgb.join(",")})` }} />
              <span className="truncate">{s.name}</span>
            </label>
          </li>
        ))}
        {!shown.length && <li className="px-1 text-white/60">No structure matches “{q}”.</li>}
      </ul>
      <div className="mt-1.5 border-t border-white/15 pt-1.5">
        <div className="flex gap-1" role="radiogroup" aria-label="What happens to the rest">
          {([["hide", "Hide everything else", "Remove everything that isn't ticked from the scan, including skin and skull"],
            ["fade", "Fade everything else", "Keep the rest visible but dimmer, by the Fade amount below (100% = same as Hide)"]] as const).map(([m, label, tip]) => (
            <Button key={m} size="xs" variant="ghost" role="radio" aria-checked={mode === m} title={tip} onClick={() => setMode(m)}
              className={`${btn} ${mode === m ? "bg-white/25" : "bg-white/5"}`}>{label}</Button>
          ))}
        </div>
        {mode === "fade" && (
          <label className="mt-1.5 flex items-center gap-2 text-[11px] text-white/75" title={FADE_TIP}>Fade
            <Slider className="w-28 shrink-0 data-horizontal:w-28" min={0} max={1} step={0.05} value={[fade]} aria-label="Fade amount"
              onValueChange={(v) => setFade(Array.isArray(v) ? v[0] : (v as number))} />
            <span className="w-8 text-right tabular-nums">{Math.round(fade * 100)}%</span>
          </label>
        )}
        <p className="mt-1 text-[11px] leading-snug text-white/55">
          {!only ? "Untick structures, or pick a preset, to strip the rest away."
            : mode === "fade" ? "Fade: 30% a bit dimmer · 50% a quarter as bright · 70% faint (see-through in 3D) · 100% gone."
            : "Only the ticked structures keep their full scan."}
        </p>
      </div>
    </div>
  )
}
