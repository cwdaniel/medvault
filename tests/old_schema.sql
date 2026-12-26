-- The database as MedVault wrote it before profiles (db.SCHEMA at the time). Frozen: test_migrate
-- upgrades it. Columns db.init() added afterwards are in the test itself.
CREATE TABLE IF NOT EXISTS studies (
    study_uid     TEXT PRIMARY KEY,
    patient_name  TEXT,
    patient_id    TEXT,
    study_date    TEXT,
    description   TEXT,
    modalities    TEXT,
    source        TEXT,
    imported_at   REAL,
    summary       TEXT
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
    hidden        INTEGER DEFAULT 0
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
    updated_at    REAL
);
CREATE TABLE IF NOT EXISTS profile (       -- the patient's own health info, entered in the app
    key           TEXT PRIMARY KEY,
    value         TEXT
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
    created_at    REAL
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
    updated_at    REAL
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
