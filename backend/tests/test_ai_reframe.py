"""Project formats (dynamic canvas), AI auto reframe and AI editing features."""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest

from app.editor import ai
from app.editor.canvas import (
    CanvasError,
    aspect_of,
    build_format,
    dims_for,
    resolve_format,
    scale_short,
    scale_to_tier,
    validate_canvas,
)
from app.editor.generator import generate_alternatives, generate_timeline
from app.editor.styles import ai_params, resolve_preset
from app.editor.timeline_ops import TimelineValidationError, apply_op, clips_of, normalize, validate_document
from app.rendering.encoder import EncodeSettings, piece_command
from app.rendering.planner import plan_render
from app.rendering.renderer import RenderInputs, render_timeline
from app.video.activity import analyze_activity, silent_ranges
from app.video.reframe import crop_filter, lerp_expr, piece_path
from tests.conftest import ffmpeg, login_client, make_user, run_jobs, upload_file
from tests.test_generator import make_audio, make_clips

FIX = Path(__file__).parent / "fixtures"
FPS = 30


# ================================================================== dynamic canvas / formats
def test_dimension_table_matches_shared_fixture():
    table = json.loads((FIX / "canvas_dims.json").read_text())
    for aspect, tiers in table.items():
        for tier, wh in tiers.items():
            assert list(dims_for(aspect, tier)) == wh
            assert aspect_of(*wh) == aspect
            validate_canvas(wh)
    # well-known platform sizes
    assert dims_for("9:16", "1080p") == (1080, 1920)
    assert dims_for("4:5", "1080p") == (1080, 1350)
    assert dims_for("1:1", "2160p") == (2160, 2160)
    assert dims_for("21:9", "2160p") == (3840, 1646)


def test_export_sizes_keep_previous_behaviour_for_old_canvases():
    # the old renderer scaled the short side to 2160/1080 – identical for every old canvas
    assert scale_to_tier((3840, 2160), "2160p") == (3840, 2160)
    assert scale_to_tier((3840, 2160), "1080p") == (1920, 1080)
    assert scale_to_tier((2160, 3840), "1080p") == (1080, 1920)
    assert scale_to_tier((2160, 2160), "1080p") == (1080, 1080)
    assert scale_short((3840, 2160), 360) == (640, 360)
    # new aspects never exceed 4K / NVENC limits and keep the exact ratio
    assert scale_to_tier((3840, 1646), "1080p") == dims_for("21:9", "1080p")
    assert scale_to_tier((1080, 1350), "project") == (1080, 1350)
    assert scale_short((1080, 1350), 540) == (540, 676)


@pytest.mark.parametrize("bad", [[1081, 1920], [64, 64], [5000, 1000], [3840, 3840], [4000, 1000], ["a", 2], [100.5, 200]])
def test_invalid_canvases_rejected(bad):
    with pytest.raises(CanvasError):
        validate_canvas(bad)


def test_formats_resolve_and_legacy_default():
    assert resolve_format({})["canvas"] == [3840, 2160] and not resolve_format({})["explicit"]
    f = build_format("9:16", "1080p", 60, "smart")
    assert f == {"canvas": [1080, 1920], "aspect": "9:16", "resolution": "1080p", "fps": 60, "fit": "smart", "match_source": False}
    with pytest.raises(CanvasError):
        build_format("7:3", "1080p", 30, None)
    with pytest.raises(CanvasError):
        build_format("16:9", "8k", 30, None)
    with pytest.raises(CanvasError):
        build_format("16:9", "1080p", 29, None)


def test_timeline_validation_accepts_any_valid_canvas():
    doc = {"schema": 1, "fps": 30, "canvas": [1080, 1350], "fit": "smart",
           "tracks": [{"id": "v1", "kind": "video", "clips": [
               {"id": "a", "media_id": "m", "src_in": 0, "src_out": 1, "fit": "pad",
                "reframe": {"mode": "manual", "x": 2, "y": 0.3, "zoom": 0.5}}]}]}
    out = validate_document(doc, {"m": 2.0})
    assert out["canvas"] == [1080, 1350]
    assert clips_of(out)[0]["reframe"] == {"mode": "manual", "x": 1.0, "y": 0.3, "zoom": 1.0}
    with pytest.raises(TimelineValidationError):
        validate_document({**doc, "canvas": [1081, 1350]}, {"m": 2.0})
    with pytest.raises(TimelineValidationError):
        validate_document({**doc, "fit": "stretch"}, {"m": 2.0})


