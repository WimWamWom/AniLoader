"""Tests: Staffel-Zuordnung (Serienstream-Nummerierung → Jellyfin-Ablage)."""

from pathlib import Path

import pytest

from app import database as db
from app import file_manager as fm
from app import library_tools
from app import media_probe
from app import season_mapping as sm
from app.tmp_files import move_tmp_to_final

SLUG = "https://s.to/serie/dragons"
MAIN = "Dragons (2012) [imdbid-tt2325846]"
BERK = "Die Reiter von Berk (2012) [imdbid-tt2325846]"
UFER = "Dragons - Auf zu neuen Ufern (2015) [imdbid-tt4936532]"
FILM = "Dragons - Das Vermächtnis (2010) [imdbid-tt1234567]"


def _write(path, size=2_000_000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)
    return path


def _url(season, episode):
    if season == 0:
        return f"{SLUG}/filme/film-{episode}"
    return f"{SLUG}/staffel-{season}/episode-{episode}"


def _rules(raw):
    rules, errors = sm.validate_rules(raw)
    assert errors == []
    return rules


DRAGONS = [
    {"src_season": 1, "target_kind": "series", "target_folder": BERK, "target_season": 1},
    {"src_season": 2, "target_kind": "series", "target_folder": BERK, "target_season": 2},
] + [
    {"src_season": s, "target_kind": "series", "target_folder": UFER, "target_season": s - 2}
    for s in range(3, 9)
]


@pytest.fixture
def lib(tmp_path, monkeypatch):
    """Serien- und Film-Basispfad getrennt, kein ffprobe (kein Quell-Tag)."""
    series = tmp_path / "Serien"
    films = tmp_path / "Filme"
    series.mkdir()
    films.mkdir()

    def _path(cfg, url, is_film=False):
        return str(films if is_film else series)

    monkeypatch.setattr(fm, "get_download_path", _path)
    monkeypatch.setattr(library_tools, "get_download_path", _path)
    monkeypatch.setattr(media_probe, "_ffprobe_binary", lambda: None)
    fm._read_source_tag.cache_clear()
    return series, films


# ── Dragons: eine s.to-Serie, zwei Jellyfin-Serien ──

def test_dragons_existing_file_in_target_counts_as_present(lib):
    series, _films = lib
    rules = _rules(DRAGONS)
    f = _write(series / UFER / "Season 01" / "S01E001 - Ein neuer Anfang.mkv")

    found = fm.episode_already_downloaded(
        {}, SLUG, MAIN, 3, 1, episode_url=_url(3, 1), mapping=rules,
    )
    assert found == f
    # s.to Staffel 3 Folge 2 gibt es noch nicht
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 3, 2, episode_url=_url(3, 2), mapping=rules) is None
    # s.to Staffel 1 Folge 1 liegt NICHT in Ufern
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 1, 1, episode_url=_url(1, 1), mapping=rules) is None


def test_dragons_new_episode_lands_in_target(lib, tmp_path):
    series, _films = lib
    rules = _rules(DRAGONS)

    target_dir = fm.get_storage_path({}, SLUG, MAIN, season=5, episode=4, mapping=rules)
    assert target_dir == series / UFER / "Season 03"

    target = fm.map_episode({}, SLUG, MAIN, 5, 4, rules)
    name = fm.build_target_filename(target, "Titel", "German Sub", ".mkv")
    src = _write(tmp_path / "tmp" / "Dragons S05E004.mkv")
    final = move_tmp_to_final(src, target_dir, target.season, target.episode, "Titel", "German Sub",
                              filename=name)
    assert final == series / UFER / "Season 03" / "S03E004 - Titel [Sub].mkv"
    assert final.exists()
    # … und wird beim nächsten Check unter der s.to-Nummer gefunden
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 5, 4, episode_url=_url(5, 4), mapping=rules) == final


def test_source_tag_of_other_episode_rejects_target_file(lib, monkeypatch):
    series, _films = lib
    rules = _rules(DRAGONS)
    _write(series / UFER / "Season 01" / "S01E001.mkv")
    # Datei trägt den Quell-Tag einer anderen Folge → gehört nicht zu s.to S03E001
    monkeypatch.setattr(fm, "read_episode_source_url", lambda p: _url(4, 1))
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 3, 1, episode_url=_url(3, 1), mapping=rules) is None
    monkeypatch.setattr(fm, "read_episode_source_url", lambda p: _url(3, 1))
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 3, 1, episode_url=_url(3, 1), mapping=rules) is not None


