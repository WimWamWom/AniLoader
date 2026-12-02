"""Tests für die Domain-Registry (app/domains.py)."""

import pytest

from app import domains


# ──────────────── Plattform-Erkennung ────────────────


@pytest.mark.parametrize(
    "url, platform",
    [
        ("https://aniworld.to/anime/stream/one-piece", "aniworld"),
        ("https://www.aniworld.to/anime/stream/one-piece", "aniworld"),
        ("https://aniworld.to/anime/one-piece/staffel-1", "aniworld"),
        ("https://serienstream.to/serie/the-rookie", "serienstream"),
        ("https://s.to/serie/the-rookie", "serienstream"),
        ("https://serienstream.cx/serie/the-rookie", "serienstream"),
        ("http://186.2.175.5/serie/the-rookie", "serienstream"),
    ],
)
def test_detect_platform_known_hosts(url, platform):
    assert domains.detect_platform(url) == platform
    assert domains.is_known(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://example.com/anime/stream/foo",
        # Teilstring-Treffer dürfen NICHT als bekannte Domain gelten
        "https://evil.example/s.to/serie/foo",
        "https://notaniworld.to/anime/stream/foo",
        "https://aniworld.to.evil.example/anime/stream/foo",
        "https://xs.to/serie/foo",
    ],
)
def test_detect_platform_rejects_lookalikes(url):
    assert domains.detect_platform(url) is None
    assert not domains.is_known(url)


# ──────────────── Normalisierung ────────────────


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://s.to/serie/the-rookie", "https://serienstream.to/serie/the-rookie"),
        ("https://s.to/serie/stream/the-rookie", "https://serienstream.to/serie/the-rookie"),
        ("https://serienstream.cx/serie/the-rookie/staffel-2", "https://serienstream.to/serie/the-rookie"),
        ("http://186.2.175.5/serie/the-rookie", "https://serienstream.to/serie/the-rookie"),
        # AniWorld-Redesign (Dez. 2026): kanonisch /anime/<slug>, alte Form bleibt Eingabe
        ("http://aniworld.to/anime/stream/one-piece/staffel-1/episode-3",
         "https://aniworld.to/anime/one-piece"),
        ("  https://aniworld.to/anime/stream/one-piece  ", "https://aniworld.to/anime/one-piece"),
        ("https://aniworld.to/anime/one-piece", "https://aniworld.to/anime/one-piece"),
        ("https://aniworld.to/anime/one-piece/staffel-0/episode-2", "https://aniworld.to/anime/one-piece"),
    ],
)
def test_normalize_series_url(url, expected):
    assert domains.normalize_series_url(url) == expected
    assert domains.get_base_url(url) == expected


def test_normalize_unknown_url_is_unchanged():
    url = "https://example.com/serie/foo"
    assert domains.normalize_series_url(url) == url


def test_series_key_is_domain_independent():
    keys = {
        domains.get_series_key("https://s.to/serie/The-Rookie"),
        domains.get_series_key("https://serienstream.to/serie/the-rookie"),
        domains.get_series_key("https://serienstream.cx/serie/stream/the-rookie/staffel-1"),
    }
    assert keys == {"serienstream:the-rookie"}
    assert domains.get_series_key("https://aniworld.to/anime/stream/one-piece") == "aniworld:one-piece"
    # Alte und neue AniWorld-Form ergeben denselben Key (Duplikaterkennung bleibt intakt)
    assert domains.get_series_key("https://aniworld.to/anime/One-Piece/staffel-1") == "aniworld:one-piece"
    assert domains.get_series_key("https://example.com/serie/x") is None


def test_canonical_origin():
    assert domains.canonical_origin("serienstream") == "https://serienstream.to"
    assert domains.canonical_origin("https://s.to/serie/x") == "https://serienstream.to"
    assert domains.canonical_origin("https://example.com") == ""


# ──────────────── Konfigurierbare Aliase ────────────────


def test_config_alias_is_accepted_and_normalized(monkeypatch):
    registry = domains._build({"serienstream": {"aliases": ["mirror.example"]}})
    monkeypatch.setattr(domains, "_cache", registry)

    assert domains.is_serienstream("https://mirror.example/serie/foo")
    assert domains.normalize_series_url("https://mirror.example/serie/foo") == "https://serienstream.to/serie/foo"
    # Aliase ersetzen die Standard-Liste komplett
    assert not domains.is_known("https://s.to/serie/foo")


def test_duplicate_hosts_are_removed():
    registry = domains._build({"aniworld": {"aliases": ["aniworld.to", "ANIWORLD.TO", "mirror.example"]}})
    assert registry["aniworld"]["hosts"] == ["aniworld.to", "mirror.example"]


# ──────────────── AniWorld-Redesign (Dez. 2026) ────────────────


@pytest.mark.parametrize(
    "url",
    [
        "https://aniworld.to/animes",
        "https://aniworld.to/anime/stream",
        "https://aniworld.to/anime/stream/",
        "https://aniworld.to/beliebte-animes",
    ],
)
def test_aniworld_non_series_pages_have_no_key(url):
    assert domains.get_series_key(url) is None


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://aniworld.to/anime/stream/one-piece/staffel-2/episode-7",
         "https://aniworld.to/anime/one-piece/staffel-2/episode-7"),
        ("https://aniworld.to/anime/one-piece/staffel-2/episode-7",
         "https://aniworld.to/anime/one-piece/staffel-2/episode-7"),
        # Alte Film-URLs liefern seit dem Redesign 404 → staffel-0
        ("https://aniworld.to/anime/stream/one-piece/filme/film-3",
         "https://aniworld.to/anime/one-piece/staffel-0/episode-3"),
        ("https://aniworld.to/anime/stream/one-piece/filme",
         "https://aniworld.to/anime/one-piece/staffel-0"),
        ("https://aniworld.to/anime/stream/one-piece/filme/",
         "https://aniworld.to/anime/one-piece/staffel-0"),
        ("https://s.to/serie/stream/the-rookie/staffel-1/episode-2",
         "https://serienstream.to/serie/the-rookie/staffel-1/episode-2"),
        ("https://example.com/anime/stream/x/filme/film-1",
         "https://example.com/anime/stream/x/filme/film-1"),
    ],
)
def test_normalize_episode_url(url, expected):
    assert domains.normalize_episode_url(url) == expected


def test_normalize_episode_url_is_idempotent():
    url = "https://aniworld.to/anime/stream/one-piece/filme/film-3"
    once = domains.normalize_episode_url(url)
    assert domains.normalize_episode_url(once) == once


def test_legacy_aniworld_url():
    assert (domains.legacy_aniworld_url("https://aniworld.to/anime/one-piece/staffel-1/episode-1")
            == "https://aniworld.to/anime/stream/one-piece/staffel-1/episode-1")
    assert (domains.legacy_aniworld_url("https://aniworld.to/anime/stream/one-piece")
            == "https://aniworld.to/anime/stream/one-piece")
    assert (domains.legacy_aniworld_url("https://serienstream.to/serie/x")
            == "https://serienstream.to/serie/x")
