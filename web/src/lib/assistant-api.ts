// The Assistant (medvault/assistant): POST /api/assistant/chat streams NDJSON lines — {"step": …}
// as tools start and finish, then {"done": …} (or {"error": …}). The reply's `ops` are view
// commands the store executes (store.tsx runOps).

import { ApiError, request } from "@/lib/api"

export type AssistantStep = {
  tool: string
  args: Record<string, unknown>
  /** plain words for the step ("Measuring Left hippocampus") */
  title: string
  /** the tool's text once it finished */
  text?: string
  ok?: boolean
  done?: boolean
}

export type ViewerOp =
  | { op: "open_series"; series_uid: string; study_uid: string | null; image_index: number | null }
  | { op: "show_3d"; on: boolean }
  | { op: "show_only"; ids: number[] | null; mode: "hide" | "fade"; map: "organs" | "brain" | null }
  | { op: "focus"; lps: [number, number, number]; series_uid: string; image_index: number | null }
  | { op: "open_fly"; series_uid: string; show_only: number[] | null; map: "organs" | "brain" | null; frame: { kind: "measurement"; id: number } | null }
  | { op: "measurement_focus"; id: number }
  | { op: "refresh_measurements" }
  | { op: "job_started"; id: number }
  | { op: "overlay"; on: boolean }

/** what a reply leaves in the conversation so its result can be reopened later:
 *  "scan": the scan the reply opened (image it landed on, name, date) — a click replays the reply's ops;
 *  "measurement": a measurement it found or measured — shown as its snapshot, a click opens it */
export type FindingCard =
  | { kind: "scan"; series_uid: string; study_uid: string; image_index: number | null; label: string; text: string }
  | { kind: "measurement"; id: number; label: string; text: string; series_uid: string; study_uid: string; color?: string | null }

export type AssistantReply = { conv_id: number; reply: string; steps: AssistantStep[]; ops: ViewerOp[]; cards?: FindingCard[]; model?: string }

/** what the screen shows, sent with every message (all optional) */
export type AssistantContext = {
  series_uid?: string
  image_index?: number
  in_3d?: boolean
  point_lps?: [number, number, number]
  pixel?: { image_index: number; x: number; y: number }
  measurement_id?: number
}

export type AssistantStatus = { model: string | null; ok: boolean; wanted: string; tools: string[] }

/** Send one message; `onStep` gets each step line as it arrives. Resolves with the reply. */
export async function sendAssistant(
  body: { conv_id: number | null; message: string; context: AssistantContext },
  onStep: (s: AssistantStep) => void,
  signal?: AbortSignal,
): Promise<AssistantReply> {
  const r = await request("/api/assistant/chat", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal,
  })
  if (!r.ok) {
    const j = await r.json().catch(() => ({}))
    throw new ApiError((j as { detail?: string; error?: string }).detail || (j as { error?: string }).error || r.statusText, r.status)
  }
  if (!r.body) throw new Error("no reply")
  const reader = r.body.getReader()
  const dec = new TextDecoder()
  let buf = ""
  let done: AssistantReply | null = null
  const handle = (line: string) => {
    if (!line.trim()) return
    const j = JSON.parse(line) as { step?: AssistantStep; done?: AssistantReply; error?: string }
    if (j.step) onStep(j.step)
    else if (j.done) done = j.done
    else if (j.error) throw new Error(j.error)
  }
  for (;;) {
    const { value, done: end } = await reader.read()
    if (end) break
    buf += dec.decode(value, { stream: true })
    let k: number
    while ((k = buf.indexOf("\n")) >= 0) { handle(buf.slice(0, k)); buf = buf.slice(k + 1) }
  }
  if (buf.trim()) handle(buf)
  if (!done) throw new Error("the assistant stopped without answering")
  return done
}