def test_mapped_episode_still_found_at_old_location(lib):
    series, _films = lib
    rules = _rules(DRAGONS)
    old = _write(series / MAIN / "Season 03" / "S03E001 - Titel.mkv")
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 3, 1, episode_url=_url(3, 1), mapping=rules) == old


# ── Bereichs-Teilung: eine Staffel mit 52 Folgen → 2 × 26 ──

SPLIT = [
    {"src_season": 1, "src_ep_from": 1, "src_ep_to": 26, "target_season": 1},
    {"src_season": 1, "src_ep_from": 27, "src_ep_to": 52, "target_season": 2},
]


def test_range_split_maps_episode_numbers(lib):
    series, _films = lib
    rules = _rules(SPLIT)
    t = fm.map_episode({}, SLUG, MAIN, 1, 27, rules)
    assert (t.folder_name, t.season, t.episode) == (MAIN, 2, 1)
    t = fm.map_episode({}, SLUG, MAIN, 1, 52, rules)
    assert (t.season, t.episode) == (2, 26)
    t = fm.map_episode({}, SLUG, MAIN, 1, 26, rules)
    assert (t.season, t.episode) == (1, 26)

    f = _write(series / MAIN / "Season 02" / "S02E001 - Teil zwei.mkv")
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 1, 27, episode_url=_url(1, 27), mapping=rules) == f
    # S01E001 darf die Datei S02E001 nicht für sich beanspruchen
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 1, 1, episode_url=_url(1, 1), mapping=rules) is None


def test_old_location_that_is_another_target_is_ignored(lib):
    series, _films = lib
    rules = _rules(SPLIT + [{"src_season": 2, "target_season": 3}])
    # Season 02/S02E001 ist jetzt das Ziel von s.to S01E027 – nicht s.to S02E001
    _write(series / MAIN / "Season 02" / "S02E001 - Teil zwei.mkv")
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 2, 1, episode_url=_url(2, 1), mapping=rules) is None
    assert not sm.old_location_is_free(rules, MAIN, 2, 1)
    assert sm.old_location_is_free(rules, MAIN, 1, 27)


# ── Film/Special in eigenen Filmordner ──

FILM_RULE = [{"src_season": 0, "src_ep_from": 2, "target_kind": "film", "target_folder": FILM}]


def test_film_mapping(lib, tmp_path):
    _series, films = lib
    rules = _rules(FILM_RULE)
    assert rules[0]["src_ep_to"] == 2  # genau ein Film

    target = fm.map_episode({}, SLUG, MAIN, 0, 2, rules)
    assert target.kind == "film"
    target_dir = fm.get_storage_path({}, SLUG, MAIN, season=0, is_film=True, episode=2, mapping=rules)
    assert target_dir == films / FILM
    assert fm.build_target_filename(target, "egal", "German Dub", ".mkv") == f"{FILM}.mkv"
    assert fm.build_target_filename(target, "egal", "German Sub", ".mkv") == f"{FILM} [Sub].mkv"

    src = _write(tmp_path / "tmp" / "Dragons S00E002.mkv")
    final = move_tmp_to_final(src, target_dir, 0, 2, "egal", "German Dub",
                              filename=fm.build_target_filename(target, "egal", "German Dub", ".mkv"))
    assert final == films / FILM / f"{FILM}.mkv"
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 0, 2, episode_url=_url(0, 2), mapping=rules) == final
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 0, 2, language="German Sub", mapping=rules) is None
    # Film 1 bleibt wie bisher im Serienordner
    assert fm.map_episode({}, SLUG, MAIN, 0, 1, rules).kind == "default"


def test_language_delete_includes_mapped_folders(lib):
    series, films = lib
    rules = _rules(DRAGONS + FILM_RULE)
    sub = _write(series / UFER / "Season 01" / "S01E001 - Titel [Sub].mkv")
    dub = _write(series / UFER / "Season 01" / "S01E001 - Titel.mkv")
    film_sub = _write(films / FILM / f"{FILM} [Sub].mkv")
    other = _write(series / "Andere Serie" / "Season 01" / "S01E001 - X [Sub].mkv")
    _write(series / MAIN / "Season 01" / "S01E002 - Y.mkv")

    result = library_tools.delete_language_files({}, SLUG, MAIN, "German Sub", dry_run=True, mapping=rules)
    assert set(result["deleted"]) == {str(sub), str(film_sub)}
    assert str(other) not in result["deleted"] and str(dub) not in result["deleted"]


# ── Ohne Regel: unverändert ──

