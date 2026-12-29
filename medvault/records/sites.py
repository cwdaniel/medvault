"""The websites of hospitals that somebody has typed in, and where a provider's page is on each.

Any hospital's address will do. Most sites publish the addresses of all their pages for search engines: robots.txt says where, or it is
/sitemap.xml. The pages of doctors are told by what the folder is called (/providers/, /find-a-doctor/, /staff/), and have the name in them
and often the NPI. A site without that list may have a search on its "find a doctor" page, or somebody pastes the address of what a search
for Smith brought up. pages.py reads the pages themselves."""
import html
import json
import logging
import re
import time
import zlib
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlsplit

import requests

from .. import db
from . import providers
from .public import _once

log = logging.getLogger("medvault.records")
ENOUGH, WAIT = 25, 45          # so many people's pages make a list; for how many seconds the lists of a new site are read
_WORK = r"provider|doctor|physician|clinician|specialist|staff|people|faculty|profile|team"
# /providers/ann-lee-md/, /doctors/1000000004/ann-lee, /bio/l/ann-lee, /staff/123-ann-lee, /providers/AnnLeeMD/1000000004
_DIR = rf"(?:(?:find|our|search|choose|meet|the|an?|all|medical|clinical|health|care|hospital)-)*(?:{_WORK})s?(?:-(?:and|(?:{_WORK}|director[yi]e?|finder|detail|bio|result|list)s?))*|bios?"
_PAGE = re.compile(rf"/(?:{_DIR})/(?:(?:\d+|[a-z])/)*(?P<slug>[^/]*?[a-z][^/]*?)(?:\.[a-z]{{3,5}})?(?:/\d+)?/?$", re.I)
_FIND = re.compile(r"(find|our|search|choose)[ /-]+(an? )?-?(a-)?(doctor|provider|physician|specialist)|//(find)?(doctors?|providers?|physicians?)\.|/(doctors|providers|physicians)/?$", re.I)
_ENDS = ("(?:md|do|mbbs|mbch?b|phd|mph|mba|ms|msc|ma|np|cnp|fnp|c|bc|acnp|agnp|crnp|whnp|pmhnp|cnm|cns|crna|aprn|arnp|rn|bsn|msn|dnp|pac?|dds|dmd|dpm|od|dc|psyd|"
         "pt|dpt|ot|otr|aud|slp|lcsw|lisw|lpcc?|rd|ld|facs?|facc|facp|faap|facog|jr|sr|ii|iii|iv)*")


def norm(text):
    return re.sub(r"[^a-z]", "", str(text or "").lower())


def called(who):
    """What their name looks like in an address."""
    first, last = norm(who["first"]), norm(who["last"])
    return re.compile(f"(?:dr|doctor)?(?:{first}[a-z]{{0,12}}{last}|{last}{first}[a-z]{{0,12}}?){_ENDS}")


def is_npi(n):
    """Its last digit is worked out from the others, so another kind of number mostly isn't one."""
    n = str(n or "")
    if not re.fullmatch(r"[12]\d{9}", n):
        return False
    return (24 + sum(sum(divmod(int(d) * (2 - i % 2), 10)) for i, d in enumerate(reversed(n), 1) if i > 1) + int(n[-1])) % 10 == 0


# ---- its list ------------------------------------------------------------------------------------

def _fetch(url, *a, **k):
    from . import pages          # which uses this module too
    return pages._fetch(url, *a, **k)


