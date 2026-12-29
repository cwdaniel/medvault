"""What MedVault notices in new results (the AI's comparisons of reports made up)."""
import json
from datetime import date, timedelta

import pytest

from medvault import db, gpu, ollama_client
from medvault.records import sizes, store, watch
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


def line(before, now):
    row, much = sizes.side_by_side("Nodule", before, now)
    return row["before"], row["now"], row["says"], row["by"], much


def test_sizes_are_lined_up_whatever_their_order():
    assert line("3 x 5 x 8 mm", "5 x 9 x 3 mm") == ("8 × 5 × 3 mm", "9 × 5 × 3 mm", "Larger", "+1, 0, 0 mm", False)
    assert line("2.0 x 1.5 x 3.0 cm", "1.6 x 4.2 x 2.1 cm") == ("3.0 × 2.0 × 1.5 cm", "4.2 × 2.1 × 1.6 cm", "Larger", "+1.2, +0.1, +0.1 cm", True)
    assert line("5 x 3 x 8 mm", "0.8 cm x 0.5 cm x 0.3 cm") == ("0.8 × 0.5 × 0.3 cm", "0.8 × 0.5 × 0.3 cm", "Same", "", False)
    assert line("1.0 x 0.5 cm", "0.9 by 0.6 cm") == ("1.0 × 0.5 cm", "0.9 × 0.6 cm", "Changed", "-0.1, +0.1 cm", False)
    assert line("about 12 mm", "9 mm") == ("about 12 mm", "9 mm", "Smaller", "-3 mm", True)
    assert line("solid, 4 x 6 mm", "6 x 4 mm")[2] == "Same" and line("4 x 6 mm", "4 x 6 x 5 mm")[2:] == ("Changed", "", False)
    assert line("4 x 6", "4 x 7 mm")[2:] == ("Changed", "", False)         # no unit: nothing to work out
    assert line("60 %", "55%")[2:4] == ("Lower", "-5%") and line("72 bpm", "88 bpm")[2:4] == ("Higher", "+16 bpm")
    assert line("Clear", "clear")[2] == "Same" and line("Sinus rhythm", "Fibrillation")[2] == "Changed" and line("", "3 mm")[2:] == ("", "", False)
    assert sizes.copied("0.70 x 1 cm", "It is 1.0 x .7 cm.") and not sizes.copied("7 mm", "It is 0.7 cm.")


def compared(monkeypatch, old, new, **says):
    """The notice about two ultrasounds, the AI's answer made up."""
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: json.dumps({"changed": True, "what": "Something is larger.", "items": [], **says}))
    db.execute("DELETE FROM records")
    before = put("test", 300, "US NECK", old)
    put("test", 2, "US NECK", new)
    watch.look(1)
    return next(iter(watch.news(1)), None), before


def item(name, before, now):
    return {"name": name, "before": before, "now": now}


def test_two_reports_are_put_side_by_side(web, monkeypatch):
    old, new = "Lobe 2.0 x 1.5 x 3.0 cm. Nodule 3 x 5 x 8 mm, TR3.", "Lobe 1.6 x 4.2 x 2.1 cm. Nodule 5 x 8 x 3 mm, TR3."
    lobe, nodule = item("Lobe", "2.0 x 1.5 x 3.0 cm", "1.6 x 4.2 x 2.1 cm"), item("Nodule", "3 x 5 x 8 mm", "5 x 8 x 3 mm")
    n, before = compared(monkeypatch, old, new, items=[lobe, nodule, item("Score", "TR3", "TR3")])
    assert n["text"] == f"Lobe: larger (+1.2, +0.1, +0.1 cm). Compared with {day(300)}." and n["old"] == {"id": before, "date": day(300)}
    assert [(r["name"], r["says"]) for r in n["rows"]] == [("Lobe", "Larger"), ("Nodule", "Same"), ("Score", "Same")]
    # the AI took another order for a change; it didn't see that something has grown; it made a number up
    assert compared(monkeypatch, old, new, items=[nodule])[0] is None
    assert compared(monkeypatch, old, new, items=[lobe], changed=False)[0]["rows"][0]["says"] == "Larger"
    n, _ = compared(monkeypatch, old, new, items=[nodule, item("Lobe", "2.0 x 1.5 x 3.0 cm", "9.9 x 4.2 x 2.1 cm")])
    assert [r["name"] for r in n["rows"]] == ["Nodule"] and n["text"].startswith("Something is larger.")
    n, _ = compared(monkeypatch, "Clear.", "Fluid.", items=[item("Lungs", "Clear", "Fluid"), item("Heart", "", "Large")])
    assert n["text"] == f"Lungs: Fluid, before Clear. Heart: Large, not mentioned before. Compared with {day(300)}."


def test_an_older_notice_is_put_side_by_side_too(web, monkeypatch):
    n, _ = compared(monkeypatch, "Clear.", "Fluid.")
    db.execute("UPDATE records SET data=json_remove(data, '$.notice.rows') WHERE id=?", (n["id"],))
    watch._again()
    assert [x["id"] for x in web.news()] == [n["id"]]           # it stays until the new one is there
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: json.dumps({"changed": True, "what": "", "items": [item("Lungs", "Clear", "Fluid")]}))
    watch.look(1)
    assert web.news()[0]["rows"][0]["now"] == "Fluid"
    watch._again()
    assert not db.rows("SELECT 1 FROM records WHERE looked=0")   # once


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
