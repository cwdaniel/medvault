// Types and helpers for saved views and captures (medvault/views/api.py, under /api).
//
// A saved view is a named Fly camera in DICOM LPS mm ({position_lps, target_lps, up_lps,
// fov_deg}: the main 3D viewport's camera, which the server can map onto another date), plus
// the layout (every viewport's mode and camera) and the shared state (map, Show only, cut,
// crosshair, overlays, the scan's look) as opaque JSON that only the Fly view reads.
// A capture is a PNG of one viewport, POSTed as the raw request body (ids in the query string).

import { ApiError, api, enc, post, request } from "@/lib/api"

export type Vec3 = [number, number, number]
export type ViewCamera = { position_lps: Vec3; target_lps: Vec3; up_lps: Vec3; fov_deg: number }

export type SavedView = {
  id: number
  study_uid: string
  series_uid: string
  name: string
  camera: ViewCamera | null
  /** the Fly view's own format (fly-view.tsx ViewLayout) */
  layout: Record<string, unknown> | null
  /** the Fly view's own format (fly-view.tsx ViewState) */
  state: Record<string, unknown> | null
  created_at: number
  updated_at: number
}

/** a view opened on another date: the camera mapped through the comparison (approximate) */
export type MappedView = {
  view: SavedView
  series_uid: string
  camera: ViewCamera
  approximate: boolean
  quality_state: string | null
  set_id: number | null
}

/** another date's scan a view can open on */
export type ViewTarget = { series_uid: string; study_uid: string; date: string; description: string | null }

export type Capture = {
  id: number
  study_uid: string
  series_uid: string
  view_id: number | null
  measurement_id: number | null
  approximate: boolean
  width: number
  height: number
  url: string
  created_at: number
}

export const MAX_VIEW_NAME = 120

const url = (id: number) => `/api/views/${id}`

export const listViews = (o: { study_uid?: string; series_uid?: string } = {}) => {
  const q = new URLSearchParams()
  if (o.study_uid) q.set("study_uid", o.study_uid)
  if (o.series_uid) q.set("series_uid", o.series_uid)
  const s = q.toString()
  return api<SavedView[]>(`/api/views${s ? `?${s}` : ""}`)
}
export const getView = (id: number) => api<SavedView>(url(id))
export const saveView = (v: { series_uid: string; name: string; camera: ViewCamera; layout?: object; state?: object }) =>
  post<SavedView>("/api/views", v)
export const updateView = (id: number, f: Partial<{ name: string; camera: ViewCamera; layout: object; state: object }>) =>
  post<SavedView>(url(id), f, "PUT")
export const deleteView = (id: number) => api(url(id), { method: "DELETE" })
/** the view's camera on `series` (another date: mapped, approximate; its own series: as saved) */
export const mappedView = (id: number, series: string) => api<MappedView>(`${url(id)}/mapped?series=${enc(series)}`)
export const viewTargets = (id: number) => api<ViewTarget[]>(`${url(id)}/targets`)

/** upload a PNG (the raw body); the server checks it is a PNG of at most 20 MB */
export async function uploadCapture(png: Blob, o: { series_uid: string; view_id?: number | null; measurement_id?: number | null; approximate?: boolean }): Promise<Capture> {
  const q = new URLSearchParams({ series_uid: o.series_uid })
  if (o.view_id != null) q.set("view_id", String(o.view_id))
  if (o.measurement_id != null) q.set("measurement_id", String(o.measurement_id))
  if (o.approximate) q.set("approximate", "1")
  const r = await request(`/api/captures?${q}`, { method: "POST", body: png, headers: { "Content-Type": "image/png" } })
  const j = await r.json().catch(() => ({}))
  if (!r.ok) throw new ApiError(j.error || r.statusText || `HTTP ${r.status}`, r.status)
  return j as Capture
}
export const deleteCapture = (id: number) => api(`/api/captures/${id}`, { method: "DELETE" })

/** add a report item: a capture on its own, or a view / measurement with its picture */
export const addReportItem = (reportId: number, item: { kind: "capture" | "view" | "measurement"; capture_id?: number; view_id?: number; measurement_id?: number }) =>
  post<{ id: number; already?: boolean }>(`/api/reports/${reportId}/items`, item)

/** where "Open in Fly" goes for a report's view or picture item: the view (mapped when the
 * picture shows it on another date), else the measurement framed, else the picture's series */
export function flyTarget(item: {
  kind?: string
  view?: Pick<SavedView, "id" | "series_uid"> | null
  capture?: { series_uid: string; approximate: boolean; view_id?: number | null; measurement_id?: number | null } | null
}): { uid: string; init?: { view?: { id: number; mapped?: boolean }; frame?: { kind: "measurement"; id: number } } } | null {
  const c = item.capture
  if (item.kind === "view" && item.view) {
    const uid = c?.series_uid ?? item.view.series_uid
    return { uid, init: { view: { id: item.view.id, mapped: uid !== item.view.series_uid } } }
  }
  if (!c) return null
  if (c.view_id != null) return { uid: c.series_uid, init: { view: { id: c.view_id, mapped: c.approximate } } }
  if (c.measurement_id != null) return { uid: c.series_uid, init: { frame: { kind: "measurement", id: c.measurement_id } } }
  return { uid: c.series_uid }
}
