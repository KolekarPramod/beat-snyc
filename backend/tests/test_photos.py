"""Photos as clips: upload → still video → generator (both duration modes, dedupe) → render."""
from __future__ import annotations

import copy
import struct
from pathlib import Path

import numpy as np
import pytest

from app.editor import coverage
from app.editor.generator import generate_alternatives, generate_timeline
from app.editor.timeline_ops import clips_of
from app.video import still
from app.video.probe import probe_media
from tests.conftest import ffmpeg, login_client, make_user, run_jobs, upload_file
from tests.test_generator import FPS, make_audio, make_clips


# ------------------------------------------------------------------ fixtures
def _exif_app1(orientation: int, when: str) -> bytes:
    """Little-endian TIFF: IFD0 {Orientation, ExifIFD} → ExifIFD {DateTimeOriginal}."""
    dt = when.encode() + b"\0"  # 20 bytes
    ifd0 = 8
    exif_ifd = ifd0 + 2 + 2 * 12 + 4
    dt_off = exif_ifd + 2 + 12 + 4
    t = b"II*\0" + struct.pack("<I", ifd0)
    t += struct.pack("<H", 2)
    t += struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0)
    t += struct.pack("<HHII", 0x8769, 4, 1, exif_ifd)
    t += struct.pack("<I", 0)
    t += struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(dt), dt_off) + struct.pack("<I", 0)
    t += dt
    body = b"Exif\0\0" + t
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def make_photo(path: Path, size: str = "96x64", src: str = "testsrc", orientation: int | None = None,
               when: str = "2024:05:01 12:00:00") -> Path:
    ffmpeg("-f", "lavfi", "-i", f"{src}=size={size}:rate=1", "-frames:v", "1", str(path))
    if orientation is not None:
        data = path.read_bytes()
        assert data[:2] == b"\xff\xd8"
        path.write_bytes(data[:2] + _exif_app1(orientation, when) + data[2:])
    return path


def _photo_clip(base: dict, mid: str, seed: int) -> dict:
    """A photo in generator-input form: a 10 s still with one motionless scene."""
    rng = np.random.default_rng(seed)
    h = rng.dirichlet(np.ones(128) * 0.3)
    return {"media_id": mid, "duration": still.PHOTO_SECONDS, "still": True, "name": f"{mid}.jpg",
            "analysis": {"curve_rate": 4.0, "scenes": [{
                "index": 0, "start": 0.0, "end": still.PHOTO_SECONDS, "motion_mean": 0.0, "motion_curve": [0.0] * 41,
                "quality": 0.8, "hist": list(h), "flags": {}}]}}


def _with_photos(n_clips: int = 8, n_photos: int = 4) -> list[dict]:
    clips = make_clips(n_clips)
    return clips + [_photo_clip(clips[0], f"p{i}", 100 + i) for i in range(n_photos)]


def _shots(doc: dict, mid: str) -> int:
    return sum(1 for c in clips_of(doc) if c["media_id"] == mid)


# ------------------------------------------------------------------ media pipeline pieces
def test_exif_orientation_and_capture_time(fixtures_dir):
    p = make_photo(fixtures_dir / "exif6.jpg", orientation=6, when="2024:05:01 12:34:56")
    assert still.read_exif(p) == (6, "2024-05-01T12:34:56")
    plain = make_photo(fixtures_dir / "plain.png")
    assert still.read_exif(plain) == (1, "")
    junk = fixtures_dir / "junk.jpg"
    junk.write_bytes(b"\xff\xd8\xff\xe1\x00\x08Exif\0\0garbage")
    assert still.read_exif(junk) == (1, "")


def test_probe_detects_photos_by_content(fixtures_dir):
    p = make_photo(fixtures_dir / "photo.png")
    renamed = fixtures_dir / "photo_named.jpg"  # content decides, not the extension
    renamed.write_bytes(p.read_bytes())
    for f in (p, renamed):
        info = probe_media(f, expect="video")
        assert info.kind == "image" and (info.width, info.height) == (96, 64)


