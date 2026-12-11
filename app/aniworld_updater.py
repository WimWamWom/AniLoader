"""
AniLoader – Update-Prüfung und Aktualisierung der aniworld-Bibliothek.

- Merkt sich installierte und neueste Version in data/aniworld_version.json.
- Fragt im Hintergrund regelmäßig den neuesten GitHub-Tag von
  phoenixthrush/AniWorld-Downloader ab und vergleicht ihn mit der
  installierten Version.
- Aktualisiert das Paket auf Wunsch per pip im laufenden Betrieb.

Downloads rufen aniworld als Subprozess auf und nutzen die neue Version
sofort. Suche/Titelabfrage (scraper.py) importieren aniworld im Prozess und
sehen die neue Version erst nach einem Neustart von AniLoader.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import site
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .logger import log

PACKAGE = "aniworld"
GITHUB_REPO = "phoenixthrush/AniWorld-Downloader"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
_API_BASE = f"https://api.github.com/repos/{GITHUB_REPO}"

CHECK_INTERVAL_SECONDS = 6 * 3600   # alle 6 Stunden auf GitHub nachsehen
_FIRST_CHECK_DELAY_SECONDS = 30     # erster Check kurz nach dem Start
_HTTP_TIMEOUT = 15
_PIP_TIMEOUT = 600
_OUTPUT_MAX_LINES = 60
_STATE_FILE = "aniworld_version.json"

_state_lock = threading.Lock()
_update_lock = threading.Lock()
_stop_event = threading.Event()
_checker_thread: Optional[threading.Thread] = None
_update_thread: Optional[threading.Thread] = None

_update_status: Dict[str, Any] = {
    "running": False,
    "ok": None,
    "message": "",
    "output": [],
    "started_at": None,
    "finished_at": None,
}


# ──────────────────────── Versionen ────────────────────────


def _version_key(value: Optional[str]) -> Optional[tuple]:
    """Vergleichbarer Schlüssel für Versionen wie '5.8.2' oder 'v5.8.2'."""
    if not value:
        return None
    text = str(value).strip().lstrip("vV")
    try:
        from packaging.version import InvalidVersion, Version

        try:
            return (0, Version(text))
        except InvalidVersion:
            pass
    except ImportError:
        pass
    nums = re.findall(r"\d+", text)
    if not nums:
        return None
    return (1, tuple(int(n) for n in nums[:4]))


def is_newer(latest: Optional[str], installed: Optional[str]) -> bool:
    """True, wenn ``latest`` eine höhere Version als ``installed`` ist."""
    a, b = _version_key(latest), _version_key(installed)
    if a is None or b is None:
        return False
    if a[0] != b[0]:
        # Unterschiedliche Parser (z.B. ein Wert nicht PEP 440) – numerisch vergleichen
        a = (1, tuple(int(n) for n in re.findall(r"\d+", str(latest))[:4]))
        b = (1, tuple(int(n) for n in re.findall(r"\d+", str(installed))[:4]))
    return a[1] > b[1]


def get_installed_version() -> Optional[str]:
    """Aktuell installierte aniworld-Version (frisch von der Platte gelesen)."""
    try:
        from importlib.metadata import PackageNotFoundError, version

        importlib.invalidate_caches()
        return version(PACKAGE)
    except PackageNotFoundError:
        return None
    except Exception:
        return None


def _is_user_install() -> bool:
    """True, wenn aniworld im User-Site-Verzeichnis liegt (Docker: /root/.local)."""
    try:
        from importlib.metadata import distribution

        location = Path(str(distribution(PACKAGE).locate_file(""))).resolve()
        user_site = Path(site.getusersitepackages()).resolve()
        return location == user_site or user_site in location.parents
    except Exception:
        return False


def _github_get(path: str) -> Any:
    req = urllib.request.Request(
        f"{_API_BASE}{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "AniLoader-update-check",
        },
    )
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:  # noqa: S310 – feste https-URL
        return json.loads(resp.read().decode("utf-8"))


def pick_latest_tag(tags: List[str]) -> Optional[str]:
    """Höchsten Versions-Tag aus einer Liste wählen (nicht nach Datum)."""
    best, best_key = None, None
    for tag in tags:
        key = _version_key(tag)
        if key is None:
            continue
        if best_key is None or is_newer(tag, best):
            best, best_key = tag, key
    return best


def fetch_latest_tag() -> str:
    """Neuesten Versions-Tag von GitHub holen (Tags, nach Version sortiert)."""
    data = _github_get("/tags?per_page=100")
    names = [t.get("name", "") for t in data if isinstance(t, dict)]
    tag = pick_latest_tag(names)
    if not tag:
        raise RuntimeError("Keine Versions-Tags auf GitHub gefunden")
    return tag


# ──────────────────────── Gespeicherter Zustand ────────────────────────


def _state_path() -> Path:
    from .config import get_data_folder, load_config

    return Path(get_data_folder(load_config())) / _STATE_FILE


def _load_state() -> Dict[str, Any]:
    try:
        with open(_state_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    path = _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError as e:
        log(f"[ANIWORLD-UPDATE] Versionsdatei konnte nicht gespeichert werden: {e}")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def get_info() -> Dict[str, Any]:
    """Zustand für die Web-UI: installiert, neuester Tag, Update verfügbar, Update-Status."""
    with _state_lock:
        state = _load_state()
        installed = get_installed_version()
        if installed and state.get("installed") != installed:
            state["installed"] = installed
            _save_state(state)
    latest = state.get("latest_tag")
    with _update_lock:
        update = dict(_update_status, output=list(_update_status["output"]))
    return {
        "package": PACKAGE,
        "repo_url": GITHUB_URL,
        "installed": installed,
        "latest": latest,
        "update_available": bool(installed and latest and is_newer(latest, installed)),
        "checked_at": state.get("checked_at"),
        "check_error": state.get("check_error"),
        "last_update": state.get("last_update"),
        "restart_recommended": bool(state.get("restart_recommended")),
        "check_interval_hours": CHECK_INTERVAL_SECONDS // 3600,
        "update": update,
    }


def check_now() -> Dict[str, Any]:
    """GitHub sofort abfragen und Ergebnis speichern."""
    installed = get_installed_version()
    try:
        tag = fetch_latest_tag()
        error = None
    except urllib.error.HTTPError as e:
        tag, error = None, f"GitHub antwortet mit HTTP {e.code}"
    except Exception as e:  # Netzwerk, JSON, keine Tags …
        tag, error = None, str(e) or e.__class__.__name__

    with _state_lock:
        state = _load_state()
        state["installed"] = installed
        state["checked_at"] = _now()
        state["check_error"] = error
        if tag:
            previous = state.get("latest_tag")
            state["latest_tag"] = tag
            if installed and is_newer(tag, installed) and previous != tag:
                log(f"[ANIWORLD-UPDATE] Neue aniworld-Version verfügbar: {tag} (installiert: {installed})")
        _save_state(state)

    if error:
        log(f"[ANIWORLD-UPDATE] Versionsprüfung fehlgeschlagen: {error}")
    return get_info()


# ──────────────────────── Hintergrund-Prüfung ────────────────────────


def _checker_loop() -> None:
    if _stop_event.wait(_FIRST_CHECK_DELAY_SECONDS):
        return
    while not _stop_event.is_set():
        try:
            check_now()
        except Exception as e:
            log(f"[ANIWORLD-UPDATE] Fehler bei der Versionsprüfung: {e}")
        if _stop_event.wait(CHECK_INTERVAL_SECONDS):
            return


def start_checker() -> None:
    """Startet die periodische Versionsprüfung (idempotent)."""
    global _checker_thread
    if _checker_thread and _checker_thread.is_alive():
        return
    _stop_event.clear()
    _checker_thread = threading.Thread(target=_checker_loop, name="aniworld-update-check", daemon=True)
    _checker_thread.start()


def stop_checker() -> None:
    _stop_event.set()


# ──────────────────────── Aktualisieren ────────────────────────


def is_updating() -> bool:
    with _update_lock:
        return bool(_update_status["running"])


def build_pip_command(user_install: bool) -> List[str]:
    """pip-Aufruf als Liste (kein Shell) – installiert die neueste aniworld-Version von PyPI."""
    cmd = [
        sys.executable, "-m", "pip", "install",
        "--upgrade", "--no-input", "--disable-pip-version-check", "--no-cache-dir",
    ]
    if user_install:
        cmd.append("--user")
    cmd.append(PACKAGE)
    return cmd


def _append_output(line: str) -> None:
    with _update_lock:
        out = _update_status["output"]
        out.append(line)
        if len(out) > _OUTPUT_MAX_LINES:
            del out[: len(out) - _OUTPUT_MAX_LINES]


def _finish(ok: bool, message: str) -> None:
    with _update_lock:
        _update_status.update(running=False, ok=ok, message=message, finished_at=_now())


def _update_worker() -> None:
    before = get_installed_version()
    cmd = build_pip_command(_is_user_install())
    log(f"[ANIWORLD-UPDATE] Starte Update (installiert: {before or 'unbekannt'}): {' '.join(cmd[1:])}")
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        deadline = time.monotonic() + _PIP_TIMEOUT
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip()
            if line:
                _append_output(line)
            if time.monotonic() > deadline:
                proc.kill()
                break
        rc = proc.wait(timeout=30)
    except Exception as e:
        log(f"[ANIWORLD-UPDATE] pip konnte nicht gestartet werden: {e}")
        _finish(False, f"pip konnte nicht gestartet werden: {e}")
        return

    after = get_installed_version()
    with _state_lock:
        state = _load_state()
        latest = state.get("latest_tag")
        state["installed"] = after
        changed = bool(after and after != before)
        state["last_update"] = {
            "at": _now(), "from": before, "to": after, "ok": rc == 0,
        }
        if changed:
            state["restart_recommended"] = True
        _save_state(state)

    if rc != 0:
        msg = f"Update fehlgeschlagen (pip Exit-Code {rc}) – Details siehe Ausgabe."
        log(f"[ANIWORLD-UPDATE] {msg}")
        _finish(False, msg)
        return

    if changed:
        msg = f"aniworld aktualisiert: {before or '?'} → {after}."
    else:
        msg = f"aniworld ist bereits aktuell ({after or '?'})."
    if latest and after and is_newer(latest, after):
        msg += f" GitHub-Tag {latest} ist noch nicht auf PyPI verfügbar – später erneut versuchen."
    log(f"[ANIWORLD-UPDATE] {msg}")
    _finish(True, msg)


def start_update() -> tuple[bool, str]:
    """Startet das Update im Hintergrund. Gibt (gestartet, Meldung) zurück."""
    global _update_thread
    from . import downloader

    if downloader.is_running():
        return False, "Während eines Downloads kann aniworld nicht aktualisiert werden."
    with _update_lock:
        if _update_status["running"]:
            return False, "Update läuft bereits."
        _update_status.update(
            running=True, ok=None, message="Update läuft …", output=[],
            started_at=_now(), finished_at=None,
        )
    _update_thread = threading.Thread(target=_update_worker, name="aniworld-update", daemon=True)
    _update_thread.start()
    return True, "Update gestartet."


def clear_restart_hint() -> None:
    """Neustart-Hinweis entfernen (wird beim Start von AniLoader aufgerufen)."""
    with _state_lock:
        state = _load_state()
        if state.get("restart_recommended"):
            state["restart_recommended"] = False
            _save_state(state)
