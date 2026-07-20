-- OMEN Jobs :: initial schema
--
-- Design notes:
--  * Timestamps are ISO-8601 UTC strings. SQLite has no native datetime;
--    ISO strings sort correctly and survive round-tripping unambiguously.
--  * (site, external_id) is UNIQUE on jobs: re-running a search upserts
--    rather than duplicating, which is what makes runs safely repeatable.
--  * Foreign keys use ON DELETE CASCADE so removing a job cleans up its
--    analyses, documents, and audit trail.

CREATE TABLE IF NOT EXISTS jobs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    site             TEXT    NOT NULL,
    external_id      TEXT    NOT NULL,
    title            TEXT    NOT NULL,
    company          TEXT    NOT NULL,
    location         TEXT    NOT NULL DEFAULT '',
    url              TEXT    NOT NULL,
    description      TEXT    NOT NULL DEFAULT '',
    salary_min       REAL,
    salary_max       REAL,
    salary_currency  TEXT,
    salary_raw       TEXT,
    work_mode        TEXT    NOT NULL DEFAULT 'unknown',
    posted_at        TEXT,
    collected_at     TEXT    NOT NULL,
    status           TEXT    NOT NULL DEFAULT 'discovered',
    ai_score         REAL,
    content_hash     TEXT,
    notes            TEXT,
    UNIQUE (site, external_id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_status       ON jobs (status);
CREATE INDEX IF NOT EXISTS idx_jobs_score        ON jobs (ai_score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_company      ON jobs (company);
CREATE INDEX IF NOT EXISTS idx_jobs_collected_at ON jobs (collected_at DESC);


CREATE TABLE IF NOT EXISTS job_analyses (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id              INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    score               REAL    NOT NULL,
    recommendation      TEXT    NOT NULL,
    summary             TEXT    NOT NULL DEFAULT '',
    strengths           TEXT    NOT NULL DEFAULT '[]',   -- JSON array
    weaknesses          TEXT    NOT NULL DEFAULT '[]',   -- JSON array
    missing_skills      TEXT    NOT NULL DEFAULT '[]',   -- JSON array
    matched_keywords    TEXT    NOT NULL DEFAULT '[]',   -- JSON array
    model_name          TEXT    NOT NULL DEFAULT '',
    source_content_hash TEXT,
    created_at          TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_analyses_job ON job_analyses (job_id, created_at DESC);


CREATE TABLE IF NOT EXISTS documents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        INTEGER REFERENCES jobs (id) ON DELETE CASCADE,
    document_type TEXT    NOT NULL,
    version       INTEGER NOT NULL DEFAULT 1,
    path          TEXT    NOT NULL,
    content_hash  TEXT    NOT NULL DEFAULT '',
    model_name    TEXT    NOT NULL DEFAULT '',
    source_hash   TEXT,
    created_at    TEXT    NOT NULL,
    UNIQUE (job_id, document_type, version)
);

CREATE INDEX IF NOT EXISTS idx_documents_job ON documents (job_id, document_type);


CREATE TABLE IF NOT EXISTS applications (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                 INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    status                 TEXT    NOT NULL DEFAULT 'draft',
    submit_mode            TEXT    NOT NULL DEFAULT 'auto_after_review',
    resume_document_id     INTEGER REFERENCES documents (id) ON DELETE SET NULL,
    cover_letter_document_id INTEGER REFERENCES documents (id) ON DELETE SET NULL,
    intervention_reason    TEXT,
    intervention_message   TEXT,
    last_screenshot        TEXT,
    created_at             TEXT    NOT NULL,
    updated_at             TEXT    NOT NULL,
    submitted_at           TEXT,
    notes                  TEXT
);

CREATE INDEX IF NOT EXISTS idx_applications_status    ON applications (status);
CREATE INDEX IF NOT EXISTS idx_applications_job       ON applications (job_id);
CREATE INDEX IF NOT EXISTS idx_applications_submitted ON applications (submitted_at DESC);


CREATE TABLE IF NOT EXISTS activity_logs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id         INTEGER REFERENCES jobs (id) ON DELETE CASCADE,
    application_id INTEGER REFERENCES applications (id) ON DELETE CASCADE,
    site           TEXT,
    action         TEXT    NOT NULL,
    detail         TEXT    NOT NULL DEFAULT '',
    level          TEXT    NOT NULL DEFAULT 'info',
    context        TEXT    NOT NULL DEFAULT '{}',   -- JSON object
    created_at     TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_activity_created ON activity_logs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_activity_app     ON activity_logs (application_id);


CREATE TABLE IF NOT EXISTS errors (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER REFERENCES jobs (id) ON DELETE CASCADE,
    application_id  INTEGER REFERENCES applications (id) ON DELETE CASCADE,
    site            TEXT,
    error_type      TEXT    NOT NULL,
    message         TEXT    NOT NULL DEFAULT '',
    traceback       TEXT,
    screenshot_path TEXT,
    url             TEXT,
    context         TEXT    NOT NULL DEFAULT '{}',   -- JSON object
    resolved        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_errors_created  ON errors (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_errors_resolved ON errors (resolved);
