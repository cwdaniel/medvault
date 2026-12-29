"""Preparing for a doctor's visit, with the AI's answers made up."""
import json

import pytest

from medvault import db, ollama_client, visits
from medvault.compare import report_pdf
from medvault.profiles import store as profile_store
from people import api_client

PAGE = {"concern": "Headaches for 2 months", "details": ["3 times a week", "- **squeezing**"], "tried": [],
        "also": ["Form for soccer"], "questions": ["Is it her eyes?", "Does she need a scan?"], "hoping": "",
        "missing": ["How long does one last?"]}


@pytest.fixture
def web(mv, monkeypatch):
    profile_store.set_info(1, {"dob": "2015-03-01", "sex": "female", "medications": "ibuprofen <200 mg>\nzinc"})
    with api_client() as c:
        c.asked = []
        c.answer = json.dumps(PAGE)
        monkeypatch.setattr(ollama_client, "chat", lambda prompt, **k: c.asked.append((prompt, k)) or c.answer)
        yield c


def test_the_story_becomes_a_page(web):
    v = web.post("/api/visits", json={"story": "she gets headaches", "doctor": "Dr. Lee"}).json()
    v = web.post(f"/api/visits/{v['id']}/write").json()
    assert v["concern"] == "Headaches for 2 months" and v["details"] == "3 times a week\nsqueezing"
    assert v["questions"].split("\n") == PAGE["questions"] and v["tried"] == ""
    assert (v["story"], v["doctor"]) == ("she gets headaches", "Dr. Lee")
    prompt, how = web.asked[0]
    assert "she gets headaches" in prompt and "female" in prompt and how["schema"] == visits.SCHEMA
    assert "ibuprofen" not in prompt      # copied by MedVault, so the AI can't get it wrong
    assert [x["concern"] for x in web.get("/api/visits").json()] == ["Headaches for 2 months"]


def test_health_info_is_a_copy_and_says_what_is_blank(web):
    v = web.post("/api/visits", json={}).json()
    assert v["health"] == [{"label": "Medications", "value": "ibuprofen <200 mg>\nzinc"},
                           {"label": "Allergies", "value": ""}]
    web.put("/api/profile", json={"allergies": "penicillin"})
    assert web.get(f"/api/visits/{v['id']}").json()["health"][1]["value"] == "penicillin"


def test_what_is_typed_in_is_kept(web):
    v = web.post("/api/visits", json={"story": "x"}).json()
    assert web.put(f"/api/visits/{v['id']}", json={"concern": "Mine", "id": 9, "profile_id": 9}).json()["concern"] == "Mine"
    assert web.get(f"/api/visits/{v['id']}").json()["story"] == "x"
    assert web.put(f"/api/visits/{v['id']}", json={"concern": ["x"]}).status_code == 400
    assert web.put(f"/api/visits/{v['id']}", json={"story": "x" * (visits.MAX_STORY + 1)}).status_code == 400
    assert web.delete(f"/api/visits/{v['id']}").json() == {"ok": True}
    assert web.get(f"/api/visits/{v['id']}").status_code == 404 and web.get("/api/visits").json() == []


@pytest.mark.parametrize("answer", ['{"concern": "Head', "[]", ""])
def test_an_unfinished_answer_changes_nothing(web, answer):
    v = web.post("/api/visits", json={"story": "x", "concern": "Mine"}).json()
    web.answer = answer
    r = web.post(f"/api/visits/{v['id']}/write")
    assert r.status_code == 503 and "Try again" in r.json()["detail"]
    assert web.get(f"/api/visits/{v['id']}").json()["concern"] == "Mine"


def test_without_a_story_or_without_the_ai(web, monkeypatch):
    v = web.post("/api/visits", json={"story": " "}).json()
    assert web.post(f"/api/visits/{v['id']}/write").status_code == 400 and not web.asked
    web.put(f"/api/visits/{v['id']}", json={"story": "x"})

    def off(*a, **k):
        raise ollama_client.OllamaError("Ollama request failed")
    monkeypatch.setattr(ollama_client, "chat", off)
    assert web.post(f"/api/visits/{v['id']}/write").json()["detail"] == "Ollama request failed"


def test_deleted_while_the_ai_is_writing(web, monkeypatch):
    v = web.post("/api/visits", json={"story": "x"}).json()
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: db.execute("DELETE FROM visits") or json.dumps(PAGE))
    assert web.post(f"/api/visits/{v['id']}/write").status_code == 404
    assert db.rows("SELECT * FROM visits") == []


def test_on_paper(web, monkeypatch):
    printed = []
    monkeypatch.setattr(visits, "_p", lambda text, *a: printed.append(text) or _p(text, *a))
    _p = report_pdf._p
    v = web.post("/api/visits", json={"story": "secret story", "doctor": "Dr. Lee & Co", "missing": "how long?",
                                      "concern": "Pain < 1 hour", "questions": "a?\n\nb?"}).json()
    r = web.get(f"/api/visits/{v['id']}/pdf")
    assert r.content.startswith(b"%PDF") and r.headers["content-type"] == "application/pdf"
    assert printed[0].startswith("Visit prep: Test, age ") and "Dr. Lee & Co" in printed[1]
    assert printed[2:] == ["Pain < 1 hour", "1. a?", "2. b?", "• Medications: ibuprofen <200 mg>; zinc",
                           "• Allergies: not filled in"]


def test_the_ai_is_told_which_shape_to_answer_in(mv, monkeypatch):
    sent = []

    class Answer:
        status_code = 200

        def json(self):
            return {"message": {"content": "{}"}}
    monkeypatch.setattr(ollama_client.requests, "post", lambda url, json, **k: sent.append(json) or Answer())
    monkeypatch.setattr(ollama_client, "_before_load", lambda model, **k: None)
    ollama_client.chat("x", schema={"type": "object"})
    ollama_client.chat("x")
    assert sent[0]["format"] == {"type": "object"} and "format" not in sent[1]
