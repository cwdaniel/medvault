"""Tiny SQLite layer. One connection per call keeps it thread-safe."""
import json
import logging
import sqlite3
import time
from contextlib import closing, contextmanager, nullcontext

from . import config

log = logging.getLogger("medvault.db")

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
    status        TEXT,          -- queued | running | asking (an import) | done | error
    message       TEXT,
    progress      REAL DEFAULT 0,
    created_at    REAL,
    updated_at    REAL,
    profile_id    INTEGER,
    study_uid     TEXT,
    question      TEXT           -- what it is asking, as JSON: [{key, name, birth, images}]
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
    created_at    REAL,
    job_id        INTEGER        -- the import it was handed to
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
CREATE TABLE IF NOT EXISTS visits (          -- preparing for a doctor's visit, see visits.py
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    doctor        TEXT,
    visit_date    TEXT,
    story         TEXT,          -- in their own words
    concern       TEXT,          -- from here on the page for the doctor; lists have one item per line
    details       TEXT,
    tried         TEXT,
    also          TEXT,
    questions     TEXT,
    hoping        TEXT,
    missing       TEXT,          -- what the doctor will ask and the story doesn't say (not printed)
    record_id     INTEGER,       -- the visit in the health records this is for
    answers       TEXT,          -- JSON {question: what the doctor said}: those that were asked
    with_pains    INTEGER DEFAULT 1,         -- where it hurts is on the page too
    created_at    REAL,
    updated_at    REAL
);
CREATE TABLE IF NOT EXISTS pains (           -- where it hurts, see pains.py
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    figure        TEXT,          -- male / female: the one it was marked on
    region        TEXT,          -- the area, as in body/regions-*.json
    spot          TEXT,          -- JSON {p: the point in metres, n: which way the skin faces}; NULL = the area as a whole
    level         INTEGER,       -- 0 to 10
    levels        TEXT,          -- JSON {day: level}: how that changed
    types         TEXT,          -- JSON list: aching, sharp ...
    since         TEXT,
    often         TEXT,
    note          TEXT,
    ended         TEXT,          -- the day it was gone
    created_at    REAL,
    updated_at    REAL
);
CREATE TABLE IF NOT EXISTS record_files (    -- what health records came from, see records/
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    name          TEXT,
    kind          TEXT,          -- xml (a portal's summary) | pdf | jpg | png | txt; also its extension
    sha           TEXT,
    status        TEXT,          -- waiting | reading (by the AI) | done | error
    message       TEXT,
    text          TEXT,          -- everything it says, for searching
    record_id     INTEGER,       -- a hospital's file that belongs to this record (records/attached.py), and
    src           TEXT,          -- where it was there; NULL = somebody added it here
    created_at    REAL
);
CREATE TABLE IF NOT EXISTS records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    file_id       INTEGER,       -- NULL = typed in, or fetched
    link_id       INTEGER,       -- the MyChart connection that brought it
    kind          TEXT,          -- records/store.py KINDS
    date          TEXT,          -- YYYY-MM-DD, or only as much of it as is known
    title         TEXT,
    doctor        TEXT,
    place         TEXT,
    body          TEXT,
    data          TEXT,          -- JSON: a result's value, unit, range ...
    by_ai         INTEGER DEFAULT 0,         -- the AI read it from a document, and nobody has checked it yet
    edited        INTEGER DEFAULT 0,
    asof          TEXT,          -- the date of the summary that said so last
    looked        INTEGER DEFAULT 0,         -- records/watch.py: 1 = has looked for changes, 2 = its notice has been seen
    gist          TEXT,          -- JSON: what the AI took from this visit or test for the journey, see records/journey.py
    key           TEXT,          -- what makes it the same one in the next summary
    created_at    REAL,
    updated_at    REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_records_key ON records(profile_id, key);
CREATE INDEX IF NOT EXISTS ix_records_file ON records(file_id);
CREATE TABLE IF NOT EXISTS journeys (        -- what the AI made of all the records together, see records/journey.py
    profile_id    INTEGER PRIMARY KEY,
    own           TEXT,          -- how the patient tells it
    data          TEXT,          -- JSON {topics, stories, views, checks}
    marks         TEXT,          -- JSON {what was asked for: done, or no = not needed}: said by a person
    paused        INTEGER DEFAULT 0,
    updated_at    REAL
);
CREATE TABLE IF NOT EXISTS providers (       -- who the doctors in the records are, see records/providers.py
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    key           TEXT,          -- first and last name
    npi           TEXT,
    source        TEXT,          -- of the NPI: 'hospital', 'name' (found by it) or 'picked' by a person
    data          TEXT,          -- JSON: specialty, address, phone ..., or those it could be
    updated_at    REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_providers_key ON providers(profile_id, key);
CREATE TABLE IF NOT EXISTS provider_sites (  -- the hospitals' websites that have pages about them, see records/sites.py
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    name          TEXT,
    url           TEXT,
    how           TEXT,          -- JSON, where the pages of its doctors are: lists and their count, or the form or address of its search
    created_at    REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_provider_sites_url ON provider_sites(profile_id, url);
CREATE TABLE IF NOT EXISTS settings (        -- of this server, set in the app: MedVault's IDs at Epic
    key           TEXT PRIMARY KEY,
    value         TEXT
);
CREATE TABLE IF NOT EXISTS mychart_links (   -- connections to a hospital's MyChart, see mychart/sync.py
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id    INTEGER,
    hospital      TEXT,
    base          TEXT,          -- the address of its server
    token_url     TEXT,
    zone          TEXT,          -- the time zone the patient's days are in
    state         TEXT,          -- of a sign-in that isn't finished yet, and so is the verifier
    verifier      TEXT,
    patient       TEXT,          -- the hospital's number for whose records these are
    patient_name  TEXT,
    birth         TEXT,
    client_id     TEXT DEFAULT '',           -- this connection's own; '' = its records could be read only once
    private_key   TEXT DEFAULT '',
    status        TEXT,
    message       TEXT,
    deleted       TEXT DEFAULT '',           -- keys of fetched records somebody deleted here, one per line
    reads         INTEGER DEFAULT 0,         -- sync.READS when everything was read last
    created_at    REAL,
    tried_at      REAL,
    synced_at     REAL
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
CREATE INDEX IF NOT EXISTS ix_visits_profile ON visits(profile_id);
CREATE INDEX IF NOT EXISTS ix_pains_profile ON pains(profile_id);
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
REWRITE_WAIT_S = 10      # less: everybody who comes after it waits as well


def connect(path, **options):
    """Every connection MedVault opens. By itself SQLite only marks the room of a deleted row as free, and
    the text stays in the file until something else is written there. So it is told to erase it. (Now and
    then a piece stays all the same, where SQLite had moved rows to another place: see rewrite.)"""
    c = sqlite3.connect(path, **options)
    c.execute("PRAGMA secure_delete=ON")
    return c


@contextmanager
def conn():
    c = connect(config.DB_PATH, timeout=WAIT_S)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def rewrite():
    """Write the database file anew, with only what is in it now, so nothing deleted is left anywhere in it.
    Not while a connection is open here: it has to be alone with the file, and everybody else waits until it
    is done. If it can't be done now, the next start does it, so that is no reason for anything to fail.

    Ids stay as they are. The numbers SQLite gives rows of its own accord (rowid) may change, but not their
    order, which is all that is used of them (compare/store.py)."""
    try:
        with closing(connect(config.DB_PATH, timeout=REWRITE_WAIT_S, isolation_level=None)) as c:
            c.execute("PRAGMA temp_store=MEMORY")   # else a copy goes into the computer's own temporary folder
            c.execute("VACUUM")
    except Exception as e:
        log.warning("couldn't write the database file anew, so a piece of deleted text may stay in it until the "
                    "next start: %s", e)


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
                         ("chat_messages", CHAT_EXTRA_COLS),
                         ("upload_batches", (("job_id", "INTEGER"),)),
                         ("visits", (("record_id", "INTEGER"), ("answers", "TEXT"), ("with_pains", "INTEGER DEFAULT 1"))),
                         ("records", (("link_id", "INTEGER"), ("looked", "INTEGER DEFAULT 0"), ("gist", "TEXT"))),
                         ("record_files", (("record_id", "INTEGER"), ("src", "TEXT"))),
                         ("mychart_links", (("reads", "INTEGER DEFAULT 0"),))):
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for col, decl in extra:
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                if table == "measurements" and col == "approximate":
                    # rows mapped before the column existed
                    c.execute("UPDATE measurements SET approximate=1 "
                              "WHERE source_measurement_id IS NOT NULL")


def init(starting=True):
    """starting: this is MedVault itself, so what it was doing when it was closed is over. A helper program
    that opens the same database says False, or it would end what a running MedVault is doing."""
    from .profiles import migrate   # here, not at the top: it imports this module
    config.ensure_dirs()
    migrate.run()   # first: it copies the file before anything changes it
    with conn() as c:
        c.executescript(SCHEMA)
        add_columns(c)
        if not starting:
            return
        # What an import had read, and is asking about, was only in memory.
        c.execute("UPDATE jobs SET status='error', question=NULL, target=?, "
                  "message='MedVault restarted. Import this folder again.' WHERE status='asking'", (OTHER_FOLDER,))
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

def upsert_study(study_uid, *, profile_id, dicom_uid=None, c=None, **f):
    """A study that is already there keeps its owner. False (nothing stored) if the person has been
    deleted. dicom_uid: what the disc calls it. c: a connection in the middle of a transaction."""
    begin = c is None
    with using(c) as c:
        if begin:
            c.execute("BEGIN IMMEDIATE")     # so a delete can't slip in between the check and the row
        if not profile_exists(profile_id, c):
            return False
        existing = c.execute("SELECT modalities FROM studies WHERE study_uid=?", (study_uid,)).fetchone()
        if existing:
            mods = set(filter(None, (existing["modalities"] or "").split(",")))
            if f.get("modalities"):
                mods |= set(f["modalities"].split(","))
            c.execute("UPDATE studies SET modalities=?, patient_age=COALESCE(patient_age, ?), "
                      "patient_sex=COALESCE(patient_sex, ?), patient_birth=COALESCE(patient_birth, ?) "
                      "WHERE study_uid=?", (",".join(sorted(mods)), f.get("patient_age"),
                                            f.get("patient_sex"), f.get("patient_birth"), study_uid))
            return True
        c.execute(
            "INSERT INTO studies (study_uid, patient_name, patient_id, study_date, description, "
            "modalities, source, imported_at, patient_age, patient_sex, patient_birth, profile_id, "
            "dicom_uid) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (study_uid, f.get("patient_name"), f.get("patient_id"), f.get("study_date"),
             f.get("description"), f.get("modalities"), f.get("source"), time.time(),
             f.get("patient_age"), f.get("patient_sex"), f.get("patient_birth"), profile_id,
             study_uid if dicom_uid is None else dicom_uid),
        )
        return True


def insert_while(owners, key, value, table, fields, c=None):
    """Insert a row about something in the table `owners`; returns its id, or None (nothing stored)
    if that has been deleted. One statement, so a delete can't slip in between the check and the
    insert."""
    cols = list(fields)
    with using(c) as c:
        cur = c.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join('?' * len(cols))} "
            f"WHERE EXISTS (SELECT 1 FROM {owners} WHERE {key}=?)", [*fields.values(), value])
        return cur.lastrowid if cur.rowcount else None


