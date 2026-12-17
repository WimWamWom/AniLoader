"""Quell-URL aus dem comment-Tag (Jellyfin-Beschreibung) in einen eigenen Tag verschieben."""

import shutil
import subprocess  # nosec B404

import pytest

from app import media_probe
from app.media_probe import (
    SOURCE_URL_TAG,
    _read_format_tags,
    move_source_url_out_of_comment,
    read_episode_source_url,
)

URL = "https://aniworld.to/anime/stream/naruto/staffel-2/episode-1"

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg/ffprobe fehlt"
)


def _make_video(path, comment=None):
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i", "testsrc=d=1:s=32x32",
           "-f", "lavfi", "-i", "sine=d=1",
           "-c:v", "mpeg4", "-c:a", "aac", "-metadata:s:a:0", "language=ger",
           "-metadata", "title=Folge 1"]
    if comment:
        cmd += ["-metadata", f"comment={comment}"]
    subprocess.run(cmd + [str(path)], check=True)  # nosec B603


def test_source_from_tags_prefers_own_tag():
    tags = {SOURCE_URL_TAG.lower(): URL, "comment": "aniworld_episode_url=https://alt"}
    assert media_probe._source_from_tags(tags) == URL
    assert media_probe._source_from_tags({"comment": f"aniworld_episode_url={URL}"}) == URL
    assert media_probe._source_from_tags({"comment": "irgendwas"}) is None


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".mkv", ".mp4"])
def test_move_source_url_out_of_comment(tmp_path, monkeypatch, suffix):
    monkeypatch.setattr(media_probe, "debug", lambda *a, **k: None)
    video = tmp_path / f"S02E001 - Titel{suffix}"
    _make_video(video, f"aniworld_episode_url={URL}")
    mtime = video.stat().st_mtime_ns

    assert move_source_url_out_of_comment(video) is True

    tags = _read_format_tags(str(video))
    assert "comment" not in tags
    assert tags[SOURCE_URL_TAG.lower()] == URL
    assert tags.get("title") == "Folge 1"
    assert read_episode_source_url(video) == URL
    assert video.stat().st_mtime_ns == mtime
    assert [p.name for p in tmp_path.iterdir()] == [video.name]
    # zweiter Aufruf: nichts mehr zu tun
    assert move_source_url_out_of_comment(video) is False


@needs_ffmpeg
def test_file_without_url_comment_is_untouched(tmp_path):
    video = tmp_path / "S01E001.mkv"
    _make_video(video, "eigener Kommentar")
    before = video.read_bytes()
    assert move_source_url_out_of_comment(video) is False
    assert video.read_bytes() == before
