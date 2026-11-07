// "Show only…" for the 3D view: which TotalSegmentator structures to keep, quick presets, and the
// voxel masking that strips everything else (skin, skull, muscle) out of the grayscale scan.
// Pure logic, no React / NiiVue: View3D owns the state and the NiiVue volume.

export type Structure = { id: number; name: string; raw: string; rgb: [number, number, number] }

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

/**
 * Write the masked scan into `out` (the NiiVue volume's own voxel array) from the untouched
 * `src` copy: voxels whose label is not selected become `bg` ("hide"), or move toward `bg` by
 * the `fade` amount (0..1, eased; see below). `sel` is a lookup by label id (1 = keep), so this is one pass over the voxels.
 * Labels and scan must be on the same grid (same voxel order).
 */
export function writeMasked(out: Arr, src: Arr, labels: Arr, sel: Uint8Array, bg: number, mode: OnlyMode, fade: number) {
  const n = out.length
  if (mode === "hide" || fade >= 1) {
    for (let i = 0; i < n; i++) out[i] = sel[labels[i]] === 1 ? src[i] : bg
  } else {
    // perceptual: a ray-cast volume adds up opacity along every ray, so a linear 70% fade still
    // looks solid; (1 - fade)^2.5 makes 70% a see-through ghost (≈ 95% linear) and 30% a light veil
    const k = Math.pow(1 - fade, 2.5)
    for (let i = 0; i < n; i++) {
      const v = src[i]
      out[i] = sel[labels[i]] === 1 ? v : bg + (v - bg) * k
    }
  }
}

/** smallest value in a typed array (the scan's background) */
export function minOf(a: Arr): number {
  let m = Infinity
  for (let i = 0; i < a.length; i++) if (a[i] < m) m = a[i]
  return m === Infinity ? 0 : m
}

/** largest label id (sizes the selected[] lookup) */
export function maxOf(a: Arr): number {
  let m = 0
  for (let i = 0; i < a.length; i++) if (a[i] > m) m = a[i]
  return m
}
