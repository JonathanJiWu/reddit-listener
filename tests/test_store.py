"""The database records its schema version: new files, files from before 0.1.0, upgrades, refusals."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from listener import store as store_module
from listener.store import SCHEMA_VERSION, SchemaError, Store, add_column


def _filled(tmp_path: Path) -> Path:
    """A current database with a thread, its snapshot and a setting."""
    path = tmp_path / "listener.sqlite3"
    st = Store(path)
    st.upsert_thread(id="t1", subreddit="AskHistorians", title="A question", author="someone", created_utc=1.0,
                     url="https://www.reddit.com/r/AskHistorians/comments/t1/a_question/")
    st.add_snapshot(id="s1", thread_id="t1", captured_at="2026-12-01T00:00:00Z", source="file_import",
                    mode="full", sort="top", comment_count=3, reported_count=3, unexpanded_count=0,
                    partial=False, focus_comment_id=None, bundle_path=tmp_path / "s1.json.gz",
                    snapshot_path=tmp_path / "s1.json")
    st.set_setting("pref.voice", "af_heart")
    st.close()
    return path


def _sql(path: Path, query: str) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(query).fetchall()
    finally:
        conn.close()


def _version(path: Path) -> int:
    return _sql(path, "PRAGMA user_version")[0][0]


def _columns(path: Path, table: str) -> set[str]:
    return {row[1] for row in _sql(path, f"PRAGMA table_info({table})")}


def _upgrade_to(monkeypatch, steps: dict, extra_schema: str = "") -> None:
    """Pretend this version of the app has the migration steps `steps`."""
    monkeypatch.setattr(store_module, "SCHEMA_VERSION", max(steps))
    monkeypatch.setattr(store_module, "MIGRATIONS", steps)
    monkeypatch.setattr(store_module, "SCHEMA", store_module.SCHEMA + extra_schema)


def test_a_new_database_records_the_version(tmp_path):
    path = tmp_path / "listener.sqlite3"
    st = Store(path)
    assert st.schema_version == SCHEMA_VERSION
    assert st.list_devices() == []
    st.close()
    assert _version(path) == SCHEMA_VERSION
    Store(path).close()  # opening it again changes nothing
    assert _version(path) == SCHEMA_VERSION
    assert not list(tmp_path.glob("*.bak"))


def test_a_database_from_before_versions_were_recorded_is_upgraded(tmp_path):
    path = tmp_path / "listener.sqlite3"
    conn = sqlite3.connect(path)
    for statement in store_module._statements(store_module.SCHEMA):
        # The first builds had no devices or playback tables.
        if not statement.startswith(("CREATE TABLE IF NOT EXISTS devices", "CREATE TABLE IF NOT EXISTS playback")):
            conn.execute(statement)
    conn.execute("INSERT INTO settings(key, value) VALUES('pref.voice', 'af_heart')")
    conn.commit()
    conn.close()
    assert _version(path) == 0

    st = Store(path)
    assert st.schema_version == SCHEMA_VERSION
    assert st.get_setting("pref.voice") == "af_heart"
    assert st.list_devices() == []
    st.close()


def test_a_database_from_a_newer_version_is_refused(tmp_path):
    path = _filled(tmp_path)
    _sql(path, f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with pytest.raises(SchemaError, match="newer version of Reddit Listener"):
        Store(path)
    assert _version(path) == SCHEMA_VERSION + 1
    assert _sql(path, "SELECT id FROM threads") == [("t1",)]


def test_an_older_database_is_backed_up_then_upgraded_step_by_step(tmp_path, monkeypatch):
    path = _filled(tmp_path)

    def add_note(conn):
        add_column(conn, "threads", "note", "TEXT")
        add_column(conn, "reminders", "note", "TEXT")  # no such table yet: SCHEMA creates it after the steps

    def fill_note(conn):
        conn.execute("UPDATE threads SET note = 'filled by the second step'")

    _upgrade_to(monkeypatch, {SCHEMA_VERSION + 1: add_note, SCHEMA_VERSION + 2: fill_note},
                "CREATE TABLE IF NOT EXISTS reminders (id TEXT PRIMARY KEY, note TEXT);\n")
    st = Store(path)
    assert st.schema_version == SCHEMA_VERSION + 2
    assert st.get_thread("t1")["note"] == "filled by the second step"
    assert st.get_snapshot("s1") is not None
    st.close()
    assert "note" in _columns(path, "reminders")

    backup = path.with_name(f"listener.sqlite3.v{SCHEMA_VERSION}.bak")
    assert _version(backup) == SCHEMA_VERSION
    assert "note" not in _columns(backup, "threads")
    assert _sql(backup, "SELECT id FROM snapshots") == [("s1",)]


def test_a_step_can_rebuild_a_table_that_other_rows_point_at(tmp_path, monkeypatch):
    path = _filled(tmp_path)

    def rebuild_threads(conn):  # how SQLite changes a column: copy the table into a new one
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'threads'").fetchone()[0]
        conn.execute(sql.replace("threads", "threads_new", 1))
        conn.execute("INSERT INTO threads_new SELECT * FROM threads")
        conn.execute("DROP TABLE threads")
        conn.execute("ALTER TABLE threads_new RENAME TO threads")

    _upgrade_to(monkeypatch, {SCHEMA_VERSION + 1: rebuild_threads})
    st = Store(path)
    # With foreign keys on, dropping threads would have deleted its snapshots (ON DELETE CASCADE).
    assert st.get_snapshot("s1") is not None
    assert st._conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # back on once the upgrade is done
    st.close()


def _fails(conn):
    add_column(conn, "threads", "note", "TEXT")
    raise RuntimeError("the step failed")


@pytest.mark.parametrize("step, error", [
    (_fails, RuntimeError),
    (lambda conn: conn.execute("DELETE FROM threads"), SchemaError),  # leaves the snapshot pointing nowhere
])
def test_an_upgrade_that_fails_changes_nothing(tmp_path, monkeypatch, step, error):
    path = _filled(tmp_path)
    _upgrade_to(monkeypatch, {SCHEMA_VERSION + 1: step})
    with pytest.raises(error):
        Store(path)
    assert _version(path) == SCHEMA_VERSION
    assert "note" not in _columns(path, "threads")
    assert _sql(path, "SELECT id FROM threads") == [("t1",)]
    monkeypatch.undo()
    st = Store(path)  # and this version still opens it
    assert st.get_snapshot("s1") is not None
    st.close()


def test_statements_are_split_where_sqlite_would_split_them():
    script = "CREATE TABLE a (x TEXT DEFAULT ';');\n\nCREATE INDEX a_x ON a(x);\n"
    assert store_module._statements(script) == ["CREATE TABLE a (x TEXT DEFAULT ';');", "CREATE INDEX a_x ON a(x);"]
