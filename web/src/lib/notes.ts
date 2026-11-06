// AI findings carry "BOX: [x1, y1, x2, y2]" on a 0-1000 scale (see analysis.BOX_FORMAT in
// medvault/analysis.py). parseNote splits a note into text and numbered markers, and returns
// the boxes as fractions of the image. Bad or whole-image boxes are dropped from both.

export type Box = [number, number, number, number]
export type NotePart = string | { mark: string }
export type ParsedNote = { parts: NotePart[]; boxes: { n: string; box: Box }[] }

const BOX_RE = /\s*BOX\s*:?\s*\[([^\]]*)\]/gi
const FLAG_TAIL = /\n?FLAG\s*:\s*(yes|no)\s*$/i

/** Split "**bold**" (the models write Markdown) into plain and bold runs. */
export function boldRuns(text: string): { t: string; b: boolean }[] {
  return String(text || "").split(/\*\*(.+?)\*\*/g).map((t, i) => ({ t, b: i % 2 === 1 })).filter((r) => r.t)
}

export function parseNote(text: string, prefix = ""): ParsedNote {
  const clean = String(text || "").replace(FLAG_TAIL, "")
  const parts: NotePart[] = []
  const boxes: ParsedNote["boxes"] = []
  let last = 0
  for (const m of clean.matchAll(BOX_RE)) {
    parts.push(clean.slice(last, m.index))
    last = m.index! + m[0].length
    const v = m[1].split(/[,\s]+/).filter(Boolean).map(Number)
    if (v.length !== 4 || v.some(isNaN)) continue
    const scale = Math.max(...v) <= 1 ? 1 : 1000 // tolerate 0-1 answers too
    let [x1, y1, x2, y2] = v.map((n) => Math.max(0, Math.min(1, n / scale)))
    ;[x1, x2] = [Math.min(x1, x2), Math.max(x1, x2)]
    ;[y1, y2] = [Math.min(y1, y2), Math.max(y1, y2)]
    const area = (x2 - x1) * (y2 - y1)
    if (area < 1e-5 || area > 0.85) continue // a dot, or "the whole image": not a location
    const n = prefix + (boxes.length + 1)
    boxes.push({ n, box: [x1, y1, x2, y2] })
    parts.push({ mark: n })
  }
  parts.push(clean.slice(last))
  return { parts, boxes }
}
