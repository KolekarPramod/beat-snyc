"""Clip library, suitability scoring and source-window placement."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.editor.cut_points import Slot
from app.editor.styles import StylePreset


@dataclass
class SceneRef:
    idx: int
    media_idx: int
    media_id: str
    media_duration: float
    scene_index: int
    start: float
    end: float
    motion: float
    motion_rank: float
    motion_curve: np.ndarray
    curve_rate: float
    quality: float
    hist: np.ndarray
    cluster: int
    blurry: bool
    dark: bool
    shaky: bool
    highlight_t: float | None = None  # AI highlight peak (source time) – placement target

    @property
    def length(self) -> float:
        return self.end - self.start

    def peak_time(self, a: float, b: float) -> float:
        """Time of max motion within [a, b] (absolute source time)."""
        if self.motion_curve.size == 0:
            return (a + b) / 2
        i0 = int(max(0, (a - self.start) * self.curve_rate))
        i1 = int(min(self.motion_curve.size, max(i0 + 1, (b - self.start) * self.curve_rate)))
        seg = self.motion_curve[i0:i1]
        if seg.size == 0:
            return (a + b) / 2
        return self.start + (i0 + int(np.argmax(seg))) / self.curve_rate


@dataclass
class Library:
    scenes: list[SceneRef]
    media_ids: list[str]
    media_durations: np.ndarray
    # vectorized views
    q: np.ndarray
    motion_rank: np.ndarray
    length: np.ndarray
    media_idx: np.ndarray
    cluster: np.ndarray
    hist_sqrt: np.ndarray
    penalty_flags: np.ndarray
    # ---- AI editing annotations (see app.editor.ai / annotate_library)
    rank: np.ndarray | None = None  # smart clip ranking, per scene (0–1)
    scene_score: np.ndarray | None = None  # scene usefulness (0–1)
    highlight: np.ndarray | None = None  # best highlight score inside each scene (0–1)
    intensity: np.ndarray | None = None  # visual intensity rank (0–1)
    silent: dict[int, list[tuple[float, float]]] = field(default_factory=dict)  # media_idx -> silent source ranges

    def __len__(self) -> int:
        return len(self.scenes)


def _cluster(features: np.ndarray, k: int, seed: int) -> np.ndarray:
    if len(features) <= 1 or k <= 1:
        return np.zeros(len(features), dtype=int)
    from sklearn.cluster import KMeans

    k = min(k, len(features))
    return KMeans(n_clusters=k, n_init=4, random_state=seed).fit_predict(features).astype(int)


def build_library(clips: list[dict], seed: int = 0) -> Library:
    """``clips``: [{media_id, duration, analysis: {scenes:[...], curve_rate}}]."""
    scenes: list[SceneRef] = []
    media_ids: list[str] = []
    durs: list[float] = []
    for c in clips:
        an = c.get("analysis") or {}
        sc = an.get("scenes") or [{"index": 0, "start": 0.0, "end": c["duration"], "motion_mean": 0.0, "motion_curve": [],
                                   "quality": 0.5, "hist": [], "flags": {}}]
        mi = len(media_ids)
        media_ids.append(c["media_id"])
        durs.append(float(c["duration"]))
        rate = float(an.get("curve_rate") or 4.0)
        for s in sc:
            a, b = float(s["start"]), min(float(s["end"]), float(c["duration"]))
            if b - a < 0.15:
                continue
            h = np.asarray(s.get("hist") or [], dtype=float)
            if h.size != 128:
                h = np.full(128, 1 / 128)
            flags = s.get("flags") or {}
            scenes.append(SceneRef(
                idx=len(scenes), media_idx=mi, media_id=c["media_id"], media_duration=float(c["duration"]),
                scene_index=int(s.get("index", 0)), start=a, end=b, motion=float(s.get("motion_mean") or 0.0), motion_rank=0.0,
                motion_curve=np.asarray(s.get("motion_curve") or [], dtype=float), curve_rate=rate,
                quality=float(s.get("quality", 0.5)), hist=h, cluster=0,
                blurry=bool(flags.get("blurry")), dark=bool(flags.get("dark")), shaky=bool(flags.get("shaky")),
            ))
    if not scenes:
        raise ValueError("No usable video segments – upload and analyze clips first")
    motions = np.array([s.motion for s in scenes])
    order = motions.argsort().argsort()
    ranks = order / max(1, len(scenes) - 1) if len(scenes) > 1 else np.full(1, 0.5)
    hist_sqrt = np.sqrt(np.stack([s.hist for s in scenes]))
    k = int(np.clip(round(np.sqrt(len(scenes))), 1, 12))
    feats = np.hstack([hist_sqrt, ranks[:, None] * 0.5])
    clusters = _cluster(feats, k, seed)
    for s, r, cl in zip(scenes, ranks, clusters):
        s.motion_rank = float(r)
        s.cluster = int(cl)
    pen = np.array([0.35 * s.blurry + 0.35 * s.dark + 0.15 * s.shaky for s in scenes])
    return Library(
        scenes=scenes, media_ids=media_ids, media_durations=np.array(durs),
        q=np.array([s.quality for s in scenes]), motion_rank=ranks.astype(float),
        length=np.array([s.length for s in scenes]), media_idx=np.array([s.media_idx for s in scenes]),
        cluster=clusters, hist_sqrt=hist_sqrt, penalty_flags=pen,
    )


def annotate_library(lib: Library, info) -> None:  # type: ignore[no-untyped-def]
    """Attach AI scene/clip scores (``app.editor.ai.LibraryInfo``) to the vectorized library."""
    n = len(lib.scenes)
    lib.rank, lib.scene_score, lib.highlight, lib.intensity = (np.zeros(n) for _ in range(4))
    for i, s in enumerate(lib.scenes):
        si = info.scenes.get(f"{s.media_id}:{s.scene_index}")
        lib.rank[i] = info.clip_rank.get(s.media_id, 0.5)
        if si is not None:
            lib.scene_score[i], lib.highlight[i], lib.intensity[i] = si.score, si.highlight, si.intensity
            s.highlight_t = si.highlight_t
    lib.silent = {i: info.silent.get(mid, []) for i, mid in enumerate(lib.media_ids) if info.silent.get(mid)}


def static_scores(lib: Library, slot: Slot, preset: StylePreset) -> tuple[np.ndarray, np.ndarray]:
    """Per-scene slot score independent of edit history. Returns (score, feasible)."""
    need = slot.duration * preset.speed
    media_len = lib.media_durations[lib.media_idx]
    within_scene = lib.length >= need - 1e-6
    within_media = media_len >= need - 1e-6
    slowable = (media_len / max(slot.duration, 1e-6)) >= preset.min_speed
    feasible = within_media | slowable
    fit = np.where(within_scene, 1.0, np.where(within_media, 0.65, 0.4))
    # motion matched to energy; high energy wants action, low energy calm shots
    match = 1.0 - np.abs(lib.motion_rank - slot.energy_rank)
    strong_bonus = (lib.motion_rank * 0.35) if slot.strong and slot.band != "low" else 0.0
    score = (
        preset.w_quality * lib.q
        + preset.w_motion * (match + strong_bonus)
        + 0.6 * fit
        - lib.penalty_flags * (1.0 + preset.w_quality)
    )
    # ---- AI editing terms (zero unless enabled)
    if preset.w_rank > 0 and lib.rank is not None and lib.scene_score is not None:
        score = score + preset.w_rank * (0.6 * (lib.rank - 0.5) + 0.4 * (lib.scene_score - 0.5))
    if preset.w_highlight > 0 and lib.highlight is not None:
        punch = (0.35 + 0.65 * slot.intensity) * (1.0 if (slot.strong or slot.band == "high") else 0.4)
        score = score + preset.w_highlight * lib.highlight * punch
    if preset.w_intensity > 0 and lib.intensity is not None:
        score = score + preset.w_intensity * (0.5 - np.abs(lib.intensity - slot.intensity))
    return score, feasible


@dataclass
class Placement:
    src_in: float
    src_out: float
    speed: float
    overlap: float
    crosses_scene: bool


def _overlap(a: float, b: float, ranges: list[tuple[float, float]]) -> float:
    tot = 0.0
    for x, y in ranges:
        tot += max(0.0, min(b, y) - max(a, x))
    return tot


def place_window(scene: SceneRef, slot: Slot, preset: StylePreset, used: list[tuple[float, float]],
                 pack: bool = False) -> Placement | None:
    """Choose the source window for ``scene`` in ``slot`` – motion peak lands near the cut, minimal reuse.

    ``pack`` ("use all videos"): prefer windows that start/end at the scene edges or next to
    footage already used, so the cuts leave no unusable slivers and most footage gets shown.
    """
    D = slot.duration
    need = D * preset.speed
    mdur = scene.media_duration
    if need > mdur + 1e-6:
        speed = mdur / D
        if speed < preset.min_speed - 1e-9:
            return None
        ov = _overlap(0.0, mdur, used) / mdur
        return Placement(0.0, round(mdur, 4), round(speed, 4), ov, True)
    lo, hi = scene.start, scene.end - need
    crosses = False
    if hi < lo:
        crosses = True
        mid = (scene.start + scene.end) / 2
        lo = hi = float(np.clip(mid - need / 2, 0.0, mdur - need))
    # accent: action peak just after the cut on strong beats
    accent = 0.15 if slot.strong else 0.4
    peak = scene.peak_time(scene.start, scene.end)
    if preset.w_highlight > 0 and scene.highlight_t is not None and (slot.strong or slot.band == "high"):
        peak = scene.highlight_t  # land the detected highlight right after the beat
    cands = {lo, hi, float(np.clip(peak - accent * need, lo, hi))}
    if hi > lo:
        cands.update(float(x) for x in np.linspace(lo, hi, 7))
    # also allow sliding outside the scene when the scene is heavily used
    if used:
        cands.update(float(x) for x in np.linspace(0.0, mdur - need, 9))
    edges: list[float] = []
    if pack:
        edges = [scene.start, scene.end - need] + [y for _, y in used] + [x - need for x, _ in used]
        cands.update(e for e in edges if lo - 1e-6 <= e <= hi + 1e-6)
    best: tuple[float, ...] | None = None
    target = float(np.clip(peak - accent * need, lo, hi))
    for c in cands:
        c = max(0.0, min(c, mdur - need))
        ov = _overlap(c, c + need, used) / max(need, 1e-6)
        outside = 0.0 if lo - 1e-6 <= c <= hi + 1e-6 else 0.3
        loose = 0.0 if not pack or any(abs(c - e) < 0.02 for e in edges) else 1.0
        key = (round(ov, 4) + outside, loose, abs(c - target), c)
        if best is None or key < best:
            best = key
    assert best is not None
    c = best[-1]
    ov = _overlap(c, c + need, used) / max(need, 1e-6)
    return Placement(round(c, 4), round(c + need, 4), preset.speed, ov, crosses or not (scene.start - 1e-6 <= c and c + need <= scene.end + 1e-6))
