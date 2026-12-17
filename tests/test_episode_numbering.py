"""Tests: Nummerierung pro Staffel ab 1, absolute Nummern der aniworld-Library trotzdem erkennen."""

import pytest

from app import file_manager as fm
from app import media_probe

SLUG = "https://aniworld.to/anime/naruto-shippuden"


def _write(path, size=2_000_000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)
    return path


def _ep(season, index, absolute, title=""):
    return {
        "episode": index,
        "episode_abs": absolute,
        "url": f"{SLUG}/staffel-{season}/episode-{index}",
        "title_de": title,
        "title_en": f"Episode {absolute}",
    }


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(fm, "get_download_path", lambda cfg, url, is_film=False: str(tmp_path))
    monkeypatch.setattr(media_probe, "_ffprobe_binary", lambda: None)  # kein Quell-Tag
    fm._read_source_tag.cache_clear()
    season_dir = tmp_path / "Naruto Shippuden (2007-2017) [imdbid-tt0988824]" / "Season 02"
    return season_dir


def _find(season_dir, ep, season_eps, language=None):
    return fm.episode_already_downloaded(
        {}, SLUG, season_dir.parent.name, 2, ep["episode"],
        language=language, episode_url=ep["url"], season_episodes=season_eps,
    )


# ── Dateiname ──

def test_move_tmp_to_final_uses_season_index_not_cli_number(tmp_path):
    # Ältere/neuere CLI benennt absolut – AniLoader speichert trotzdem pro Staffel ab 1
    src = _write(tmp_path / "tmp" / "Show" / "Season 02" / "Naruto Shippuden S02E033.mkv")
    target = tmp_path / "final"
    result = fm.move_tmp_to_final(src, target, 2, 1, "Eine Mission!", "German Sub")
    assert result == target / "S02E001 - Eine Mission! [Sub].mkv" and result.exists()


def test_last_episode_index_converts_absolute():
    eps = [_ep(2, i, 32 + i) for i in range(1, 22)]
    assert fm.last_episode_as_index(eps, 52) == 20   # alter Wert (absolut)
    assert fm.last_episode_as_index(eps, 20) == 20   # neuer Wert (Index)
    assert fm.last_episode_as_index([], 7) == 7


# ── Erkennung ──

def test_old_season_index_name_is_detected(library):
    season_eps = [_ep(2, i, 32 + i) for i in range(1, 22)]
    _write(library / "S02E001 - Eine Mission, aber kein Team!.mkv")
    assert _find(library, season_eps[0], season_eps) is not None
    assert _find(library, season_eps[1], season_eps) is None


def test_new_absolute_name_is_detected(library):
    season_eps = [_ep(2, i, 32 + i) for i in range(1, 22)]
    _write(library / "S02E033 - Eine Mission, aber kein Team!.mkv")
    _write(library / "Naruto Shippuden S02E034.mkv")
    assert _find(library, season_eps[0], season_eps) is not None
    assert _find(library, season_eps[1], season_eps) is not None


def test_language_is_respected_for_old_names(library):
    season_eps = [_ep(2, i, 32 + i) for i in range(1, 22)]
    _write(library / "S02E001 - Titel [Sub].mkv")
    assert _find(library, season_eps[0], season_eps, language="German Sub") is not None
    assert _find(library, season_eps[0], season_eps, language="German Dub") is None


def test_overlap_without_tag_assumes_season_index(library):
    # 40 Folgen, absolut 33..72: Nummer 33 ist Index von Folge 33 (abs 65) UND abs von Folge 1
    season_eps = [_ep(2, i, 32 + i) for i in range(1, 41)]
    _write(library / "S02E033.mkv")  # alte Datei ohne Titel/Tag
    assert _find(library, season_eps[32], season_eps) is not None  # Index 33
    assert _find(library, season_eps[0], season_eps) is None


def test_overlap_resolved_by_title(library):
    season_eps = [_ep(2, i, 32 + i, title=f"Titel {i}") for i in range(1, 41)]
    _write(library / "S02E033 - Titel 1.mkv")  # neue Datei, absolute Nummer
    assert _find(library, season_eps[0], season_eps) is not None
    assert _find(library, season_eps[32], season_eps) is None


def test_overlap_resolved_by_source_tag(library, monkeypatch):
    season_eps = [_ep(2, i, 32 + i) for i in range(1, 41)]
    f = _write(library / "Naruto Shippuden S02E033.mkv")
    monkeypatch.setattr(
        fm, "read_episode_source_url",
        lambda path: "https://aniworld.to/anime/naruto-shippuden/staffel-2/episode-1",
    )
    assert _find(library, season_eps[0], season_eps) == f
    assert _find(library, season_eps[32], season_eps) is None


def test_without_url_behaves_like_before(library):
    _write(library / "S02E033 - Titel.mkv")
    assert fm.episode_already_downloaded({}, SLUG, library.parent.name, 2, 33) is not None
    assert fm.episode_already_downloaded({}, SLUG, library.parent.name, 2, 1) is None


def test_four_digit_codes_are_grouped():
    assert fm._episode_group_key("S23E1156 - Titel") == ("episode", 23, 1156)


