"""
AniLoader – Login (optional).

Aus, solange ``auth.enabled`` nicht gesetzt ist. Ist der Login an, akzeptiert
AniLoader pro Request eine der folgenden Anmeldungen:

* Session-Cookie aus dem Login-Formular (Web-UI)
* API-Key im Header ``X-API-Key`` oder ``Authorization: Bearer <key>``
  (Tampermonkey, Skripte, Dashboards)
* HTTP Basic Auth mit Benutzername/Passwort (``curl -u``) – so laufen die
  vorhandenen Skripte und das Tampermonkey-Skript (Basic-Auth-Option) weiter.

Gespeichert werden nur Hashes: Passwort mit scrypt, API-Key mit SHA-256
(der Key ist zufällig und lang, ein langsamer Hash bringt dort nichts).
Der Schlüssel für die Cookie-Signatur liegt in ``<data>/session.key``.

Notfall (Passwort vergessen): in ``data/config.yaml`` ``auth.enabled: false``
setzen und AniLoader neu starten.

Bewusst ohne FastAPI-Import, damit die Logik ohne Server testbar ist.
"""

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

COOKIE_NAME = "aniloader_session"
API_KEY_HEADER = "x-api-key"
DEFAULT_SESSION_DAYS = 30

# scrypt: ~16 MB RAM, ~50 ms – bremst Ausprobieren, merkt man beim Login nicht.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1

# Fehlversuche pro Client: nach _MAX_FAILURES innerhalb _FAILURE_WINDOW gesperrt.
_MAX_FAILURES = 10
_FAILURE_WINDOW = 15 * 60

# Pfade ohne Login: Login-Seite, statische Dateien (CSS/Logo der Login-Seite),
# Docker-Healthcheck.
PUBLIC_PATHS = {"/login", "/logout", "/health", "/favicon.ico",
                "/.well-known/appspecific/com.chrome.devtools.json"}
PUBLIC_PREFIXES = ("/static/",)

_failures: Dict[str, list] = {}
_failures_lock = threading.Lock()
# Erfolgreiche Basic-Auth-Prüfungen kurz merken (scrypt nicht bei jedem Request)
_basic_ok: Dict[str, float] = {}
_BASIC_CACHE_SECONDS = 300


# ──────────────────────── Passwort / API-Key ────────────────────────


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                            n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
        base64.b64encode(salt).decode(), base64.b64encode(digest).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest_b64)
        digest = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt_b64),
                                n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(digest, expected)
    except Exception:
        return False


def new_api_key() -> str:
    return "al_" + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    return "sha256$" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def verify_api_key(key: str, stored: str) -> bool:
    if not key or not stored:
        return False
    return hmac.compare_digest(hash_api_key(key), stored)


# ──────────────────────── Session-Cookie ────────────────────────


