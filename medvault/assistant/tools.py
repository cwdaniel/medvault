"""The tools the assistant's model may call. Each returns {"text", "ops", "data"}: text is what
the model reads (and may quote), ops are view commands the frontend executes, data carries ids
for the UI. A failure returns {"text": "", "error": "...", "ops": [], "data": {}} - tools never
raise to the loop.

The screen context (from the frontend): {series_uid, image_index, in_3d, point_lps,
pixel: {image_index, x, y}, measurement_id} - all optional.
"""
import json
import logging
import re

import nibabel as nib
import numpy as np

from .. import analysis, db, jobs, synthseg, volume3d
from ..measure import api as measure_api
from ..measure import compute, store
from ..records import context as records, journey, pages, pictures, providers, public, scores, store as record_store
from ..tags import geometry, validate
from ..tags.images import Bad
from . import catalog, lesions

log = logging.getLogger("medvault.assistant.tools")

NO_SCAN = "No scan is open. Use list_scans to see them and open_scan to open one."
NO_FINDER = ("MedVault has no abnormality finder for this kind of scan ({what}); it can look for "
             "lung nodules, kidney cysts, liver lesions, brain bleeds and fluid around the lungs or heart on "
             "CT, and liver lesions on abdominal MRI. If you click a spot on the scan I can grow and measure "
             "the region there (grow_at).")


def _tool(name, description, props=None, required=()):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": props or {}, "required": list(required)}}}


_UID = {"type": "string", "description": "series_uid of the scan (from list_scans); omit for the scan on screen"}
_WHAT = {"type": "string", "description": "a structure name (e.g. 'left hippocampus', 'liver') or a measurement's label or id"}

TOOLS = [
    _tool("list_scans", "List every scan in the library by date: study, series, modality, images, which "
          "structure maps exist (organs / brain), and which scan is open now."),
    _tool("open_scan", "Open a scan in the viewer (optionally at an image).",
          {"series_uid": {"type": "string", "description": "the scan's series_uid from list_scans, or words that pick it out (its description and date, e.g. 'SAG T1 3D 2026-01-30')"},
           "image_index": {"type": "integer", "description": "0-based"}},
          ["series_uid"]),
    _tool("list_structures", "List the structures mapped on a scan with their volumes in mL (organ map "
          "from TotalSegmentator, brain map from SynthSeg) and any left/right asymmetry notes.",
          {"series_uid": _UID}),
    _tool("map_structures", "Start mapping structures on a scan (a background job of a few minutes): "
          "'organs' = TotalSegmentator organ/bone/vessel map (CT or MR), 'brain' = SynthSeg brain map "
          "(lobes, ventricles, hippocampus...; brain MRI only).",
          {"series_uid": _UID, "which": {"type": "string", "enum": ["organs", "brain"]}}, ["which"]),
    _tool("measure_structure", "Volume (mL), widths (mm, longest first) and centre of one mapped structure.",
          {"name": {"type": "string"}, "series_uid": _UID}, ["name"]),
    _tool("find_abnormalities", "Look for abnormalities with TotalSegmentator's lesion finders (CT: lung "
          "nodules, kidney cysts, liver lesions, brain bleeds, pleural/pericardial effusion; abdominal MRI: "
          "liver lesions). Takes minutes. Everything found is saved as a coloured, measured region.",
          {"series_uid": _UID, "kind": {"type": "string", "description": "'auto' (default) or one task: " + ", ".join(lesions.ALL_TASKS)}}),
    _tool("grow_at", "Grow and measure the region at the point the user last clicked on the scan "
          "(volume in mL and widths in mm); saved as a measurement.",
          {"tolerance": {"type": "number", "description": "how different a voxel may be and still count (scan units); omit for the default"}}),
    _tool("list_measurements", "The saved measurements (rulers, diameters, angles, areas, volumes, found "
          "regions) with their values and dates.",
          {"scope": {"type": "string", "enum": ["scan", "all"], "description": "the open scan, or every scan"}}),
    _tool("compare_over_time", "How a structure's volume or a measurement changed between dates.",
          {"what": _WHAT, "from_date": {"type": "string", "description": "YYYY-MM-DD (default: earliest)"},
           "to_date": {"type": "string", "description": "YYYY-MM-DD (default: latest)"}}, ["what"]),
    _tool("show_structures", "Show structures in colour in the 3D view: only these (others hidden or faded), "
          "or everything again.",
          {"names": {"type": "array", "items": {"type": "string"}, "description": "structure names, or ['all']"},
           "how": {"type": "string", "enum": ["only", "fade_others", "everything"]}}, ["names"]),
    _tool("set_view", "Switch the viewer between the 2D slices and the rotatable 3D view.",
          {"mode": {"type": "string", "enum": ["2d", "3d"]}}, ["mode"]),
    _tool("focus_on", "Move the viewer to a structure or a measurement (the slice through it; in 3D the "
          "crosshair; a measurement also opens its card).", {"what": _WHAT}, ["what"]),
    _tool("close_up", "Open the Fly view close up on a structure (only it shown) or framed on a measurement.",
          {"what": _WHAT}, ["what"]),
    _tool("update_measurement", "Rename or recolour a measurement.",
          {"id": {"type": "integer"}, "label": {"type": "string"}, "color": {"type": "string", "description": "#rrggbb"}}, ["id"]),
    _tool("delete_measurement", "Delete a measurement.", {"id": {"type": "integer"}}, ["id"]),
    _tool("look_at_image", "Ask the picture model (MedGemma) what it sees on the image shown (or a given one). "
          "An impression of the picture, not a measurement.",
          {"question": {"type": "string"}, "image_index": {"type": "integer"}}, ["question"]),
    _tool("patient_records", "An overview: the patient's health profile, where it hurts now, their latest lab results, newest visits and "
          "reports, and every exam's details and AI summary."),
    _tool("lab_results", "Lab results and measurements such as blood pressure. With a name: every result of that test "
          "over time. Without: the latest result of every test, those outside their range first.",
          {"name": {"type": "string", "description": "a test, e.g. 'hemoglobin a1c', 'LDL', 'blood pressure', or a panel for all of its values, e.g. 'EKG', 'blood count'"}}),
    _tool("search_records", "Search the health records: visits, doctors' notes, test reports, procedures, vaccines, "
          "medicines, allergies, conditions, documents.",
          {"words": {"type": "string", "description": "words that have to be in it, e.g. a doctor's name or 'knee'"},
           "kind": {"type": "string", "enum": list(record_store.KINDS)},
           "from_date": {"type": "string", "description": "YYYY-MM-DD"},
           "to_date": {"type": "string", "description": "YYYY-MM-DD"}}),
    _tool("read_record", "The whole text of one health record; of a visit also everything that belongs to it: results, notes, reports, medicines.",
          {"id": {"type": "integer", "description": "the number after 'record' in what the other tools gave"}}, ["id"]),
    _tool("health_journey", "The patient's journey over time, put together from all visits: how one thing led to the next, where each problem stands, how each doctor "
          "sees it (from their notes), what was asked for and hasn't happened yet on the doctors' or the patient's side, and every date. For timelines, "
          "'what did I miss', 'what am I waiting for', 'what does Dr. X think'.",
          {"provider": {"type": "string", "description": "only what has to do with this doctor"},
           "words": {"type": "string", "description": "only what has to do with this problem or test, e.g. 'dizziness'"}}),
    _tool("look_at_document", "Ask the picture model (MedGemma) what it sees on the pictures in a document of the health records: a PDF or photo, "
          "such as photos of the retina, an EKG or ultrasound pictures. An impression, not a diagnosis.",
          {"question": {"type": "string"}, "file_id": {"type": "integer", "description": "the number after 'file'"},
           "record_id": {"type": "integer", "description": "or the number after 'record', for the document it came from or that is attached to it"},
           "page": {"type": "integer", "description": "from 1; without it, the first pages with photos"}}, ["question"]),
    _tool("provider_details", "The patient's doctors and other providers: specialty, office, phone, and for those that were looked up what is public: "
          "training, certifications, languages, patients' reviews, money from drug and device companies, research, hospitals, what they do and prescribe most.",
          {"name": {"type": "string", "description": "a doctor's name or a specialty; without it, a list of all"}}),
]
TOOL_NAMES = [t["function"]["name"] for t in TOOLS]


