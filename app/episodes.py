"""
AniLoader – Episoden-Tabelle (eine Zeile pro Folge und Sprache).

Status:
  * ``downloaded``  – Datei liegt in der Bibliothek (``file_path``)
  * ``failed``      – Download fehlgeschlagen (``error``, ``attempts``)
  * ``unavailable`` – Sprache auf der Seite (noch) nicht vorhanden

Die Tabelle ist ein Protokoll, keine Wahrheit über die Festplatte: ob eine
Datei vorhanden ist, prüft der Downloader weiterhin selbst. Darauf bauen auf:
Verlauf („zuletzt geladen“), gezieltes Wiederholen fehlgeschlagener Folgen und
die Staffel-Übersicht pro Serie in der Web-UI.
"""

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .logger import debug, log

STATUS_DOWNLOADED = "downloaded"
STATUS_FAILED = "failed"
STATUS_UNAVAILABLE = "unavailable"
VALID_STATUSES = (STATUS_DOWNLOADED, STATUS_FAILED, STATUS_UNAVAILABLE)

_BACKFILL_KEY = "episodes_backfilled"
_VIDEO_SUFFIXES = (".mkv", ".mp4")


def _connect(data_folder: str) -> sqlite3.Connection:
    from .database import _connect as db_connect
    return db_connect(data_folder)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def record(
    data_folder: str,
    anime_id: int,
    season: int,
    episode: int,
    status: str,
    language: Optional[str] = None,
    url: Optional[str] = None,
    file_path: Optional[str] = None,
    error: Optional[str] = None,
    duration_seconds: Optional[float] = None,
    count_attempt: bool = True,
) -> None:
    """Schreibt den Stand einer Folge (Upsert). Fehler hier dürfen nie einen Download stoppen."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Unbekannter Episoden-Status: {status}")
    now = _now()
    language = language or ""
    try:
        conn = _connect(data_folder)
        try:
            conn.execute(
                """
                INSERT INTO episodes (anime_id, season, episode, language, status, url, file_path,
                                      duration_seconds, error, attempts, downloaded_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(anime_id, season, episode, language) DO UPDATE SET
                    status = excluded.status,
                    url = COALESCE(excluded.url, episodes.url),
                    file_path = CASE WHEN excluded.status = 'downloaded'
                                     THEN COALESCE(excluded.file_path, episodes.file_path)
                                     ELSE episodes.file_path END,
                    duration_seconds = COALESCE(excluded.duration_seconds, episodes.duration_seconds),
                    error = excluded.error,
                    attempts = CASE WHEN excluded.status = 'failed'
                                    THEN episodes.attempts + excluded.attempts
                                    ELSE 0 END,
                    downloaded_at = CASE
                        WHEN excluded.status = 'downloaded' AND excluded.downloaded_at IS NOT NULL
                            THEN excluded.downloaded_at
                        WHEN excluded.status = 'downloaded'
                            THEN COALESCE(episodes.downloaded_at, excluded.updated_at)
                        ELSE episodes.downloaded_at END,
                    updated_at = excluded.updated_at
                """,
                (
                    int(anime_id), int(season), int(episode), language, status, url,
                    str(file_path) if file_path else None, duration_seconds,
                    error if status != STATUS_DOWNLOADED else None,
                    1 if (status == STATUS_FAILED and count_attempt) else 0,
                    now if (status == STATUS_DOWNLOADED and count_attempt) else None,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 – Protokoll darf den Download nie abbrechen
        log(f"[DB-ERROR] Episode konnte nicht protokolliert werden: {e}")


def record_present(data_folder: str, anime_id: int, season: int, episode: int,
                   language: Optional[str], url: Optional[str], file_path: Optional[Path]) -> None:
    """Vorhandene Datei (beim Überspringen gefunden) eintragen, ohne sie als 'neu geladen' zu zählen."""
    record(data_folder, anime_id, season, episode, STATUS_DOWNLOADED, language=language, url=url,
           file_path=str(file_path) if file_path else None, count_attempt=False)


def _rows(data_folder: str, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    conn = _connect(data_folder)
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def list_for_anime(data_folder: str, anime_id: int) -> List[Dict[str, Any]]:
    return _rows(
        data_folder,
        "SELECT * FROM episodes WHERE anime_id = ? ORDER BY season, episode, language",
        (int(anime_id),),
    )


def recent(data_folder: str, limit: int = 100, status: Optional[str] = None) -> List[Dict[str, Any]]:
    """Zuletzt geladene (Standard) oder zuletzt geänderte Folgen eines Status, mit Serientitel."""
    limit = max(1, min(int(limit), 1000))
    if status in (None, STATUS_DOWNLOADED):
        return _rows(
            data_folder,
            """SELECT e.*, a.title FROM episodes e JOIN anime a ON a.id = e.anime_id
               WHERE e.status = 'downloaded' AND e.downloaded_at IS NOT NULL
               ORDER BY e.downloaded_at DESC, e.id DESC LIMIT ?""",
            (limit,),
        )
    return _rows(
        data_folder,
        """SELECT e.*, a.title FROM episodes e JOIN anime a ON a.id = e.anime_id
           WHERE e.status = ? ORDER BY e.updated_at DESC, e.id DESC LIMIT ?""",
        (status, limit),
    )


def failed(data_folder: str, anime_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Fehlgeschlagene Folgen, deren Serie nicht gelöscht ist."""
    sql = """SELECT e.*, a.title, a.url AS anime_url FROM episodes e
             JOIN anime a ON a.id = e.anime_id
             WHERE e.status = 'failed' AND a.deleted = 0"""
    params: tuple = ()
    if anime_id is not None:
        sql += " AND e.anime_id = ?"
        params = (int(anime_id),)
    return _rows(data_folder, sql + " ORDER BY e.anime_id, e.season, e.episode", params)


def stats(data_folder: str) -> Dict[str, int]:
    rows = _rows(data_folder, "SELECT status, COUNT(*) AS n FROM episodes GROUP BY status")
    out = {s: 0 for s in VALID_STATUSES}
    out.update({r["status"]: r["n"] for r in rows})
    return out


def season_overview(data_folder: str, anime_id: int) -> List[Dict[str, Any]]:
    """
    Staffel-Raster für die Web-UI: pro Folge der „beste“ Status über alle Sprachen.

    [{"season": 1, "episodes": [{"episode": 1, "status": "downloaded",
      "languages": {"German Dub": "downloaded", ...}, "error": None}, ...]}, ...]
    """
    rank = {STATUS_DOWNLOADED: 0, STATUS_FAILED: 1, STATUS_UNAVAILABLE: 2}
    seasons: Dict[int, Dict[int, Dict[str, Any]]] = {}
    for row in list_for_anime(data_folder, anime_id):
        ep = seasons.setdefault(row["season"], {}).setdefault(
            row["episode"], {"episode": row["episode"], "status": row["status"], "languages": {},
                             "error": None, "downloaded_at": None},
        )
        ep["languages"][row["language"] or "?"] = row["status"]
        if rank[row["status"]] < rank[ep["status"]]:
            ep["status"] = row["status"]
        if row["status"] == STATUS_FAILED and row["error"]:
            ep["error"] = row["error"]
        if row["downloaded_at"] and (not ep["downloaded_at"] or row["downloaded_at"] > ep["downloaded_at"]):
            ep["downloaded_at"] = row["downloaded_at"]
    return [
        {"season": s, "episodes": [eps[n] for n in sorted(eps)]}
        for s, eps in sorted(seasons.items())
    ]


# ──────────────────────── Einmaliges Befüllen aus vorhandenen Dateien ────────────────────────


def _get_meta(data_folder: str, key: str) -> Optional[str]:
    rows = _rows(data_folder, "SELECT value FROM meta WHERE key = ?", (key,))
    return rows[0]["value"] if rows else None


def _set_meta(data_folder: str, key: str, value: str) -> None:
    conn = _connect(data_folder)
    try:
        conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        conn.commit()
    finally:
        conn.close()


def backfill_from_disk(cfg: dict, data_folder: str) -> Dict[str, int]:
    """
    Trägt vorhandene Dateien aller Serien mit bekanntem Ordner als ``downloaded`` ein.

    Erkennt Staffel/Folge (S01E001, Film01, S00E01) und Sprache am Dateinamen.
    ``downloaded_at`` bleibt leer – das sind keine neuen Downloads und sollen im
    Verlauf nicht auftauchen.
    """
    from . import database as db
    from .config import get_download_path
    from .file_manager import _episode_group_key, detect_file_language

    stats_out = {"series": 0, "files": 0}
    for anime in db.get_all_anime(data_folder, include_deleted=False):
        folder = anime.get("folder_name")
        if not folder:
            continue
        series_dirs = set()
        for is_film in (False, True):
            try:
                series_dirs.add(Path(get_download_path(cfg, anime["url"], is_film)) / folder)
            except Exception as e:  # noqa: BLE001
                debug(f"[EPISODES] Pfad für {anime['title']} nicht bestimmbar: {e}")
        found = 0
        for series_dir in series_dirs:
            if not series_dir.is_dir():
                continue
            for f in series_dir.rglob("*"):
                if f.suffix.lower() not in _VIDEO_SUFFIXES or not f.is_file():
                    continue
                key = _episode_group_key(f.stem)
                if not key:
                    continue
                season, episode = (0, key[1]) if key[0] == "film" else (key[1], key[2])
                record(data_folder, anime["id"], season, episode, STATUS_DOWNLOADED,
                       language=detect_file_language(f.name), file_path=str(f), count_attempt=False)
                found += 1
        if found:
            stats_out["series"] += 1
            stats_out["files"] += found
    return stats_out


def start_backfill_once(cfg: dict, data_folder: str) -> Optional[threading.Thread]:
    """Befüllt die Tabelle einmalig im Hintergrund (Bibliothek kann auf einem Netzlaufwerk liegen)."""
    if _get_meta(data_folder, _BACKFILL_KEY):
        return None

    def _run() -> None:
        try:
            log("[EPISODES] Lese vorhandene Folgen in die Episoden-Tabelle ein …")
            result = backfill_from_disk(cfg, data_folder)
            _set_meta(data_folder, _BACKFILL_KEY, _now())
            log(f"[EPISODES] Fertig: {result['files']} Dateien aus {result['series']} Serien eingetragen")
        except Exception as e:  # noqa: BLE001
            log(f"[EPISODES-ERROR] Einlesen fehlgeschlagen (wird beim nächsten Start wiederholt): {e}")

    t = threading.Thread(target=_run, name="episodes-backfill", daemon=True)
    t.start()
    return t