def test_still_video_is_upright_and_long_enough(fixtures_dir):
    p = make_photo(fixtures_dir / "rot.jpg", size="97x64", orientation=6)
    out = fixtures_dir / "rot_still.mp4"
    still.make_still_video(p, out, orientation=6)
    info = probe_media(out, expect="video")
    assert info.kind == "video" and not info.has_audio
    assert (info.width, info.height) == (64, 98)  # rotated upright, padded to even
    assert info.duration == pytest.approx(still.PHOTO_SECONDS, abs=0.1)


# ------------------------------------------------------------------ generator
@pytest.mark.parametrize("preset", ["cinematic", "balanced", "energetic"])
def test_complete_audio_uses_every_photo_once(preset):
    clips = _with_photos()
    doc, metrics = generate_timeline(make_audio(), clips, preset_name=preset, fps=FPS)
    for i in range(4):
        assert _shots(doc, f"p{i}") == 1, preset  # used, and not repeated while video footage is left
    assert doc["edit"]["coverage"]["photos"] == 4 and not doc["edit"]["coverage"]["clips_missing"]
    assert metrics["reused_seconds"] == 0
    assert any("4 photo(s) are included" in m["text"] for m in doc["edit"]["messages"])
    for c in clips_of(doc):
        assert 0 <= c["src_in"] < c["src_out"] <= next(x["duration"] for x in clips if x["media_id"] == c["media_id"]) + 1e-6


def test_photos_survive_ai_scene_selection():
    clips = _with_photos()
    for v, doc, _ in generate_alternatives(make_audio(), clips, fps=FPS, common_params={"scene_keep": 0.3, "w_rank": 1.0}):
        assert all(_shots(doc, f"p{i}") >= 1 for i in range(4)), v


def test_photo_only_project_repeats_photos_and_says_so():
    clips = [_photo_clip({}, f"p{i}", 200 + i) for i in range(5)]
    doc, metrics = generate_timeline(make_audio(duration=40.0), clips, preset_name="balanced", fps=FPS)
    cov = doc["edit"]["coverage"]
    assert 0.3 <= cov["photo_shot"] <= coverage.PHOTO_SHOT
    assert cov["footage_seconds"] == pytest.approx(5 * cov["photo_shot"])
    assert cov["reuse_needed"] and metrics["reused_seconds"] > 0
    assert {c["media_id"] for c in clips_of(doc)} == {f"p{i}" for i in range(5)}
    assert doc["duration"] == pytest.approx(40.0, abs=0.05)


def test_all_videos_includes_photos_as_short_shots():
    clips = _with_photos(n_clips=3, n_photos=6)
    doc, _ = generate_timeline(make_audio(duration=60.0), clips, preset_name="energetic", fps=FPS, duration_mode="videos")
    assert {c["media_id"] for c in clips_of(doc)} == {c["media_id"] for c in clips}
    cov = doc["edit"]["coverage"]
    assert cov["photo_shot"] < 1.5  # energetic: short shots, so a photo is worth little footage
    assert cov["footage_seconds"] == pytest.approx(3 * 8.0 + 6 * cov["photo_shot"], abs=0.5)
    assert doc["duration"] < 3 * 8.0 + 6 * still.PHOTO_SECONDS  # photos are not shown for their full 10 s
    for i in range(6):
        assert _shots(doc, f"p{i}") == 1


def test_many_photos_in_a_short_song_get_a_shot_each():
    clips = _with_photos(n_clips=2, n_photos=24)
    doc, _ = generate_timeline(make_audio(duration=16.0), clips, preset_name="cinematic", fps=FPS)
    assert all(_shots(doc, f"p{i}") >= 1 for i in range(24))
    assert doc["duration"] == pytest.approx(16.0, abs=0.05)


