"""Background workers: one for importing discs, one for AI (so the GPU runs one
thing at a time and a new CD can be copied while the AI is busy)."""
import logging
import queue
import shutil
import threading
import traceback
from pathlib import Path

from . import analysis, config, db, gpu, importer, meshes, ollama_client, synthseg, volume3d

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


def enqueue_import(pid, path, label=None, auto_analyze=None, cleanup=False):
    """cleanup: delete `path` once the import has finished (an uploaded batch's staging folder)."""
    jid = db.new_job("import", label or str(path), "Waiting to import", profile_id=pid)
    _import_q.put((jid, str(path), label, config.AUTO_ANALYZE if auto_analyze is None else auto_analyze,
                   cleanup))
    return jid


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
    with _mr_lock:
        if series_uid in _ss_pending:
            return None
        _ss_pending[series_uid] = 0  # reserved; enqueue_analysis fills in the job id
    try:
        return enqueue_analysis(study_uid, [series_uid], (SYNTHSEG_STEP,))
    except Exception:
        with _mr_lock:
            _ss_pending.pop(series_uid, None)
        raise


def enqueue_analysis(study_uid, series_uids=None, steps=DEFAULT_STEPS):
    """steps: "vision", "totalseg" (CT), "totalseg_mr" (MR structure map: the study's
    analysis.mr_auto_pick when series_uids is None, else every eligible MR in series_uids),
    "synthseg" (brain detail: same targets as totalseg_mr, brain studies only), "summary".
    Exactly DEFAULT_STEPS also gets "synthseg" when the service is up at run time."""
    study = db.one("SELECT description FROM studies WHERE study_uid=?", (study_uid,))
    jid = db.new_job("analyze", (study or {}).get("description") or study_uid, "Waiting for the AI",
                     profile_id=db.profile_of_study(study_uid), study_uid=study_uid)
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
        try:  # claim the auto-pick now, so POST /segment / brain-detail answer 409 while queued
            pick = analysis.mr_auto_pick(study_uid)
        except Exception:
            log.exception("MR auto-pick failed")
            pick = None
        if pick:
            if want_mr:
                _mr_mark([pick], jid)
            if want_ss:
                _ss_mark([pick], jid)
    _ai_q.put((jid, study_uid, series_uids, tuple(steps)))
    return jid


def enqueue_segment(study_uid, series_uid):
    """Queue total_mr on one series; None (nothing queued) if one is already queued/running."""
    with _mr_lock:
        if series_uid in _mr_pending:
            return None
        _mr_pending[series_uid] = 0  # reserved; enqueue_analysis fills in the job id
    try:
        return enqueue_analysis(study_uid, [series_uid], ("totalseg_mr",))
    except Exception:
        with _mr_lock:
            _mr_pending.pop(series_uid, None)
        raise


SCAN_DELETED = "The scan was deleted"


def _discard_results(series_uids):
    """Remove what a job wrote for a study that was deleted while it ran."""
    for uid in series_uids:
        shutil.rmtree(volume3d._dir(uid), ignore_errors=True)


def _run_import(jid, path, label, auto, cleanup=False):
    try:
        db.update_job(jid, "running", f"Reading {label or path}")

        def prog(done, total, msg):
            db.update_job(jid, progress=(done / total) if total else 0, message=msg)

        pid = db.one("SELECT profile_id FROM jobs WHERE id=?", (jid,))["profile_id"]
        studies = importer.import_folder(path, label, progress=prog, profile_id=pid)
        if not studies:
            db.update_job(jid, "error", "No DICOM images found on this disc/folder", 1)
            return
        n = sum(studies.values())
        db.update_job(jid, "done", f"Imported {n} images in {len(studies)} studies", 1)
        if auto:
            for s in studies:
                enqueue_analysis(s)
    except Exception as e:
        log.exception("import failed")
        db.update_job(jid, "error", f"Import failed: {e}")
    finally:
        if cleanup:
            shutil.rmtree(path, ignore_errors=True)
            db.execute("DELETE FROM upload_batches WHERE id=?", (Path(path).name,))


