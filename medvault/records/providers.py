"""Who the doctors in somebody's records are: NPI (the number every provider in the US has), specialty, office, phone.

Their hospital says so when it is connected. For the others there is the US government's public list of providers
(NPPES), which is only asked when somebody presses the button. It gets a provider's name and the states to look in, or their NPI:
nothing about whose doctor that is."""
import json
import re
import string
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import requests

from .. import db

REGISTRY = "https://npiregistry.cms.hhs.gov/api/"
NPI = ("http://hl7.org/fhir/sid/us-npi", "urn:oid:2.16.840.1.113883.4.6", "2.16.840.1.113883.4.6")

# letters after a name, by profession: a nurse isn't the doctor of the same name
_PROFESSIONS = ("MD DO MBBS MBCHB", "NP CNP FNP ACNP AGNP ANP PNP WHNP PMHNP CNM CNS CRNA APRN ARNP RN BSN MSN DNP LPN LVN", "PA PAC", "DDS DMD",
                "DPM", "OD", "DC", "PHARMD RPH", "PT DPT OT OTR OTRL COTA PTA", "SLP CCCSLP AUD", "PSYD LPC LPCC LCSW LISW LSW MSW LMFT", "RD RDN LD")
_PROFESSION = {x: i for i, some in enumerate(_PROFESSIONS) for x in some.split()}
_LETTERS = {*_PROFESSION, *"PHD MPH MBA MA MS MSC BS BA FACP FACC FACS FACOG FAAP FAAFP CCRN BC C MHA MED EDD".split()}
_TITLES, _ENDINGS = {"dr", "mr", "mrs", "ms", "miss", "prof", "doctor"}, {"jr", "sr", "ii", "iii", "iv"}
_PARTS = {"de", "da", "del", "della", "der", "den", "di", "du", "la", "le", "van", "von", "st", "al", "el", "bin", "ibn", "ter"}
_NOT_A_PERSON = re.compile(
    r"\d|\b(hospitals?|labs?|laborator(y|ies)|clinics?|cent(er|re)s?|providers?|radiology|health|healthcare|medical|medicine|dep(artmen)?t|pharmacy|"
    r"systems?|groups?|associates|unknown|historical|interface|emergency|imaging|services?|care|staff|pathology|physicians?|external|outside|user|"
    r"default|generic|results?|unspecified|university|family|surgery|urgent|quest|labcorp)\b", re.I)


# ---- names ---------------------------------------------------------------------------------------

def _letters(text):
    words = re.sub(r"[.']", "", str(text or "")).upper().replace("/", "").replace(",", " ").split()
    return {x for w in words for x in (w.replace("-", ""), *w.split("-")) if x in _LETTERS}


def person(said):
    """{key, first, middle, last, letters} of "Dr. Ann M. Lee, MD" or "LEE, ANN M"; None if that isn't a person."""
    head, *rest = [p.strip() for p in str(said or "").replace(".", "").split(",")]
    rest = [p for p in rest if p]
    if _NOT_A_PERSON.search(said or ""):
        return None
    words = head.split()
    if len(words) == 1 and rest and not _letters(rest[0]):
        words = rest.pop(0).split() + words
    letters = _letters(" ".join(rest))
    while words and words[0].lower() in _TITLES:
        words.pop(0)
    while len(words) > 2 and (words[-1].lower() in _ENDINGS or words[-1].isupper() and not head.isupper() and _letters(words[-1])):
        letters |= _letters(words.pop())
    if len(words) < 2:
        return None
    at = len(words) - 1
    while at > 1 and words[at - 1].lower() in _PARTS:
        at -= 1
    first, middle, last = words[0], " ".join(words[1:at]), " ".join(words[at:])
    return {"key": f"{first} {last}".lower(), "first": first, "middle": middle, "last": last, "letters": letters}


def address(lines, city="", state="", postal=""):
    """In one line: "2830 Avati Dr, Columbus, OH 43207"."""
    postal = re.sub(r"^(\d{5})-?\d{4}$", r"\1", str(postal or ""))
    return ", ".join(x for x in (*(" ".join(str(x or "").split()) for x in lines), str(city or "").strip(), f"{state or ''} {postal}".strip()) if x)


# ---- kept ----------------------------------------------------------------------------------------

def _put(c, pid, key, npi, source, data):
    c.execute("INSERT INTO providers (profile_id, key, npi, source, data, updated_at) SELECT ?,?,?,?,?,? "
              "WHERE EXISTS (SELECT 1 FROM profiles WHERE id=?) ON CONFLICT (profile_id, key) DO UPDATE SET "
              "npi=excluded.npi, source=excluded.source, data=excluded.data, updated_at=excluded.updated_at",
              (pid, key, npi, source, json.dumps({k: v for k, v in data.items() if v}, ensure_ascii=False), time.time(), pid))


