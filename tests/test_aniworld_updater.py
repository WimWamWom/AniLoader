"""Tests für die aniworld-Versionsprüfung und das Update."""

import sys

import pytest

from app import aniworld_updater as upd


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "aniworld_version.json"
    monkeypatch.setattr(upd, "_state_path", lambda: path)
    monkeypatch.setattr(upd, "log", lambda msg: None)
    monkeypatch.setattr(upd, "_settings", lambda: {"mode": "manual", "version": "latest"})
    monkeypatch.setattr(upd, "fetch_pypi_versions", lambda: ["5.8.2", "5.8.1"])
    return path


@pytest.fixture
def fake_downloader(monkeypatch):
    """Echtes app.downloader braucht die aniworld-Library – hier nicht nötig."""
    import types

    import app

    fake = types.SimpleNamespace(running=False)
    fake.is_running = lambda: fake.running
    monkeypatch.setitem(sys.modules, "app.downloader", fake)
    monkeypatch.setattr(app, "downloader", fake, raising=False)
    return fake


@pytest.mark.parametrize(
    "latest, installed, expected",
    [
        ("v5.8.3", "5.8.2", True),
        ("5.9.0", "5.8.10", True),
        ("5.8.10", "5.9.0", False),
        ("5.8.2", "5.8.2", False),
        ("v5.8.2", "5.8.2", False),
        (None, "5.8.2", False),
        ("5.9.0", None, False),
        ("nightly", "5.8.2", False),
    ],
)
def test_is_newer(latest, installed, expected):
    assert upd.is_newer(latest, installed) is expected


def test_pick_latest_tag_sorts_by_version_not_order():
    tags = ["v5.8.2", "v5.10.0", "nightly", "v5.9.1", "v5.8.10"]
    assert upd.pick_latest_tag(tags) == "v5.10.0"
    assert upd.pick_latest_tag(["foo", "bar"]) is None


def test_pip_command_is_list_without_shell():
    cmd = upd.build_pip_command(user_install=True)
    assert cmd[:4] == [sys.executable, "-m", "pip", "install"]
    assert "--upgrade" in cmd and "--user" in cmd
    assert cmd[-1] == "aniworld"
    assert "--user" not in upd.build_pip_command(user_install=False)


def test_check_now_stores_latest_tag(state_file, monkeypatch):
    monkeypatch.setattr(upd, "fetch_latest_tag", lambda: "v9.9.9")
    monkeypatch.setattr(upd, "get_installed_version", lambda: "5.8.2")
    info = upd.check_now()
    assert info["latest"] == "v9.9.9"
    assert info["installed"] == "5.8.2"
    assert info["update_available"] is True
    assert info["check_error"] is None
    assert state_file.exists()


def test_check_now_keeps_last_tag_on_error(state_file, monkeypatch):
    monkeypatch.setattr(upd, "get_installed_version", lambda: "5.8.2")
    monkeypatch.setattr(upd, "fetch_latest_tag", lambda: "5.8.2")
    upd.check_now()

    def boom():
        raise OSError("offline")

    monkeypatch.setattr(upd, "fetch_latest_tag", boom)
    info = upd.check_now()
    assert info["latest"] == "5.8.2"
    assert info["update_available"] is False
    assert "offline" in info["check_error"]


def test_update_refused_while_download_running(state_file, fake_downloader):
    fake_downloader.running = True
    ok, msg = upd.start_update()
    assert ok is False
    assert "Download" in msg
    assert upd.is_updating() is False


def test_update_rejects_invalid_version(state_file, fake_downloader):
    ok, _msg = upd.start_update("--index-url=http://evil")
    assert ok is False
    assert upd.is_updating() is False


