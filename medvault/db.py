"""Tiny SQLite layer. One connection per call keeps it thread-safe."""
import json
import sqlite3
import time
from contextlib import contextmanager, nullcontext

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS studies (
    study_uid     TEXT PRIMARY KEY,
    patient_name  TEXT,
    patient_id    TEXT,
    study_date    TEXT,
    description   TEXT,
    modalities    TEXT,
    source        TEXT,
    imported_at   REAL,
    summary       TEXT,
    profile_id    INTEGER,
    dicom_uid     TEXT
);
CREATE TABLE IF NOT EXISTS series (
    series_uid    TEXT PRIMARY KEY,
    study_uid     TEXT,
    modality      TEXT,
    description   TEXT,
    body_part     TEXT,
    series_number INTEGER,
    num_files     INTEGER DEFAULT 0,
    path          TEXT,
    hidden        INTEGER DEFAULT 0,
    dicom_uid     TEXT
);
CREATE TABLE IF NOT EXISTS findings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    study_uid     TEXT,
    series_uid    TEXT,
    kind          TEXT,          -- 'vision' | 'totalseg' | 'summary' | 'question'
    image_index   INTEGER,
    title         TEXT,
    content       TEXT,          -- text, or JSON for totalseg
    created_at    REAL
);
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT,
    target        TEXT,
    status        TEXT,          -- queued | running | done | error
    message       TEXT,
    progress      REAL DEFAULT 0,
    created_at    REAL,
    updated_at    REAL,
    profile_id    INTEGER,
    study_uid     TEXT,
    question      TEXT
);
CREATE TABLE IF NOT EXISTS logins (          -- people who have signed in
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    sub           TEXT UNIQUE,
    username      TEXT,
    first_seen    REAL,
    last_seen     REAL,
    is_owner      INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS profiles (        -- whose records these are
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT,
    creator_login_id INTEGER,    -- NULL = nobody yet
    created_at    REAL,
    reassigned_at REAL
);
CREATE TABLE IF NOT EXISTS profile_shares (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    login_id      INTEGER,       -- NULL = waiting for that username to sign in
    username      TEXT,
    created_at    REAL
);
CREATE TABLE IF NOT EXISTS profile_info (    -- each person's own health info, entered in the app
    profile_id    INTEGER,
    key           TEXT,
    value         TEXT,
    PRIMARY KEY (profile_id, key)
);
CREATE TABLE IF NOT EXISTS chats (           -- one per conversation in chat_messages
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    created_at    REAL,
    locked_at     REAL
);
CREATE TABLE IF NOT EXISTS removals (        -- files of deleted records, still to be removed
    path          TEXT PRIMARY KEY,
    created_at    REAL
);
CREATE TABLE IF NOT EXISTS upload_batches (
    id            TEXT PRIMARY KEY,
    profile_id    INTEGER,
    created_at    REAL
);
CREATE TABLE IF NOT EXISTS sessions (        -- who is signed in, see auth/sessions.py
    id_hash       TEXT PRIMARY KEY,          -- of the cookie, which itself is stored nowhere
    login_id      INTEGER,
    created_at    REAL,
    last_used_at  REAL,
    checked_at    REAL,          -- when Keycloak last said this login is still welcome
    refresh_token TEXT,
    id_token      TEXT
);
CREATE TABLE IF NOT EXISTS chat_messages (  -- general "Ask the AI" conversations
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    conv_id       INTEGER,
    role          TEXT,          -- 'user' | 'assistant'
    content       TEXT,
    created_at    REAL
);
CREATE TABLE IF NOT EXISTS compare_sets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    region        TEXT,
    seq           TEXT,
    kind          TEXT,
    reference_series_uid TEXT,
    status        TEXT DEFAULT 'queued',
    message       TEXT,
    created_at    REAL,
    profile_id    INTEGER
);
CREATE TABLE IF NOT EXISTS compare_members (
    set_id        INTEGER,
    series_uid    TEXT,
    status        TEXT DEFAULT 'queued',
    message       TEXT,
    auto_quality  REAL,
    user_quality  TEXT,
    info          TEXT,          -- JSON
    PRIMARY KEY (set_id, series_uid)
);
CREATE TABLE IF NOT EXISTS compare_findings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    set_id        INTEGER,
    earlier_series_uid TEXT,
    plane         TEXT,
    image_index   INTEGER,
    content       TEXT,
    created_at    REAL
);
CREATE TABLE IF NOT EXISTS reports (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT,
    appointment   TEXT,
    created_at    REAL,
    updated_at    REAL,
    profile_id    INTEGER
);
CREATE TABLE IF NOT EXISTS report_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id     INTEGER,
    set_id        INTEGER,
    earlier_series_uids TEXT,    -- JSON list
    plane         TEXT,
    image_index   INTEGER,
    mode          TEXT,          -- side | overlay | diff
    alpha         REAL,
    aligned       INTEGER,
    normalized    INTEGER,
    wc            REAL,
    ww            REAL,
    ai_text       TEXT,
    note          TEXT,
    position      INTEGER
);
CREATE TABLE IF NOT EXISTS tags (            -- scan tags: a note/question pinned to a spot
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    study_uid     TEXT,
    series_uid    TEXT,
    title         TEXT,
    note          TEXT,
    question      TEXT,
    status        TEXT DEFAULT 'open',   -- open | asked | answered
    answer        TEXT,
    color         TEXT,
    plane_normal  TEXT,          -- JSON [3], LPS unit normal of the plane it was drawn on
    point_lps     TEXT,          -- JSON [3], DICOM LPS mm
    outline_lps   TEXT,          -- JSON [[3], ...]
    sop_instance_uid TEXT,       -- geometry-less series: the image it was drawn on
    frame         INTEGER,
    pixel_point   TEXT,          -- JSON [x, y] (column, row)
    pixel_outline TEXT,          -- JSON [[x, y], ...]
    preset        TEXT,          -- display window it was created with (for snapshots)
    wc            REAL,
    ww            REAL,
    position      INTEGER,
    created_at    REAL,
    updated_at    REAL
);
CREATE INDEX IF NOT EXISTS ix_tags_study ON tags(study_uid);
CREATE INDEX IF NOT EXISTS ix_tags_series ON tags(series_uid);
CREATE TABLE IF NOT EXISTS measurements (    -- rulers, diameters, angles, areas on scans
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    study_uid     TEXT,
    series_uid    TEXT,
    kind          TEXT,          -- ruler | diameters | angle | area | volume_outlines | volume_grow
    label         TEXT,
    color         TEXT,
    points_lps    TEXT,          -- JSON [[3], ...], DICOM LPS mm
    plane_normal  TEXT,          -- JSON [3], LPS unit normal of the drawing plane
    sop_instance_uid TEXT,       -- the image it was drawn on
    frame         INTEGER,
    pixel_points  TEXT,          -- JSON [[x, y], ...] on images without geometry
    values_json   TEXT,
    precision_json TEXT,
    note          TEXT,
    source_measurement_id INTEGER,  -- set on copies mapped from another date
    position      INTEGER,
    created_at    REAL,
    updated_at    REAL
);
CREATE INDEX IF NOT EXISTS ix_measurements_study ON measurements(study_uid);
CREATE INDEX IF NOT EXISTS ix_measurements_series ON measurements(series_uid);
CREATE TABLE IF NOT EXISTS saved_views (     -- named fly-view cameras
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    study_uid     TEXT,
    series_uid    TEXT,
    name          TEXT,
    camera_json   TEXT,          -- JSON {position_lps, target_lps, up_lps, fov_deg}
    layout_json   TEXT,          -- JSON viewport layout
    state_json    TEXT,          -- JSON shared state (show only, cuts, structure map ...)
    created_at    REAL,
    updated_at    REAL
);
CREATE INDEX IF NOT EXISTS ix_views_study ON saved_views(study_uid);
CREATE TABLE IF NOT EXISTS captures (        -- full-size PNG pictures of a viewport
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    study_uid     TEXT,
    series_uid    TEXT,
    view_id       INTEGER,
    measurement_id INTEGER,
    path          TEXT,          -- relative to the data dir: captures/<id>.png
    width         INTEGER,
    height        INTEGER,
    created_at    REAL
);
CREATE INDEX IF NOT EXISTS ix_captures_study ON captures(study_uid);
CREATE INDEX IF NOT EXISTS ix_chat_conv ON chat_messages(conv_id);
CREATE INDEX IF NOT EXISTS ix_series_study ON series(study_uid);
CREATE INDEX IF NOT EXISTS ix_findings_series ON findings(series_uid);
CREATE INDEX IF NOT EXISTS ix_findings_study ON findings(study_uid);
CREATE INDEX IF NOT EXISTS ix_studies_profile ON studies(profile_id);
CREATE INDEX IF NOT EXISTS ix_reports_profile ON reports(profile_id);
CREATE INDEX IF NOT EXISTS ix_compare_sets_profile ON compare_sets(profile_id);
CREATE INDEX IF NOT EXISTS ix_jobs_profile ON jobs(profile_id);
CREATE INDEX IF NOT EXISTS ix_shares_profile ON profile_shares(profile_id);
CREATE INDEX IF NOT EXISTS ix_chats_profile ON chats(profile_id);
CREATE INDEX IF NOT EXISTS ix_batches_profile ON upload_batches(profile_id);
"""


# patient_age/sex/birth come from the DICOM headers; reason/clinical_notes are typed in by the user.
STUDY_EXTRA_COLS = ("patient_age", "patient_sex", "patient_birth", "reason", "clinical_notes")
# Report items: a comparison ('compare'), a scan tag ('tag', live-linked by tag_id), a
# measurement / saved view (live-linked; optional capture_id picture) or a capture.
REPORT_ITEM_EXTRA_COLS = (("kind", "TEXT DEFAULT 'compare'"), ("tag_id", "INTEGER"),
                          ("measurement_id", "INTEGER"), ("view_id", "INTEGER"),
                          ("capture_id", "INTEGER"))
# 1 = mapped from another date (shown "(approx.)"); stored, so it survives its source's deletion.
MEASUREMENT_EXTRA_COLS = (("approximate", "INTEGER DEFAULT 0"),)
# the Assistant's steps and view ops on its replies (JSON), null on older rows
CHAT_EXTRA_COLS = (("meta", "TEXT"),)
CAPTURE_EXTRA_COLS = (("approximate", "INTEGER DEFAULT 0"),)


WAIT_S = 30      # for somebody else who is writing


@contextmanager
def conn():
    c = sqlite3.connect(config.DB_PATH, timeout=WAIT_S)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def using(c=None):
    """The caller's connection (which stays open and is committed by them), or a new one."""
    return conn() if c is None else nullcontext(c)


