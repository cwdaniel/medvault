"""Visits that are still to come: where they come from, what is written for them, and what happens once they have been."""
import json
from datetime import date, timedelta

import pytest

from medvault import db, ollama_client
from medvault.records import ccda, ics, store
from people import api_client
from test_records import summary


def day(ahead):
    return (date.today() + timedelta(days=ahead)).isoformat()


def put(kind, when, title, doctor="", body="", pid=1, **data):
    with db.conn() as c:
        store.add(c, pid, {"kind": kind, "date": when, "title": title, "doctor": doctor, "place": "North", "body": body, "data": data})
        return c.execute("SELECT MAX(id) FROM records").fetchone()[0]


@pytest.fixture
def web(mv, monkeypatch):
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: pytest.fail("no AI for this"))
    with api_client() as c:
        c.all = lambda kind="visit": [r for r in c.get("/api/records").json()["records"] if r["kind"] == kind]
        c.add = lambda content, name: c.post("/api/records/files", params={"name": name}, content=content)
        yield c


# ---- from the hospital's summary -----------------------------------------------------------------

def plan(*visits):
    """A summary's plan of treatment. visits: (day, number, what)"""
    entries = "".join(f'''<entry><encounter classCode="ENC" moodCode="INT"><id root="1.2" extension="{number}"/><code displayName="{what}"/>
      <effectiveTime><low value="{when.replace("-", "")}143000-0500"/></effectiveTime><performer><assignedEntity><assignedPerson><name><given>Ann</given><family>Lee</family>
      <suffix>MD</suffix></name></assignedPerson></assignedEntity></performer></encounter></entry>''' for when, number, what in visits)
    return f'<component><section><code code="18776-5"/><title>Plan of Treatment</title><text>Come back.</text>{entries}</section></component>'


def of(made, *visits):
    return summary(day=made.replace("-", ""), extra=plan(*visits))


def test_a_summary_says_what_is_coming_up(web):
    assert web.add(of(day(-3), (day(20), "90", "Follow-up"), (day(-1), "91", "Too late")), "a.xml").status_code == 200
    v, = [r for r in web.all() if r["date"] > day(0)]
    assert (v["title"], v["date"], v["doctor"], v["data"]["time"], v["data"]["planned"]) == ("Follow-up", day(20), "Ann Lee, MD", "14:30", True)
    been, = [r for r in web.all() if r["date"] <= day(0)]
    assert "Come back." in web.get(f"/api/records/{been['id']}").json()["body"]
    # it was moved: the same number, another day
    web.add(of(day(-2), (day(30), "90", "Follow-up")), "b.xml")
    assert [r["date"] for r in web.all() if r["date"] > day(0)] == [day(30)]
    # a newer list doesn't have it any more; an older one that comes in later changes nothing
    web.add(of(day(-1)), "c.xml")
    web.add(of(day(-9), (day(30), "90", "Follow-up")), "d.xml")
    v, = [r for r in web.all() if r["date"] > day(0)]
    assert v["id"] and v["data"]["unlisted"] == day(-1)


# ---- a calendar file -----------------------------------------------------------------------------

def calendar(*lines):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", *lines, "BEGIN:VALARM", "DESCRIPTION:Reminder", "END:VALARM", "END:VEVENT", "END:VCALENDAR"]).encode()


def test_a_calendar_file_is_an_upcoming_visit(web):
    soon = day(12).replace("-", "")
    r = web.add(calendar("UID:x1", f'DTSTART;TZID="America/New_York":{soon}T143000', "SUMMARY:Office Visit with Ann Lee\\, MD at North", "LOCATION:1 Main St\\, Spring",
                         " field", "DESCRIPTION:Arrive early\\nBring a list"), "visit.ics")
    assert r.json() == {"records": 1, "reading": 0, "known": 0}
    v, = web.all()
    assert (v["title"], v["date"], v["doctor"], v["place"], v["body"]) == ("Office Visit with Ann Lee, MD at North", day(12), "Ann Lee, MD", "1 Main St, Springfield", "Arrive early\nBring a list")
    assert v["data"] == {"time": "14:30", "planned": True}
    r = web.add(calendar("UID:x2", f"DTSTART:{soon}", "SUMMARY:Gone", "STATUS:CANCELLED"), "no.ics")
    assert r.status_code == 400 and "no appointment" in r.json()["detail"]


def test_the_time_of_a_calendar_file():
    assert ics._when("20270115T143000") == ("2027-01-15", "14:30") and ics._when("20270115") == ("2027-01-15", "")
    assert ics._when("20270115T143000Z")[1] and ics._when("20279915T143000") == ics._when("x") == ("", "")
    with pytest.raises(ccda.NotASummary):
        ics.read(b"BEGIN:VCALENDAR\r\nEND:VCALENDAR")


# ---- what is written for it ----------------------------------------------------------------------

