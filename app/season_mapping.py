"""
AniLoader – Staffel-Zuordnung pro Serie.

Serienstream/aniworld sortieren Staffeln manchmal anders als IMDb/Jellyfin.
Beispiel Dragons: bei Serienstream ein Eintrag mit 8 Staffeln, in Jellyfin zwei
Serien ("Die Reiter von Berk" = Staffel 1–2, "Auf zu neuen Ufern" = Staffel 3–8
als Staffel 1–6). Einzelne Filme/Specials sollen in einen eigenen Filmordner.

Grundsatz: INTERN bleibt alles in der Nummerierung der Seite (DB-Stand,
Episoden-Tabelle, fehlende-Deutsch-Liste, URLs, Quell-Tag in der Datei).
Übersetzt wird nur an der Grenze zum Dateisystem (file_manager.map_episode).

Eine Regel (Zeile der Tabelle ``season_mapping``):
    src_season    Staffel auf der Seite (0 = Filme/Specials)
    src_ep_from   erste Folge des Bereichs (NULL = ab Folge 1)
    src_ep_to     letzte Folge des Bereichs (NULL = bis Staffelende)
    target_kind   'series' (Serienordner) | 'film' (eigener Filmordner)
    target_folder Ordnername (NULL = normaler Serienordner der Serie)
    target_season Zielstaffel (nur 'series', >= 1)
    ep_offset     Versatz: Zielfolge = Quellfolge - (src_ep_from or 1) + 1 + ep_offset

Dieses Modul importiert file_manager nur innerhalb von Funktionen –
file_manager selbst nutzt die reinen Regel-Funktionen hier.
"""

import re
import shutil
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .logger import log

KIND_SERIES = "series"
KIND_FILM = "film"
VALID_KINDS = (KIND_SERIES, KIND_FILM)

_RULE_FIELDS = (
    "src_season", "src_ep_from", "src_ep_to", "target_kind",
    "target_folder", "target_season", "ep_offset",
)


# ──────────────────────── Reine Regel-Logik ────────────────────────


def _range_start(rule: Dict) -> int:
    return int(rule.get("src_ep_from") or 1)


def rule_matches(rule: Dict, season: int, episode: int) -> bool:
    """Gilt die Regel für diese Folge (Nummerierung der Seite)?"""
    if int(rule.get("src_season", -1)) != int(season):
        return False
    if int(episode) < _range_start(rule):
        return False
    to = rule.get("src_ep_to")
    return to is None or int(episode) <= int(to)


def find_rule(rules: Optional[Iterable[Dict]], season: int, episode: int) -> Optional[Dict]:
    """Erste passende Regel – Überlappungen verhindert die Validierung."""
    for rule in rules or []:
        if rule_matches(rule, season, episode):
            return rule
    return None


def target_episode(rule: Dict, episode: int) -> int:
    """Zielfolge einer Quellfolge."""
    return int(episode) - _range_start(rule) + 1 + int(rule.get("ep_offset") or 0)


def source_episode(rule: Dict, target_ep: int) -> Optional[int]:
    """Umkehrung von target_episode – None, wenn die Zielfolge nicht aus dieser Regel stammt."""
    src = int(target_ep) - 1 - int(rule.get("ep_offset") or 0) + _range_start(rule)
    return src if rule_matches(rule, rule["src_season"], src) else None


def _same_folder(a: Optional[str], b: Optional[str]) -> bool:
    return (a or "").strip().casefold() == (b or "").strip().casefold()


def target_owner(
    rules: Optional[Iterable[Dict]],
    series_folder: Optional[str],
    season: int,
    episode: int,
) -> Optional[Tuple[int, int]]:
    """
    Welche Quellfolge landet per Regel unter Serienordner/Season ``season``/Folge ``episode``?

    ``series_folder`` ist der tatsächliche Ordnername; Regeln ohne eigenen
    Zielordner zielen auf den normalen Serienordner (``main_folder`` des
    Aufrufers) – deshalb vergleicht der Aufrufer mit ``resolved_folder``.
    """
    for rule in rules or []:
        if rule.get("target_kind") != KIND_SERIES:
            continue
        if int(rule.get("target_season") or 0) != int(season):
            continue
        if not _same_folder(rule.get("_resolved_folder", rule.get("target_folder")), series_folder):
            continue
        src = source_episode(rule, episode)
        if src is not None:
            return int(rule["src_season"]), src
    return None


