"""
AniLoader – Wartung der Bibliothek.

* Sprachgenaues Löschen und Reduzieren auf die Sprach-Kaskade
* Migration der Film-Benennung (lokal ↔ Jellyfin)

Aus app/file_manager.py ausgelagert und dort re-exportiert.
"""

import os
import re
import shutil
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from . import season_mapping as _sm
from .config import get_download_path
from .file_manager import (
    LANGUAGE_FILE_SUFFIX,
    VIDEO_EXTENSIONS,
    _RE_ANY_EPISODE_CODE,
    _episode_group_key,
    _resolve_series_dirs_strict,
    detect_file_language,
)
from .logger import debug, log

# ──────────────────────── Ordner einer Serie (inkl. Staffel-Zuordnung) ────────────────────────


def _series_library_dirs(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    mapping: Optional[Iterable[Dict]] = None,
) -> Tuple[List[Path], List[Path]]:
    """
    (Serienordner, eigene Filmordner) einer Serie – streng, ohne Raten.

    Serienordner: exakter Ordnername bzw. gleiche imdbid (wie bisher), dazu die
    Zielordner der Staffel-Zuordnung. Filmordner der Zuordnung nur exakt.
    """
    base_paths: list[Path] = []
    for is_film in (False, True):
        candidate = Path(get_download_path(cfg, url, is_film))
        if candidate not in base_paths:
            base_paths.append(candidate)

    names: list[str] = [folder_name] if folder_name else []
    film_names: list[str] = []
    for rule in mapping or []:
        target_folder = rule.get("target_folder")
        if not target_folder:
            continue
        if rule.get("target_kind") == _sm.KIND_FILM:
            film_names.append(target_folder)
        elif target_folder not in names:
            names.append(target_folder)

    series_dirs: list[Path] = []
    for base in base_paths:
        for name in names:
            for d in _resolve_series_dirs_strict(base, name):
                if d not in series_dirs:
                    series_dirs.append(d)

    film_base = Path(get_download_path(cfg, url, True))
    film_dirs: list[Path] = []
    for name in film_names:
        d = film_base / name
        if d.is_dir() and d not in film_dirs and d not in series_dirs:
            film_dirs.append(d)
    return series_dirs, film_dirs