def test_without_rules_behaviour_is_unchanged(lib):
    series, films = lib
    f = _write(series / MAIN / "Season 03" / "S03E001 - Titel.mkv")
    for mapping in (None, []):
        t = fm.map_episode({}, SLUG, MAIN, 3, 1, mapping)
        assert (t.kind, t.folder_name, t.season, t.episode) == ("default", MAIN, 3, 1)
        assert fm.get_storage_path({}, SLUG, MAIN, season=3, episode=1, mapping=mapping) == \
            fm.get_storage_path({}, SLUG, MAIN, season=3)
        assert fm.episode_already_downloaded({}, SLUG, MAIN, 3, 1, mapping=mapping) == f
    # Regel einer anderen Staffel ändert an Staffel 3 nichts
    rules = _rules([{"src_season": 1, "target_season": 2, "target_folder": BERK}])
    assert fm.map_episode({}, SLUG, MAIN, 3, 1, rules).kind == "default"
    assert fm.episode_already_downloaded({}, SLUG, MAIN, 3, 1, mapping=rules) == f
    # Filme ohne Regel: wie bisher im Serienordner unter dem Film-Basispfad
    assert fm.get_storage_path({}, SLUG, MAIN, season=0, is_film=True, episode=1, mapping=rules) == \
        films / MAIN / "Filme"


# ── Validierung ──

def test_validation_rejects_overlap():
    _rules_ok, errors = sm.validate_rules([
        {"src_season": 1, "src_ep_from": 1, "src_ep_to": 30, "target_season": 1},
        {"src_season": 1, "src_ep_from": 27, "target_season": 2},
    ])
    assert any("Überlappende" in e for e in errors)

    _r, errors = sm.validate_rules([
        {"src_season": 1, "target_season": 1},
        {"src_season": 1, "src_ep_from": 5, "src_ep_to": 6, "target_season": 2},
    ])
    assert errors


def test_validation_rejects_same_target_and_bad_values():
    _r, errors = sm.validate_rules([
        {"src_season": 1, "target_season": 1, "target_folder": UFER},
        {"src_season": 2, "target_season": 1, "target_folder": UFER},
    ])
    assert any("Zielfolgen" in e for e in errors)
    # Mit Versatz passt es
    rules, errors = sm.validate_rules([
        {"src_season": 1, "src_ep_to": 10, "target_season": 1, "target_folder": UFER},
        {"src_season": 2, "target_season": 1, "target_folder": UFER, "ep_offset": 10},
    ])
    assert errors == [] and len(rules) == 2

    _r, errors = sm.validate_rules([{"src_season": 1, "target_season": 0}])
    assert errors
    _r, errors = sm.validate_rules([{"src_season": 0, "src_ep_from": 1, "src_ep_to": 2,
                                     "target_kind": "film", "target_folder": FILM}])
    assert errors
    _r, errors = sm.validate_rules([{"src_season": 0, "src_ep_from": 1, "target_kind": "film"}])
    assert errors


def test_validation_sanitizes_folder_name():
    rules = _rules([{"src_season": 3, "target_season": 1, "target_folder": 'Dragons: Ufer? (2015) [imdbid-tt4936532]'}])
    assert rules[0]["target_folder"] == "Dragons Ufer (2015) [imdbid-tt4936532]"


# ── Datenbank, Vorschau und Umzug ──

@pytest.fixture
def anime(tmp_path, lib):
    data = tmp_path / "data"
    db.init_db(str(data))
    # Direkt per SQL wie in test_episodes.py: db.add_anime braucht den Scraper
    # (aniworld-Library), die in der CI bewusst nicht installiert ist.
    conn = db._connect(str(data))
    try:
        anime_id = conn.execute(
            "INSERT INTO anime (title, url, folder_name) VALUES (?, ?, ?)", ("Dragons", SLUG, MAIN)
        ).lastrowid
        conn.commit()
    finally:
        conn.close()
    return str(data), db.get_anime_by_id(str(data), anime_id)


def test_rules_are_stored_and_replaced(anime):
    data, row = anime
    saved = sm.set_rules(data, row["id"], _rules(DRAGONS))
    assert len(saved) == 8 and saved[2]["target_folder"] == UFER
    assert sm.set_rules(data, row["id"], _rules(SPLIT))[1]["src_ep_from"] == 27
    assert len(sm.get_rules(data, row["id"])) == 2
    # Hartes Löschen der Serie entfernt die Regeln mit
    db.delete_anime(data, row["id"], hard=True)
    assert sm.get_rules(data, row["id"]) == []


