"""
AniLoader – API-Endpunkte.

Alle REST-Endpunkte für die Web-UI und das Tampermonkey-Skript.
"""

import os
from copy import deepcopy
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Body, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse,
)
from fastapi.templating import Jinja2Templates

from .. import database as db
from .. import aniloader_version, aniworld_updater
from .. import auth, automation, domains, downloader, jellyfin, scraper
from .. import episodes as episodes_db
from .. import season_mapping
from ..config import (
    ACCOUNT_TOKEN_SETTINGS,
    DEFAULT_CONFIG,
    TOKEN_MASK,
    VALID_LANGUAGES,
    _deep_merge,
    clean_account_token,
    get_account_status,
    is_valid_account_token,
    mask_account_tokens,
    merge_account_tokens,
    get_data_folder,
    get_download_path,
    get_film_naming_mode,
    load_config,
    save_config,
    validate_config,
)
from ..file_manager import count_episodes_on_disk, get_free_space_gb
from ..library_tools import migrate_film_naming
from ..logger import (
    get_all_logs, get_last_run_log, get_level_name, get_log_from_offset, log, read_log_slice,
)
from ..logger import set_level as set_log_level
from .security import POSTER_MAX_BYTES, is_image_content_type, is_poster_url_allowed

router = APIRouter()

# Templates
TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "web" / "templates"
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))

# In-Memory-Cache für Poster-URLs (vermeidet wiederholte HTTP-Requests)
# Begrenzt auf _POSTER_CACHE_MAX Einträge – älteste werden bei Überschreitung entfernt.
_poster_cache: dict = {}
_POSTER_CACHE_MAX = 500


# ──────────────────────── Hilfsfunktionen ────────────────────────


def _data_folder() -> str:
    cfg = load_config()
    return get_data_folder(cfg)


def _known_hosts_label() -> str:
    """Lesbare Liste der kanonischen Domains für Fehlermeldungen."""
    return " und ".join(domains.canonical_host(p) for p in domains.DEFAULT_DOMAINS)


def _poster_referer(image_url: str) -> str:
    """Referer für den Poster-Proxy – kanonische Domain der erkannten Plattform."""
    platform = domains.ANIWORLD if domains.is_aniworld(image_url) else domains.SERIENSTREAM
    return f"{domains.canonical_origin(platform)}/"


# ──────────────────────── Web-UI ────────────────────────


