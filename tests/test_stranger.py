"""The stranger test: whoever isn't allowed to see somebody's records gets nothing of them, from
any endpoint, however they ask.

Two people with a full set of real records each. Every endpoint is called with the first one's
ids by logins that may not see them, and has to answer exactly as if those records didn't exist.
An endpoint missing from CASES fails test_every_route_has_a_case."""
import shutil
import uuid
from types import SimpleNamespace

import pytest
import SimpleITK as sitk
from fastapi import routing

from conftest import phantom, write_series
from medvault import analysis, app as medapp, config, db, imaging, jobs, ollama_client, synthseg
from medvault.compare import prepare
from medvault.mychart import epic, sync as mychart
from medvault.profiles import guard
from medvault.profiles.disc import Patient
from medvault.profiles.guard import MULTI_PROFILE, PUBLIC_ROUTES, SIGNED_IN_ONLY
from medvault.records import pages, providers, public, sites
from people import (CAMERA, add_login, api_client, dump_all_tables, login_client, number_from, seed_profile,
                    share, stored_files)

NOT_FOUND = {"detail": "Not found", "error": "Not found"}
SECRET = "quimby"      # in every text of the person whose records these are
OTHER = "zephyr"       # ... and of the stranger's own
POINT = {"points_ras": [[-20.0, -20.0, 20.0]], "tolerance": 100}
STRANGERS = ("never", "taken away")     # never had access; had it, and it was taken away


# ---- every endpoint, called properly with the ids of `v` -------------------------------------

def _path(**names):
    """{"uid": "series"}: the address's uid is v["series"]. Anything else is itself."""
    return lambda v: {"path": {k: v[n] if n in IDS else n for k, n in names.items()}}


def _ask(names, **parts):
    return lambda v: {**_path(**names)(v), **{k: f(v) for k, f in parts.items()}}


IDS = ("profile", "study", "series", "old_study", "old_series", "compare_set", "tag", "measurement",
       "view", "capture", "report", "report_item", "chat", "job", "upload", "share", "visit", "pain",
       "record", "record_file", "mychart_link", "mychart_state")
SERIES, STUDY, SET, PERSON = {"uid": "series"}, {"uid": "study"}, {"set_id": "compare_set"}, {"pid": "profile"}
EARLIER = {"params": lambda v: {"earlier": v["old_series"], "i": 5}}
PNG = {"content": lambda v: PICTURE, "headers": lambda v: {"content-type": "image/png"}}
PICTURE = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0\0\0\x08\0\0\0\x08" + b"\0" * 40

