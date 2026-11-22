"""Audio analysis engine (pure; no DB / HTTP).

Produces BPM, beat grid, downbeats, energy curve, musical sections and
waveform peaks for a music file. Audio is decoded via ffmpeg so any container
ffmpeg understands works (mp3-in-.mpeg, m4a, wav, flac, ...).
"""
from __future__ import annotations

import logging
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

SR = 22050
HOP = 512
ENERGY_RATE = 10.0  # Hz


class AudioAnalysisError(RuntimeError):
    pass


@dataclass
class Section:
    start: float
    end: float
    label: str
    energy: float


@dataclass
class AudioAnalysisResult:
    duration: float
    bpm: float
    bpm_confidence: float
    beats: list[float]
    beat_strength: list[float]
    downbeats: list[float]
    downbeat_phase: int
    energy_rate: float
    energy: list[float]
    sections: list[Section] = field(default_factory=list)
    peaks: list[float] = field(default_factory=list)
    bpm_override: float | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


def decode_audio(path: str | Path, sr: int = SR, ffmpeg_bin: str = "ffmpeg") -> np.ndarray:
    cmd = [ffmpeg_bin, "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1"]
    proc = subprocess.run(cmd, capture_output=True, timeout=600, check=False)
    if proc.returncode != 0:
        raise AudioAnalysisError(f"Could not decode audio: {proc.stderr.decode(errors='replace').strip()[-300:]}")
    y = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if y.size < sr // 2:
        raise AudioAnalysisError("Audio is too short (< 0.5 s) or has no audio stream")
    return y


