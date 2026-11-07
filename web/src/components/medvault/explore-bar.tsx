"use client"

// The 3D view's collapsible "Explore" row: cutaway (Front / Side / Top / Corner, Depth, Tilt,
// Flip side, Cut at current slice, Off) and the slice planes drawn inside the 3D render.
// Pure UI: View3D owns the state and applies it to NiiVue (see explore3d.ts for the geometry).

import * as React from "react"
import { FlipHorizontal2Icon, LinkIcon, SquareDashedIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Slider } from "@/components/ui/slider"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import {
  AXES, AXIS_INDEX, PLANE_RGB, PRESETS, cutDir, dominantAxis, presetOf, sideName,
  type Axis, type Explore, type Preset,
} from "./explore3d"

const one = (v: number | readonly number[]) => (Array.isArray(v) ? v[0] : (v as number))

function Tip({ tip, children }: { tip: string; children: React.ReactElement }) {
  return (
    <Tooltip>
      <TooltipTrigger render={children} />
      <TooltipContent className="max-w-xs">{tip}</TooltipContent>
    </Tooltip>
  )
}

function Toggle({ on, onClick, tip, disabled, children }: {
  on: boolean; onClick: () => void; tip: string; disabled?: boolean; children: React.ReactNode
}) {
  return (
    <Tip tip={tip}>
      <Button size="xs" variant={on ? "secondary" : "ghost"} aria-pressed={on} onClick={onClick} disabled={disabled}>{children}</Button>
    </Tip>
  )
}

// literal class names (Tailwind can't see interpolated ones); data-horizontal: beats the Slider's own w-full
const W = { 16: "w-16 data-horizontal:w-16", 20: "w-20 data-horizontal:w-20", 32: "w-32 data-horizontal:w-32" } as const

function SliderLabel({ label, tip, w, ...p }: {
  label: string; tip: string; w: keyof typeof W; min: number; max: number; step: number; value: number
  disabled?: boolean; onValueChange: (v: number) => void
}) {
  return (
    <Tip tip={tip}>
      <label className="flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground">{label}
        <Slider className={`${W[w]} shrink-0`} min={p.min} max={p.max} step={p.step}
          value={[p.value]} disabled={p.disabled} aria-label={label} onValueChange={(v) => p.onValueChange(one(v))} />
      </label>
    </Tip>
  )
}

const PRESET_TEXT: Record<Preset, { label: string; tip: string }> = {
  front: { label: "Front", tip: "Cut in from the face / front (anterior). Flip side keeps the front instead." },
  side: { label: "Side (L)", tip: "Cut in from the patient's LEFT side. Flip side cuts from the patient's right." },
  top: { label: "Top", tip: "Cut down from the top of the head (superior). Flip side cuts up from below." },
}

/** plain-language summary of what is removed, e.g. "front removed · 50% deep" */
export function cutSummary(e: Explore, depth: number): string {
  if (!e.cut) return "No cut"
  if (e.linked && e.corner) {
    const s = AXES.map((a) => sideName(a, e.octant[AXIS_INDEX[a]]).replace("patient's ", "")).join("-")
    return `${s} corner removed at the crosshair`
  }
  const deep = `${Math.round(depth * 100)}% deep`
  if (e.linked) {
    const axis = dominantAxis(e)
    return `${sideName(axis, Math.sign(cutDir(e)[AXIS_INDEX[axis]]) || 1)} removed down to the ${axis} slice`
  }
  const p = presetOf(e)
  if (p) {
    const axis = PRESETS[p].axis
    return `${sideName(axis, Math.sign(cutDir(e)[AXIS_INDEX[axis]]) || 1)} removed · ${deep}`
  }
  return `tilted cut · ${deep}`
}

