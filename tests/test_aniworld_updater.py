"""Tests für die aniworld-Versionsprüfung und das Update."""

import sys

import pytest

from app import aniworld_updater as upd


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "aniworld_version.json"
    monkeypatch.setattr(upd, "_state_path", lambda: path)
    monkeypatch.setattr(upd, "log", lambda msg: None)
    return path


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


def test_update_refused_while_download_running(state_file, monkeypatch):
    # Echtes app.downloader braucht die aniworld-Library – hier nicht nötig.
    import app
    import types

    fake = types.SimpleNamespace(is_running=lambda: True)
    monkeypatch.setitem(sys.modules, "app.downloader", fake)
    monkeypatch.setattr(app, "downloader", fake, raising=False)
    ok, msg = upd.start_update()
    assert ok is False
    assert "Download" in msg
    assert upd.is_updating() is False


def test_update_worker_records_result(state_file, monkeypatch):
    versions = iter(["5.8.2", "5.9.0"])
    monkeypatch.setattr(upd, "get_installed_version", lambda: next(versions))
    monkeypatch.setattr(upd, "_is_user_install", lambda: False)
    # pip durch einen harmlosen Python-Aufruf ersetzen
    monkeypatch.setattr(
        upd, "build_pip_command",
        lambda user_install: [sys.executable, "-c", "print('Successfully installed aniworld-5.9.0')"],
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
