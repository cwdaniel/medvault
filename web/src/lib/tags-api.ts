// Types and helpers for the scan-tags API (medvault/tags/api.py, under /api).
// Pixel convention everywhere: x = column, y = row of the image's DICOM pixel grid, pixel
// centres at integers (so the image spans -0.5 … cols-0.5 horizontally).

import { api, enc, post, seriesUrl } from "@/lib/api"

export type TagStatus = "open" | "asked" | "answered"
export type Pt = [number, number]

export type Tag = {
  id: number
  study_uid: string
  series_uid: string
  title: string
  note: string | null
  question: string | null
  status: TagStatus
  answer: string | null
  color: string | null
  plane_normal: number[] | null
  point_lps: number[] | null
  outline_lps: number[][] | null
  sop_instance_uid: string | null
  frame: number | null
  pixel_point: Pt | null
  pixel_outline: Pt[] | null
  preset: string | null
  wc: number | null
  ww: number | null
  position: number
  created_at: number
  updated_at: number
}

export type TagDisplay = {
  mode: "full" | "intersection" | "chip" | "none"
  points: Pt[]
  segments: [Pt, Pt][]
  point: Pt | null
  dist_mm: number | null
}

export type ImageTag = {
  tag: Tag
  display: TagDisplay
  mapped?: boolean
  from_date?: string
  quality_state?: string
  set_id?: number
}

export type Geometry = {
  origin: number[]; row: number[]; col: number[]; spacing: [number, number]
  rows: number; cols: number; normal: number[]; half_tol: number
}

export type Vec3 = [number, number, number]

/** A spot drawn on image `image_index` but not saved yet (pixels as above). */
export type Draft2D = { image_index: number; point: Pt; outline?: Pt[] }
/** A spot drawn on a slice tile of the 3D view, not saved yet: NiiVue world RAS mm, the tile's
 * plane normal (RAS) and which tile it was. */
export type Draft3D = { ras: { point: Vec3; outline?: Vec3[]; normal: Vec3 }; tile: "axial" | "coronal" | "sagittal" }
export type Draft = Draft2D | Draft3D
export const is2D = (d: Draft | null | undefined): d is Draft2D => !!d && "image_index" in d
export const draftKey = (d: Draft) => (is2D(d) ? `${d.image_index}-${d.point.join(",")}` : `3d-${d.ras.point.map((v) => v.toFixed(2)).join(",")}`)

export type NewTag = {
  study_uid: string
  series_uid: string
  title: string
  note?: string
  question?: string
  color?: string
  /** a 2D image: image_index + point_px (+ outline_px), or the 3D view: point_ras (+ outline_ras + plane_normal_ras) */
  image_index?: number
  point_px?: Pt
  outline_px?: Pt[]
  point_ras?: Vec3
  outline_ras?: Vec3[]
  plane_normal_ras?: Vec3
  preset?: string
  wc?: number
  ww?: number
}

/** The server's default palette (medvault/tags/api.py PALETTE). */
export const PALETTE = ["#ef4444", "#f59e0b", "#22c55e", "#06b6d4", "#3b82f6", "#a855f7", "#ec4899"]
export const COLOR_NAME: Record<string, string> = {
  "#ef4444": "Red", "#f59e0b": "Amber", "#22c55e": "Green", "#06b6d4": "Cyan", "#3b82f6": "Blue", "#a855f7": "Purple", "#ec4899": "Pink",
}
export const STATUSES: { v: TagStatus; label: string }[] = [
  { v: "open", label: "Open" }, { v: "asked", label: "Asked" }, { v: "answered", label: "Answered" },
]
export const STATUS_LABEL: Record<TagStatus, string> = { open: "Open", asked: "Asked", answered: "Answered" }
export const MAX_TITLE = 120
export const MAX_TEXT = 4000
export const MAX_OUTLINE_POINTS = 2000

export const tagColor = (t: Pick<Tag, "color" | "id">) => t.color || PALETTE[t.id % PALETTE.length]

export const tagUrl = (id: number) => `/api/tags/${id}`