@router.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Haupt-Webinterface."""
    return templates.TemplateResponse(request, "index.html")


# ──────────────────────── Login ────────────────────────
# Prüfung pro Request: Middleware in api/server.py, Logik in app/auth.py.


def client_id(request: Request) -> str:
    """Kennung für die Fehlversuchs-Sperre (IP des direkten Gegenübers)."""
    return request.client.host if request.client else "unbekannt"


def _is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0]
    return proto.strip().lower() == "https"


def _safe_next(target: Optional[str]) -> str:
    # Nur relative Pfade – kein Weiterleiten auf fremde Seiten nach dem Login
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if not auth.is_enabled(load_config().get("auth")):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"next": _safe_next(request.query_params.get("next"))})


@router.post("/login")
async def login(request: Request):
    """Login per Formular (Web-UI) oder JSON. Setzt das Session-Cookie."""
    cfg = load_config()
    auth_cfg = cfg.get("auth", {})
    is_json = "application/json" in (request.headers.get("content-type") or "")
    try:
        data = await request.json() if is_json else dict(await request.form())
    except Exception:
        data = {}
    username = str(data.get("username") or "")
    password = str(data.get("password") or "")
    next_url = _safe_next(str(data.get("next") or "/"))

    def _fail(message: str, code: int):
        if is_json:
            return JSONResponse(status_code=code, content={"status": "error", "message": message})
        return templates.TemplateResponse(
            request, "login.html", {"next": next_url, "error": message, "username": username},
            status_code=code,
        )

    if not auth.is_enabled(auth_cfg):
        return _fail("Login ist nicht aktiviert", 400)

    client = client_id(request)
    if auth.is_locked(client):
        log(f"[AUTH] Login gesperrt (zu viele Fehlversuche): {client}")
        return _fail("Zu viele Fehlversuche – bitte 15 Minuten warten", 429)

    if not auth.check_credentials(username, password, auth_cfg):
        auth.record_failure(client)
        log(f"[AUTH] Fehlgeschlagener Login für '{username}' von {client}")
        return _fail("Benutzername oder Passwort falsch", 401)

    auth.clear_failures(client)
    secret = auth.load_secret(get_data_folder(cfg))
    cookie = auth.make_session_cookie(username, auth_cfg, secret)
    resp = JSONResponse({"status": "ok"}) if is_json else RedirectResponse(next_url, status_code=303)
    resp.set_cookie(
        auth.COOKIE_NAME, cookie,
        max_age=int(auth_cfg.get("session_days") or auth.DEFAULT_SESSION_DAYS) * 86400,
        httponly=True, samesite="lax", secure=_is_https(request), path="/",
    )
    log(f"[AUTH] Login: {username} von {client}")
    return resp


@router.post("/logout")
async def logout(request: Request):
    is_json = "application/json" in (request.headers.get("content-type") or "")
    resp = JSONResponse({"status": "ok"}) if is_json else RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


@router.get("/auth/status")
async def auth_status(request: Request):
    """Login-Einstellungen ohne Hashes + wer gerade angemeldet ist."""
    info = auth.public_auth_config(load_config().get("auth"))
    info["user"] = getattr(request.state, "user", None)
    return info


@router.post("/auth/settings")
async def auth_settings(request: Request):
    """
    Login ein-/ausschalten, Benutzername/Passwort ändern.

    Body: {enabled, username, new_password?, current_password?, session_days?}
    Ist schon ein Passwort gesetzt, muss für jede Änderung das aktuelle
    Passwort mitkommen – eine geklaute Session reicht dafür nicht.
    """
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Ungültige Anfrage"})

    cfg = load_config()
    current = dict(DEFAULT_CONFIG.get("auth", {}), **(cfg.get("auth") or {}))
    client = client_id(request)

    if current.get("password_hash"):
        if auth.is_locked(client):
            return JSONResponse(status_code=429, content={"status": "error",
                                "message": "Zu viele Fehlversuche – bitte 15 Minuten warten"})
        if not auth.verify_password(str(body.get("current_password") or ""), current["password_hash"]):
            auth.record_failure(client)
            return JSONResponse(status_code=403, content={"status": "error",
                                "message": "Aktuelles Passwort ist falsch"})
        auth.clear_failures(client)

    username = str(body.get("username", current.get("username") or "")).strip()
    new_password = str(body.get("new_password") or "")
    updated = dict(current)
    updated["username"] = username
    if new_password:
        if len(new_password) < 8:
            return JSONResponse(status_code=400, content={"status": "error",
                                "message": "Passwort muss mindestens 8 Zeichen haben"})
        updated["password_hash"] = auth.hash_password(new_password)
    if "enabled" in body:
        updated["enabled"] = bool(body.get("enabled"))
    if "session_days" in body:
        try:
            updated["session_days"] = int(body.get("session_days"))
        except (TypeError, ValueError):
            updated["session_days"] = -1

    new_cfg = dict(cfg)
    new_cfg["auth"] = updated
    errors = validate_config(new_cfg)
    if errors:
        return JSONResponse(status_code=400, content={"status": "error", "errors": errors,
                                                      "message": "; ".join(errors)})
    if not save_config(new_cfg):
        return JSONResponse(status_code=500, content={"status": "error", "message": "Speichern fehlgeschlagen"})

    log(f"[AUTH] Login-Einstellungen geändert (aktiv: {updated['enabled']}, Benutzer: {username or '-'})")
    resp = JSONResponse({"status": "ok", **auth.public_auth_config(updated)})
    if updated["enabled"] and (new_password or not current.get("enabled")):
        # Neues Passwort macht alte Sessions ungültig – den eigenen Browser gleich neu anmelden
        secret = auth.load_secret(get_data_folder(cfg))
        resp.set_cookie(
            auth.COOKIE_NAME, auth.make_session_cookie(username, updated, secret),
            max_age=int(updated.get("session_days") or 30) * 86400,
            httponly=True, samesite="lax", secure=_is_https(request), path="/",
        )
    return resp


@router.post("/auth/api_key")
async def create_api_key():
    """Erzeugt einen neuen API-Key (ersetzt den alten). Wird nur dieses eine Mal angezeigt."""
    cfg = load_config()
    key = auth.new_api_key()
    cfg.setdefault("auth", {})["api_key_hash"] = auth.hash_api_key(key)
    if not save_config(cfg):
        return JSONResponse(status_code=500, content={"status": "error", "message": "Speichern fehlgeschlagen"})
    log("[AUTH] Neuer API-Key erzeugt")
    return {"status": "ok", "api_key": key}


@router.delete("/auth/api_key")
async def delete_api_key():
    cfg = load_config()
    cfg.setdefault("auth", {})["api_key_hash"] = ""
    if not save_config(cfg):
        return JSONResponse(status_code=500, content={"status": "error", "message": "Speichern fehlgeschlagen"})
    log("[AUTH] API-Key gelöscht")
    return {"status": "ok"}


# ──────────────────────── Health / Status ────────────────────────


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.get("/status")
async def get_status():
    """Aktueller Download-Status inkl. Warteschlange."""
    result = downloader.get_status()
    result["queue"] = downloader.get_queue()
    return result


# ──────────────────────── Live-Status (Server-Sent Events) ────────────────────────
# Ersetzt das Polling von /status und /last_run in der Web-UI: der Server schickt
# nur dann etwas, wenn sich etwas geändert hat. Fällt die Verbindung weg, pollt
# die Web-UI wie bisher.

_SSE_TICK_RUNNING = 1.0
_SSE_TICK_IDLE = 3.0
_SSE_HEARTBEAT = 20.0
_SSE_LOG_TAIL = 8192


def _sse(event: str, data: dict) -> str:
    import json as _json
    payload = _json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


@router.get("/events")
async def events(request: Request):
    """Event-Stream: ``status`` (inkl. Warteschlange), ``log`` (Ende des Lauf-Logs), ``history``."""
    import asyncio
    import time as _time

    async def stream():
        last_status = None
        last_log_size = None
        last_downloaded = None
        last_beat = _time.monotonic()
        yield "retry: 3000\n\n"
        while True:
            if await request.is_disconnected():
                return
            # deepcopy: get_status() kopiert nur flach – "progress" wäre sonst
            # dasselbe Objekt und Änderungen fielen beim Vergleich nicht auf
            status = deepcopy(downloader.get_status())
            status["queue"] = downloader.get_queue()
            if status != last_status:
                yield _sse("status", status)
                last_status = status
                last_beat = _time.monotonic()

            try:
                log_slice = read_log_slice(tail_bytes=_SSE_LOG_TAIL)
            except Exception:
                log_slice = None
            if log_slice and log_slice.get("size") != last_log_size:
                yield _sse("log", {"text": log_slice.get("text", ""), "size": log_slice.get("size")})
                last_log_size = log_slice.get("size")
                last_beat = _time.monotonic()

            downloaded = (status.get("progress") or {}).get("downloaded_episodes")
            if downloaded != last_downloaded:
                if last_downloaded is not None:
                    yield _sse("history", {"downloaded_episodes": downloaded})
                last_downloaded = downloaded

            if _time.monotonic() - last_beat > _SSE_HEARTBEAT:
                yield ": ping\n\n"  # hält Proxys/Browser bei Laune
                last_beat = _time.monotonic()

            running = status.get("status") in ("running", "stopping")
            await asyncio.sleep(_SSE_TICK_RUNNING if running else _SSE_TICK_IDLE)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # nginx/NPM: Antwort nicht puffern, sonst kommen Events nur in Blöcken an
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/automation/status")
async def get_automation_status():
    """Status des Automation-Schedulers inkl. nächster Ausführungen."""
    return automation.get_scheduler_status()


@router.post("/automation/trigger/{mode}")
async def trigger_automation(mode: str):
    """Startet einen manuellen Automation-Lauf für den Modus."""
    if mode not in ("german", "new", "german_new"):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Ungültiger Modus"},
        )

    if downloader.is_running():
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "Download läuft bereits"},
        )

    ok, info = automation.trigger_mode(mode)
    if ok:
        return {"status": "ok", "mode": mode, "run_id": info}

    return JSONResponse(
        status_code=409,
        content={"status": "error", "message": info},
    )


@router.get("/automation/history")
async def get_automation_history(limit: int = Query(20, ge=1, le=200)):
    """Gibt die letzten Automation-Läufe zurück."""
    return {"history": automation.get_history(limit=limit)}


@router.get("/series")
async def get_all_series(q: Optional[str] = None):
    """Gibt alle Serien aus der Datenbank zurück für die Filterlisten-Auswahl."""
    data_folder = _data_folder()
    series = db.get_all_anime(
        data_folder,
        include_deleted=False,
        search=q,
        sort_by="title",
        sort_dir="ASC"
    )
    return {"series": [{"title": s["title"], "url": s["url"]} for s in series]}


# ──────────────────────── Download-Steuerung ────────────────────────


_VALID_DOWNLOAD_MODES = {"default", "german", "new", "check", "german_new"}


@router.post("/start_download")
async def start_download(request: Request):
    """Startet den Download mit einem bestimmten Modus."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    mode = body.get("mode", "default")

    if mode not in _VALID_DOWNLOAD_MODES:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Ungültiger Modus. Erlaubt: {sorted(_VALID_DOWNLOAD_MODES)}"},
        )

    if downloader.start_download(mode):
        return {"status": "ok", "mode": mode}
    return JSONResponse(
        status_code=409,
        content={"status": "error", "message": "Download läuft bereits"},
    )


