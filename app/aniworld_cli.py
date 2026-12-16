"""
AniLoader – Aufruf der aniworld-CLI als Unterprozess.

Startet den Download einer Folge, sammelt und bereinigt die Ausgabe (ANSI,
Fortschrittszeilen, Konto-Token), wiederholt bei CDN-403 und räumt bei
Timeout den kompletten Prozessbaum ab (sonst bleiben Chromium-Kinder liegen).

Aus app/downloader.py ausgelagert; der Downloader ruft nur
``_run_aniworld_download`` auf.
"""

import os
import platform
import re
import signal
import subprocess  # nosec B404 – subprocess nur mit Argumentlisten, ohne Shell
import time
from typing import Any, Dict, List, Optional

from . import scraper
from .config import get_account_env, load_config
from .domains import detect_platform
from .logger import LEVEL_DEBUG, debug, get_level, log

_CDN_403_MAX_RETRIES = 2   # max. Anzahl Wiederholungen bei 403
_CDN_403_RETRY_DELAY = 15  # Sekunden Pause vor 403-Retry

# Zeit, die der aniworld-Prozessbaum nach SIGTERM zum Aufräumen bekommt,
# bevor SIGKILL folgt.
_KILL_GRACE_SECONDS = 10

# ANSI-Steuersequenzen (Farben, Cursor-Bewegung) und OSC-Sequenzen der CLI.
# Sie landen sonst wörtlich im Log und im Web-View als "[32m…[0m".
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

# Fortschrittszeilen von yt-dlp/ffmpeg ("[download]  42.3% of 350.00MiB at 2.50MiB/s").
# aniworld überschreibt sie per \r; text=True übersetzt jedes \r in ein \n, wodurch
# ohne Zusammenfassen jeder Frame eine eigene Logzeile mit Timestamp bekäme.
_PROGRESS_RE = re.compile(
    r"\d+(?:[.,]\d+)?\s?%.*(?:ETA|/s\b|of\s|iB\b)|[━#=]{5,}", re.IGNORECASE
)


def _clean_cli_lines(text: str) -> List[str]:
    """Bereitet aniworld-Ausgabe fürs Log auf.

    Entfernt ANSI-Sequenzen und fasst aufeinanderfolgende Fortschritts-Frames
    zusammen, sodass pro Fortschrittsphase nur der letzte Stand im Log steht.
    """
    lines: List[str] = []

    for raw in (text or "").split("\n"):
        line = _ANSI_RE.sub("", raw).replace("\r", "").strip()
        if not line:
            continue

        if _PROGRESS_RE.search(line) and lines and _PROGRESS_RE.search(lines[-1]):
            lines[-1] = line  # vorherigen Frame ersetzen statt anhängen
            continue

        lines.append(line)

    return lines


# Ab dieser aniworld-Version wertet die Library die *_REMEMBER_TOKEN-Variablen aus.
_ACCOUNT_TOKEN_MIN_VERSION = (5, 8, 0)
_account_version_warned = False


def _aniworld_version() -> Optional[tuple]:
    """Installierte aniworld-Version als Tupel, None wenn unbekannt."""
    try:
        from importlib.metadata import version

        nums = re.findall(r"\d+", version("aniworld"))
        return tuple(int(n) for n in nums[:3]) if nums else None
    except Exception:
        return None


def _account_token_env(episode_url: str) -> Dict[str, str]:
    """Token der passenden Seite als Umgebungsvariable (leer = nichts setzen).

    Es wird nur der Token der Seite übergeben, zu der die Episode gehört.
    """
    global _account_version_warned
    try:
        env = get_account_env(load_config(), detect_platform(episode_url))
    except Exception as e:
        debug(f"[ACCOUNT] Token konnte nicht gelesen werden: {type(e).__name__}")
        return {}
    if env and not _account_version_warned:
        _account_version_warned = True
        installed = _aniworld_version()
        if installed is not None and installed < _ACCOUNT_TOKEN_MIN_VERSION:
            log(
                "[WARN] Konto-Token gesetzt, aber aniworld "
                f"{'.'.join(map(str, installed))} ist installiert – Token werden erst ab "
                "v5.8.0 genutzt. aniworld aktualisieren bzw. Docker-Image neu bauen."
            )
    return env


