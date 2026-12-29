"""Browsers and people for the tests: who is signed in, whose records are open, and a person with
one of everything."""
import io
import json

import numpy as np
import SimpleITK as sitk
from fastapi.testclient import TestClient
from PIL import Image

from helpers import phantom, write_series
from medvault import app as medapp, config, db, meshes, pains, synthseg, uploads, visits, volume3d
from medvault.auth import sessions
from medvault.compare import prepare, store as compare_store
from medvault.measure import api as measure_api
from medvault.profiles import store as profile_store
from medvault.records import providers
from medvault.records import store as record_store
from medvault.tags import store as tag_store
from medvault.views import store as views_store

ADDRESS = "http://127.0.0.1:8765"
CAMERA = {"position_lps": [20.0, -90.0, 20.0], "target_lps": [20.0, 20.0, 20.0],
          "up_lps": [0.0, 0.0, 1.0], "fov_deg": 45}


def api_client(profile=1, app=medapp.app):
    """A browser with one person's records open: every request names them in X-Profile."""
    return TestClient(app, base_url=ADDRESS, headers={"X-Profile": str(profile)})


def login_client(login_id, profile=None, app=medapp.app):
    """A browser somebody has signed in with (config.LOGIN has to be on for that to matter)."""
    headers = {} if profile is None else {"X-Profile": str(profile)}
    return TestClient(app, base_url=ADDRESS, headers=headers,
                      cookies={sessions.COOKIE: sessions.create(login_id)})


def add_login(username, owner=False):
    return db.execute("INSERT INTO logins (sub, username, first_seen, last_seen, is_owner) "
                      "VALUES (?,?,1,1,?)", (f"sub-{username}", username, int(owner)))


def share(pid, login_id=None, username=""):
    """Without a login_id it waits for that username to sign in."""
    return db.execute("INSERT INTO profile_shares (profile_id, login_id, username, created_at) "
                      "VALUES (?,?,?,1)", (pid, login_id, username))


def number_from(first):
    """Every kind of record gets numbers of its own from here on (reports from first + 100, items
    from first + 200 ...), so a number looked up as the wrong kind of record finds nothing."""
    tables = ("profiles", "reports", "report_items", "compare_sets", "tags", "measurements",
              "saved_views", "captures", "chats", "jobs", "profile_shares", "visits", "pains", "records", "record_files",
              "mychart_links")
    with db.conn() as c:
        for n, table in enumerate(tables):
            c.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
            c.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?,?)", (table, first + 100 * n))


