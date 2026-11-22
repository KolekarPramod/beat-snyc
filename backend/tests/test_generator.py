"""Timeline generator (beat sync engine) tests on synthetic analysis data."""
from __future__ import annotations

import numpy as np
import pytest

from app.editor.cut_points import AudioContext, build_slots
from app.editor.generator import generate_alternatives, generate_timeline
from app.editor.styles import PRESETS, resolve_preset
from app.editor.timeline_ops import apply_op, clips_of

FPS = 30


def make_audio(duration: float = 40.0, bpm: float = 120.0, loud_from: float = 20.0) -> dict:
    period = 60 / bpm
    beats = list(np.round(np.arange(0.5, duration - 0.01, period), 4))
    energy = [0.15 if t < loud_from else 0.9 for t in np.arange(0, duration, 0.1)]
    return {
        "duration": duration, "bpm": bpm, "beats": beats, "beat_strength": [0.9 if i % 4 == 0 else 0.5 for i in range(len(beats))],
        "downbeats": beats[0::4], "energy_rate": 10.0, "energy": energy,
        "sections": [{"start": 0.0, "end": loud_from, "label": "low", "energy": 0.15},
                     {"start": loud_from, "end": duration, "label": "high", "energy": 0.9}],
    }


def make_clips(n: int = 12, dur: float = 8.0, seed: int = 1) -> list[dict]:
    rng = np.random.default_rng(seed)
    clips = []
    for i in range(n):
        scenes = []
        t = 0.0
        k = 0
        while t < dur - 0.2:
            e = min(dur, t + rng.uniform(2.0, 4.0))
            hist = rng.dirichlet(np.ones(128) * (1 + i % 4))
            motion = float(rng.uniform(0.01, 0.4))
            scenes.append({"index": k, "start": round(t, 3), "end": round(e, 3), "motion_mean": motion,
                           "motion_curve": list(rng.uniform(0, motion * 2, int((e - t) * 4) + 1)),
                           "quality": float(rng.uniform(0.5, 1.0)), "hist": list(hist), "flags": {}})
            t = e
            k += 1
        clips.append({"media_id": f"m{i:02d}", "duration": dur, "analysis": {"scenes": scenes, "curve_rate": 4.0}})
    return clips


@pytest.fixture(scope="module")
def audio():
    return make_audio()


@pytest.fixture(scope="module")
def clips():
    return make_clips()


def _check_doc(doc: dict, audio: dict, clips: list[dict]) -> None:
    durs = {c["media_id"]: c["duration"] for c in clips}
    cl = clips_of(doc)
    assert cl, "timeline has clips"
    # contiguous, covers the whole song
    assert cl[0]["start"] == 0.0
    for a, b in zip(cl, cl[1:]):
        assert b["start"] == pytest.approx(a["start"] + a["duration"], abs=1e-6)
    assert doc["duration"] == pytest.approx(round(audio["duration"] * FPS) / FPS, abs=1 / FPS)
    for c in cl:
        assert 0 <= c["src_in"] < c["src_out"] <= durs[c["media_id"]] + 1e-6
        assert c["duration"] == pytest.approx((c["src_out"] - c["src_in"]) / c["speed"], abs=1e-4)


@pytest.mark.parametrize("preset", list(PRESETS))
def test_every_preset_runs(preset, audio, clips):
    doc, m = generate_timeline(audio, clips, preset_name=preset, fps=FPS, music_media_id="music")
    _check_doc(doc, audio, clips)
    assert doc["preset"] == preset
    assert list(doc["canvas"]) == list(PRESETS[preset].canvas)
    assert m["sync_score"] == 1.0


def test_cuts_land_on_beats(audio, clips):
    doc, m = generate_timeline(audio, clips, preset_name="balanced", fps=FPS)
    beats = np.asarray(audio["beats"])
    for c in clips_of(doc)[1:]:
        assert np.min(np.abs(beats - c["start"])) <= 0.5 / FPS + 1e-6
    assert m["mean_cut_error_ms"] < 17


def test_no_repeats_when_footage_is_plentiful(audio, clips):
    doc, m = generate_timeline(audio, clips, preset_name="balanced", fps=FPS)
    assert m["repeated_segments"] == 0
    assert m["adjacent_same_source"] == 0
    assert m["unique_sources"] >= 10


def test_high_energy_uses_faster_cuts(audio, clips):
    doc, _ = generate_timeline(audio, clips, preset_name="energetic", fps=FPS)
    cl = clips_of(doc)
    low = [c["duration"] for c in cl if c["start"] + c["duration"] <= 20.0]
    high = [c["duration"] for c in cl if c["start"] >= 20.0]
    assert np.mean(high) < np.mean(low)