def _import_worker():
    while True:
        _run_import(*_import_q.get())


def _ai_worker():
    while True:
        run_analysis(*_ai_q.get())


def run_analysis(jid, study_uid, series_uids, steps):
    """One analysis job (the AI worker loop body); never raises. One thing at a time on the
    GPU: every step runs here, in this one worker thread.

    If the study is deleted while this runs, no further series is started and the job ends as
    an error with nothing left behind."""
    series = []
    try:
        db.update_job(jid, "running", "Starting")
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
                try:
                    pick = analysis.mr_auto_pick(study_uid)
                except Exception:
                    log.exception("MR auto-pick failed")
                    pick = None
                mr_targets = {pick} if pick else set()
                _mr_mark(mr_targets, jid)
                # nothing changed since the last run: keep the labels, don't re-segment
                mr_targets = {u for u in mr_targets if not analysis.mr_labels_current(u)}
        ss_targets = set()
        if SYNTHSEG_STEP in steps:
            if series_uids:
                ss_targets = {s["series_uid"] for s in series}
            else:
                try:
                    pick = analysis.mr_auto_pick(study_uid)
                except Exception:
                    log.exception("MR auto-pick failed")
                    pick = None
                # unchanged since the last run: keep the brain map, don't re-run
                ss_targets = {pick} if pick and not synthseg.labels_current(pick) else set()
                _ss_mark(ss_targets, jid)
        errors = []
        vision_dead = False
        gpu_dead = False   # the GPU stayed busy (another program): skip the rest of the GPU work
        # Two passes, so each kind of GPU work happens once instead of swapping back and forth
        # per series: first every mapping step (TotalSegmentator, SynthSeg), then MedGemma
        # reads images (one model load, after the mapping models have left the GPU).
        reading = "vision" in steps
        for k, s in enumerate(series):
            if not db.study_exists(study_uid):
                break
            def prog(frac, msg, k=k):
                db.update_job(jid, progress=(k + frac) / n * (0.5 if reading else 0.95), message=msg)

            if "totalseg" in steps and not gpu_dead:
                try:
                    analysis.totalseg_series(s["series_uid"], prog)
                except gpu.GpuBusy as e:
                    errors.append(str(e))
                    gpu_dead = True
                except Exception as e:
                    log.exception("totalseg failed")
                    errors.append(f"TotalSegmentator ({s['description']}): {e}")
            if s["series_uid"] in mr_targets and not gpu_dead:
                try:
                    analysis.totalseg_mr_series(s["series_uid"], prog)
                except gpu.GpuBusy as e:
                    errors.append(str(e))
                    gpu_dead = True
                except Exception as e:
                    log.exception("totalseg_mr failed")
                    errors.append(f"TotalSegmentator MR ({s['description']}): {e}")
            if s["series_uid"] in ss_targets:
                # after total_mr, so its "brain" label can mark a brain study
                try:
                    synthseg.segment_series(s["series_uid"], prog)
                except Exception as e:
                    log.exception("synthseg failed")
                    errors.append(f"SynthSeg ({s['description']}): {e}")
        if gpu_dead:
            reading = False
        if reading and series:
            try:   # the GPU is shared: wait until the reading model fits next to other programs
                gpu.room_for_model(config.VISION_MODEL, lambda f, m: db.update_job(jid, progress=0.5, message=m))
            except gpu.GpuBusy as e:
                errors.append(f"MedGemma: {e}")
                vision_dead = True
        for k, s in enumerate(series if reading else []):
            if not db.study_exists(study_uid):
                break
            def prog(frac, msg, k=k):
                db.update_job(jid, progress=0.5 + (k + frac) / n * 0.45, message=msg)

            if not vision_dead:
                try:
                    analysis.vision_series(s["series_uid"], prog)
                except (ollama_client.VisionUnsupported, gpu.GpuBusy) as e:
                    errors.append(str(e))
                    vision_dead = True
                except Exception as e:
                    log.exception("vision failed")
                    errors.append(f"MedGemma ({s['description']}): {e}")
        if "summary" in steps and not gpu_dead and db.study_exists(study_uid):
            def sprog(f, m):
                db.update_job(jid, progress=0.96, message=m)
            try:
                gpu.room_for_model(config.TEXT_MODEL, sprog)   # same rule as the reading model
                analysis.summarize_study(study_uid, sprog)
            except gpu.GpuBusy as e:
                errors.append(f"Summary: {e}")
            except Exception as e:
                errors.append(f"Summary: {e}")
        if errors:
            db.update_job(jid, "error", " | ".join(errors)[:1500], 1)
        else:
            db.update_job(jid, "done", f"Analyzed {len(series)} series", 1)
    except Exception as e:
        log.error(traceback.format_exc())
        db.update_job(jid, "error", f"Analysis failed: {e}")
    finally:
        if not db.study_exists(study_uid):   # whatever happened above
            _discard_results(s["series_uid"] for s in series)
            db.update_job(jid, "error", SCAN_DELETED, 1)
        _mr_done(jid)
        _ss_done(jid)