CASES = {
    ("GET", "/api/studies"): lambda v: {},
    ("GET", "/api/studies/{uid}"): _path(**STUDY),
    ("PUT", "/api/studies/{uid}/details"): _ask(STUDY, json=lambda v: {"reason": "x"}),
    ("POST", "/api/studies/{uid}/move"): _ask(STUDY, json=lambda v: {"profile_id": v["profile"]}),
    ("DELETE", "/api/studies/{uid}"): _path(**STUDY),
    ("GET", "/api/profile"): lambda v: {},
    ("PUT", "/api/profile"): lambda v: {"json": {"allergies": "x"}},
    ("GET", "/api/chats"): lambda v: {},
    ("GET", "/api/chats/{conv_id}"): _path(conv_id="chat"),
    ("DELETE", "/api/chats/{conv_id}"): _path(conv_id="chat"),
    ("POST", "/api/chat"): lambda v: {"json": {"conv_id": v["chat"], "message": "hi"}},
    ("GET", "/api/jobs"): lambda v: {},
    ("GET", "/api/mychart"): lambda v: {},
    ("GET", "/api/mychart/hospitals"): lambda v: {},
    ("GET", "/api/mychart/setup"): lambda v: {},
    ("PUT", "/api/mychart/setup"): lambda v: {"json": {"sandbox": ""}},
    ("POST", "/api/mychart/connect"): lambda v: {"json": {"hospital": "none"}},
    ("POST", "/api/mychart/finish"): lambda v: {"json": {"state": v["mychart_state"], "code": "c"}},
    ("POST", "/api/mychart/{link_id}/fetch"): _path(link_id="mychart_link"),
    ("DELETE", "/api/mychart/{link_id}"): _path(link_id="mychart_link"),
    ("GET", "/api/mychart/{link_id}/fhir/{path:path}"): _path(link_id="mychart_link", path="Goal"),
    ("GET", "/api/records"): lambda v: {},
    ("POST", "/api/records"): lambda v: {"json": {"kind": "visit", "title": "x"}},
    ("GET", "/api/records/providers"): lambda v: {},
    ("PUT", "/api/records/providers"): lambda v: {"json": {"key": f"ann {v.get('name', '')}".lower(), "npi": ""}},
    ("POST", "/api/records/providers/look-up"): lambda v: {"json": {"states": ["OH", "KY"]}},
    ("GET", "/api/records/providers/pages"): lambda v: {},
    ("POST", "/api/records/providers/pages"): lambda v: {"json": {"key": f"ann {v.get('name', '')}".lower()}},
    ("GET", "/api/records/providers/sites"): lambda v: {},
    ("POST", "/api/records/providers/sites"): lambda v: {"json": {"url": "north.example"}},
    ("DELETE", "/api/records/providers/sites"): lambda v: {"params": {"url": f"https://{v.get('name', '')}.example/"}},
    ("POST", "/api/records/providers/public"): lambda v: {"json": {"key": f"ann {v.get('name', '')}".lower()}},
    ("GET", "/api/records/news"): lambda v: {},
    ("GET", "/api/records/journey"): lambda v: {},
    ("PUT", "/api/records/journey"): lambda v: {"json": {"paused": True}},
    ("DELETE", "/api/records/journey"): lambda v: {},
    ("PUT", "/api/records/journey/asks"): lambda v: {"json": {"record": v["record"], "ask": "00000000", "mark": "done"}},
    ("POST", "/api/records/news/seen"): lambda v: {"json": {"record_ids": [v["record"]]}},
    ("POST", "/api/records/questions"): lambda v: {"json": {"record_ids": [v["record"]]}},
    ("POST", "/api/records/{record_id}/questions"): _path(record_id="record"),
    ("GET", "/api/records/{record_id}"): _path(record_id="record"),
    ("PUT", "/api/records/{record_id}"): _ask({"record_id": "record"}, json=lambda v: {"body": "x"}),
    ("DELETE", "/api/records/{record_id}"): _path(record_id="record"),
    ("POST", "/api/records/files"): lambda v: {"content": b"hello", "params": {"name": "a.txt"}},
    ("GET", "/api/records/files/{file_id}"): _path(file_id="record_file"),
    ("DELETE", "/api/records/files/{file_id}"): _path(file_id="record_file"),
    ("POST", "/api/records/files/{file_id}/read"): _path(file_id="record_file"),
    ("POST", "/api/records/files/{file_id}/checked"): _path(file_id="record_file"),
    ("GET", "/api/pains"): lambda v: {},
    ("POST", "/api/pains"): lambda v: {"json": {"figure": "male", "region": "nose"}},
    ("PUT", "/api/pains/{pain_id}"): _ask({"pain_id": "pain"}, json=lambda v: {"level": 3}),
    ("DELETE", "/api/pains/{pain_id}"): _path(pain_id="pain"),
    ("GET", "/api/visits"): lambda v: {},
    ("POST", "/api/visits"): lambda v: {"json": {"story": "x"}},
    ("GET", "/api/visits/for/{record_id}"): _path(record_id="record"),
    ("POST", "/api/visits/for/{record_id}"): _path(record_id="record"),
    ("GET", "/api/visits/{visit_id}"): _path(visit_id="visit"),
    ("PUT", "/api/visits/{visit_id}"): _ask({"visit_id": "visit"}, json=lambda v: {"concern": "x"}),
    ("DELETE", "/api/visits/{visit_id}"): _path(visit_id="visit"),
    ("POST", "/api/visits/{visit_id}/write"): _path(visit_id="visit"),
    ("GET", "/api/visits/{visit_id}/pdf"): _path(visit_id="visit"),
    ("POST", "/api/import"): lambda v: {"json": {"path": str(config.DATA_DIR), "auto_analyze": False}},
    ("POST", "/api/imports/{job_id}/answer"):
        _ask({"job_id": "job"}, json=lambda v: {"answers": {"p1": v["profile"], "p2": None}}),
    ("POST", "/api/analyze"): lambda v: {"json": {"study_uid": v["study"], "series_uids": [v["series"]],
                                                  "steps": ["vision"]}},
    ("POST", "/api/ask"): lambda v: {"json": {"series_uid": v["series"], "index": 1, "question": "what?"}},
    # one scan
    ("GET", "/api/series/{uid}"): _path(**SERIES),
    ("POST", "/api/series/{uid}/hide"): _path(**SERIES),
    ("GET", "/api/series/{uid}/image/{i}"): _path(**SERIES, i=5),
    ("GET", "/api/series/{uid}/window/{i}"): _path(**SERIES, i=5),
    ("GET", "/api/series/{uid}/thumb"): _path(**SERIES),
    ("GET", "/api/series/{uid}/overlay/{i}"): _path(**SERIES, i=5),
    ("GET", "/api/series/{uid}/highlights/{i}"): _path(**SERIES, i=5),
    ("GET", "/api/series/{uid}/label"): _ask(SERIES, params=lambda v: {"i": 8, "x": 8, "y": 8}),
    ("POST", "/api/series/{uid}/segment"): _path(**SERIES),
    ("POST", "/api/series/{uid}/brain-detail"): _path(**SERIES),
    ("GET", "/api/series/{uid}/volume.nii.gz"): _path(**SERIES),
    ("GET", "/api/series/{uid}/labels.nii.gz"): _path(**SERIES),
    ("GET", "/api/series/{uid}/labels.json"): _path(**SERIES),
    ("GET", "/api/series/{uid}/labels-colors.json"): _path(**SERIES),
    ("GET", "/api/series/{uid}/synthseg-labels.nii.gz"): _path(**SERIES),
    ("GET", "/api/series/{uid}/synthseg-labels.json"): _path(**SERIES),
    ("GET", "/api/series/{uid}/synthseg-labels-colors.json"): _path(**SERIES),
    ("GET", "/api/series/{uid}/synthseg-volumes.json"): _path(**SERIES),
    ("GET", "/api/series/{uid}/meshes/{label_map}.json"): _path(**SERIES, label_map="body"),
    ("GET", "/api/series/{uid}/meshes/{label_map}.bin"): _path(**SERIES, label_map="brain"),
    ("GET", "/api/series/{uid}/geometry/{i}"): _path(**SERIES, i=5),
    ("GET", "/api/series/{uid}/image/{i}/tags"): _path(**SERIES, i=10),
    ("GET", "/api/series/{uid}/image/{i}/measurements"): _path(**SERIES, i=10),
    ("GET", "/api/series/{uid}/tags3d"): _path(**SERIES),
    # comparisons
    ("GET", "/api/compare/candidates"): lambda v: {},
    ("GET", "/api/compare/sets"): lambda v: {},
    ("POST", "/api/compare/sets"): lambda v: {"json": {"reference_series_uid": v["series"],
                                                       "earlier_series_uids": [v["old_series"]]}},
    ("GET", "/api/compare/sets/{set_id}"): _path(**SET),
    ("DELETE", "/api/compare/sets/{set_id}"): _path(**SET),
    ("POST", "/api/compare/sets/{set_id}/prepare"): _path(**SET),
    ("POST", "/api/compare/sets/{set_id}/members/{uid}/quality"):
        _ask({**SET, "uid": "old_series"}, json=lambda v: {"flag": "good"}),
    ("GET", "/api/compare/sets/{set_id}/image"):
        _ask(SET, params=lambda v: {"series": v["series"], "earlier": v["old_series"], "i": 5}),
    ("GET", "/api/compare/sets/{set_id}/window"): _ask(SET, **EARLIER),
    ("GET", "/api/compare/sets/{set_id}/diff"): _ask(SET, **EARLIER),
    ("GET", "/api/compare/sets/{set_id}/slice"): _ask(SET, **EARLIER),
    ("POST", "/api/compare/sets/{set_id}/ai"): _ask(SET, json=lambda v: {"earlier": v["old_series"], "i": 5}),
    # reports
    ("GET", "/api/reports"): lambda v: {},
    ("POST", "/api/reports"): lambda v: {"json": {"title": "x"}},
    ("GET", "/api/reports/{rid}"): _path(rid="report"),
    ("PUT", "/api/reports/{rid}"): _ask({"rid": "report"}, json=lambda v: {"title": "x"}),
    ("DELETE", "/api/reports/{rid}"): _path(rid="report"),
    ("GET", "/api/reports/{rid}/pdf"): _path(rid="report"),
    ("POST", "/api/reports/{rid}/items"):
        _ask({"rid": "report"}, json=lambda v: {"kind": "tag", "tag_id": v["tag"]}),
    ("POST", "/api/reports/{rid}/tags"): _ask({"rid": "report"}, json=lambda v: {"study_uid": v["study"]}),
    ("PUT", "/api/reports/{rid}/items/{iid}"):
        _ask({"rid": "report", "iid": "report_item"}, json=lambda v: {"note": "x"}),
    ("DELETE", "/api/reports/{rid}/items/{iid}"): _path(rid="report", iid="report_item"),
    ("POST", "/api/reports/{rid}/order"):
        _ask({"rid": "report"}, json=lambda v: {"item_ids": [v["report_item"]]}),
    # the Assistant
    ("POST", "/api/assistant/chat"): lambda v: {"json": {
        "conv_id": v["chat"], "message": "hi",
        "context": {"series_uid": v["series"], "measurement_id": v["measurement"]}}},
    # tags
    ("GET", "/api/tags"): lambda v: {"params": {"study_uid": v["study"]}},
    ("POST", "/api/tags"): lambda v: {"json": {"study_uid": v["study"], "series_uid": v["series"],
                                               "title": "x", "image_index": 5, "point_px": [9, 9]}},
    ("POST", "/api/tags/order"): lambda v: {"json": {"ids": [v["tag"]]}},
    ("GET", "/api/tags/{tag_id}"): _path(tag_id="tag"),
    ("PUT", "/api/tags/{tag_id}"): _ask({"tag_id": "tag"}, json=lambda v: {"title": "x"}),
    ("DELETE", "/api/tags/{tag_id}"): _path(tag_id="tag"),
    ("GET", "/api/tags/{tag_id}/locate"): _ask({"tag_id": "tag"}, params=lambda v: {"series": v["old_series"]}),
    ("GET", "/api/tags/{tag_id}/mapped"): _path(tag_id="tag"),
    ("GET", "/api/tags/{tag_id}/snapshot.png"): _path(tag_id="tag"),
    # measurements
    ("GET", "/api/measurements"): lambda v: {"params": {"study_uid": v["study"]}},
    ("POST", "/api/measurements"): lambda v: {"json": {"series_uid": v["series"], "kind": "volume_grow",
                                                       **POINT}},
    ("GET", "/api/measurements/{mid}"): _path(mid="measurement"),
    ("PUT", "/api/measurements/{mid}"): _ask({"mid": "measurement"}, json=lambda v: {"label": "x"}),
    ("DELETE", "/api/measurements/{mid}"): _path(mid="measurement"),
    ("GET", "/api/measurements/{mid}/mask.bin"): _path(mid="measurement"),
    ("POST", "/api/measurements/{mid}/same-spot"):
        _ask({"mid": "measurement"}, json=lambda v: {"target_series_uid": v["old_series"]}),
    ("GET", "/api/measurements/{mid}/chain"): _path(mid="measurement"),
    ("GET", "/api/measurements/{mid}/locate"): _path(mid="measurement"),
    ("GET", "/api/measurements/{mid}/targets"): _path(mid="measurement"),
    ("GET", "/api/measurements/{mid}/snapshot.png"): _path(mid="measurement"),
    # saved views and pictures
    ("GET", "/api/views"): lambda v: {"params": {"study_uid": v["study"], "series_uid": v["series"]}},
    ("POST", "/api/views"): lambda v: {"json": {"series_uid": v["series"], "name": "x", "camera": CAMERA}},
    ("GET", "/api/views/{vid}"): _path(vid="view"),
    ("PUT", "/api/views/{vid}"): _ask({"vid": "view"}, json=lambda v: {"name": "x"}),
    ("DELETE", "/api/views/{vid}"): _path(vid="view"),
    ("GET", "/api/views/{vid}/targets"): _path(vid="view"),
    ("GET", "/api/views/{vid}/mapped"): _ask({"vid": "view"}, params=lambda v: {"series": v["old_series"]}),
    ("GET", "/api/captures"): lambda v: {"params": {"study_uid": v["study"]}},
    ("POST", "/api/captures"): _ask({}, **PNG, params=lambda v: {
        "series_uid": v["series"], "study_uid": v["study"], "view_id": v["view"],
        "measurement_id": v["measurement"]}),
    ("GET", "/api/captures/{cid}"): _path(cid="capture"),
    ("GET", "/api/captures/{cid}.png"): _path(cid="capture"),
    ("DELETE", "/api/captures/{cid}"): _path(cid="capture"),
    # folders sent by the browser
    ("POST", "/api/uploads"): lambda v: {},
    ("PUT", "/api/uploads/{bid}/files"):
        _ask({"bid": "upload"}, params=lambda v: {"path": "IM2"}, content=lambda v: b"x" * 300),
    ("POST", "/api/uploads/{bid}/import"): _ask({"bid": "upload"}, json=lambda v: {"auto_analyze": False}),
    ("DELETE", "/api/uploads/{bid}"): _path(bid="upload"),
    # the person themselves
    ("PUT", "/api/profiles/{pid}"): _ask(PERSON, json=lambda v: {"name": "x"}),
    ("DELETE", "/api/profiles/{pid}"): _ask(PERSON, json=lambda v: {"name": v.get("name")}),
    ("GET", "/api/profiles/{pid}/shares"): _path(**PERSON),
    ("POST", "/api/profiles/{pid}/shares"): _ask(PERSON, json=lambda v: {"username": "somebody"}),
    ("DELETE", "/api/profiles/{pid}/shares/{share_id}"): _path(**PERSON, share_id="share"),
    ("POST", "/api/profiles/{pid}/hand-over"): _ask(PERSON, json=lambda v: {"share_id": v["share"]}),
    ("POST", "/api/profiles/{pid}/leave"): _path(**PERSON),
}
LEAVE = ("POST", "/api/profiles/{pid}/leave")
CREATOR_ONLY = {(m, p) for m, p in CASES if p.startswith("/api/profiles/")} - {("PUT", "/api/profiles/{pid}"), LEAVE}
SERVER_OWNER_ONLY = {("POST", "/api/import"), ("GET", "/api/mychart/setup"), ("PUT", "/api/mychart/setup")}