def test_update_worker_records_result(state_file, monkeypatch):
    versions = iter(["5.8.2", "5.9.0"])
    monkeypatch.setattr(upd, "get_installed_version", lambda: next(versions))
    monkeypatch.setattr(upd, "_is_user_install", lambda: False)
    # pip durch einen harmlosen Python-Aufruf ersetzen
    monkeypatch.setattr(
        upd, "build_pip_command",
        lambda user_install, version=None: [sys.executable, "-c", "print('Successfully installed aniworld-5.9.0')"],
    )
    upd._update_status.update(running=True)
    upd._update_worker()

    status = upd._update_status
    assert status["running"] is False
    assert status["ok"] is True
    assert "5.8.2 → 5.9.0" in status["message"]
    assert any("Successfully installed" in line for line in status["output"])

    import json
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["installed"] == "5.9.0"
    assert state["restart_recommended"] is True
    assert state["last_update"]["ok"] is True


def test_pip_command_pins_version():
    assert upd.build_pip_command(False, "5.8.1")[-1] == "aniworld==5.8.1"


def test_parse_pypi_versions_skips_yanked_and_prereleases():
    data = {"releases": {
        "5.8.2": [{"yanked": False}],
        "5.8.10": [{"yanked": False}],
        "5.9.0b1": [{"yanked": False}],
        "5.8.3": [{"yanked": True}],
        "5.7.0": [],
        "5.8.1": [{"yanked": False}],
    }}
    assert upd.parse_pypi_versions(data) == ["5.8.10", "5.8.2", "5.8.1"]


@pytest.mark.parametrize(
    "setting, installed, expected",
    [
        ("latest", "5.8.1", True),
        ("latest", "5.8.2", False),
        ("5.8.1", "5.8.2", True),   # Downgrade auf feste Version
        ("5.8.2", "5.8.2", False),
    ],
)
def test_needs_install(setting, installed, expected):
    state = {"pypi_versions": ["5.8.2", "5.8.1"], "latest_tag": "v5.8.2"}
    assert upd.needs_install({"mode": "auto", "version": setting}, state, installed) is expected


def test_hint_only_in_manual_mode(state_file, monkeypatch):
    monkeypatch.setattr(upd, "fetch_latest_tag", lambda: "v5.8.2")
    monkeypatch.setattr(upd, "get_installed_version", lambda: "5.8.1")
    info = upd.check_now(auto=False)
    assert info["show_hint"] is True
    assert info["latest_installable"] is True

    monkeypatch.setattr(upd, "_settings", lambda: {"mode": "auto", "version": "latest"})
    assert upd.get_info()["show_hint"] is False


def test_auto_update_starts_when_idle(state_file, fake_downloader, monkeypatch):
    monkeypatch.setattr(upd, "_settings", lambda: {"mode": "auto", "version": "latest"})
    monkeypatch.setattr(upd, "get_installed_version", lambda: "5.8.1")
    monkeypatch.setattr(upd, "fetch_latest_tag", lambda: "v5.8.2")
    started = []
    monkeypatch.setattr(upd, "start_update", lambda version, source="manual": (started.append((version, source)) or (True, "")))

    upd.check_now(auto=False)
    fake_downloader.running = True
    assert upd.maybe_auto_update() is False          # Download läuft → später
    fake_downloader.running = False
    assert upd.maybe_auto_update() is True
    assert started == [("latest", "auto")]


def test_auto_update_not_repeated_after_failure(state_file, fake_downloader, monkeypatch):
    import json

    monkeypatch.setattr(upd, "_settings", lambda: {"mode": "auto", "version": "5.8.2"})
    monkeypatch.setattr(upd, "get_installed_version", lambda: "5.8.1")
    state_file.write_text(json.dumps({
        "pypi_versions": ["5.8.2"],
        "last_update": {"at": upd._now(), "ok": False, "source": "auto", "target": "5.8.2"},
    }), encoding="utf-8")
    monkeypatch.setattr(upd, "start_update", lambda *a, **k: pytest.fail("darf nicht erneut starten"))
    assert upd.maybe_auto_update() is False
    assert upd.get_info()["show_hint"] is True       # Fehler-Hinweis auf der Startseite
