"""A provider's own pages on the websites of hospitals: photo, offices, e-mail, training, certifications, languages, reviews.

Hospitals publish the addresses of these pages for search engines (sitemaps), so they are found by NPI where the address has
it, and by name otherwise. Or somebody pastes the address of one. Only asked when somebody presses a button; a site's
robots.txt is kept to. To add a hospital, add its list to SITES."""
import base64
import html
import io
import ipaddress
import json
import logging
import re
import socket
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from PIL import Image, ImageOps

from . import providers
from .public import _once

log = logging.getLogger("medvault.records")
# the hospital, its list of pages, and what the address of a provider's page looks like
SITES = (("UC Health", "https://my.uchealth.com/myuchealth/sitemap?sitemapIndex=0&featureId=1", r"/providers/(?P<name>\w+)/(?P<npi>\d{10})$"),
         ("The Christ Hospital", "https://www.thechristhospital.com/sitemap.xml", r"/providers/(?P<name>[\w-]+)-[0-9a-f]{8}/$"))
ST_ELIZABETH = "https://www.stelizabeth.com/find-a-doctor/results"       # has a search in place of a list
LISTS = ("titles", "specialties", "education", "certifications", "languages", "interests", "awards", "offices", "phones", "emails")
_HEADINGS = (("certifications", "certif|licens"), ("education", "educat|degree|medical school|training|residenc|fellowship|internship"), ("languages", "^languages?\\b(?!.*(assist|avail))"),
             ("interests", "interest|expertise|focus"), ("specialties", "^specialit|^specialt"), ("awards", "award|honor"), ("offices", "^contact info"), ("phones", "^(office|phone)$"))
_MORE = re.compile(r"\bcv\b|curriculum vitae|(research|academic|faculty|full|complete) (profile|page|bio)|research, education", re.I)
_PHONE = re.compile(r"\(?\b\d{3}\)?[ .-]\d{3}[.-]\d{4}\b")
_ENDS = "(?:md|do|mbbs|phd|mph|np|cnp|fnp|aprn|pac?|c|cnm|crna|rn|dpm|od|psyd|pt|dpt|jr|sr|ii|iii|iv)*"
_last, _turn, _running = {}, defaultdict(threading.Lock), {}


# ---- fetching ------------------------------------------------------------------------------------

def _rules(host):
    def read():
        rules, r = RobotFileParser(), requests.get(f"https://{host}/robots.txt", timeout=20)
        rules.parse(r.text.splitlines() if r.status_code == 200 and "<html" not in r.text[:500].lower() else [])
        return rules
    return _once(f"robots {host}", 24, read)


def _fetch(url, patient=False, **form):
    """patient: one of many, so as slowly as the site asks for."""
    at = urlsplit(url)
    try:
        there = at.scheme == "https" and all(ipaddress.ip_address(a[4][0]).is_global for a in socket.getaddrinfo(at.hostname, 443))
    except (OSError, ValueError):
        there = False
    if not there:
        raise ValueError("That isn't the address of a page on the web. It has to start with https://")
    rules = _rules(at.hostname)
    if not rules.can_fetch("*", url):
        raise ValueError(f"{at.hostname} asks programs not to read that page")
    if patient:
        with _turn[at.hostname]:
            time.sleep(max(0, _last.get(at.hostname, 0) + float(rules.crawl_delay("*") or 2) - time.time()))
            _last[at.hostname] = time.time()
    r = requests.post(url, data=form, timeout=30) if form else requests.get(url, timeout=30)
    r.raise_for_status()
    return r


def _photo(url):
    """Small enough to be kept with the rest."""
    try:
        with Image.open(io.BytesIO(_fetch(url).content)) as im:
            out = io.BytesIO()
            ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), (240, 240), centering=(0.5, 0.2)).save(out, "JPEG", quality=82)
        return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()
    except (requests.RequestException, OSError, ValueError) as e:
        log.warning("photo: %s", type(e).__name__)
        return ""


