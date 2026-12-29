"""What MedVault notices in new results (the AI's comparisons of reports made up)."""
import json
from datetime import date, timedelta

import pytest

from medvault import db, gpu, ollama_client
from medvault.records import store, watch
from people import api_client


def day(ago):
    return (date.today() - timedelta(days=ago)).isoformat()


def put(kind, ago, title, body="", pid=1, **data):
    with db.conn() as c:
        store.add(c, pid, {"kind": kind, "date": day(ago), "title": title, "doctor": "", "place": "North", "body": body, "data": data})
        return c.execute("SELECT MAX(id) FROM records").fetchone()[0]


def lab(ago, value, title="LDL", range="0 - 130", unit="mg/dL", **more):
    return put("lab", ago, title, value=value, range=range, unit=unit, **more)


@pytest.fixture
def web(mv, monkeypatch):
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: pytest.fail("no AI for numbers"))
    with api_client() as c:
        c.news = lambda: c.get("/api/records/news").json()
        yield c


def told(*results, **about):
    """The title of the notice about the last of these results, in the order they came in."""
    db.execute("DELETE FROM records")
    for n, value in enumerate(results):
        lab(300 * (len(results) - n - 1) + 1, value, **about)
    watch.look(1)
    return next((n["title"] for n in watch.news(1)), None)


def test_an_increase_is_noticed_once(web):
    lab(400, "100")
    watch.look(1)
    assert web.news() == []         # years old: no news
    new = lab(1, "142")
    watch.look(1)
    n, = web.news()
    assert n == {"id": new, "kind": "lab", "date": day(1), "place": "North", "read_by_ai": False, "title": "Noticed an increase in LDL", "dir": "up",
                 "text": f"142 mg/dL on {day(1)}. Up from 100 on {day(400)}. High for the first time here. Normal: 0 - 130."}
    assert web.post("/api/records/news/seen", json={"record_ids": [new]}).json() == {"ok": True}
    watch.look(1)
    assert web.news() == [] and store.get(new)["data"]["notice"]["title"] == n["title"]
    assert web.post("/api/records/news/seen", json={"record_ids": "x"}).status_code in (400, 404)


def test_what_is_worth_a_notice(web):
    assert told("100", "104") is None                                   # within its normal range, a small step
    assert told("55", "125") == told("90", "105", "124") == "Noticed an increase in LDL"       # a big step; three in a row
    assert told("125", "55") == "Noticed a decrease in LDL"
    assert told("150", "152") is None and told("150", "190") == "Noticed an increase in LDL"   # already high: only if it goes on
    assert told("150", "110") == "LDL is back in the normal range"
    assert told("150") == "LDL is above the normal range" and told("100") is None
    assert told("100", "126", range="") == "Noticed an increase in LDL" and told("100", "120", range="") is None
    assert told("0.0", "0.1", title="Basophils", range="0.0 - 0.2") is None      # one step of the last digit
    assert told("Negative", "Positive", range="", flag="") is None


def test_words_the_lab_marks_are_noticed(web):
    lab(100, "Negative", "Strep", "", "", flag="normal")
    lab(1, "Positive", "Strep", "", "", flag="abnormal")
    watch.look(1)
    n, = web.news()
    assert n["title"] == "Noticed a change in Strep" and n["text"] == f"Positive on {day(1)}. Before: Negative on {day(100)}."


def test_a_changed_ekg_is_noticed(web, monkeypatch):
    asked, says = [], {"changed": True, "what": "The new one says atrial fibrillation; the earlier one said normal rhythm."}
    monkeypatch.setattr(ollama_client, "chat", lambda prompt, **k: asked.append((prompt, k)) or json.dumps(says))
    put("test", 500, "ECG 12-lead", "Older one")
    put("test", 200, "Electrocardiogram", "Normal sinus rhythm.")
    put("test", 100, "Holter monitor ECG", "24 hours")
    new = put("test", 2, "EKG 12 LEAD", "Atrial fibrillation.")
    put("test", 2, "XR KNEE", "No fracture.")            # the first of its kind
    watch.look(1)
    n, = web.news()
    assert (n["id"], n["title"], n["by_ai"]) == (new, "Noticed a change in EKG 12 LEAD", True)
    assert n["text"] == f"{says['what']} Compared with {day(200)}."
    (prompt, how), = asked
    assert "Normal sinus rhythm" in prompt and "Atrial fibrillation" in prompt and "Older one" not in prompt and "24 hours" not in prompt
    assert how["schema"] is watch.SCHEMA


@pytest.mark.parametrize("answer", ['{"changed": false, "what": "Same"}', '{"changed": true, "what": ""}', '{"chan'])
def test_no_change_or_no_answer_says_nothing(web, monkeypatch, answer):
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: answer)
    put("test", 200, "EKG", "Normal.")
    put("test", 2, "EKG", "Normal rhythm.")
    watch.look(1)
    assert web.news() == [] and not db.rows("SELECT 1 FROM records WHERE looked=0")


def test_without_the_ai_a_report_waits_and_the_numbers_do_not(web, monkeypatch):
    def off(*a, **k):
        raise ollama_client.OllamaError("off")
    monkeypatch.setattr(ollama_client, "chat", off)
    put("test", 200, "EKG", "Normal.")
    ekg = put("test", 2, "EKG", "Fast.")
    lab(300, "100")
    lab(1, "142")
    watch.look(1)
    assert [n["title"] for n in web.news()] == ["Noticed an increase in LDL"]
    assert [r["id"] for r in db.rows("SELECT id FROM records WHERE looked=0")] == [ekg]

    def full(*a, wait=True, **k):       # no room on the graphics card: then without waiting for it
        if wait:
            raise gpu.GpuBusy("full")
        return '{"changed": true, "what": "Faster."}'
    monkeypatch.setattr(ollama_client, "chat", full)
    watch.look(1)
    assert "Noticed a change in EKG" in [n["title"] for n in web.news()]


def test_a_number_put_right_by_hand_is_looked_at_again(web):
    lab(300, "100")
    new = lab(1, "1420")
    watch.look(1)
    assert len(web.news()) == 1
    web.put(f"/api/records/{new}", json={"data": {"value": "102", "unit": "mg/dL", "range": "0 - 130", "flag": ""}})
    watch.look(1)
    assert web.news() == []


def test_results_that_come_in_wake_the_watcher(web):
    watch._wake.clear()
    web.post("/api/records", json={"kind": "lab", "title": "LDL", "date": day(1), "data": {"value": "150", "range": "0 - 130"}})
    assert watch._wake.is_set()
    watch.look(1)
    assert [n["title"] for n in web.news()] == ["LDL is above the normal range"]
