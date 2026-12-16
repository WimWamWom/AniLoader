"""
AniLoader – Update-Prüfung und Aktualisierung der aniworld-Bibliothek.

- Merkt sich installierte und neueste Version in data/aniworld_version.json.
- Fragt im Hintergrund regelmäßig den neuesten GitHub-Tag von
  phoenixthrush/AniWorld-Downloader ab und vergleicht ihn mit der
  installierten Version.
- Holt die installierbaren Versionen von PyPI (Auswahl in der Web-UI).
- Aktualisiert das Paket per pip im laufenden Betrieb – manuell per Knopf
  oder automatisch (config ``aniworld_update.mode = auto``), auf "latest"
  oder eine fest gewählte Version (``aniworld_update.version``).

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
import subprocess  # nosec B404 – subprocess nur mit Argumentlisten, ohne Shell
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
_PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"

CHECK_INTERVAL_SECONDS = 6 * 3600   # alle 6 Stunden auf GitHub nachsehen
_FIRST_CHECK_DELAY_SECONDS = 30     # erster Check kurz nach dem Start
_TICK_SECONDS = 300                 # so oft wird ein anstehendes Auto-Update erneut versucht
_PYPI_MAX_VERSIONS = 30             # so viele Versionen stehen in der Auswahl
_HTTP_TIMEOUT = 15
_PIP_TIMEOUT = 600
_OUTPUT_MAX_LINES = 60
_STATE_FILE = "aniworld_version.json"

_state_lock = threading.Lock()
_update_lock = threading.Lock()
_stop_event = threading.Event()
_checker_thread: Optional[threading.Thread] = None
_update_thread: Optional[threading.Thread] = None
_last_check_monotonic: Optional[float] = None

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
    """True, wenn aniworld im User-Site-Verzeichnis liegt (Docker: /opt/python, PYTHONUSERBASE)."""
    try:
        from importlib.metadata import distribution

        location = Path(str(distribution(PACKAGE).locate_file(""))).resolve()
        user_site = Path(site.getusersitepackages()).resolve()
        return location == user_site or user_site in location.parents
    except Exception:
        return False


def _get_json(url: str, accept: str = "application/json") -> Any:
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "AniLoader-update-check"})
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:  # nosec B310 – nur http(s), Schema geprüft
        return json.loads(resp.read().decode("utf-8"))


def _github_get(path: str) -> Any:
    return _get_json(f"{_API_BASE}{path}", accept="application/vnd.github+json")


def _is_prerelease(value: str) -> bool:
    try:
        from packaging.version import InvalidVersion, Version

        try:
            return Version(value).is_prerelease
        except InvalidVersion:
            return True
    except ImportError:
        return not re.fullmatch(r"\d+(\.\d+)*", value)


def sort_versions(versions: List[str]) -> List[str]:
    """Versionen absteigend sortieren (neueste zuerst), Unparsbares ans Ende."""
    import functools

    def cmp(a: str, b: str) -> int:
        if is_newer(a, b):
            return -1
        if is_newer(b, a):
            return 1
        return 0

    return sorted(versions, key=functools.cmp_to_key(cmp))


def parse_pypi_versions(data: Dict[str, Any], limit: int = _PYPI_MAX_VERSIONS) -> List[str]:
    """Installierbare, stabile Versionen aus der PyPI-JSON-Antwort, neueste zuerst."""
    releases = (data or {}).get("releases") or {}
    usable = []
    for ver, files in releases.items():
        if not files or all(f.get("yanked") for f in files if isinstance(f, dict)):
            continue
        if _is_prerelease(ver) or _version_key(ver) is None:
            continue
        usable.append(ver)
    return sort_versions(usable)[:limit]


def fetch_pypi_versions() -> List[str]:
    """Auf PyPI verfügbare aniworld-Versionen (das installiert pip)."""
    versions = parse_pypi_versions(_get_json(_PYPI_URL))
    if not versions:
        raise RuntimeError("Keine Versionen auf PyPI gefunden")
    return versions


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


def _settings() -> Dict[str, str]:
    from .config import get_aniworld_update_settings

    return get_aniworld_update_settings()


def newest_known(state: Dict[str, Any]) -> Optional[str]:
    """Neueste bekannte Version aus GitHub-Tag und PyPI-Liste."""
    candidates = [state.get("latest_tag")] + (state.get("pypi_versions") or [])[:1]
    best = None
    for cand in candidates:
        if cand and (best is None or is_newer(cand, best)):
            best = cand
    return best


def resolve_target(version_setting: str, state: Dict[str, Any]) -> Optional[str]:
    """Konkrete Version, die installiert werden soll. None = 'pip --upgrade' ohne feste Version."""
    if version_setting and version_setting != "latest":
        return version_setting.lstrip("vV")
    pypi = state.get("pypi_versions") or []
    return pypi[0] if pypi else None


def _same_version(a: Optional[str], b: Optional[str]) -> bool:
    return bool(a and b) and not is_newer(a, b) and not is_newer(b, a)


def needs_install(settings: Dict[str, str], state: Dict[str, Any], installed: Optional[str]) -> bool:
    """True, wenn die eingestellte Version nicht der installierten entspricht."""
    target = resolve_target(settings["version"], state)
    if settings["version"] == "latest":
        if target:
            return is_newer(target, installed) if installed else True
        latest = newest_known(state)
        return bool(latest and installed and is_newer(latest, installed))
    return not _same_version(target, installed)


def get_info() -> Dict[str, Any]:
    """Zustand für die Web-UI: Versionen, Einstellungen, Hinweis, Update-Status."""
    with _state_lock:
        state = _load_state()
        installed = get_installed_version()
        if installed and state.get("installed") != installed:
            state["installed"] = installed
            _save_state(state)
    settings = _settings()
    latest = newest_known(state)
    pypi = state.get("pypi_versions") or []
    target = resolve_target(settings["version"], state)
    update_available = bool(installed and latest and is_newer(latest, installed))
    with _update_lock:
        update = dict(_update_status, output=list(_update_status["output"]))
    last = state.get("last_update") or {}
    auto_failed = settings["mode"] == "auto" and last.get("source") == "auto" and last.get("ok") is False

    # Hinweis auf der Startseite: im manuellen Modus bei neuer Version,
    # im Automatik-Modus nur, wenn das automatische Update fehlgeschlagen ist.
    show_hint = not update["running"] and (
        (settings["mode"] == "manual" and update_available) or auto_failed
    )
    latest_installable = bool(latest and pypi and not is_newer(latest, pypi[0]))
    return {
        "package": PACKAGE,
        "repo_url": GITHUB_URL,
        "installed": installed,
        "latest": latest,
        "latest_tag": state.get("latest_tag"),
        "latest_installable": latest_installable,
        "versions": pypi,
        "mode": settings["mode"],
        "version": settings["version"],
        "target": target,
        "needs_install": needs_install(settings, state, installed),
        "update_available": update_available,
        "show_hint": show_hint,
        "auto_failed": auto_failed,
        "checked_at": state.get("checked_at"),
        "check_error": state.get("check_error"),
        "last_update": state.get("last_update"),
        "restart_recommended": bool(state.get("restart_recommended")),
        "check_interval_hours": CHECK_INTERVAL_SECONDS // 3600,
        "update": update,
    }


def check_now(auto: bool = True) -> Dict[str, Any]:
    """GitHub-Tags und PyPI sofort abfragen, Ergebnis speichern, ggf. Auto-Update starten."""
    global _last_check_monotonic
    _last_check_monotonic = time.monotonic()
    installed = get_installed_version()
    errors = []
    tag = versions = None
    try:
        tag = fetch_latest_tag()
    except urllib.error.HTTPError as e:
        errors.append(f"GitHub antwortet mit HTTP {e.code}")
    except Exception as e:  # Netzwerk, JSON, keine Tags …
        errors.append(f"GitHub: {e or e.__class__.__name__}")
    try:
        versions = fetch_pypi_versions()
    except urllib.error.HTTPError as e:
        errors.append(f"PyPI antwortet mit HTTP {e.code}")
    except Exception as e:
        errors.append(f"PyPI: {e or e.__class__.__name__}")
    error = "; ".join(errors) or None

    with _state_lock:
        state = _load_state()
        previous = newest_known(state)
        state["installed"] = installed
        state["checked_at"] = _now()
        state["check_error"] = error
        if tag:
            state["latest_tag"] = tag
        if versions:
            state["pypi_versions"] = versions
        latest = newest_known(state)
        if latest and installed and is_newer(latest, installed) and previous != latest:
            log(f"[ANIWORLD-UPDATE] Neue aniworld-Version verfügbar: {latest} (installiert: {installed})")
        _save_state(state)

    if error:
        log(f"[ANIWORLD-UPDATE] Versionsprüfung unvollständig: {error}")
    if auto:
        maybe_auto_update()
    return get_info()


def maybe_auto_update() -> bool:
    """Startet im Automatik-Modus ein Update, wenn die eingestellte Version fehlt."""
    settings = _settings()
    if settings["mode"] != "auto" or is_updating():
        return False
    from . import downloader

    if downloader.is_running():
        return False  # nächster Versuch beim nächsten Tick
    state = _load_state()
    installed = get_installed_version()
    if not needs_install(settings, state, installed):
        return False
    target = resolve_target(settings["version"], state)
    # Fehlgeschlagenes Auto-Update nicht in Dauerschleife wiederholen:
    # dasselbe Ziel erst nach dem nächsten regulären Prüfintervall erneut.
    last = state.get("last_update") or {}
    if last.get("source") == "auto" and last.get("ok") is False and last.get("target") == target:
        try:
            failed_at = datetime.fromisoformat(last.get("at", ""))
            if (datetime.now() - failed_at).total_seconds() < CHECK_INTERVAL_SECONDS:
                return False
        except ValueError:
            pass
    log(f"[ANIWORLD-UPDATE] Automatisches Update: {installed or '?'} → {target or 'neueste Version'}")
    ok, _ = start_update(settings["version"], source="auto")
    return ok


# ──────────────────────── Hintergrund-Prüfung ────────────────────────


def _checker_loop() -> None:
    if _stop_event.wait(_FIRST_CHECK_DELAY_SECONDS):
        return
    while not _stop_event.is_set():
        try:
            due = _last_check_monotonic is None or (
                time.monotonic() - _last_check_monotonic >= CHECK_INTERVAL_SECONDS
            )
            if due:
                check_now()
            else:
                maybe_auto_update()
        except Exception as e:
            log(f"[ANIWORLD-UPDATE] Fehler bei der Versionsprüfung: {e}")
        if _stop_event.wait(_TICK_SECONDS):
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


def settings_changed() -> None:
    """Nach dem Speichern der Einstellungen: Automatik sofort anwenden (im Hintergrund)."""
    if _settings()["mode"] != "auto":
        return

    def run() -> None:
        try:
            if not _load_state().get("pypi_versions"):
                check_now()
            else:
                maybe_auto_update()
        except Exception as e:
            log(f"[ANIWORLD-UPDATE] Fehler beim Anwenden der Einstellungen: {e}")

    threading.Thread(target=run, name="aniworld-update-settings", daemon=True).start()


# ──────────────────────── Aktualisieren ────────────────────────


def is_updating() -> bool:
    with _update_lock:
        return bool(_update_status["running"])


def build_pip_command(user_install: bool, version: Optional[str] = None) -> List[str]:
    """pip-Aufruf als Liste (kein Shell). Mit ``version`` exakt diese Version (auch Downgrade)."""
    cmd = [
        sys.executable, "-m", "pip", "install",
        "--upgrade", "--no-input", "--disable-pip-version-check", "--no-cache-dir",
    ]
    if user_install:
        cmd.append("--user")
    cmd.append(f"{PACKAGE}=={version}" if version else PACKAGE)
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


def _update_worker(target: Optional[str] = None, source: str = "manual", pinned: bool = False) -> None:
    before = get_installed_version()
    cmd = build_pip_command(_is_user_install(), target)
    log(f"[ANIWORLD-UPDATE] Starte Update (installiert: {before or 'unbekannt'}): {' '.join(cmd[1:])}")
    rc = -1
    try:
        proc = subprocess.Popen(  # nosec B603 – feste Argumentliste, keine Shell
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        deadline = time.monotonic() + _PIP_TIMEOUT
        if proc.stdout is None:  # mit stdout=PIPE nie None – nur für den Typ-Checker
            raise RuntimeError("pip-Prozess ohne stdout gestartet")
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
        msg = f"pip konnte nicht gestartet werden: {e}"
        _record_update(before, before, False, target, source)
        _finish(False, msg)
        return

    after = get_installed_version()
    changed = bool(after and after != before)
    _record_update(before, after, rc == 0, target, source)

    if rc != 0:
        msg = f"Update fehlgeschlagen (pip Exit-Code {rc}) – Details siehe Ausgabe."
        log(f"[ANIWORLD-UPDATE] {msg}")
        _finish(False, msg)
        return

    if changed:
        msg = f"aniworld {'aktualisiert' if is_newer(after, before) else 'gewechselt'}: {before or '?'} → {after}."
    else:
        msg = f"aniworld {after or '?'} ist bereits installiert."
    latest_tag = _load_state().get("latest_tag")
    if not pinned and latest_tag and after and is_newer(latest_tag, after):
        msg += f" GitHub-Tag {latest_tag} ist noch nicht auf PyPI verfügbar – später erneut versuchen."
    log(f"[ANIWORLD-UPDATE] {msg}")
    _finish(True, msg)


def _record_update(before, after, ok: bool, target: Optional[str], source: str) -> None:
    with _state_lock:
        state = _load_state()
        state["installed"] = after
        state["last_update"] = {
            "at": _now(), "from": before, "to": after, "ok": ok,
            "target": target, "source": source,
        }
        if ok and after and after != before:
            state["restart_recommended"] = True
        _save_state(state)


def start_update(version: Optional[str] = None, source: str = "manual") -> tuple[bool, str]:
    """Startet das Update im Hintergrund.

    ``version``: "latest"/None (neueste Version) oder eine feste Versionsnummer.
    Gibt (gestartet, Meldung) zurück.
    """
    global _update_thread
    from . import downloader
    from .config import is_valid_aniworld_version_setting

    version = version or "latest"
    if not is_valid_aniworld_version_setting(version):
        return False, "Ungültige Version."
    if downloader.is_running():
        return False, "Während eines Downloads kann aniworld nicht aktualisiert werden."
    target = resolve_target(version, _load_state())
    with _update_lock:
        if _update_status["running"]:
            return False, "Update läuft bereits."
        _update_status.update(
            running=True, ok=None, message=f"Installiere aniworld {target or '(neueste)'} …",
            output=[], started_at=_now(), finished_at=None,
        )
    _update_thread = threading.Thread(
        target=_update_worker, args=(target, source, version != "latest"), name="aniworld-update", daemon=True,
    )
    _update_thread.start()
    return True, "Update gestartet."


def clear_restart_hint() -> None:
    """Neustart-Hinweis entfernen (wird beim Start von AniLoader aufgerufen)."""
    with _state_lock:
        state = _load_state()
        if state.get("restart_recommended"):
            state["restart_recommended"] = False
            _save_state(state)
