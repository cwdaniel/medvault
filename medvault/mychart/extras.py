"""Everything else MyChart shares: insurance, implants, care plans, pharmacy fills ... MedVault has no page of its own
for these. It takes what the hospital says about each and writes it down in lines, so it can be read, searched and
asked about. To fetch one more kind of thing, add a line to KINDS."""
import re

# what it is called in FHIR, what to ask for, what it is called here, where its name is
KINDS = (
    ("Coverage", {}, "Insurance", ("payor", "type")),
    # Epic wants to know which: the plan as a whole, that of one stay, and what every certified server has
    *(("CarePlan", {"category": c}, "Care plans", ("title", "category", "description")) for c in ("38717003", "734163000", "assess-plan")),
    ("Goal", {}, "Goals", ("description",)),
    ("Device", {}, "Implants and devices", ("deviceName", "type")),
    ("MedicationDispense", {}, "Pharmacy fills", ("medicationReference", "medicationCodeableConcept")),
    ("ServiceRequest", {}, "Orders and referrals", ("code",)),
    ("RelatedPerson", {}, "Family and contacts", ("name", "relationship")),
    ("Condition", {"category": "encounter-diagnosis"}, "Diagnoses at visits", ("code",)),
    ("Condition", {"category": "health-concern"}, "Health concerns", ("code",)),
    ("Observation", {"category": "social-history"}, "Lifestyle and background", ("code",)),
    *(("Observation", {"category": c}, "Questionnaires", ("code",)) for c in ("survey", "sdoh", "functional-status", "cognitive-status", "disability-status")),
    *(("Observation", {"category": c}, "Findings", ("code",)) for c in ("exam", "imaging", "procedure", "smartdata")),
)
ELSEWHERE = {"laboratory", "vital-signs", "problem-list-item"}      # these have a page
DATES = ("effectiveDateTime", "effectivePeriod", "authoredOn", "whenHandedOver", "whenPrepared", "onsetDateTime", "recordedDate", "startDate",
         "period", "issued", "created")
_LEFT_OUT = {"id", "meta", "resourceType", "extension", "modifierExtension", "contained", "identifier", "subject", "patient", "beneficiary", "text",
             "implicitRules", "language", "encounter", "url", "system", "use", "reference"}


def said(v, day):
    """A piece of an answer in words. day: the date of a time where the patient is."""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, list):
        return ", ".join(dict.fromkeys(filter(None, (said(x, day) for x in v))))
    if not isinstance(v, dict):
        v = "" if v is None else " ".join(str(v).split())
        return day(v) or v if re.match(r"\d{4}-\d\d-\d\dT", v) else v
    if "value" in v and "unit" in v:
        return f"{v.get('comparator') or ''}{v['value']} {v['unit']}"
    if "value" in v and "system" in v:
        return said(v["value"], day)
    for name in ("text", "display"):
        if isinstance(v.get(name), str) and v[name].strip():
            return said(v[name], day)
    if "coding" in v:
        return next((said(c["display"], day) for c in v["coding"] or [] if c.get("display")), "")
    if "family" in v or "given" in v:
        return " ".join([*(v.get("given") or []), v.get("family") or ""]).strip()
    if v and set(v) <= {"start", "end"}:
        return " to ".join(filter(None, (said(v.get(k), day) for k in ("start", "end"))))
    return ", ".join(f"{_label(k).lower()}: {t}" for k, t in _parts(v, day))


def _label(name):
    return re.sub(r"(?<!^)([A-Z])", r" \1", name).capitalize()


def _parts(x, day):
    return [(k, t) for k, v in x.items() if k not in _LEFT_OUT and not k.startswith("_") and (t := said(v, day))]


def lines(x, day):
    return "\n".join(f"{_label(k)}: {t}" for k, t in _parts(x, day))