@router.post("/stop_download")
async def stop_download():
    """Stoppt den Download nach der aktuellen Episode."""
    if downloader.request_stop():
        return {"status": "ok", "message": "Stop angefordert"}
    return JSONResponse(
        status_code=400,
        content={"status": "error", "message": "Kein Download aktiv"},
    )


# ──────────────────────── Benutzer & Rechte (PUID/PGID) ────────────────────────


def _in_docker() -> bool:
    return Path("/.dockerenv").exists() or os.environ.get("ANILOADER_IN_DOCKER") == "1"


def _effective_ids() -> dict:
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    return {"uid": getuid() if getuid else None, "gid": getgid() if getgid else None}


@router.get("/system/permissions")
async def get_permissions():
    """Gespeicherte PUID/PGID/UMASK, Umgebungswerte und aktueller Prozess-Benutzer."""
    perm = load_config().get("permissions", {}) or {}
    return {
        "puid": perm.get("puid"),
        "pgid": perm.get("pgid"),
        "umask": perm.get("umask") or "",
        "fix_on_next_start": bool(perm.get("fix_on_next_start")),
        "env": {k: os.environ.get(k, "") for k in ("PUID", "PGID", "UMASK")},
        "current": _effective_ids(),
        "in_docker": _in_docker(),
    }


@router.post("/system/permissions")
async def set_permissions(request: Request):
    """
    Speichert PUID/PGID/UMASK. Mit ``apply: true`` wird zusätzlich beim nächsten
    Start die Mediathek übernommen (wie FIX_PERMISSIONS) und AniLoader sofort
    neu gestartet – Docker startet den Container über die restart-Policy neu.
    """
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Ungültige Anfrage"})

    def _id(value):
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return -1

    cfg = load_config()
    perm = dict(cfg.get("permissions", {}) or {})
    perm["puid"] = _id(body.get("puid"))
    perm["pgid"] = _id(body.get("pgid"))
    perm["umask"] = str(body.get("umask") or "").strip()
    apply_now = bool(body.get("apply"))
    if apply_now:
        if not _in_docker():
            return JSONResponse(status_code=400, content={"status": "error",
                                "message": "„Jetzt anwenden“ geht nur im Docker-Container"})
        if downloader.is_running():
            return JSONResponse(status_code=409, content={"status": "error",
                                "message": "Erst den laufenden Download abwarten oder stoppen"})
        if aniworld_updater.is_updating():
            return JSONResponse(status_code=409, content={"status": "error",
                                "message": "aniworld wird gerade aktualisiert – bitte kurz warten"})
        perm["fix_on_next_start"] = bool(perm.get("puid"))
    cfg["permissions"] = perm

    errors = [e for e in validate_config(cfg) if e.startswith("permissions")]
    if errors:
        return JSONResponse(status_code=400, content={"status": "error", "errors": errors,
                                                      "message": "; ".join(errors)})
    if not save_config(cfg):
        return JSONResponse(status_code=500, content={"status": "error", "message": "Speichern fehlgeschlagen"})

    who = f"{perm['puid']}:{perm['pgid'] if perm['pgid'] is not None else perm['puid']}" if perm["puid"] else "root"
    log(f"[SYSTEM] Benutzer & Rechte gespeichert: {who}, UMASK {perm['umask'] or 'Standard'}")
    if apply_now:
        log("[SYSTEM] Neustart zum Anwenden von PUID/PGID …")
        _schedule_restart()
    return {"status": "ok", "restarting": apply_now}


def _schedule_restart(delay: float = 1.5) -> None:
    """Beendet den Prozess kurz nach der Antwort – Docker (restart: unless-stopped) startet neu."""
    import threading

    def _exit() -> None:
        import time as _t
        _t.sleep(delay)
        try:
            stop_scheduler_safely()
        finally:
            os._exit(0)

    threading.Thread(target=_exit, name="restart", daemon=True).start()


def stop_scheduler_safely() -> None:
    try:
        automation.stop_scheduler()
    except Exception:  # nosec B110 – Fehler hier bewusst ignoriert (best effort)
        pass


# ──────────────────────── Jellyfin ────────────────────────


@router.post("/jellyfin/test")
async def jellyfin_test(request: Request):
    """Verbindung prüfen. Body: {url, api_key} – api_key als Maske = gespeicherter Key."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    stored = load_config().get("jellyfin") or {}
    url = str((body or {}).get("url") or stored.get("url") or "")
    key = str((body or {}).get("api_key") or "")
    if not key or key == TOKEN_MASK:
        key = str(stored.get("api_key") or "")
    import asyncio
    ok, message = await asyncio.to_thread(jellyfin.test_connection, url, key)
    return {"status": "ok" if ok else "error", "message": message}


@router.post("/jellyfin/refresh")
async def jellyfin_refresh():
    cfg = load_config()
    if not jellyfin.is_configured(cfg):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Jellyfin ist nicht eingerichtet"})
    import asyncio
    ok = await asyncio.to_thread(jellyfin.refresh_library, cfg)
    return {"status": "ok" if ok else "error", "message": "Scan angestoßen" if ok else "Scan fehlgeschlagen (siehe Log)"}


# ──────────────────────── Warteschlange ────────────────────────


def _enqueue_response(result: dict):
    if result.get("error"):
        return JSONResponse(status_code=400, content={"status": "error", "message": result["error"]})
    return {"status": "ok", **result}


@router.get("/queue")
async def get_queue():
    return {"queue": downloader.get_queue(), "running": downloader.is_running()}


@router.post("/queue")
async def add_to_queue(request: Request):
    """Auftrag starten oder – wenn schon etwas läuft – einreihen.

    Body: {"mode": "default|german|new|german_new|check|series|retry_failed", "anime_id": optional}
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    mode = str(body.get("mode") or "default")
    anime_id = body.get("anime_id")
    try:
        anime_id = int(anime_id) if anime_id not in (None, "") else None
    except (TypeError, ValueError):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Ungültige Serie"})
    return _enqueue_response(downloader.enqueue(mode, anime_id))