ITEMS = ("POST", "/api/reports/{rid}/items")
ITEM = ("PUT", "/api/reports/{rid}/items/{iid}")
# the other shapes a request to some of them can have
MORE = [
    *[((method, path), lambda v: {}) for method, path in (
        ("GET", "/api/tags"), ("GET", "/api/measurements"), ("GET", "/api/views"), ("GET", "/api/captures"))],
    (("POST", "/api/chat"), lambda v: {"json": {"message": "hi"}}),
    (("POST", "/api/assistant/chat"), lambda v: {"json": {"message": "hi"}}),
    (ITEMS, _ask({"rid": "report"}, json=lambda v: {
        "kind": "measurement", "measurement_id": v["measurement"], "capture_id": v["capture"]})),
    (ITEMS, _ask({"rid": "report"}, json=lambda v: {
        "kind": "view", "view_id": v["view"], "capture_id": v["capture"]})),
    (ITEMS, _ask({"rid": "report"}, json=lambda v: {"kind": "capture", "capture_id": v["capture"]})),
    (ITEMS, _ask({"rid": "report"}, json=lambda v: {
        "set_id": v["compare_set"], "earlier_series_uids": [v["old_series"]]})),
    (ITEM, _ask({"rid": "report", "iid": "report_item"}, json=lambda v: {"tag_id": v["tag"]})),
]
ALL = [*CASES.items(), *MORE]
NAMES = [f"{m} {p}" for m, p in CASES] + [f"{m} {p} ({n})" for n, ((m, p), _) in enumerate(MORE)]


