"""An EKG is one thing, however a hospital sends its values, and so are the tests of a panel."""
import pytest

from medvault import db
from medvault.records import context, ekg, store
from test_records import web  # noqa: F401


def put(kind, title, date, body="", place="North", id="", **data):
    with db.conn() as c:
        store.add(c, 1, {"kind": kind, "title": title, "date": date, "doctor": "", "place": place, "body": body, "id": id or f"{title}{date}", "data": data})


def test_one_ekg_from_everywhere(web):  # noqa: F811
    put("lab", "P-R Interval", "2023-01-05", value="150", unit="ms", panel="EKG 12-LEAD")
    put("test", "ECG 12 lead", "2024-02-06", "Sinus rhythm.\n\n## Measurements\n- PR Interval: 160 msec (normal 120 - 200)\n- Q-T Interval: 380 ms\n- Comment: none")
    put("test", "Electrocardiogram", "2025-03-07", "Vent. rate 71 BPM\nPR interval 210 ms\nQRS duration 92 ms\nQT/QTc 384/417 ms\nP-R-T axes 45 -10 30\nThe QTc has gone up by 12 ms.", place="South")
    put("other", "PR Interval: 170 ms", "2026-04-08", "Reference range: low: 120 ms, high: 200 ms", id="Observation/a", what="Findings")
    put("other", "Heart Rate: 66 /min", "2026-04-08", id="Observation/b", what="Findings")
    put("other", "Pain score: 3", "2026-04-08", id="Observation/c", what="Findings")
    got = web.get("/api/records").json()
    by = {m["id"]: m for m in [*got["records"], *got["measures"]]}
    tests = {t["name"]: [by[i]["data"]["value"] for i in t["plot"]] for t in got["tests"]}
    assert tests == {"Ventricular rate": ["71", "66"], "PR interval": ["150", "160", "210", "170"], "QRS duration": ["92"], "QTc interval": ["417"], "QT interval": ["380", "384"],
                     "P axis": ["45"], "R axis": ["-10"], "T axis": ["30"]}
    assert [t["name"] for t in got["tests"]] == [n for n in ekg.ORDER if n in tests] and {t["panel"] for t in got["tests"]} == {"EKG"} and all(t["about"] for t in got["tests"])
    last = by[next(t for t in got["tests"] if t["name"] == "PR interval")["points"][-1]]
    assert (last["data"]["low"], last["data"]["high"], last["data"]["flag"], by[last["of"]]["title"]) == (120, 200, "normal", "PR Interval: 170 ms")
    told = context.history(1, "ecg")
    assert len(told) == 8 and all(p["id"] > 0 for t in told for p in t["points"]) and [t["name"] for t in context.history(1, "qtc interval")] == ["QTc interval"]


def test_panels_have_one_name(web):  # noqa: F811
    put("lab", "Hemoglobin", "2024-01-01", value="14", unit="g/dL", panel="CBC WITH DIFFERENTIAL")
    put("lab", "Hemoglobin", "2025-01-01", value="14.2", unit="g/dL", panel="Complete Blood Count")
    put("lab", "Zinc", "2025-01-01", value="80", unit="ug/dL", panel="TRACE METALS")
    put("lab", "Copper", "2025-01-01", value="90", unit="ug/dL", panel="Trace metals")
    put("lab", "PR3 antibody", "2025-01-01", value="0.2")
    put("vital", "Pulse", "2025-01-01", value="70", unit="/min")
    put("other", "PHQ-9 total score: 4", "2025-01-01", id="Observation/q", what="Questionnaires")
    panels = {t["name"]: t["panel"] for t in web.get("/api/records").json()["tests"]}
    assert panels["Copper"] == panels["Zinc"] and panels["Copper"].lower() == "trace metals"
    assert {k: v for k, v in panels.items() if k not in ("Copper", "Zinc")} == {"Hemoglobin": "Blood count", "PR3 antibody": "", "Pulse": "Vital signs", "PHQ-9": "Questionnaires"}


@pytest.mark.parametrize("text, found", [
    ("QTc 430", [("QTc interval", "430", "ms")]), ("QTc calculation (Bezet): 430 ms", [("QTc interval", "430", "ms")]), ("PR has increased 20 ms", []), ("R axis: -30 degrees", [("R axis", "-30", "degrees")]), ("", [])])
def test_only_numbers_that_belong_to_a_name(text, found):
    assert ekg.read(text) == found
