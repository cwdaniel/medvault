// Thin client for the MedVault Python API (medvault/app.py). Same origin in production;
// in `npm run dev` Next forwards /api to the Python server (see next.config.ts).

export type Status = {
  ollama: {
    ok: boolean; vision_ok: boolean; text_ok: boolean; vision_model: string; text_model: string; message: string
    /** the Assistant's tool-calling model (null: none installed), and the one config asks for */
    tool_model?: string | null; tools_ok?: boolean; tool_model_wanted?: string
  }
  totalseg: boolean
  data_dir: string
  auto_analyze: boolean
}

export type StudySummary = {
  study_uid: string
  patient_name: string | null
  study_date: string | null
  description: string | null
  modalities: string | null
  source: string | null
  summary: string | null
  series_count: number
  flags: number
  analyzed: boolean
}

export type SeriesRow = {
  series_uid: string
  study_uid: string
  modality: string
  description: string | null
  body_part: string | null
  series_number: number | null
  num_files: number
  path: string
  hidden: number
  flags: number
  seg: boolean
}

export type Study = StudySummary & {
  reason: string | null
  clinical_notes: string | null
  patient_line: string
  series: SeriesRow[]
  /** scan tags on this study (deleted with it) */
  tag_count?: number
}

export type SegResult = {
  error?: string
  structures: { name: string; volume_ml: number; mean_hu: number; slice: number | null }[]
  flags: { structure: string; ratio: number; left_ml: number; right_ml: number; slice: number | null; note: string }[]
  not_found: string[]
  overlay: boolean
  /** "MR" for TotalSegmentator total_mr results (no 2D overlay); "CT" (or absent on older results) */
  modality?: "CT" | "MR"
  /** unit of mean_hu: "HU" on CT, "signal" (arbitrary MR signal units) on MR */
  intensity_unit?: "HU" | "signal"
  /** MR: structures found (in the 3D labels) but cut off by the scan edge, so not measured */
  at_edge?: string[]
}

/** "synthseg" finding: FreeSurfer SynthSeg brain-structure volumes (medvault/synthseg.py) */
export type BrainResult = {
  structures: { id: number; name: string; group?: string; volume_ml: number }[]
  lobes: { id: number; name: string; group?: string; volume_ml: number }[]
  source?: string
}

export type Finding = {
  id: number
  study_uid: string
  series_uid: string | null
  kind: "vision" | "totalseg" | "synthseg" | "summary" | "question"
  image_index: number | null
  title: string | null
  content: string | SegResult | BrainResult
  created_at: number
}

export type SeriesDetail = SeriesRow & {
  info: { count: number; [k: string]: string | number }
  findings: Finding[]
  default_preset: string
  /** a volume NIfTI can be built for the 3D view (CT/MR stacks; never X-rays or cine) */
  has_3d: boolean
  /** TotalSegmentator labels exist on the same grid as the served volume (CT, or a mapped MR) */
  has_labels: boolean
  /** an MR stack without labels that POST /api/series/{uid}/segment can map */
  can_segment: boolean
  /** job id of a queued/running structure-mapping job for this series, else null */
  segment_job: number | null
  /** a SynthSeg brain map (synthseg-labels.*) exists and matches the served volume */
  has_brain_detail?: boolean
  /** POST /api/series/{uid}/brain-detail can run now (brain MR, service up, not done yet) */
  can_brain_detail?: boolean
  /** a brain MR that brain detail could run on, whether or not the service is up (not done yet) */
  brain_detail_eligible?: boolean
  /** job id of a queued/running brain-detail job for this series, else null */
  brain_detail_job?: number | null
}

export type Job = {
  id: number
  kind: "import" | "analyze" | "compare" | "records"
  target: string
  status: "queued" | "running" | "done" | "error" | "asking"
  message: string
  progress: number
  /** an import that asks whose scans these are (status asking): everybody it found and isn't sure about */
  question: { key: string; name?: string; birth?: string; images: number }[] | null
}

export type Profile = Record<"dob" | "sex" | "conditions" | "medications" | "allergies" | "surgeries" | "family" | "other", string> & {
  from_disc: { dob: string; sex: string }
  data_dir: string
}

export type ChatMessage = {
  role: "user" | "assistant"; content: string; created_at: number
  /** the Assistant's steps and view ops on its replies (null on plain chat rows) */
  meta?: { steps?: import("./assistant-api").AssistantStep[]; ops?: import("./assistant-api").ViewerOp[]; cards?: import("./assistant-api").FindingCard[] } | null
}
export type Conversation = { conv_id: number; first: string; updated: number }
export type Highlight = { label: string; note: string; box: [number, number, number, number] }

/** A request the server answered with an error status (a dropped connection throws a plain TypeError instead). */
export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = "ApiError"
    this.status = status
  }
}

/** true only when the server said the thing is gone (404) — not for a network or server error */
export const isNotFound = (e: unknown) => e instanceof ApiError && e.status === 404

let person: number | null = null
/** from now on every request is about this person's records (people.tsx) */
export const setPerson = (id: number | null) => { person = id }

/** fetch() for everything under /api: says whose records it is about, and goes to the sign-in page
 * when nobody is signed in (any more). */
export async function request(url: string, opts: RequestInit = {}): Promise<Response> {
  const headers = new Headers(opts.headers)
  // the list of people, what is done to one of them, and a sign-in that knows itself who it is for aren't about
  // whoever is open
  if (person != null && !/^\/api\/(me|profiles|sign-out|mychart\/finish)\b/.test(url)) headers.set("X-Profile", String(person))
  const r = await fetch(url, { ...opts, headers })
  if (r.status === 401) location.assign(new URL(`/login?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`, location.origin))
  return r
}

export async function api<T = unknown>(url: string, opts: RequestInit = {}): Promise<T> {
  const r = await request(url, { headers: { "Content-Type": "application/json" }, ...opts })
  const j = await r.json().catch(() => ({}))
  if (!r.ok) throw new ApiError(j.detail || j.error || r.statusText || `HTTP ${r.status}`, r.status)
  return j as T
}

export const post = <T = unknown>(url: string, body: unknown, method = "POST") =>
  api<T>(url, { method, body: JSON.stringify(body) })

export const enc = encodeURIComponent

export const fmtDate = (d?: string | null) =>
  d && d.length === 8 ? `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6)}` : d || ""

export const seriesUrl = (uid: string) => `/api/series/${enc(uid)}`
