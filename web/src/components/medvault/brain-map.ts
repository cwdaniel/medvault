// "Brain detail" (FreeSurfer SynthSeg, medvault/synthseg.py) for the 3D view and the Organs tab:
// which group each brain structure belongs to, the Show only presets built from those groups,
// and the plain-language hint shown on hover. Pure logic, no React / NiiVue.
//
// Membership comes from what the backend returns: the group in synthseg-volumes.json
// ("fluid space (CSF)", "deep grey matter", "brainstem", "cerebellum", "cortex lobe", "cortex",
// "white matter") when it is there, else the structure's name. Never from ids or colours.

import type { OnlyPreset, Structure } from "./show-only"

export type BrainGroup = "ventricles" | "csf" | "deep" | "lobes" | "cerebellum" | "other"

export const BRAIN_GROUPS: { id: BrainGroup; label: string }[] = [
  { id: "ventricles", label: "Ventricles" },
  { id: "csf", label: "Fluid around the brain" },
  { id: "deep", label: "Deep structures" },
  { id: "lobes", label: "Lobes" },
  { id: "cerebellum", label: "Cerebellum" },
  { id: "other", label: "Other" },
]

/** one row of synthseg-volumes.json / the "synthseg" finding */
export type BrainVolume = { id: number; name: string; group?: string; volume_ml: number }
export type BrainVolumes = { structures?: BrainVolume[]; lobes?: BrainVolume[]; source?: string }

const DEEP = /thalamus|caudate|putamen|pallidum|hippocampus|amygdala|accumbens|diencephalon|brain ?stem/i

/** the group of one structure: from the backend's group when given, else from its name. The
 * fluid spaces split into the ventricles (inside the brain) and the CSF around it ("csf"). */
export function brainGroup(name: string, served?: string | null): BrainGroup {
  const g = (served ?? "").toLowerCase()
  if (g) {
    if (g.includes("csf") || g.includes("fluid")) return /ventricle/i.test(name) ? "ventricles" : "csf"
    if (g.includes("cerebell")) return "cerebellum"
    if (g.includes("deep") || g.includes("brainstem")) return "deep"
    if (g.includes("lobe")) return "lobes"
    if (g === "cortex") return "lobes" // no lobe split (SynthSeg without --parc): the whole cortex per side
    return "other"
  }
  if (/ventricle/i.test(name)) return "ventricles"
  if (/\bcsf\b/i.test(name)) return "csf"
  if (/cerebell/i.test(name)) return "cerebellum"
  if (DEEP.test(name)) return "deep"
  if (/\blobe\b|cingulate|insula|cerebral cortex/i.test(name)) return "lobes"
  return "other"
}

/** a plain, factual line about what a group is (no claims about the scan) */
export function brainHint(group?: string | null): string | null {
  return group === "ventricles" || group === "csf" ? "Fluid-filled space (CSF)" : null
}

/** id -> its row of synthseg-volumes.json */
export function volumeIndex(v: BrainVolumes | null | undefined): Record<number, BrainVolume> {
  const out: Record<number, BrainVolume> = {}
  for (const r of [...(v?.structures ?? []), ...(v?.lobes ?? [])]) if (Number.isInteger(r.id)) out[r.id] = r
  return out
}

/** "5.18" mL -> "5.2 mL"; bigger structures without decimals ("214 mL") */
export function fmtMl(ml: number): string {
  return `${ml >= 100 ? Math.round(ml) : ml >= 10 ? ml.toFixed(1).replace(/\.0$/, "") : ml.toFixed(1)} mL`
}

/** Show only presets for the brain map: Ventricles, Deep structures, Lobes, Cerebellum (those
 * found on this scan) and Whole brain (everything but the fluid around the brain). */
export function brainPresets(list: Structure[]): OnlyPreset[] {
  const of = (g: BrainGroup) => list.filter((s) => (s.group ?? brainGroup(s.name)) === g).map((s) => s.id)
  const out: OnlyPreset[] = []
  // the fluid around the brain (SynthSeg's "CSF") is a shell round the whole brain: it would
  // hide the ventricles inside it in 3D, so it gets its own preset with them, not this one
  const ventricles = of("ventricles"), outer = of("csf")
  if (ventricles.length) out.push({ id: "ventricles", label: "Ventricles", ids: ventricles,
    tip: "The fluid-filled spaces (CSF) inside the brain: lateral, inferior lateral, 3rd and 4th ventricles" })
  if (outer.length) out.push({ id: "fluid", label: "All fluid (CSF)", ids: [...ventricles, ...outer],
    tip: "The ventricles plus the fluid (CSF) around the brain (a shell round the brain: best seen in the slices)" })
  const deep = of("deep")
  if (deep.length) out.push({ id: "deep", label: "Deep structures", ids: deep,
    tip: "Thalamus, caudate, putamen, pallidum, hippocampus, amygdala, accumbens, ventral diencephalon and brainstem (whichever were found)" })
  const lobes = of("lobes")
  const split = list.some((s) => lobes.includes(s.id) && /\blobe\b/i.test(s.name))
  if (lobes.length) out.push({ id: "lobes", label: split ? "Lobes" : "Cortex", ids: lobes,
    tip: split ? "The outer cortex by lobe, left and right: frontal, parietal, temporal, occipital, cingulate and insula"
      : "The outer cortex (grey matter), left and right" })
  const cb = of("cerebellum")
  if (cb.length) out.push({ id: "cerebellum", label: "Cerebellum", ids: cb, tip: "Cerebellum cortex and white matter, left and right" })
  const brain = list.filter((s) => (s.group ?? brainGroup(s.name)) !== "csf").map((s) => s.id)
  if (brain.length && brain.length < list.length) out.push({ id: "brain", label: "Whole brain", ids: brain,
    tip: "Every mapped brain structure, without the fluid around the brain: strips the skin, skull and face away" })
  return out
}

/** finding / volumes rows grouped for the Organs tab table, in BRAIN_GROUPS order */
export function groupVolumes(v: BrainVolumes): { id: BrainGroup; label: string; rows: BrainVolume[] }[] {
  const rows = [...(v.structures ?? []), ...(v.lobes ?? [])]
  return BRAIN_GROUPS.map((g) => ({ ...g, rows: rows.filter((r) => brainGroup(r.name, r.group) === g.id) }))
    .filter((g) => g.rows.length)
}
