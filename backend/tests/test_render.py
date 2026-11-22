"""Rendering engine: planner, end-to-end render + ffprobe validation, resume, NVENC fallback, 4K (slow)."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.core.ffmpeg import NVENCError, ffprobe_json
from app.editor.timeline_ops import normalize
from app.rendering import renderer as renderer_mod
from app.rendering.encoder import EncodeSettings, atempo_chain
from app.rendering.hwcaps import detect
from app.rendering.planner import plan_render
from app.rendering.renderer import RenderCancelled, RenderInputs, render_timeline
from app.rendering.validate import RenderValidationError, validate_output


def _doc(fps: int = 30, canvas=(640, 360)) -> dict:  # type: ignore[no-untyped-def]
    clips = [
        {"id": "a", "media_id": "c0", "src_in": 0.0, "src_out": 1.0, "speed": 1.0, "transition_in": {"type": "fade_black", "duration": 0.4}},
        {"id": "b", "media_id": "c1", "src_in": 0.5, "src_out": 1.5, "speed": 1.0, "transition_in": {"type": "crossfade", "duration": 0.3}},
        {"id": "c", "media_id": "c2", "src_in": 0.0, "src_out": 0.5, "speed": 0.5, "transition_in": {"type": "fade_black", "duration": 0.4}},
        {"id": "d", "media_id": "c3", "src_in": 0.2, "src_out": 2.2, "speed": 2.0, "transition_in": {"type": "flash", "duration": 0.2}},
        {"id": "e", "media_id": "c0", "src_in": 2.0, "src_out": 2.9, "speed": 1.0, "transition_in": {"type": "cut", "duration": 0.0}},
    ]
    return normalize({"schema": 1, "fps": fps, "canvas": list(canvas), "fit": "blur", "outro_fade": 0.5,
                      "audio": {"media_id": "music", "offset": 0.0, "gain": 1.0, "source_audio_mix": 0.3},
                      "tracks": [{"id": "v1", "kind": "video", "clips": clips}]})


def _inputs(clip_set, music_mp3, doc, settings) -> RenderInputs:  # type: ignore[no-untyped-def]
    paths = {f"c{i}": p for i, p in enumerate(clip_set)}
    durs = {f"c{i}": 3.0 + i * 0.5 for i in range(len(clip_set))}
    return RenderInputs(doc, paths, {k: True for k in paths}, durs, music_mp3, settings)


def test_planner_frame_exact():
    doc = _doc()
    plan = plan_render(doc, 30)
    assert plan.total_frames == round(doc["duration"] * 30)
    assert sum(p.frames for p in plan.pieces) == plan.total_frames
    kinds = [p.kind for p in plan.pieces]
    assert "xfade" in kinds
    starts = [p.start_frame for p in plan.pieces]
    assert starts == sorted(starts) and starts[0] == 0
    first = plan.pieces[0]
    assert first.fade_in == ("black", 12)  # first clip fades in over the full duration
    assert [p.kind for p in plan.pieces[:4]] == ["body", "xfade", "body", "body"]
    # fade_black on clip c: clip b fades out over d/2, clip c fades in over d/2
    assert plan.pieces[2].fade_out == ("black", 6) and plan.pieces[3].fade_in == ("black", 6)
    assert any(p.fade_in and p.fade_in[0] == "white" for p in plan.pieces)
    assert plan.pieces[-1].fade_out == ("black", 15)  # outro fade


def test_atempo_chain():
    assert atempo_chain(4.0) == "atempo=2.0,atempo=2.000000"
    assert atempo_chain(0.25) == "atempo=0.5,atempo=0.500000"


def test_end_to_end_render_and_validate(clip_set, music_mp3, fixtures_dir):
    doc = _doc()
    s = EncodeSettings(640, 360, 30, "h264", "libx264", fit="blur", quality="preview", threads=2)
    out = fixtures_dir / "render_small.mp4"
    res = render_timeline(_inputs(clip_set, music_mp3, doc, s), fixtures_dir / "rw_small", out)
    plan = plan_render(doc, 30)
    assert res.probe["frames"] == plan.total_frames
    assert res.probe["width"] == 640 and res.probe["height"] == 360 and res.probe["has_audio"]
    v = [x for x in ffprobe_json(out)["streams"] if x["codec_type"] == "video"][0]
    assert v["avg_frame_rate"] == "30/1"


def test_validation_detects_wrong_output(fixtures_dir):
    out = fixtures_dir / "render_small.mp4"
    if not out.exists():
        pytest.skip("depends on end-to-end render")
    with pytest.raises(RenderValidationError):
        validate_output(out, width=3840, height=2160, fps=30, codec="h264", frames=10, expect_audio=True)


def test_render_resume_after_interruption(clip_set, music_mp3, fixtures_dir):
    doc = _doc()
    s = EncodeSettings(640, 360, 30, "h264", "libx264", quality="preview", threads=2)
    work = fixtures_dir / "rw_resume"
    saved: dict = {}
    calls = {"n": 0}

    def cancel_after_two() -> bool:
        return len((saved.get("pieces") or {})) >= 2

    def save(cp: dict) -> None:
        saved.clear()
        saved.update(cp)

    with pytest.raises(RenderCancelled):
        render_timeline(_inputs(clip_set, music_mp3, doc, s), work, fixtures_dir / "resume.mp4",
                        save_checkpoint=save, cancelled=cancel_after_two, parallel=1)
    assert len(saved["pieces"]) >= 2
    calls["n"] = len(saved["pieces"])
    res = render_timeline(_inputs(clip_set, music_mp3, doc, s), work, fixtures_dir / "resume.mp4", checkpoint=dict(saved))
    assert res.reused_pieces >= calls["n"]
    assert res.probe["frames"] == plan_render(doc, 30).total_frames


def test_nvenc_failure_falls_back_to_cpu(clip_set, music_mp3, fixtures_dir, monkeypatch):
    real = renderer_mod.run_ffmpeg

    def fake(args, **kw):  # type: ignore[no-untyped-def]
        if "h264_nvenc" in args:
            raise NVENCError("ffmpeg failed: OpenEncodeSessionEx failed: out of memory", 1)
        return real(args, **kw)

    monkeypatch.setattr(renderer_mod, "run_ffmpeg", fake)
    doc = _doc()
    s = EncodeSettings(640, 360, 30, "h264", "h264_nvenc", quality="preview", threads=2)
    res = render_timeline(_inputs(clip_set, music_mp3, doc, s), fixtures_dir / "rw_fallback", fixtures_dir / "fallback.mp4")
    assert res.encoder == "libx264"
    assert res.probe["codec"] == "h264"


def _short_doc(fps: int) -> dict:
    clips = [
        {"id": "a", "media_id": "c0", "src_in": 0.0, "src_out": 1.5, "speed": 1.0, "transition_in": {"type": "cut", "duration": 0.0}},
        {"id": "b", "media_id": "c1", "src_in": 0.0, "src_out": 1.5, "speed": 1.0, "transition_in": {"type": "crossfade", "duration": 0.3}},
    ]
    return normalize({"schema": 1, "fps": fps, "canvas": [3840, 2160], "fit": "blur", "outro_fade": 0.0,
                      "audio": {"media_id": "music", "offset": 0.0, "gain": 1.0, "source_audio_mix": 0.0},
                      "tracks": [{"id": "v1", "kind": "video", "clips": clips}]})


@pytest.mark.slow
@pytest.mark.parametrize("fps,codec,encoder", [
    (30, "h264", "libx264"), (60, "h264", "libx264"), (30, "h265", "libx265"),
    (60, "h264", "h264_nvenc"), (30, "h265", "hevc_nvenc"),
])
def test_4k_render(clip_set, music_mp3, fixtures_dir, fps, codec, encoder):
    if "nvenc" in encoder and not detect().get(encoder):
        pytest.skip(f"{encoder} not available")
    doc = _short_doc(fps)
    s = EncodeSettings(3840, 2160, fps, codec, encoder, fit="blur", quality="final", threads=8)
    out = fixtures_dir / f"4k_{fps}_{codec}_{encoder}.mp4"
    t = time.time()
    res = render_timeline(_inputs(clip_set, music_mp3, doc, s), fixtures_dir / f"rw4k_{fps}_{encoder}", out)
    probe = ffprobe_json(out)
    v = [x for x in probe["streams"] if x["codec_type"] == "video"][0]
    assert (v["width"], v["height"]) == (3840, 2160)
    assert v["codec_name"] == ("hevc" if codec == "h265" else "h264")
    assert v["r_frame_rate"] == f"{fps}/1"
    assert int(v["nb_frames"]) == 3 * fps
    assert res.encoder == encoder
    print(f"4K {fps}fps {encoder}: {time.time() - t:.1f}s, {Path(out).stat().st_size / 1e6:.1f} MB")