def _redact(line: str, secrets: List[str]) -> str:
    """Ersetzt Token-Werte in CLI-Ausgaben, falls die Library sie je ausgibt."""
    for secret in secrets:
        if secret:
            line = line.replace(secret, "***")
    return line


def _parse_season_episode_from_url(episode_url: str) -> Optional[tuple[int, int]]:
    """Extrahiert (season, episode) aus einer Episoden-/Film-URL."""
    m = re.search(r"/staffel-(\d+)/episode-(\d+)", episode_url)
    if m:
        return int(m.group(1)), int(m.group(2))

    m = re.search(r"/filme/film-(\d+)", episode_url)
    if m:
        return 0, int(m.group(1))

    return None


def _normalize_aniworld_cli_url(url: str) -> str:
    """Passt URLs an das Format an, das die installierte aniworld-CLI akzeptiert."""
    if scraper.is_sto(url):
        return url.replace("/serie/stream/", "/serie/", 1)
    if scraper.is_aniworld(url):
        # Alte /anime/stream/- und /filme/film-N-URLs → aktuelle Form
        # (/filme/film-N liefert seit dem Redesign 404).
        return scraper.normalize_episode_url(url)
    return url


# ──────────────────────── Subprocess Download ────────────────────────


class ResourceExhaustedError(RuntimeError):
    """Der Container kann keine neuen Threads/Prozesse mehr starten.

    Wird nach oben durchgereicht, damit der Lauf abbricht statt jede weitere
    Episode fälschlich als 'nicht verfügbar' in die DB zu schreiben.
    """


def _is_resource_exhaustion(stderr_text: str) -> bool:
    """Erkennt, ob aniworld am Prozess-/Thread-Limit des Systems gescheitert ist.

    Bewusst eng gefasst: 'Resource temporarily unavailable' (EAGAIN) tritt auch bei
    normalen Netzwerkfehlern auf und zählt daher nur zusammen mit einem Hinweis auf
    Thread-/Prozesserzeugung.
    """
    if "can't start new thread" in stderr_text:
        return True
    if "Cannot allocate memory" in stderr_text and "fork" in stderr_text:
        return True

    eagain = "Resource temporarily unavailable" in stderr_text or "Errno 11" in stderr_text
    spawn_context = any(
        marker in stderr_text
        for marker in ("threading.py", "_start_new_thread", "fork", "subprocess.py")
    )
    return eagain and spawn_context


