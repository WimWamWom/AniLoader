"""
AniLoader – Prüfung auf neue AniLoader-Versionen.

Die installierte Version wird automatisch erkannt (``git describe --tags``):
1. Umgebungsvariable ANILOADER_VERSION (manuelle Überschreibung)
2. Datei VERSION im Programmordner – schreibt der Docker-Build
3. ``git describe`` im Programmordner (Start ohne Docker aus dem Git-Repo)

Sie wird mit dem höchsten Versions-Tag (vX.Y.Z) von github.com/WimWamWom/AniLoader
verglichen. Die Prüfung läuft alle paar Stunden im Hintergrund; das Ergebnis
liegt in data/aniloader_version.json.

AniLoader kann sich nicht selbst aktualisieren (der Code steckt im
Docker-Image) – die Web-UI zeigt nur einen Hinweis mit Update-Anleitung.
"""

from __future__ import annotations

import functools
import json
import os
import re
import subprocess  # nosec B404 – subprocess nur mit Argumentlisten, ohne Shell
import threading
import urllib.error
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from .aniworld_updater import _get_json, is_newer, pick_latest_tag
from .logger import log

GITHUB_REPO = "WimWamWom/AniLoader"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
_TAGS_URL = f"https://api.github.com/repos/{GITHUB_REPO}/tags?per_page=100"

CHECK_INTERVAL_SECONDS = 6 * 3600
_FIRST_CHECK_DELAY_SECONDS = 45
_STATE_FILE = "aniloader_version.json"

_state_lock = threading.Lock()
_stop_event = threading.Event()
_checker_thread: Optional[threading.Thread] = None


BASE_DIR = Path(__file__).resolve().parent.parent
UNKNOWN = "unbekannt"

# Ausgabe von `git describe --tags --always`: v1.0.2 | v1.0.2-3-g057ec49 | 057ec49
_DESCRIBE_RE = re.compile(
    r"^v?(?P<base>\d+(?:\.\d+){1,3})(?:-(?P<ahead>\d+)-g(?P<sha>[0-9a-f]{4,40}))?(?P<dirty>-dirty)?$"
)
_SHA_RE = re.compile(r"^(?P<sha>[0-9a-f]{4,40})(?P<dirty>-dirty)?$")


def parse_describe(raw: Optional[str]) -> Dict[str, Any]:
    """Zerlegt eine git-describe-Ausgabe in Basis-Tag, Commits danach und Commit-Hash."""
    text = (raw or "").strip()
    m = _DESCRIBE_RE.match(text)
    if m:
        ahead = int(m.group("ahead") or 0)
        base = m.group("base")
        label = f"v{base}" + (f" +{ahead} ({m.group('sha')})" if ahead else "")
        return {"raw": text, "base": base, "ahead": ahead, "sha": m.group("sha"), "label": label}
    m = _SHA_RE.match(text)
    if m:  # Repo ohne Tags – nur Commit-Hash bekannt
        return {"raw": text, "base": None, "ahead": 0, "sha": m.group("sha"), "label": m.group("sha")}
    return {"raw": text or UNKNOWN, "base": None, "ahead": 0, "sha": None, "label": text or UNKNOWN}