def test_generator_uses_project_canvas_and_fit():
    audio, clips = make_audio(20.0), make_clips(6)
    doc, _ = generate_timeline(audio, clips, preset_name="balanced", fps=FPS, canvas=(1080, 1350), fit="smart")
    assert doc["canvas"] == [1080, 1350] and doc["fit"] == "smart"
    legacy, _ = generate_timeline(audio, clips, preset_name="reels", fps=FPS)
    assert legacy["canvas"] == [2160, 3840] and legacy["fit"] == "crop"  # preset canvas when no project format


# ================================================================== AI auto reframe
@pytest.fixture(scope="module")
def moving_subject(fixtures_dir: Path) -> Path:
    """16:9 clip with a red subject crossing the frame left -> right."""
    p = fixtures_dir / "moving_subject.mp4"
    if not p.exists():
        ffmpeg("-f", "lavfi", "-i", "color=c=0x404040:s=640x360:r=30:d=4", "-f", "lavfi", "-i", "color=c=red:s=60x90:r=30:d=4",
               "-f", "lavfi", "-t", "4", "-i", "sine=frequency=330:sample_rate=48000",
               "-filter_complex", "[0][1]overlay=x='30+t*130':y=135:shortest=1[v]", "-map", "[v]", "-map", "2:a",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(p))
    return p


@pytest.fixture(scope="module")
def static_right(fixtures_dir: Path) -> Path:
    p = fixtures_dir / "static_right.mp4"
    if not p.exists():
        ffmpeg("-f", "lavfi", "-i", "color=c=0x303030:s=640x360:r=30:d=3", "-f", "lavfi", "-i", "testsrc=s=120x120:r=30:d=3",
               "-filter_complex", "[0][1]overlay=x=470:y=120:shortest=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-preset", "ultrafast", str(p))
    return p


def _truth_x(t: float) -> float:
    return (30 + t * 130 + 30) / 640


def test_subject_tracking_follows_moving_subject(moving_subject):
    from app.video.analyzer import analyze_video

    res = analyze_video(moving_subject, 4.0)
    sub = res["subject"]
    assert len(sub["t"]) == len(sub["x"]) == len(sub["y"]) >= 10
    xs = np.array(sub["x"])
    errs = [abs(x - _truth_x(t)) for t, x in zip(sub["t"], sub["x"]) if t >= 0.5]
    assert max(errs) < 0.08, errs
    assert np.all(np.diff(xs) >= -0.01), "camera path is monotonic for a steadily moving subject"
    assert np.max(np.abs(np.diff(xs))) <= 0.6 * 0.26, "speed limit holds"
    assert all(abs(y - 0.5) < 0.08 for y in sub["y"])
    # per-scene stats and clip-audio activity are stored alongside
    assert "subject" in res["scenes"][0] and res["summary"]["subject_conf"] > 0.2
    assert res["audio_activity"] and res["audio_activity"]["silent_ratio"] == 0.0


def test_static_shot_locks_framing(static_right):
    from app.video.analyzer import analyze_video

    sub = analyze_video(static_right, 3.0)["subject"]
    assert max(sub["x"]) - min(sub["x"]) < 1e-6, "stationary subject -> one locked framing"
    assert sub["x"][0] > 0.7, sub["x"][0]  # framed on the subject, not the center


def test_clip_without_audio_has_no_activity(static_right):
    from app.video.analyzer import analyze_video

    assert analyze_video(static_right, 3.0)["audio_activity"] is None


def test_piece_path_and_ffmpeg_expression():
    track = {"t": [0.0, 1.0, 2.0, 3.0], "x": [0.2, 0.4, 0.6, 0.6], "y": [0.5, 0.5, 0.5, 0.5]}
    pts = piece_path(track, src_in=0.5, speed=1.0, seconds=2.0)
    assert pts[0] == [0.0, 0.3, 0.5] and pts[-1] == [2.0, 0.6, 0.5]
    assert len(pts) <= 4  # collinear points simplified away
    # at 2x speed the same source span takes half the piece time
    fast = piece_path(track, src_in=0.0, speed=2.0, seconds=1.0)
    assert fast[-1][0] == 1.0 and fast[-1][1] == pytest.approx(0.6)
    assert piece_path(None, 0, 1, 1) == [[0.0, 0.5, 0.5]]
    f = crop_filter(pts, 1080, 1920, zoom=1.5)
    assert f.startswith("crop=w='min(iw,ih*0.562500)/1.5000'") and "clip((" in f


