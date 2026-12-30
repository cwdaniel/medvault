"""The journey, and records that only point to a result (the AI's answers made up)."""
import json
from datetime import date, timedelta

import pytest

from medvault import db, ollama_client
from medvault.assistant import tools
from medvault.records import journey, scores, store
from people import api_client
from test_visit_records import put

LONG = " The rest of the note is about other things, so that it is long enough to be read."
ago = lambda days: (date.today() - timedelta(days=days)).isoformat()  # noqa: E731


@pytest.fixture
def web(mv, monkeypatch):
    says, asked = {}, []

    def chat(prompt, system=None, **k):
        asked.append(prompt)
        kind = {journey.READ: "read", journey.TOPICS: "topics", journey.STORY: "story", journey.VIEW: "view", journey.CHECK: "check", journey.CHECKED: "checked"}[system]
        said = says[kind](prompt) if callable(says.get(kind)) else says.get(kind, {})
        return said if isinstance(said, str) else json.dumps(said)
    monkeypatch.setattr(ollama_client, "chat", chat)
    monkeypatch.setattr(journey, "_busy", {})
    with api_client() as c:
        c.says, c.asked = says, asked
        yield c


def seen(title, about, saw="", next="", who="office", kind="referral", days=0):
    return {"title": title, "about": about, "result": "", "saw": [{"text": saw, "quote": saw}] if saw else [],
            "next": [{"who": who, "kind": kind, "what": next, "days": days, "quote": next}] if next else []}


def make(web):
    """Dizziness, a hearing test, an ear doctor; and a cold that has nothing to do with it."""
    ids = [put("visit", ago(400), "Office Visit", "Ann Lee, MD", body="Dizzy every morning. Referral to an ear doctor. Repeat the hearing test." + LONG),
           put("procedure", ago(380), "Audiogram", "Ann Lee, MD", body="Hearing is normal on both sides." + LONG),
           put("visit", ago(300), "New patient", "Bob Ray, MD", body="Ear doctor. I suspect migraine rather than ear disease." + LONG, about=["Ear, nose and throat"]),
           put("visit", ago(200), "Office Visit", "Ann Lee, MD", body="A cold." + LONG)]
    web.says["read"] = lambda p: (seen("Dizzy spells", "Dizziness", "Dizzy every morning", "Referral to an ear doctor") if "every morning. Referral" in p else seen("Hearing test", "Dizziness") if "Audiogram" in p
                                  else seen("First visit at the ear doctor", "Migraine", "I suspect migraine", "Send the lab results to Mars") if "suspect" in p else seen("A cold", "Cold"))
    web.says["topics"] = {"topics": [{"name": "Dizziness", "names": [1, 2]}]}
    web.says["story"] = {"steps": [{"record": ids[2], "text": "The ear doctor suspects migraine.", "from": ids[1]}, {"record": ids[0], "text": "It started with dizziness.", "from": ids[2]},
                                   {"record": 999, "text": "Never happened.", "from": 0}, {"record": ids[1], "text": "The hearing test was 77% normal.", "from": ids[0]}],
                         "now": {"text": "The ear doctor sees no ear disease.", "record": ids[2]}, "open": [{"text": "Why it is worse in the morning.", "record": ids[0]}]}
    web.says["check"] = lambda p: {"answers": [{"request": 1, "record": ids[2]}]}
    journey.begin(1, own="It began with dizzy spells")
    journey.build(1)
    return ids


def test_the_story(web):
    ids = make(web)
    j = web.get("/api/records/journey").json()
    dizzy = j["topics"][0]
    assert (dizzy["name"], dizzy["count"], dizzy["first"]) == ("Dizziness", 3, ago(400))
    # in the order of the records' own dates; without the record there is none of, the number nobody wrote, and a cause that came later
    assert [(s["record"], s["from"]) for s in dizzy["steps"]] == [(ids[0], 0), (ids[2], ids[1])]
    assert "It began with dizzy spells" in next(p for p in web.asked if "numbered names" in p)
    assert [e["date"] for e in j["events"]] == sorted(e["date"] for e in j["events"])
    assert {v["name"]: v["points"][0]["quote"] for v in j["views"]} == {"Bob Ray, MD": "I suspect migraine", "Ann Lee, MD": "Dizzy every morning"}


