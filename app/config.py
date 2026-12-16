"""
AniLoader – YAML-Konfigurationsmanagement.

Lädt, validiert und speichert die config.yaml.
Erstellt bei Bedarf eine Standardkonfiguration.
"""

import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from .domains import DEFAULT_DOMAINS

try:
    from croniter import croniter
except Exception:  # pragma: no cover - fallback if optional dependency is missing
    croniter = None

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = BASE_DIR / "data"
DEFAULT_DOWNLOAD_DIR = BASE_DIR / "Downloads"

DEFAULT_CONFIG: Dict[str, Any] = {
    "server": {
        "port": 5050,
        # Zusätzlich erlaubte Browser-Origins für schreibende API-Requests,
        # z.B. ["https://aniloader.example.com"] hinter einem Reverse-Proxy.
        "allowed_origins": [],
    },
    "languages": [
        "German Dub",
        "German Sub",
        "English Sub",
        "English Dub",
    ],
    # Domains der unterstützten Plattformen. `canonical` wird gespeichert und
    # ausgegeben, `aliases` nur als Eingabe akzeptiert und normalisiert.
    # Neue Mirror-Domain? Einfach unter aliases ergänzen. Details: app/domains.py
    "domains": {
        platform: {"canonical": entry["canonical"], "aliases": list(entry["aliases"])}
        for platform, entry in DEFAULT_DOMAINS.items()
    },
    "storage": {
        "mode": "standard",  # standard | separate
        "download_path": str(DEFAULT_DOWNLOAD_DIR),
        "anime_path": str(BASE_DIR / "Anime"),
        "series_path": str(BASE_DIR / "Serien"),
        "anime_movies_path": str(BASE_DIR / "Anime-Filme"),
        "serien_movies_path": str(BASE_DIR / "Serien-Filme"),
        "anime_separate_movies": False,
        "serien_separate_movies": False,
        "film_naming_mode": "local",  # local | jellyfin
    },
    "download": {
        "min_free_gb": 2.0,
        "autostart_mode": None,  # null | default | german | new | check | german_new
        "timeout_seconds": 900,
        # Folgen kürzer als X Minuten gelten als fehlerhaft (ffprobe) und werden
        # neu geladen. 0 = aus. Ausnahmen: Serien-URLs mit echten Kurzfolgen.
        "min_duration_minutes": 10,
        "min_duration_exceptions": [],
        "refresh_titles": False,
    },
    "automation": {
        "enabled": False,
        "german": {
            "enabled": False,
            "schedule": "0 3 * * 0",
            "interval_minutes": 0,
            "discord_webhook": "",
            "notify_on_empty": False,
            "hide_failed_checks": False,
            "filter_mode": "whitelist",
            "whitelist": [],
            "blacklist": [],
        },
        "new": {
            "enabled": False,
            "schedule": "0 */6 * * *",
            "interval_minutes": 0,
            "discord_webhook": "",
            "notify_on_empty": False,
            "hide_failed_checks": False,
            "filter_mode": "whitelist",
            "whitelist": [],
            "blacklist": [],
        },
        "german_new": {
            "enabled": False,
            "schedule": "",
            "interval_minutes": 0,
            "discord_webhook": "",
            "notify_on_empty": False,
            "hide_failed_checks": False,
            "filter_mode": "whitelist",
            "whitelist": [],
            "blacklist": [],
        },
    },
    # Login-Cookies (remember_token) für aniworld.to / serienstream.to.
    # Werden nur an den aniworld-CLI-Prozess als Umgebungsvariable übergeben
    # (ab AniWorld-Downloader v5.8.0). Leer = kein Konto / Wert aus der
    # Umgebung (env_file) verwenden. Wie ein Passwort behandeln!
    "accounts": {
        "aniworld_remember_token": "",  # nosec B105 – leerer Standardwert/Platzhalter, kein Passwort
        "serienstream_remember_token": "",  # nosec B105 – leerer Standardwert/Platzhalter, kein Passwort
    },
    # Jellyfin-Bibliothek nach neuen Downloads scannen lassen (app/jellyfin.py).
    # api_key wird in GET /config maskiert.
    "jellyfin": {
        "enabled": False,
        "url": "",
        "api_key": "",
    },
    # Benutzer, unter dem AniLoader im Docker-Container läuft (entrypoint.sh
    # liest das beim Start, app/boot_permissions.py). null = Umgebungsvariable
    # PUID/PGID bzw. root. Änderung greift nach Neustart („Jetzt anwenden“).
    "permissions": {
        "puid": None,
        "pgid": None,
        "umask": "",
        "fix_on_next_start": False,
    },
    # Login für Web-UI und API (app/auth.py). Wird nur über /auth/* geändert,
    # POST /config fasst diesen Bereich nie an. Gespeichert werden nur Hashes.
    # Passwort vergessen: enabled auf false setzen und neu starten.
    "auth": {
        "enabled": False,
        "username": "",
        "password_hash": "",  # nosec B105 – leerer Standardwert/Platzhalter, kein Passwort
        "api_key_hash": "",
        "session_days": 30,
    },
    # Aktualisierung der aniworld-Bibliothek im laufenden Betrieb.
    # mode: "manual" = nur Hinweis in der Web-UI, "auto" = selbst installieren.
    # version: "latest" oder eine feste PyPI-Version wie "5.8.2".
    "aniworld_update": {
        "mode": "manual",
        "version": "latest",
    },
    "data": {
        "folder": str(DEFAULT_DATA_DIR),
        # Anzahl täglicher DB-Sicherungen in <data>/backups (0 = aus).
        # Vor Schema-Migrationen wird unabhängig davon immer gesichert.
        "backup_keep": 7,
    },
    "logging": {
        "log_retention_days": 7,
        # debug | info | warn – steuert, was ueberhaupt geschrieben wird.
        # Details siehe app/logger.py.
        "level": "info",
    },
}