def _py_eval(expr: str, t: float) -> float:
    """Evaluate the FFmpeg lerp expression (if/lt/arithmetic of t) in Python."""
    src = expr.replace("if(", "IF(").replace("lt(", "LT(")
    env = {"IF": lambda c, a, b: a if c else b, "LT": lambda a, b: a < b, "t": t, "__builtins__": {}}
    return float(eval(src, env))  # noqa: S307 – test-only, expression built by our own code


def test_lerp_expression_matches_interpolation():
    pts = [[0.0, 0.1, 0.5], [0.8, 0.5, 0.5], [2.0, 0.9, 0.2]]
    ex = lerp_expr(pts, 1)
    for t in np.linspace(0, 2, 9):
        want = float(np.interp(t, [p[0] for p in pts], [p[1] for p in pts]))
        assert _py_eval(ex, float(t)) == pytest.approx(want, abs=1e-3)


def test_planner_frames_each_clip():
    clips = [
        {"id": "a", "media_id": "m1", "src_in": 0.0, "src_out": 1.0, "speed": 1.0},
        {"id": "b", "media_id": "m2", "src_in": 0.0, "src_out": 1.0, "speed": 1.0, "reframe": {"mode": "manual", "x": 0.8, "y": 0.4, "zoom": 1.3},
         "transition_in": {"type": "crossfade", "duration": 0.3}},
        {"id": "c", "media_id": "m1", "src_in": 1.0, "src_out": 2.0, "speed": 1.0, "fit": "pad"},
    ]
    doc = normalize({"schema": 1, "fps": 30, "canvas": [1080, 1920], "fit": "smart", "tracks": [{"id": "v1", "kind": "video", "clips": clips}]})
    track = {"t": [0.0, 2.0], "x": [0.2, 0.8], "y": [0.5, 0.5]}
    plan = plan_render(doc, 30, framing={"m1": track})
    body_a, xfade, body_b, body_c = plan.pieces
    assert body_a.a.fit == "smart" and body_a.a.path[0][1] == pytest.approx(0.2) and body_a.a.path[-1][1] == pytest.approx(0.5, abs=0.02)
    assert xfade.kind == "xfade" and xfade.b.path == [[0.0, 0.8, 0.4]] and xfade.b.zoom == 1.3
    assert body_c.a.fit == "pad" and body_c.a.path == []
    # framing changes invalidate render checkpoints
    plan2 = plan_render(doc, 30, framing={"m1": {"t": [0.0], "x": [0.5], "y": [0.5]}})
    assert plan.pieces[0].key("s") != plan2.pieces[0].key("s")
    # legacy documents plan exactly as before (no per-source fit)
    legacy = normalize({**doc, "fit": "blur", "tracks": [{"id": "v1", "kind": "video", "clips": [dict(clips[0])]}]})
    p = plan_render(legacy, 30).pieces[0]
    assert p.a.fit == "" and p.a.path == [] and p.a.zoom == 1.0
    cmd = piece_command(plan.pieces[0], {"m1": Path("/x.mp4"), "m2": Path("/y.mp4")},
                        EncodeSettings(1080, 1920, 30, "h264", "libx264", fit="smart"), Path("/o.mp4"))
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "crop=w='min(iw,ih*0.562500)" in fc and "scale=1080:1920" in fc


def _red_center_x(path: Path, t: float) -> float:
    """Horizontal center (0–1) of red pixels in the frame at time t."""
    import subprocess

    w, h = 90, 160
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1", "-vf", f"scale={w}:{h}",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], capture_output=True, check=True).stdout
    img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3).astype(int)
    red = (img[..., 0] > 150) & (img[..., 1] < 90) & (img[..., 2] < 90)
    if not red.any():
        return -1.0
    return float(np.nonzero(red)[1].mean()) / (w - 1)


def test_smart_reframe_render_keeps_subject_in_frame(moving_subject, fixtures_dir):
    """16:9 clip -> 9:16 export: AI reframe keeps the moving subject in shot; a center crop loses it."""
    from app.video.analyzer import analyze_video

    track = analyze_video(moving_subject, 4.0)["subject"]
    clip = {"id": "a", "media_id": "m", "src_in": 0.0, "src_out": 3.8, "speed": 1.0}
    out = {}
    for fit in ("smart", "crop"):
        doc = normalize({"schema": 1, "fps": 30, "canvas": [360, 640], "fit": fit, "outro_fade": 0.0,
                         "audio": {"media_id": "", "offset": 0, "gain": 1, "source_audio_mix": 0},
                         "tracks": [{"id": "v1", "kind": "video", "clips": [dict(clip)]}]})
        s = EncodeSettings(360, 640, 30, "h264", "libx264", fit=fit, quality="preview", threads=2)
        o = fixtures_dir / f"reframe_{fit}.mp4"
        res = render_timeline(RenderInputs(doc, {"m": moving_subject}, {"m": True}, {"m": 4.0}, None, s, framing={"m": track}),
                              fixtures_dir / f"rw_reframe_{fit}", o)
        assert res.probe["width"] == 360 and res.probe["height"] == 640
        out[fit] = o
    for t in (0.6, 1.8, 3.2):
        x = _red_center_x(out["smart"], t)
        assert 0.2 < x < 0.8, (t, x)  # subject stays near the middle of the vertical frame
    assert _red_center_x(out["crop"], 0.3) == -1.0 or _red_center_x(out["crop"], 3.5) == -1.0  # center crop loses it


