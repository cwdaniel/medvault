from helpers import add_scans
from medvault import db
from medvault.compare import store


def test_set_roundtrip(mv):
    add_scans("R", "E1")
    sid = store.create_set("brain", "R", ["E1"], "same", "flair")
    s = store.get_set(sid)
    assert s["reference_series_uid"] == "R"
    assert s["members"][0]["series_uid"] == "E1"
    assert s["members"][0]["status"] == "queued"


def test_reorder_items(mv):
    r = store.create_report(1, "t")
    a, b, c = (store.add_item(r, set_id=1, mode="side") for _ in range(3))
    store.reorder_items(r, [c, a, b])
    assert [i["id"] for i in store.get_report(r)["items"]] == [c, a, b]


def test_delete_report_deletes_items(mv):
    r = store.create_report(1, "t")
    store.add_item(r, set_id=1)
    store.delete_report(r)
    assert store.get_report(r) is None
    assert db.rows("SELECT * FROM report_items") == []