def min_duration_seconds_for(cfg: dict, series_url: str, is_film: bool = False) -> float:
    """Mindestlaufzeit in Sekunden für eine Serie (0 = nicht prüfen).

    Ausnahmen in download.min_duration_exceptions dürfen als Serien-URL (beliebige
    bekannte Domain, auch mit Staffel/Folge) oder als Serien-Key
    ("aniworld:naruto") angegeben werden.
    """
    dl_cfg = cfg.get("download", {}) or {}
    try:
        minutes = float(dl_cfg.get("min_duration_minutes", 10) or 0)
    except (TypeError, ValueError):
        minutes = 0
    if minutes <= 0:
        return 0

    from .domains import get_base_url, get_series_key  # lazy: config ← domains

    key = get_series_key(get_base_url(series_url)) or get_series_key(series_url)
    for entry in dl_cfg.get("min_duration_exceptions", []) or []:
        entry = str(entry).strip()
        if not entry:
            continue
        entry_key = entry.lower() if ":" in entry and "/" not in entry else (
            get_series_key(get_base_url(entry)) or get_series_key(entry)
        )
        if key and entry_key == key:
            return 0
    return minutes * 60


VALID_LANGUAGES = ["German Dub", "German Sub", "English Dub", "English Sub"]
VALID_LOG_LEVELS = ["debug", "info", "warn"]
VALID_MODES = [None, "default", "german", "new", "check", "german_new"]
VALID_STORAGE_MODES = ["standard", "separate"]
VALID_FILM_NAMING_MODES = ["local", "jellyfin"]
VALID_ANIWORLD_UPDATE_MODES = ["manual", "auto"]
# Feste aniworld-Version (PEP 440, ohne Epoch/lokale Teile) – wird an pip übergeben.
ANIWORLD_VERSION_RE = re.compile(r"^\d+(\.\d+){0,3}((a|b|rc)\d+)?(\.post\d+)?(\.dev\d+)?$")
AUTOMATION_MODES = ["german", "new", "german_new"]