def _kill_process_tree(proc: subprocess.Popen, is_windows: bool) -> None:
    """Beendet den kompletten Prozessbaum von proc (aniworld → patchright → Chromium).

    Ohne dies überleben Chromium-Kindprozesse einen Timeout und belegen dauerhaft
    PIDs und Threads, bis der Container keine neuen Threads mehr starten kann.
    """
    if proc.poll() is not None:
        return

    if is_windows:
        try:
            subprocess.run(  # nosec B603 B607 – feste Argumentliste, keine Shell; Programm über PATH ist gewollt
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=30,
            )
        except Exception as e:
            log(f"[WARN] taskkill fehlgeschlagen: {e}")
            proc.kill()
        return

    # POSIX: der Prozess läuft dank start_new_session=True in eigener Prozessgruppe,
    # daher erwischt killpg auch alle Enkel (Chromium & Co.).
    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, OSError):
        return

    for sig, label in ((signal.SIGTERM, "SIGTERM"), (signal.SIGKILL, "SIGKILL")):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return
        except OSError as e:
            log(f"[WARN] {label} an Prozessgruppe {pgid} fehlgeschlagen: {e}")
            return

        try:
            proc.wait(timeout=_KILL_GRACE_SECONDS)
            # Prozessgruppe kann noch verwaiste Enkel enthalten – SIGKILL folgt trotzdem,
            # falls wir gerade erst SIGTERM geschickt haben.
            if sig == signal.SIGKILL:
                return
        except subprocess.TimeoutExpired:
            log(f"[WARN] Prozessgruppe {pgid} reagiert nicht auf {label} – eskaliere")

    # Finaler Sweep: Enkel, die die Gruppe verlassen haben bzw. SIGTERM überlebt haben.
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def _run_process_group(
    cmd: Any, timeout: int, env: Dict[str, str], is_windows: bool
) -> tuple:
    """Startet cmd in eigener Prozessgruppe und räumt bei Timeout den ganzen Baum ab.

    Ersetzt subprocess.run(timeout=...), das bei Timeout nur den direkten Kindprozess
    killt und dessen Chromium-Enkel als Waisen zurücklässt.

    Returns:
        (stdout, stderr, returncode)
    """
    popen_kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }

    if is_windows:
        popen_kwargs["shell"] = True
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        # Eigene Session/Prozessgruppe, damit killpg den gesamten Baum trifft.
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)  # nosec B603 – feste Argumentliste, keine Shell

    try:
        stdout_text, stderr_text = proc.communicate(timeout=timeout)
        return stdout_text, stderr_text, proc.returncode
    except subprocess.TimeoutExpired:
        log("[CLEANUP] Timeout – beende aniworld-Prozessbaum inkl. Chromium …")
        _kill_process_tree(proc, is_windows)
        try:
            proc.communicate(timeout=30)
        except Exception:  # nosec B110 – Fehler hier bewusst ignoriert (best effort)
            pass
        raise
    except BaseException:
        # Auch bei KeyboardInterrupt/Stop darf kein Chromium zurückbleiben.
        _kill_process_tree(proc, is_windows)
        try:
            proc.communicate(timeout=30)
        except Exception:  # nosec B110 – Fehler hier bewusst ignoriert (best effort)
            pass
        raise