def ok(text, ops=None, data=None, cards=None):
    """cards: measurements the reply should show as clickable pictures ([card(m), ...])."""
    out = {"text": text, "ops": ops or [], "data": data or {}}
    if cards:
        out["cards"] = cards
    return out


def card(m):
    """What the chat shows for a measurement: its snapshot, label and value; a click opens it."""
    return {"kind": "measurement", "id": m["id"], "label": m.get("label") or measure_api_kind_name(m["kind"]),
            "text": compute.format_values(m["kind"], m["values"]), "series_uid": m["series_uid"],
            "study_uid": m["study_uid"], "color": m.get("color")}


def err(msg):
    return {"text": "", "error": str(msg), "ops": [], "data": {}}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def resolve_uid(args, ctx):
    uid = args.get("series_uid") or ctx.get("series_uid")
    if not isinstance(uid, str) or not uid:
        return None, err(NO_SCAN)
    key = catalog.key_of(ctx["profile_id"], uid)
    if not key:   # somebody else's reads like a missing one
        return None, err(f"No scan with series_uid {uid!r}; use list_scans.")
    return key, None


def scan_name(pid, uid):
    s = catalog.scan_summary(pid, uid)
    return f"{s['description']} ({s['date']})" if s else uid


def _row(uid):
    return db.one("SELECT * FROM series WHERE series_uid=?", (uid,))


def _study_date(study_uid):
    st = db.one("SELECT study_date FROM studies WHERE study_uid=?", (study_uid,)) or {}
    return str(st.get("study_date") or "")


def _measurement_line(pid, m):
    text = compute.format_values(m["kind"], m["values"])
    name = m.get("label") or measure_api_kind_name(m["kind"])
    return f"{name}: {text} [measurement id {m['id']}, {scan_name(pid, m['series_uid'])}]"


def measure_api_kind_name(kind):
    return {"ruler": "Ruler", "diameters": "Diameters", "angle": "Angle", "area": "Area",
            "volume_outlines": "Volume", "volume_grow": "Volume (grown)"}.get(kind, kind)


def _own_measurement(mid, ctx):
    """This person's measurement with that id, else None."""
    return next((r for r in store.list_for_profile(ctx["profile_id"]) if r["id"] == mid), None)


def _find_measurement(what, ctx):
    """One of this person's measurements by id ("12", 12, "measurement 12") or label
    (case-insensitive), the open scan's first; None when nothing matches."""
    s = str(what).strip()
    m = re.search(r"\d+", s)
    if m and (s.isdigit() or s.lower().startswith("measurement") or s.lower().startswith("id")):
        row = _own_measurement(int(m.group()), ctx)
        if row:
            return row
    rows = store.list_for_profile(ctx["profile_id"])
    uid = ctx.get("series_uid")
    rows.sort(key=lambda r: 0 if r["series_uid"] == uid else 1)
    low = s.lower()
    for r in rows:
        if (r.get("label") or "").lower() == low:
            return r
    for r in rows:
        if low and low in (r.get("label") or "").lower():
            return r
    return None