# ──────────────────────── Konto-Token (remember_token) ────────────────────────
# Zuordnung: Config-Schlüssel → Umgebungsvariable der aniworld-Library.
# Quelle: AniWorld-Downloader src/aniworld/models/common/http.py
# (PLAYER_ACCOUNT_SETTINGS), eingeführt in v5.8.0.
ACCOUNT_TOKEN_SETTINGS: Dict[str, Dict[str, str]] = {
    "aniworld": {
        "key": "aniworld_remember_token",
        "env": "ANIWORLD_ANIWORLD_REMEMBER_TOKEN",
        "host": "aniworld.to",
    },
    "serienstream": {
        "key": "serienstream_remember_token",
        "env": "ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN",
        "host": "serienstream.to",
    },
}

# Wird statt eines gespeicherten Tokens an den Browser geschickt. Enthält '*',
# das in einem gültigen Token nie vorkommt → kommt dieser Wert per POST zurück,
# bleibt der gespeicherte Token unverändert.
TOKEN_MASK = "********"  # nosec B105 – leerer Standardwert/Platzhalter, kein Passwort
_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/%=\-]+")  # wie in der aniworld-Library
_TOKEN_MAX_LEN = 4096


def clean_account_token(value: Any) -> str:
    """Trimmt einen eingefügten Token und entfernt ein 'remember_token='-Präfix.

    Hilft, wenn aus den DevTools die ganze Cookie-Zeile kopiert wurde.
    """
    text = str(value or "").strip().strip('"').strip("'").strip()
    if text.lower().startswith("remember_token="):
        text = text.split("=", 1)[1].strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    return text


def is_valid_account_token(value: Any) -> bool:
    """Leer ist erlaubt (= kein Token). Sonst nur Cookie-Zeichen, wie upstream."""
    if value in (None, ""):
        return True
    return (
        isinstance(value, str)
        and len(value) <= _TOKEN_MAX_LEN
        and bool(_TOKEN_RE.fullmatch(value))
    )


def mask_account_tokens(cfg: dict) -> dict:
    """Kopie der Config, in der gesetzte Tokens durch TOKEN_MASK ersetzt sind.

    Für alles, was die Config nach außen gibt (GET /config, Logs).
    """
    masked = dict(cfg)
    accounts = dict(cfg.get("accounts") or {})
    for entry in ACCOUNT_TOKEN_SETTINGS.values():
        if accounts.get(entry["key"]):
            accounts[entry["key"]] = TOKEN_MASK
    masked["accounts"] = accounts
    return masked


def merge_account_tokens(new_cfg: dict, stored_cfg: dict) -> dict:
    """Übernimmt Tokens aus einem POST: Maske = unverändert, sonst bereinigen.

    "" löscht den Token, ein neuer Wert ersetzt ihn.
    """
    accounts = new_cfg.get("accounts")
    if not isinstance(accounts, dict):
        return new_cfg
    stored = (stored_cfg.get("accounts") or {}) if isinstance(stored_cfg, dict) else {}
    result = dict(accounts)
    for entry in ACCOUNT_TOKEN_SETTINGS.values():
        key = entry["key"]
        if key not in result:
            continue
        if result[key] == TOKEN_MASK:
            result[key] = stored.get(key, "")
        elif result[key] is None:
            result[key] = ""
        elif isinstance(result[key], str):
            result[key] = clean_account_token(result[key])
    out = dict(new_cfg)
    out["accounts"] = result
    return out


def get_account_status(cfg: dict) -> Dict[str, bool]:
    """{'aniworld': True, 'serienstream': False} – ob ein Token gespeichert ist."""
    accounts = cfg.get("accounts") or {}
    return {site: bool(accounts.get(e["key"])) for site, e in ACCOUNT_TOKEN_SETTINGS.items()}


def get_account_env(cfg: dict, site: Optional[str] = None) -> Dict[str, str]:
    """Umgebungsvariablen für den aniworld-Prozess.

    Args:
        site: 'aniworld' / 'serienstream' → nur der Token dieser Seite;
              None → alle gesetzten Tokens.
    Leere Tokens werden NICHT gesetzt, damit ein Wert aus der Umgebung
    (Docker env_file, ~/.aniworld/.env) weiter greift.
    """
    accounts = cfg.get("accounts") or {}
    env: Dict[str, str] = {}
    for name, entry in ACCOUNT_TOKEN_SETTINGS.items():
        if site is not None and name != site:
            continue
        token = accounts.get(entry["key"])
        if token and is_valid_account_token(token):
            env[entry["env"]] = token
    return env


