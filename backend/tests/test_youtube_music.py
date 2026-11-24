"""Music import from YouTube (yt-dlp). The download itself is replaced by a local file – no network in tests."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.audio import youtube
from tests.conftest import login_client, make_user, run_jobs, upload_file


@pytest.mark.parametrize("url,vid", [
    ("https://www.youtube.com/watch?v=jNQXAC9IVRw", "jNQXAC9IVRw"),
    ("https://youtu.be/jNQXAC9IVRw?si=abc", "jNQXAC9IVRw"),
    ("youtube.com/watch?v=jNQXAC9IVRw&list=PL123&index=2", "jNQXAC9IVRw"),  # playlist part ignored
    ("https://music.youtube.com/watch?v=jNQXAC9IVRw", "jNQXAC9IVRw"),
    ("https://www.youtube.com/shorts/jNQXAC9IVRw", "jNQXAC9IVRw"),
])
def test_video_id(url: str, vid: str):
    assert youtube.video_id(url) == vid
    assert youtube.canonical_url(vid) == f"https://www.youtube.com/watch?v={vid}"


@pytest.mark.parametrize("url", ["https://vimeo.com/123", "https://evil.com/watch?v=jNQXAC9IVRw", "file:///etc/passwd",
                                 "https://www.youtube.com/playlist?list=PL123", "https://youtu.be/short", "--exec rm"])
def test_bad_links_rejected(url: str):
    with pytest.raises(youtube.YouTubeError):
        youtube.video_id(url)


def test_error_messages_hide_paths():
    msg = youtube._error_message(["ERROR: unable to write /srv/secret/storage/x.m4a: disk full"])
    assert "/srv" not in msg
    assert "unavailable" in youtube._error_message(["ERROR: [youtube] abc: Video unavailable"])
    assert youtube.display_name("AC/DC: Back in Black", ".m4a") == "AC DC Back in Black.m4a"


def test_import_replaces_music(app, music_120, music_mp3: Path, monkeypatch):  # type: ignore[no-untyped-def]
    calls = []

    def fake_download(url, out_dir, **kw):  # type: ignore[no-untyped-def]
        calls.append(url)
        if "AAAAAAAAAAA" in url:
            raise youtube.YouTubeError("This video is unavailable")
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "original.mp3"
        shutil.copyfile(music_mp3, p)
        kw["progress"](0.5, "Downloading audio")
        return youtube.Download(path=p, title="Test Song", duration=16.0, video_id=youtube.video_id(url))

    monkeypatch.setattr(youtube, "download_audio", fake_download)
    make_user("yt_a")
    make_user("yt_b")
    with login_client(app, "yt_a") as c, login_client(app, "yt_b") as other:
        assert c.get("/api/music/youtube").json()["available"] is True
        pid = c.post("/api/projects", json={"name": "YT"}).json()["project"]["id"]
        old = upload_file(c, pid, music_120[0], "audio")
        run_jobs()
        assert c.post(f"/api/projects/{pid}/music/youtube", json={"url": "https://vimeo.com/1"}).status_code == 422
        assert other.post(f"/api/projects/{pid}/music/youtube",
                          json={"url": "https://youtu.be/jNQXAC9IVRw"}).status_code == 404
        r = c.post(f"/api/projects/{pid}/music/youtube", json={"url": "https://youtu.be/jNQXAC9IVRw?si=x"})
        assert r.status_code == 202, r.text
        assert c.post(f"/api/projects/{pid}/music/youtube", json={"url": "https://youtu.be/jNQXAC9IVRw"}).status_code == 409
        run_jobs()
        assert calls == ["https://www.youtube.com/watch?v=jNQXAC9IVRw"]
        music = [m for m in c.get(f"/api/projects/{pid}/media").json()["media"] if m["kind"] == "audio"]
        assert len(music) == 1 and music[0]["id"] != old["id"], "the imported song replaces the old track"
        m = music[0]
        assert m["filename"] == "Test Song.mp3" and m["status"] in ("ready", "analyzed", "done")
        assert m["imported_from"]["video_id"] == "jNQXAC9IVRw"
        assert c.get(f"/api/media/{old['id']}").status_code == 404
        # a failing import leaves the current music alone and reports the reason on the job
        r = c.post(f"/api/projects/{pid}/music/youtube", json={"url": "https://youtu.be/AAAAAAAAAAA"})
        run_jobs()
        jobs = c.get(f"/api/projects/{pid}/jobs").json()["jobs"]
        j = next(x for x in jobs if x["id"] == r.json()["job"]["id"])
        assert j["status"] == "failed" and "unavailable" in j["error"]
        music2 = [x for x in c.get(f"/api/projects/{pid}/media").json()["media"] if x["kind"] == "audio"]
        assert [x["id"] for x in music2] == [m["id"]]
