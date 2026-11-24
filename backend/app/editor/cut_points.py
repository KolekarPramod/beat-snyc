"""Beat-grid cut-point generation (energy adaptive, section/downbeat aware)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from app.audio.analyzer import energy_at
from app.editor.styles import StylePreset


@dataclass
class Slot:
    index: int
    start: float
    end: float
    energy: float
    energy_rank: float
    band: str
    section: str
    strong: bool
    section_start: bool
    beat_index: int
    intensity: float = 0.5  # musical intensity rank (beat-intensity matching), set by the generator

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class AudioContext:
    duration: float
    bpm: float
    beats: np.ndarray
    downbeats: np.ndarray
    beat_strength: np.ndarray
    energy: np.ndarray
    energy_rate: float
    sections: list[dict]
    e_lo: float
    e_hi: float
    sorted_energy: np.ndarray

    @classmethod
    def from_analysis(cls, a: dict) -> AudioContext:
        energy = np.asarray(a.get("energy") or [0.5], dtype=float)
        se = np.sort(energy)
        return cls(
            duration=float(a["duration"]),
            bpm=float(a.get("bpm") or 120.0),
            beats=np.asarray(a.get("beats") or [], dtype=float),
            downbeats=np.asarray(a.get("downbeats") or [], dtype=float),
            beat_strength=np.asarray(a.get("beat_strength") or [], dtype=float),
            energy=energy,
            energy_rate=float(a.get("energy_rate") or 10.0),
            sections=[dict(s) for s in a.get("sections") or []],
            e_lo=float(np.quantile(energy, 0.33)),
            e_hi=float(np.quantile(energy, 0.66)),
            sorted_energy=se,
        )

    @property
    def period(self) -> float:
        return 60.0 / max(30.0, self.bpm)

    def energy_between(self, a: float, b: float) -> float:
        return energy_at(self.energy, self.energy_rate, a, b)

    def rank(self, e: float) -> float:
        return float(np.searchsorted(self.sorted_energy, e) / max(1, len(self.sorted_energy)))

    def band(self, e: float) -> str:
        return "high" if e >= self.e_hi else ("low" if e <= self.e_lo else "mid")

    def section_at(self, t: float) -> dict:
        for s in self.sections:
            if s["start"] - 1e-6 <= t < s["end"]:
                return s
        return self.sections[-1] if self.sections else {"start": 0.0, "end": self.duration, "label": "main"}

    def section_starts(self) -> list[float]:
        return [float(s["start"]) for s in self.sections[1:]]


def quantize(t: float, fps: int) -> float:
    return round(round(t * fps) / fps, 6)


def build_cut_times(ctx: AudioContext, preset: StylePreset, t_start: float, t_end: float) -> list[float]:
    """Return ordered cut times [t_start, ..., t_end] on the beat grid."""
    period = ctx.period
    beats = ctx.beats[(ctx.beats > t_start + 1e-3) & (ctx.beats < t_end - 1e-3)]
    if beats.size == 0:
        return [t_start, t_end]
    # candidate cut positions: beats plus section starts inside the range
    sec_starts = np.array([s for s in ctx.section_starts() if t_start + 1e-3 < s < t_end - 1e-3])
    down = ctx.downbeats
    cuts = [t_start]
    cur = t_start
    guard = 0
    while cur < t_end - 1e-6 and guard < 10000:
        guard += 1
        e = ctx.energy_between(cur, min(t_end, cur + 2 * period))
        n = preset.beats_per_cut.get(ctx.band(e), 2)
        target = cur + n * period
        future = beats[beats > cur + 1e-3]
        if future.size == 0:
            cuts.append(t_end)
            break
        j = int(np.argmin(np.abs(future - target)))
        cand = float(future[j])
        if preset.prefer_downbeats and n >= 2 and down.size:
            near = future[max(0, j - 1) : j + 2]
            ds = [b for b in near if np.min(np.abs(down - b)) < 0.03]
            if ds:
                cand = float(min(ds, key=lambda b: abs(b - target)))
        # force a cut at a section boundary that falls inside this shot
        inside = sec_starts[(sec_starts > cur + 0.5 * preset.min_shot) & (sec_starts < cand - 1e-3)] if sec_starts.size else []
        if len(inside):
            cand = float(inside[0])
        # clamp shot length
        if cand - cur < preset.min_shot:
            longer = future[future - cur >= preset.min_shot - 1e-6]
            cand = float(longer[0]) if longer.size else t_end
        if cand - cur > preset.max_shot:
            shorter = future[(future - cur <= preset.max_shot + 1e-6)]
            cand = float(shorter[-1]) if shorter.size else cand
        # do not leave a tiny tail
        if t_end - cand < preset.min_shot * 0.6:
            cand = t_end
        cuts.append(cand)
        cur = cand
    if cuts[-1] < t_end - 1e-6:
        cuts.append(t_end)
    return cuts


def build_slots(ctx: AudioContext, preset: StylePreset, fps: int, t_start: float, t_end: float, index_offset: int = 0) -> list[Slot]:
    raw = build_cut_times(ctx, preset, t_start, t_end)
    q: list[float] = []
    for t in raw:
        tq = quantize(t, fps)
        if not q or tq - q[-1] >= 2.0 / fps - 1e-9:
            q.append(tq)
        else:
            q[-1] = tq if t == raw[-1] else q[-1]
    if len(q) < 2:
        q = [quantize(t_start, fps), quantize(t_end, fps)]
    q[0] = quantize(t_start, fps)
    q[-1] = quantize(t_end, fps)
    return slots_from_times(ctx, q, index_offset)


def slots_from_times(ctx: AudioContext, q: list[float], index_offset: int = 0) -> list[Slot]:
    """Slots between consecutive (quantized) cut times."""
    sec_starts = ctx.section_starts()
    slots: list[Slot] = []
    for i, (a, b) in enumerate(zip(q[:-1], q[1:])):
        if b - a <= 0:
            continue
        e = ctx.energy_between(a, b)
        bi = int(np.argmin(np.abs(ctx.beats - a))) if ctx.beats.size else 0
        on_down = bool(ctx.downbeats.size and np.min(np.abs(ctx.downbeats - a)) < 0.04)
        strength = float(ctx.beat_strength[bi]) if ctx.beat_strength.size > bi else 0.0
        sec_start = any(abs(a - s) < 0.05 for s in sec_starts)
        slots.append(Slot(
            index=index_offset + len(slots), start=a, end=b, energy=e, energy_rank=ctx.rank(e), band=ctx.band(e),
            section=str(ctx.section_at(a).get("label", "main")), strong=on_down or strength >= 0.7 or sec_start,
            section_start=sec_start, beat_index=bi,
        ))
    return slots


def split_for_count(ctx: AudioContext, slots: list[Slot], need: int, fps: int, min_len: float = 0.5) -> list[Slot]:
    """Split the longest slots on interior beats until there are ``need`` slots (or no beat is left).

    Used by "use all videos" so every clip gets at least one shot. Splits stay on the beat grid.
    """
    if len(slots) >= need or not slots:
        return slots
    # only split inside the generated ranges (gaps between ranges belong to preserved clips)
    ranges = [(s.start, s.end) for s in slots]
    while len(ranges) < need:
        ranges.sort(key=lambda r: r[0] - r[1])  # longest first
        done = False
        for i, (a, b) in enumerate(ranges):
            inner = [quantize(float(t), fps) for t in ctx.beats if a + min_len - 1e-6 <= t <= b - min_len + 1e-6]
            if not inner:
                continue
            mid = (a + b) / 2
            t = min(inner, key=lambda x: abs(x - mid))
            ranges[i] = (a, t)
            ranges.append((t, b))
            done = True
            break
        if not done:
            break
    ranges.sort()
    out: list[Slot] = []
    for a, b in ranges:
        out.extend(slots_from_times(ctx, [a, b], index_offset=len(out)))
    return out