# ──────────────────────── Sprach-Normalisierung ────────────────────────
# Zentral hier, damit Downloader (gescrapte Labels) und Datenbank
# (gewünschte Sprachen pro Eintrag) dieselben Namen verwenden.

_LANGUAGE_ALIASES = {
    "german dub": "German Dub",
    "german": "German Dub",
    "deutsch": "German Dub",
    "de": "German Dub",
    "german sub": "German Sub",
    "deutsch sub": "German Sub",
    "deutsch untertitel": "German Sub",
    "english dub": "English Dub",
    "english": "English Dub",
    "en": "English Dub",
    "english sub": "English Sub",
    "englisch sub": "English Sub",
    "englische untertitel": "English Sub",
}


def normalize_language_label(label: Any) -> str:
    """
    Normalisiert ein Sprach-Label auf einen internen Namen.

    Unbekannte Labels werden unverändert (nur getrimmt) zurückgegeben, damit
    gescrapte Sprachen von der Webseite nicht verloren gehen.
    """
    text = str(label or "").strip()
    return _LANGUAGE_ALIASES.get(text.lower(), text)


def normalize_language_list(languages: Any, strict: bool = False) -> List[str]:
    """
    Normalisiert eine Sprachliste, entfernt Duplikate, behält die Reihenfolge.

    Args:
        languages: Liste beliebiger Sprach-Labels
        strict:    True → nur Sprachen aus VALID_LANGUAGES behalten
                   (für die gewünschten Sprachen eines DB-Eintrags)
    """
    if not isinstance(languages, (list, tuple, set)):
        return []

    normalized: List[str] = []
    seen: set = set()
    for lang in languages:
        norm = normalize_language_label(lang)
        if not norm or norm in seen:
            continue
        if strict and norm not in VALID_LANGUAGES:
            continue
        seen.add(norm)
        normalized.append(norm)
    return normalized


def sort_languages_by_priority(languages: List[str], cfg: Optional[dict] = None) -> List[str]:
    """
    Sortiert Sprachen nach der global konfigurierten Prioritäts-Kaskade.

    Dadurch wird bei Mehrsprach-Einträgen immer zuerst die höchstpriorisierte
    Sprache (i.d.R. German Dub) geladen. Unbekannte Sprachen landen am Ende.
    """
    priority = (cfg or {}).get("languages") or DEFAULT_CONFIG["languages"]
    order = {lang: idx for idx, lang in enumerate(priority)}
    return sorted(languages, key=lambda lang: (order.get(lang, len(order)), lang))


def _is_valid_webhook_url(url: str) -> bool:
    if not url:
        return True
    if not isinstance(url, str):
        return False
    return url.startswith("https://") or url.startswith("http://")


def _validate_string_list(values: Any) -> bool:
    return isinstance(values, list) and all(isinstance(v, str) for v in values)


def _is_bare_host(value: Any) -> bool:
    """Prüft, ob ein Wert ein reiner Host ist ('serienstream.to', '186.2.175.5')."""
    text = str(value or "").strip()
    if not text:
        return False
    return "://" not in text and "/" not in text and " " not in text


def _is_hidden_final_folder(path_value: Any) -> bool:
    """Prüft, ob das finale Pfadsegment (letzter Ordnername) mit '.' beginnt.

    Nur das letzte Segment wird geprüft – Zwischensegmente mit Punkt sind erlaubt:
      OK:      /app/Downloads           → letztes Segment 'Downloads'
      OK:      /app/.hidden/lokal       → letztes Segment 'lokal'
      FEHLER:  /app/.Downloads          → letztes Segment '.Downloads'
    """
    if not isinstance(path_value, str):
        return False

    raw = path_value.strip()
    if not raw:
        return False

    folder_name = Path(raw).name
    return bool(folder_name) and folder_name.startswith(".")


