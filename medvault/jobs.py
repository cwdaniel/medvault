"""Background workers: one for importing discs, one for AI (so the GPU runs one
thing at a time and a new CD can be copied while the AI is busy)."""
import json
import logging
import queue
import shutil
import threading
import traceback
from pathlib import Path
from typing import NamedTuple

from . import analysis, config, db, gpu, importer, meshes, ollama_client, removal, synthseg, volume3d
from .profiles import disc, store as profile_store
from .profiles.access import Viewer

log = logging.getLogger("medvault.jobs")

_import_q = queue.Queue()
_ai_q = queue.Queue()
_compare_q = queue.Queue()
_mesh_q = queue.Queue()

DEFAULT_STEPS = ("vision", "totalseg", "totalseg_mr", "summary")
# Run AI / auto-analysis with DEFAULT_STEPS also does "synthseg" (brain detail) - decided when
# the job runs, and only if the local SynthSeg service is up (default_steps()).
SYNTHSEG_STEP = "synthseg"


def default_steps():
    """DEFAULT_STEPS, plus "synthseg" when the SynthSeg service is running."""
    return DEFAULT_STEPS + ((SYNTHSEG_STEP,) if synthseg.available() else ())

# series_uid -> job id of a queued / running MR structure-mapping job (for the 409 on
# POST /api/series/{uid}/segment)
_mr_pending = {}
_mr_lock = threading.Lock()


def segment_pending(series_uid):
    """Job id of a queued or running total_mr job for this series, else None."""
    with _mr_lock:
        return _mr_pending.get(series_uid)


def _mr_mark(uids, jid):
    with _mr_lock:
        for u in uids:
            if not _mr_pending.get(u):  # keep an earlier job's claim
                _mr_pending[u] = jid


def _mr_done(jid):
    with _mr_lock:
        for u in [u for u, j in _mr_pending.items() if j == jid]:
            del _mr_pending[u]


class _Deleted(Exception):
    """What the job is about (a scan, a comparison) has been deleted, or the person it is of. Or the scan
    is somebody else's by now: imported again for them, or moved to them."""


def _still_theirs(jid, study_uid):
    """Does the job go on? Only while it is still in the list, and the study is the person's it was made
    for. That the study is there says nothing: the same disc may have been imported for somebody else."""
    return db.one("SELECT 1 x FROM jobs j JOIN studies s ON s.profile_id = j.profile_id "
                  "WHERE j.id=? AND s.study_uid=?", (jid, study_uid)) is not None


def _teller(jid, still_there):
    """db.update_job for this job. Every step says so through it before it starts, so this is also
    what stops the job: with _Deleted, once what it is about is gone."""
    def tell(status=None, message=None, progress=None):
        if not still_there():
            raise _Deleted()
        db.update_job(jid, status, message, progress)
    return tell


# The enqueue_ functions return the job's id, or None (nothing queued) if what it is about has been
# deleted.

def enqueue_import(pid, path, label=None, auto_analyze=None, cleanup=False, viewer=Viewer(None)):
    """cleanup: delete `path` once the import has finished (an uploaded batch's staging folder).
    viewer: who started it. Without one it is nobody, who can't open anybody."""
    jid = db.new_job("import", label or str(path), "Waiting to import", profile_id=pid)
    if jid is None:
        return None
    if cleanup:
        db.execute("UPDATE upload_batches SET job_id=? WHERE id=?", (jid, Path(path).name))
    _import_q.put((jid, str(path), label, config.AUTO_ANALYZE if auto_analyze is None else auto_analyze,
                   cleanup, viewer))
    return jid


class NotAsking(Exception):
    """The import isn't waiting for an answer, or not any more."""


class _Waiting(NamedTuple):
    """An import that is asking whose scans these are."""
    job: tuple      # as it was in the queue
    found: dict     # what is in the folder, {Patient: [ScanFile]}
    asked: dict     # whom it asks about, {"p1": Patient}


# job id -> _Waiting. Meanwhile the worker takes the next one. Only in memory: a restart ends them (db.init).
_asking = {}


