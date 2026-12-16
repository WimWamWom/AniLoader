"""Tests für die Download-Warteschlange (braucht die aniworld-Lib wegen des Imports)."""

import pytest

pytest.importorskip("aniworld")

from app import download_queue as dq  # noqa: E402
from app import downloader as dl  # noqa: E402


@pytest.fixture(autouse=True)
def fake_start(monkeypatch):
    started = []

    def _start(mode, anime_id=None):
        if dl.status["status"] in ("running", "stopping"):
            return False
        dl.status["status"] = "running"
        started.append((mode, anime_id))
        return True

    monkeypatch.setattr(dl, "start_download", _start)
    monkeypatch.setattr(dq, "_job_title", lambda m, a: f"{m}:{a}")
    monkeypatch.setattr(dq, "_ensure_queue_waiter", lambda: None)
    monkeypatch.setattr("app.aniworld_updater.is_updating", lambda: False)
    dl.status["status"] = "idle"
    dl.clear_queue()
    yield started
    dl.status["status"] = "idle"
    dl.clear_queue()


def test_starts_immediately_when_idle(fake_start):
    r = dl.enqueue("default")
    assert r["started"] and fake_start == [("default", None)]


def test_queues_while_running_and_dedupes(fake_start):
    dl.enqueue("default")
    r1 = dl.enqueue("series", 5)
    r2 = dl.enqueue("series", 5)
    r3 = dl.enqueue("new")
    assert r1["queued"] and r1["position"] == 1
    assert r2["position"] == 1 and len(dl.get_queue()) == 2
    assert r3["position"] == 2


def test_next_job_starts_after_finish(fake_start):
    dl.enqueue("default")
    dl.enqueue("series", 7)
    dl.status["status"] = "finished"
    assert dl._start_next_from_queue()
    assert fake_start[-1] == ("series", 7) and dl.get_queue() == []


def test_stop_clears_queue(fake_start):
    dl.enqueue("default")
    dl.enqueue("new")
    dl.request_stop()
    assert dl.get_queue() == []


def test_series_needs_anime_and_valid_mode(fake_start):
    assert dl.enqueue("series")["error"]
    assert dl.enqueue("quatsch")["error"]


def test_remove(fake_start):
    dl.enqueue("default")
    job = dl.enqueue("new")["job"]
    assert dl.remove_from_queue(job["id"]) and dl.get_queue() == []


def test_valid_modes_match_runners():
    assert set(dl.VALID_MODES) == set(dl.mode_runners())