def _git_describe(path: Path) -> Optional[str]:
    if not (path / ".git").exists():
        return None
    try:
        out = subprocess.run(  # nosec B603 B607 – feste Argumentliste, keine Shell; Programm über PATH ist gewollt
            ["git", "-C", str(path), "describe", "--tags", "--always"],
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


@functools.lru_cache(maxsize=1)
def detect_version() -> Dict[str, Any]:
    """Erkennt die installierte AniLoader-Version (einmal pro Prozess)."""
    raw = os.environ.get("ANILOADER_VERSION", "").strip()
    source = "env"
    if not raw:
        try:
            raw = (BASE_DIR / "VERSION").read_text(encoding="utf-8").strip()
            source = "build"
        except OSError:
            raw = ""
    if not raw or raw == UNKNOWN:
        raw = _git_describe(BASE_DIR) or ""
        source = "git" if raw else "unknown"
    info = parse_describe(raw)
    info["source"] = source
    return info


def installed_version() -> Optional[str]:
    """Basis-Version (z. B. '1.0.2') oder None, wenn nicht erkennbar."""
    return detect_version()["base"]


def installed_label() -> str:
    """Anzeigetext, z. B. 'v1.0.2' oder 'v1.0.2 +3 (057ec49)'."""
    return detect_version()["label"]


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
        log(f"[ANILOADER-UPDATE] Versionsdatei konnte nicht gespeichert werden: {e}")


def fetch_latest_tag() -> str:
    data = _get_json(_TAGS_URL, accept="application/vnd.github+json")
    tag = pick_latest_tag([t.get("name", "") for t in data if isinstance(t, dict)])
    if not tag:
        raise RuntimeError("Keine Versions-Tags auf GitHub gefunden")
    return tag


def get_info() -> Dict[str, Any]:
    """Zustand für die Web-UI."""
    detected = detect_version()
    installed = detected["base"]
    with _state_lock:
        state = _load_state()
    latest = state.get("latest_tag")
    update_available = bool(latest and installed and is_newer(latest, installed))
    # Vergleich ab dem genauen Commit, wenn bekannt (Build zwischen zwei Tags)
    since = detected["sha"] if detected["ahead"] and detected["sha"] else (f"v{installed}" if installed else None)
    return {
        "installed": installed,
        "installed_label": detected["label"],
        "installed_source": detected["source"],
        "commits_ahead": detected["ahead"],
        "latest": latest,
        "update_available": update_available,
        "repo_url": GITHUB_URL,
        "release_url": f"{GITHUB_URL}/releases/tag/{latest}" if latest else f"{GITHUB_URL}/releases",
        "changes_url": f"{GITHUB_URL}/compare/{since}...{latest}" if update_available and since else None,
        "checked_at": state.get("checked_at"),
        "check_error": state.get("check_error"),
        "check_interval_hours": CHECK_INTERVAL_SECONDS // 3600,
    }


def check_now() -> Dict[str, Any]:
    """Sofort bei GitHub abfragen und Ergebnis speichern."""
    installed = installed_version()
    try:
        tag, error = fetch_latest_tag(), None
    except urllib.error.HTTPError as e:
        tag, error = None, f"GitHub antwortet mit HTTP {e.code}"
    except Exception as e:  # Netzwerk, JSON, keine Tags …
        tag, error = None, str(e) or e.__class__.__name__

    with _state_lock:
        state = _load_state()
        state["checked_at"] = datetime.now().isoformat(timespec="seconds")
        state["check_error"] = error
        if tag:
            if installed and is_newer(tag, installed) and state.get("latest_tag") != tag:
                log(f"[ANILOADER-UPDATE] Neue AniLoader-Version verfügbar: {tag} (installiert: {installed_label()})")
            state["latest_tag"] = tag
        _save_state(state)

    if error:
        log(f"[ANILOADER-UPDATE] Versionsprüfung fehlgeschlagen: {error}")
    return get_info()


def _checker_loop() -> None:
    if _stop_event.wait(_FIRST_CHECK_DELAY_SECONDS):
        return
    while not _stop_event.is_set():
        try:
            check_now()
        except Exception as e:
            log(f"[ANILOADER-UPDATE] Fehler bei der Versionsprüfung: {e}")
        if _stop_event.wait(CHECK_INTERVAL_SECONDS):
            return


def start_checker() -> None:
    """Startet die periodische Prüfung (idempotent)."""
    global _checker_thread
    if _checker_thread and _checker_thread.is_alive():
        return
    _stop_event.clear()
    _checker_thread = threading.Thread(target=_checker_loop, name="aniloader-update-check", daemon=True)
    _checker_thread.start()


def stop_checker() -> None:
    _stop_event.set()