def test_motion_follows_energy(audio, clips):
    doc, m = generate_timeline(audio, clips, preset_name="energetic", fps=FPS)
    assert m["motion_energy_corr"] is not None and m["motion_energy_corr"] > 0.2


def test_scene_variety_clusters(audio, clips):
    from app.editor.scoring import build_library

    lib = build_library(clips)
    doc, _ = generate_timeline(audio, clips, preset_name="travel", fps=FPS, library=lib)
    cl = clips_of(doc)
    cluster_of = {(s.media_id, s.scene_index): s.cluster for s in lib.scenes}
    seq = [cluster_of.get((c["media_id"], c.get("scene_index"))) for c in cl]
    same_adjacent = sum(1 for a, b in zip(seq, seq[1:]) if a == b)
    assert same_adjacent <= len(seq) * 0.25


def test_alternatives_are_distinct(audio, clips):
    alts = generate_alternatives(audio, clips, fps=FPS, music_media_id="music")
    assert [v for v, _, _ in alts] == ["cinematic", "balanced", "energetic"]
    shots = [m["avg_shot"] for _, _, m in alts]
    assert shots[0] > shots[1] > shots[2]
    for _, doc, _ in alts:
        _check_doc(doc, audio, clips)


def test_locked_and_edited_clips_preserved(audio, clips):
    doc, _ = generate_timeline(audio, clips, preset_name="balanced", fps=FPS)
    cl = clips_of(doc)
    locked_id, edited_id = cl[2]["id"], cl[6]["id"]
    doc = apply_op(doc, {"type": "set_lock", "clip_id": locked_id, "locked": True})
    durs = {c["media_id"]: c["duration"] for c in clips}
    doc = apply_op(doc, {"type": "set_transition", "clip_id": edited_id, "transition": "flash", "duration": 0.2}, durs)
    before = {c["id"]: dict(c) for c in clips_of(doc)}
    for regenerate in (lambda d: generate_timeline(audio, clips, preset_name="energetic", fps=FPS, existing=d, seed=3)[0],
                       lambda d: generate_alternatives(audio, clips, fps=FPS, existing=d)[0][1]):
        new = regenerate(doc)
        _check_doc(new, audio, clips)
        after = {c["id"]: c for c in clips_of(new)}
        for cid in (locked_id, edited_id):
            assert cid in after
            b, a = before[cid], after[cid]
            assert a["media_id"] == b["media_id"] and a["src_in"] == b["src_in"] and a["src_out"] == b["src_out"]
            assert a["start"] == pytest.approx(b["start"], abs=0.5 / FPS)
        assert after[edited_id]["transition_in"]["type"] == "flash"


def test_preserve_edited_can_be_disabled(audio, clips):
    doc, _ = generate_timeline(audio, clips, preset_name="balanced", fps=FPS)
    eid = clips_of(doc)[4]["id"]
    doc = apply_op(doc, {"type": "set_transition", "clip_id": eid, "transition": "crossfade", "duration": 0.2})
    new, _ = generate_timeline(audio, clips, preset_name="balanced", fps=FPS, existing=doc, preserve_edited=False)
    assert eid not in {c["id"] for c in clips_of(new)}


def test_scarce_footage_still_fills_song():
    audio = make_audio(duration=30.0)
    clips = make_clips(n=3, dur=3.0)
    doc, m = generate_timeline(audio, clips, preset_name="balanced", fps=FPS)
    assert doc["duration"] == pytest.approx(30.0, abs=1 / FPS)
    assert m["repeated_segments"] > 0  # reuse is unavoidable and reported


def test_cut_points_respect_section_boundary(audio):
    ctx = AudioContext.from_analysis(audio)
    slots = build_slots(ctx, resolve_preset("cinematic"), FPS, 0.0, audio["duration"])
    assert any(abs(s.start - 20.0) < 1e-6 for s in slots)
    assert all(s.duration >= 1 / FPS for s in slots)


def test_param_overrides_validated():
    p = resolve_preset("balanced", {"min_shot": 1.0, "beats_per_cut": {"high": 4}, "transition_section": "flash"})
    assert p.min_shot == 1.0 and p.beats_per_cut["high"] == 4 and p.transition_section == "flash"
    with pytest.raises(ValueError):
        resolve_preset("balanced", {"transition_section": "wipe"})
    with pytest.raises(ValueError):
        resolve_preset("nope")