class Used(dict):
    """The ids, noting which of them a case takes."""

    def __init__(self, ids):
        super().__init__(ids)
        self.names = set()

    def __getitem__(self, name):
        self.names.add(name)
        return super().__getitem__(name)


MADE_UP = {n: k for k, n in enumerate(IDS, 987_001)} | {
    n: f"9.9.9.{k}" for k, n in enumerate(("study", "series", "old_study", "old_series"))} | {"upload": "f" * 32}


def ids_in(make):
    used = Used(MADE_UP)
    make(used)
    return used.names


about_a_record = pytest.mark.parametrize(
    "route, make", [c for c in ALL if ids_in(c[1])], ids=[n for n, c in zip(NAMES, ALL) if ids_in(c[1])])
only_names_a_person = pytest.mark.parametrize(
    "route, make", [c for c in ALL if not ids_in(c[1])], ids=[n for n, c in zip(NAMES, ALL) if not ids_in(c[1])])


def call(client, route, args, profile=None):
    method, template = route
    headers = {**args.get("headers", {}), **({} if profile is None else {"X-Profile": str(profile)})}
    return client.request(method, template.replace(":path}", "}").format(**args.get("path", {})), headers=headers,
                          **{k: v for k, v in args.items() if k in ("params", "json", "content")})


