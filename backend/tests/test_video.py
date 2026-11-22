"""Video analysis engine tests (probe, proxies, scenes, motion, blur)."""
from __future__ import annotations

import pytest

from app.core.ffmpeg import PathNotAllowed, ensure_safe_path
from app.video.analyzer import analyze_video
from app.video.probe import MediaValidationError, probe_media
from app.video.proxy import make_proxies, make_thumbnail
from app.video.scenes import detect_scenes
from tests.conftest import ffmpeg, make_clip


@pytest.fixture(scope="module")
def scene_clip(fixtures_dir):
    a = make_clip(fixtures_dir / "s_a.mp4", "testsrc", 2.0, audio=False)
    b = make_clip(fixtures_dir / "s_b.mp4", "red", 2.0, audio=False)
    c = make_clip(fixtures_dir / "s_c.mp4", "mandel", 2.0, audio=False)
    lst = fixtures_dir / "s_list.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in (a, b, c)))
    out = fixtures_dir / "scenes.mp4"
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out))
    return out


def test_probe_video_and_rotation(fixtures_dir):
    p = make_clip(fixtures_dir / "rot.mp4", "testsrc", 1.0, size="320x180", rotate=90)
    info = probe_media(p, "video")
    assert info.kind == "video" and info.codec == "h264"
    assert (info.width, info.height) == (180, 320)  # display size after rotation
    assert info.rotation in (90, 270)
    assert info.fps == pytest.approx(30, abs=0.1)
    assert info.has_audio


def test_probe_rejects_fake_and_wrong_kind(fixtures_dir, music_mp3):
    fake = fixtures_dir / "fake.mp4"
    fake.write_text("hello, not a video")
    with pytest.raises(MediaValidationError):
        probe_media(fake, "video")
    with pytest.raises(MediaValidationError):
        probe_media(music_mp3, "video")  # audio-only file is not a clip
    assert probe_media(music_mp3, "audio").kind == "audio"


def test_path_guard(tmp_path):
    with pytest.raises(PathNotAllowed):
        ensure_safe_path("/etc/passwd")


def test_scene_detection(scene_clip):
    scenes = detect_scenes(scene_clip, 6.0)
    starts = [round(s, 2) for s, _ in scenes]
    assert len(scenes) == 3, scenes
    assert starts[1] == pytest.approx(2.0, abs=2 / 30)
    assert starts[2] == pytest.approx(4.0, abs=2 / 30)


def test_proxies_metrics_and_flags(fixtures_dir):
    moving = make_clip(fixtures_dir / "moving.mp4", "testsrc", 2.0, size="640x360")
    static = make_clip(fixtures_dir / "static.mp4", "red", 2.0, size="640x360")
    blurry = make_clip(fixtures_dir / "blurry.mp4", "mandel", 2.0, size="640x360", extra_vf="boxblur=20:3")
    results = {}
    for name, src in (("moving", moving), ("static", static), ("blurry", blurry)):
        p360, p720 = fixtures_dir / f"{name}_360.mp4", fixtures_dir / f"{name}_720.mp4"
        make_proxies(src, p360, p720, duration=2.0, src_fps=30, has_audio=True)
        assert probe_media(p360, "video").height == 360
        assert probe_media(p720, "video").height == 720
        thumb = fixtures_dir / f"{name}.jpg"
        make_thumbnail(p360, thumb, 0.5)
        assert thumb.stat().st_size > 0
        results[name] = analyze_video(p360, 2.0, fixtures_dir / f"{name}_scenes")
    mv = results["moving"]["scenes"][0]
    st = results["static"]["scenes"][0]
    assert mv["motion_mean"] > st["motion_mean"]
    assert results["blurry"]["scenes"][0]["flags"]["blurry"] is True
    assert mv["flags"]["blurry"] is False
    assert len(mv["hist"]) == 128
    assert mv.get("thumb") == "scene_000.jpg"
    assert (fixtures_dir / "moving_scenes" / "scene_000.jpg").exists()
