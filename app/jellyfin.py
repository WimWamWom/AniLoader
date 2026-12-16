"""
AniLoader – Jellyfin nach neuen Downloads aktualisieren.

Ist ``jellyfin.enabled`` gesetzt, stößt AniLoader nach einem Lauf mit
mindestens einer neu geladenen Folge einen Bibliotheks-Scan an
(``POST /Library/Refresh``). So tauchen neue Folgen sofort auf, ohne auf den
geplanten Scan von Jellyfin zu warten.

API-Key: Jellyfin → Dashboard → API-Schlüssel → „+“.
"""

import json
import threading
import urllib.error
import urllib.request
from typing import Optional, Tuple

from .logger import log

_TIMEOUT = 15


def _base_url(cfg: dict) -> str:
    return str((cfg.get("jellyfin") or {}).get("url") or "").strip().rstrip("/")


def _headers(api_key: str) -> dict:
    return {
        # Jellyfin ab 10.8: Authorization-Header; X-Emby-Token für ältere Versionen
        "Authorization": f'MediaBrowser Token="{api_key}"',
        "X-Emby-Token": api_key,
        "User-Agent": "AniLoader",
        "Accept": "application/json",
    }


def is_configured(cfg: dict) -> bool:
    jf = cfg.get("jellyfin") or {}
    return bool(jf.get("enabled")) and bool(_base_url(cfg)) and bool(jf.get("api_key"))


def _request(method: str, url: str, api_key: str) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, method=method, headers=_headers(api_key), data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:  # nosec B310 – nur http(s), Schema geprüft
        return resp.status, resp.read()


def test_connection(url: str, api_key: str) -> Tuple[bool, str]:
    """Prüft URL + API-Key über /System/Info. Gibt (ok, Meldung) zurück."""
    url = (url or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        return False, "URL muss mit http:// oder https:// beginnen"
    if not api_key:
        return False, "API-Key fehlt"
    try:
        _status, body = _request("GET", f"{url}/System/Info", api_key)
        info = json.loads(body.decode("utf-8") or "{}")
        return True, f"Verbunden mit {info.get('ServerName') or 'Jellyfin'} (Version {info.get('Version') or '?'})"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, "API-Key wird nicht akzeptiert"
        return False, f"Jellyfin antwortet mit HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, f"Nicht erreichbar: {e}"


def refresh_library(cfg: dict) -> bool:
    """Startet einen Bibliotheks-Scan. True bei Erfolg."""
    if not is_configured(cfg):
        return False
    url = _base_url(cfg)
    try:
        status, _ = _request("POST", f"{url}/Library/Refresh", str(cfg["jellyfin"]["api_key"]))
        log(f"[JELLYFIN] Bibliotheks-Scan angestoßen (HTTP {status})")
        return True
    except urllib.error.HTTPError as e:
        log(f"[JELLYFIN-ERROR] Scan fehlgeschlagen: HTTP {e.code}")
    except Exception as e:  # noqa: BLE001
        log(f"[JELLYFIN-ERROR] Scan fehlgeschlagen: {e}")
    return False


def refresh_after_run(cfg: dict, downloaded: int) -> Optional[threading.Thread]:
    """Nach einem Lauf: nur wenn etwas Neues geladen wurde, im Hintergrund."""
    if downloaded <= 0 or not is_configured(cfg):
        return None
    t = threading.Thread(target=refresh_library, args=(cfg,), name="jellyfin-refresh", daemon=True)
    t.start()
    return t
