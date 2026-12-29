"""Where it hurts: marked on a body, on the page for the doctor, and known to the AI (its answers made up)."""
import json
import struct
from datetime import date
from pathlib import Path

import pytest

from medvault import analysis, db, ollama_client, pains, visits
from medvault.profiles import store as profile_store
from people import api_client
from test_visits import PAGE

KNEE = {"figure": "female", "region": "knee_front_r", "spot": {"p": [-0.092, 0.46, 0.05], "n": [0, 0, 1]}, "level": 6,
        "types": ["Sharp"], "since": "2026-11-20", "often": "Comes and goes", "note": "Worse on\nstairs"}
GLB = Path(__file__).resolve().parent.parent / "web" / "public" / "body"


@pytest.fixture
def web(mv, monkeypatch):
    with api_client() as c:
        c.asked = []
        monkeypatch.setattr(ollama_client, "chat", lambda prompt, **k: c.asked.append(prompt) or json.dumps(PAGE))
        yield c


def test_a_pain_and_how_it_changes(web):
    p = web.post("/api/pains", json=KNEE).json()
    today = date.today().isoformat()
    assert p["text"] == "Right knee: 6 of 10 (moderate); sharp; since about 2026-11-20; comes and goes; Worse on stairs" and p["levels"] == {today: 6}
    db.execute("UPDATE pains SET levels=? WHERE id=?", (json.dumps({"2026-12-01": 3}), p["id"]))
    p = web.put(f"/api/pains/{p['id']}", json={"level": 8}).json()
    assert p["text"].startswith("Right knee: 8 of 10 (severe), was 3 on 2026-12-01;") and p["levels"] == {"2026-12-01": 3, today: 8} and p["spot"] == KNEE["spot"]
    assert "Where it hurts now" in analysis.patient_context(1) and "Right knee: 8 of 10" in analysis.records_context(1)
    assert web.put(f"/api/pains/{p['id']}", json={"ended": True}).json()["text"].endswith(f"gone since {today}")
    assert pains.current(1) == [] and "Right knee" not in analysis.patient_context(1) and len(web.get("/api/pains").json()["pains"]) == 1
    assert web.delete(f"/api/pains/{p['id']}").json() == {"ok": True} and web.get("/api/pains").json()["pains"] == []


@pytest.mark.parametrize("wrong", [{"region": "tail"}, {"figure": "cat"}, {"level": 11}, {"level": True}, {"level": "5"}, {"types": "Sharp"}, {"since": "yesterday"},
                                   {"spot": {"p": [1, 2], "n": [0, 0, 1]}}, {"spot": {"p": [1, 2, "x"], "n": [0, 0, 1]}}, {"spot": {"p": [9, 0, 0], "n": [0, 0, 1]}}, {"spot": 5}, {"note": 5}])
def test_what_cannot_be(web, wrong):
    assert web.post("/api/pains", json={**KNEE, **wrong}).status_code == 400 and not db.rows("SELECT 1 FROM pains")


def test_the_figure_is_the_persons(web):
    assert web.get("/api/pains").json()["figure"] == "female"
    web.post("/api/pains", json={"figure": "male", "region": "nose"})
    assert web.get("/api/pains").json()["figure"] == "male"
    profile_store.set_info(1, {"sex": "female"})
    assert web.get("/api/pains").json()["figure"] == "female"


def test_it_is_on_the_page_for_the_doctor(web):
    web.post("/api/pains", json=KNEE)
    web.post("/api/pains", json={"figure": "male", "region": "back_lower_l"})      # chosen from the list: no exact spot
    v = web.post("/api/visits", json={}).json()
    assert v["with_pains"] is True and [p["name"] for p in v["pains"]] == ["Right knee", "Left lower back"]
    assert web.post(f"/api/visits/{v['id']}/write").status_code == 200          # there is enough to write about without a story
    assert "Right knee: 6 of 10" in web.asked[0] and "their own left and right" in web.asked[0]
    with_them = web.get(f"/api/visits/{v['id']}/pdf").content
    assert with_them.startswith(b"%PDF")
    assert web.put(f"/api/visits/{v['id']}", json={"with_pains": False}).json()["with_pains"] is False
    assert len(web.get(f"/api/visits/{v['id']}/pdf").content) < len(with_them)
    web.put(f"/api/visits/{v['id']}", json={"story": "x"})
    web.post(f"/api/visits/{v['id']}/write")
    assert "Right knee" not in web.asked[1]