# ---- the two people ----------------------------------------------------------------------------

@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    """Both people's records, made once: a test that changes something has them put back."""
    root = tmp_path_factory.mktemp("two")
    work, clean = root / "work", root / "clean"
    with pytest.MonkeyPatch.context() as mp:
        _use(mp, work)
        # aligning takes long, and these scans are already aligned
        mp.setattr(prepare, "register", lambda *a, **k: sitk.Euler3DTransform())
        mp.setattr(prepare, "edge_quality", lambda *a, **k: (1.0, 1.0))
        imaging._index_cache.clear()
        db.init()
        logins = {name: add_login(name, owner=name == "victim") for name in ("victim", "shared", *STRANGERS)}
        number_from(100)
        victim = seed_profile(logins["victim"], SECRET, logins["shared"])
        own = seed_profile(logins["never"], OTHER)
        db.execute("DELETE FROM profile_shares WHERE id=?", (share(victim["profile"], logins["taken away"]),))
        share(own["profile"], logins["taken away"])         # somebody else's records they may see
        share(victim["profile"], None, "never")             # still waiting, so it opens nothing
        for v in (victim, own):
            db.ask(v["job"], [{"key": key, "name": f"{v['name']} {key}", "birth": "19550302", "images": 1}
                              for key in ("p1", "p2")], "Whose scans are these?")
        shutil.copytree(work, clean)
        yield SimpleNamespace(work=work, clean=clean, logins=logins, victim=victim, own=own,
                              state=_state())


def _use(mp, folder):
    mp.setattr(config, "DATA_DIR", folder)
    mp.setattr(config, "LIBRARY_DIR", folder / "library")
    mp.setattr(config, "RESULTS_DIR", folder / "results")
    mp.setattr(config, "DB_PATH", folder / "medvault.db")


def _state():
    return dump_all_tables(leave_out=("sessions",)), stored_files()