def _deep_merge(base: dict, override: dict) -> dict:
    """Merge override into base recursively, keeping base keys as defaults."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _get_config_path(data_folder: Optional[str] = None) -> Path:
    """Return the path to config.yaml."""
    folder = Path(data_folder) if data_folder else DEFAULT_DATA_DIR
    return folder / "config.yaml"


def _ensure_dirs(cfg: dict) -> None:
    """Create necessary directories from config."""
    data_folder = cfg.get("data", {}).get("folder", str(DEFAULT_DATA_DIR))
    os.makedirs(data_folder, exist_ok=True)

    storage = cfg.get("storage", {})
    mode = storage.get("mode", "standard")
    download_path = storage.get("download_path", str(DEFAULT_DOWNLOAD_DIR))
    os.makedirs(download_path, exist_ok=True)

    if mode == "separate":
        for key in ["anime_path", "series_path"]:
            p = storage.get(key)
            if p:
                os.makedirs(p, exist_ok=True)
        if storage.get("anime_separate_movies"):
            p = storage.get("anime_movies_path")
            if p:
                os.makedirs(p, exist_ok=True)
        if storage.get("serien_separate_movies"):
            p = storage.get("serien_movies_path")
            if p:
                os.makedirs(p, exist_ok=True)


def is_valid_aniworld_version_setting(value: Any) -> bool:
    """'latest' oder eine konkrete Versionsnummer (keine pip-Optionen o.ä.)."""
    return isinstance(value, str) and (value == "latest" or bool(ANIWORLD_VERSION_RE.match(value)))


def get_aniworld_update_settings(cfg: Optional[dict] = None) -> Dict[str, str]:
    """Modus und Zielversion für aniworld-Updates, mit Fallback auf Standardwerte."""
    raw = (cfg if cfg is not None else load_config()).get("aniworld_update") or {}
    mode = raw.get("mode") if raw.get("mode") in VALID_ANIWORLD_UPDATE_MODES else "manual"
    version = raw.get("version", "latest")
    if not is_valid_aniworld_version_setting(version):
        version = "latest"
    return {"mode": mode, "version": version}


def validate_config(cfg: dict) -> List[str]:
    """Validate config and return list of error messages (empty = valid)."""
    errors = []

    # Server
    port = cfg.get("server", {}).get("port", 5050)
    if not isinstance(port, int) or not (1 <= port <= 65535):
        errors.append(f"server.port muss zwischen 1 und 65535 liegen, ist: {port}")

    allowed_origins = cfg.get("server", {}).get("allowed_origins", [])
    if not _validate_string_list(allowed_origins):
        errors.append("server.allowed_origins muss eine Liste von Strings sein")
    elif any(not o.startswith(("http://", "https://")) for o in allowed_origins):
        errors.append("server.allowed_origins: Einträge müssen mit http:// oder https:// beginnen")

    # Languages
    langs = cfg.get("languages", [])
    if not isinstance(langs, list) or len(langs) == 0:
        errors.append("languages muss eine nicht-leere Liste sein")
    else:
        for lang in langs:
            if lang not in VALID_LANGUAGES:
                errors.append(f"Ungültige Sprache: '{lang}'. Erlaubt: {VALID_LANGUAGES}")

    # Domains
    domains_cfg = cfg.get("domains", {})
    if not isinstance(domains_cfg, dict):
        errors.append("domains muss ein Objekt sein")
    else:
        for platform in DEFAULT_DOMAINS:
            entry = domains_cfg.get(platform, {})
            if not isinstance(entry, dict):
                errors.append(f"domains.{platform} muss ein Objekt sein")
                continue

            canonical = entry.get("canonical", "")
            if not isinstance(canonical, str) or not canonical.strip():
                errors.append(f"domains.{platform}.canonical darf nicht leer sein")
            elif not _is_bare_host(canonical):
                errors.append(
                    f"domains.{platform}.canonical muss ein reiner Host sein "
                    f"(ohne Protokoll und ohne '/'), ist: '{canonical}'"
                )

            aliases = entry.get("aliases", [])
            if not _validate_string_list(aliases):
                errors.append(f"domains.{platform}.aliases muss eine Liste von Strings sein")
            else:
                for alias in aliases:
                    if not _is_bare_host(alias):
                        errors.append(
                            f"domains.{platform}.aliases: '{alias}' muss ein reiner Host sein "
                            f"(ohne Protokoll und ohne '/')"
                        )

    # Storage
    storage = cfg.get("storage", {})
    mode = storage.get("mode", "standard")
    if mode not in VALID_STORAGE_MODES:
        errors.append(f"storage.mode muss 'standard' oder 'separate' sein, ist: '{mode}'")

    film_naming_mode = storage.get("film_naming_mode", "local")
    if film_naming_mode not in VALID_FILM_NAMING_MODES:
        errors.append(f"storage.film_naming_mode muss 'local' oder 'jellyfin' sein, ist: '{film_naming_mode}'")

    download_path = storage.get("download_path", "")
    if not download_path or not isinstance(download_path, str):
        errors.append("storage.download_path darf nicht leer sein")
    elif _is_hidden_final_folder(download_path):
        errors.append("storage.download_path darf nicht mit '.' beginnen")

    if mode == "separate":
        final_targets = [
            ("storage.anime_path", storage.get("anime_path")),
            ("storage.series_path", storage.get("series_path")),
        ]
        if storage.get("anime_separate_movies"):
            final_targets.append(("storage.anime_movies_path", storage.get("anime_movies_path")))
        if storage.get("serien_separate_movies"):
            final_targets.append(("storage.serien_movies_path", storage.get("serien_movies_path")))

        for key, path_value in final_targets:
            if _is_hidden_final_folder(path_value):
                errors.append(f"{key} darf nicht mit '.' beginnen")

    # Download
    dl = cfg.get("download", {})
    min_free = dl.get("min_free_gb", 2.0)
    if not isinstance(min_free, (int, float)) or min_free < 0:
        errors.append(f"download.min_free_gb muss >= 0 sein, ist: {min_free}")

    autostart = dl.get("autostart_mode")
    if autostart is not None and autostart not in VALID_MODES:
        errors.append(f"download.autostart_mode ungültig: '{autostart}'")

    # Automation
    automation = cfg.get("automation", {})
    if not isinstance(automation.get("enabled", False), bool):
        errors.append("automation.enabled muss true oder false sein")

    for mode in AUTOMATION_MODES:
        mode_cfg = automation.get(mode, {})
        if not isinstance(mode_cfg, dict):
            errors.append(f"automation.{mode} muss ein Objekt sein")
            continue

        enabled = mode_cfg.get("enabled", False)
        if not isinstance(enabled, bool):
            errors.append(f"automation.{mode}.enabled muss true oder false sein")

        schedule = mode_cfg.get("schedule", "")
        if schedule and not isinstance(schedule, str):
            errors.append(f"automation.{mode}.schedule muss ein String sein")
        elif schedule:
            if croniter is None:
                errors.append(f"automation.{mode}.schedule kann nicht geprüft werden (croniter fehlt)")
            elif not croniter.is_valid(schedule):
                errors.append(f"automation.{mode}.schedule ist kein gültiger Cron-Ausdruck: '{schedule}'")

        interval_minutes = mode_cfg.get("interval_minutes", 0)
        if not isinstance(interval_minutes, int) or interval_minutes < 0:
            errors.append(f"automation.{mode}.interval_minutes muss eine ganze Zahl >= 0 sein")

        if enabled and not schedule and interval_minutes == 0:
            errors.append(f"automation.{mode}: Bei aktiviertem Modus muss schedule oder interval_minutes gesetzt sein")

        webhook = mode_cfg.get("discord_webhook", "")
        if not _is_valid_webhook_url(webhook):
            errors.append(f"automation.{mode}.discord_webhook muss mit http:// oder https:// beginnen")

        notify_on_empty = mode_cfg.get("notify_on_empty", False)
        if not isinstance(notify_on_empty, bool):
            errors.append(f"automation.{mode}.notify_on_empty muss true oder false sein")

        filter_mode = str(mode_cfg.get("filter_mode", "whitelist") or "whitelist").lower()
        if filter_mode not in ("whitelist", "blacklist", "off"):
            errors.append(f"automation.{mode}.filter_mode muss whitelist, blacklist oder off sein")

        whitelist = mode_cfg.get("whitelist", [])
        if not _validate_string_list(whitelist):
            errors.append(f"automation.{mode}.whitelist muss eine Liste von Strings sein")

        blacklist = mode_cfg.get("blacklist", [])
        if not _validate_string_list(blacklist):
            errors.append(f"automation.{mode}.blacklist muss eine Liste von Strings sein")

    # Konten (Token-Wert nie in die Fehlermeldung schreiben!)
    accounts = cfg.get("accounts", {})
    if not isinstance(accounts, dict):
        errors.append("accounts muss ein Objekt sein")
    else:
        for entry in ACCOUNT_TOKEN_SETTINGS.values():
            if not is_valid_account_token(accounts.get(entry["key"], "")):
                errors.append(
                    f"accounts.{entry['key']}: ungültiger Token – nur den Wert des "
                    f"Cookies 'remember_token' von {entry['host']} einfügen"
                )

    # aniworld-Update
    aw_update = cfg.get("aniworld_update", {})
    if not isinstance(aw_update, dict):
        errors.append("aniworld_update muss ein Objekt sein")
    else:
        if aw_update.get("mode", "manual") not in VALID_ANIWORLD_UPDATE_MODES:
            errors.append(f"aniworld_update.mode muss einer von {VALID_ANIWORLD_UPDATE_MODES} sein")
        if not is_valid_aniworld_version_setting(aw_update.get("version", "latest")):
            errors.append("aniworld_update.version muss 'latest' oder eine Versionsnummer wie 5.8.2 sein")

    # Logging
    logging_cfg = cfg.get("logging", {}) or {}
    # Fehlender Schluessel ist in Ordnung – _deep_merge setzt dann den Standard.
    # Ein GESETZTER, aber unbekannter Wert ist ein Fehler (auch "").
    level = logging_cfg.get("level", None)
    if level is not None and str(level).strip().lower() not in VALID_LOG_LEVELS:
        errors.append(f"logging.level muss einer von {VALID_LOG_LEVELS} sein")

    jf = cfg.get("jellyfin", {}) or {}
    jf_url = str(jf.get("url") or "").strip()
    if jf_url and not jf_url.startswith(("http://", "https://")):
        errors.append("jellyfin.url muss mit http:// oder https:// beginnen")
    if jf.get("enabled") and not (jf_url and jf.get("api_key")):
        errors.append("jellyfin.enabled erfordert URL und API-Key")

    perm = cfg.get("permissions", {}) or {}
    for key in ("puid", "pgid"):
        val = perm.get(key)
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or not (0 <= val <= 65535)):
            errors.append(f"permissions.{key} muss leer oder eine Zahl von 0 bis 65535 sein")
    if perm.get("umask") not in (None, "") and not re.fullmatch(r"0?[0-7]{3}", str(perm.get("umask"))):
        errors.append("permissions.umask muss leer oder dreistellig oktal sein (z.B. 022 oder 002)")

    auth_cfg = cfg.get("auth", {}) or {}
    if auth_cfg.get("enabled") and not (auth_cfg.get("username") and auth_cfg.get("password_hash")):
        errors.append("auth.enabled erfordert Benutzername und Passwort")
    session_days = auth_cfg.get("session_days", 30)
    if isinstance(session_days, bool) or not isinstance(session_days, int) or not (1 <= session_days <= 365):
        errors.append("auth.session_days muss zwischen 1 und 365 liegen")

    dl_cfg = cfg.get("download", {}) or {}
    min_dur = dl_cfg.get("min_duration_minutes", 10)
    if isinstance(min_dur, bool) or not isinstance(min_dur, (int, float)) or not (0 <= min_dur <= 600):
        errors.append("download.min_duration_minutes muss zwischen 0 und 600 liegen")
    if not _validate_string_list(dl_cfg.get("min_duration_exceptions", [])):
        errors.append("download.min_duration_exceptions muss eine Liste von Strings sein")

    backup_keep = (cfg.get("data", {}) or {}).get("backup_keep", 7)
    if isinstance(backup_keep, bool) or not isinstance(backup_keep, int) or not (0 <= backup_keep <= 365):
        errors.append("data.backup_keep muss zwischen 0 und 365 liegen")

    retention = logging_cfg.get("log_retention_days", 7)
    if not isinstance(retention, int) or not (1 <= retention <= 365):
        errors.append("logging.log_retention_days muss zwischen 1 und 365 liegen")

    return errors


def load_config(data_folder: Optional[str] = None) -> dict:
    """
    Load config from YAML file. Creates default config if not found.
    Merges missing keys from DEFAULT_CONFIG.
    """
    config_path = _get_config_path(data_folder)

    if not config_path.exists():
        os.makedirs(config_path.parent, exist_ok=True)
        save_config(DEFAULT_CONFIG.copy(), data_folder)
        return DEFAULT_CONFIG.copy()

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            user_cfg = yaml.safe_load(f) or {}
    except Exception:
        # Corrupted file → backup and recreate
        backup = config_path.with_suffix(".yaml.bak")
        shutil.copy2(config_path, backup)
        save_config(DEFAULT_CONFIG.copy(), data_folder)
        return DEFAULT_CONFIG.copy()

    # Merge defaults for missing keys
    merged = _deep_merge(DEFAULT_CONFIG, user_cfg)

    # Validate
    errors = validate_config(merged)
    if errors:
        print(f"[CONFIG-WARN] Validierungsfehler: {errors}")

    _ensure_dirs(merged)
    return merged


def save_config(cfg: dict, data_folder: Optional[str] = None) -> bool:
    """Atomic save of config to YAML file."""
    config_path = _get_config_path(data_folder)
    os.makedirs(config_path.parent, exist_ok=True)
    tmp_path = config_path.with_suffix(".yaml.tmp")

    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            yaml.dump(
                cfg,
                f,
                default_flow_style=False,
                allow_unicode=True,
                sort_keys=False,
            )
        os.replace(tmp_path, config_path)
        return True
    except Exception as e:
        print(f"[CONFIG-ERROR] save_config: {e}")
        if tmp_path.exists():
            tmp_path.unlink()
        return False


def get_data_folder(cfg: Optional[dict] = None) -> str:
    """Return the data folder path from config or default."""
    if cfg:
        return cfg.get("data", {}).get("folder", str(DEFAULT_DATA_DIR))
    return str(DEFAULT_DATA_DIR)


def get_film_naming_mode(cfg: dict) -> str:
    """Return the configured film naming mode ('local' or 'jellyfin')."""
    return cfg.get("storage", {}).get("film_naming_mode", "local")


def get_download_path(cfg: dict, url: str, is_film: bool = False) -> str:
    """
    Determine the download base path for a given URL based on storage config.

    Args:
        cfg: Loaded config dict
        url: Series URL (determines anime vs series)
        is_film: Whether the download is a film/movie
    """
    storage = cfg.get("storage", {})
    mode = storage.get("mode", "standard")
    download_path = storage.get("download_path", str(DEFAULT_DOWNLOAD_DIR))

    if mode == "standard":
        return download_path

    # Separate mode
    from .domains import is_aniworld
    is_anime = is_aniworld(url)

    if is_anime:
        if is_film and storage.get("anime_separate_movies"):
            return storage.get("anime_movies_path", download_path)
        return storage.get("anime_path", download_path)
    else:
        if is_film and storage.get("serien_separate_movies"):
            return storage.get("serien_movies_path", download_path)
        return storage.get("series_path", download_path)
