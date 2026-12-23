"""
AniLoader – Dateiverwaltung.

Verwaltet Dateipfade, prüft ob Episoden bereits heruntergeladen sind,
und findet heruntergeladene Dateien nach dem Download.
"""

import html
import os
import re
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional

from . import season_mapping as _sm
from .config import get_download_path
from .logger import debug, log
# ffprobe-Funktionen liegen in media_probe.py – hier re-exportiert, damit
# bestehende Aufrufer (from .file_manager import …) unverändert bleiben.
from .media_probe import (  # noqa: F401  # pylint: disable=unused-import
    _SOURCE_TAG_PREFIX,
    _ffprobe_binary,
    _probe_duration,
    _read_source_tag,
    check_file_integrity,
    duration_problem,
    probe_duration_seconds,
    read_episode_source_url,
)

BASE_DIR = Path(__file__).resolve().parent.parent


# ──────────────────────── Sprach-Kennzeichnung im Dateinamen ────────────────────────

# Einzige Quelle der Wahrheit für die Sprach-Suffixe. Wird verwendet für
#   1. die Benennung beim Verschieben aus TMP,
#   2. die inkrementelle Prüfung "(Episode, Sprache) schon vorhanden?",
#   3. das sprachgenaue Löschen beim Entfernen einer Sprache.
LANGUAGE_FILE_SUFFIX: dict = {
    "German Dub": "",
    "German Sub": "[Sub]",
    "English Dub": "[English Dub]",
    "English Sub": "[English Sub]",
}

# German Dub trägt historisch KEIN Suffix. Eine Episodendatei ohne bekanntes
# Suffix wird daher eindeutig dieser Sprache zugeordnet.
LANGUAGE_WITHOUT_SUFFIX = "German Dub"

# Längste Suffixe zuerst prüfen, damit "[English Sub]" nicht als "[Sub]" gilt.
_SUFFIX_LOOKUP = sorted(
    ((suffix, language) for language, suffix in LANGUAGE_FILE_SUFFIX.items() if suffix),
    key=lambda item: len(item[0]),
    reverse=True,
)

VIDEO_EXTENSIONS = (".mkv", ".mp4")

# Erkennt einen Episoden-/Filmcode irgendwo im Dateinamen: S01E001, S00E01, Film01 …
# Dient als Sicherheitsnetz beim Löschen: Dateien ohne Episodencode werden nie angefasst.
_RE_ANY_EPISODE_CODE = re.compile(r"(?:^|[^A-Za-z0-9])(?:S\d{2,3}E\d{2,4}|Film\d{2,3})(?![0-9])")

# Wie oben, aber mit benannten Gruppen: erlaubt das Zusammenfassen aller
# Sprachversionen DERSELBEN Episode, unabhaengig von Zero-Padding und
# Benennungsmodus (Film01 und S00E01 meinen denselben Film).
_RE_EPISODE_CODE_PARTS = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:S(?P<season>\d{2,3})E(?P<episode>\d{2,4})|Film(?P<film>\d{2,3}))(?![0-9])"
)


def _episode_group_key(stem: str):
    """Normalisierter Schluessel einer Episode, oder None ohne Episodencode."""
    match = _RE_EPISODE_CODE_PARTS.search(str(stem))
    if not match:
        return None
    if match.group("film") is not None:
        return ("film", int(match.group("film")))
    season = int(match.group("season"))
    episode = int(match.group("episode"))
    # Staffel 0 sind Filme – im Jellyfin-Modus heissen sie S00Exx statt Filmxx
    return ("film", episode) if season == 0 else ("episode", season, episode)


def get_language_suffix(language: str) -> str:
    """Gibt das Dateinamen-Suffix einer Sprache zurück ('' für German Dub)."""
    return LANGUAGE_FILE_SUFFIX.get(language, "")


def detect_file_language(filename) -> str:
    """
    Ermittelt die Sprache einer Episodendatei anhand des Suffixes im Dateinamen.

    Ohne bekanntes Suffix gilt LANGUAGE_WITHOUT_SUFFIX (German Dub) – damit
    werden auch die bereits vorhandenen Dateien ohne Marker korrekt zugeordnet.
    """
    stem = Path(str(filename)).stem.strip()
    for suffix, language in _SUFFIX_LOOKUP:
        if stem.endswith(suffix):
            return language
    return LANGUAGE_WITHOUT_SUFFIX


def build_episode_code(season: int, episode: int, film_naming_mode: str = "local") -> str:
    """Baut den Episoden-/Filmcode für den Zieldateinamen."""
    if season == 0:
        if film_naming_mode == "jellyfin":
            return f"S00E{episode:03d}"
        return f"Film{episode:02d}"
    return f"S{season:02d}E{episode:03d}"


def build_episode_filename(
    season: int,
    episode: int,
    title: str,
    language: str,
    ext: str,
    film_naming_mode: str = "local",
) -> str:
    """Baut den finalen Dateinamen: '<Code> - <Titel> <Sprach-Suffix><ext>'."""
    new_name = build_episode_code(season, episode, film_naming_mode)

    safe_title = sanitize_filename(title) if title else ""
    if safe_title:
        new_name += f" - {safe_title}"

    lang_suffix = get_language_suffix(language)
    if lang_suffix:
        new_name += f" {lang_suffix}"

    return new_name + ext


def _episode_code_candidates(season: int, episode: int) -> list[str]:
    """Alle Code-Schreibweisen, unter denen eine Episode auf der Platte liegen kann."""
    if season == 0:
        return [f"Film{episode:02d}", f"S00E{episode:03d}", f"S00E{episode:02d}"]
    return [f"S{season:02d}E{episode:03d}", f"S{season:02d}E{episode:02d}"]


