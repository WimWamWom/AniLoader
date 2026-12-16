"""Tests für die Konto-Token (remember_token) in app/config.py."""

import pytest

from app import config

TOKEN = "eyJpdiI6IkFiQ2QrZWY9IiwidmFsdWUiOiJ4eXoifQ%3D%3D"  # nosec B105 – Testdaten/Testwerkzeug


def _cfg(aniworld="", serienstream=""):
    return {
        "accounts": {
            "aniworld_remember_token": aniworld,
            "serienstream_remember_token": serienstream,
        }
    }


@pytest.mark.parametrize(
    "raw, expected",
    [
        (f"  {TOKEN}  ", TOKEN),
        (f"remember_token={TOKEN};", TOKEN),
        (f'"{TOKEN}"', TOKEN),
        (None, ""),
    ],
)
def test_clean_account_token(raw, expected):
    assert config.clean_account_token(raw) == expected


@pytest.mark.parametrize(
    "value, valid",
    [
        ("", True),
        (None, True),
        (TOKEN, True),
        ("abc def", False),
        ("abc;Path=/", False),
        (config.TOKEN_MASK, False),
        ("a" * 5000, False),
        (123, False),
    ],
)
def test_is_valid_account_token(value, valid):
    assert config.is_valid_account_token(value) is valid


def test_validate_config_reports_invalid_token_without_value():
    cfg = config._deep_merge(config.DEFAULT_CONFIG, _cfg(aniworld="geheim wert"))
    errors = config.validate_config(cfg)
    assert any("aniworld_remember_token" in e for e in errors)
    assert not any("geheim" in e for e in errors)


def test_default_config_is_valid_with_empty_tokens():
    assert config.validate_config(config.DEFAULT_CONFIG) == []


def test_mask_hides_set_tokens_only():
    masked = config.mask_account_tokens(_cfg(aniworld=TOKEN))
    assert masked["accounts"]["aniworld_remember_token"] == config.TOKEN_MASK
    assert masked["accounts"]["serienstream_remember_token"] == ""
    assert TOKEN not in repr(masked)


def test_mask_does_not_modify_original():
    cfg = _cfg(aniworld=TOKEN)
    config.mask_account_tokens(cfg)
    assert cfg["accounts"]["aniworld_remember_token"] == TOKEN


def test_merge_keeps_stored_token_for_mask():
    stored = _cfg(aniworld=TOKEN, serienstream="alt")
    posted = _cfg(aniworld=config.TOKEN_MASK, serienstream="")
    merged = config.merge_account_tokens(posted, stored)
    assert merged["accounts"]["aniworld_remember_token"] == TOKEN
    assert merged["accounts"]["serienstream_remember_token"] == ""  # "" löscht


def test_merge_replaces_and_cleans_new_token():
    merged = config.merge_account_tokens(
        _cfg(aniworld=f"remember_token={TOKEN}"), _cfg(aniworld="alt")
    )
    assert merged["accounts"]["aniworld_remember_token"] == TOKEN


def test_missing_account_keys_keep_stored_value_after_deep_merge():
    stored = _cfg(aniworld=TOKEN)
    posted = config.merge_account_tokens({"accounts": {}}, stored)
    assert config._deep_merge(stored, posted)["accounts"]["aniworld_remember_token"] == TOKEN


def test_account_env_only_for_matching_site():
    cfg = _cfg(aniworld=TOKEN, serienstream="sto")
    assert config.get_account_env(cfg, "aniworld") == {"ANIWORLD_ANIWORLD_REMEMBER_TOKEN": TOKEN}
    assert config.get_account_env(cfg, "serienstream") == {"ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN": "sto"}  # nosec B105 – Testdaten/Testwerkzeug
    assert len(config.get_account_env(cfg)) == 2


def test_account_env_skips_empty_and_invalid():
    assert config.get_account_env(_cfg(aniworld="", serienstream="kaputt wert")) == {}
    assert config.get_account_env({}, "aniworld") == {}


def test_account_status():
    assert config.get_account_status(_cfg(serienstream="x")) == {
        "aniworld": False,
        "serienstream": True,
    }