def _structure_or_error(pid, uid, name):
    hit, cands = catalog.match_structure(uid, name)
    if hit:
        return hit, None
    if cands:
        return None, err(f"Which one? {name!r} matches: " + ", ".join(c["name"] for c in cands[:12]))
    maps = catalog.maps_of(uid)
    if not maps:
        return None, err(f"{scan_name(pid, uid)} has no structure map yet; map_structures makes one.")
    return None, err(f"No structure called {name!r} on {scan_name(pid, uid)}; list_structures shows the names.")


def _focus_op(uid, lps):
    """Move the viewer to an LPS point: in 2D the slice through it (image_index), in 3D the crosshair."""
    return {"op": "focus", "lps": [round(float(v), 2) for v in lps], "series_uid": uid, "image_index": _image_of(uid, lps)}


def _open_op(uid, image_index=None):
    row = _row(uid) or {}
    return {"op": "open_series", "series_uid": uid, "study_uid": row.get("study_uid"), "image_index": image_index}


def _image_of(uid, lps):
    try:
        geoms = measure_api._geoms(uid)
        hit = validate._nearest_image(geoms, lps) if any(geoms) else None
        return None if hit is None else int(hit[0])
    except Exception:
        return None


def _organ_at(uid, lps):
    """Name of the organ-map structure containing an LPS point, or None."""
    if "organs" not in catalog.maps_of(uid):
        return None
    try:
        img = nib.load(str(volume3d.labels_path(uid)))
        ras = np.array([-lps[0], -lps[1], lps[2], 1.0])
        ijk = np.rint(np.linalg.inv(np.asarray(img.affine, float)) @ ras)[:3].astype(int)
        shape = img.shape[:3]
        if np.any(ijk < 0) or np.any(ijk >= np.array(shape)):
            return None
        v = int(np.asarray(img.dataobj)[tuple(ijk)])
        if not v:
            return None
        names = json.loads(volume3d.labels_json_path(uid).read_text())
        raw = names.get(str(v))
        return catalog.pretty(raw) if raw else None
    except Exception:
        return None


def _default_tolerance(uid, image_index=None):
    """The viewer's default: 12 % of the display window (CT: the 400 HU soft-tissue window;
    MR: the scan's own window from its DICOM header, as the viewer's "auto" shows it, else the
    middle image's 0.5-99.5 percentile range, as imaging._window falls back to)."""
    from .. import imaging
    row = _row(uid)
    if (row.get("modality") or "").upper() == "CT":
        return 48.0
    try:
        n = len(imaging.get_index(uid).entries)
        i = int(image_index) if isinstance(image_index, (int, float)) and 0 <= int(image_index) < n else n // 2
        arr, meta = imaging.get_image(uid, i)
        ww = meta.get("ww") if isinstance(meta, dict) else None
        if not ww:
            lo, hi = np.percentile(np.asarray(arr, np.float32), (0.5, 99.5))
            ww = float(hi - lo)
        return max(round(float(ww) * 0.12, 2), 0.01)
    except Exception:
        return 60.0


# ---------------------------------------------------------------------------
# the tools
# ---------------------------------------------------------------------------

def t_list_scans(args, ctx):
    scans = catalog.list_scans(ctx["profile_id"], ctx.get("series_uid"))
    if not scans:
        return ok("The library is empty: no scans yet.")
    lines = []
    for st in scans:
        lines.append(f"{st['date']} — {st['description'] or 'untitled study'} ({st['modality']})")
        for s in st["series"]:
            bits = [f"{s['images']} images"]
            if s["has_3d"]:
                bits.append("3D")
            if s["maps"]:
                bits.append("maps: " + ", ".join(s["maps"]))
            if s["open"]:
                bits.append("OPEN NOW")
            lines.append(f"  • {s['description']} [{s['modality']}] series_uid={s['series_uid']} — " + ", ".join(bits))
    return ok("\n".join(lines), data={"scans": scans})


_MONTHS = {"jan": "01", "feb": "02", "mar": "03", "apr": "04", "may": "05", "jun": "06", "jul": "07",
           "aug": "08", "sep": "09", "oct": "10", "nov": "11", "dec": "12"}
_FILLER = {"the", "my", "a", "an", "scan", "scans", "one", "series", "from", "of", "in", "on", "please", "open",
           "mri", "mr", "ct", "xray", "x-ray", "image", "images", "study", "exam"}


def find_scan(pid, text):
    """One of person pid's scans, named by its series_uid, or loosely by words from its
    description, study and date ("SAG T1 3D 2026", "brain mri sag t1"): (series_uid, candidates)."""
    if not isinstance(text, str) or not text.strip():
        return None, []
    key = catalog.key_of(pid, text)
    if key:
        return key, []
    low = text.lower()
    for name, num in _MONTHS.items():  # "january 2026" -> "2026-01"
        low = re.sub(rf"\b{name}\w*\s+(\d{{4}})\b", rf"\1-{num}", low)
        low = re.sub(rf"\b(\d{{4}})\s+{name}\w*\b", rf"\1-{num}", low)
    words = [w for w in re.sub(r"[^a-z0-9-]+", " ", low).split() if w not in _FILLER]
    if not words:
        return None, []
    scored = []
    for st in catalog.list_scans(pid):
        for s in st["series"]:
            hay = f"{st['date']} {st['date'].replace('-', '')} {st['description']} {s['description']} {s['modality']}".lower()
            hay_words = set(re.sub(r"[^a-z0-9-]+", " ", hay).split())
            n = sum(1 for w in words if w in hay_words or (len(w) >= 4 and w in hay))
            if n:
                scored.append((n, s["description"].lower() == " ".join(words), st, s))
    if not scored:
        return None, []
    best = max(n for n, _, _, _ in scored)
    cands = [c for c in scored if c[0] == best]
    if len(cands) > 1:
        exact = [c for c in cands if c[1]]
        if len(exact) == 1:
            cands = exact
    if len(cands) == 1 and best >= 1:
        return cands[0][3]["series_uid"], []
    return None, [f"{s['description']} ({st['date']}) series_uid={s['series_uid']}" for _, _, st, s in cands[:12]]


