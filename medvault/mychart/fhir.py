"""A hospital's answers (FHIR R4) as health records, the same as those of a downloaded summary (records/ccda.py).

Nothing is guessed here and nothing goes through the AI."""
import base64
import logging
import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from ..records import ccda, providers, store
from ..records.ccda import FLAGS, LONG, _unit
from . import extras
from .epic import Refused, SignInAgain

log = logging.getLogger("medvault.mychart")
VOID = {"cancelled", "entered-in-error", "not-done", "nullified"}


def zone(name):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


# ---- small things --------------------------------------------------------------------------------

def _line(s):
    return " ".join(str(s or "").split())


def _said(concept):
    """What a code is called, in the hospital's words first."""
    if not concept:
        return ""
    return _line(concept.get("text") or next((c["display"] for c in concept.get("coding") or [] if c.get("display")), ""))


def _first(x):
    return (x or [{}])[0]


def _visit_of(x):
    """The hospital's number of the visit this was part of, or ""."""
    at = x.get("encounter") or (x.get("context") or {}).get("encounter") or {}
    ref = str((_first(at) if isinstance(at, list) else at).get("reference") or "")
    return ref.rsplit("/", 1)[-1] if "Encounter/" in ref else ""


def _who(people):
    return next((_line(p["display"]) for p in people or [] if p.get("display")), "")


def _codes(concepts):
    return {str(c.get("code") or "").lower() for x in concepts or [] for c in x.get("coding") or []}


def _status(x):
    """clinicalStatus of an allergy or condition: whether it is still so."""
    codes = _codes([x.get("clinicalStatus") or {}])
    return "past" if codes & {"inactive", "resolved", "remission"} else "current"


class _Page(HTMLParser):
    """A note's web page as lines, its table cells separated by " | "."""
    BLOCKS = {"p", "div", "tr", "table", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "section", "pre"}

    def __init__(self):
        super().__init__()
        self.out, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "title"):
            self.hidden += 1
        self.out.append("\n- " if tag == "li" else "\n" if tag in self.BLOCKS or tag == "br" else " | " if tag in ("td", "th") else "")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(re.sub(r"\s+", " ", data))


def plain(data, kind="text/html"):
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    if "html" in kind or re.match(r"\s*<", text):
        page = _Page()
        page.feed(text)
        page.close()
        text = "".join(page.out)
    lines = [re.sub(r"[ \t\xa0]+", " ", x).strip(" |\t") for x in text.replace("\r", "").split("\n")]
    return "\n".join(x for x in lines if x and x != "-")


# ---- all of it -----------------------------------------------------------------------------------

