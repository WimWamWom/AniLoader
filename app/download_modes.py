"""
AniLoader – Download-Modi.

  - default:      alle nicht-vollständigen Serien
  - german:       fehlende deutsche Folgen nachladen
  - new:          alle Serien auf neue Folgen prüfen
  - german_new:   german + new in einem Lauf
  - check:        Integritätsprüfung + fehlende Folgen nachladen
  - series:       eine einzelne Serie sofort laden
  - retry_failed: fehlgeschlagene Folgen aus der Episoden-Tabelle wiederholen

Aus app/downloader.py ausgelagert. Status, Stop-Abfrage und der Download einer
einzelnen Folge kommen weiterhin von dort.
"""

import time
from typing import Any, Dict, List, Optional

from . import database as db
from . import episodes as episodes_db
from . import scraper
from .aniworld_cli import _parse_season_episode_from_url, _run_aniworld_download
from .config import get_download_path, min_duration_seconds_for
from .downloader import (
    _LOG_SEPARATOR,
    _check_stop,
    _download_episode,
    _normalize_language_list,
    _resolve_target_languages,
    status,
)
from .media_probe import check_file_integrity
from .file_manager import (
    detect_file_language,
    episode_already_downloaded,
    find_episode_files,
    last_episode_as_index,
)
from .logger import log
from .season_mapping import rules_for