def add_columns(c):
    """Columns added after the first release (CREATE TABLE IF NOT EXISTS won't add them)."""
    have = {r[1] for r in c.execute("PRAGMA table_info(studies)")}
    for col in STUDY_EXTRA_COLS:
        if col not in have:
            c.execute(f"ALTER TABLE studies ADD COLUMN {col} TEXT")
    have = {r[1] for r in c.execute("PRAGMA table_info(report_items)")}
    for col, decl in REPORT_ITEM_EXTRA_COLS:
        if col not in have:
            c.execute(f"ALTER TABLE report_items ADD COLUMN {col} {decl}")
    for table, extra in (("measurements", MEASUREMENT_EXTRA_COLS),
                         ("captures", CAPTURE_EXTRA_COLS),
                         ("chat_messages", CHAT_EXTRA_COLS)):
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for col, decl in extra:
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                if table == "measurements" and col == "approximate":
                    # rows mapped before the column existed
                    c.execute("UPDATE measurements SET approximate=1 "
                              "WHERE source_measurement_id IS NOT NULL")


def init():
    from .profiles import migrate   # here, not at the top: it imports this module
    config.ensure_dirs()
    migrate.run()   # first: it copies the file before anything changes it
    with conn() as c:
        c.executescript(SCHEMA)
        add_columns(c)
        # A job left "running" when the app was closed will never finish.
        c.execute("UPDATE jobs SET status='error', message='Interrupted (app was closed)' "
                  "WHERE status IN ('running','queued')")
        # ... and a comparison that was waiting for / in the compare worker then never will.
        for t in ("compare_sets", "compare_members"):
            c.execute(f"UPDATE {t} SET status='error', message='Interrupted (MedVault was "
                      "closed while preparing); prepare it again' "
                      "WHERE status IN ('queued','preparing')")


