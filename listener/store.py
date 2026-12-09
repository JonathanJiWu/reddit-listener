"""SQLite storage for threads, snapshots, jobs, digests (versioned), episodes and stage runs.

Large documents (capture bundles, snapshots, audio) live on disk under the data directory;
the database keeps metadata and digest versions.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from listener.util import iso, new_id, new_token

# The schema's version, kept in the database file (PRAGMA user_version). To change the schema:
# edit SCHEMA (what a new database gets), add MIGRATIONS[n] that brings a version n - 1
# database up to date, and raise SCHEMA_VERSION to n. Opening an older database copies it to
# `<name>.v<old>.bak`, then, in one transaction with foreign keys off, runs the missing steps in
# order and adds the tables and indexes of SCHEMA that it lacks. So a step only changes what
# exists (columns, data); use add_column(), which skips a table that isn't there yet.
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    subreddit TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    author TEXT,
    created_utc REAL,
    first_seen TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    source TEXT NOT NULL,
    mode TEXT NOT NULL,
    sort TEXT,
    comment_count INTEGER NOT NULL,
    reported_count INTEGER,
    unexpanded_count INTEGER NOT NULL DEFAULT 0,
    partial INTEGER NOT NULL DEFAULT 0,
    focus_comment_id TEXT,
    bundle_path TEXT NOT NULL,
    snapshot_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS snapshots_thread ON snapshots(thread_id, captured_at);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    snapshot_id TEXT REFERENCES snapshots(id) ON DELETE CASCADE,
    digest_id TEXT,
    status TEXT NOT NULL,
    stage TEXT,
    progress REAL NOT NULL DEFAULT 0,
    message TEXT,
    options_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    error TEXT,
    cost_usd REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
CREATE TABLE IF NOT EXISTS job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    stage TEXT,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS job_logs_job ON job_logs(job_id, id);
CREATE TABLE IF NOT EXISTS digests (
    id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    job_id TEXT,
    title TEXT NOT NULL,
    options_json TEXT NOT NULL,
    current_version INTEGER NOT NULL,
    engine TEXT,
    status TEXT NOT NULL DEFAULT 'ready',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS digest_versions (
    digest_id TEXT NOT NULL REFERENCES digests(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    doc_json TEXT NOT NULL,
    edited_by TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (digest_id, version)
);
CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY,
    digest_id TEXT NOT NULL REFERENCES digests(id) ON DELETE CASCADE,
    digest_version INTEGER NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    audio_path TEXT NOT NULL,
    vtt_path TEXT,
    chapters_path TEXT,
    timings_json TEXT NOT NULL DEFAULT '{}',
    duration_s REAL NOT NULL,
    size_bytes INTEGER NOT NULL,
    mime TEXT NOT NULL,
    engine TEXT,
    voices_json TEXT,
    loudness_lufs REAL,
    in_feed INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS episodes_digest ON episodes(digest_id, created_at);
CREATE TABLE IF NOT EXISTS stage_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT,
    stage TEXT NOT NULL,
    model TEXT,
    cached INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stage_runs_job ON stage_runs(job_id);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    platform TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS playback (
    episode_id TEXT PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,
    position_s REAL NOT NULL,
    duration_s REAL,
    finished INTEGER NOT NULL DEFAULT 0,
    device TEXT,
    updated_at TEXT NOT NULL
);
"""

Migration = Callable[[sqlite3.Connection], None]
# MIGRATIONS[n] upgrades a version n - 1 database to version n. Version 0 is a database from
# before versions were recorded (0.1.0 and earlier): it has version 1's tables, or most of them.
MIGRATIONS: dict[int, Migration] = {}

ACTIVE_JOB_STATES = ("queued", "running", "cancelling")
FINISHED_JOB_STATES = ("done", "failed", "cancelled")


class SchemaError(Exception):
    """The database file can't be used by this version of the app."""


