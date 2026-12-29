"""What a health summary says: the XML files (C-CDA) that MyChart and other patient portals let people download,
one for each visit or one about everything.

read() gives the document's facts as records (see store.py). Codes and dates are taken as they are; nothing here
is guessed, and nothing goes through the AI."""
import re
import xml.etree.ElementTree as ET
from datetime import date

from .providers import NPI, address

V3 = "{urn:hl7-org:v3}"
TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"

ALLERGIES, MEDICINES, PROBLEMS, PROCEDURES = "48765-2", "10160-0", "11450-4", "47519-4"
RESULTS, VITALS, VACCINES, VISITS = "30954-2", "8716-3", "11369-6", "46240-8"
PLAN = "18776-5"
# Sections that aren't about what happened: insurance, care team, contacts, directives, equipment, habits.
# They stay in the document's text, but not on the page of a visit.
ASIDE = {"48768-6", "85847-2", "42348-3", "46264-8", "29762-2", "56799-0", "47420-5"}
NOTE, STATUS = "2.16.840.1.113883.10.20.22.4.202", "2.16.840.1.113883.10.20.22.4.6"
REACTION, SEVERITY = "2.16.840.1.113883.10.20.22.4.9", "2.16.840.1.113883.10.20.22.4.8"

FLAGS = {"H": "high", "HH": "high", "HU": "high", "L": "low", "LL": "low", "LU": "low", "A": "abnormal",
         "AA": "abnormal", "ABN": "abnormal", "POS": "abnormal", "N": "normal", "NEG": "normal"}
UNITS = {"mm[Hg]": "mmHg", "[degF]": "°F", "Cel": "°C", "[lb_av]": "lb", "[in_i]": "in", "1": ""}
LONG = 120      # a "value" longer than this is a report


class NotASummary(ValueError):
    """It isn't one of these documents."""


def read(data: bytes) -> dict:
    """{title, date, doctor, place, name, birth, text, records: [{kind, date, title, ..., data, id}], providers: {name: {npi ...}}}"""
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data:      # never in a real one
        raise NotASummary()
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise NotASummary() from e
    if root.tag != V3 + "ClinicalDocument":
        raise NotASummary()
    for el in root.iter():
        if isinstance(el.tag, str) and el.tag.startswith(V3):
            el.tag = el.tag[len(V3):]
    return _Document(root).read()


# ---- small things --------------------------------------------------------------------------------

def _day(stamp):
    """"20260105093000-0500" -> "2026-01-05"; "2026" and "202601" stay as exact as they are."""
    m = re.match(r"(\d{4})(\d\d)?(\d\d)?", stamp or "")
    return "-".join(x for x in m.groups() if x) if m else ""


def _span(el):
    """(from, until) of an entry; a single moment is only the first."""
    for t in el.findall("effectiveTime") if el is not None else ():
        low, high = t.find("low"), t.find("high")
        first = t.get("value") or (low is not None and low.get("value")) or ""
        last = (high is not None and high.get("value")) or ""
        if first or last:
            return _day(first), _day(last)
    return "", ""


def _when(el):
    first, last = _span(el)
    return first or last


def _time(el):
    """"14:30", if it says when on that day."""
    t = el.find("effectiveTime")
    low = t.find("low") if t is not None else None
    m = re.match(r"\d{8}(\d\d)(\d\d)", (t.get("value") or (low.get("value") if low is not None else "") or "") if t is not None else "")
    return f"{m[1]}:{m[2]}" if m and m[1] + m[2] != "0000" else ""


def _line(s):
    return " ".join((s or "").replace("\u200b", "").split())


def _person(el):
    """The name in an <assignedEntity> or the like: "Dr. Ann Lee, MD"."""
    name = el.find(".//assignedPerson/name") if el is not None else None
    return _name_of(name)


def _name_of(name):
    if name is None:
        return ""
    parts = [(p.tag, _line(p.text)) for p in name if p.tag in ("prefix", "given", "family", "suffix")]
    if not any(t for _, t in parts):
        return _line("".join(name.itertext()))
    said = _line(" ".join(t for tag, t in parts if tag != "suffix"))
    return ", ".join([said, *(t for tag, t in parts if tag == "suffix" and t)])


def _unit(u):
    u = UNITS.get(u or "", u or "")
    return re.sub(r"\{.*?\}", "", u).replace("10*", "10^").strip() if u else ""


def _is(el, template):
    return any(t.get("root") == template for t in el.findall("templateId"))