def _episode_subdirs(season: int) -> list[str]:
    """Unterordner, in denen eine Episode/ein Film liegen kann."""
    if season == 0:
        return ["Filme", "Season 00"]
    return [f"Season {season:02d}"]


def _name_matches_episode(name: str, codes: list[str]) -> bool:
    """
    Prüft, ob ein Dateiname zu einer konkreten Episode gehört.

    Der Code darf irgendwo im Namen stehen (die aniworld-CLI stellt den
    Serientitel voran), direkt danach darf aber keine weitere Ziffer folgen –
    sonst würde 'S01E001' fälschlich auch auf 'S01E0011' passen.
    """
    upper = name.upper()
    for code in codes:
        code_upper = code.upper()
        idx = upper.find(code_upper)
        while idx != -1:
            after = upper[idx + len(code_upper): idx + len(code_upper) + 1]
            if not after.isdigit():
                return True
            idx = upper.find(code_upper, idx + 1)
    return False


# ──────────────────────── Staffel-Index und absolute Nummer ────────────────────────
#
# AniLoader nummeriert pro Staffel ab 1 (= Index aus der URL ".../staffel-2/episode-1"
# → S02E001). Die aniworld-Library zählt seit v5.8 dagegen absolut nach der
# Markierung im englischen Titel ("Episode 33" → S02E033), sofern nicht
# ANIWORLD_SEASON_EPISODE_NUMBERS=1 gesetzt ist. Dateien in dieser Form gibt es
# deshalb bereits. Sie müssen als "vorhanden" gelten, sonst wird doppelt geladen.
# Überschneiden sich beide Nummernkreise innerhalb einer Staffel (Index einer
# Folge = absolute Nummer einer anderen), entscheidet in dieser Reihenfolge:
#   1. die Quell-URL, die aniworld in die Datei schreibt (Tag comment=aniworld_episode_url=…),
#   2. der Episodentitel im Dateinamen ("S02E001 - Titel.mkv"),
#   3. sonst der Staffel-Index (AniLoaders Zählweise).

_RE_EPISODE_URL = re.compile(r"/([^/]+)/staffel-(\d+)/episode-(\d+)", re.IGNORECASE)
_RE_FILM_URL = re.compile(r"/([^/]+)/filme/film-(\d+)", re.IGNORECASE)


def season_index_from_url(episode_url: Optional[str]) -> Optional[int]:
    """Index der Folge innerhalb der Staffel laut URL (…/episode-N), sonst None."""
    text = str(episode_url or "")
    m = _RE_EPISODE_URL.search(text) or _RE_FILM_URL.search(text)
    return int(m.groups()[-1]) if m else None


def _episode_url_key(episode_url: Optional[str]):
    """Domain-unabhängiger Schlüssel einer Episoden-URL: (slug, staffel, index)."""
    text = str(episode_url or "")
    m = _RE_EPISODE_URL.search(text)
    if m:
        return m.group(1).lower(), int(m.group(2)), int(m.group(3))
    m = _RE_FILM_URL.search(text)
    if m:
        return m.group(1).lower(), 0, int(m.group(2))
    return None


def episode_file_numbers(
    episode: int,
    episode_url: Optional[str] = None,
    absolute: Optional[int] = None,
) -> List[int]:
    """Alle Nummern, unter denen eine Folge gespeichert sein kann (Staffel-Index zuerst)."""
    numbers = [int(episode)]
    for extra in (season_index_from_url(episode_url), absolute):
        if extra is not None and int(extra) > 0 and int(extra) not in numbers:
            numbers.append(int(extra))
    return numbers


def _file_episode_number(stem: str) -> Optional[int]:
    """Episoden-/Filmnummer aus einem Dateinamen (S02E033 → 33, Film02 → 2)."""
    match = _RE_EPISODE_CODE_PARTS.search(str(stem))
    if not match:
        return None
    return int(match.group("film") or match.group("episode"))


def _file_title_part(stem: str) -> str:
    """Titelteil hinter dem Episodencode ("S02E001 - Titel [Sub]" → "titel")."""
    match = _RE_EPISODE_CODE_PARTS.search(str(stem))
    rest = stem[match.end():] if match else ""
    for suffix, _language in _SUFFIX_LOOKUP:
        if rest.rstrip().endswith(suffix):
            rest = rest.rstrip()[: -len(suffix)]
            break
    return _normalize_title(rest.lstrip(" -_."))


def last_episode_as_index(episodes: List[Dict], last_episode: int) -> int:
    """
    Gespeicherte "letzte Folge" als Staffel-Index.

    Läufe mit aniworld v5.8 (vor der Umstellung auf Zählung pro Staffel) haben
    die absolute Nummer gespeichert (z. B. 52 statt 20). Gehört der Wert als
    absolute Nummer zu einer Folge, wird deren Index genommen – im Zweifel der
    kleinere Wert: dann wird eher eine Folge zu viel geprüft (vorhandene Dateien
    werden ohnehin übersprungen) als eine neue übersehen.
    """
    candidates = [last_episode]
    for ep in episodes or []:
        if ep.get("episode_abs") == last_episode and ep.get("episode") is not None:
            candidates.append(int(ep["episode"]))
    return min(candidates)