def _episode_file_groups(
    series_dirs: List[Path], film_dirs: List[Path], errors: List[str]
) -> List[Tuple[Path, Dict]]:
    """
    Episodendateien gruppiert: [(Ordner, {Episodenschlüssel: [Dateien]})].

    Season-/Filme-Ordner: nur Dateien mit Episodencode. Eigener Filmordner der
    Staffel-Zuordnung: alle Videodateien gehören zu genau diesem einen Film.
    """
    groups_out: List[Tuple[Path, Dict]] = []
    for series_dir in series_dirs:
        try:
            subdirs = [
                d for d in series_dir.iterdir()
                if d.is_dir() and (d.name.lower().startswith("season ") or d.name.lower() == "filme")
            ]
        except OSError as e:
            errors.append(f"Ordner nicht lesbar ({series_dir}): {e}")
            continue
        for subdir in sorted(subdirs, key=lambda p: p.name.lower()):
            try:
                entries = sorted(subdir.iterdir(), key=lambda p: p.name.lower())
            except OSError as e:
                errors.append(f"Ordner nicht lesbar ({subdir}): {e}")
                continue
            groups: dict = {}
            for f in entries:
                if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                    continue
                # Ohne Episodencode im Namen wird die Datei nie angefasst
                if not _RE_ANY_EPISODE_CODE.search(f.stem):
                    continue
                key = _episode_group_key(f.stem)
                if key is None:
                    continue
                groups.setdefault(key, []).append(f)
            groups_out.append((subdir, groups))

    for film_dir in film_dirs:
        try:
            entries = sorted(film_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError as e:
            errors.append(f"Ordner nicht lesbar ({film_dir}): {e}")
            continue
        files = [f for f in entries if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS]
        groups_out.append((film_dir, {("mapped-film", film_dir.name): files} if files else {}))
    return groups_out


# ──────────────────────── Sprachgenaues Löschen ────────────────────────


def delete_language_files(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    language: str,
    dry_run: bool = False,
    mapping: Optional[Iterable[Dict]] = None,
) -> dict:
    """
    Löscht ausschließlich die Episodendateien EINER Sprache EINER Serie.

    Sicherheitsregeln (alle müssen erfüllt sein, sonst wird nichts gelöscht):
        1. Die Sprache muss bekannt sein (LANGUAGE_FILE_SUFFIX).
        2. Der Serien-Ordnername muss in der DB stehen. Ohne eindeutigen
           Ordner wird abgebrochen – es wird nie geraten.
        3. Es werden nur Ordner der Serie selbst durchsucht: exakter
           Ordnername oder identische imdbid (kein Titel-Fallback,
           kein Rückfall auf das Download-Basisverzeichnis).
        4. Nur Video-Dateien (.mkv/.mp4) in 'Season xx'-/'Filme'-Ordnern.
        5. Der Dateiname muss einen Episoden-/Filmcode enthalten – Ausnahme:
           eigene Filmordner der Staffel-Zuordnung (dort liegt genau ein Film).
        6. Die aus dem Dateinamen erkannte Sprache muss exakt der zu
           löschenden Sprache entsprechen.

    Args:
        dry_run: True → es wird nur ermittelt, was gelöscht würde.
        mapping: Regeln der Staffel-Zuordnung – deren Zielordner zählen mit.

    Returns:
        {"language": str, "deleted": [str], "kept": int, "errors": [str]}
    """
    result: dict = {"language": language, "deleted": [], "kept": 0, "errors": []}

    if language not in LANGUAGE_FILE_SUFFIX:
        result["errors"].append(f"Unbekannte Sprache: '{language}' – kein Löschvorgang")
        return result

    if not folder_name:
        result["errors"].append(
            "Ordnername der Serie ist nicht bekannt – Dateien können nicht "
            "eindeutig zugeordnet werden, es wird nichts gelöscht"
        )
        return result

    series_dirs, film_dirs = _series_library_dirs(cfg, url, folder_name, mapping)

    if not series_dirs and not film_dirs:
        result["errors"].append(
            f"Kein Serien-Ordner '{folder_name}' gefunden – nichts zu löschen"
        )
        return result

    for _group_dir, groups in _episode_file_groups(series_dirs, film_dirs, result["errors"]):
        for files in groups.values():
            for f in files:
                if detect_file_language(f) != language:
                    result["kept"] += 1
                    continue

                if dry_run:
                    # Vorschau, kein Vorgang – sie laeuft bei jedem Klick in der
                    # Sprachauswahl und wuerde das Log sonst fluten.
                    result["deleted"].append(str(f))
                    continue

                try:
                    f.unlink()
                    result["deleted"].append(str(f))
                    debug(f"[LANG-DEL] Gelöscht [{language}]: {f}")
                except Exception as e:
                    result["errors"].append(f"{f}: {e}")
                    log(f"[LANG-DEL-ERROR] {f}: {e}")

    if not dry_run:
        log(
            f"[LANG-DEL] {folder_name} – {len(result['deleted'])} Datei(en) [{language}] gelöscht, "
            f"{result['kept']} Datei(en) anderer Sprachen unberührt, {len(result['errors'])} Fehler"
        )
    return result


def reduce_to_cascade(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    cascade: list[str],
    dry_run: bool = False,
    mapping: Optional[Iterable[Dict]] = None,
) -> dict:
    """
    Reduziert jede Episode auf die Sprachversion, die der Kaskade entspricht.

    Wird beim Wechsel von einer eigenen Sprachauswahl zurück zur globalen
    Kaskade aufgerufen. Pro Episode wird die ERSTE in der Kaskade vorhandene
    Sprache behalten, alle anderen Sprachversionen derselben Episode werden
    gelöscht. Die Entscheidung fällt einzeln pro Episode: liegt Folge 1 als
    German Dub + English Dub vor, bleibt German Dub; hat Folge 2 nur
    German Sub + English Dub, bleibt German Sub.

    Sicherheitsregeln (alle müssen erfüllt sein, sonst wird nichts gelöscht):
        1. Die Kaskade muss mindestens eine bekannte Sprache enthalten.
        2. Der Serien-Ordnername muss in der DB stehen – es wird nie geraten.
        3. Es werden nur Ordner der Serie selbst durchsucht: exakter
           Ordnername oder identische imdbid.
        4. Nur Video-Dateien in 'Season xx'-/'Filme'-Ordnern.
        5. Der Dateiname muss einen Episoden-/Filmcode enthalten.
        6. Enthält eine Episode KEINE der Kaskaden-Sprachen, bleibt sie
           komplett unangetastet. Die letzte Datei einer Episode wird nie
           gelöscht, nur weil die Kaskade ihre Sprache nicht kennt.

    Args:
        cascade: Sprachen in Prioritätsreihenfolge (erste = höchste Priorität)
        dry_run: True → es wird nur ermittelt, was gelöscht würde.

    Returns:
        {"cascade": [str], "deleted": [str], "kept": int, "errors": [str]}
    """
    known = [lang for lang in cascade if lang in LANGUAGE_FILE_SUFFIX]
    result: dict = {"cascade": known, "deleted": [], "kept": 0, "errors": []}

    if not known:
        result["errors"].append(
            "Kaskade enthält keine bekannte Sprache – es wird nichts gelöscht"
        )
        return result

    if not folder_name:
        result["errors"].append(
            "Ordnername der Serie ist nicht bekannt – Dateien können nicht "
            "eindeutig zugeordnet werden, es wird nichts gelöscht"
        )
        return result

    series_dirs, film_dirs = _series_library_dirs(cfg, url, folder_name, mapping)

    if not series_dirs and not film_dirs:
        result["errors"].append(
            f"Kein Serien-Ordner '{folder_name}' gefunden – nichts zu löschen"
        )
        return result

    # Nur fuer die Zusammenfassung – pro Datei zu loggen flutet das Log, und der
    # Dry-Run laeuft bei jedem Klick in der Sprachauswahl erneut.
    per_language: dict = {}
    untouched = 0

    # Alle Sprachversionen einer Episode sind je Ordner zusammengefasst
    for subdir, groups in _episode_file_groups(series_dirs, film_dirs, result["errors"]):
        for key in sorted(groups):
            files = groups[key]
            by_language: dict = {}
            for f in files:
                by_language.setdefault(detect_file_language(f), []).append(f)

            present = [lang for lang in known if lang in by_language]
            if not present:
                # Regel 6: keine Kaskaden-Sprache vorhanden → nichts anfassen
                result["kept"] += len(files)
                untouched += 1
                debug(
                    f"[CASCADE] {subdir.name}/{key}: keine Sprache der Kaskade "
                    f"vorhanden ({sorted(by_language)}) – bleibt unverändert"
                )
                continue

            keep = present[0]
            for language, lang_files in by_language.items():
                for f in lang_files:
                    if language == keep:
                        result["kept"] += 1
                        continue

                    if dry_run:
                        result["deleted"].append(str(f))
                        per_language[language] = per_language.get(language, 0) + 1
                        continue

                    try:
                        f.unlink()
                        result["deleted"].append(str(f))
                        per_language[language] = per_language.get(language, 0) + 1
                        debug(f"[CASCADE] Gelöscht [{language}], behalte [{keep}]: {f}")
                    except Exception as e:
                        result["errors"].append(f"{f}: {e}")
                        log(f"[CASCADE-ERROR] {f}: {e}")

    # Der Dry-Run ist reine UI-Vorschau und laeuft bei jedem Klick – er schweigt.
    if not dry_run:
        detail = ", ".join(f"{lang}: {n}" for lang, n in sorted(per_language.items()))
        parts = [f"{len(result['deleted'])} Datei(en) gelöscht" + (f" ({detail})" if detail else "")]
        parts.append(f"{result['kept']} behalten")
        if untouched:
            parts.append(f"{untouched} Folge(n) ohne Kaskaden-Sprache unverändert")
        if result["errors"]:
            parts.append(f"{len(result['errors'])} Fehler")
        log(f"[CASCADE] {folder_name} – auf Kaskade reduziert: " + ", ".join(parts))

    return result


# ──────────────────────── Film-Benennungsmigration ────────────────────────

# Regex-Muster für Film-Dateinamen beider Modi
# Lokal:    Film01 - Titel.mkv   (2-stellig)
# Jellyfin: S00E01 - Titel.mkv   (2-stellig)
# CLI-Raw:  S00E001 - Titel.mkv  (3-stellig, tritt nur in TMP auf, aber zur Sicherheit abgedeckt)
_RE_FILM_LOCAL = re.compile(r"^Film(\d{2})(\s*-.+)?(\.[^.]+)$", re.IGNORECASE)
_RE_FILM_JELLYFIN = re.compile(r"^S00E(\d{2,3})(\s*-.+)?(\.[^.]+)$", re.IGNORECASE)


def _collect_film_roots(cfg: dict) -> list[Path]:
    """
    Sammelt alle Ordner, in denen Filme liegen können.

    Nutzt get_download_path() mit is_film=True/False für alle registrierten
    aniworld- und serienstream-URLs, um exakt dieselben Pfade zu bestimmen
    wie der Downloader selbst.  Da URLs nicht bekannt sind, werden die
    konfigurierten Pfade direkt aus dem Storage-Block gelesen — analog zu
    get_download_path, aber ohne URL-Abhängigkeit.

    Gibt deduplizierte, existierende Pfade zurück.
    """
    storage = cfg.get("storage", {})
    paths: list[Path] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        if not p:
            return
        resolved = str(Path(p).resolve())
        if resolved not in seen:
            seen.add(resolved)
            paths.append(Path(p))

    mode = storage.get("mode", "standard")

    if mode == "standard":
        # Alle Downloads landen in download_path
        _add(storage.get("download_path", ""))
    else:
        # Separate Mode: Filme folgen je nach separate_movies-Flag
        # Anime-Filme
        if storage.get("anime_separate_movies"):
            _add(storage.get("anime_movies_path", ""))
        else:
            # ohne separaten Filme-Pfad landen Anime-Filme in anime_path
            _add(storage.get("anime_path", ""))

        # Serien-Filme
        if storage.get("serien_separate_movies"):
            _add(storage.get("serien_movies_path", ""))
        else:
            # ohne separaten Filme-Pfad landen Serien-Filme in series_path
            _add(storage.get("series_path", ""))

    return [p for p in paths if p.exists()]


def migrate_film_naming(cfg: dict, target_mode: str) -> dict:
    """
    Migriert alle Film-Dateien zwischen Lokal- und Jellyfin-Modus.

    Lokal   → Jellyfin: Film01… → S00E01…, Ordner Filme/ → Season 00/
    Jellyfin → Lokal:   S00E01… → Film01…, Ordner Season 00/ → Filme/

    Sicherheitsmechanismus (Zwei-Phasen-Umbenennung):
        1. Datei → <name>.migrate_tmp  (atomare Phase 1)
        2. <name>.migrate_tmp → <zielname>  (atomare Phase 2)
    Schlägt Phase 2 fehl, bleibt die .migrate_tmp-Datei erhalten und
    wird beim nächsten Lauf erkannt – kein Datenverlust.

    Returns:
        {
          "renamed": int,      # erfolgreich umbenannte Dateien
          "skipped": int,      # bereits im Zielformat
          "errors": list[str], # Fehlermeldungen
        }
    """
    if target_mode not in ("local", "jellyfin"):
        return {"renamed": 0, "skipped": 0, "errors": [f"Ungültiger Modus: {target_mode}"]}

    if target_mode == "jellyfin":
        src_folder = "Filme"
        dst_folder = "Season 00"
        src_re = _RE_FILM_LOCAL

        def _make_ep_code(n: int) -> str:
            return f"S00E{n:03d}"
    else:
        src_folder = "Season 00"
        dst_folder = "Filme"
        src_re = _RE_FILM_JELLYFIN

        def _make_ep_code(n: int) -> str:
            return f"Film{n:02d}"

    roots = _collect_film_roots(cfg)
    renamed = 0
    skipped = 0
    errors: list[str] = []

    for root in roots:
        # Iteriere alle Serien-Ordner direkt unterhalb des Root
        try:
            series_dirs = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")]
        except PermissionError as exc:
            errors.append(f"Kein Zugriff auf {root}: {exc}")
            continue

        for series_dir in series_dirs:
            film_dir = series_dir / src_folder
            if not film_dir.exists():
                continue

            target_dir = series_dir / dst_folder

            # Alle Film-bezogenen Dateien sammeln (Video, Thumbnails, Metadaten, …)
            # Die Regex entscheidet ob eine Datei zum Film-Namensmuster passt.
            film_files = [
                f for f in film_dir.iterdir()
                if f.is_file() and not f.name.endswith(".migrate_tmp")
                and src_re.match(f.name)
            ]

            # Abgebrochene Migrationen bereinigen (.migrate_tmp ohne Zieldatei)
            for leftover in film_dir.glob("*.migrate_tmp"):
                errors.append(f"[MIGRATE-WARN] Unvollständige Migration gefunden: {leftover} – manuell prüfen")

            if not film_files:
                # Leerer Quell-Ordner: nur umbenennen wenn er existiert
                if film_dir.exists() and not any(film_dir.iterdir()):
                    try:
                        film_dir.rmdir()
                    except Exception:  # nosec B110 – Fehler hier bewusst ignoriert (best effort)
                        pass
                continue

            for f in film_files:
                m = src_re.match(f.name)
                if not m:
                    # sollte durch Vorfilterung nicht auftreten
                    skipped += 1
                    continue

                ep_num = int(m.group(1))
                rest = m.group(2) or ""     # " - Titel [Sub]" Teil
                ext = m.group(3)            # ".mkv"

                new_stem = _make_ep_code(ep_num) + rest
                new_name = new_stem + ext

                # Zielordner anlegen
                try:
                    target_dir.mkdir(parents=True, exist_ok=True)
                except Exception as exc:
                    errors.append(f"Ordner konnte nicht erstellt werden ({target_dir}): {exc}")
                    continue

                final_path = target_dir / new_name

                # Datei schon vorhanden im Ziel?
                if final_path.exists():
                    log(f"[MIGRATE-SKIP] Zieldatei existiert bereits: {new_name}")
                    skipped += 1
                    continue

                # Phase 1: Quelle → .migrate_tmp
                tmp_path = target_dir / (new_name + ".migrate_tmp")
                try:
                    shutil.move(str(f), str(tmp_path))
                except Exception as exc:
                    errors.append(f"Phase-1-Fehler für {f.name}: {exc}")
                    continue

                # Phase 2: .migrate_tmp → finale Zieldatei
                try:
                    os.replace(str(tmp_path), str(final_path))
                    log(f"[MIGRATE] {f.name} → {dst_folder}/{new_name}")
                    renamed += 1
                except Exception as exc:
                    errors.append(
                        f"Phase-2-Fehler für {tmp_path.name}: {exc} "
                        f"– Datei liegt als .migrate_tmp vor"
                    )

            # Quell-Ordner entfernen wenn er jetzt leer ist
            try:
                if film_dir.exists() and not any(film_dir.iterdir()):
                    film_dir.rmdir()
                    log(f"[MIGRATE-CLEANUP] Leerer Ordner '{src_folder}' entfernt: {series_dir.name}")
            except Exception:  # nosec B110 – Fehler hier bewusst ignoriert (best effort)
                pass

    log(f"[MIGRATE] Migration abgeschlossen: {renamed} umbenannt, {skipped} übersprungen, {len(errors)} Fehler")
    return {"renamed": renamed, "skipped": skipped, "errors": errors}