@pytest.fixture
def two_logins(prepared, monkeypatch):
    _use(monkeypatch, prepared.work)
    monkeypatch.setattr(config, "LOGIN", True)
    imaging._index_cache.clear()
    imaging._load_file.cache_clear()
    # no real model or helper program, and nothing left waiting for the workers
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: "{}" if k.get("schema") else "Fine.\nFLAG: no")
    monkeypatch.setattr(ollama_client, "chat_tools", lambda *a, **k: {"role": "assistant", "content": "Fine."})
    monkeypatch.setattr(ollama_client, "tool_model", lambda names=None: "fake-tools:1b")
    monkeypatch.setattr(ollama_client, "status", lambda: {"ok": True})
    monkeypatch.setattr(analysis, "can_segment_mr", lambda row: None)
    monkeypatch.setattr(synthseg, "why_not", lambda row: None)
    monkeypatch.setattr(synthseg, "available", lambda fresh=True: True)
    monkeypatch.setattr(epic, "hospitals", lambda: [{"id": "none", "name": "Hospital", "base": "https://hospital.example"}])
    monkeypatch.setattr(epic, "sign_in", lambda *a: ("https://hospital.example/authorize", "https://hospital.example/token"))
    monkeypatch.setattr(epic, "knows", lambda base: "yes")
    monkeypatch.setattr(mychart, "finish", lambda *a: ({"profile_id": 1, "hospital": "Hospital"}, None))
    monkeypatch.setattr(mychart, "_q", jobs.queue.Queue())
    monkeypatch.setattr(epic.Server, "search", lambda self, kind, **ask: [])
    monkeypatch.setattr(providers, "_ask", lambda **what: [])
    monkeypatch.setattr(public, "about", lambda p: {"silent": []})
    monkeypatch.setattr(pages, "find", lambda p, url="", patient=False, places=(): [])
    monkeypatch.setattr(sites, "discover", lambda said, name="": {"name": "North", "url": "https://north.example/", "how": {"form": "x"}})
    for name in ("_import_q", "_ai_q", "_compare_q", "_mesh_q"):
        monkeypatch.setattr(jobs, name, jobs.queue.Queue())
    for name in ("_mr_pending", "_ss_pending", "_mesh_pending"):
        monkeypatch.setattr(jobs, name, {})
    monkeypatch.setattr(jobs, "_asking", {
        v["job"]: jobs._Waiting((v["job"], "disc", "disc", False, False), {},
                                {key: Patient(f"{v['name']} {key}", "19550302") for key in ("p1", "p2")})
        for v in (prepared.victim, prepared.own)})
    refusals, init = [], guard.NotFound.__init__
    monkeypatch.setattr(guard.NotFound, "__init__", lambda e: refusals.append(1) or init(e))
    try:
        yield SimpleNamespace(victim=prepared.victim, own=prepared.own, logins=prepared.logins, refusals=refusals)
    finally:
        db.execute("DELETE FROM sessions")
        if _state() != prepared.state:
            shutil.rmtree(prepared.work)
            shutil.copytree(prepared.clean, prepared.work)


def refused(r):
    """Exactly the answer for something that isn't there."""
    return r.status_code == 404 and r.json() == NOT_FOUND


def ask_as_stranger(two, who, route, args, profile=None):
    """The answer, having checked that nothing was stored, changed or deleted."""
    c = login_client(two.logins[who])
    before = dump_all_tables(), stored_files()
    two.refusals.clear()
    r = call(c, route, args, profile)
    assert r.status_code != 404 or two.refusals, "the endpoint said so: the check had let it through"
    assert SECRET not in r.text
    assert (dump_all_tables(), stored_files()) == before
    return r


# ---- the tests -----------------------------------------------------------------------------------

def test_every_route_has_a_case():
    # app.routes alone would do with an older FastAPI: newer ones keep included routers nested
    routes = getattr(routing, "iter_route_contexts", iter)(medapp.app.routes)
    api = [r for r in routes if isinstance(getattr(r, "original_route", r), routing.APIRoute)]
    assert {(m, r.path) for r in api for m in r.methods} == set(CASES) | PUBLIC_ROUTES | SIGNED_IN_ONLY
    assert not set(CASES) & (PUBLIC_ROUTES | SIGNED_IN_ONLY) and not PUBLIC_ROUTES & SIGNED_IN_ONLY
    assert MULTI_PROFILE <= set(CASES)


@about_a_record
@pytest.mark.parametrize("as_profile", ["own", "victims", "none"])
@pytest.mark.parametrize("who", STRANGERS)
def test_stranger_gets_nothing(two_logins, route, make, as_profile, who):
    profile = {"own": two_logins.own["profile"], "victims": two_logins.victim["profile"], "none": None}[as_profile]
    r = ask_as_stranger(two_logins, who, route, make(two_logins.victim), profile)
    assert refused(r), r.text


@only_names_a_person
@pytest.mark.parametrize("who", STRANGERS)
def test_stranger_gets_nothing_by_naming_the_person(two_logins, route, make, who):
    r = ask_as_stranger(two_logins, who, route, make({}), two_logins.victim["profile"])
    assert refused(r), r.text
    r = ask_as_stranger(two_logins, who, route, make({}))
    assert r.status_code == 400 and r.json() == {"detail": "Say which person this is for"}


