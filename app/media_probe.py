"""
AniLoader – Videodateien per ffprobe untersuchen.

* Quell-URL, die aniworld beim Download als Tag ``comment`` in die Datei
  schreibt (Zuordnung Datei → Folge bei abweichender Nummerierung)
* Laufzeit (Mindestlaufzeit-Prüfung, abgebrochene Downloads erkennen)
* Integritätsprüfung (Größe, Endung, Laufzeit)

Aus app/file_manager.py ausgelagert und dort re-exportiert. Ohne ffprobe
liefern alle Funktionen „unbekannt“ statt „defekt“.
"""

import shutil
import subprocess  # nosec B404 – subprocess nur mit Argumentlisten, ohne Shell
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .logger import debug, log

_SOURCE_TAG_PREFIX = "aniworld_episode_url="


def _ffprobe_binary() -> Optional[str]:
    return shutil.which("ffprobe")


@lru_cache(maxsize=4096)
def _read_source_tag(path: str, size: int, mtime_ns: int) -> Optional[str]:
    binary = _ffprobe_binary()
    if not binary:
        return None
    try:
        proc = subprocess.run(  # nosec B603 – feste Argumentliste, keine Shell
            [binary, "-v", "error", "-show_entries", "format_tags=comment",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as e:
        debug(f"[FILES] ffprobe fehlgeschlagen für {path}: {e}")
        return None
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith(_SOURCE_TAG_PREFIX):
            return line[len(_SOURCE_TAG_PREFIX):]
    return None


def read_episode_source_url(path: Path) -> Optional[str]:
    """
    Quell-URL, die aniworld beim Download in die Datei schreibt, oder None.

    None heißt: kein Tag (ältere Datei), ffprobe fehlt oder Datei unlesbar.
    Das Ergebnis wird pro (Pfad, Größe, Änderungszeit) zwischengespeichert.
    """
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return _read_source_tag(str(path), st.st_size, st.st_mtime_ns)


@lru_cache(maxsize=4096)
def _probe_duration(path: str, size: int, mtime_ns: int) -> Optional[float]:
    binary = _ffprobe_binary()
    if not binary:
        return None
    try:
        proc = subprocess.run(  # nosec B603 – feste Argumentliste, keine Shell
            [binary, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as e:
        debug(f"[FILES] ffprobe (Dauer) fehlgeschlagen für {path}: {e}")
        return None
    for line in (proc.stdout or "").splitlines():
        try:
            value = float(line.strip())
        except ValueError:
            continue
        if value > 0:
            return value
    return None


def probe_duration_seconds(path: Path) -> Optional[float]:
    """
    Laufzeit einer Videodatei in Sekunden (per ffprobe) oder None.

    None heißt: ffprobe fehlt, Datei fehlt oder ffprobe kann keine Dauer lesen
    (z.B. abgebrochener Download ohne gültigen Container).
    """
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return _probe_duration(str(path), st.st_size, st.st_mtime_ns)


def duration_problem(filepath: Path, min_duration_seconds: float) -> Optional[str]:
    """
    Prüft die Laufzeit. Gibt einen Grund zurück, wenn die Datei als defekt gilt, sonst None.

    Ohne ffprobe wird nicht geprüft (None) – lieber eine kaputte Datei behalten
    als alle Dateien für defekt halten.
    """
    if not min_duration_seconds or min_duration_seconds <= 0 or not _ffprobe_binary():
        return None
    duration = probe_duration_seconds(filepath)
    if duration is None:
        return "Laufzeit nicht lesbar (Datei vermutlich beschädigt)"
    if duration < min_duration_seconds:
        return (f"Laufzeit {duration / 60:.1f} min < Minimum "
                f"{min_duration_seconds / 60:.0f} min")
    return None


def check_file_integrity(
    filepath: Path, min_size_mb: float = 1.0, min_duration_seconds: float = 0
) -> bool:
    """
    Prüft die Integrität einer heruntergeladenen Datei.

    Checks:
        - Datei existiert
        - Dateigröße > min_size_mb
        - Keine .part/.temp Endung
        - Laufzeit >= min_duration_seconds (per ffprobe, 0 = nicht prüfen)
    """
    if not filepath.exists():
        return False
    if filepath.suffix in (".part", ".temp", ".tmp"):
        return False
    if filepath.stat().st_size < min_size_mb * 1_000_000:
        return False
    problem = duration_problem(filepath, min_duration_seconds)
    if problem:
        log(f"[CHECK] {filepath.name}: {problem}")
        return False
    return True