def _picture():
    out = io.BytesIO()
    Image.new("RGB", (32, 24), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def _structures(series):
    """An organ map, a brain map and the smooth surfaces of both, on the scan's own grid."""
    grid = sitk.ReadImage(str(volume3d.ensure_volume(series)))
    arr = sitk.GetArrayFromImage(grid) * 0
    arr[6:14, 6:16, 6:16] = 1
    img = sitk.GetImageFromArray(arr.astype("uint8"))
    img.CopyInformation(grid)
    for path in (volume3d.labels_path(series), synthseg.labels_path(series)):
        sitk.WriteImage(img, str(path))
    volume3d.labels_json_path(series).write_text(json.dumps({"1": "brain"}))
    synthseg.labels_json_path(series).write_text(json.dumps({"1": "Left hippocampus"}))
    synthseg.volumes_path(series).write_text(json.dumps({"structures": [], "lobes": []}))
    stamp = json.loads((volume3d.labels_path(series).parent / "volume.json").read_text())
    synthseg.meta_path(series).write_text(json.dumps({"stamp": stamp}))
    np.savez_compressed(volume3d.labels_path(series).parent / "overlay.npz", labels=arr.astype("uint8"),
                        names=["1:brain"])
    for label_map in ("body", "brain"):
        meshes.build(series, label_map)


def seed_profile(login_id, word, shared_with=None):
    """A new person of this login with one of every kind of record, `word` in every text. Returns
    their ids, and their name. The scans are real files, so every page and picture of them can be
    asked for. Without a login to share them with, the share waits for one."""
    pid = profile_store.create_profile(word, login_id, {k: f"{word} {k}" for k in db.PROFILE_KEYS})
    v = {"profile": pid, "name": word, "share": share(pid, shared_with, f"{word} friend"),
         "study": f"1.2.{pid}.1", "series": f"1.2.{pid}.1.1",
         "old_study": f"1.2.{pid}.2", "old_series": f"1.2.{pid}.2.1"}
    for study, series, date in ((v["study"], v["series"], "20250101"),
                                (v["old_study"], v["old_series"], "20240101")):
        write_series(config.DATA_DIR, study_uid=study, series_uid=series, study_date=date,
                     study_desc=f"MRI BRAIN {word}", series_desc=f"T1 MPRAGE 3D {word}",
                     volume=phantom(shape=(20, 24, 24), spacing=(2, 2, 2)), spacing=(2, 2, 2), profile_id=pid)
        db.execute("UPDATE studies SET patient_name=?, reason=?, clinical_notes=?, summary=? WHERE study_uid=?",
                   (word, word, word, f"{word} summary", study))
    study, series = v["study"], v["series"]
    db.add_finding(study, series, "vision", f"{word} finding", title="flag", image_index=0, profile_id=pid)
    db.add_finding(study, series, "totalseg", {"flags": [{"structure": "brain", "note": word}]}, profile_id=pid)
    _structures(series)
    v["compare_set"] = compare_store.create_set("brain", series, [v["old_series"]], "t1_3d", word)
    prepare.prepare_set(v["compare_set"])
    compare_store.add_compare_finding(v["compare_set"], v["old_series"], "axial", 0, f"{word} comparison")
    at = [20.0, 20.0, 20.0]
    v["tag"] = tag_store.create_tag(study_uid=study, series_uid=series, title=word, note=word,
                                    question=f"{word}?", color="#ef4444", point_lps=at,
                                    plane_normal=[0.0, 0.0, 1.0])
    v["measurement"] = measure_api._create_volume(
        series, "volume_grow", {"points_ras": [[-20.0, -20.0, 20.0]], "tolerance": 100},
        {"study_uid": study, "series_uid": series, "kind": "volume_grow", "label": word,
         "color": "#ef4444"})
    v["view"] = views_store.create_view(study_uid=study, series_uid=series, name=word, camera_json=CAMERA)
    v["capture"] = views_store.create_capture(study_uid=study, series_uid=series, width=32, height=24)
    views_store.update_capture(v["capture"], path=f"captures/{v['capture']}.png")
    views_store.capture_file(v["capture"]).parent.mkdir(exist_ok=True)
    views_store.capture_file(v["capture"]).write_bytes(_picture())
    v["report"] = compare_store.create_report(pid, word)
    v["report_item"] = compare_store.add_item(v["report"], kind="tag", tag_id=v["tag"], note=word)
    v["chat"] = db.save_turn(pid, None, [("user", f"{word} question", 1.0, None),
                                         ("assistant", f"{word} answer", 2.0, None)])
    v["pain"] = pains.add({"figure": "female", "region": "knee_front_r", "note": f"{word} pain"}, pid)["id"]
    v["visit"] = visits.create({k: f"{word} {k}" for k in visits.TEXTS}, pid)["id"]
    def keep(c, fid):
        record_store.add(c, pid, {"kind": "visit", "title": f"{word} visit", "date": "2025-01-01", "doctor": word, "place": word,
                                  "body": f"{word} said", "data": {"about": [word]}}, fid)
        providers.keep(c, pid, f"Ann {word}", "1000000001", role=word)
        c.execute("INSERT INTO provider_sites (profile_id, name, url, how) VALUES (?,?,?,?)", (pid, word, f"https://{word}.example/", "{}"))
    v["record_file"] = record_store.add_file(pid, f"{word}.txt", "txt", word, f"{word} letter".encode(), text=f"{word} letter", then=keep)
    v["mychart_state"] = f"{word}-state"
    v["mychart_link"] = db.insert_for_profile("mychart_links", {
        "profile_id": pid, "hospital": f"{word} hospital", "base": "https://hospital.example/api/FHIR/R4", "state": v["mychart_state"],
        "patient": word, "patient_name": word, "private_key": word, "status": "done", "message": "", "created_at": 1, "tried_at": 1})
    v["record"] = db.one("SELECT id FROM records WHERE profile_id=?", (pid,))["id"]
    db.execute("INSERT INTO journeys (profile_id, own, data, marks) VALUES (?,?,?,?)", (pid, f"{word} says", f'{{"topics": {{"of": "{word}", "list": []}}}}', "{}"))
    v["job"] = db.new_job("import", f"{word} disc", f"Reading {word}", profile_id=pid)
    v["upload"] = f"{pid:032x}"
    (uploads.incoming() / v["upload"]).mkdir(parents=True)
    (uploads.incoming() / v["upload"] / "IM1").write_bytes(word.encode() * 50)
    db.execute("INSERT INTO upload_batches (id, profile_id, created_at) VALUES (?,?,1)",
               (v["upload"], pid))
    return v


def dump_all_tables(leave_out=()):
    with db.conn() as c:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {n: sorted(repr(tuple(r)) for r in c.execute(f"SELECT * FROM {n}"))
                for n in names if n not in leave_out}


def stored_files():
    """Every file MedVault keeps, apart from the database."""
    return {str(p.relative_to(config.DATA_DIR)): p.stat().st_size
            for p in config.DATA_DIR.rglob("*") if p.is_file() and not p.name.startswith("medvault.db")}
