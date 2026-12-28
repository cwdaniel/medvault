"""One install, two people: each list and each new record belongs to one of them."""
from types import SimpleNamespace

import pytest

from conftest import phantom, write_series
from medvault import analysis, app as medapp, db, importer, jobs, ollama_client
from medvault.assistant import agent, tools
from medvault.compare import pairing, report_pdf, store as compare_store
from medvault.measure import store as measure_store
from medvault.profiles import store as profile_store
from medvault.tags import store as tag_store
from medvault.views import store as views_store
from people import api_client

MARK_1, MARK_2 = "alpha-person", "bravo-person"


def _records(pid, mark):
    """A full set of records for one person, with `mark` in everything a list shows."""
    ids = SimpleNamespace(study=f"{mark}-new", series=f"{mark}-new-se", old_series=f"{mark}-old-se")
    for study, series, date in ((f"{mark}-old", ids.old_series, "20240101"),
                                (ids.study, ids.series, "20250101")):
        db.upsert_study(study, profile_id=pid, study_date=date, description=f"MRI BRAIN {mark}",
                        modalities="MR", patient_birth=f"19{pid}00101", patient_sex="F" if pid == 1 else "M")
        db.upsert_series(series, study, "nowhere", modality="MR", description=f"T1 MPRAGE {mark}",
                         series_number=1)
        db.set_series_count(series, 120)
    ids.tag = tag_store.create_tag(study_uid=ids.study, series_uid=ids.series, title=mark,
                                   question=f"{mark}?")
    ids.measurement = measure_store.create(study_uid=ids.study, series_uid=ids.series, kind="ruler",
                                           label=mark)
    ids.view = views_store.create_view(study_uid=ids.study, series_uid=ids.series, name=mark)
    ids.capture = views_store.create_capture(study_uid=ids.study, series_uid=ids.series)
    ids.report = compare_store.create_report(pid, mark)
    ids.set = compare_store.create_set("brain", ids.series, [ids.old_series], "t1_3d", mark)
    ids.chat = db.new_chat(pid)
    db.execute("INSERT INTO chat_messages(conv_id, role, content, created_at) VALUES (?,?,?,?)",
               (ids.chat, "user", mark, 1.0))
    ids.job = db.new_job("import", f"{mark} disc", profile_id=pid)
    return ids


@pytest.fixture
def two_people(mv):
    assert profile_store.create_profile("Second", None) == 2
    return _records(1, MARK_1), _records(2, MARK_2)


@pytest.mark.parametrize("path", ["/api/studies", "/api/jobs", "/api/chats", "/api/reports", "/api/tags",
    "/api/measurements", "/api/views", "/api/captures", "/api/compare/sets", "/api/compare/candidates"])
def test_lists_show_only_the_open_profile(two_people, path):
    first, second = api_client(1).get(path).text, api_client(2).get(path).text
    assert MARK_1 in first and MARK_2 not in first
    assert MARK_2 in second and MARK_1 not in second


@pytest.mark.parametrize("path", ["/api/tags", "/api/measurements", "/api/views", "/api/captures"])
def test_naming_someone_elses_study_lists_nothing(two_people, path):
    one, two = two_people
    r = api_client(1).get(path, params={"study_uid": two.study})
    assert r.status_code == 404 and MARK_2 not in r.text
    assert len(api_client(1).get(path, params={"study_uid": one.study}).json()) == 1


@pytest.mark.parametrize("listed", [tag_store.list_tags, views_store.list_views, views_store.list_captures])
def test_the_lists_themselves_keep_people_apart(two_people, listed):
    one, two = two_people
    assert listed(1, study_uid=two.study) == [] and len(listed(1, study_uid=one.study)) == 1