def _run_default(cfg: dict, data_folder: str, anime_list: Optional[List[Dict]] = None) -> None:
    """
    Default Mode: Alle nicht-vollständigen Serien herunterladen.
    Nutzt konfigurierte Sprachpriorität mit Fallback.

    anime_list: nur diese Serien (Modus "series" – eine Serie sofort laden).
    """
    if anime_list is None:
        log("[MODE] Default – Standard-Download")
        anime_list = db.get_incomplete_anime(data_folder)
    status["progress"]["total_series"] = len(anime_list)

    for idx, anime in enumerate(anime_list):
        if _check_stop():
            log("[STOP] Download auf Anfrage gestoppt")
            return

        status["current_title"] = anime["title"]
        status["current_id"] = anime["id"]
        status["current_url"] = anime["url"]
        status["series_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        status["episode_started_at"] = None
        status["progress"]["current_series_index"] = idx + 1

        base_url = scraper.get_base_url(anime["url"])
        log(_LOG_SEPARATOR)
        log(f"[SERIE] {anime['title']} – {base_url}")
        log(_LOG_SEPARATOR)

        seasons = scraper.get_season_numbers(anime["url"])
        if not seasons:
            log(f"[WARN] Keine Staffeln gefunden für {anime['title']}")
            continue

        missing_german: List[str] = db.get_missing_german_episodes(data_folder, anime["id"])
        new_missing_german: List[str] = []
        had_failures = False

        # Filme (season=0) als erstes laden
        seasons_ordered = ([0] if 0 in seasons else []) + [s for s in seasons if s != 0]
        status["total_seasons"] = max((s for s in seasons if s != 0), default=0)

        # Pre-fetch aller Episodenlisten für Gesamtfortschritt
        all_eps_by_season: Dict[int, List] = {}
        for _s in seasons_ordered:
            if _s != 0 and _s < anime.get("last_season", 0):
                all_eps_by_season[_s] = []
                continue
            all_eps_by_season[_s] = scraper.get_episodes_for_season(base_url, _s) or []
        status["total_episodes_overall"] = sum(len(v) for v in all_eps_by_season.values())
        status["completed_episodes_overall"] = 0

        for season in seasons_ordered:
            if _check_stop():
                all_missing = missing_german + new_missing_german
                if all_missing:
                    db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
                return

            # Überspringe bereits heruntergeladene Staffeln
            if season != 0 and season < anime.get("last_season", 0):
                continue

            episodes = all_eps_by_season.get(season, [])
            status["total_episodes_in_season"] = len(episodes)
            if not episodes:
                label = "Filme" if season == 0 else f"Staffel {season}"
                log(f"[WARN] Keine Episoden gefunden für {label} – überspringe")
                continue

            for ep in episodes:
                if _check_stop():
                    all_missing = missing_german + new_missing_german
                    if all_missing:
                        db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
                    return

                result = _download_episode(
                    cfg, data_folder, anime, season, ep, season_episodes=episodes,
                )
                status["completed_episodes_overall"] += 1

                if result == "downloaded":
                    status["progress"]["downloaded_episodes"] += 1
                elif result == "skipped":
                    status["progress"]["skipped_episodes"] += 1
                elif result == "failed":
                    had_failures = True
                    status["progress"]["failed_episodes"] += 1
                elif result == "no_german":
                    new_missing_german.append(ep["url"])
                    status["progress"]["downloaded_episodes"] += 1
                elif result == "no_language":
                    status["progress"]["skipped_episodes"] += 1

                # Progress in DB speichern (nicht bei nicht verfügbarer Sprache oder Fehler)
                # WICHTIG: Fehlgeschlagene Episoden NICHT als "erledigt" markieren,
                # damit sie beim nächsten Lauf erneut versucht werden.
                if result not in ("no_language", "failed"):
                    if season == 0:
                        db.update_anime(data_folder, anime["id"], last_film=ep["episode"])
                    else:
                        db.update_anime(
                            data_folder, anime["id"],
                            last_season=season, last_episode=ep["episode"],
                        )
                # sec_min = 480
                # sec_max = 600
                # wait_seconds = random.randint(sec_min, sec_max)
                # log(f"[WAIT] Warte {wait_seconds} Sekunden vor nächstem Download...")
                # time.sleep(wait_seconds)

        # Status Updates
        all_missing = missing_german + new_missing_german
        if all_missing:
            db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
            db.update_anime(data_folder, anime["id"], deutsch_komplett=0)
        elif not missing_german:
            db.update_anime(data_folder, anime["id"], deutsch_komplett=1)

        if not had_failures:
            db.update_anime(data_folder, anime["id"], complete=1)
            log(f"[DONE] {anime['title']} als komplett markiert")

        status["progress"]["completed_series"] += 1


def _run_german(cfg: dict, data_folder: str) -> Dict[str, List[Dict[str, Any]]]:
    """German Mode: Prüft fehlende deutsche Episoden und lädt diese nach."""
    log("[MODE] German – Deutsche Episoden nachladen")
    run_result: Dict[str, List[Dict[str, Any]]] = {"downloaded": [], "failed": []}
    anime_list = db.get_active_anime(data_folder)
    status["progress"]["total_series"] = len(anime_list)

    # German-Mode soll konsistent über die normale Episode-Pipeline laufen,
    # aber ausschließlich German Dub versuchen.
    german_cfg = dict(cfg)
    german_cfg["languages"] = ["German Dub"]

    for idx, anime in enumerate(anime_list):
        if _check_stop():
            return run_result

        missing = db.get_missing_german_episodes(data_folder, anime["id"])
        if not missing:
            status["progress"]["completed_series"] += 1
            continue

        status["current_title"] = anime["title"]
        status["current_id"] = anime["id"]
        status["current_url"] = anime["url"]
        status["series_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        status["episode_started_at"] = None
        status["progress"]["current_series_index"] = idx + 1

        log(f"\n[GERMAN] {anime['title']} – {len(missing)} fehlende deutsche Episoden")

        # ── Staffelseiten einmalig scrapen, vollständige Episode-Infos cachen ──
        # Wie in _run_default/_run_new/_run_check: get_episodes_for_season einmal
        # pro Staffel aufrufen → alle Episoden inkl. Titel und Sprachen aus der
        # Staffel-Tabelle (row-genau) im Cache speichern.
        base_url = scraper.get_base_url(anime["url"])
        seasons_needed: set = set()
        for ep_url in missing:
            parsed_pre = _parse_season_episode_from_url(ep_url)
            if parsed_pre:
                seasons_needed.add(parsed_pre[0])

        ep_info_cache: Dict[str, Dict] = {}  # episode_url → vollständiges episode_info-Dict
        eps_by_season: Dict[int, List[Dict]] = {}
        for s_num in sorted(seasons_needed):
            log(f"[SCAN] Lade Staffelseite {s_num} …")
            season_eps = scraper.get_episodes_for_season(base_url, s_num) or []
            eps_by_season[s_num] = season_eps
            for ep in season_eps:
                ep_info_cache[ep["url"]] = ep
            log(f"[SCAN] Staffel {s_num}: {len(season_eps)} Episoden gescrapt")
        # ─────────────────────────────────────────────────────────────────────

        still_missing: List[str] = []
        status["total_episodes_overall"] = len(missing)
        status["completed_episodes_overall"] = 0

        for episode_url in missing:
            if _check_stop():
                db.set_missing_german_episodes(data_folder, anime["id"], still_missing)
                return run_result

            log(f"[DL] Versuche German Dub für {episode_url}")
            parsed = _parse_season_episode_from_url(episode_url)
            if not parsed:
                # Fallback: URL-Format unbekannt -> alter Direkt-Download
                output_path = get_download_path(german_cfg, anime["url"])
                timeout = german_cfg.get("download", {}).get("timeout_seconds", 900)
                if _run_aniworld_download(episode_url, "German Dub", output_path, timeout):
                    log(f"[OK] {anime['title']} – German Dub erfolgreich: {episode_url}")
                    status["progress"]["downloaded_episodes"] += 1
                    run_result["downloaded"].append({
                        "title": anime["title"],
                        "url": episode_url,
                        "season": -1,
                        "episode": -1,
                        "language": "German Dub",
                    })
                else:
                    log(f"[SKIP] German Dub noch nicht verfügbar: {episode_url}")
                    still_missing.append(episode_url)
                    status["progress"]["skipped_episodes"] += 1
                    run_result["failed"].append({
                        "title": anime["title"],
                        "url": episode_url,
                        "season": -1,
                        "episode": -1,
                        "language": "German Dub",
                        "reason": "language_unavailable",
                    })
                status["completed_episodes_overall"] += 1
                continue

            season, episode_num = parsed
            output_path = get_download_path(german_cfg, anime["url"], season == 0)

            # Sprach-Verfügbarkeit gezielt für die laut DB fehlende Sprache (German Dub)
            # ermitteln. Das aniworld-Modul liefert Sprachen nur pro Episode (gebündelt
            # in EINEM Fetch); es wird ausschließlich German Dub geprüft/geladen.
            log(f"[CHECK] Prüfe Sprachverfügbarkeit (German Dub) für {episode_url}")
            cached_ep = ep_info_cache.get(episode_url)
            available_langs = _normalize_language_list((cached_ep or {}).get("languages", []))
            if not available_langs:
                # Sprachen kommen nicht mehr von der Staffelseite → pro Episode holen (1 Fetch).
                available_langs = _normalize_language_list(scraper.get_episode_languages(episode_url))

            if available_langs and "German Dub" not in available_langs:
                log(f"[SKIP] German Dub nicht verfügbar (Staffel-Scan): {episode_url} – verfügbar: {available_langs}")
                still_missing.append(episode_url)
                status["progress"]["skipped_episodes"] += 1
                status["completed_episodes_overall"] += 1
                continue

            if not available_langs and scraper.is_sto(episode_url):
                log(f"[WARN] serienstream-Sprachen konnten nicht sicher erkannt werden – versuche German Dub trotzdem: {episode_url}")

            log(f"[CHECK] German Dub verfügbar – starte Download: {episode_url}")

            # Vorhandene Dateien dieser Episode merken (zum späteren Ersetzen).
            # Nur Dateien entfernen, deren Sprache NICHT gewünscht ist: bei
            # Mehrsprach-Einträgen bleiben z.B. English-Sub-Versionen erhalten,
            # bei Einträgen ohne eigene Auswahl gilt wie bisher "nur German Dub behalten".
            entry_languages = db.parse_languages(anime.get("languages"))
            keep_languages = set(entry_languages) | {"German Dub"} if entry_languages else {"German Dub"}
            replaceable_files = [
                f for f in find_episode_files(
                    german_cfg, anime["url"], anime.get("folder_name"),
                    season, (cached_ep or {}).get("episode", episode_num),
                    title_hint=anime.get("title"),
                    episode_url=episode_url,
                    season_episodes=eps_by_season.get(season),
                    mapping=rules_for(data_folder, anime),
                )
                if detect_file_language(f) not in keep_languages
            ]

            # Titel aus dem Staffel-Scan uebernehmen und die oben bereits
            # ermittelten Sprachen durchreichen. Ohne das Durchreichen holt
            # _download_episode dieselbe Episodenseite ein zweites Mal, denn der
            # Staffel-Scan laesst "languages" grundsaetzlich leer.
            episode_info = dict(cached_ep) if cached_ep is not None else {
                "episode": episode_num,
                "url": episode_url,
                "title_de": "",
                "title_en": "",
            }
            episode_info["languages"] = available_langs

            # Download in TMP; erst nach Erfolg alte Datei ersetzen.
            detailed_result = _download_episode(
                german_cfg,
                data_folder,
                anime,
                season,
                episode_info,
                detailed=True,
                ignore_existing=True,
                force_languages=["German Dub"],
                season_episodes=eps_by_season.get(season),
            )
            result = detailed_result.get("status")
            used_language = detailed_result.get("language") or "German Dub"

            if result == "downloaded":
                # Alte, nicht (mehr) gewünschte Sprachversionen erst jetzt entfernen
                # (der German-Dub-Download war erfolgreich)
                for old_file in replaceable_files:
                    try:
                        old_file.unlink()
                        log(f"[REPLACE] Alte Datei gelöscht: {old_file.name}")
                    except Exception as e:
                        log(f"[WARN] Alte Datei konnte nicht gelöscht werden: {e}")

                log(f"[OK] {anime['title']} S{season:02d}E{episode_num:03d} – German Dub erfolgreich: {episode_url}")
                status["progress"]["downloaded_episodes"] += 1
                run_result["downloaded"].append({
                    "title": anime["title"],
                    "url": episode_url,
                    "season": season,
                    "episode": episode_num,
                    "language": used_language,
                })
                if season == 0:
                    db.update_anime(data_folder, anime["id"], last_film=episode_num)
                else:
                    db.update_anime(
                        data_folder,
                        anime["id"],
                        last_season=season,
                        last_episode=episode_num,
                    )
            elif result == "failed":
                log(f"[SKIP] German Dub Download fehlgeschlagen: {episode_url}")
                still_missing.append(episode_url)
                status["progress"]["skipped_episodes"] += 1
                run_result["failed"].append({
                    "title": anime["title"],
                    "url": episode_url,
                    "season": season,
                    "episode": episode_num,
                    "language": "German Dub",
                    "reason": "download_failed",
                })
            elif result == "no_language":
                log(f"[SKIP] German Dub nicht verfügbar (Download-Check): {episode_url}")
                still_missing.append(episode_url)
                status["progress"]["skipped_episodes"] += 1
                run_result["failed"].append({
                    "title": anime["title"],
                    "url": episode_url,
                    "season": season,
                    "episode": episode_num,
                    "language": "German Dub",
                    "reason": "language_unavailable",
                })
            else:
                still_missing.append(episode_url)
                status["progress"]["skipped_episodes"] += 1

            status["completed_episodes_overall"] += 1

        db.set_missing_german_episodes(data_folder, anime["id"], still_missing)
        if not still_missing:
            db.update_anime(data_folder, anime["id"], deutsch_komplett=1)
            log(f"[DONE] {anime['title']} – alle deutschen Episoden komplett")

        status["progress"]["completed_series"] += 1

    return run_result


def _run_new(cfg: dict, data_folder: str) -> Dict[str, List[Dict[str, Any]]]:
    """New Mode: Prüft alle Serien auf neue Episoden seit dem letzten Download."""
    log("[MODE] New – Neue Episoden prüfen")
    run_result: Dict[str, List[Dict[str, Any]]] = {"downloaded": [], "failed": []}
    anime_list = db.get_active_anime(data_folder)
    status["progress"]["total_series"] = len(anime_list)

    for idx, anime in enumerate(anime_list):
        if _check_stop():
            return run_result

        status["current_title"] = anime["title"]
        status["current_id"] = anime["id"]
        status["current_url"] = anime["url"]
        status["series_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        status["episode_started_at"] = None
        status["progress"]["current_series_index"] = idx + 1

        base_url = scraper.get_base_url(anime["url"])
        last_season = anime.get("last_season", 0)
        last_episode = anime.get("last_episode", 0)
        last_film = anime.get("last_film", 0)

        seasons = scraper.get_season_numbers(anime["url"])
        if not seasons:
            continue
        status["total_seasons"] = max((s for s in seasons if s != 0), default=0)

        # Pre-fetch aller Episodenlisten für Gesamtfortschritt
        all_eps_by_season: Dict[int, List] = {}
        for _s in seasons:
            all_eps_by_season[_s] = scraper.get_episodes_for_season(base_url, _s) or []
        status["total_episodes_overall"] = sum(len(v) for v in all_eps_by_season.values())
        status["completed_episodes_overall"] = 0

        has_new = False
        had_failures = False
        had_no_language = False
        missing_german: List[str] = db.get_missing_german_episodes(data_folder, anime["id"])
        new_missing_german: List[str] = []

        for season in seasons:
            if _check_stop():
                all_missing = missing_german + new_missing_german
                if all_missing:
                    db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
                return run_result

            episodes = all_eps_by_season.get(season, [])
            status["total_episodes_in_season"] = len(episodes)
            if not episodes:
                label = "Filme" if season == 0 else f"Staffel {season}"
                log(f"[WARN] Keine Episoden gefunden für {label} – überspringe")
                continue

            for ep in episodes:
                if _check_stop():
                    all_missing = missing_german + new_missing_german
                    if all_missing:
                        db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
                    return run_result

                # Nur neue Episoden (nach dem letzten bekannten Stand)
                if season == 0:
                    if ep["episode"] <= last_film:
                        status["completed_episodes_overall"] += 1
                        continue
                elif season < last_season:
                    status["completed_episodes_overall"] += 1
                    continue
                elif season == last_season and ep["episode"] <= last_episode_as_index(
                    episodes, last_episode
                ):
                    status["completed_episodes_overall"] += 1
                    continue

                detailed_result = _download_episode(
                    cfg, data_folder, anime, season, ep, detailed=True,
                    season_episodes=episodes,
                )
                result = detailed_result.get("status")
                used_language = detailed_result.get("language") or "Unknown"
                status["completed_episodes_overall"] += 1
                if result in ("downloaded", "no_german"):
                    has_new = True
                    status["progress"]["downloaded_episodes"] += 1
                    run_result["downloaded"].append({
                        "title": anime["title"],
                        "url": ep["url"],
                        "season": season,
                        "episode": ep["episode"],
                        "language": used_language,
                    })
                    if result == "no_german":
                        new_missing_german.append(ep["url"])
                elif result == "skipped":
                    status["progress"]["skipped_episodes"] += 1

                # DB-Position aktualisieren (analog zu Default-Modus):
                # Fehlgeschlagene und sprachlose Episoden NICHT als erledigt markieren.
                if result not in ("no_language", "failed"):
                    if season == 0:
                        db.update_anime(data_folder, anime["id"], last_film=ep["episode"])
                    else:
                        db.update_anime(
                            data_folder, anime["id"],
                            last_season=season, last_episode=ep["episode"],
                        )
                elif result == "failed":
                    had_failures = True
                    status["progress"]["failed_episodes"] += 1
                    run_result["failed"].append({
                        "title": anime["title"],
                        "url": ep["url"],
                        "season": season,
                        "episode": ep["episode"],
                        "language": used_language,
                        "reason": "download_failed",
                    })
                elif result == "no_language":
                    had_no_language = True
                    status["progress"]["skipped_episodes"] += 1

        # Missing-German in DB speichern (analog zu Default-Modus)
        all_missing = missing_german + new_missing_german
        if all_missing:
            db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
            db.update_anime(data_folder, anime["id"], deutsch_komplett=0)
            log(f"[NEW] {len(new_missing_german)} neue fehlende deutsche Episoden für {anime['title']}")
        elif not missing_german:
            db.update_anime(data_folder, anime["id"], deutsch_komplett=1)

        if has_new:
            log(f"[NEW] Neue Episoden heruntergeladen für {anime['title']}")
        else:
            log(f"[NEW] Keine neuen Episoden für {anime['title']}")

        # Komplett markieren wenn alle verfügbaren Episoden geladen sind und
        # die verbleibenden Folgen nur Ankündigungen ohne Streams sind
        if had_no_language and not had_failures:
            db.update_anime(data_folder, anime["id"], complete=1)
            log(f"[DONE] {anime['title']} als komplett markiert (letzte Folgen noch nicht verfügbar)")

        status["progress"]["completed_series"] += 1

    return run_result


def _run_german_new(cfg: dict, data_folder: str) -> Dict[str, Any]:
    """Kombinierter Modus: erst German, dann New im selben Lauf."""
    log("[MODE] German+New – kombinierten Lauf starten")
    german_result = _run_german(cfg, data_folder)

    if _check_stop():
        return {
            "german": german_result,
            "new": {"downloaded": [], "failed": []},
            "downloaded": german_result.get("downloaded", []),
            "failed": german_result.get("failed", []),
        }

    new_result = _run_new(cfg, data_folder)
    return {
        "german": german_result,
        "new": new_result,
        "downloaded": german_result.get("downloaded", []) + new_result.get("downloaded", []),
        "failed": german_result.get("failed", []) + new_result.get("failed", []),
    }


def _run_check(cfg: dict, data_folder: str) -> None:
    """
    Check Mode: Integritätsprüfung aller Downloads.
    Prüft Existenz, Dateigröße und Vollständigkeit.
    Fehlende Dateien werden erneut heruntergeladen.
    """
    log("[MODE] Check – Integritätsprüfung")
    anime_list = db.get_active_anime(data_folder)
    status["progress"]["total_series"] = len(anime_list)

    for idx, anime in enumerate(anime_list):
        if _check_stop():
            return

        status["current_title"] = anime["title"]
        status["current_id"] = anime["id"]
        status["current_url"] = anime["url"]
        status["series_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        status["episode_started_at"] = None
        status["progress"]["current_series_index"] = idx + 1

        base_url = scraper.get_base_url(anime["url"])
        log(f"[CHECK] {anime['title']}")

        seasons = scraper.get_season_numbers(anime["url"])
        if not seasons:
            continue
        status["total_seasons"] = max((s for s in seasons if s != 0), default=0)

        # Pre-fetch aller Episodenlisten für Gesamtfortschritt
        all_eps_by_season: Dict[int, List] = {}
        for _s in seasons:
            all_eps_by_season[_s] = scraper.get_episodes_for_season(base_url, _s) or []
        status["total_episodes_overall"] = sum(len(v) for v in all_eps_by_season.values())
        status["completed_episodes_overall"] = 0

        missing_german: List[str] = db.get_missing_german_episodes(data_folder, anime["id"])
        new_missing_german: List[str] = []

        for season in seasons:
            if _check_stop():
                all_missing = missing_german + new_missing_german
                if all_missing:
                    db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
                return

            episodes = all_eps_by_season.get(season, [])
            status["total_episodes_in_season"] = len(episodes)
            if not episodes:
                label = "Filme" if season == 0 else f"Staffel {season}"
                log(f"[WARN] Keine Episoden gefunden für {label} – überspringe")
                continue

            for ep in episodes:
                if _check_stop():
                    all_missing = missing_german + new_missing_german
                    if all_missing:
                        db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
                    return

                target_languages, multi_mode = _resolve_target_languages(cfg, anime)
                min_duration = min_duration_seconds_for(cfg, anime["url"], season == 0)

                if multi_mode:
                    # Pro gewünschter Sprache prüfen: fehlt die Datei oder ist sie defekt?
                    broken: List = []
                    missing_languages: List[str] = []
                    for lang in target_languages:
                        lang_file = episode_already_downloaded(
                            cfg, anime["url"], anime.get("folder_name"),
                            season, ep["episode"],
                            title_hint=anime.get("title"), language=lang,
                            episode_url=ep["url"], season_episodes=episodes,
                            mapping=rules_for(data_folder, anime),
                        )
                        if lang_file is None:
                            missing_languages.append(lang)
                        elif not check_file_integrity(lang_file, min_duration_seconds=min_duration):
                            broken.append((lang, lang_file))
                        else:
                            episodes_db.record_present(data_folder, anime["id"], season, ep["episode"],
                                                       lang, ep["url"], lang_file)

                    if not missing_languages and not broken:
                        status["progress"]["skipped_episodes"] += 1
                        status["completed_episodes_overall"] += 1
                        continue

                    # Nur die defekten Dateien der jeweiligen Sprache entfernen
                    unlink_failed = False
                    for lang, lang_file in broken:
                        log(f"[CHECK] Defekte Datei [{lang}]: {lang_file.name} – lade erneut herunter")
                        try:
                            lang_file.unlink()
                        except Exception as e:
                            log(f"[WARN] Defekte Datei konnte nicht gelöscht werden: {e}")
                            unlink_failed = True

                    if unlink_failed:
                        status["progress"]["failed_episodes"] += 1
                        status["completed_episodes_overall"] += 1
                        continue
                else:
                    existing = episode_already_downloaded(
                        cfg, anime["url"], anime.get("folder_name"),
                        season, ep["episode"],
                        title_hint=anime.get("title"),
                        episode_url=ep["url"], season_episodes=episodes,
                        mapping=rules_for(data_folder, anime),
                    )

                    if existing and check_file_integrity(existing, min_duration_seconds=min_duration):
                        episodes_db.record_present(data_folder, anime["id"], season, ep["episode"],
                                                   detect_file_language(existing.name), ep["url"], existing)
                        status["progress"]["skipped_episodes"] += 1
                        status["completed_episodes_overall"] += 1
                        continue

                    if existing:
                        log(f"[CHECK] Defekte Datei: {existing.name} – lade erneut herunter")
                        try:
                            existing.unlink()
                        except Exception as e:
                            log(f"[WARN] Defekte Datei konnte nicht gelöscht werden: {e}")
                            status["progress"]["failed_episodes"] += 1
                            status["completed_episodes_overall"] += 1
                            continue

                result = _download_episode(
                    cfg, data_folder, anime, season, ep, season_episodes=episodes,
                )
                status["completed_episodes_overall"] += 1
                if result in ("downloaded", "no_german"):
                    status["progress"]["downloaded_episodes"] += 1
                    if result == "no_german":
                        new_missing_german.append(ep["url"])
                elif result == "failed":
                    status["progress"]["failed_episodes"] += 1

        # Missing-German in DB speichern (analog zu Default-Modus)
        all_missing = missing_german + new_missing_german
        if all_missing:
            db.set_missing_german_episodes(data_folder, anime["id"], all_missing)
            db.update_anime(data_folder, anime["id"], deutsch_komplett=0)
        elif not missing_german:
            db.update_anime(data_folder, anime["id"], deutsch_komplett=1)

        status["progress"]["completed_series"] += 1


def _run_series(cfg: dict, data_folder: str, anime_id: Optional[int] = None) -> None:
    """Eine einzelne Serie sofort laden – egal ob als komplett markiert."""
    anime = db.get_anime_by_id(data_folder, int(anime_id)) if anime_id is not None else None
    if not anime or anime.get("deleted"):
        log(f"[ERROR] Serie {anime_id} nicht gefunden oder gelöscht")
        return
    log(f"[MODE] Einzelne Serie – {anime['title']}")
    _run_default(cfg, data_folder, [anime])


def _run_retry_failed(cfg: dict, data_folder: str, anime_id: Optional[int] = None) -> Dict[str, List[Dict[str, Any]]]:
    """
    Nur fehlgeschlagene Folgen aus der Episoden-Tabelle erneut versuchen.

    anime_id: nur diese Serie, sonst alle. Je Folge wird genau die fehlgeschlagene
    Sprache versucht (leer = normale Sprach-Kaskade).
    """
    run_result: Dict[str, List[Dict[str, Any]]] = {"downloaded": [], "failed": []}
    rows = episodes_db.failed(data_folder, anime_id)
    log(f"[MODE] Fehlgeschlagene wiederholen – {len(rows)} Einträge")

    by_anime: Dict[int, List[Dict]] = {}
    for row in rows:
        by_anime.setdefault(row["anime_id"], []).append(row)
    status["progress"]["total_series"] = len(by_anime)

    for idx, (aid, items) in enumerate(by_anime.items()):
        if _check_stop():
            return run_result
        anime = db.get_anime_by_id(data_folder, aid)
        if not anime:
            continue
        status["current_title"] = anime["title"]
        status["current_id"] = anime["id"]
        status["current_url"] = anime["url"]
        status["series_started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        status["progress"]["current_series_index"] = idx + 1
        status["total_episodes_overall"] = len(items)
        status["completed_episodes_overall"] = 0
        log(_LOG_SEPARATOR)
        log(f"[RETRY] {anime['title']} – {len(items)} fehlgeschlagene Folge(n)")
        log(_LOG_SEPARATOR)

        base_url = scraper.get_base_url(anime["url"])
        season_cache: Dict[int, List[Dict]] = {}
        for row in items:
            if _check_stop():
                return run_result
            season = row["season"]
            if season not in season_cache:
                season_cache[season] = scraper.get_episodes_for_season(base_url, season) or []
            eps = season_cache[season]
            ep = next((e for e in eps if int(e.get("episode", -1)) == int(row["episode"])), None)
            label = f"S{season:02d}E{row['episode']:03d}"
            if not ep:
                log(f"[WARN] {anime['title']} {label} gibt es auf der Seite nicht mehr – übersprungen")
                status["completed_episodes_overall"] += 1
                continue
            force = [row["language"]] if row["language"] else None
            result = _download_episode(cfg, data_folder, anime, season, ep,
                                       force_languages=force, season_episodes=eps)
            status["completed_episodes_overall"] += 1
            entry = {"title": anime["title"], "season": season, "episode": row["episode"],
                     "language": row["language"] or None}
            if result in ("downloaded", "no_german"):
                status["progress"]["downloaded_episodes"] += 1
                run_result["downloaded"].append(entry)
            elif result == "skipped":
                status["progress"]["skipped_episodes"] += 1
            else:
                status["progress"]["failed_episodes"] += 1
                run_result["failed"].append(entry)
        status["progress"]["completed_series"] += 1
    return run_result


MODE_RUNNERS = {
    "default": _run_default,
    "german": _run_german,
    "new": _run_new,
    "german_new": _run_german_new,
    "check": _run_check,
    "series": _run_series,
    "retry_failed": _run_retry_failed,
}