def _addresses(url):
    """(the addresses in a sitemap, whether those are sitemaps too)"""
    r = _fetch(url)
    text = zlib.decompressobj(31).decompress(r.content, 80_000_000).decode("utf-8", "replace") if r.content[:2] == b"\x1f\x8b" else r.text
    return [html.unescape(u) for u in re.findall(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", text)], "<sitemapindex" in text[:5000]


def _doctors(urls):
    """[(address, name in it, NPI in it)] of those that are somebody's page. Of the same page in several languages, one."""
    out = {}
    for u in urls:
        at = urlsplit(u)
        m = _PAGE.search(at.path)
        if not m or re.search(r"/(media|news|newsroom|press|blogs?|stories|contact|leadership|board)[/-]", at.path, re.I):
            continue
        slug = re.sub(r"[-_](?=\w*\d)\w{6,}$", "", m["slug"])
        words = re.sub(r"(?<=[a-z])(?=[A-Z])|[\W\d_]+", " ", slug).split()
        if len(words) < 2 or providers._NOT_A_PERSON.search(" ".join(words)):
            continue
        tongue = re.match(r"([a-z]{2})\.", at.hostname) or re.match(r"/([a-z]{2})(?:-[a-z]{2})?/", at.path)
        key = re.sub(r"^(www|[a-z]{2})\.", "", at.hostname), re.sub(r"^/[a-z]{2}(-[a-z]{2})?(?=/)", "", at.path)
        other = bool(tongue) and tongue[1] != "en"
        if key not in out or other < out[key][3]:
            out[key] = u, norm(slug), next(iter(re.findall(r"(?<!\d)[12]\d{9}(?!\d)", at.path)), ""), other
    numbers = [n for _, _, n, _ in out.values() if n]
    real = sum(map(is_npi, numbers)) > 0.9 * len(numbers)          # else they are numbers of the site's own
    return [(u, n, npi if real else "") for u, n, npi, _ in out.values()]


def _crawl(starts, until):
    """(the sitemaps that have doctors in them, those)"""
    todo, seen, good, found = list(dict.fromkeys(starts)), set(), [], []
    while todo and len(seen) < 60 and time.time() < until:
        todo.sort(key=lambda u: not re.search(_WORK, u, re.I))
        if len(found) >= ENOUGH and not re.search(_WORK, todo[0], re.I) and any(re.search(_WORK, g, re.I) for g in good):
            break           # the lists that are called after doctors had them
        url = todo.pop(0)
        seen.add(url)
        try:
            urls, more = _addresses(url)
        except (requests.RequestException, ValueError, zlib.error) as e:
            log.info("%s: %s", urlsplit(url).hostname, type(e).__name__)
            continue
        if more:
            todo += [u for u in urls if u not in seen and u not in todo]
        elif some := _doctors(urls):
            good.append(url)
            found += [u for u, _, _ in some]
    return good, found


def _maps(host):
    from . import pages
    return pages._rules(host).site_maps() or [f"https://{host}/sitemap.xml"]


def people(site):
    """Everybody on its list, read again once a week."""
    lists, closed = site["how"].get("lists") or [], site["how"].get("closed") or []

    def read():
        urls = []
        for u in lists:
            try:
                urls += _addresses(u)[0]
            except (requests.RequestException, ValueError, zlib.error) as e:
                log.warning("%s: %s", site["name"], type(e).__name__)
        if lists and not urls:
            raise ValueError(f"The list of {site['name']} can't be read right now")
        return _doctors(u for u in urls if urlsplit(u).hostname not in closed)
    return _once(f"site {' '.join(lists)}", 7 * 24, read) if lists else []


# ---- its search ----------------------------------------------------------------------------------

class _Forms(HTMLParser):
    """The forms of a page: {url, post, box: the field for a name, fields: what else is sent, ticks: what can be ticked}."""

    def __init__(self, url, text):
        super().__init__()
        self.url, self.all, self._in = url, [], None
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self._in = {"url": urljoin(self.url, a.get("action") or self.url), "post": a.get("method", "").lower() == "post", "box": "", "fields": {}, "ticks": {}, "good": 0}
            self.all.append(self._in)
        elif tag == "input" and self._in is not None:
            f, name, kind = self._in, a.get("name", ""), a.get("type", "text").lower()
            says = " ".join((name, a.get("placeholder", ""), a.get("aria-label", ""), a.get("id", "")))
            if kind in ("password", "email", "tel"):
                f["good"] -= 9
            elif kind == "hidden" and name:
                f["fields"][name] = a.get("value", "")
            elif kind == "checkbox" and name and not a.get("value"):
                f["ticks"][name] = "on"
            elif kind in ("text", "search") and name and not re.search(r"zip|city|location|address|near", says, re.I):
                good = 3 * bool(re.search(r"doctor|provider|physician|\bname|last", says, re.I)) + bool(re.search(r"search|query|keyword|\bq\b|term", says, re.I))
                if good > f["good"]:
                    f["box"], f["good"] = name, good

    def handle_endtag(self, tag):
        if tag == "form":
            self._in = None


def _form(page):
    """The best form for a name on a page, read once a day because some have a number that runs out."""
    def read():
        r = _fetch(page)
        some = [f for f in _Forms(r.url, r.text).all if f["box"] and f["good"] > 0]
        return max(some, key=lambda f: f["good"], default=None)
    return _once(f"form {page}", 24, read)


def _links(r):
    from . import pages
    return _doctors(urljoin(r.url, h).split("#")[0].split("?")[0] for h, _ in pages._Page(r.text).links if h)


def _ask(how, name, patient=False):
    """[(address, name in it, NPI in it)] of what a site's search brings up."""
    if how.get("address"):
        return _links(_fetch(how["address"].replace("{name}", quote_plus(name)), patient))
    f = _form(how["form"])
    if not f:
        return []
    for ticks in ({}, f["ticks"]) if f["ticks"] else ({},):
        said = {**f["fields"], **ticks, f["box"]: name}
        r = _fetch(f["url"], patient, **said) if f["post"] else _fetch(f"{f['url'].split('?')[0]}?{urlencode({**dict(parse_qsl(urlsplit(f['url']).query)), **said})}", patient)
        if some := _links(r):
            return some
    return []


def search(site, who, patient=False):
    """The pages its search has for a name. Some only look for the last name."""
    for name in (f"{who['first']} {who['last']}", who["last"]):
        if some := _ask(site["how"], name, patient):
            break
    return some


# ---- a new one -----------------------------------------------------------------------------------

_AWAY = (401, 403, 406, 429)


def _closed(urls):
    """The addresses among these that turn programs away: a list can be open and the pages on it not."""
    of, out = {}, []
    for u in urls:
        of.setdefault(urlsplit(u).hostname, []).append(u)
    for host, some in of.items():
        no = 0
        for u in (few := some[::len(some) // 3 + 1]):          # from the beginning, the middle and the end: a single one can be gone
            try:
                _fetch(u)
            except requests.HTTPError as e:
                no += e.response is not None and e.response.status_code in _AWAY
            except requests.RequestException:
                pass
            except ValueError:          # robots.txt
                no += 1
        if no > len(few) / 2:
            out.append(host)
    return out


def _name(r, host):
    """What the site calls itself: it says so, or the part of its title that is like its address."""
    if m := re.search(r"""<meta[^>]+og:site_name["'][^>]*content=["']([^"']+)""", r.text):
        return html.unescape(m[1])
    address, title = norm(host.removeprefix("www.").rsplit(".", 1)[0]), re.search(r"<title[^>]*>([^<]+)", r.text)
    parts = [p.strip() for p in re.split(r"\s[-|–—]\s|[|:]", html.unescape(title[1]))] if title else []
    return min((p for p in parts if len(norm(p)) > 3 and (norm(p) in address or address in norm(p))), key=len, default=host.removeprefix("www."))


def _start(said):
    """The page at what somebody typed: "north.org", "www.north.org/find-a-doctor" ..."""
    said = said.strip()
    url = said if "://" in said else f"https://{said}"
    at = urlsplit(url)
    if at.scheme not in ("http", "https") or "." not in (at.hostname or "") or " " in url:
        raise ValueError("Write the address of the hospital's website, such as www.hospital.org")
    url = f"https://{at.netloc}{at.path or '/'}{'?' + at.query if at.query else ''}"
    for u in (url, url.replace("https://", "https://www.", 1)):
        try:
            return _fetch(u)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in _AWAY:
                raise ValueError(f"{at.hostname} turns programs away, so MedVault can't read the pages of its doctors") from e
            problem = f"{at.hostname} has no such page"
        except requests.RequestException:
            problem = f"{at.hostname} doesn't answer. Check the address."
        if at.hostname.startswith("www."):
            break
    raise ValueError(problem)


def discover(said, name=""):
    """{name, url, how} of a hospital's website: how is {lists, count, closed}, {form} or {address}."""
    from . import pages
    r = _start(said)
    host, page = urlsplit(r.url).hostname, pages._Page(r.text)
    out = {"name": " ".join((name or _name(r, host)).split())[:80], "url": f"https://{host}/"}
    typed = said if "://" in said else f"https://{said.strip()}"
    if smith := re.search(r"(john(\+|%20|-))?smith", typed, re.I):          # somebody looked for Smith there
        how = {"address": typed.replace(smith[0], "{name}")}
        if _ask(how, "Smith"):
            return {**out, "how": how}
        raise ValueError("MedVault can't see any doctors on that page. The website may only show them in a browser.")
    near = [urljoin(r.url, h).split("#")[0] for h, text in page.links if _FIND.search(f"{h} {text}")]
    near = list(dict.fromkeys(u for u in near if u.startswith("https://") and "{" not in u))
    until, lists, found, away = time.time() + WAIT, [], [], False
    for h in dict.fromkeys([host, *(urlsplit(u).hostname for u in near)][:8]):
        try:
            some, more = _crawl(_maps(h), until)
        except requests.RequestException:
            continue
        lists, found = [*lists, *(u for u in some if u not in lists)], found + more
        if len(found) >= ENOUGH:
            theirs = [u for u, _, _ in _doctors(found)]
            closed = _closed(theirs)
            left = [u for u in theirs if urlsplit(u).hostname not in closed]
            if len(left) >= ENOUGH:
                return {**out, "how": {"lists": lists, "count": len(left), "closed": closed}}
            away = True
    for u in dict.fromkeys([r.url, *near[:4]]):
        try:
            if _form(u) and _ask({"form": u}, "Smith"):
                return {**out, "how": {"form": u}}
        except (requests.RequestException, ValueError) as e:
            log.info("%s: %s", urlsplit(u).hostname, type(e).__name__)
    if away:
        raise ValueError(f"{out['name']} has a list of its doctors, but its website turns programs away from their pages")
    raise ValueError(f"MedVault found no list of doctors at {host}. Search for a doctor called Smith on their website, and paste the address of the results here.")


# ---- kept ----------------------------------------------------------------------------------------

def of(pid):
    return [{**r, "how": json.loads(r["how"])} for r in db.rows("SELECT name, url, how FROM provider_sites WHERE profile_id=? ORDER BY id", (pid,))]


def add(pid, said, name=""):
    site = discover(said, name)
    with db.conn() as c:
        c.execute("INSERT INTO provider_sites (profile_id, name, url, how, created_at) SELECT ?,?,?,?,? WHERE EXISTS (SELECT 1 FROM profiles WHERE id=?) "
                  "ON CONFLICT (profile_id, url) DO UPDATE SET name=excluded.name, how=excluded.how", (pid, site["name"], site["url"], json.dumps(site["how"]), time.time(), pid))
    return site


def remove(pid, url):
    db.execute("DELETE FROM provider_sites WHERE profile_id=? AND url=?", (pid, url))


def _domain(url):
    return ".".join((urlsplit(url).hostname or "").split(".")[-2:])


def suggested(pid):
    """The connected MyChart hospitals that aren't added yet: their servers are mostly at the address of their website."""
    has, out = {_domain(s["url"]) for s in of(pid)}, {}
    for r in db.rows("SELECT hospital, base FROM mychart_links WHERE profile_id=? AND base<>'' ORDER BY id", (pid,)):
        d = _domain(r["base"])
        if d not in has and "epic" not in d:
            out.setdefault(d, {"name": r["hospital"], "url": f"www.{d}"})
    return list(out.values())