def t_open_scan(args, ctx):
    uid, cands = find_scan(ctx["profile_id"], args.get("series_uid"))
    if not uid and cands:
        return err("Which one? " + "; ".join(cands))
    s = catalog.scan_summary(ctx["profile_id"], uid) if uid else None
    if not s:
        return err(f"No scan called {args.get('series_uid')!r}; use list_scans for the names and series_uids.")
    i = args.get("image_index")
    i = int(i) if isinstance(i, (int, float)) and 0 <= int(i) < max(s["images"], 1) else None
    maps = ", ".join(s["maps"]) or "none yet"
    text = (f"Opened {s['description']} ({s['date']}, {s['modality']}, {s['images']} images"
            + (f", image {i + 1}" if i is not None else "") + f"). Structure maps: {maps}.")
    return ok(text, [_open_op(uid, i)], {"series_uid": uid})


def t_list_structures(args, ctx):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    items = catalog.structures(uid)
    if not items:
        row = _row(uid)
        brain = synthseg.why_not(row) is None
        which = "which='brain' (SynthSeg brain map)" if brain else "which='organs' (TotalSegmentator)"
        return ok(f"{scan_name(ctx['profile_id'], uid)} has no structure map yet, so no structure volumes are known. "
                  f"map_structures with {which} would make one (a few minutes).")
    lines = [f"Structures on {scan_name(ctx['profile_id'], uid)}:"]
    for s in items:
        lines.append(f"  • {s['name']}: {catalog.fmt_ml(s['volume_ml'])} ({s['map']} map)")
    fl = catalog.flags(uid)
    if fl:
        lines.append("Notes from the organ map: " + " ".join(fl))
    return ok("\n".join(lines), data={"structures": [{k: v for k, v in s.items() if k != "raw"} for s in items]})


def t_map_structures(args, ctx):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    which = args.get("which") or "organs"
    row = _row(uid)
    if which == "brain":
        reason = synthseg.why_not(row)
        if reason:
            return err(f"Can't map brain detail on {scan_name(ctx['profile_id'], uid)}: {reason}")
        if not synthseg.available():
            return err(f"The SynthSeg service is not running. {synthseg.START_MSG}")
        jid = jobs.enqueue_brain_detail(row["study_uid"], uid)
        what = "brain map (SynthSeg)"
    elif (row.get("modality") or "").upper() == "CT":
        if not analysis.totalseg_available():
            return err("TotalSegmentator is not installed (run setup.bat again).")
        jid = jobs.enqueue_analysis(row["study_uid"], [uid], ("totalseg",))
        what = "organ map (TotalSegmentator)"
    else:
        reason = analysis.can_segment_mr(row)
        if reason:
            return err(f"Can't map structures on {scan_name(ctx['profile_id'], uid)}: {reason}")
        jid = jobs.enqueue_segment(row["study_uid"], uid)
        what = "structure map (TotalSegmentator total_mr)"
    if jid is None and not db.study_exists(row["study_uid"]):
        return err(jobs.SCAN_DELETED)
    if jid is None:
        return ok(f"The {what} for {scan_name(ctx['profile_id'], uid)} is already being made; ask again in a few minutes.")
    return ok(f"Started the {what} for {scan_name(ctx['profile_id'], uid)} (job {jid}). It usually takes a few minutes; "
              "the structures will be there when it finishes — ask again then.",
              [{"op": "job_started", "id": jid}], {"job": jid})


def t_measure_structure(args, ctx):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    s, e = _structure_or_error(ctx["profile_id"], uid, args.get("name") or "")
    if e:
        return e
    m = catalog.structure_metrics(uid, s)
    vol = s.get("volume_ml") if s.get("volume_ml") is not None else m["volume_ml"]
    text = (f"{s['name']} on {scan_name(ctx['profile_id'], uid)}: {catalog.fmt_ml(vol)} · {catalog.fmt_axes(m['axes_mm'])} "
            f"(from the {s['map']} map)")
    ops = [_focus_op(uid, m["centre_lps"])] if m["centre_lps"] else []
    return ok(text, ops, {"structure": {k: v for k, v in s.items() if k != "raw"}, "metrics": m})


def _nothing_if_deleted(fn):
    """For the tools that measure for minutes and write as they go: if the scan is deleted
    meanwhile, whatever happened is replaced by an error and its results folder is removed (the
    rows and masks refuse to be stored for a deleted study)."""
    def tool(args, ctx, **kw):
        uid, e = resolve_uid(args, ctx)
        if e:
            return e
        study_uid = _row(uid)["study_uid"]
        try:
            out = fn(args, ctx, **kw)
        except Exception:
            if db.study_exists(study_uid):
                raise
        else:
            if db.study_exists(study_uid):
                return out
        volume3d.discard([uid])
        return err(jobs.SCAN_DELETED)
    return tool


