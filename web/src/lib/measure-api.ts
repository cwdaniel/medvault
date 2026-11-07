// Types and helpers for the measurements API (medvault/measure/api.py, under /api).
// Pixel convention as for tags (tags-api.ts): x = column, y = row of the image's DICOM pixel
// grid, pixel centres at integers. Errors come back as ApiError (lib/api.ts).

import { api, post, seriesUrl } from "@/lib/api"
import { PALETTE, type Pt, type TagDisplay } from "@/lib/tags-api"

export type MeasureKind = "ruler" | "diameters" | "angle" | "area" | "volume_outlines" | "volume_grow"
/** what the 2D viewer's Measure menu draws (brightness = an area that also measures brightness;
 * volume = outlines on two or more slices) */
export type MeasureTool = "ruler" | "diameters" | "angle" | "area" | "brightness" | "volume"

export type Brightness = { mean: number; sd: number; min: number; max: number; units: string; pixels: number }

export type Measurement = {
  id: number
  study_uid: string
  series_uid: string
  kind: MeasureKind
  label: string | null
  color: string | null
  /** LPS mm (volume_outlines: one outline per slice); null on images without 3D position */
  points_lps: number[][] | number[][][] | null
  plane_normal: number[] | null
  sop_instance_uid: string | null
  frame: number | null
  /** images without 3D position (X-ray, fluoro): the points in pixels */
  pixel_points: Pt[] | null
  values: Record<string, number> & { brightness?: Brightness }
  precision: { mm?: number; in_plane_mm?: number; between_slices_mm?: number; [k: string]: number | undefined }
  /** "12 × 8 mm", "1.4 mL" */
  text: string
  /** "± 0.5 mm in-plane, ± 2.5 mm between slices" */
  precision_text: string
  /** "mean 40 HU, SD 5 HU, range 20 to 60 HU" ("" when not a brightness measurement) */
  brightness_text: string
  /** the X-ray scale note ("measured at the detector — …", "no scale on this image" …) */
  note: string | null
  /** mapped from another date ("Measure the same spot"): shown "(approx.)" */
  approximate: boolean
  source_measurement_id: number | null
  position: number
  created_at: number
  updated_at: number
}

export type MeasureDisplay = TagDisplay
export type ImageMeasurement = { measurement: Measurement; display: MeasureDisplay; mapped: boolean }
export type ChainEntry = {
  id: number; date: string; series_uid: string; values: Measurement["values"]; text: string
  /** one compact "± 1.5 mm" ("" when unknown) */
  precision_text?: string
  approximate: boolean
}
export type Target = { series_uid: string; study_uid: string; date: string; description: string | null; measurement_id: number | null }

export type NewMeasurement = {
  series_uid: string
  kind: MeasureKind
  image_index?: number
  pixel_points?: Pt[]
  /** volume_outlines drawn in 2D: one outline per slice */
  outlines?: { image_index: number; pixel_points: Pt[] }[]
  brightness?: boolean
  label?: string
  color?: string
}

export const KIND_NAME: Record<MeasureKind, string> = {
  ruler: "Ruler", diameters: "Diameters", angle: "Angle", area: "Area", volume_outlines: "Volume", volume_grow: "Volume (grown)",
}
export const TOOL_NAME: Record<MeasureTool, string> = {
  ruler: "Ruler", diameters: "Diameters", angle: "Angle", area: "Area", brightness: "Brightness", volume: "Volume (outlines)",
}
export const MAX_LABEL = 120

export const measureName = (m: Pick<Measurement, "kind" | "label" | "values">) =>
  m.label || (m.kind === "area" && m.values?.brightness ? "Brightness" : KIND_NAME[m.kind])

/** the server's default palette (medvault/measure/api.py PALETTE, the same as tags') */
export const measureColor = (m: Pick<Measurement, "color" | "id">) =>
  m.color || PALETTE[m.id % PALETTE.length]

/** "12 × 8 mm ± 1 mm (approx.)" */
export const valueLine = (m: Pick<Measurement, "text" | "precision_text" | "approximate">) =>
  [m.text, m.precision_text, m.approximate ? "(approx.)" : ""].filter(Boolean).join(" ")

const num1 = (v: number) => { const t = v.toFixed(1); return t.endsWith(".0") ? t.slice(0, -2) : t }
/** one compact "± 1.5 mm" (the same rule as the server's format_precision_short): the
 * measurement's own figure, else the larger voxel size; "" when unknown */