def rows(sql, args=()):
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql, args=()):
    r = rows(sql, args)
    return r[0] if r else None


def execute(sql, args=()):
    with conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


# ---- studies / series -------------------------------------------------------

def upsert_study(study_uid, *, profile_id, dicom_uid=None, **f):
    """A study that is already there keeps its owner."""
    existing = one("SELECT study_uid, modalities FROM studies WHERE study_uid=?", (study_uid,))
    if existing:
        mods = set(filter(None, (existing["modalities"] or "").split(",")))
        if f.get("modalities"):
            mods |= set(f["modalities"].split(","))
        execute("UPDATE studies SET modalities=?, patient_age=COALESCE(patient_age, ?), "
                "patient_sex=COALESCE(patient_sex, ?), patient_birth=COALESCE(patient_birth, ?) "
                "WHERE study_uid=?", (",".join(sorted(mods)), f.get("patient_age"),
                                      f.get("patient_sex"), f.get("patient_birth"), study_uid))
        return
    execute(
        "INSERT INTO studies (study_uid, patient_name, patient_id, study_date, description, "
        "modalities, source, imported_at, patient_age, patient_sex, patient_birth, profile_id, "
        "dicom_uid) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (study_uid, f.get("patient_name"), f.get("patient_id"), f.get("study_date"),
         f.get("description"), f.get("modalities"), f.get("source"), time.time(),
         f.get("patient_age"), f.get("patient_sex"), f.get("patient_birth"), profile_id,
         dicom_uid or study_uid),
    )