export const listTags = (o: { study_uid?: string; status?: TagStatus } = {}) => {
  const q = new URLSearchParams()
  if (o.study_uid) q.set("study_uid", o.study_uid)
  if (o.status) q.set("status", o.status)
  const s = q.toString()
  return api<Tag[]>(`/api/tags${s ? `?${s}` : ""}`)
}
export const getTag = (id: number) => api<Tag>(tagUrl(id))
export const createTag = (t: NewTag) => post<Tag>("/api/tags", t)
export const updateTag = (id: number, f: Partial<Pick<Tag, "title" | "note" | "question" | "status" | "answer" | "color">>) =>
  post<Tag>(tagUrl(id), f, "PUT")
export const deleteTag = (id: number) => api(tagUrl(id), { method: "DELETE" })
export const orderTags = (ids: number[]) => post("/api/tags/order", { ids })
export const locateTag = (id: number, series?: string) =>
  api<{ image_index: number; x: number; y: number }>(`${tagUrl(id)}/locate${series ? `?series=${enc(series)}` : ""}`)
/** the tag on the image that shows it best (mapped: the same spot on the other date); `v` busts the cache after edits */
export const snapshotUrl = (t: Pick<Tag, "id" | "updated_at">, o: { mapped?: boolean; size?: number } = {}) =>
  `${tagUrl(t.id)}/snapshot.png?v=${Math.round(t.updated_at * 1000)}${o.mapped ? "&mapped=1" : ""}${o.size ? `&size=${o.size}` : ""}`
export type MappedTarget = { series_uid: string; study_uid: string; date: string; set_id: number; quality_state: string }
/** the other date the tag maps onto but whose scan doesn't reach the spot (only when nothing is mapped) */
export type Uncovered = { series_uid: string; study_uid: string | null; date: string }
export type MappedInfo = { mapped: MappedTarget | null; uncovered: Uncovered | null }
/** "same spot on the other date": an image of a linked scan that contains the mapped spot, or the date that doesn't reach it */
export const mappedInfo = (id: number) =>
  api<Partial<MappedInfo>>(`${tagUrl(id)}/mapped`).then((r): MappedInfo => ({ mapped: r.mapped ?? null, uncovered: r.uncovered ?? null }))
/** tags to draw in a series' 3D view (LPS mm): its own, and mapped ones from linked dates */
export type Tag3D = { tag: Tag; point_lps: number[]; outline_lps: number[][] | null; mapped: boolean; from_date?: string }
export const tags3d = (uid: string) => api<Tag3D[]>(`${seriesUrl(uid)}/tags3d`)
export const imageTags = (uid: string, i: number) => api<ImageTag[]>(`${seriesUrl(uid)}/image/${i}/tags`)
export const imageGeometry = (uid: string, i: number) =>
  api<Geometry | { geometry: null }>(`${seriesUrl(uid)}/geometry/${i}`)
    .then((g) => ("rows" in g ? g : null))

/** Area centroid of a closed polygon (falls back to the vertex mean when it is degenerate). */
export function centroid(pts: Pt[]): Pt {
  let a = 0, cx = 0, cy = 0
  for (let i = 0; i < pts.length; i++) {
    const [x0, y0] = pts[i], [x1, y1] = pts[(i + 1) % pts.length]
    const c = x0 * y1 - x1 * y0
    a += c; cx += (x0 + x1) * c; cy += (y0 + y1) * c
  }
  if (Math.abs(a) < 1e-6) {
    const n = pts.length || 1
    return [pts.reduce((s, p) => s + p[0], 0) / n, pts.reduce((s, p) => s + p[1], 0) / n]
  }
  return [cx / (3 * a), cy / (3 * a)]
}

/** Move id one step (dir −1 up / +1 down) among `visible`, applied to the full `order`:
 * swaps it with its visible neighbour, leaving hidden (filtered-out) tags where they are. */
export function moveInOrder(order: number[], visible: number[], id: number, dir: -1 | 1): number[] | null {
  const k = visible.indexOf(id), other = visible[k + dir]
  if (k < 0 || other == null) return null
  const out = [...order], a = out.indexOf(id), b = out.indexOf(other)
  if (a < 0 || b < 0) return null
  out[a] = other; out[b] = id
  return out
}