# ================================================================== AI editing
def _ai_clips(seed: int = 3) -> list[dict]:
    """Synthetic analysis with highlights (motion spikes) and clip-audio silence."""
    clips = make_clips(10, dur=8.0, seed=seed)
    rng = np.random.default_rng(seed)
    for i, c in enumerate(clips):
        for s in c["analysis"]["scenes"]:
            n = len(s["motion_curve"])
            curve = list(rng.uniform(0.0, 0.05, n))
            if i % 2 == 0 and n > 4:
                curve[n // 2] = 0.9  # a clear action peak
            s["motion_curve"] = curve
            s["motion_mean"] = float(np.mean(curve))
            s["subject"] = {"subject_conf": 0.6 if i % 3 == 0 else 0.1, "face_ratio": 0.5 if i % 3 == 0 else 0.0}
        db = [-20.0] * 80
        if i % 2 == 1:
            db[:40] = [-70.0] * 40  # first 4 s silent
        c["analysis"]["audio_activity"] = analyze_activity_from_db(db)
    return clips


def analyze_activity_from_db(db: list[float]) -> dict:
    arr = np.array(db)
    return {"rate": 10.0, "db": db, "silent": silent_ranges(arr), "silent_ratio": 0.0, "loud_db": -20.0}


def test_activity_detects_silence():
    sr = 8000
    t = np.arange(0, 4.0, 1 / sr)
    y = (0.4 * np.sin(2 * np.pi * 440 * t) * (t >= 1.5)).astype(np.float32)
    a = analyze_activity(y, 4.0, sr)
    assert len(a["silent"]) == 1 and a["silent"][0][0] == 0.0 and a["silent"][0][1] == pytest.approx(1.5, abs=0.11)
    assert a["silent_ratio"] == pytest.approx(0.375, abs=0.03)


def test_library_ranking_highlights_and_silence():
    clips = _ai_clips()
    info = ai.analyze_library(clips)
    assert set(info.clip_rank) == {c["media_id"] for c in clips}
    # clips with action peaks get highlights; silent ranges come from clip audio
    assert all(info.highlights.get(f"m{i:02d}") for i in range(0, 10, 2))
    assert not info.highlights.get("m01")
    assert info.silent["m01"] == [(0.0, 4.0)] and info.silent["m00"] == []
    hl_rank = np.mean([info.clip_rank[f"m{i:02d}"] for i in range(0, 10, 2)])
    other = np.mean([info.clip_rank[f"m{i:02d}"] for i in range(1, 10, 2)])
    assert hl_rank > other, "clips with highlights rank higher"


def test_scene_selection_keeps_enough_and_honours_exclusions():
    clips = _ai_clips()
    info = ai.analyze_library(clips)
    excluded = {"m00:0", "m02:1"}
    sel, rep = ai.select_scenes(clips, info, keep=0.5, excluded=excluded, need_seconds=20.0)
    kept = {f"{c['media_id']}:{s['index']}" for c in sel for s in c["analysis"]["scenes"]}
    assert not (kept & excluded)
    assert rep["seconds_kept"] >= min(1.6 * 20.0, rep["seconds_total"]) - 1e-6
    assert rep["scenes_kept"] < rep["scenes_total"]
    # best-scored scenes are preferred
    dropped = set(info.scenes) - kept - excluded
    if dropped:
        assert max(info.scenes[k].score for k in dropped) <= max(info.scenes[k].score for k in kept)


def test_music_silence_trim_shifts_the_beat_grid():
    audio = make_audio(30.0)
    audio["energy"] = [0.0] * 20 + audio["energy"][20:-30] + [0.0] * 30  # 2 s lead, 3 s tail silence
    lead, trail = ai.music_silence(audio)
    assert lead == pytest.approx(1.9, abs=0.11) and trail == pytest.approx(2.9, abs=0.11)
    tr = ai.trim_audio(audio, lead, trail)
    assert tr["duration"] == pytest.approx(30.0 - lead - trail, abs=1e-3)
    assert tr["beats"][0] == pytest.approx(min(b for b in audio["beats"] if b >= lead) - lead, abs=1e-4)
    doc, m = generate_timeline(audio, make_clips(8), preset_name="balanced", fps=FPS, params={"trim_silence": True})
    assert doc["audio"]["offset"] == pytest.approx(lead) and doc["duration"] == pytest.approx(round(tr["duration"] * FPS) / FPS, abs=1 / FPS)
    assert m["sync_score"] >= 0.95
    assert doc["ai"]["music_trim"]["lead"] == pytest.approx(lead)


def test_ai_generation_uses_highlights_and_avoids_silence():
    audio, clips = make_audio(30.0), _ai_clips()
    base, mb = generate_timeline(audio, clips, preset_name="energetic", fps=FPS, params={"w_rank": 0.0001})
    smart, ms = generate_timeline(audio, clips, preset_name="energetic", fps=FPS,
                                  params=ai_params({"highlights": True, "ranking": True, "intensity": True, "remove_silence": True}))
    assert ms["highlights_used"] >= mb["highlights_used"]
    assert ms["silent_seconds"] < mb["silent_seconds"] or ms["silent_seconds"] == 0
    assert ms["sync_score"] >= 0.95 and ms["repeated_segments"] == 0
    assert smart["ai"]["features"]["avoid_silence"] is True


def test_excluded_scenes_never_used_but_locked_clips_survive():
    audio, clips = make_audio(24.0), _ai_clips()
    first, _ = generate_timeline(audio, clips, preset_name="balanced", fps=FPS)
    locked = clips_of(first)[2]
    first = apply_op(first, {"type": "set_lock", "clip_id": locked["id"], "locked": True})
    excluded = {f"{locked['media_id']}:{s['index']}" for c in clips if c["media_id"] == locked["media_id"] for s in c["analysis"]["scenes"]}
    excluded |= {"m01:0", "m03:0"}
    doc, _ = generate_timeline(audio, clips, preset_name="balanced", fps=FPS, existing=first, excluded_scenes=excluded)
    cl = clips_of(doc)
    assert any(c["id"] == locked["id"] for c in cl), "locked clip kept even though its scenes are excluded"
    scene_of = {}
    for c in clips:
        for s in c["analysis"]["scenes"]:
            scene_of.setdefault(c["media_id"], []).append((s["start"], s["end"], s["index"]))
    for c in cl:
        if c["id"] == locked["id"]:
            continue
        for a, b, idx in scene_of[c["media_id"]]:
            if a - 1e-6 <= c["src_in"] < b and c.get("scene_index") == idx:
                assert f"{c['media_id']}:{idx}" not in excluded


def test_alternatives_share_common_ai_params():
    audio, clips = make_audio(20.0), _ai_clips()
    alts = generate_alternatives(audio, clips, fps=FPS, common_params=ai_params({"scene_selection": True, "scene_keep": 0.6}))
    assert [v for v, _, _ in alts] == ["cinematic", "balanced", "energetic"]
    for _, doc, m in alts:
        assert doc["ai"]["scene_selection"]["scenes_kept"] < doc["ai"]["scene_selection"]["scenes_total"]
        assert m["sync_score"] >= 0.95


def test_ai_param_validation():
    with pytest.raises(ValueError):
        resolve_preset("balanced", {"scene_keep": 0.05})
    with pytest.raises(ValueError):
        resolve_preset("balanced", {"w_highlight": 9})
    assert ai_params(None) == {} and ai_params({"ranking": False}) == {}
    assert ai_params({"scene_selection": True})["scene_keep"] == 0.75


def test_remove_silence_keeps_every_cut():
    audio, clips = make_audio(24.0), _ai_clips()
    doc, _ = generate_timeline(audio, clips, preset_name="balanced", fps=FPS)
    # force a clip onto silent audio
    cl = clips_of(doc)
    cl[1].update(media_id="m01", src_in=0.5, src_out=0.5 + cl[1]["duration"], speed=1.0)
    doc = normalize(doc)
    info = ai.analyze_library(clips)
    before = ai._overlap(cl[1]["src_in"], cl[1]["src_out"], info.silent["m01"])
    new, changed = ai.remove_silence(doc, clips, info)
    assert changed >= 1
    a, b = clips_of(doc), clips_of(new)
    assert [c["start"] for c in a] == [c["start"] for c in b] and [c["duration"] for c in b] == pytest.approx([c["duration"] for c in a])
    after = ai._overlap(b[1]["src_in"], b[1]["src_out"], info.silent["m01"])
    assert after < before and b[1]["edited"]
    # locked clips are never moved
    locked = apply_op(doc, {"type": "set_lock", "clip_id": cl[1]["id"], "locked": True})
    _, ch = ai.remove_silence(locked, clips, info)
    assert clips_of(ai.remove_silence(locked, clips, info)[0])[1]["src_in"] == cl[1]["src_in"]
    assert ch == changed - 1


# ================================================================== API (wizard, insights, conversion)
@pytest.fixture(scope="module")
def vertical_project(app, clip_set, music_mp3, fixtures_dir):  # type: ignore[no-untyped-def]
    make_user("vera")
    c = login_client(app, "vera")
    c.__enter__()
    r = c.post("/api/projects", json={"name": "Vertical", "aspect": "9:16", "resolution": "720p", "fps": 30, "fit": "smart",
                                      "ai": {"scene_selection": True, "highlights": True, "ranking": True, "intensity": True,
                                             "remove_silence": True, "trim_music_silence": True}})
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    silent_clip = fixtures_dir / "half_silent.mp4"
    if not silent_clip.exists():
        ffmpeg("-f", "lavfi", "-t", "4", "-i", "mandelbrot=size=320x240:rate=30", "-f", "lavfi", "-t", "4",
               "-i", "aevalsrc='if(lt(t,2),0,0.4*sin(2*PI*440*t))':s=48000", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(silent_clip))
    vids = [upload_file(c, pid, p, "video")["id"] for p in [*clip_set[:4], silent_clip]]
    upload_file(c, pid, music_mp3, "audio")
    run_jobs()
    yield {"client": c, "pid": pid, "videos": vids, "silent_id": vids[-1]}
    c.__exit__(None, None, None)


def test_wizard_project_settings(vertical_project):
    c, pid = vertical_project["client"], vertical_project["pid"]
    st = c.get(f"/api/projects/{pid}").json()["project"]["settings"]
    assert st["canvas"] == [720, 1280] and st["aspect"] == "9:16" and st["fit"] == "smart" and st["ai"]["highlights"] is True
    cat = c.get("/api/formats").json()
    assert {a["id"] for a in cat["aspects"]} == {"original", "16:9", "9:16", "1:1", "4:5", "4:3", "21:9"}
    assert next(a for a in cat["aspects"] if a["id"] == "16:9")["dims"]["2160p"] == [3840, 2160]
    # default project creation is unchanged (16:9 4K)
    p2 = c.post("/api/projects", json={"name": "Plain"}).json()["project"]
    assert p2["settings"]["canvas"] == [3840, 2160] and p2["settings"]["fps"] == 30
    for bad in ({"name": "x", "aspect": "7:5"}, {"name": "x", "resolution": "8k"}, {"name": "x", "fps": 33},
                {"name": "x", "canvas": [1001, 1000]}, {"name": "x", "fit": "stretch"}, {"name": "x", "ai": {"scene_keep": 5}}):
        assert c.post("/api/projects", json=bad).status_code == 422, bad
    assert c.patch(f"/api/projects/{p2['id']}", json={"settings": {"excluded_scenes": ["nocolon"]}}).status_code == 422
    r = c.patch(f"/api/projects/{p2['id']}", json={"settings": {"aspect": "4:5", "resolution": "1080p"}}).json()["project"]
    assert r["settings"]["canvas"] == [1080, 1350]


def test_vertical_pipeline_analysis_generation_and_render(vertical_project, tmp_path, monkeypatch):
    c, pid = vertical_project["client"], vertical_project["pid"]
    an = {a["media_id"]: a for a in c.get(f"/api/projects/{pid}/video-analyses").json()["analyses"]}
    assert all(a["status"] == "done" for a in an.values())
    assert all(a["result"]["subject"]["t"] for a in an.values()), "subject tracks stored"
    act = an[vertical_project["silent_id"]]["result"]["audio_activity"]
    assert act["silent"] and act["silent"][0][0] == 0.0 and act["silent"][0][1] == pytest.approx(2.0, abs=0.25)
    tracks = c.get(f"/api/projects/{pid}/ai/tracks").json()["tracks"]
    assert set(tracks) == set(vertical_project["videos"])

    ins = c.get(f"/api/projects/{pid}/ai/insights").json()["insights"]
    assert [r["rank"] for r in ins["clips"]] == list(range(1, 6)) and ins["needs_reanalysis"] == 0
    silent_row = next(r for r in ins["clips"] if r["media_id"] == vertical_project["silent_id"])
    assert silent_row["silent_ratio"] == pytest.approx(0.5, abs=0.08)

    assert c.post(f"/api/projects/{pid}/candidates/generate", json={}).status_code == 202  # fps + AI from project settings
    run_jobs()
    cands = c.get(f"/api/projects/{pid}/candidates").json()["candidates"]
    assert len(cands) == 3
    for cd in cands:
        d = cd["document"]
        assert d["canvas"] == [720, 1280] and d["fit"] == "smart" and d["fps"] == 30
        assert d["ai"]["features"]["avoid_silence"] is True and d["ai"]["music_trim"] is not None
        assert "highlights_used" in cd["metrics"]
    sel = c.post(f"/api/candidates/{cands[1]['id']}/select").json()
    rev = sel["revision"]

    # per-clip reframe edit through the ops API
    doc = sel["version"]["document"]
    cid = doc["tracks"][0]["clips"][0]["id"]
    r = c.post(f"/api/projects/{pid}/timeline/ops", json={"ops": [{"type": "set_reframe", "clip_id": cid, "x": 0.7, "zoom": 1.2}],
                                                         "base_revision": rev})
    assert r.status_code == 200, r.text
    assert r.json()["document"]["tracks"][0]["clips"][0]["reframe"] == {"mode": "manual", "x": 0.7, "y": 0.5, "zoom": 1.2}
    rev = r.json()["revision"]

    # exact vertical export (project size) – frames validated by ffprobe
    r = c.post(f"/api/projects/{pid}/renders", json={"kind": "final", "resolution": "project", "codec": "h264", "encoder": "cpu"})
    assert r.status_code == 202, r.text
    assert r.json()["render"]["settings"]["width"] == 720 and r.json()["render"]["settings"]["height"] == 1280
    r2 = c.post(f"/api/projects/{pid}/renders", json={"kind": "preview", "preview_quality": 360})
    assert r2.json()["render"]["settings"]["width"] == 360 and r2.json()["render"]["settings"]["height"] == 640
    run_jobs()
    for rid, wh in ((r.json()["render"]["id"], (720, 1280)), (r2.json()["render"]["id"], (360, 640))):
        out = c.get(f"/api/renders/{rid}").json()["render"]
        assert out["status"] == "done", out
        assert (out["output"]["probe"]["width"], out["output"]["probe"]["height"]) == wh

    # "Save to result" keeps one timestamped copy of an export in the result folder on the server (no browser download)
    from app.core.config import reset_settings
    monkeypatch.setenv("BS_RESULT_DIR", str(tmp_path / "result"))
    reset_settings()
    try:
        rid = r.json()["render"]["id"]
        sv = c.post(f"/api/renders/{rid}/save")
        assert sv.status_code == 200, sv.text
        saved = sorted((tmp_path / "result").glob("*.mp4"))
        assert len(saved) == 1 and re.fullmatch(r".+_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.mp4", saved[0].name), saved
        assert sv.json()["saved_as"] == saved[0].name and sv.json()["already"] is False
        assert sv.json()["render"]["settings"]["saved_as"] == saved[0].name
        again = c.post(f"/api/renders/{rid}/save").json()  # saving again: no second copy
        assert again["already"] is True and sorted((tmp_path / "result").glob("*.mp4")) == saved
        assert c.post(f"/api/renders/{r2.json()['render']['id']}/save").status_code == 409  # previews are not kept
        # the optional browser download does not write anything and uses the same name
        d = c.get(f"/api/renders/{rid}/download")
        assert d.status_code == 200 and saved[0].name in d.headers["content-disposition"]
        assert saved[0].stat().st_size == len(d.content)
        assert sorted((tmp_path / "result").glob("*.mp4")) == saved
        # "Export & save": the worker saves the finished export by itself
        r3 = c.post(f"/api/projects/{pid}/renders", json={"kind": "final", "resolution": "720p", "codec": "h264",
                                                           "encoder": "cpu", "save_result": True})
        assert r3.status_code == 202, r3.text
        run_jobs()
        out3 = c.get(f"/api/renders/{r3.json()['render']['id']}").json()["render"]
        assert out3["status"] == "done" and out3["settings"]["saved_as"], out3
        now = sorted((tmp_path / "result").glob("*.mp4"))
        assert len(now) == 2 and (tmp_path / "result" / out3["settings"]["saved_as"]) in now
    finally:
        monkeypatch.undo()  # back to the test-session folders
        reset_settings()
    vertical_project["rev"] = rev


def test_convert_aspect_and_remove_silence_api(vertical_project):
    c, pid = vertical_project["client"], vertical_project["pid"]
    rev = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]["revision"]
    assert c.post(f"/api/projects/{pid}/ai/convert", json={"aspect": "1:1", "base_revision": rev - 1}).status_code == 409
    assert c.post(f"/api/projects/{pid}/ai/convert", json={"aspect": "5:4", "base_revision": rev}).status_code == 422
    r = c.post(f"/api/projects/{pid}/ai/convert", json={"aspect": "1:1", "base_revision": rev})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"]["document"]["canvas"] == [720, 720] and body["version"]["document"]["fit"] == "smart"
    assert body["settings"]["canvas"] == [720, 720] and body["settings"]["aspect"] == "1:1"
    # regenerating now follows the converted format
    assert c.post(f"/api/projects/{pid}/timeline/generate", json={"preset": "balanced"}).status_code == 202
    run_jobs()
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    assert tl["document"]["canvas"] == [720, 720]
    # silence removal: put a clip on the silent half of the half-silent clip, then let AI move it
    doc = tl["document"]
    clip0 = doc["tracks"][0]["clips"][0]
    dur = min(1.5, clip0["duration"])
    doc["tracks"][0]["clips"][0].update(media_id=vertical_project["silent_id"], src_in=0.1, src_out=0.1 + dur * clip0["speed"])
    r = c.put(f"/api/projects/{pid}/timeline", json={"document": doc, "base_revision": tl["revision"], "autosave": False})
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    r = c.post(f"/api/projects/{pid}/ai/remove-silence", json={"base_revision": rev})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] >= 1
    moved = r.json()["version"]["document"]["tracks"][0]["clips"][0]
    assert moved["src_in"] >= 1.8, moved  # now on the audible half
    assert moved["start"] == 0.0