def resolve_folders(rules: Optional[Iterable[Dict]], main_folder: Optional[str]) -> List[Dict]:
    """Kopie der Regeln mit ``_resolved_folder`` (leerer Zielordner = Serienordner)."""
    out = []
    for rule in rules or []:
        r = dict(rule)
        r["_resolved_folder"] = rule.get("target_folder") or main_folder
        out.append(r)
    return out


def old_location_is_free(
    rules: Optional[Iterable[Dict]],
    main_folder: Optional[str],
    season: int,
    episode: int,
) -> bool:
    """
    Darf am bisherigen Ort (Serienordner/Season ss/SssEeee) nach der Folge gesucht werden?

    Nein, wenn dort per Regel eine ANDERE Quellfolge liegt – sonst gälte z. B.
    s.to S02E001 als vorhanden, nur weil s.to S01E027 als S02E001 abgelegt wurde.
    """
    if int(season) == 0:
        return True  # Season 00/Filme ist nie Ziel einer Serien-Regel (Zielstaffel >= 1)
    owner = target_owner(resolve_folders(rules, main_folder), main_folder, season, episode)
    return owner is None or owner == (int(season), int(episode))


# ──────────────────────── Validierung ────────────────────────


def _to_int(value: Any, field: str, errors: List[str], idx: int, allow_none: bool = True) -> Optional[int]:
    if value is None or value == "":
        if not allow_none:
            errors.append(f"Regel {idx}: '{field}' fehlt")
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        number = int(str(value).strip())
    except (TypeError, ValueError):
        errors.append(f"Regel {idx}: '{field}' ist keine Zahl")
        return None
    return number


def clean_folder_name(name: Any) -> Optional[str]:
    """Ordnername ohne verbotene Zeichen (wie sanitize_filename), leer → None."""
    from .file_manager import sanitize_filename

    text = sanitize_filename(str(name or "")).strip().rstrip(". ")
    if not text or text in (".", ".."):
        return None
    return text


