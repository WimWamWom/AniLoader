"""Tests für die Mindestlaufzeit-Prüfung (ffprobe) und ihre Ausnahmen."""

import shutil
import subprocess  # nosec B404 – Testdaten/Testwerkzeug

import pytest

from app import file_manager as fm
from app import media_probe
from app.config import DEFAULT_CONFIG, min_duration_seconds_for, validate_config


def _cfg(minutes=10, exceptions=None):
    return {"download": {"min_duration_minutes": minutes, "min_duration_exceptions": exceptions or []}}


def test_default_is_ten_minutes():
    assert DEFAULT_CONFIG["download"]["min_duration_minutes"] == 10
    assert min_duration_seconds_for(_cfg(), "https://aniworld.to/anime/stream/naruto") == 600


def test_zero_disables_check():
    assert min_duration_seconds_for(_cfg(0), "https://aniworld.to/anime/stream/naruto") == 0


@pytest.mark.parametrize("entry", [
    "https://aniworld.to/anime/stream/kurz",
    "https://aniworld.to/anime/stream/kurz/staffel-1/episode-3",
    "aniworld:kurz",
])
def test_exception_matches_series(entry):
    cfg = _cfg(10, [entry])
    assert min_duration_seconds_for(cfg, "https://aniworld.to/anime/stream/kurz") == 0
    assert min_duration_seconds_for(cfg, "https://aniworld.to/anime/stream/kurz/staffel-2/episode-1") == 0
    assert min_duration_seconds_for(cfg, "https://aniworld.to/anime/stream/naruto") == 600


def test_validation():
    assert not [e for e in validate_config(_cfg(10, ["x"])) if "min_duration" in e]
    assert any("min_duration_minutes" in e for e in validate_config(_cfg(-1)))
    assert any("min_duration_exceptions" in e for e in validate_config(_cfg(10, "kein-array")))


def test_duration_problem_without_ffprobe_never_fails(tmp_path, monkeypatch):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")
    monkeypatch.setattr(media_probe, "_ffprobe_binary", lambda: None)
    assert fm.duration_problem(f, 600) is None


def test_duration_problem_short_and_unreadable(tmp_path, monkeypatch):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")
    monkeypatch.setattr(media_probe, "_ffprobe_binary", lambda: "/usr/bin/ffprobe")

    monkeypatch.setattr(media_probe, "probe_duration_seconds", lambda p: 300.0)
    assert "5.0 min" in fm.duration_problem(f, 600)

    monkeypatch.setattr(media_probe, "probe_duration_seconds", lambda p: 1400.0)
    assert fm.duration_problem(f, 600) is None

    monkeypatch.setattr(media_probe, "probe_duration_seconds", lambda p: None)
    assert "nicht lesbar" in fm.duration_problem(f, 600)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg fehlt")
def test_real_ffprobe_duration(tmp_path):
    out = tmp_path / "S01E001 - Test.mkv"
    subprocess.run(  # nosec B603 B607 – Testdaten/Testwerkzeug
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
         "-t", "3", str(out)],
        check=True,
    )
    assert 2.5 < fm.probe_duration_seconds(out) < 3.5
    assert fm.duration_problem(out, 600)
    assert fm.duration_problem(out, 2) is None