class SeasonNumbering:
    """
    Ordnet Dateinummern einer Staffel eindeutig einer Folge zu.

    Erwartet die Episodenliste aus scraper.get_episodes_for_season
    (Dicts mit "episode", "url" und optional "title_de"/"title_en").
    """

    def __init__(self, episodes: Iterable[Dict]):
        self.episodes: List[Dict] = [e for e in (episodes or []) if e.get("url")]
        self._owners: Dict[int, List[Dict]] = defaultdict(list)
        for ep in self.episodes:
            for number in episode_file_numbers(
                ep.get("episode", 0), ep.get("url"), ep.get("episode_abs")
            ):
                self._owners[number].append(ep)

    def entry_for(self, episode_url: Optional[str]) -> Optional[Dict]:
        for ep in self.episodes:
            if _same_episode_url(ep["url"], episode_url):
                return ep
        return None

    def candidates(self, number: int) -> List[Dict]:
        return self._owners.get(number, [])

    def is_ambiguous(self, number: int) -> bool:
        return len({_episode_url_key(e["url"]) for e in self.candidates(number)}) > 1

    def owner_of(self, path: Path, number: int) -> Optional[str]:
        """URL der Folge, zu der eine Datei mit dieser Nummer gehört (oder None)."""
        candidates = self.candidates(number)
        if not candidates:
            return None
        if not self.is_ambiguous(number):
            return candidates[0]["url"]

        # 1. Quell-Tag in der Datei
        source_key = _episode_url_key(read_episode_source_url(path))
        if source_key is not None:
            for ep in candidates:
                if _episode_url_key(ep["url"]) == source_key:
                    return ep["url"]
            return None

        # 2. Episodentitel im Dateinamen
        title = _file_title_part(Path(path).stem)
        if title:
            by_title = [
                ep for ep in candidates
                if title in {_normalize_title(ep.get("title_de") or ""),
                             _normalize_title(ep.get("title_en") or "")} - {""}
            ]
            if len(by_title) == 1:
                return by_title[0]["url"]

        # 3. Staffel-Index (AniLoaders Zählweise, auch alle älteren Dateien)
        for ep in candidates:
            if season_index_from_url(ep["url"]) == number or (
                season_index_from_url(ep["url"]) is None and ep.get("episode") == number
            ):
                debug(f"[FILES] {Path(path).name}: Nummer {number} mehrdeutig – nehme Staffel-Index an")
                return ep["url"]
        return None


def _set_hidden_on_windows(path: Path) -> None:
    """Markiert Verzeichnisse unter Windows als versteckt (Best-Effort)."""
    if os.name != "nt":
        return

    try:
        import ctypes

        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs == -1:
            return

        hidden_flag = 0x02
        if attrs & hidden_flag:
            return

        ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs | hidden_flag)
    except Exception as e:
        log(f"[WARN] Konnte Windows-Hidden-Attribut nicht setzen: {e}")


def _extract_imdb_id(folder_name: Optional[str]) -> Optional[str]:
    """Extrahiert tt1234567 aus einem Ordnernamen wie [...][imdbid-tt1234567]."""
    text = str(folder_name or "")
    m = re.search(r"\[imdbid-(tt\d+)\]", text, re.IGNORECASE)
    return m.group(1).lower() if m else None


def _normalize_title(text: str) -> str:
    """Normalisiert Titel für Ordnervergleiche (HTML-Entities, Satzzeichen, Groß/Klein)."""
    # Verbotene Zeichen wie die CLI ersatzlos entfernen ("Re:ZERO" → "ReZERO")
    text = re.sub(r'[<>:"/\\|?*]', '', html.unescape(text))
    return re.sub(r"[\W_]+", " ", text).strip().casefold()


def _folder_title_variants(folder: str) -> set[str]:
    """
    Liefert die normalisierten Titel-Varianten eines Serienordners.

    aniworld CLI: "{title} ({year}) [imdbid-{id}]" – Jahr teils als Bereich
    ("(2020-2026)") oder doppelt ("Genial Daneben (2017) (2017)"), Titel teils
    mit HTML-Entities ("Sam &amp; Cat"). Alte AniLoader-Ordner heißen nur "{title}".
    """
    without_id = re.sub(r"\s*\[[^\]]*\]\s*$", "", folder)
    without_year = re.sub(r"\s*\(\d{4}(?:\s*-\s*\d{4})?\)\s*$", "", without_id)
    return {_normalize_title(folder), _normalize_title(without_id), _normalize_title(without_year)}


def _resolve_series_dirs(
    base_path: Path,
    folder_name: Optional[str] = None,
    title_hint: Optional[str] = None,
) -> list[Path]:
    """Bestimmt sinnvolle Serien-Ordnerkandidaten (exakt, imdbid, Titel-Fallback)."""
    if not base_path.exists():
        return []

    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(path: Path) -> None:
        key = str(path).lower()
        if key in seen:
            return
        seen.add(key)
        candidates.append(path)

    if folder_name:
        _add(base_path / folder_name)

        # Fallback bei geänderter Jahresangabe im Namen:
        # Suche alle Ordner mit gleicher imdbid.
        imdb_id = _extract_imdb_id(folder_name)
        if imdb_id:
            marker = f"[imdbid-{imdb_id}]"
            for d in base_path.iterdir():
                if d.is_dir() and marker in d.name.lower():
                    _add(d)

    elif title_hint:
        # Nur ohne bekannten Ordner raten – und nur bei exaktem Titel-Treffer,
        # sonst matcht z.B. "The Daily Life of the Immortal King" auf
        # "The Daily Life of a Middle-Aged Online Shopper in Another World".
        title_norm = _normalize_title(title_hint)
        if title_norm:
            for d in base_path.iterdir():
                if d.is_dir() and title_norm in _folder_title_variants(d.name):
                    _add(d)

    else:
        # Ohne jeden Hinweis (z.B. TMP-Verzeichnis) direkt im Basis-Pfad suchen.
        # Nicht bei unbekanntem Titel: sonst durchsucht rglob die ganze Bibliothek
        # und liefert Episoden fremder Serien.
        _add(base_path)

    return candidates


