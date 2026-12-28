// Hospitals write the same unit in many ways. Only ways that leave the number as it is count as the same here:
// nothing is ever converted.

const COUNT = "\\/(?:ul|mm3|cumm)$"
const SAME: [RegExp, string][] = [
  [new RegExp(`^(?:x?10[*^ex]?\\(?0?3\\)?|x?1000|k|th|thou|thousands?)${COUNT}`), "10*3/ul"], [/^x?10[*^ex]?\(?0?9\)?\/l$/, "10*3/ul"],
  [new RegExp(`^(?:x?10[*^ex]?\\(?0?6\\)?|m|mil|mill|millions?)${COUNT}`), "10*6/ul"], [/^x?10[*^ex]?\(?12\)?\/l$/, "10*6/ul"],
  [/^(?:iu|units?|[iu]nt'?lunits?)\/l$/, "u/l"], [/^(?:uiu|uu|mcu|mciu)\/ml$|^mi?u\/l$/, "miu/l"],
  [/^ug\/l$/, "ng/ml"], [/^ng\/l$/, "pg/ml"], [/^ug\/ml$/, "mg/l"], [/^sec(?:s|onds?)?$/, "s"],
]
/** sodium, potassium, chloride and carbon dioxide: one mEq is one mmol */
const ONE_CHARGE = new Set(["2951-2", "2947-0", "2823-3", "6298-4", "2075-0", "2069-3", "2028-9", "1963-8"])

export function unitOf(unit = "", loinc = "") {
  const u = unit.toLowerCase().replace(/[\s{}[\]_]/g, "").replace(/[µμ]/g, "u").replace(/mcl/g, "ul").replace(/mcg/g, "ug").replace(/^gm\//, "g/")
  if (u === "meq/l" && ONE_CHARGE.has(loinc)) return "mmol/l"
  return SAME.find(([is]) => is.test(u))?.[1] ?? u
}
