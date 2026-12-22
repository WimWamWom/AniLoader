"""
AniLoader – Download-Orchestrierung.

Status des laufenden Downloads, Start/Stop, der Download einer einzelnen
Folge (_download_episode) und der Worker-Thread.

Ausgelagert:
  - app/aniworld_cli.py      – aniworld-CLI als Unterprozess
  - app/download_modes.py    – die Modi (default, german, new, check, …)
  - app/download_queue.py    – Warteschlange (hier re-exportiert)
"""

import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import database as db
from . import episodes as episodes_db
from . import scraper
from .aniworld_cli import (  # noqa: F401 – ResourceExhaustedError/_parse_… auch für download_modes
    ResourceExhaustedError,
    _parse_season_episode_from_url,
    _run_aniworld_download,
)
from .config import (
    get_data_folder,
    get_download_path,
    get_film_naming_mode,
    load_config,
    min_duration_seconds_for,
    normalize_language_list,
    sort_languages_by_priority,
)
from .file_manager import (
    build_target_filename,
    detect_file_language,
    episode_already_downloaded,
    find_downloaded_file,
    get_free_space_gb,
    get_storage_path,
    map_episode,
)
from .season_mapping import describe_rule, rules_for
from .media_probe import (
    duration_problem,
    move_source_url_out_of_comment,
    probe_duration_seconds,
)
from .tmp_files import (
    clear_tmp,
    find_single_tmp_video,
    get_tmp_path,
    list_tmp_files,
    move_tmp_to_final,
)
from .logger import debug, log, start_new_run

# ──────────────────────── Status-Tracking ────────────────────────

status: Dict = {
    "status": "idle",  # idle | running | stopping | finished
    "mode": None,
    "current_title": None,
    "current_id": None,
    "current_url": None,
    "current_season": None,
    "current_episode": None,
    "current_is_film": False,
    "total_seasons": 0,
    "total_episodes_in_season": 0,
    "total_episodes_overall": 0,
    "completed_episodes_overall": 0,
    "started_at": None,
    "series_started_at": None,
    "episode_started_at": None,
    "progress": {
        "total_series": 0,
        "completed_series": 0,
        "current_series_index": 0,
        "downloaded_episodes": 0,
        "skipped_episodes": 0,
        "failed_episodes": 0,
    },
}

_download_lock = threading.Lock()
_status_lock = threading.Lock()
_download_thread: Optional[threading.Thread] = None
_last_result_lock = threading.Lock()
_last_run_result: Dict[str, Any] = {
    "mode": None,
    "finished_at": None,
    "result": {"downloaded": [], "failed": []},
}

# Trennlinie um den Serien-Banner. Feste Breite mit ─ statt einer Reihe von "="
# in Titellänge: so erkennt der Web-Log-View sie als Trennlinie und stylt sie
# dezent, statt 130 Zeichen "=" als normale Logzeile zu rendern.
_LOG_SEPARATOR = "─" * 72


def _normalize_language_list(languages: List[str]) -> List[str]:
    """Normalisiert Sprachliste und entfernt Duplikate, Reihenfolge bleibt erhalten."""
    return normalize_language_list(languages or [])


def _resolve_target_languages(
    cfg: dict,
    anime: Dict,
    force_languages: Optional[List[str]] = None,
) -> tuple[List[str], bool]:
    """
    Bestimmt die Zielsprachen für einen Eintrag.

    Returns:
        (Sprachliste, multi_mode)

        multi_mode=True  → Der Eintrag hat eine eigene Sprachauswahl in der DB.
                           ALLE dieser Sprachen werden geladen (nacheinander).
        multi_mode=False → Keine eigene Auswahl: globale Prioritäts-Kaskade,
                           die erste erfolgreiche Sprache gewinnt (Alt-Verhalten).
    """
    if force_languages:
        return _normalize_language_list(force_languages), False

    entry_languages = db.parse_languages(anime.get("languages"))
    if entry_languages:
        # Nach globaler Priorität sortieren → German Dub zuerst
        return sort_languages_by_priority(entry_languages, cfg), True

    cascade = cfg.get("languages") or ["German Dub", "German Sub", "English Sub", "English Dub"]
    return _normalize_language_list(cascade), False


