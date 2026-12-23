#!/usr/bin/env python3
"""
Stellt eine Bibliothek auf Nummerierung pro Staffel ab 1 um (S02E001 statt der
absoluten S02E033 der aniworld-Library ab v5.8) und entfernt doppelt geladene
Folgen.

Pro Season-Ordner und Sprache:
  - Dubletten: dieselbe Folge unter Staffel-Index UND absoluter Nummer
    ("S02E001 - Titel" + "S02E033 - Titel"). Behalten wird die Datei mit dem
    Staffel-Index, die andere wird gelöscht (oder mit --quarantaene verschoben).
  - Einzelne Datei mit absoluter Nummer: wird auf den Staffel-Index umbenannt
    ("S02E033 - Titel.mkv" → "S02E001 - Titel.mkv").

Woran die Zuordnung erkannt wird:
  1. Quell-Tag, den aniworld in neue Dateien schreibt (…/staffel-2/episode-1 →
     Index 1; braucht ffprobe, im Docker-Image vorhanden),
  2. gleicher Episodentitel im Dateinamen bei verschiedenen Nummern.
Dateien ohne Tag und ohne Partner bleiben unangetastet (werden nur gemeldet,
wenn sie eindeutig absolut nummeriert sind – ohne Tag ist das nicht erkennbar).

Aufruf (ohne Zusatz wird NICHTS geändert, nur angezeigt):
  python Skripte/find_duplicate_episodes.py /pfad/zu/Anime
  python Skripte/find_duplicate_episodes.py /pfad/zu/Anime --ausfuehren
  python Skripte/find_duplicate_episodes.py /pfad/zu/Anime --ausfuehren --quarantaene
  python Skripte/find_duplicate_episodes.py "/pfad/zu/Anime/Naruto Shippuden (2007-2017) [imdbid-tt0988824]"

--ausfuehren löscht Dubletten endgültig und benennt um. Mit --quarantaene
landen Dubletten stattdessen in <Pfad>/_Duplikate/<Serie>/<Season>/.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

# Repo-Checkout (Skripte/..) oder im Container nach /app kopiert (app/ daneben)
for _root in (Path(__file__).resolve().parent.parent, Path(__file__).resolve().parent):
    if (_root / "app" / "file_manager.py").is_file():
        sys.path.insert(0, str(_root))
        break

from app.file_manager import (  # noqa: E402
    LANGUAGE_FILE_SUFFIX,
    VIDEO_EXTENSIONS,
    _episode_url_key,
    _file_episode_number,
    _file_title_part,
    companion_moves,
    detect_file_language,
    get_language_suffix,
    move_companions,
    read_episode_source_url,
)

QUARANTINE = "_Duplikate"
LANGUAGE_SUFFIXES = sorted(LANGUAGE_FILE_SUFFIX.values(), key=len, reverse=True)
MIN_SIZE = 1_000_000


def _season_dirs(root: Path):
    """Season-/Filme-Ordner unterhalb einer Bibliothek oder eines Serienordners."""
    for d in sorted(root.rglob("*")):
        if not d.is_dir() or QUARANTINE in d.parts or any(p.startswith(".") for p in d.relative_to(root).parts):
            continue
        if d.name.lower().startswith("season ") or d.name == "Filme":
            yield d


def _video_files(season_dir: Path):
    for f in sorted(season_dir.iterdir()):
        try:
            if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS and f.stat().st_size >= MIN_SIZE:
                yield f
        except OSError:
            continue


_RE_CODE = re.compile(r"(?<![A-Za-z0-9])S(\d{2,3})E(\d{2,4})(?![0-9])", re.IGNORECASE)


def _with_number(path: Path, index: int) -> Path:
    """Gleicher Dateiname, Episodencode auf den Staffel-Index gesetzt."""
    def _sub(m):
        return f"S{m.group(1)}E{index:03d}"
    return path.with_name(_RE_CODE.sub(_sub, path.stem, count=1) + path.suffix)


_RE_SCHEMA = re.compile(r"^S\d{2,3}E\d{2,4} - \S", re.IGNORECASE)


def _keep_rank(path: Path, number: int, title: str, index: int):
    """Kleiner = besser: Staffelnummer, dann Schema "SxxEyyy - Titel", dann mit Titel."""
    return (
        number != index,
        not _RE_SCHEMA.match(path.stem),
        not title,
        path.name.lower(),
    )


_RE_PLACEHOLDER = re.compile(r"^(?:jp )?episode \d+$")
_SEASON_GAP = 3  # so viele fehlende Folgen in Folge gelten noch als dieselbe Staffelzählung


def _is_placeholder(title: str) -> bool:
    """Kein echter Titel: leer oder nur "Episode 21" / "[Episode 21]"."""
    return not title or bool(_RE_PLACEHOLDER.match(title))


def _raw_title(stem: str) -> str:
    """Titel im Originalwortlaut ("S02E001 - Titel [Sub]" → "Titel")."""
    m = _RE_CODE.search(stem)
    rest = stem[m.end():] if m else ""
    for suffix in LANGUAGE_SUFFIXES:
        if suffix and rest.rstrip().endswith(suffix):
            rest = rest.rstrip()[: -len(suffix)]
            break
    return rest.strip().lstrip("-").strip()


def _season_end(numbers) -> int:
    """
    Letzte Nummer der Staffelzählung im Ordner: zusammenhängender Block ab der
    kleinsten Nummer (kleine Lücken erlaubt). Alles darüber kann eine absolute
    Nummer sein (Naruto Shippuden Staffel 2: 1–21 und 33–53 → 21).
    """
    ordered = sorted(set(numbers))
    if not ordered:
        return 0
    end = ordered[0]
    for n in ordered[1:]:
        if n - end > _SEASON_GAP + 1:
            break
        end = n
    return end


def _schema_name(path: Path, season_dir: Path, index: int, title: str) -> Path:
    """Zielname „SxxEyyy - Titel [Suffix].ext“ mit Staffel aus dem bisherigen Namen."""
    m = _RE_CODE.search(path.stem)
    season = m.group(1) if m else season_dir.name.split()[-1]
    suffix = get_language_suffix(detect_file_language(path))
    name = f"S{season}E{index:03d}" + (f" - {title}" if title else "") + (f" {suffix}" if suffix else "")
    return path.with_name(name + path.suffix)


def _dir_season(season_dir: Path):
    """Staffelnummer eines Ordners ("Season 03" → 3, "Filme" → 0), sonst None."""
    if season_dir.name == "Filme":
        return 0
    m = re.match(r"(?i)^season (\d+)$", season_dir.name)
    return int(m.group(1)) if m else None


def _tag_index(path: Path, season_dir: Path):
    """
    Folgen-Index aus dem Quell-Tag – nur, wenn die Staffel im Tag zum Ordner passt.

    Mit Staffel-Zuordnung liegt z. B. s.to Staffel 3 als "Season 01" in einem
    anderen Serienordner (Dragons) oder s.to S01E027 als S02E001. Der Tag zeigt
    dann auf eine andere Staffel/Nummer – er darf hier keine Umbenennung auslösen.
    """
    key = _episode_url_key(read_episode_source_url(path))
    if key is None:
        return None
    _slug, tag_season, tag_index = key
    return tag_index if tag_season == _dir_season(season_dir) else None


def plan_season(season_dir: Path, use_tags: bool = True):
    """
    Liefert (dubletten, umbenennungen) für einen Season-Ordner:
      dubletten:      [(behalten, löschen, grund), …]
      umbenennungen:  [(alt, neu, grund), …]
    """
    groups = defaultdict(list)  # sprache → [(datei, nummer, titel, quell_index)]
    for f in _video_files(season_dir):
        number = _file_episode_number(f.stem)
        if number is None or f.stem.startswith("Film"):
            continue
        source_index = _tag_index(f, season_dir) if use_tags else None
        groups[detect_file_language(f)].append((f, number, _file_title_part(f.stem), source_index))

    duplicates, renames = [], []
    is_film_dir = season_dir.name in ("Filme", "Season 00")
    season_end = _season_end(e[1] for entries in groups.values() for e in entries)
    for entries in groups.values():
        info = {e[0]: e for e in entries}
        parent = {f: f for f in info}
        reasons = defaultdict(set)

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b, why):
            parent[find(b)] = find(a)
            reasons[a].add(why)
            reasons[b].add(why)

        by_number = defaultdict(list)
        by_title = defaultdict(list)
        for f, number, title, _idx in entries:
            by_number[number].append(f)
            if title:
                by_title[title].append(f)

        for f, number, _title, idx in entries:
            # Quell-Tag: Datei mit Nummer N gehört zu Index i → Datei mit Nummer i ist dieselbe Folge
            if idx is not None and idx != number:
                for other in by_number.get(idx, []):
                    other_idx = info[other][3]
                    if other_idx is None or other_idx == idx:
                        union(other, f, f"Quell-Tag → episode-{idx}")
        # Gleiche Nummer im selben Ordner/derselben Sprache = dieselbe Folge
        # ("S09E005 - Titel.mkv" + CLI-Rohname "Naruto Shippuden S09E005.mkv")
        for files in by_number.values():
            tags = {info[f][3] for f in files} - {None}
            if len(files) > 1 and len(tags) <= 1:
                for other in files[1:]:
                    union(files[0], other, "gleiche Nummer")
        # Titelvergleich nur, wenn eine Datei eine Nummer AUSSERHALB der
        # Staffelzählung trägt (echte absolute Dublette möglich). Sonst sind es
        # verschiedene Folgen mit gleichem Titel (Teil 1/2, Filme, Rückblicke).
        for title, files in by_title.items():
            numbers = {info[f][1] for f in files}
            tags = {info[f][3] for f in files} - {None}
            if (
                not is_film_dir
                and not _is_placeholder(title)
                and len(files) > 1 and len(numbers) > 1 and len(tags) <= 1
                and min(numbers) <= season_end < max(numbers)
            ):
                for other in files[1:]:
                    union(files[0], other, "gleicher Episodentitel")

        clusters = defaultdict(list)
        for f in info:
            clusters[find(f)].append(f)

        for members in clusters.values():
            tagged = {info[f][3] for f in members} - {None}
            index = tagged.pop() if len(tagged) == 1 else min(info[f][1] for f in members)
            keep = min(members, key=lambda f: _keep_rank(f, info[f][1], info[f][2], index))
            why = ", ".join(sorted(set().union(*(reasons[f] for f in members)))) or "Quell-Tag"
            for f in members:
                if f != keep:
                    duplicates.append((keep, f, why))
            # Behaltene Datei hat nur einen Platzhaltertitel ("Episode 21"),
            # eine Dublette den echten → behaltene auf den echten Titel umbenennen
            if _is_placeholder(info[keep][2]):
                real = next(
                    (_raw_title(f.stem) for f in members
                     if f != keep and not _is_placeholder(info[f][2])),
                    None,
                )
                if real:
                    renames.append((keep, _schema_name(keep, season_dir, index, real), "echter Titel aus Dublette"))
                    continue
            if info[keep][1] != index:
                renames.append((keep, _with_number(keep, index), why))
    return duplicates, renames


def main() -> int:
    parser = argparse.ArgumentParser(description="Auf Nummerierung pro Staffel ab 1 umstellen, Dubletten entfernen")
    parser.add_argument("pfad", help="Bibliothek (z. B. /app/Anime) oder einzelner Serienordner")
    parser.add_argument("--ausfuehren", action="store_true",
                        help="Änderungen wirklich durchführen (sonst nur anzeigen)")
    parser.add_argument("--quarantaene", action="store_true",
                        help=f"Dubletten nach <pfad>/{QUARANTINE}/ verschieben statt löschen")
    parser.add_argument("--ohne-tags", action="store_true",
                        help="Quell-Tags nicht per ffprobe lesen (schneller, nur Titelvergleich)")
    args = parser.parse_args()

    root = Path(args.pfad)
    if not root.is_dir():
        print(f"Ordner nicht gefunden: {root}")
        return 1
    if not args.ohne_tags and not shutil.which("ffprobe"):
        print("Hinweis: ffprobe nicht gefunden – es wird nur über den Episodentitel verglichen.")

    n_dupes = n_renames = n_errors = 0
    for season_dir in _season_dirs(root):
        duplicates, renames = plan_season(season_dir, use_tags=not args.ohne_tags)
        if not duplicates and not renames:
            continue
        rel = season_dir.relative_to(root)
        print(f"\n[{rel}]")
        for keep, dupe, why in duplicates:
            n_dupes += 1
            print(f"   Dublette: {dupe.name}   (behalte {keep.name}; {why})")
            if not args.ausfuehren:
                continue
            try:
                if args.quarantaene:
                    target_dir = root / QUARANTINE / rel
                    target_dir.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dupe), str(target_dir / dupe.name))
                    print("      → in Quarantäne verschoben")
                else:
                    dupe.unlink()
                    print("      → gelöscht")
            except OSError as e:
                n_errors += 1
                print(f"      ! Fehler: {e}")
        for old, new, why in renames:
            n_renames += 1
            print(f"   Umbenennen: {old.name} → {new.name}   ({why})")
            if not args.ausfuehren:
                continue
            if new.exists():
                n_errors += 1
                print("      ! Ziel existiert bereits, übersprungen")
                continue
            try:
                # Jellyfin-Begleitdateien (Trickplay, Bilder, nfo, Untertitel) mit umbenennen
                companions = companion_moves(old, new)
                old.rename(new)
                print("      → umbenannt")
                comp = move_companions(old, new, companions)
                if comp["moved"]:
                    print(f"      → {len(comp['moved'])} Begleitdatei(en) mit umbenannt")
                for c in comp["conflicts"]:
                    print(f"      ! Begleitdatei bleibt, Ziel existiert: {Path(c['to']).name}")
                n_errors += len(comp["errors"])
            except OSError as e:
                n_errors += 1
                print(f"      ! Fehler: {e}")

    action = "durchgeführt" if args.ausfuehren else "gefunden – nichts geändert, --ausfuehren zum Anwenden"
    print(f"\n{n_dupes} Dublette(n), {n_renames} Umbenennung(en) {action}. Fehler: {n_errors}")
    return 0 if n_errors == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
