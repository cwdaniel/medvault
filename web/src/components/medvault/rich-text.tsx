import * as React from "react"
import { boldRuns } from "@/lib/notes"

/** AI text with **bold** rendered; everything else stays plain (no HTML from the model). */
export function RichText({ text }: { text: string }) {
  return <>{boldRuns(text).map((r, i) => (r.b ? <b key={i} className="font-semibold">{r.t}</b> : <React.Fragment key={i}>{r.t}</React.Fragment>))}</>
}