def _ask(job, found, asked):
    """Put the import aside until somebody has said whose scans these patients' are. They are called p1, p2, ...
    there: the check in front of the answer takes every number and name in it for a person's."""
    going_on = {r["id"] for r in db.rows("SELECT id FROM jobs WHERE status='asking'")}
    for jid in set(_asking) - going_on:      # deleted with the person it was for
        _asking.pop(jid, None)
    keys = {f"p{n}": patient for n, patient in enumerate(asked, 1)}
    _asking[job[0]] = _Waiting(job, found, keys)       # first: from the next line on somebody can answer
    if not db.ask(job[0], [{"key": key, "name": p.name, "birth": p.birth, "images": len(found[p])}
                           for key, p in keys.items()], "Whose scans are these?"):
        raise importer.PersonDeleted()


def answer_import(job_id, answers: dict[str, int | None]) -> None:
    """Whose scans these are: a person for every patient it asked about, or None to leave theirs out. The
    import goes on when the worker comes to it. ValueError if the answer isn't complete, or something else."""
    waiting = _asking.get(job_id)
    if waiting is None:
        raise NotAsking()
    if (not isinstance(answers, dict) or answers.keys() != waiting.asked.keys()
            or not all(who is None or type(who) is int for who in answers.values())):
        raise ValueError("not an answer")
    jid, path, label, *rest = waiting.job
    pid = (db.one("SELECT profile_id FROM jobs WHERE id=?", (job_id,)) or {}).get("profile_id")
    if set(answers.values()) != {pid}:
        label = db.OTHER_FOLDER
    if not db.answered(job_id, "Waiting to import", label or path):
        raise NotAsking()
    _asking.pop(job_id, None)
    _import_q.put((jid, path, label, *rest, waiting.found,
                   {patient: answers[key] for key, patient in waiting.asked.items()}))


# series_uid -> job id of a queued / running SynthSeg job (409 on POST .../brain-detail)
_ss_pending = {}


def brain_detail_pending(series_uid):
    """Job id of a queued or running SynthSeg job for this series, else None."""
    with _mr_lock:
        return _ss_pending.get(series_uid)


def _ss_mark(uids, jid):
    with _mr_lock:
        for u in uids:
            if not _ss_pending.get(u):
                _ss_pending[u] = jid


def _ss_done(jid):
    with _mr_lock:
        for u in [u for u, j in _ss_pending.items() if j == jid]:
            del _ss_pending[u]


def enqueue_brain_detail(study_uid, series_uid):
    """Queue SynthSeg on one series; None (nothing queued) if one is already queued/running."""
    return _enqueue_alone(_ss_pending, study_uid, series_uid, SYNTHSEG_STEP)


def _enqueue_alone(pending, study_uid, series_uid, step):
    with _mr_lock:
        if series_uid in pending:
            return None
        pending[series_uid] = 0  # reserved; enqueue_analysis fills in the job id
    jid = None
    try:
        jid = enqueue_analysis(study_uid, [series_uid], (step,))
    finally:
        if jid is None:
            with _mr_lock:
                pending.pop(series_uid, None)
    return jid


def _auto_pick(study_uid):
    """The series that structure mapping and brain detail take when none is named, or None."""
    try:
        return analysis.mr_auto_pick(study_uid)
    except Exception:
        if db.study_exists(study_uid):
            log.exception("MR auto-pick failed")
        return None


def enqueue_analysis(study_uid, series_uids=None, steps=DEFAULT_STEPS):
    """steps: "vision", "totalseg" (CT), "totalseg_mr" (MR structure map: the study's
    analysis.mr_auto_pick when series_uids is None, else every eligible MR in series_uids),
    "synthseg" (brain detail: same targets as totalseg_mr, brain studies only), "summary".
    Exactly DEFAULT_STEPS also gets "synthseg" when the service is up at run time."""
    study = db.one("SELECT description, dicom_uid FROM studies WHERE study_uid=?", (study_uid,)) or {}
    jid = db.new_job("analyze", study.get("description") or study.get("dicom_uid"), "Waiting for the AI",
                     profile_id=db.profile_of_study(study_uid), study_uid=study_uid)
    if jid is None:
        return None
    # brain detail: asked for, or the full pipeline while the service is up (decided again at
    # run time; this only claims the series so POST .../brain-detail answers 409 meanwhile)
    want_ss = SYNTHSEG_STEP in steps or (tuple(steps) == DEFAULT_STEPS
                                         and synthseg.available(fresh=False))
    want_mr = "totalseg_mr" in steps
    if series_uids:
        if want_ss:
            _ss_mark(series_uids, jid)
        if want_mr:
            _mr_mark(series_uids, jid)
    elif want_ss or want_mr:
        # claim the auto-pick now, so POST /segment / brain-detail answer 409 while queued
        pick = _auto_pick(study_uid)
        if pick:
            if want_mr:
                _mr_mark([pick], jid)
            if want_ss:
                _ss_mark([pick], jid)
    _ai_q.put((jid, study_uid, series_uids, tuple(steps)))
    return jid