def test_duplicate_photos_detected_only_among_photos():
    clips = _with_photos(n_clips=4, n_photos=3)
    twin = copy.deepcopy(clips[-1])
    twin["media_id"], twin["name"] = "p_copy", "IMG_0001 (1).jpg"
    # a photo whose colours match a video scene is not that video's duplicate
    look_alike = _photo_clip({}, "p_like_video", 1)
    look_alike["analysis"]["scenes"][0]["hist"] = list(clips[0]["analysis"]["scenes"][0]["hist"])
    lib = clips + [twin, look_alike]
    rep = coverage.find_duplicates(lib)
    assert set(rep.clip_duplicates) == {"p_copy"} or set(rep.clip_duplicates) == {clips[-1]["media_id"]}
    assert "p_like_video" not in rep.clip_duplicates and clips[0]["media_id"] not in rep.clip_duplicates
    # different photos are kept
    other = _photo_clip({}, "p_other", 300)
    assert not coverage.find_duplicates([clips[-1], other]).clip_duplicates

    on, _ = generate_timeline(make_audio(), lib, preset_name="balanced", fps=FPS, dedupe=True)
    off, _ = generate_timeline(make_audio(), lib, preset_name="balanced", fps=FPS, dedupe=False)
    dropped = next(iter(rep.clip_duplicates))
    assert _shots(on, dropped) == 0 and _shots(off, dropped) >= 1  # dedupe off never removes a photo


def test_plan_counts_photos():
    clips = _with_photos(n_clips=2, n_photos=3)
    p = coverage.plan(make_audio(), clips, mode="videos", dedupe=False)
    assert p["photos"] == 3
    assert p["footage_seconds"] == pytest.approx(2 * 8.0 + 3 * coverage.PHOTO_SHOT, abs=0.5)
    q = coverage.plan(make_audio(), clips, mode="videos", dedupe=False, photo_shot=1.0)
    assert q["footage_seconds"] == pytest.approx(2 * 8.0 + 3 * 1.0, abs=0.5)


# ------------------------------------------------------------------ API end to end
def test_photo_upload_generate_and_render(app, clip_set, music_mp3, fixtures_dir):
    from app.models import MediaFile
    from app.core.db import session_scope
    from app.services import storage

    make_user("phoebe")
    jpg = make_photo(fixtures_dir / "holiday.jpg", size="320x240", src="mandelbrot", orientation=6)
    png = make_photo(fixtures_dir / "sunset.png", size="320x240", src="testsrc")
    with login_client(app, "phoebe") as c:
        pid = c.post("/api/projects", json={"name": "Photos", "aspect": "16:9", "resolution": "720p"}).json()["project"]["id"]
        bad = c.post(f"/api/projects/{pid}/uploads", json={"filename": "x.heic", "size": 10, "kind": "video"})
        assert bad.status_code == 400 and ".jpg" in bad.json()["detail"]
        upload_file(c, pid, clip_set[1], "video")
        upload_file(c, pid, jpg, "video")
        upload_file(c, pid, png, "video")
        upload_file(c, pid, music_mp3, "audio")
        run_jobs()
        media = {m["filename"]: m for m in c.get(f"/api/projects/{pid}/media").json()["media"]}
        for name in ("holiday.jpg", "sunset.png"):
            m = media[name]
            assert m["status"] == "analyzed" and m["still"] is True and m["has_thumb"], m
            assert m["duration"] == pytest.approx(still.PHOTO_SECONDS, abs=0.1)
        assert (media["holiday.jpg"]["width"], media["holiday.jpg"]["height"]) == (240, 320)  # EXIF rotation applied
        assert media["clip1.mp4"]["still"] is False
        with session_scope() as db:
            row = db.get(MediaFile, media["holiday.jpg"]["id"])
            assert row.meta["creation_time"] == "2024-05-01T12:00:00"
            src = storage.render_source(row)
            assert src.name == "still.mp4" and src.exists() and Path(row.original_path).suffix == ".jpg"

        for mode in ("audio", "videos"):
            r = c.post(f"/api/projects/{pid}/timeline/generate", json={"preset": "balanced", "edit": {"duration_mode": mode}})
            assert r.status_code == 202, r.text
            run_jobs()
            doc = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]["document"]
            used = {x["media_id"] for x in clips_of(doc)}
            assert {media["holiday.jpg"]["id"], media["sunset.png"]["id"]} <= used, mode
        r = c.post(f"/api/projects/{pid}/renders", json={"kind": "preview", "preview_quality": 360})
        assert r.status_code == 202, r.text
        run_jobs()
        rr = c.get(f"/api/renders/{r.json()['render']['id']}").json()["render"]
        assert rr["status"] == "done", rr
