"""Tests für Schema-Migrationen (PRAGMA user_version) und DB-Sicherungen."""

import os
import sqlite3
import time

import pytest

from app import database as db
from app import db_backup


def _user_version(folder):
    conn = sqlite3.connect(os.path.join(folder, "AniLoader.db"))
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def _old_db(folder):
    """Datenbank wie vor dem Migrationssystem: anime ohne neuere Spalten, user_version 0."""
    conn = sqlite3.connect(os.path.join(folder, "AniLoader.db"))
    conn.execute("""
        CREATE TABLE anime (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, url TEXT UNIQUE,
            complete INTEGER DEFAULT 0, deutsch_komplett INTEGER DEFAULT 0,
            deleted INTEGER DEFAULT 0, fehlende_deutsch_folgen TEXT DEFAULT '[]',
            last_film INTEGER DEFAULT 0, last_episode INTEGER DEFAULT 0,
            last_season INTEGER DEFAULT 0
        )
    """)
    conn.execute("INSERT INTO anime (title, url) VALUES ('Naruto', 'https://aniworld.to/anime/stream/naruto')")
    conn.commit()
    conn.close()


def test_new_database_gets_current_schema_without_backup(tmp_path):
    db.init_db(str(tmp_path))
    assert _user_version(tmp_path) == db.SCHEMA_VERSION
    assert db_backup.list_backups(str(tmp_path)) == []


def test_old_database_is_backed_up_and_migrated(tmp_path):
    _old_db(tmp_path)
    db.init_db(str(tmp_path))

    assert _user_version(tmp_path) == db.SCHEMA_VERSION
    conn = sqlite3.connect(os.path.join(tmp_path, "AniLoader.db"))
    conn.row_factory = sqlite3.Row
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(anime)")}
    row = conn.execute("SELECT * FROM anime").fetchone()
    conn.close()
    assert {"languages", "folder_name", "series_key"} <= cols
    assert row["title"] == "Naruto"
    assert row["series_key"]  # aus der URL befüllt

    backups = db_backup.list_backups(str(tmp_path))
    assert len(backups) == 1
    assert "vor-migration" in backups[0].name
    # Sicherung ist der alte Stand
    bconn = sqlite3.connect(str(backups[0]))
    assert bconn.execute("PRAGMA user_version").fetchone()[0] == 0
    assert bconn.execute("SELECT title FROM anime").fetchone()[0] == "Naruto"
    bconn.close()


def test_second_start_does_not_migrate_again(tmp_path):
    _old_db(tmp_path)
    db.init_db(str(tmp_path))
    db.init_db(str(tmp_path))
    assert len(db_backup.list_backups(str(tmp_path))) == 1


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    db.init_db(str(tmp_path))
    before = _user_version(tmp_path)

    def broken(c):
        c.execute("CREATE TABLE halb_fertig (x INTEGER)")
        raise RuntimeError("kaputt")

    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [(before + 1, "kaputt", broken)])
    monkeypatch.setattr(db, "SCHEMA_VERSION", before + 1)
    with pytest.raises(RuntimeError):
        db.init_db(str(tmp_path))

    assert _user_version(tmp_path) == before
    conn = sqlite3.connect(os.path.join(tmp_path, "AniLoader.db"))
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='halb_fertig'").fetchone() is None
    conn.close()


def test_migrations_are_numbered_without_gaps():
    assert [m[0] for m in db.MIGRATIONS] == list(range(1, len(db.MIGRATIONS) + 1))


def test_daily_backup_rotation(tmp_path):
    db.init_db(str(tmp_path))
    folder = str(tmp_path)
    for i in range(5):
        p = db_backup.create_backup(folder, "taeglich")
        # Alter künstlich setzen, damit die Reihenfolge stimmt
        os.utime(p, (time.time() - (10 - i) * 86400,) * 2)
    removed = db_backup.rotate_backups(folder, 2, "taeglich")
    assert removed == 3
    assert len(db_backup.list_backups(folder)) == 2


def test_daily_backup_skips_when_recent_or_disabled(tmp_path):
    db.init_db(str(tmp_path))
    folder = str(tmp_path)
    assert db_backup.daily_backup(folder, 0) is None
    assert db_backup.daily_backup(folder, 3) is not None
    assert db_backup.daily_backup(folder, 3) is None  # gerade erst gesichert