@router.delete("/queue/{job_id}")
async def remove_queue_job(job_id: int):
    if downloader.remove_from_queue(job_id):
        return {"status": "ok"}
    return JSONResponse(status_code=404, content={"status": "error", "message": "Auftrag nicht gefunden"})


@router.delete("/queue")
async def clear_queue():
    return {"status": "ok", "removed": downloader.clear_queue()}


@router.post("/anime/{anime_id}/download")
async def download_single_series(anime_id: int):
    """Eine Serie sofort laden (bzw. einreihen, wenn gerade etwas läuft)."""
    cfg = load_config()
    anime = db.get_anime_by_id(get_data_folder(cfg), anime_id)
    if not anime or anime.get("deleted"):
        return JSONResponse(status_code=404, content={"status": "error", "message": "Serie nicht gefunden"})
    return _enqueue_response(downloader.enqueue("series", anime_id))


# ──────────────────────── Episoden ────────────────────────


@router.get("/anime/{anime_id}/episodes")
async def anime_episodes(anime_id: int):
    """Staffel-Übersicht einer Serie aus der Episoden-Tabelle."""
    data_folder = get_data_folder(load_config())
    anime = db.get_anime_by_id(data_folder, anime_id)
    if not anime:
        return JSONResponse(status_code=404, content={"status": "error", "message": "Serie nicht gefunden"})
    return {"anime_id": anime_id, "title": anime["title"],
            "seasons": episodes_db.season_overview(data_folder, anime_id)}


@router.get("/episodes/recent")
async def episodes_recent(limit: int = Query(100), status: Optional[str] = Query(None)):
    """Verlauf: zuletzt geladene Folgen (oder status=failed/unavailable)."""
    if status not in (None, *episodes_db.VALID_STATUSES):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Ungültiger Status"})
    data_folder = get_data_folder(load_config())
    return {"episodes": episodes_db.recent(data_folder, limit, status),
            "stats": episodes_db.stats(data_folder)}


@router.get("/episodes/failed")
async def episodes_failed(anime_id: Optional[int] = Query(None)):
    data_folder = get_data_folder(load_config())
    return {"episodes": episodes_db.failed(data_folder, anime_id)}


@router.post("/episodes/retry")
async def episodes_retry(request: Request):
    """Fehlgeschlagene Folgen erneut laden. Body optional: {"anime_id": 12}."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    anime_id = body.get("anime_id") if isinstance(body, dict) else None
    try:
        anime_id = int(anime_id) if anime_id not in (None, "") else None
    except (TypeError, ValueError):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Ungültige Serie"})
    if not episodes_db.failed(get_data_folder(load_config()), anime_id):
        return JSONResponse(status_code=400, content={"status": "error",
                            "message": "Keine fehlgeschlagenen Folgen vorhanden"})
    return _enqueue_response(downloader.enqueue("retry_failed", anime_id))


# ──────────────────────── aniworld-Bibliothek ────────────────────────


@router.get("/aniloader/version")
async def get_aniloader_version():
    """Installierte und neueste AniLoader-Version (gespeichertes Prüfergebnis)."""
    return aniloader_version.get_info()


@router.post("/aniloader/check")
def check_aniloader_version():
    """Fragt sofort den neuesten AniLoader-Tag auf GitHub ab."""
    return aniloader_version.check_now()


@router.get("/aniworld/version")
async def get_aniworld_version():
    """Installierte und neueste aniworld-Version (gespeichertes Prüfergebnis)."""
    return aniworld_updater.get_info()


@router.post("/aniworld/check")
def check_aniworld_version():
    """Fragt sofort den neuesten GitHub-Tag ab (sync → läuft im Threadpool)."""
    return aniworld_updater.check_now()


@router.post("/aniworld/update")
async def update_aniworld(request: Request):
    """Installiert aniworld per pip im Hintergrund.

    Body (optional): {"version": "latest" | "5.8.2"} – ohne Angabe gilt die
    in den Einstellungen gewählte Version.
    """
    version = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            version = body.get("version")
    except Exception:  # nosec B110 – Fehler hier bewusst ignoriert (best effort)
        pass
    if version is None:
        version = aniworld_updater._settings()["version"]
    ok, message = aniworld_updater.start_update(version)
    if ok:
        return {"status": "ok", "message": message}
    return JSONResponse(status_code=409, content={"status": "error", "message": message})


# ──────────────────────── Datenbank ────────────────────────


@router.get("/database")
async def get_database(
    q: Optional[str] = None,
    sort: str = "id",
    sort_by: Optional[str] = None,  # Alias für sort
    dir: str = "ASC",
    order: Optional[str] = None,    # Alias für dir
    include_deleted: bool = False,
    complete: Optional[str] = None,  # "1" | "0" | "deleted"
    deutsch: Optional[str] = None,   # "1" | "0"
):
    """Gibt die Datenbank zurück (gefiltert, sortiert)."""
    data_folder = _data_folder()
    entries = db.get_all_anime(
        data_folder,
        include_deleted=include_deleted,
        search=q,
        sort_by=sort_by or sort,
        sort_dir=(order or dir).upper(),
        complete=complete,
        deutsch=deutsch,
    )
    return entries


@router.get("/database/stats")
async def get_database_stats():
    """Datenbank-Statistiken."""
    return db.get_db_stats(_data_folder())


# ──────────────────────── Anime/Serie CRUD ────────────────────────


@router.post("/export")
async def export_anime(request: Request):
    """Fügt eine URL zur Datenbank hinzu (Tampermonkey-kompatibel)."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error"})

    url = scraper.normalize_series_url(body.get("url", "").strip())
    if not url or not domains.is_known(url):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Ungültige URL"},
        )

    data_folder = _data_folder()

    # Titel holen
    title = scraper.get_series_title(url)
    anime_id = db.add_anime(data_folder, url, title)

    if anime_id:
        return {"status": "ok", "id": anime_id, "title": title}
    return {"status": "ok", "message": "Bereits vorhanden"}