@_nothing_if_deleted
def t_find_abnormalities(args, ctx, progress=None):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    row = _row(uid)
    kind = args.get("kind") or "auto"
    if kind != "auto" and kind not in lesions.ALL_TASKS:
        return err(f"Unknown finder {kind!r}; use 'auto' or one of: " + ", ".join(lesions.ALL_TASKS))
    mod = (row.get("modality") or "").upper()
    if kind != "auto" and kind not in (lesions.CT_TASKS if mod == "CT" else lesions.MR_TASKS if mod == "MR" else {}):
        fits = "CT scans" if kind in lesions.CT_TASKS else "abdominal MRI"
        return err(f"The {lesions.TASK_WORDS[kind]} finder is for {fits}; this is {mod or 'another kind of'} scan. "
                   + NO_FINDER.format(what=f"{mod} {(row.get('body_part') or '').lower()}".strip()))
    tasks = [kind] if kind != "auto" else lesions.tasks_for(row, catalog.structures(uid))
    if not tasks:
        what = " ".join(x for x in ((row.get("modality") or ""), (row.get("body_part") or "").lower()) if x)
        return ok(NO_FINDER.format(what=what or "this scan"))
    if not analysis.totalseg_available():
        return err("TotalSegmentator is not installed (run setup.bat again), so nothing can be searched.")
    found, failed = [], []
    for t in tasks:
        if not db.study_exists(row["study_uid"]):
            break
        try:
            found += lesions.find(uid, t, progress=progress)
        except Exception as ex:  # one finder failing must not lose the others' results
            log.exception("finder %s failed on %s", t, uid)
            failed.append(f"{lesions.TASK_WORDS[t]}: {ex}")
    words = ", ".join(lesions.TASK_WORDS[t] for t in tasks)
    if not found:
        text = f"Nothing found on {scan_name(ctx['profile_id'], uid)} (looked for {words})."
        if failed:
            text += " Problems: " + "; ".join(failed)
        return ok(text, [{"op": "refresh_measurements"}])
    found.sort(key=lambda m: -(m["values"] or {}).get("volume_ml", 0))
    lines = [f"Found {len(found)} on {scan_name(ctx['profile_id'], uid)} (looked for {words}); each is saved as a coloured, measured region:"]
    for m in found:
        p = m["points_lps"][0]
        where = _organ_at(uid, p)
        i = _image_of(uid, p)
        bits = [compute.format_values(m["kind"], m["values"])]
        if where:
            bits.append(f"in the {where}")
        if i is not None:
            bits.append(f"image {i + 1}")
        lines.append(f"  • {m['label']}: " + ", ".join(bits) + f" [measurement id {m['id']}]")
    if failed:
        lines.append("Problems: " + "; ".join(failed))
    big = found[0]
    ops = [_open_op(uid, _image_of(uid, big["points_lps"][0])), {"op": "refresh_measurements"},
           _focus_op(uid, big["points_lps"][0]), {"op": "measurement_focus", "id": big["id"]}]
    return ok("\n".join(lines), ops, {"measurement_ids": [m["id"] for m in found]}, [card(m) for m in found])


@_nothing_if_deleted
def t_grow_at(args, ctx):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    body = {"series_uid": uid, "kind": "volume_grow"}
    p = ctx.get("point_lps")
    px = ctx.get("pixel")
    if isinstance(p, (list, tuple)) and len(p) == 3:
        body["points_ras"] = [geometry.lps_to_ras(p)]
    elif isinstance(px, dict) and all(k in px for k in ("image_index", "x", "y")):
        body["image_index"] = px["image_index"]
        body["pixel_points"] = [[px["x"], px["y"]]]
    else:
        return err("No point to grow from: click the spot on the scan first (in 2D or 3D), then ask again.")
    tol = args.get("tolerance")
    body["tolerance"] = float(tol) if isinstance(tol, (int, float)) and tol > 0 else _default_tolerance(uid, ctx.get("image_index"))
    n = store.count(db.profile_of_series(uid))
    fields = {"study_uid": _row(uid)["study_uid"], "series_uid": uid, "kind": "volume_grow", "label": None,
              "color": measure_api.PALETTE[n % len(measure_api.PALETTE)]}
    try:
        mid = measure_api._create_volume(uid, "volume_grow", body, fields)
    except Bad as ex:
        return err(str(ex))
    m = store.get(mid)
    text = (f"Grown region at the clicked spot on {scan_name(ctx['profile_id'], uid)}: {compute.format_values('volume_grow', m['values'])} "
            f"(tolerance {body['tolerance']:g}; saved as measurement id {mid}).")
    if (m["values"] or {}).get("limited"):
        text += " It reached the growing limit, so it may be part of something larger."
    return ok(text, [_open_op(uid, _image_of(uid, m["points_lps"][0])), {"op": "refresh_measurements"},
                     {"op": "measurement_focus", "id": mid}], {"measurement_id": mid}, [card(m)])


def t_list_measurements(args, ctx):
    scope = args.get("scope") or ("scan" if ctx.get("series_uid") else "all")
    if scope == "scan":
        uid, e = resolve_uid(args, ctx)
        if e:
            return e
        rows = store.list_for_series(uid)
    else:
        rows = store.list_for_profile(ctx["profile_id"])
    if not rows:
        return ok("No measurements saved" + (f" on {scan_name(ctx['profile_id'], uid)}" if scope == "scan" else "") + ".")
    return ok("\n".join(_measurement_line(ctx["profile_id"], m) for m in rows), data={"ids": [m["id"] for m in rows]})


def _parse_date(s):
    if not s:
        return None
    d = re.sub(r"\D", "", str(s))
    return d if len(d) == 8 else None


def _structure_history(what, ctx):
    """[(yyyymmdd, date text, scan name, volume_ml)] of a structure on every mapped scan."""
    out = []
    for st in catalog.list_scans(ctx["profile_id"]):
        for s in st["series"]:
            if not s["maps"]:
                continue
            hit, _ = catalog.match_structure(s["series_uid"], what)
            if not hit:
                continue
            vol = hit.get("volume_ml")
            if vol is None:
                vol = catalog.structure_metrics(s["series_uid"], hit)["volume_ml"]
            out.append((re.sub(r"\D", "", st["date"]), st["date"], s["description"], hit["name"], float(vol)))
    out.sort(key=lambda t: t[0])
    return out


