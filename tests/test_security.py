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


# ──────────────────────── Poster-Proxy ────────────────────────

from app import domains  # noqa: E402
from app.api.security import is_image_content_type, is_poster_url_allowed  # noqa: E402


@pytest.mark.parametrize(
    "url",
    [
        "https://aniworld.to/public/img/cover/naruto.jpg",
        "https://serienstream.to/public/img/cover/x.png",
        "https://s.to/public/img/cover/x.png",
    ],
)
def test_poster_proxy_allows_platform_urls(url):
    assert is_poster_url_allowed(url, [], domains.is_known)


def test_poster_proxy_allows_url_found_by_poster_endpoint():
    cdn = "https://cdn.example.net/cover/123.webp"
    assert is_poster_url_allowed(cdn, [None, cdn], domains.is_known)


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.1/",
        "http://localhost:5050/config",
        "http://127.0.0.1:8096/System/Info",
        "https://evil.example/x.jpg",
        "https://aniworld.to.evil.example/x.jpg",
        "file:///etc/passwd",
        "ftp://aniworld.to/x.jpg",
        "https://user:pw@aniworld.to/x.jpg",
        "",
        None,
    ],
)
def test_poster_proxy_blocks_other_urls(url):
    assert not is_poster_url_allowed(url, ["https://cdn.example.net/cover/123.webp"], domains.is_known)


@pytest.mark.parametrize("ct, ok", [
    ("image/jpeg", True),
    ("image/webp; charset=binary", True),
    ("IMAGE/PNG", True),
    ("text/html; charset=utf-8", False),
    ("application/json", False),
    ("", False),
    (None, False),
])
def test_poster_proxy_content_type(ct, ok):
    assert is_image_content_type(ct) is ok
