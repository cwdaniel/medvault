// Health records (medvault/records/api.py).
import { ApiError, enc, request } from "./api"

export type RecordKind = "visit" | "note" | "lab" | "test" | "procedure" | "vaccine" | "medication" | "allergy" | "condition" | "vital" | "document" | "other"

export type HealthRecord = {
  id: number; file_id: number | null; kind: RecordKind
  /** a value that is written in another record, such as an interval of an EKG: that record. Its own id is below 0 */
  of?: number
  /** the MyChart connection that brought it */
  link_id: number | null
  /** YYYY-MM-DD, or only as much of it as is known */
  date: string
  title: string; doctor: string; place: string
  /** in the list only the beginning */
  body: string
  /** the AI read it from a document, and nobody has compared the two yet */
  by_ai: boolean
  data: {
    value?: string; unit?: string; range?: string; flag?: "high" | "low" | "abnormal" | "normal"; panel?: string
    num?: number | null; low?: number | null; high?: number | null; loinc?: string
    /** of something else: what it is, e.g. Insurance */
    what?: string
    how?: string; stop?: string; state?: "current" | "past"; last_listed?: string
    reaction?: string; severity?: string; about?: string[]; pages?: [number, number]
    /** who else was at the visit */
    with?: string[]
    /** the hospital's own number of the visit; the last day of a longer one */
    visit?: string; until?: string
    /** of a visit to come: "14:30"; the day of the hospital's newest list, when this one wasn't on it any more */
    time?: string; planned?: boolean; unlisted?: string
    /** what the AI proposed to ask about this visit */
    questions?: { day: string; list: Question[] }
    /** what had changed when it came in */
    notice?: RecordNotice
  }
  /** in the list: the visit it was part of. "day": the hospital didn't say, and it is the only one that fits */
  visit_id?: number | null; visit_by?: "hospital" | "day" | null
  /** what the hospital has with it, such as the PDF of an EKG: in the list how many, and in one record which. text: what the file says */
  attached?: number
  /** in the list: it only says where to look. text: what is there, "" if that isn't among the records */
  points_to?: { asked: string; text: string; records: number[] } | null
  /** of the total of a common questionnaire: "PHQ-9: 4 of 27, none to minimal" */
  score?: string
  file_kind?: string | null
  files?: { id: number; name: string; kind: string; status: RecordFile["status"]; text: string }[]
}
/** by_ai: the AI compared two reports; numbers are compared by rules */
export type RecordNotice = {
  title: string; text: string; dir: "up" | "down" | "same" | ""; by_ai?: boolean
  /** what both reports say about the same thing, sizes largest first (medvault/records/sizes.py), and the earlier report */
  rows?: { name: string; before: string; now: string; says: "Larger" | "Smaller" | "Higher" | "Lower" | "Changed" | "Same" | ""; by: string }[]
  old?: { id: number; date: string }
}
export type Question = { question: string; why: string; when: "soon" | "visit" | "message"; record: number | null }
/** what the newest result says next to those before it; run: how many of the last ones went one way, 0 if fewer than 3 */
export type Trend = { text: string; dir: "up" | "down" | "same"; run: number }
/** the journey (medvault/records/journey.py): every sentence names the record it comes from */
export type JourneyEvent = { id: number; date: string; kind: RecordKind; title: string; topic: string; doctor: string; place: string; result: string; saw: { text: string; quote: string }[] }
export type JourneyAsk = {
  id: string; record: number; date: string; doctor: string; who: "office" | "patient"; kind: string; what: string; quote: string; topic: string
  /** late: nothing in the records since, and it should have been done */
  state: "late" | "waiting" | "planned" | "done" | "no"; by: number | null; marked: boolean
}
type Pointed = { text: string; record: number }
export type Journey = {
  on: boolean; paused: boolean; own: string; unread: number
  busy: { step?: "start" | "read" | "topics" | "stories" | "views" | "checks" | "checked"; n?: number; of?: number; waiting?: boolean; error?: string } | null
  events: JourneyEvent[]
  topics: { name: string; count: number; first: string; last: string; steps: (Pointed & { from: number })[]; now: Pointed | null; open: Pointed[]
    /** null until the AI has gone through it */
    checked: { causes: { name: string; /** out: a doctor or a report says it isn't */ state: "likely" | "out" | "open"; why: string; record: number; quote: string }[]
      tried: { what: string; came: "helped" | "no" | "stopped" | "now" | ""; record: number; quote: string }[] } | null
    /** every test for it, oldest first */
    tests: { record: number; date: string; title: string; looked: string; showed: string; written?: boolean }[] }[]
  views: { key: string; name: string; first: string; last: string; visits: number; points: (Pointed & { quote: string })[] }[]
  asks: JourneyAsk[]
}
export type RecordFile = {
  id: number; name: string; kind: string; status: "waiting" | "reading" | "done" | "error"; message: string
  created_at: number; records: number; unchecked: number
}
export type Records = {
  records: HealthRecord[]
  files: RecordFile[]
  measures: HealthRecord[]
  /** the results test by test, oldest first */
  /** panel: what it is shown with, such as EKG (medvault/records/together.py). about: what it is */
  tests: { name: string; kind: "lab" | "vital"; panel: string; about: string; points: number[]; /** those that can be compared, so in the same unit */ plot: number[]; trend: Trend | null }[]
  not_in_info: { id: number; field: "medications" | "allergies" | "conditions"; text: string }[]
}
/** one entry of the public list of providers */
/** what their pages on hospitals' websites say, put together */
export type Profile = {
  photo?: string; about?: string[]; titles?: string[]; specialties?: string[]; education?: string[]; certifications?: string[]; languages?: string[]
  interests?: string[]; awards?: string[]; offices?: string[]; phones?: string[]; emails?: string[]
  ratings?: { site: string; value: number; of: number; n: number }[]
  reviews?: { site: string; date: string; value: number; text: string }[]
  sources?: { site: string; url: string; by: "npi" | "name" | "link"; day: string }[]
}
type Listing = { npi: string; listed_as?: string; specialty?: string; /** when they got the NPI */ since?: string; license?: string; phone?: string; fax?: string; address?: string; offices?: string[] }
type Most = { name: string; n: number }[]
/** what the public sources had about a provider; what is missing they had nothing about */
export type PublicRecord = {
  day: string
  /** those that didn't answer */
  silent: string[]
  /** when they got their NPI */
  since?: string
  /** year: 0 if it isn't known; video: sees patients by video */
  training?: { year: number; school: string; video: boolean; groups: string[] }
  payments?: { years: string; general: { total: number; from: Most }; research: { total: number; from: Most } }
  last_payments?: { year: number; kinds: Most; about: Most }
  ownership?: { company: string; value: number; terms: string }[]
  grants?: { title: string; agency: string; at: string; years: string; amount: number; url: string }[]
  trials?: { title: string; status: string; sponsor: string; url: string }[]
  papers?: { n: number; url: string }
  medicare?: { patients: number; does: Most; drugs: Most }
  opted_out?: string
  quality?: number
  hospitals?: { name: string; stars: number; url: string; own: string }[]
  /** since: "" if they aren't on the list */
  excluded?: { since: string }
}
export type Provider = Partial<Listing> & {
  key: string; name: string; places: string[]; records: number; visits: number
  /** the next visit with them */
  next?: string
  /** every way it is written in the records */
  names: string[]
  /** the records they are in */
  ids: number[]
  /** the date of the newest record with their name */
  last: string
  /** on the care team */
  role?: string
  /** where the NPI is from; "name": found by name, so it can be somebody else */
  source?: "" | "hospital" | "name" | "picked"
  /** those it could be */
  choose?: Listing[]
  public?: PublicRecord
  profile?: Profile
}
export type Added = { records: number; reading: number; known: number; scans?: number }

export const KIND: Record<RecordKind, string> = {
  visit: "Visit", note: "Doctor's note", lab: "Lab result", test: "Test or scan report", procedure: "Procedure", vaccine: "Vaccine",
  medication: "Medicine", allergy: "Allergy", condition: "Condition", vital: "Measurement", document: "Letter or document", other: "Something else",
}

/** Sends one file. If it says it is about somebody else, `sure` is asked before it is added all the same;
 * null if the answer was no. */
export async function addFile(f: File, sure: (question: string) => boolean, anyway = false): Promise<Added | null> {
  const r = await request(`/api/records/files?name=${enc(f.name)}${anyway ? "&anyway=true" : ""}`,
    { method: "POST", body: f, headers: { "Content-Type": "application/octet-stream" } })
  const j = await r.json().catch(() => ({}))
  if (r.status === 409 && !anyway) return sure(j.detail) ? addFile(f, sure, true) : null
  if (!r.ok) throw new ApiError(j.detail || j.error || r.statusText || `HTTP ${r.status}`, r.status)
  return j as Added
}
