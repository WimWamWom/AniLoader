"""
AniLoader – Warteschlange für Download-Aufträge.

Aufträge, die während eines laufenden Downloads (oder aniworld-Updates)
kommen, werden eingereiht statt abgewiesen und nacheinander abgearbeitet.
Stop leert die Warteschlange. Sie lebt nur im Speicher (Neustart = leer).

Aus app/downloader.py ausgelagert; downloader re-exportiert die öffentlichen
Funktionen, damit Aufrufer (API, Tests) unverändert bleiben.
"""

import itertools
import threading
import time
from typing import Any, Dict, List, Optional

from . import database as db
from .config import get_data_folder, load_config
from .logger import log


def _dl():
    """Modul downloader spät holen – es importiert dieses Modul selbst (Re-Export)."""
    from . import downloader
    return downloader


_queue: List[Dict[str, Any]] = []
_queue_lock = threading.RLock()
_queue_ids = itertools.count(1)
_queue_waiter: Optional[threading.Thread] = None
_QUEUE_MAX = 50


def _job_title(mode: str, anime_id: Optional[int]) -> str:
    label = _dl().MODE_LABELS.get(mode, mode)
    if anime_id is None:
        return label
    try:
        anime = db.get_anime_by_id(get_data_folder(load_config()), int(anime_id))
    except Exception:
        anime = None
    return f"{label}: {anime['title'] if anime else f'Serie {anime_id}'}"


def get_queue() -> List[Dict[str, Any]]:
    with _queue_lock:
        return [dict(j) for j in _queue]


def enqueue(mode: str, anime_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Startet sofort, wenn nichts läuft – sonst hinten in die Warteschlange.

    Returns: {"started": bool, "queued": bool, "job": {...}|None, "position": int, "error": str|None}
    """
    if mode not in _dl().mode_runners():
        return {"started": False, "queued": False, "job": None, "position": 0,
                "error": f"Ungültiger Modus: {mode}"}
    if mode == "series" and anime_id is None:
        return {"started": False, "queued": False, "job": None, "position": 0,
                "error": "Serie fehlt"}
    anime_id = int(anime_id) if anime_id is not None else None

    from .aniworld_updater import is_updating
    with _queue_lock:
        if not _queue and not _dl().is_running() and not is_updating():
            if _dl().start_download(mode, anime_id):
                return {"started": True, "queued": False, "job": None, "position": 0, "error": None}

        # Gleicher Auftrag schon eingereiht → nicht doppelt
        for pos, job in enumerate(_queue, start=1):
            if job["mode"] == mode and job["anime_id"] == anime_id:
                return {"started": False, "queued": True, "job": dict(job), "position": pos, "error": None}
        if len(_queue) >= _QUEUE_MAX:
            return {"started": False, "queued": False, "job": None, "position": 0,
                    "error": f"Warteschlange ist voll ({_QUEUE_MAX})"}

        job = {"id": next(_queue_ids), "mode": mode, "anime_id": anime_id,
               "title": _job_title(mode, anime_id), "added_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _queue.append(job)
        log(f"[QUEUE] Eingereiht (Position {len(_queue)}): {job['title']}")
        position = len(_queue)
    _ensure_queue_waiter()
    return {"started": False, "queued": True, "job": dict(job), "position": position, "error": None}


def remove_from_queue(job_id: int) -> bool:
    with _queue_lock:
        for i, job in enumerate(_queue):
            if job["id"] == int(job_id):
                del _queue[i]
                log(f"[QUEUE] Entfernt: {job['title']}")
                return True
    return False


def clear_queue() -> int:
    with _queue_lock:
        n = len(_queue)
        _queue.clear()
    if n:
        log(f"[QUEUE] Warteschlange geleert ({n} Auftrag/Aufträge)")
    return n


def _start_next_from_queue() -> bool:
    """Nächsten Auftrag starten. Läuft noch etwas (z.B. Automation), bleibt er vorn stehen."""
    from .aniworld_updater import is_updating
    with _queue_lock:
        if not _queue or _dl().is_running() or is_updating():
            return False
        job = _queue.pop(0)
        if _dl().start_download(job["mode"], job["anime_id"]):
            log(f"[QUEUE] Starte nächsten Auftrag: {job['title']}")
            return True
        _queue.insert(0, job)
        return False


def _ensure_queue_waiter() -> None:
    """
    Fallback-Takt: startet wartende Aufträge, sobald nichts mehr läuft – auch wenn
    gerade ein aniworld-Update oder ein Lauf ohne Warteschlangen-Ende blockiert.
    """
    global _queue_waiter
    with _queue_lock:
        if _queue_waiter is not None and _queue_waiter.is_alive():
            return

        def _loop() -> None:
            while True:
                time.sleep(15)
                with _queue_lock:
                    if not _queue:
                        return
                _start_next_from_queue()

        _queue_waiter = threading.Thread(target=_loop, name="download-queue", daemon=True)
        _queue_waiter.start()
