"""Providers' pages on hospitals' websites (made up here)."""
import io
import json
import time

import pytest
from PIL import Image

from medvault import db
from medvault.records import pages, providers, public, sites, store
from people import api_client

NORTH = "https://north.example/providers/AnnLeeMD/1000000001"
FINDER = {"bioId": "1000000001", "name": "Ann Lee, MD", "photoUrl": "https://north.example/0675LeeAnn.jpg", "languages": [], "specialties": [{"id": "1", "title": "Neurology"}],
          "locations": [{"name": "North Office", "address": ["1 Main St", "Springfield OH 45501"]}], "allSchedulingOptions": [{"phoneNumber": "937-555-0100"}],
          "aboutMe": '<p><strong><a href="https://school.example/lee">Find this provider\'s research, education and certifications.</a></strong></p>',
          "rating": {"ratingValue": 4.604, "ratingMaxValue": 5, "ratingCount": 158}, "reviews": [{"date": "2026-01-02", "ratingValue": 4.87, "comment": ["Listens."]}]}
SCHOOL = """<nav><b>Languages</b><p>Menu</p></nav><strong>Education</strong><ul><li>Doctor of Medicine: Big School Atlanta, GA, 2019</li></ul>
<strong>Board Certifications & Licenses</strong><p>Am Bd of Neurology (Certification Date: 09-11-2023 )<br/></p><strong>Languages</strong><p>Gujarati</p>
<strong>Contact Information</strong><ul><li>One Square</li><li><b>Office</b> 937-555-0199</li><li><a href="mailto:lee2@school.example">lee2@school.example</a> <a href="mailto:web@school.example">Web</a></li></ul>"""
SOUTH = """<meta property="og:title" content="Ann Lee, MD | South"><div class="header">Location(s)</div><div>South Clinic</div><div>2 Oak St<br>Fairview, KY 42221</div><a>(270) 555-0100</a>
<div class="header">Education</div><div>Big School</div><div>(Atlanta, GA)</div><div>South Hospital - Residency</div><div class="header">Ratings</div><div>4.9 out of 5</div><div>202 ratings</div>"""


@pytest.fixture
def web(mv, monkeypatch):
    picture = io.BytesIO()
    Image.new("RGB", (400, 600), "gray").save(picture, "JPEG")
    south = "https://south.example/providers/ann-lee-1a2b3c4d/"
    answers = {"https://north.example/sitemap.xml": f"<loc>{NORTH}</loc><loc>{NORTH[:-1]}2</loc>", "https://south.example/sitemap.xml": f"<loc>{south}</loc><loc>https://south.example/providers/ann-leeson-1a2b3c4e/</loc>",
               NORTH: f"<script>show({json.dumps(FINDER)})</script>", south: SOUTH, "https://school.example/lee": SCHOOL}

    class Answer:
        def __init__(self, url):
            self.url, self.text, self.content = url, answers.get(url, ""), picture.getvalue()

    def fetch(url, patient=False, **form):
        if url not in answers and not url.endswith(".jpg"):
            raise ValueError("no such page")
        return Answer(url)
    monkeypatch.setattr(pages, "_fetch", fetch)
    monkeypatch.setattr(public, "_kept", {})
    for name in ("North", "South"):
        db.execute("INSERT INTO provider_sites (profile_id, name, url, how) VALUES (1,?,?,?)", (name, f"https://{name.lower()}.example/", json.dumps({"lists": [f"https://{name.lower()}.example/sitemap.xml"]})))
    with db.conn() as c:
        store.add(c, 1, {"kind": "visit", "date": "2026-01-05", "title": "Visit", "doctor": "Ann Lee, MD", "place": "North", "body": "", "data": {}})
        store.add(c, 1, {"kind": "visit", "date": "2026-01-04", "title": "Visit", "doctor": "Bob Ray, MD", "place": "North", "body": "", "data": {}})
        providers.keep(c, 1, "Ann Lee, MD", "1000000001")
    with api_client() as c:
        c.one = lambda key="ann lee": next(p for p in c.get("/api/records/providers").json() if p["key"] == key)
        yield c