def test_preview_and_apply_dry_run(anime, lib):
    series, films = lib
    data, row = anime
    rules = sm.set_rules(data, row["id"], _rules(DRAGONS + FILM_RULE))
    old_dub = _write(series / MAIN / "Season 03" / "S03E001 - Ein neuer Anfang.mkv")
    old_sub = _write(series / MAIN / "Season 03" / "S03E001 - Ein neuer Anfang [Sub].mkv")
    already = _write(series / UFER / "Season 01" / "S01E002 - Schon da.mkv")
    old_film = _write(films / MAIN / "Filme" / "Film02 - Das Vermächtnis.mkv")

    prev = sm.preview({}, data, row, rules)
    by_code = {r["source"]: r for r in prev["rows"]}
    assert by_code["S03E001"]["status"] == "old"
    assert by_code["S03E002"]["status"] == "target"
    assert by_code["Film 02"]["status"] == "old"

    dry = sm.apply({}, data, row, rules, dry_run=True)
    moves = {(m["from"], m["to"]) for m in dry["moved"]}
    assert (str(old_dub), str(series / UFER / "Season 01" / "S01E001 - Ein neuer Anfang.mkv")) in moves
    assert (str(old_sub), str(series / UFER / "Season 01" / "S01E001 - Ein neuer Anfang [Sub].mkv")) in moves
    assert (str(old_film), str(films / FILM / f"{FILM}.mkv")) in moves
    assert old_dub.exists() and old_film.exists()  # Probelauf ändert nichts

    done = sm.apply({}, data, row, rules, dry_run=False)
    assert len(done["moved"]) == 3 and done["errors"] == []
    assert not old_dub.exists() and not (series / MAIN / "Season 03").exists()
    assert (series / UFER / "Season 01" / "S01E001 - Ein neuer Anfang [Sub].mkv").exists()
    assert (films / FILM / f"{FILM}.mkv").exists()
    assert already.exists()
    # Danach liegt alles am Ziel – ein zweiter Lauf hat nichts mehr zu tun
    assert sm.apply({}, data, row, rules, dry_run=True)["moved"] == []


def test_apply_never_overwrites(anime, lib):
    series, _films = lib
    data, row = anime
    rules = sm.set_rules(data, row["id"], _rules(DRAGONS))
    old = _write(series / MAIN / "Season 03" / "S03E001 - Alt.mkv")
    _write(series / UFER / "Season 01" / "S01E001 - Neu.mkv")
    result = sm.apply({}, data, row, rules, dry_run=False)
    assert result["moved"] == []
    assert old.exists()


def test_api_validation_and_preview(anime, monkeypatch):
    # Endpunkte direkt aufrufen (sync-Funktionen) – unabhängig von httpx/TestClient-Version.
    # FastAPI und die aniworld-Library (routes → scraper) fehlen in der CI → dort überspringen.
    pytest.importorskip("fastapi")
    pytest.importorskip("aniworld")
    from app.api import routes

    data, row = anime
    monkeypatch.setattr(routes, "load_config", lambda: {})
    monkeypatch.setattr(routes, "get_data_folder", lambda cfg: data)
    monkeypatch.setattr(routes, "_data_folder", lambda: data)
    monkeypatch.setattr(routes, "get_download_path", fm.get_download_path)
    aid = row["id"]

    bad = routes.put_season_mapping(aid, {"rules": [
        {"src_season": 1, "target_season": 1}, {"src_season": 1, "src_ep_from": 3, "target_season": 2},
    ]})
    assert bad.status_code == 400 and b"errors" in bad.body

    ok = routes.put_season_mapping(aid, {"rules": DRAGONS})
    assert len(ok["rules"]) == 8

    got = routes.get_season_mapping(aid)
    assert len(got["rules"]) == 8 and "folders" in got

    prev = routes.preview_season_mapping(aid, {"rules": SPLIT})
    assert prev["status"] == "ok" and "summary" in prev

    dry = routes.apply_season_mapping(aid, dry_run=True)
    assert dry["status"] == "ok" and dry["dry_run"] is True

    assert routes.get_season_mapping(99999).status_code == 404


# ── Jellyfin-Begleitdateien und alter Season-Ordner ──

