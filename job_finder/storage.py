import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .matching import is_expired
from .models import CompanySeed, Job


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SUPPORTED_PLATFORMS = {"greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "personio", "teamtailor"}


def _clean(value: str) -> str:
    value = value.casefold().strip()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def job_key(job: Job) -> str:
    """Cross-source key: the same company, title and location collapses to one role."""
    parts = (_clean(job.company), _clean(job.title), _clean(job.location))
    return "|".join(parts)


class Store:
    def __init__(self, path: str | Path | None = None):
        default_path = Path(os.getenv("JOB_FINDER_DB", "data/jobs.sqlite3"))
        self.path = Path(path) if path else default_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        """One reused connection per thread. A fresh connection and a disk sync for every row made a search
        over tens of thousands of postings take many minutes."""
        cache = self.__dict__.setdefault("_local", threading.local())
        conn = getattr(cache, "conn", None)
        if conn is None or getattr(cache, "path", None) != str(self.path) or not self.path.exists():
            conn = sqlite3.connect(self.path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA foreign_keys = ON")
            try:  # WAL is only a speed-up; never fail startup if another process holds the file
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.OperationalError:
                pass
            conn.execute("PRAGMA synchronous = NORMAL")
            cache.conn, cache.path = conn, str(self.path)
        return conn

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS companies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    slug TEXT NOT NULL,
                    website TEXT NOT NULL DEFAULT '',
                    last_checked TEXT NOT NULL DEFAULT '',
                    UNIQUE(platform, slug)
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    dedupe_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    source_names_json TEXT NOT NULL,
                    source_job_id TEXT NOT NULL DEFAULT '',
                    company TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    location TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    workplace_type TEXT NOT NULL DEFAULT '',
                    job_type TEXT NOT NULL DEFAULT '',
                    apply_url TEXT NOT NULL DEFAULT '',
                    salary TEXT NOT NULL DEFAULT '',
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    score REAL NOT NULL DEFAULT 0,
                    location_bucket TEXT NOT NULL DEFAULT 'other',
                    matched_roles_json TEXT NOT NULL DEFAULT '[]',
                    matched_skills_json TEXT NOT NULL DEFAULT '[]',
                    match_notes_json TEXT NOT NULL DEFAULT '[]',
                    recommendation_state TEXT NOT NULL DEFAULT 'unseen',
                    last_recommended_run INTEGER NOT NULL DEFAULT 0,
                    last_recommended_profile TEXT NOT NULL DEFAULT '',
                    recommended_profiles_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_state_score
                    ON jobs(recommendation_state, active, score DESC);
                CREATE TABLE IF NOT EXISTS source_state (
                    source_key TEXT PRIMARY KEY,
                    last_fetched TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT '',
                    profile_id TEXT NOT NULL,
                    companies_checked INTEGER NOT NULL DEFAULT 0,
                    fetched_jobs INTEGER NOT NULL DEFAULT 0,
                    recommendations INTEGER NOT NULL DEFAULT 0,
                    source_status_json TEXT NOT NULL DEFAULT '[]',
                    errors_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedupe_key TEXT NOT NULL,
                    profile_id TEXT NOT NULL,
                    label INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    snapshot_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(dedupe_key, profile_id)
                );
                CREATE TABLE IF NOT EXISTS ai_scores (
                    dedupe_key TEXT NOT NULL,
                    profile_id TEXT NOT NULL,
                    context_version TEXT NOT NULL,
                    fit REAL NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(dedupe_key, profile_id)
                );
                """
            )
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "last_recommended_profile" not in columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN last_recommended_profile TEXT NOT NULL DEFAULT ''")
            if "recommended_profiles_json" not in columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN recommended_profiles_json TEXT NOT NULL DEFAULT '[]'")

    def get_setting(self, key: str, default=None):
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def set_setting(self, key: str, value) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value_json) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def upsert_company(self, company: CompanySeed) -> None:
        platform = company.platform.casefold().strip()
        if platform not in SUPPORTED_PLATFORMS:
            raise ValueError("Platform must be one of: " + ", ".join(sorted(SUPPORTED_PLATFORMS)) + ".")
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO companies(name, platform, slug, website) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(platform, slug) DO UPDATE SET name=excluded.name, website=excluded.website",
                (company.name.strip(), platform, company.slug.strip(), company.website.strip()),
            )

    def import_companies(self, companies: list[CompanySeed]) -> int:
        added = 0
        for company in companies:
            before = self.get_company(company.platform, company.slug)
            self.upsert_company(company)
            added += int(before is None)
        return added

    def get_company(self, platform: str, slug: str):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM companies WHERE platform=? AND slug=?",
                (platform.casefold(), slug.strip()),
            ).fetchone()
        return dict(row) if row else None

    def due_companies(self, limit: int, refresh_hours: int = 24) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=refresh_hours)).isoformat(timespec="seconds")
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM companies WHERE last_checked='' OR last_checked < ? "
                "ORDER BY CASE WHEN last_checked='' THEN 0 ELSE 1 END, last_checked ASC LIMIT ?",
                (cutoff, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_companies(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM companies ORDER BY name COLLATE NOCASE").fetchall()
        return [dict(row) for row in rows]

    def mark_company_checked(self, company_id: int) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE companies SET last_checked=? WHERE id=?", (utc_now(), company_id))

    def source_state(self, source_key: str) -> dict:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM source_state WHERE source_key=?", (source_key,)).fetchone()
        return dict(row) if row else {"source_key": source_key, "last_fetched": "", "last_error": ""}

    def set_source_state(self, source_key: str, error: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO source_state(source_key, last_fetched, last_error) VALUES(?, ?, ?) "
                "ON CONFLICT(source_key) DO UPDATE SET last_fetched=excluded.last_fetched, last_error=excluded.last_error",
                (source_key, utc_now(), error[:500]),
            )

    def save_job(self, job: Job) -> tuple[str, bool]:
        key = job_key(job)
        now = utc_now()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT source_names_json FROM jobs WHERE dedupe_key=?", (key,)
            ).fetchone()
            names = json.loads(existing["source_names_json"]) if existing else []
            if job.source not in names:
                names.append(job.source)
            conn.execute(
                """INSERT INTO jobs(
                    dedupe_key, source, source_names_json, source_job_id, company, title, url,
                    location, description, published_at, workplace_type, job_type, apply_url,
                    salary, first_seen, last_seen
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dedupe_key) DO UPDATE SET
                    source_names_json=excluded.source_names_json,
                    source_job_id=CASE WHEN excluded.source_job_id<>'' THEN excluded.source_job_id ELSE jobs.source_job_id END,
                    description=CASE WHEN length(excluded.description)>length(jobs.description) THEN excluded.description ELSE jobs.description END,
                    published_at=CASE WHEN jobs.published_at='' THEN excluded.published_at ELSE jobs.published_at END,
                    workplace_type=CASE WHEN jobs.workplace_type='' THEN excluded.workplace_type ELSE jobs.workplace_type END,
                    job_type=CASE WHEN jobs.job_type='' THEN excluded.job_type ELSE jobs.job_type END,
                    apply_url=CASE WHEN jobs.apply_url='' THEN excluded.apply_url ELSE jobs.apply_url END,
                    salary=CASE WHEN jobs.salary='' THEN excluded.salary ELSE jobs.salary END,
                    last_seen=excluded.last_seen, active=1""",
                (
                    key, job.source, json.dumps(names), job.source_job_id, job.company.strip(),
                    job.title.strip(), job.url.strip(), job.location.strip(), job.description.strip(),
                    job.published_at.strip(), job.workplace_type.strip(), job.job_type.strip(),
                    job.apply_url.strip(), job.salary.strip(), now, now,
                ),
            )
        return key, existing is None

    def purge_expired(self, now: datetime | None = None) -> int:
        """Delete listings past the age limit (matching.is_expired) and return how many went.

        Saved, dismissed and rated jobs are kept, for any profile."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT dedupe_key, source, published_at, last_seen FROM jobs "
                "WHERE recommendation_state NOT IN ('saved', 'dismissed') "
                "AND dedupe_key NOT IN (SELECT dedupe_key FROM feedback)"
            ).fetchall()
            keys = [(row["dedupe_key"],) for row in rows if is_expired(dict(row), now)]
            conn.executemany("DELETE FROM ai_scores WHERE dedupe_key=?", keys)
            conn.executemany("DELETE FROM jobs WHERE dedupe_key=?", keys)
        if keys:
            self._shrink_file()
        return len(keys)

    def _shrink_file(self) -> None:
        """Deleted rows leave empty space inside the file. Rebuild it once a quarter of it is empty."""
        conn = self.connect()
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
        if free * 4 < conn.execute("PRAGMA page_count").fetchone()[0]:
            return
        try:
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        except sqlite3.OperationalError:
            pass  # file busy or disk full: the space is reused anyway

    def candidate_jobs(self, profile_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE active=1 AND recommendation_state IN ('unseen', 'recommended')"
            ).fetchall()
        candidates = []
        for row in rows:
            item = dict(row)
            if profile_id not in json.loads(item.get("recommended_profiles_json") or "[]"):
                candidates.append(item)
        return candidates

    def update_match(self, key: str, score: float, location_bucket: str,
                     matched_roles: list[str], matched_skills: list[str], notes: list[str]) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE jobs SET score=?, location_bucket=?, matched_roles_json=?, matched_skills_json=?, match_notes_json=? WHERE dedupe_key=?",
                (score, location_bucket, json.dumps(matched_roles), json.dumps(matched_skills), json.dumps(notes), key),
            )

    def update_matches(self, updates: list[tuple]) -> None:
        """update_match for many rows in one transaction: (key, score, bucket, roles, skills, notes) each."""
        with self.connect() as conn:
            conn.executemany(
                "UPDATE jobs SET score=?, location_bucket=?, matched_roles_json=?, matched_skills_json=?, match_notes_json=? WHERE dedupe_key=?",
                [(score, bucket, json.dumps(roles), json.dumps(skills), json.dumps(notes), key)
                 for key, score, bucket, roles, skills, notes in updates],
            )

    def create_run(self, profile_id: str) -> int:
        with self.connect() as conn:
            cursor = conn.execute("INSERT INTO runs(started_at, profile_id) VALUES(?, ?)", (utc_now(), profile_id))
            return int(cursor.lastrowid)

    def finish_run(self, run_id: int, profile_id: str, companies_checked: int, fetched_jobs: int,
                   recommendations: list[str], source_status: list[dict], errors: list[str]) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET finished_at=?, companies_checked=?, fetched_jobs=?, recommendations=?, source_status_json=?, errors_json=? WHERE id=?",
                (utc_now(), companies_checked, fetched_jobs, len(recommendations), json.dumps(source_status), json.dumps(errors), run_id),
            )
            for key in recommendations:
                row = conn.execute(
                    "SELECT recommended_profiles_json FROM jobs WHERE dedupe_key=?", (key,)
                ).fetchone()
                profiles = json.loads(row["recommended_profiles_json"] or "[]") if row else []
                if profile_id not in profiles:
                    profiles.append(profile_id)
                conn.execute(
                    "UPDATE jobs SET recommendation_state='recommended', last_recommended_run=?, last_recommended_profile=?, recommended_profiles_json=? "
                    "WHERE dedupe_key=? AND recommendation_state IN ('unseen', 'recommended')",
                    (run_id, profile_id, json.dumps(profiles), key),
                )

    def run_jobs(self, run_id: int) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE last_recommended_run=? AND recommendation_state<>'dismissed' ORDER BY score DESC, published_at DESC",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_job_state(self, key: str, state: str) -> None:
        if state not in {"unseen", "saved", "dismissed"}:
            raise ValueError("Unsupported job state.")
        with self.connect() as conn:
            conn.execute("UPDATE jobs SET recommendation_state=? WHERE dedupe_key=?", (state, key))

    def jobs_by_state(self, state: str, limit: int = 100) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE recommendation_state=? ORDER BY first_seen DESC LIMIT ?",
                (state, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_runs(self, limit: int = 20) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    # Feedback: one rating per job and profile; a new rating replaces the old one.
    def add_feedback(self, key: str, profile_id: str, label: int, reason: str, snapshot: dict) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO feedback(dedupe_key, profile_id, label, reason, snapshot_json, created_at) VALUES(?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(dedupe_key, profile_id) DO UPDATE SET label=excluded.label, reason=excluded.reason, "
                "snapshot_json=excluded.snapshot_json, created_at=excluded.created_at",
                (key, profile_id, 1 if label > 0 else -1, reason.strip()[:500], json.dumps(snapshot, ensure_ascii=False), utc_now()),
            )

    def remove_feedback(self, key: str, profile_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM feedback WHERE dedupe_key=? AND profile_id=?", (key, profile_id))

    def list_feedback(self, profile_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM feedback WHERE profile_id=? ORDER BY created_at DESC, id DESC", (profile_id,)
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["snapshot"] = json.loads(item.pop("snapshot_json") or "{}")
            items.append(item)
        return items

    def feedback_for(self, key: str, profile_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT label, reason FROM feedback WHERE dedupe_key=? AND profile_id=?", (key, profile_id)
            ).fetchone()
        return dict(row) if row else None

    # AI scores are cached per job and profile until the profile or the ratings change.
    def get_ai_scores(self, keys: list[str], profile_id: str, context_version: str) -> dict[str, tuple[float, str]]:
        if not keys:
            return {}
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT dedupe_key, fit, reason FROM ai_scores WHERE profile_id=? AND context_version=? "
                f"AND dedupe_key IN ({','.join('?' * len(keys))})",
                (profile_id, context_version, *keys),
            ).fetchall()
        return {row["dedupe_key"]: (row["fit"], row["reason"]) for row in rows}

    def set_ai_score(self, key: str, profile_id: str, context_version: str, fit: float, reason: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO ai_scores(dedupe_key, profile_id, context_version, fit, reason, created_at) VALUES(?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(dedupe_key, profile_id) DO UPDATE SET context_version=excluded.context_version, "
                "fit=excluded.fit, reason=excluded.reason, created_at=excluded.created_at",
                (key, profile_id, context_version, fit, reason, utc_now()),
            )