@router.post("/add_link")
async def add_link(request: Request):
    """Fügt einen Link zur Datenbank hinzu."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error"})

    url = scraper.normalize_series_url(body.get("url", "").strip())
    if not url or not domains.is_known(url):
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "message": f"Ungültige URL (nur {_known_hosts_label()})",
            },
        )

    data_folder = _data_folder()
    title = scraper.get_series_title(url)
    anime_id = db.add_anime(data_folder, url, title)

    return {"status": "ok", "id": anime_id, "title": title or url}


@router.delete("/anime/{anime_id}")
async def delete_anime(anime_id: int, hard: bool = False):
    """Löscht einen Eintrag (soft oder hard)."""
    data_folder = _data_folder()
    if db.delete_anime(data_folder, anime_id, hard=hard):
        return {"status": "ok"}
    return JSONResponse(status_code=404, content={"status": "error"})


@router.post("/anime/{anime_id}/restore")
async def restore_anime(anime_id: int):
    """Stellt einen gelöschten Eintrag wieder her."""
    data_folder = _data_folder()
    if db.restore_anime(data_folder, anime_id):
        return {"status": "ok"}
    return JSONResponse(status_code=404, content={"status": "error"})


@router.put("/anime/{anime_id}")
async def update_anime(anime_id: int, request: Request):
    """Aktualisiert Felder eines Eintrags."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error"})

    data_folder = _data_folder()
    if db.update_anime(data_folder, anime_id, **body):
        return {"status": "ok"}
    return JSONResponse(status_code=400, content={"status": "error"})


# ──────────────────────── Gewünschte Sprachen pro Eintrag ────────────────────────


@router.get("/anime/{anime_id}/languages")
async def get_anime_languages(anime_id: int):
    """
    Gibt die gewünschten Sprachen eines Eintrags zurück.

    Leere Liste = keine eigene Auswahl → es gilt die globale Sprach-Kaskade
    aus der config.yaml (erste verfügbare Sprache gewinnt).
    """
    data_folder = _data_folder()
    anime = db.get_anime_by_id(data_folder, anime_id)
    if not anime:
        return JSONResponse(status_code=404, content={"status": "error", "message": "Eintrag nicht gefunden"})

    return {
        "status": "ok",
        "id": anime_id,
        "languages": db.parse_languages(anime.get("languages")),
        "available": VALID_LANGUAGES,
        "fallback": load_config().get("languages", []),
    }


@router.put("/anime/{anime_id}/languages")
async def set_anime_languages(anime_id: int, request: Request):
    """
    Setzt die gewünschten Sprachen eines Eintrags.

    Body:
        {
          "languages": ["German Dub", "English Sub"],
          "delete_files": true,   # optional (Standard: true)
          "dry_run": false        # optional: nur anzeigen, was gelöscht würde
        }

    Neu hinzugefügte Sprachen werden beim nächsten Lauf für alle bereits
    vorhandenen Episoden nachgeladen (vorhandene Sprachen werden übersprungen).
    Entfernte Sprachen: Es werden AUSSCHLIESSLICH die Episodendateien dieser
    Sprache gelöscht – andere Sprachversionen und Serien bleiben unangetastet.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Ungültiges JSON"})

    languages = body.get("languages")
    if not isinstance(languages, list):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "'languages' muss eine Liste sein"},
        )

    invalid = [lang for lang in languages if lang not in VALID_LANGUAGES]
    if invalid:
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "message": f"Ungültige Sprachen: {invalid}. Erlaubt: {VALID_LANGUAGES}",
            },
        )

    delete_files = bool(body.get("delete_files", True))
    dry_run = bool(body.get("dry_run", False))

    # Während eines laufenden Downloads keine Dateien anfassen
    if delete_files and not dry_run and downloader.is_running():
        return JSONResponse(
            status_code=409,
            content={
                "status": "error",
                "message": "Download läuft – Sprachwechsel mit Dateilöschung erst nach dem Stop möglich",
            },
        )

    cfg = load_config()
    result = db.apply_language_selection(
        get_data_folder(cfg), anime_id, languages,
        cfg=cfg, delete_files=delete_files, dry_run=dry_run,
    )

    if result is None:
        return JSONResponse(status_code=404, content={"status": "error", "message": "Eintrag nicht gefunden"})

    return {"status": "ok", "id": anime_id, "dry_run": dry_run, **result}


# ──────────────────────── Staffel-Zuordnung pro Serie ────────────────────────


def _list_folders(base: str, limit: int = 3000) -> list:
    """Unterordner eines Basis-Pfads (für die Auswahl im Dialog), ohne versteckte."""
    try:
        names = [d.name for d in Path(base).iterdir() if d.is_dir() and not d.name.startswith((".", "_"))]
    except OSError:
        return []
    return sorted(names, key=str.casefold)[:limit]


def _mapping_error(status: int, message: str, errors: Optional[list] = None):
    content = {"status": "error", "message": message}
    if errors:
        content["errors"] = errors
    return JSONResponse(status_code=status, content=content)


@router.get("/anime/{anime_id}/season-mapping")
def get_season_mapping(anime_id: int):
    """
    Regeln der Staffel-Zuordnung einer Serie plus Ordnerauswahl für den Dialog.

    folders.series: Ordner im Serien-Basis-Pfad, folders.films: im Film-Basis-Pfad.
    """
    cfg = load_config()
    data_folder = get_data_folder(cfg)
    anime = db.get_anime_by_id(data_folder, anime_id)
    if not anime:
        return _mapping_error(404, "Serie nicht gefunden")
    series_base = get_download_path(cfg, anime["url"], False)
    film_base = get_download_path(cfg, anime["url"], True)
    return {
        "status": "ok",
        "id": anime_id,
        "title": anime.get("title"),
        "folder_name": anime.get("folder_name"),
        "last_season": anime.get("last_season"),
        "rules": season_mapping.get_rules(data_folder, anime_id),
        "folders": {"series": _list_folders(series_base), "films": _list_folders(film_base)},
        "paths": {"series": str(series_base), "films": str(film_base)},
    }


@router.put("/anime/{anime_id}/season-mapping")
def put_season_mapping(anime_id: int, payload: dict = Body(default=None)):
    """Ersetzt alle Regeln einer Serie. Body: {"rules": [{src_season, src_ep_from, …}, …]}."""
    data_folder = _data_folder()
    if not db.get_anime_by_id(data_folder, anime_id):
        return _mapping_error(404, "Serie nicht gefunden")
    rules, errors = season_mapping.validate_rules((payload or {}).get("rules"))
    if errors:
        return _mapping_error(400, "Zuordnung ungültig", errors)
    saved = season_mapping.set_rules(data_folder, anime_id, rules)
    log(f"[MAPPING] Staffel-Zuordnung für Serie {anime_id} gespeichert: {len(saved)} Regel(n)")
    return {"status": "ok", "rules": saved}


@router.post("/anime/{anime_id}/season-mapping/preview")
def preview_season_mapping(anime_id: int, payload: dict = Body(default=None)):
    """
    Vorschau: jede bekannte Quellfolge → Ziel, und ob die Datei am Ziel oder noch
    am alten Ort liegt. Body optional {"rules": […]} = ungespeicherte Regeln testen.
    """
    cfg = load_config()
    data_folder = get_data_folder(cfg)
    anime = db.get_anime_by_id(data_folder, anime_id)
    if not anime:
        return _mapping_error(404, "Serie nicht gefunden")
    if payload and "rules" in payload:
        rules, errors = season_mapping.validate_rules(payload.get("rules"))
        if errors:
            return _mapping_error(400, "Zuordnung ungültig", errors)
    else:
        rules = season_mapping.get_rules(data_folder, anime_id)
    return {"status": "ok", "rules": rules, **season_mapping.preview(cfg, data_folder, anime, rules)}


@router.post("/anime/{anime_id}/season-mapping/apply")
def apply_season_mapping(anime_id: int, dry_run: bool = Query(True)):
    """Verschiebt vorhandene Dateien vom alten Ort an das Ziel (gespeicherte Regeln)."""
    cfg = load_config()
    data_folder = get_data_folder(cfg)
    anime = db.get_anime_by_id(data_folder, anime_id)
    if not anime:
        return _mapping_error(404, "Serie nicht gefunden")
    if not dry_run and downloader.is_running():
        return _mapping_error(409, "Download läuft – Dateien erst nach dem Stop umziehen")
    rules = season_mapping.get_rules(data_folder, anime_id)
    if not rules:
        return _mapping_error(400, "Keine gespeicherte Staffel-Zuordnung")
    return {"status": "ok", **season_mapping.apply(cfg, data_folder, anime, rules, dry_run=dry_run)}


# ──────────────────────── Datei-Upload ────────────────────────


@router.post("/upload_txt")
async def upload_txt(file: UploadFile = File(...)):
    """Importiert URLs aus einer hochgeladenen TXT-Datei."""
    content = await file.read()
    text = content.decode("utf-8", errors="replace")
    data_folder = _data_folder()
    added = db.import_txt(data_folder, text)
    log(f"[IMPORT] {added} neue Einträge aus TXT-Upload")
    return {"status": "ok", "added": added}


# ──────────────────────── Suche ────────────────────────


@router.post("/search")
async def search(request: Request):
    """Sucht nach Serien/Animes."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error"})

    query = body.get("query", "").strip()
    platform = body.get("platform", "both")  # aniworld | sto | both

    if not query:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Suchbegriff fehlt"},
        )

    # Optionales Limit (für Live-Suche)
    limit = body.get("limit")
    log_search = not (limit and isinstance(limit, int) and limit > 0)

    try:
        results = scraper.search_anime(query, platform, log_search=log_search)
    except Exception as e:
        log(f"[SUCHE-ERROR] {e}")
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Suche fehlgeschlagen"},
        )

    if limit and isinstance(limit, int) and limit > 0:
        results = results[:limit]

    return {"status": "ok", "results": results}