def test_left_and_right_are_the_patients_own():
    for figure in pains.FIGURES:
        raw = (GLB / f"body-{figure}.glb").read_bytes()
        n = struct.unpack("<I", raw[12:16])[0]
        g = json.loads(raw[20:20 + n])
        assert not [x for x in g["nodes"] if x.get("matrix") not in (None, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]) or "translation" in x or "rotation" in x or "scale" in x]
        seen = set()
        for node in g["nodes"]:
            if "mesh" not in node:
                continue
            at = g["accessors"][g["meshes"][node["mesh"]]["primitives"][0]["attributes"]["POSITION"]]
            x, side = (at["min"][0] + at["max"][0]) / 2, node["name"][-2:]
            seen.add(node["name"])
            assert side not in ("_l", "_r") or (x > 0) == (side == "_l"), node["name"]       # the figure looks at us along +z
        assert seen == set(pains.AREAS[figure])
        for side, sign in (("front", 1), ("back", -1)):
            for area, lines in pains._shapes(figure, side).items():
                x = max(lines, key=len)[::2]
                assert area in pains.AREAS[figure] and (area[-2:] not in ("_l", "_r") or ((sum(x) / len(x) > pains.W / 2) == (area.endswith("_l") == (sign == 1)))), (side, area)
    spot = {**KNEE, "spot": {"p": [-0.092, 0.46, 0.05], "n": [0, 0, 1]}}
    side, x, y = pains._where(spot, "female")
    knee = pains._shapes("female", "front")["knee_front_r"][0]
    assert side == "front" and min(knee[::2]) < x < max(knee[::2]) and min(knee[1::2]) < y < max(knee[1::2])


def test_questions_from_what_is_marked(web, monkeypatch):
    def add(kind, title, body, day="2026-05-01"):
        return web.post("/api/records", json={"kind": kind, "title": title, "body": body, "date": day}).json()["id"]
    mri, eyes, _ = add("test", "MRI lower extremity", "Small tear of the medial meniscus."), add("visit", "Eye exam", "All fine."), add("visit", "Knee check", "Planned", "2099-01-01")
    asked = []
    answer = [{"question": "Did the tear get bigger?", "why": "The MRI showed one", "when": "visit", "record": mri}, {"question": "Is it an emergency?", "why": "It is a 6", "when": "soon", "record": 0},
              {"question": "And my eyes?", "why": "-", "when": "message", "record": eyes}]
    monkeypatch.setattr(ollama_client, "chat", lambda prompt, **k: asked.append(prompt) or json.dumps({"questions": answer}))
    assert web.post("/api/records/questions", json={"pains": True}).status_code == 400 and not asked      # nothing is marked
    web.post("/api/pains", json=KNEE)
    got = web.post("/api/records/questions", json={"pains": True}).json()["list"]
    assert [(q["question"], q["record"]) for q in got] == [("Is it an emergency?", None), ("Did the tear get bigger?", mri), ("And my eyes?", None)]
    assert "- Right knee: 6 of 10" in asked[0] and "medial meniscus" in asked[0] and "Eye exam" not in asked[0] and "Knee check" not in asked[0]


def test_every_area_has_words_for_the_records():
    assert all(pains.words(region) for areas in pains.AREAS.values() for region in areas)
    assert "retina" in pains.words("eye_l") and "arm" in pains.words("upperarm_back_r") and "lumbar" in pains.words("back_lower_l")