def test_only_what_is_new_is_read_again(web):
    make(web)
    n = len(web.asked)
    journey.build(1)
    assert len(web.asked) == n
    put("visit", ago(5), "Office Visit", "Bob Ray, MD", body="Dizzy every morning. Referral elsewhere." + LONG)
    journey.build(1)
    assert sum("Take down:" in p for p in web.asked[n:]) == 1


def test_a_visit_is_not_read_again_for_what_changes_by_itself(web):
    ids = make(web)
    pill = put("medication", ago(400), "Tablets", "Ann Lee, MD", state="current", visit="v1")
    db.execute("UPDATE records SET data=json_set(data, '$.visit', 'v1') WHERE id=?", (ids[0],))
    journey.build(1)
    n = len(web.asked)
    db.execute("UPDATE records SET data=json_set(data, '$.state', 'past'), place='South Clinic' WHERE id=?", (pill,))       # it has ended
    journey.build(1)
    assert len(web.asked) == n
    # what was read before MedVault left that out isn't read again either
    some, rows = journey.events(1)
    e = next(e for e in some if e["id"] == ids[0])
    old = journey._hash(journey._written(e, *journey._texts(1), scores.pointers(rows)))
    assert old != e["gist"]["of"]
    db.execute("UPDATE records SET gist=json_set(gist, '$.of', ?) WHERE id=?", (old, ids[0]))
    journey.build(1)
    assert len(web.asked) == n and next(x for x in journey.events(1)[0] if x["id"] == ids[0])["gist"] == e["gist"]
    db.execute("UPDATE records SET body=body||' Dizzy at night too.' WHERE id=?", (ids[0],))
    journey.build(1)
    assert sum("Take down:" in p for p in web.asked[n:]) == 1


def test_what_is_still_open(web):
    ids = make(web)
    (a,) = web.get("/api/records/journey").json()["asks"]          # what isn't in the note was dropped
    assert (a["what"], a["state"], a["by"], a["who"]) == ("Referral to an ear doctor", "done", ids[2], "office")
    store.delete(ids[2])
    web.says["check"] = {"answers": []}
    journey.build(1)
    j = web.get("/api/records/journey").json()
    assert j["asks"][0]["state"] == "late" and "suspects migraine" not in json.dumps(j)
    j = web.put("/api/records/journey/asks", json={"record": a["record"], "ask": a["id"].split(":")[1], "mark": "done"}).json()
    assert (j["asks"][0]["state"], j["asks"][0]["marked"]) == ("done", True)
    assert web.put("/api/records/journey/asks", json={"record": a["record"], "ask": "x", "mark": "done"}).status_code == 400


def test_what_has_been_checked(web):
    web.says["checked"] = lambda p: {
        "causes": [{"name": "Migraine", "state": "likely", "why": "The ear doctor suspects it.", "record": at("New patient", p), "quote": "I suspect migraine"},
                   {"name": "Ear disease", "state": "out", "why": "It is 90% ruled out.", "record": at("New patient", p), "quote": "rather than ear disease"},
                   {"name": "A tumor", "state": "out", "why": "", "record": at("New patient", p), "quote": "no sign of a tumor"},          # nobody wrote that
                   {"name": "Stroke", "state": "out", "why": "", "record": 999, "quote": "I suspect migraine"}],
        "tests": [{"record": at("Audiogram", p), "looked": "Hearing loss", "showed": "Hearing is normal."}, {"record": at("New patient", p), "looked": "x", "showed": "x"}],
        "tried": [{"what": "Tablets", "came": "helped", "record": at("New patient", p), "quote": "tablets helped a lot"}]}

    def at(title, prompt):
        return int(next(x for x in prompt.splitlines() if f", {title}:" in x).split("[record ")[1].split("]")[0])
    ids = make(web)
    t = web.get("/api/records/journey").json()["topics"][0]
    # a number that isn't in the note is left out, and so is what nobody wrote
    assert [(c["name"], c["state"], c["why"], c["record"]) for c in t["checked"]["causes"]] == [("Migraine", "likely", "The ear doctor suspects it.", ids[2]), ("Ear disease", "out", "", ids[2])]
    assert t["checked"]["tried"] == [] and [(x["record"], x["looked"], x["showed"]) for x in t["tests"]] == [(ids[1], "Hearing loss", "Hearing is normal.")]
    said = journey.text(1)
    assert "Ruled out by a provider or report: Ear disease" in said and "tumor" not in said and "A provider thinks it is: Migraine" in journey.brief(1)
    store.delete(ids[2])
    assert web.get("/api/records/journey").json()["topics"][0]["checked"]["causes"] == []