def enqueue_segment(study_uid, series_uid):
    """Queue total_mr on one series; None (nothing queued) if one is already queued/running."""
    return _enqueue_alone(_mr_pending, study_uid, series_uid, "totalseg_mr")


SCAN_DELETED = "The scan was deleted"
NOTHING_NEW = "Nothing new: these scans were imported before"


def _run_import(jid, path, label, auto, cleanup=False, viewer=Viewer(None), found=None, answers=None):
    """One import (the import worker's loop body); never raises. If it has to ask whose scans these are, this
    only reads the folder, and once somebody has answered it runs again with what it `found` and with the
    `answers`, {Patient: a person, or None to leave theirs out}."""
    asking = False
    try:
        db.update_job(jid, "running", f"Reading {label or path}" if found is None else "Copying the images")

        def person():
            job = db.one("SELECT profile_id FROM jobs WHERE id=?", (jid,))
            if not job:      # its row goes with the person
                raise importer.PersonDeleted()
            return job["profile_id"]

        def step(begin, end):
            """Reports how far it is, from `begin` to `end` of the whole job, and stops it if there is
            nobody to import for any more."""
            def tell(done, total, msg):
                person()
                db.update_job(jid, progress=begin + (end - begin) * done / total, message=msg)
            return tell

        pid = person()
        if found is None:
            found, answers = importer.read_folder(path, step(0, 0.2)), {}
            if not found:
                db.update_job(jid, "error", "No DICOM images found on this disc/folder" if Path(path).exists()
                              else "That folder isn't there any more", 1)
                return
            known = disc.known(pid, viewer)
            written = {patient: {f.patient.name or patient.name for f in files} for patient, files in found.items()}
            asked = [patient for patient in found if _to_ask(patient, written, known)]
            if asked:
                _ask((jid, path, label, auto, cleanup, viewer), found, asked)
                asking = True
                return
        wanted, left_out = {}, 0
        for patient, files in found.items():
            who = answers.get(patient, pid)      # there was no need to ask about the others
            if who is None:
                left_out += len(files)
            else:
                wanted.setdefault(who, []).extend(files)
        stored = importer.store(wanted, pid, label or str(path), step(0.2, 1))
        for who, born in _births(found, answers, pid).items():
            profile_store.fill_in_birth_date(who, born)
        db.update_job(jid, "done", _outcome(found, wanted, stored, left_out), 1)
        if auto:
            for studies in stored.added.values():
                for s in studies:
                    enqueue_analysis(s)
    except importer.PersonDeleted:
        log.info("import %s stopped: the person it was for has been deleted", jid)
    except importer.FolderChanged as e:
        db.update_job(jid, "error", str(e), 1)
    except OSError as e:      # not which file: its name, or its folder's, can be a patient's
        why = e.strerror or type(e).__name__
        log.error("import %s failed: %s", jid, why)
        db.update_job(jid, "error", f"Import failed: {why}")
    except Exception as e:
        log.exception("import failed")
        db.update_job(jid, "error", f"Import failed: {e}")
    finally:
        if not asking:
            _asking.pop(jid, None)
            if cleanup:
                shutil.rmtree(path, ignore_errors=True)
                db.execute("DELETE FROM upload_batches WHERE id=?", (Path(path).name,))


def _to_ask(patient, written, known):
    """Does somebody have to say whose these are? If any way the name is written in them isn't settled: John can be
    John B, whose folder this is for, but not if some of them say John A."""
    beside = disc.twins_beside(patient, written)
    known = known | {"twin": known["twin"] or bool(beside), "twin_names": known["twin_names"] | beside}
    return any(disc.verdict(patient._replace(name=name), known) == "ask" for name in written[patient])