# ---- reading a page ------------------------------------------------------------------------------

def _norm(text):
    return re.sub(r"[^a-z]", "", str(text or "").lower())


def _tidy(text):
    text = " ".join(html.unescape(str(text or "")).split())
    text = re.sub(r"\bAm Osteo Bd\b", "American Osteopathic Board", re.sub(r"\bAm Bd\b", "American Board", text))
    return re.sub(r"\b(\d\d)-(\d\d)-(\d{4})\b", r"\3-\1-\2", text).replace(" )", ")")


class _Page(HTMLParser):
    """What a page has for programs (ld+json), its pictures and links, and its text by heading."""
    HEAD, SKIP = {"h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "dt", "th"}, {"style", "nav", "footer", "noscript", "select"}
    BREAK = {"p", "li", "br", "div", "tr", "dd", "td", "ul", "article", "section", "header"}

    def __init__(self, text):
        super().__init__()
        self.ld, self.images, self.links, self.sections, self.title = [], [], [], [("", [])], ""
        self._text, self._skip, self._script, self._link, self._head = [], 0, None, None, False
        self.feed(text)
        self._line()

    def _line(self):
        text, self._text = _tidy("".join(self._text)), []
        if text:
            self.sections[-1][1].append(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self._script = [] if "ld+json" in (a.get("type") or "") else None
        elif tag in self.SKIP:
            self._skip += 1
        elif tag in self.HEAD or tag in self.BREAK:
            self._line()
            self._head = tag == "div" and "header" in (a.get("class") or "").split()
        elif tag == "meta" and a.get("property") == "og:title":
            self.title = (a.get("content") or "").split("|")[0]
        elif tag == "img" or tag == "meta" and a.get("property") == "og:image":
            self.images.append((a.get("src") or a.get("content") or "", a.get("alt") or ""))
        elif tag == "a":
            self._link = [a.get("href") or "", ""]
            self.links.append(self._link)

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            try:
                self.ld.append(json.loads("".join(self._script)))
            except ValueError:
                pass
            self._script = None
        elif tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self.HEAD or self._head and tag == "div":
            self._head = False
            text = _tidy("".join(self._text))
            if text and len(text) <= 50:
                self.sections.append((text, []))
                self._text = []
            self._line()
        elif tag in self.BREAK:
            self._line()
        elif tag == "a":
            self._link = None

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
        elif not self._skip and self.cdata_elem is None:
            self._text.append(data)
            if self._link:
                self._link[1] += data


def _every(x):
    """All the objects in some JSON."""
    if isinstance(x, dict):
        yield x
    for v in x.values() if isinstance(x, dict) else x if isinstance(x, list) else ():
        yield from _every(v)


def _all(x):
    return x if isinstance(x, list) else [x] if x else []


def _words(x):
    """Something that is a text, or has a name, or is made of texts."""
    if isinstance(x, dict):
        return x.get("name") or x.get("title") or ", ".join(str(v) for k, v in x.items() if isinstance(v, (str, int)) and v and k.lower() not in ("id", "@type", "@id"))
    return str(x or "")


def _finder(text):
    """The entry in Epic's own "find a provider" page, which many hospitals use."""
    at = i = text.find('"bioId"')
    for _ in range(40 if at > 0 else 0):
        i = text.rfind("{", 0, i)
        if i < 0:
            break
        try:
            x, end = json.JSONDecoder().raw_decode(text, i)
        except ValueError:
            continue
        if end > at:
            return x
    return {}


def facts(url, text, last=""):
    """What a page says about the provider with this last name."""
    page, e, last = _Page(text), _finder(text), _norm(last)
    x = next((x for some in page.ld for x in _every(some) if {"Physician", "Person", "IndividualPhysician"} & set(_all(x.get("@type")))), {})
    f = {k: [] for k in LISTS} | {"url": url, "name": e.get("name") or x.get("name") or "", "about": "", "reviews": [], "rating": {}}
    f["specialties"] = [_words(s).rsplit("/", 1)[-1] for s in _all(e.get("specialties") or x.get("medicalSpecialty"))]
    f["languages"] = [_words(s) for s in _all(e.get("languages") or x.get("knowsLanguage"))]
    f["interests"] = [_words(s) for s in _all(e.get("clinicalInterests"))]
    f["education"] = [_words(s) for s in _all(e.get("educationEntries") or x.get("alumniOf"))]
    f["certifications"] = [_words(s) for k in ("boardCertifications", "licenses") for s in _all(e.get(k))] or [
        _words(q) for o in _all(x.get("hasOccupation")) if isinstance(o, dict) for q in _all(o.get("qualifications"))]
    f["offices"] = [": ".join(filter(None, (o.get("name"), ", ".join(map(str, _all(o.get("address"))))))) for o in _all(e.get("locations")) if isinstance(o, dict)] or [
        providers.address([a.get("streetAddress")], a.get("addressLocality"), a.get("addressRegion"), a.get("postalCode")) for a in _all(x.get("address")) if isinstance(a, dict)]
    f["phones"] = [o.get("phoneNumber") for o in _all(e.get("allSchedulingOptions")) if isinstance(o, dict)] or _all(x.get("telephone"))
    about = _Page(e.get("aboutMe") or x.get("description") or "")
    f["about"] = "\n".join(line for _, lines in about.sections for line in lines if not _MORE.search(line))[:3000]
    rating = e.get("rating") or {}
    given = x.get("aggregateRating") or {}
    value, of, n = (rating.get(k) or given.get(j) for k, j in (("ratingValue", "ratingValue"), ("ratingMaxValue", "bestRating"), ("ratingCount", "ratingCount")))
    if value:
        f["rating"] = {"value": round(float(value), 1), "of": int(float(of or 5)), "n": int(float(n or 0))}
    f["reviews"] = [{"date": r.get("date") or "", "value": round(float(r.get("ratingValue") or 0), 1), "text": _tidy(" ".join(map(str, _all(r.get("comment")))))}
                    for r in _all(e.get("reviews")) if isinstance(r, dict) and r.get("comment")][:100]
    for heading, lines in page.sections:
        if re.search(r"\b(professor|instructor|director|chief|chair|fellow|resident)\b", heading, re.I):
            f["titles"].append(heading)
        field = next((k for k, words in _HEADINGS if re.search(words, heading, re.I)), None)
        if field and (not f[field] or field in ("offices", "phones")):
            some = [s for s in lines if len(s) <= 300 and not re.search(r"^(show|view|read|see|this list) |call the office|@", s, re.I)][:25]
            f[field] += [m for s in some for m in _PHONE.findall(s)] if field == "phones" else [s for s in some if not _PHONE.search(s)]
        if re.search("^(location|contact info)", heading, re.I):
            for i, s in enumerate(lines):
                f["phones"] += _PHONE.findall(s)
                if re.search(r", [A-Z]{2},? \d{5}", s):          # the street before it, and before that whose it is
                    at = i if re.match(r"\d", s) else i - 1
                    f["offices"].append((f"{lines[at - 1]}: " if at > 0 else "") + ", ".join(lines[max(at, 0):i + 1]))
    f["education"] = re.sub(r"\n(?=\()", " ", "\n".join(f["education"])).split("\n")          # a town in brackets belongs to the line before
    said = " ".join(line for _, lines in page.sections for line in lines)
    if not f["rating"] and (m := re.search(r"\b(\d(?:\.\d)?) out of 5\b(?:(?!out of 5).){0,80}?([\d,]+) ratings", said)):
        f["rating"] = {"value": float(m[1]), "of": 5, "n": int(m[2].replace(",", ""))}
    f["emails"] = [m for h, _ in page.links if h.lower().startswith("mailto:") for m in [html.unescape(h)[7:].split("?")[0]]
                   if last and (last[:5] in _norm(m.split("@")[0]) or _norm(m.split("@")[0]) in last)]
    f["languages"] = [s for s in f["languages"] if len(s) <= 40 and "|" not in s]
    for k in LISTS:
        f[k] = [s for s in dict.fromkeys(_tidy(s) for s in f[k]) if s]
    image = next((i.get("url") if isinstance(i, dict) else i for i in _all(e.get("photoUrl") or x.get("image"))), "") or next(
        (src for src, alt in page.images if last and last in _norm(src + alt) and re.search(r"\.(jpe?g|png|webp)|photo", src, re.I)), "")
    f["image"] = urljoin(url, image) if image else ""
    f["name"] = next((n for n in (f["name"], page.title, *(alt for _, alt in page.images)) if last and _norm((providers.person(n) or {}).get("last")) == last), "")
    npi = re.search(r"/(\d{10})(?:\D|$)", urlsplit(url).path) or re.search(r"_(\d{10})\.", f["image"])
    f["npi"] = npi[1] if npi else str(e.get("npi") or "")
    f["more"] = [urljoin(url, h) for h, said in [*about.links, *page.links] if _MORE.search(said) and urljoin(url, h).startswith("https://")]
    return f


# ---- finding them --------------------------------------------------------------------------------

def _pages_of(site):
    """[(address, name in it, NPI in it)] of a hospital's list."""
    _, sitemap, looks = site

    def read():
        found = (re.search(looks, u) for u in (html.unescape(u.strip()) for u in re.findall(r"<loc>([^<]+)", _fetch(sitemap).text)))
        return [(m.string, _norm(m["name"]), m.groupdict().get("npi") or "") for m in found if m]
    return _once(sitemap, 7 * 24, read)


def _called(who):
    """What their name looks like in an address."""
    return re.compile(f"{_norm(who['first'])}[a-z]{{0,12}}{_norm(who['last'])}{_ENDS}")


def _listed(p, who):
    """[(address, hospital)] of the pages that can be theirs."""
    name, out = _called(who), []
    for site in SITES:
        try:
            some = _pages_of(site)
        except (requests.RequestException, ValueError) as e:
            log.warning("%s: %s", site[0], type(e).__name__)
            continue
        out += [(u, site[0]) for u, n, npi in some if (npi == p["npi"] if npi and p.get("npi") else name.fullmatch(n))][:4]
    return out


def _searched(who, patient):
    """St. Elizabeth's."""
    said = _fetch(ST_ELIZABETH, patient, searched="1", query=f"{who['first']} {who['last']}", ste_providers="on").text
    return [(f"https://www.stelizabeth.com/providers/bio/{u}", "St. Elizabeth Healthcare") for u in dict.fromkeys(re.findall(r"/providers/bio/([\w-]+)", said)) if _called(who).fullmatch(_norm(u))][:3]


def _theirs(p, who, f):
    if p.get("npi") and f["npi"]:
        return p["npi"] == f["npi"]
    named = providers.person(f["name"])
    return bool(named) and named["key"] == who["key"] and providers.same_job(who, named) and not (
        who["middle"] and named["middle"] and who["middle"][0].lower() != named["middle"][0].lower())


def _read(url, who, site, by, patient=False):
    r = _fetch(url, patient)
    f = facts(r.url if "?" not in url else url, r.text, who["last"])
    return {**f, "site": site or urlsplit(url).hostname.removeprefix("www."), "by": by, "day": time.strftime("%Y-%m-%d")}, _norm(who["last"]) in _norm(r.text)


def find(p, url="", patient=False):
    """Read the pages of one provider, or the one at url, and what they link to. patient: only the hospitals' own."""
    who, found, hosts = providers.person(p["name"]), [], defaultdict(list)
    if url:
        page, has = _read(url, who, "", "link")
        if not has:
            raise ValueError(f"{who['last']} isn't mentioned on that page")
        found.append(page)
    else:
        some = _listed(p, who)
        if not patient or "elizabeth" in " ".join(p["places"]).lower():
            try:
                some += _searched(who, patient)
            except (requests.RequestException, ValueError) as e:
                log.warning("St. Elizabeth: %s", type(e).__name__)
        for u, site in some:
            try:
                page, _ = _read(u, who, site, "name", patient)
            except (requests.RequestException, ValueError) as e:
                log.warning("%s: %s", site, type(e).__name__)
                continue
            if _theirs(p, who, page):
                hosts[site].append({**page, "by": "npi" if p.get("npi") and page["npi"] == p["npi"] else "name"})
        found = [pages[0] for pages in hosts.values() if len(pages) == 1]        # two of one name at one hospital: nobody knows which
    seen = {f["url"] for f in found}
    for f in found if not patient else ():          # grows while it is gone through: a page can link to the next
        for u in f["more"][:2]:
            if u in seen or len(found) >= 6:
                continue
            seen.add(u)
            try:
                page, has = _read(u, who, "", f["by"])
            except (requests.RequestException, ValueError) as e:
                log.warning("%s: %s", urlsplit(u).hostname, type(e).__name__)
                continue
            if has:
                found.append(page)
    pictures = {i: _photo(i) for i in dict.fromkeys(f["image"] for f in found if f["image"])}
    return [{k: v for k, v in {**f, "photo": pictures.get(f["image"], "")}.items() if v and k not in ("more", "image")} for f in found]


def everybody(pid):
    """Get the pages of all who have none yet, in the background: the hospitals ask programs to be slow."""
    if pid in _running:
        return
    _running[pid] = at = {"done": 0, "of": 0}

    def work():
        try:
            some = [p for p in providers.listed(pid) if not p.get("pages")]
            some = [p for p in some if _listed(p, providers.person(p["name"])) or "elizabeth" in " ".join(p["places"]).lower()]
            at["of"] = len(some)

            def one(p):
                try:
                    if pages := find(p, patient=True):
                        providers.keep_pages(pid, p, pages)
                except Exception:
                    log.exception("pages")
                at["done"] += 1
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(one, some))
        finally:
            _running.pop(pid, None)
    threading.Thread(target=work, daemon=True, name="provider-pages").start()


def progress(pid):
    return _running.get(pid)


# ---- together ------------------------------------------------------------------------------------

def combined(pages):
    """What all the pages say, once."""
    out = {k: [] for k in LISTS}
    for k in LISTS:
        some = list({_norm(s) if k != "phones" else re.sub(r"\D", "", s): s for f in pages for s in f.get(k) or []}.items())
        some = [f"{key[:3]}-{key[3:6]}-{key[6:]}" if k == "phones" and len(key) == 10 else s for key, s in some]
        if k in ("education", "certifications", "offices"):         # the school alone, when it is there with the year too
            words = {s: set(re.findall(r"\w+", s.lower())) for s in some}
            some = [s for s in some if not any(words[s] < words[o] for o in some)]
        out[k] = some
    out["education"].sort(key=lambda s: "bachelor" in s.lower())
    return {k: v for k, v in {
        **out, "photo": next((f["photo"] for f in pages if f.get("photo")), ""), "about": list(dict.fromkeys(f["about"] for f in pages if f.get("about"))),
        "ratings": [{"site": f["site"], **f["rating"]} for f in pages if f.get("rating")],
        "reviews": sorted(({"site": f["site"], **r} for f in pages for r in f.get("reviews") or []), key=lambda r: r["date"], reverse=True),
        "sources": [{k: f.get(k, "") for k in ("site", "url", "by", "day")} for f in pages]}.items() if v}


def text(pages):
    """For the local AI."""
    x = combined(pages)
    out = [f"{k.capitalize()}: {'; '.join(x[k])}" for k in LISTS if x.get(k)] + x.get("about", [])
    out += [f"Patients' rating at {r['site']}: {r['value']} of {r['of']} from {r['n']}" for r in x.get("ratings", [])]
    return "\n".join([*out, *(f"A patient's review, {r['date']}: {r['text'][:300]}" for r in x.get("reviews", [])[:8])])