def get_status() -> Dict:
    """Gibt den aktuellen Download-Status zurück."""
    with _status_lock:
        return status.copy()


def get_last_run_result() -> Dict[str, Any]:
    """Gibt das strukturierte Ergebnis des zuletzt beendeten Laufs zurück."""
    with _last_result_lock:
        return deepcopy(_last_run_result)


def is_running() -> bool:
    with _status_lock:
        return status["status"] in ("running", "stopping")


def request_stop() -> bool:
    """Fordert einen graceful Stop an (nach aktuellem Episode-Download) und leert die Warteschlange."""
    with _status_lock:
        stopped = status["status"] == "running"
        if stopped:
            status["status"] = "stopping"
            log("[DOWNLOAD] Stop angefordert – wird nach aktuellem Download gestoppt")
    # Stop heißt „alles anhalten“ – eingereihte Aufträge nicht mehr starten
    clear_queue()
    return stopped


def _check_stop() -> bool:
    """Prüft ob ein Stop angefordert wurde."""
    with _status_lock:
        return status["status"] == "stopping"


def _reset_status():
    with _status_lock:
        status["status"] = "idle"
        status["mode"] = None
        status["current_title"] = None
        status["current_id"] = None
        status["current_url"] = None
        status["current_season"] = None
        status["current_episode"] = None
        status["current_is_film"] = False
        status["total_seasons"] = 0
        status["total_episodes_in_season"] = 0
        status["total_episodes_overall"] = 0
        status["completed_episodes_overall"] = 0
        status["started_at"] = None
        status["series_started_at"] = None
        status["episode_started_at"] = None
        status["progress"] = {
            "total_series": 0,
            "completed_series": 0,
            "current_series_index": 0,
            "downloaded_episodes": 0,
            "skipped_episodes": 0,
            "failed_episodes": 0,
        }


def _select_language(
    available_languages: List[str], preferred_languages: List[str]
) -> Optional[str]:
    """Wählt die beste verfügbare Sprache basierend auf Priorität."""
    for lang in preferred_languages:
        if lang in available_languages:
            return lang
    return None


def _resolve_target_dir(
    cfg: dict,
    data_folder: str,
    anime: Dict,
    found: Path,
    tmp_path: Path,
    season: int,
    is_film: bool,
    episode: Optional[int] = None,
    mapping: Optional[List[Dict]] = None,
):
    """
    Bestimmt den finalen Zielordner für eine aus TMP kommende Datei.

    Der Serien-Ordnername wird aus dem TMP-Pfad abgeleitet (zuverlässig, kein
    Raten) und beim ersten Download in der DB gespeichert. Mit Staffel-Zuordnung
    (mapping + episode) gilt der Zielordner der passenden Regel.
    """
    try:
        rel = found.relative_to(tmp_path)
        parts = rel.parts
        detected_folder = parts[0] if len(parts) >= 2 else None
    except ValueError:
        detected_folder = None

    existing_folder = anime.get("folder_name")

    # DB-Ordnername initial speichern, wenn noch nicht bekannt
    if not existing_folder and detected_folder:
        db.update_anime(data_folder, anime["id"], folder_name=detected_folder)
        anime["folder_name"] = detected_folder
        log(f"[DB] Ordnername gespeichert: {detected_folder}")

    # Finaler Zielordner: DB-Ordnername hat Vorrang vor erkanntem (verhindert Ordner-Drift)
    final_folder = existing_folder or detected_folder
    return get_storage_path(
        cfg,
        anime["url"],
        folder_name=final_folder,
        season=season,
        is_film=is_film,
        episode=episode,
        mapping=mapping,
    )