# ──────────────────────── Konfiguration ────────────────────────


@router.get("/config")
async def get_config():
    """Gibt die aktuelle Konfiguration zurück (Konto-Tokens maskiert, Login ohne Hashes)."""
    cfg = mask_account_tokens(load_config())
    cfg["auth"] = auth.public_auth_config(cfg.get("auth"))
    jf = dict(cfg.get("jellyfin") or {})
    if jf.get("api_key"):
        jf["api_key"] = TOKEN_MASK
    cfg["jellyfin"] = jf
    return cfg


@router.post("/config")
async def update_config(request: Request):
    """Aktualisiert die Konfiguration."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error"})

    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error"})

    # Teil-Configs (z. B. ohne `domains`) auf die bestehende Config legen,
    # damit fehlende Bereiche erhalten bleiben statt die Validierung zu sprengen.
    stored = load_config()
    # Maskierte Tokens (aus GET /config) → gespeicherten Wert behalten.
    body = merge_account_tokens(body, stored)
    body = _deep_merge(stored, body)
    # Login nur über /auth/* änderbar – sonst könnte ein Settings-Speichern mit
    # der (hashfreien) Ansicht aus GET /config den Login überschreiben.
    body["auth"] = stored.get("auth", {})
    # Jellyfin-API-Key: Maske aus GET /config = gespeicherten Wert behalten
    if (body.get("jellyfin") or {}).get("api_key") == TOKEN_MASK:
        body["jellyfin"]["api_key"] = (stored.get("jellyfin") or {}).get("api_key", "")
    # PUID/PGID nur über /system/permissions (dort mit Neustart-Logik)
    body["permissions"] = stored.get("permissions", {})

    errors = validate_config(body)
    if errors:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "errors": errors},
        )

    if save_config(body):
        # Domain-Registry ist gecacht – nach einer Änderung neu einlesen,
        # damit eine ergänzte Mirror-Domain sofort greift.
        domains.reload_domains()
        # Log-Level sofort uebernehmen – sonst greift die Aenderung erst nach
        # einem Neustart des Servers.
        set_log_level(body.get("logging", {}).get("level", "info"))
        log(f"[CONFIG] Konfiguration aktualisiert (Log-Level: {get_level_name()})")
        # aniworld-Update auf "automatisch" gestellt → sofort anwenden
        aniworld_updater.settings_changed()
        return {"status": "ok"}
    return JSONResponse(
        status_code=500,
        content={"status": "error", "message": "Speichern fehlgeschlagen"},
    )


# ──────────────────────── Konto-Token (remember_token) ────────────────────────
# Eigener Endpunkt für das Tampermonkey-Skript, damit es nicht die komplette
# Config schicken muss. Schreibende Requests laufen durch die Origin-Prüfung in
# api/security.py: fremde Webseiten werden blockiert, Tampermonkey
# (Extension-Origin) und Web-UI (same-origin) sind erlaubt. Der Token wird nie
# zurückgegeben und nie geloggt.


@router.get("/accounts")
async def get_accounts():
    """Welche Seiten einen gespeicherten Token haben (nur True/False)."""
    return get_account_status(load_config())


@router.post("/accounts/{site}/token")
async def set_account_token(site: str, request: Request):
    """Setzt (token="…") oder löscht (token="") den Token einer Seite."""
    if site not in ACCOUNT_TOKEN_SETTINGS:
        return JSONResponse(
            status_code=404,
            content={"status": "error", "message": f"Unbekannte Seite: {site}"},
        )
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("token", ""), str):
        return JSONResponse(status_code=400, content={"status": "error", "message": "token fehlt"})

    token = clean_account_token(body.get("token", ""))
    entry = ACCOUNT_TOKEN_SETTINGS[site]
    if not is_valid_account_token(token):
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "message": f"Ungültiger Token – nur den Wert des Cookies 'remember_token' von {entry['host']} senden",
            },
        )

    cfg = load_config()
    accounts = dict(cfg.get("accounts") or {})
    accounts[entry["key"]] = token
    cfg["accounts"] = accounts
    if not save_config(cfg):
        return JSONResponse(status_code=500, content={"status": "error", "message": "Speichern fehlgeschlagen"})

    log(f"[CONFIG] Konto-Token für {entry['host']} {'gespeichert' if token else 'entfernt'}")
    return {"status": "ok", "site": site, "set": bool(token)}


# ──────────────────────── Film-Benennungsmigration ────────────────────────


@router.post("/migrate_film_naming")
async def api_migrate_film_naming(request: Request):
    """
    Migriert vorhandene Film-Dateien zwischen Lokal- und Jellyfin-Modus.

    Erwartet JSON: { "target_mode": "local" | "jellyfin" }

    Gibt zurück: { "status": "ok", "renamed": N, "skipped": N, "errors": [...] }
    """
    if downloader.is_running():
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "Download läuft – Migration erst nach dem Stop möglich"},
        )

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Ungültiges JSON"})

    target_mode = body.get("target_mode", "")
    if target_mode not in ("local", "jellyfin"):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "target_mode muss 'local' oder 'jellyfin' sein"},
        )

    cfg = load_config()
    current_mode = get_film_naming_mode(cfg)

    if current_mode == target_mode:
        return {"status": "ok", "renamed": 0, "skipped": 0, "errors": [], "message": "Bereits im Zielmodus"}

    log(f"[MIGRATE] Starte Film-Migration: {current_mode} → {target_mode}")
    result = migrate_film_naming(cfg, target_mode)

    if result["errors"]:
        for err in result["errors"]:
            log(f"[MIGRATE-WARN] {err}")

    return {
        "status": "ok",
        "renamed": result["renamed"],
        "skipped": result["skipped"],
        "errors": result["errors"],
    }


# ──────────────────────── Titel-Refresh ────────────────────────


@router.post("/refresh_titles")
async def api_refresh_titles():
    """Aktualisiert alle Titel in der Datenbank anhand der Webseiten."""
    folder = _data_folder()
    try:
        result = db.refresh_titles(folder)
        return {"status": "ok", **result}
    except Exception as e:
        log(f"[API-ERROR] Titel-Refresh: {e}")
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": str(e)},
        )


# ──────────────────────── Disk ────────────────────────


@router.get("/disk")
async def disk_info():
    """Gibt Speicherplatz-Informationen zurück."""
    cfg = load_config()
    download_path = cfg.get("storage", {}).get("download_path", ".")
    free_gb = get_free_space_gb(download_path)
    return {"free_gb": round(free_gb, 2), "path": download_path}


# ──────────────────────── Ordner-Browser ────────────────────────


@router.post("/browse")
async def browse_directories(request: Request):
    """Listet Unterordner eines Pfades auf (für den Ordner-Picker)."""
    try:
        body = await request.json()
    except Exception:
        body = {}

    raw_path = body.get("path", "").strip()

    # Startpunkt bestimmen
    if not raw_path:
        # Plattformabhängig: Windows -> Laufwerke, Linux -> /
        import platform as _plat

        if _plat.system() == "Windows":
            import string

            drives = []
            for letter in string.ascii_uppercase:
                dp = Path(f"{letter}:\\")
                if dp.exists():
                    drives.append(
                        {"name": f"{letter}:\\", "path": f"{letter}:\\", "is_drive": True}
                    )
            return {"path": "", "parent": None, "dirs": drives}
        else:
            raw_path = "/"

    target = Path(raw_path).resolve()

    if not target.exists() or not target.is_dir():
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Ordner existiert nicht: {raw_path}"},
        )

    # Elternverzeichnis
    parent = str(target.parent) if target.parent != target else None

    # Unterordner auflisten (nur Verzeichnisse, keine versteckten)
    dirs = []
    try:
        for entry in sorted(target.iterdir(), key=lambda e: e.name.lower()):
            if entry.is_dir() and not entry.name.startswith("."):
                dirs.append({"name": entry.name, "path": str(entry), "is_drive": False})
    except PermissionError:
        pass  # Kein Zugriff – leere Liste zurückgeben

    return {"path": str(target), "parent": parent, "dirs": dirs}


# ──────────────────────── Poster ────────────────────────


@router.get("/poster")
async def get_poster(url: str = Query(...)):
    """Gibt die Poster-URL für eine Serie zurück."""
    if not url or not domains.is_known(url):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Ungültige URL"},
        )

    # Cache prüfen
    if url in _poster_cache:
        return {"poster_url": _poster_cache[url]}

    try:
        poster_url = scraper.get_poster_url(url)
        # Cache speichern (auch None-Werte, um wiederholte Requests zu vermeiden)
        if len(_poster_cache) >= _POSTER_CACHE_MAX:
            _poster_cache.pop(next(iter(_poster_cache)))
        _poster_cache[url] = poster_url
        return {"poster_url": poster_url}
    except Exception as e:
        log(f"[API-ERROR] Poster-Fehler für {url}: {e}")
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Poster konnte nicht geladen werden"},
        )


@router.get("/proxy_poster")
def proxy_poster(url: str = Query(...)):
    """Lädt ein Poster-Bild über einen Proxy und gibt es zurück.

    Nur URLs, die /poster selbst ermittelt hat oder die zu einer bekannten
    Plattform gehören – sonst wäre das ein offener Proxy ins Heimnetz
    (siehe app/api/security.py).

    Bewusst sync (kein async def): der Request blockiert, FastAPI führt die
    Funktion daher im Threadpool aus statt den Event-Loop anzuhalten.
    """
    if not is_poster_url_allowed(url, list(_poster_cache.values()), domains.is_known):
        log(f"[SECURITY] Poster-Proxy: URL nicht erlaubt: {url}")
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Ungültige Bild-URL"},
        )

    try:
        # HTTP-Request mit korrekten Headers
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
            "Accept-Encoding": "gzip, deflate, br",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
            "Referer": _poster_referer(url),
        }

        resp = scraper.get_shared_session().get(url, headers=headers, timeout=10, stream=True)
        try:
            resp.raise_for_status()

            content_type = resp.headers.get("Content-Type", "")
            if not is_image_content_type(content_type):
                log(f"[API-ERROR] Poster-Proxy: kein Bild ({content_type or 'ohne Content-Type'}) für {url}")
                return JSONResponse(
                    status_code=502,
                    content={"status": "error", "message": "Antwort ist kein Bild"},
                )

            # Größe begrenzen, ohne die ganze Antwort vorher in den Speicher zu laden
            chunks = []
            total = 0
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > POSTER_MAX_BYTES:
                    log(f"[API-ERROR] Poster-Proxy: Bild größer als {POSTER_MAX_BYTES // (1024 * 1024)} MB: {url}")
                    return JSONResponse(
                        status_code=502,
                        content={"status": "error", "message": "Bild ist zu groß"},
                    )
                chunks.append(chunk)
        finally:
            resp.close()

        return Response(
            content=b"".join(chunks),
            media_type=content_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    except Exception as e:
        log(f"[API-ERROR] Proxy-Poster-Fehler für {url}: {e}")
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Bild konnte nicht geladen werden"},
        )


# ──────────────────────── Logs ────────────────────────


@router.get("/logs")
async def get_logs():
    """Alle Logs."""
    return {"logs": get_all_logs()}


@router.get("/last_run")
async def last_run(
    offset: Optional[int] = Query(None, ge=0),
    tail: Optional[int] = Query(None, ge=1, le=10000),
    after: Optional[int] = Query(None, ge=0),
    before: Optional[int] = Query(None, ge=0),
    tail_bytes: Optional[int] = Query(None, ge=1),
):
    """
    Log des aktuellen/letzten Laufs.

    Byte-Offset-Modus (empfohlen, kein Ganzdatei-Read):
      - ?tail_bytes=N  – die letzten ~N Bytes (neueste Zeilen) – initiales Laden
      - ?after=B       – neue Bytes ab Byte-Offset B – Live-Tailing
      - ?before=B      – ältere Bytes vor Byte-Offset B – Backfill
      → Antwort: {text, start, end, size, bof, eof}

    Alt (Zeilen-basiert, rückwärtskompatibel):
      - ?tail=N        – letzte N Zeilen
      - ?offset=N      – alle Zeilen ab Zeile N
    """
    # Byte-Offset-Modus (inkrementell, ohne die ganze Datei zu lesen)
    if after is not None or before is not None or tail_bytes is not None:
        return read_log_slice(after=after, before=before, tail_bytes=tail_bytes)

    if offset is not None or tail is not None:
        all_lines, total = get_log_from_offset(0)

        if tail is not None and offset is None:
            # Letzten N Zeilen zurückgeben
            start = max(0, total - tail)
            return_lines = all_lines[start:]
        else:
            # Ab gegebenem Offset zurückgeben
            start = max(0, offset)
            return_lines = all_lines[start:]

        return {
            "log": "\n".join(return_lines),
            "lines": return_lines,
            "total_lines": total,
            "offset": start,
            "count": len(return_lines),
        }

    # Rückwärtskompatibel: vollständiger Log ohne Parameter
    return {"log": get_last_run_log()}


@router.get("/archived_logs")
async def get_archived_logs():
    """Liste aller archivierten Log-Dateien."""
    from ..config import get_data_folder, load_config

    cfg = load_config()
    data_folder = get_data_folder(cfg)
    logs_folder = Path(data_folder) / "logs"

    if not logs_folder.exists():
        return {"archived_logs": []}

    logs = []
    for log_file in sorted(logs_folder.glob("run_*.txt"), key=lambda x: x.stat().st_mtime, reverse=True):
        logs.append({
            "filename": log_file.name,
            "timestamp": log_file.stat().st_mtime,
            "size": log_file.stat().st_size
        })

    return {"archived_logs": logs}


@router.get("/archived_logs/{filename}")
async def get_archived_log_content(
    filename: str,
    after: Optional[int] = Query(None, ge=0),
    before: Optional[int] = Query(None, ge=0),
    tail_bytes: Optional[int] = Query(None, ge=1),
):
    """Inhalt einer archivierten Log-Datei.

    Byte-Offset-Modus (empfohlen): ?tail_bytes / ?after / ?before → {text, start, end, size, bof, eof}
    Ohne Parameter: kompletter Inhalt (rückwärtskompatibel).
    """
    from ..config import get_data_folder, load_config

    # Sicherheitscheck: Nur run_*.txt Dateien erlauben
    if not filename.startswith("run_") or not filename.endswith(".txt"):
        raise HTTPException(status_code=400, detail="Ungültiger Dateiname")

    # Byte-Offset-Modus (Dateiname wird in read_log_slice traversal-sicher validiert)
    if after is not None or before is not None or tail_bytes is not None:
        return read_log_slice(filename, after=after, before=before, tail_bytes=tail_bytes)

    cfg = load_config()
    data_folder = get_data_folder(cfg)
    log_file = Path(data_folder) / "logs" / filename

    if not log_file.exists():
        raise HTTPException(status_code=404, detail="Log-Datei nicht gefunden")

    try:
        content = log_file.read_text(encoding="utf-8")
        return {"filename": filename, "content": content}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Fehler beim Lesen der Datei: {e}") from e


# ──────────────────────── Episoden-Counts ────────────────────────


@router.get("/counts/{anime_id}")
async def episode_counts(anime_id: int):
    """Zählt heruntergeladene Episoden für eine Serie."""
    data_folder = _data_folder()
    anime = db.get_anime_by_id(data_folder, anime_id)
    if not anime:
        return JSONResponse(status_code=404, content={"status": "error"})

    cfg = load_config()
    counts = count_episodes_on_disk(cfg, anime["url"], anime.get("folder_name"),
                                    mapping=season_mapping.get_rules(data_folder, anime_id))
    return counts


# ──────────────────────── Export ────────────────────────


@router.get("/export/database")
async def export_database():
    """Exportiert die komplette SQLite-Datenbank als Download."""
    data_folder = _data_folder()
    db_path = Path(data_folder) / "AniLoader.db"

    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Datenbank nicht gefunden")

    return FileResponse(
        path=str(db_path),
        filename="AniLoader.db",
        media_type="application/vnd.sqlite3",
        headers={"Content-Disposition": "attachment; filename=AniLoader.db"}
    )


@router.get("/export/links")
async def export_links():
    """Exportiert alle Links als AniLoader.txt Download."""
    data_folder = _data_folder()
    backup_path = Path(data_folder) / "AniLoader.txt.bak"

    if not backup_path.exists():
        # Fallback: Erstelle AniLoader.txt.bak aus Datenbank
        try:
            db.regenerate_aniloader_backup(data_folder)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Backup-Erstellung fehlgeschlagen: {e}") from e

    if not backup_path.exists():
        raise HTTPException(status_code=404, detail="Keine Links zum Export vorhanden")

    return FileResponse(
        path=str(backup_path),
        filename="AniLoader.txt",
        media_type="text/plain",
        headers={"Content-Disposition": "attachment; filename=AniLoader.txt"}
    )


@router.get("/.well-known/appspecific/com.chrome.devtools.json", include_in_schema=False)
async def chrome_devtools_stub():
    """Unterdrückt den Chrome DevTools 404-Log-Spam."""
    return JSONResponse(content={})