def _births(found, answers, pid):
    """The birth dates a yes tells us, as {person: "YYYY-MM-DD"}. None for somebody who has scans with another
    one, or gets some now: they can't both be right."""
    theirs = {}
    for patient in found:
        theirs.setdefault(answers.get(patient, pid), {""}).add(patient.birth)
    return {who: f"{b[:4]}-{b[4:6]}-{b[6:]}" for (_, b, _), who in answers.items()
            if who is not None and b and theirs[who] | disc.births_on_scans(who) == {"", b}}


def _outcome(found, wanted, stored, left_out):
    """What Activity says when it is done. Everybody who may open the person that was open reads this, so it
    only counts: not a word about who else got something."""
    def count(n, one, many):
        return f"{n} {one if n == 1 else many}"
    left_out += stored.left_out
    studies = [n for theirs in stored.added.values() for n in theirs.values()]
    if studies:
        says = [f"Imported {count(sum(studies), 'image', 'images')} in {count(len(studies), 'study', 'studies')}"]
    elif sum(len(wanted[who]) for who in stored.added) > stored.left_out:
        says = [NOTHING_NEW]
    else:
        says = ["Nothing was imported"]
    if left_out:
        says.append(f"Left out {count(left_out, 'image', 'images')}")
    if disc.Patient("", "") in found:
        says.append("The disc doesn't say whose scans these are")
    return says[0] if len(says) == 1 else ". ".join(says) + "."


def _import_worker():
    while True:
        _run_import(*_import_q.get())


def _ai_worker():
    while True:
        run_analysis(*_ai_q.get())


