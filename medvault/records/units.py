"""Hospitals write the same unit in many ways. Only ways that leave the number as it is count as the same here: nothing
is ever converted."""
import re

_COUNT = r"/(?:ul|mm3|cumm)"
_SAME = [(re.compile(p), unit) for p, unit in (
    (rf"(?:x?10[*^ex]?\(?0?3\)?|x?1000|k|th|thou|thousands?){_COUNT}|x?10[*^ex]?\(?0?9\)?/l", "10*3/ul"),
    (rf"(?:x?10[*^ex]?\(?0?6\)?|m|mil|mill|millions?){_COUNT}|x?10[*^ex]?\(?12\)?/l", "10*6/ul"),
    (r"(?:iu|units?|[iu]nt'?lunits?)/l", "u/l"), (r"(?:uiu|uu|mcu|mciu)/ml|mi?u/l", "miu/l"),
    (r"ug/l", "ng/ml"), (r"ng/l", "pg/ml"), (r"ug/ml", "mg/l"), (r"sec(?:s|onds?)?", "s"),
    (r"m(?:illi)?sec(?:s|onds?)?", "ms"), (r"beats?/min(?:ute)?|/min(?:ute)?", "bpm"), (r"deg(?:rees?)?|°", "deg"))]
# sodium, potassium, chloride and carbon dioxide: one mEq is one mmol
_ONE_CHARGE = {"2951-2", "2947-0", "2823-3", "6298-4", "2075-0", "2069-3", "2028-9", "1963-8"}


def unit_of(unit, loinc=""):
    """One spelling for all ways to write the same unit."""
    u = re.sub(r"[\s{}\[\]_]", "", str(unit or "").lower())
    for a, b in (("µ", "u"), ("μ", "u"), ("mcl", "ul"), ("mcg", "ug")):
        u = u.replace(a, b)
    u = re.sub(r"^gm/", "g/", u)
    if u == "meq/l" and loinc in _ONE_CHARGE:
        return "mmol/l"
    return next((same for p, same in _SAME if p.fullmatch(u)), u)
