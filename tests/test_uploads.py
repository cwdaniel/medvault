import os
import shutil
import time

import pytest

from conftest import phantom, write_series
from medvault import app as medapp, db, importer, jobs, uploads
from medvault.profiles import store as profile_store
from people import api_client


@pytest.fixture
def recorded(monkeypatch):
    calls = []

    def fake_enqueue(pid, path, label=None, auto_analyze=None, cleanup=False, viewer=None):
        calls.append((pid, str(path), label, auto_analyze, cleanup))
        return 7

    monkeypatch.setattr(jobs, "enqueue_import", fake_enqueue)
    return calls


@pytest.fixture
def client(mv, recorded):
    return api_client()


def _batch(client):
    r = client.post("/api/uploads")
    assert r.status_code == 200, r.text
    bid = r.json()["id"]
    assert len(bid) == 32
    return bid


def _put(client, bid, path, body=b"x" * 300):
    return client.put(f"/api/uploads/{bid}/files", params={"path": path}, content=body)


def test_rules_mirror_importer(client):
    r = client.get("/api/uploads/rules").json()
    assert set(r["skip_ext"]) == importer.SKIP_EXT and set(r["skip_dirs"]) == importer.SKIP_DIRS
    assert set(r["skip_names"]) == importer.SKIP_NAMES and r["min_bytes"] == 256 == importer.MIN_BYTES


def test_post_creates_batch_folder(client, mv):
    bid = _batch(client)
    assert (mv / "incoming" / bid).is_dir()


def _whose():
    return {r["id"]: r["profile_id"] for r in db.rows("SELECT * FROM upload_batches")}


def test_a_batch_belongs_to_the_person_it_was_started_for(client):
    second = profile_store.create_profile("Second", None)
    mine, theirs = _batch(client), _batch(api_client(second))
    assert _whose() == {mine: 1, theirs: second}
    nobody = api_client()
    del nobody.headers["X-Profile"]
    assert nobody.post("/api/uploads").status_code == 400
    assert _whose() == {mine: 1, theirs: second}
    _put(client, mine, "IM1")
    for r in (api_client(second).post(f"/api/uploads/{mine}/import", json={}),
              api_client(second).delete(f"/api/uploads/{mine}"), _put(api_client(second), mine, "IM2")):
        assert r.status_code == 404


def test_a_batch_is_forgotten_when_it_is_over(client, mv):
    cancelled, old, lost, open_ = (_batch(client) for _ in range(4))
    client.delete(f"/api/uploads/{cancelled}")
    assert set(_whose()) == {old, lost, open_}
    two_days = time.time() - 2 * 86400
    os.utime(mv / "incoming" / old, (two_days, two_days))
    shutil.rmtree(mv / "incoming" / lost)
    uploads.clean_stale()
    assert set(_whose()) == {open_}
    (mv / "incoming" / open_ / "readme.bin").write_bytes(b"not dicom" * 100)
    jobs._run_import(db.new_job("import", "x", profile_id=1), str(mv / "incoming" / open_), "Up", False, True)
    assert _whose() == {}
    lost = _batch(client)
    shutil.rmtree(mv / "incoming")
    assert uploads.clean_stale() == 0 and _whose() == {}


def test_put_keeps_relative_paths(client, mv):
    bid = _batch(client)
    for p in ["SER1/IM0001", "SER2/IM0001", "Série 2/a b.dcm"]:
        r = _put(client, bid, p)
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "bytes": 300}
    root = mv / "incoming" / bid
    assert (root / "SER1" / "IM0001").read_bytes() == b"x" * 300
    assert (root / "SER2" / "IM0001").exists()
    assert (root / "Série 2" / "a b.dcm").exists()


@pytest.mark.parametrize("bad", ["", "/etc/x", "C:/x", "..\\x", "a/../../x", "a//b", "a\\b", ".queued",
                                 "../x", "a/./b"])
def test_put_rejects_unsafe_paths(client, mv, bad):
    bid = _batch(client)
    assert _put(client, bid, bad).status_code == 400
    written = [p for p in (mv / "incoming").rglob("*") if p.is_file()]
    assert written == []
    assert not (mv / "x").exists() and not (mv / "incoming" / "x").exists()


def test_put_large_body_streams(client, mv):
    bid = _batch(client)
    body = bytes([1]) + os.urandom(5 * 1024 * 1024) + bytes([2])
    r = _put(client, bid, "big/IM1", body)
    assert r.status_code == 200 and r.json()["bytes"] == len(body)
    assert (mv / "incoming" / bid / "big" / "IM1").read_bytes() == body


@pytest.mark.parametrize("bid", ["nope", "0" * 32, "A" * 32, "g" * 32, "a" * 33])
def test_unknown_or_malformed_batch_is_404(client, bid):
    assert _put(client, bid, "a").status_code == 404
    assert client.post(f"/api/uploads/{bid}/import", json={}).status_code == 404
    assert client.delete(f"/api/uploads/{bid}").status_code == 404