class Reader:
    """known: the keys of the records that are here already, or that somebody deleted here. The text of a known note
    is only fetched again while it is recent enough to be still being written. doctors: those already known
    (records/providers.py)."""

    def __init__(self, server, place, zone_name="", known=(), tell=lambda what: None, doctors=()):
        self.server, self.place, self.zone, self.known, self.tell = server, place, zone(zone_name), set(known), tell
        self.records, self.missed, self.plans = [], [], None
        self.met, self.doctors, self.providers = {}, set(doctors), {}      # a doctor's name -> their number here; what the hospital says about them

    def everything(self):
        steps = (("visits", self.visits), ("doctors' notes", self.notes), ("test results", self.results),
                 ("measurements", self.vitals), ("medicines", self.medicines), ("allergies", self.allergies),
                 ("conditions", self.conditions), ("vaccines", self.vaccines), ("procedures", self.procedures))
        for what, step in steps:
            self.tell(f"Getting {what}")
            try:
                step()
            except SignInAgain:
                raise
            except Refused as e:        # not shared with MedVault, or this hospital doesn't have it
                log.info("%s: %s", what, e)
                self.missed.append(what)
        if len(self.missed) == len(steps):
            raise Refused("The hospital's server didn't share anything. Connect again, and allow MedVault everything on its list.")
        self.extras()
        self.upcoming()
        self.directory()
        return self.records

    def who(self, people):
        name = _who(people)
        ref = next((str(p.get("reference") or "") for p in people or [] if p.get("display")), "")
        if name and "Practitioner/" in ref:
            self.met.setdefault(name, ref.rsplit("/", 1)[-1])
        return name

    def _say(self, name, **more):
        self.providers.setdefault(name, {"place": self.place}).update({k: v for k, v in more.items() if v})

    def extras(self):
        """What there is no page for (extras.py). Not every hospital has or shares all of it, and that is no error."""
        self.tell("Getting everything else")
        seen = set()
        for kind, ask, what, names in extras.KINDS:
            try:
                found = self.server.search(kind, **ask)
            except (Refused, requests.RequestException) as e:
                log.info("%s %s: %s", kind, ask, type(e).__name__)
                continue
            for x in found:
                about = x.get("category") if isinstance(x.get("category"), list) else []
                if x.get("status") in VOID or (kind, x.get("id")) in seen or _codes(about) & extras.ELSEWHERE:
                    continue
                seen.add((kind, x.get("id")))
                title = next(filter(None, (extras.said(x.get(n), self.day) for n in names)), what)
                value = " ".join(self.value(x)).strip() if kind == "Observation" else ""
                people = [x.get("requester") or {}, *((p.get("actor") or p) for p in x.get("performer") or [] if isinstance(p, dict))]
                self.add("other", f"{title}: {value}" if value and len(value) < 120 else title, self.when(x, *extras.DATES), doctor=self.who(people),
                         body=extras.lines(x, self.day), id=f"{kind}/{x.get('id')}", what=what, visit=_visit_of(x))

    def directory(self):
        """Who is on the care team, and what the hospital's directory says about everybody new. The records are
        here by now: without permission for this, there is just less to know."""
        try:
            for team in self.server.search("CareTeam"):
                for m in team.get("participant") or [] if team.get("status") in (None, "active") else []:
                    name = self.who([m.get("member") or {}])
                    if name in self.met:
                        self._say(name, role=_said(_first(m.get("role"))))
        except (Refused, requests.RequestException) as e:
            log.info("care team: %s", type(e).__name__)
        new, no = [(n, id) for n, id in self.met.items() if (providers.person(n) or {}).get("key") not in {None, *self.doctors}], 0
        for i, (name, id) in enumerate(new):
            self.tell(f"Getting your providers, {i + 1} of {len(new)}")
            try:
                x = self.server.read(f"Practitioner/{id}")
            except (Refused, requests.RequestException) as e:
                log.info("a provider: %s", type(e).__name__)
                no += 1
                if no == 3:
                    return
                continue
            no = 0
            self._say(name, npi=next((str(n["value"]) for n in x.get("identifier") or [] if n.get("system") in providers.NPI and n.get("value")), ""), **self._reach(x))
            try:
                for e in self.server.read(f"PractitionerRole?practitioner={id}").get("entry") or []:
                    role = e.get("resource") or {}
                    if role.get("resourceType") == "PractitionerRole":
                        at = next((str(a.get("reference") or "") for a in role.get("location") or []), "")
                        office = self._reach(self.server.read(f"Location/{at.rsplit('/', 1)[-1]}")) if at else {}
                        self._say(name, **office, **{k: v for k, v in self._reach(role).items() if k not in office},
                                  specialty=next(filter(None, map(_said, role.get("specialty") or [])), ""))
                        break
            except (Refused, requests.RequestException) as e:
                log.info("a provider's office: %s", type(e).__name__)

    def _reach(self, x):
        """{address, phone, fax}, of what there is"""
        a, tel = x.get("address") or {}, x.get("telecom") or []
        a = _first(a) if isinstance(a, list) else a
        said = {"address": providers.address(a.get("line") or [], a.get("city"), a.get("state"), a.get("postalCode")) if a else "",
                **{k: next((_line(t.get("value")) for t in tel if t.get("system") == k), "") for k in ("phone", "fax")}}
        return {k: v for k, v in said.items() if v}

    def day(self, stamp):
        """The day it was where the patient is: these times are in UTC, and an evening's visit is tomorrow there."""
        stamp = str(stamp or "")
        if "T" not in stamp:
            return stamp if store.is_day(stamp) else ""
        try:
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(self.zone).date().isoformat()
        except (ValueError, OverflowError):
            return stamp[:10] if store.is_day(stamp[:10]) else ""

    def when(self, x, *names):
        """The first date there is of these fields; of a period its start."""
        for name in names:
            v = x.get(name)
            v = v.get("start") or v.get("end") if isinstance(v, dict) else v
            if self.day(v):
                return self.day(v)
        return ""

    def add(self, kind, title, day="", *, doctor="", place="", body="", id="", **data):
        title = _line(title)
        if title:
            self.records.append({"kind": kind, "title": title[:300], "date": day, "doctor": doctor[:200],
                                 "place": (place or self.place)[:200], "body": body, "id": id,
                                 "data": {k: v for k, v in data.items() if v not in ("", None, [])}})

    def _have(self, kind, id, day):
        recent = (date.today() - timedelta(days=30)).isoformat()
        return f"{kind}|{id}" in self.known and day < recent

    # ---- one for each kind of thing --------------------------------------------------------------

    def visits(self):
        for v in self.server.search("Encounter"):
            if v.get("status") in VOID:
                continue
            why = [_said(r) for r in v.get("reasonCode") or []]
            why += [_line((d.get("condition") or {}).get("display")) for d in v.get("diagnosis") or []]
            # its number for the visit, written the way a downloaded summary has it, so the two come together
            number = next((f"{i['system'].removeprefix('urn:oid:')}/{i['value']}" for i in v.get("identifier") or []
                           if i.get("system") and i.get("value")), "") or v.get("id", "")
            where = [p.get("location") or {} for p in v.get("location") or []]
            people = [p.get("individual") or {} for p in v.get("participant") or []]
            staff = list(dict.fromkeys(filter(None, (self.who([p]) for p in people if not re.match("Patient|RelatedPerson", str(p.get("reference") or ""))))))
            day, until = self.when(v, "period"), self.day((v.get("period") or {}).get("end"))
            self.add("visit", next(filter(None, map(_said, v.get("type") or [])), "") or _line((v.get("class") or {}).get("display")) or "Visit",
                     day, visit=v.get("id"), until=until if until > day else "", doctor=staff[0] if staff else "", place=_who(where), id=number,
                     about=[x for x in dict.fromkeys(why) if x][:10], **{"with": staff[1:10]})

    def _text_of(self, attachments):
        """A web page if there is one: the other forms of the same text (RTF) are harder to read."""
        for wanted in ("text/html", "text/plain", "application/xhtml"):
            for a in attachments:
                if str(a.get("contentType") or "").startswith(wanted):
                    data = base64.b64decode(a["data"]) if a.get("data") else self.server.document(a["url"]) if a.get("url") else b""
                    return plain(data, wanted)
        return ""

    def upcoming(self):
        """Epic doesn't let a patient's app read the appointments. The summary it writes lists them, if the app may read that one."""
        self.tell("Looking for upcoming visits")
        for how in ({"type": "http://loinc.org|34133-9"}, {"category": "summary-document"}):
            try:
                for d in self.server.search("DocumentReference", **how):
                    a = next((c["attachment"] for c in d.get("content") or [] if "xml" in str((c.get("attachment") or {}).get("contentType"))), None)
                    if a:
                        doc = ccda.read(base64.b64decode(a["data"]) if a.get("data") else self.server.document(a["url"]))
                        self.records += [r for r in doc["records"] if r["data"].get("planned")]
                        self.plans = doc["plans"]
                        return
            except SignInAgain:
                raise
            except (Refused, ccda.NotASummary, KeyError) as e:
                log.info("upcoming visits: %s", e)

    def notes(self):
        all_ = [n for n in self.server.search("DocumentReference", category="clinical-note")
                if n.get("status") not in VOID and n.get("docStatus") not in VOID]
        lost = 0
        for i, n in enumerate(all_):
            day = self.when(n.get("context") or {}, "period") or self.when(n, "date")
            title = _said(n.get("type")) or n.get("description") or "Note"
            about = {"doctor": self.who(n.get("author")), "id": n["id"], "visit": _visit_of(n)}
            if self._have("note", n["id"], day):        # its text is here; which visit it belongs to may not be
                self.add("note", title, day, **about)
                continue
            self.tell(f"Getting doctors' notes, {i + 1} of {len(all_)}")
            try:
                text = self._text_of([c.get("attachment") or {} for c in n.get("content") or []])
            except SignInAgain:
                raise
            except Refused:
                lost += 1
                continue
            if text:
                self.add("note", title, day, body=text, **about)
        if lost:
            self.missed.append(f"{lost} of {len(all_)} doctors' notes")

    def results(self):
        found = {o["id"]: o for o in self.server.search("Observation", category="laboratory") if o.get("status") not in VOID}
        reports = [r for r in self.server.search("DiagnosticReport") if r.get("status") not in VOID]
        panel_of, told = {}, set()
        for r in reports:
            parts = [str(x.get("reference") or "").rsplit("/", 1)[-1] for x in r.get("result") or []]
            title, day = _said(r.get("code")), self.when(r, "effectiveDateTime", "effectivePeriod", "issued")
            panel_of.update(dict.fromkeys(parts, title))
            # what isn't a number: an X-ray's report, or what the lab wrote about a sample
            words = [(_said(o.get("code")), self.value(o)[0]) for o in (found[p] for p in parts if p in found) if self._is_text(o)]
            told.update(p for p in parts if p in found and self._is_text(found[p]))
            about = {"doctor": self.who(r.get("performer")), "id": r["id"], "visit": _visit_of(r)}
            if self._have("test", r["id"], day):
                self.add("test", title or "Test report", day, **about)
                continue
            text = [_line(r.get("conclusion"))]
            try:
                text.append(self._text_of(r.get("presentedForm") or []))
            except SignInAgain:
                raise
            except Refused as e:
                log.info("a report's text: %s", e)
            text += [t if name == title or len(words) == 1 else f"## {name}\n{t}" for name, t in words]
            if any(text):
                self.add("test", title or "Test report", day, body="\n\n".join(filter(None, text)), **about)
        for id, o in found.items():
            if id not in told:
                self.measure("lab", o, panel_of.get(id, ""))

    def vitals(self):
        for o in self.server.search("Observation", category="vital-signs"):
            if o.get("status") not in VOID:
                self.measure("vital", o)

    def _is_text(self, o):
        value = self.value(o)[0]
        return len(value) > LONG or "\n" in value

    def measure(self, kind, o, panel=""):
        name, (value, unit) = _said(o.get("code")), self.value(o)
        if not value:
            return          # no result yet
        day = self.when(o, "effectiveDateTime", "effectivePeriod", "effectiveInstant", "issued")
        note = "\n".join(filter(None, (str(n.get("text") or "").strip() for n in o.get("note") or [])))
        if self._is_text(o):
            self.add("test", name, day, doctor=self.who(o.get("performer")), body="\n\n".join(filter(None, (value, note))), id=o["id"], visit=_visit_of(o))
            return
        says = _first(o.get("interpretation"))
        flag = next((FLAGS[c.upper()] for c in _codes([says]) if c.upper() in FLAGS), "")
        self.add(kind, name, day, doctor=self.who(o.get("performer")), body=note, visit=_visit_of(o), value=value, unit=unit, range=self.range(o),
                 panel=panel if panel != name else "", flag=flag or {"high": "high", "low": "low", "abnormal": "abnormal", "normal": "normal"}.get(_said(says).lower(), ""),
                 loinc=next((c.get("code") for c in (o.get("code") or {}).get("coding") or [] if c.get("system") == "http://loinc.org"), ""))

    def value(self, o):
        """(what it says, its unit)"""
        q = o.get("valueQuantity")
        if q and q.get("value") is not None:
            return f"{q.get('comparator') or ''}{q['value']}", _unit(q.get("unit") or q.get("code"))
        if o.get("valueCodeableConcept"):
            return _said(o["valueCodeableConcept"]), ""
        for name in ("valueString", "valueInteger", "valueDateTime"):
            if o.get(name) not in (None, ""):
                return plain(str(o[name]), "text/plain"), ""
        parts = [self.value(c) for c in o.get("component") or []]
        parts = [p for p in parts if p[0]]          # blood pressure: 120/80
        return ("/".join(v for v, _ in parts), parts[0][1]) if parts else ("", "")

    def range(self, o):
        r = _first(o.get("referenceRange"))
        low, high = ((r.get(k) or {}).get("value") for k in ("low", "high"))
        if low is not None and high is not None:
            return f"{low} - {high}"
        if low is not None or high is not None:
            return f">={low}" if low is not None else f"<={high}"
        return _line(r.get("text"))[:100]

    def medicines(self):
        """Each refill is an order of its own: a medicine is shown once, as its newest order says."""
        newest = {}
        for m in self.server.search("MedicationRequest"):
            name = _line((m.get("medicationReference") or {}).get("display")) or _said(m.get("medicationCodeableConcept"))
            if not name or m.get("status") in VOID or m.get("doNotPerform"):
                continue
            here = "inpatient" in _codes(m.get("category"))         # given in the hospital, not taken at home
            now = m.get("status") == "active" and not here
            start = self.when(m, "authoredOn")
            if name.lower() not in newest or (now, start) > newest[name.lower()][:2]:
                newest[name.lower()] = (now, start, name, m)
        for now, start, name, m in newest.values():
            dose = _first(m.get("dosageInstruction"))
            self.add("medication", name, start, doctor=self.who([m.get("requester") or {}]), state="current" if now else "past", visit=_visit_of(m),
                     how=_line(dose.get("patientInstruction") or dose.get("text"))[:500])

    def allergies(self):
        for a in self.server.search("AllergyIntolerance"):
            if _codes([a.get("verificationStatus") or {}]) & {"entered-in-error", "refuted"}:
                continue
            reactions = a.get("reaction") or []
            said = [_said(m) for r in reactions for m in r.get("manifestation") or []]
            self.add("allergy", _said(a.get("code")), self.when(a, "onsetDateTime", "onsetPeriod", "recordedDate"), state=_status(a),
                     reaction=", ".join(dict.fromkeys(filter(None, said))), severity=next((r["severity"] for r in reactions if r.get("severity")), ""))

    def conditions(self):
        for c in self.server.search("Condition", category="problem-list-item"):
            if not _codes([c.get("verificationStatus") or {}]) & {"entered-in-error", "refuted"}:
                stop = self.when(c, "abatementDateTime", "abatementPeriod")
                self.add("condition", _said(c.get("code")), self.when(c, "onsetDateTime", "onsetPeriod", "recordedDate"),
                         stop=stop, state="past" if stop else _status(c))

    def vaccines(self):
        for v in self.server.search("Immunization"):
            if v.get("status") not in VOID:
                self.add("vaccine", _said(v.get("vaccineCode")), self.when(v, "occurrenceDateTime"), visit=_visit_of(v),
                         doctor=self.who([p.get("actor") or {} for p in v.get("performer") or []]))

    def procedures(self):
        for p in self.server.search("Procedure"):
            if p.get("status") not in VOID:
                self.add("procedure", _said(p.get("code")), self.when(p, "performedDateTime", "performedPeriod"), visit=_visit_of(p),
                         doctor=self.who([x.get("actor") or {} for x in p.get("performer") or []]))


def person(server):
    """(name, date of birth) of whose records these are."""
    p = server.read(f"Patient/{server.patient}")
    names = p.get("name") or []
    n = next((x for x in names if x.get("use") == "official"), _first(names))
    return _line(n.get("text") or " ".join([*(n.get("given") or []), n.get("family") or ""])), p.get("birthDate") or ""