def run_analysis(jid, study_uid, series_uids, steps):
    """One analysis job (the AI worker loop body); never raises. One thing at a time on the
    GPU: every step runs here, in this one worker thread.

    If the study is deleted while this runs, or passes to somebody else, the job stops at its next
    step and ends as an error with nothing left behind."""
    def still_theirs():
        return _still_theirs(jid, study_uid)
    tell = _teller(jid, still_theirs)
    series = []
    errors = []

    def failed(what, e, logged=None):
        """One step didn't work: note it and go on. Unless the scan was deleted meanwhile, which
        makes any step fail in its own way."""
        if not still_theirs():
            raise _Deleted()
        if logged:
            log.exception(logged)
        errors.append(f"{what}: {e}")

    try:
        tell("running", "Starting")
        pid = (db.one("SELECT profile_id FROM jobs WHERE id=?", (jid,)) or {}).get("profile_id")
        if tuple(steps) == DEFAULT_STEPS:  # the full pipeline: brain detail too, if available
            steps = default_steps()
        series = db.rows("SELECT * FROM series WHERE study_uid=? AND hidden=0 "
                         "ORDER BY series_number", (study_uid,))
        if series_uids:
            series = [s for s in series if s["series_uid"] in series_uids]
        series = [s for s in series if (s["num_files"] or 0) > 0]
        n = max(len(series), 1)
        mr_targets = set()
        if "totalseg_mr" in steps:
            if series_uids:
                mr_targets = {s["series_uid"] for s in series}
            else:
                pick = _auto_pick(study_uid)
                mr_targets = {pick} if pick else set()
                _mr_mark(mr_targets, jid)
                # nothing changed since the last run: keep the labels, don't re-segment
                mr_targets = {u for u in mr_targets if not analysis.mr_labels_current(u)}
        ss_targets = set()
        if SYNTHSEG_STEP in steps:
            if series_uids:
                ss_targets = {s["series_uid"] for s in series}
            else:
                pick = _auto_pick(study_uid)
                # unchanged since the last run: keep the brain map, don't re-run
                ss_targets = {pick} if pick and not synthseg.labels_current(pick) else set()
                _ss_mark(ss_targets, jid)
        vision_dead = False
        gpu_dead = False   # the GPU stayed busy (another program): skip the rest of the GPU work
        # Two passes, so each kind of GPU work happens once instead of swapping back and forth
        # per series: first every mapping step (TotalSegmentator, SynthSeg), then MedGemma
        # reads images (one model load, after the mapping models have left the GPU).
        reading = "vision" in steps
        for k, s in enumerate(series):
            def prog(frac, msg, k=k):
                tell(progress=(k + frac) / n * (0.5 if reading else 0.95), message=msg)

            if "totalseg" in steps and not gpu_dead:
                try:
                    analysis.totalseg_series(s["series_uid"], prog, profile_id=pid)
                except gpu.GpuBusy as e:
                    errors.append(str(e))
                    gpu_dead = True
                except Exception as e:
                    failed(f"TotalSegmentator ({s['description']})", e, "totalseg failed")
            if s["series_uid"] in mr_targets and not gpu_dead:
                try:
                    analysis.totalseg_mr_series(s["series_uid"], prog, profile_id=pid)
                except gpu.GpuBusy as e:
                    errors.append(str(e))
                    gpu_dead = True
                except Exception as e:
                    failed(f"TotalSegmentator MR ({s['description']})", e, "totalseg_mr failed")
            if s["series_uid"] in ss_targets:
                # after total_mr, so its "brain" label can mark a brain study
                try:
                    synthseg.segment_series(s["series_uid"], prog, profile_id=pid)
                except Exception as e:
                    failed(f"SynthSeg ({s['description']})", e, "synthseg failed")
        if gpu_dead:
            reading = False
        if reading and series:
            try:   # the GPU is shared: wait until the reading model fits next to other programs
                gpu.room_for_model(config.VISION_MODEL, lambda f, m: tell(progress=0.5, message=m))
            except gpu.GpuBusy as e:
                errors.append(f"MedGemma: {e}")
                vision_dead = True
        for k, s in enumerate(series if reading else []):
            def prog(frac, msg, k=k):
                tell(progress=0.5 + (k + frac) / n * 0.45, message=msg)

            if not vision_dead:
                try:
                    analysis.vision_series(s["series_uid"], prog, profile_id=pid)
                except (ollama_client.VisionUnsupported, gpu.GpuBusy) as e:
                    errors.append(str(e))
                    vision_dead = True
                except Exception as e:
                    failed(f"MedGemma ({s['description']})", e, "vision failed")
        if "summary" in steps and not gpu_dead:
            def sprog(f, m):
                tell(progress=0.96, message=m)
            try:
                gpu.room_for_model(config.TEXT_MODEL, sprog)   # same rule as the reading model
                analysis.summarize_study(study_uid, sprog, profile_id=pid)
            except Exception as e:
                failed("Summary", e)
        if errors:
            tell("error", " | ".join(errors)[:1500], 1)
        else:
            tell("done", f"Analyzed {len(series)} series", 1)
    except Exception as e:
        if still_theirs():
            log.error(traceback.format_exc())
            db.update_job(jid, "error", f"Analysis failed: {e}")
    finally:
        if not still_theirs():   # whatever happened above
            log.info("analysis %s stopped: the scan was deleted", jid)
            # only of a scan that is gone altogether: of one in use, removal leaves everything
            volume3d.discard(s["series_uid"] for s in series)
            db.update_job(jid, "error", SCAN_DELETED, 1)
        _mr_done(jid)
        _ss_done(jid)


def enqueue_compare(set_id):
    from .compare import store
    s = store.get_set(set_id)
    if not s:
        return None
    store.mark_queued(set_id)  # visible as "waiting" at once; the API refuses a second enqueue
    jid = db.new_job("compare", s.get("seq") or f"comparison {set_id}", "Waiting to align",
                     profile_id=s["profile_id"])
    if jid is None:
        return None
    _compare_q.put((jid, set_id))
    return jid


def run_compare(jid, set_id):
    """One compare job (the worker loop body); never raises."""
    from .compare import prepare, store
    tell = _teller(jid, lambda: store.get_set(set_id) is not None)
    try:
        tell("running", "Starting")
        prepare.prepare_set(set_id, lambda frac, msg: tell(progress=frac, message=msg))
        s = store.get_set(set_id)
        if s is None:
            raise _Deleted()
        if s.get("status") == "ready":
            tell("done", s.get("message") or "Comparison ready", 1)
        else:
            tell("error", s.get("message") or "Comparison failed", 1)
    except _Deleted:
        with removal.delete() as (_, files):
            files.append(store.set_folder(set_id))
        db.update_job(jid, "done", "Comparison was deleted", 1)
    except Exception as e:
        log.exception("compare failed")
        db.update_job(jid, "error", f"Comparison failed: {e}")


