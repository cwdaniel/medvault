"""What public sources say about one provider: money from companies, research, their work for Medicare, hospitals, sanctions.

Only asked when somebody presses the button for that provider. The sources get an NPI, or a name and a place: nothing
about whose provider that is. What goes by name (grants, trials, papers) can be about a namesake, and the page says so."""
import csv
import io
import itertools
import logging
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests
import urllib3

from .. import config
from . import providers

log = logging.getLogger("medvault.records")
PAYMENTS, CARE = "https://openpaymentsdata.cms.gov/api/1", "https://data.cms.gov/provider-data/api/1"
MEDICARE = "https://data.cms.gov/data-api/v1/dataset/{}/data"
WORK, SERVICES, DRUGS, OPT_OUT = ("8889d81e-2ee7-448f-8713-f071038289b5", "92396110-2aed-4d63-a6a2-5d6207d46a29",      # always the newest year
                                  "9552739e-3d05-4c1b-8eff-ecabf391e2e5", "9887a515-7552-4693-bf58-735c77af46d7")
AT_HOSPITALS, HOSPITALS, QUALITY, CLINICIANS = "27ea-46a8", "xubh-q36u", "a174-a962", "mj5m-pzi6"
EXCLUDED = "https://oig.hhs.gov/exclusions/downloadables/UPDATED.csv"
_kept, _locks = {}, defaultdict(threading.Lock)


# ---- asking --------------------------------------------------------------------------------------

def _get(url, **params):
    r = requests.get(url, params=params, timeout=45)
    r.raise_for_status()
    return r.json()


def _rows(site, dataset, **where):
    ask = {"limit": 500}
    for i, (k, v) in enumerate(where.items()):
        ask.update({f"conditions[{i}][property]": k, f"conditions[{i}][value]": v, f"conditions[{i}][operator]": "="})
    return _get(f"{site}/datastore/query/{dataset}/0", **ask).get("results") or []


def _once(name, hours, make):
    """What is the same for every provider is fetched once in a while."""
    with _locks[name]:
        at, what = _kept.get(name, (0, None))
        if time.time() - at > hours * 3600:
            what = make()
            _kept[name] = (time.time(), what)
        return what


def _files():
    """The payment files by title. Each year brings new ones."""
    return _once("files", 24, lambda: {x["title"]: x["identifier"] for x in _get(f"{PAYMENTS}/metastore/schemas/dataset/items")})


def _years():
    return sorted(int(t[:4]) for t in _files() if re.fullmatch(r"\d{4} General Payment Data", t))


def _num(x):
    try:
        return float(str(x or 0).replace(",", ""))
    except ValueError:
        return 0.0


def _most(counted, most=8):
    return [{"name": n, "n": round(v, 2)} for n, v in counted.most_common(most) if n]


def _place(p):
    """(city, state) of "1 Main St, Springfield, OH 45501"."""
    m = re.search(r"([^,]+), ([A-Z]{2}) \d{5}$", p.get("address") or "")
    return (m[1].strip(), m[2]) if m else ("", "")


def _is(who, first, middle, last):
    return (first.lower(), last.lower()) == (who["first"].lower(), who["last"].lower()) and (
        not middle or not who["middle"] or middle[0].lower() == who["middle"][0].lower())


# ---- one for each source -------------------------------------------------------------------------

def since(p, who):
    """When they got their NPI: for a new doctor, the start of the training in a hospital."""
    found = providers._ask(number=p["npi"])
    return (found[0].get("basic") or {}).get("enumeration_date") if found else None