def _norm(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    lo, hi = np.percentile(x, 2), np.percentile(x, 98)
    if hi - lo < 1e-9:
        return np.zeros_like(x)
    return np.clip((x - lo) / (hi - lo), 0.0, 1.0)


def _fold_tempo(bpm: float, lo: float = 70.0, hi: float = 180.0) -> float:
    if bpm <= 0:
        return 120.0
    while bpm < lo:
        bpm *= 2
    while bpm > hi:
        bpm /= 2
    return bpm


def _extend_grid(beats: np.ndarray, period: float, duration: float) -> np.ndarray:
    """Extrapolate the beat grid to cover the full track (beat_track trims edges)."""
    if beats.size == 0:
        return np.arange(0.0, duration, period)
    head = []
    t = beats[0] - period
    while t >= -0.02:
        head.append(max(t, 0.0))
        t -= period
    tail = []
    t = beats[-1] + period
    while t < duration - 0.05:
        tail.append(t)
        t += period
    grid = np.concatenate([np.array(head[::-1]), beats, np.array(tail)])
    # dedupe near-identical values
    keep = np.concatenate([[True], np.diff(grid) > period * 0.4])
    return grid[keep]


def _checkerboard_novelty(feat: np.ndarray, half: int) -> np.ndarray:
    """Foote novelty on a self-similarity matrix of (frames x dims) features."""
    n = feat.shape[0]
    if n < 4:
        return np.zeros(n)
    f = feat - feat.mean(axis=0)
    f /= np.linalg.norm(f, axis=1, keepdims=True) + 1e-9
    ssm = f @ f.T
    half = max(2, min(half, n // 2))
    sign = np.ones((2 * half, 2 * half))
    sign[:half, half:] = -1
    sign[half:, :half] = -1
    g = np.exp(-0.5 * (np.linspace(-2, 2, 2 * half) ** 2))
    kernel = sign * np.outer(g, g)
    padded = np.pad(ssm, half, mode="edge")
    nov = np.array([np.sum(padded[i : i + 2 * half, i : i + 2 * half] * kernel) for i in range(n)])
    return np.maximum(nov, 0)


def analyze_audio(path: str | Path, bpm_override: float | None = None, ffmpeg_bin: str = "ffmpeg") -> AudioAnalysisResult:
    import librosa
    from scipy.ndimage import uniform_filter1d
    from scipy.signal import find_peaks

    y = decode_audio(path, ffmpeg_bin=ffmpeg_bin)
    duration = float(len(y) / SR)

    onset_env = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP, aggregate=np.median)
    if bpm_override and bpm_override > 0:
        target = float(bpm_override)
    else:
        tempo = librosa.feature.tempo(onset_envelope=onset_env, sr=SR, hop_length=HOP, start_bpm=120.0)
        target = _fold_tempo(float(np.atleast_1d(tempo)[0]))

    _, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=SR, hop_length=HOP, bpm=target, tightness=200 if bpm_override else 100, units="frames"
    )
    beat_times = librosa.frames_to_time(beat_frames, sr=SR, hop_length=HOP)

    if bpm_override:
        bpm = float(bpm_override)
    elif beat_times.size >= 4:
        # least-squares slope of beat time vs index: robust to hop-size quantization
        idx = np.arange(beat_times.size)
        ibi = np.diff(beat_times)
        med = np.median(ibi)
        # tolerate missed/extra beats: re-index by cumulative rounded intervals
        steps = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(ibi / med)))])
        slope = float(np.polyfit(steps if steps.size == beat_times.size else idx, beat_times, 1)[0])
        bpm = _fold_tempo(60.0 / slope)
    else:
        bpm = target
    period = 60.0 / bpm

    # confidence: how periodic the detected beats are
    if beat_times.size >= 4:
        ibi = np.diff(beat_times)
        confidence = float(np.clip(1.0 - np.std(ibi) / (np.mean(ibi) + 1e-9) * 4, 0.0, 1.0))
    else:
        confidence = 0.0

    if bpm_override and beat_times.size >= 2:
        # regularise to the exact override period, anchored on the detected phase
        phase = float(np.median((beat_times - beat_times[0]) % period))
        anchor = beat_times[0] + (phase if phase < period / 2 else phase - period)
        beat_times = np.arange(anchor % period, duration, period)
    beats = _extend_grid(np.asarray(beat_times, dtype=float), period, duration)
    beats = beats[(beats >= 0) & (beats < duration)]

    # beat strength = onset envelope near each beat
    env_n = _norm(onset_env)
    frames = np.clip(librosa.time_to_frames(beats, sr=SR, hop_length=HOP), 0, len(env_n) - 1)
    strength = np.array([env_n[max(0, f - 2) : f + 3].max() for f in frames]) if frames.size else np.array([])

    # low-frequency energy for downbeat phase
    mel = librosa.feature.melspectrogram(y=y, sr=SR, hop_length=HOP, n_mels=64, fmax=8000)
    low = _norm(librosa.power_to_db(mel[:6].sum(axis=0) + 1e-10))
    low_at = np.array([low[min(f, len(low) - 1)] for f in frames]) if frames.size else np.array([])
    phase_scores = []
    for p in range(4):
        idx = np.arange(p, len(beats), 4)
        if idx.size == 0:
            phase_scores.append(-1.0)
            continue
        phase_scores.append(float(np.mean(strength[idx]) + np.mean(low_at[idx])))
    phase = int(np.argmax(phase_scores)) if beats.size else 0
    downbeats = beats[phase::4]

    # energy curve: RMS + spectral flux, smoothed, resampled to ENERGY_RATE
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    n = min(len(rms), len(onset_env))
    combo = 0.65 * _norm(rms[:n]) + 0.35 * _norm(uniform_filter1d(onset_env[:n], size=11))
    combo = uniform_filter1d(combo, size=max(1, int(0.5 * SR / HOP)))
    t_frames = librosa.frames_to_time(np.arange(n), sr=SR, hop_length=HOP)
    t_out = np.arange(0.0, duration, 1.0 / ENERGY_RATE)
    energy = np.clip(np.interp(t_out, t_frames, combo), 0, 1)

    sections = _sections(y, beats, downbeats, energy, duration, find_peaks)
    peaks = _waveform_peaks(y, duration)

    return AudioAnalysisResult(
        duration=round(duration, 4),
        bpm=round(bpm, 2),
        bpm_confidence=round(confidence, 3),
        beats=[round(float(b), 4) for b in beats],
        beat_strength=[round(float(s), 3) for s in strength],
        downbeats=[round(float(b), 4) for b in downbeats],
        downbeat_phase=phase,
        energy_rate=ENERGY_RATE,
        energy=[round(float(e), 3) for e in energy],
        sections=sections,
        peaks=peaks,
        bpm_override=float(bpm_override) if bpm_override else None,
    )


