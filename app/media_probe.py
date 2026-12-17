"""
AniLoader – Videodateien per ffprobe untersuchen.

* Quell-URL, die aniworld beim Download als Tag ``comment`` in die Datei
  schreibt (Zuordnung Datei → Folge bei abweichender Nummerierung). Jellyfin
  zeigt ``comment`` als Beschreibung an – deshalb verschiebt AniLoader die URL
  nach dem Download in den eigenen Tag ``ANILOADER_SOURCE_URL``
  (``move_source_url_out_of_comment``).
* Laufzeit (Mindestlaufzeit-Prüfung, abgebrochene Downloads erkennen)
* Integritätsprüfung (Größe, Endung, Laufzeit)

Aus app/file_manager.py ausgelagert und dort re-exportiert. Ohne ffprobe
liefern alle Funktionen „unbekannt“ statt „defekt“.
"""

import json
import os
import shutil
import subprocess  # nosec B404 – subprocess nur mit Argumentlisten, ohne Shell
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional

from .logger import debug, log

_SOURCE_TAG_PREFIX = "aniworld_episode_url="
# Eigener Tag für die Quell-URL. Jellyfin/Kodi/Plex werten nur bekannte Tags
# (comment, description, synopsis, …) als Beschreibung aus, diesen nicht.
SOURCE_URL_TAG = "ANILOADER_SOURCE_URL"
# ffmpeg-Muxer pro Endung (die Zwischendatei endet auf .tmp, damit weder
# AniLoader noch Jellyfin sie während des Umschreibens als Folge ansehen).
_MUXER_BY_SUFFIX = {".mkv": "matroska", ".mp4": "mp4"}


def _ffprobe_binary() -> Optional[str]:
    return shutil.which("ffprobe")


def _ffmpeg_binary() -> Optional[str]:
    return shutil.which("ffmpeg")


def _read_format_tags(path: str) -> Optional[Dict[str, str]]:
    """Globale Tags der Datei (Schlüssel klein geschrieben) oder None."""
    binary = _ffprobe_binary()
    if not binary:
        return None
    try:
        proc = subprocess.run(  # nosec B603 – feste Argumentliste, keine Shell
            [binary, "-v", "error", "-show_entries", "format_tags",
             "-of", "json", path],
            capture_output=True, text=True, timeout=30,
        )
        data = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        debug(f"[FILES] ffprobe fehlgeschlagen für {path}: {e}")
        return None
    tags = (data.get("format") or {}).get("tags") or {}
    return {str(k).lower(): v for k, v in tags.items() if isinstance(v, str)}


def _source_from_tags(tags: Dict[str, str]) -> Optional[str]:
    """Quell-URL aus AniLoaders eigenem Tag oder aus aniworlds comment-Tag."""
    own = (tags.get(SOURCE_URL_TAG.lower()) or "").strip()
    if own:
        return own
    comment = (tags.get("comment") or "").strip()
    if comment.startswith(_SOURCE_TAG_PREFIX):
        return comment[len(_SOURCE_TAG_PREFIX):]
    return None


@lru_cache(maxsize=4096)
def _read_source_tag(path: str, size: int, mtime_ns: int) -> Optional[str]:
    tags = _read_format_tags(path)
    return _source_from_tags(tags) if tags else None


def read_episode_source_url(path: Path) -> Optional[str]:
    """
    Quell-URL der Folge aus den Datei-Tags, oder None.

    Gelesen wird AniLoaders Tag ``ANILOADER_SOURCE_URL`` und – für Dateien, die
    noch nicht bereinigt sind – aniworlds ``comment=aniworld_episode_url=…``.
    None heißt: kein Tag (ältere Datei), ffprobe fehlt oder Datei unlesbar.
    Das Ergebnis wird pro (Pfad, Größe, Änderungszeit) zwischengespeichert.
    """
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return _read_source_tag(str(path), st.st_size, st.st_mtime_ns)


def move_source_url_out_of_comment(path: Path, timeout: int = 900) -> bool:
    """
    Entfernt aniworlds Quell-URL aus dem Tag ``comment`` (den Jellyfin als
    Beschreibung der Folge anzeigt) und legt sie in ``ANILOADER_SOURCE_URL`` ab.

    Die Datei wird verlustfrei neu gemuxt (``-c copy``, alle Spuren, Anhänge und
    übrigen Tags bleiben) und erst nach Erfolg ersetzt; Änderungszeit und
    Dateirechte bleiben erhalten. Gibt True zurück, wenn die Datei geändert
    wurde. Fehler werden nur geloggt – die Datei bleibt dann unverändert.
    """
    path = Path(path)
    muxer = _MUXER_BY_SUFFIX.get(path.suffix.lower())
    ffmpeg_bin = _ffmpeg_binary()
    if not muxer or not ffmpeg_bin:
        return False
    tags = _read_format_tags(str(path))
    comment = (tags or {}).get("comment") or ""
    if not comment.strip().startswith(_SOURCE_TAG_PREFIX):
        return False
    source = _source_from_tags(tags or {}) or ""

    tmp = path.with_name(f".{path.stem}.metaclean.tmp")
    cmd = [ffmpeg_bin, "-nostdin", "-v", "error", "-y", "-i", str(path),
           "-map", "0", "-c", "copy", "-map_metadata", "0",
           "-metadata", "comment=", "-metadata", f"{SOURCE_URL_TAG}={source}"]
    if muxer == "mp4":
        cmd += ["-movflags", "+use_metadata_tags"]
    cmd += ["-f", muxer, str(tmp)]
    try:
        st = path.stat()
        proc = subprocess.run(  # nosec B603 – feste Argumentliste, keine Shell
            cmd, capture_output=True, text=True, timeout=timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "").strip()[-300:] or f"Exit-Code {proc.returncode}")
        # Plausibilität: ein Remux ohne Neukodierung ist praktisch gleich groß.
        if not tmp.is_file() or tmp.stat().st_size < st.st_size * 0.9:
            raise RuntimeError("neue Datei fehlt oder ist deutlich kleiner")
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    except (OSError, subprocess.SubprocessError, RuntimeError) as e:
        log(f"[META] {path.name}: Quell-URL konnte nicht aus der Beschreibung entfernt werden: {e}")
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    debug(f"[META] {path.name}: Quell-URL aus comment entfernt (→ {SOURCE_URL_TAG})")
    return True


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