def enqueue_compare(set_id):
    from .compare import store
    s = store.get_set(set_id) or {}
    store.mark_queued(set_id)  # visible as "waiting" at once; the API refuses a second enqueue
    jid = db.new_job("compare", s.get("seq") or f"comparison {set_id}", "Waiting to align",
                     profile_id=s.get("profile_id"))
    _compare_q.put((jid, set_id))
    return jid


def run_compare(jid, set_id):
    """One compare job (the worker loop body); never raises."""
    from .compare import prepare, store
    try:
        db.update_job(jid, "running", "Starting")

        def prog(frac, msg):
            db.update_job(jid, progress=frac, message=msg)

        prepare.prepare_set(set_id, prog)
        s = store.get_set(set_id)
        if s is None:
            shutil.rmtree(config.RESULTS_DIR / "compare" / str(set_id), ignore_errors=True)
            db.update_job(jid, "done", "Comparison was deleted", 1)
        elif s.get("status") == "ready":
            db.update_job(jid, "done", s.get("message") or "Comparison ready", 1)
        else:
            db.update_job(jid, "error", s.get("message") or "Comparison failed", 1)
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
        row = db.one("SELECT description, study_uid FROM series WHERE series_uid=?", (series_uid,)) or {}
        what = "brain" if label_map == "brain" else "organ"
        jid = db.new_job("meshes", f"{row.get('description') or series_uid} ({what} surfaces)",
                         "Waiting to build the 3D surfaces",
                         profile_id=db.profile_of_series(series_uid), study_uid=row.get("study_uid"))
        with _mr_lock:
            _mesh_pending[key] = jid
    _mesh_q.put((jid, series_uid, label_map))
    return jid


def run_meshes(jid, series_uid, label_map):
    """One mesh job (the worker loop body); never raises. The claim is released at the end."""
    try:
        db.update_job(jid, "running", "Building the 3D surfaces")

        def prog(frac, msg):
            db.update_job(jid, progress=frac, message=msg)

        meshes.build(series_uid, label_map, prog)
        idx = meshes.cached(series_uid, label_map) or {}
        db.update_job(jid, "done", f"Built {len(idx.get('labels') or [])} 3D surfaces", 1)
    except Exception as e:
        log.exception("mesh build failed")
        db.update_job(jid, "error", f"The 3D surfaces could not be built: {e}", 1)
    finally:
        if not db.one("SELECT 1 x FROM series WHERE series_uid=?", (series_uid,)):
            _discard_results([series_uid])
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
        if j["status"] == "queued" and j["kind"] in ahead:
            j["message"] = "Waiting for another job"
    return jobs


def start():
    threading.Thread(target=_mesh_worker, daemon=True, name="mesh-worker").start()
    threading.Thread(target=_compare_worker, daemon=True, name="compare-worker").start()
    threading.Thread(target=_import_worker, daemon=True, name="import-worker").start()
    threading.Thread(target=_ai_worker, daemon=True, name="ai-worker").start()