def validate_rules(raw_rules: Any) -> Tuple[List[Dict], List[str]]:
    """
    Prüft und normalisiert Regeln aus der API.

    Returns:
        (normalisierte Regeln, Fehlermeldungen) – nur ohne Fehler speichern.
    """
    errors: List[str] = []
    if raw_rules is None:
        raw_rules = []
    if not isinstance(raw_rules, list):
        return [], ["'rules' muss eine Liste sein"]

    rules: List[Dict] = []
    for idx, raw in enumerate(raw_rules, start=1):
        if not isinstance(raw, dict):
            errors.append(f"Regel {idx}: ungültiges Format")
            continue
        n_err = len(errors)
        kind = str(raw.get("target_kind") or KIND_SERIES).strip().lower()
        if kind not in VALID_KINDS:
            errors.append(f"Regel {idx}: Art muss 'series' oder 'film' sein")

        src_season = _to_int(raw.get("src_season"), "Quell-Staffel", errors, idx, allow_none=False)
        ep_from = _to_int(raw.get("src_ep_from"), "Folge von", errors, idx)
        ep_to = _to_int(raw.get("src_ep_to"), "Folge bis", errors, idx)
        target_season = _to_int(raw.get("target_season"), "Ziel-Staffel", errors, idx)
        offset = _to_int(raw.get("ep_offset"), "Versatz", errors, idx) or 0

        raw_folder = raw.get("target_folder")
        folder = clean_folder_name(raw_folder)
        if raw_folder not in (None, "") and folder is None:
            errors.append(f"Regel {idx}: Zielordner ist ungültig")

        if src_season is not None and src_season < 0:
            errors.append(f"Regel {idx}: Quell-Staffel muss >= 0 sein")
        if ep_from is not None and ep_from < 1:
            errors.append(f"Regel {idx}: 'Folge von' muss >= 1 sein")
        if ep_to is not None and ep_to < 1:
            errors.append(f"Regel {idx}: 'Folge bis' muss >= 1 sein")
        if ep_from is not None and ep_to is not None and ep_to < ep_from:
            errors.append(f"Regel {idx}: 'Folge bis' liegt vor 'Folge von'")
        if offset < 0:
            errors.append(f"Regel {idx}: Versatz darf nicht negativ sein")

        if kind == KIND_SERIES:
            if target_season is None or target_season < 1:
                errors.append(f"Regel {idx}: Ziel-Staffel muss >= 1 sein")
        elif kind == KIND_FILM:
            if not folder:
                errors.append(f"Regel {idx}: Film braucht einen Zielordner im Film-Pfad")
            # Ein Filmordner enthält genau einen Film → genau eine Quellfolge
            if ep_from is None and ep_to is None:
                errors.append(f"Regel {idx}: Film braucht die Nummer des Films/Specials ('Folge von')")
            elif ep_from is None:
                ep_from = ep_to
            elif ep_to is None:
                ep_to = ep_from
            if ep_from is not None and ep_to is not None and ep_from != ep_to:
                errors.append(f"Regel {idx}: Film-Regel gilt für genau eine Folge ('von' = 'bis')")
            target_season = None
            offset = 0

        if len(errors) > n_err:
            continue
        rules.append({
            "src_season": src_season,
            "src_ep_from": ep_from,
            "src_ep_to": ep_to,
            "target_kind": kind,
            "target_folder": folder,
            "target_season": target_season,
            "ep_offset": offset,
        })

    errors.extend(_overlap_errors(rules))
    return rules, errors


def _overlaps(a_from: int, a_to: Optional[int], b_from: int, b_to: Optional[int]) -> bool:
    a_end = a_to if a_to is not None else float("inf")
    b_end = b_to if b_to is not None else float("inf")
    return a_from <= b_end and b_from <= a_end


def _label(rule: Dict) -> str:
    rng = ""
    if rule.get("src_ep_from") or rule.get("src_ep_to"):
        rng = f" Folge {rule.get('src_ep_from') or 1}–{rule.get('src_ep_to') or '…'}"
    return f"Staffel {rule['src_season']}{rng}"


def _overlap_errors(rules: List[Dict]) -> List[str]:
    errors: List[str] = []
    for i, a in enumerate(rules):
        for b in rules[i + 1:]:
            # 1. Quellbereiche dürfen sich nicht überschneiden
            if a["src_season"] == b["src_season"] and _overlaps(
                _range_start(a), a.get("src_ep_to"), _range_start(b), b.get("src_ep_to")
            ):
                errors.append(f"Überlappende Quellbereiche: {_label(a)} und {_label(b)}")
                continue
            # 2. Zwei Filme nicht in denselben Filmordner
            if a["target_kind"] == b["target_kind"] == KIND_FILM and _same_folder(
                a["target_folder"], b["target_folder"]
            ):
                errors.append(f"Zwei Filme im selben Ordner: '{a['target_folder']}'")
                continue
            # 3. Zielbereiche in derselben Zielstaffel dürfen sich nicht überschneiden
            if (
                a["target_kind"] == b["target_kind"] == KIND_SERIES
                and a["target_season"] == b["target_season"]
                and _same_folder(a["target_folder"], b["target_folder"])
            ):
                a_from = 1 + a["ep_offset"]
                b_from = 1 + b["ep_offset"]
                a_to = None if a.get("src_ep_to") is None else a["src_ep_to"] - _range_start(a) + a_from
                b_to = None if b.get("src_ep_to") is None else b["src_ep_to"] - _range_start(b) + b_from
                if _overlaps(a_from, a_to, b_from, b_to):
                    errors.append(
                        f"{_label(a)} und {_label(b)} landen auf denselben Zielfolgen "
                        f"(Ziel-Staffel {a['target_season']}) – Versatz anpassen"
                    )
    return errors


