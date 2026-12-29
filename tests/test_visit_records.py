"""Visits and what belongs to them, what changed in a result, and questions about both (the AI's answers made up)."""
import json

import pytest

from medvault import db, ollama_client
from medvault.assistant import tools
from medvault.records import questions, store
from medvault.records.units import unit_of
from people import api_client


def put(kind, day, title, doctor="", link=None, pid=1, body="", **data):
    with db.conn() as c:
        store.add(c, pid, {"kind": kind, "date": day, "title": title, "doctor": doctor, "place": "North", "body": body, "data": data}, link_id=link)
        return c.execute("SELECT MAX(id) FROM records").fetchone()[0]


def lab(day, value, title="Glucose", range="70 - 99", unit="mg/dL", **more):
    return put("lab", day, title, value=value, range=range, unit=unit, **more)


@pytest.fixture
def web(mv, monkeypatch):
    asked = []
    monkeypatch.setattr(ollama_client, "chat", lambda prompt, **k: asked.append((prompt, k)) or json.dumps({"questions": web_says}))
    with api_client() as c:
        c.asked = asked
        c.of = lambda: {r["id"]: (r["visit_id"], r["visit_by"]) for r in c.get("/api/records").json()["records"]}
        yield c


web_says = []


def test_what_belongs_to_a_visit(web):
    ann, bob = put("visit", "2026-01-05", "Office Visit", "Ann Lee, MD"), put("visit", "2026-01-05", "Follow-up", "Bob Ray, MD")
    stay = put("visit", "2026-02-01", "Hospital stay", until="2026-02-04", link=1)
    note, unclear = put("note", "2026-01-05", "Note", "LEE, ANN"), lab("2026-01-05", "80")
    inside, after, elsewhere = lab("2026-02-03", "81"), lab("2026-02-05", "82"), put("test", "2026-02-02", "X-ray", link=2)
    since = put("condition", "2026-02-02", "Asthma")
    of = web.of()
    assert of[note] == (ann, "day") and of[unclear] == (None, None) and of[bob] == (None, None)
    assert of[inside] == (stay, "day") and of[after] == of[elsewhere] == of[since] == (None, None)


def test_what_changed_in_a_result(web):
    def said(*points):
        db.execute("DELETE FROM records")
        for p in points:
            lab(*p)
        return web.get("/api/records").json()["tests"][0]["trend"]
    assert said(("2026-01-01", "90")) is None
    assert said(("2026-01-01", "90"), ("2026-02-01", "104")) == {"text": "Up from 90 on 2026-01-01. High for the first time here", "dir": "up", "run": 0}
    assert said(("2026-01-01", "101"), ("2026-02-01", "104"), ("2026-03-01", "110")) == {
        "text": "Up from 104 on 2026-02-01. Rising over the last 3 results, from 101 on 2026-01-01. High 3 times in a row", "dir": "up", "run": 3}
    assert said(("2026-01-01", "101"), ("2026-02-01", "90"))["text"] == "Down from 101 on 2026-01-01. Back in the normal range"
    assert said(("2026-01-01", "90"), ("2026-02-01", "90")) == {"text": "Same as 90 on 2026-01-01", "dir": "same", "run": 0}
    assert said(("2026-01-01", "90"), ("2026-02-01", "negative")) is None


def test_only_results_in_the_same_unit_are_compared(web):
    a, b, c = lab("2026-01-01", "5", "WBC", "", "K/uL"), lab("2026-02-01", "5000", "WBC", "", "/uL"), lab("2026-03-01", "6", "WBC", "", "10^3/uL")
    test, = web.get("/api/records").json()["tests"]
    assert test["points"] == [a, b, c] and test["plot"] == [a, c] and test["trend"]["text"] == "Up from 5 on 2026-01-01"
    assert unit_of("x10*3/uL") == unit_of("10^9/L") == unit_of("thou/mcL") and unit_of("g/dL") != unit_of("mg/dL")
    assert unit_of("mEq/L", "2823-3") == "mmol/l" and unit_of("mEq/L", "17861-6") == "meq/l"


def test_questions_from_a_visit(web):
    visit = put("visit", "2026-01-05", "Office Visit", "Ann Lee, MD", body="Come back in six weeks.", about=["Headache"])
    old, new = lab("2025-01-05", "95"), lab("2026-01-05", "118")
    put("note", "2026-01-05", "Progress note", "Ann Lee, MD", body="Try sleeping more. " * 2000)
    other = put("visit", "2024-01-01", "Eye exam", body="Glasses")
    web_says[:] = [{"question": "Which **follow-up** is planned?", "why": "It says six weeks.", "when": "visit", "record": visit},
                   {"question": "Why did my glucose go up?", "why": "118 after 95.", "when": "soon", "record": new},
                   {"question": "Is this right?", "why": "", "when": "never", "record": 999999}, {"question": "", "why": "", "when": "soon", "record": visit}]
    got = web.post(f"/api/records/{visit}/questions").json()
    assert [(q["question"], q["when"], q["record"]) for q in got["list"]] == [
        ("Why did my glucose go up?", "soon", new), ("Which follow-up is planned?", "visit", visit), ("Is this right?", "visit", None)]
    prompt, how = web.asked[0]
    assert "Come back in six weeks" in prompt and "Try sleeping more" in prompt and "Headache" in prompt and "Glasses" not in prompt
    assert f"[record {new}]" in prompt and f"[record {old}]" in prompt and "What changed: Up from 95 on 2025-01-05. High for the first time" in prompt
    assert how["wait"] is False and len(prompt) < questions.ROOM + 3000
    kept = next(r for r in web.get("/api/records").json()["records"] if r["id"] == visit)["data"]
    assert kept["questions"] == got and kept["about"] == ["Headache"]
    assert web.post(f"/api/records/{new}/questions").status_code == 400 and other


def test_questions_about_some_results(web):
    put("visit", "2026-01-05", "Office Visit", body="Private talk")
    a, b = lab("2026-01-05", "118"), lab("2026-01-05", "4.1", "Potassium", "3.5 - 5.1", "mmol/L")
    web_says[:] = [{"question": "What does this mean?", "why": "118.", "when": "message", "record": a}]
    assert web.post("/api/records/questions", json={"record_ids": [a]}).json()["list"][0]["record"] == a
    assert "Glucose" in web.asked[0][0] and "Potassium" not in web.asked[0][0] and "Private talk" not in web.asked[0][0]
    for wrong in (None, [], [a] * 41, ["x"], [True]):
        assert web.post("/api/records/questions", json={"record_ids": wrong}).status_code in (400, 404), wrong
    assert b


def test_an_answer_that_cannot_be_read_says_so(web, monkeypatch):
    visit = put("visit", "2026-01-05", "Office Visit")
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: '{"questions": [')
    r = web.post(f"/api/records/{visit}/questions")
    assert r.status_code == 503 and "Try again" in r.json()["detail"]


def test_the_assistant_reads_a_visit_with_everything_in_it(web):
    visit = put("visit", "2026-01-05", "Office Visit", "Ann Lee, MD", body="Come back.")
    lab("2025-01-05", "95")
    lab("2026-01-05", "118")
    said = tools.run("read_record", {"id": visit}, {"profile_id": 1})
    assert "Come back." in str(said) and "Part of this visit" in str(said) and "118" in str(said)
    assert "Up from 95" in str(tools.run("lab_results", {"name": "glucose"}, {"profile_id": 1}))