def _change_line(a, b, unit="mL"):
    d = b[1] - a[1]
    pct = f" ({d / a[1] * 100:+.0f}%)" if a[1] else ""
    return f"Change {a[0]} → {b[0]}: {d:+.2f} {unit}{pct}"


def t_compare_over_time(args, ctx):
    what = str(args.get("what") or "").strip()
    if not what:
        return err("Say what to compare: a structure name or a measurement label / id.")
    f, t = _parse_date(args.get("from_date")), _parse_date(args.get("to_date"))
    hist = _structure_history(what, ctx)
    if hist:
        lines = [f"{hist[0][3]} volume by date:"] + [f"  {h[1]} ({h[2]}): {catalog.fmt_ml(h[4])}" for h in hist]
        a = next((h for h in hist if not f or h[0] >= f), hist[0])
        b = next((h for h in reversed(hist) if not t or h[0] <= t), hist[-1])
        if a is not b:
            lines.append(_change_line((a[1], a[4]), (b[1], b[4])))
        elif len(hist) == 1:
            lines.append("Only one date has a map of it; map the other scans (map_structures) to compare.")
        return ok("\n".join(lines), data={"history": [{"date": h[1], "scan": h[2], "volume_ml": h[4]} for h in hist]})
    m = _find_measurement(what, ctx)
    if not m:
        return err(f"Nothing called {what!r}: no mapped structure with that name and no measurement with that label.")
    # a measurement: fill in the other dates it can be re-measured on, then read its chain
    added = []
    try:
        for tgt in measure_api._targets(m["id"]):
            if tgt.get("measurement_id") is None:
                try:
                    measure_api._same_spot(m["id"], {"target_series_uid": tgt["series_uid"]})
                    added.append(tgt["date"])
                except Bad as ex:
                    log.info("same spot on %s: %s", tgt["date"], ex)
    except Exception:
        log.exception("targets failed")
    # a chain follows the links between measurements, wherever they lead: keep this person's
    own = {r["id"] for r in store.list_for_profile(ctx["profile_id"])}
    chain = [e for e in measure_api.chain_entries(m["id"]) if e["id"] in own]
    label = m.get("label") or measure_api_kind_name(m["kind"])
    lines = [f"{label} over time:"] + [f"  {measure_api.chain_entry_text(e)}" for e in chain]
    vols = [(e["date"], (e["values"] or {}).get("volume_ml")) for e in chain]
    nums = [(d, v) for d, v in vols if isinstance(v, (int, float))]
    if len(nums) >= 2:
        lines.append(_change_line(nums[0], nums[-1]))
    if len(chain) < 2:
        lines.append("Only one date has this measurement; it can be measured on another date once a "
                     "comparison between the two scans exists (Compare dates).")
    if added:
        lines.append("Measured the same spot on: " + ", ".join(added) + " (approximate, mapped through the comparison).")
    ops = [{"op": "refresh_measurements"}] if added else []
    cards = [card(r) for r in (store.get(e["id"]) for e in chain) if r]
    return ok("\n".join(lines), ops, {"measurement_id": m["id"], "chain": chain}, cards)


def t_show_structures(args, ctx):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    names = args.get("names") or []
    if isinstance(names, str):
        names = [names]
    how = args.get("how") or "only"
    if how == "everything" or [n.lower() for n in names] == ["all"]:
        return ok(f"Showing every structure on {scan_name(ctx['profile_id'], uid)} in 3D.",
                  [{"op": "show_3d", "on": True}, {"op": "show_only", "ids": None, "mode": "hide", "map": None}])
    ids, found, problems, smap = [], [], [], None
    for n in names:
        s, e = _structure_or_error(ctx["profile_id"], uid, n)
        if s and smap and s["map"] != smap:
            problems.append(f"{s['name']} is on the {s['map']} map, not the {smap} map shown; left out.")
        elif s:
            ids.append(s["id"]); found.append(s["name"]); smap = s["map"]
        else:
            problems.append(e["error"])
    if not ids:
        return err(" ".join(problems) or "Say which structures to show.")
    mode = "fade" if how == "fade_others" else "hide"
    text = f"Showing only {', '.join(found)} in 3D on {scan_name(ctx['profile_id'], uid)} (the rest {'faded' if mode == 'fade' else 'hidden'})."
    if problems:
        text += " " + " ".join(problems)
    return ok(text, [{"op": "show_3d", "on": True}, {"op": "show_only", "ids": ids, "mode": mode, "map": smap}], {"ids": ids})


def t_set_view(args, ctx):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    on = str(args.get("mode") or "").lower() == "3d"
    if on and not (catalog.scan_summary(ctx["profile_id"], uid) or {}).get("has_3d"):
        return err(f"{scan_name(ctx['profile_id'], uid)} has no 3D view (it isn't a 3D stack).")
    return ok(f"Switched to the {'3D' if on else '2D slice'} view of {scan_name(ctx['profile_id'], uid)}.", [{"op": "show_3d", "on": on}])


def _target(args, ctx):
    """('structure', uid, s) | ('measurement', m) | error for focus_on / close_up."""
    what = str(args.get("what") or "").strip()
    uid, _ = resolve_uid({}, ctx)   # the open scan, if it is this person's
    if uid and catalog.maps_of(uid):
        hit, cands = catalog.match_structure(uid, what)
        if hit:
            return ("structure", uid, hit), None
        if cands:
            return None, err(f"Which one? {what!r} matches: " + ", ".join(c["name"] for c in cands[:12]))
    m = _find_measurement(what, ctx)
    if m:
        return ("measurement", m), None
    return None, err(f"Nothing called {what!r} on the open scan (structures need a map; measurements by label or id).")