# ──────────────────────── Datenbank ────────────────────────


def _connect(data_folder: str):
    from .database import _connect as db_connect
    return db_connect(data_folder)


def get_rules(data_folder: str, anime_id: int) -> List[Dict]:
    """Regeln einer Serie, sortiert nach Quell-Staffel/-Folge. Fehler → leere Liste."""
    from .database import _get_db_path

    if not Path(_get_db_path(data_folder)).is_file():
        return []  # keine Datenbank anlegen, nur weil gelesen wird
    try:
        conn = _connect(data_folder)
        try:
            rows = conn.execute(
                "SELECT * FROM season_mapping WHERE anime_id = ? "
                "ORDER BY src_season, COALESCE(src_ep_from, 1), id",
                (int(anime_id),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 – fehlende Tabelle o. Ä. darf keinen Download stoppen
        log(f"[MAPPING-ERROR] Staffel-Zuordnung konnte nicht gelesen werden: {e}")
        return []


def set_rules(data_folder: str, anime_id: int, rules: List[Dict]) -> List[Dict]:
    """Ersetzt alle Regeln einer Serie (bereits validiert) in einer Transaktion."""
    conn = _connect(data_folder)
    try:
        conn.execute("DELETE FROM season_mapping WHERE anime_id = ?", (int(anime_id),))
        for r in rules:
            conn.execute(
                "INSERT INTO season_mapping (anime_id, src_season, src_ep_from, src_ep_to, "
                "target_folder, target_season, ep_offset, target_kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (int(anime_id), r["src_season"], r.get("src_ep_from"), r.get("src_ep_to"),
                 r.get("target_folder"), r.get("target_season"), int(r.get("ep_offset") or 0),
                 r.get("target_kind") or KIND_SERIES),
            )
        conn.commit()
    finally:
        conn.close()
    return get_rules(data_folder, anime_id)


def rules_for(data_folder: str, anime: Dict) -> List[Dict]:
    """Regeln einer Serie, im anime-Dict zwischengespeichert (ein DB-Zugriff pro Lauf und Serie)."""
    cached = anime.get("_season_mapping")
    if cached is None:
        cached = get_rules(data_folder, anime["id"]) if anime.get("id") is not None else []
        anime["_season_mapping"] = cached
    return cached


def describe_rule(rule: Dict) -> str:
    """Kurzbeschreibung für das Log."""
    if rule.get("target_kind") == KIND_FILM:
        return f"{_label(rule)} → Film '{rule.get('target_folder')}'"
    folder = rule.get("target_folder") or "Serienordner"
    return f"{_label(rule)} → '{folder}' Staffel {rule.get('target_season')} (Versatz {rule.get('ep_offset') or 0})"


# ──────────────────────── Vorschau und Umzug ────────────────────────


def _raw_title(stem: str) -> str:
    """Titel im Originalwortlaut ("S03E001 - Titel [Sub]" → "Titel")."""
    from .file_manager import _RE_EPISODE_CODE_PARTS, _SUFFIX_LOOKUP

    m = _RE_EPISODE_CODE_PARTS.search(stem)
    rest = stem[m.end():] if m else ""
    rest = rest.rstrip()
    for suffix, _lang in _SUFFIX_LOOKUP:
        if rest.endswith(suffix):
            rest = rest[: -len(suffix)]
            break
    return rest.strip().lstrip("-_.").strip()


def _scan_season_numbers(series_dir: Path) -> List[Tuple[int, int]]:
    """(Staffel, Folge) aller Episodendateien eines Serienordners laut Dateiname."""
    from .file_manager import VIDEO_EXTENSIONS, _episode_group_key

    found: List[Tuple[int, int]] = []
    if not series_dir.is_dir():
        return found
    try:
        subdirs = [d for d in series_dir.iterdir()
                   if d.is_dir() and (d.name.lower().startswith("season ") or d.name.lower() == "filme")]
    except OSError:
        return found
    for sub in subdirs:
        try:
            files = list(sub.iterdir())
        except OSError:
            continue
        for f in files:
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            key = _episode_group_key(f.stem)
            if key is None:
                continue
            found.append((0, key[1]) if key[0] == "film" else (key[1], key[2]))
    return found


def known_source_episodes(cfg: dict, data_folder: str, anime: Dict, rules: List[Dict]) -> Dict[Tuple[int, int], Optional[str]]:
    """
    Alle bekannten Quellfolgen (Nummerierung der Seite) → Episoden-URL (falls bekannt).

    Quellen: Episoden-Tabelle, Dateien am bisherigen Ort, Dateien an den Zielen
    der Regeln (zurückgerechnet) und begrenzte Regelbereiche. Es wird nichts
    von der Seite geladen – die Vorschau soll schnell und offline gehen.
    """
    from . import episodes as episodes_db
    from . import file_manager as fm

    get_download_path = fm.get_download_path  # über fm, damit Tests den Pfad umbiegen können
    main_folder = anime.get("folder_name")
    resolved = resolve_folders(rules, main_folder)
    known: Dict[Tuple[int, int], Optional[str]] = {}

    try:
        for row in episodes_db.list_for_anime(data_folder, anime["id"]):
            key = (int(row["season"]), int(row["episode"]))
            if row.get("url") or key not in known:
                known[key] = row.get("url") or known.get(key)
    except Exception as e:  # noqa: BLE001
        log(f"[MAPPING] Episoden-Tabelle nicht lesbar: {e}")

    url = anime["url"]
    if main_folder:
        for is_film in (False, True):
            series_dir = Path(get_download_path(cfg, url, is_film)) / main_folder
            for season, ep in _scan_season_numbers(series_dir):
                # Liegt hier per Regel eine andere Folge, ist das keine Quellnummer
                if season and target_owner(resolved, main_folder, season, ep) not in (None, (season, ep)):
                    continue
                known.setdefault((season, ep), None)

    series_base = Path(get_download_path(cfg, url, False))
    for rule in resolved:
        if rule["target_kind"] == KIND_FILM:
            known.setdefault((rule["src_season"], _range_start(rule)), None)
            continue
        if rule.get("src_ep_to") is not None:
            for ep in range(_range_start(rule), int(rule["src_ep_to"]) + 1):
                known.setdefault((rule["src_season"], ep), None)
        folder = rule["_resolved_folder"]
        if folder:
            season_dir_root = series_base / folder
            for season, ep in _scan_season_numbers(season_dir_root):
                if season != rule["target_season"]:
                    continue
                src = source_episode(rule, ep)
                if src is not None:
                    known.setdefault((rule["src_season"], src), None)
    return known


def _episode_code(season: int, episode: int) -> str:
    return f"S{season:02d}E{episode:03d}" if season else f"Film {episode:02d}"


def preview(cfg: dict, data_folder: str, anime: Dict, rules: List[Dict]) -> Dict[str, Any]:
    """
    Für jede bekannte Quellfolge: wohin sie gehört und wo die Dateien gerade liegen.

    Status pro Zeile:
        target     – Datei liegt bereits am Ziel
        old        – Datei liegt noch am alten Ort (→ "Vorhandene Dateien umziehen")
        missing    – keine Datei gefunden
        unchanged  – keine Regel, Ablage wie bisher
    """
    from . import file_manager as fm

    url = anime["url"]
    folder = anime.get("folder_name")
    rows: List[Dict[str, Any]] = []
    target_keys: Dict[Tuple[str, int, int], List[str]] = {}

    for (season, episode), ep_url in sorted(known_source_episodes(cfg, data_folder, anime, rules).items()):
        target = fm.map_episode(cfg, url, folder, season, episode, rules)
        tdir = fm.target_directory(cfg, target)
        row: Dict[str, Any] = {
            "season": season,
            "episode": episode,
            "source": _episode_code(season, episode),
            "url": ep_url,
            "mapped": target.kind != "default",
            "kind": target.kind,
            "target_dir": str(tdir),
            "target_label": _target_label(target),
            "files_target": [],
            "files_old": [],
            "conflict": None,
        }
        key_ep = target.episode if target.kind != "film" else 0
        key = (str(tdir).casefold(), target.season if target.kind != "film" else 0, key_ep)
        target_keys.setdefault(key, []).append(row["source"])

        found_target = fm.find_episode_files(
            cfg, url, folder, season, episode, episode_url=ep_url,
            mapping=rules, search_old_location=False,
        )
        row["files_target"] = [str(p) for p in found_target]
        if target.kind != "default" and old_location_is_free(rules, folder, season, episode):
            old = fm.find_episode_files(cfg, url, folder, season, episode, episode_url=ep_url)
            row["files_old"] = [str(p) for p in old if p not in found_target]

        if target.kind == "default":
            row["status"] = "unchanged"
        elif row["files_target"]:
            row["status"] = "target"
        elif row["files_old"]:
            row["status"] = "old"
        else:
            row["status"] = "missing"
        rows.append(row)

    for sources in target_keys.values():
        if len(sources) > 1:
            msg = f"Gleiches Ziel für {', '.join(sources)}"
            for row in rows:
                if row["source"] in sources:
                    row["conflict"] = msg

    summary = {
        "mapped": sum(1 for r in rows if r["mapped"]),
        "target": sum(1 for r in rows if r["status"] == "target"),
        "old": sum(1 for r in rows if r["status"] == "old"),
        "missing": sum(1 for r in rows if r["status"] == "missing"),
        "unchanged": sum(1 for r in rows if r["status"] == "unchanged"),
        "conflicts": sum(1 for r in rows if r["conflict"]),
    }
    return {"rows": rows, "summary": summary}


def _target_label(target) -> str:
    if target.kind == "film":
        return f"Film: {target.folder_name}"
    folder = target.folder_name or "(Serienordner)"
    if target.season == 0:
        return f"{folder} / Filme {target.episode:02d}"
    return f"{folder} / Season {target.season:02d} / S{target.season:02d}E{target.episode:03d}"


# Jellyfin-Dateien auf Staffel-Ebene (keine Folge): dürfen mit dem alten Season-Ordner weg
_RE_SEASON_LEVEL = re.compile(
    r"(?i)^(season\.nfo|(folder|poster|banner|fanart|landscape|backdrop\d*|clearart|clearlogo|logo|thumb|"
    r"season\d*(-poster|-banner|-landscape|-fanart)?)\.(jpe?g|png|webp|gif|tbn))$"
)


def _is_empty_tree(path: Path) -> bool:
    """Ordner ohne eine einzige Datei (auch nicht in Unterordnern)."""
    try:
        return not any(p.is_file() for p in path.rglob("*"))
    except OSError:
        return False


def _plan_old_dir(old_dir: Path, gone: set, target_dirs: set) -> Dict[str, Any]:
    """
    Was passiert mit einem alten Season-/Filme-Ordner, wenn ``gone`` (Pfade) weg sind?

    Ergebnis: {"dir", "action": "remove"|"keep", "reason", "take": [(alt, neu)], "delete": [Pfad]}
      * remove – nur noch Jellyfin-Staffeldateien, leere metadata/ bzw. leere .trickplay-Reste.
        Staffelbilder/-nfo wandern ins Ziel, wenn alle Folgen in GENAU EINEN Ziel-Season-Ordner
        gingen und sie dort fehlen; sonst werden sie mit dem Ordner gelöscht.
      * keep – es liegt noch ein Video oder eine unbekannte Datei darin.
    """
    from .file_manager import VIDEO_EXTENSIONS

    plan: Dict[str, Any] = {"dir": str(old_dir), "action": "keep", "reason": "", "take": [], "delete": []}
    try:
        entries = [e for e in old_dir.iterdir() if str(e) not in gone]
    except OSError as e:
        plan["reason"] = f"nicht lesbar: {e}"
        return plan

    single_target = next(iter(target_dirs)) if len(target_dirs) == 1 else None
    if single_target is not None and not re.match(r"(?i)^season \d+$", single_target.name):
        single_target = None  # z. B. eigener Filmordner – Staffelbilder passen dort nicht hin

    unknown: List[str] = []
    for e in entries:
        if e.is_file():
            if e.suffix.lower() in VIDEO_EXTENSIONS:
                unknown.append(f"Video {e.name}")
            elif _RE_SEASON_LEVEL.match(e.name):
                dst = single_target / e.name if single_target is not None else None
                if dst is not None and not dst.exists():
                    plan["take"].append((e, dst))
                else:
                    plan["delete"].append(e)
            else:
                unknown.append(e.name)
        elif e.is_dir():
            if e.name.lower() == "metadata":
                rest = [m for m in e.rglob("*") if m.is_file() and str(m) not in gone]
                if all(_RE_SEASON_LEVEL.match(m.name) for m in rest):
                    plan["delete"].append(e)
                else:
                    unknown.append(f"metadata/ ({len(rest)} Datei(en))")
            elif e.name.lower().endswith(".trickplay") and _is_empty_tree(e):
                plan["delete"].append(e)
            else:
                unknown.append(f"{e.name}/")
    if unknown:
        shown = ", ".join(unknown[:5]) + (" …" if len(unknown) > 5 else "")
        plan["reason"] = f"enthält noch: {shown}"
    else:
        plan["action"] = "remove"
    return plan


def apply(cfg: dict, data_folder: str, anime: Dict, rules: List[Dict], dry_run: bool = True) -> Dict[str, Any]:
    """
    Verschiebt vorhandene Dateien vom alten Ort an das Ziel der Zuordnung.

    Sicherheitsregeln:
      * nur Folgen mit Regel, deren alter Ort nicht selbst Ziel einer anderen Folge ist,
      * nie überschreiben: existiert die Zieldatei oder liegt am Ziel schon
        dieselbe Sprache, bleibt die alte Datei liegen (wird gemeldet),
      * Jellyfin-Begleitdateien (Trickplay, Vorschaubilder, nfo, Untertitel,
        metadata/<stem>.*) ziehen mit und werden passend umbenannt; existiert
        ihr Ziel schon, bleiben sie liegen (Konflikt),
      * alte Season-/Filme-Ordner werden gelöscht, wenn nur noch
        Jellyfin-Staffeldateien darin liegen (siehe _plan_old_dir), sonst
        bleiben sie und der Grund wird gemeldet.
    """
    from . import episodes as episodes_db
    from . import file_manager as fm
    from .config import get_film_naming_mode

    url = anime["url"]
    folder = anime.get("folder_name")
    film_naming_mode = get_film_naming_mode(cfg)
    result: Dict[str, Any] = {
        "dry_run": dry_run, "moved": [], "skipped": [], "errors": [],
        "companion_conflicts": [], "removed_dirs": [], "kept_dirs": [],
    }
    gone: set = set()                       # Pfade, die (geplant) den alten Ordner verlassen
    targets_by_dir: Dict[Path, set] = {}    # alter Ordner → Ziel-Ordner
    prefix = "[MAPPING-PROBE]" if dry_run else "[MAPPING]"

    for row in preview(cfg, data_folder, anime, rules)["rows"]:
        if not row["mapped"] or not row["files_old"]:
            continue
        season, episode = row["season"], row["episode"]
        target = fm.map_episode(cfg, url, folder, season, episode, rules)
        tdir = fm.target_directory(cfg, target)
        present_langs = {fm.detect_file_language(p) for p in row["files_target"]}

        for old in row["files_old"]:
            src = Path(old)
            language = fm.detect_file_language(src)
            new_name = fm.build_target_filename(
                target, _raw_title(src.stem), language, src.suffix, film_naming_mode
            )
            dst = tdir / new_name
            if language in present_langs or dst.exists():
                result["skipped"].append({"from": str(src), "to": str(dst),
                                          "reason": "Am Ziel liegt diese Sprache bereits"})
                continue

            # Begleitdateien VOR dem Verschieben bestimmen (brauchen die Videostämme im alten Ordner)
            companions = fm.companion_moves(src, dst)
            planned = [{"from": str(c), "to": str(t)} for c, t in companions if not t.exists()]
            conflicts = [{"from": str(c), "to": str(t)} for c, t in companions if t.exists()]
            entry = {"from": str(src), "to": str(dst), "companions": planned}
            targets_by_dir.setdefault(src.parent, set()).add(tdir)
            result["companion_conflicts"].extend(conflicts)
            present_langs.add(language)

            if dry_run:
                result["moved"].append(entry)
                gone.add(str(src))
                gone.update(c["from"] for c in planned)
                continue
            try:
                tdir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                gone.add(str(src))
                comp = fm.move_companions(src, dst, companions)
                entry["companions"] = comp["moved"]
                gone.update(c["from"] for c in comp["moved"])
                result["errors"].extend(comp["errors"])
                result["moved"].append(entry)
                log(f"{prefix} {anime.get('title')}: {src.parent.name}/{src.name} → {tdir.name}/{dst.name}"
                    + (f" (+{len(comp['moved'])} Begleitdatei(en))" if comp["moved"] else ""))
                for c in comp["conflicts"]:
                    log(f"[MAPPING-WARN] Begleitdatei bleibt liegen, Ziel existiert: {c['to']}")
                episodes_db.record_present(data_folder, anime["id"], season, episode,
                                           language, row.get("url"), dst)
            except Exception as e:  # noqa: BLE001
                present_langs.discard(language)
                result["errors"].append(f"{src}: {e}")
                log(f"[MAPPING-ERROR] {src} → {dst}: {e}")

    # Alte Season-/Filme-Ordner: löschen, wenn nur noch Jellyfin-Staffeldateien übrig sind
    for old_dir in sorted(targets_by_dir, key=lambda p: str(p).lower()):
        if not old_dir.is_dir() or not re.match(r"(?i)^(season \d+|filme)$", old_dir.name):
            continue
        plan = _plan_old_dir(old_dir, gone, targets_by_dir[old_dir])
        info = {"dir": plan["dir"], "reason": plan["reason"],
                "take": [{"from": str(a), "to": str(b)} for a, b in plan["take"]],
                "delete": [str(p) for p in plan["delete"]]}
        if plan["action"] != "remove":
            result["kept_dirs"].append(info)
            if not dry_run:
                log(f"[MAPPING] Alter Ordner bleibt: {old_dir.parent.name}/{old_dir.name} – {plan['reason']}")
            continue
        if dry_run:
            result["removed_dirs"].append(info)
            continue
        try:
            for a, b in plan["take"]:
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(a), str(b))
            shutil.rmtree(old_dir)
            result["removed_dirs"].append(info)
            log(f"[MAPPING] Alter Ordner gelöscht: {old_dir.parent.name}/{old_dir.name}"
                + (f" ({len(plan['take'])} Staffelbild(er) übernommen)" if plan["take"] else ""))
        except Exception as e:  # noqa: BLE001
            result["errors"].append(f"{old_dir}: {e}")
            log(f"[MAPPING-ERROR] Ordner {old_dir} konnte nicht gelöscht werden: {e}")

    if not dry_run:
        n_comp = sum(len(m.get("companions", [])) for m in result["moved"])
        log(f"[MAPPING] {anime.get('title')}: {len(result['moved'])} Datei(en) umgezogen "
            f"(+{n_comp} Begleitdatei(en)), {len(result['skipped'])} übersprungen, "
            f"{len(result['removed_dirs'])} alte(r) Ordner gelöscht, {len(result['errors'])} Fehler")
    return result
