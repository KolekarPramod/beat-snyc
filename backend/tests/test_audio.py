"""Audio analysis engine tests on synthesized click tracks with known ground truth."""
from __future__ import annotations

import numpy as np
import pytest

from app.audio.analyzer import AudioAnalysisError, analyze_audio, energy_at
from tests.conftest import click_track


def _match_ratio(detected: list[float], truth: list[float], tol: float = 0.05) -> float:
    d = np.asarray(detected)
    hits = sum(1 for t in truth if d.size and np.min(np.abs(d - t)) <= tol)
    return hits / len(truth)


@pytest.mark.parametrize("bpm", [120.0, 90.0])
def test_bpm_and_beats(fixtures_dir, bpm):
    path = fixtures_dir / f"click_{int(bpm)}.wav"
    truth = click_track(path, bpm, 20.0)
    r = analyze_audio(path)
    assert abs(r.bpm - bpm) <= 2.0, r.bpm
    assert _match_ratio(r.beats, truth) >= 0.9
    assert r.duration == pytest.approx(20.0, abs=0.05)
    assert len(r.beat_strength) == len(r.beats)
    assert 0.0 <= r.bpm_confidence <= 1.0


def test_downbeat_phase(music_120):
    path, truth = music_120
    r = analyze_audio(path)
    accented = truth[0::4]
    assert _match_ratio(r.downbeats, accented, tol=0.06) >= 0.8


def test_manual_bpm_override(music_120):
    path, truth = music_120
    r = analyze_audio(path, bpm_override=60.0)
    assert r.bpm == 60.0
    assert r.bpm_override == 60.0
    ibi = np.diff(r.beats)
    assert np.allclose(ibi, 1.0, atol=0.02)
    # the override grid stays phase-aligned with real beats
    assert _match_ratio(r.beats, truth[::2], tol=0.06) >= 0.8


def test_energy_and_sections(music_mp3):
    r = analyze_audio(music_mp3)  # mp3 inside a .mpeg name, decoded via ffmpeg
    e = r.energy
    assert energy_at(e, r.energy_rate, 10.0, 15.0) > energy_at(e, r.energy_rate, 1.0, 7.0) + 0.15
    assert r.sections and r.sections[0].start == 0.0
    assert r.sections[-1].end == pytest.approx(r.duration, abs=0.01)
    assert len(r.peaks) >= 800 and max(r.peaks) == pytest.approx(1.0)


def test_rejects_non_audio(fixtures_dir):
    bad = fixtures_dir / "not_audio.mp3"
    bad.write_text("definitely not audio")
    with pytest.raises(AudioAnalysisError):
        analyze_audio(bad)