def _find_tmp_fallback(
    tmp_path: Path, season: int, episode_num: int, episode_url: str, ep_label: str
) -> Optional[Path]:
    """Sucht die Download-Datei, wenn sie nicht unter der erwarteten Nummer liegt.

    AniLoader nummeriert pro Staffel ab 1 und verlangt das auch von der CLI
    (ANIWORLD_SEASON_EPISODE_NUMBERS=1). Eine CLI-Version, die die Variable nicht
    kennt, benennt absolut (z. B. S02E033) – dann passt das Suchmuster nicht,
    obwohl die Datei korrekt heruntergeladen wurde.
    """
    parsed = _parse_season_episode_from_url(episode_url)
    if parsed and parsed != (season, episode_num):
        url_season, url_episode = parsed
        found = find_downloaded_file(str(tmp_path), url_season, url_episode)
        if found:
            log(
                f"[TMP] {ep_label} – aniworld hat nach Staffel-Index benannt "
                f"(S{url_season:02d}E{url_episode:03d}): {found.name}"
            )
            return found

    found = find_single_tmp_video(tmp_path)
    if found:
        log(f"[TMP] {ep_label} – einzige Videodatei im TMP übernommen: {found.name}")
    return found


def _log_tmp_contents(tmp_path: Path) -> None:
    """Schreibt den TMP-Inhalt ins Log, damit ein Fehlschlag nachvollziehbar ist."""
    entries = list_tmp_files(tmp_path)
    if not entries:
        log(f"[TMP] Inhalt von {tmp_path}: leer – aniworld hat keine Datei abgelegt")
        return
    log(f"[TMP] Inhalt von {tmp_path}:")
    for rel, size in entries:
        size_txt = f"{size / (1024 ** 2):.1f} MB" if size >= 0 else "?"
        log(f"[TMP]   {rel} ({size_txt})")


