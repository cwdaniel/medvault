import sqlite3

import pytest

from medvault import config, db
from medvault.tags import store


def _tag(**kw):
    f = {"study_uid": "S1", "series_uid": "A", "title": "Whitening"}
    f.update(kw)
    db.upsert_study(f["study_uid"], profile_id=1)   # lists show only registered studies' tags
    return store.create_tag(**f)


def test_create_get_json_roundtrip(mv):
    tid = _tag(note="n", question="What is this?", color="#f80",
               plane_normal=[0, 0, 1], point_lps=[1.5, -2.25, 30.0],
               outline_lps=[[0, 0, 30], [1, 0, 30], [1, 1, 30]],
               pixel_point=[10, 12], pixel_outline=[[1, 2], [3, 4]],
               sop_instance_uid="1.2.3", frame=2, preset="brain", wc=40, ww=80)
    t = store.get_tag(tid)
    assert t["id"] == tid and t["title"] == "Whitening" and t["status"] == "open"
    assert t["plane_normal"] == [0, 0, 1]
    assert t["point_lps"] == [1.5, -2.25, 30.0]
    assert t["outline_lps"] == [[0, 0, 30], [1, 0, 30], [1, 1, 30]]
    assert t["pixel_point"] == [10, 12] and t["pixel_outline"] == [[1, 2], [3, 4]]
    assert t["sop_instance_uid"] == "1.2.3" and t["frame"] == 2
    assert t["preset"] == "brain" and t["wc"] == 40 and t["ww"] == 80
    assert t["created_at"] and t["updated_at"] == t["created_at"]
    assert store.get_tag(9999) is None
    # unset JSON columns come back as None
    assert store.get_tag(_tag())["outline_lps"] is None


def test_validation(mv):
    with pytest.raises(ValueError):
        _tag(bogus=1)
    with pytest.raises(ValueError):
        _tag(status="closed")
    with pytest.raises(ValueError):
        _tag(title="  ")
    tid = _tag()
    with pytest.raises(ValueError):
        store.update_tag(tid, status="done")
    with pytest.raises(ValueError):
        store.update_tag(tid, id=5)


def test_update_sets_updated_at(mv):
    tid = _tag()
    before = store.get_tag(tid)
    db.execute("UPDATE tags SET updated_at=1 WHERE id=?", (tid,))
    store.update_tag(tid, status="answered", answer="A cyst; harmless.",
                     outline_lps=[[0, 0, 0], [2, 0, 0], [2, 2, 0]])
    t = store.get_tag(tid)
    assert t["status"] == "answered" and t["answer"] == "A cyst; harmless."
    assert t["outline_lps"][1] == [2, 0, 0]
    assert t["updated_at"] > 1 and t["created_at"] == before["created_at"]


def test_list_filters_and_reorder(mv):
    a = _tag()
    b = _tag(study_uid="S2", series_uid="B", status="asked")
    c = _tag(series_uid="A2")
    assert [t["id"] for t in store.list_tags(1)] == [a, b, c]
    assert [t["id"] for t in store.list_tags(1, study_uid="S1")] == [a, c]
    assert [t["id"] for t in store.list_tags(1, status="asked")] == [b]
    assert [t["id"] for t in store.list_tags(1, study_uid="S1", status="open")] == [a, c]
    assert [t["id"] for t in store.tags_for_series("A")] == [a]
    store.reorder_tags(1, [c, b, a])
    assert [t["id"] for t in store.list_tags(1)] == [c, b, a]
    # reordering a study's subset keeps the other study's tag in its slot
    store.reorder_tags(1, [a, c])
    assert [t["id"] for t in store.list_tags(1)] == [a, b, c]


def test_delete_and_delete_for_study(mv):
    a, b = _tag(), _tag()
    c = _tag(study_uid="S2", series_uid="B")
    store.delete_tag(a)
    assert store.get_tag(a) is None
    assert store.delete_tags_for_study("S1") == 1
    assert store.delete_tags_for_study("S1") == 0
    assert [t["id"] for t in store.list_tags(1)] == [c]
    assert store.get_tag(b) is None


def test_report_items_kind_and_tag_id(mv):
    from medvault.compare import store as cstore
    r = cstore.create_report(1, "t")
    iid = cstore.add_item(r, set_id=1)
    row = db.one("SELECT kind, tag_id FROM report_items WHERE id=?", (iid,))
    assert row == {"kind": "compare", "tag_id": None}


def test_init_migrates_old_report_items(mv):
    # an existing database from before tags: report_items without kind / tag_id
    c = sqlite3.connect(config.DB_PATH)
    c.execute("DROP TABLE report_items")
    c.execute("DROP TABLE tags")
    c.execute("CREATE TABLE report_items (id INTEGER PRIMARY KEY AUTOINCREMENT, "
              "report_id INTEGER, set_id INTEGER, position INTEGER)")
    c.execute("INSERT INTO report_items (report_id, set_id, position) VALUES (1, 1, 0)")
    c.commit()
    c.close()
    db.init()
    db.init()  # idempotent
    assert db.one("SELECT kind, tag_id FROM report_items") == {"kind": "compare", "tag_id": None}
    assert _tag() > 0