@pytest.mark.parametrize("header", [None, "", "0", "-1", "abc", "1.5", "1 OR 1=1", "9" * 30])
def test_list_without_a_profile_is_refused(two_people, header):
    c = api_client(1)
    if header is None:
        del c.headers["X-Profile"]
    else:
        c.headers["X-Profile"] = header
    for path in ("/api/studies", "/api/jobs", "/api/chats", "/api/reports", "/api/tags",
                 "/api/measurements", "/api/views", "/api/captures", "/api/compare/sets",
                 "/api/compare/candidates", "/api/profile"):
        r = c.get(path)
        assert r.status_code == 400 and r.json() == {"detail": "Say which person this is for"}, path


def test_health_info_is_per_person(two_people):
    assert api_client(1).put("/api/profile", json={"allergies": "latex"}).status_code == 200
    assert api_client(2).put("/api/profile", json={"allergies": "penicillin"}).status_code == 200
    one, two = api_client(1).get("/api/profile").json(), api_client(2).get("/api/profile").json()
    assert one["allergies"] == "latex" and two["allergies"] == "penicillin"
    assert one["from_disc"] == {"dob": "1910-01-01", "sex": "female"}
    assert two["from_disc"] == {"dob": "1920-01-01", "sex": "male"}


def _positions(table):
    return {r["id"]: r["position"] for r in db.rows(f"SELECT id, position FROM {table}")}


def test_positions_are_counted_per_person(two_people):
    one, two = two_people
    assert _positions("tags") == {one.tag: 0, two.tag: 0}
    assert _positions("measurements") == {one.measurement: 0, two.measurement: 0}


def test_reordering_tags_leaves_the_other_person_alone(two_people):
    one, two = two_people
    extra = tag_store.create_tag(study_uid=one.study, series_uid=one.series, title="x")
    db.execute("UPDATE tags SET position=7 WHERE id=?", (two.tag,))
    before = _positions("tags")
    r = api_client(1).post("/api/tags/order", json={"ids": [two.tag, extra, one.tag]})
    assert r.status_code == 404 and _positions("tags") == before
    tag_store.reorder_tags(1, [two.tag, extra, one.tag])
    assert [t["id"] for t in tag_store.list_tags(1)] == [extra, one.tag]
    assert _positions("tags")[two.tag] == 7


def test_automatic_tag_colour_counts_this_persons_tags(mv):
    profile_store.create_profile("Second", None)
    write_series(mv, study_uid="S", series_uid="U", study_date="20260101", study_desc="MRI BRAIN",
                 series_desc="AX", volume=phantom(shape=(3, 16, 16)), spacing=(1, 1, 1))
    db.upsert_study("OTHER", profile_id=2)
    for n in range(3):
        tag_store.create_tag(study_uid="OTHER", series_uid="Z", title=str(n))
    r = api_client(1).post("/api/tags", json={"study_uid": "S", "series_uid": "U", "title": "t",
                                              "image_index": 1, "point_px": [5, 5]})
    assert r.status_code == 200, r.text
    assert r.json()["color"] == "#ef4444"


def _message(pid, job):
    return next(j for j in api_client(pid).get("/api/jobs").json() if j["id"] == job)["message"]


def test_someone_elses_job_ahead_is_anonymous(two_people):
    one, two = two_people
    assert _message(1, one.job) == "Queued"          # nothing running yet
    db.update_job(two.job, "running", f"Reading {MARK_2}")
    assert _message(1, one.job) == "Waiting for another job"
    assert MARK_2 not in api_client(1).get("/api/jobs").text
    assert db.one("SELECT message FROM jobs WHERE id=?", (one.job,))["message"] == "Queued"  # not stored
    other_kind = db.new_job("compare", "x", "Waiting to align", profile_id=1)
    assert _message(1, other_kind) == "Waiting to align"  # its own worker is free


def test_your_own_job_ahead_keeps_the_message(two_people):
    one, _ = two_people
    db.update_job(one.job, "running", "Reading")
    behind = db.new_job("import", "x", "Waiting to import", profile_id=1)
    assert _message(1, behind) == "Waiting to import"