def _resolve_series_dirs_strict(base_path: Path, folder_name: Optional[str]) -> list[Path]:
    """
    Serien-Ordner für sicherheitskritische Operationen (Löschen).

    Im Gegensatz zu _resolve_series_dirs gibt es hier bewusst KEINEN
    Titel-Fallback und KEINEN Rückfall auf das Basisverzeichnis: ohne exakt
    zuordenbaren Ordner wird eine leere Liste geliefert, damit niemals Dateien
    anderer Serien erfasst werden können.
    """
    if not folder_name or not base_path.is_dir():
        return []

    dirs: list[Path] = []
    exact = base_path / folder_name
    if exact.is_dir():
        dirs.append(exact)

    # Fallback nur bei identischer imdbid (z.B. geändertes Jahr im Ordnernamen)
    imdb_id = _extract_imdb_id(folder_name)
    if imdb_id:
        marker = f"[imdbid-{imdb_id}]"
        try:
            for d in base_path.iterdir():
                if d.is_dir() and marker in d.name.lower() and d not in dirs:
                    dirs.append(d)
        except OSError as e:
            log(f"[WARN] Serienordner konnten nicht gelesen werden ({base_path}): {e}")

    return dirs


# ──────────────────────── Initialisierungsfunktionen ────────────────────────


def ensure_aniloader_txt(data_folder: str) -> None:
    """
    Erstellt AniLoader.txt im data/ Ordner, falls sie nicht existiert.
    
    Diese Datei wird vom Tampermonkey-Script verwendet, um Links hinzuzufügen,
    die dann beim Start der Anwendung importiert werden.
    """
    aniloader_txt = Path(data_folder) / "AniLoader.txt"

    if not aniloader_txt.exists():
        try:
            aniloader_txt.touch()
            log("[INIT] AniLoader.txt erstellt")
        except Exception as e:
            log(f"[INIT-ERROR] Konnte AniLoader.txt nicht erstellen: {e}")


# ──────────────────────── Staffel-Zuordnung (Grenze zum Dateisystem) ────────────────────────


class EpisodeTarget(NamedTuple):
    """Wohin eine Folge (Nummerierung der Seite) auf der Platte gehört."""

    base_path: Path               # Serien- bzw. Film-Basispfad
    folder_name: Optional[str]    # Serienordner bzw. Filmordner
    season: int                   # Zielstaffel (0 = Film im Serienordner)
    episode: int                  # Zielfolge
    kind: str                     # 'default' (keine Regel) | 'series' | 'film'
    rule: Optional[dict]


def map_episode(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    season: int,
    episode: int,
    mapping: Optional[Iterable[Dict]] = None,
) -> EpisodeTarget:
    """
    Übersetzt eine Folge der Seite in ihren Ablageort (siehe app/season_mapping.py).

    Ohne passende Regel: exakt das bisherige Verhalten (Serienordner aus der
    DB, gleiche Staffel/Folge, Filme im Film-Basispfad).
    """
    rule = _sm.find_rule(mapping, season, episode)
    if rule is None:
        return EpisodeTarget(Path(get_download_path(cfg, url, season == 0)), folder_name,
                             int(season), int(episode), "default", None)
    if rule.get("target_kind") == _sm.KIND_FILM:
        return EpisodeTarget(Path(get_download_path(cfg, url, True)), rule.get("target_folder"),
                             0, int(episode), "film", rule)
    return EpisodeTarget(Path(get_download_path(cfg, url, False)),
                         rule.get("target_folder") or folder_name,
                         int(rule["target_season"]), _sm.target_episode(rule, episode), "series", rule)


def target_directory(cfg: dict, target: EpisodeTarget) -> Path:
    """Ordner, in dem die Datei einer (übersetzten) Folge liegt."""
    from .config import get_film_naming_mode

    if target.kind == "film":
        return target.base_path / str(target.folder_name)
    series_dir = target.base_path / target.folder_name if target.folder_name else target.base_path
    if target.season == 0:
        return series_dir / ("Season 00" if get_film_naming_mode(cfg) == "jellyfin" else "Filme")
    return series_dir / f"Season {target.season:02d}"


def build_target_filename(
    target: EpisodeTarget,
    title: str,
    language: str,
    ext: str,
    film_naming_mode: str = "local",
) -> str:
    """
    Dateiname am Ziel.

    Eigener Filmordner (Jellyfin-Film): '<Ordnername> <Sprach-Suffix><ext>',
    z. B. 'Dragons - Titel (2010) [imdbid-tt1234567] [Sub].mkv'.
    Sonst wie bisher '<Code> - <Titel> <Sprach-Suffix><ext>' mit Zielnummer.
    """
    if target.kind == "film":
        suffix = get_language_suffix(language)
        return f"{target.folder_name}{' ' + suffix if suffix else ''}{ext}"
    return build_episode_filename(target.season, target.episode, title, language, ext, film_naming_mode)


# ──────────────────────── Pfad-Hilfsfunktionen ────────────────────────


def get_storage_path(
    cfg: dict,
    url: str,
    folder_name: Optional[str] = None,
    season: int = 1,
    is_film: bool = False,
    episode: Optional[int] = None,
    mapping: Optional[Iterable[Dict]] = None,
) -> Path:
    """
    Bestimmt den vollständigen Speicherpfad für eine Episode.

    Lokal-Modus (film_naming_mode='local'):
        {base_path}/{folder_name}/Filme/
    Jellyfin-Modus (film_naming_mode='jellyfin'):
        {base_path}/{folder_name}/Season 00/
    Staffeln:
        {base_path}/{folder_name}/Season {ss}/

    Mit Staffel-Zuordnung (mapping + episode): Zielordner laut Regel.
    """
    if mapping and episode is not None:
        target = map_episode(cfg, url, folder_name, 0 if is_film else season, episode, mapping)
        if target.kind != "default":
            return target_directory(cfg, target)

    from .config import get_film_naming_mode
    base_path = get_download_path(cfg, url, is_film)

    if folder_name:
        series_dir = Path(base_path) / folder_name
    else:
        series_dir = Path(base_path)

    if is_film or season == 0:
        film_naming_mode = get_film_naming_mode(cfg)
        if film_naming_mode == "jellyfin":
            return series_dir / "Season 00"
        return series_dir / "Filme"
    else:
        return series_dir / f"Season {season:02d}"


