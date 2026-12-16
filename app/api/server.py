"""
AniLoader – FastAPI Server-Erstellung und -Konfiguration.
"""

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..automation import start_scheduler, stop_scheduler
from .. import aniloader_version
from ..aniworld_updater import clear_restart_hint, start_checker, stop_checker
from ..config import get_data_folder, load_config
from ..database import init_db, import_aniloader_txt, refresh_titles
from ..db_backup import start_backup_scheduler, stop_backup_scheduler
from ..file_manager import ensure_aniloader_txt
from .. import auth
from .security import SAFE_METHODS, is_origin_allowed
from ..logger import (
    cleanup_old_logs, get_level_name, init_logger, log,
    start_cleanup_scheduler, stop_cleanup_scheduler,
)
from ..logger import set_level as set_log_level

# Pfade für Web-UI
BASE_DIR = Path(__file__).resolve().parent.parent.parent
WEB_DIR = BASE_DIR / "web"
STATIC_DIR = WEB_DIR / "static"
TEMPLATE_DIR = WEB_DIR / "templates"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/Shutdown Lifecycle."""
    cfg = load_config()
    data_folder = get_data_folder(cfg)

    init_logger(data_folder)
    # Level VOR allen weiteren log()-Aufrufen setzen, sonst landen die ersten
    # Startmeldungen noch mit der Standardstufe im Log.
    set_log_level(cfg.get("logging", {}).get("level", "info"))
    init_db(data_folder)

    # Episoden-Tabelle einmalig aus den vorhandenen Dateien befüllen (Hintergrund)
    try:
        from ..episodes import start_backfill_once
        start_backfill_once(cfg, data_folder)
    except Exception as e:
        log(f"[SERVER-ERROR] Episoden-Einlesen konnte nicht starten: {e}")
    
    # AniLoader.txt erstellen falls nicht vorhanden
    ensure_aniloader_txt(data_folder)
    
    # AniLoader.txt importieren (wie im alten AniLoader)
    try:
        import_result = import_aniloader_txt(data_folder)
        if import_result["total_lines"] > 0:
            log(f"[SERVER] AniLoader.txt Import: {import_result['imported']} importiert, {import_result['duplicates']} Duplikate, {import_result['errors']} Fehler")
    except Exception as e:
        log(f"[SERVER-ERROR] AniLoader.txt Import fehlgeschlagen: {e}")
    
    # Log-Bereinigung: einmal jetzt, danach periodisch im laufenden Betrieb.
    # Die Aufbewahrungsdauer wird bei jedem Durchlauf frisch gelesen, damit eine
    # Änderung in den Einstellungen ohne Neustart greift.
    def _retention_days() -> int:
        return load_config().get("logging", {}).get("log_retention_days", 7)

    log_retention_days = _retention_days()
    removed = cleanup_old_logs(days=log_retention_days)
    log(f"[SERVER] Log-Bereinigung: {removed} Datei(en) älter als {log_retention_days} Tage entfernt")
    start_cleanup_scheduler(_retention_days)

    # Tägliche DB-Sicherung (data/backups), Anzahl live aus der Config
    def _backup_keep() -> int:
        return load_config().get("data", {}).get("backup_keep", 7)

    start_backup_scheduler(data_folder, _backup_keep)
    
    log(f"[SERVER] AniLoader {aniloader_version.installed_label()} gestartet (Log-Level: {get_level_name()})")

    # Titel bei Start aktualisieren
    if cfg.get("download", {}).get("refresh_titles", False):
        log("[SERVER] Titel-Refresh aktiviert – aktualisiere Datenbank-Titel...")
        try:
            result = refresh_titles(data_folder)
            log(f"[SERVER] Titel-Refresh fertig: {result['updated']} aktualisiert, {result['unchanged']} unverändert, {result['failed']} fehlgeschlagen")
        except Exception as e:
            log(f"[SERVER-ERROR] Titel-Refresh fehlgeschlagen: {e}")

    # Autostart prüfen
    autostart = cfg.get("download", {}).get("autostart_mode")
    if autostart and autostart in ("default", "german", "new", "check", "german_new"):
        from ..downloader import start_download
        log(f"[AUTOSTART] Starte Modus: {autostart}")
        start_download(autostart)

    # Automation Scheduler starten
    try:
        start_scheduler()
    except Exception as e:
        log(f"[SERVER-ERROR] Automation-Scheduler Start fehlgeschlagen: {e}")

    # aniworld-Versionsprüfung (GitHub-Tags) im Hintergrund
    try:
        clear_restart_hint()
        start_checker()
        aniloader_version.start_checker()
    except Exception as e:
        log(f"[SERVER-ERROR] aniworld-Versionsprüfung Start fehlgeschlagen: {e}")

    yield

    # Automation Scheduler stoppen
    try:
        stop_scheduler()
    except Exception as e:
        log(f"[SERVER-ERROR] Automation-Scheduler Stop fehlgeschlagen: {e}")

    stop_checker()
    aniloader_version.stop_checker()
    stop_backup_scheduler()

    # Bereinigungs-Thread stoppen – sonst bleibt er bis zum Prozessende liegen
    try:
        stop_cleanup_scheduler()
    except Exception as e:
        log(f"[SERVER-ERROR] Log-Bereinigung Stop fehlgeschlagen: {e}")

    log("[SERVER] AniLoader beendet")


def create_app() -> FastAPI:
    """Erstellt und konfiguriert die FastAPI-Anwendung."""
    app = FastAPI(
        title="AniLoader",
        description="Anime & Serien Download Management",
        version=aniloader_version.installed_version() or "0.0.0",
        lifespan=lifespan,
    )

    # Kein CORS: Web-UI läuft auf derselben Origin, Tampermonkey nutzt
    # GM_xmlhttpRequest und die Skripte curl – keiner davon braucht CORS.
    # Ohne CORS dürfen fremde Webseiten die Antworten der API nicht lesen.

    @app.middleware("http")
    async def block_cross_site_writes(request: Request, call_next):
        """Lehnt schreibende Requests ab, die aus einem fremden Browser-Tab kommen."""
        if request.method not in SAFE_METHODS:
            allowed = load_config().get("server", {}).get("allowed_origins") or []
            hosts = (request.headers.get("host"), request.headers.get("x-forwarded-host"))
            origin = request.headers.get("origin")
            fetch_site = request.headers.get("sec-fetch-site")
            if not is_origin_allowed(origin, hosts, allowed, fetch_site):
                log(f"[SECURITY] {request.method} {request.url.path} von fremder Origin blockiert: {origin}")
                return JSONResponse(
                    status_code=403,
                    content={
                        "status": "error",
                        "message": "Request von fremder Origin blockiert "
                                   "(ggf. unter server.allowed_origins eintragen)",
                    },
                )
        return await call_next(request)

    # Login (optional, auth.enabled). Als letzte Middleware registriert und
    # damit als ERSTE ausgeführt: ohne Anmeldung kommt nichts weiter.
    @app.middleware("http")
    async def require_login(request: Request, call_next):
        cfg = load_config()
        auth_cfg = cfg.get("auth", {})
        request.state.user = None
        if not auth.is_enabled(auth_cfg) or auth.is_public_path(request.url.path):
            return await call_next(request)

        secret = auth.load_secret(get_data_folder(cfg))
        headers = {k.lower(): v for k, v in request.headers.items()}
        client = request.client.host if request.client else "unbekannt"
        if auth.is_locked(client) and not request.cookies.get(auth.COOKIE_NAME):
            return JSONResponse(status_code=429, content={
                "status": "error", "message": "Zu viele Fehlversuche – bitte 15 Minuten warten"})
        user = auth.authenticate(headers, request.cookies, auth_cfg, secret)
        if user:
            request.state.user = user
            return await call_next(request)

        # Falsche Zugangsdaten zählen als Fehlversuch (Brute-Force-Schutz) – aber
        # nur, wenn sie AniLoader gelten: Basic-Auth eines Reverse-Proxys mit
        # anderem Benutzernamen schickt der Browser bei jedem Request mit.
        if auth.is_failed_attempt(headers, auth_cfg):
            auth.record_failure(client)

        wants_html = request.method == "GET" and "text/html" in (request.headers.get("accept") or "")
        if wants_html:
            from urllib.parse import quote
            return RedirectResponse(f"/login?next={quote(request.url.path)}", status_code=303)
        return JSONResponse(status_code=401, content={"status": "error", "message": "Anmeldung erforderlich"})

    # Static Files
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # API Routes
    from .routes import router
    app.include_router(router)

    return app