def _download_episode(
    cfg: dict,
    data_folder: str,
    anime: Dict,
    season: int,
    episode_info: Dict,
    detailed: bool = False,
    ignore_existing: bool = False,
    force_languages: Optional[List[str]] = None,
    season_episodes: Optional[List[Dict]] = None,
) -> Any:
    """
    Lädt eine einzelne Episode herunter.

    Bei Einträgen mit eigener Sprachauswahl wird jede Sprache STRIKT
    SEQUENZIELL abgearbeitet:

        TMP leeren → Sprache A laden → Datei sofort ins Zielverzeichnis
        verschieben → TMP leeren → erst danach Sprache B laden → …

    Dadurch liegt zu keinem Zeitpunkt mehr als eine Sprachversion im
    aniworld-Arbeitsordner und aniworld kann die Versionen nicht automatisch
    zusammenführen.

    season_episodes: Episodenliste der Staffel – damit werden vorhandene Dateien
    unter alter (Staffel-Index) UND neuer (absoluter) Nummer sicher erkannt.

    Returns:
        Standard: "downloaded" | "skipped" | "failed" | "no_german" | "no_language"
        Detailed: {"status": str, "language": Optional[str],
                   "languages": List[str], "missing_languages": List[str]}
    """
    def _result(
        result_status: str,
        language: Optional[str] = None,
        languages: Optional[List[str]] = None,
        missing: Optional[List[str]] = None,
    ) -> Any:
        if detailed:
            return {
                "status": result_status,
                "language": language,
                "languages": languages if languages is not None else ([language] if language else []),
                "missing_languages": missing or [],
            }
        return result_status

    episode_num = episode_info["episode"]
    episode_url = episode_info["url"]
    is_film = season == 0
    ep_label = f"S{season:02d}E{episode_num:03d}"
    target_languages, multi_mode = _resolve_target_languages(cfg, anime, force_languages)
    min_free = cfg.get("download", {}).get("min_free_gb", 2.0)
    timeout = cfg.get("download", {}).get("timeout_seconds", 900)
    output_path = get_download_path(cfg, anime["url"], is_film)
    min_duration = min_duration_seconds_for(cfg, anime["url"], is_film)
    # Staffel-Zuordnung: intern bleibt alles in der Nummerierung der Seite,
    # übersetzt wird nur beim Suchen/Ablegen der Datei.
    mapping = rules_for(data_folder, anime)

    def _rec(ep_status: str, lang: Optional[str] = None, **kw) -> None:
        # Episoden-Tabelle (app/episodes.py) – Fehler dort brechen nichts ab
        episodes_db.record(data_folder, anime["id"], season, episode_num, ep_status,
                           language=lang, url=episode_url, **kw)

    debug(
        f"[DL] {ep_label} – Ziel: {target_languages} | "
        f"{'Mehrsprach-Modus' if multi_mode else 'Kaskade'} | Pfad: {output_path}"
    )

    # Status aktualisieren
    status["current_season"] = season
    status["current_episode"] = episode_num
    status["current_is_film"] = is_film
    status["episode_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    # Speicherplatz prüfen
    free_gb = get_free_space_gb(output_path)
    if free_gb < min_free:
        log(f"[WARN] Nur {free_gb:.1f} GB frei (Minimum: {min_free} GB) – überspringe")
        _rec(episodes_db.STATUS_FAILED, None, error=f"Zu wenig Speicher ({free_gb:.1f} GB frei)")
        return _result("failed", missing=target_languages)

    # ── Inkrementell: bereits vorhandene (Episode, Sprache)-Kombinationen ermitteln ──
    present_languages: List[str] = []
    pending_languages: List[str] = list(target_languages)

    if not ignore_existing:
        if multi_mode:
            # Pro gewünschter Sprache prüfen – nur fehlende Sprachen werden geladen
            for lang in target_languages:
                present_file = episode_already_downloaded(
                    cfg, anime["url"], anime.get("folder_name"), season, episode_num,
                    title_hint=anime.get("title"), language=lang,
                    episode_url=episode_url, season_episodes=season_episodes,
                    mapping=mapping,
                )
                if present_file:
                    present_languages.append(lang)
                    episodes_db.record_present(data_folder, anime["id"], season, episode_num,
                                               lang, episode_url, present_file)

            pending_languages = [lang for lang in target_languages if lang not in present_languages]
            if not pending_languages:
                log(f"[SKIP] Bereits vorhanden [{', '.join(target_languages)}]: {ep_label}")
                return _result("skipped", languages=present_languages)
            if present_languages:
                log(f"[LANG] {ep_label} – vorhanden: {present_languages} | fehlt: {pending_languages}")
        else:
            # Kaskaden-Modus: jede vorhandene Sprachversion zählt als erledigt
            existing = episode_already_downloaded(
                cfg, anime["url"], anime.get("folder_name"), season, episode_num,
                title_hint=anime.get("title"),
                episode_url=episode_url, season_episodes=season_episodes,
                mapping=mapping,
            )
            if existing:
                log(f"[SKIP] Bereits vorhanden: {ep_label} ({existing.name})")
                episodes_db.record_present(data_folder, anime["id"], season, episode_num,
                                           detect_file_language(existing.name), episode_url, existing)
                return _result("skipped")

    # Sprachen der Episode bestimmen.
    #
    # Von der Staffelseite kommen sie NICHT mehr: scraper.get_episodes_for_season
    # enumeriert Episoden bewusst mit genau einem Fetch und laesst "languages" leer,
    # weil die Sprachen pro Episode einen eigenen Fetch kosten. Das Feld bleibt
    # trotzdem erhalten – Aufrufer, die die Sprachen ohnehin schon ermittelt haben
    # (siehe German-Modus), reichen sie hier durch und sparen den zweiten Fetch.
    ep_langs = _normalize_language_list(episode_info.get("languages", []))

    if ep_langs:
        log(f"[LANG] {ep_label} – Sprachen bereits bekannt: {ep_langs}")
    else:
        ep_langs = _normalize_language_list(scraper.get_episode_languages(episode_url))
        log(f"[LANG] {ep_label} – Sprachen von der Episoden-Seite: {ep_langs}")

    # AniWorld: Prüfe ob Episode überhaupt Streams hat (kein Ankündigungs-Placeholder)
    if scraper.is_aniworld(episode_url) and not ep_langs:
        if not scraper.is_episode_available(episode_url):
            log(f"[SKIP] {ep_label} – keine Streams verfügbar (Ankündigung)")
            for _lang in pending_languages:
                _rec(episodes_db.STATUS_UNAVAILABLE, _lang)
            return _result("no_language", missing=pending_languages)

    # S.to: Keine Sprache gefunden → Episode nicht verfügbar, überspringen
    if scraper.is_sto(episode_url) and not ep_langs:
        log(f"[SKIP] {ep_label} – keine Sprache → nicht verfügbar")
        for _lang in pending_languages:
            _rec(episodes_db.STATUS_UNAVAILABLE, _lang)
        return _result("no_language", missing=pending_languages)

    # Zielsprachen auf die tatsächlich verfügbaren einschränken
    if ep_langs:
        cascading_languages = [lang for lang in pending_languages if lang in ep_langs]
    else:
        # Sprachen unbekannt → alle offenen Zielsprachen versuchen
        cascading_languages = list(pending_languages)
        log(f"[LANG] Sprachen unbekannt – versuche alle offenen Sprachen: {cascading_languages}")

    # serienstream unterstützt kein English Sub
    if scraper.is_sto(episode_url):
        _sto_supported = {"German Dub", "German Sub", "English Dub"}
        _removed = [lang for lang in cascading_languages if lang not in _sto_supported]
        cascading_languages = [lang for lang in cascading_languages if lang in _sto_supported]
        if _removed:
            log(f"[LANG] serienstream: Nicht unterstützte Sprachen entfernt: {_removed}")

    debug(f"[LANG] {ep_label} – zu ladende Sprachen: {cascading_languages}")

    if not cascading_languages:
        log(f"[SKIP] {ep_label} – keine der gewünschten Sprachen verfügbar "
            f"(gewünscht: {pending_languages} | verfügbar: {ep_langs or 'unbekannt'})")
        for _lang in pending_languages:
            _rec(episodes_db.STATUS_UNAVAILABLE, _lang)
        return _result("no_language", missing=pending_languages)

    # Download: sequenziell pro Sprache in das TMP-Verzeichnis.
    # TMP immer unter dem konfigurierten download_path (nicht output_path),
    # damit bei separate-Storage kein /app/Serien/tmp entsteht.
    dl_base = cfg.get("storage", {}).get("download_path", output_path)
    tmp_path = get_tmp_path(dl_base)
    film_naming_mode = get_film_naming_mode(cfg)

    downloaded_languages: List[str] = []
    failed_languages: List[str] = []
    ep_title: Optional[str] = None

    for lang in cascading_languages:
        if _check_stop():
            log(f"[STOP] {ep_label} – weitere Sprachen werden nicht mehr geladen")
            break

        log(f"[DL] {ep_label} [{lang}] → TMP: {tmp_path}")
        # TMP vor jedem Versuch leeren: aniworld darf nie zwei Sprachversionen
        # gleichzeitig im selben Ordner sehen, sonst werden sie zusammengeführt.
        clear_tmp(tmp_path)

        if not _run_aniworld_download(episode_url, lang, str(tmp_path), timeout):
            failed_languages.append(lang)
            _rec(episodes_db.STATUS_FAILED, lang, error="aniworld-Download fehlgeschlagen (siehe Log)")
            continue

        found = find_downloaded_file(str(tmp_path), season, episode_num)
        if not found:
            found = _find_tmp_fallback(tmp_path, season, episode_num, episode_url, ep_label)
        if not found:
            log(f"[WARN] {ep_label} [{lang}] – keine Datei im TMP gefunden")
            _log_tmp_contents(tmp_path)
            failed_languages.append(lang)
            _rec(episodes_db.STATUS_FAILED, lang, error="Keine Datei im TMP gefunden")
            continue

        log(f"[TMP] Gefundene Datei: {found.name}")

        # Laufzeit prüfen: abgebrochene/kaputte Downloads gar nicht erst übernehmen
        problem = duration_problem(found, min_duration)
        if problem:
            log(f"[FAIL] {ep_label} [{lang}] – {problem}; Datei verworfen. "
                f"Hat die Serie wirklich so kurze Folgen? Dann unter Einstellungen → "
                f"Download-Verhalten als Ausnahme eintragen.")
            clear_tmp(tmp_path)
            failed_languages.append(lang)
            _rec(episodes_db.STATUS_FAILED, lang, error=problem)
            continue
        duration = probe_duration_seconds(found) if min_duration else None

        # aniworld schreibt die Episoden-URL in den Tag "comment"; Jellyfin zeigt
        # ihn als Beschreibung der Folge an. URL in einen eigenen Tag verschieben
        # (bleibt für die Zuordnung Datei → Folge lesbar). Fehler sind unkritisch.
        move_source_url_out_of_comment(found)

        target_dir = _resolve_target_dir(cfg, data_folder, anime, found, tmp_path, season, is_film,
                                         episode=episode_num, mapping=mapping)
        target = map_episode(cfg, anime["url"], anime.get("folder_name"), season, episode_num, mapping)
        if target.kind != "default":
            log(f"[MAPPING] {ep_label} – Staffel-Zuordnung: {describe_rule(target.rule)}")
        log(f"[TMP] Zielpfad: {target_dir}")

        if ep_title is None:
            # serienstream liefert Episodentitel nicht auf Staffel-Ebene (das Modul
            # kennt sie nur pro Episoden-Fetch). Deshalb hier – nur beim tatsächlichen
            # Download, wo der Dateiname gebaut wird – gezielt nachladen: 1 Fetch pro
            # Episode statt 1 pro enumerierter Episode oder 1 pro Sprache.
            ep_title = episode_info.get("title_de") or episode_info.get("title_en") or ""
            if not ep_title:
                ep_title = scraper.get_episode_title(episode_url) or ""

        final_path = move_tmp_to_final(
            found, target_dir, target.season, target.episode, ep_title, lang,
            film_naming_mode=film_naming_mode,
            filename=(build_target_filename(target, ep_title, lang, found.suffix, film_naming_mode)
                      if target.kind != "default" else None),
        )

        # TMP sofort nach dem Verschieben leeren – erst danach startet die
        # nächste Sprache (strikt sequenziell, kein paralleler Zugriff).
        clear_tmp(tmp_path)

        if final_path:
            log(f"[OK] {anime['title']} {ep_label} [{lang}] → {final_path.name}")
            downloaded_languages.append(lang)
            _rec(episodes_db.STATUS_DOWNLOADED, lang, file_path=str(final_path),
                 duration_seconds=duration)
        else:
            log(f"[WARN] {ep_label} [{lang}] – Verschieben aus TMP fehlgeschlagen")
            failed_languages.append(lang)
            _rec(episodes_db.STATUS_FAILED, lang, error="Verschieben aus TMP fehlgeschlagen")
            continue

        if not multi_mode:
            # Kaskaden-Modus: erste erfolgreiche Sprache gewinnt
            break

    all_present = present_languages + downloaded_languages
    missing_languages = [lang for lang in target_languages if lang not in all_present]

    if not downloaded_languages:
        log(f"[FAIL] {ep_label} – kein Download möglich (versucht: {failed_languages})")
        return _result("failed", missing=missing_languages)

    if multi_mode and missing_languages:
        log(f"[WARN] {ep_label} – nicht geladen: {missing_languages}")

    primary_language = downloaded_languages[0]

    # Fehlende deutsche Episoden tracken – nur wenn German Dub gewünscht ist
    # und weder vorhanden noch geladen wurde.
    if "German Dub" in target_languages and "German Dub" not in all_present:
        return _result("no_german", primary_language, downloaded_languages, missing_languages)

    debug(
        f"[DL] {ep_label} – fertig: geladen={downloaded_languages} "
        f"vorhanden={present_languages} fehlt={missing_languages}"
    )
    return _result("downloaded", primary_language, downloaded_languages, missing_languages)


# ──────────────────────── Start/Control ────────────────────────

def mode_runners() -> Dict[str, Any]:
    """Modus → Funktion. Spät importiert: download_modes importiert selbst aus diesem Modul."""
    from .download_modes import MODE_RUNNERS
    return MODE_RUNNERS


VALID_MODES = ("default", "german", "new", "german_new", "check", "series", "retry_failed")

_MODES_WITH_ANIME = {"series", "retry_failed"}
MODE_LABELS = {
    "default": "Standard", "german": "German", "new": "Neue Episoden",
    "german_new": "German & Neu", "check": "Check", "series": "Serie laden",
    "retry_failed": "Fehlgeschlagene wiederholen",
}


def _download_worker(mode: str, anime_id: Optional[int] = None) -> None:
    """Haupt-Worker-Thread für Downloads. Startet danach den nächsten Auftrag aus der Warteschlange."""
    try:
        _run_worker(mode, anime_id)
    finally:
        _start_next_from_queue()


def _run_worker(mode: str, anime_id: Optional[int] = None) -> None:
    try:
        cfg = load_config()
        data_folder = get_data_folder(cfg)

        start_new_run()
        log(f"[START] Download-Modus: {mode}")

        with _status_lock:
            status["status"] = "running"
            status["mode"] = mode
            status["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

        runner = mode_runners().get(mode)
        run_result: Dict[str, Any] = {"downloaded": [], "failed": []}
        if runner:
            if mode in _MODES_WITH_ANIME:
                runner_result = runner(cfg, data_folder, anime_id)
            else:
                runner_result = runner(cfg, data_folder)
            if isinstance(runner_result, dict):
                run_result = runner_result
        else:
            log(f"[ERROR] Unbekannter Modus: {mode}")

        with _status_lock:
            stopping = status["status"] == "stopping"
        if stopping:
            log("[STOP] Download gestoppt")
        else:
            log("[DONE] Download abgeschlossen")

        with _status_lock:
            status["status"] = "finished"
            downloaded_count = int(status["progress"].get("downloaded_episodes") or 0)

        # Neue Folgen → Jellyfin-Bibliothek scannen lassen (falls eingerichtet)
        from . import jellyfin
        jellyfin.refresh_after_run(load_config(), downloaded_count)

        with _last_result_lock:
            _last_run_result["mode"] = mode
            _last_run_result["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _last_run_result["result"] = deepcopy(run_result)

    except ResourceExhaustedError as e:
        log(f"[ABORT] Lauf abgebrochen: {e}")
        log(
            "[ABORT] Bitte den Container neu starten. Verwaiste Chromium-Prozesse "
            "eines früheren Timeouts belegen vermutlich alle PIDs."
        )
        with _status_lock:
            status["status"] = "finished"

    except Exception as e:
        log(f"[FATAL] Download-Thread-Fehler: {e}")
        import traceback
        log(traceback.format_exc())
        with _status_lock:
            status["status"] = "finished"


def start_download(mode: str = "default", anime_id: Optional[int] = None) -> bool:
    """
    Startet den Download in einem Hintergrund-Thread.

    Args:
        mode: "default" | "german" | "new" | "german_new" | "check" | "series" | "retry_failed"
        anime_id: Serie für "series" (Pflicht) bzw. "retry_failed" (optional)

    Returns:
        True wenn gestartet, False wenn bereits läuft
    """
    global _download_thread

    if is_running():
        log("[WARN] Download läuft bereits")
        return False

    from .aniworld_updater import is_updating
    if is_updating():
        log("[WARN] aniworld wird gerade aktualisiert – Download nicht gestartet")
        return False

    if mode not in VALID_MODES:
        log(f"[ERROR] Ungültiger Modus: {mode}")
        return False
    if mode == "series" and anime_id is None:
        log("[ERROR] Modus 'series' braucht eine Serie")
        return False

    _reset_status()
    # Sofort auf "running", damit ein zweiter Start in derselben Sekunde abgewiesen wird
    with _status_lock:
        status["status"] = "running"
        status["mode"] = mode
    _download_thread = threading.Thread(target=_download_worker, args=(mode, anime_id), daemon=True)
    _download_thread.start()
    return True


# ──────────────────────── Warteschlange (app/download_queue.py) ────────────────────────
# Re-Export am Dateiende: download_queue importiert dieses Modul selbst.
# Öffentliche API von downloader (downloader.enqueue, downloader.get_queue …).
from .download_queue import (  # noqa: E402,F401  # pylint: disable=unused-import,wrong-import-position
    _start_next_from_queue,
    clear_queue,
    enqueue,
    get_queue,
    remove_from_queue,
)