def add_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """ALTER TABLE … ADD COLUMN, for a migration step: skipped if the table doesn't exist yet
    (SCHEMA creates it with the column) or already has the column."""
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if columns and column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _statements(script: str) -> list[str]:
    """The statements of an SQL script, one by one (executescript would end the transaction)."""
    out, pending = [], ""
    for piece in script.split(";"):
        pending += piece + ";"
        if sqlite3.complete_statement(pending):
            if pending.strip(" \t\n;"):
                out.append(pending.strip())
            pending = ""
    return out


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for key in list(out):
        if key.endswith("_json") and isinstance(out[key], str):
            try:
                out[key[:-5]] = json.loads(out[key])
            except json.JSONDecodeError:
                out[key[:-5]] = None
    return out


class Store:
    def __init__(self, db_path: Path | str, data_dir: Path | None = None):
        self.db_path = Path(db_path)
        self.data_dir = Path(data_dir) if data_dir else self.db_path.parent
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None, timeout=30)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._upgrade()
        except BaseException:
            self._conn.close()
            raise

    def _upgrade(self) -> None:
        """Create a new database's tables, or bring an older database up to SCHEMA_VERSION.

        One transaction does it all, so an upgrade that fails leaves the file as it was."""
        conn = self._conn
        version = self._version()
        if version == SCHEMA_VERSION:
            return
        has_tables = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone()
        steps = [n for n in range(version + 1, SCHEMA_VERSION + 1) if n in MIGRATIONS] if has_tables else []
        if steps:
            self.backup(self.db_path.with_name(f"{self.db_path.name}.v{version}.bak"))
            # Off so that a step can rebuild a table without ON DELETE CASCADE emptying its children;
            # foreign_key_check below makes sure the references still hold.
            conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                version = self._version()  # another process may have upgraded it meanwhile
                if version > SCHEMA_VERSION:
                    raise SchemaError(
                        f"{self.db_path} was last used by a newer version of Reddit Listener (database "
                        f"version {version}; this version reads up to {SCHEMA_VERSION}). Update Reddit "
                        "Listener, or set LISTENER_DATA_DIR to a different folder.")
                for n in steps:
                    if n > version:
                        MIGRATIONS[n](conn)
                for statement in _statements(SCHEMA):  # the tables and indexes still missing
                    conn.execute(statement)
                broken = conn.execute("PRAGMA foreign_key_check").fetchone() if steps else None
                if broken:
                    raise SchemaError(f"Upgrading {self.db_path} would break a reference in the table "
                                      f"{broken[0]}; nothing was changed.")
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    def _version(self) -> int:
        return self._conn.execute("PRAGMA user_version").fetchone()[0]

    @property
    def schema_version(self) -> int:
        with self._lock:
            return self._version()

    def backup(self, path: Path) -> Path:
        """A consistent copy of the database at `path` (replaced if it exists)."""
        path.unlink(missing_ok=True)
        with self._lock:
            target = sqlite3.connect(path)
            try:
                self._conn.backup(target)
            finally:
                target.close()
        return path

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @property
    def lock(self) -> threading.RLock:
        """Held around read-modify-write sequences that must not interleave (re-entrant)."""
        return self._lock  # type: ignore[return-value]

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def _one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        with self._lock:
            return _row(self._conn.execute(sql, params).fetchone())

    def _all(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [_row(r) for r in self._conn.execute(sql, params).fetchall()]  # type: ignore[misc]

    def _exec(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    # ----------------------------------------------------------------- settings
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self._one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def ensure_token(self, key: str) -> str:
        with self._lock:
            token = self.get_setting(key)
            if not token:
                token = new_token()
                self.set_setting(key, token)
            return token

    def rotate_token(self, key: str) -> str:
        token = new_token()
        self.set_setting(key, token)
        return token

    def delete_setting(self, key: str) -> None:
        self._exec("DELETE FROM settings WHERE key = ?", (key,))

    # ------------------------------------------------------------------ devices
    def add_device(self, *, name: str, platform: str, token_hash: str) -> dict[str, Any]:
        device_id = new_id("dv_")
        self._exec("INSERT INTO devices(id, name, platform, token_hash, created_at, last_seen_at) "
                   "VALUES(?, ?, ?, ?, ?, ?)", (device_id, name, platform, token_hash, iso(), iso()))
        return self.get_device(device_id)  # type: ignore[return-value]

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM devices WHERE id = ?", (device_id,))

    def device_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM devices WHERE token_hash = ?", (token_hash,))

    def list_devices(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM devices ORDER BY created_at")

    def touch_device(self, device_id: str, when: str | None = None) -> None:
        self._exec("UPDATE devices SET last_seen_at = ? WHERE id = ?", (when or iso(), device_id))

    def delete_device(self, device_id: str) -> bool:
        return self._exec("DELETE FROM devices WHERE id = ?", (device_id,)).rowcount > 0

    # ----------------------------------------------------------------- playback
    def set_playback(self, episode_id: str, *, position_s: float, duration_s: float | None, finished: bool,
                     device: str | None) -> dict[str, Any]:
        self._exec(
            """INSERT INTO playback(episode_id, position_s, duration_s, finished, device, updated_at)
               VALUES(?, ?, ?, ?, ?, ?)
               ON CONFLICT(episode_id) DO UPDATE SET position_s = excluded.position_s,
                 duration_s = excluded.duration_s, finished = excluded.finished, device = excluded.device,
                 updated_at = excluded.updated_at""",
            (episode_id, position_s, duration_s, int(finished), device, iso()),
        )
        return self.get_playback(episode_id)  # type: ignore[return-value]

    def get_playback(self, episode_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM playback WHERE episode_id = ?", (episode_id,))

    # ------------------------------------------------------------------ threads
    def upsert_thread(self, *, id: str, subreddit: str, title: str, url: str, author: str | None,
                      created_utc: float | None) -> None:
        now = iso()
        self._exec(
            """INSERT INTO threads(id, subreddit, title, url, author, created_utc, first_seen, updated_at)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET subreddit = excluded.subreddit, title = excluded.title,
                 url = excluded.url, author = excluded.author, created_utc = excluded.created_utc,
                 updated_at = excluded.updated_at""",
            (id, subreddit, title, url, author, created_utc, now, now),
        )

    def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM threads WHERE id = ?", (thread_id,))

    def list_threads(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM threads ORDER BY updated_at DESC")

    def delete_thread(self, thread_id: str) -> None:
        """Delete a thread and everything derived from it, including files on disk."""
        paths: list[Path] = []
        for snap in self.list_snapshots(thread_id):
            paths += [Path(snap["bundle_path"]), Path(snap["snapshot_path"])]
        for digest in self._all("SELECT id FROM digests WHERE thread_id = ?", (thread_id,)):
            for ep in self.list_episodes(digest_id=digest["id"]):
                paths.append(Path(ep["audio_path"]).parent)
        self._exec("DELETE FROM jobs WHERE snapshot_id IN (SELECT id FROM snapshots WHERE thread_id = ?)", (thread_id,))
        self._exec("DELETE FROM threads WHERE id = ?", (thread_id,))
        for path in paths:
            self._remove_path(path)

    def _remove_path(self, path: Path) -> None:
        try:
            resolved = path.resolve()
            if self.data_dir.resolve() not in resolved.parents:
                return  # never delete outside the data directory
            if resolved.is_dir():
                shutil.rmtree(resolved, ignore_errors=True)
            elif resolved.exists():
                resolved.unlink()
        except OSError:
            pass

    # ---------------------------------------------------------------- snapshots
    def add_snapshot(self, *, id: str, thread_id: str, captured_at: str, source: str, mode: str,
                     sort: str | None, comment_count: int, reported_count: int | None,
                     unexpanded_count: int, partial: bool, focus_comment_id: str | None,
                     bundle_path: Path, snapshot_path: Path) -> None:
        self._exec(
            """INSERT OR REPLACE INTO snapshots(id, thread_id, captured_at, source, mode, sort, comment_count,
                 reported_count, unexpanded_count, partial, focus_comment_id, bundle_path, snapshot_path, created_at)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (id, thread_id, captured_at, source, mode, sort, comment_count, reported_count, unexpanded_count,
             int(partial), focus_comment_id, str(bundle_path), str(snapshot_path), iso()),
        )

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,))

    def list_snapshots(self, thread_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM snapshots WHERE thread_id = ? ORDER BY captured_at DESC, created_at DESC",
                         (thread_id,))

    def previous_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        snap = self.get_snapshot(snapshot_id)
        if not snap:
            return None
        return self._one(
            """SELECT * FROM snapshots WHERE thread_id = ? AND id != ? AND captured_at < ?
               ORDER BY captured_at DESC LIMIT 1""",
            (snap["thread_id"], snapshot_id, snap["captured_at"]),
        )

    # --------------------------------------------------------------------- jobs
    def create_job(self, kind: str, *, snapshot_id: str | None, options: dict[str, Any],
                   digest_id: str | None = None) -> str:
        job_id = new_id("job_")
        now = iso()
        self._exec(
            """INSERT INTO jobs(id, kind, snapshot_id, digest_id, status, stage, progress, message, options_json,
                 created_at, updated_at) VALUES(?, ?, ?, ?, 'queued', NULL, 0, 'Waiting to start', ?, ?, ?)""",
            (job_id, kind, snapshot_id, digest_id, json.dumps(options), now, now),
        )
        return job_id

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {"status", "stage", "progress", "message", "result", "error", "cost_usd", "digest_id",
                   "finished_at"}
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                raise KeyError(key)
            if key == "result":
                key, value = "result_json", json.dumps(value)
            sets.append(f"{key} = ?")
            params.append(value)
        sets.append("updated_at = ?")
        params.append(iso())
        params.append(job_id)
        self._exec(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", params)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    def list_jobs(self, *, active_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        if active_only:
            return self._all("SELECT * FROM jobs WHERE status IN ('queued', 'running', 'cancelling') "
                             "ORDER BY created_at")
        return self._all("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))

    def claim_next_job(self) -> dict[str, Any] | None:
        with self.tx() as conn:
            row = conn.execute(
                "SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE jobs SET status = 'running', message = 'Starting', updated_at = ? WHERE id = ?",
                (iso(), row["id"]),
            )
        return self.get_job(row["id"])

    def claim_job(self, job_id: str) -> dict[str, Any] | None:
        """Claim one specific queued job (the CLI runs its own job inline). None if it isn't queued."""
        with self.tx() as conn:
            claimed = conn.execute(
                "UPDATE jobs SET status = 'running', message = 'Starting', updated_at = ? "
                "WHERE id = ? AND status = 'queued'", (iso(), job_id),
            ).rowcount
        return self.get_job(job_id) if claimed else None

    def requeue_interrupted_jobs(self) -> int:
        """After a restart: finish jobs that were being cancelled and queue the ones that were running."""
        now = iso()
        self._exec("UPDATE jobs SET status = 'cancelled', message = 'Cancelled', updated_at = ?, finished_at = ? "
                   "WHERE status = 'cancelling'", (now, now))
        cur = self._exec(
            "UPDATE jobs SET status = 'queued', message = 'Resuming after restart', updated_at = ? "
            "WHERE status = 'running'",
            (now,),
        )
        return cur.rowcount

    def request_cancel(self, job_id: str) -> str | None:
        """Cancel a queued job now, or ask a running one to stop. Returns the job's new status."""
        now = iso()
        with self.tx() as conn:
            row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            status = row["status"]
            if status == "queued":
                conn.execute("UPDATE jobs SET status = 'cancelled', message = 'Cancelled', updated_at = ?, "
                             "finished_at = ? WHERE id = ?", (now, now, job_id))
                return "cancelled"
            if status == "running":
                conn.execute("UPDATE jobs SET status = 'cancelling', message = 'Stopping…', updated_at = ? "
                             "WHERE id = ?", (now, job_id))
                return "cancelling"
            return status

    def find_active_job(self, *, kind: str | None = None, snapshot_id: str | None = None,
                        digest_id: str | None = None) -> dict[str, Any] | None:
        where, params = ["status IN ('queued', 'running', 'cancelling')"], []
        for column, value in (("kind", kind), ("snapshot_id", snapshot_id), ("digest_id", digest_id)):
            if value is not None:
                where.append(f"{column} = ?")
                params.append(value)
        return self._one(f"SELECT * FROM jobs WHERE {' AND '.join(where)} ORDER BY created_at DESC LIMIT 1", params)

    def jobs_for_digest(self, digest_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM jobs WHERE digest_id = ? ORDER BY created_at DESC LIMIT ?", (digest_id, limit))

    def add_job_log(self, job_id: str, message: str, *, level: str = "info", stage: str | None = None) -> None:
        self._exec("INSERT INTO job_logs(job_id, ts, level, stage, message) VALUES(?, ?, ?, ?, ?)",
                   (job_id, iso(), level, stage, message))

    def job_logs(self, job_id: str, after_id: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM job_logs WHERE job_id = ? AND id > ? ORDER BY id LIMIT ?",
                         (job_id, after_id, limit))

    # ------------------------------------------------------------------ digests
    def create_digest(self, *, snapshot_id: str, thread_id: str, job_id: str | None, title: str,
                      options: dict[str, Any], doc: dict[str, Any], engine: str | None,
                      status: str = "ready") -> str:
        digest_id = new_id("dg_")
        now = iso()
        with self.tx() as conn:
            conn.execute(
                """INSERT INTO digests(id, snapshot_id, thread_id, job_id, title, options_json, current_version,
                     engine, status, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                (digest_id, snapshot_id, thread_id, job_id, title, json.dumps(options), engine, status, now, now),
            )
            conn.execute(
                "INSERT INTO digest_versions(digest_id, version, doc_json, edited_by, note, created_at) "
                "VALUES(?, 1, ?, 'pipeline', 'Generated', ?)",
                (digest_id, json.dumps(doc, ensure_ascii=False), now),
            )
        return digest_id

    def save_digest_version(self, digest_id: str, doc: dict[str, Any], *, edited_by: str, note: str | None = None,
                            status: str | None = None) -> int:
        now = iso()
        with self.tx() as conn:
            row = conn.execute("SELECT current_version FROM digests WHERE id = ?", (digest_id,)).fetchone()
            if row is None:
                raise KeyError(digest_id)
            version = int(row["current_version"]) + 1
            conn.execute(
                "INSERT INTO digest_versions(digest_id, version, doc_json, edited_by, note, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (digest_id, version, json.dumps(doc, ensure_ascii=False), edited_by, note, now),
            )
            if status:
                conn.execute("UPDATE digests SET current_version = ?, updated_at = ?, status = ? WHERE id = ?",
                             (version, now, status, digest_id))
            else:
                conn.execute("UPDATE digests SET current_version = ?, updated_at = ? WHERE id = ?",
                             (version, now, digest_id))
        return version

    def set_digest_status(self, digest_id: str, status: str) -> None:
        self._exec("UPDATE digests SET status = ?, updated_at = ? WHERE id = ?", (status, iso(), digest_id))

    def get_digest(self, digest_id: str, version: int | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        meta = self._one("SELECT * FROM digests WHERE id = ?", (digest_id,))
        if meta is None:
            return None
        ver = version or meta["current_version"]
        row = self._one("SELECT * FROM digest_versions WHERE digest_id = ? AND version = ?", (digest_id, ver))
        if row is None:
            return None
        meta["version"] = ver
        meta["edited_by"] = row["edited_by"]
        return meta, json.loads(row["doc_json"])

    def list_digest_versions(self, digest_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT digest_id, version, edited_by, note, created_at FROM digest_versions WHERE digest_id = ? "
            "ORDER BY version DESC",
            (digest_id,),
        )

    def list_digests(self, *, thread_id: str | None = None, query: str | None = None,
                     limit: int = 100) -> list[dict[str, Any]]:
        sql = ("SELECT d.*, t.subreddit, t.url AS thread_url, s.captured_at, s.comment_count FROM digests d "
               "JOIN threads t ON t.id = d.thread_id JOIN snapshots s ON s.id = d.snapshot_id")
        where, params = [], []
        if thread_id:
            where.append("d.thread_id = ?")
            params.append(thread_id)
        if query:
            where.append("(d.title LIKE ? OR t.subreddit LIKE ?)")
            params += [f"%{query}%", f"%{query}%"]
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY d.updated_at DESC LIMIT ?"
        params.append(limit)
        return self._all(sql, params)

    def delete_digest(self, digest_id: str) -> None:
        for ep in self.list_episodes(digest_id=digest_id):
            self._remove_path(Path(ep["audio_path"]).parent)
        self._exec("DELETE FROM digests WHERE id = ?", (digest_id,))

    # ----------------------------------------------------------------- episodes
    def add_episode(self, *, digest_id: str, digest_version: int, title: str, description: str, audio_path: Path,
                    vtt_path: Path | None, chapters_path: Path | None, timings: dict[str, Any], duration_s: float,
                    size_bytes: int, mime: str, engine: str | None, voices: dict[str, str] | None,
                    loudness_lufs: float | None, episode_id: str | None = None) -> str:
        episode_id = episode_id or new_id("ep_")
        self._exec(
            """INSERT INTO episodes(id, digest_id, digest_version, title, description, audio_path, vtt_path,
                 chapters_path, timings_json, duration_s, size_bytes, mime, engine, voices_json, loudness_lufs,
                 created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (episode_id, digest_id, digest_version, title, description, str(audio_path),
             str(vtt_path) if vtt_path else None, str(chapters_path) if chapters_path else None,
             json.dumps(timings), duration_s, size_bytes, mime, engine, json.dumps(voices or {}), loudness_lufs,
             iso()),
        )
        return episode_id

    def get_episode(self, episode_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM episodes WHERE id = ?", (episode_id,))

    def list_episodes(self, *, digest_id: str | None = None, feed_only: bool = False,
                      limit: int = 200) -> list[dict[str, Any]]:
        sql = ("SELECT e.*, d.thread_id, d.snapshot_id, t.subreddit, t.url AS thread_url FROM episodes e "
               "JOIN digests d ON d.id = e.digest_id JOIN threads t ON t.id = d.thread_id")
        where, params = [], []
        if digest_id:
            where.append("e.digest_id = ?")
            params.append(digest_id)
        if feed_only:
            where.append("e.in_feed = 1")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY e.created_at DESC LIMIT ?"
        params.append(limit)
        return self._all(sql, params)

    def latest_episode(self, digest_id: str) -> dict[str, Any] | None:
        rows = self.list_episodes(digest_id=digest_id, limit=1)
        return rows[0] if rows else None

    def set_episode_in_feed(self, episode_id: str, in_feed: bool) -> None:
        self._exec("UPDATE episodes SET in_feed = ? WHERE id = ?", (int(in_feed), episode_id))

    def delete_episode(self, episode_id: str) -> None:
        ep = self.get_episode(episode_id)
        if ep:
            self._remove_path(Path(ep["audio_path"]).parent)
            self._exec("DELETE FROM episodes WHERE id = ?", (episode_id,))

    # --------------------------------------------------------------- stage runs
    def add_stage_run(self, *, job_id: str | None, stage: str, model: str | None, cached: bool,
                      input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0,
                      cache_write_tokens: int = 0, cost_usd: float = 0.0, duration_ms: int = 0,
                      note: str | None = None) -> None:
        self._exec(
            """INSERT INTO stage_runs(job_id, stage, model, cached, input_tokens, output_tokens, cache_read_tokens,
                 cache_write_tokens, cost_usd, duration_ms, note, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (job_id, stage, model, int(cached), input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
             cost_usd, duration_ms, note, iso()),
        )

    def stage_runs(self, job_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM stage_runs WHERE job_id = ? ORDER BY id", (job_id,))

    def cost_summary(self) -> dict[str, Any]:
        row = self._one("SELECT COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0) AS usd, "
                        "COALESCE(SUM(input_tokens), 0) AS input_tokens, "
                        "COALESCE(SUM(output_tokens), 0) AS output_tokens FROM stage_runs")
        return row or {}
