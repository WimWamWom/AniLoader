"""
AniLoader – Sicherungen der SQLite-Datenbank.

* Vor jeder Schema-Migration wird automatisch gesichert (``reason="vor-migration-vN"``).
* Im laufenden Betrieb einmal täglich (``reason="taeglich"``).
* Es bleiben die letzten ``data.backup_keep`` Sicherungen pro Art erhalten
  (0 = tägliche Sicherung aus; Migrations-Sicherungen werden immer angelegt).

Gesichert wird über die SQLite-Backup-API – konsistent auch bei laufendem
Betrieb und mit WAL-Journal (eine reine Dateikopie könnte halbe Transaktionen
enthalten). Ablage: ``<data>/backups/AniLoader_<Zeit>_<Grund>.db``.
"""

import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional

from .logger import log

BACKUP_DIR_NAME = "backups"
DEFAULT_KEEP = 7
_DAILY_INTERVAL_SECONDS = 24 * 60 * 60
_NAME_RE = re.compile(r"^AniLoader_(\d{8}_\d{6})_([a-z0-9-]+)\.db$")

_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def backup_dir(data_folder: str) -> Path:
    return Path(data_folder) / BACKUP_DIR_NAME


def _reason_slug(reason: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", reason.lower()).strip("-")
    return slug or "manuell"


def create_backup(data_folder: str, reason: str = "manuell") -> Optional[Path]:
    """Sichert AniLoader.db nach ``backups/``. Gibt den Pfad zurück (None = nichts zu sichern)."""
    src_path = Path(data_folder) / "AniLoader.db"
    if not src_path.exists() or src_path.stat().st_size == 0:
        return None

    target_dir = backup_dir(data_folder)
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = target_dir / f"AniLoader_{stamp}_{_reason_slug(reason)}.db"
    # Zwei Sicherungen in derselben Sekunde (z.B. mehrere Migrationen) nicht überschreiben
    n = 1
    while target.exists():
        n += 1
        target = target_dir / f"AniLoader_{stamp}_{_reason_slug(reason)}-{n}.db"

    tmp = target.with_suffix(".db.tmp")
    src = sqlite3.connect(str(src_path), timeout=30)
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    os.replace(tmp, target)
    log(f"[DB] Sicherung angelegt: {target.name}")
    return target


def list_backups(data_folder: str) -> List[Path]:
    """Alle Sicherungen, älteste zuerst."""
    d = backup_dir(data_folder)
    if not d.is_dir():
        return []
    return sorted((p for p in d.iterdir() if _NAME_RE.match(p.name)), key=lambda p: p.name)


def rotate_backups(data_folder: str, keep: int, kind: str = "taeglich") -> int:
    """Löscht ältere Sicherungen einer Art, behält die neuesten ``keep``. Gibt die Anzahl gelöschter zurück."""
    keep = max(1, int(keep))
    same_kind = [p for p in list_backups(data_folder) if _NAME_RE.match(p.name).group(2).startswith(kind)]
    removed = 0
    for old in same_kind[:-keep]:
        try:
            old.unlink()
            removed += 1
        except OSError as e:
            log(f"[DB-ERROR] Sicherung {old.name} nicht löschbar: {e}")
    return removed


def _last_backup_age_seconds(data_folder: str, kind: str) -> Optional[float]:
    same_kind = [p for p in list_backups(data_folder) if _NAME_RE.match(p.name).group(2).startswith(kind)]
    if not same_kind:
        return None
    return time.time() - same_kind[-1].stat().st_mtime


def daily_backup(data_folder: str, keep: int) -> Optional[Path]:
    """Tägliche Sicherung, wenn die letzte älter als ~1 Tag ist. ``keep`` <= 0 = aus."""
    if keep <= 0:
        return None
    age = _last_backup_age_seconds(data_folder, "taeglich")
    if age is not None and age < _DAILY_INTERVAL_SECONDS - 600:
        return None
    path = create_backup(data_folder, "taeglich")
    rotate_backups(data_folder, keep, "taeglich")
    rotate_backups(data_folder, keep, "vor-migration")
    return path


def start_backup_scheduler(
    data_folder: str,
    keep_provider: Callable[[], int],
    check_interval_seconds: int = 60 * 60,
) -> None:
    """Prüft stündlich, ob eine tägliche Sicherung fällig ist (idempotent)."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()

    def _tick() -> None:
        try:
            daily_backup(data_folder, int(keep_provider()))
        except Exception as e:
            log(f"[DB-ERROR] Tägliche Sicherung fehlgeschlagen: {e}")

    def _loop() -> None:
        _tick()
        while not _stop.wait(check_interval_seconds):
            _tick()

    _thread = threading.Thread(target=_loop, name="db-backup", daemon=True)
    _thread.start()


def stop_backup_scheduler() -> None:
    global _thread
    _stop.set()
    t = _thread
    if t is not None:
        t.join(timeout=1)
    _thread = None