def energy_at(energy: list[float] | np.ndarray, rate: float, t0: float, t1: float | None = None) -> float:
    e = np.asarray(energy, dtype=float)
    if e.size == 0:
        return 0.5
    i0 = int(np.clip(t0 * rate, 0, e.size - 1))
    if t1 is None:
        return float(e[i0])
    i1 = int(np.clip(np.ceil(t1 * rate), i0 + 1, e.size))
    return float(e[i0:i1].mean())


def _sections(y, beats, downbeats, energy, duration, find_peaks) -> list[Section]:  # type: ignore[no-untyped-def]
    import librosa

    if beats.size < 16 or duration < 12:
        return [Section(0.0, round(duration, 3), "main", round(float(np.mean(energy)), 3))]
    chroma = librosa.feature.chroma_stft(y=y, sr=SR, hop_length=HOP)
    mfcc = librosa.feature.mfcc(y=y, sr=SR, hop_length=HOP, n_mfcc=13)
    bf = librosa.time_to_frames(beats, sr=SR, hop_length=HOP)
    bf = np.clip(bf, 0, chroma.shape[1] - 1)
    feat = np.vstack([librosa.util.sync(chroma, bf), librosa.util.sync(mfcc, bf) / 50.0]).T
    nov = _checkerboard_novelty(feat, half=8)
    if nov.max() <= 0:
        cuts_b: list[int] = []
    else:
        nov = nov / nov.max()
        min_dist = max(8, int(len(beats) / 12))
        peaks, _ = find_peaks(nov, distance=min_dist, height=max(0.25, float(nov.mean() + 0.5 * nov.std())))
        cuts_b = [int(p) for p in peaks if 4 <= p < len(beats) - 4]
    # snap to nearest downbeat
    cut_times = []
    for b in cuts_b:
        t = beats[min(b, len(beats) - 1)]
        if downbeats.size:
            t = float(downbeats[np.argmin(np.abs(downbeats - t))])
        cut_times.append(t)
    bounds = sorted({0.0, *[round(t, 4) for t in cut_times if 4.0 < t < duration - 4.0], round(duration, 4)})
    # merge too-short sections (< 6 s)
    merged = [bounds[0]]
    for b in bounds[1:]:
        if b - merged[-1] < 6.0 and b != bounds[-1]:
            continue
        merged.append(b)
    if len(merged) >= 3 and merged[-1] - merged[-2] < 6.0:
        merged.pop(-2)
    rate = ENERGY_RATE
    secs = []
    means = [energy_at(energy, rate, a, b) for a, b in zip(merged[:-1], merged[1:])]
    hi_q = float(np.quantile(energy, 0.66))
    lo_q = float(np.quantile(energy, 0.33))
    for i, (a, b) in enumerate(zip(merged[:-1], merged[1:])):
        m = means[i]
        if m >= hi_q:
            label = "high"
        elif m <= lo_q:
            label = "intro" if i == 0 else ("outro" if i == len(means) - 1 else "low")
        else:
            label = "build" if i + 1 < len(means) and means[i + 1] > m else "mid"
        secs.append(Section(round(a, 4), round(b, 4), label, round(m, 3)))
    return secs


def _waveform_peaks(y: np.ndarray, duration: float) -> list[float]:
    buckets = int(np.clip(duration * 50, 800, 20000))
    n = len(y) // buckets
    if n < 1:
        return [round(float(abs(v)), 3) for v in y]
    trimmed = np.abs(y[: n * buckets]).reshape(buckets, n).max(axis=1)
    m = trimmed.max() or 1.0
    return [round(float(v / m), 3) for v in trimmed]