def test_a_test_with_a_report_is_never_without_a_result(web):
    """Also when it belongs to a visit and the AI said nothing about it."""
    e = {"id": 1, "date": "2024-01-01", "gist": {}, "r": {"id": 1, "kind": "visit", "date": "2024-01-01", "title": "Visit", "body": "", "data": {}},
         "parts": [{"id": n, "kind": "test", "date": "2024-01-01", "title": f"Test {n}", "body": b, "data": {}} for n, b in ((2, "Both ears\nwork normally."), (3, "word " * 60), (4, ""), (5, ""))]}
    assert [(x["showed"], x["written"]) for x in journey._tests([e], None, {4})] == [("Both ears work normally.", True), ("", True), ("", True), ("", False)]


def test_the_ai_gets_it(web):
    make(web)
    said = tools.run("health_journey", {"provider": "Dr. Bob Ray"}, {"profile_id": 1})["text"]
    assert "How Bob Ray, MD sees it" in said and "How Ann Lee" not in said
    said = tools.run("health_journey", {}, {"profile_id": 1})["text"]
    assert "Where it stands: The ear doctor sees no ear disease." in said and f"{ago(200)} Ann Lee, MD: A cold" in said
    assert "sees no ear disease" in journey.brief(1)


def test_paused_deleted_and_unreadable(web):
    put("visit", ago(9), "Office Visit", "Ann Lee, MD", body="Something." + LONG)
    web.says["read"] = "not json"
    journey.begin(1)
    journey.build(1)
    assert web.get("/api/records/journey").json()["unread"] == 1
    assert web.put("/api/records/journey", json={"paused": True}).json()["paused"]
    put("visit", ago(8), "Office Visit", "Ann Lee, MD", body="Something else." + LONG)
    with pytest.raises(journey._Stop):
        journey.build(1)
    assert web.delete("/api/records/journey").status_code == 200 and not web.get("/api/records/journey").json()["on"]
    assert not db.rows("SELECT 1 FROM records WHERE gist IS NOT NULL")


def test_see_flowsheet(web):
    see = put("other", "2023-05-02", "SCREENING: See PHQ-2 or PHQ-9 flowsheet", what="Findings")
    alone = put("other", "2024-01-01", "SCREENING: See PHQ-9 flowsheet", what="Findings")
    total = put("other", "2023-05-03", "Patient Health Questionnaire 9 item (PHQ-9) total score: 12", what="Questionnaires")
    put("other", "2023-05-02", "PHQ-9 question 3: 2", what="Questionnaires")
    note = put("lab", "2023-05-02", "Hepatitis C", body="Not detected", value="See note")
    of = {r["id"]: r for r in web.get("/api/records").json()["records"]}
    assert of[see]["points_to"] == {"asked": "PHQ-2 or PHQ-9", "text": "PHQ-9: 12 of 27, moderate (2023-05-03)", "records": [total]}
    assert of[alone]["points_to"]["text"] == "" and of[note]["points_to"]["text"] == "Not detected"
    assert of[total]["score"] == "PHQ-9: 12 of 27, moderate"
    assert "PHQ-9: 12 of 27, moderate" in tools.run("read_record", {"id": see}, {"profile_id": 1})["text"]
    assert "not in the health records" in tools.run("read_record", {"id": alone}, {"profile_id": 1})["text"]


@pytest.mark.parametrize("title, says", [("PHQ-2 Total Score: 3", "PHQ-2: 3 of 6, positive screen"), ("GAD-7: 0", "GAD-7: 0 of 21, minimal"),
                                         ("PHQ-9 Total Score: 40", ""), ("PHQ-9 item 9: 0", ""), ("Weight: 9", "")])
def test_scores(title, says):
    assert scores.meaning({"title": title, "data": {}}) == says