def load_secret(data_folder: str) -> bytes:
    """Schlüssel für die Cookie-Signatur – wird beim ersten Aufruf erzeugt."""
    path = Path(data_folder) / "session.key"
    try:
        data = path.read_bytes()
        if len(data) >= 32:
            return data
    except OSError:
        pass
    data = secrets.token_bytes(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return data


def _fingerprint(auth_cfg: dict) -> str:
    # Passwortwechsel → alle bestehenden Sessions ungültig
    return hashlib.sha256((auth_cfg.get("password_hash") or "").encode()).hexdigest()[:16]


def make_session_cookie(username: str, auth_cfg: dict, secret: bytes, now: Optional[float] = None) -> str:
    days = int(auth_cfg.get("session_days") or DEFAULT_SESSION_DAYS)
    expires = int((now or time.time()) + days * 86400)
    user_b64 = base64.urlsafe_b64encode(username.encode("utf-8")).decode().rstrip("=")
    payload = f"{user_b64}.{expires}"
    sig = hmac.new(secret, f"{payload}.{_fingerprint(auth_cfg)}".encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_cookie(value: Optional[str], auth_cfg: dict, secret: bytes,
                          now: Optional[float] = None) -> Optional[str]:
    """Benutzername bei gültigem Cookie, sonst None."""
    if not value:
        return None
    try:
        user_b64, expires, sig = value.split(".")
        payload = f"{user_b64}.{expires}"
        expected = hmac.new(secret, f"{payload}.{_fingerprint(auth_cfg)}".encode(),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        if int(expires) < (now or time.time()):
            return None
        username = base64.urlsafe_b64decode(user_b64 + "=" * (-len(user_b64) % 4)).decode("utf-8")
    except Exception:
        return None
    if username != (auth_cfg.get("username") or ""):
        return None
    return username


# ──────────────────────── Prüfung pro Request ────────────────────────


def is_enabled(auth_cfg: Optional[dict]) -> bool:
    auth_cfg = auth_cfg or {}
    return bool(auth_cfg.get("enabled")) and bool(auth_cfg.get("username")) \
        and bool(auth_cfg.get("password_hash"))


def is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _parse_basic(header: Optional[str]) -> Optional[Tuple[str, str]]:
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        raw = base64.b64decode(header[6:].strip()).decode("utf-8")
        user, _, pw = raw.partition(":")
        return user, pw
    except Exception:
        return None


def check_credentials(username: str, password: str, auth_cfg: dict) -> bool:
    if not hmac.compare_digest((username or "").encode(), (auth_cfg.get("username") or "").encode()):
        # Trotzdem hashen: Antwortzeit verrät nicht, ob der Benutzer existiert
        verify_password(password or "", auth_cfg.get("password_hash") or "")
        return False
    return verify_password(password or "", auth_cfg.get("password_hash") or "")


def authenticate(headers: Dict[str, str], cookies: Dict[str, str], auth_cfg: dict,
                 secret: bytes) -> Optional[str]:
    """Wer ist angemeldet? ``headers`` mit kleingeschriebenen Namen. None = niemand."""
    user = verify_session_cookie(cookies.get(COOKIE_NAME), auth_cfg, secret)
    if user:
        return user

    api_key = headers.get(API_KEY_HEADER)
    authz = headers.get("authorization") or ""
    if not api_key and authz.lower().startswith("bearer "):
        api_key = authz[7:].strip()
    if api_key and verify_api_key(api_key, auth_cfg.get("api_key_hash") or ""):
        return "api-key"

    basic = _parse_basic(authz)
    if basic:
        cache_key = hashlib.sha256(
            f"{basic[0]}\0{basic[1]}\0{auth_cfg.get('password_hash')}".encode()
        ).hexdigest()
        now = time.time()
        if _basic_ok.get(cache_key, 0) > now:
            return basic[0]
        if check_credentials(basic[0], basic[1], auth_cfg):
            if len(_basic_ok) > 256:
                _basic_ok.clear()
            _basic_ok[cache_key] = now + _BASIC_CACHE_SECONDS
            return basic[0]
    return None


# ──────────────────────── Fehlversuche ────────────────────────


def is_failed_attempt(headers: Dict[str, str], auth_cfg: dict) -> bool:
    """Zählt ein abgelehnter Request als Fehlversuch?

    Ja bei falschem API-Key und bei Basic-Auth mit dem AniLoader-Benutzernamen.
    Nein bei Basic-Auth mit anderem Benutzernamen – das ist typischerweise der
    Login eines vorgeschalteten Reverse-Proxys, den der Browser immer mitsendet.
    """
    authz = headers.get("authorization") or ""
    if headers.get(API_KEY_HEADER) or authz.lower().startswith("bearer "):
        return True
    basic = _parse_basic(authz)
    return bool(basic and basic[0] == (auth_cfg.get("username") or ""))


def is_locked(client: str, now: Optional[float] = None) -> bool:
    now = now or time.time()
    with _failures_lock:
        recent = [t for t in _failures.get(client, []) if now - t < _FAILURE_WINDOW]
        _failures[client] = recent
        return len(recent) >= _MAX_FAILURES


def record_failure(client: str, now: Optional[float] = None) -> None:
    with _failures_lock:
        _failures.setdefault(client, []).append(now or time.time())


def clear_failures(client: str) -> None:
    with _failures_lock:
        _failures.pop(client, None)


def public_auth_config(auth_cfg: Optional[dict]) -> dict:
    """Für GET /config und /auth/status: nie Hashes herausgeben."""
    auth_cfg = auth_cfg or {}
    return {
        "enabled": bool(auth_cfg.get("enabled")),
        "username": auth_cfg.get("username") or "",
        "has_password": bool(auth_cfg.get("password_hash")),
        "has_api_key": bool(auth_cfg.get("api_key_hash")),
        "session_days": int(auth_cfg.get("session_days") or DEFAULT_SESSION_DAYS),
    }