def keep(c, pid, said, npi="", **more):
    """What a hospital says about somebody, on the caller's connection: name, role, specialty, phone, fax, address,
    place. Its NPI beats one found by name; one that a person has picked stays."""
    who = person(said)
    if not who:
        return
    old = c.execute("SELECT npi, source, data FROM providers WHERE profile_id=? AND key=?", (pid, who["key"])).fetchone()
    has, source, data = (old["npi"], old["source"], json.loads(old["data"])) if old else ("", "", {})
    if source != "picked":
        if npi and npi != has:
            has, data = npi, {k: v for k, v in data.items() if k == "role"}
        source = "hospital" if npi or not has else source
    _put(c, pid, who["key"], has, source, {**data, "name": said, **{k: v for k, v in more.items() if v}})


def settled(pid):
    """The keys of those a hospital needn't be asked about again."""
    return {r["key"] for r in db.rows("SELECT key FROM providers WHERE profile_id=? AND source IN ('hospital', 'picked')", (pid,))}


def note(pid, p, public):
    """Keep what is public about them (public.py), unless the NPI has changed in the meantime."""
    db.execute("UPDATE providers SET data=json_set(data, '$.public', json(?)) WHERE profile_id=? AND key=? AND npi=?",
               (json.dumps(public, ensure_ascii=False), pid, p["key"], p["npi"]))


def _names(r):
    """The doctor of a record, and who else was there."""
    return [r["doctor"], *json.loads(r["others"] or "[]")]


def keep_pages(pid, p, found, drop=""):
    """Keep what the pages on hospitals' websites say (pages.py). An NPI in them is one found by name."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute("SELECT npi, source, data FROM providers WHERE profile_id=? AND key=?", (pid, p["key"])).fetchone()
        npi, source, data = (old["npi"], old["source"], json.loads(old["data"])) if old else ("", "", {"name": p["name"]})
        theirs = next((f["npi"] for f in found if f.get("npi")), "")
        if theirs and not npi:
            npi, source = theirs, "name"
            data.pop("choose", None)
        data["pages"] = [f for f in {f["url"]: f for f in [*(data.get("pages") or []), *found]}.values() if f["url"] != drop]
        _put(c, pid, p["key"], npi, source, data)
    return npi


def tidy(c, pid):
    """After records were deleted: forget those who aren't in any that are left."""
    left = {(person(n) or {}).get("key") for r in c.execute("SELECT DISTINCT doctor, json_extract(data, '$.with') AS others FROM records WHERE profile_id=?", (pid,))
            for n in _names(r)}
    for r in c.execute("SELECT id, key FROM providers WHERE profile_id=?", (pid,)).fetchall():
        if r["key"] not in left:
            c.execute("DELETE FROM providers WHERE id=?", (r["id"],))


def listed(pid):
    """Everybody in this person's records and on their care team: the care team first, then who was seen last. ids: the records they are in."""
    out, today = {}, date.today().isoformat()
    for r in db.rows("SELECT id, doctor, place, kind, date, json_extract(data, '$.with') AS others FROM records WHERE profile_id=? AND doctor<>'' "
                     "ORDER BY date DESC, id DESC", (pid,)):
        for name in _names(r):
            who = person(name)
            if not who:
                continue
            p = out.setdefault(who["key"], {"key": who["key"], "name": name, "places": [], "records": 0, "visits": 0, "last": "", "ids": [], "names": []})
            if name not in p["names"]:
                p["names"].append(name)
            if r["date"] > today:
                p["next"] = r["date"]       # the last one that gets here is the soonest
            else:
                p["last"] = p["last"] or r["date"]
            if r["id"] in p["ids"][-1:]:
                continue
            p["ids"].append(r["id"])
            p["records"] += 1
            p["visits"] += r["kind"] == "visit" and r["date"] <= today
            if (len(who["letters"]), len(name)) > (len(person(p["name"])["letters"]), len(p["name"])):
                p["name"] = name
            if r["place"] and r["place"] not in p["places"]:
                p["places"].append(r["place"])
    for r in db.rows("SELECT key, npi, source, data FROM providers WHERE profile_id=?", (pid,)):
        data = json.loads(r["data"])
        name, place = data.pop("name", ""), data.pop("place", "")
        if r["key"] not in out and data.get("role"):
            out[r["key"]] = {"key": r["key"], "name": name, "places": [place] if place else [], "records": 0, "visits": 0, "last": "", "ids": [], "names": [name]}
        if r["key"] in out:
            out[r["key"]].update(data, npi=r["npi"], source=r["source"])
    some = sorted(out.values(), key=lambda p: p["last"], reverse=True)
    return sorted(some, key=lambda p: not p.get("role"))


def line(p):
    """For the local AI."""
    return "; ".join(filter(None, (p["name"], p.get("role"), p.get("specialty"), p.get("phone") and f"phone {p['phone']}", p.get("address"),
                                   p["last"] and f"last in the records {p['last']}", ", ".join(p["places"][:2]))))


def lines(pid, most=12):
    return [line(p) for p in listed(pid)[:most]]


# ---- the public list -----------------------------------------------------------------------------

def _caps(text):
    return string.capwords(str(text or ""))


