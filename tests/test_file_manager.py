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


def _write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)


def test_find_downloaded_file_misses_season_index_name(tmp_path):
    # aniworld benennt nach Staffel-Index, AniLoader sucht die absolute Nummer.
    _write(tmp_path / "One Piece (1999) [imdbid-tt0388629]" / "Season 23" / "One Piece S23E001.mkv", 2_000_000)
    assert fm.find_downloaded_file(str(tmp_path), 23, 1156) is None
    assert fm.find_downloaded_file(str(tmp_path), 23, 1) is not None


def test_find_single_tmp_video_returns_only_finished_file(tmp_path):
    video = tmp_path / "Show" / "Season 23" / "Show S23E001.mkv"
    _write(video, 2_000_000)
    _write(tmp_path / "Show" / "Season 23" / "Show S23E001.temp_audio.mkv", 2_000_000)
    _write(tmp_path / "Show" / "cover.jpg", 2_000_000)
    assert fm.find_single_tmp_video(tmp_path) == video


def test_find_single_tmp_video_refuses_to_guess(tmp_path):
    _write(tmp_path / "a.mkv", 2_000_000)
    _write(tmp_path / "b.mkv", 2_000_000)
    assert fm.find_single_tmp_video(tmp_path) is None
    assert fm.find_single_tmp_video(tmp_path / "fehlt") is None


def test_find_single_tmp_video_ignores_small_files(tmp_path):
    _write(tmp_path / "a.mkv", 10)
    assert fm.find_single_tmp_video(tmp_path) is None


def test_list_tmp_files(tmp_path):
    _write(tmp_path / "x" / "a.mkv", 5)
    assert fm.list_tmp_files(tmp_path) == [("x/a.mkv", 5)]
    assert fm.list_tmp_files(tmp_path / "fehlt") == []