def test_jobs_take_the_profile_of_what_they_work_on(two_people, monkeypatch):
    _, two = two_people
    for name in ("_import_q", "_ai_q", "_compare_q", "_mesh_q"):
        monkeypatch.setattr(jobs, name, jobs.queue.Queue())
    monkeypatch.setattr(jobs, "_mesh_pending", {})
    row = lambda jid: db.one("SELECT profile_id, study_uid FROM jobs WHERE id=?", (jid,))
    assert row(jobs.enqueue_import(2, "folder")) == {"profile_id": 2, "study_uid": None}
    assert row(jobs.enqueue_analysis(two.study, None, ("summary",))) == {"profile_id": 2, "study_uid": two.study}
    assert row(jobs.enqueue_meshes(two.series, "body")) == {"profile_id": 2, "study_uid": two.study}
    assert row(jobs.enqueue_compare(two.set))["profile_id"] == 2


def test_import_records_the_studies_for_the_requesting_person(mv):
    profile_store.create_profile("Second", None)
    write_series(mv, study_uid="SI", series_uid="UI", study_date="20260101", study_desc="CT",
                 series_desc="AX", volume=phantom(shape=(3, 16, 16)), spacing=(1, 1, 1),
                 extra={"PatientName": None})
    db.execute("DELETE FROM series")
    db.execute("DELETE FROM studies")
    jid = db.new_job("import", "x", profile_id=2)
    jobs._run_import(jid, str(mv / "library"), "CD", False)
    [study], [series] = db.rows("SELECT * FROM studies"), db.rows("SELECT * FROM series")
    assert (study["dicom_uid"], study["profile_id"], series["dicom_uid"]) == ("SI", 2, "UI")
    assert db.profile_of_series(series["series_uid"]) == 2
    with pytest.raises(TypeError):
        importer.store_files([], source_label="CD")


def test_a_study_already_there_keeps_its_owner(mv):
    profile_store.create_profile("Second", None)
    db.upsert_study("S", profile_id=1)
    db.upsert_study("S", profile_id=2)
    db.upsert_series("U", "S", "p")
    assert db.profile_of_study("S") == 1 and db.profile_of_series("U") == 1
    assert db.one("SELECT dicom_uid FROM studies")["dicom_uid"] == "S"
    assert db.one("SELECT dicom_uid FROM series")["dicom_uid"] == "U"
    assert db.profile_of_study("nope") is None and db.profile_of_series("nope") is None
    with pytest.raises(TypeError):
        db.upsert_study("T")


def test_a_comparison_cannot_mix_people(two_people):
    one, two = two_people
    with pytest.raises(ValueError, match="different people"):
        compare_store.create_set("brain", one.series, [two.old_series], "t1_3d", "x")
    before = len(db.rows("SELECT id FROM compare_sets"))
    r = api_client(1).post("/api/compare/sets", json={"reference_series_uid": one.series,
                                                      "earlier_series_uids": [two.old_series]})
    assert r.status_code == 404
    assert len(db.rows("SELECT id FROM compare_sets")) == before


@pytest.mark.parametrize("body", [
    lambda o: {"kind": "tag", "tag_id": o.tag},
    lambda o: {"kind": "measurement", "measurement_id": o.measurement},
    lambda o: {"kind": "view", "view_id": o.view},
    lambda o: {"kind": "capture", "capture_id": o.capture},
    lambda o: {"set_id": o.set, "earlier_series_uids": [o.old_series]},
    lambda o: {"set_id": None, "earlier_series_uids": [o.old_series]},
])
def test_a_report_takes_only_its_own_persons_items(two_people, body):
    one, two = two_people
    c = api_client(1)
    r = c.post(f"/api/reports/{one.report}/items", json=body(two))
    assert r.status_code == 404, r.text
    fields = {k: v for k, v in body(two).items() if k != "kind"}
    with pytest.raises(ValueError, match="someone else"):
        compare_store.add_item(one.report, **fields)
    assert compare_store.get_report(one.report)["items"] == []
    mine = c.post(f"/api/reports/{one.report}/items", json=body(one)).json()["id"]
    assert c.put(f"/api/reports/{one.report}/items/{mine}", json=fields).status_code == 404
    with pytest.raises(ValueError, match="someone else"):
        compare_store.update_item(mine, **fields)


