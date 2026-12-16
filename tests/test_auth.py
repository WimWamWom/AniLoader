"""Tests für den optionalen Login (app/auth.py)."""

import base64

import pytest

from app import auth
from app.config import validate_config

SECRET = b"x" * 32


@pytest.fixture
def cfg():
    return {"enabled": True, "username": "wim", "password_hash": auth.hash_password("geheim123"),
            "api_key_hash": "", "session_days": 30}


@pytest.fixture(autouse=True)
def reset_state():
    auth._failures.clear()
    auth._basic_ok.clear()
    yield


def test_password_hash_roundtrip():
    h = auth.hash_password("geheim123")
    assert h.startswith("scrypt$")
    assert auth.verify_password("geheim123", h)
    assert not auth.verify_password("falsch", h)
    assert not auth.verify_password("geheim123", "")
    assert auth.hash_password("geheim123") != h  # Salt


def test_session_cookie(cfg):
    c = auth.make_session_cookie("wim", cfg, SECRET, now=1000)
    assert auth.verify_session_cookie(c, cfg, SECRET, now=2000) == "wim"
    # abgelaufen
    assert auth.verify_session_cookie(c, cfg, SECRET, now=1000 + 31 * 86400) is None
    # anderer Schlüssel
    assert auth.verify_session_cookie(c, cfg, b"y" * 32, now=2000) is None
    # manipuliert
    assert auth.verify_session_cookie(c[:-1] + ("0" if c[-1] != "0" else "1"), cfg, SECRET, now=2000) is None
    assert auth.verify_session_cookie("quatsch", cfg, SECRET) is None


def test_password_change_invalidates_sessions(cfg):
    c = auth.make_session_cookie("wim", cfg, SECRET)
    cfg["password_hash"] = auth.hash_password("neuesPasswort")
    assert auth.verify_session_cookie(c, cfg, SECRET) is None


def test_renamed_user_invalidates_sessions(cfg):
    c = auth.make_session_cookie("wim", cfg, SECRET)
    cfg["username"] = "anders"
    assert auth.verify_session_cookie(c, cfg, SECRET) is None


def _basic(user, pw):
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


def test_authenticate_variants(cfg):
    key = auth.new_api_key()
    cfg["api_key_hash"] = auth.hash_api_key(key)
    cookie = auth.make_session_cookie("wim", cfg, SECRET)

    assert auth.authenticate({}, {auth.COOKIE_NAME: cookie}, cfg, SECRET) == "wim"
    assert auth.authenticate({"x-api-key": key}, {}, cfg, SECRET) == "api-key"
    assert auth.authenticate({"authorization": f"Bearer {key}"}, {}, cfg, SECRET) == "api-key"
    assert auth.authenticate({"authorization": _basic("wim", "geheim123")}, {}, cfg, SECRET) == "wim"

    assert auth.authenticate({}, {}, cfg, SECRET) is None
    assert auth.authenticate({"x-api-key": "al_falsch"}, {}, cfg, SECRET) is None
    assert auth.authenticate({"authorization": _basic("wim", "falsch")}, {}, cfg, SECRET) is None
    assert auth.authenticate({"authorization": _basic("proxy", "geheim123")}, {}, cfg, SECRET) is None


def test_failed_attempt_ignores_reverse_proxy_basic_auth(cfg):
    assert auth.is_failed_attempt({"authorization": _basic("wim", "x")}, cfg)
    assert auth.is_failed_attempt({"x-api-key": "al_x"}, cfg)
    assert not auth.is_failed_attempt({"authorization": _basic("proxyuser", "x")}, cfg)
    assert not auth.is_failed_attempt({}, cfg)


def test_lockout_after_failures():
    for i in range(9):
        auth.record_failure("1.2.3.4", now=100 + i)
    assert not auth.is_locked("1.2.3.4", now=110)
    auth.record_failure("1.2.3.4", now=110)
    assert auth.is_locked("1.2.3.4", now=111)
    assert not auth.is_locked("5.6.7.8", now=111)
    # Fenster abgelaufen
    assert not auth.is_locked("1.2.3.4", now=110 + 16 * 60)


def test_is_enabled_needs_user_and_password(cfg):
    assert auth.is_enabled(cfg)
    assert not auth.is_enabled(dict(cfg, enabled=False))
    assert not auth.is_enabled(dict(cfg, password_hash=""))  # nosec B106 – Testdaten/Testwerkzeug
    assert not auth.is_enabled(None)


@pytest.mark.parametrize("path, public", [
    ("/login", True), ("/health", True), ("/static/style.css", True),
    ("/", False), ("/config", False), ("/auth/status", False), ("/staticx", False),
])
def test_public_paths(path, public):
    assert auth.is_public_path(path) is public


def test_public_config_hides_hashes(cfg):
    cfg["api_key_hash"] = auth.hash_api_key("al_x")
    pub = auth.public_auth_config(cfg)
    assert pub == {"enabled": True, "username": "wim", "has_password": True,  # nosec B105 – Testdaten/Testwerkzeug
                   "has_api_key": True, "session_days": 30}


def test_validate_config_auth():
    assert any("auth.enabled" in e for e in validate_config({"auth": {"enabled": True, "username": "", "password_hash": ""}}))  # nosec B105 – Testdaten
    assert not [e for e in validate_config({"auth": {"enabled": False}}) if e.startswith("auth")]
    assert any("session_days" in e for e in validate_config({"auth": {"session_days": 0}}))


def test_secret_is_created_once(tmp_path):
    a = auth.load_secret(str(tmp_path))
    b = auth.load_secret(str(tmp_path))
    assert a == b and len(a) == 32