@pytest.mark.parametrize("route, make, foreign", [
    pytest.param(route, make, name, id=f"{label} {name}") for label, (route, make) in zip(NAMES, ALL)
    if len(ids_in(make)) > 1 for name in sorted(ids_in(make))])
def test_one_foreign_id_among_your_own_is_refused(two_logins, route, make, foreign):
    args = make({**two_logins.own, foreign: two_logins.victim[foreign]})
    for profile in (two_logins.own["profile"], None):
        assert refused(ask_as_stranger(two_logins, "never", route, args, profile))


def _spellings(v):
    """What else int(), a lenient parser or the database would read as the same id."""
    if isinstance(v, int):
        return [str(v), f" {v} ", f"{v}.0", float(v), [v], {"id": v}, {str(v): 1}]
    return [f" {v} ", [v], {v: 1}]


def _otherwise(args, own_args, ids):
    """The same request with each id sent in other ways: spelled differently, or repeated."""
    for part in ("path", "params", "json"):
        for name, value in args.get(part, {}).items():
            def with_(new, part=part, name=name):
                return {**args, part: {**args[part], name: new}}
            if name in ("context", "answers"):
                for key, v in value.items():
                    if v in ids:
                        yield from (with_({**value, key: s}) for s in _spellings(v))
            elif isinstance(value, list) and isinstance(value[0], (int, str)) and value[0] in ids:
                yield from (with_([s]) for s in _spellings(value[0]))
            elif isinstance(value, (int, str)) and value in ids:
                if part == "json":
                    yield from (with_(s) for s in _spellings(value))
                else:
                    yield from (with_(s) for s in _spellings(value) if isinstance(s, str))
                if part == "params":
                    mine = own_args[part][name]
                    yield from (with_(both) for both in ([mine, value], [value, mine]))


@about_a_record
def test_stranger_gets_nothing_by_spelling_it_differently(two_logins, route, make):
    victim, own = two_logins.victim, two_logins.own
    ways = list(_otherwise(make(victim), make(own), set(victim.values())))
    assert ways
    for args in ways:
        r = ask_as_stranger(two_logins, "never", route, args, own["profile"])
        assert refused(r), (args, r.status_code, r.text)


@about_a_record
def test_not_yours_looks_like_missing(two_logins, route, make):
    own = two_logins.own["profile"]
    for profile in (own, None):
        theirs, missing = (ask_as_stranger(two_logins, "never", route, make(ids), profile)
                           for ids in (two_logins.victim, MADE_UP))
        assert refused(theirs)
        assert (theirs.status_code, theirs.content, theirs.headers) == (
            missing.status_code, missing.content, missing.headers)


@only_names_a_person
def test_a_person_not_yours_looks_like_no_such_person(two_logins, route, make):
    theirs, missing = (ask_as_stranger(two_logins, "never", route, make({}), pid)
                       for pid in (two_logins.victim["profile"], MADE_UP["profile"]))
    assert (theirs.status_code, theirs.content, theirs.headers) == (
        missing.status_code, missing.content, missing.headers)


@pytest.mark.parametrize("route, make", [*ALL, *((r, lambda v: {}) for r in sorted(SIGNED_IN_ONLY))],
                         ids=[*NAMES, *(f"{m} {p}" for m, p in sorted(SIGNED_IN_ONLY))])
def test_signed_out_gets_401(two_logins, route, make):
    victim = two_logins.victim
    before = _state()
    for cookies in ({}, {"mv_session": "made-up"}):
        c = api_client(victim["profile"])
        c.cookies.update(cookies)
        r = call(c, route, make(victim))
        assert r.status_code == 401 and r.json() == {"detail": "Sign in first"}
    assert _state() == before


# ---- and the people who may ------------------------------------------------------------------------

@pytest.mark.parametrize("route, make, who", [
    pytest.param(route, make, who, id=f"{label} {who}") for label, (route, make) in zip(NAMES, ALL)
    for who in ("victim", "shared")
    if not (route in CREATOR_ONLY | SERVER_OWNER_ONLY if who == "shared" else route == LEAVE)])
def test_own_records_still_work(two_logins, route, make, who):
    """Also what makes the tests above worth something: these are requests that get an answer. Whoever
    a person is shared with can do the same, except for what only the creator may, or the server's owner."""
    victim = two_logins.victim
    c = login_client(two_logins.logins[who])
    if route[0] == "GET" and ids_in(make):   # a picture on a page can't send the header
        plain = call(c, route, make(victim))
        assert plain.status_code == 200, plain.text
    r = call(c, route, make(victim), victim["profile"])
    assert r.status_code == 200, r.text
    assert OTHER not in r.text