export function shortPrecision(pr: Measurement["precision"] | null | undefined): string {
  const p = pr || {}
  for (const [k, unit] of [["deg", "°"], ["mm2", " mm²"], ["px2", " px²"], ["ml", " mL"], ["mm", " mm"], ["px", " px"]] as const) {
    const v = p[k]
    if (typeof v === "number") return `± ${num1(v)}${unit}`
  }
  const vs = [p.in_plane_mm, p.between_slices_mm].filter((v): v is number => typeof v === "number")
  return vs.length ? `± ${num1(Math.max(...vs))} mm` : ""
}
/** "12 × 8 mm ± 1.5 mm (approx.)": a 3D label (and so the pictures taken with it) */
export const shortValueLine = (m: Pick<Measurement, "text" | "precision" | "approximate">) =>
  [m.text, shortPrecision(m.precision), m.approximate ? "(approx.)" : ""].filter(Boolean).join(" ")

const url = (id: number) => `/api/measurements/${id}`

export const listMeasurements = (studyUid?: string) =>
  api<Measurement[]>(`/api/measurements${studyUid ? `?study_uid=${encodeURIComponent(studyUid)}` : ""}`)
export const getMeasurement = (id: number) => api<Measurement>(url(id))
export const createMeasurement = (m: NewMeasurement) => post<Measurement>("/api/measurements", m)
/** partial PUT: label / colour, and/or new points (validated and recomputed like a new one; a
 * measurement mapped from another date is no longer approximate once the patient adjusts its
 * points, unless keep_approximate) */
export type MeasurePatch = {
  label?: string | null
  color?: string
  image_index?: number
  pixel_points?: Pt[]
  outlines?: { image_index: number; pixel_points: Pt[] }[]
  /** with new points: keep the row approximate ("Place on this slice" only projects the mapped
   * points onto the image; only a real handle adjustment makes it exact) */
  keep_approximate?: boolean
}
export const updateMeasurement = (id: number, f: MeasurePatch) => post<Measurement>(url(id), f, "PUT")
export const deleteMeasurement = (id: number) => api(url(id), { method: "DELETE" })
/** re-measure on another date's scan: the points mapped through the comparison (approximate) */
export const sameSpot = (id: number, targetSeriesUid: string) =>
  post<Measurement & { quality_state: string; set_id: number }>(`${url(id)}/same-spot`, { target_series_uid: targetSeriesUid })
/** every linked measurement across dates, oldest first */
export const chain = (id: number) => api<ChainEntry[]>(`${url(id)}/chain`)
/** one chain entry: "2026-01-30: 14 × 9 mm ± 1.5 mm (approx.)" — the same as the server's
 * chain_entry_text (a mapped entry the patient hasn't adjusted is marked approximate) */
export const chainEntryText = (e: ChainEntry) =>
  `${e.date || "date unknown"}: ${[e.text, e.precision_text].filter(Boolean).join(" ")}${e.approximate ? " (approx.)" : ""}`
/** "2024-02-06: 12 × 8 mm ± 1.5 mm → 2026-01-30: 14 × 9 mm ± 1.5 mm (approx.)" ("" for fewer than two) */
export const chainText = (c: ChainEntry[]) => (c.length < 2 ? "" : c.map(chainEntryText).join(" → "))
export const measureTargets = (id: number) => api<Target[]>(`${url(id)}/targets`)
export const locateMeasurement = (id: number) => api<{ image_index: number }>(`${url(id)}/locate`)
export const imageMeasurements = (uid: string, i: number) => api<ImageMeasurement[]>(`${seriesUrl(uid)}/image/${i}/measurements`)
/** the measurement drawn on its image; `v` busts the cache after edits */
export const measureSnapshotUrl = (m: Pick<Measurement, "id" | "updated_at">, size = 512) =>
  `${url(m.id)}/snapshot.png?size=${size}&v=${Math.round(m.updated_at * 1000)}`

/** why a measurement's picture didn't load: one made in the 3D view, or mapped from another
 * date and not placed yet, lies on no single 2D image; anything else is a load failure */
export const noPictureText = (m: Pick<Measurement, "sop_instance_uid" | "kind" | "approximate" | "source_measurement_id">) =>
  m.source_measurement_id != null && m.approximate && !m.sop_instance_uid ? "No picture yet — it crosses the slices; place it on one in the viewer"
    : !m.sop_instance_uid && m.kind !== "volume_outlines" ? "No picture (measured in 3D only)"
    : "Couldn't load the picture — check the connection"