def test_all_their_pages_come_together(web):
    assert web.post("/api/records/providers/pages", json={"key": "ann lee"}).json() == {"found": 3, "npi": "1000000001"}
    x = web.one()["profile"]
    assert [(s["site"], s["by"]) for s in x["sources"]] == [("North", "npi"), ("South", "name"), ("school.example", "npi")]
    assert x["photo"].startswith("data:image/jpeg;base64,") and x["emails"] == ["lee2@school.example"] and x["languages"] == ["Gujarati"]
    assert x["education"] == ["South Hospital - Residency", "Doctor of Medicine: Big School Atlanta, GA, 2019"]        # the school once, with the year
    assert x["certifications"] == ["American Board of Neurology (Certification Date: 2023-09-11)"]
    assert x["offices"] == ["North Office: 1 Main St, Springfield OH 45501", "South Clinic: 2 Oak St, Fairview, KY 42221", "One Square"]
    assert x["phones"] == ["937-555-0100", "270-555-0100", "937-555-0199"]
    assert [(r["site"], r["value"], r["n"]) for r in x["ratings"]] == [("North", 4.6, 158), ("South", 4.9, 202)]
    assert x["reviews"] == [{"site": "North", "date": "2026-01-02", "value": 4.9, "text": "Listens."}]
    assert "Residency" in pages.text(providers.listed(1)[0]["pages"])


def test_a_page_is_added_and_removed_by_hand(web):
    assert web.post("/api/records/providers/pages", json={"key": "bob ray"}).json() == {"found": 0, "npi": ""}
    assert web.post("/api/records/providers/pages", json={"key": "bob ray", "url": NORTH}).status_code == 400       # not about Bob
    web.post("/api/records/providers/pages", json={"key": "ann lee", "url": "https://school.example/lee"})
    assert [s["by"] for s in web.one()["profile"]["sources"]] == ["link"]
    web.post("/api/records/providers/pages", json={"key": "ann lee", "drop": "https://school.example/lee"})
    assert not web.one()["profile"]


def test_everybody_is_done_in_the_background(web):
    assert web.post("/api/records/providers/pages", json={}).status_code == 200
    for _ in range(100):
        if not pages.progress(1):
            break
        time.sleep(0.05)
    assert len(web.one()["profile"]["sources"]) == 2 and not web.one("bob ray")["profile"]        # only the hospitals' own pages
    assert web.get("/api/records/providers/pages").json()["running"] is False


@pytest.mark.parametrize("url", ["http://north.example/", "https://127.0.0.1/", "file:///c:/x", "https://localhost/x"])
def test_only_pages_on_the_web_are_opened(url):
    with pytest.raises(ValueError, match="https://"):
        pages._fetch(url)


def test_an_npi_is_told_from_other_numbers():
    assert sites.is_npi("1234567893") and not sites.is_npi("1234567890") and not sites.is_npi("3234567893") and not sites.is_npi("")


@pytest.mark.parametrize("url, name", [
    ("https://a.example/providers/ann-m-lee-md-1a2b3c4d/", "annmleemd"), ("https://a.example/providers/AnnLeeMD/1234567893", "annleemd"), ("https://a.example/en/doctors/l/lee-ann-3001728", "leeann"),
    ("https://a.example/bio/l/ann-lee", "annlee"), ("https://a.example/find-provider/dr-ann-lee-1046243451", "drannlee"), ("https://a.example/staff/27601-ann-lee.html", "annlee"),
    ("https://a.example/health-library/questions-to-ask-your-doctor/copd-what-to-ask", ""), ("https://a.example/services/spine/spine-providers", ""), ("https://a.example/media/contact/staff/ann-lee", ""),
    ("https://a.example/providers/specialty/hand-surgery/ohio/west-chester", "")])
def test_whose_page_an_address_is(url, name):
    got = sites._doctors([url])
    assert [n for _, n, _ in got] == ([name] if name else [])
    assert not name or sites.called({"first": "Ann", "last": "Lee"}).fullmatch(name)