def test_ai_endpoints_are_owner_only(app, vertical_project):
    pid = vertical_project["pid"]
    make_user("mallory2")
    m = login_client(app, "mallory2")
    with m:
        for method, url, body in [("get", f"/api/projects/{pid}/ai/insights", None), ("get", f"/api/projects/{pid}/ai/tracks", None),
                                  ("post", f"/api/projects/{pid}/ai/convert", {"aspect": "1:1", "base_revision": 0}),
                                  ("post", f"/api/projects/{pid}/ai/remove-silence", {"base_revision": 0})]:
            r = getattr(m, method)(url, json=body) if body else getattr(m, method)(url)
            assert r.status_code == 404, (url, r.status_code)


def test_each_ai_feature_moves_its_metric():
    """Averaged over presets and footage: ranking -> better clips, intensity -> motion follows beats, highlights used."""
    res: dict[str, list[tuple[float, float, float, float]]] = {}
    for seed in (3, 5):
        audio, clips = make_audio(30.0), _ai_clips(seed)
        for name, p in [("base", {"w_rank": 1e-4}), ("rank", ai_params({"ranking": True})), ("int", ai_params({"intensity": True})),
                        ("hl", ai_params({"highlights": True})), ("sil", ai_params({"remove_silence": True}))]:
            for preset in ("cinematic", "balanced", "energetic"):
                _, m = generate_timeline(audio, clips, preset_name=preset, fps=FPS, params=p)
                assert m["sync_score"] >= 0.95
                res.setdefault(name, []).append((m["mean_clip_rank"], m["motion_energy_corr"] or 0.0, m["highlights_used"], m["silent_seconds"]))
    mean = {k: np.array(v).mean(axis=0) for k, v in res.items()}
    assert mean["rank"][0] > mean["base"][0]
    assert mean["int"][1] > mean["base"][1] + 0.05
    assert mean["hl"][2] > mean["base"][2]
    assert mean["sil"][3] < 0.25 * mean["base"][3]


def test_one_off_face_hits_are_not_trusted():
    from app.video.reframe import Subject, confirm_detections

    sal = Subject(0.5, 0.5, 1, 1, 0.2, "saliency")
    lone = [sal, sal, Subject(0.9, 0.1, 0.1, 0.1, 0.9, "face"), sal, sal]
    out = confirm_detections(lone)
    assert out[2].kind == "saliency" and out[2].conf <= 0.3 and abs(out[2].x - 0.5) < abs(0.9 - 0.5)
    seen = [Subject(0.8, 0.3, 0.1, 0.1, 0.9, "face"), sal, Subject(0.82, 0.32, 0.1, 0.1, 0.9, "face")]
    assert [s.kind for s in confirm_detections(seen)] == ["face", "saliency", "face"]