def _compare_worker():
    while True:
        jid, set_id = _compare_q.get()
        run_compare(jid, set_id)


# (series_uid, label map) -> job id of a queued / running mesh build (GET .../meshes/{map}.json
# answers 202 with this id instead of queueing a second build)
_mesh_pending = {}
_mesh_lock = threading.Lock()  # serialises enqueue_meshes (check + job row + claim)


def meshes_pending(series_uid, label_map):
    """Job id of a queued or running mesh build for this series and map, else None."""
    with _mr_lock:
        return _mesh_pending.get((series_uid, label_map))


def enqueue_meshes(series_uid, label_map):
    """Queue a smooth-surface build (medvault/meshes.py) for one series and label map; returns
    the job id, or the id of the build already queued/running for it. Check, job row and
    claim happen under one lock, so two first requests at once share one job."""
    key = (series_uid, label_map)
    with _mesh_lock:
        with _mr_lock:
            jid = _mesh_pending.get(key)
        if jid:
            return jid
        row = db.one("SELECT description, study_uid, dicom_uid FROM series WHERE series_uid=?", (series_uid,)) or {}
        what = "brain" if label_map == "brain" else "organ"
        jid = db.new_job("meshes", f"{row.get('description') or row.get('dicom_uid')} ({what} surfaces)",
                         "Waiting to build the 3D surfaces",
                         profile_id=db.profile_of_series(series_uid), study_uid=row.get("study_uid"))
        if jid is None:
            return None
        with _mr_lock:
            _mesh_pending[key] = jid
    _mesh_q.put((jid, series_uid, label_map))
    return jid


def run_meshes(jid, series_uid, label_map):
    """One mesh job (the worker loop body); never raises. The claim is released at the end."""
    def still_theirs():
        row = db.one("SELECT study_uid FROM series WHERE series_uid=?", (series_uid,))
        return row is not None and _still_theirs(jid, row["study_uid"])
    tell = _teller(jid, still_theirs)
    try:
        tell("running", "Building the 3D surfaces")
        meshes.build(series_uid, label_map, lambda frac, msg: tell(progress=frac, message=msg))
        idx = meshes.cached(series_uid, label_map) or {}
        tell("done", f"Built {len(idx.get('labels') or [])} 3D surfaces", 1)
    except Exception as e:
        if still_theirs():
            log.exception("mesh build failed")
            db.update_job(jid, "error", f"The 3D surfaces could not be built: {e}", 1)
    finally:
        if not still_theirs():
            log.info("mesh job %s stopped: the scan was deleted", jid)
            volume3d.discard([series_uid])
            db.update_job(jid, "error", SCAN_DELETED, 1)
        with _mr_lock:
            if _mesh_pending.get((series_uid, label_map)) == jid:
                del _mesh_pending[(series_uid, label_map)]


def _mesh_worker():
    while True:
        run_meshes(*_mesh_q.get())


def recent(pid, limit):
    """That person's latest jobs. A queued one stuck behind somebody else's (each kind has its
    own worker) says so, and nothing more about theirs."""
    jobs = db.rows("SELECT * FROM jobs WHERE profile_id=? ORDER BY id DESC LIMIT ?", (pid, limit))
    ahead = {r["kind"] for r in db.rows(
        "SELECT kind FROM jobs WHERE status='running' AND profile_id IS NOT ?", (pid,))}
    for j in jobs:
        j["question"] = json.loads(j["question"]) if j["question"] else None
        if j["status"] == "queued" and j["kind"] in ahead:
            j["message"] = "Waiting for another job"
    return jobs


def start():
    threading.Thread(target=_mesh_worker, daemon=True, name="mesh-worker").start()
    threading.Thread(target=_compare_worker, daemon=True, name="compare-worker").start()
    threading.Thread(target=_import_worker, daemon=True, name="import-worker").start()
    threading.Thread(target=_ai_worker, daemon=True, name="ai-worker").start()