def test_source_tag_parsing(tmp_path, monkeypatch):
    import subprocess  # nosec B404 – Testdaten/Testwerkzeug

    class P:
        # ffprobe -show_entries format_tags -of json (MKV schreibt Tags groß)
        stdout = ('{"format": {"tags": {"COMMENT": '
                  '"aniworld_episode_url=https://aniworld.to/anime/x/staffel-2/episode-1"}}}')

    monkeypatch.setattr(media_probe, "_ffprobe_binary", lambda: "ffprobe")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: P())
    fm._read_source_tag.cache_clear()
    f = _write(tmp_path / "a.mkv", 10)
    assert fm.read_episode_source_url(f).endswith("/staffel-2/episode-1")
    fm._read_source_tag.cache_clear()


# ── Aufräum-Skript ──

def _load_cleanup_script():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parent.parent / "Skripte" / "find_duplicate_episodes.py"
    spec = importlib.util.spec_from_file_location("find_duplicate_episodes", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cleanup_keeps_schema_name_over_cli_raw_name(tmp_path, monkeypatch):
    script = _load_cleanup_script()
    season = tmp_path / "Naruto Shippuden (2007-2017) [imdbid-tt0988824]" / "Season 09"
    raw = _write(season / "Naruto Shippuden S09E005.mkv")
    good = _write(season / "S09E005 - Gemeinsam für den Wiederaufbau.mkv")
    absolute = _write(season / "Naruto Shippuden S09E180.mkv")
    tags = {absolute.name: "https://aniworld.to/anime/naruto-shippuden/staffel-9/episode-5"}
    monkeypatch.setattr(script, "read_episode_source_url", lambda p: tags.get(p.name))

    duplicates, renames = script.plan_season(season)
    assert {keep for keep, _d, _w in duplicates} == {good}
    assert {d for _k, d, _w in duplicates} == {raw, absolute}
    assert renames == []


def test_cleanup_same_number_without_tag_or_title(tmp_path, monkeypatch):
    script = _load_cleanup_script()
    season = tmp_path / "Show" / "Season 01"
    raw = _write(season / "Show S01E006.mkv")
    good = _write(season / "S01E006 - Titel.mkv")
    other = _write(season / "S01E006 - Titel [Sub].mkv")  # andere Sprache bleibt
    monkeypatch.setattr(script, "read_episode_source_url", lambda p: None)

    duplicates, renames = script.plan_season(season)
    assert [(k, d) for k, d, _w in duplicates] == [(good, raw)]
    assert other.exists() and renames == []


def test_cleanup_title_match_inside_season_count_is_not_a_duplicate(tmp_path, monkeypatch):
    # JoJo: "D'Arby, der Spieler, Teil 1" als S02E034 und S02E040 – beide innerhalb 1..48
    script = _load_cleanup_script()
    monkeypatch.setattr(script, "read_episode_source_url", lambda p: None)
    season = tmp_path / "JoJo" / "Season 02"
    for n in range(1, 49):
        title = "D'Arby, der Spieler, Teil 1" if n in (34, 40) else f"Folge {n}"
        _write(season / f"S02E{n:03d} - {title}.mkv")
    duplicates, renames = script.plan_season(season)
    assert duplicates == [] and renames == []


def test_cleanup_title_match_in_film_folder_is_not_a_duplicate(tmp_path, monkeypatch):
    script = _load_cleanup_script()
    monkeypatch.setattr(script, "read_episode_source_url", lambda p: None)
    season = tmp_path / "Girls und Panzer" / "Season 00"
    for n in range(11, 15):
        _write(season / f"S00E{n:03d} - Girls und Panzer Das Finale.mkv")
    assert script.plan_season(season) == ([], [])


def test_cleanup_title_match_with_absolute_number_is_a_duplicate(tmp_path, monkeypatch):
    # Naruto Shippuden Staffel 2: 1..21 (Staffelzählung) und 33 (absolut) mit gleichem Titel
    script = _load_cleanup_script()
    monkeypatch.setattr(script, "read_episode_source_url", lambda p: None)
    season = tmp_path / "Naruto" / "Season 02"
    for n in range(2, 22):
        _write(season / f"S02E{n:03d} - Folge {n}.mkv")
    keep = _write(season / "S02E001 - Eine Mission.mkv")
    dupe = _write(season / "S02E033 - Eine Mission.mkv")
    duplicates, renames = script.plan_season(season)
    assert [(k, d) for k, d, _w in duplicates] == [(keep, dupe)] and renames == []


def test_cleanup_renames_placeholder_title_to_real_title(tmp_path, monkeypatch):
    # One Piece S23: behaltene "S23E021 - Episode 21 [Sub]", Dublette mit echtem Titel
    script = _load_cleanup_script()
    season = tmp_path / "One Piece" / "Season 23"
    keep = _write(season / "S23E021 - Episode 21 [Sub].mkv")
    dupe = _write(season / "S23E1176 - The Threat of the Arrow-Arrow Fruit [Episode 1176] [Sub].mkv")
    tags = {dupe.name: "https://aniworld.to/anime/one-piece/staffel-23/episode-21"}
    monkeypatch.setattr(script, "read_episode_source_url", lambda p: tags.get(p.name))
    duplicates, renames = script.plan_season(season)
    assert [(k, d) for k, d, _w in duplicates] == [(keep, dupe)]
    assert [(o, n.name) for o, n, _w in renames] == [
        (keep, "S23E021 - The Threat of the Arrow-Arrow Fruit [Episode 1176] [Sub].mkv")
    ]