def _clinicians():
    """Everybody who works for Medicare, with school and year, as lines of npi|year|school|video visits|groups. It can only
    be had whole (235 MB), so what is needed of it is kept for two months."""
    path = config.DATA_DIR / "medicare-clinicians.txt"
    with _locks["clinicians"]:
        if not path.exists() or time.time() - path.stat().st_mtime > 60 * 86400:
            url = _get(f"{CARE}/metastore/schemas/dataset/items/{CLINICIANS}")["distribution"][0]["downloadURL"]
            part = path.with_suffix(".part")
            with requests.get(url, stream=True, timeout=60) as r, open(part, "w", encoding="utf-8", newline="\n") as out:
                r.raise_for_status()
                r.raw.decode_content, r.raw.auto_close = True, False
                rows = csv.reader(io.TextIOWrapper(io.BufferedReader(r.raw, 1 << 20), "utf-8", errors="replace", newline=""))
                head = next(rows)
                npi, school, year, video, group = (head.index(k) for k in ("NPI", "Med_sch", "Grd_yr", "Telehlth", "Facility Name"))
                out.write("\n")
                for number, some in itertools.groupby(rows, key=lambda x: x[npi]):
                    some = list(some)
                    groups = ";".join(list(dict.fromkeys(x[group] for x in some if x[group]))[:5])
                    out.write("|".join(x.replace("|", " ") for x in (number, some[0][year], some[0][school], some[0][video], groups)) + "\n")
            part.replace(path)
    return path


def training(p, who):
    data = _clinicians().read_bytes()
    at = data.find(f"\n{p['npi']}|".encode()) + 1
    if not at:
        return None
    _, year, school, video, groups = data[at:data.index(b"\n", at)].decode("utf-8").split("|")
    return {"year": int(year) if year.isdigit() else 0, "school": "" if school == "OTHER" else providers._caps(school), "video": video == "Y",
            "groups": [providers._caps(g) for g in groups.split(";") if g]}


def payments(p, who):
    """Companies have to report what they give doctors, down to a lunch."""
    rows = _rows(PAYMENTS, _files()["Payments grouped by covered recipient and reporting entities for all years"], covered_recipient_npi=p["npi"])
    sums = {"general": Counter(), "research": Counter()}
    for r in rows:
        sums["research" if "research" in r["payment_type"].lower() else "general"][r["amgpo_name"]] += _num(r["total_amount"])
    years = _years()
    return {"years": f"{years[0]} to {years[-1]}", **{k: {"total": round(sum(v.values()), 2), "from": _most(v)} for k, v in sums.items()}}


def last_payments(p, who):
    year = _years()[-1]
    kinds, about = Counter(), Counter()
    for r in _rows(PAYMENTS, _files()[f"{year} General Payment Data"], covered_recipient_npi=p["npi"]):
        amount = _num(r.get("total_amount_of_payment_usdollars"))
        kinds[r.get("nature_of_payment_or_transfer_of_value") or ""] += amount
        for name in {providers._caps(r.get(f"name_of_drug_or_biological_or_device_or_medical_supply_{i}")) for i in range(1, 6)}:
            about[name] += 1
    return {"year": year, "kinds": _most(kinds), "about": _most(about)} if kinds else None


def ownership(p, who):
    return [{"company": r["applicable_manufacturer_or_applicable_gpo_making_payment_name"], "value": _num(r.get("value_of_interest")), "terms": r.get("terms_of_interest") or ""}
            for r in _rows(PAYMENTS, _files()[f"{_years()[-1]} Ownership Payment Data"], physician_npi=p["npi"])][:10]


def grants(p, who):
    """From the National Institutes of Health."""
    state = _place(p)[1]
    if not state:
        return None
    r = requests.post("https://api.reporter.nih.gov/v2/projects/search", timeout=45, json={
        "criteria": {"pi_names": [{"first_name": who["first"], "last_name": who["last"]}], "org_states": [state]}, "limit": 200})
    r.raise_for_status()
    out = {}
    for x in r.json().get("results") or []:
        if not any(_is(who, i.get("first_name") or "", i.get("middle_name") or "", i.get("last_name") or "") for i in x.get("principal_investigators") or []):
            continue
        g = out.setdefault(x.get("core_project_num") or x["project_num"], {"title": x["project_title"], "agency": (x.get("agency_ic_admin") or {}).get("name") or "NIH",
                           "at": providers._caps((x.get("organization") or {}).get("org_name")), "years": [], "amount": 0, "url": x.get("project_detail_url") or ""})
        g["years"].append(x["fiscal_year"])
        g["amount"] += x.get("award_amount") or 0
    some = sorted(out.values(), key=lambda g: max(g["years"]), reverse=True)
    return [{**g, "years": " to ".join(map(str, dict.fromkeys((min(g["years"]), max(g["years"])))))} for g in some][:15]