FORM = """<title>Find a doctor | West Hospital</title><form action="/news"><input name="email" type="email"></form><form action="/find" method="POST"><input type="hidden" name="searched" value="1">
<input name="zip" placeholder="Zip code"><input name="query" placeholder="Search by provider name"><input type="checkbox" name="only_doctors"></form>"""


@pytest.fixture
def net(web, monkeypatch):
    """Hospitals nobody has added yet: one with a list behind another list, one with a search only, one with nothing, one that is closed."""
    many = [f"https://east.example/en/doctors/{a}{b}na-lee-md" for a in "abcdefg" for b in "abcdefg"]
    answers = {"https://east.example/": '<meta property="og:site_name" content="East Hospital"><a href="/news">News</a>', "https://east.example/index.xml": "<sitemapindex><loc>https://east.example/providers.xml?a=1&amp;b=2</loc>",
               "https://east.example/providers.xml?a=1&b=2": "".join(f"<loc>{u}</loc><loc>{u.replace('/en/', '/es/')}</loc>" for u in many), "https://west.example/": '<title>Welcome | West</title><a href="/find-a-doctor">Find a doctor</a>',
               "https://west.example/find-a-doctor": FORM, "https://none.example/": "<title>None</title>", "https://none.example/results?name=smith": "nothing", "https://none.example/results?name=Smith": "nothing"}
    asked = []

    class Answer:
        def __init__(self, url, text):
            self.url, self.text, self.content = url, text, text.encode()

    def fetch(url, patient=False, **form):
        asked.append((url, form))
        if form:
            said = form["query"].lower()
            return Answer(url, "".join(f'<a href="/providers/bio/{n}-md?x=1">x</a>' for n in ("ann-smith", "ann-lee") if said.split()[-1] in n) if form.get("only_doctors") and form["searched"] == "1" and "zip" not in form else "")
        if "closed" in url:
            raise pages.requests.HTTPError(response=type("R", (), {"status_code": 403})())
        if url not in answers and url not in many:
            raise pages.requests.ConnectionError()
        return Answer(url, answers.get(url, ""))
    monkeypatch.setattr(pages, "_fetch", fetch)
    monkeypatch.setattr(sites, "_maps", lambda host: [f"https://{host}/index.xml"])
    web.asked = asked
    return web


def test_a_hospital_is_added_by_its_address(net):
    url = "/api/records/providers/sites"
    assert net.post(url, json={"url": "east.example"}).json() == {"name": "East Hospital", "url": "https://east.example/", "count": 49, "search": False, "yours": 0}
    assert net.post(url, json={"url": "https://west.example/", "name": "West"}).json()["search"] is True
    assert [s["name"] for s in net.get(url).json()["sites"]] == ["North", "South", "East Hospital", "West"]
    west = sites.of(1)[-1]
    assert [u for u, _, _ in sites.search(west, {"first": "Ann", "last": "Lee"})] == ["https://west.example/providers/bio/ann-lee-md"]
    net.delete(url, params={"url": "https://east.example/"})
    assert [s["name"] for s in net.get(url).json()["sites"]] == ["North", "South", "West"]


@pytest.mark.parametrize("said, why", [("none.example", "paste the address of the results"), ("https://none.example/results?name=smith", "can't see any doctors"), ("closed.example", "turns programs away"),
                                       ("nowhere.example", "doesn't answer"), ("my hospital", "such as www.hospital.org"), ("", "such as www.hospital.org"), ("file:///c:/x", "such as www.hospital.org")])
def test_a_website_that_cannot_be_used_says_why(net, said, why):
    r = net.post("/api/records/providers/sites", json={"url": said})
    assert r.status_code == 400 and why in r.json()["detail"] and len(sites.of(1)) == 2


def test_connected_hospitals_are_suggested(web):
    for name, base in (("East", "https://epic-soap.east.example/fhir"), ("North", "https://proxy.north.example/fhir"), ("Far", "https://epicproxy.et0001.epichosted.com/fhir")):
        db.execute("INSERT INTO mychart_links (profile_id, hospital, base) VALUES (1,?,?)", (name, base))
    assert web.get("/api/records/providers/sites").json()["suggested"] == [{"name": "East", "url": "www.east.example"}]
