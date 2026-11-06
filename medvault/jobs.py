"""Background workers: one for importing discs, one for AI (so the GPU runs one
thing at a time and a new CD can be copied while the AI is busy)."""
import logging
import queue
import threading
import traceback

from . import analysis, config, db, importer, ollama_client

log = logging.getLogger("medvault.jobs")

_import_q = queue.Queue()
_ai_q = queue.Queue()
_compare_q = queue.Queue()


def enqueue_import(path, label=None, auto_analyze=None):
    jid = db.new_job("import", label or str(path), "Waiting to import")
    _import_q.put((jid, str(path), label, config.AUTO_ANALYZE if auto_analyze is None else auto_analyze))
    return jid


def enqueue_analysis(study_uid, series_uids=None, steps=("vision", "totalseg", "summary")):
    study = db.one("SELECT description FROM studies WHERE study_uid=?", (study_uid,))
    jid = db.new_job("analyze", (study or {}).get("description") or study_uid, "Waiting for the AI")
    _ai_q.put((jid, study_uid, series_uids, tuple(steps)))
    return jid


def _import_worker():
    while True:
        jid, path, label, auto = _import_q.get()
        try:
            db.update_job(jid, "running", f"Reading {label or path}")

            def prog(done, total, msg):
                db.update_job(jid, progress=(done / total) if total else 0, message=msg)

            studies = importer.import_folder(path, label, progress=prog)
            if not studies:
                db.update_job(jid, "error", "No DICOM images found on this disc/folder", 1)
                continue
            n = sum(studies.values())
            db.update_job(jid, "done", f"Imported {n} images in {len(studies)} studies", 1)
            if auto:
                for s in studies:
                    enqueue_analysis(s)
        except Exception as e:
            log.exception("import failed")
            db.update_job(jid, "error", f"Import failed: {e}")


def _ai_worker():
    while True:
        jid, study_uid, series_uids, steps = _ai_q.get()
        try:
            db.update_job(jid, "running", "Starting")
            series = db.rows("SELECT * FROM series WHERE study_uid=? AND hidden=0 "
                             "ORDER BY series_number", (study_uid,))
            if series_uids:
                series = [s for s in series if s["series_uid"] in series_uids]
            series = [s for s in series if (s["num_files"] or 0) > 0]
            n = max(len(series), 1)
            errors = []
            vision_dead = False
            for k, s in enumerate(series):
                def prog(frac, msg, k=k):
                    db.update_job(jid, progress=(k + frac) / n * 0.95, message=msg)

                if "totalseg" in steps:
                    try:
                        analysis.totalseg_series(s["series_uid"], prog)
                    except Exception as e:
                        log.exception("totalseg failed")
                        errors.append(f"TotalSegmentator ({s['description']}): {e}")
                if "vision" in steps and not vision_dead:
                    try:
                        analysis.vision_series(s["series_uid"], prog)
                    except ollama_client.VisionUnsupported as e:
                        errors.append(str(e))
                        vision_dead = True
                    except Exception as e:
                        log.exception("vision failed")
                        errors.append(f"MedGemma ({s['description']}): {e}")
            if "summary" in steps:
                try:
                    analysis.summarize_study(study_uid, lambda f, m: db.update_job(jid, progress=0.96, message=m))
                except Exception as e:
                    errors.append(f"Summary: {e}")
            if errors:
                db.update_job(jid, "error", " | ".join(errors)[:1500], 1)
            else:
                db.update_job(jid, "done", f"Analyzed {len(series)} series", 1)
        except Exception as e:
            log.error(traceback.format_exc())
            db.update_job(jid, "error", f"Analysis failed: {e}")


def enqueue_compare(set_id):
    from .compare import store
    s = store.get_set(set_id) or {}
    store.mark_queued(set_id)  # visible as "waiting" at once; the API refuses a second enqueue
    jid = db.new_job("compare", s.get("seq") or f"comparison {set_id}", "Waiting to align")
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


def start():
    threading.Thread(target=_compare_worker, daemon=True, name="compare-worker").start()
    threading.Thread(target=_import_worker, daemon=True, name="import-worker").start()
    threading.Thread(target=_ai_worker, daemon=True, name="ai-worker").start()
