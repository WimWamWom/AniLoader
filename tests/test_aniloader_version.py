"""Tests für die Prüfung auf neue AniLoader-Versionen."""

import json

import pytest

from app import aniloader_version as alv


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "aniloader_version.json"
    monkeypatch.setattr(alv, "_state_path", lambda: path)
    monkeypatch.setattr(alv, "log", lambda msg: None)
    return path


_REAL_DETECT = alv.detect_version


@pytest.fixture(autouse=True)
def fresh_detection():
    _REAL_DETECT.cache_clear()
    yield
    _REAL_DETECT.cache_clear()


def _installed(monkeypatch, raw):
    monkeypatch.setattr(alv, "detect_version", lambda: {**alv.parse_describe(raw), "source": "build"})


@pytest.mark.parametrize("raw, base, ahead, sha, label", [
    ("v1.0.2", "1.0.2", 0, None, "v1.0.2"),
    ("v1.0.2-3-g057ec49", "1.0.2", 3, "057ec49", "v1.0.2 +3 (057ec49)"),
    ("1.1.0", "1.1.0", 0, None, "v1.1.0"),
    ("057ec49", None, 0, "057ec49", "057ec49"),
    ("unbekannt", None, 0, None, "unbekannt"),
    ("", None, 0, None, "unbekannt"),
])
def test_parse_describe(raw, base, ahead, sha, label):
    info = alv.parse_describe(raw)
    assert (info["base"], info["ahead"], info["sha"], info["label"]) == (base, ahead, sha, label)


def test_detect_prefers_env_then_version_file(tmp_path, monkeypatch):
    monkeypatch.setattr(alv, "BASE_DIR", tmp_path)
    (tmp_path / "VERSION").write_text("v1.0.2-1-gabcdef0\n", encoding="utf-8")
    monkeypatch.delenv("ANILOADER_VERSION", raising=False)
    info = alv.detect_version()
    assert (info["base"], info["source"]) == ("1.0.2", "build")

    alv.detect_version.cache_clear()
    monkeypatch.setenv("ANILOADER_VERSION", "v2.0.0")
    assert alv.detect_version()["base"] == "2.0.0"


def test_detect_unknown_without_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(alv, "BASE_DIR", tmp_path)
    monkeypatch.delenv("ANILOADER_VERSION", raising=False)
    info = alv.detect_version()
    assert info["base"] is None and info["source"] == "unknown"


def test_detect_from_git_repo(tmp_path, monkeypatch):
    import shutil
    import subprocess  # nosec B404 – Testdaten/Testwerkzeug

    if not shutil.which("git"):
        pytest.skip("git nicht installiert")

    def run(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)  # nosec B603 B607 – Testwerkzeug

    run("init", "-q")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "a")
    run("tag", "v1.4.0")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "b")
    monkeypatch.setattr(alv, "BASE_DIR", tmp_path)
    monkeypatch.delenv("ANILOADER_VERSION", raising=False)
    info = alv.detect_version()
    assert (info["base"], info["ahead"], info["source"]) == ("1.4.0", 1, "git")


def test_unknown_version_never_reports_update(state_file, monkeypatch):
    _installed(monkeypatch, "unbekannt")
    monkeypatch.setattr(alv, "fetch_latest_tag", lambda: "v9.9.9")
    assert alv.check_now()["update_available"] is False


def test_newer_tag_is_reported(state_file, monkeypatch):
    _installed(monkeypatch, "v1.0.2")
    monkeypatch.setattr(alv, "fetch_latest_tag", lambda: "v1.1.0")
    info = alv.check_now()
    assert info["update_available"] is True
    assert info["latest"] == "v1.1.0"
    assert info["changes_url"].endswith("/compare/v1.0.2...v1.1.0")
    assert json.loads(state_file.read_text(encoding="utf-8"))["latest_tag"] == "v1.1.0"


def test_build_between_tags_compares_from_commit(state_file, monkeypatch):
    _installed(monkeypatch, "v1.0.2-3-g057ec49")
    monkeypatch.setattr(alv, "fetch_latest_tag", lambda: "v1.0.2")
    assert alv.check_now()["update_available"] is False
    monkeypatch.setattr(alv, "fetch_latest_tag", lambda: "v1.0.3")
    info = alv.check_now()
    assert info["update_available"] is True
    assert info["changes_url"].endswith("/compare/057ec49...v1.0.3")


def test_same_or_older_tag_is_no_update(state_file, monkeypatch):
    _installed(monkeypatch, "v1.0.2")
    monkeypatch.setattr(alv, "fetch_latest_tag", lambda: "v1.0.2")
    assert alv.check_now()["update_available"] is False
    monkeypatch.setattr(alv, "fetch_latest_tag", lambda: "v1.0.1")
    assert alv.check_now()["update_available"] is False


def test_error_keeps_last_known_tag(state_file, monkeypatch):
    _installed(monkeypatch, "v1.0.2")
    monkeypatch.setattr(alv, "fetch_latest_tag", lambda: "v1.0.3")
    alv.check_now()

    def boom():
        raise OSError("offline")

    monkeypatch.setattr(alv, "fetch_latest_tag", boom)
    info = alv.check_now()
    assert info["latest"] == "v1.0.3"
    assert info["update_available"] is True
    assert "offline" in info["check_error"]