def insert_for_study(table, fields):
    return insert_while("studies", "study_uid", fields.get("study_uid"), table, fields)


def insert_for_profile(table, fields, c=None):
    return insert_while("profiles", "id", fields.get("profile_id"), table, fields, c)


def setting(key):
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else ""


def set_setting(key, value):
    execute("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def study_exists(study_uid):
    return bool(one("SELECT 1 x FROM studies WHERE study_uid=?", (study_uid,)))


def profile_exists(pid, c=None):
    with using(c) as c:
        return bool(c.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone())


def profile_of_study(study_uid):
    return (one("SELECT profile_id FROM studies WHERE study_uid=?", (study_uid,)) or {}).get("profile_id")


def profile_of_series(series_uid, c=None):
    with using(c) as c:
        row = c.execute("SELECT st.profile_id FROM series s JOIN studies st ON st.study_uid = s.study_uid "
                        "WHERE s.series_uid=?", (series_uid,)).fetchone()
    return row and row[0]


class ScanGone(Exception):
    """The scan was deleted, or belongs to somebody else by now."""

    def __init__(self):
        super().__init__("The scan was deleted")


def study_of(pid, study_uid):
    """That study of person pid, or ScanGone if they don't have it (any more)."""
    study = one("SELECT * FROM studies WHERE study_uid=? AND profile_id=?", (study_uid, pid))
    if study is None:
        raise ScanGone()
    return study


def scan_of(pid, series_uid):
    """(the series, its study) of person pid, or ScanGone if they don't have it (any more)."""
    series = one("SELECT * FROM series WHERE series_uid=?", (series_uid,))
    if series is None:
        raise ScanGone()
    return series, study_of(pid, series["study_uid"])


# ---- patient profile ----------------------------------------------------------

PROFILE_KEYS = ("dob", "sex", "conditions", "medications", "allergies", "surgeries", "family", "other")


def upsert_series(series_uid, study_uid, path, *, dicom_uid=None, c=None, **f):
    """False (nothing stored) if the study, or the person it is of, has been deleted."""
    with using(c) as c:
        if c.execute("SELECT 1 FROM series WHERE series_uid=?", (series_uid,)).fetchone():
            return True
        of_somebody = "studies st JOIN profiles p ON p.id = st.profile_id"
        return insert_while(of_somebody, "st.study_uid", study_uid, "series", {
            "series_uid": series_uid, "study_uid": study_uid, "modality": f.get("modality"),
            "description": f.get("description"), "body_part": f.get("body_part"),
            "series_number": f.get("series_number"), "path": str(path),
            "dicom_uid": series_uid if dicom_uid is None else dicom_uid}, c) is not None


def set_series_count(series_uid, n, c=None):
    with using(c) as c:
        c.execute("UPDATE series SET num_files=? WHERE series_uid=?", (n, series_uid))


# ---- findings ---------------------------------------------------------------

# The AI takes minutes, and meanwhile a scan can be deleted, moved to somebody else, or imported again
# for them under the same number. So each of these is told whose scan it was when the work began, and
# does nothing once it isn't theirs any more.

def add_finding(study_uid, series_uid, kind, content, title=None, image_index=None, *, profile_id, now=None, c=None):
    """Store it and return its id, or None (nothing stored) if the study isn't that person's any more.
    now(content, image_index) gives both again, with images at the place they have at that moment. No import
    can bring in others between that and the row, and the next one moves it along with the rest (places.py)."""
    with using(c) as c:   # one statement, so nothing can slip in between check and insert
        if now:
            c.execute("BEGIN IMMEDIATE")
            content, image_index = now(content, image_index)
        if not isinstance(content, str):
            content = json.dumps(content)
        cur = c.execute(
            "INSERT INTO findings (study_uid, series_uid, kind, image_index, title, content, "
            "created_at) SELECT ?,?,?,?,?,?,? WHERE EXISTS "
            "(SELECT 1 FROM studies WHERE study_uid=? AND profile_id=?)",
            (study_uid, series_uid, kind, image_index, title, content, time.time(), study_uid, profile_id))
        return cur.lastrowid if cur.rowcount else None


def clear_findings(series_uid, kinds, *, profile_id):
    q = ",".join("?" * len(kinds))
    execute(f"DELETE FROM findings WHERE series_uid=? AND kind IN ({q}) AND study_uid IN "
            "(SELECT study_uid FROM studies WHERE profile_id=?)", (series_uid, *kinds, profile_id))


def store_summary(study_uid, text, *, profile_id):
    """Put it in the place of the summary there was. False (nothing changed) if the study isn't that
    person's any more."""
    with conn() as c:
        if not c.execute("UPDATE studies SET summary=? WHERE study_uid=? AND profile_id=?",
                         (text, study_uid, profile_id)).rowcount:
            return False
        c.execute("DELETE FROM findings WHERE study_uid=? AND kind='summary'", (study_uid,))
        add_finding(study_uid, None, "summary", text, profile_id=profile_id, c=c)
        return True


# ---- jobs -------------------------------------------------------------------

def new_job(kind, target, message="Queued", *, profile_id, study_uid=None):
    """None (nothing stored) if the person has been deleted."""
    now = time.time()
    return insert_for_profile("jobs", {
        "kind": kind, "target": target, "status": "queued", "message": message, "created_at": now,
        "updated_at": now, "profile_id": profile_id, "study_uid": study_uid})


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


# What an import's folder is called once not all of it went to the person that was open. Folders are often named
# after the patient, and everybody who may open that person reads this.
OTHER_FOLDER = "A folder of scans"


def ask(job_id, question, message):
    """From here the job waits for somebody to answer. False if it is gone."""
    with conn() as c:
        return c.execute("UPDATE jobs SET status='asking', question=?, message=?, updated_at=? WHERE id=?",
                         (json.dumps(question), message, time.time(), job_id)).rowcount > 0


def answered(job_id, message, target):
    """It is in the queue again, and what it asked is forgotten. False if it wasn't asking: of two answers
    at the same moment only one counts. target: what the folder is called from now on."""
    with conn() as c:
        return c.execute("UPDATE jobs SET status='queued', question=NULL, message=?, target=?, updated_at=? "
                         "WHERE id=? AND status='asking'", (message, target, time.time(), job_id)).rowcount > 0


# ---- chats ------------------------------------------------------------------

def new_chat(pid, c=None):
    """None (nothing stored) if the person has been deleted."""
    return insert_for_profile("chats", {"profile_id": pid, "created_at": time.time()}, c)


def chat(conv_id):
    return one("SELECT * FROM chats WHERE id=?", (conv_id,))


def save_turn(pid, conv_id, messages):
    """Store one question and answer, as (role, content, created_at, meta) rows, and return the
    conversation's number (a new one when conv_id is None). Nothing is stored if the chat, or the
    person, was deleted while the AI was answering."""
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")  # so a delete can't slip in between the check and the rows
        if conv_id is None:
            conv_id = new_chat(pid, c)
        if c.execute("SELECT 1 FROM chats JOIN profiles p ON p.id = profile_id WHERE chats.id=? AND p.id=?",
                     (conv_id, pid)).fetchone():
            c.executemany("INSERT INTO chat_messages(conv_id, role, content, created_at, meta) "
                          "VALUES (?,?,?,?,?)", [(conv_id, *m) for m in messages])
    return conv_id


def delete_chat(conv_id):
    with conn() as c:
        c.execute("DELETE FROM chat_messages WHERE conv_id=?", (conv_id,))
        c.execute("DELETE FROM chats WHERE id=?", (conv_id,))