_BLOCK = {"paragraph", "list", "table", "caption", "thead", "tbody"}


def plain(el):
    """A section's text as lines; the cells of a table row are separated by " | "."""
    out = []

    def walk(e):
        if e.tag == "tr":
            cells = [_line(plain(c)) for c in e if c.tag in ("td", "th")]
            out.append("\n" + " | ".join(c for c in cells if c) + "\n")
            return
        if e.tag == "item":
            out.append("\n- ")
        elif e.tag == "br" or e.tag in _BLOCK:
            out.append("\n")
        out.append(re.sub(r"\s+", " ", e.text or ""))
        for child in e:
            walk(child)
            out.append(re.sub(r"\s+", " ", child.tail or ""))
        if e.tag in _BLOCK:
            out.append("\n")
    if el is not None:
        walk(el)
    lines = [x.strip() for x in "".join(out).split("\n")]
    return "\n".join(x for x in lines if x and x != "-")


# ---- one document --------------------------------------------------------------------------------

class _Document:
    def __init__(self, root):
        self.root = root
        self.ids = {el.get("ID"): el for el in root.iter() if el.get("ID")}
        self.records = []
        self.plans = None       # {hospital, day} if it says what is coming up

    def add(self, kind, title, day="", *, doctor="", place="", body="", id="", **data):
        title = _line(title)
        if title:
            self.records.append({"kind": kind, "title": title[:300], "date": day, "doctor": doctor,
                                 "place": place, "body": body, "id": id,
                                 "data": {k: v for k, v in data.items() if v not in ("", None, [])}})

    def text(self, el):
        """The text of an <originalText>, <text> or <value>: its own, or what it points at in the section."""
        if el is None:
            return ""
        ref = el.find("reference")
        at = self.ids.get((ref.get("value") or "").lstrip("#")) if ref is not None else None
        return plain(at if at is not None else el)

    def called(self, code, own=True):
        """What a code stands for: in the words the hospital used, or with own=False in those of the code first.
        A hospital's words are looked up in the page, and some files point at the wrong place there (at the
        reaction for an allergy), so what must not be wrong is called by its code."""
        if code is None:
            return ""
        said = _line(self.text(code.find("originalText")))
        names = [code.get("displayName"), *(t.get("displayName") for t in code.findall("translation"))]
        name = next((_line(n) for n in names if n), "")
        return said if said and len(said) <= 150 and (own or not name) else name or said[:150]

    def read(self):
        r = self.root
        who = r.find("recordTarget/patientRole/patient")
        birth = who.find("birthTime") if who is not None else None
        self.place = _line("".join(r.find("custodian//name").itertext())) if r.find("custodian//name") is not None else ""
        made = _when(r)
        title = _line(r.findtext("title")) or "Health summary"
        visit = r.find("componentOf/encompassingEncounter")
        doctor = ""
        if visit is not None:
            doctor = _person(visit.find("responsibleParty")) or _person(visit.find("encounterParticipant"))
        doctor = doctor or _person(r.find("documentationOf/serviceEvent/performer"))

        everything, page = [], []       # the document's whole text; what goes on the page of a visit
        for section in r.iterfind("component/structuredBody//section"):
            code = section.find("code")
            code = code.get("code") if code is not None else ""
            text = plain(section.find("text"))
            head = _line(section.findtext("title")) or (self.called(section.find("code")))
            if text:
                everything.append(f"## {head}\n{text}")
            if code == PLAN:            # its text stays on the visit's page
                self.plan(section, made)
            reader = _READERS.get(code)
            if reader:
                reader(self, section)
            elif text and code not in ASIDE:
                notes = [] if visit is not None else self.notes(section, head)
                if not notes:
                    page.append(f"## {head}\n{text}")
        page = "\n\n".join(page)
        if visit is not None:
            where = visit.find("location/healthCareFacility")
            names = [where.find(p) for p in ("location/name", "serviceProviderOrganization/name")] if where is not None else []
            place = next((_line("".join(n.itertext())) for n in names if n is not None), "") or self.place
            self.add("visit", self.called(visit.find("code")) or title, _when(visit) or made, doctor=doctor,
                     place=place, body=page, id=_id(visit))
        elif page:
            self.add("document", title, made, doctor=doctor, place=self.place, body=page)
        for rec in self.records:
            rec["place"] = rec["place"] or self.place
        return {"providers": self.providers(), "title": title, "date": made, "doctor": doctor, "place": self.place, "records": self.records,
                "name": _name_of(who.find("name")) if who is not None else "",
                "birth": _day(birth.get("value")) if birth is not None else "", "text": "\n\n".join(everything), "plans": self.plans}

    def providers(self):
        """Everybody in the document whose NPI it says."""
        out = {}
        for tag in ("assignedEntity", "assignedAuthor"):
            for el in self.root.iter(tag):
                npi = next((i.get("extension") for i in el.findall("id") if i.get("root") in NPI and i.get("extension")), "")
                name = _person(el) if npi else ""
                if name:
                    a, said = el.find("addr"), [t.get("value") or "" for t in el.findall("telecom")]
                    where = address([_line(x.text) for x in a.findall("streetAddressLine")], *(_line(a.findtext(k)) for k in ("city", "state", "postalCode"))) if a is not None else ""
                    out.setdefault(name, {}).update({k: v for k, v in {
                        "npi": npi, "address": where, "phone": next((x[4:] for x in said if x.startswith("tel:")), ""),
                        "fax": next((x[4:] for x in said if x.startswith("fax:")), "")}.items() if v})
        return out

    def notes(self, section, head):
        """A summary about everything can hold the notes of many visits, each with its own date and author."""
        n = 0
        for act in section.iterfind("entry/act"):
            text = self.text(act.find("text")) if _is(act, NOTE) else ""
            if text:
                author = act.find("author")
                self.add("note", self.called(act.find("code")) or head, _when(act) or
                         (_day(author.find("time").get("value")) if author is not None and author.find("time") is not None else ""),
                         doctor=_person(author), body=text)
                n += 1
        return n

    # ---- one reader for each kind of section -----------------------------------------------------

    def results(self, section, kind="lab"):
        for group in section.iterfind("entry/organizer"):
            panel, reports = self.called(group.find("code")), []
            for obs in group.iterfind("component/observation"):
                name = self.called(obs.find("code")) or panel
                day = _when(obs) or _when(group)
                value, unit = self.value(obs.find("value"))
                comment = "\n".join(filter(None, (self.text(a.find("text")) for a in obs.iterfind("entryRelationship/act"))))
                if not value:
                    value, comment = self.text(obs.find("text")), ""
                    if not value or value == name:
                        continue        # ordered, no result yet
                if kind == "lab" and (len(value) > LONG or "\n" in value):
                    reports.append((name, day, "\n".join(filter(None, (value, comment)))))
                    continue
                code = obs.find("code")
                says = obs.find("interpretationCode")
                self.add(kind, name, day, doctor=_person(obs.find("performer")) or _person(group.find("author")),
                         body=comment, value=value, unit=unit, range=self.range(obs), panel=panel if panel != name else "",
                         flag=FLAGS.get((says.get("code") or "").upper(), "") if says is not None else "",
                         loinc=code.get("code") if code is not None and code.get("codeSystem") == "2.16.840.1.113883.6.1" else "")
            if reports:         # the parts of one report: narrative, impression
                self.add("test", panel or reports[0][0], reports[0][1], doctor=_person(group.find("author")),
                         body="\n\n".join(t if n == panel or len(reports) == 1 else f"## {n}\n{t}" for n, _, t in reports))

    def vitals(self, section):
        self.results(section, "vital")

    def value(self, v):
        """(what it says, its unit)"""
        if v is None:
            return "", ""
        if (v.get(TYPE) or "").endswith("IVL_PQ"):
            low, high = v.find("low"), v.find("high")
            if low is not None and low.get("value"):
                return f">{'' if low.get('inclusive') == 'false' else '='}{low.get('value')}", _unit(low.get("unit"))
            if high is not None and high.get("value"):
                return f"<{'' if high.get('inclusive') == 'false' else '='}{high.get('value')}", _unit(high.get("unit"))
        if v.get("value"):
            return v.get("value"), _unit(v.get("unit"))
        if v.get("code") or v.get("displayName") or v.find("originalText") is not None:
            return self.called(v), ""
        return self.text(v), ""

    def range(self, obs):
        for r in obs.iterfind("referenceRange/observationRange"):
            said = _line(self.text(r.find("text")))
            v = r.find("value")
            low, high = (v.find("low"), v.find("high")) if v is not None else (None, None)
            low, high = (x.get("value") if x is not None else None for x in (low, high))
            if low and high:
                return f"{low} - {high}"
            if low or high:
                return f">={low}" if low else f"<={high}"
            if said:
                return said[:100]
        return ""

    def medicines(self, section):
        for take in section.iterfind("entry/substanceAdministration"):
            material = take.find("consumable/manufacturedProduct/manufacturedMaterial")
            if material is None or take.get("negationInd") == "true":
                continue
            start, stop = _span(take)
            state = take.find("statusCode")
            past = (stop and stop < date.today().isoformat()) or (state is not None and state.get("code") in ("aborted", "nullified"))
            how = _line(self.text(take.find("text")))
            for act in take.iterfind("entryRelationship/act"):
                how = _line(self.text(act.find("text"))) if act.find("code") is not None and act.find("code").get("code") == "76662-6" else how
            name = self.called(material.find("code"), own=False) or _line(material.findtext("name"))
            self.add("medication", name, start, doctor=_person(take.find("author")), stop=stop,
                     state="past" if past else "current", how="" if how == name else how[:500])

    def allergies(self, section):
        for obs in section.iterfind("entry/act/entryRelationship/observation"):
            what = obs.find("participant/participantRole/playingEntity")
            name = (self.called(what.find("code"), own=False) or _line(what.findtext("name"))) if what is not None else ""
            if obs.get("negationInd") == "true":
                name = f"No known allergy to {name}" if name else "No known allergies"
            found = {REACTION: [], SEVERITY: []}
            for o in obs.iterfind(".//entryRelationship/observation"):
                for template, said in found.items():
                    if _is(o, template):
                        said.append(self.value(o.find("value"))[0])
            self.add("allergy", name, _when(obs), reaction=", ".join(dict.fromkeys(filter(None, found[REACTION]))),
                     severity=next(filter(None, found[SEVERITY]), ""))

    def problems(self, section):
        for act in section.iterfind("entry/act"):
            for obs in act.iterfind("entryRelationship/observation"):
                if obs.get("negationInd") == "true":
                    continue
                start, stop = _span(obs)
                said = [self.value(o.find("value"))[0].lower() for o in obs.iterfind("entryRelationship/observation") if _is(o, STATUS)]
                state = act.find("statusCode")
                past = said[0] != "active" if said and said[0] else stop or (
                    state is not None and state.get("code") in ("completed", "aborted"))
                self.add("condition", self.called(obs.find("value"), own=False), start, stop=stop, state="past" if past else "current")

    def procedures(self, section):
        for entry in section.iterfind("entry"):
            for p in entry:
                if p.tag in ("procedure", "act", "observation") and p.get("negationInd") != "true":
                    self.add("procedure", self.called(p.find("code")), _when(p), doctor=_person(p.find("performer")))

    def vaccines(self, section):
        for shot in section.iterfind("entry/substanceAdministration"):
            material = shot.find("consumable/manufacturedProduct/manufacturedMaterial")
            if material is not None and shot.get("negationInd") != "true":
                self.add("vaccine", self.called(material.find("code")) or _line(material.findtext("name")), _when(shot))

    def plan(self, section, made):
        """Appointments that were still to come when this was written, and still are."""
        self.plans = {"hospital": self.place, "day": made}
        for v in section.iterfind("entry/encounter"):
            day = _when(v)
            if len(day) == 10 and day >= date.today().isoformat():
                place = next((_line("".join(p.itertext())) for p in v.iterfind("participant/participantRole/playingEntity/name")), "")
                self.add("visit", self.called(v.find("code")) or "Visit", day, doctor=_person(v.find("performer")), place=place, id=_id(v),
                         planned=True, time=_time(v), list=self.place, listed=made)

    def visits(self, section):
        for v in section.iterfind("entry/encounter"):
            place = ""
            for p in v.iterfind("participant/participantRole/playingEntity/name"):
                place = place or _line("".join(p.itertext()))
            why = [self.called(o.find("value")) for o in v.iterfind(".//entryRelationship//observation") if o.find("value") is not None]
            self.add("visit", self.called(v.find("code")) or "Visit", _when(v), doctor=_person(v.find("performer")),
                     place=place, id=_id(v), about=[x for x in dict.fromkeys(why) if x][:10])


def _id(visit):
    """What the hospital calls this visit, so its own document and the lists that mention it come together."""
    x = visit.find("id")
    return f"{x.get('root') or ''}/{x.get('extension') or ''}" if x is not None and x.get("extension") else ""


_READERS = {RESULTS: _Document.results, VITALS: _Document.vitals, MEDICINES: _Document.medicines,
            ALLERGIES: _Document.allergies, PROBLEMS: _Document.problems, PROCEDURES: _Document.procedures,
            VACCINES: _Document.vaccines, VISITS: _Document.visits}