export function ExploreBar({ e, set, depth, onDepth, onCorner, disabled, noun, hasLabels }: {
  e: Explore
  set: (fn: (e: Explore) => Explore) => void
  /** the Depth slider's value (free depth, or derived from the crosshair when linked) */
  depth: number
  onDepth: (t: number) => void
  /** choose / re-aim the corner cut at the octant facing the viewer */
  onCorner: () => void
  disabled: boolean
  noun: string
  hasLabels: boolean
}) {
  const preset = e.cut && !e.corner ? (e.linked ? presetOf({ az: e.az, el: e.el }) : presetOf(e)) : null
  const pick = (p: Preset) => set((x) => ({ ...x, cut: true, corner: false, az: PRESETS[p].az, el: PRESETS[p].el, flip: false }))
  const anyPlane = AXES.some((a) => e.planes[a])
  return (
    <div className="border-b bg-card/60 px-2 py-1" role="group" aria-label="Explore inside the scan">
      <div className="flex flex-wrap items-center gap-1">
        <span className="mr-1 text-[11px] font-medium text-muted-foreground">Cut</span>
        <Toggle on={!e.cut} onClick={() => set((x) => ({ ...x, cut: false }))} disabled={disabled} tip="Show the whole scan (no cut)">Off</Toggle>
        {(Object.keys(PRESETS) as Preset[]).map((p) => (
          <Toggle key={p} on={preset === p} onClick={() => pick(p)} disabled={disabled}
            tip={e.linked ? `${PRESET_TEXT[p].tip} Linked: the cut follows the ${PRESETS[p].axis} slice.` : PRESET_TEXT[p].tip}>
            {p === "side" && preset === "side" && e.flip ? "Side (R)" : PRESET_TEXT[p].label}
          </Toggle>
        ))}
        <Toggle on={e.cut && e.linked && e.corner} onClick={onCorner} disabled={disabled}
          tip="Corner cut: remove the one-eighth wedge facing you, with its corner at the crosshair (where the three slices meet). Click again to aim it at the side you're looking from now.">
          <SquareDashedIcon /> Corner
        </Toggle>
        <SliderLabel label="Depth" min={0} max={1} step={0.005} value={depth} disabled={disabled} w={32}
          tip={e.linked ? `How far the cut goes in. Linked to the slices: moving this moves the ${e.corner ? "crosshair" : dominantAxis(e) + " slice"} too.`
            : `How far the cut goes in, from the surface (left) right through to the far side (right). Drag the ${noun} meanwhile to see the cut from any angle.`}
          onValueChange={onDepth} />
        <Toggle on={e.flip} disabled={disabled || !e.cut}
          // a corner flips by removing the opposite octant; its e.flip only records "flipped" for this button
          onClick={() => set((x) => (x.corner ? { ...x, octant: [-x.octant[0], -x.octant[1], -x.octant[2]], flip: !x.flip } : { ...x, flip: !x.flip }))}
          tip={e.corner ? "Remove the opposite corner instead" : "Keep the other half: cut from the opposite side"}>
          <FlipHorizontal2Icon /> Flip side
        </Toggle>
        <Toggle on={e.linked} disabled={disabled}
          onClick={() => set((x) => {
            // leaving a corner: its flip was about the octant, not the cut direction
            if (x.linked) return { ...x, linked: false, corner: false, flip: x.corner ? false : x.flip, depth }
            const axis = dominantAxis(x)
            const p = (Object.keys(PRESETS) as Preset[]).find((k) => PRESETS[k].axis === axis)!
            return { ...x, linked: true, cut: true, az: PRESETS[p].az, el: PRESETS[p].el }
          })}
          tip="Cut at current slice: the cut sits exactly on the slice you're looking at in Slices + 3D, so scrolling the slices peels the head back to that slice. Depth moves the slice too.">
          <LinkIcon /> Cut at current slice
        </Toggle>
        {!e.linked && (
          <>
            <SliderLabel label="Turn" min={-180} max={180} step={1} value={e.az} disabled={disabled} w={20}
              tip="Tilt the cut around the body: 0° = from the front, 90° = from the patient's left, −90° = from the right, 180° = from the back"
              onValueChange={(v) => set((x) => ({ ...x, cut: true, az: v }))} />
            <SliderLabel label="Tilt" min={-90} max={90} step={1} value={e.el} disabled={disabled} w={20}
              tip="Tilt the cut up or down: 90° = from the top, −90° = from below"
              onValueChange={(v) => set((x) => ({ ...x, cut: true, el: v }))} />
          </>
        )}
        <span className="mx-1 text-[11px] text-muted-foreground" aria-live="polite">{cutSummary(e, depth)}</span>
      </div>
      <div className="flex flex-wrap items-center gap-1">
        <span className="mr-1 text-[11px] font-medium text-muted-foreground">Slice planes</span>
        {AXES.map((a: Axis) => (
          <Toggle key={a} on={e.planes[a]} disabled={disabled} onClick={() => set((x) => ({ ...x, planes: { ...x.planes, [a]: !x.planes[a] } }))}
            tip={`Show where the ${a} slice is, as a coloured plane through the 3D view. It moves as you scroll or click the slices.`}>
            <i className="inline-block size-2.5 rounded-sm" style={{ background: `rgb(${PLANE_RGB[a].join(",")})` }} />
            {a[0].toUpperCase() + a.slice(1)}
          </Toggle>
        ))}
        <SliderLabel label="Opacity" min={0.1} max={1} step={0.05} value={e.planeOpacity} disabled={disabled || !anyPlane} w={16}
          tip="How solid the slice planes look" onValueChange={(v) => set((x) => ({ ...x, planeOpacity: v }))} />
        <span className="ml-auto text-[11px] text-muted-foreground">
          Drag to rotate · Use Depth to cut into {noun}{hasLabels ? " (organ colours are cut too)" : ""}
        </span>
      </div>
    </div>
  )
}