@pytest.mark.parametrize("route", sorted(CREATOR_ONLY), ids=[f"{m} {p}" for m, p in sorted(CREATOR_ONLY)])
def test_a_shared_login_may_not_do_what_only_the_creator_may(two_logins, route):
    for profile in (two_logins.victim["profile"], None):
        r = ask_as_stranger(two_logins, "shared", route, CASES[route](two_logins.victim), profile)
        assert r.status_code == 403
        assert r.json() == {"detail": "Only the person who added this profile can do that"}


@pytest.mark.parametrize("route", sorted(SERVER_OWNER_ONLY))
def test_a_shared_login_may_not_do_what_only_the_servers_owner_may(two_logins, route):
    r = ask_as_stranger(two_logins, "shared", route, CASES[route]({}), two_logins.victim["profile"])
    assert r.status_code == 403 and r.json()["detail"].startswith("Only whoever runs this server")


@pytest.mark.parametrize("route", ["/api/studies", "/api/profile", "/api/chats", "/api/jobs", "/api/reports",
                                   "/api/tags", "/api/measurements", "/api/views", "/api/compare/sets",
                                   "/api/compare/candidates"])
@pytest.mark.parametrize("who", STRANGERS)
def test_lists_show_what_you_may_see(two_logins, route, who):
    """The second one here can see it because it is shared with them."""
    r = login_client(two_logins.logins[who], two_logins.own["profile"]).get(route)
    assert r.status_code == 200 and OTHER in r.text and SECRET not in r.text


# ---- what a second person adds is theirs --------------------------------------------------------------

STORES = {
    "/api/import": "jobs", "/api/uploads": "upload_batches", "/api/chat": "chats",
    "/api/assistant/chat": "chats", "/api/reports": "reports", "/api/tags": "tags",
    "/api/measurements": "measurements", "/api/views": "saved_views", "/api/captures": "captures",
}


@pytest.mark.parametrize("path", STORES)
def test_what_the_second_person_adds_is_theirs(two_logins, path):
    own, table = two_logins.own, STORES[path]
    make = dict(MORE).get(("POST", path)) or CASES["POST", path]      # a new conversation, not theirs carried on
    before = {tuple(r.items()) for r in db.rows(f"SELECT * FROM {table}")}
    if ("POST", path) in SERVER_OWNER_ONLY:
        db.execute("UPDATE logins SET is_owner=1 WHERE id=?", (two_logins.logins["never"],))
    r = call(login_client(two_logins.logins["never"]), ("POST", path), make(own), own["profile"])
    assert r.status_code == 200, r.text
    new = [dict(r) for r in {tuple(r.items()) for r in db.rows(f"SELECT * FROM {table}")} - before]
    assert len(new) == 1
    pid = new[0]["profile_id"] if "profile_id" in new[0] else db.profile_of_study(new[0]["study_uid"])
    assert pid == own["profile"] != two_logins.victim["profile"]


def test_an_uploaded_folder_becomes_the_second_persons(two_logins):
    """All the way: the folder the browser sends, its import job, and the scan that comes out."""
    own = two_logins.own
    c = login_client(two_logins.logins["never"], own["profile"])
    bid = c.post("/api/uploads").json()["id"]
    disc = config.DATA_DIR / "disc"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "LIBRARY_DIR", disc)
        write_series(disc, study_uid="7.7", series_uid="7.7.1", study_date="20260101", study_desc="CT",
                     series_desc="AX", volume=phantom(shape=(3, 16, 16)), spacing=(1, 1, 1),
                     extra={"PatientName": None})
        db.execute("DELETE FROM series WHERE series_uid='7.7.1'")
        db.execute("DELETE FROM studies WHERE study_uid='7.7'")
    for f in (p for p in disc.rglob("*") if p.is_file()):
        assert c.put(f"/api/uploads/{bid}/files", params={"path": f.name}, content=f.read_bytes()).status_code == 200
    job = c.post(f"/api/uploads/{bid}/import", json={"auto_analyze": False}).json()["job"]
    assert db.one("SELECT profile_id FROM jobs WHERE id=?", (job,))["profile_id"] == own["profile"]
    jobs._run_import(*jobs._import_q.get_nowait())
    assert db.rows("SELECT profile_id FROM studies WHERE dicom_uid='7.7'") == [{"profile_id": own["profile"]}]
    assert db.one("SELECT 1 x FROM upload_batches WHERE id=?", (bid,)) is None


def test_the_made_up_ids_are_made_up(two_logins):
    assert uuid.UUID(MADE_UP["upload"])
    for kind in ("study", "series", "compare_set", "tag", "measurement", "view", "capture", "report",
                 "report_item", "chat", "job", "upload", "share", "profile"):
        assert guard.access.profile_of(kind, MADE_UP[kind]) is None
        assert guard.access.profile_of(kind, two_logins.victim[kind]) == two_logins.victim["profile"]