def find_episode_files(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    season: int,
    episode: int,
    title_hint: Optional[str] = None,
    language: Optional[str] = None,
    min_size_bytes: int = 1_000_000,
    episode_url: Optional[str] = None,
    season_episodes: Optional[Iterable[Dict]] = None,
    mapping: Optional[Iterable[Dict]] = None,
    search_old_location: bool = True,
) -> list[Path]:
    """
    Listet alle vorhandenen Dateien einer Episode – optional nur einer Sprache.

    Staffel-Zuordnung (mapping): Gilt eine Regel, wird zuerst am Ziel gesucht
    (Zielordner/Zielstaffel/Zielnummer bzw. eigener Filmordner), danach – solange
    dort keine andere Folge per Regel liegt – am bisherigen Ort. So wird nichts
    neu geladen, egal ob die Dateien schon umgezogen sind oder nicht.
    season/episode/episode_url bleiben dabei immer in der Nummerierung der Seite.

    Suchstrategie (wie episode_already_downloaded):
        1. folder_name aus DB bekannt → suche in exaktem Unterordner (+ gleiche imdbid)
        2. folder_name unbekannt, title_hint vorhanden → suche in Unterordnern
           mit exakt diesem Serientitel (z.B. "The Rookie (2018)...")
        3. Weder folder_name noch title_hint → suche direkt im Basis-Pfad

    Muster: S01E001 / Film01 / S00E001 (CLI-Original) / S00E01 (Jellyfin-Final)

    Nummern: gesucht wird unter dem Staffel-Index (S02E001) UND – wenn die
    Staffelliste sie kennt – unter der absoluten Nummer der aniworld-Library
    (S02E033). Überschneidungen beider Zählweisen löst SeasonNumbering auf.

    Args:
        language: Wenn gesetzt, werden nur Dateien dieser Sprache zurückgegeben
                  (Zuordnung über das Suffix im Dateinamen).
        episode_url: URL der Folge (liefert den Staffel-Index).
        season_episodes: Episodenliste der Staffel (scraper.get_episodes_for_season).
        mapping: Regeln der Staffel-Zuordnung (season_mapping.get_rules).
        search_old_location: False → nur am Ziel der Regel suchen (Vorschau).
    """
    numbering = SeasonNumbering(season_episodes) if season_episodes else None
    entry = numbering.entry_for(episode_url) if (numbering and episode_url) else None
    if entry is None:
        numbering = None

    matches: list[Path] = []
    target = map_episode(cfg, url, folder_name, season, episode, mapping)
    if target.kind != "default":
        matches = _find_mapped_files(
            cfg, target, episode, title_hint, language, min_size_bytes, episode_url, numbering,
        )
        if not search_old_location or not _sm.old_location_is_free(mapping, folder_name, season, episode):
            return matches

    for f in _find_default_files(
        cfg, url, folder_name, season, episode, title_hint, language,
        min_size_bytes, episode_url, numbering, entry,
    ):
        if f not in matches:
            matches.append(f)
    return matches


