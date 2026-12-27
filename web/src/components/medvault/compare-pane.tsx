"use client"

// One image pane of the Compare view: a header naming each date shown (date · sequence ·
// scanner, coloured older = blue / newer = amber) above a black stage of stacked images.
// Scrolling and right-drag are handled by the parent so every pane moves together.

import { request } from "@/lib/api"
import * as React from "react"
import { cn } from "@/lib/utils"

export type PaneLabel = {
  date: string
  seq: string
  scanner: string
  tone: "older" | "newer"
  /** e.g. "underneath", "on top at 50%", "showing" — small text after the label */
  note?: string
  dim?: boolean
}

export type Layer = { src: string; opacity?: number }

export function PaneHeader({ labels }: { labels: PaneLabel[] }) {
  return (
    <div className="flex min-h-7 flex-wrap items-center gap-x-4 gap-y-0.5 border-b bg-card px-2 py-1 text-xs">
      {labels.map((l, k) => (
        <span key={k} className={cn("min-w-0 transition-opacity", l.tone === "older" ? "text-info" : "text-flag", l.dim && "opacity-35")}>
          <span className="mr-1 rounded-sm border border-current/40 px-1 py-px text-[10px] uppercase">{l.tone}</span>
          <b className="font-semibold">{l.date || "date unknown"}</b> · {l.seq} · <span className="opacity-85">{l.scanner || "scanner unknown"}</span>
          {l.note && <span className="ml-1 text-muted-foreground">({l.note})</span>}
        </span>
      ))}
    </div>
  )
}

export function ComparePane({ labels, layers, corner, footer, className }: {
  labels: PaneLabel[]
  layers: Layer[]
  corner?: React.ReactNode
  footer?: React.ReactNode
  className?: string
}) {
  // remember which source failed and why (409 = still preparing, otherwise the server's message) to
  // say so instead of showing a broken image; keyed by src so a new slice clears it without an effect
  const [failed, setFailed] = React.useState<{ src: string; msg: string } | null>(null)
  const broken = failed && layers.some((l) => l.src === failed.src) ? failed.msg : null
  const onError = (src: string) => {
    request(src)
      .then(async (r) => {
        if (r.ok) return "This image didn't load. Scroll to try again."
        if (r.status === 409) return "Still preparing… this image appears when the alignment has finished."
        const j = await r.json().catch(() => ({}))
        return `This image isn't available: ${j.error || r.statusText}`
      })
      .catch(() => "This image isn't available (MedVault isn't answering).")
      .then((msg) => setFailed({ src, msg }))
  }
  return (
    <div className={cn("flex h-full min-h-0 min-w-0 flex-col", className)}>
      <PaneHeader labels={labels} />
      <div className="relative min-h-0 flex-1 overflow-hidden bg-black select-none">
        {layers.map((l, k) => (
          // eslint-disable-next-line @next/next/no-img-element
          <img key={k} src={l.src} alt="" draggable={false}
            className="pointer-events-none absolute inset-0 h-full w-full object-contain"
            style={l.opacity != null ? { opacity: l.opacity } : undefined}
            onError={() => onError(l.src)} />
        ))}
        {broken && (
          <div className="absolute inset-0 flex items-center justify-center p-4 text-center text-sm text-muted-foreground">
            {broken}
          </div>
        )}
        {corner && (
          <div className="pointer-events-none absolute top-2 right-3 text-right text-xs leading-relaxed text-white/85 [text-shadow:0_1px_2px_#000]">
            {corner}
          </div>
        )}
        {footer && (
          <div className="pointer-events-none absolute inset-x-0 bottom-0 px-3 py-1.5 text-xs [text-shadow:0_1px_2px_#000]">{footer}</div>
        )}
      </div>
    </div>
  )
}