def _run_aniworld_download(
    episode_url: str, language: str, output_path: str, timeout: int = 900
) -> bool:
    """
    Führt den aniworld CLI Download als subprocess aus.

    Returns:
        True bei Erfolg, False bei Fehler
    """
    is_windows = platform.system() == "Windows"

    # TERM=xterm nötig damit curses/ncurses in aniworld sich initialisieren kann,
    # auch wenn kein echtes Terminal vorhanden ist (z.B. Docker ohne TTY).
    # DISPLAY=:99 explizit setzen als Fallback, falls der Prozess die Variable
    # nicht aus dem entrypoint geerbt hat (z.B. nach Xvfb-Neustart durch Watchdog).
    subprocess_env = os.environ.copy()
    subprocess_env.setdefault("TERM", "xterm")
    if platform.system() != "Windows":
        subprocess_env.setdefault("DISPLAY", ":99")
    cli_url = _normalize_aniworld_cli_url(episode_url)

    # Konto-Token (remember_token) aus den Einstellungen. Ist keiner gesetzt,
    # bleibt ein Wert aus der Umgebung (Docker env_file) unangetastet.
    account_env = _account_token_env(cli_url)
    subprocess_env.update(account_env)
    secrets = list(account_env.values())
    if account_env:
        debug("[ACCOUNT] Konto-Token wird verwendet (" + ", ".join(sorted(account_env)) + ")")

    # Im Debug-Level auch die Debug-Ausgabe der aniworld-Library anfordern
    # (Provider-Wahl, Retries, Dateipfade). Ein Wert aus der Umgebung gewinnt.
    if get_level() <= LEVEL_DEBUG:
        subprocess_env.setdefault("ANIWORLD_DEBUG_MODE", "1")

    # Nummerierung pro Staffel ab 1 (S02E001 statt der absoluten S02E033).
    # Ab aniworld v5.8 nötig; ältere Versionen ignorieren die Variable und
    # zählen ohnehin so. AniLoader benennt die Datei danach selbst.
    subprocess_env["ANIWORLD_SEASON_EPISODE_NUMBERS"] = "1"

    if cli_url != episode_url:
        log(f"[CMD] Normalisiere URL für aniworld CLI: {episode_url} -> {cli_url}")

    cmd: Any
    log_cmd = f'aniworld --language "{language}" -a Download -o "{output_path}" {cli_url}'

    if is_windows:
        # chcp 65001 schaltet die Codepage der cmd.exe auf UTF-8, damit Umlaute in
        # Titeln und Pfaden nicht verstümmelt zurückkommen; >nul unterdrückt die
        # Meldung "Aktive Codepage: 65001". Der Prefix bleibt aus dem Log heraus.
        cmd = f"chcp 65001 >nul & {log_cmd}"
    else:
        # Kein shell=True auf POSIX: die Shell wäre ein zusätzlicher Prozess zwischen
        # uns und aniworld und würde das Aufräumen des Prozessbaums erschweren.
        cmd = ["aniworld", "--language", language, "-a", "Download", "-o", output_path, cli_url]

    log(f"[CMD] {log_cmd}")

    for attempt in range(1 + _CDN_403_MAX_RETRIES):
        if attempt > 0:
            log(f"[RETRY] HTTP 403 erkannt – warte {_CDN_403_RETRY_DELAY}s vor Versuch {attempt + 1} …")
            time.sleep(_CDN_403_RETRY_DELAY)

        started = time.monotonic()
        try:
            stdout_text, stderr_text, returncode = _run_process_group(
                cmd, timeout=timeout, env=subprocess_env, is_windows=is_windows
            )
        except subprocess.TimeoutExpired:
            log(f"[ERROR] Timeout ({timeout}s) für {episode_url}")
            return False
        except Exception as e:
            log(f"[ERROR] Subprocess-Fehler: {e}")
            return False

        duration = time.monotonic() - started
        debug(f"[ANIWORLD] Exit-Code {returncode} nach {duration:.0f}s")

        # Log Output
        for line in _clean_cli_lines(stdout_text):
            log(f"[ANIWORLD] {_redact(line, secrets)}")

        stderr_text = stderr_text or ""

        if returncode == 0:
            # aniworld schreibt sein Logging (Warnungen, Provider-Fallbacks,
            # Debug-Zeilen) auf stderr – auch bei Erfolg. Früher wurde das hier
            # verworfen; dann fehlte genau die Info, warum keine Datei entstand.
            for line in _clean_cli_lines(stderr_text):
                log(f"[ANIWORLD] {_redact(line, secrets)}")
            # Kurz warten bis Dateisystem aufholt
            time.sleep(3)
            return True

        # Fehlerausgabe prüfen
        log(f"[ANIWORLD-ERR] Exit-Code {returncode} nach {duration:.0f}s")
        for line in _clean_cli_lines(stderr_text):
            log(f"[ANIWORLD-ERR] {_redact(line, secrets)}")

        if _is_resource_exhaustion(stderr_text):
            log(
                "[FATAL] Container hat keine Threads/PIDs mehr frei – "
                "aniworld konnte nicht einmal starten. Weitere Downloads würden "
                "ebenfalls scheitern und Episoden fälschlich als 'nicht verfügbar' markieren."
            )
            raise ResourceExhaustedError(
                "Prozess-/Thread-Limit des Containers erreicht"
            )

        # Bei HTTP 403 (CDN-Token abgelaufen) → Retry
        if "HTTP error 403" in stderr_text or "403 Forbidden" in stderr_text:
            if attempt < _CDN_403_MAX_RETRIES:
                continue

        return False

    return False
