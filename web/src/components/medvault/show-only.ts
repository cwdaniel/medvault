// "Show only…" for the 3D view: which TotalSegmentator structures to keep, quick presets, and the
// voxel masking that strips everything else (skin, skull, muscle) out of the grayscale scan.
// Pure logic, no React / NiiVue: View3D owns the state and the NiiVue volume.

export type Structure = {
  id: number; name: string; raw: string; rgb: [number, number, number]
  /** brain map only (brain-map.ts): its group and measured volume */
  group?: string; ml?: number
}

/** "autochthon_left" -> "autochthon (left)", "spinal_cord" -> "spinal cord" */
export function prettyName(raw: string): string {
  return raw.replace(/_(left|right)$/i, " ($1)").replace(/_/g, " ")
}

/** total / total_mr bone names (CT has vertebrae_L1, rib_left_3, ...; MR has vertebrae, sacrum) */
const BONE = /^(vertebrae|rib|sacrum|skull|sternum|costal_cartilages|humerus|scapula|clavicula|femur|hip)(_|$)/

const has = (raw: string, base: string) => raw === base || raw.startsWith(base + "_")

export type OnlyPreset = { id: string; label: string; tip: string; ids: number[] }

/** Presets whose structures exist on this scan (Brain, Spine; Organs on CT). */
export function presetsFor(list: Structure[], isCT: boolean): OnlyPreset[] {
  const out: OnlyPreset[] = []
  const brain = list.filter((s) => s.raw === "brain").map((s) => s.id)
  if (brain.length) out.push({ id: "brain", label: "Brain", tip: "Just the brain: strips the skin, skull and face away", ids: brain })
  const spine = list.filter((s) => ["spinal_cord", "vertebrae", "intervertebral_discs", "sacrum"].some((b) => has(s.raw, b))).map((s) => s.id)
  if (spine.length) out.push({ id: "spine", label: "Spine", tip: "Spinal cord, vertebrae, discs and sacrum (whichever were found)", ids: spine })
  if (isCT) {
    const organs = list.filter((s) => !BONE.test(s.raw)).map((s) => s.id)
    if (organs.length && organs.length < list.length) out.push({ id: "organs", label: "Organs", tip: "Every mapped structure except the bones", ids: organs })
  }
  return out
}

export type OnlyMode = "hide" | "fade"

type Arr = Float32Array | Float64Array | Int8Array | Uint8Array | Int16Array | Uint16Array | Int32Array | Uint32Array

// Kept brightness = (1 - fade)^2 of the part above the window floor: 30% keeps half, 50% a quarter,
// 70% about a tenth. Linear (gamma 1) was checked and rejected: the 3D render adds opacity up along
// every ray, so a linear 70% still hid the spine behind a solid neck; squared, 70% is see-through
// in 3D while the 2D tiles still show the faded tissue faintly.
const FADE_GAMMA = 2

/** Share of a faded voxel's brightness (above the window floor) that is kept, for Fade 0..1. */
export const fadeGain = (fade: number) => Math.pow(1 - Math.min(1, Math.max(0, fade)), FADE_GAMMA)

/**
 * Write the masked scan into `out` (the NiiVue volume's own voxel array) from the untouched
 * `src` copy, in one pass (`sel` is a lookup by label id, 1 = keep; ids past its end = not kept):
 * - "hide" (or a 100% fade): voxels whose label isn't selected become `bg` (the scan's minimum).
 * - "fade": their brightness above `lo` - the display window's floor (cal_min, in raw units) - is
 *   scaled by fadeGain(fade); voxels already at or below the floor are left alone. Fading toward
 *   the window floor, not the raw minimum, keeps it gradual: on CT (minimum -1024 / -3024) a
 *   small fade toward the minimum would already push soft tissue below the window, i.e. invisible.
 * Labels and scan must be on the same grid (same voxel order).
 */
export function writeMasked(out: Arr, src: Arr, labels: Arr, sel: Uint8Array, bg: number, mode: OnlyMode, fade: number, lo = bg) {
  const n = out.length
  if (mode === "hide" || fade >= 1) {
    for (let i = 0; i < n; i++) out[i] = sel[labels[i]] === 1 ? src[i] : bg
  } else {
    const k = fadeGain(fade)
    for (let i = 0; i < n; i++) {
      const v = src[i]
      out[i] = sel[labels[i]] === 1 || v <= lo ? v : lo + (v - lo) * k
    }
  }
}

/** the parts of an NVImage the grid check reads */
export type GridImage = { hdr?: { dims: number[]; pixDims: number[]; affine: number[][] } | null; img?: ArrayLike<number> | null }

/** Labels and scan on the same voxel grid (dims, voxel size and affine), so voxel i of one is
 * voxel i of the other - what Show only's masking relies on. The backend writes them so; a stale
 * structure map from an older volume build would not line up. */
export function sameGrid(L: GridImage, V: GridImage): boolean {
  const a = L.hdr, b = V.hdr
  if (!a || !b || !L.img || !V.img || L.img.length !== V.img.length) return false
  if (![1, 2, 3].every((i) => a.dims[i] === b.dims[i])) return false
  if (![1, 2, 3].every((i) => Math.abs(a.pixDims[i] - b.pixDims[i]) <= 1e-3 * Math.max(1, Math.abs(b.pixDims[i])))) return false
  const A = a.affine, B = b.affine
  if (!A || !B) return false
  // rotation/scale terms within 1e-3 (relative), translations within 0.01 mm
  return [0, 1, 2].every((r) => [0, 1, 2, 3].every((c) => Math.abs(A[r][c] - B[r][c]) <= (c === 3 ? 0.01 : 1e-3 * Math.max(1, Math.abs(B[r][c])))))
}

/** smallest value in a typed array (the scan's background) */
export function minOf(a: Arr): number {
  let m = Infinity
  for (let i = 0; i < a.length; i++) if (a[i] < m) m = a[i]
  return m === Infinity ? 0 : m
}