def insert_for_study(table, fields):
    """Insert a row about a study; returns its id, or None (nothing stored) if the study has been
    deleted. One statement, so a delete can't slip in between the check and the insert."""
    cols = list(fields)
    with conn() as c:
        cur = c.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join('?' * len(cols))} "
            "WHERE EXISTS (SELECT 1 FROM studies WHERE study_uid=?)",
            [*[fields[k] for k in cols], fields.get("study_uid")])
        return cur.lastrowid if cur.rowcount else None


def study_exists(study_uid):
    return bool(one("SELECT 1 x FROM studies WHERE study_uid=?", (study_uid,)))


def profile_of_study(study_uid):
    return (one("SELECT profile_id FROM studies WHERE study_uid=?", (study_uid,)) or {}).get("profile_id")


def profile_of_series(series_uid):
    return (one("SELECT st.profile_id FROM series s JOIN studies st ON st.study_uid = s.study_uid "
                "WHERE s.series_uid=?", (series_uid,)) or {}).get("profile_id")


# ---- patient profile ----------------------------------------------------------

PROFILE_KEYS = ("dob", "sex", "conditions", "medications", "allergies", "surgeries", "family", "other")


def upsert_series(series_uid, study_uid, path, **f):
    if one("SELECT series_uid FROM series WHERE series_uid=?", (series_uid,)):
        return
    execute(
        "INSERT INTO series (series_uid, study_uid, modality, description, body_part, "
        "series_number, path, dicom_uid) VALUES (?,?,?,?,?,?,?,?)",
        (series_uid, study_uid, f.get("modality"), f.get("description"), f.get("body_part"),
         f.get("series_number"), str(path), f.get("dicom_uid") or series_uid),
    )


def set_series_count(series_uid, n):
    execute("UPDATE series SET num_files=? WHERE series_uid=?", (n, series_uid))


# ---- findings ---------------------------------------------------------------

def add_finding(study_uid, series_uid, kind, content, title=None, image_index=None):
    """Store it and return its id, or None (nothing stored) if the study has been deleted."""
    if not isinstance(content, str):
        content = json.dumps(content)
    with conn() as c:   # one statement, so a delete can't slip in between check and insert
        cur = c.execute(
            "INSERT INTO findings (study_uid, series_uid, kind, image_index, title, content, "
            "created_at) SELECT ?,?,?,?,?,?,? WHERE EXISTS "
            "(SELECT 1 FROM studies WHERE study_uid=?)",
            (study_uid, series_uid, kind, image_index, title, content, time.time(), study_uid))
        return cur.lastrowid if cur.rowcount else None


def clear_findings(series_uid, kinds):
    q = ",".join("?" * len(kinds))
    execute(f"DELETE FROM findings WHERE series_uid=? AND kind IN ({q})", (series_uid, *kinds))


# ---- jobs -------------------------------------------------------------------

def new_job(kind, target, message="Queued", *, profile_id, study_uid=None):
    now = time.time()
    return execute(
        "INSERT INTO jobs (kind, target, status, message, created_at, updated_at, profile_id, "
        "study_uid) VALUES (?,?,?,?,?,?,?,?)",
        (kind, target, "queued", message, now, now, profile_id, study_uid))


def update_job(job_id, status=None, message=None, progress=None):
    sets, args = ["updated_at=?"], [time.time()]
    if status is not None:
        sets.append("status=?"); args.append(status)
    if message is not None:
        sets.append("message=?"); args.append(message)
    if progress is not None:
        sets.append("progress=?"); args.append(progress)
    args.append(job_id)
    execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", args)


# ---- chats ------------------------------------------------------------------

def new_chat(pid):
    return execute("INSERT INTO chats (profile_id, created_at) VALUES (?,?)", (pid, time.time()))


def chat(conv_id):
    return one("SELECT * FROM chats WHERE id=?", (conv_id,))


def save_turn(pid, conv_id, messages):
    """Store one question and answer, as (role, content, created_at, meta) rows, and return the
    conversation's number (a new one when conv_id is None). Nothing is stored if the chat was
    deleted while the AI was answering."""
    if conv_id is None:
        conv_id = new_chat(pid)
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")  # so a delete can't slip in between the check and the rows
        if c.execute("SELECT 1 FROM chats WHERE id=? AND profile_id=?", (conv_id, pid)).fetchone():
            c.executemany("INSERT INTO chat_messages(conv_id, role, content, created_at, meta) "
                          "VALUES (?,?,?,?,?)", [(conv_id, *m) for m in messages])
    return conv_id


def delete_chat(conv_id):
    with conn() as c:
        c.execute("DELETE FROM chat_messages WHERE conv_id=?", (conv_id,))
        c.execute("DELETE FROM chats WHERE id=?", (conv_id,))
