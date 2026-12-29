"""Giving a scan to somebody else, and the command for whoever runs the server."""
import pytest

from medvault import admin, db
from medvault.compare import store as compare_store
from medvault.measure import store as measure_store
from medvault.profiles import store as profile_store
from medvault.tags import store as tag_store
from people import add_login, api_client


def test_moving_a_scan(mv):
    emma = profile_store.create_profile("Emma", None)
    for uid in ("1", "2"):
        db.upsert_study(uid, profile_id=1)
        db.upsert_series(f"{uid}.1", uid, "", modality="MR")
    db.execute("UPDATE studies SET summary='takes lisinopril'")
    for kind in ("vision", "totalseg"):
        db.add_finding("1", "1.1", kind, "x", profile_id=1)
    tag = tag_store.create_tag(study_uid="1", series_uid="1.1", title="t")
    source = db.execute("INSERT INTO measurements (study_uid, series_uid) VALUES ('1', '1.1')")
    copy = db.execute("INSERT INTO measurements (study_uid, series_uid, source_measurement_id) VALUES ('2', '2.1', ?)", (source,))
    compare = compare_store.create_set("brain", "2.1", ["1.1"], "t1", "x")
    report = compare_store.create_report(1, "r")
    compare_store.add_item(report, kind="tag", tag_id=tag)
    with api_client(1) as web:
        assert web.post("/api/studies/1/move", json={}).status_code == 400
        assert web.post("/api/studies/1/move", json={"profile_id": 99}).status_code == 404
        assert web.post("/api/studies/1/move", json={"profile_id": emma}).json() == {"ok": True}
        assert [s["study_uid"] for s in web.get("/api/studies").json()] == ["2"]
    assert db.one("SELECT profile_id, summary FROM studies WHERE study_uid='1'") == {"profile_id": emma, "summary": None}
    assert [f["kind"] for f in db.rows("SELECT kind FROM findings")] == ["totalseg"]
    assert tag_store.get_tag(tag) and not compare_store.get_set(compare)
    assert compare_store.get_report(report)["items"] == []
    assert measure_store.get(copy)["source_measurement_id"] is None
    assert db.one("SELECT summary FROM studies WHERE study_uid='2'")["summary"] == "takes lisinopril"


def test_the_server_command(mv, capsys):
    old, anna = add_login("old", owner=True), add_login("anna")
    emma = profile_store.create_profile("Emma", old)
    admin.main(["give", "Emma", "Anna"])
    admin.main(["owner", "anna"])
    admin.main(["list"])
    p = profile_store.get_profile(emma)
    assert p["creator_login_id"] == anna and p["reassigned_at"]
    assert db.rows("SELECT id FROM logins WHERE is_owner=1") == [{"id": anna}]
    assert "Emma  belongs to anna" in capsys.readouterr().out
    for wrong in ([], ["give", "Emma"], ["give", "Nobody", "anna"], ["owner", "nobody"]):
        with pytest.raises(SystemExit):
            admin.main(wrong)