def test_open_questions_come_from_the_reports_owner_only(two_people):
    one, two = two_people
    r = api_client(1).post(f"/api/reports/{one.report}/tags", json={})
    assert r.json()["added"] == 1
    assert [i["tag_id"] for i in compare_store.get_report(one.report)["items"]] == [one.tag]


def test_report_cover_uses_the_owners_health_info(two_people):
    _, two = two_people
    profile_store.set_info(1, {"dob": "1911-11-11"})
    profile_store.set_info(2, {"dob": "1922-02-02"})
    text = " ".join(getattr(f, "text", "") for f in
                    report_pdf._cover(compare_store.get_report(two.report), []))
    assert "1922-02-02" in text and "1911-11-11" not in text


def test_proposals_are_for_one_person(two_people):
    one, _ = two_people
    assert [p["reference_series_uid"] for p in pairing.propose(1, header_for=lambda u: None)] == [one.series]


def test_assistant_lists_only_this_persons_measurements(two_people):
    ctx = {"profile_id": 1}
    text = tools.t_list_measurements({"scope": "all"}, ctx)["text"]
    assert MARK_1 in text and MARK_2 not in text
    assert tools._find_measurement(MARK_2, ctx) is None


def _fake_tools_model(monkeypatch, during=lambda: None):
    def reply(msgs, tool_list, model, **k):
        during()
        return {"role": "assistant", "content": "Hello."}
    monkeypatch.setattr(ollama_client, "chat_tools", reply)


def _messages():
    return db.one("SELECT COUNT(*) n FROM chat_messages")["n"]


def _turn(kind, pid, conv_id):
    if kind == "plain":
        return analysis.chat_reply(pid, conv_id, "hi", include_records=False)[0]
    return agent.run_turn(pid, conv_id, "hi", {}, model="m")["conv_id"]


@pytest.mark.parametrize("kind", ["plain", "assistant"])
def test_a_new_chat_belongs_to_the_person(mv, monkeypatch, kind):
    profile_store.create_profile("Second", None)
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: "Hello.")
    _fake_tools_model(monkeypatch)
    conv = _turn(kind, 2, None)
    assert db.chat(conv)["profile_id"] == 2 and _messages() == 2
    assert _turn(kind, 2, conv) == conv and _messages() == 4
    assert [c["conv_id"] for c in api_client(2).get("/api/chats").json()] == [conv]
    assert api_client(2).delete(f"/api/chats/{conv}").json() == {"ok": True}
    assert db.chat(conv) is None and _messages() == 0


@pytest.mark.parametrize("kind", ["plain", "assistant"])
def test_a_chat_deleted_while_the_ai_answers_stores_nothing(mv, monkeypatch, kind):
    conv = db.new_chat(1)
    gone = lambda: api_client(1).delete(f"/api/chats/{conv}")
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: (gone(), "Hello.")[1])
    _fake_tools_model(monkeypatch, gone)
    _turn(kind, 1, conv)
    assert _messages() == 0 and db.chat(conv) is None


@pytest.mark.parametrize("kind", ["plain", "assistant"])
def test_a_failed_answer_leaves_no_chat(mv, monkeypatch, kind):
    def boom(*a, **k):
        raise ollama_client.OllamaError("down")
    monkeypatch.setattr(ollama_client, "chat", boom)
    monkeypatch.setattr(ollama_client, "chat_tools", boom)
    with pytest.raises(ollama_client.OllamaError):
        _turn(kind, 1, None)
    assert db.rows("SELECT * FROM chats") == [] and _messages() == 0


def test_the_browser_cannot_choose_the_assistants_profile(mv, monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "system_prompt", lambda pid, ctx: seen.append(ctx) or "x")
    _fake_tools_model(monkeypatch)
    ctx = {"profile_id": 2}
    agent.run_turn(1, None, "hi", ctx, model="m")
    assert seen[0]["profile_id"] == 1 and ctx == {"profile_id": 2}
