// Types and URL helpers for the scan-comparison API (medvault/compare/api.py, under /api).

import { enc } from "@/lib/api"
import type { ChainEntry, Measurement } from "@/lib/measure-api"
import type { SavedView } from "@/lib/views-api"

export type CompareKind = "adc" | "related" | "manual" | string
export type Plane = "axial" | "coronal" | "sagittal" | "image"
export type Mode = "side" | "overlay" | "diff"
export type QualityState = "good" | "off" | "may_be_off" | "ok"

export type Candidate = {
  region: string
  seq: string | null
  kind: CompareKind
  reference_series_uid: string
  earlier_series_uids: string[]
  label: string
  existing_set_id?: number | null
}

export type MemberInfo = {
  dims: "3d" | "2d" | "xr"
  planes: Plane[]
  n: Partial<Record<Plane, number>>
  quality: number
  ref_scanner: string
  mov_scanner: string
  ref_date: string
  mov_date: string
  /** the reference (newer) series' own description */
  seq_label: string
  /** the older series' own description (filled in by the server for older caches) */
  mov_label?: string
}

export type Member = {
  set_id?: number
  series_uid: string
  status: "queued" | "preparing" | "ready" | "error"
  message: string | null
  auto_quality: number | null
  user_quality: "good" | "off" | null
  quality_state?: QualityState
  quality_note?: string | null
  info: MemberInfo | null
}

export type CompareSet = {
  id: number
  region: string
  seq: string | null
  kind: CompareKind
  reference_series_uid: string
  status: "queued" | "preparing" | "ready" | "error"
  message: string | null
  created_at?: number
  members: Member[]
}

export type SliceInfo = { earlier_index: number; offset_mm: number; warn: boolean }
export type Window = { wc: number; ww: number }
export type AiReply = { text: string; finding_id: number }

export type ReportItem = {
  id: number
  report_id: number
  set_id: number
  earlier_series_uids: string[]
  plane: Plane
  image_index: number
  mode: Mode
  alpha: number | null
  aligned: number | boolean | null
  normalized: number | boolean | null
  wc: number | null
  ww: number | null
  ai_text: string | null
  note: string | null
  position: number
  /** "tag": a scan tag (tag_id; the compare fields are null); "measurement": a measurement
   * (measurement_id, live-linked: the server sends the current row, its chain across dates, or
   * deleted_text); absent / "compare": a comparison slice */
  kind?: "compare" | "tag" | "measurement" | "view" | "capture"
  tag_id?: number | null
  measurement_id?: number | null
  capture_id?: number | null
  measurement?: Measurement | null
  chain?: ChainEntry[]
  chain_text?: string
  /** "This measurement was deleted." (the row is gone) */
  deleted_text?: string
  capture?: { id: number; url: string; series_uid: string; approximate: boolean; view_id?: number | null; measurement_id?: number | null; width?: number; height?: number } | null
  /** "view": a saved Fly view (view_id; live-linked: the current row, or deleted_text) */
  view_id?: number | null
  view?: SavedView | null
  /** the item's picture was deleted (the measurement is still there) */
  capture_deleted_text?: string
}

export type Report = {
  id: number
  title: string
  appointment: string | null
  created_at: number
  updated_at: number
  items?: ReportItem[]
  n_items?: number
}

export type NewReportItem = Omit<ReportItem, "id" | "report_id" | "position" | "kind" | "tag_id" | "measurement_id" | "capture_id" | "view_id" | "view" | "measurement" | "chain" | "chain_text" | "deleted_text" | "capture" | "capture_deleted_text">

export const setUrl = (id: number) => `/api/compare/sets/${id}`

const b = (v: boolean) => (v ? "1" : "0")

/** One side of a set as a PNG. For the reference side pass `earlier` (the member whose cache
 * serves it); every parameter that changes the pixels is in the URL so a cached image is never
 * shown for different settings. */
export function imageUrl(setId: number, o: {
  series: string; earlier: string; plane: Plane; i: number; aligned: boolean; normalized: boolean
  wc?: number | null; ww?: number | null; size?: number
}) {
  let u = `${setUrl(setId)}/image?series=${enc(o.series)}&earlier=${enc(o.earlier)}&plane=${o.plane}&i=${o.i}`
    + `&aligned=${b(o.aligned)}&normalized=${b(o.normalized)}`
  if (o.wc != null && o.ww != null) u += `&wc=${o.wc.toFixed(1)}&ww=${o.ww.toFixed(1)}`
  if (o.size) u += `&size=${o.size}`
  return u
}

/** Signed difference map (newer − older) as a transparent RGBA PNG. */
export const diffUrl = (setId: number, o: { earlier: string; plane: Plane; i: number }) =>
  `${setUrl(setId)}/diff?earlier=${enc(o.earlier)}&plane=${o.plane}&i=${o.i}`

export const windowUrl = (setId: number, o: { earlier: string; plane: Plane; i: number; normalized: boolean }) =>
  `${setUrl(setId)}/window?earlier=${enc(o.earlier)}&plane=${o.plane}&i=${o.i}&normalized=${b(o.normalized)}`

export const sliceUrl = (setId: number, o: { earlier: string; plane: Plane; i: number }) =>
  `${setUrl(setId)}/slice?earlier=${enc(o.earlier)}&plane=${o.plane}&i=${o.i}`

export const reportPdfUrl = (id: number) => `/api/reports/${id}/pdf`

/** Evenly spaced slice indices skipping the outer 10% at each end (as imaging.pick_slices). */
export function pickSlices(n: number, k = 6): number[] {
  if (n <= k) return Array.from({ length: n }, (_, j) => j)
  let lo = Math.floor(n * 0.1), hi = Math.floor(n * 0.9)
  if (hi - lo < k) { lo = 0; hi = n - 1 }
  const out = new Set<number>()
  for (let j = 0; j < k; j++) out.add(Math.round(lo + ((hi - lo) * j) / (k - 1)))
  return [...out].sort((a, b) => a - b)
}

// ---- copy shared by the Compare and Report views --------------------------------------------

export const DISCLAIMER =
  "AI-assisted comparison prepared with MedVault — not a radiology report. Brightness differs between scanners; differences here are not diagnoses."

export const KIND_BADGE: Record<string, string> = {
  related: "related technique, not identical",
  manual: "paired by you — not checked to be the same sequence",
  adc: "Quantitative map (ADC) — not brightness-matched",
}

export const QUALITY: Record<QualityState, { text: string; tone: "ok" | "flag" }> = {
  ok: { text: "Alignment looks good", tone: "ok" },
  may_be_off: { text: "Alignment may be off", tone: "flag" },
  off: { text: "You marked: alignment looks off", tone: "flag" },
  good: { text: "You marked: alignment looks good", tone: "ok" },
}

export const PLANE_LABEL: Record<Plane, string> = { axial: "Axial", coronal: "Coronal", sagittal: "Sagittal", image: "Image" }

/** the server's quality_note asks for a fresh preparation (older MedVault metric) */
export const needsPrepareAgain = (m?: Member | null) => /prepare this comparison again/i.test(m?.quality_note || "")