def _entry(x):
    b, at = x.get("basic") or {}, next((a for a in x.get("addresses") or [] if a.get("address_purpose") == "LOCATION"), {})
    what = next((t for t in x.get("taxonomies") or [] if t.get("primary")), {})

    def where(a):
        return address([_caps(a.get("address_1")), _caps(a.get("address_2"))], _caps(a.get("city")), a.get("state"), a.get("postal_code"))
    name = " ".join(_caps(b.get(k)) for k in ("first_name", "middle_name", "last_name") if b.get(k))
    return {"npi": str(x["number"]), "listed_as": ", ".join(filter(None, (name, str(b.get("credential") or "").replace(".", "")))),
            "specialty": what.get("desc") or "", "license": " ".join(filter(None, (what.get("state"), what.get("license")))),
            "since": b.get("enumeration_date") or "", "phone": at.get("telephone_number") or "", "fax": at.get("fax_number") or "", "address": where(at),
            "offices": list(dict.fromkeys(filter(None, map(where, x.get("practiceLocations") or []))))[:5]}


def _ask(**what):
    r = requests.get(REGISTRY, params={"version": "2.1", "enumeration_type": "NPI-1", "limit": 200, **what}, timeout=20)
    r.raise_for_status()
    return [x for x in r.json().get("results") or [] if (x.get("basic") or {}).get("status", "A") == "A"]


def same_job(a, b):
    """Two people(); True as well if one of them doesn't say."""
    one, other = ({_PROFESSION[x] for x in who["letters"] if x in _PROFESSION} for who in (a, b))
    return not one or not other or bool(one & other)


def _same(who, found):
    """Those who can be `who`: no other middle initial, no other profession."""
    out = []
    for x in found:
        middle = str(x["basic"].get("middle_name") or "")
        if who["middle"] and middle and who["middle"][0].lower() != middle[0].lower():
            continue
        if not same_job(who, {"letters": _letters(x["basic"].get("credential"))}):
            continue
        out.append(x)
    return out


def _find(p, states):
    """(their entry, or None; those it could be). All the states together: one alone can have a namesake."""
    if p.get("npi"):
        found = _ask(number=p["npi"])
        return (_entry(found[0]) if found else None), []
    who = person(p["name"])

    def ask(alias):         # somebody who works in several states is in the answer for each of them
        every = {x["number"]: x for s in states for x in _ask(first_name=who["first"], last_name=who["last"], state=s, use_first_name_alias=alias)}
        return _same(who, every.values())
    found = ask("false")
    if len(found) == 1:
        return _entry(found[0]), []
    return None, [_entry(x) for x in found or ask("true")]       # Bill for William


def _area(x):
    """The first three digits of the office's ZIP code: a town and what is around it."""
    m = re.search(r"\b(\d{3})\d\d$", x.get("address") or "")
    return m[1] if m else ""


def look_up(pid, states, key="", name=""):
    """Ask about everybody whose details are missing, or about one (key), by another name if that is given. How many
    were {found, choose, missing, failed}."""
    all_ = listed(pid)
    if key:         # a match by name isn't kept to: this is how it is put right
        todo = [p if p.get("source") == "hospital" and p.get("npi") else {**p, "npi": ""} for p in all_ if p["key"] == key]
    else:
        todo = [p for p in all_ if not p.get("specialty") and not p.get("choose") and (p.get("npi") or states)]

    def one(p):
        try:
            return _find({**p, "name": name or p["name"]}, states)
        except (requests.RequestException, ValueError):
            return None
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(one, todo))
    done = {"found": 0, "choose": 0, "missing": 0, "failed": 0}
    near = Counter(filter(None, map(_area, [*all_, *(a[0] for a in answers if a and a[0])])))
    with db.conn() as c:
        for p, answer in zip(todo, answers):
            entry, choose = answer or (None, [])
            choose = sorted(choose, key=lambda x: -near[_area(x)])[:20]     # where the other providers are comes first
            done["failed" if answer is None else "found" if entry else "choose" if choose else "missing"] += 1
            if entry or choose:
                _fill(c, pid, p, entry, p.get("source") if p.get("npi") else "name" if entry else "", choose)
    return done


def _fill(c, pid, p, entry, source, choose=()):
    own = {k: p.get(k) for k in ("role", "phone", "fax", "address", "specialty") if p.get("source") == "hospital" or k == "role"}
    npi = (entry or {}).get("npi") or ""
    pages = [f for f in p.get("pages") or [] if f["by"] == "link" or p.get("npi") in (None, "", npi) and (not npi or f.get("npi") in (None, "", npi))]
    data = {**(entry or {}), **{k: v for k, v in own.items() if v}, "name": p["name"], "place": next(iter(p["places"]), ""), "choose": list(choose), "pages": pages}
    _put(c, pid, p["key"], data.pop("npi", ""), source, data)


def pick(pid, key, npi):
    """Somebody says who it is; npi "": none of those. False if there is no such provider, or nobody with that NPI."""
    p = next((p for p in listed(pid) if p["key"] == key), None)
    if not p:
        return False
    entry = next((x for x in p.get("choose") or [] if x["npi"] == npi), None)
    if npi and not entry:
        found = _ask(number=npi)
        if not found:
            return False
        entry = _entry(found[0])
    with db.conn() as c:
        _fill(c, pid, {**p, "source": ""}, entry, "picked" if entry else "")
    return True
