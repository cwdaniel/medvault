"""Providers' pages on hospitals' websites (made up here)."""
import io
import json
import time

import pytest
from PIL import Image

from medvault import db
from medvault.records import pages, providers, public, store
from people import api_client

NORTH = "https://north.example/providers/AnnLeeMD/1000000001"
FINDER = {"bioId": "1000000001", "name": "Ann Lee, MD", "photoUrl": "https://north.example/0675LeeAnn.jpg", "languages": [], "specialties": [{"id": "1", "title": "Neurology"}],
          "locations": [{"name": "North Office", "address": ["1 Main St", "Cincinnati OH 45219"]}], "allSchedulingOptions": [{"phoneNumber": "513-555-0100"}],
          "aboutMe": '<p><strong><a href="https://school.example/lee">Find this provider\'s research, education and certifications.</a></strong></p>',
          "rating": {"ratingValue": 4.604, "ratingMaxValue": 5, "ratingCount": 158}, "reviews": [{"date": "2026-01-02", "ratingValue": 4.87, "comment": ["Listens."]}]}
SCHOOL = """<nav><b>Languages</b><p>Menu</p></nav><strong>Education</strong><ul><li>Doctor of Medicine: Big School Atlanta, GA, 2019</li></ul>
<strong>Board Certifications & Licenses</strong><p>Am Bd of Neurology (Certification Date: 09-11-2023 )<br/></p><strong>Languages</strong><p>Gujarati</p>
<strong>Contact Information</strong><ul><li>One Square</li><li><b>Office</b> 513-555-0199</li><li><a href="mailto:lee2@school.example">lee2@school.example</a> <a href="mailto:web@school.example">Web</a></li></ul>"""
SOUTH = """<meta property="og:title" content="Ann Lee, MD | South"><div class="header">Location(s)</div><div>South Clinic</div><div>2 Oak St<br>Edgewood, KY 41017</div><a>(859) 555-0100</a>
<div class="header">Education</div><div>Big School</div><div>(Atlanta, GA)</div><div>South Hospital - Residency</div><div class="header">Ratings</div><div>4.9 out of 5</div><div>202 ratings</div>"""


@pytest.fixture
def web(mv, monkeypatch):
    picture = io.BytesIO()
    Image.new("RGB", (400, 600), "gray").save(picture, "JPEG")
    south = "https://south.example/providers/ann-lee-1a2b3c4d/"
    answers = {"north-list": f"<loc>{NORTH}</loc><loc>{NORTH[:-1]}2</loc>", "south-list": f"<loc>{south}</loc><loc>https://south.example/providers/ann-leeson-1a2b3c4e/</loc>",
               NORTH: f"<script>show({json.dumps(FINDER)})</script>", south: SOUTH, "https://school.example/lee": SCHOOL}

    class Answer:
        def __init__(self, url):
            self.url, self.text, self.content = url, answers.get(url, ""), picture.getvalue()

    def fetch(url, patient=False, **form):
        if url not in answers and not url.endswith(".jpg") and url != pages.ST_ELIZABETH:
            raise ValueError("no such page")
        return Answer(url)
    monkeypatch.setattr(pages, "_fetch", fetch)
    monkeypatch.setattr(public, "_kept", {})
    monkeypatch.setattr(pages, "SITES", (("North", "north-list", pages.SITES[0][2]), ("South", "south-list", pages.SITES[1][2])))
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
    assert x["offices"] == ["North Office: 1 Main St, Cincinnati OH 45219", "South Clinic: 2 Oak St, Edgewood, KY 41017", "One Square"]
    assert x["phones"] == ["513-555-0100", "859-555-0100", "513-555-0199"]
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
