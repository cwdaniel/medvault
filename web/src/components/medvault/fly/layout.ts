// Viewport layouts of the Fly view: 1, 2 side by side ("2h"), 2 stacked ("2v"), 4 (2 × 2).
// Rectangles are in CSS pixels, origin top-left of the canvas (the DOM convention); the engine
// flips y for WebGL's scissor.

export type LayoutKind = "1" | "2h" | "2v" | "4"
export type Rect = { x: number; y: number; w: number; h: number }

export const LAYOUTS: { id: LayoutKind; label: string; tip: string }[] = [
  { id: "1", label: "1", tip: "One view" },
  { id: "2h", label: "2 side by side", tip: "Two views side by side" },
  { id: "2v", label: "2 stacked", tip: "Two views, one above the other" },
  { id: "4", label: "4", tip: "Four views: 3D plus front, top and side slices" },
]

export const viewportCount = (l: LayoutKind) => (l === "1" ? 1 : l === "4" ? 4 : 2)

/** gap between viewports, CSS px */
export const GAP = 2

export function layoutRects(l: LayoutKind, w: number, h: number): Rect[] {
  const g = GAP
  const hw = Math.floor((w - g) / 2), hh = Math.floor((h - g) / 2)
  switch (l) {
    case "1": return [{ x: 0, y: 0, w, h }]
    case "2h": return [{ x: 0, y: 0, w: hw, h }, { x: hw + g, y: 0, w: w - hw - g, h }]
    case "2v": return [{ x: 0, y: 0, w, h: hh }, { x: 0, y: hh + g, w, h: h - hh - g }]
    case "4": return [
      { x: 0, y: 0, w: hw, h: hh }, { x: hw + g, y: 0, w: w - hw - g, h: hh },
      { x: 0, y: hh + g, w: hw, h: h - hh - g }, { x: hw + g, y: hh + g, w: w - hw - g, h: h - hh - g },
    ]
  }
}

/** index of the rectangle containing (x, y) CSS px, or -1 */
export function rectAt(rects: Rect[], x: number, y: number): number {
  return rects.findIndex((r) => x >= r.x && x < r.x + r.w && y >= r.y && y < r.y + r.h)
}