def t_focus_on(args, ctx):
    tgt, e = _target(args, ctx)
    if e:
        return e
    if tgt[0] == "structure":
        _, uid, s = tgt
        m = catalog.structure_metrics(uid, s)
        if not m["centre_lps"]:
            return err(f"{s['name']} has no voxels on this map.")
        return ok(f"Moved the view to {s['name']} on {scan_name(ctx['profile_id'], uid)}.", [_focus_op(uid, m["centre_lps"])])
    m = tgt[1]
    ops = []
    if m["series_uid"] != ctx.get("series_uid"):
        ops.append(_open_op(m["series_uid"]))
    if m.get("points_lps"):
        flat = measure_api._flat_points(m)[0]
        ops.append(_focus_op(m["series_uid"], np.mean(np.asarray(flat, float), axis=0)))
    ops.append({"op": "measurement_focus", "id": m["id"]})
    return ok(f"Showing {m.get('label') or measure_api_kind_name(m['kind'])} ({compute.format_values(m['kind'], m['values'])}).", ops, cards=[card(m)])


def t_close_up(args, ctx):
    tgt, e = _target(args, ctx)
    if e:
        return e
    if tgt[0] == "structure":
        _, uid, s = tgt
        return ok(f"Opening Fly close up on {s['name']}.",
                  [{"op": "open_fly", "series_uid": uid, "show_only": [s["id"]], "map": s["map"], "frame": None}])
    m = tgt[1]
    return ok(f"Opening Fly framed on {m.get('label') or measure_api_kind_name(m['kind'])}.",
              [{"op": "open_fly", "series_uid": m["series_uid"], "show_only": None, "map": None,
                "frame": {"kind": "measurement", "id": m["id"]}}])


def t_update_measurement(args, ctx):
    try:
        mid = int(args.get("id"))
    except (TypeError, ValueError):
        return err("id must be a measurement id (a number).")
    if not _own_measurement(mid, ctx):
        return err(f"No measurement with id {mid}.")
    fields = {}
    if args.get("label") is not None:
        fields["label"] = str(args["label"]).strip()[:120] or None
    if args.get("color") is not None:
        c = str(args["color"]).strip().lower()
        if not validate._HEX.fullmatch(c):
            return err("color must be like #ff0000")
        fields["color"] = c
    if not fields:
        return err("Nothing to change: give a label and/or a color.")
    store.update(mid, **fields)
    m = store.get(mid)
    return ok(f"Updated measurement {mid}: now {m.get('label') or 'unnamed'}" + (f", colour {m['color']}" if "color" in fields else "") + ".",
              [{"op": "refresh_measurements"}], {"measurement_id": mid}, [card(m)])


def t_delete_measurement(args, ctx):
    try:
        mid = int(args.get("id"))
    except (TypeError, ValueError):
        return err("id must be a measurement id (a number).")
    m = _own_measurement(mid, ctx)
    if not m:
        return err(f"No measurement with id {mid}.")
    store.delete(mid)
    return ok(f"Deleted {m.get('label') or measure_api_kind_name(m['kind'])} (id {mid}).", [{"op": "refresh_measurements"}])


def t_look_at_image(args, ctx):
    uid, e = resolve_uid(args, ctx)
    if e:
        return e
    i = args.get("image_index")
    if not isinstance(i, (int, float)):
        i = ctx.get("image_index") or 0
    q = str(args.get("question") or "What do you see on this image?")
    try:
        text = analysis.ask_image(uid, int(i), q, profile_id=ctx["profile_id"])
    except Exception as ex:
        return err(f"The picture model couldn't look: {ex}")
    return ok(f"What the picture model sees on image {int(i) + 1} of {scan_name(ctx['profile_id'], uid)} (an impression, not a measurement): {text}",
              [_open_op(uid, int(i))])


def t_patient_records(args, ctx):
    return ok(analysis.records_context(ctx["profile_id"]) or "No health profile or exam summaries are stored yet.")


NO_RECORDS = "Nothing like that is in the health records."


def t_lab_results(args, ctx):
    name = str(args.get("name") or "").strip()
    tests = records.history(ctx["profile_id"], name)
    if not tests:
        return ok(NO_RECORDS)
    if name:
        return ok("\n".join(f"{t['name']}, oldest first:\n" + "\n".join(records.line(p) for p in t["points"][-40:])
                            + (f"\nWhat changed: {t['trend']['text']}." if t["trend"] else "") for t in tests[:12]))
    latest = sorted((t["points"][-1] for t in tests), key=lambda r: r["date"], reverse=True)
    latest.sort(key=lambda r: r["data"].get("flag") in (None, "", "normal"))
    return ok("\n".join(records.line(r) for r in latest[:80]))


def t_search_records(args, ctx):
    kind = args.get("kind") if args.get("kind") in record_store.KINDS else ""
    since, until = (x if record_store.is_day(x) else "" for x in (str(args.get(k) or "") for k in ("from_date", "to_date")))
    return ok("\n".join(records.search(ctx["profile_id"], args.get("words"), kind, since, until)) or NO_RECORDS)


