"""
AniLoader – Schutz vor Cross-Site-Requests (CSRF).

Eine fremde Webseite, die im Browser offen ist, kann auch ohne CORS "blind"
POST/PUT/DELETE-Requests an AniLoader schicken – sie sieht die Antwort nicht,
die Aktion wird aber ausgeführt. Browser setzen bei solchen Requests immer den
``Origin``-Header. Hier wird geprüft, ob dieser zur eigenen Adresse passt.

Reihenfolge der Prüfung:
  1. ``Sec-Fetch-Site: same-origin`` (bzw. ``none``) – setzt jeder aktuelle
     Browser selbst, eine Webseite kann ihn nicht fälschen. Damit funktioniert
     das Web-UI auch hinter einem Reverse-Proxy ohne weitere Konfiguration.
  2. ``Origin`` passt zum ``Host``/``X-Forwarded-Host`` des Requests.
  3. ``Origin`` steht in ``server.allowed_origins``.

Nicht betroffen:
  * Requests ohne ``Origin`` (curl, Skripte, Healthcheck) – die kommen nicht
    aus einem fremden Browser-Tab.
  * Browser-Erweiterungen (Tampermonkey via GM_xmlhttpRequest), deren Origin
    ``chrome-extension://…`` / ``moz-extension://…`` lautet.
  * Origins aus ``server.allowed_origins`` in der config.yaml (z.B. wenn ein
    Reverse-Proxy den Host-Header umschreibt).

Bewusst ohne FastAPI-Import, damit die Logik ohne Server testbar ist.
"""

from typing import Iterable, Optional
from urllib.parse import urlsplit

# Methoden ohne Seiteneffekte – werden nicht geprüft.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_EXTENSION_SCHEMES = ("chrome-extension", "moz-extension", "safari-web-extension")
_DEFAULT_PORTS = {"http": "80", "https": "443"}


def _normalize_host(host: str, scheme: str = "") -> str:
    """Kleinschreibung und Standardport entfernen: 'Foo:80' → 'foo'."""
    value = (host or "").strip().lower()
    default_port = _DEFAULT_PORTS.get(scheme)
    if default_port and value.endswith(f":{default_port}"):
        value = value[: -(len(default_port) + 1)]
    return value


def _normalize_origin(origin: str) -> str:
    """'HTTP://Host:80/' → 'http://host' (Schema + Host, ohne Standardport)."""
    parts = urlsplit((origin or "").strip())
    scheme = parts.scheme.lower()
    return f"{scheme}://{_normalize_host(parts.netloc, scheme)}" if scheme and parts.netloc else ""


def is_origin_allowed(
    origin: Optional[str],
    hosts: Iterable[Optional[str]],
    allowed_origins: Iterable[str] = (),
    fetch_site: Optional[str] = None,
) -> bool:
    """
    Prüft, ob ein schreibender Request mit diesem Origin-Header erlaubt ist.

    Args:
        origin:          Wert des Origin-Headers (None/leer = kein Browser-Request)
        hosts:           Host-Header des Requests (Host, X-Forwarded-Host)
        allowed_origins: zusätzlich erlaubte Origins aus der Konfiguration
        fetch_site:      Wert des Sec-Fetch-Site-Headers (vom Browser gesetzt)
    """
    if origin is None or not origin.strip():
        return True

    # Vom Browser selbst gesetzt und nicht per JavaScript fälschbar:
    # "same-origin" = Request kommt von genau dieser Seite (auch hinter Proxy).
    if (fetch_site or "").strip().lower() in ("same-origin", "none"):
        return True

    value = origin.strip()
    # Sandboxed iframes, file://-Seiten u.ä. schicken "null" – nie erlauben.
    if value.lower() == "null":
        return False

    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme in _EXTENSION_SCHEMES:
        return True
    if scheme not in ("http", "https") or not parts.netloc:
        return False

    origin_host = _normalize_host(parts.netloc, scheme)
    for host in hosts:
        # X-Forwarded-Host kann eine Liste sein: "a.example, proxy.local"
        for candidate in str(host or "").split(","):
            if candidate.strip() and _normalize_host(candidate, scheme) == origin_host:
                return True

    normalized = _normalize_origin(value)
    return any(normalized == _normalize_origin(str(a)) for a in allowed_origins if a)


# ──────────────────────── Poster-Proxy ────────────────────────
# /proxy_poster lädt Bilder serverseitig nach. Ohne Einschränkung wäre das ein
# offener Proxy: jeder im Netz (oder eine fremde Webseite per <img>) könnte
# AniLoader beliebige URLs abrufen lassen, auch Geräte im Heimnetz wie Router
# oder NAS-Oberflächen (SSRF). Erlaubt sind daher nur Bild-URLs, die
# AniLoader selbst über /poster ermittelt hat, oder URLs der bekannten
# Plattformen (aniworld.to / serienstream.to inkl. Aliase).

# Maximale Größe eines Posters – größere Antworten werden abgebrochen.
POSTER_MAX_BYTES = 10 * 1024 * 1024


def is_poster_url_allowed(
    url: Optional[str],
    known_posters: Iterable[Optional[str]],
    is_platform_url=None,
) -> bool:
    """True, wenn ``url`` über den Poster-Proxy geladen werden darf.

    ``known_posters``: von /poster ermittelte Poster-URLs.
    ``is_platform_url``: Prüffunktion für Plattform-URLs (z.B. domains.is_known).
    """
    if not url or not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    # Zugangsdaten in der URL (http://user:pass@host) nie weiterreichen.
    if parts.username or parts.password:
        return False
    if url in set(p for p in known_posters if p):
        return True
    return bool(is_platform_url and is_platform_url(url))


def is_image_content_type(content_type: Optional[str]) -> bool:
    """Nur echte Bilder ausliefern – kein HTML/JSON aus fremden Quellen."""
    if not content_type:
        return False
    return content_type.split(";", 1)[0].strip().lower().startswith("image/")
