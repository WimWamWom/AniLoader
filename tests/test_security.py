"""Tests für die Cross-Site-Prüfung (app/api/security.py)."""

import pytest

from app.api.security import SAFE_METHODS, is_origin_allowed


@pytest.mark.parametrize("origin", [None, "", "   "])
def test_requests_without_origin_are_allowed(origin):
    # curl, Skripte, Healthcheck
    assert is_origin_allowed(origin, ["localhost:5050"])


@pytest.mark.parametrize(
    "origin, host",
    [
        ("http://localhost:5050", "localhost:5050"),
        ("http://192.168.1.10:5050", "192.168.1.10:5050"),
        ("HTTP://LocalHost:5050", "localhost:5050"),
        ("http://nas.local", "nas.local:80"),
        ("https://aniloader.example.com", "aniloader.example.com:443"),
    ],
)
def test_same_origin_is_allowed(origin, host):
    assert is_origin_allowed(origin, [host])


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://localhost:5051",
        "http://localhost.evil.example:5050",
        "null",
        "file://",
        "ftp://localhost:5050",
    ],
)
def test_foreign_origin_is_blocked(origin):
    assert not is_origin_allowed(origin, ["localhost:5050"])


@pytest.mark.parametrize(
    "origin",
    [
        "chrome-extension://dhdgffkkebhmkfjojejmpbldmpobfkfo",
        "moz-extension://1234-5678",
    ],
)
def test_browser_extensions_are_allowed(origin):
    # Tampermonkey (GM_xmlhttpRequest)
    assert is_origin_allowed(origin, ["localhost:5050"])


def test_forwarded_host_is_accepted():
    hosts = ["aniloader:5050", "aniloader.example.com, proxy.internal"]
    assert is_origin_allowed("https://aniloader.example.com", hosts)


def test_allowed_origins_from_config():
    allowed = ["https://AniLoader.example.com/"]
    assert is_origin_allowed("https://aniloader.example.com", ["aniloader:5050"], allowed)
    assert not is_origin_allowed("https://other.example.com", ["aniloader:5050"], allowed)


def test_safe_methods():
    assert {"GET", "HEAD", "OPTIONS"} == set(SAFE_METHODS)
    assert "POST" not in SAFE_METHODS


@pytest.mark.parametrize("fetch_site", ["same-origin", "SAME-ORIGIN", "none"])
def test_sec_fetch_site_same_origin_allows_behind_proxy(fetch_site):
    # Reverse-Proxy schreibt Host um → Host passt nicht, Browser meldet aber same-origin
    assert is_origin_allowed("https://aniloader.example.com", ["192.168.1.10:5050"], (), fetch_site)


@pytest.mark.parametrize("fetch_site", ["cross-site", "same-site", None, ""])
def test_sec_fetch_site_cross_site_still_checks_origin(fetch_site):
    assert not is_origin_allowed("https://evil.example", ["localhost:5050"], (), fetch_site)


def test_sec_fetch_site_cross_site_with_allowed_origin():
    assert is_origin_allowed(
        "https://dashboard.example.com", ["aniloader:5050"], ["https://dashboard.example.com"], "cross-site"
    )
