#!/usr/bin/env python3
"""
Entfernt die AniWorld-/SerienStream-Episoden-URL aus der Beschreibung bereits
heruntergeladener Folgen.

Die aniworld-CLI schreibt beim Download "aniworld_episode_url=<URL>" in den Tag
"comment" der MKV/MP4. Jellyfin zeigt diesen Tag als Beschreibung der Folge an.
Neue Downloads bereinigt AniLoader automatisch; dieses Skript erledigt das für
die vorhandene Bibliothek.

Die URL wird dabei nicht gelöscht, sondern in den Tag ANILOADER_SOURCE_URL
verschoben, den Jellyfin nicht anzeigt. AniLoader braucht sie weiterhin, um
Dateien bei abweichender Nummerierung der richtigen Folge zuzuordnen.

Pro Datei: verlustfreier Remux (ffmpeg -c copy, alle Spuren/Untertitel/Anhänge
bleiben), danach wird die Originaldatei ersetzt. Änderungszeit und Rechte
bleiben erhalten. Braucht ffmpeg und ffprobe (im Docker-Image vorhanden) und
kurzzeitig freien Platz in Größe der jeweils größten Datei.

Aufruf (ohne Zusatz wird NICHTS geändert, nur gezählt):
  python Skripte/remove_url_description.py /pfad/zu/Anime
  python Skripte/remove_url_description.py /pfad/zu/Anime --ausfuehren
  docker exec -it aniloader python /app/Skripte/remove_url_description.py /app/Anime --ausfuehren

Danach in Jellyfin die Bibliothek mit "Metadaten aktualisieren → Alle Metadaten
ersetzen" neu einlesen, sonst bleibt die alte Beschreibung gespeichert.
Nicht laufen lassen, während AniLoader gerade dieselbe Serie lädt.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Repo-Checkout (Skripte/..) oder im Container nach /app kopiert (app/ daneben)
for _root in (Path(__file__).resolve().parent.parent, Path(__file__).resolve().parent):
    if (_root / "app" / "media_probe.py").is_file():
        sys.path.insert(0, str(_root))
        break

from app.media_probe import (  # noqa: E402
    _SOURCE_TAG_PREFIX,
    _ffmpeg_binary,
    _ffprobe_binary,
    _read_format_tags,
    move_source_url_out_of_comment,
)

VIDEO_EXTENSIONS = (".mkv", ".mp4")


def _videos(root: Path):
    if root.is_file():
        yield root
        return
    for f in sorted(root.rglob("*")):
        if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS and not f.name.startswith("."):
            yield f


def _has_url_comment(path: Path) -> bool:
    comment = ((_read_format_tags(str(path)) or {}).get("comment") or "").strip()
    return comment.startswith(_SOURCE_TAG_PREFIX)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Episoden-URL aus der Beschreibung (comment-Tag) vorhandener Folgen entfernen."
    )
    parser.add_argument("pfad", type=Path, help="Bibliothek, Serienordner oder einzelne Datei")
    parser.add_argument("--ausfuehren", action="store_true",
                        help="Dateien wirklich ändern (sonst nur anzeigen)")
    parser.add_argument("--liste", action="store_true",
                        help="betroffene Dateien einzeln auflisten")
    args = parser.parse_args()

    if not _ffprobe_binary() or (args.ausfuehren and not _ffmpeg_binary()):
        print("ffprobe/ffmpeg nicht gefunden – bitte installieren oder im Container ausführen.")
        return 2
    if not args.pfad.exists():
        print(f"Pfad nicht gefunden: {args.pfad}")
        return 2

    checked = affected = fixed = failed = 0
    for video in _videos(args.pfad):
        checked += 1
        if not _has_url_comment(video):
            continue
        affected += 1
        if not args.ausfuehren:
            if args.liste:
                print(f"  {video}")
            continue
        if move_source_url_out_of_comment(video):
            fixed += 1
            print(f"[OK]     {video}")
        else:
            failed += 1
            print(f"[FEHLER] {video}")

    print()
    print(f"Geprüft: {checked} Dateien, mit URL in der Beschreibung: {affected}")
    if args.ausfuehren:
        print(f"Bereinigt: {fixed}, fehlgeschlagen: {failed}")
        if fixed:
            print("Jetzt in Jellyfin: Bibliothek → Metadaten aktualisieren → "
                  "\"Alle Metadaten ersetzen\".")
    elif affected:
        print("Probelauf – nichts geändert. Zum Bereinigen mit --ausfuehren starten.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
