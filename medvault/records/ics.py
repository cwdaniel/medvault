"""A calendar file (.ics), as patient portals offer it for an appointment ("Add to calendar"): each entry becomes a visit."""
import re
from datetime import date, datetime, timezone

from . import providers
from .ccda import NotASummary


def _text(v):
    return re.sub(r"\\([,;\\])", r"\1", re.sub(r"\\[nN]", "\n", v)).strip()


def _when(v):
    """("2027-01-15", "14:30") of 20270115T143000 (the time at the clinic), 20270115T193000Z (made the time here) or 20270115."""
    m = re.match(r"(\d{4})(\d\d)(\d\d)(?:T(\d\d)(\d\d)(\d\d)?(Z)?)?", v)
    if not m:
        return "", ""
    try:
        at = datetime(*(int(x or 0) for x in m.groups()[:6]))
        if m[7]:
            at = at.replace(tzinfo=timezone.utc).astimezone()
    except (ValueError, OSError):
        return "", ""
    return at.date().isoformat(), at.strftime("%H:%M") if m[4] else ""


def _doctor(*texts):
    """"Office Visit with Ann Lee, MD": who that is."""
    for t in texts:
        for m in re.finditer(r"\b(?:with|provider:|doctor:)\s+([^\n]{3,80})", t, re.I):
            name = re.split(r"\s+(?:at|on|in)\s|[.;(|]\s*$|\s+-\s", m[1].strip())[0].strip(" .;")
            if providers.person(name):
                return name
    return ""


def read(data: bytes) -> dict:
    """The same as ccda.read gives."""
    text = re.sub(r"\r?\n[ \t]", "", data.decode("utf-8-sig", "replace"))      # long lines go on in the next one
    out = []
    for event in re.findall(r"BEGIN:VEVENT\r?\n(.*?)END:VEVENT", text, re.S):
        event = re.sub(r"BEGIN:VALARM.*?END:VALARM\r?\n?", "", event, flags=re.S)
        got = {m[1].upper(): _text(m[2]) for m in re.finditer(r"^([A-Za-z-]+)(?:;[^:\r\n]*(?:\"[^\"]*\"[^:\r\n]*)*)?:(.*?)\r?$", event, re.M)}
        day, time = _when(got.get("DTSTART", ""))
        if not day or got.get("STATUS", "").upper() == "CANCELLED":
            continue
        title, more = " ".join(got.get("SUMMARY", "").split()) or "Visit", got.get("DESCRIPTION", "")
        out.append({"kind": "visit", "title": title[:300], "date": day, "doctor": _doctor(title, more), "place": " ".join(got.get("LOCATION", "").split())[:200],
                    "body": more[:20000], "id": got.get("UID", ""), "data": {**({"time": time} if time else {}), **({"planned": True} if day >= date.today().isoformat() else {})}})
    if not out:
        raise NotASummary("no appointment in it")
    return {"records": out, "providers": {}, "title": out[0]["title"], "date": out[0]["date"], "doctor": "", "place": "", "name": "", "birth": "", "text": text[:20000], "plans": None}
