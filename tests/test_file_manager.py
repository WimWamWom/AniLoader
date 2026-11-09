"""Tests für Dateinamen-Logik in app/file_manager.py."""

import pytest

from app import file_manager as fm


@pytest.mark.parametrize(
    "season, episode, mode, expected",
    [
        (1, 3, "local", "S01E003"),
        (12, 105, "local", "S12E105"),
        (0, 2, "local", "Film02"),
        (0, 2, "jellyfin", "S00E002"),
    ],
)
def test_build_episode_code(season, episode, mode, expected):
    assert fm.build_episode_code(season, episode, mode) == expected


def test_build_episode_filename_with_suffix_and_sanitized_title():
    name = fm.build_episode_filename(1, 3, 'Who: Are/You?', "German Sub", ".mkv")
    assert name == "S01E003 - Who AreYou [Sub].mkv"


def test_build_episode_filename_german_dub_has_no_suffix():
    assert fm.build_episode_filename(1, 1, "", "German Dub", ".mp4") == "S01E001.mp4"


@pytest.mark.parametrize(
    "filename, language",
    [
        ("S01E001 - Titel.mkv", "German Dub"),
        ("S01E001 - Titel [Sub].mkv", "German Sub"),
        ("S01E001 - Titel [English Sub].mkv", "English Sub"),
        ("S01E001 - Titel [English Dub].mp4", "English Dub"),
    ],
)
def test_detect_file_language(filename, language):
    assert fm.detect_file_language(filename) == language


def test_suffix_roundtrip():
    for language in fm.LANGUAGE_FILE_SUFFIX:
        name = fm.build_episode_filename(2, 5, "Titel", language, ".mkv")
        assert fm.detect_file_language(name) == language


def test_sanitize_filename():
    assert fm.sanitize_filename('  a<b>c:"d"/e\\f|g?h*  ') == "abcdefgh"
    assert fm.sanitize_filename("a   b\tc") == "a b c"
    assert len(fm.sanitize_filename("x" * 300)) == 100


@pytest.mark.parametrize(
    "stem, key",
    [
        ("S01E003 - Titel", ("episode", 1, 3)),
        ("S01E03 - Titel [Sub]", ("episode", 1, 3)),
        ("Film02 - Titel", ("film", 2)),
        ("S00E002 - Titel", ("film", 2)),
        ("Trailer", None),
    ],
)
def test_episode_group_key(stem, key):
    assert fm._episode_group_key(stem) == key
