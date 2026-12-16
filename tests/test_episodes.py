"""Tests für die Episoden-Tabelle (app/episodes.py)."""

import sqlite3

import pytest

from app import database as db
from app import episodes as ep


@pytest.fixture
def folder(tmp_path):
    db.init_db(str(tmp_path))
    conn = sqlite3.connect(str(tmp_path / "AniLoader.db"))
    conn.execute("INSERT INTO anime (id, title, url) VALUES (1, 'Naruto', 'https://aniworld.to/anime/stream/naruto')")
    conn.execute("INSERT INTO anime (id, title, url, deleted) VALUES (2, 'Weg', 'https://aniworld.to/anime/stream/weg', 1)")
    conn.commit()
    conn.close()
    return str(tmp_path)


def test_failed_then_downloaded(folder):
    ep.record(folder, 1, 1, 3, ep.STATUS_FAILED, language="German Dub", error="kaputt")
    ep.record(folder, 1, 1, 3, ep.STATUS_FAILED, language="German Dub", error="wieder kaputt")
    rows = ep.failed(folder)
    assert len(rows) == 1 and rows[0]["attempts"] == 2 and rows[0]["error"] == "wieder kaputt"

    ep.record(folder, 1, 1, 3, ep.STATUS_DOWNLOADED, language="German Dub", file_path="/x/S01E003.mkv")
    assert ep.failed(folder) == []
    row = ep.list_for_anime(folder, 1)[0]
    assert row["status"] == "downloaded" and row["attempts"] == 0 and row["error"] is None
    assert row["downloaded_at"] and row["file_path"] == "/x/S01E003.mkv"


def test_present_files_are_not_in_history(folder):
    ep.record_present(folder, 1, 1, 1, "German Dub", None, "/x/S01E001.mkv")
    assert ep.recent(folder) == []
    ep.record(folder, 1, 1, 2, ep.STATUS_DOWNLOADED, language="German Dub")
    assert [r["episode"] for r in ep.recent(folder)] == [2]


def test_failed_hides_deleted_series(folder):
    ep.record(folder, 2, 1, 1, ep.STATUS_FAILED, language="German Dub")
    assert ep.failed(folder) == []


def test_season_overview_best_status(folder):
    ep.record(folder, 1, 1, 1, ep.STATUS_FAILED, language="German Dub", error="x")
    ep.record(folder, 1, 1, 1, ep.STATUS_DOWNLOADED, language="German Sub")
    ep.record(folder, 1, 1, 2, ep.STATUS_UNAVAILABLE, language="German Dub")
    ov = ep.season_overview(folder, 1)
    assert ov[0]["season"] == 1
    e1, e2 = ov[0]["episodes"]
    assert e1["status"] == "downloaded" and e1["languages"] == {"German Dub": "failed", "German Sub": "downloaded"}
    assert e2["status"] == "unavailable"


def test_hard_delete_cascades(folder):
    ep.record(folder, 1, 1, 1, ep.STATUS_DOWNLOADED, language="German Dub")
    db.delete_anime(folder, 1, hard=True)
    assert ep.list_for_anime(folder, 1) == []


def test_backfill_from_disk(folder, tmp_path):
    lib = tmp_path / "lib"
    (lib / "Naruto (2002)" / "Season 01").mkdir(parents=True)
    (lib / "Naruto (2002)" / "Filme").mkdir()
    (lib / "Naruto (2002)" / "Season 01" / "S01E001 - Start.mkv").write_bytes(b"x")
    (lib / "Naruto (2002)" / "Season 01" / "S01E002 - Weiter [Sub].mkv").write_bytes(b"x")
    (lib / "Naruto (2002)" / "Filme" / "Film01 - Film.mkv").write_bytes(b"x")
    (lib / "Naruto (2002)" / "Season 01" / "notiz.txt").write_bytes(b"x")
    db.update_anime(folder, 1, folder_name="Naruto (2002)")
    cfg = {"storage": {"mode": "standard", "download_path": str(lib)}}

    result = ep.backfill_from_disk(cfg, folder)
    assert result == {"series": 1, "files": 3}
    rows = {(r["season"], r["episode"]): r for r in ep.list_for_anime(folder, 1)}
    assert set(rows) == {(1, 1), (1, 2), (0, 1)}
    assert rows[(1, 2)]["language"] != rows[(1, 1)]["language"]
    assert all(r["downloaded_at"] is None for r in rows.values())


def test_invalid_status(folder):
    with pytest.raises(ValueError):
        ep.record(folder, 1, 1, 1, "quatsch")
