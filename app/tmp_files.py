"""
AniLoader – TMP-Arbeitsordner der aniworld-CLI.

Jede Folge wird erst in einen versteckten TMP-Ordner unter dem Download-Pfad
geladen und von dort mit AniLoaders Dateinamen in die Bibliothek verschoben.

Aus app/file_manager.py ausgelagert und dort re-exportiert.
"""

import shutil
from pathlib import Path
from typing import List, Optional

from .file_manager import _set_hidden_on_windows, build_episode_filename
from .logger import log


def get_tmp_path(base_download_path) -> Path:
    """
    Gibt das TMP-Verzeichnis für Staged-Downloads zurück.

    Downloads landen zuerst hier, bevor sie in den finalen Pfad verschoben werden.
    Das verhindert, dass die Dateisuche von dynamischen Serienordnernamen abhängt.

    Returns:
        <base_download_path>/.tmp/
    """
    return Path(base_download_path) / ".tmp"


_VIDEO_EXTS = (".mkv", ".mp4")
# Zwischendateien der aniworld-CLI (ffmpeg-Teilstreams, Remux-Zwischenschritte).
_TMP_WORK_MARKERS = (".temp_", ".new.", ".convert.", ".hlswork", ".part")


def list_tmp_files(tmp_path: Path, limit: int = 30) -> List[tuple]:
    """Listet alle Dateien im TMP (rekursiv) als (relativer Pfad, Größe in Bytes).

    Dient der Fehlersuche, wenn nach einem Download keine passende Datei
    gefunden wurde – so steht im Log, was aniworld tatsächlich abgelegt hat.
    """
    base = Path(tmp_path)
    if not base.exists():
        return []
    entries: List[tuple] = []
    for f in sorted(base.rglob("*")):
        if not f.is_file():
            continue
        try:
            size = f.stat().st_size
        except OSError:
            size = -1
        entries.append((f.relative_to(base).as_posix(), size))
        if len(entries) >= limit:
            break
    return entries


def find_single_tmp_video(tmp_path: Path, min_size: int = 1_000_000) -> Optional[Path]:
    """Gibt die einzige fertige Videodatei im TMP zurück, sonst None.

    Das TMP wird vor jedem Download geleert und enthält danach genau eine
    Episode in genau einer Sprache. Liegt dort genau eine fertige Videodatei,
    ist sie die gesuchte – auch wenn aniworld sie anders nummeriert hat als
    AniLoader (z. B. Staffel-Index S23E001 statt absoluter Nummer S23E1156).
    Bei mehreren Kandidaten wird bewusst nichts geraten.
    """
    base = Path(tmp_path)
    if not base.exists():
        return None
    candidates = []
    for f in base.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in _VIDEO_EXTS:
            continue
        if any(marker in f.name for marker in _TMP_WORK_MARKERS):
            continue
        try:
            if f.stat().st_size > min_size:
                candidates.append(f)
        except OSError:
            continue
    return candidates[0] if len(candidates) == 1 else None


def clear_tmp(tmp_path: Path) -> None:
    """
    Leert das TMP-Verzeichnis vor einem neuen Download.

    Löscht alle Inhalte (Dateien und Unterordner), erstellt den Ordner neu.
    Fehler werden geloggt aber nicht weitergegeben, damit der Download fortgesetzt
    werden kann.
    """
    if tmp_path.exists():
        for item in tmp_path.iterdir():
            try:
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
            except Exception as e:
                log(f"[WARN] TMP-Cleanup fehlgeschlagen für {item.name}: {e}")
    try:
        tmp_path.mkdir(parents=True, exist_ok=True)
        _set_hidden_on_windows(tmp_path)
    except Exception as e:
        log(f"[WARN] TMP-Verzeichnis konnte nicht erstellt werden: {e}")


def move_tmp_to_final(
    tmp_file: Path,
    target_dir: Path,
    season: int,
    episode: int,
    title: str,
    language: str,
    film_naming_mode: str = "local",
    filename: Optional[str] = None,
) -> Optional[Path]:
    """
    Verschiebt eine Datei aus dem TMP-Verzeichnis in den finalen Zielordner
    und benennt sie dabei in das Zielformat um.

    filename: fertiger Zieldateiname (Staffel-Zuordnung, eigener Filmordner) –
    dann werden season/episode/title nicht mehr zur Benennung verwendet.

    Lokal-Modus:    Film{ff} - {film_title} {lang_suffix}{ext}
    Jellyfin-Modus: S00E{ff} - {film_title} {lang_suffix}{ext}
    Staffeln:       S{ss}E{eee} - {episode_title} {lang_suffix}{ext}

    Args:
        tmp_file:          Quelldatei im TMP-Verzeichnis
        target_dir:        Finaler Zielordner (wird angelegt falls nicht vorhanden)
        season:            Staffelnummer (0 = Film)
        episode:           Episoden-/Filmnummer
        title:             Episodentitel (kann leer sein)
        language:          Sprache für Suffix-Bestimmung
        film_naming_mode:  'local' oder 'jellyfin'

    Returns:
        Neuer Dateipfad bei Erfolg, None bei Fehler
    """
    # Nummer pro Staffel ab 1 (Staffel-Index), Titel von der Webseite –
    # unabhängig davon, wie die aniworld-CLI die Datei im TMP benannt hat.
    new_name = filename or build_episode_filename(
        season, episode, title, language, tmp_file.suffix, film_naming_mode
    )

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        log(f"[ERROR] Zielordner konnte nicht erstellt werden ({target_dir}): {e}")
        return None

    target_path = target_dir / new_name

    # Kollision: Datei existiert bereits im Ziel
    if target_path.exists():
        log(f"[WARN] Zieldatei existiert bereits, überspringe Verschieben: {new_name}")
        return target_path

    try:
        shutil.move(str(tmp_file), str(target_path))
        log(f"[MOVE] TMP → Final: {new_name}")
        return target_path
    except Exception as e:
        log(f"[ERROR] Verschieben aus TMP fehlgeschlagen: {e}")
        return None