def trials(p, who):
    d = _get("https://clinicaltrials.gov/api/v2/studies", pageSize=100, **{"filter.advanced": f"AREA[OverallOfficialName]({who['first']} AND {who['last']})"},
             fields="NCTId,BriefTitle,OverallStatus,OverallOfficial,LeadSponsorName")
    out = []
    for s in d.get("studies") or []:
        s = s["protocolSection"]
        led = [providers.person(o.get("name")) for o in (s.get("contactsLocationsModule") or {}).get("overallOfficials") or []]
        if any(o and _is(who, o["first"], o["middle"], o["last"]) for o in led):
            at = s["identificationModule"]
            out.append({"title": at["briefTitle"], "status": s["statusModule"]["overallStatus"].replace("_", " ").lower(),
                        "sponsor": ((s.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name") or "", "url": f"https://clinicaltrials.gov/study/{at['nctId']}"})
    return out[:15]


def papers(p, who):
    city = _place(p)[0]
    if not city:
        return None
    term = f"{who['last']} {who['first']}[Full Author Name] AND {city}[Affiliation]"
    n = int(_get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi", db="pubmed", retmode="json", retmax=0, term=term)["esearchresult"].get("count") or 0)
    return {"n": n, "url": "https://pubmed.ncbi.nlm.nih.gov/?" + requests.compat.urlencode({"term": term})} if n else None


def medicare(p, who):
    """What they did for people with Medicare in the newest year there is: mostly those over 65."""
    work, did, gave = (_get(MEDICARE.format(d), **{f"filter[{k}]": p["npi"]}, size=1000) for d, k in ((WORK, "Rndrng_NPI"), (SERVICES, "Rndrng_NPI"), (DRUGS, "Prscrbr_NPI")))
    does, drugs = Counter(), Counter()
    for r in did:
        does[r["HCPCS_Desc"]] += _num(r["Tot_Srvcs"])
    for r in gave:
        drugs[r["Gnrc_Name"] if r["Gnrc_Name"] == r["Brnd_Name"] else f"{r['Gnrc_Name']} ({r['Brnd_Name']})"] += _num(r["Tot_Clms"])
    return {"patients": int(_num(work[0]["Tot_Benes"])) if work else 0, "does": _most(does), "drugs": _most(drugs)} if work or drugs else None


def opted_out(p, who):
    r = _get(MEDICARE.format(OPT_OUT), **{"filter[NPI]": p["npi"]}, size=1)
    return r[0]["Optout Effective Date"] if r else None


def quality(p, who):
    scores = [_num(r["final_mips_score"]) for r in _rows(CARE, QUALITY, npi=p["npi"]) if r.get("final_mips_score")]
    return max(scores) if scores else None


def hospitals(p, who):
    at = {r["facility_affiliations_certification_number"]: r["ind_pac_id"] for r in _rows(CARE, AT_HOSPITALS, npi=p["npi"]) if r["facility_type"] == "Hospital"}
    out = []
    for number, own in list(at.items())[:6]:
        for h in _rows(CARE, HOSPITALS, facility_id=number):
            stars = str(h.get("hospital_overall_rating") or "")
            out.append({"name": providers._caps(h["facility_name"]), "stars": int(stars) if stars.isdigit() else 0,
                        "url": f"https://www.medicare.gov/care-compare/details/hospital/{number}", "own": f"https://www.medicare.gov/care-compare/details/clinician/{own}"})
    return out


def excluded(p, who):
    """The federal list of those who may not work for Medicare and the like, after fraud or patient abuse. The whole
    list is fetched, so nobody learns who was looked for."""
    def read():
        r = requests.get(EXCLUDED, timeout=60)
        r.raise_for_status()
        return {x["NPI"]: x["EXCLDATE"] for x in csv.DictReader(r.content.decode("latin-1").splitlines()) if x["NPI"].strip("0")}
    day = _once("excluded", 7 * 24, read).get(p["npi"])
    return {"since": f"{day[:4]}-{day[4:6]}-{day[6:]}" if day else ""}


SOURCES = {since: "the public list of providers", training: "Medicare (training)", payments: "Open Payments", last_payments: "Open Payments (newest year)", ownership: "Open Payments (ownership)", grants: "NIH", trials: "ClinicalTrials.gov",
           papers: "PubMed", medicare: "Medicare", opted_out: "Medicare (opt-out)", quality: "Medicare (quality)", hospitals: "Medicare (hospitals)",
           excluded: "the federal exclusion list"}


def about(p):
    """Everything there is on a provider with an NPI. silent: the sources that didn't answer."""
    who = providers.person(p.get("listed_as")) or providers.person(p["name"])

    def one(source):
        try:
            return source(p, who)
        except (OSError, urllib3.exceptions.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            log.warning("%s: %s", SOURCES[source], type(e).__name__)
            return e
    with ThreadPoolExecutor(8) as pool:
        said = dict(zip(SOURCES, pool.map(one, SOURCES)))
    return {"day": time.strftime("%Y-%m-%d"), "silent": [SOURCES[s] for s, x in said.items() if isinstance(x, Exception)],
            **{s.__name__: x for s, x in said.items() if x and not isinstance(x, Exception)}}


def text(x):
    """For the local AI."""
    def some(rows, unit=""):
        return ", ".join(f"{r['name']} {unit}{r['n']:,.0f}" for r in rows)
    out = []
    if (t := x.get("training")) and t["year"]:
        out.append(f"Graduated in {t['year']}" + (f" from {t['school']}" if t["school"] else ""))
    if x.get("since"):
        out.append(f"Has had an NPI since {x['since']} (new doctors get it when their training in a hospital begins; it has only existed since 2005)")
    for k, what in (("general", "Paid by drug and device companies"), ("research", "Research money from companies")):
        got = (x.get("payments") or {}).get(k)
        if got and got["total"]:
            out.append(f"{what}, {x['payments']['years']}: ${got['total']:,.0f} in all; most from {some(got['from'], '$')}")
    if y := x.get("last_payments"):
        out.append(f"In {y['year']} by kind: {some(y['kinds'], '$')}" + (f"; about these products (number of payments): {some(y['about'])}" if y["about"] else ""))
    out += [f"Owns part of {o['company']}" for o in x.get("ownership") or []]
    out += [f"NIH grant (by name): {g['title']}, {g['years']}, ${g['amount']:,.0f}" for g in x.get("grants") or []]
    out += [f"Led a clinical trial (by name): {t['title']} ({t['status']})" for t in x.get("trials") or []]
    if m := x.get("medicare"):
        out.append(f"Medicare, newest year: {m['patients']} patients; does most: {some(m['does'])}; prescribes most: {some(m['drugs'])}")
    out += [f"Works at {h['name']}" + (f", {h['stars']} of 5 stars from Medicare" if h["stars"] else "") for h in x.get("hospitals") or []]
    if x.get("quality"):
        out.append(f"Medicare quality score: {x['quality']:.0f} of 100")
    if e := x.get("excluded"):
        out.append(f"On the federal exclusion list since {e['since']}" if e["since"] else "Not on the federal exclusion list")
    return "\n".join(out)