def test_notes_questions_and_answers_stay_with_the_visit(web):
    v = web.post("/api/records", json={"kind": "visit", "title": "Check-up", "date": day(9), "doctor": "Ann Lee, MD"}).json()["id"]
    assert web.get(f"/api/visits/for/{v}").json() == {"page": None}
    page = web.post(f"/api/visits/for/{v}", json={}).json()
    assert (page["doctor"], page["visit_date"], page["record_id"], page["answers"]) == ("Ann Lee, MD", day(9), v, {})
    assert web.post(f"/api/visits/for/{v}", json={}).json()["id"] == page["id"]        # one page for each visit
    web.put(f"/api/visits/{page['id']}", json={"story": "Tired", "questions": "Why?\nWhat now?", "answers": {"Why?": "Iron"}})
    got = web.get(f"/api/visits/for/{v}").json()["page"]
    assert (got["story"], got["questions"], got["answers"]) == ("Tired", "Why?\nWhat now?", {"Why?": "Iron"})
    row, = web.get("/api/visits").json()
    assert (row["first"], row["questions"], row["asked"], row["record_id"]) == ("Why?", 2, 1, v)
    web.put(f"/api/records/{v}", json={"date": day(16)})        # moved
    assert web.get(f"/api/visits/{page['id']}").json()["visit_date"] == web.get("/api/visits").json()[0]["visit_date"] == day(16)
    for wrong in ("x", {"a": 1}, ["a"]):
        assert web.put(f"/api/visits/{page['id']}", json={"answers": wrong}).status_code == 400
    note = put("note", day(-1), "Note")
    assert web.post(f"/api/visits/for/{note}", json={}).status_code == 404


def test_the_ai_gets_the_questions_that_are_only_on_the_list(web, monkeypatch):
    asked = []
    monkeypatch.setattr(ollama_client, "chat", lambda prompt, **k: asked.append(prompt) or json.dumps({"concern": "Tired", "questions": ["Why?"]}))
    v = web.post("/api/visits", json={"story": "Tired. Is it iron?", "questions": "Is it iron?\nShould I rest?"}).json()["id"]
    assert web.post(f"/api/visits/{v}/write").status_code == 200
    assert asked[0].count("Is it iron?") == 1 and "- Should I rest?" in asked[0]
    only = web.post("/api/visits", json={"questions": "Should I rest?"}).json()["id"]
    assert web.post(f"/api/visits/{only}/write").status_code == 200
    assert web.post(f"/api/visits/{web.post('/api/visits', json={}).json()['id']}/write").status_code == 400


# ---- once it has been ----------------------------------------------------------------------------

def settle():
    with db.conn() as c:
        store.settle(c, 1)


def test_what_was_planned_gives_way_to_the_visit_that_was(web):
    planned = put("visit", day(-1), "Follow-up", "Ann Lee, MD", planned=True)
    page = web.post(f"/api/visits/for/{planned}", json={}).json()["id"]
    put("visit", day(-1), "Eye exam", "Bob Ray, MD", visit="e1")
    settle()
    assert len(web.all()) == 2                                  # that was somebody else
    real = put("visit", day(-1), "Office Visit", "LEE, ANN", visit="e2")
    settle()
    assert {r["title"] for r in web.all()} == {"Eye exam", "Office Visit"}
    assert web.get(f"/api/visits/{page}").json()["record_id"] == real


def test_a_planned_visit_with_something_written_in_it_stays(web):
    put("visit", day(-1), "Check-up", planned=True, body="Bring the letter")
    put("visit", day(-1), "Office Visit", visit="e1")
    settle()
    assert len(web.all()) == 2


# ---- questions for a doctor ----------------------------------------------------------------------

def test_questions_from_the_history_with_a_doctor(web, monkeypatch):
    asked = []
    monkeypatch.setattr(ollama_client, "chat", lambda prompt, **k: asked.append(prompt) or json.dumps(
        {"questions": [{"question": "Did the rest help?", "why": "Planned then.", "when": "visit", "record": 0}]}))
    for n in range(1, 5):
        put("visit", day(-100 * n), f"Visit {n}", "Ann Lee, MD")
        put("note", day(-100 * n), f"Note {n}", "Ann Lee, MD", body=f"Plan {n}")
    put("visit", day(-5), "Eye exam", "Bob Ray, MD", body="Glasses")
    put("visit", day(9), "Next one", "Ann Lee, MD")
    got = web.post("/api/records/questions", json={"doctor": "Dr. Ann Lee"})
    assert got.json()["list"][0]["question"] == "Did the rest help?"
    assert "Visit 1" in asked[0] and "Visit 3" in asked[0] and "Visit 4" not in asked[0] and "Plan 1" in asked[0]
    assert "Glasses" not in asked[0] and "Next one" not in asked[0]
    r = web.post("/api/records/questions", json={"doctor": "Nobody Known"})
    assert r.status_code == 400 and "nothing from this doctor" in r.json()["detail"]
    ann = next(p for p in web.get("/api/records/providers").json() if "Lee" in p["name"])
    assert (ann["visits"], ann["last"], ann["next"]) == (4, day(-100), day(9))