def t_read_record(args, ctx):
    try:
        r = record_store.get(int(args.get("id")))
    except (TypeError, ValueError, OverflowError):
        return err("id must be a record's number.")
    if not r or r["profile_id"] != ctx["profile_id"]:      # somebody else's reads like a missing one
        return err("No record with that number; use search_records.")
    more = records.of_visit(ctx["profile_id"], r["id"]) if r["kind"] == "visit" else []
    files = "".join(f"\nAttached: {f['name']} ({f['kind']}, file {f['id']}). look_at_document can look at it if it is a PDF or picture." + (
        f" Its text, copied by the AI, so numbers can be wrong:\n{f['text'][:4000]}" if f["text"] and f["text"] not in r["body"] else "") for f in r["files"][:10])
    if r["file_id"]:
        files += f"\nThis came from a document (file {r['file_id']})."
    points = scores.pointers(record_store.connected(record_store.listed(ctx["profile_id"]))).get(r["id"])
    if points:
        files += f"\nThis only points to a result. {'What it points to: ' + points['text'] if points['text'] else 'The result itself (' + points['asked'] + ') is not in the health records: the office has it, so they have to ask there.'}"
    elif scores.meaning(r):
        files += f"\nOn the usual scale: {scores.meaning(r)}."
    return ok(f"{records.line(r, 0)}\n{r['body'][:12000]}{files}" + ("\nPart of this visit:\n" + "\n".join(more[:80]) if more else ""))


def t_health_journey(args, ctx):
    return ok(journey.text(ctx["profile_id"], str(args.get("provider") or ""), str(args.get("words") or "")))


def t_look_at_document(args, ctx):
    pid = ctx["profile_id"]
    try:
        fid, rid, page = (int(args[k]) if args.get(k) is not None else None for k in ("file_id", "record_id", "page"))
    except (TypeError, ValueError, OverflowError):
        return err("file_id, record_id and page must be numbers.")
    if fid is None and rid is not None:
        r = record_store.get(rid)
        if r and r["profile_id"] == pid:
            fid = next((f["id"] for f in r["files"] if f["kind"] in pictures.KINDS), None) or r["file_id"]
    f = record_store.file(fid) if fid is not None else None
    if not f or f["profile_id"] != pid:      # somebody else's reads like a missing one
        return err("No document with that number; use search_records and read_record to find it.")
    try:
        text = analysis.ask_document(pid, f, str(args.get("question") or "What do these pictures show?"), page)
    except Exception as ex:
        return err(f"The picture model couldn't look: {ex}")
    return ok(f"What the picture model sees in '{f['name']}' (an impression, not a diagnosis): {text}")


def t_provider_details(args, ctx):
    words = str(args.get("name") or "").lower().replace(",", " ").replace(".", " ").split()
    some = [p for p in providers.listed(ctx["profile_id"]) if all(w in f"{p['name']} {p.get('specialty')} {p.get('role')}".lower() for w in words if w not in ("dr", "md", "do"))]
    out = []
    for p in some[:3 if words else 40]:
        out.append(providers.line(p))
        if words and p.get("pages"):
            out.append(pages.text(p["pages"]))
        if words and p.get("public"):
            out.append(public.text(p["public"]) + ("\n(Their NPI was found by name only, so this can be about a namesake.)" if p.get("source") == "name" else ""))
    return ok("\n".join(out) or "No provider like that in the health records.")


_RUN = {
    "list_scans": t_list_scans, "open_scan": t_open_scan, "list_structures": t_list_structures,
    "map_structures": t_map_structures, "measure_structure": t_measure_structure,
    "find_abnormalities": t_find_abnormalities, "grow_at": t_grow_at, "list_measurements": t_list_measurements,
    "compare_over_time": t_compare_over_time, "show_structures": t_show_structures, "set_view": t_set_view, "focus_on": t_focus_on,
    "close_up": t_close_up, "update_measurement": t_update_measurement, "delete_measurement": t_delete_measurement,
    "look_at_image": t_look_at_image, "patient_records": t_patient_records, "lab_results": t_lab_results,
    "search_records": t_search_records, "read_record": t_read_record, "health_journey": t_health_journey, "look_at_document": t_look_at_document, "provider_details": t_provider_details,
}


def run(name, args, ctx, progress=None):
    """Run one tool for the person in ctx["profile_id"] (run_turn sets it, never the browser)."""
    fn = _RUN.get(name)
    if not fn:
        return err(f"Unknown tool {name!r}. The tools are: " + ", ".join(TOOL_NAMES))
    if not isinstance(args, dict):
        args = {}
    ctx = ctx or {}
    try:
        if name == "find_abnormalities":
            return fn(args, ctx, progress=progress)
        return fn(args, ctx)
    except Bad as ex:
        return err(str(ex))
    except Exception as ex:
        log.exception("tool %s failed", name)
        return err(f"{name} failed: {ex}")


def describe(name, args):
    """The step's title in plain words, shown live while it runs."""
    a = args if isinstance(args, dict) else {}
    what = a.get("what") or a.get("name") or ""
    return {
        "list_scans": "Looking through the scans",
        "open_scan": "Opening the scan",
        "list_structures": "Reading the structure map",
        "map_structures": f"Starting the {'brain' if a.get('which') == 'brain' else 'organ'} map",
        "measure_structure": f"Measuring {what}" if what else "Measuring a structure",
        "find_abnormalities": "Finding abnormalities with TotalSegmentator",
        "grow_at": "Growing the region at the clicked spot",
        "list_measurements": "Reading the measurements",
        "compare_over_time": f"Comparing {what} over time" if what else "Comparing over time",
        "show_structures": "Showing structures in 3D",
        "set_view": f"Switching to the {'3D' if str(a.get('mode')).lower() == '3d' else '2D'} view",
        "focus_on": f"Moving to {what}" if what else "Moving the view",
        "close_up": f"Opening Fly on {what}" if what else "Opening Fly",
        "update_measurement": "Updating the measurement",
        "delete_measurement": "Deleting the measurement",
        "look_at_image": "Asking the picture model",
        "patient_records": "Reading the health records",
        "lab_results": "Looking up the lab results",
        "search_records": "Searching the health records",
        "read_record": "Reading a health record",
        "look_at_document": "Looking at the pictures in the document",
        "provider_details": "Looking at the providers",
        "health_journey": "Following the journey",
    }.get(name, name.replace("_", " ").capitalize())