def test_import_hands_batch_to_import_job_with_cleanup(client, mv, recorded):
    bid = _batch(client)
    _put(client, bid, "SER1/IM1")
    r = client.post(f"/api/uploads/{bid}/import", json={"label": "CD 2026", "auto_analyze": False})
    assert r.status_code == 200, r.text
    assert r.json() == {"job": 7}
    assert recorded == [(1, str(mv / "incoming" / bid), "CD 2026", False, True)]


def test_import_label_defaults(client, recorded):
    bid = _batch(client)
    _put(client, bid, "IM1")
    client.post(f"/api/uploads/{bid}/import", json={})
    assert recorded[0][2] == "Uploaded folder"


def test_import_empty_batch_is_400(client, recorded):
    bid = _batch(client)
    assert client.post(f"/api/uploads/{bid}/import", json={}).status_code == 400
    assert recorded == []


def test_import_twice_is_409(client, recorded):
    bid = _batch(client)
    _put(client, bid, "IM1")
    assert client.post(f"/api/uploads/{bid}/import", json={}).status_code == 200
    assert client.post(f"/api/uploads/{bid}/import", json={}).status_code == 409
    assert len(recorded) == 1


def test_put_after_import_is_409(client):
    bid = _batch(client)
    _put(client, bid, "IM1")
    client.post(f"/api/uploads/{bid}/import", json={})
    assert _put(client, bid, "IM2").status_code == 409


def test_delete_batch_removes_folder(client, mv):
    bid = _batch(client)
    _put(client, bid, "SER1/IM1")
    r = client.delete(f"/api/uploads/{bid}")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert not (mv / "incoming" / bid).exists()


def test_delete_after_import_is_409(client, mv):
    bid = _batch(client)
    _put(client, bid, "IM1")
    client.post(f"/api/uploads/{bid}/import", json={})
    assert client.delete(f"/api/uploads/{bid}").status_code == 409
    assert (mv / "incoming" / bid).exists()


def test_clean_stale_removes_only_old_batches(client, mv):
    old, fresh = _batch(client), _batch(client)
    _put(client, old, "IM1")
    two_days = time.time() - 2 * 86400
    os.utime(mv / "incoming" / old, (two_days, two_days))
    assert uploads.clean_stale() == 1
    assert not (mv / "incoming" / old).exists() and (mv / "incoming" / fresh).exists()


def test_clean_stale_without_incoming_folder(mv):
    assert uploads.clean_stale() == 0


def test_import_worker_deletes_staging_folder(mv):
    # a phantom series written to the library, copied out as an "uploaded disc", then forgotten
    write_series(mv, study_uid="SUP", series_uid="UUP", study_date="20260101",
                 study_desc="CT", series_desc="AX", volume=phantom(shape=(4, 16, 16)), spacing=(1, 1, 1),
                 extra={"PatientName": None})      # so nobody is asked whose it is
    staging = mv / "incoming" / ("a" * 32)
    shutil.copytree(mv / "library", staging)
    shutil.rmtree(mv / "library")
    db.execute("DELETE FROM series")
    db.execute("DELETE FROM studies")
    jid = db.new_job("import", "x", profile_id=1)
    jobs._run_import(jid, str(staging), "Uploaded", False, True)
    assert not staging.exists()
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "done"
    assert db.one("SELECT num_files FROM series WHERE dicom_uid='UUP'") == {"num_files": 4}


def test_import_worker_deletes_staging_folder_when_nothing_found(mv):
    staging = mv / "incoming" / ("b" * 32)
    staging.mkdir(parents=True)
    (staging / "readme.bin").write_bytes(b"not dicom" * 100)
    jid = db.new_job("import", "x", profile_id=1)
    jobs._run_import(jid, str(staging), "Uploaded", False, True)
    assert not staging.exists()
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "error"


def test_import_worker_keeps_folder_without_cleanup(mv):
    src = mv / "cd"
    src.mkdir()
    jid = db.new_job("import", "x", profile_id=1)
    jobs._run_import(jid, str(src), "CD", False, False)
    assert src.exists()


def test_new_upload_also_clears_stale_batches(client, mv):
    old = _batch(client)
    two_days = time.time() - 2 * 86400
    os.utime(mv / "incoming" / old, (two_days, two_days))
    _batch(client)                                  # a long-running server still sweeps
    assert not (mv / "incoming" / old).exists()


def test_clean_stale_removes_stray_files(mv):
    (mv / "incoming").mkdir(parents=True)
    (mv / "incoming" / ("c" * 32)).write_bytes(b"")   # left by a write racing a delete
    assert uploads.clean_stale() == 1
    assert list((mv / "incoming").iterdir()) == []


def test_mark_active_never_creates_a_deleted_batch(mv):
    gone = mv / "incoming" / ("d" * 32)
    uploads._mark_active(gone)
    assert not gone.exists()