def _video_candidates(search_dir: Path):
    """Videodateien eines Ordners, sortiert (Lesefehler werden geloggt)."""
    if not search_dir.is_dir():
        return []
    try:
        entries = sorted(search_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError as e:
        log(f"[WARN] Ordner konnte nicht gelesen werden ({search_dir}): {e}")
        return []
    return [f for f in entries if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS]


def _big_enough(f: Path, min_size_bytes: int) -> bool:
    try:
        return f.stat().st_size >= min_size_bytes
    except OSError:
        return False


def _find_mapped_files(
    cfg: dict,
    target: EpisodeTarget,
    episode: int,
    title_hint: Optional[str],
    language: Optional[str],
    min_size_bytes: int,
    episode_url: Optional[str],
    numbering: Optional["SeasonNumbering"],
) -> list[Path]:
    """Dateien einer Folge am Ziel ihrer Staffel-Zuordnung."""
    matches: list[Path] = []
    if target.kind == "film":
        # Eigener Filmordner enthält genau diesen Film – jede Videodatei zählt,
        # solange ihr Quell-Tag (falls vorhanden) nicht auf eine andere Folge zeigt.
        if not target.folder_name:
            return matches
        for f in _video_candidates(target.base_path / target.folder_name):
            if not _big_enough(f, min_size_bytes):
                continue
            if not _file_belongs_to_episode(f, episode, episode_url, None, number=episode):
                continue
            if language is not None and detect_file_language(f) != language:
                continue
            matches.append(f)
        return matches

    codes = _episode_code_candidates(target.season, target.episode)
    series_dirs = _resolve_series_dirs(
        target.base_path, folder_name=target.folder_name,
        title_hint=None if target.folder_name else title_hint,
    )
    subdirs = _episode_subdirs(target.season)
    for search_dir in (d / sub for d in series_dirs for sub in subdirs):
        for f in _video_candidates(search_dir):
            if not _name_matches_episode(f.stem, codes):
                continue
            # Datei trägt die Zielnummer – der Abgleich mit Quell-Tag/Staffelliste
            # läuft mit der Quellnummer und der ORIGINAL-URL der Seite.
            if not _file_belongs_to_episode(f, episode, episode_url, numbering, number=episode):
                continue
            if not _big_enough(f, min_size_bytes):
                continue
            if language is not None and detect_file_language(f) != language:
                continue
            if f not in matches:
                matches.append(f)
    return matches


def _find_default_files(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    season: int,
    episode: int,
    title_hint: Optional[str],
    language: Optional[str],
    min_size_bytes: int,
    episode_url: Optional[str],
    numbering: Optional["SeasonNumbering"],
    entry: Optional[Dict],
) -> list[Path]:
    """Bisherige Suche: Serienordner/Season ss/SssEeee (bzw. Filme/Season 00)."""
    base_path = Path(get_download_path(cfg, url, season == 0))
    numbers = episode_file_numbers(
        episode, episode_url, entry.get("episode_abs") if entry else None
    )
    codes = [code for n in numbers for code in _episode_code_candidates(season, n)]

    # Mögliche Suchpfade bestimmen (inkl. imdbid-Fallback bei geändertem Jahr im Ordnernamen)
    series_dirs = _resolve_series_dirs(base_path, folder_name=folder_name, title_hint=title_hint)
    search_dirs = [d / sub for d in series_dirs for sub in _episode_subdirs(season)]

    matches: list[Path] = []
    for search_dir in search_dirs:
        if not search_dir.is_dir():
            continue
        try:
            entries = sorted(search_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError as e:
            log(f"[WARN] Ordner konnte nicht gelesen werden ({search_dir}): {e}")
            continue

        for f in entries:
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            if not _name_matches_episode(f.stem, codes):
                continue
            if not _file_belongs_to_episode(f, episode, episode_url, numbering):
                continue
            try:
                if f.stat().st_size < min_size_bytes:
                    continue
            except OSError:
                continue
            if language is not None and detect_file_language(f) != language:
                continue
            if f not in matches:
                matches.append(f)

    return matches


def episode_already_downloaded(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    season: int,
    episode: int,
    title_hint: Optional[str] = None,
    language: Optional[str] = None,
    episode_url: Optional[str] = None,
    season_episodes: Optional[Iterable[Dict]] = None,
    mapping: Optional[Iterable[Dict]] = None,
) -> Optional[Path]:
    """
    Prüft ob eine Episode bereits heruntergeladen wurde – unter neuer UND alter
    Nummer und ggf. am Ziel der Staffel-Zuordnung (siehe find_episode_files).

    Args:
        language: Wenn gesetzt, gilt die Episode nur dann als vorhanden, wenn
                  sie in genau dieser Sprache existiert (inkrementelle Logik
                  für Mehrsprach-Einträge).

    Gibt den Dateipfad zurück falls gefunden, sonst None.
    """
    matches = find_episode_files(
        cfg, url, folder_name, season, episode,
        title_hint=title_hint, language=language,
        episode_url=episode_url, season_episodes=season_episodes, mapping=mapping,
    )
    return matches[0] if matches else None


def _file_belongs_to_episode(
    path: Path,
    episode: int,
    episode_url: Optional[str],
    numbering: Optional["SeasonNumbering"],
    number: Optional[int] = None,
) -> bool:
    """
    Gehört eine Datei, deren Code auf die Folge passt, wirklich zu ihr?

    number: Nummer der Datei in der Zählung der Seite. Standard: aus dem
    Dateinamen. Bei Staffel-Zuordnung trägt die Datei die Zielnummer – dann
    übergibt der Aufrufer die zurückgerechnete Quellnummer.
    """
    if not episode_url:
        return True  # nur eine Nummer bekannt → bisheriges Verhalten
    if number is None:
        number = _file_episode_number(path.stem)
    if number is None:
        return True
    if numbering is not None:
        owner = numbering.owner_of(path, number)
        return owner is not None and _same_episode_url(owner, episode_url)
    # Ohne Staffelliste: eine passende Nummer genügt, solange der Quell-Tag der
    # Datei (falls vorhanden) nicht auf eine andere Folge zeigt.
    source = read_episode_source_url(path)
    return source is None or _same_episode_url(source, episode_url)


def _same_episode_url(a: Optional[str], b: Optional[str]) -> bool:
    key_a, key_b = _episode_url_key(a), _episode_url_key(b)
    if key_a is None or key_b is None:
        return (a or "").rstrip("/") == (b or "").rstrip("/")
    return key_a == key_b


def find_downloaded_file(
    download_path: str,
    season: int,
    episode: int,
    folder_name: Optional[str] = None,
    title_hint: Optional[str] = None,
) -> Optional[Path]:
    """
    Sucht die heruntergeladene Datei nach einem aniworld CLI Download.

    Die aniworld CLI erstellt:
        {download_path}/{Title} ({Year}) [imdbid-{id}]/Season {ss}/{Title} S{ss}E{eee}.mkv
        Für Filme: {Title} S00E{eee}.mkv (wird später zu Film{ff} umbenannt)

    Suchstrategie:
        1. folder_name bekannt → suche nur in diesem Unterordner
        2. title_hint bekannt  → suche in Unterordnern mit exakt diesem Titel
        3. Keine Hinweise      → rglob über alle Unterordner (nur für TMP gedacht)
    """
    base = Path(download_path)
    if not base.exists():
        return None

    if season == 0:
        pattern = f"*S00E{episode:03d}*"  # CLI erstellt S00E001 für Filme
    else:
        pattern = f"*S{season:02d}E{episode:03d}*"

    # Suchbereich einschränken (inkl. imdbid-Fallback bei geändertem Jahr im Ordnernamen)
    search_roots = _resolve_series_dirs(base, folder_name=folder_name, title_hint=title_hint)

    for search_root in search_roots:
        for ext in (".mkv", ".mp4"):
            for f in search_root.rglob(pattern + ext):
                if f.is_file() and not f.name.endswith(".part"):
                    if f.stat().st_size > 1_000_000:
                        return f

    return None


def detect_folder_name(
    download_path: str,
    season: int,
    episode: int,
    title_hint: Optional[str] = None,
) -> Optional[str]:
    """
    Erkennt den von aniworld CLI erstellten Ordnernamen.

    Sucht nach der heruntergeladenen Datei und extrahiert den
    ersten Ordner relativ zum Download-Pfad.

    Returns:
        z.B. "Title (2020) [imdbid-tt1234567]" oder None
    """
    found = find_downloaded_file(download_path, season, episode, title_hint=title_hint)
    if found:
        try:
            rel = found.relative_to(download_path)
            parts = rel.parts
            if len(parts) >= 2:
                return parts[0]  # Erster Ordner = Serien-Ordner
        except ValueError:
            pass
    return None


def sanitize_filename(name: str) -> str:
    """Entfernt für Dateinamen ungültige Zeichen."""
    name = re.sub(r'[<>:"/\\|?*]', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name[:100]


def rename_episode_file(
    found_path: Path,
    season: int,
    episode: int,
    title: str,
    language: str,
    film_naming_mode: str = "local",
) -> Optional[Path]:
    """
    Benennt eine heruntergeladene Episode in das Zielformat um.

    Lokal-Modus:   Film{ff} - {film_title} {lang_suffix}{ext}  (Ordner: Filme/)
    Jellyfin-Modus: S00E{ff} - {film_title} {lang_suffix}{ext}  (Ordner: Season 00/)
    Staffeln:       S{ss}E{eee} - {episode_title} {lang_suffix}{ext}

    Returns:
        Neuen Dateipfad bei Erfolg, None bei Fehler
    """
    ext = found_path.suffix
    parent = found_path.parent

    # Für Filme: Sicherstellen, dass wir im richtigen Ordner sind
    if season == 0:
        target_folder_name = "Season 00" if film_naming_mode == "jellyfin" else "Filme"
        wrong_folder_names = {"Season 00", "Filme"} - {target_folder_name}
        if parent.name in wrong_folder_names:
            series_dir = parent.parent
            target_parent = series_dir / target_folder_name
            target_parent.mkdir(exist_ok=True)
            log(f"[MOVE] Verschiebe Film von '{parent.name}' → '{target_folder_name}'")
        else:
            target_parent = parent
    else:
        target_parent = parent

    # Ziel-Dateiname aufbauen (inkl. Sprach-Suffix)
    new_name = build_episode_filename(season, episode, title, language, ext, film_naming_mode)
    new_path = target_parent / new_name

    # Bereits im Zielformat und richtigem Ordner?
    if found_path == new_path:
        return found_path

    try:
        shutil.move(str(found_path), str(new_path))
        log(f"[RENAME] {found_path.name} → {new_name}")

        # Leeren Quell-Film-Ordner entfernen
        if season == 0 and parent != target_parent:
            try:
                if parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()
                    log(f"[CLEANUP] Leerer Ordner '{parent.name}' entfernt")
            except Exception as e:
                log(f"[WARN] Ordner konnte nicht entfernt werden: {e}")

        return new_path
    except Exception as e:
        log(f"[WARN] Umbenennen fehlgeschlagen: {e}")
        return None


# ──────────────────────── Begleitdateien (Jellyfin) ────────────────────────
#
# Jellyfin legt neben einer Folge "<stem>.mkv" eigene Dateien ab:
#   <stem>.trickplay/            Trickplay-Ordner (Medienpfad-Variante)
#   <stem>-thumb.jpg, <stem>.jpg Vorschau-/Episodenbild
#   <stem>.nfo                   Metadaten
#   <stem>.de.srt, <stem>.mka    Untertitel/Audio
#   metadata/<stem>.jpg          Episodenbild im Season-Ordner
# Beim Umbenennen/Verschieben einer Folge müssen sie mit, sonst verwaisen sie.

_COMPANION_SUBDIRS = ("metadata",)


def _owner_stem(name: str, video_stems: Iterable[str]) -> Optional[str]:
    """
    Längster Videostamm, zu dem ein Eintrag gehört.

    Gehört dazu: Name == Stamm oder Stamm gefolgt von "." bzw. "-".
    "S01E001 - Titel [Sub]-thumb.jpg" gehört deshalb NICHT zu "S01E001 - Titel"
    (danach folgt " ["), und bei "Titel" und "Titel-Teil 2" gewinnt der längere.
    """
    best = None
    for stem in video_stems:
        if name == stem or (name.startswith(stem) and name[len(stem):len(stem) + 1] in (".", "-")):
            if best is None or len(stem) > len(best):
                best = stem
    return best


def companion_files(video: Path) -> List[Path]:
    """Begleitdateien/-ordner einer Videodatei (ohne die Videodatei selbst)."""
    video = Path(video)
    folder = video.parent
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    video_stems = [e.stem for e in entries if e.is_file() and e.suffix.lower() in VIDEO_EXTENSIONS]
    if video.stem not in video_stems:
        video_stems.append(video.stem)

    found: List[Path] = []
    for e in entries:
        if e == video:
            continue
        if e.is_file() and e.suffix.lower() in VIDEO_EXTENSIONS:
            continue  # eigene Folge/Sprachfassung
        if _owner_stem(e.name, video_stems) == video.stem:
            found.append(e)
    for sub in _COMPANION_SUBDIRS:
        sub_dir = folder / sub
        if not sub_dir.is_dir():
            continue
        try:
            for e in sub_dir.iterdir():
                if _owner_stem(e.name, video_stems) == video.stem:
                    found.append(e)
        except OSError:
            continue
    return sorted(found, key=lambda p: str(p).lower())


def companion_target(companion: Path, old_video: Path, new_video: Path) -> Path:
    """Neuer Pfad einer Begleitdatei: neuer Videostamm + gleicher Rest, gleiche Unterordner-Lage."""
    rest = companion.name[len(Path(old_video).stem):]
    new_name = Path(new_video).stem + rest
    if companion.parent != Path(old_video).parent:
        # metadata/<stem>.jpg → <neuer Ordner>/metadata/<neuer stem>.jpg
        return Path(new_video).parent / companion.parent.name / new_name
    return Path(new_video).parent / new_name


def companion_moves(old_video: Path, new_video: Path) -> List[tuple]:
    """[(alt, neu)] aller Begleitdateien für das Umbenennen/Verschieben einer Folge."""
    return [(c, companion_target(c, old_video, new_video)) for c in companion_files(old_video)]


def move_companions(old_video: Path, new_video: Path, moves: Optional[List[tuple]] = None) -> dict:
    """
    Verschiebt Begleitdateien passend zur (bereits verschobenen) Videodatei.

    moves: vorher mit companion_moves ermittelt (nötig, wenn das Video schon
    weg ist – die Zuordnung braucht die Videostämme im alten Ordner).
    Nie überschreiben: existiert das Ziel, bleibt die Datei liegen (Konflikt).
    """
    out: dict = {"moved": [], "conflicts": [], "errors": []}
    for src, dst in (moves if moves is not None else companion_moves(old_video, new_video)):
        if dst.exists():
            out["conflicts"].append({"from": str(src), "to": str(dst)})
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            out["moved"].append({"from": str(src), "to": str(dst)})
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{src}: {e}")
    # Leeren metadata/-Ordner am alten Ort aufräumen
    for sub in _COMPANION_SUBDIRS:
        d = Path(old_video).parent / sub
        try:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return out


def get_free_space_gb(path: str) -> float:
    """Gibt den freien Speicherplatz in GB zurück."""
    try:
        usage = shutil.disk_usage(path)
        return usage.free / (1024 ** 3)
    except Exception:
        return 0.0


def count_episodes_on_disk(
    cfg: dict,
    url: str,
    folder_name: Optional[str],
    mapping: Optional[Iterable[Dict]] = None,
) -> dict:
    """
    Zählt die heruntergeladenen Episoden/Staffeln/Filme auf der Festplatte.

    Mit Staffel-Zuordnung werden auch die Zielordner der Regeln gezählt
    (Staffeln je Ordner getrennt, eigene Filmordner als Filme).

    Returns:
        {"seasons": 2, "episodes": 24, "films": 1, "total_size_mb": 1234.5}
    """
    base_path = Path(get_download_path(cfg, url))
    series_dirs: list[Path] = []
    film_dirs: list[Path] = []
    if folder_name:
        series_dirs.append(base_path / folder_name)
    for rule in mapping or []:
        target_folder = rule.get("target_folder")
        if not target_folder:
            continue
        if rule.get("target_kind") == _sm.KIND_FILM:
            candidate = Path(get_download_path(cfg, url, True)) / target_folder
            if candidate not in film_dirs:
                film_dirs.append(candidate)
        elif base_path / target_folder not in series_dirs:
            series_dirs.append(base_path / target_folder)

    seasons = set()
    episodes = 0
    films = 0
    total_size = 0

    def _video_files(root: Path, recursive: bool):
        if not root.is_dir():
            return
        for f in (root.rglob("*") if recursive else root.iterdir()):
            try:
                if f.is_file() and f.suffix in (".mkv", ".mp4") and f.stat().st_size >= 1_000_000:
                    yield f
            except OSError:
                continue

    for series_dir in series_dirs:
        for f in _video_files(series_dir, recursive=True):
            total_size += f.stat().st_size

            # Staffel/Episode aus Dateinamen extrahieren
            # Matcht: S01E001 (Staffeln, 3-stellig), S00E001 (CLI-Film), S00E01 (Jellyfin-Film, 2-stellig)
            m = re.search(r"S(\d{2})E(\d{2,3})", f.name)
            if m:
                s_num = int(m.group(1))
                if s_num == 0:
                    films += 1
                else:
                    seasons.add((series_dir.name, s_num))
                    episodes += 1
            else:
                # Lokal-Format: Film01, Film02 …
                m = re.search(r"Film(\d{2})", f.name)
                if m:
                    films += 1

    for film_dir in film_dirs:
        langs_seen = False
        for f in _video_files(film_dir, recursive=False):
            total_size += f.stat().st_size
            langs_seen = True
        if langs_seen:
            films += 1  # ein Filmordner = ein Film, egal wie viele Sprachversionen

    return {
        "seasons": len(seasons),
        "episodes": episodes,
        "films": films,
        "total_size_mb": round(total_size / (1024 ** 2), 1),
    }


# ──────────────────────── Ausgelagerte Teile (Re-Export) ────────────────────────
# tmp_files.py und library_tools.py importieren selbst aus diesem Modul. Deshalb
# werden ihre Funktionen erst beim ersten Zugriff geladen (PEP 562) – so klappt
# auch weiterhin ``from app.file_manager import clear_tmp``.
_MOVED = {
    "tmp_files": ("get_tmp_path", "list_tmp_files", "find_single_tmp_video", "clear_tmp",
                  "move_tmp_to_final"),
    "library_tools": ("delete_language_files", "reduce_to_cascade", "migrate_film_naming"),
}
_MOVED_LOOKUP = {name: module for module, names in _MOVED.items() for name in names}


def __getattr__(name: str):
    module = _MOVED_LOOKUP.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    value = getattr(importlib.import_module(f"{__package__}.{module}"), name)
    globals()[name] = value
    return value
