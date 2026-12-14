"""Tests für Sprach-Normalisierung und Hilfsfunktionen in app/config.py."""

import pytest

from app import config


@pytest.mark.parametrize(
    "label, expected",
    [
        ("German Dub", "German Dub"),
        ("deutsch", "German Dub"),
        ("  DE  ", "German Dub"),
        ("Deutsch Untertitel", "German Sub"),
        ("english", "English Dub"),
        ("Englisch Sub", "English Sub"),
        ("Japanese", "Japanese"),  # unbekannt → unverändert
        (None, ""),
    ],
)
def test_normalize_language_label(label, expected):
    assert config.normalize_language_label(label) == expected


def test_normalize_language_list_dedupes_and_keeps_order():
    assert config.normalize_language_list(["deutsch", "German Dub", "english sub", "de"]) == [
        "German Dub",
        "English Sub",
    ]


def test_normalize_language_list_strict_drops_unknown():
    assert config.normalize_language_list(["Japanese", "german sub"], strict=True) == ["German Sub"]


def test_normalize_language_list_rejects_non_list():
    assert config.normalize_language_list("German Dub") == []


def test_sort_languages_by_priority_uses_cfg_cascade():
    cfg = {"languages": ["German Sub", "German Dub", "English Sub", "English Dub"]}
    result = config.sort_languages_by_priority(["English Dub", "German Dub", "Klingon", "German Sub"], cfg)
    assert result == ["German Sub", "German Dub", "English Dub", "Klingon"]


@pytest.mark.parametrize(
    "path, hidden",
    [
        ("/app/Downloads", False),
        ("/app/.hidden/lokal", False),
        ("/app/.Downloads", True),
        ("", False),
        (None, False),
    ],
)
def test_is_hidden_final_folder(path, hidden):
    assert config._is_hidden_final_folder(path) is hidden


@pytest.mark.parametrize(
    "url, valid",
    [("", True), ("https://discord.com/api/webhooks/1/x", True), ("ftp://x", False), (123, False)],
)
def test_webhook_url_validation(url, valid):
    assert config._is_valid_webhook_url(url) is valid


def test_deep_merge_keeps_defaults_and_overrides():
    base = {"a": 1, "nested": {"x": 1, "y": 2}}
    merged = config._deep_merge(base, {"nested": {"y": 3}, "b": 4})
    assert merged == {"a": 1, "b": 4, "nested": {"x": 1, "y": 3}}
    assert base["nested"]["y"] == 2  # Original unverändert


def test_default_config_is_valid():
    assert config.validate_config(config.DEFAULT_CONFIG) == []


@pytest.mark.parametrize("value, ok", [
    ("latest", True), ("5.8.2", True), ("5.9.0rc1", True),
    ("", False), ("v5.8.2", False), ("--index-url=x", False), ("5.8.2; rm -rf /", False), (582, False),
])
def test_aniworld_update_version_validation(value, ok):
    cfg = config._deep_merge(config.DEFAULT_CONFIG, {"aniworld_update": {"mode": "auto", "version": value}})
    errors = [e for e in config.validate_config(cfg) if e.startswith("aniworld_update")]
    assert (not errors) is ok


def test_aniworld_update_mode_validation():
    cfg = config._deep_merge(config.DEFAULT_CONFIG, {"aniworld_update": {"mode": "sometimes"}})
    assert any(e.startswith("aniworld_update.mode") for e in config.validate_config(cfg))