def _touch(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _jellyfin_episode(season_dir, stem):
    """Folge mit allem, was Jellyfin daneben ablegt."""
    _write(season_dir / f"{stem}.mkv")
    _touch(season_dir / f"{stem}.trickplay" / "320 - 10x10" / "0.jpg")
    _touch(season_dir / f"{stem}-thumb.jpg")
    _touch(season_dir / f"{stem}.nfo")
    _touch(season_dir / f"{stem}.de.srt")
    _touch(season_dir / "metadata" / f"{stem}.jpg")


def test_companion_files_exclude_other_language_version(tmp_path):
    season = tmp_path / "Season 03"
    _jellyfin_episode(season, "S03E001 - Titel")
    _jellyfin_episode(season, "S03E001 - Titel [Sub]")
    _jellyfin_episode(season, "S03E001 - Titel-Teil 2")  # längerer Stamm gewinnt
    names = {p.relative_to(season).as_posix() for p in fm.companion_files(season / "S03E001 - Titel.mkv")}
    assert names == {
        "S03E001 - Titel.trickplay", "S03E001 - Titel-thumb.jpg", "S03E001 - Titel.nfo",
        "S03E001 - Titel.de.srt", "metadata/S03E001 - Titel.jpg",
    }
    sub = {p.name for p in fm.companion_files(season / "S03E001 - Titel [Sub].mkv")}
    assert "S03E001 - Titel [Sub]-thumb.jpg" in sub and "S03E001 - Titel-thumb.jpg" not in sub


def test_apply_moves_companions_and_removes_old_season(anime, lib):
    series, _films = lib
    data, row = anime
    rules = sm.set_rules(data, row["id"], _rules(DRAGONS))
    old_season = series / MAIN / "Season 03"
    _jellyfin_episode(old_season, "S03E001 - Ein neuer Anfang")
    _jellyfin_episode(old_season, "S03E001 - Ein neuer Anfang [Sub]")
    _touch(old_season / "season.nfo")
    _touch(old_season / "folder.jpg")
    target_season = series / UFER / "Season 01"
    _touch(target_season / "season.nfo", "ziel")  # schon vorhanden → alte wird gelöscht

    dry = sm.apply({}, data, row, rules, dry_run=True)
    assert len(dry["moved"]) == 2
    comp = {(Path(c["from"]).name, Path(c["to"]).name) for m in dry["moved"] for c in m["companions"]}
    assert ("S03E001 - Ein neuer Anfang.trickplay", "S01E001 - Ein neuer Anfang.trickplay") in comp
    assert ("S03E001 - Ein neuer Anfang [Sub]-thumb.jpg", "S01E001 - Ein neuer Anfang [Sub]-thumb.jpg") in comp
    assert [d["dir"] for d in dry["removed_dirs"]] == [str(old_season)]
    assert (old_season / "S03E001 - Ein neuer Anfang.nfo").exists()  # Probelauf ändert nichts

    done = sm.apply({}, data, row, rules, dry_run=False)
    assert done["errors"] == [] and not old_season.exists()
    new = "S01E001 - Ein neuer Anfang"
    assert (target_season / f"{new}.trickplay" / "320 - 10x10" / "0.jpg").exists()
    for name in (f"{new}-thumb.jpg", f"{new}.nfo", f"{new}.de.srt", f"{new} [Sub].mkv",
                 f"{new} [Sub]-thumb.jpg", "metadata/" + f"{new}.jpg", "folder.jpg"):
        assert (target_season / name).exists(), name
    assert (target_season / "season.nfo").read_text(encoding="utf-8") == "ziel"


def test_companion_conflict_is_not_overwritten_and_old_dir_kept(anime, lib):
    series, _films = lib
    data, row = anime
    rules = sm.set_rules(data, row["id"], _rules(DRAGONS))
    old_season = series / MAIN / "Season 03"
    _jellyfin_episode(old_season, "S03E001 - Titel")
    _touch(old_season / "notizen.txt")
    taken = _touch(series / UFER / "Season 01" / "S01E001 - Titel.nfo", "ziel")

    dry = sm.apply({}, data, row, rules, dry_run=True)
    assert [Path(c["to"]).name for c in dry["companion_conflicts"]] == ["S01E001 - Titel.nfo"]
    assert dry["removed_dirs"] == [] and "notizen.txt" in dry["kept_dirs"][0]["reason"]

    sm.apply({}, data, row, rules, dry_run=False)
    assert taken.read_text(encoding="utf-8") == "ziel"
    assert (old_season / "S03E001 - Titel.nfo").exists() and (old_season / "notizen.txt").exists()
    assert not (old_season / "S03E001 - Titel.mkv").exists()


def test_old_season_with_remaining_video_is_kept(anime, lib):
    series, _films = lib
    data, row = anime
    rules = sm.set_rules(data, row["id"], _rules([{"src_season": 3, "src_ep_to": 1, "target_season": 1,
                                                   "target_folder": UFER}]))
    old_season = series / MAIN / "Season 03"
    _write(old_season / "S03E001 - A.mkv")
    _write(old_season / "S03E002 - B.mkv")  # nicht zugeordnet
    _touch(old_season / "folder.jpg")
    result = sm.apply({}, data, row, rules, dry_run=False)
    assert len(result["moved"]) == 1 and old_season.is_dir()
    assert "S03E002" in result["kept_dirs"][0]["reason"]
